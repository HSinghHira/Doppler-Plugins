"""What a set of rules is, and how it looks in Discord.

page.html builds the same embeds for its preview and counter, in build(). Change both.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime

import discord

MAX_SETS = 10
MAX_RULES = 25  # What Discord can suggest at once for /rule.
MAX_TITLE = 100
MAX_INTRO = 1000
MAX_RULE_TITLE = 100
MAX_RULE_TEXT = 1000
MAX_FOOTER = 200
MAX_ADDRESS = 500
# Discord's own limits for one message.
MAX_EMBEDS = 10
MAX_DESCRIPTION = 4096
MAX_TOTAL = 6000
DEFAULT_COLOUR = 0x5865F2

CLASSIC, HEADLINES, QUOTES, CARDS = LOOKS = ("classic", "headlines", "quotes", "cards")
NUMBERINGS = ("number", "keycap", "paragraph", "roman", "bullet", "icon", "none")

UPLOAD = re.compile(r"upload:([0-9a-f]{32}\.(png|jpg|gif|webp))")
_CUSTOM_EMOJI = re.compile(r"<a?:\w{2,32}:(\d{15,20})>")


class RulesError(Exception):
    """An expected failure. The message is shown to whoever asked."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status  # For the dashboard page.


@dataclass(frozen=True)
class Rule:
    title: str = ""
    text: str = ""
    emoji: str = ""  # Shown in front when the numbering is "icon".


@dataclass(frozen=True)
class RuleSet:
    title: str
    intro: str = ""
    footer: str = ""
    colour: int = DEFAULT_COLOUR
    look: str = CLASSIC
    numbering: str = "number"
    # The address of a picture, or "upload:" and the name of a stored one.
    image: str = ""
    image_on_top: bool = True
    thumbnail: str = ""
    show_updated: bool = False
    rules: tuple[Rule, ...] = ()
    # Not part of what people write.
    id: int = 0
    channel_id: int = 0
    message_id: int = 0
    updated_at: int = 0

    @property
    def uploads(self) -> dict[str, str]:
        """The stored pictures this set shows, by the file name they get in Discord."""
        found = {name: UPLOAD.fullmatch(getattr(self, name)) for name in ("image", "thumbnail")}
        return {f"{name}.{match[2]}": match[1] for name, match in found.items() if match}


# ---------------------------------------------------------------------- looks


