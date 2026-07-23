"""
OPE-191: Server-side VAD end-pointing with webrtcvad.

Continuously listens to the mic, detects when speech starts, and
automatically detects when it ends (a run of silence frames), instead of
relying on push-to-talk release. This is the piece that will let the watch
just stream raw audio and have the Mac decide when the utterance is "done".

webrtcvad requires 16-bit mono PCM frames of exactly 10, 20, or 30ms at
8000/16000/32000/48000 Hz. We use 16kHz/20ms frames (320 samples/frame) to
match the STT pipeline's expected sample rate.

Run ON THE MAC MINI with the venv activated:
    source .venv/bin/activate
    pip install webrtcvad
    python vad_prototype.py
    python vad_prototype.py --aggressiveness 3 --silence-ms 600
"""

import argparse
import collections
import time

import numpy as np
import sounddevice as sd
import soundfile as sf
import webrtcvad

SAMPLE_RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = int(SAMPLE_RATE * FRAME_MS / 1000)  # 320 samples


def float_to_pcm16_bytes(frame: np.ndarray) -> bytes:
    clipped = np.clip(frame, -1.0, 1.0)
    return (clipped * 32767).astype(np.int16).tobytes()


def listen_with_vad(aggressiveness: int, silence_ms: int, max_seconds: float, timeout_s: float):
    """Stream mic audio, auto-detect start/end of an utterance via VAD.

    Returns the recorded utterance as a float32 numpy array, or None if
    nothing was captured before timeout_s elapsed with no speech detected.
    """
    vad = webrtcvad.Vad(aggressiveness)
    silence_frames_needed = max(1, silence_ms // FRAME_MS)

    q = collections.deque()
    state = {"listening": False, "started": None, "silence_run": 0, "done": False}
    utterance_frames = []

    def callback(indata, frames, time_info, status):
        if status:
            print(status)
        # indata is float32, shape (frames, 1)
        frame = indata[:, 0]
        pcm = float_to_pcm16_bytes(frame)
        is_speech = vad.is_speech(pcm, SAMPLE_RATE)

        if not state["listening"]:
            if is_speech:
                state["listening"] = True
                state["started"] = time.time()
                state["silence_run"] = 0
                utterance_frames.append(frame.copy())
                print("Speech detected — recording...")
        else:
            utterance_frames.append(frame.copy())
            if is_speech:
                state["silence_run"] = 0
            else:
                state["silence_run"] += 1
                if state["silence_run"] >= silence_frames_needed:
                    state["done"] = True
            if time.time() - state["started"] > max_seconds:
                print("Max recording length reached, stopping.")
                state["done"] = True

    print(f"Listening (VAD aggressiveness={aggressiveness}, end-of-speech after {silence_ms}ms silence)...")
    print("Speak whenever you're ready. Waiting up to {}s for speech to start.".format(timeout_s))

    start_wait = time.time()
    with sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="float32",
        blocksize=FRAME_SAMPLES,
        callback=callback,
    ):
        while not state["done"]:
            time.sleep(0.02)
            if not state["listening"] and (time.time() - start_wait) > timeout_s:
                print("Timed out waiting for speech.")
                return None

    print(f"End of speech detected after {time.time() - state['started']:.2f}s of audio.")
    return np.concatenate(utterance_frames) if utterance_frames else None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--aggressiveness", type=int, default=2, choices=[0, 1, 2, 3],
                         help="0=least aggressive (more false positives), 3=most aggressive (may clip quiet speech)")
    parser.add_argument("--silence-ms", type=int, default=800, help="silence duration that ends an utterance")
    parser.add_argument("--max-seconds", type=float, default=15.0, help="hard cap on utterance length")
    parser.add_argument("--timeout", type=float, default=30.0, help="give up if no speech starts within this long")
    parser.add_argument("--out", default="vad_capture.wav")
    args = parser.parse_args()

    audio = listen_with_vad(args.aggressiveness, args.silence_ms, args.max_seconds, args.timeout)
    if audio is None:
        print("No utterance captured.")
        return

    sf.write(args.out, audio, SAMPLE_RATE)
    print(f"Saved {audio.shape[0] / SAMPLE_RATE:.2f}s of audio to {args.out}")


if __name__ == "__main__":
    main()
