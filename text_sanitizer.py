"""
OPE-209: Strip emojis (and other non-speakable pictographic symbols) from LLM
replies before they reach Kokoro TTS.

Why this exists
---------------
The pet's replies are spoken via Kokoro (mlx-audio). When an emoji character
reaches Kokoro's text front-end it gets read out by its Unicode *name* — e.g.
"smiling face", "smiling face with smiling eyes" — which is exactly the
on-device bug reported in OPE-209. Instructing the LLM (via
`PET_SYSTEM_PROMPT_RULE`) to avoid emojis reduces them at the source but is not
a guarantee, so `sanitize_for_tts()` is the deterministic backstop applied to
the text (or each streamed sentence chunk) immediately before synthesis.

Usage
-----
    from text_sanitizer import sanitize_for_tts, PET_SYSTEM_PROMPT_RULE
    clean = sanitize_for_tts(llm_reply)   # feed `clean` to Kokoro

If the optional `emoji` package is installed it's used for maximal coverage of
the current Unicode emoji set; otherwise a comprehensive regex fallback handles
the pictographic ranges, ZWJ sequences, regional-indicator flags, skin-tone
modifiers, keycap sequences, and stray variation selectors.
"""

import re
import unicodedata

# A line appended to the LLM system prompt. First line of defense — reduces
# emojis at the source. `sanitize_for_tts()` is the actual guarantee.
PET_SYSTEM_PROMPT_RULE = (
    "Reply in plain spoken words only. Do not use emojis, emoticons, markdown, "
    "asterisk actions, or any symbols that cannot be read aloud naturally."
)

# --- Regex fallback -------------------------------------------------------

# Core pictographic / symbol ranges plus the machinery that composes emoji:
#   - variation selectors (FE00-FE0F), especially U+FE0F "emoji presentation"
#   - zero-width joiner (200D) used to glue family/profession sequences
#   - skin-tone modifiers (1F3FB-1F3FF)
#   - regional indicator symbols (1F1E6-1F1FF) used for flags
#   - keycap combining enclosing mark (20E3)
_EMOJI_CODEPOINTS = (
    "\U0001F300-\U0001FAFF"  # Misc Symbols & Pictographs, Emoticons, Transport,
                             # Supplemental Symbols & Pictographs, Symbols &
                             # Pictographs Extended-A (covers most emoji)
    "\U00002600-\U000027BF"  # Misc Symbols + Dingbats (☀ ☂ ✂ ✅ ✨ etc.)
    "\U0001F1E6-\U0001F1FF"  # Regional indicators (flags)
    "\U0001F3FB-\U0001F3FF"  # Skin-tone modifiers
    "\U00002B00-\U00002BFF"  # Misc Symbols and Arrows (⬅ ⭐ ⬛ etc.)
    "\U00002190-\U000021FF"  # Arrows
    "\U00002300-\U000023FF"  # Misc Technical (⌚ ⏰ ⏳ etc.)
    "\U0000FE00-\U0000FE0F"  # Variation selectors
    "\U0000200D"             # Zero-width joiner
    "\U000020E3"             # Combining enclosing keycap
    "\U0000FE0F"             # Emoji variation selector (explicit)
    "\U00002122\U00002139"   # ™ ℹ
    "\U0000203C\U00002049"   # ‼ ⁉
)
_EMOJI_RE = re.compile(f"[{_EMOJI_CODEPOINTS}]")

# Keycap sequences like "1<FE0F><20E3>" or "#<FE0F><20E3>" — remove the base
# char too, otherwise a lone "1" or "#" is left behind and spoken.
_KEYCAP_RE = re.compile("[0-9#*\U0000FE0F]*\U000020E3")

# Whitespace tidy-up after removals.
_MULTISPACE_RE = re.compile(r"[ \t]{2,}")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.!?;:])")


def _regex_strip(text: str) -> str:
    text = _KEYCAP_RE.sub("", text)
    text = _EMOJI_RE.sub("", text)
    return text


def _emoji_lib_strip(text: str) -> str:
    import emoji  # type: ignore

    # replace_emoji covers the current Unicode emoji data including ZWJ
    # sequences and skin-tone variants as whole units.
    text = emoji.replace_emoji(text, replace="")
    # Belt-and-suspenders: mop up any stray joiners/selectors/keycaps the data
    # set didn't treat as part of an emoji.
    text = _KEYCAP_RE.sub("", text)
    text = _EMOJI_RE.sub("", text)
    return text


def _tidy_whitespace(text: str) -> str:
    # Drop any remaining zero-width/format chars (Cf) the strips above missed.
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    text = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", text)
    text = _MULTISPACE_RE.sub(" ", text)
    # Collapse spaces around newlines and trim each line.
    text = "\n".join(line.strip() for line in text.split("\n"))
    return text.strip()


def sanitize_for_tts(text: str) -> str:
    """Return `text` with emojis and other non-speakable pictographic symbols
    removed and the whitespace/punctuation they leave behind tidied up.

    Safe on plain text (returns it essentially unchanged). Idempotent.
    """
    if not text:
        return text

    try:
        stripped = _emoji_lib_strip(text)
    except ImportError:
        stripped = _regex_strip(text)

    return _tidy_whitespace(stripped)


if __name__ == "__main__":
    samples = [
        ("Hi there! \U0001F436 So happy to see you \U0001F60A", "Hi there! So happy to see you"),
        ("Great job!! \U0001F389\U0001F389 Let's keep going \U0001F4AA\U0001F3FD", "Great job!! Let's keep going"),
        ("sunny ☀️ and warm \U0001F321️ today.", "sunny and warm today."),
        ("family \U0001F468‍\U0001F469‍\U0001F467‍\U0001F466 here.", "family here."),
        ("No emojis here, just words.", "No emojis here, just words."),
    ]
    ok = True
    for raw, expected in samples:
        got = sanitize_for_tts(raw)
        flag = "OK " if got == expected else "FAIL"
        if got != expected:
            ok = False
        print(f"{flag} {got!r}")
    print("\nALL PASS" if ok else "\nSOME FAILED")
