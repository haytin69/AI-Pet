"""
OPE-188: Prototype LLM — serve mlx-community/gemma-4-e2b-it-4bit via mlx-lm
and benchmark time-to-first-token + tokens/sec on the Mac mini M4 Pro.

Run ON THE MAC MINI with the venv from setup_env.sh activated:
    source .venv/bin/activate
    python llm_prototype.py
    python llm_prototype.py --prompt "Say hello in five words." --max-tokens 30
"""

import argparse
import time

from mlx_lm import load, generate
from mlx_lm.sample_utils import make_sampler

MODEL = "mlx-community/gemma-4-e2b-it-4bit"

PET_SYSTEM_PROMPT = (
    "You are a small friendly AI pet living on someone's smartwatch. "
    "Keep replies short and warm — one or two sentences, like a real pet "
    "would 'say' if it could talk. Never ramble."
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--prompt", default="Hey buddy, how's it going?")
    parser.add_argument("--max-tokens", type=int, default=60)
    args = parser.parse_args()

    print(f"== Loading {MODEL} ==")
    load_start = time.time()
    model, tokenizer = load(MODEL)
    load_elapsed = time.time() - load_start
    print(f"Model load time: {load_elapsed:.2f}s\n")

    messages = [
        {"role": "system", "content": PET_SYSTEM_PROMPT},
        {"role": "user", "content": args.prompt},
    ]
    # Gemma 4 is a reasoning model that emits a <|channel>thought...<channel|>
    # block before its real answer. For a low-latency voice pet we don't want
    # to pay for/parse chain-of-thought, so disable it explicitly.
    prompt = tokenizer.apply_chat_template(
        messages, add_generation_prompt=True, enable_thinking=False
    )

    sampler = make_sampler(temp=0.7)

    print(f"== Generating (max {args.max_tokens} tokens) ==")
    print(f"Prompt: {args.prompt}\n")

    gen_start = time.time()
    text = generate(
        model,
        tokenizer,
        prompt=prompt,
        max_tokens=args.max_tokens,
        sampler=sampler,
        verbose=True,
    )
    gen_elapsed = time.time() - gen_start

    print(f"\n== Result ==")
    print(f"Reply: {text}")
    print(f"Generation wall-clock time: {gen_elapsed:.2f}s")
    print("(tokens/sec and prompt-eval stats printed above via verbose=True)")


if __name__ == "__main__":
    main()
