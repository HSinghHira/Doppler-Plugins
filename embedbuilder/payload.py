"""Turning a saved message into what Discord takes: texts filled in, embeds, cards, buttons and menus."""

import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

import discord
from discord import ui

from .errors import BuilderError
from .spec import CARDS, EMBED_TEXTS, MAX_CARD_TEXT, MAX_CONTENT, MAX_EMBED_TOTAL, UPLOAD

PREFIX = "embedbuilder:"
STYLES = {
    "primary": discord.ButtonStyle.primary, "secondary": discord.ButtonStyle.secondary,
    "success": discord.ButtonStyle.success, "danger": discord.ButtonStyle.danger,
}
PLACEHOLDERS = {
    "server": "The server's name", "members": "How many members the server has",
    "count:ROLE_ID": "How many members have a role", "boosts": "How many boosts the server has",
    "channels": "How many channels the server has", "roles": "How many roles the server has",
    "now": "Date and time of posting", "today": "Date of posting", "updated": "When a live message was last changed",
    "user": "Who pressed the button, only in private answers",
    "user_name": "Their name, only in private answers",
}
_WORD = re.compile(r"\{(server|members|boosts|channels|roles|now|today|updated|user|user_name|count:\d{15,20})\}")


@dataclass(frozen=True)
class Context:
    """What placeholders are filled in with."""

    guild: discord.Guild
    now: int                                    # When the message was posted.
    updated: int
    user: discord.Member | None = None          # Only in a private answer.


@dataclass
class Rendered:
    layout: str
    content: str | None = None
    embeds: list[discord.Embed] = field(default_factory=list)
    view: ui.View | ui.LayoutView | None = None
    uploads: list[str] = field(default_factory=list)      # Names of the files to send along.

    @property
    def empty(self) -> bool:
        return not (self.content or self.embeds or self.layout == CARDS and self.view and self.view.children)

    def payload(self) -> dict:
        """As in Discord's documentation, and as other embed builders read it."""
        payload = {}
        if self.content:
            payload["content"] = self.content
        if self.embeds:
            payload["embeds"] = [embed.to_dict() for embed in self.embeds]
        if self.view:
            payload["components"] = self.view.to_components()
        if self.layout == CARDS:
            payload["flags"] = discord.MessageFlags(components_v2=True).value
        return payload

    def look(self) -> str:
        """Changes when the message would look different."""
        whole = json.dumps([self.payload(), self.uploads], sort_keys=True)
        return hashlib.sha256(whole.encode()).hexdigest()[:32]


def fill(template: str, context: Context, *, formatted: bool = True) -> str:
    """`formatted` is for places where Discord shows formatting, mentions and times."""
    guild = context.guild

    def moment(seconds: int, style: str, plain: str) -> str:
        return f"<t:{seconds}:{style}>" if formatted else datetime.fromtimestamp(seconds, UTC).strftime(plain)

    def value(found: re.Match) -> str:
        word = found[1]
        if word.startswith("count:"):
            role = guild.get_role(int(word.removeprefix("count:")))
            return f"{len(role.members):,}" if role else "0"
        if word in ("user", "user_name"):
            if context.user is None:
                return found[0]
            if word == "user" and formatted:
                return f"<@{context.user.id}>"
            name = context.user.display_name
            return discord.utils.escape_markdown(name) if formatted else name
        if word == "server":
            return guild.name
        if word == "members":
            return f"{guild.member_count or 0:,}"
        if word == "boosts":
            return f"{guild.premium_subscription_count:,}"
        if word == "channels":
            return f"{sum(not isinstance(one, discord.CategoryChannel) for one in guild.channels):,}"
        if word == "roles":
            return f"{len(guild.roles) - 1:,}"                # Without @everyone.
        if word == "today":
            return moment(context.now, "D", "%d %B %Y").lstrip("0")
        return moment(context.updated if word == "updated" else context.now, "f", "%d %B %Y, %H:%M UTC").lstrip("0")

    # In one go, so that a server called "{members}" stays what it is.
    return _WORD.sub(value, template)


