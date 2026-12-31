"""What counts as a banned word or an invite. Plain text in, findings out; nothing here talks to Discord."""

import functools
import re
import unicodedata

MAX_WORDS = 500
MAX_WORD_LENGTH = 100

# discord.gg/code, discord.gg/invite/code, discord.com/invite/code and the older discordapp.com.
INVITE = re.compile(
    r"(?<![\w-])(?:discord\.gg(?:/+invite)?|discord(?:app)?\.com/+invite)/+([\w-]{2,100})", re.IGNORECASE
)
# Discord hides these when it shows a message, so they must not split a word.
FORMATTING = re.compile(r"[*_~|`\\]")
# Letters and digits. Unlike \w it leaves out "_", which is also used for italics.
LETTER = r"[^\W_]"


def clean(text: str) -> str:
    """Undo look-alike letters and drop invisible characters."""
    text = unicodedata.normalize("NFKC", text)
    return "".join(char for char in text if unicodedata.category(char) != "Cf")


@functools.lru_cache(maxsize=4)
def parse_words(setting: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The usable entries of the word list, and the ones that cannot be used."""
    words, unusable = [], []
    for entry in dict.fromkeys(clean(part).strip().casefold() for part in re.split(r"[,\n]", setting)):
        if not entry:
            continue
        # An entry without any letter, digit or symbol besides "*" would match everything.
        if not entry.strip("*").strip() or len(entry) > MAX_WORD_LENGTH or len(words) >= MAX_WORDS:
            unusable.append(entry[:MAX_WORD_LENGTH])
        else:
            words.append(entry)
    return tuple(words), tuple(unusable)


@functools.lru_cache(maxsize=4)
def _pattern(words: tuple[str, ...]) -> re.Pattern:
    parts = []
    for word in words:
        core = r"\s+".join(re.escape(piece) for piece in word.strip("*").split())
        before = "" if word.startswith("*") else f"(?<!{LETTER})"
        after = "" if word.endswith("*") else f"(?!{LETTER})"
        parts.append(f"{before}{core}{after}")
    return re.compile("|".join(parts))


def find_word(text: str, setting: str) -> str | None:
    """The first banned word in a text, as it was written there."""
    words, _ = parse_words(setting)
    if not words:
        return None
    text = clean(text).casefold()
    for version in (text, FORMATTING.sub("", text)):
        if match := _pattern(words).search(version):
            return match.group()
    return None


def find_invites(text: str) -> list[str]:
    """The invite codes in a text, each once."""
    return list(dict.fromkeys(INVITE.findall(clean(text))))


@functools.lru_cache(maxsize=4)
def parse_allowed_invites(setting: str) -> frozenset[str]:
    """Codes from a list of links or bare codes."""
    codes = set()
    for entry in re.split(r"[,\s]+", clean(setting)):
        if entry:
            codes.update(find_invites(entry) or [entry])
    return frozenset(codes)
