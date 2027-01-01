"""What a poll consists of, and checking what people enter.

A spec is a dict that can be stored as JSON:
  question, text, colour, image, channel_id, mention, thread, announce,
  kind (choice, rank or rate), options, next, most, scale, suggest,
  privacy (anonymous, staff or public), results (live, voted or end),
  roles, member_days, weights, quorum, length, repeat
`options` are {"id", "text", "by"}: an ID is never used twice in a poll, `next` is the
one that comes next, and `by` is the member who added the answer, or empty. `most` is how
many answers a member can choose, 0 for no limit. `length` is in minutes, 0 for no end,
and `repeat` in days. When it starts is not part of it.
"""

import re

from .errors import PollError
from .when import DAY, REPEATS

MENTIONS = ("none", "everyone", "here")
KINDS = ("choice", "rank", "rate")
PRIVACY = ("anonymous", "staff", "public")
RESULTS = ("live", "voted", "end")
SCALES = (5, 10)
MAX_QUESTION, MAX_TEXT, MAX_ANSWER, MAX_ADDRESS = 200, 1000, 80, 500
MAX_OPTIONS, MAX_ROLES, MAX_WEIGHTS, MAX_VOTES = 20, 10, 5, 10
MAX_ID = 99              # A ranking has to fit into the 100 characters of a button's ID.
MAX_DAYS, MAX_QUORUM, LONGEST = 3650, 100_000, 90 * 1440
SHORTEST = 5
LIMITS = {"question": MAX_QUESTION, "text": MAX_TEXT, "answer": MAX_ANSWER, "address": MAX_ADDRESS,
          "options": MAX_OPTIONS, "roles": MAX_ROLES, "weights": MAX_WEIGHTS, "votes": MAX_VOTES,
          "member_days": MAX_DAYS, "quorum": MAX_QUORUM, "length": LONGEST, "shortest": SHORTEST}
# Changing these would change what the votes that are already there mean, or what voters were promised.
FIXED = {"kind": "the kind of poll", "most": "how many answers can be chosen", "scale": "the scale",
         "privacy": "who sees the votes", "weights": "how much votes count"}
NOT_FROM_MEMBERS = re.compile(r"://|www\.|discord\.gg|<[@#a:]|@everyone|@here|\]\(", re.IGNORECASE)


