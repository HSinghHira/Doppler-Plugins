"""Word Guess: find a word with five letters in six tries."""

import functools
from dataclasses import dataclass, field
from pathlib import Path

from .hangman import ALPHABET

ASSETS = Path(__file__).parents[1] / "assets"
LENGTH, TRIES = 5, 6
RIGHT, ELSEWHERE, WRONG = "right", "elsewhere", "wrong"
SQUARES = {RIGHT: "🟩", ELSEWHERE: "🟨", WRONG: "⬛"}
_BETTER = (WRONG, ELSEWHERE, RIGHT)


@functools.cache
def answers() -> tuple[str, ...]:
    """Common words, which are the ones to find."""
    return tuple((ASSETS / "answers.txt").read_text(encoding="utf-8").split())


@functools.cache
def known() -> frozenset[str]:
    """Every word that can be tried."""
    return frozenset((ASSETS / "guesses.txt").read_text(encoding="utf-8").split())


def compare(word: str, answer: str) -> list[str]:
    """How good each letter is. A letter is never shown more often than the answer has it."""
    found = [RIGHT if mine == its else WRONG for mine, its in zip(word, answer, strict=True)]
    left = [its for mine, its in zip(word, answer, strict=True) if mine != its]
    for place, letter in enumerate(word):
        if found[place] == WRONG and letter in left:
            left.remove(letter)
            found[place] = ELSEWHERE
    return found


@dataclass
class WordGuess:
    answer: str
    tries: list[str] = field(default_factory=list)

    @property
    def solved(self) -> bool:
        return self.answer in self.tries

    @property
    def over(self) -> bool:
        return self.solved or len(self.tries) >= TRIES

    def problem(self, text: str) -> str | None:
        """Why this cannot be tried."""
        word = text.strip().upper()
        if len(word) != LENGTH or any(letter not in ALPHABET for letter in word):
            return f"Write a word with {LENGTH} letters from A to Z."
        if word in self.tries:
            return f"{word} was tried already."
        return None if word in known() else f"{word} is not in the list of words. That does not cost a try."

    def guess(self, text: str) -> list[str]:
        if self.over or self.problem(text):
            raise ValueError(text)
        self.tries.append(text.strip().upper())
        return compare(self.tries[-1], self.answer)

    @property
    def letters(self) -> dict[str, str]:
        """The best that is known about each letter that was tried."""
        found: dict[str, str] = {}
        for word in self.tries:
            for letter, mark in zip(word, compare(word, self.answer), strict=True):
                found[letter] = max(mark, found.get(letter, WRONG), key=_BETTER.index)
        return found

    def squares(self) -> str:
        """The result without the letters, so that it can be shown to others."""
        return "\n".join("".join(SQUARES[mark] for mark in compare(word, self.answer)) for word in self.tries)

    @property
    def score(self) -> str:
        return f"{len(self.tries) if self.solved else 'X'}/{TRIES}"