class _Renderer:
    def __init__(self, saved_id: int, context: Context):
        self.saved_id, self.context = saved_id, context
        self.uploads: list[str] = []

    def text(self, template: str) -> str:
        return fill(template, self.context)

    def plain(self, template: str, most: int) -> str:
        return fill(template, self.context, formatted=False)[:most]

    def picture(self, value: str) -> str:
        if value.startswith(UPLOAD):
            name = value.removeprefix(UPLOAD)
            if name not in self.uploads:
                self.uploads.append(name)
            return f"attachment://{name}"
        if value == "{server_icon}":
            return self.context.guild.icon.url if self.context.guild.icon else ""
        if value == "{user_avatar}":
            return self.context.user.display_avatar.url if self.context.user else ""
        return value

    # ---------------------------------------------------------------- classic

    def embed(self, spec: dict) -> discord.Embed:
        texts = {key: self.text(spec[key]) if key in ("title", "description") else self.plain(spec[key], most)
                 for key, most in EMBED_TEXTS.items()}
        embed = discord.Embed(
            title=texts["title"][:EMBED_TEXTS["title"]] or None, url=spec["url"] or None,
            description=texts["description"][:EMBED_TEXTS["description"]] or None,
            colour=int(spec["colour"][1:], 16) if spec["colour"] else None,
        )
        if spec["timestamp"]:
            embed.timestamp = (datetime.fromtimestamp(self.context.now, UTC) if spec["timestamp"] == "now"
                               else datetime.fromisoformat(spec["timestamp"]))
        if texts["author"]:
            embed.set_author(name=texts["author"], url=spec["author_url"] or None,
                             icon_url=self.picture(spec["author_icon"]) or None)
        if texts["footer"]:
            embed.set_footer(text=texts["footer"], icon_url=self.picture(spec["footer_icon"]) or None)
        if picture := self.picture(spec["thumbnail"]):
            embed.set_thumbnail(url=picture)
        if picture := self.picture(spec["image"]):
            embed.set_image(url=picture)
        for one in spec["fields"]:
            embed.add_field(name=self.text(one["name"])[:256], value=self.text(one["value"])[:1024],
                            inline=one["inline"])
        return embed

    # ------------------------------------------------------ buttons and menus

    def button(self, spec: dict) -> ui.Button:
        options = {"label": self.plain(spec["label"], 80) or None, "emoji": spec["emoji"] or None,
                   "disabled": spec["disabled"]}
        if spec["kind"] == "link":
            return ui.Button(url=spec["url"], **options)
        return ui.Button(style=STYLES[spec["style"]], custom_id=f"{PREFIX}b:{self.saved_id}:{spec['key']}", **options)

    def row(self, spec: dict) -> list[ui.Item]:
        if spec["type"] == "buttons":
            return [self.button(button) for button in spec["buttons"]]
        return [ui.Select(
            custom_id=f"{PREFIX}m:{self.saved_id}:{spec['key']}",
            placeholder=self.plain(spec["placeholder"], 150) or None,
            options=[discord.SelectOption(label=self.plain(option["label"], 100), value=option["key"],
                                          description=self.plain(option["description"], 100) or None,
                                          emoji=option["emoji"] or None) for option in spec["options"]],
        )]

    # ------------------------------------------------------------------ cards

    def block(self, spec: dict) -> ui.Item | None:
        kind = spec["type"]
        if kind == "text":
            return ui.TextDisplay(self.text(spec["text"]))
        if kind in ("buttons", "menu"):
            return ui.ActionRow(*self.row(spec))
        if kind == "line":
            return ui.Separator(visible=spec["visible"], spacing=discord.SeparatorSpacing.large if spec["large"]
                                else discord.SeparatorSpacing.small)
        if kind == "gallery":
            items = [discord.MediaGalleryItem(url, description=one["alt"] or None, spoiler=one["spoiler"])
                     for one in spec["pictures"] if (url := self.picture(one["url"]))]
            return ui.MediaGallery(*items) if items else None
        if kind == "section":
            shown = ui.TextDisplay(self.text(spec["text"]))
            if spec["beside"] == "button":
                return ui.Section(shown, accessory=self.button(spec["button"]))
            # A server without an icon has no picture to show.
            url = self.picture(spec["picture"])
            return ui.Section(shown, accessory=ui.Thumbnail(url, description=spec["alt"] or None)) if url else shown
        blocks = [item for block in spec["blocks"] if (item := self.block(block))]
        colour = int(spec["colour"][1:], 16) if spec["colour"] else None
        return ui.Container(*blocks, accent_colour=colour, spoiler=spec["spoiler"]) if blocks else None


def render(saved_id: int, spec: dict, context: Context) -> Rendered:
    """Call this while an event loop runs, which discord.py needs for buttons."""
    renderer = _Renderer(saved_id, context)
    if spec["layout"] == CARDS:
        view = ui.LayoutView(timeout=None)
        for block in spec["blocks"]:
            if item := renderer.block(block):
                view.add_item(item)
        rendered = Rendered(CARDS, view=view, uploads=renderer.uploads)
        if view.content_length() > MAX_CARD_TEXT:
            raise BuilderError("With the placeholders filled in, the texts are longer than Discord allows.")
    else:
        rendered = Rendered(spec["layout"], content=renderer.text(spec["content"]) or None,
                            embeds=[renderer.embed(embed) for embed in spec["embeds"]])
        if spec["rows"]:
            rendered.view = ui.View(timeout=None)
            for number, row in enumerate(spec["rows"]):
                for item in renderer.row(row):
                    item.row = number
                    rendered.view.add_item(item)
        rendered.uploads = renderer.uploads
        # An embed can become empty, for example when it only holds the icon of a server without one.
        rendered.embeds = [embed for embed in rendered.embeds if embed]
        if len(rendered.content or "") > MAX_CONTENT or sum(map(len, rendered.embeds)) > MAX_EMBED_TOTAL:
            raise BuilderError("With the placeholders filled in, the texts are longer than Discord allows.")
    if rendered.empty:
        raise BuilderError("There is nothing to show, because its picture does not exist.")
    if rendered.view:
        # Otherwise discord.py keeps listening for the buttons itself, also after a reload.
        rendered.view.stop()
    return rendered


def look(saved_id: int, spec: dict, context: Context) -> str:
    """{updated} does not count, or every look at a live message would be a reason to change it."""
    return render(saved_id, spec, replace(context, updated=0)).look()


def mentions(spec: dict) -> discord.AllowedMentions:
    return discord.AllowedMentions(replied_user=False, **spec["ping"])
