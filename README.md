# AI Pet — Wear OS Companion

A voice-driven AI pet that lives on a Pixel Watch 3. Hold the watch face to talk, release to stop — the pet hears you, thinks, and talks back through the watch speaker, usually within a couple of seconds. All the actual thinking (speech-to-text, the language model, text-to-speech) happens on a Mac mini on the same WiFi network, not on the watch and not in the cloud.

The pet's current persona is **Ting** — a centuries-old temple-bell spirit retired into "the smallest bell ever made." See [`soul.md`](./soul.md) for the full character spec.

## How it works

```
 Pixel Watch 3                         Mac mini (M4 Pro)
┌─────────────────┐                   ┌──────────────────────────────┐
│ hold to talk     │   PCM16 audio     │  FastAPI + WebSocket server   │
│ (push-to-talk)   │ ────────────────► │  (server.py)                  │
│                  │   streamed live   │                                │
│ MicCaptureService│                   │  VAD end-pointing              │
│ (foreground svc) │                   │  (webrtcvad + energy gate)     │
│                  │                   │         │                     │
│                  │                   │         ▼                     │
│                  │                   │  Whisper STT (mlx-audio)      │
│                  │                   │         │                     │
│ AudioTrackPlayer │   PCM16 audio     │         ▼                     │
│ (plays reply     │ ◄──────────────── │  Gemma LLM (mlx-lm)            │
│  as it streams)  │  sentence by      │  + soul.md / memory.md         │
│                  │  sentence         │         │                     │
│ tiger avatar +   │                   │         ▼                     │
│ pixel clock UI   │                   │  Kokoro TTS (mlx-audio)        │
└─────────────────┘                   └──────────────────────────────┘
        ▲                                          │
        └──────────── mDNS discovery ───────────────┘
              (_aipet._tcp.local., no hardcoded IP needed)
```

Everything runs over a single persistent WebSocket (`/ws/audio`). The reply is synthesized and streamed back **sentence by sentence** as it's generated, so the watch starts playing audio well before the whole reply is ready — the biggest single latency win in the pipeline (see `pet_pipeline.py`'s `run_pipeline_stream`).

## Hardware

