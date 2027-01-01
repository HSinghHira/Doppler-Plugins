"""What members see when a reminder is due."""

from datetime import UTC, datetime

import discord

PREFIX = "reminders:"
COLOUR = 0x5865F2
LATE = 10 * 60
MAX_TEXT = 1000
SNOOZES = {"10": "In 10 minutes", "60": "In 1 hour", "day": "Tomorrow"}


def one_line(text: str, most: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= most else text[:most - 1].rstrip() + "…"


def plain(text: str, most: int) -> str:
    """In a line of its own, without formatting or links."""
    return discord.utils.escape_markdown(one_line(text, most), ignore_links=False)


def _view(*buttons: discord.ui.Button) -> discord.ui.View:
    # Without waiting for answers: the cog answers by custom_id, also after a restart.
    view = discord.ui.View(timeout=None)
    for button in buttons:
        view.add_item(button)
    view.stop()
    return view


def _button(action: str, reminder_id: int, label: str, style=discord.ButtonStyle.secondary) -> discord.ui.Button:
    return discord.ui.Button(label=label, style=style, custom_id=f"{PREFIX}{action}:{reminder_id}")


def buttons(reminder: dict) -> discord.ui.View:
    found = [_button(f"snooze-{key}", reminder["id"], label) for key, label in SNOOZES.items()]
    found.append(_button("done", reminder["id"], "Done", discord.ButtonStyle.success))
    if reminder["repeat"]:
        found.append(_button("stop", reminder["id"], "Stop repeating", discord.ButtonStyle.danger))
    return _view(*found)


def card(reminder: dict, due: int, now: float, note: str = "") -> discord.Embed:
    embed = discord.Embed(title="🔔 Reminder", description=reminder["text"] or None, colour=COLOUR)
    if reminder["link"]:
        embed.add_field(name="Message", value=reminder["link"], inline=False)
    if now - due > LATE:
        note = f"This was due <t:{due}:R>, but the bot could not send it then. {note}"
    if note:
        embed.add_field(name="Note", value=note.strip(), inline=False)
    embed.set_footer(text="You asked for this")
    embed.timestamp = datetime.fromtimestamp(reminder["created_at"], UTC)
    return embed


def closed(reminder: dict) -> dict:
    """For the channel, when direct messages do not arrive. Says nothing about what the reminder is."""
    return {
        "content": f"🔔 <@{reminder['user_id']}>, you have a reminder, but I cannot send you direct messages. "
                   "Only you can open it.",
        "view": _view(_button("show", reminder["id"], "Show my reminder", discord.ButtonStyle.primary)),
        "allowed_mentions": only(reminder["user_id"]),
    }


def only(user_id: int) -> discord.AllowedMentions:
    return discord.AllowedMentions(everyone=False, roles=False, users=[discord.Object(user_id)])
