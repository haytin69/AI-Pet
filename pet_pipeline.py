"""
Shared STT -> LLM -> TTS pipeline stages, used by both the terminal prototype
(pipeline.py) and the WebSocket server (server.py). Keeping this in one place
so model choices / gotchas (mlx-audio version pin, enable_thinking=False,
phonemizer-fork, etc. — see CODE_MAP.md) only need to be fixed once.
"""

import os
import re
import tempfile
import time
from datetime import date

import numpy as np

from text_sanitizer import sanitize_for_tts, PET_SYSTEM_PROMPT_RULE

STT_MODEL = "mlx-community/whisper-large-v3-turbo-asr-fp16"
LLM_MODEL = "mlx-community/gemma-4-e2b-it-4bit"
TTS_MODEL = "mlx-community/Kokoro-82M-4bit"
TTS_VOICE = "af_heart"
SAMPLE_RATE = 16000  # STT/VAD input rate

# OPE-218: soul.md dropped the old "1-2 sentences, never more than 3" cap in
# favor of a talkative/rambly persona, so the old max_tokens=60 (~45 words)
# would truncate replies mid-thought. Raised to give the LLM room to actually
# ramble; still bounded so a reply can't run away forever.
# OPE-219: raised further (200 -> 5000) at the owner's request to remove any
# risk of a long reply getting cut off. This is a ceiling, not a target —
# gemma-4-e2b-it-4bit still stops at a natural EOS most of the time — but a
# reply that actually runs long will take noticeably more end-to-end time
# (LLM generation + per-sentence Kokoro TTS along the way).
PET_MAX_REPLY_TOKENS = 5000

# Max messages (user+assistant, so ~N/2 turns) of in-session rolling history
# kept per connection (OPE-217) — caps context fed to the small on-device LLM.
MAX_HISTORY_MESSAGES = 12

# Cap on injected memory.md size (OPE-216 implementation notes) — large
# memory files eat context budget and slow every request.
MEMORY_MAX_CHARS = 2000

_PERSONA_DIR = os.path.dirname(os.path.abspath(__file__))

_FALLBACK_PERSONA = (
    "You are a small friendly AI pet living on someone's smartwatch. "
    "Keep replies short and warm — one or two sentences, like a real pet "
    "would 'say' if it could talk. Never ramble."
)


def _load_soul() -> str:
    """OPE-215/OPE-213: load soul.md as the base persona. Falls back to a
    minimal built-in persona if the file is missing so the pet still works."""
    path = os.path.join(_PERSONA_DIR, "soul.md")
    try:
        with open(path, "r") as f:
            text = f.read().strip()
        return text or _FALLBACK_PERSONA
    except FileNotFoundError:
        return _FALLBACK_PERSONA


def _load_memory() -> str:
    """OPE-216/OPE-214: load memory.md as durable cross-session context.

    The "Implementation notes" section (below the final `---`) is dev
    documentation, not real memory about the owner — it's stripped so it
    never reaches the LLM. Truncated to MEMORY_MAX_CHARS per the file's own
    rotation-strategy note."""
    path = os.path.join(_PERSONA_DIR, "memory.md")
    try:
        with open(path, "r") as f:
            text = f.read()
    except FileNotFoundError:
        return ""
    text = text.split("\n---\n")[0].strip()
    if len(text) > MEMORY_MAX_CHARS:
        text = text[:MEMORY_MAX_CHARS].rsplit("\n", 1)[0] + "\n…(truncated)"
    return text


def _build_system_prompt() -> str:
    parts = [p for p in (_load_soul(), _load_memory()) if p]
    parts.append(PET_SYSTEM_PROMPT_RULE)
    return "\n\n".join(parts)


# Loaded once at import time (i.e. server startup) — OPE-215/OPE-216's
# original "injection point" note assumed file changes only ever came from
# manual edits, which really did need a restart to pick up. OPE-222 adds an
# automated writer (maybe_update_memory/refresh_system_prompt below) that
# runs during normal use, so this is no longer a true constant — it's
# reassigned in-place by refresh_system_prompt() after each memory update.
PET_SYSTEM_PROMPT = _build_system_prompt()


