"""
OPE-201 follow-up: unit tests for _tts()'s retry-on-Kokoro-rounding-bug logic.

Background: the pinned mlx-audio==0.4.4 Kokoro vocoder has an input-length-
dependent bug (SineGen's interpolate() downsample/upsample round trip isn't
exactly invertible for every length) that raises
"[broadcast_shapes] Shapes (...) cannot be broadcast" from deep inside
istftnet.py for certain texts. It's deterministic per exact text, so _tts()
nudges the text (adds a trailing space) and retries rather than repeating the
identical failing call. These tests use a fake TTS model (no real Kokoro/mlx
needed) to exercise that retry logic in isolation.

Run: python -m unittest test_tts_retry -v
"""

import unittest
from types import SimpleNamespace

from pet_pipeline import _tts, TtsSynthesisError


class _FakeResult:
    def __init__(self, audio, sample_rate=24000):
        self.audio = audio
        self.sample_rate = sample_rate


class _FailNTimesThenSucceed:
    """Fake tts_model whose .generate() raises the Kokoro broadcast error the
    first N calls, then succeeds."""

    def __init__(self, fail_times):
        self.fail_times = fail_times
        self.calls = 0

    def generate(self, text, voice, speed, lang_code):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise ValueError(
                "[broadcast_shapes] Shapes (1,73800,1) and (1,74100,9) cannot be broadcast."
            )
        yield _FakeResult([0.1, 0.2, -0.1])


class _AlwaysBroadcastFail:
    def __init__(self):
        self.calls = 0

    def generate(self, text, voice, speed, lang_code):
        self.calls += 1
        raise ValueError("[broadcast_shapes] Shapes (1,1,1) and (1,2,9) cannot be broadcast.")
        yield  # pragma: no cover - unreachable, keeps this a generator function


class _UnrelatedValueError:
    def __init__(self):
        self.calls = 0

    def generate(self, text, voice, speed, lang_code):
        self.calls += 1
        raise ValueError("some other unrelated failure")
        yield  # pragma: no cover


def _models_with(tts_model):
    return SimpleNamespace(tts_model=tts_model)


class TtsRetryTest(unittest.TestCase):
    def test_succeeds_on_first_try_no_retry_needed(self):
        fake = _FailNTimesThenSucceed(fail_times=0)
        pcm16, sr, secs = _tts("Hello there.", _models_with(fake))
        self.assertTrue(pcm16)
        self.assertEqual(fake.calls, 1)

    def test_retries_and_recovers(self):
        fake = _FailNTimesThenSucceed(fail_times=2)
        pcm16, sr, secs = _tts("A tricky length sentence.", _models_with(fake))
        self.assertTrue(pcm16)
        self.assertEqual(fake.calls, 3)  # 2 failures + 1 success

    def test_gives_up_after_max_retries(self):
        fake = _AlwaysBroadcastFail()
        with self.assertRaises(TtsSynthesisError):
            _tts("Always fails.", _models_with(fake), max_retries=2)
        self.assertEqual(fake.calls, 3)  # initial attempt + 2 retries

    def test_unrelated_value_error_not_retried(self):
        fake = _UnrelatedValueError()
        with self.assertRaises(TtsSynthesisError):
            _tts("Whatever.", _models_with(fake), max_retries=2)
        self.assertEqual(fake.calls, 1)  # no retry for non-broadcast errors

    def test_empty_after_sanitize_returns_silence_without_calling_model(self):
        fake = _FailNTimesThenSucceed(fail_times=0)
        pcm16, sr, secs = _tts("🐶🎉", _models_with(fake))
        self.assertEqual(pcm16, b"")
        self.assertEqual(fake.calls, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
