"""Hangman: guess a word letter by letter, with seven mistakes."""

import functools
from dataclasses import dataclass, field
from pathlib import Path

FILE = Path(__file__).parents[1] / "assets" / "words.txt"
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
MISTAKES = 7


@functools.cache
def words() -> dict[str, tuple[str, ...]]:
    """The words of each category in assets/words.txt."""
    found, category = {}, ""
    for line in FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("["):
            category = line.strip("[]")
        elif line:
            found[category] = (*found.get(category, ()), *(word.strip().upper() for word in line.split(",")))
    return found


@dataclass
class Hangman:
    word: str
    guessed: list[str] = field(default_factory=list)
    misses: int = 0     # Wrong letters and wrong words.
    solved: bool = False

    @property
    def shown(self) -> list[str | None]:
        """Each character, or None for a letter that nobody has found yet."""
        return [character if self.solved or character not in ALPHABET or character in self.guessed else None
                for character in self.word]

    @property
    def lost(self) -> bool:
        return self.misses >= MISTAKES

    @property
    def over(self) -> bool:
        return self.solved or self.lost

    def letter(self, letter: str) -> bool:
        if self.over or letter in self.guessed or len(letter) != 1 or letter not in ALPHABET:
            raise ValueError(letter)
        self.guessed.append(letter)
        if letter not in self.word:
            self.misses += 1
            return False
        self.solved = None not in self.shown
        return True

    def whole(self, text: str) -> bool:
        """The whole word at once. Spaces, hyphens and capitals do not matter."""
        def plain(value):
            return "".join(character for character in value.upper() if character in ALPHABET)

        if self.over:
            raise ValueError(text)
        self.solved = plain(text) == plain(self.word)
        self.misses += not self.solved
        return self.solved
