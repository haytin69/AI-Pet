"""
OPE-192: FastAPI + WebSocket server skeleton.

Accepts a persistent WebSocket connection streaming binary PCM16 mono audio
(16kHz) in small chunks, uses the same webrtcvad end-pointing from OPE-191 to
detect end-of-utterance, then runs STT -> LLM -> TTS (pet_pipeline.py) and
streams the reply back as binary PCM16 audio chunks on the same socket.

Registers itself over mDNS/Bonjour as "_aipet._tcp.local." so the Wear OS app
can discover it without a hardcoded LAN IP (OPE-197 will do the watch side).

Run ON THE MAC MINI with the venv activated:
    source .venv/bin/activate
    pip install zeroconf
    python server.py
    python server.py --port 8765

Test it (from another terminal on the same Mac, or another machine on the
LAN) with the companion test_client.py — the real Wear OS client doesn't
exist yet (that's OPE-194+), so this stands in for it during development:
    python test_client.py --host 127.0.0.1 --port 8765
"""

import argparse
import os
import re
import socket
import subprocess
import time

import numpy as np
import webrtcvad
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

from pet_pipeline import PetModels, run_pipeline_stream, trim_history, maybe_update_memory, SAMPLE_RATE
from utterance_collector import UtteranceCollector

FRAME_MS = 20
FRAME_SAMPLES = int(SAMPLE_RATE * FRAME_MS / 1000)  # 320 samples
FRAME_BYTES = FRAME_SAMPLES * 2  # PCM16 = 2 bytes/sample

VAD_AGGRESSIVENESS = 2
SILENCE_MS = 800
SILENCE_FRAMES_NEEDED = max(1, SILENCE_MS // FRAME_MS)
MAX_UTTERANCE_S = 15.0

# OPE-236: minimum RMS (of the float32 audio, range [-1, 1]) for a captured
# utterance to be treated as real speech rather than a VAD false-trigger on
# near-silence. Deliberately conservative/untuned — this is a starting
# point, not a measured value; room noise floor and mic gain vary enough
# across devices/environments that this may need adjusting after real
# on-device use. Raise it if quiet-but-real speech is still getting
# through as hallucinated replies; lower it if actual quiet speech starts
# getting rejected as silence.
MIN_UTTERANCE_RMS = 0.01

# OPE-236: minimum number of individually VAD-positive 20ms frames required
# before UtteranceCollector treats a press as containing real speech, not
# just MIN_UTTERANCE_RMS's whole-buffer loudness check. The two catch
# different false-trigger shapes: a single loud transient (mic pop, tap
# noise) can still push whole-buffer RMS above threshold while being far
# too brief to be a real word — this frame-count gate catches that case;
# RMS catches the opposite shape (many quiet-but-VAD-positive frames, e.g.
# sustained ambient hum misclassified as speech). 6 frames = 120ms of
# cumulative speech-classified audio — comfortably shorter than any real
# spoken word, but longer than a single pop. Also a starting point, tune
# against real on-device false positives/negatives.
MIN_SPEECH_FRAMES = 6

# OPE-217: a goodbye phrase in the owner's utterance ends the current
# multi-turn conversation — the pet still replies (using the context up to
# and including this turn), but history is cleared right after so the next
# utterance starts a brand new conversation instead of dragging old context
# forward indefinitely.
_BYE_RE = re.compile(r"\b(bye|goodbye|good\s*night|see\s+ya|see\s+you)\b", re.IGNORECASE)

app = FastAPI()
models = PetModels()

# monitor.html (OPE-233) runs as a local file:// page and polls this server
# directly — file:// sends an Origin of "null", so a wildcard is needed for
# the browser to accept the response at all. This server only ever binds to
# the LAN (see main()'s --host default), not the public internet, so an
# open CORS policy here isn't exposing anything beyond what's already
# reachable to anyone on the same WiFi.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],  # POST needed for OPE-234's /restart
    allow_headers=["*"],
)

# OPE-234: label of the launchd job install_service.sh installs (see
# com.aipet.server.plist) — the exact target `launchctl kickstart -k`
# expects. Only meaningful if the server is actually running as that job;
# a `python server.py` run straight from a terminal has no launchd job to
# kick, and /restart will just report the launchctl error back.
LAUNCHD_LABEL = "com.aipet.server"

