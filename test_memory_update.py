"""
OPE-222: unit tests for memory.md's write-back path — specifically
`_append_memory_note()`'s pure-Python parsing/capping/atomic-write logic,
isolated from the LLM call in `_extract_memory_note()` (which needs mlx and
isn't unit-testable here, same reasoning as pet_pipeline.py's other
mlx-dependent stages). Pure Python, no mlx needed:
    python -m unittest test_memory_update -v
"""

import glob
import os
import re
import tempfile
import unittest

import pet_pipeline as pp


class AppendMemoryNoteTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_memory_path = pp.MEMORY_PATH
        self._memory_path = os.path.join(self._tmpdir.name, "memory.md")
        pp.MEMORY_PATH = self._memory_path

    def tearDown(self):
        pp.MEMORY_PATH = self._orig_memory_path
        self._tmpdir.cleanup()

    def _write(self, text: str):
        with open(self._memory_path, "w") as f:
            f.write(text)

    def _read(self) -> str:
        with open(self._memory_path) as f:
            return f.read()

    def _mentions(self, text: str) -> list[str]:
        return [ln.strip() for ln in text.splitlines() if ln.strip().startswith("-")]

    def test_appends_new_note_under_marker(self):
        self._write(
            "# memory.md\n\n## Recent notable mentions\n\n"
            "- existing thing\n"
        )
        pp._append_memory_note("owner mentioned a new fact")
        text = self._read()
        mentions = self._mentions(text)
        self.assertEqual(len(mentions), 2)
        self.assertEqual(mentions[0], "- existing thing")
        self.assertTrue(re.match(r"^- \(\d{4}-\d{2}-\d{2}\) owner mentioned a new fact$", mentions[1]))

    def test_caps_at_max_mentions_dropping_oldest_first(self):
        existing = "\n".join(f"- old note {i}" for i in range(pp.MAX_MEMORY_MENTIONS))
        self._write(f"## Recent notable mentions\n\n{existing}\n")
        pp._append_memory_note("brand new note")
        mentions = self._mentions(self._read())
        self.assertEqual(len(mentions), pp.MAX_MEMORY_MENTIONS)
        # Oldest (index 0) dropped, everything shifted, new note is last.
        self.assertNotIn("- old note 0", mentions)
        self.assertIn("- old note 1", mentions)
        self.assertTrue(mentions[-1].endswith("brand new note"))

    def test_missing_marker_is_a_noop(self):
        original = "# memory.md\n\nno recent mentions section here\n"
        self._write(original)
        pp._append_memory_note("should not be written")
        self.assertEqual(self._read(), original)

    def test_missing_file_is_a_noop_no_exception(self):
        # File was never created — MEMORY_PATH points at a path that doesn't exist.
        pp._append_memory_note("should not crash")
        self.assertFalse(os.path.exists(self._memory_path))

    def test_preserves_content_before_and_after_the_section(self):
        self._write(
            "# memory.md\n\n"
            "## Owner\n\n- Name: Test\n\n"
            "## Recent notable mentions\n\n- one\n\n"
            "## Implementation notes\n\nsome dev notes here\n"
        )
        pp._append_memory_note("two")
        text = self._read()
        self.assertIn("## Owner", text)
        self.assertIn("- Name: Test", text)
        self.assertIn("## Implementation notes", text)
        self.assertIn("some dev notes here", text)
        # Scope to just the "Recent notable mentions" section — the "## Owner"
        # section above it also has a "- Name: Test" bullet, which would
        # otherwise inflate this count.
        mentions_section = text.split("## Recent notable mentions")[1].split("## Implementation notes")[0]
        mentions = self._mentions(mentions_section)
        self.assertEqual(len(mentions), 2)

    def test_no_leftover_temp_files_after_write(self):
        self._write("## Recent notable mentions\n\n- one\n")
        pp._append_memory_note("two")
        leftovers = glob.glob(os.path.join(self._tmpdir.name, ".memory_*"))
        self.assertEqual(leftovers, [])

    def test_empty_section_gets_first_note(self):
        self._write("## Recent notable mentions\n\n## Implementation notes\n\nstuff\n")
        pp._append_memory_note("first ever note")
        mentions = self._mentions(self._read().split("## Implementation notes")[0])
        self.assertEqual(len(mentions), 1)
        self.assertTrue(mentions[0].endswith("first ever note"))


class RefreshSystemPromptTest(unittest.TestCase):
    def test_refresh_updates_module_level_prompt(self):
        original = pp.PET_SYSTEM_PROMPT
        try:
            pp.PET_SYSTEM_PROMPT = "sentinel-value-should-be-replaced"
            pp.refresh_system_prompt()
            self.assertNotEqual(pp.PET_SYSTEM_PROMPT, "sentinel-value-should-be-replaced")
            self.assertEqual(pp.PET_SYSTEM_PROMPT, pp._build_system_prompt())
        finally:
            pp.PET_SYSTEM_PROMPT = original


if __name__ == "__main__":
    unittest.main(verbosity=2)
