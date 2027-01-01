"""What a message consists of, and checking what people enter.

A spec is a dict that can be stored as JSON:
  name, layout, sender {name, avatar}, ping {everyone, roles, users}, live
  layout "classic": content, embeds [...], rows [...]
  layout "cards":   blocks [...], which are Discord's newer message components

A row is {"type": "buttons", "buttons": [...]} or {"type": "menu", "key", "placeholder", "options": [...]}.
A block is a row, or has the type "text", "section", "gallery", "line" or "group". Groups hold other blocks.

Buttons and menu entries have a `key` that stays the same when the message is changed, so that copies
which were posted earlier keep working.
"""

import re
import secrets
from datetime import datetime

from .errors import BuilderError

CLASSIC, CARDS = "classic", "cards"
LAYOUTS = (CLASSIC, CARDS)
STYLES = ("primary", "secondary", "success", "danger")
MAX_NAME = 80
MAX_CONTENT = 2000
MAX_EMBEDS, MAX_FIELDS, MAX_EMBED_TOTAL = 10, 25, 6000
MAX_ROWS, MAX_BUTTONS, MAX_OPTIONS = 5, 5, 25
MAX_PARTS, MAX_CARD_TEXT, MAX_GALLERY = 40, 4000, 10
MAX_ROLES, MAX_ANSWER = 10, 2000
MAX_ADDRESS = 2000
MAX_SENDER = 80
EMBED_TEXTS = {"title": 256, "description": 4096, "author": 256, "footer": 2048}
EMBED_LINKS = ("url", "author_url")
EMBED_PICTURES = ("author_icon", "thumbnail", "image", "footer_icon")
MAX_FIELD_NAME, MAX_FIELD_VALUE = 256, 1024
MAX_LABEL, MAX_OPTION_LABEL, MAX_OPTION_TEXT, MAX_PLACEHOLDER = 80, 100, 100, 150
MAX_ALT = 1024
ROLE_LISTS = ("give", "take", "switch")
LIMITS = {
    "name": MAX_NAME, "content": MAX_CONTENT, "embeds": MAX_EMBEDS, "fields": MAX_FIELDS,
    "embed_total": MAX_EMBED_TOTAL, "rows": MAX_ROWS, "buttons": MAX_BUTTONS, "options": MAX_OPTIONS,
    "parts": MAX_PARTS, "card_text": MAX_CARD_TEXT, "gallery": MAX_GALLERY, "roles": MAX_ROLES,
    "answer": MAX_ANSWER, "address": MAX_ADDRESS, "sender": MAX_SENDER, **EMBED_TEXTS,
    "field_name": MAX_FIELD_NAME, "field_value": MAX_FIELD_VALUE, "label": MAX_LABEL,
    "option_label": MAX_OPTION_LABEL, "option_text": MAX_OPTION_TEXT, "placeholder": MAX_PLACEHOLDER, "alt": MAX_ALT,
}

UPLOAD = "upload:"
PICTURE_WORDS = ("{server_icon}", "{user_avatar}")
_WEB = re.compile(r"https?://[^\s/]+\.[^\s/]+(/\S*)?")
_UPLOAD = re.compile(rf"{UPLOAD}[0-9a-f]{{32}}\.(png|jpg|gif|webp)")
_KEY = re.compile(r"[a-z0-9]{4,16}")
_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")
_CUSTOM_EMOJI = re.compile(r"<a?:\w{2,32}:\d{15,20}>", re.ASCII)


def _dict(value, label: str) -> dict:
    if not isinstance(value, dict):
        raise BuilderError(f"{label} must be a JSON object.")
    return value


def _list(values: dict, key: str, label: str, most: int) -> list:
    value = values.get(key, [])
    if not isinstance(value, list):
        raise BuilderError(f"{label} must be a list.")
    if len(value) > most:
        raise BuilderError(f"There can be at most {most} {label}.")
    return value


