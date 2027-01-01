"""Guess the Flag: the flags of 195 countries, and questions about them."""

import functools
from dataclasses import dataclass
from pathlib import Path

from ..questions import Question

FILE = Path(__file__).parents[1] / "assets" / "flags.txt"
REGIONS = {"europe": "Europe", "asia": "Asia", "africa": "Africa", "america": "America", "oceania": "Oceania"}
KNOWN = "known"
GROUPS = {"all": "All flags", KNOWN: "Well-known flags", **REGIONS}
# Hard to tell apart even side by side, so never together in one question.
ALIKE = ({"ro", "td"}, {"id", "mc"}, {"nl", "lu"})


@dataclass(frozen=True)
class Flag:
    code: str
    name: str
    region: str
    known: bool


@functools.cache
def all_flags() -> tuple[Flag, ...]:
    """The countries in assets/flags.txt. A star marks those most people know."""
    found, region = [], ""
    for line in FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("["):
            region = line.strip("[]")
        elif line:
            code, _, name = line.partition(" ")
            found.append(Flag(code.rstrip("*"), name, region, code.endswith("*")))
    return tuple(found)


def group(key: str) -> list[Flag]:
    return [flag for flag in all_flags() if key == "all" or key == flag.region or key == KNOWN and flag.known]


def question(flag: Flag, key: str, rng) -> Question:
    """The name of a flag among three others, which are from the same part of the world."""
    alike = next((pair for pair in ALIKE if flag.code in pair), set())
    wanted = {other.code for other in group(key)}
    others = [other for other in group(flag.region) if other != flag and other.code not in alike]
    rng.shuffle(others)
    others.sort(key=lambda other: other.code not in wanted)
    choices, seen = [flag.name], set()
    for other in others:
        pair = next((index for index, pair in enumerate(ALIKE) if other.code in pair), other.code)
        if pair not in seen and len(choices) < 4:
            seen.add(pair)
            choices.append(other.name)
    rng.shuffle(choices)
    return Question(flag.code, "Which country has this flag?", tuple(choices), choices.index(flag.name))
