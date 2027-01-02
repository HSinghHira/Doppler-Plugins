"""What a rule consists of, checking what people enter, and whether a message fits a rule.

A rule is a dict that can be stored as JSON. IDs are strings, as on the page:
  id, name, enabled
  everywhere, channels, except      Where. Channels and categories.
  threads                           Also messages in threads, and answers in forum posts.
  what, words, whole                Which messages. An empty list takes them all.
  who, roles, without, replies      Whose messages.
  emojis, pick                      All of them, or this many at random.
  chance, every, remove             Percent, seconds between two messages, and minutes until they go away.
  origin                            The part of Auto Setup that made it.
"""

import functools
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import discord

from .emojis import MAX_EMOJIS, emoji_key, read_emojis
from .errors import ReactError

KINDS = {
    "pictures": "a picture, GIF or video", "links": "a link", "files": "another file", "polls": "a poll",
    "stickers": "a sticker", "text": "only text",
}
WHO = {"members": "Members", "bots": "Other bots and webhooks", "all": "Members, other bots and webhooks"}
MAX_NAME, MAX_PLACES, MAX_ROLES = 60, 50, 25
MAX_WORDS, MAX_WORD = 100, 60
MAX_EVERY, MAX_REMOVE = 24 * 3600, 90 * 24 * 60
MESSAGE_TYPES = (
    discord.MessageType.default, discord.MessageType.reply, discord.MessageType.chat_input_command,
    discord.MessageType.context_menu_command,
)
_LINK = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
# Discord's GIF button writes an address, but shows only the GIF.
_GIFS = ("tenor.com", "giphy.com", "klipy.com")
_PICTURE = re.compile(r"\.(?:png|jpe?g|gif|webp|avif|heic|bmp|mp4|webm|mov|mkv)$", re.IGNORECASE)


# ------------------------------------------------------------------- checking


def _switch(values: dict, key: str, default: bool) -> bool:
    if type(value := values.get(key, default)) is not bool:
        raise ReactError(f"'{key}' must be true or false.")
    return value


def _number(values: dict, key: str, label: str, default: int, low: int, high: int) -> int:
    value = values.get(key, default)
    # bool is a kind of int in Python.
    if type(value) is not int or not low <= value <= high:
        raise ReactError(f"{label} must be a whole number from {low} to {high}.")
    return value


def _line(value, label: str, most: int) -> str:
    if not isinstance(value, str):
        raise ReactError(f"{label} must be text.")
    value = " ".join(value.split())
    if len(value) > most:
        raise ReactError(f"{label} can have at most {most} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise ReactError(f"{label} contains characters that cannot be saved.") from None
    return value


def _list(values: dict, key: str, label: str, most: int) -> list:
    value = values.get(key, [])
    if not isinstance(value, list):
        raise ReactError(f"{label} must be a list.")
    if len(value) > most:
        raise ReactError(f"{label}: there can be at most {most}.")
    return value


def is_id(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"\d{15,18}|[1-8]\d{18}", value, re.ASCII))


def _ids(values: dict, key: str, label: str, most: int) -> list[str]:
    found = _list(values, key, label, most)
    if not all(map(is_id, found)):
        raise ReactError(f"{label} must be chosen from the list.")
    return list(dict.fromkeys(found))


def check(values, server=()) -> dict:
    """A complete rule without its ID. `server` are the server's own emojis."""
    if not isinstance(values, dict):
        raise ReactError("'rule' must be a JSON object.")
    words = {}
    for word in _list(values, "words", "Words", MAX_WORDS):
        if word := _line(word, "Each word", MAX_WORD):
            words.setdefault(word.casefold(), word)
    what = _list(values, "what", "Kinds of messages", len(KINDS))
    if any(not isinstance(kind, str) or kind not in KINDS for kind in what):
        raise ReactError("There is no such kind of message.")
    who = values.get("who", "members")
    if not isinstance(who, str) or who not in WHO:
        raise ReactError("Choose whose messages get reactions.")
    emojis = _list(values, "emojis", "Reactions", MAX_EMOJIS)
    if not all(isinstance(emoji, str) for emoji in emojis):
        raise ReactError("Reactions must be emojis.")
    emojis = read_emojis(" ".join(emojis), server)
    origin = values.get("origin", "")
    rule = {
        "name": _line(values.get("name", ""), "The name", MAX_NAME),
        "enabled": _switch(values, "enabled", True),
        "everywhere": _switch(values, "everywhere", False),
        "channels": _ids(values, "channels", "Channels", MAX_PLACES),
        "except": _ids(values, "except", "Channels to leave out", MAX_PLACES),
        "threads": _switch(values, "threads", False),
        "what": [kind for kind in KINDS if kind in what],
        "words": list(words.values()),
        "whole": _switch(values, "whole", True),
        "who": who,
        "roles": _ids(values, "roles", "Roles", MAX_ROLES),
        "without": _ids(values, "without", "Roles to leave out", MAX_ROLES),
        "replies": _switch(values, "replies", True),
        "emojis": emojis,
        # More than there are is the same as all of them.
        "pick": _number(values, "pick", "How many at random", 0, 0, MAX_EMOJIS),
        "chance": _number(values, "chance", "The chance", 100, 1, 100),
        "every": _number(values, "every", "The pause in seconds", 0, 0, MAX_EVERY),
        "remove": _number(values, "remove", "The minutes until reactions go away", 0, 0, MAX_REMOVE),
        "origin": origin if isinstance(origin, str) and re.fullmatch(r"[a-z]{1,20}", origin) else "",
    }
    if rule["pick"] >= len(emojis):
        rule["pick"] = 0
    if rule["everywhere"]:
        rule["channels"] = []
    elif not rule["channels"]:
        raise ReactError("Choose at least one channel, or the whole server.")
    if rule["who"] == "bots":
        rule["roles"] = rule["without"] = []
    return rule


