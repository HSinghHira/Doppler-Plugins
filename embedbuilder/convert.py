"""Reading messages that were made elsewhere: in Discord, or in another embed builder.

Takes the form from Discord's documentation, and backups and links of builders that use it, such as Discohook.
What this plugin cannot keep is left out and named, rather than failing.
"""

import base64
import binascii
import json
import re
from urllib.parse import parse_qs, urlsplit

from .errors import BuilderError
from .spec import CARDS, CLASSIC, pressable

OWN = "doppler_embed_builder"
MAX_TEXT = 400_000
LINK = re.compile(
    r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(\d{15,20})/(\d{15,20})/(\d{15,20})/?", re.ASCII)
STYLES = {1: "primary", 2: "secondary", 3: "success", 4: "danger"}
COMPONENTS_V2 = 1 << 15


def _get(values: dict, key: str, kind: type, default):
    value = values.get(key)
    return value if isinstance(value, kind) and (kind is not int or not isinstance(value, bool)) else default


def _text(values: dict, key: str) -> str:
    return _get(values, key, str, "")


def _dicts(values: dict, key: str) -> list[dict]:
    return [one for one in _get(values, key, list, []) if isinstance(one, dict)]


def _colour(values: dict, key: str) -> str:
    colour = values.get(key)
    if isinstance(colour, str) and re.fullmatch(r"#?[0-9a-fA-F]{6}", colour):
        return "#" + colour.lstrip("#").lower()
    return f"#{colour:06x}" if type(colour) is int and 0 <= colour <= 0xFFFFFF else ""


class Reader:
    """Reads one message. `left_out` says what got lost."""

    def __init__(self):
        self.left_out: list[str] = []

    def lost(self, what: str):
        if what not in self.left_out:
            self.left_out.append(what)

    def url(self, values, key: str = "url") -> str:
        url = _text(values, key).strip() if isinstance(values, dict) else ""
        if not url or re.fullmatch(r"https?://[^\s/]+\.[^\s/]+(/\S*)?", url):
            return url
        self.lost("Pictures or links that only worked in the other message.")
        return ""

    def message(self, data: dict) -> dict:
        components = _dicts(data, "components")
        cards = bool(_get(data, "flags", int, 0) & COMPONENTS_V2) or any(one.get("type") != 1 for one in components)
        spec = {"layout": CARDS if cards else CLASSIC}
        sender = {"name": _text(data, "username"), "avatar": self.url(data, "avatar_url")}
        if sender["name"] or sender["avatar"]:
            spec["sender"] = sender
        if _get(data, "attachments", list, []):
            self.lost("Attached files. Upload pictures again in the editor.")
        if cards:
            return {**spec, "blocks": self.blocks(components)}
        embeds = _dicts(data, "embeds")
        if not embeds and isinstance(data.get("embed"), dict):
            embeds = [data["embed"]]
        return {**spec, "content": _text(data, "content"), "embeds": [self.embed(one) for one in embeds],
                "rows": self.blocks(components)}

    def embed(self, data: dict) -> dict:
        author, footer = _get(data, "author", dict, {}), _get(data, "footer", dict, {})
        timestamp = _text(data, "timestamp")
        return {
            "title": _text(data, "title"), "url": self.url(data), "description": _text(data, "description"),
            "colour": _colour(data, "color"), "author": _text(author, "name"), "author_url": self.url(author),
            "author_icon": self.url(author, "icon_url"), "footer": _text(footer, "text"),
            "footer_icon": self.url(footer, "icon_url"), "thumbnail": self.url(data.get("thumbnail")),
            "image": self.url(data.get("image")), "timestamp": timestamp.replace("Z", "+00:00"),
            "fields": [{"name": _text(one, "name"), "value": _text(one, "value"),
                        "inline": _get(one, "inline", bool, False)} for one in _dicts(data, "fields")],
        }

    # ------------------------------------------------------------- components

    def blocks(self, components: list[dict]) -> list[dict]:
        return [block for one in components if (block := self.block(one)) is not None]

    def block(self, data: dict) -> dict | None:
        kind = data.get("type")
        if kind == 1:
            return self.row(_dicts(data, "components"))
        if kind == 10:
            return {"type": "text", "text": _text(data, "content")}
        if kind == 9:
            return self.section(data)
        if kind == 12:
            pictures = [{"url": url, "alt": _text(one, "description"), "spoiler": _get(one, "spoiler", bool, False)}
                        for one in _dicts(data, "items") if (url := self.url(one.get("media")))]
            return {"type": "gallery", "pictures": pictures} if pictures else None
        if kind == 14:
            return {"type": "line", "visible": _get(data, "divider", bool, True), "large": data.get("spacing") == 2}
        if kind == 17:
            blocks = self.blocks(_dicts(data, "components"))
            return {"type": "group", "colour": _colour(data, "accent_color"), "blocks": blocks,
                    "spoiler": _get(data, "spoiler", bool, False)} if blocks else None
        self.lost("Parts that this builder does not have, such as attached files.")
        return None

    def section(self, data: dict) -> dict:
        texts = "\n".join(_text(one, "content") for one in _dicts(data, "components"))
        beside = _get(data, "accessory", dict, {})
        if beside.get("type") == 2 and (button := self.button(beside)):
            return {"type": "section", "text": texts, "beside": "button", "button": button}
        if beside.get("type") == 11 and (url := self.url(beside.get("media"))):
            return {"type": "section", "text": texts, "beside": "picture", "picture": url,
                    "alt": _text(beside, "description")}
        return {"type": "text", "text": texts}

    def row(self, items: list[dict]) -> dict | None:
        if items and items[0].get("type") == 3:
            self.lost("What its menus do. Choose it again in the editor.")
            return {"type": "menu", "placeholder": _text(items[0], "placeholder"), "options": [
                {"label": _text(one, "label"), "description": _text(one, "description"), "emoji": self.emoji(one)}
                for one in _dicts(items[0], "options")]}
        buttons = [button for one in items if one.get("type") == 2 and (button := self.button(one))]
        if len(buttons) < len(items):
            self.lost("Menus or buttons of a kind that this builder does not have.")
        return {"type": "buttons", "buttons": buttons} if buttons else None

    def button(self, data: dict) -> dict | None:
        button = {"label": _text(data, "label"), "emoji": self.emoji(data),
                  "disabled": _get(data, "disabled", bool, False)}
        if data.get("style") == 5:
            url = self.url(data)
            return {**button, "kind": "link", "url": url} if url else None
        if data.get("style") not in STYLES:
            return None
        self.lost("What its buttons do. Choose it again in the editor.")
        return {**button, "kind": "press", "style": STYLES[data["style"]]}

    @staticmethod
    def emoji(data: dict) -> str:
        emoji = _get(data, "emoji", dict, {})
        number, name = emoji.get("id"), _text(emoji, "name")
        if number:
            return f"<{'a' if emoji.get('animated') is True else ''}:{name or 'emoji'}:{number}>"
        return name


def _from_link(address: str) -> dict | None:
    """Builders put a whole message into a link. Nothing is asked from their website."""
    try:
        parts = urlsplit(address)
        query = parse_qs(parts.query)
    except ValueError:
        return None
    if not (coded := query.get("data")):
        return None
    try:
        raw = base64.urlsafe_b64decode(coded[0].replace("+", "-").replace("/", "_").rstrip("=") + "=" * (
            -len(coded[0].rstrip("=")) % 4))
        return json.loads(raw)
    except (ValueError, binascii.Error, RecursionError):
        return None


def parse(text: str) -> tuple[dict, str, list[str]]:
    """A message from what somebody pasted, its name if it has one, and what got lost."""
    text = text.strip()
    if len(text) > MAX_TEXT:
        raise BuilderError("That is too long for a message.", 413)
    if text.startswith(("http://", "https://")):
        data = _from_link(text)
        if data is None:
            raise BuilderError("This link does not contain the message itself. Open it, copy the JSON data there, "
                               "and paste that here.")
    else:
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            raise BuilderError("That is neither a link to a Discord message nor valid JSON.") from None
    if isinstance(data, list) and data and all(isinstance(one, dict) for one in data):
        data = {"embeds": data}
    if not isinstance(data, dict):
        raise BuilderError("There is no message in this JSON.")
    if OWN in data:
        return _own(data.get("message"))
    return _others(data)


def _own(message) -> tuple[dict, str, list[str]]:
    if not isinstance(message, dict):
        raise BuilderError("There is no message in this JSON.")
    return message, _text(message, "name"), []


def _others(data: dict) -> tuple[dict, str, list[str]]:
    reader, name = Reader(), ""
    if backups := _dicts(data, "backups"):
        if len(backups) > 1:
            reader.lost(f"{len(backups) - 1} more messages in the backup. Only the first one was read.")
        data, name = backups[0], _text(backups[0], "name")
    if messages := _dicts(data, "messages"):
        if len(messages) > 1:
            reader.lost(f"{len(messages) - 1} more messages. Only the first one was read.")
        data = messages[0].get("data", messages[0])
        if not isinstance(data, dict):
            raise BuilderError("There is no message in this JSON.")
    if not any(key in data for key in ("content", "embeds", "embed", "components")):
        # Somebody may have copied just one embed.
        if not any(key in data for key in ("title", "description", "fields", "image", "author", "footer")):
            raise BuilderError("There is no message in this JSON.")
        data = {"embeds": [data]}
    return reader.message(data), name, reader.left_out


def without_targets(spec: dict) -> bool:
    """Take out what buttons open, which is another message here. Returns whether there was any."""
    found = [one for _, one in pressable(spec) if one["show"]]
    for one in found:
        one["show"] = ""
    return bool(found)


def custom_ids(components: list[dict]) -> list[str]:
    """The IDs of all buttons and menus in a message, by which their bot or plugin knows them."""
    found = []
    for one in components:
        if isinstance(one, dict):
            found += [one["custom_id"]] if one.get("custom_id") else []
            found += custom_ids(_get(one, "components", list, []) + [one.get("accessory")])
    return found
