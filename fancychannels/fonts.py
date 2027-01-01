"""Letters that look like another font. They are ordinary Unicode symbols, so Discord shows them in names."""

import string
import unicodedata

LOWER, UPPER, DIGITS = string.ascii_lowercase, string.ascii_uppercase, string.digits


def _run(first: int, letters: str) -> dict[str, str]:
    return {letter: chr(first + index) for index, letter in enumerate(letters)}


def _font(upper: int, lower: int | None = None, digits: int | None = None, **exceptions: str) -> dict[str, str]:
    """A font from where its letters start. Without small letters of its own, it uses the capitals for both."""
    return {
        **_run(upper, UPPER), **_run(upper if lower is None else lower, LOWER),
        **(_run(digits, DIGITS) if digits is not None else {}), **exceptions,
    }


def _same(letters: str) -> dict[str, str]:
    """A font that has one shape for small and capital letters."""
    return {**dict(zip(LOWER, letters, strict=True)), **dict(zip(UPPER, letters, strict=True))}


def _circled_digits(zero: int, one: int) -> dict[str, str]:
    return {"0": chr(zero), **_run(one, DIGITS[1:])}


# A few letters existed in Unicode before the others of their font did, so they are elsewhere.
FONTS: dict[str, tuple[str, dict[str, str]]] = {
    "normal": ("Normal", {}),
    "bold": ("Bold", _font(0x1D400, 0x1D41A, 0x1D7CE)),
    "italic": ("Italic", _font(0x1D434, 0x1D44E, h="ℎ")),
    "bold_italic": ("Bold italic", _font(0x1D468, 0x1D482)),
    "sans": ("Sans", _font(0x1D5A0, 0x1D5BA, 0x1D7E2)),
    "sans_bold": ("Sans bold", _font(0x1D5D4, 0x1D5EE, 0x1D7EC)),
    "sans_italic": ("Sans italic", _font(0x1D608, 0x1D622)),
    "sans_bold_italic": ("Sans bold italic", _font(0x1D63C, 0x1D656)),
    "script": ("Script", _font(
        0x1D49C, 0x1D4B6, B="ℬ", E="ℰ", F="ℱ", H="ℋ", I="ℐ", L="ℒ", M="ℳ", R="ℛ", e="ℯ", g="ℊ", o="ℴ")),
    "script_bold": ("Script bold", _font(0x1D4D0, 0x1D4EA)),
    "gothic": ("Gothic", _font(0x1D504, 0x1D51E, C="ℭ", H="ℌ", I="ℑ", R="ℜ", Z="ℨ")),
    "gothic_bold": ("Gothic bold", _font(0x1D56C, 0x1D586)),
    "double": ("Double-struck", _font(
        0x1D538, 0x1D552, 0x1D7D8, C="ℂ", H="ℍ", N="ℕ", P="ℙ", Q="ℚ", R="ℝ", Z="ℤ")),
    "mono": ("Typewriter", _font(0x1D670, 0x1D68A, 0x1D7F6)),
    "small_caps": ("Small caps", _same("ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ")),
    "raised": ("Raised", {**_same("ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖqʳˢᵗᵘᵛʷˣʸᶻ"), **dict(zip(DIGITS, "⁰¹²³⁴⁵⁶⁷⁸⁹", strict=True))}),
    "wide": ("Wide", _font(0xFF21, 0xFF41, 0xFF10)),
    "circled": ("Circled", {**_font(0x24B6, 0x24D0), **_circled_digits(0x24EA, 0x2460)}),
    "circled_dark": ("Dark circles", {**_font(0x1F150), **_circled_digits(0x24FF, 0x2776)}),
    "squared": ("Squared", _font(0x1F130)),
}


def _backwards(letters: dict[str, str]) -> dict[str, str]:
    """From fancy to plain. Where one shape stands for both, it becomes a small letter."""
    table = {}
    for plain in LOWER + UPPER + DIGITS:
        if plain in letters:
            table.setdefault(letters[plain], plain)
    return table


PLAIN = {font: _backwards(letters) for font, (_, letters) in FONTS.items()}
FANCY = frozenset(fancy for table in PLAIN.values() for fancy in table if not fancy.isascii())


def dress(text: str, font: str) -> str:
    """Put text in a font. What the font does not have stays as it is."""
    letters = FONTS[font][1]
    if not letters:
        return text
    done = []
    for character in text:
        # "é" has no fancy version, but "e" followed by an accent does.
        base, *accents = unicodedata.normalize("NFD", character)
        done.append("".join((letters[base], *accents)) if base in letters else character)
    return "".join(done)


def undress(text: str) -> tuple[str, str]:
    """The plain text and the font that most of it is written in."""
    counts = {font: sum(character in table for character in text) for font, table in PLAIN.items()}
    # Digits are shared between some fonts and "x" is an ordinary letter in others, so the most letters win.
    font = max(counts, key=counts.get)
    if not any(character in FANCY for character in text):
        font = "normal"
    tables = [PLAIN[font], *PLAIN.values()]
    plain = "".join(
        next((table[character] for table in tables if character in table), character) for character in text
    )
    return unicodedata.normalize("NFC", plain), font