def refresh_system_prompt() -> None:
    """Rebuild PET_SYSTEM_PROMPT from the current soul.md + memory.md
    contents. Called by maybe_update_memory() after appending a new note, so
    the *current* server process picks it up for the next conversation —
    without this, an auto-written memory would only take effect after a
    manual server restart, same as a hand-edited one."""
    global PET_SYSTEM_PROMPT
    PET_SYSTEM_PROMPT = _build_system_prompt()


def trim_history(history: list[dict]) -> list[dict]:
    """Keep only the most recent MAX_HISTORY_MESSAGES entries (OPE-217)."""
    if history is None:
        return []
    return history[-MAX_HISTORY_MESSAGES:]


class PetModels:
    """Lazily-loaded, process-wide model instances so a long-running server
    only pays model load cost once (not per connection/request)."""

    def __init__(self):
        self._stt_loaded = False
        self.llm_model = None
        self.llm_tokenizer = None
        self.tts_model = None

    def ensure_loaded(self):
        print("Loading models (this happens once at server startup)...")

        t0 = time.time()
        from mlx_lm import load as lm_load

        self.llm_model, self.llm_tokenizer = lm_load(LLM_MODEL)
        print(f"  LLM loaded in {time.time() - t0:.2f}s")

        t0 = time.time()
        from mlx_audio.tts.utils import load_model as tts_load_model

        self.tts_model = tts_load_model(TTS_MODEL)
        print(f"  TTS loaded in {time.time() - t0:.2f}s")

        # mlx-audio's STT loads its model lazily inside generate_transcription
        # and there's no separate load_model() for it in this version, so we
        # do a throwaway 0.1s-silence transcription here to force the
        # download/load to happen now instead of on the first real request.
        t0 = time.time()
        from mlx_audio.stt.generate import generate_transcription

        silence = np.zeros(1600, dtype=np.float32)  # 0.1s at 16kHz
        import soundfile as sf

        sf.write("_warmup.wav", silence, SAMPLE_RATE)
        generate_transcription(model=STT_MODEL, audio="_warmup.wav", output_path="_warmup_out", format="txt")
        self._stt_loaded = True
        print(f"  STT warmed up in {time.time() - t0:.2f}s")


# --- memory.md write-back (OPE-222) ---------------------------------------

MEMORY_PATH = os.path.join(_PERSONA_DIR, "memory.md")
_MEMORY_SECTION_MARKER = "## Recent notable mentions"
_MEMORY_SECTION_BOUNDARY = re.compile(r"\n##\s|\n---\n")

# Cap on how many "recent notable mentions" lines memory.md carries (OPE-216
# implementation notes' rotation strategy) — oldest dropped first once full.
MAX_MEMORY_MENTIONS = 15

# Kept short and cheap: this runs once per conversation (on "bye"), not per
# turn, but it's still one extra blocking LLM call on the server's
# event-loop thread (same architecture constraint as OPE-221) — small
# max_tokens keeps that stretch brief regardless of how long the
# conversation it's summarizing was.
MEMORY_EXTRACT_MAX_TOKENS = 60

MEMORY_EXTRACT_SYSTEM_PROMPT = (
    "You are a memory-extraction step for a voice AI pet, not the pet "
    "itself. You will be shown a transcript of a conversation between the "
    "pet and its owner. Respond with exactly ONE short, compact, factual "
    "sentence worth remembering about the owner for future conversations "
    "(preferences, recurring topics, life events, names, plans) — third "
    "person, plain text, at most about 15 words. If nothing new or "
    "notable came up, respond with exactly: NONE. No commentary, no "
    "quotes, no explanation — only the fact, or NONE."
)


def _extract_memory_note(history: list[dict], models: PetModels) -> str | None:
    """Ask the LLM for one compact fact worth remembering from `history`
    (a just-finished conversation), or None if nothing notable came up or
    history is empty. Never raises — any failure here is treated as
    "nothing to save" by the caller, since this must never be allowed to
    break the reply pipeline it runs alongside."""
    if not history:
        return None

    from mlx_lm import generate as lm_generate
    from mlx_lm.sample_utils import make_sampler

    transcript = "\n".join(f"{m['role']}: {m['content']}" for m in history)
    messages = [
        {"role": "system", "content": MEMORY_EXTRACT_SYSTEM_PROMPT},
        {"role": "user", "content": transcript},
    ]
    prompt = models.llm_tokenizer.apply_chat_template(
        messages, add_generation_prompt=True, enable_thinking=False
    )
    # Low temperature — this is a factual-extraction step, not a creative
    # reply, so it should be as deterministic/literal as practical.
    sampler = make_sampler(temp=0.3)
    result = lm_generate(
        models.llm_model, models.llm_tokenizer, prompt=prompt,
        max_tokens=MEMORY_EXTRACT_MAX_TOKENS, sampler=sampler, verbose=False,
    )

    note = " ".join(result.strip().split())  # collapse internal whitespace/newlines
    note = note.strip("\"'")
    if not note or note.upper().startswith("NONE"):
        return None
    return note


