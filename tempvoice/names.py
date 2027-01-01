"""Names of temporary channels. Members choose them, so they are cleaned and checked."""

import re
import unicodedata

MAX_NAME = 100
MAX_STATUS = 500
MAX_WORDS = 500
PLACEHOLDERS = ("{user}", "{number}")
JOINER = "\u200d"  # Holds emojis such as 👨‍👩‍👧 together.

_LINK = re.compile(r"://|www\.|\bdiscord(?:app)?\s*\.\s*(?:gg|com)|\bdsc\s*\.\s*gg", re.IGNORECASE)


def tidy(text: str) -> str:
    """One line without invisible characters, which could hide or reverse parts of a name."""
    text = " ".join(text.split())
    return "".join(c for c in text if c == JOINER or unicodedata.category(c)[0] != "C").strip(f" {JOINER}")


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def forbidden_words(setting: str) -> list[re.Pattern]:
    """One pattern per word, separated by commas or lines. A * stands for any letters."""
    words = [_plain(tidy(word)) for word in re.split(r"[,\n]", setting)]
    return [
        re.compile(r"(?<!\w)" + re.escape(word).replace(r"\*", r"\w*") + r"(?!\w)")
        for word in words[:MAX_WORDS] if word.strip("* ")
    ]


def allowed(text: str, words: list[re.Pattern]) -> bool:
    plain = _plain(text)
    return not _LINK.search(plain) and not any(word.search(plain) for word in words)


def compose(template: str, user: str, number: int, words: list[re.Pattern]) -> str:
    """The name of a new channel. A member whose own name is not allowed gets a neutral one."""
    user = tidy(user)
    if not user or not allowed(user, words):
        user = "Voice"
    empty = template.replace("{user}", "").replace("{number}", str(number))
    room = max(MAX_NAME - len(empty), 0) // max(template.count("{user}"), 1)
    # In one go, so that somebody called {number} does not get a number.
    name = re.sub(r"\{user\}|\{number\}", lambda m: user[:room] if m[0] == "{user}" else str(number), template)
    return tidy(name)[:MAX_NAME].strip() or f"Voice {number}"
