"""
OPE-209: Unit tests for text_sanitizer.sanitize_for_tts().

Runnable on plain Python (no models/device):
    python -m unittest test_text_sanitizer -v
"""

import unittest

from text_sanitizer import sanitize_for_tts, PET_SYSTEM_PROMPT_RULE


class SanitizeForTtsTest(unittest.TestCase):
    def test_simple_emoji_removed(self):
        self.assertEqual(
            sanitize_for_tts("Hi there! \U0001F436 So happy to see you \U0001F60A"),
            "Hi there! So happy to see you",
        )

    def test_multiple_and_skin_tone(self):
        self.assertEqual(
            sanitize_for_tts("Great job!! \U0001F389\U0001F389 Let's keep going \U0001F4AA\U0001F3FD"),
            "Great job!! Let's keep going",
        )

    def test_variation_selector_symbols(self):
        self.assertEqual(
            sanitize_for_tts("sunny ☀️ and warm \U0001F321️ today."),
            "sunny and warm today.",
        )

    def test_zwj_family_sequence(self):
        self.assertEqual(
            sanitize_for_tts("family \U0001F468‍\U0001F469‍\U0001F467‍\U0001F466 here."),
            "family here.",
        )

    def test_flag_regional_indicators(self):
        self.assertEqual(
            sanitize_for_tts("from \U0001F1EE\U0001F1F3 with love"),
            "from with love",
        )

    def test_keycap_sequence_base_removed(self):
        # The base digit + FE0F + enclosing-keycap should all go, not leave "1".
        self.assertEqual(
            sanitize_for_tts("press 1️⃣ now"),
            "press now",
        )

    def test_plain_text_unchanged(self):
        for s in ["No emojis here, just words.", "Hello, world!", ""]:
            self.assertEqual(sanitize_for_tts(s), s)

    def test_idempotent(self):
        raw = "Yay \U0001F600 done \U0001F44D"
        once = sanitize_for_tts(raw)
        self.assertEqual(sanitize_for_tts(once), once)

    def test_no_leading_trailing_space(self):
        out = sanitize_for_tts("\U0001F44B hello \U0001F44B")
        self.assertEqual(out, "hello")

    def test_prompt_rule_is_nonempty_str(self):
        self.assertIsInstance(PET_SYSTEM_PROMPT_RULE, str)
        self.assertIn("emoji", PET_SYSTEM_PROMPT_RULE.lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
