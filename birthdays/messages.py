"""Turning the operator's text into the messages of the day."""

import re

import discord

DEFAULT = "🎂 Happy birthday, {members}! Have a wonderful day! 🎉"
COLOUR = 0x4F46E5
MOST_MEMBERS = 40
MAX_TEXT, MAX_CARD = 2000, 4096


def plain(name: str) -> str:
    """A name that cannot format text, notify anybody or turn into a link."""
    text = discord.utils.escape_mentions(discord.utils.escape_markdown(" ".join(name.split()), ignore_links=False))
    return text.replace("/", "/\u200b")


def listed(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


def fill(template: str, people: list[tuple], server: str) -> str:
    def entries(name) -> str:
        return listed([name(member) + (f" (turns {age})" if age else "") for member, age in people])

    values = {
        "members": entries(lambda member: member.mention),
        "names": entries(lambda member: plain(member.display_name)),
        "count": str(len(people)),
        "server": server,
    }
    # In one go, so that a name such as "{server}" stays what it is.
    return re.sub(r"\{(members|names|count|server)\}", lambda found: values[found[1]], template).strip()


def compose(template: str, people: list[tuple], server: str, *, card: bool, ping: bool,
            role: discord.Role | None = None) -> list[tuple[list, dict]]:
    """Messages for everybody in `people`, which holds members and the age they turn, or None.

    Each comes as the members it is about and the arguments for send().
    """
    messages, start = [], 0
    while start < len(people):
        size = MOST_MEMBERS
        while True:
            group = people[start:start + size]
            members, text = [member for member, _ in group], fill(template, group, server)
            head = [role.mention] if role and not messages else []
            if len(text) + len(" ".join(head)) < (MAX_CARD if card else MAX_TEXT) or size == 1:
                break
            size //= 2
        options = {"allowed_mentions": discord.AllowedMentions(
            everyone=False, replied_user=False, users=members if ping else False, roles=[role] if head else False,
        )}
        if card:
            embed = discord.Embed(description=text[:MAX_CARD], color=COLOUR)
            if len(members) == 1:
                embed.set_thumbnail(url=members[0].display_avatar.url)
            # Mentions inside a card do not notify, so members are named above it, too.
            if ping:
                head += [member.mention for member in members]
            options |= {"content": " ".join(head) or None, "embed": embed}
        else:
            options["content"] = "\n".join([*head, text])[:MAX_TEXT]
        messages.append((members, options))
        start += size
    return messages
