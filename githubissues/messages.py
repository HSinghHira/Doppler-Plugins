"""What the bot posts in Discord."""

import discord

from .text import excerpt, one_line

PREFIX = "githubissues:"
NO_MENTIONS = discord.AllowedMentions.none()
GREEN, PURPLE, GREY, YELLOW, RED = 0x3FB950, 0xA371F7, 0x8B949E, 0xFBBF24, 0xF87171
PANEL_TITLE = "Found a bug or have an idea?"
PANEL_TEXT = "Press the button and fill in the form. Please do not enter passwords or other secrets."
PANEL_BUTTON = "Create a report"
OUTCOMES = {"completed": "Done", "not_planned": "Not planned", "duplicate": "Duplicate"}


def plain(text: str) -> str:
    """Written by strangers, so without formatting or links."""
    return discord.utils.escape_markdown(one_line(text), ignore_links=False)


def state(report: dict) -> str:
    """In a few words, also for members."""
    match report["status"]:
        case "waiting":
            return "Waiting for staff"
        case "queued":
            return "On its way to GitHub"
        case "failed":
            return "GitHub did not accept it"
        case "rejected":
            return "Not accepted"
        case "closed":
            return OUTCOMES.get(report["outcome"], "Closed")
    return "Open"


def colour(report: dict) -> int:
    if report["status"] == "closed":
        return PURPLE if report["outcome"] in ("", "completed") else GREY
    return {"waiting": YELLOW, "open": GREEN, "failed": RED, "queued": YELLOW}.get(report["status"], GREY)


def choices(kinds: dict[int, dict]) -> discord.ui.View:
    """One button for each kind. They are answered by their custom_id, also after a restart."""
    view = discord.ui.View(timeout=None)
    for kind_id, spec in kinds.items():
        view.add_item(discord.ui.Button(
            label=spec["name"], emoji=spec["emoji"] or None, custom_id=f"{PREFIX}new:{kind_id}"))
    view.stop()     # Otherwise discord.py would listen as well.
    return view


def buttons(panel: dict, kinds: dict[int, dict]) -> discord.ui.View:
    """What is below the panel: a button for each kind, or a single one whose form asks for the category."""
    if panel["style"] == "each":
        return choices(kinds)
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label=panel["button"], emoji="📝", style=discord.ButtonStyle.primary,
                                    custom_id=f"{PREFIX}report:0"))
    view.stop()
    return view


def panel(title: str, text: str) -> discord.Embed:
    return discord.Embed(title=title or None, description=text or None, colour=GREEN)


def review(report: dict) -> tuple[discord.Embed, discord.ui.View | None]:
    embed = discord.Embed(title=excerpt(plain(report["title"]), 256), colour=colour(report),
                          description=excerpt(report["body"], 3800) or None)
    embed.add_field(name="Kind", value=plain(report["kind"]))
    embed.add_field(name="From", value=f"<@{report['user_id']}>")
    by = f" · decided by {plain(report['decided_by'])}" if report["decided_by"] else ""
    embed.add_field(name="State", value=excerpt(f"{state(report)}{by}", 1024), inline=False)
    if report["url"]:
        embed.add_field(name="Issue", value=f"[#{report['number']}]({report['url']})")
    if report["problem"]:
        embed.add_field(name="Problem", value=excerpt(report["problem"], 1024), inline=False)
    if report["status"] != "waiting":
        return embed, None
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="Create issue", style=discord.ButtonStyle.success,
                                    custom_id=f"{PREFIX}accept:{report['id']}"))
    view.add_item(discord.ui.Button(label="Reject", style=discord.ButtonStyle.danger,
                                    custom_id=f"{PREFIX}reject:{report['id']}"))
    view.stop()
    return embed, view


def listing(report: dict) -> discord.Embed:
    embed = discord.Embed(title=excerpt(f"#{report['number']} {plain(report['title'])}", 256), url=report["url"],
                          colour=colour(report))
    embed.set_footer(text=f"{report['kind']} · {report['repository']} · {state(report)}")
    return embed
