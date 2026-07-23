"""
OPE-210: unit tests for UtteranceCollector — the push-to-talk end-of-utterance
fix. No webrtcvad/fastapi/uvicorn needed (uses a fake VAD), so this runs on
plain Python: python -m unittest test_utterance_collector -v
"""

import unittest

from utterance_collector import UtteranceCollector

FRAME_BYTES = 8  # small, arbitrary — the collector just does byte-length
                 # chunking, it doesn't care about the real 20ms/320-sample
                 # framing server.py uses.
SAMPLE_RATE = 16000


class FakeVad:
    """Treats a frame as speech iff its first byte is non-zero — lets tests
    construct speech/silence frames explicitly without a real VAD."""

    def is_speech(self, frame_bytes: bytes, sample_rate: int) -> bool:
        return frame_bytes[0] != 0


def speech_frame() -> bytes:
    return bytes([1]) + b"\x00" * (FRAME_BYTES - 1)


def silence_frame() -> bytes:
    return b"\x00" * FRAME_BYTES


class FakeClock:
    """Deterministic, manually-advanced clock for timeout tests — avoids
    depending on real wall-clock sleeps."""

    def __init__(self):
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float):
        self.t += seconds


def make_collector(silence_frames_needed=3, max_utterance_s=100.0, now_fn=None, min_speech_frames=1):
    return UtteranceCollector(
        vad=FakeVad(),
        frame_bytes=FRAME_BYTES,
        silence_frames_needed=silence_frames_needed,
        max_utterance_s=max_utterance_s,
        now_fn=now_fn or (lambda: 0.0),
        min_speech_frames=min_speech_frames,
    )


