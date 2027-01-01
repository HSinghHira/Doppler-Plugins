"""What a position consists of, and the checks for it."""

from .errors import ApplicationError

MAX_POSITIONS = 10
MAX_NAME, MAX_DESCRIPTION, MAX_ACCEPTED = 40, 200, 1000
MAX_ROLES = 3
MAX_DAYS = 3650
MAX_QUESTIONS = 10
PER_FORM = 5                 # A form in Discord holds five fields, so more questions take a second one.
MAX_QUESTION, MAX_HINT = 45, 100
MAX_OPTIONS, MAX_OPTION = 10, 80
MAX_SHORT, MAX_LONG = 200, 1000
KINDS = ("short", "long", "choice")
EMOJIS = ("🛡️", "🔨", "🤝", "🎧", "🎉", "🎨", "📝", "📣", "🌍", "🎮", "💻", "🧩")


def _question(label, kind="long", hint="", required=True, options=()):
    return {"label": label, "hint": hint, "kind": kind, "required": required, "options": list(options)}


# Closed at first, so that nobody applies before the roles and the channel are set.
FIRST = (
    {"name": "Moderator", "emoji": "🛡️", "description": "Keeps the chat friendly and helps when there is trouble.",
     "open": False, "roles": [], "min_days": 14, "accepted": "", "questions": [
         _question("How old are you?", "choice", options=("Under 16", "16 or 17", "18 or older")),
         _question("What is your time zone?", "short", "For example CET or UTC+5:30"),
         _question("When are you usually online?", "short"),
         _question("Why do you want to be a moderator?"),
         _question("What have you moderated before?", required=False),
         _question("Two members insult each other.", hint="What do you do?"),
         _question("A friend of yours breaks a rule.", hint="What do you do?"),
     ]},
    {"name": "Helper", "emoji": "🤝", "description": "Answers questions and welcomes new members.",
     "open": False, "roles": [], "min_days": 7, "accepted": "", "questions": [
         _question("What is your time zone?", "short", "For example CET or UTC+5:30"),
         _question("Why do you want to help?"),
         _question("What do you know a lot about?", required=False),
     ]},
)


def line(value, label: str, most: int, *, needed: bool = True) -> str:
    return text(" ".join(value.split()) if isinstance(value, str) else value, label, most, needed=needed)


def text(value, label: str, most: int, *, needed: bool = False) -> str:
    if not isinstance(value, str):
        raise ApplicationError(f"{label} must be text.")
    value = value.replace("\r\n", "\n").strip()
    if needed and not value:
        raise ApplicationError(f"{label} is missing.")
    if len(value) > most:
        raise ApplicationError(f"{label} can have at most {most} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise ApplicationError(f"{label} contains characters that cannot be saved.") from None
    return value


def _check_question(value, number: int) -> dict:
    if not isinstance(value, dict):
        raise ApplicationError("A question must be a JSON object.")
    if value.get("kind") not in KINDS:
        raise ApplicationError(f"Question {number} needs one of the offered kinds of answers.")
    if not isinstance(value.get("required"), bool):
        raise ApplicationError("'required' must be true or false.")
    options = []
    if value["kind"] == "choice":
        options = value.get("options")
        if not isinstance(options, list) or not 2 <= len(options) <= MAX_OPTIONS:
            raise ApplicationError(f"Question {number} needs 2 to {MAX_OPTIONS} answers to choose from.")
        options = [line(option, f"An answer of question {number}", MAX_OPTION) for option in options]
        if len(set(options)) != len(options):
            raise ApplicationError(f"Question {number} has the same answer twice.")
    return {
        "label": line(value.get("label"), f"Question {number}", MAX_QUESTION),
        "hint": line(value.get("hint", ""), f"The hint of question {number}", MAX_HINT, needed=False),
        "kind": value["kind"], "required": value["required"], "options": options,
    }


def _role(value) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > 20:
        raise ApplicationError("A role must be given by its ID, as text.")
    return int(value)


def check(value) -> dict:
    """A position as the page sends it."""
    if not isinstance(value, dict):
        raise ApplicationError("'position' must be a JSON object.")
    roles, questions, days = value.get("roles"), value.get("questions"), value.get("min_days")
    if not isinstance(roles, list) or len(roles) > MAX_ROLES:
        raise ApplicationError(f"A position can give at most {MAX_ROLES} roles.")
    if not isinstance(questions, list) or not 1 <= len(questions) <= MAX_QUESTIONS:
        raise ApplicationError(f"There must be 1 to {MAX_QUESTIONS} questions.")
    if type(days) is not int or not 0 <= days <= MAX_DAYS:      # bool is a kind of int in Python.
        raise ApplicationError(f"The days on the server must be a whole number from 0 to {MAX_DAYS}.")
    if value.get("emoji") not in ("", *EMOJIS):
        raise ApplicationError("Choose one of the offered emojis.")
    if not isinstance(value.get("open"), bool):
        raise ApplicationError("'open' must be true or false.")
    return {
        "name": line(value.get("name"), "The name", MAX_NAME),
        "emoji": value["emoji"],
        "description": line(value.get("description", ""), "The description", MAX_DESCRIPTION, needed=False),
        "open": value["open"],
        "roles": list(dict.fromkeys(_role(role) for role in roles)),
        "min_days": days,
        "accepted": text(value.get("accepted", ""), "The message for accepted members", MAX_ACCEPTED),
        "questions": [_check_question(question, number) for number, question in enumerate(questions, 1)],
    }
