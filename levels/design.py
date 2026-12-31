"""What a card can look like, and checking what the page sends."""

import re

# Discord shows pictures up to about 550 pixels wide in their own size, so this is how big a card looks.
WIDTH, HEIGHT = 450, 120
MARGIN = 8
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


def _line(text, x, y, size, align="center", font="sans", color="#ffffff", width=430) -> dict:
    return {
        "text": text, "x": x, "y": y, "size": size, "width": width, "color": color, "align": align, "font": font,
        "shadow": True,
    }


def _avatar(x, y, size, shape="circle", ring=3, ring_color="#ffffff") -> dict:
    return {"show": True, "x": x, "y": y, "size": size, "shape": shape, "ring": ring, "ring_color": ring_color}


def _background(kind="sample", sample="dusk", color="#4f46e5", color2="#0f172a", direction="diagonal") -> dict:
    return {"kind": kind, "sample": sample, "upload": "", "color": color, "color2": color2, "direction": direction}


def _bar(x, y, width, height=14, color="#818cf8", back="#000000", opacity=55, round=True, show=True) -> dict:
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
                "background": _background(), "dim": 25, "panel": 45, "avatar": _avatar(60, 60, 76),
                "bar": _bar(112, 91, 322),
                "texts": [
                    _line("{name}", 113, 66, 19, "left", width=190),
                    _line("RANK #{rank}", 328, 32, 15, "right", "rounded", "#e5e7eb", 200),
                    _line("LEVEL {level}", 433, 32, 18, "right", "rounded", "#a5b4fc", 98),
                    _line("{xp} / {needed} XP", 433, 68, 12, "right", "sans", "#e5e7eb", 125),
                ],
            },
        },
        "numbers": {
            "name": "Big level",
            "design": {
                "background": _background(sample="aurora"), "dim": 20, "panel": 40,
                "avatar": _avatar(50, 47, 58, ring_color="#5eead4"),
                "bar": _bar(20, 98, 410, 9, "#5eead4"),
                "texts": [
                    _line("{name}", 92, 32, 20, "left", "rounded", width=230),
                    _line("Rank #{rank}, {messages} messages", 92, 55, 12, "left", "rounded", "#e5e7eb", 230),
                    _line("{left} XP to go", 92, 74, 11, "left", "rounded", "#e5e7eb", 230),
                    _line("{level}", 430, 40, 44, "right", "tall", "#5eead4", 95),
                    _line("LEVEL", 430, 73, 12, "right", "rounded", "#e5e7eb", 95),
                ],
            },
        },
        "poster": {
            "name": "Poster",
            "design": {
                "background": _background("gradient", color="#db2777", color2="#4338ca"), "dim": 0, "panel": 0,
                "avatar": _avatar(388, 60, 86, "rounded", 4), "bar": _bar(20, 100, 300, 11, "#fde68a"),
                "texts": [
                    _line("LEVEL {level}", 20, 29, 38, "left", "tall", width=300),
                    _line("{name}", 20, 60, 19, "left", "serif", "#fde68a", 300),
                    _line("#{rank} in {server}", 20, 81, 13, "left", "serif", width=200),
                    _line("{xp} / {needed}", 320, 81, 13, "right", "serif", width=95),
                ],
            },
        },
        "arcade": {
            "name": "Arcade",
            "design": {
                "background": _background(sample="space"), "dim": 35, "panel": 0,
                "avatar": _avatar(58, 60, 74, "square", 3, "#facc15"),
                "bar": _bar(110, 93, 324, 14, "#facc15", opacity=70, round=False),
                "texts": [
                    _line("{name}", 110, 30, 16, "left", "pixel", width=324),
                    _line("LVL {level}", 110, 53, 10, "left", "pixel", "#facc15", 155),
                    _line("RANK {rank}", 434, 53, 10, "right", "pixel", "#facc15", 155),
                    _line("{xp}/{needed} XP", 434, 74, 8, "right", "pixel", "#e5e7eb", 320),
                ],
            },
        },
    },
    "levelup": {
        "side": {
            "name": "Picture on the left",
            "design": {
                "background": _background(sample="party"), "dim": 30, "panel": 40,
                "avatar": _avatar(64, 60, 78, ring_color="#facc15"), "bar": _bar(122, 98, 308, 8, show=False),
                "texts": [
                    _line("LEVEL UP!", 122, 31, 15, "left", "rounded", "#facc15", 300),
                    _line("{name}", 122, 58, 24, "left", "rounded", width=300),
                    _line("You reached level {level}", 122, 86, 14, "left", "rounded", "#e5e7eb", 300),
                ],
            },
        },
        "centered": {
            "name": "Centred",
            "design": {
                "background": _background(), "dim": 15, "panel": 0, "avatar": _avatar(225, 38, 54),
                "bar": _bar(125, 111, 200, 6, show=False),
                "texts": [
                    _line("Level {level}", 225, 82, 20),
                    _line("Well done, {name}!", 225, 103, 13, color="#e5e7eb"),
                ],
            },
        },
        "poster": {
            "name": "Poster",
            "design": {
                "background": _background("gradient", color="#0d9488", color2="#4338ca"), "dim": 0, "panel": 0,
                "avatar": _avatar(388, 60, 86, "rounded", 4), "bar": _bar(20, 108, 300, 8, show=False),
                "texts": [
                    _line("LEVEL {level}", 20, 44, 54, "left", "tall", width=310),
                    _line("{name}", 20, 88, 22, "left", "serif", "#fde68a", 310),
                ],
            },
        },
        "arcade": {
            "name": "Arcade",
            "design": {
                "background": _background(sample="space"), "dim": 0, "panel": 0,
                "avatar": _avatar(225, 40, 52, "square", 3, "#facc15"), "bar": _bar(125, 111, 200, 6, show=False),
                "texts": [
                    _line("LEVEL {level} CLEARED", 225, 83, 14, font="pixel", color="#facc15"),
                    _line("{name}", 225, 105, 10, font="pixel"),
                ],
            },
        },
    },
}