class UtteranceCollectorTest(unittest.TestCase):
    def test_not_finished_mid_speech(self):
        c = make_collector()
        self.assertIsNone(c.feed(speech_frame(), SAMPLE_RATE))
        self.assertIsNone(c.feed(speech_frame(), SAMPLE_RATE))

    def test_silence_after_speech_completes_utterance(self):
        c = make_collector(silence_frames_needed=2)
        self.assertIsNone(c.feed(speech_frame(), SAMPLE_RATE))
        self.assertIsNone(c.feed(silence_frame(), SAMPLE_RATE))
        result = c.feed(silence_frame(), SAMPLE_RATE)
        self.assertIsNotNone(result)
        self.assertTrue(result)
        self.assertEqual(len(result), FRAME_BYTES * 3)  # speech + 2 silence frames

    def test_leading_silence_ignored_before_speech_starts(self):
        c = make_collector(silence_frames_needed=2)
        self.assertIsNone(c.feed(silence_frame(), SAMPLE_RATE))
        self.assertIsNone(c.feed(silence_frame(), SAMPLE_RATE))
        self.assertIsNone(c.feed(silence_frame(), SAMPLE_RATE))

    def test_explicit_signal_flushes_captured_speech_immediately(self):
        # silence_frames_needed is huge — silence-based completion would
        # never fire; only the explicit signal ends the utterance, which is
        # exactly the push-to-talk scenario this ticket fixes.
        c = make_collector(silence_frames_needed=100)
        self.assertIsNone(c.feed(speech_frame(), SAMPLE_RATE))
        result = c.feed(b"", SAMPLE_RATE)
        self.assertEqual(result, speech_frame())

    def test_explicit_signal_with_nothing_captured_is_empty_not_none(self):
        c = make_collector()
        result = c.feed(b"", SAMPLE_RATE)
        self.assertEqual(result, b"")
        self.assertIsNotNone(result)

    def test_explicit_signal_with_only_silence_captured_is_empty(self):
        c = make_collector()
        c.feed(silence_frame(), SAMPLE_RATE)  # never starts listening
        result = c.feed(b"", SAMPLE_RATE)
        self.assertEqual(result, b"")

    def test_resets_and_ready_for_next_utterance_after_completion(self):
        c = make_collector(silence_frames_needed=1)
        c.feed(speech_frame(), SAMPLE_RATE)
        first = c.feed(silence_frame(), SAMPLE_RATE)
        self.assertTrue(first)
        # Second utterance on the same long-lived connection.
        self.assertIsNone(c.feed(speech_frame(), SAMPLE_RATE))
        second = c.feed(silence_frame(), SAMPLE_RATE)
        self.assertTrue(second)
        self.assertEqual(first, second)

    def test_resets_after_explicit_signal_too(self):
        c = make_collector(silence_frames_needed=100)
        c.feed(speech_frame(), SAMPLE_RATE)
        c.feed(b"", SAMPLE_RATE)
        # Immediately ready for a new utterance, not stuck in "listening".
        self.assertIsNone(c.feed(speech_frame(), SAMPLE_RATE))
        result = c.feed(b"", SAMPLE_RATE)
        self.assertEqual(result, speech_frame())

    def test_max_utterance_timeout(self):
        clock = FakeClock()
        c = make_collector(silence_frames_needed=1000, max_utterance_s=5.0, now_fn=clock)
        self.assertIsNone(c.feed(speech_frame(), SAMPLE_RATE))  # utterance_start latched at t=0
        clock.advance(10.0)
        result = c.feed(speech_frame(), SAMPLE_RATE)  # still "speech", but timed out
        self.assertIsNotNone(result)
        self.assertTrue(result)

    def test_partial_frame_bytes_carried_over(self):
        c = make_collector()
        half = FRAME_BYTES // 2
        self.assertIsNone(c.feed(speech_frame()[:half], SAMPLE_RATE))
        self.assertIsNone(c.feed(speech_frame()[half:], SAMPLE_RATE))

    # --- OPE-203: last_utterance_start (latency instrumentation) -----------

    def test_last_utterance_start_set_on_explicit_signal_completion(self):
        clock = FakeClock()
        c = make_collector(silence_frames_needed=100, now_fn=clock)
        clock.advance(5.0)
        c.feed(speech_frame(), SAMPLE_RATE)  # speech starts at t=5.0
        clock.advance(2.0)
        c.feed(b"", SAMPLE_RATE)  # explicit end-of-utterance at t=7.0
        self.assertEqual(c.last_utterance_start, 5.0)

    def test_last_utterance_start_set_on_silence_completion(self):
        clock = FakeClock()
        c = make_collector(silence_frames_needed=1, now_fn=clock)
        clock.advance(3.0)
        c.feed(speech_frame(), SAMPLE_RATE)  # speech starts at t=3.0
        c.feed(silence_frame(), SAMPLE_RATE)
        self.assertEqual(c.last_utterance_start, 3.0)

    def test_last_utterance_start_none_when_nothing_captured(self):
        c = make_collector()
        c.feed(b"", SAMPLE_RATE)  # explicit signal, no speech ever detected
        self.assertIsNone(c.last_utterance_start)

    # --- OPE-236: min_speech_frames (false-trigger rejection) ---------------

    def test_below_min_speech_frames_rejected_on_explicit_signal(self):
        # Only 1 speech frame captured (e.g. a mic pop), but the collector
        # requires 3 — should come back empty, not the captured audio.
        c = make_collector(min_speech_frames=3)
        c.feed(speech_frame(), SAMPLE_RATE)
        c.feed(silence_frame(), SAMPLE_RATE)
        c.feed(silence_frame(), SAMPLE_RATE)
        result = c.feed(b"", SAMPLE_RATE)
        self.assertEqual(result, b"")

    def test_below_min_speech_frames_rejected_on_silence_completion(self):
        c = make_collector(silence_frames_needed=2, min_speech_frames=3)
        c.feed(speech_frame(), SAMPLE_RATE)  # only 1 speech frame total
        c.feed(silence_frame(), SAMPLE_RATE)
        result = c.feed(silence_frame(), SAMPLE_RATE)  # completes via silence
        self.assertEqual(result, b"")

    def test_at_or_above_min_speech_frames_accepted(self):
        c = make_collector(silence_frames_needed=100, min_speech_frames=3)
        c.feed(speech_frame(), SAMPLE_RATE)
        c.feed(speech_frame(), SAMPLE_RATE)
        c.feed(speech_frame(), SAMPLE_RATE)  # 3rd speech frame clears the gate
        result = c.feed(b"", SAMPLE_RATE)
        self.assertEqual(result, speech_frame() * 3)

    def test_min_speech_frames_counts_nonconsecutive_speech_frames(self):
        # Speech frames interspersed with silence still add up — the gate is
        # a total count, not a "consecutive run" requirement.
        c = make_collector(silence_frames_needed=100, min_speech_frames=3)
        c.feed(speech_frame(), SAMPLE_RATE)
        c.feed(silence_frame(), SAMPLE_RATE)
        c.feed(speech_frame(), SAMPLE_RATE)
        c.feed(silence_frame(), SAMPLE_RATE)
        c.feed(speech_frame(), SAMPLE_RATE)
        result = c.feed(b"", SAMPLE_RATE)
        self.assertTrue(result)

    def test_min_speech_frames_default_preserves_single_frame_behavior(self):
        # Default (no min_speech_frames passed) must still accept a single
        # speech frame — every pre-OPE-236 test in this file depends on this.
        c = UtteranceCollector(
            vad=FakeVad(), frame_bytes=FRAME_BYTES,
            silence_frames_needed=100, max_utterance_s=100.0, now_fn=lambda: 0.0,
        )
        c.feed(speech_frame(), SAMPLE_RATE)
        result = c.feed(b"", SAMPLE_RATE)
        self.assertEqual(result, speech_frame())

    def test_last_utterance_start_survives_reset_for_caller_to_read(self):
        # utterance_start itself is wiped by _reset() (ready for the next
        # utterance) but last_utterance_start must still reflect the
        # utterance that was just completed, not the reset internal state.
        c = make_collector(silence_frames_needed=1)
        c.feed(speech_frame(), SAMPLE_RATE)
        c.feed(silence_frame(), SAMPLE_RATE)
        self.assertIsNone(c.utterance_start)
        self.assertIsNotNone(c.last_utterance_start)


if __name__ == "__main__":
    unittest.main(verbosity=2)