def _clean(value, label: str, most: int, *, line: bool = True) -> str:
    if not isinstance(value, str):
        raise PollError(f"{label} must be text.")
    value = " ".join(value.split()) if line else value.replace("\r\n", "\n").strip()
    if len(value) > most:
        raise PollError(f"{label} can have at most {most} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise PollError(f"{label} contains characters that cannot be saved.") from None
    return value


def _number(values: dict, key: str, label: str, default: int, least: int, most: int) -> int:
    value = values.get(key, default)
    # bool is a kind of int in Python.
    if type(value) is not int or not least <= value <= most:
        raise PollError(f"{label} must be a whole number from {least} to {most}.")
    return value


def _switch(values: dict, key: str, default: bool) -> bool:
    if type(value := values.get(key, default)) is not bool:
        raise PollError(f"'{key}' must be true or false.")
    return value


def _one_of(values: dict, key: str, allowed: tuple):
    value = values.get(key, allowed[0])
    if type(value) is not type(allowed[0]) or value not in allowed:
        raise PollError(f"'{key}' must be one of: {', '.join(map(str, allowed))}.")
    return value


def _is_id(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"\d{1,19}", value, re.ASCII) is not None


def _options(found) -> list[dict]:
    """Answers as the page sends them: without an ID if they are new."""
    if not isinstance(found, list) or not all(isinstance(option, dict) for option in found):
        raise PollError("'options' must be a list of answers.")
    if len(found) > MAX_OPTIONS:
        raise PollError(f"A poll can have at most {MAX_OPTIONS} answers.")
    options, texts, ids = [], set(), set()
    for option in found:
        text, option_id = _clean(option.get("text"), "An answer", MAX_ANSWER), option.get("id")
        if not text:
            raise PollError("An answer is empty.")
        if text.casefold() in texts:
            raise PollError(f"The answer “{text}” is there twice.")
        if option_id is not None and (type(option_id) is not int or option_id in ids):
            raise PollError("An answer has an ID that is not valid.")
        texts.add(text.casefold())
        ids.add(option_id)
        options.append({"id": option_id, "text": text, "by": ""})
    return options


def _weights(found) -> list[dict]:
    if not isinstance(found, list) or len(found) > MAX_WEIGHTS:
        raise PollError(f"At most {MAX_WEIGHTS} roles can have more votes.")
    weights = {}
    for entry in found:
        if not isinstance(entry, dict) or not _is_id(entry.get("role_id")):
            raise PollError("Choose the roles that have more votes.")
        weights[entry["role_id"]] = _number(entry, "votes", "The number of votes", 2, 2, MAX_VOTES)
    return [{"role_id": role_id, "votes": votes} for role_id, votes in weights.items()]


def check(values) -> dict:
    """A complete spec, or an explanation of what is wrong. Channels, roles and the answers' IDs are left to the
    service."""
    if not isinstance(values, dict):
        raise PollError("'poll' must be a JSON object.")
    spec = {
        "question": _clean(values.get("question", ""), "The question", MAX_QUESTION),
        "text": _clean(values.get("text", ""), "The description", MAX_TEXT, line=False),
        "image": _clean(values.get("image", ""), "The picture", MAX_ADDRESS),
    }
    if not spec["question"]:
        raise PollError("Enter a question first.")
    # Discord fetches the picture, not the bot.
    if spec["image"] and not re.fullmatch(r"https://[^\s/]+\.[^\s/]+(/\S*)?", spec["image"]):
        raise PollError("The picture must be an address that starts with https://.")
    colour = values.get("colour", "#5865f2")
    if not isinstance(colour, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", colour):
        raise PollError("The colour must look like #5865F2.")
    channel_id, mention, repeat = values.get("channel_id"), values.get("mention", "none"), values.get("repeat", 0)
    if not _is_id(channel_id):
        raise PollError("Choose a channel.")
    if not _is_id(mention) and mention not in MENTIONS:
        raise PollError("That role does not exist.")
    if type(repeat) is not int or repeat and repeat not in REPEATS:
        raise PollError("A poll can repeat every 1, 7, 14 or 28 days.")
    roles = values.get("roles", [])
    if not isinstance(roles, list) or not all(map(_is_id, roles)) or len(roles) > MAX_ROLES:
        raise PollError(f"'roles' must be a list of up to {MAX_ROLES} role IDs.")
    kind = _one_of(values, "kind", KINDS)
    spec |= {
        "colour": colour.lower(), "channel_id": channel_id, "mention": mention, "repeat": repeat, "kind": kind,
        "thread": _switch(values, "thread", False), "announce": _switch(values, "announce", True),
        "privacy": _one_of(values, "privacy", PRIVACY), "results": _one_of(values, "results", RESULTS),
        "options": _options(values.get("options", [])) if kind != "rate" else [], "next": 1,
        "most": _number(values, "most", "The most answers to choose", 1, 0, MAX_OPTIONS) if kind == "choice" else 0,
        "scale": _one_of(values, "scale", SCALES) if kind == "rate" else SCALES[0],
        "suggest": _switch(values, "suggest", False) and kind != "rate",
        "roles": list(dict.fromkeys(roles)), "weights": _weights(values.get("weights", [])),
        "member_days": _number(values, "member_days", "The days on this server", 0, 0, MAX_DAYS),
        "quorum": _number(values, "quorum", "The number of members who have to vote", 0, 0, MAX_QUORUM),
        "length": _number(values, "length", "The length in minutes", 1440, 0, LONGEST),
    }
    least = 1 if spec["suggest"] else 2
    if kind != "rate" and len(spec["options"]) < least:
        raise PollError("Enter at least two answers." if least == 2 else "Enter at least one answer.")
    if 0 < spec["length"] < SHORTEST:
        raise PollError(f"A poll must run for at least {SHORTEST} minutes.")
    if repeat and not 0 < spec["length"] <= repeat * 1440:
        raise PollError("A poll that repeats must end before the next one starts.")
    return spec


def number_options(spec: dict, before: dict | None, seen=None):
    """Give new answers an ID, and keep those that the poll already has. `seen` is the next ID that the page knew:
    answers from there on were added by members in the meantime, so nobody has decided to remove them."""
    known = {option["id"]: option for option in before["options"]} if before else {}
    spec["next"] = before["next"] if before else 1
    if type(seen) is int:
        here = {option["id"] for option in spec["options"]}
        spec["options"] += [option for option in known.values() if option["id"] >= seen and option["id"] not in here]
        if len(spec["options"]) > MAX_OPTIONS:
            raise PollError(f"Members added answers in the meantime, and a poll can have at most {MAX_OPTIONS}.", 409)
    for option in spec["options"]:
        if option["id"] is None:
            add_id(spec, option)
        elif option["id"] in known:
            option["by"] = known[option["id"]]["by"]
        else:
            raise PollError("One of the answers was removed in the meantime. Refresh the page.", 409)


def add_id(spec: dict, option: dict):
    if spec["next"] > MAX_ID:
        raise PollError("This poll has had too many different answers. Create a new one instead.")
    option["id"] = spec["next"]
    spec["next"] += 1


def member_answer(spec: dict, text) -> str:
    """An answer that a member adds. Strangers write it, so it must not advertise or mention."""
    text = _clean(text, "An answer", MAX_ANSWER)
    if not text:
        raise PollError("Write an answer first.")
    if NOT_FROM_MEMBERS.search(text):
        raise PollError("Answers cannot contain links or mentions.")
    if any(option["text"].casefold() == text.casefold() for option in spec["options"]):
        raise PollError("That answer is already there. Vote for it instead.")
    if len(spec["options"]) >= MAX_OPTIONS:
        raise PollError("This poll has as many answers as it can have.")
    return text


def answers(spec: dict) -> list[dict]:
    """What can be voted for, also for a rating."""
    if spec["kind"] == "rate":
        return [{"id": number, "text": str(number), "by": ""} for number in range(1, spec["scale"] + 1)]
    return spec["options"]


def most(spec: dict) -> int:
    """How many answers one member can choose."""
    if spec["kind"] == "rate":
        return 1
    number = len(spec["options"])
    return min(spec["most"] or number, number)


def direct(spec: dict) -> bool:
    """Whether each answer has its own button below the poll."""
    return spec["kind"] == "rate" or spec["kind"] == "choice" and spec["most"] == 1


def check_start(starts_at, now: float) -> int:
    if type(starts_at) is not int:
        raise PollError("Choose when it starts.")
    if starts_at < now + 55:   # The time it takes to press Save.
        raise PollError("The start must be at least a minute from now.")
    if starts_at > now + 366 * DAY:
        raise PollError("The start can be a year from now at most.")
    return starts_at
