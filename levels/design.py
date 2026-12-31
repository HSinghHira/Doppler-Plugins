"""What a card can look like, and checking what the page sends."""

import re

WIDTH, HEIGHT = 1000, 300
MARGIN = 24
MAX_TEXTS = 8
MAX_TEXT_LENGTH = 120
KINDS = {"rank": "rank card", "levelup": "level-up card"}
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


def _bar(x, y, width, height=34, color="#818cf8", back="#000000", opacity=55, round=True, show=True) -> dict:
    return {
        "show": show, "x": x, "y": y, "width": width, "height": height, "color": color, "back": back,
        "opacity": opacity, "round": round,
    }


# Starting points on the page. The first of each kind is used until something is saved.
LAYOUTS = {
    "rank": {
        "classic": {
            "name": "Classic",
            "design": {
                "background": _background(), "dim": 25, "panel": 45, "avatar": _avatar(152, 150, 180),
                "bar": _bar(272, 224, 680),
                "texts": [
                    _line("{name}", 274, 166, 44, "left", width=400),
                    _line("RANK #{rank}", 700, 84, 34, "right", "rounded", "#e5e7eb", 420),
                    _line("LEVEL {level}", 950, 84, 40, "right", "rounded", "#a5b4fc", 240),
                    _line("{xp} / {needed} XP", 950, 174, 26, "right", "sans", "#e5e7eb", 270),
                ],
            },
        },
        "numbers": {
            "name": "Big level",
            "design": {
                "background": _background(sample="aurora"), "dim": 20, "panel": 40,
                "avatar": _avatar(130, 118, 132, ring_color="#5eead4"),
                "bar": _bar(60, 240, 880, 22, "#5eead4"),
                "texts": [
                    _line("{name}", 226, 92, 46, "left", "rounded", width=430),
                    _line("Rank #{rank}, {messages} messages", 226, 146, 24, "left", "rounded", "#e5e7eb", 430),
                    _line("{level}", 940, 96, 100, "right", "tall", "#5eead4", 240),
                    _line("LEVEL", 940, 172, 24, "right", "rounded", "#e5e7eb", 240),
                    _line("{left} XP to go", 226, 190, 20, "left", "rounded", "#e5e7eb", 430),
                ],
            },
        },
        "poster": {
            "name": "Poster",
            "design": {
                "background": _background("gradient", color="#db2777", color2="#4338ca"), "dim": 0, "panel": 0,
                "avatar": _avatar(846, 150, 210, "rounded", 8), "bar": _bar(60, 240, 620, 26, "#fde68a"),
                "texts": [
                    _line("LEVEL {level}", 58, 82, 96, "left", "tall", width=600),
                    _line("{name}", 60, 158, 42, "left", "serif", "#fde68a", 600),
                    _line("#{rank} in {server}", 60, 204, 24, "left", "serif", width=400),
                    _line("{xp} / {needed}", 680, 204, 24, "right", "serif", width=210),
                ],
            },
        },
        "arcade": {
            "name": "Arcade",
            "design": {
                "background": _background(sample="space"), "dim": 35, "panel": 0,
                "avatar": _avatar(140, 150, 170, "square", 6, "#facc15"),
                "bar": _bar(264, 222, 680, 36, "#facc15", opacity=70, round=False),
                "texts": [
                    _line("{name}", 264, 76, 32, "left", "pixel", width=680),
                    _line("LVL {level}", 264, 134, 24, "left", "pixel", "#facc15", 320),
                    _line("RANK {rank}", 944, 134, 24, "right", "pixel", "#facc15", 330),
                    _line("{xp}/{needed} XP", 944, 180, 18, "right", "pixel", "#e5e7eb", 660),
                ],
            },
        },
    },
    "levelup": {
        "side": {
            "name": "Picture on the left",
            "design": {
                "background": _background(sample="party"), "dim": 30, "panel": 40,
                "avatar": _avatar(170, 150, 190, ring_color="#facc15"), "bar": _bar(310, 240, 620, show=False),
                "texts": [
                    _line("LEVEL UP!", 310, 84, 34, "left", "rounded", "#facc15", 640),
                    _line("{name}", 310, 148, 56, "left", "rounded", width=640),
                    _line("You reached level {level}", 310, 214, 30, "left", "rounded", "#e5e7eb", 640),
                ],
            },
        },
        "centered": {
            "name": "Centred",
            "design": {
                "background": _background(), "dim": 15, "panel": 0, "avatar": _avatar(500, 100, 130),
                "bar": _bar(310, 240, 380, show=False),
                "texts": [
                    _line("Level {level}", 500, 210, 48),
                    _line("Well done, {name}!", 500, 260, 26, color="#e5e7eb"),
                ],
            },
        },
        "poster": {
            "name": "Poster",
            "design": {
                "background": _background("gradient", color="#0d9488", color2="#4338ca"), "dim": 0, "panel": 0,
                "avatar": _avatar(846, 150, 210, "rounded", 8), "bar": _bar(60, 240, 620, show=False),
                "texts": [
                    _line("LEVEL {level}", 58, 112, 130, "left", "tall", width=660),
                    _line("{name}", 60, 216, 48, "left", "serif", "#fde68a", 660),
                ],
            },
        },
        "arcade": {
            "name": "Arcade",
            "design": {
                "background": _background(sample="space"), "dim": 0, "panel": 0,
                "avatar": _avatar(500, 96, 120, "square", 6, "#facc15"), "bar": _bar(310, 270, 380, show=False),
                "texts": [
                    _line("LEVEL {level} CLEARED", 500, 202, 30, font="pixel", color="#facc15"),
                    _line("{name}", 500, 254, 22, font="pixel"),
                ],
            },
        },
    },
}


def default(kind: str) -> dict:
    return next(iter(LAYOUTS[kind].values()))["design"]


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
    bar = _object(raw.get("bar"), "progress bar")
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
        "bar": {
            "show": _flag(bar, "show", "The progress bar"),
            "x": _number(bar, "x", "The bar's position", 0, WIDTH),
            "y": _number(bar, "y", "The bar's position", 0, HEIGHT),
            "width": _number(bar, "width", "The bar's width", 60, WIDTH),
            "height": _number(bar, "height", "The bar's height", 6, 80),
            "color": _color(bar, "color", "The bar's colour"),
            "back": _color(bar, "back", "The bar's background colour"),
            "opacity": _number(bar, "opacity", "The bar's background", 0, 100),
            "round": _flag(bar, "round", "Round ends"),
        },
        "texts": texts,
    }
