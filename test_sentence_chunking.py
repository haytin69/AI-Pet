"""
OPE-201: Unit tests for the sentence-boundary splitter that feeds TTS
incrementally. Pure Python — no models/device needed:
    python -m unittest test_sentence_chunking -v
"""

import unittest

from pet_pipeline import _sentences_from_tokens


def _as_chars(text):
    """Simulate an LLM streaming one character at a time (worst case for a
    boundary detector — punctuation and the following space arrive separately)."""
    return iter(text)


def _as_words(text):
    """Simulate token-ish streaming: words with trailing spaces."""
    parts = text.split(" ")
    return iter(p + (" " if i < len(parts) - 1 else "") for i, p in enumerate(parts))


class SentenceChunkingTest(unittest.TestCase):
    def test_two_sentences(self):
        got = list(_sentences_from_tokens(_as_chars("Hi there! How are you today?")))
        self.assertEqual(got, ["Hi there!", "How are you today?"])

    def test_char_and_word_streaming_agree(self):
        text = "I missed you. Let's play now!"
        self.assertEqual(
            list(_sentences_from_tokens(_as_chars(text))),
            list(_sentences_from_tokens(_as_words(text))),
        )

    def test_final_sentence_without_trailing_space_flushed(self):
        # No terminal punctuation and no trailing space — must still be emitted.
        got = list(_sentences_from_tokens(_as_chars("just one thought")))
        self.assertEqual(got, ["just one thought"])

    def test_decimal_not_split(self):
        # "3.14" — the dot is not followed by whitespace, so no split there.
        got = list(_sentences_from_tokens(_as_chars("Pi is about 3.14 today.")))
        self.assertEqual(got, ["Pi is about 3.14 today."])

    def test_newline_is_boundary(self):
        got = list(_sentences_from_tokens(_as_chars("Line one\nLine two")))
        self.assertEqual(got, ["Line one", "Line two"])

    def test_ellipsis_and_quotes(self):
        got = list(_sentences_from_tokens(_as_chars('Wait... "really?" Yes.')))
        self.assertEqual(got, ["Wait...", '"really?"', "Yes."])

    def test_no_empty_sentences(self):
        got = list(_sentences_from_tokens(_as_chars("Hi!!!   \n\n  Bye.")))
        self.assertEqual(got, ["Hi!!!", "Bye."])

    def test_empty_stream(self):
        self.assertEqual(list(_sentences_from_tokens(iter([]))), [])

    # --- OPE-221: forced split at a token/piece cap, even mid-sentence -----

    def test_no_cap_by_default_long_unpunctuated_run_not_split(self):
        # Without max_pieces_per_chunk, a long run with no terminal
        # punctuation is only ever flushed once, at stream end (unchanged
        # OPE-201 behavior) — this is the case OPE-221 fixes by adding a cap.
        text = "word " * 60 + "and it just keeps going without a single stop"
        got = list(_sentences_from_tokens(_as_words(text)))
        self.assertEqual(len(got), 1)

    def test_cap_forces_split_on_long_unpunctuated_run(self):
        text = "word " * 60 + "and it just keeps going without a single stop"
        got = list(_sentences_from_tokens(_as_words(text), max_pieces_per_chunk=10))
        # Forced into multiple chunks instead of one giant unbroken piece.
        self.assertGreater(len(got), 1)
        # Every forced split lands on a word boundary, not mid-word — joining
        # the chunks back with spaces must reproduce the original words.
        self.assertEqual(" ".join(got).split(), text.split())

    def test_cap_still_prefers_real_sentence_boundaries(self):
        # A real punctuation boundary arriving before the cap is hit still
        # takes priority — the cap only kicks in for genuinely long runs.
        got = list(_sentences_from_tokens(_as_words("Hi there! Bye."), max_pieces_per_chunk=50))
        self.assertEqual(got, ["Hi there!", "Bye."])

    def test_cap_does_not_split_mid_word_with_no_whitespace_yet(self):
        # One long unbroken "word" (no spaces at all) — nothing to force-split
        # on yet, so it's only flushed at stream end, same as the uncapped case.
        got = list(_sentences_from_tokens(_as_chars("a" * 50), max_pieces_per_chunk=10))
        self.assertEqual(got, ["a" * 50])


if __name__ == "__main__":
    unittest.main(verbosity=2)
