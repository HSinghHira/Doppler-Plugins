"""What a kind of report consists of, and the checks for it."""

import re

from .errors import IssueError

MAX_KINDS = 10
MAX_NAME = 40
MAX_QUESTIONS = 4            # A form in Discord holds five fields, and one is the title.
MAX_QUESTION, MAX_HINT = 45, 100
MAX_LABELS, MAX_LABEL = 10, 50
MAX_TITLE, MAX_ANSWER = 200, 4000
EMOJIS = ("🐛", "💡", "✨", "❓", "📝", "⚡", "🔒", "🎨", "🌍", "🧩", "🚨", "💬")

REPOSITORY = re.compile(r"([A-Za-z0-9][\w-]{0,99})/([\w.-]{1,100})", re.ASCII)


def _question(label, hint="", long=True, required=True):
    return {"label": label, "hint": hint, "long": long, "required": required}


FIRST = (
    {"name": "Bug report", "emoji": "🐛", "repository": "", "labels": ["bug"], "questions": [
        _question("What happened?", "What went wrong, and what did you expect instead?"),
        _question("How can it be repeated?", "1. Open …  2. Press …", required=False),
        _question("Version and system", "For example 2.1 on Windows 11", long=False, required=False),
    ]},
    {"name": "Feature request", "emoji": "💡", "repository": "", "labels": ["enhancement"], "questions": [
        _question("What would you like to have?"),
        _question("What would it help you with?", required=False),
    ]},
)


def line(value, label: str, most: int, *, needed: bool = True) -> str:
    if not isinstance(value, str):
        raise IssueError(f"{label} must be text.")
    value = " ".join(value.split())
    if needed and not value:
        raise IssueError(f"{label} is missing.")
    if len(value) > most:
        raise IssueError(f"{label} can have at most {most} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise IssueError(f"{label} contains characters that cannot be saved.") from None
    return value


def repository(value, *, needed: bool = False) -> str:
    """"owner/name", also from a pasted address. Empty if there is none."""
    value = line(value, "The repository", 300, needed=needed)
    value = re.sub(r"^(https?://)?(www\.)?github\.com/", "", value, flags=re.IGNORECASE).strip("/")
    value = "/".join(value.split("/")[:2]).removesuffix(".git")
    if not value:
        return ""
    match = REPOSITORY.fullmatch(value)
    if match is None or match[2] in (".", ".."):
        raise IssueError("Enter the repository as owner/name, for example octocat/hello-world.")
    return value


def _check_question(value, number: int) -> dict:
    if not isinstance(value, dict):
        raise IssueError("A question must be a JSON object.")
    for key in ("long", "required"):
        if not isinstance(value.get(key), bool):
            raise IssueError(f"'{key}' must be true or false.")
    return {
        "label": line(value.get("label"), f"Question {number}", MAX_QUESTION),
        "hint": line(value.get("hint", ""), f"The hint of question {number}", MAX_HINT, needed=False),
        "long": value["long"], "required": value["required"],
    }


def check(value) -> dict:
    if not isinstance(value, dict):
        raise IssueError("'kind' must be a JSON object.")
    labels, questions = value.get("labels"), value.get("questions")
    if not isinstance(labels, list) or len(labels) > MAX_LABELS:
        raise IssueError(f"There can be at most {MAX_LABELS} labels.")
    if not isinstance(questions, list) or not 1 <= len(questions) <= MAX_QUESTIONS:
        raise IssueError(f"There must be 1 to {MAX_QUESTIONS} questions.")
    if value.get("emoji") not in ("", *EMOJIS):
        raise IssueError("Choose one of the offered emojis.")
    return {
        "name": line(value.get("name"), "The name", MAX_NAME),
        "emoji": value["emoji"],
        "repository": repository(value.get("repository", "")),
        "labels": list(dict.fromkeys(line(label, "A label", MAX_LABEL) for label in labels)),
        "questions": [_check_question(question, number) for number, question in enumerate(questions, 1)],
    }
