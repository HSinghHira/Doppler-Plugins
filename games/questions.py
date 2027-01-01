"""Reading and checking questions for Trivia, both those that come with it and the server's own."""

import functools
from dataclasses import dataclass
from pathlib import Path

from .errors import GameError

CATEGORIES = {
    "general": "General knowledge", "science": "Science", "nature": "Animals and nature", "geography": "Geography",
    "history": "History", "screen": "Films and music", "games": "Games", "sports": "Sports", "food": "Food and drink",
    "own": "From this server",
}
FILE = Path(__file__).with_name("assets") / "questions.txt"
MAX_QUESTION, MAX_ANSWER, MAX_OWN = 250, 80, 1000


@dataclass(frozen=True)
class Question:
    """`choices` are in the order in which they are shown, and `right` is the place of the right one."""

    category: str
    text: str
    choices: tuple[str, ...]
    right: int = 0


@functools.cache
def built_in() -> tuple[Question, ...]:
    """The questions in assets/questions.txt: a question, the right answer and three wrong ones in each line."""
    found, category = [], ""
    for line in FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("["):
            category = line.strip("[]")
        elif line:
            text, *choices = line.split(" | ")
            found.append(Question(category, text, tuple(choices)))
    return tuple(found)


def shuffled(question: Question, rng) -> Question:
    order = list(range(len(question.choices)))
    rng.shuffle(order)
    return Question(question.category, question.text, tuple(question.choices[index] for index in order), order.index(0))


def _words(value, label: str, most: int) -> str:
    if not isinstance(value, str):
        raise GameError(f"{label} must be text.")
    value = " ".join(value.split())
    if len(value) > most:
        raise GameError(f"{label} can have at most {most} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise GameError(f"{label} contains characters that cannot be saved.") from None
    return value


def check(values: dict) -> dict:
    """A question as it is saved, from what the page sent."""
    found = {"question": _words(values.get("question", ""), "The question", MAX_QUESTION),
             "answer": _words(values.get("answer", ""), "The right answer", MAX_ANSWER)}
    wrong = [_words(values.get(f"wrong{number}", ""), f"Wrong answer {number}", MAX_ANSWER) for number in (1, 2, 3)]
    wrong = [text for text in wrong if text]
    if not found["question"] or not found["answer"] or not wrong:
        raise GameError("Write a question, the right answer and at least one wrong answer.")
    if len({text.casefold() for text in (found["answer"], *wrong)}) <= len(wrong):
        raise GameError("All answers have to be different.")
    wrong += [""] * (3 - len(wrong))
    return {**found, **{f"wrong{number}": text for number, text in enumerate(wrong, start=1)}}


def read_lines(text) -> list[dict]:
    """Many questions at once: one in each line, as "question | right | wrong | wrong | wrong"."""
    if not isinstance(text, str):
        raise GameError("The questions must be text.")
    found = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        question, *answers = (part.strip() for part in line.split("|"))
        if not 2 <= len(answers) <= 4:
            raise GameError(f"Line {number} needs a question, the right answer and one to three wrong "
                            "ones, with | between.")
        try:
            found.append(check({"question": question, "answer": answers[0],
                                **{f"wrong{index}": answer for index, answer in enumerate(answers[1:], start=1)}}))
        except GameError as error:
            raise GameError(f"Line {number}: {error.message}") from None
    if not found:
        raise GameError("There is no question in that text.")
    return found
