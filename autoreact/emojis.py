"""Reading and comparing emojis."""

import re
import unicodedata

from .errors import ReactError

MAX_EMOJIS = 20             # As many as Discord allows on one message.
_CUSTOM = re.compile(r"<a?:\w{1,32}:(\d{15,20})>")
_NAME = re.compile(r":(\w{1,32}):")


def emoji_key(emoji: str) -> str:
    """Equal for the same emoji, whatever it is called now and with or without a variation mark."""
    custom = _CUSTOM.fullmatch(emoji)
    return custom[1] if custom else emoji.replace("\ufe0f", "")


def _is_one(text: str) -> bool:
    """Whether this can be one standard emoji. Discord knows the exact list, this catches mistakes."""
    if len(text) > 32 or text.isascii() or any(c.isalpha() and c != "ℹ" for c in text):
        return False
    # What a joiner adds belongs to the emoji before it, and two flag letters are one flag.
    text = re.sub("\u200d.", "", text.replace("\ufe0f", ""))
    letters = sum("\U0001f1e6" <= c <= "\U0001f1ff" for c in text)
    symbols = sum(unicodedata.category(c) == "So" for c in text) - letters
    return (letters, symbols) == (2, 0) or (letters == 0 and symbols <= 1)


def read_emojis(text: str, server=()) -> list[str]:
    """The emojis in a text. `server` are the server's own, which may be given by name."""
    found = {}
    for word in text.replace(",", " ").split():
        if name := _NAME.fullmatch(word):
            own = next((emoji for emoji in server if emoji.name == name[1]), None)
            if own is None:
                raise ReactError(f"This server has no emoji called {word}. Paste standard emojis as they are.")
            word = str(own)
        elif custom := _CUSTOM.fullmatch(word):
            if server and all(emoji.id != int(custom[1]) for emoji in server):
                raise ReactError("Only this server's own emojis and standard emojis can be used.")
        elif not _is_one(word):
            raise ReactError(f"“{word[:40]}” is not an emoji. Put a space between several emojis.")
        found.setdefault(emoji_key(word), word)
    if not found:
        raise ReactError("Choose at least one emoji.")
    if len(found) > MAX_EMOJIS:
        raise ReactError(f"There can be at most {MAX_EMOJIS} emojis.")
    return list(found.values())
