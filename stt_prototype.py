"""
OPE-187: Prototype STT — transcribe a short clip with mlx-audio (Whisper).

Run ON THE MAC MINI with the venv from setup_env.sh activated (mlx-audio==0.4.4
pinned due to a circular-import bug in 0.4.5):
    source .venv/bin/activate
    python stt_prototype.py path/to/clip.wav
    python stt_prototype.py path/to/clip.mp3            # mp3 auto-converted
    python stt_prototype.py path/to/long.mp3 --seconds 5 --start 10  # trim a slice

If no path is given, records ~4s from the Mac's mic instead.
"""

import argparse
import time

import soundfile as sf


def record_clip(path: str, seconds: float = 4.0, samplerate: int = 16000):
    import sounddevice as sd

    print(f"Recording {seconds}s from default mic in 3... 2... 1...")
    time.sleep(1)
    audio = sd.rec(int(seconds * samplerate), samplerate=samplerate, channels=1, dtype="float32")
    sd.wait()
    sf.write(path, audio, samplerate)
    print(f"Saved recording to {path}")


def prepare_clip(src_path: str, seconds: float, start: float) -> str:
    """Load any audio file, trim a slice, downmix to mono, write a 16kHz wav."""
    try:
        data, samplerate = sf.read(src_path, always_2d=True)
    except Exception:
        # soundfile can't read mp3 directly on some platforms; fall back to pydub
        from pydub import AudioSegment

        seg = AudioSegment.from_file(src_path)
        seg = seg.set_channels(1).set_frame_rate(16000)
        start_ms = int(start * 1000)
        end_ms = int((start + seconds) * 1000)
        seg = seg[start_ms:end_ms]
        out_path = "trimmed_clip.wav"
        seg.export(out_path, format="wav")
        return out_path

    mono = data.mean(axis=1)
    start_i = int(start * samplerate)
    end_i = int((start + seconds) * samplerate)
    slice_ = mono[start_i:end_i]

    if slice_.size == 0:
        raise ValueError(f"Trimmed slice is empty — file may be shorter than start+seconds ({start}+{seconds}s)")

    out_path = "trimmed_clip.wav"
    sf.write(out_path, slice_, samplerate)
    return out_path


def transcribe(path: str):
    from mlx_audio.stt.generate import generate_transcription

    print(f"== Transcribing {path} with mlx-audio (Whisper) ==")
    start = time.time()
    result = generate_transcription(
        model="mlx-community/whisper-large-v3-turbo-asr-fp16",
        audio=path,
        output_path="transcript",
        format="txt",
        verbose=True,
    )
    elapsed = time.time() - start
    print(f"\nTotal wall-clock latency: {elapsed:.2f}s")
    print(f"Text: {result.text}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("audio_path", nargs="?", default=None, help="wav/mp3 file; omit to record from mic")
    parser.add_argument("--seconds", type=float, default=5.0, help="length of slice to take (default 5s)")
    parser.add_argument("--start", type=float, default=0.0, help="start offset in seconds (default 0)")
    args = parser.parse_args()

    if args.audio_path is None:
        clip_path = "test_clip.wav"
        record_clip(clip_path)
    else:
        clip_path = prepare_clip(args.audio_path, args.seconds, args.start)
        print(f"Prepared {args.seconds}s slice starting at {args.start}s -> {clip_path}")

    transcribe(clip_path)