def _roman(number: int) -> str:
    text = ""
    for value, letters in ((10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        text += letters * (number // value)
        number %= value
    return text


def marker(numbering: str, number: int, rule: Rule) -> str:
    """What stands in front of a rule."""
    if numbering == "keycap":
        return "🔟" if number == 10 else "".join(f"{digit}\ufe0f\u20e3" for digit in str(number))
    return {
        "number": f"{number}.", "paragraph": f"§{number}", "roman": f"{_roman(number)}.", "bullet": "•",
        "icon": rule.emoji,
    }.get(numbering, "")


def rule_block(rules: RuleSet, number: int) -> str:
    """One rule as Discord formatting. Numbers start at 1."""
    rule = rules.rules[number - 1]
    mark = marker(rules.numbering, number, rule)
    head = " ".join(part for part in (mark, rule.title) if part)
    if not rule.title:
        body = f"**{mark}** {rule.text}" if mark else rule.text
        head = ""
    else:
        head = f"### {head}" if rules.look in (HEADLINES, CARDS) else f"**{head}**"
        body = rule.text
    if rules.look == QUOTES and body:
        body = "\n".join(f"> {line}" for line in body.split("\n"))
    return "\n".join(part for part in (head, body) if part)


def length(text: str) -> int:
    """As JavaScript counts, so that the page and the bot agree. Never less than Discord counts."""
    return len(text.encode("utf-16-le")) // 2


def _descriptions(rules: RuleSet) -> list[str]:
    """The text of each embed. Long rules go on in another one, always between two rules."""
    blocks = [rule_block(rules, number) for number in range(1, len(rules.rules) + 1)]
    if rules.look == CARDS:
        return [rules.intro, *blocks]
    pages = [rules.intro]
    for block in blocks:
        longer = f"{pages[-1]}\n\n{block}" if pages[-1] else block
        if length(longer) > MAX_DESCRIPTION:
            pages.append(block)
        else:
            pages[-1] = longer
    return pages


def build_embeds(rules: RuleSet) -> list[discord.Embed]:
    # Uploaded pictures are sent along as files, which Discord addresses by name.
    shown = {name.split(".")[0]: f"attachment://{name}" for name in rules.uploads}
    embeds = [discord.Embed(description=text or None, colour=rules.colour) for text in _descriptions(rules)]
    embeds[0].title = rules.title
    if rules.thumbnail:
        embeds[0].set_thumbnail(url=shown.get("thumbnail", rules.thumbnail))
    if rules.footer:
        embeds[-1].set_footer(text=rules.footer)
    if rules.show_updated and rules.updated_at:
        embeds[-1].timestamp = datetime.fromtimestamp(rules.updated_at, UTC)
    if rules.image:
        # A picture is always at the bottom of its embed, so a banner needs one of its own.
        if rules.image_on_top:
            embeds.insert(0, discord.Embed(colour=rules.colour))
        embeds[0 if rules.image_on_top else -1].set_image(url=shown.get("image", rules.image))
    return embeds


def check(rules: RuleSet):
    """Raise when Discord could not show these rules in one message."""
    embeds = build_embeds(rules)
    if len(embeds) > MAX_EMBEDS:
        most = MAX_EMBEDS - 1 - bool(rules.image and rules.image_on_top)
        raise RulesError(f"With a card for each rule, {most} rules fit in one message. Choose another look.")
    total = sum(length(text) for text in (rules.title, rules.footer, *_descriptions(rules)))
    if total > MAX_TOTAL:
        raise RulesError(
            f"These rules are {total - MAX_TOTAL} characters too long for one message. Shorten them, or move some "
            "to another set."
        )


# ------------------------------------------------------------------- cleaning


def clean_text(value: str, name: str, limit: int) -> str:
    value = value.replace("\r\n", "\n").strip()
    if length(value) > limit:
        raise RulesError(f"{name} can have at most {limit} characters.")
    return value


def clean_line(value: str, name: str, limit: int) -> str:
    return clean_text(" ".join(value.split()), name, limit)


def clean_title(value: str) -> str:
    value = clean_line(value, "The title", MAX_TITLE)
    if not value:
        raise RulesError("Enter a title.")
    return value


def clean_rule(title: str, text: str, emoji: str, bot) -> Rule:
    rule = Rule(
        title=clean_line(title, "A rule's name", MAX_RULE_TITLE), text=clean_text(text, "A rule's text", MAX_RULE_TEXT),
        emoji=clean_emoji(emoji, bot),
    )
    if not rule.title and not rule.text:
        raise RulesError("Every rule needs a name or a text.")
    return rule


def clean_colour(value: str) -> int:
    if not re.fullmatch(r"#?[0-9a-fA-F]{6}", value.strip()):
        raise RulesError("The colour must look like #5865F2.")
    return int(value.strip().lstrip("#"), 16)


def clean_emoji(value: str, bot) -> str:
    value = value.strip()
    custom = _CUSTOM_EMOJI.fullmatch(value)
    if custom:
        if bot.get_emoji(int(custom[1])) is None:
            raise RulesError("I can only use emojis from this server.")
    elif len(value) > 32 or re.search(r"[A-Za-z\s]", value):
        raise RulesError("Enter a single emoji, chosen from Discord's emoji picker.")
    return value


def clean_picture(value: str, name: str) -> str:
    value = value.strip()
    if not value or UPLOAD.fullmatch(value):
        return value
    # Discord fetches the picture, not the bot.
    if len(value) > MAX_ADDRESS or not re.fullmatch(r"https://[^\s/]+\.[^\s/]+(/\S*)?", value):
        raise RulesError(f"{name} must be an address that starts with https://, or an uploaded picture.")
    return value
