"""
OPE-186: Quick benchmark to confirm Apple Silicon acceleration is working
for mlx-lm and mlx-audio on the Mac mini.

Run ON THE MAC MINI after activating the venv from setup_env.sh:
    source .venv/bin/activate
    python benchmark_mlx.py
"""

import time

import mlx.core as mx


def check_mlx_device():
    print("== MLX device check ==")
    print(f"Default device: {mx.default_device()}")
    a = mx.random.normal((4096, 4096))
    b = mx.random.normal((4096, 4096))

    start = time.time()
    for _ in range(10):
        c = a @ b
        mx.eval(c)
    elapsed = time.time() - start
    print(f"10x 4096x4096 matmul: {elapsed:.3f}s ({elapsed / 10 * 1000:.1f}ms/iter)")
    print("If this ran in well under a second total, GPU acceleration is working.\n")


def check_mlx_lm():
    print("== mlx-lm smoke test (skipped: requires model download) ==")
    print("To test manually once ready:")
    print('  python -m mlx_lm.generate --model Qwen/Qwen2.5-3B-Instruct-4bit \\')
    print('    --prompt "Say hello in five words." --max-tokens 30')
    print()


def check_mlx_audio():
    print("== mlx-audio smoke test (skipped: requires model download) ==")
    print("To test manually once ready:")
    print('  python -m mlx_audio.tts.generate --text "Hello, I am your pet." \\')
    print('    --model mlx-community/Kokoro-82M-4bit')
    print()


if __name__ == "__main__":
    check_mlx_device()
    check_mlx_lm()
    check_mlx_audio()
