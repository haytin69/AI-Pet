"""
OPE-210: utterance buffering + end-of-utterance detection for server.py's
`/ws/audio` handler, factored out into a plain class with no
fastapi/webrtcvad/uvicorn/asyncio imports so it's unit-testable without any
of those installed (see test_utterance_collector.py, which uses a fake VAD).

Two ways an utterance can finish:
  - Natural silence: `silence_frames_needed` consecutive non-speech frames
    after speech was detected, or `max_utterance_s` elapses — the original
    VAD-only design (see vad_prototype.py / OPE-191), useful if a client ever
    streams continuously with natural pauses.
  - Explicit signal: the caller feeds an empty chunk (`feed(b"", ...)`) —
    needed for push-to-talk clients (the current Wear OS app) that simply
    stop sending anything at all on button release. VAD-based silence
    detection can never fire on its own in that case, since no more frames
    ever arrive for the collector to check for silence in — before this fix
    the server would just block forever waiting for bytes that never come,
    and no reply was ever sent. See PetWebSocketClient.kt's
    `sendEndOfUtterance()` / MainActivity's `handlePressEnd()` for the client
    half of this fix — it sends an empty binary WebSocket frame on release,
    mirroring the empty-frame-as-marker convention server.py already uses in
    the other direction (empty frame = end-of-reply).
"""

import time
from typing import Callable, List, Optional


class UtteranceCollector:
    """One instance per WebSocket connection. Feed it raw PCM16 chunks (plus
    an empty chunk as an explicit end-of-utterance signal) as they arrive;
    it tells you when a complete utterance is ready to run through the
    pipeline."""

    def __init__(
        self,
        vad,
        frame_bytes: int,
        silence_frames_needed: int,
        max_utterance_s: float,
        now_fn: Callable[[], float] = time.time,
        min_speech_frames: int = 1,
    ):
        self.vad = vad
        self.frame_bytes = frame_bytes
        self.silence_frames_needed = silence_frames_needed
        self.max_utterance_s = max_utterance_s
        self.now_fn = now_fn
        # OPE-236: a single VAD-positive frame is enough to flip `listening`
        # True (see feed() below) — fine for genuine speech, but a mic pop,
        # breath, or ambient hum can trip that same one-frame threshold and
        # capture what's otherwise a near-silent buffer for the rest of the
        # press. Whisper hallucinates stock phrases ("Thank you.") on that
        # kind of near-silent audio rather than returning nothing, so a
        # single false-positive frame used to produce a full, wrong reply.
        # Requiring `min_speech_frames` *total* VAD-positive frames (not
        # necessarily consecutive — see feed()) before an utterance counts
        # as real closes that off at the source, before it ever reaches STT.
        # Default of 1 preserves the original single-frame-triggers
        # behavior (and every existing test in test_utterance_collector.py)
        # — server.py explicitly passes a higher value.
        self.min_speech_frames = max(1, min_speech_frames)

        self.byte_buffer = b""
        self.frames: List[bytes] = []
        self.listening = False
        self.silence_run = 0
        self.speech_frame_count = 0
        self.utterance_start: Optional[float] = None
        # OPE-203: unlike `utterance_start`, this survives `_reset()` — it's
        # the speech-start timestamp of the utterance that was *just*
        # completed by the last `feed()` call that returned non-empty bytes,
        # so callers (server.py) can log "network in"/capture duration right
        # after getting their result, without needing to have snapshotted
        # `utterance_start` themselves before the reset wiped it. `None` if
        # the last completed utterance never actually detected speech (e.g.
        # an explicit end-of-utterance signal with nothing captured).
        self.last_utterance_start: Optional[float] = None

    def _reset(self):
        self.byte_buffer = b""
        self.frames = []
        self.listening = False
        self.silence_run = 0
        self.speech_frame_count = 0
        self.utterance_start = None

    def feed(self, chunk: bytes, sample_rate: int) -> Optional[bytes]:
        """Feed one chunk of raw PCM16 bytes as received off the wire, or
        b"" as an explicit end-of-utterance signal.

        Returns:
          - None: utterance not finished yet, keep feeding.
          - b"" (empty, falsy but not None): an end-of-utterance signal
            arrived but no speech had been captured — a no-op turn (e.g. the
            user tapped Talk without saying anything audible). Distinct from
            None so the caller can log/handle it differently if it wants.
          - non-empty bytes: a completed utterance's joined PCM16 audio,
            ready to run through the pipeline. The collector resets itself
            afterward so it's immediately ready for the next utterance on
            this same (long-lived) connection.
        """
        if chunk == b"":
            if self.listening and self.frames and self.speech_frame_count >= self.min_speech_frames:
                result = b"".join(self.frames)
            else:
                # OPE-236: either nothing was ever captured (original
                # behavior) or a VAD false-trigger captured *some* frames
                # but never accumulated enough genuine speech-classified
                # frames to clear min_speech_frames — treated identically
                # to "nothing captured" so it never reaches STT.
                result = b""
            self.last_utterance_start = self.utterance_start
            self._reset()
            return result

        self.byte_buffer += chunk
        while len(self.byte_buffer) >= self.frame_bytes:
            frame_bytes = self.byte_buffer[: self.frame_bytes]
            self.byte_buffer = self.byte_buffer[self.frame_bytes :]
            is_speech = self.vad.is_speech(frame_bytes, sample_rate)

            if not self.listening:
                if is_speech:
                    self.listening = True
                    self.utterance_start = self.now_fn()
                    self.silence_run = 0
                    self.speech_frame_count = 1
                    self.frames.append(frame_bytes)
                continue

            self.frames.append(frame_bytes)
            if is_speech:
                self.silence_run = 0
                self.speech_frame_count += 1
            else:
                self.silence_run += 1

            timed_out = (self.now_fn() - self.utterance_start) > self.max_utterance_s
            if self.silence_run >= self.silence_frames_needed or timed_out:
                if self.speech_frame_count >= self.min_speech_frames:
                    result = b"".join(self.frames)
                else:
                    # Same false-trigger case as the explicit-signal branch
                    # above, just reached via natural silence/timeout
                    # completion instead.
                    result = b""
                self.last_utterance_start = self.utterance_start
                self._reset()
                return result

        return None
