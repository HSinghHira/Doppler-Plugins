"""What the bot posts in Discord."""

import discord

PREFIX = "applications:"
NO_MENTIONS = discord.AllowedMentions.none()
GREEN, GREY, YELLOW, RED, BLUE = 0x4ADE80, 0x8B949E, 0xFBBF24, 0xF87171, 0x5865F2
PANEL_TITLE = "Join our team"
PANEL_TEXT = "Choose what you would like to do and fill in the form. Only staff can read your answers."
STATES = {"waiting": "Waiting for staff", "accepted": "Accepted", "rejected": "Rejected", "withdrawn": "Withdrawn",
          "left": "Left the server"}
COLOURS = {"waiting": YELLOW, "accepted": GREEN, "rejected": RED}
MAX_TEXT = 3900              # An embed's text may have 4,096 characters.


def excerpt(text: str, most: int) -> str:
    return text if len(text) <= most else text[:most - 1].rstrip() + "…"


def plain(text: str) -> str:
    """Written by strangers, so without formatting or links, and on one line."""
    return discord.utils.escape_markdown(" ".join(text.split()), ignore_links=False)


def title(position: dict) -> str:
    return f"{position['emoji']} {position['name']}".strip()


def _quote(answer: str) -> str:
    # Addresses stay as they are, so that staff can open them. Text that hides one does not.
    lines = discord.utils.escape_markdown(answer).splitlines()
    return "\n".join(f"> {line}" for line in lines) or "> -# No answer"


def _answers(answers: list, most: int | None = None) -> list[str]:
    return [f"**{plain(question)}**\n{_quote(answer if most is None else excerpt(answer, most))}"
            for question, answer in answers]


def shortened(answers: list) -> tuple[str, bool]:
    """All answers in one embed, and whether some had to be cut for that."""
    for most in (None, 600, 300, 150, 60):
        text = "\n\n".join(_answers(answers, most))
        if len(text) <= MAX_TEXT:
            return text, most is not None
    return excerpt(text, MAX_TEXT), True


def pages(answers: list) -> list[str]:
    """Everything that was written, in as few texts as possible."""
    found = [""]
    for block in _answers(answers):
        while block:
            part, block = block[:MAX_TEXT], block[MAX_TEXT:]
            if found[-1] and len(found[-1]) + len(part) + 2 > MAX_TEXT:
                found.append("")
            found[-1] += ("\n\n" if found[-1] else "") + part
    return found


def choices(positions: dict[int, dict]) -> discord.ui.View:
    """A button for each open position. They are answered by their custom_id, also after a restart."""
    view = discord.ui.View(timeout=None)
    for position_id, position in positions.items():
        if position["open"]:
            view.add_item(discord.ui.Button(label=position["name"], emoji=position["emoji"] or None,
                                            style=discord.ButtonStyle.primary,
                                            custom_id=f"{PREFIX}apply:{position_id}"))
    if not view.children:
        view.add_item(discord.ui.Button(label="Applications are closed", disabled=True, custom_id=f"{PREFIX}closed:0"))
    view.stop()     # Otherwise discord.py would listen as well.
    return view


def panel(heading: str, text: str, positions: dict[int, dict]) -> discord.Embed:
    embed = discord.Embed(title=heading or None, description=text or None, colour=BLUE)
    for position in positions.values():
        if position["open"] and position["description"]:
            embed.add_field(name=title(position), value=position["description"], inline=False)
    return embed


def review(application: dict, member=None) -> tuple[discord.Embed, discord.ui.View | None]:
    """The application for staff, with buttons while it waits."""
    status = application["status"]
    text, cut = shortened(application["answers"])
    embed = discord.Embed(title=excerpt(f"{application['position']}: {plain(application['name'])}", 256),
                          colour=COLOURS.get(status, GREY),
                          description=text or "-# The answers are deleted.")
    embed.add_field(name="From", value=f"<@{application['user_id']}>")
    if member is not None and member.joined_at:
        embed.add_field(name="On the server since", value=discord.utils.format_dt(member.joined_at, "R"))
    if member is not None:
        embed.add_field(name="Account created", value=discord.utils.format_dt(member.created_at, "R"))
    by = f" by {plain(application['decided_by'])}" if application["decided_by"] else ""
    embed.add_field(name="State", value=f"{STATES[status]}{by}", inline=False)
    if application["note"]:
        embed.add_field(name="Message to the member", value=excerpt(application["note"], 1024), inline=False)
    embed.set_footer(text=f"Application {application['id']}")
    view = discord.ui.View(timeout=None)
    if status == "waiting":
        view.add_item(discord.ui.Button(label="Accept", style=discord.ButtonStyle.success,
                                        custom_id=f"{PREFIX}accept:{application['id']}"))
        view.add_item(discord.ui.Button(label="Reject", style=discord.ButtonStyle.danger,
                                        custom_id=f"{PREFIX}reject:{application['id']}"))
    if cut:
        view.add_item(discord.ui.Button(label="Read everything", custom_id=f"{PREFIX}read:{application['id']}"))
    view.stop()
    return embed, view if view.children else None