# OPE-233: in-memory state for the Mac-side monitor dashboard. Deliberately
# separate from the per-connection `history` in audio_ws() — that list is
# the LLM's rolling context window and gets wiped on "bye"/disconnect;
# `session_log` below is a longer-lived record of what actually happened
# during this server process's lifetime, for a human looking at
# monitor.html, and is capped rather than cleared so a `bye` doesn't erase
# what the owner would want to see on the dashboard a moment later.
SERVER_START_TIME = time.time()
MAX_SESSION_LOG = 100

dashboard_state = {
    "connected": False,
    "client": None,
    "connected_since": None,
    "reply_count": 0,
    "last_latency": None,       # dict of stage timings from the most recent reply
    "last_error": None,         # {"message": str, "at": epoch_seconds} or None
    "session_log": [],          # rolling list of {"at", "heard", "reply", "latency"} — newest last, capped at MAX_SESSION_LOG
}


def _log_turn(heard: str, reply: str, stage_timings: dict, total_s: float):
    entry = {
        "at": time.time(),
        "heard": heard,
        "reply": reply,
        "latency": {**stage_timings, "total": total_s},
    }
    dashboard_state["session_log"].append(entry)
    if len(dashboard_state["session_log"]) > MAX_SESSION_LOG:
        dashboard_state["session_log"] = dashboard_state["session_log"][-MAX_SESSION_LOG:]
    dashboard_state["reply_count"] += 1
    dashboard_state["last_latency"] = entry["latency"]


@app.on_event("startup")
async def startup():
    models.ensure_loaded()
    print("Server ready.")


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/status")
async def status():
    """OPE-233: everything monitor.html needs in one poll — server
    liveness/uptime, whether the watch is currently connected, the rolling
    session log (heard/reply/latency per turn), and the last error (if
    any), so the dashboard doesn't need to tail log files."""
    return {
        "uptime_s": time.time() - SERVER_START_TIME,
        "server_time": time.time(),
        **dashboard_state,
    }


@app.get("/memory")
async def memory():
    """Raw contents of memory.md, for the dashboard to show what the pet
    currently remembers — same file pet_pipeline.py's _load_memory() reads
    at prompt-build time, read fresh here rather than cached so edits show
    up without restarting the server."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "memory.md")
    try:
        with open(path, "r") as f:
            return {"content": f.read()}
    except FileNotFoundError:
        return {"content": ""}


@app.get("/soul")
async def soul():
    """Raw contents of soul.md, for the dashboard to show which persona is
    currently active. Same rationale as /memory — read fresh, not cached."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "soul.md")
    try:
        with open(path, "r") as f:
            return {"content": f.read()}
    except FileNotFoundError:
        return {"content": ""}


