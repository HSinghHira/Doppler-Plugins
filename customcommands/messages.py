"""Turning a spec into an answer in Discord."""

import random
import re

import discord

from .spec import answers

NO_MENTIONS = discord.AllowedMentions.none()
PLACEHOLDERS = ("user", "name", "member", "input", "server", "members", "channel")
chance = random.SystemRandom()


def plain(text: str) -> str:
    """Text from a stranger that cannot format anything or turn into a link."""
    # Brackets are set aside first, because the library escapes only some of them.
    text = " ".join(text.split()).translate({ord("["): "\ue000", ord("]"): "\ue001"})
    text = discord.utils.escape_markdown(text, ignore_links=False).replace("/", "/\u200b")
    return text.replace("\ue000", "\\[").replace("\ue001", "\\]")


def values_for(interaction: discord.Interaction, member=None, text: str | None = None) -> dict[str, str]:
    guild, user = interaction.guild, interaction.user
    return {
        "user": user.mention, "name": plain(user.display_name), "member": member.mention if member else "",
        "input": plain(text or ""), "server": plain(guild.name), "members": f"{guild.member_count or 0:,}",
        "channel": f"<#{interaction.channel_id}>",
    }


def fill(template: str, values: dict[str, str]) -> str:
    # In one go, so that a member called "{server}" stays what they are.
    return re.sub(rf"\{{({'|'.join(PLACEHOLDERS)})\}}", lambda found: values[found[1]], template)


def compose(spec: dict, values: dict[str, str]) -> dict:
    """The arguments for send_message(). Nobody is ever notified."""
    choices = answers(spec["text"])
    text = fill(chance.choice(choices), values) if choices else ""
    options = {"allowed_mentions": NO_MENTIONS, "ephemeral": spec["private"]}
    if spec["style"] == "text":
        return {**options, "content": text[:2000]}
    embed = discord.Embed(
        # Discord shows mentions in an embed's text, but not in its title.
        title=fill(spec["title"], values)[:256] or None, description=text[:4096] or None,
        colour=int(spec["colour"][1:], 16),
    )
    if spec["image"]:
        embed.set_image(url=spec["image"])
    return {**options, "embed": embed}


def roll(dice: str) -> tuple[list[int], int, int] | None:
    """The dice, what is added and the total of something like "2d6+1". None when it is not that."""
    match = re.fullmatch(r"(\d{0,2})d(\d{1,4})([+-]\d{1,4})?", dice.replace(" ", "").lower(), re.ASCII)
    if match is None:
        return None
    number, sides, more = int(match[1] or 1), int(match[2]), int(match[3] or 0)
    if not 1 <= number <= 20 or not 2 <= sides <= 1000:
        return None
    rolled = [chance.randint(1, sides) for _ in range(number)]
    return rolled, more, sum(rolled) + more