def _append_memory_note(note: str) -> None:
    """Append `note` as a new bullet under memory.md's
    "## Recent notable mentions" section, capped at MAX_MEMORY_MENTIONS
    lines (oldest dropped first). Writes atomically (temp file in the same
    directory + os.replace) so a crash mid-write can never leave memory.md
    truncated/corrupted — os.replace is atomic on the same filesystem.

    Silently does nothing if memory.md or the section marker is missing,
    rather than guessing where to insert a new section — this is meant to
    update an existing, hand-authored file structure, not invent one.
    """
    try:
        with open(MEMORY_PATH, "r") as f:
            text = f.read()
    except FileNotFoundError:
        return

    marker_idx = text.find(_MEMORY_SECTION_MARKER)
    if marker_idx == -1:
        return

    section_start = marker_idx + len(_MEMORY_SECTION_MARKER)
    rest = text[section_start:]
    boundary = _MEMORY_SECTION_BOUNDARY.search(rest)
    section_end = section_start + (boundary.start() if boundary else len(rest))

    existing_lines = [
        line.strip() for line in text[section_start:section_end].splitlines()
        if line.strip().startswith("-")
    ]
    new_line = f"- ({date.today().isoformat()}) {note}"
    lines = (existing_lines + [new_line])[-MAX_MEMORY_MENTIONS:]

    new_section = "\n\n" + "\n".join(lines) + "\n"
    new_text = text[:section_start] + new_section + text[section_end:]

    # Temp file must live in the *same* directory as MEMORY_PATH, not just
    # _PERSONA_DIR (which happens to be equal in production, but os.replace
    # requires same-filesystem to be atomic — hardcoding _PERSONA_DIR here
    # would silently break if MEMORY_PATH ever pointed elsewhere, e.g. in
    # tests).
    fd, tmp_path = tempfile.mkstemp(
        dir=os.path.dirname(MEMORY_PATH) or ".", prefix=".memory_", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w") as f:
            f.write(new_text)
        os.replace(tmp_path, MEMORY_PATH)
    except BaseException:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def maybe_update_memory(history: list[dict], models: PetModels) -> None:
    """Best-effort: extract a memory-worthy fact from a just-finished
    conversation (`history`, including the final turn, before the caller
    clears it) and append it to memory.md, then reload PET_SYSTEM_PROMPT so
    this server process sees it on the next conversation. Called from
    server.py right when the owner says "bye" (OPE-217's conversation-end
    signal). Never raises — a failure here (model hiccup, disk issue, odd
    file state) should not take down the reply pipeline it runs alongside,
    it should just mean nothing got remembered this time."""
    try:
        note = _extract_memory_note(history, models)
        if not note:
            return
        _append_memory_note(note)
        refresh_system_prompt()
        print(f"  memory: appended note — {note!r}")
    except Exception as e:
        print(f"  WARNING: memory update failed (not fatal): {e!r}")


def transcribe(audio: np.ndarray, timings: dict) -> str:
    import soundfile as sf
    from mlx_audio.stt.generate import generate_transcription

    start = time.time()
    sf.write("_request_audio.wav", audio, SAMPLE_RATE)
    result = generate_transcription(
        model=STT_MODEL, audio="_request_audio.wav", output_path="_request_transcript", format="txt"
    )
    timings["stt"] = time.time() - start
    return result.text.strip()


def generate_reply(user_text: str, models: PetModels, timings: dict, history: list[dict] | None = None) -> str:
    from mlx_lm import generate as lm_generate
    from mlx_lm.sample_utils import make_sampler

    start = time.time()
    messages = [{"role": "system", "content": PET_SYSTEM_PROMPT}]
    messages.extend(history or [])
    messages.append({"role": "user", "content": user_text})
    prompt = models.llm_tokenizer.apply_chat_template(
        messages, add_generation_prompt=True, enable_thinking=False
    )
    sampler = make_sampler(temp=0.7)
    reply = lm_generate(
        models.llm_model, models.llm_tokenizer, prompt=prompt, max_tokens=PET_MAX_REPLY_TOKENS, sampler=sampler,
        verbose=False
    )
    timings["llm"] = time.time() - start
    return reply.strip()


class TtsSynthesisError(RuntimeError):
    """Raised by `_tts()` when Kokoro synthesis fails even after in-place retries."""


def _tts_once(text: str, models: PetModels) -> tuple[bytes, int]:
    chunks = []
    sample_rate = 24000
    for result in models.tts_model.generate(text=text, voice=TTS_VOICE, speed=1.0, lang_code="a"):
        chunks.append(np.array(result.audio))
        sample_rate = getattr(result, "sample_rate", sample_rate)

    audio = np.concatenate(chunks) if chunks else np.array([], dtype=np.float32)
    pcm16 = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
    return pcm16.tobytes(), sample_rate


def _tts(text: str, models: PetModels, max_retries: int = 2) -> tuple[bytes, int, float]:
    """Core Kokoro synth of a piece of already-final text.

    Emojis/pictographs are stripped here (OPE-209) so *every* path to Kokoro is
    covered — the full-reply `synthesize()` call and the per-sentence streaming
    path (OPE-201) alike, since both funnel through here.

    Returns (pcm16_bytes, sample_rate, seconds_elapsed). pcm16_bytes may be
    empty (b"") if the text sanitizes to nothing (e.g. an emoji-only sentence).

    Raises TtsSynthesisError if Kokoro can't synthesize this text even after
    retries — see the note below on why that happens and why retrying helps.
    """
    text = sanitize_for_tts(text)
    start = time.time()
    if not text:
        return b"", 24000, time.time() - start

    attempt_text = text
    last_err = None
    for attempt in range(max_retries + 1):
        try:
            pcm16, sample_rate = _tts_once(attempt_text, models)
            return pcm16, sample_rate, time.time() - start
        except ValueError as e:
            # Known upstream quirk in the pinned mlx-audio==0.4.4 Kokoro
            # vocoder: SineGen._f02sine() downsamples then upsamples the phase
            # via interpolate() (istftnet.py ~L568-578), and for certain input
            # lengths that round trip isn't exactly invertible — the harmonic
            # branch and the noise branch end up a handful of samples apart,
            # raising "[broadcast_shapes] Shapes (...) cannot be broadcast"
            # from mx.random.normal(sine_waves.shape) at istftnet.py:620. It's
            # deterministic for a given exact text (same phoneme/frame count
            # every time), so retrying identical text fails identically —
            # nudge the text (trailing space) to shift the frame count off the
            # bad length before retrying.
            if "broadcast" not in str(e).lower() or attempt == max_retries:
                raise TtsSynthesisError(f"Kokoro synthesis failed for {text!r}: {e}") from e
            last_err = e
            attempt_text = attempt_text + " "
    raise TtsSynthesisError(f"Kokoro synthesis failed for {text!r}: {last_err}")


def synthesize(text: str, models: PetModels, timings: dict):
    """Returns (audio_int16_bytes, sample_rate). Non-streaming full-reply synth.

    Falls back to silence (rather than raising) if Kokoro can't synthesize this
    text even after `_tts()`'s internal retries — a full crash is worse than a
    quiet reply for a caller not set up to merge/retry sentence-by-sentence."""
    try:
        pcm16, sample_rate, secs = _tts(text, models)
    except TtsSynthesisError as e:
        print(f"  WARNING: {e} — returning silence")
        pcm16, sample_rate, secs = b"", 24000, 0.0
    timings["tts"] = secs
    return pcm16, sample_rate


# --- Sentence chunking (OPE-201) -----------------------------------------

# A sentence boundary is terminal punctuation (. ! ? …, possibly repeated and
# with trailing quotes/brackets) followed by whitespace, OR a newline. Requiring
# trailing whitespace before splitting means we don't cut "3.14" or "Mr." the
# instant the dot streams in — the split only fires once the following space
# (i.e. the start of the next word) has arrived. The final sentence, which has
# no trailing space, is flushed when the token stream ends.
_SENTENCE_BOUNDARY = re.compile(r'[.!?…]+["\'\)\]]*\s|\n+')

# OPE-221: server.py's stream_reply() runs the pipeline directly on the
# event-loop thread (OPE-211/212), so the loop only gets a chance to answer
# the client's websocket ping (and avoid a ping-timeout disconnect) at an
# `await` point *between* yielded chunks. Without a cap, a long unbroken
# stretch of LLM output with no sentence-ending punctuation — more likely
# now that soul.md (OPE-218) encourages rambling and PET_MAX_REPLY_TOKENS
# (OPE-219) is 5000 — could block well past the client's 20s ping interval.
# This caps how many pieces (~tokens, when fed a real LLM token stream) can
# accumulate before _sentences_from_tokens forces a split at the last word
# boundary even without punctuation, guaranteeing a TTS-able chunk (and thus
# an `await websocket.send_bytes(...)`) at least this often. Conservative
# default — tune down further if OPE-203 latency instrumentation shows this
# still isn't frequent enough on-device.
MAX_TOKENS_PER_SENTENCE_CHUNK = 40


def _force_split_point(buffer: str) -> int | None:
    """Find the last whitespace in `buffer` to split on when a chunk cap is
    hit without hitting a real sentence boundary — so a forced split still
    lands between words, not mid-word. Returns None if there's no whitespace
    to split on yet (e.g. one very long unbroken word so far); the caller
    should just keep accumulating until one appears."""
    idx = buffer.rfind(" ")
    if idx <= 0:
        return None
    return idx + 1  # keep the space with the piece before it


def _sentences_from_tokens(token_iter, max_pieces_per_chunk: int | None = None):
    """Consume an iterator of incremental text pieces (LLM tokens) and yield
    complete sentences as soon as each boundary is seen; yield the trailing
    remainder when the stream ends.

    `max_pieces_per_chunk` (OPE-221): if set, forces a split at the last word
    boundary once this many pieces have accumulated since the last yield,
    even without terminal punctuation — see the constant's comment above for
    why. `None` (the default) preserves the original OPE-201 behavior of
    only ever splitting on real sentence boundaries."""
    buffer = ""
    pieces_since_flush = 0
    for piece in token_iter:
        buffer += piece
        pieces_since_flush += 1
        while True:
            m = _SENTENCE_BOUNDARY.search(buffer)
            if not m:
                break
            cut = m.end()
            sentence = buffer[:cut].strip()
            buffer = buffer[cut:].lstrip()
            pieces_since_flush = 0
            if sentence:
                yield sentence
        if max_pieces_per_chunk and pieces_since_flush >= max_pieces_per_chunk:
            split = _force_split_point(buffer)
            if split is not None:
                sentence = buffer[:split].strip()
                buffer = buffer[split:].lstrip()
                pieces_since_flush = 0
                if sentence:
                    yield sentence
    tail = buffer.strip()
    if tail:
        yield tail


def run_pipeline(
    audio: np.ndarray, models: PetModels, history: list[dict] | None = None
) -> tuple[str, str, bytes, int, dict]:
    """Full STT -> LLM -> TTS pass (non-streaming, whole reply at once).

    `history` (OPE-217) is the prior turns of the current conversation (list of
    {"role", "content"} dicts, oldest first) — passed through to the LLM ahead
    of this turn's user message; the caller owns appending this turn to it and
    resetting it (e.g. when the owner says "bye").

    Returns (heard_text, reply_text, pcm16_bytes, sample_rate, timings). Kept for
    callers that want the complete reply in one shot; the streaming server uses
    run_pipeline_stream instead.
    """
    timings = {}
    heard = transcribe(audio, timings)
    if not heard:
        return heard, "", b"", 24000, timings
    reply = generate_reply(heard, models, timings, history=history)
    audio_bytes, sample_rate = synthesize(reply, models, timings)
    return heard, reply, audio_bytes, sample_rate, timings


def _reply_token_stream(user_text: str, models: PetModels, timings: dict, t0: float, history: list[dict] | None = None):
    """Yield incremental reply text pieces from the LLM, recording the
    time-to-first-token into `timings` as a side effect. `history` (OPE-217)
    is the prior turns of the current conversation, inserted ahead of this
    turn's user message."""
    from mlx_lm import stream_generate
    from mlx_lm.sample_utils import make_sampler

    messages = [{"role": "system", "content": PET_SYSTEM_PROMPT}]
    messages.extend(history or [])
    messages.append({"role": "user", "content": user_text})
    prompt = models.llm_tokenizer.apply_chat_template(
        messages, add_generation_prompt=True, enable_thinking=False
    )
    sampler = make_sampler(temp=0.7)

    first = False
    for resp in stream_generate(
        models.llm_model, models.llm_tokenizer, prompt=prompt, max_tokens=PET_MAX_REPLY_TOKENS, sampler=sampler
    ):
        if not first and resp.text.strip():
            timings["llm_first_token"] = time.time() - t0
            first = True
        yield resp.text


def run_pipeline_stream(audio: np.ndarray, models: PetModels, history: list[dict] | None = None):
    """Streaming STT -> LLM -> (sentence-chunked) TTS pass (OPE-201).

    A generator that yields events, letting the caller push audio out the moment
    each sentence is ready instead of after the whole reply:

        ("heard",   heard_text)
        ("segment", {"sentence": str, "pcm16": bytes, "sample_rate": int})  # 0+ of these
        ("done",    {"reply": str, "timings": dict})

    `history` (OPE-217) is the prior turns of the current conversation (list of
    {"role", "content"} dicts, oldest first) — inserted between the system
    prompt and this turn's user message so the pet can hold a multi-turn
    conversation instead of treating every utterance in isolation. The caller
    owns the history list: append this turn's (heard, reply) to it afterward,
    keep it trimmed (see `trim_history`), and clear it when the owner says
    goodbye — this function never mutates it.

    The LLM is streamed token-by-token; tokens are buffered into sentences, and
    each sentence is synthesized as soon as it completes while the LLM keeps
    generating the next one. `timings` reports llm_first_token, first_audio (the
    key metric — time until the first audio can start playing), llm_total, and
    tts (summed synth time). Segments whose text sanitizes to empty are skipped
    so no stray empty frame is emitted (empty frame = end-of-reply on the wire).
    """
    timings: dict = {}
    heard = transcribe(audio, timings)
    yield ("heard", heard)
    if not heard:
        yield ("done", {"reply": "", "timings": timings})
        return

    t0 = time.time()
    tts_total = 0.0
    reply_parts = []
    # Text still waiting to be spoken: normally just the current sentence, but
    # if Kokoro can't synthesize a sentence even after _tts()'s retries (see
    # the Kokoro rounding-quirk note on TtsSynthesisError), it's carried over
    # and merged with the next sentence instead of being dropped — merging
    # changes the phoneme/frame count enough to dodge that specific bad
    # length, so the user still hears the full reply instead of a gap.
    pending = ""

    for sentence in _sentences_from_tokens(
        _reply_token_stream(heard, models, timings, t0, history=history),
        max_pieces_per_chunk=MAX_TOKENS_PER_SENTENCE_CHUNK,
    ):
        reply_parts.append(sentence)
        to_speak = f"{pending} {sentence}".strip() if pending else sentence
        try:
            pcm16, sample_rate, secs = _tts(to_speak, models)
        except TtsSynthesisError as e:
            print(f"  WARNING: {e} — merging into next sentence and retrying")
            pending = to_speak
            continue
        pending = ""
        tts_total += secs
        if not pcm16:
            continue
        if "first_audio" not in timings:
            timings["first_audio"] = time.time() - t0
        yield ("segment", {"sentence": to_speak, "pcm16": pcm16, "sample_rate": sample_rate})

    if pending:
        # The reply ended on a sentence that failed to synthesize (no later
        # sentence to merge it into) — one last retry, and if Kokoro still
        # can't do it, drop just this trailing fragment rather than crash.
        try:
            pcm16, sample_rate, secs = _tts(pending, models)
            tts_total += secs
            if pcm16:
                if "first_audio" not in timings:
                    timings["first_audio"] = time.time() - t0
                yield ("segment", {"sentence": pending, "pcm16": pcm16, "sample_rate": sample_rate})
        except TtsSynthesisError as e:
            print(f"  WARNING: {e} — dropping final unsynthesizable fragment: {pending!r}")

    timings["llm_total"] = time.time() - t0
    timings["tts"] = tts_total
    yield ("done", {"reply": " ".join(reply_parts).strip(), "timings": timings})