- **Watch:** Pixel Watch 3 (Wear OS), any other Wear OS watch on a similar Android version should work but is untested.
- **Server:** A Mac with Apple Silicon (developed against an M4 Pro Mac mini, 64GB RAM) — the local LLM/STT/TTS stack needs Metal via MLX. An always-on Mac (or one that doesn't sleep) is the intended setup; see `install_service.sh`.
- Both devices need to be on the **same local network** — there's no cloud relay, no phone companion app required (the watch runs standalone).

## Repository layout

```
AI Pet/
├── server.py                  Mac-side FastAPI + WebSocket server — the main entry point
├── pet_pipeline.py            STT → LLM → TTS pipeline shared by server.py and pipeline.py
├── utterance_collector.py     VAD-based end-of-utterance detection
├── text_sanitizer.py          Strips emoji/markdown before TTS
├── soul.md                    Persona spec (who the pet is, voice rules, examples)
├── memory.md                  Durable cross-session facts, auto-updated after each conversation
├── monitor.html               Live dashboard — open in a browser to watch the server run
├── com.aipet.server.plist     launchd service definition (always-on server)
├── install_service.sh         Installs the launchd service
├── setup_env.sh               One-time Mac environment setup (models, deps)
├── pipeline.py                Terminal-only pipeline runner (no watch needed, for testing)
├── test_client.py             Stands in for the watch — mic in, reply audio out, from a terminal
├── test_*.py                  Unit tests (pure Python, no ML deps needed to run most of them)
├── CODE_MAP.md                File-by-file changelog and rationale — the detailed history
└── wearos-app/                Wear OS Kotlin/Compose client (Android Studio project)
    └── app/src/main/java/com/aipet/wear/
        ├── MainActivity.kt        PetScreen composable, state machine, gesture handling
        ├── PetAvatar.kt           Tiger sprite animation
        ├── audio/                 Mic capture, WebSocket client, streaming audio playback
        └── net/                   mDNS discovery, network config
```

`CODE_MAP.md` is the living, detailed changelog — every file, why it exists, and the history of changes with the reasoning behind each one. If you're trying to understand *why* something is the way it is, start there.

## Setting up the Mac server

Requires a Mac with Apple Silicon.

```bash
cd "AI Pet"
./setup_env.sh          # creates .venv, installs mlx-lm/mlx-audio/fastapi/etc, pulls models
source .venv/bin/activate
python server.py        # runs on 0.0.0.0:8765 by default
```

`setup_env.sh` also installs `espeak-ng`/`ffmpeg` via Homebrew (needed for Kokoro's text-to-phoneme pipeline) and pins `mlx-audio==0.4.4` (0.4.5 has a circular-import bug at the time of writing).

**To keep it running permanently** (recommended — the watch expects the server to always be reachable):

```bash
./install_service.sh
```

This installs a `launchd` LaunchAgent that starts the server at login and restarts it automatically if it crashes. It does **not** survive the Mac going to sleep — either disable sleep for this Mac (`sudo pmset -a disablesleep 1`) or accept that the watch will show "reconnecting" until the Mac wakes.

To restart the server after a config/code change, either use the restart button in `monitor.html` or:

```bash
launchctl kickstart -k gui/$(id -u)/com.aipet.server
```

## Setting up the watch app

Open `wearos-app/` in Android Studio (or build from the CLI):

```bash
cd wearos-app
./gradlew assembleDebug
```

Install it on a Pixel Watch 3 (or any Wear OS device) with developer mode + ADB debugging enabled. The app is standalone (`com.google.android.wearable.standalone = true`) — no phone companion app needed. On first launch it'll ask for microphone permission, and it discovers the Mac server automatically via mDNS (falls back to a hardcoded IP in `NetworkConfig.kt` if discovery fails — update that constant if your Mac's LAN IP changes and mDNS isn't working).

**Using it:** hold anywhere on the watch face to start talking, release to send. A quick tap (below the hold threshold) briefly wakes the tiger to full brightness for a couple of seconds without starting the mic — a "peek." At rest, the screen shows a large centered clock over a dimmed tiger.

## Monitoring the server

Open `monitor.html` directly in a browser (just double-click it, no build step) while the server is running. It shows:

- Whether the server is up, and for how long
- Whether the watch is currently connected
- Live conversation history for the current server run
- A per-reply latency breakdown (STT / LLM / TTS / total)
- The current contents of `memory.md` and `soul.md`
- A restart button (calls `launchctl kickstart` under the hood)

It polls the server's `/status` endpoint every 2 seconds — no setup beyond having the server running.

## Personality and memory

- **`soul.md`** defines who the pet is — voice rules, personality, boundaries, example replies. Pure content, no code changes needed to change how the pet talks. Edit it and restart the server.
- **`memory.md`** holds durable facts across sessions (name, preferences, recurring notes). It's automatically appended to after each conversation ends (a short LLM call extracts one memory-worthy fact, if there is one) — manual edits work fine alongside the automatic ones. Capped at a few KB so it doesn't grow unbounded.

## Testing

Most of the unit tests are pure Python and need nothing beyond the standard library:

```bash
python -m unittest test_utterance_collector -v
python -m unittest test_text_sanitizer -v
python -m unittest test_sentence_chunking -v
python -m unittest test_tts_retry -v
python -m unittest test_memory_update -v
```

To exercise the full pipeline without a watch, use `test_client.py` from a second terminal on the same machine (or `pipeline.py` for a fully local, no-network test):

```bash
python test_client.py --host 127.0.0.1 --port 8765
```

## Project status

This is **v1** — push-to-talk, streaming replies, a persistent persona/memory, and a face-only watch UI, working end to end. See the [Linear project](https://linear.app/open-hanuman/project/ai-pet-wear-os-companion-562259cd6e45) for the current backlog and issue history. Roughly:

- **M1–M4** (server foundation, watch app, streaming/latency, persona/polish) — done.
- **M5** (battery, final visual polish, closure) — in progress, wrapping up v1.

Future versions are planned to build on this foundation — candidates under consideration include ambient/tilt-to-wake, an always-on complication face, on-device wake-word as an alternative to push-to-talk, proactive check-ins, offline fallback replies, and multiple swappable personas. None of these are committed yet; see the "Feature backlog brainstorm" document in Linear for the running list. Known rough edges are also tracked in Linear rather than duplicated here, since that list changes faster than a README should.

## A note on how this was built

Large parts of this project — the Mac server, the Wear OS client, and this README — were built with an AI coding agent (Claude) working directly against this repository, without an Android SDK or physical hardware available in its own environment. Changes to the watch app are reviewed for logical correctness and consistency but, where noted in `CODE_MAP.md`, some haven't yet been verified with a real on-device build. If you're picking up this project, `CODE_MAP.md`'s per-file history is the fastest way to understand what's solid versus what still needs a hands-on check.

## License

No license file is currently included, which by default means all rights reserved to the repository owner — add a `LICENSE` file if you want to permit reuse.
