"""What counts as a banned word, a link or shouting. Plain text in, findings out; nothing here talks to Discord."""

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


# ------------------------------------------------------------------------ links

# Discord only turns text with http:// or https:// into a link. What comes before an "@" is not the website.
LINK = re.compile(r"https?://(?:[^\s/?#@<>]*@)?([^\s/?#@:<>()\[\]\"']+)", re.IGNORECASE)
# Discord's own addresses. Invites have a filter of their own.
DISCORD = frozenset({"discord.com", "discord.gg", "discordapp.com", "discordapp.net"})


@functools.lru_cache(maxsize=4)
def parse_sites(setting: str) -> frozenset[str]:
    """Websites from a list of addresses or bare names."""
    sites = set()
    for entry in re.split(r"[,\s]+", clean(setting).casefold()):
        match = LINK.match(entry if "://" in entry else f"https://{entry}")
        if match:
            sites.add(match[1].strip(".*").removeprefix("www."))
    return frozenset(sites - {""})


def find_link(text: str, allowed: str) -> str | None:
    """The first website in a text that is not allowed. Subdomains of an allowed one are fine."""
    sites = parse_sites(allowed) | DISCORD
    for host in LINK.findall(clean(text)):
        parts = host.casefold().rstrip(".").split(".")
        if not any(".".join(parts[start:]) in sites for start in range(len(parts))):
            return host
    return None


# --------------------------------------------------------- how a message looks

MIN_CAPITALS = 10  # Letters. "OK" and "LOL" are not shouting.
ZALGO_MARKS = 4  # In a row. Real languages stack two or three.

_CUSTOM_EMOJI = re.compile(r"<a?:\w{2,32}:\d{15,21}>")
_PICTURE = "[\u203c\u2049\u2139\u231a-\u23ff\u2600-\u27bf\u2934-\u2b55\U0001f000-\U0001f1e5\U0001f200-\U0001faff]"
_EMOJI = re.compile(
    f"[\U0001f1e6-\U0001f1ff]{{2}}|[0-9#*]\ufe0f?\u20e3|{_PICTURE}[\ufe0f\U0001f3fb-\U0001f3ff]*"
    f"(?:\u200d{_PICTURE}[\ufe0f\U0001f3fb-\U0001f3ff]*)*"
)
_MARKUP = re.compile(r"<[^<>\s]{2,60}>|https?://\S+")
_SPOILER = re.compile(r"\|\|.+?\|\|", re.DOTALL)


def capitals(text: str) -> int:
    """The percentage of letters that are capitals, or 0 when there are too few to tell."""
    text = _MARKUP.sub("", unicodedata.normalize("NFKC", text))
    upper = sum(char.isupper() for char in text)
    cased = upper + sum(char.islower() for char in text)
    return upper * 100 // cased if cased >= MIN_CAPITALS else 0


def count_emojis(text: str) -> int:
    text, custom = _CUSTOM_EMOJI.subn(" ", text)
    return custom + len(_EMOJI.findall(text))


def count_spoilers(text: str) -> int:
    return len(_SPOILER.findall(text))


def is_zalgo(text: str) -> bool:
    marks = 0
    for char in text:
        # Tibetan really does stack letters like this.
        if unicodedata.category(char) in ("Mn", "Me") and not "\u0f00" <= char <= "\u0fff":
            marks += 1
            if marks >= ZALGO_MARKS:
                return True
        elif char != "\u034f":
            marks = 0
    return False
