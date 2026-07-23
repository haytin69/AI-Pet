"""
OPE-189: Prototype TTS — synthesize speech with Kokoro-82M via mlx-audio.

Run ON THE MAC MINI with the venv from setup_env.sh activated. Kokoro needs
the `misaki` text-processing package:
    source .venv/bin/activate
    pip install misaki
    python tts_prototype.py
    python tts_prototype.py --text "Woof! I'm so happy to see you." --voice af_heart
"""

import argparse
import time

import numpy as np
import soundfile as sf

MODEL = "mlx-community/Kokoro-82M-4bit"

# American English female — warm, friendly default candidate for the pet voice.
# Other candidates to try: af_bella, af_nova, am_adam, am_echo (see mlx-audio README).
DEFAULT_VOICE = "af_heart"
DEFAULT_TEXT = "Woof! I'm so happy to see you. Did you have a good day?"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--text", default=DEFAULT_TEXT)
    parser.add_argument("--voice", default=DEFAULT_VOICE)
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--lang-code", default="a", help="a=American English, b=British English")
    parser.add_argument("--out", default="tts_output.wav")
    args = parser.parse_args()

    from mlx_audio.tts.utils import load_model

    print(f"== Loading {MODEL} ==")
    load_start = time.time()
    model = load_model(MODEL)
    load_elapsed = time.time() - load_start
    print(f"Model load time: {load_elapsed:.2f}s\n")

    print(f"== Synthesizing: \"{args.text}\" (voice={args.voice}) ==")
    gen_start = time.time()
    first_chunk_time = None
    chunks = []
    sample_rate = None

    for i, result in enumerate(
        model.generate(
            text=args.text,
            voice=args.voice,
            speed=args.speed,
            lang_code=args.lang_code,
        )
    ):
        if first_chunk_time is None:
            first_chunk_time = time.time() - gen_start
            print(f"First audio chunk latency: {first_chunk_time:.3f}s")
        audio = np.array(result.audio)
        chunks.append(audio)
        sample_rate = getattr(result, "sample_rate", 24000)
        print(f"  chunk {i}: {audio.shape[0]} samples")

    total_elapsed = time.time() - gen_start
    full_audio = np.concatenate(chunks) if chunks else np.array([])
    duration_s = full_audio.shape[0] / sample_rate if sample_rate else 0

    sf.write(args.out, full_audio, sample_rate or 24000)

    print(f"\n== Result ==")
    print(f"Total synthesis time: {total_elapsed:.2f}s")
    print(f"Output audio duration: {duration_s:.2f}s")
    print(f"Real-time factor: {total_elapsed / duration_s:.3f}x (lower is better; <1.0 = faster than real-time)")
    print(f"Saved to: {args.out}")


if __name__ == "__main__":
    main()