def default(kind: str) -> dict:
    return next(iter(LAYOUTS[kind].values()))["design"]


def shrink(saved: dict) -> dict:
    """A design for the cards of 1.0.0, which were 1000 by 300 pixels, for today's size."""
    def fit(part: dict, **limits) -> dict:
        across, down = WIDTH / 1000, HEIGHT / 300
        new = {**part, "x": round(part["x"] * across), "y": round(part["y"] * down)}
        for key, (factor, low) in limits.items():
            new[key] = max(low, round(part[key] * factor))
        return new

    return {
        **saved,
        "avatar": fit(saved["avatar"], size=(0.4, 24), ring=(0.4, 0)),
        "bar": fit(saved["bar"], width=(0.45, 30), height=(0.4, 3)),
        "texts": [fit(line, size=(0.45, 8), width=(0.45, 40)) for line in saved["texts"]],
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
            "size": _number(line, "size", "The text size", 8, 72),
            "width": _number(line, "width", "The text's width", 40, WIDTH),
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
            "size": _number(face, "size", "The picture's size", 24, 140),
            "shape": _choice(face, "shape", "the picture's shape", SHAPES),
            "ring": _number(face, "ring", "The ring", 0, 12),
            "ring_color": _color(face, "ring_color", "The ring colour"),
        },
        "bar": {
            "show": _flag(bar, "show", "The progress bar"),
            "x": _number(bar, "x", "The bar's position", 0, WIDTH),
            "y": _number(bar, "y", "The bar's position", 0, HEIGHT),
            "width": _number(bar, "width", "The bar's width", 30, WIDTH),
            "height": _number(bar, "height", "The bar's height", 3, 40),
            "color": _color(bar, "color", "The bar's colour"),
            "back": _color(bar, "back", "The bar's background colour"),
            "opacity": _number(bar, "opacity", "The bar's background", 0, 100),
            "round": _flag(bar, "round", "Round ends"),
        },
        "texts": texts,
    }
