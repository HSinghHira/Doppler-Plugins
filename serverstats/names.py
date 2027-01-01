"""Channel names with a number in them: making them, and reading back what people changed in Discord."""

import re
import string
import unicodedata

from .errors import StatsError

COUNT = "{count}"
MAX_TEMPLATE = 80   # Discord allows 100 characters, and the finished number is longer than "{count}" can be.


def _run(first: int) -> str:
    return "".join(chr(first + index) for index in range(10))


FORMATS = {
    "comma": "1,234",
    "dot": "1.234",
    "space": "1 234",
    "plain": "1234",
    "short": "1.2K",
}
DIGITS = {
    "normal": ("Normal", string.digits),
    "bold": ("Bold", _run(0x1D7CE)),
    "sans": ("Sans", _run(0x1D7E2)),
    "sans_bold": ("Sans bold", _run(0x1D7EC)),
    "double": ("Double-struck", _run(0x1D7D8)),
    "mono": ("Typewriter", _run(0x1D7F6)),
    "wide": ("Wide", _run(0xFF10)),
    "raised": ("Raised", "⁰¹²³⁴⁵⁶⁷⁸⁹"),
    "circled": ("Circled", "⓪①②③④⑤⑥⑦⑧⑨"),
    "circled_dark": ("Dark circles", "⓿❶❷❸❹❺❻❼❽❾"),
}

_DIGIT = "[" + "".join(digits for _, digits in DIGITS.values()) + "]"
NUMBER = re.compile(f"{_DIGIT}(?:[., ]?{_DIGIT})*[KMB]?")
# Characters that turn the direction of the text around them.
_DIRECTION = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def length(text: str) -> int:
    """As browsers count it, where most emojis and fancy digits are two characters. Discord is never stricter."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _short(count: int) -> str:
    for size, letter in ((10**9, "B"), (10**6, "M"), (10**3, "K")):
        if count >= size:
            # Cut off, not rounded, so that 999,999 does not become 1000K and nobody is counted too early.
            tenths = count * 10 // size
            whole, rest = divmod(tenths, 10)
            return f"{whole}.{rest}{letter}" if rest and whole < 100 else f"{whole}{letter}"
    return str(count)


def show(count: int, style: str, digits: str) -> str:
    """A number as it appears in a channel's name."""
    if style == "short":
        text = _short(count)
    else:
        text = f"{count:,}".replace(",", {"comma": ",", "dot": ".", "space": " "}.get(style, ""))
    return text.translate(str.maketrans(string.digits, DIGITS[digits][1]))


def check_template(value) -> str:
    """A name with {count} in it, ready to store."""
    if not isinstance(value, str):
        raise StatsError("The name must be text.")
    if any(unicodedata.category(c) in ("Cc", "Cs", "Co") or c in _DIRECTION for c in value):
        raise StatsError("The name contains characters that cannot be used.")
    template = " ".join(value.split())
    if template.count(COUNT) != 1:
        raise StatsError("Write {count} once in the name, where the number should be.")
    if length(template) > MAX_TEMPLATE:
        raise StatsError(f"The name can have at most {MAX_TEMPLATE} characters.")
    return template


def fill(template: str, number: str) -> str:
    return template.replace(COUNT, number)


def number_in(name: str, template: str) -> str | None:
    """The number in a name that was made from this template, or None if it was not."""
    before, after = template.split(COUNT)
    if not (name.startswith(before) and name.endswith(after) and len(name) > len(before) + len(after)):
        return None
    number = name[len(before):len(name) - len(after)]
    return number if NUMBER.fullmatch(number) else None


def _plain(number: str) -> str:
    return "".join(c if (digit := unicodedata.digit(c, None)) is None else str(digit) for c in number)


def last_number(name: str) -> str | None:
    found = NUMBER.findall(name)
    return found[-1] if found else None


def learn(name: str, shown: str | None) -> str:
    """The template behind a name that somebody typed in Discord. `shown` is the number that was there before."""
    if name.count(COUNT) == 1:
        start, end = name.index(COUNT), name.index(COUNT) + len(COUNT)
    else:
        name = name.replace(COUNT, "")
        start = end = None
        if shown is not None:
            exact = [m for m in re.finditer(re.escape(shown), name)
                     if not re.search(f"{_DIGIT}$", name[:m.start()]) and not re.match(_DIGIT, name[m.end():])]
            # Somebody may have put the whole name in other letters, digits included.
            same = exact or [m for m in NUMBER.finditer(name) if _plain(m[0]) == _plain(shown)]
            if same:
                start, end = same[-1].span()
    if start is None:
        before, after = f"{name.rstrip(' :')}: ", ""
    else:
        before, after = name[:start], name[end:]
    while length(before + COUNT + after) > MAX_TEMPLATE:
        # Longer than what the page accepts. Shorten the longer side, away from the number.
        before, after = (before[1:], after) if len(before) > len(after) else (before, after[:-1])
    return " ".join(f"{before}{COUNT}{after}".split())
