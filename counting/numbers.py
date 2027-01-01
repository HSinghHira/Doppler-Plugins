"""Reading a number, or a sum such as 6*7, from a message. Nothing is ever evaluated as code."""

import re
from fractions import Fraction

MAX_NUMBER = 10**15  # Below 2**53, so that the page's JavaScript can hold it, too.
MAX_LENGTH = 60
MAX_POWER = 64

_PLAIN = re.compile(r"[0-9]{1,16}|[0-9]{1,3}(?:,[0-9]{3}){1,5}|[0-9]{1,3}(?:\.[0-9]{3}){1,5}")
_TOKEN = re.compile(r"\s*([0-9]{1,16}|[-+*/^()])")
_SAME = str.maketrans({"−": "-", "×": "*", "x": "*", "X": "*", "·": "*", "÷": "/", "\\": None})


class _NotASum(Exception):
    pass


class _Sum:
    """sum = product (+|- product)*, product = signed (*|/ signed)*, signed = -signed | power."""

    def __init__(self, tokens: list[str]):
        self.tokens = tokens
        self.at = 0

    def next_is(self, signs: str) -> str | None:
        token = self.tokens[self.at] if self.at < len(self.tokens) else None
        if token is None or token not in signs:
            return None
        self.at += 1
        return token

    @staticmethod
    def bounded(value: Fraction) -> Fraction:
        if abs(value.numerator) > MAX_NUMBER or value.denominator > MAX_NUMBER:
            raise _NotASum
        return value

    def sum(self) -> Fraction:
        value = self.product()
        while sign := self.next_is("+-"):
            other = self.product()
            value = self.bounded(value + other if sign == "+" else value - other)
        return value

    def product(self) -> Fraction:
        value = self.signed()
        while sign := self.next_is("*/"):
            other = self.signed()
            if sign == "/" and not other:
                raise _NotASum
            value = self.bounded(value * other if sign == "*" else value / other)
        return value

    def signed(self) -> Fraction:
        return -self.signed() if self.next_is("-") else self.power()

    def power(self) -> Fraction:
        base = self.single()
        if not self.next_is("^"):
            return base
        exponent = self.signed()
        if exponent.denominator != 1 or not 0 <= exponent <= MAX_POWER:
            raise _NotASum
        value = Fraction(1)
        for _ in range(int(exponent)):  # Step by step, so that it cannot grow beyond the limit.
            value = self.bounded(value * base)
        return value

    def single(self) -> Fraction:
        if self.next_is("("):
            value = self.sum()
            if not self.next_is(")"):
                raise _NotASum
            return value
        token = self.tokens[self.at] if self.at < len(self.tokens) else ""
        if not token.isdigit():
            raise _NotASum
        self.at += 1
        return self.bounded(Fraction(int(token)))


def read(text: str, sums: bool) -> tuple[int, bool] | None:
    """The number a message consists of, and whether it was written plainly. None for anything else."""
    text = text.strip()
    if not text or len(text) > MAX_LENGTH:
        return None
    if _PLAIN.fullmatch(text):
        number = int(re.sub(r"[,.]", "", text))
        return (number, True) if number <= MAX_NUMBER else None
    if not sums:
        return None
    text, tokens, at = text.translate(_SAME).strip(), [], 0
    while at < len(text):
        found = _TOKEN.match(text, at)
        if not found:
            return None
        tokens.append(found[1])
        at = found.end()
    reader = _Sum(tokens)
    try:
        value = reader.sum()
    except _NotASum:
        return None
    if reader.at != len(tokens) or value.denominator != 1:
        return None
    return int(value), False
