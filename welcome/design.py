"""What a card can look like, and checking what the page sends."""

import re

WIDTH, HEIGHT = 1000, 360
MARGIN = 24
MAX_TEXTS = 6
MAX_TEXT_LENGTH = 120
KINDS = ("welcome", "goodbye")
BACKGROUNDS = ("sample", "upload", "gradient", "color")
DIRECTIONS = ("right", "down", "diagonal")
SHAPES = ("circle", "rounded", "square")
ALIGNMENTS = ("left", "center", "right")


class DesignError(ValueError):
    """The message is shown on the page."""


def rgb(color: str) -> tuple[int, int, int]:
    return tuple(bytes.fromhex(color[1:]))


def _line(text, x, y, size, align="center", font="sans", color="#ffffff", width=900) -> dict:
    return {
        "text": text, "x": x, "y": y, "size": size, "width": width, "color": color, "align": align, "font": font,
        "shadow": True,
    }


def _avatar(x, y, size, shape="circle", ring=6, ring_color="#ffffff") -> dict:
    return {"show": True, "x": x, "y": y, "size": size, "shape": shape, "ring": ring, "ring_color": ring_color}


def _background(kind="sample", sample="dusk", color="#4f46e5", color2="#0f172a", direction="diagonal") -> dict:
    return {"kind": kind, "sample": sample, "upload": "", "color": color, "color2": color2, "direction": direction}


# Starting points on the page. The first one is used until something is saved.
LAYOUTS = {
    "centered": {
        "name": "Centred",
        "design": {
            "background": _background(), "dim": 15, "panel": 0, "avatar": _avatar(500, 116, 150),
            "texts": [
                _line("Welcome, {name}!", 500, 250, 52),
                _line("You are member #{count} of {server}", 500, 308, 26, color="#e5e7eb"),
            ],
        },
    },
    "side": {
        "name": "Picture on the left",
        "design": {
            "background": _background(sample="aurora"), "dim": 10, "panel": 45,
            "avatar": _avatar(170, 180, 200, ring_color="#5eead4"),
            "texts": [
                _line("WELCOME", 310, 108, 34, "left", "rounded", "#5eead4", 640),
                _line("{name}", 310, 172, 62, "left", "rounded", width=640),
                _line("Glad to have you in {server}", 310, 244, 28, "left", "rounded", "#e5e7eb", 640),
            ],
        },
    },
    "poster": {
        "name": "Poster",
        "design": {
            "background": _background("gradient", color="#db2777", color2="#4338ca"), "dim": 0, "panel": 0,
            "avatar": _avatar(820, 180, 240, "rounded", 8),
            "texts": [
                _line("WELCOME", 56, 130, 120, "left", "tall", width=600),
                _line("{name}", 60, 230, 48, "left", "serif", "#fde68a", 600),
                _line("{server}", 60, 296, 26, "left", "serif", width=600),
            ],
        },
    },
    "arcade": {
        "name": "Arcade",
        "design": {
            "background": _background(sample="space"), "dim": 0, "panel": 0,
            "avatar": _avatar(500, 118, 140, "square", 6, "#facc15"),
            "texts": [
                _line("PLAYER {count} JOINED", 500, 244, 28, font="pixel", color="#facc15"),
                _line("{name}", 500, 302, 24, font="pixel"),
            ],
        },
    },
}


def default(kind: str) -> dict:
    design = LAYOUTS["centered"]["design"]
    if kind == "welcome":
        return design
    return {
        **design, "background": _background(sample="forest"), "dim": 25,
        "texts": [
            _line("Goodbye, {name}", 500, 250, 52),
            _line("{count} members are still here", 500, 308, 26, color="#e5e7eb"),
        ],
    }


def _object(value, name: str) -> dict:
    if not isinstance(value, dict):
        raise DesignError(f"The {name} is missing.")
    return value


def _number(source: dict, key: str, name: str, low: int, high: int) -> int:
    value = source.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
        raise DesignError(f"{name} must be a number from {low} to {high}.")
    return round(value)


def _choice(source: dict, key: str, name: str, allowed) -> str:
    value = source.get(key)
    if not isinstance(value, str) or value not in allowed:
        raise DesignError(f"Choose one of the offered options for {name}.")
    return value


def _color(source: dict, key: str, name: str) -> str:
    value = source.get(key)
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise DesignError(f"{name} must be a colour code such as #4f46e5.")
    return value.lower()


def _flag(source: dict, key: str, name: str) -> bool:
    if not isinstance(source.get(key), bool):
        raise DesignError(f"{name} must be on or off.")
    return source[key]


def clean(raw, samples, fonts, uploads) -> dict:
    """A complete design with nothing else in it, or a DesignError."""
    raw = _object(raw, "design")
    back = _object(raw.get("background"), "background")
    face = _object(raw.get("avatar"), "profile picture")
    lines = raw.get("texts")
    if not isinstance(lines, list) or len(lines) > MAX_TEXTS:
        raise DesignError(f"A card can have up to {MAX_TEXTS} texts.")
    kind = _choice(back, "kind", "the background", BACKGROUNDS)
    upload = back.get("upload", "")
    if kind == "upload" and (not isinstance(upload, str) or upload not in uploads):
        raise DesignError("The chosen picture no longer exists. Choose another background.")
    texts = []
    for line in lines:
        line = _object(line, "text")
        text = line.get("text")
        if not isinstance(text, str) or len(text) > MAX_TEXT_LENGTH:
            raise DesignError(f"Each text can have up to {MAX_TEXT_LENGTH} characters.")
        texts.append({
            "text": text,
            "x": _number(line, "x", "The text's position", 0, WIDTH),
            "y": _number(line, "y", "The text's position", 0, HEIGHT),
            "size": _number(line, "size", "The text size", 12, 140),
            "width": _number(line, "width", "The text's width", 80, WIDTH),
            "color": _color(line, "color", "The text colour"),
            "align": _choice(line, "align", "the text's alignment", ALIGNMENTS),
            "font": _choice(line, "font", "the font", fonts),
            "shadow": _flag(line, "shadow", "The text shadow"),
        })
    return {
        "background": {
            "kind": kind,
            "sample": _choice(back, "sample", "the sample background", samples),
            "upload": upload if kind == "upload" else "",
            "color": _color(back, "color", "The background colour"),
            "color2": _color(back, "color2", "The second colour"),
            "direction": _choice(back, "direction", "the direction", DIRECTIONS),
        },
        "dim": _number(raw, "dim", "Darken", 0, 90),
        "panel": _number(raw, "panel", "The dark panel", 0, 90),
        "avatar": {
            "show": _flag(face, "show", "The profile picture"),
            "x": _number(face, "x", "The picture's position", 0, WIDTH),
            "y": _number(face, "y", "The picture's position", 0, HEIGHT),
            "size": _number(face, "size", "The picture's size", 48, 320),
            "shape": _choice(face, "shape", "the picture's shape", SHAPES),
            "ring": _number(face, "ring", "The ring", 0, 24),
            "ring_color": _color(face, "ring_color", "The ring colour"),
        },
        "texts": texts,
    }
