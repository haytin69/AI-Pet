"""
OPE-190: Local terminal pipeline — mic -> STT -> LLM -> TTS -> speaker.

Records from the Mac's own mic, transcribes it, runs it through the pet
persona LLM, synthesizes the reply, and plays it out loud. Proves the whole
loop works end-to-end before any networking or watch work.

Run ON THE MAC MINI with the venv activated (all deps from OPE-186/187/188/189):
    source .venv/bin/activate
    python pipeline.py
    python pipeline.py --seconds 6   # longer recording window
    python pipeline.py --once "What's your name?"   # skip mic, test with text
    python pipeline.py --stream                      # OPE-201 sentence-streamed TTS
    python pipeline.py --stream --once "Tell me a two sentence story."
"""

import argparse
import time

import numpy as np
import sounddevice as sd
import soundfile as sf

STT_MODEL = "mlx-community/whisper-large-v3-turbo-asr-fp16"
LLM_MODEL = "mlx-community/gemma-4-e2b-it-4bit"
TTS_MODEL = "mlx-community/Kokoro-82M-4bit"
TTS_VOICE = "af_heart"

PET_SYSTEM_PROMPT = (
    "You are a small friendly AI pet living on someone's smartwatch. "
    "Keep replies short and warm — one or two sentences, like a real pet "
    "would 'say' if it could talk. Never ramble."
)


def record_clip(seconds: float, samplerate: int = 16000) -> str:
    print(f"\nRecording {seconds}s from mic in 3... 2... 1...")
    time.sleep(1)
    audio = sd.rec(int(seconds * samplerate), samplerate=samplerate, channels=1, dtype="float32")
    sd.wait()
    path = "pipeline_input.wav"
    sf.write(path, audio, samplerate)
    print("Recording done.")
    return path


def transcribe(audio_path: str, timings: dict) -> str:
    from mlx_audio.stt.generate import generate_transcription

    print("== STT ==")
    start = time.time()
    result = generate_transcription(model=STT_MODEL, audio=audio_path, output_path="pipeline_transcript", format="txt")
    timings["stt"] = time.time() - start
    text = result.text.strip()
    print(f"Heard: \"{text}\"  ({timings['stt']:.2f}s)")
    return text


def generate_reply(user_text: str, llm_state: dict, timings: dict) -> str:
    from mlx_lm import generate as lm_generate
    from mlx_lm.sample_utils import make_sampler

    print("== LLM ==")
    if "model" not in llm_state:
        load_start = time.time()
        from mlx_lm import load

        llm_state["model"], llm_state["tokenizer"] = load(LLM_MODEL)
        print(f"(LLM cold load: {time.time() - load_start:.2f}s)")

    model, tokenizer = llm_state["model"], llm_state["tokenizer"]
    messages = [
        {"role": "system", "content": PET_SYSTEM_PROMPT},
        {"role": "user", "content": user_text},
    ]
    prompt = tokenizer.apply_chat_template(messages, add_generation_prompt=True, enable_thinking=False)
    sampler = make_sampler(temp=0.7)

    start = time.time()
    reply = lm_generate(model, tokenizer, prompt=prompt, max_tokens=60, sampler=sampler, verbose=False)
    timings["llm"] = time.time() - start
    print(f"Reply: \"{reply}\"  ({timings['llm']:.2f}s)")
    return reply.strip()


def synthesize_and_play(text: str, tts_state: dict, timings: dict):
    from mlx_audio.tts.utils import load_model

    print("== TTS ==")
    if "model" not in tts_state:
        load_start = time.time()
        tts_state["model"] = load_model(TTS_MODEL)
        print(f"(TTS cold load: {time.time() - load_start:.2f}s)")

    model = tts_state["model"]
    start = time.time()
    chunks = []
    sample_rate = 24000
    first_chunk_time = None
    for result in model.generate(text=text, voice=TTS_VOICE, speed=1.0, lang_code="a"):
        if first_chunk_time is None:
            first_chunk_time = time.time() - start
        chunks.append(np.array(result.audio))
        sample_rate = getattr(result, "sample_rate", sample_rate)
    timings["tts"] = time.time() - start
    timings["tts_first_chunk"] = first_chunk_time or 0.0

    audio = np.concatenate(chunks) if chunks else np.array([])
    print(f"Synthesized {audio.shape[0] / sample_rate:.2f}s of audio in {timings['tts']:.2f}s "
          f"(first chunk: {timings['tts_first_chunk']:.2f}s)")

    print("Playing reply...")
    sd.play(audio, sample_rate)
    sd.wait()


def run_streamed(user_text: str):
    """OPE-201: drive the shared sentence-chunked streaming pipeline and play
    each sentence's audio as soon as it's ready. Uses the same code path the
    watch server uses, so this is a no-watch way to hear/measure the streaming
    latency win (first audio after the first sentence, not the whole reply)."""
    import numpy as np
    from pet_pipeline import PetModels, _tts, _sentences_from_tokens, _reply_token_stream

    print("Loading shared pipeline models...")
    models = PetModels()
    models.ensure_loaded()

    timings = {}
    t0 = time.time()
    first_audio = None
    for sentence in _sentences_from_tokens(_reply_token_stream(user_text, models, timings, t0)):
        pcm16, sr, secs = _tts(sentence, models)
        if not pcm16:
            continue
        if first_audio is None:
            first_audio = time.time() - t0
            print(f"(first audio ready in {first_audio:.2f}s — llm_first_token "
                  f"{timings.get('llm_first_token', 0):.2f}s)")
        print(f"  speaking: \"{sentence}\"")
        audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
        sd.play(audio, sr)
        sd.wait()
    print(f"  llm_total: {time.time() - t0:.2f}s, tts_total: {timings.get('tts', 0):.2f}s")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=4.0, help="mic recording length")
    parser.add_argument("--once", default=None, help="skip mic capture and use this text directly")
    parser.add_argument("--stream", action="store_true",
                        help="use the OPE-201 sentence-streamed pipeline (play per sentence)")
    args = parser.parse_args()

    timings = {}
    llm_state = {}
    tts_state = {}

    if args.once:
        user_text = args.once
        print(f"Using provided text (skipping mic): \"{user_text}\"")
    else:
        clip_path = record_clip(args.seconds)
        user_text = transcribe(clip_path, timings)
        if not user_text:
            print("Heard nothing usable — try again with a clearer/longer recording.")
            return

    if args.stream:
        run_streamed(user_text)
        return

    reply = generate_reply(user_text, llm_state, timings)
    synthesize_and_play(reply, tts_state, timings)

    total = sum(v for k, v in timings.items() if k != "tts_first_chunk")
    print(f"\n== Pipeline latency summary ==")
    for stage, elapsed in timings.items():
        print(f"  {stage}: {elapsed:.2f}s")
    print(f"  TOTAL (stt+llm+tts, excludes playback): {total:.2f}s")


if __name__ == "__main__":
    main()