@app.post("/restart")
async def restart():
    """OPE-234: lets monitor.html restart the server without the owner
    opening a terminal — runs the exact command the owner already uses by
    hand:

        launchctl kickstart -k gui/<uid>/com.aipet.server

    Worth being explicit about the race this creates: this HTTP handler is
    running *inside* the very process `kickstart -k` is about to kill.
    `subprocess.run` here only waits on the `launchctl` command itself,
    which returns quickly (it hands the kill off to launchd asynchronously)
    — so this response almost always makes it back to the browser before
    the SIGTERM actually lands, but if it doesn't, that's expected/not a
    bug: the launchd job has `KeepAlive=true` (see com.aipet.server.plist),
    so the server comes back on its own, and monitor.html's normal 2s
    /status poll is what actually shows the offline→online transition —
    the client should treat a failed fetch right after calling this as
    "probably restarting," not an error to alarm on.

    Returns `{"ok": False, "error": ...}` (not an HTTP error) if `launchctl`
    itself isn't found (not macOS) or the kickstart command fails/times out
    — most commonly because the server wasn't started via the launchd job
    in the first place (e.g. run directly as `python server.py` for
    development), in which case there's no `gui/<uid>/com.aipet.server`
    target for launchctl to find.
    """
    target = f"gui/{os.getuid()}/{LAUNCHD_LABEL}"
    try:
        result = subprocess.run(
            ["launchctl", "kickstart", "-k", target],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return {
            "ok": result.returncode == 0,
            "target": target,
            "returncode": result.returncode,
            "stdout": result.stdout.strip(),
            "stderr": result.stderr.strip(),
        }
    except FileNotFoundError:
        return {"ok": False, "target": target, "error": "launchctl not found (not macOS, or not on PATH)"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "target": target, "error": "launchctl kickstart timed out after 5s"}


async def stream_reply(websocket: WebSocket, audio: np.ndarray, history: list[dict]):
    """Run the sentence-chunked pipeline (OPE-201) and stream each sentence's
    audio to the watch the moment it's synthesized, so playback can start after
    the first sentence instead of the whole reply.

    `history` (OPE-217) is this connection's rolling multi-turn conversation
    history — passed straight through to run_pipeline_stream so the LLM sees
    prior turns; this function doesn't mutate it, the caller appends the new
    (heard, reply) turn once it has both. Returns (heard_text, reply_text).

    OPE-211/212: this used to run the pipeline in a spawned worker thread (to
    avoid blocking the event loop) and hand results back via a thread-safe
    queue. That hit a wall: MLX's default stream is thread-local, tied to
    whichever thread first touched the loaded models (the main thread, at
    server startup) — every mlx op in ANY other thread failed with
    "There is no Stream(gpu, 1) in current thread.", and explicitly creating
    a new stream in the worker thread (the first fix attempt) didn't resolve
    it either, since the model weight arrays themselves appear to stay bound
    to the thread/stream they were created on. Rather than keep chasing MLX's
    threading internals without a way to test against a real Metal device,
    the pipeline now just runs directly here, on the same thread as the event
    loop and the loaded models — sidestepping the cross-thread problem
    entirely.

    Trade-off: the event loop is blocked for the few seconds this takes, so
    the server can't service other connections concurrently during that
    window. Acceptable for this app's real usage (one watch, one connection
    at a time) — per pet_pipeline.py's timings, a full utterance has
    consistently taken well under 10s, comfortably inside the client's 20s
    WebSocket ping interval (PetWebSocketClient.kt).

    A single empty frame at the end marks end-of-reply (unchanged wire
    protocol).
    """
    sent_any = False
    heard_text = ""
    reply_text = ""
    stage_timings: dict = {}
    # OPE-203: wall-clock anchor for this reply, independent of pet_pipeline's
    # own internal timings (which start counting *after* STT) — lets us
    # report a "total" figure comparable across the whole hop chain.
    t_reply_start = time.time()
    try:
        for kind, payload in run_pipeline_stream(audio, models, history=history):
            if kind == "heard":
                heard_text = payload
                print(f"  heard: \"{payload}\"")
            elif kind == "segment":
                pcm16 = payload["pcm16"]
                sr = payload["sample_rate"]
                print(f"  segment ready: \"{payload['sentence']}\"")
                chunk_bytes = int(sr * 0.04) * 2  # ~40ms frames
                for i in range(0, len(pcm16), chunk_bytes):
                    await websocket.send_bytes(pcm16[i:i + chunk_bytes])
                sent_any = True
            elif kind == "done":
                reply_text = payload["reply"]
                stage_timings = payload["timings"]
                print(f"  reply: \"{payload['reply']}\"")
    except Exception as e:  # don't let a pipeline error wedge the socket
        print(f"  pipeline error: {e!r}")
        dashboard_state["last_error"] = {"message": repr(e), "at": time.time()}

    if sent_any:
        # Empty frame marks end-of-reply for the client.
        await websocket.send_bytes(b"")

    # OPE-203: per-stage latency summary — one line per reply covering every
    # hop from STT through to the last audio byte sent to the watch, so the
    # biggest offender is visible at a glance instead of digging through
    # separate print statements. "first_audio" here is when the *server*
    # finished synthesizing the first TTS chunk (i.e. had it ready to send);
    # actual playback start on the watch is a further network hop away and
    # is logged client-side by AudioTrackPlayer ("Playback started @ ...Hz"
    # in logcat) — cross-reference timestamps against this line if you need
    # the full round-trip including that last leg.
    total = time.time() - t_reply_start
    print(
        "  [latency] "
        f"stt={stage_timings.get('stt', 0):.2f}s "
        f"llm_first_token={stage_timings.get('llm_first_token', 0):.2f}s "
        f"first_audio={stage_timings.get('first_audio', 0):.2f}s "
        f"llm_total={stage_timings.get('llm_total', 0):.2f}s "
        f"tts={stage_timings.get('tts', 0):.2f}s "
        f"total={total:.2f}s"
    )

    # OPE-233: record this turn for the monitor dashboard, whether or not it
    # produced audio (e.g. a pipeline error still leaves heard_text set,
    # which is worth showing on the dashboard rather than silently dropping).
    if heard_text:
        _log_turn(heard_text, reply_text, stage_timings, total)

    return heard_text, reply_text


@app.websocket("/ws/audio")
async def audio_ws(websocket: WebSocket):
    await websocket.accept()
    client = websocket.client
    print(f"Client connected: {client}")

    # OPE-233: dashboard connection state — deliberately client-address-only,
    # not a richer "watch" object, since the server has no side channel from
    # the watch beyond raw audio frames (no battery/telemetry reporting
    # exists yet — see the OPE-230 brainstorm doc).
    dashboard_state["connected"] = True
    dashboard_state["client"] = str(client)
    dashboard_state["connected_since"] = time.time()

    collector = UtteranceCollector(
        vad=webrtcvad.Vad(VAD_AGGRESSIVENESS),
        frame_bytes=FRAME_BYTES,
        silence_frames_needed=SILENCE_FRAMES_NEEDED,
        max_utterance_s=MAX_UTTERANCE_S,
        min_speech_frames=MIN_SPEECH_FRAMES,
    )
    # OPE-217: rolling multi-turn conversation history for this connection —
    # lives only in memory, cleared on "bye" or when the socket closes.
    history: list[dict] = []

    try:
        while True:
            chunk = await websocket.receive_bytes()
            # OPE-210: chunk == b"" is the client's explicit end-of-utterance
            # signal (sent on push-to-talk release — see
            # PetWebSocketClient.kt's sendEndOfUtterance()). Without it the
            # server would otherwise only ever finish an utterance via VAD
            # silence detection, which never fires for a client that simply
            # stops sending anything at all on release (no reply would ever
            # be sent). See utterance_collector.py for the full rationale.
            pcm_bytes = collector.feed(chunk, SAMPLE_RATE)

            if pcm_bytes is None:
                continue
            if not pcm_bytes:
                print("  end-of-utterance signal received but no speech was captured — nothing to process")
                # OPE-235: this branch used to just `continue` here, sending
                # nothing back at all. The client (MainActivity.kt) already
                # flipped to THINKING the moment the press ended
                # (handlePressEnd()) and is waiting on either an audio chunk
                # or the empty end-of-reply marker to know the turn is over
                # — with neither ever arriving, it stayed stuck on THINKING
                # indefinitely (no dim, no clock) until the *next* successful
                # exchange happened to reset it as a side effect. Sending the
                # same empty-frame marker used for "reply complete, no audio"
                # closes the loop here too — the client's existing
                # onReplyComplete() handling (audioPlayer is null → straight
                # to IDLE) is already exactly correct for this case, it just
                # never used to get called.
                await websocket.send_bytes(b"")
                continue

            # OPE-203: "network in"/VAD-end hop — how long the owner was
            # actually speaking, from the first speech frame the collector
            # saw to this end-of-utterance moment. `last_utterance_start` is
            # None if the VAD itself never detected speech (shouldn't happen
            # here, since pcm_bytes is non-empty, but the collector allows
            # for it — see utterance_collector.py).
            t_vad_end = time.time()
            capture_s = (
                f"{t_vad_end - collector.last_utterance_start:.2f}s"
                if collector.last_utterance_start is not None
                else "n/a"
            )
            print(f"  end of speech, {len(pcm_bytes) / 2 / SAMPLE_RATE:.2f}s captured (capture: {capture_s})")
            audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0

            # OPE-236: the VAD above only needs a *single* 20ms frame to
            # misfire (a mic pop, breath, ambient hum) to flip
            # UtteranceCollector into "listening" — once that happens,
            # push-to-talk means the entire rest of the press gets captured
            # and joined regardless of how much of it is actually silence.
            # That buffer was still going straight to Whisper, which is
            # well-documented to hallucinate stock phrases ("Thank you.",
            # "Thanks for watching!") on near-silent audio rather than
            # returning nothing — so a false VAD trigger produced a full,
            # wrong reply instead of a harmless no-op. Gate on the captured
            # utterance's actual loudness before paying for STT/LLM/TTS at
            # all: RMS is computed over the *whole* buffer (not just the
            # frame(s) that tripped the VAD), so a brief false trigger
            # followed by real silence for the rest of the press still
            # reads as quiet overall and gets caught here.
            rms = float(np.sqrt(np.mean(np.square(audio)))) if len(audio) else 0.0
            if rms < MIN_UTTERANCE_RMS:
                print(f"  utterance rejected: rms={rms:.4f} < {MIN_UTTERANCE_RMS} (near-silence, likely a VAD false trigger — skipping STT)")
                await websocket.send_bytes(b"")
                continue

            heard, reply = await stream_reply(websocket, audio, history)

            if heard and reply:
                history.append({"role": "user", "content": heard})
                history.append({"role": "assistant", "content": reply})
                history = trim_history(history)

            if heard and _BYE_RE.search(heard):
                print("  owner said bye — ending this conversation, clearing history")
                # OPE-222: extract+save a memory-worthy fact from the
                # conversation that's ending, before clearing it — this is
                # the "conversation just finished" boundary memory.md's
                # implementation notes had in mind for the write-back.
                # Best-effort/never raises; blocks the event loop briefly
                # (one short extra LLM call) same as the rest of this
                # handler already does.
                maybe_update_memory(history, models)
                history = []

    except WebSocketDisconnect:
        print(f"Client disconnected: {client}")
    finally:
        # `finally`, not just the except block, so a disconnect that somehow
        # raises something other than WebSocketDisconnect still clears the
        # dashboard's connected state instead of leaving it stuck "connected"
        # forever.
        dashboard_state["connected"] = False


def get_lan_ip() -> str:
    """
    Returns this Mac's actual LAN IP (e.g. 192.168.1.22), not loopback.

    socket.gethostbyname(socket.gethostname()) is unreliable on macOS — it
    frequently resolves to 127.0.0.1 depending on /etc/hosts and Bonjour
    hostname setup (this is exactly what happened here: OPE-197's first
    real-device test found the watch resolving the mDNS service to
    127.0.0.1, i.e. the watch's own loopback, instead of the Mac).

    The standard workaround: open a UDP socket "connected" toward an
    external address (no packets are actually sent for UDP connect — it
    just picks a local route) and read back the local address the OS chose
    for that route, which is the real outbound LAN IP.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def register_mdns(port: int):
    try:
        from zeroconf import ServiceInfo, Zeroconf
    except ImportError:
        print("zeroconf not installed (pip install zeroconf) — skipping mDNS registration.")
        return None

    hostname = socket.gethostname().split(".")[0]
    local_ip = get_lan_ip()

    info = ServiceInfo(
        "_aipet._tcp.local.",
        f"{hostname}-AIPet._aipet._tcp.local.",
        addresses=[socket.inet_aton(local_ip)],
        port=port,
        properties={"path": "/ws/audio"},
        server=f"{hostname}.local.",
    )
    zc = Zeroconf()
    try:
        zc.register_service(info)
        print(f"Registered mDNS service _aipet._tcp.local. on {local_ip}:{port}")
    except Exception as e:
        # A stale registration from a previous (possibly still-running or
        # not-yet-timed-out) instance can cause a name collision. Don't let
        # that take down the whole server — mDNS discovery is a nice-to-have
        # for OPE-197, not required for the server to function.
        print(f"WARNING: mDNS registration failed ({e}). Continuing without it "
              f"— the client can still connect directly via ws://<mac-ip>:{port}/ws/audio")
        zc.close()
        return None
    return zc


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)  # avoid 8000: collides with oMLX on this Mac
    args = parser.parse_args()

    zc = register_mdns(args.port)
    try:
        uvicorn.run(app, host=args.host, port=args.port)
    finally:
        if zc:
            zc.close()


if __name__ == "__main__":
    main()