def title(rule: dict) -> str:
    """What a rule is called in lists and commands."""
    return rule["name"] or " ".join(re.sub(r"<a?:(\w+):\d+>", r":\1:", emoji) for emoji in rule["emojis"][:5])


# ------------------------------------------------------------------- messages


@dataclass(frozen=True)
class Facts:
    """What the rules need to know about a message."""

    places: frozenset[str]              # The channel, the one its thread is in, and the category.
    text: str = ""
    kinds: frozenset[str] = frozenset()
    roles: frozenset[str] = frozenset()
    bot: bool = False
    reply: bool = False
    thread: bool = False                # In a thread, other than the first message of a forum post.


def places_of(channel) -> frozenset[str]:
    found = [channel.id]
    if isinstance(channel, discord.Thread):
        found.append(channel.parent_id)
        channel = channel.parent
    found.append(getattr(channel, "category_id", None))
    return frozenset(str(place) for place in found if place)


def kinds_of(text: str, files=(), *, poll: bool = False, sticker: bool = False) -> frozenset[str]:
    """`files` are pairs of a name and a content type."""
    found = {"polls"} if poll else set()
    if sticker:
        found.add("stickers")
    for name, kind in files:
        picture = (kind or "").startswith(("image/", "video/")) or (not kind and _PICTURE.search(name or ""))
        found.add("pictures" if picture else "files")
    for address in _LINK.findall(text):
        try:
            host = (urlsplit(address).hostname or "").lower()
        except ValueError:
            continue
        gif = any(host == site or host.endswith(f".{site}") for site in _GIFS)
        found.add("pictures" if gif else "links")
    return frozenset(found or ({"text"} if text.strip() else ()))


def facts_of(message) -> Facts:
    """A forwarded message counts as what was forwarded."""
    parts = [message, *(getattr(message, "message_snapshots", None) or ())]
    text = "\n".join(part.content for part in parts if part.content)
    files = [(file.filename, file.content_type) for part in parts for file in part.attachments]
    channel = message.channel
    thread = isinstance(channel, discord.Thread)
    if thread and message.id == channel.id:
        thread = False      # The first message of a forum post has the ID of the post.
    return Facts(
        places=places_of(channel), text=text,
        kinds=kinds_of(text, files, poll=getattr(message, "poll", None) is not None,
                       sticker=any(getattr(part, "stickers", None) for part in parts)),
        roles=frozenset(str(role.id) for role in getattr(message.author, "roles", ())),
        bot=bool(message.author.bot or message.webhook_id),
        reply=message.type is discord.MessageType.reply, thread=thread,
    )


@functools.lru_cache(maxsize=256)
def _pattern(words: tuple[str, ...], whole: bool) -> re.Pattern:
    def one(word: str) -> str:
        text = re.escape(word)
        if not whole:
            return text
        # Next to an emoji or a sign, there is no such thing as the middle of a word.
        before = r"(?<!\w)" if re.match(r"\w", word) else ""
        return before + text + (r"(?!\w)" if re.search(r"\w$", word) else "")

    return re.compile("|".join(map(one, words)))


def has_word(rule: dict, text: str) -> bool:
    text = " ".join(text.casefold().split())
    return _pattern(tuple(word.casefold() for word in rule["words"]), rule["whole"]).search(text) is not None


def reason_against(rule: dict, facts: Facts) -> str | None:
    """Why a message does not fit a rule, or None if it does."""
    if not rule["everywhere"] and not facts.places.intersection(rule["channels"]):
        return "It is for other channels."
    if facts.places.intersection(rule["except"]):
        return "This channel is left out."
    if facts.thread and not rule["threads"]:
        return "It leaves out messages in threads and answers in forum posts."
    if facts.bot and rule["who"] == "members":
        return "It is only for messages by members."
    if not facts.bot and rule["who"] == "bots":
        return "It is only for messages by other bots and webhooks."
    if not facts.bot and rule["roles"] and not facts.roles.intersection(rule["roles"]):
        return "The author has none of the roles it asks for."
    if not facts.bot and facts.roles.intersection(rule["without"]):
        return "The author has a role that is left out."
    if facts.reply and not rule["replies"]:
        return "It leaves out replies."
    if rule["what"] and not facts.kinds.intersection(rule["what"]):
        return f"The message needs {' or '.join(KINDS[kind] for kind in rule['what'])}."
    if rule["words"] and not has_word(rule, facts.text):
        return "None of its words are in the message."
    return None


def combine(chosen: list[tuple[list[str], int]]) -> dict[str, int]:
    """The reactions of several rules, and after how many minutes each goes away. 0 stays, and wins."""
    found, seen = {}, {}
    for emojis, remove in chosen:
        for emoji in emojis:
            first = seen.setdefault(emoji_key(emoji), emoji)
            if first not in found:
                if len(found) < MAX_EMOJIS:
                    found[first] = remove
            else:
                found[first] = max(found[first], remove) if found[first] and remove else 0
    return found
