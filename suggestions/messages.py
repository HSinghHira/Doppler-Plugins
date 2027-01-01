"""What the bot posts in Discord."""

import discord

PREFIX = "suggestions:"
NO_MENTIONS = discord.AllowedMentions.none()
STATES = {"waiting": ("🕓", "Waiting for staff", 0xFBBF24), "open": ("🗳️", "Open for votes", 0x5865F2),
          "approved": ("✅", "Approved", 0x3FB950), "declined": ("❌", "Declined", 0xF87171),
          "done": ("🎉", "Done", 0xA371F7)}
PANEL_TITLE = "Do you have an idea?"
PANEL_TEXT = "Press the button and tell us about it. Everybody can vote on it afterwards."
PANEL_BUTTON = "Suggest something"


def one_line(text: str) -> str:
    return " ".join(text.split())


def excerpt(text: str, most: int) -> str:
    text = text.strip()
    return text if len(text) <= most else text[:most - 1].rstrip() + "…"


def plain(text: str) -> str:
    """Written by strangers, so without formatting or links."""
    return discord.utils.escape_markdown(one_line(text), ignore_links=False)


def honest(text: str) -> str:
    """Keeps lists and bold text, but a link cannot hide behind other words."""
    return text.replace("](", "]\u200b(")


def state(idea: dict) -> str:
    emoji, name, _ = STATES[idea["status"]]
    return f"{emoji} {name}"


def jump_url(guild_id: int, idea: dict) -> str:
    """Empty if the idea is not in Discord."""
    return f"https://discord.com/channels/{guild_id}/{idea['channel']}/{idea['message']}" if idea["message"] else ""


def issue_link(idea: dict) -> str:
    return f"[#{idea['issue_number']}]({idea['issue_url']})" if idea["issue_number"] else ""


def _view(*buttons: discord.ui.Button) -> discord.ui.View:
    """The buttons are answered by their custom_id, also after a restart."""
    view = discord.ui.View(timeout=None)
    for button in buttons:
        view.add_item(button)
    view.stop()     # Otherwise discord.py would listen as well.
    return view


def _button(action: str, number: int, label: str, emoji=None, style=discord.ButtonStyle.secondary):
    return discord.ui.Button(label=label, emoji=emoji, style=style, custom_id=f"{PREFIX}{action}:{number}")


def _embed(idea: dict) -> discord.Embed:
    embed = discord.Embed(title=excerpt(plain(idea["title"]), 256), description=excerpt(honest(idea["body"]), 3500),
                          colour=STATES[idea["status"]][2])
    if idea["category"]:
        embed.add_field(name="Category", value=plain(idea["category"]))
    return embed


def card(idea: dict) -> tuple[discord.Embed, discord.ui.View]:
    """The idea as everybody sees it."""
    embed = _embed(idea)
    if idea["named"]:
        embed.add_field(name="Idea by", value=f"<@{idea['user_id']}>")
    staff = _button("decide", idea["id"], "Staff", "⚙️")
    embed.set_footer(text=f"Idea #{idea['id']}")
    if idea["status"] == "open":
        return embed, _view(
            _button("up", idea["id"], str(idea["up"]), "👍", discord.ButtonStyle.success),
            _button("down", idea["id"], str(idea["down"]), "👎", discord.ButtonStyle.danger), staff)
    embed.add_field(name="Votes", value=f"👍 {idea['up']} · 👎 {idea['down']}")
    embed.add_field(name=state(idea), value=excerpt(honest(idea["answer"]), 1024) or "\u200b", inline=False)
    if link := issue_link(idea):
        embed.add_field(name="On GitHub", value=link)
    return embed, _view(staff)


def review(idea: dict) -> tuple[discord.Embed, discord.ui.View | None]:
    """The idea as staff see it before anybody else."""
    embed = _embed(idea)
    embed.add_field(name="From", value=f"<@{idea['user_id']}>" + ("" if idea["named"] else " (not shown to others)"))
    embed.set_footer(text=f"Idea #{idea['id']}")
    if idea["status"] == "waiting":
        return embed, _view(_button("show", idea["id"], "Let it through", style=discord.ButtonStyle.success),
                            _button("refuse", idea["id"], "Decline", style=discord.ButtonStyle.danger))
    by = f" by {plain(idea['decided_by'])}" if idea["decided_by"] else ""
    answer = f"\n{honest(idea['answer'])}" if idea["answer"] else ""
    embed.add_field(name="State", value=excerpt(f"{state(idea)}{by}{answer}", 1024), inline=False)
    return embed, None


def decision(idea: dict, url: str) -> discord.Embed:
    """For the channel that lists the decisions."""
    emoji, name, colour = STATES[idea["status"]]
    embed = discord.Embed(title=excerpt(f"{emoji} {name}: {plain(idea['title'])}", 256), url=url or None,
                          description=excerpt(honest(idea["answer"]), 2000) or None, colour=colour)
    embed.add_field(name="Votes", value=f"👍 {idea['up']} · 👎 {idea['down']}")
    if link := issue_link(idea):
        embed.add_field(name="On GitHub", value=link)
    embed.set_footer(text=f"Idea #{idea['id']}")
    return embed


def panel(values: dict) -> tuple[discord.Embed, discord.ui.View]:
    embed = discord.Embed(title=values["title"] or None, description=values["text"] or None, colour=0x5865F2)
    return embed, _view(_button("new", 0, values["button"], "💡", discord.ButtonStyle.primary))