def text(values: dict, key: str, label: str, most: int, *, line: bool = False) -> str:
    value = values.get(key, "")
    if not isinstance(value, str):
        raise BuilderError(f"{label} must be text.")
    value = " ".join(value.split()) if line else value.replace("\r\n", "\n").strip()
    if len(value) > most:
        raise BuilderError(f"{label} can have at most {most} characters. It has {len(value)}.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise BuilderError(f"{label} contains characters that cannot be saved.") from None
    return value


def _flag(values: dict, key: str, default: bool = False) -> bool:
    value = values.get(key, default)
    if not isinstance(value, bool):
        raise BuilderError(f"'{key}' must be true or false.")
    return value


def _link(values: dict, key: str, label: str) -> str:
    value = text(values, key, label, MAX_ADDRESS, line=True)
    if value and not _WEB.fullmatch(value):
        raise BuilderError(f"{label} must be an address that starts with https://.")
    return value


def _picture(values: dict, key: str, label: str, *, uploads: bool = True) -> str:
    """A web address, an uploaded picture, or a word that stands for a picture Discord has."""
    value = text(values, key, label, MAX_ADDRESS, line=True)
    if not value or value in PICTURE_WORDS or uploads and _UPLOAD.fullmatch(value) or _WEB.fullmatch(value):
        return value
    raise BuilderError(f"{label} must be an address that starts with https://"
                       f"{', or an uploaded picture' if uploads else ''}.")


def _colour(values: dict) -> str:
    value = values.get("colour", "")
    if not isinstance(value, str) or value and not _COLOUR.fullmatch(value):
        raise BuilderError("A colour must look like #5865F2.")
    return value.lower()


def _emoji(values: dict) -> str:
    value = text(values, "emoji", "An emoji", 64, line=True)
    if not value or _CUSTOM_EMOJI.fullmatch(value):
        return value
    # Whether it really is one, Discord knows best. This catches words and half an emoji's code.
    if len(value) > 20 or re.search(r"[A-Za-z<>:\s]", value) or value.isascii() and len(value) == 1:
        raise BuilderError(f"“{value}” is not an emoji. Use one such as 🎉, or one of this server's.")
    return value


def _id(value, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,19}", value, re.ASCII):
        raise BuilderError(f"{label} must be an ID.")
    return value


class _Checker:
    """Goes through one message, and counts what Discord limits for the message as a whole."""

    def __init__(self):
        self.keys: set[str] = set()
        self.parts = self.card_text = 0

    def key(self, values: dict) -> str:
        key = values.get("key")
        if not isinstance(key, str) or not _KEY.fullmatch(key) or key in self.keys:
            key = secrets.token_hex(4)
        self.keys.add(key)
        return key

    # ---------------------------------------------------------------- actions

    def actions(self, values: dict, label: str) -> dict:
        """What happens after a press, for a button or an entry of a menu."""
        show, needs = values.get("show", ""), values.get("needs", "")
        actions = {
            "answer": text(values, "answer", f"The answer of “{label}”", MAX_ANSWER),
            "show": _id(show, "The message to show") if show else "",
            "needs": _id(needs, "The role that is needed") if needs else "",
        }
        for key in ROLE_LISTS:
            actions[key] = list(dict.fromkeys(_id(role, "A role") for role in _list(values, key, "roles", MAX_ROLES)))
        chosen = [role for key in ROLE_LISTS for role in actions[key]]
        if len(chosen) != len(set(chosen)):
            raise BuilderError(f"“{label}” does two different things with the same role.")
        return actions

    def button(self, values) -> dict:
        values = _dict(values, "A button")
        label, emoji = text(values, "label", "The text of a button", MAX_LABEL, line=True), _emoji(values)
        if not label and not emoji:
            raise BuilderError("Every button needs a text or an emoji.")
        self.parts += 1
        kind = values.get("kind", "press")
        if kind not in ("press", "link"):
            raise BuilderError("A button must be a link or do something.")
        button = {"kind": kind, "key": self.key(values), "label": label, "emoji": emoji,
                  "disabled": _flag(values, "disabled")}
        if kind == "link":
            if not (url := _link(values, "url", f"The link of “{label or emoji}”")):
                raise BuilderError(f"Enter where the button “{label or emoji}” leads.")
            if len(url) > 512:
                raise BuilderError("The link of a button can have at most 512 characters.")
            return {**button, "url": url}
        style = values.get("style", "secondary")
        if style not in STYLES:
            raise BuilderError("A button has no such colour.")
        return {**button, "style": style, **self.actions(values, label or emoji)}

    def option(self, values) -> dict:
        values = _dict(values, "An entry of a menu")
        if not (label := text(values, "label", "The text of a menu entry", MAX_OPTION_LABEL, line=True)):
            raise BuilderError("Every entry of a menu needs a text.")
        return {"key": self.key(values), "label": label, "emoji": _emoji(values),
                "description": text(values, "description", "The line below a menu entry", MAX_OPTION_TEXT, line=True),
                **self.actions(values, label)}

    def row(self, values: dict) -> dict:
        self.parts += 1
        if values["type"] == "buttons":
            buttons = [self.button(button) for button in _list(values, "buttons", "buttons in a row", MAX_BUTTONS)]
            if not buttons:
                raise BuilderError("There is an empty row of buttons. Add a button or remove the row.")
            return {"type": "buttons", "buttons": buttons}
        self.parts += 1
        options = [self.option(option) for option in _list(values, "options", "entries in a menu", MAX_OPTIONS)]
        if not options:
            raise BuilderError("There is an empty menu. Add an entry or remove the menu.")
        return {"type": "menu", "key": self.key(values), "options": options,
                "placeholder": text(values, "placeholder", "The text on a menu", MAX_PLACEHOLDER, line=True)}

    # ----------------------------------------------------------------- blocks

    def _shown(self, values: dict, what: str) -> str:
        if not (shown := text(values, "text", what, MAX_CARD_TEXT)):
            raise BuilderError(f"{what} is empty. Write something or remove it.")
        self.parts += 1
        self.card_text += len(shown)
        return shown

    def block(self, values, *, inside: bool = False) -> dict:
        values = _dict(values, "A block")
        kind = values.get("type")
        if kind in ("buttons", "menu"):
            return self.row(values)
        if kind == "text":
            return {"type": kind, "text": self._shown(values, "A text block")}
        if kind == "section":
            return self.section(values)
        self.parts += 1
        if kind == "line":
            return {"type": kind, "visible": _flag(values, "visible", True), "large": _flag(values, "large")}
        if kind == "gallery":
            pictures = []
            for item in _list(values, "pictures", "pictures in a gallery", MAX_GALLERY):
                item = _dict(item, "A picture")
                if not (url := _picture(item, "url", "A picture")):
                    raise BuilderError("Every place in a gallery needs a picture.")
                pictures.append({"url": url, "alt": text(item, "alt", "The description of a picture", MAX_ALT),
                                 "spoiler": _flag(item, "spoiler")})
            if not pictures:
                raise BuilderError("There is an empty gallery. Add a picture or remove it.")
            return {"type": kind, "pictures": pictures}
        if kind == "group" and not inside:
            blocks = [self.block(block, inside=True) for block in _list(values, "blocks", "blocks", MAX_PARTS)]
            if not blocks:
                raise BuilderError("There is an empty card. Add something to it or remove it.")
            return {"type": kind, "colour": _colour(values), "spoiler": _flag(values, "spoiler"), "blocks": blocks}
        raise BuilderError("There is no such block." if kind != "group" else "A card cannot hold another card.")

    def section(self, values: dict) -> dict:
        self.parts += 1
        section = {"type": "section", "text": self._shown(values, "The text next to a picture or button")}
        if values.get("beside", "picture") == "button":
            return {**section, "beside": "button", "button": self.button(values.get("button"))}
        self.parts += 1
        if not (url := _picture(values, "picture", "The picture next to a text")):
            raise BuilderError("Choose the picture next to the text, or use a text block instead.")
        return {**section, "beside": "picture", "picture": url,
                "alt": text(values, "alt", "The description of a picture", MAX_ALT)}

    # ----------------------------------------------------------------- embeds

    def embed(self, values, number: int) -> dict:
        values = _dict(values, "An embed")
        embed = {key: text(values, key, f"The {key} of embed {number}", most, line=key != "description" and
                           key != "footer") for key, most in EMBED_TEXTS.items()}
        embed |= {key: _link(values, key, f"A link in embed {number}") for key in EMBED_LINKS}
        embed |= {key: _picture(values, key, f"A picture in embed {number}") for key in EMBED_PICTURES}
        embed["colour"], embed["timestamp"] = _colour(values), self.timestamp(values)
        embed["fields"] = []
        for field in _list(values, "fields", "fields in an embed", MAX_FIELDS):
            field = _dict(field, "A field")
            name = text(field, "name", "The name of a field", MAX_FIELD_NAME, line=True)
            value = text(field, "value", "The text of a field", MAX_FIELD_VALUE)
            if not name or not value:
                raise BuilderError(f"Every field needs a name and a text. One in embed {number} does not have both.")
            embed["fields"].append({"name": name, "value": value, "inline": _flag(field, "inline")})
        if not (embed["title"] or embed["description"] or embed["author"] or embed["footer"] or embed["fields"]
                or embed["image"] or embed["thumbnail"]):
            raise BuilderError(f"Embed {number} is empty. Write something or remove it.")
        return embed

    @staticmethod
    def timestamp(values: dict) -> str:
        value = values.get("timestamp", "")
        if value in ("", "now"):
            return value
        try:
            moment = datetime.fromisoformat(value)
            if moment.tzinfo is None or not 1970 < moment.year < 2200:
                raise ValueError
        except (TypeError, ValueError):
            raise BuilderError("The time of an embed is not a date and time.") from None
        return moment.isoformat()


def embed_size(embed: dict) -> int:
    return sum(len(embed[key]) for key in EMBED_TEXTS) + sum(
        len(field["name"]) + len(field["value"]) for field in embed["fields"])


def _sender(values) -> dict:
    values = _dict(values, "'sender'")
    name = text(values, "name", "The sender's name", MAX_SENDER, line=True)
    if found := re.search(r"discord|clyde|^everyone$|^here$", name, re.IGNORECASE):
        raise BuilderError(f"Discord does not allow “{found[0]}” in the name of a sender.")
    return {"name": name, "avatar": _picture(values, "avatar", "The sender's picture", uploads=False)}


def check(values) -> dict:
    """A complete spec, or an explanation of what is wrong. Roles and channels are left to the service."""
    values = _dict(values, "'message'")
    layout = values.get("layout", CLASSIC)
    if layout not in LAYOUTS:
        raise BuilderError("There is no such layout.")
    ping = _dict(values.get("ping", {}), "'ping'")
    spec = {
        "name": text(values, "name", "The name", MAX_NAME, line=True), "layout": layout,
        "sender": _sender(values.get("sender", {})),
        "ping": {key: _flag(ping, key) for key in ("everyone", "roles", "users")},
        "live": _flag(values, "live"),
    }
    checker = _Checker()
    if layout == CARDS:
        spec["blocks"] = [checker.block(block) for block in _list(values, "blocks", "blocks", MAX_PARTS)]
        if not spec["blocks"]:
            raise BuilderError("The message is empty. Add a block first.")
        if checker.parts > MAX_PARTS:
            raise BuilderError(f"Discord allows {MAX_PARTS} parts in a message, and this one has {checker.parts}. "
                               "Every block, button and picture beside a text counts.")
        if checker.card_text > MAX_CARD_TEXT:
            raise BuilderError(f"All texts together can have at most {MAX_CARD_TEXT} characters. "
                               f"They have {checker.card_text}.")
    else:
        spec["content"] = text(values, "content", "The message text", MAX_CONTENT)
        spec["embeds"] = [checker.embed(embed, number) for number, embed
                          in enumerate(_list(values, "embeds", "embeds", MAX_EMBEDS), start=1)]
        spec["rows"] = []
        for row in _list(values, "rows", "rows of buttons and menus", MAX_ROWS):
            if _dict(row, "A row").get("type") not in ("buttons", "menu"):
                raise BuilderError("A row must hold buttons or a menu.")
            spec["rows"].append(checker.row(row))
        if not spec["content"] and not spec["embeds"]:
            raise BuilderError("The message is empty. Write a text or add an embed.")
        if (size := sum(map(embed_size, spec["embeds"]))) > MAX_EMBED_TOTAL:
            raise BuilderError(f"All embeds together can have at most {MAX_EMBED_TOTAL} characters. They have {size}.")
    if not spec["name"]:
        raise BuilderError("Give the message a name, so that you find it again.")
    return spec


# --------------------------------------------------------------------- reading

def blocks_of(spec: dict):
    """Every block or row, also those inside cards."""
    for block in spec["rows"] if spec["layout"] == CLASSIC else spec["blocks"]:
        yield block
        if block["type"] == "group":
            yield from block["blocks"]


def pressable(spec: dict):
    """Every button and menu entry that does something, as (key of the menu or "", button or entry)."""
    for block in blocks_of(spec):
        if block["type"] == "buttons":
            yield from (("", button) for button in block["buttons"] if button["kind"] == "press")
        elif block["type"] == "menu":
            yield from ((block["key"], option) for option in block["options"])
        elif block["type"] == "section" and block["beside"] == "button" and block["button"]["kind"] == "press":
            yield "", block["button"]


def pictures_in(spec: dict):
    """The places that hold a picture, as (dict, key)."""
    for embed in spec.get("embeds", ()):
        yield from ((embed, key) for key in EMBED_PICTURES)
    for block in blocks_of(spec):
        if block["type"] == "gallery":
            yield from ((picture, "url") for picture in block["pictures"])
        elif block["type"] == "section" and block["beside"] == "picture":
            yield block, "picture"


def uploads_in(spec: dict) -> set[str]:
    """Names of the files that the message needs."""
    return {place[key].removeprefix(UPLOAD) for place, key in pictures_in(spec) if place[key].startswith(UPLOAD)}


def texts_in(spec: dict):
    """Every text that members read, for looking things up in it."""
    yield spec.get("content", "")
    for embed in spec.get("embeds", ()):
        yield from (embed[key] for key in EMBED_TEXTS)
        for field in embed["fields"]:
            yield from (field["name"], field["value"])
    for block in blocks_of(spec):
        yield block.get("text", "")
