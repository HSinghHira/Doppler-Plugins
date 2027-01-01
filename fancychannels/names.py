"""What a channel name is made of, and how Discord wants it written."""

import re
import string
import unicodedata

from .errors import ChannelError
from .fonts import FANCY, FONTS, dress, undress

MAX_NAME = 100
MAX_TEXT = 100
MAX_SEPARATOR = 5
MAX_EMOJI = 16

# Two characters that go around the emoji. All others go between the emoji and the text.
PAIRS = ("【】", "「」", "『』", "〔〕", "《》", "⟦⟧")
SEPARATORS = (
    "┋", "┃", "│", "║", "┇", "┊", "╏", "︱", "・", "•", "●", "✦", "★", "➜", "➤", "»", "›", "⟩", "╴", "〢", "꒱", "-",
    *PAIRS,
)
GAPS = {
    "standard": ("Standard: - in text channels, a space elsewhere", " "),
    "underscore": ("Underscore _", "_"),
    "dot": ("Dot ・", "・"),
    "line": ("Low line ﹍", "﹍"),
    "joined": ("Nothing, joined together", ""),
}
# In these, Discord allows neither spaces nor small punctuation, and turns capitals into small letters.
STRICT = frozenset({"text", "announcement", "forum"})

KEYCAP = re.compile("[0-9]\ufe0f?\u20e3")
DROPPED = str.maketrans("", "", "".join(set(string.punctuation) - {"-", "_"}))
# Characters that turn the direction of the text around them, or that cannot be stored.
DIRECTION = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_MARKS = frozenset("".join(SEPARATORS)) | {"﹍", "|", "-", "_", " "}


def length(name: str) -> int:
    """As browsers count it, where most fancy letters are two characters. Discord is never stricter than this."""
    return len(name.encode("utf-16-le")) // 2


def _clean(value, what: str, longest: int) -> str:
    if not isinstance(value, str):
        raise ChannelError(f"The {what} must be text.")
    if len(value) > longest:
        raise ChannelError(f"The {what} can have at most {longest} characters.")
    if any(unicodedata.category(c) in ("Cc", "Cs", "Co") or c in DIRECTION for c in value):
        raise ChannelError(f"The {what} contains characters that cannot be used.")
    return value


def check_emoji(value) -> str:
    if isinstance(value, str) and re.search(r"<a?:\w+:\d+>|:\w+:", value):
        raise ChannelError("Discord only shows standard emojis in channel names, not the server's own.")
    emoji = _clean(value, "emoji", MAX_EMOJI).strip()
    rest = KEYCAP.sub("", emoji).replace("ℹ", "")
    if any(c.isascii() or c.isalnum() or c.isspace() for c in rest):
        raise ChannelError("The emoji field can only hold emojis. Write words in the name.")
    return emoji


def check_look(look) -> dict:
    """A checked copy of the parts of a name."""
    if not isinstance(look, dict):
        raise ChannelError("The name's parts must be a JSON object.")
    font, gap = look.get("font"), look.get("gap")
    if not isinstance(font, str) or font not in FONTS:
        raise ChannelError("Choose one of the offered fonts.")
    if not isinstance(gap, str) or gap not in GAPS:
        raise ChannelError("Choose one of the offered ways to separate words.")
    text = " ".join(_clean(look.get("text"), "name", MAX_TEXT).split())
    if not text:
        raise ChannelError("Enter a name.")
    return {
        "emoji": check_emoji(look.get("emoji")), "text": text, "font": font, "gap": gap,
        "separator": _clean(look.get("separator"), "separator", MAX_SEPARATOR),
    }


def compose(look: dict, kind: str) -> str:
    """The finished name. page.html does the same for its preview, so change both."""
    emoji, separator, text = look["emoji"], look["separator"], look["text"]
    text = dress(GAPS[look["gap"]][1].join(text.split()), look["font"])
    before = ""
    if separator in PAIRS:
        before, separator = separator if emoji else ("", "")
    if kind in STRICT:
        text, separator = text.translate(DROPPED), separator.translate(DROPPED)
    if not text.strip(" -_"):
        raise ChannelError("Nothing is left of this name, because Discord does not allow punctuation in it.")
    name = f"{before}{emoji}{separator}{text}"
    if kind in STRICT:
        name = re.sub(r"-{2,}", "-", re.sub(r"\s+", "-", name.lower())).strip("-")
    else:
        name = " ".join(name.split())
    if length(name) > MAX_NAME:
        raise ChannelError(
            f"The name is too long: {length(name)} of {MAX_NAME} characters. Most fancy letters count as two."
        )
    return name


def take_apart(name: str, kind: str) -> dict:
    """The parts of an existing name, as well as they can be told."""
    emoji = separator = ""
    rest = name
    pair = next((p for p in PAIRS if name.startswith(p[0]) and 1 < name.find(p[1]) <= MAX_EMOJI), None)
    if pair and not any(c.isalnum() or c in FANCY for c in KEYCAP.sub("", name[1:name.find(pair[1])])):
        end = name.find(pair[1])
        emoji, separator, rest = name[1:end], pair, name[end + 1:]
    else:
        # Everything before the first letter is the emoji and then the separator.
        position = 0
        while position < len(name):
            keycap = KEYCAP.match(name, position)
            character = name[position]
            if not keycap and character not in _MARKS and character != "ℹ" and (
                character.isalnum() or character in FANCY
            ):
                break
            position = keycap.end() if keycap else position + 1
        start = 0
        while start < position and name[start] not in _MARKS and (not name[start].isascii() or name[start].isdigit()):
            start += 1
        if position < len(name) and start <= MAX_EMOJI and position - start <= MAX_SEPARATOR:
            emoji, separator, rest = name[:start], name[start:position], name[position:]

    text, font = undress(rest)
    gap = "standard"
    for candidate, mark in (("dot", "・"), ("underscore", "_"), ("line", "﹍")):
        if mark in text.strip(mark):
            gap, text = candidate, text.replace(mark, " ")
            break
    else:
        if kind in STRICT:
            text = text.replace("-", " ")
    return {"emoji": emoji, "separator": separator, "text": " ".join(text.split()) or name, "font": font, "gap": gap}
