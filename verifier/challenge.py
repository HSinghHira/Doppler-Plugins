"""The challenges and the checks that decide who staff should look at."""

import secrets
import time

from .captcha import new_code, normalise

EMOJIS = ("🍎", "🚗", "🐱", "🌵", "⚽", "🎸", "🔑", "🍕", "🚀", "🌙", "🐟", "☂️", "🎁", "🏠", "🦋", "🍄")
CHOICES = 8
STEPS = 3
MAX_ATTEMPTS = 3

DAY = 24 * 3600

# Why somebody is held for staff. The keys are stored; the text may change.
REASONS = {
    "new_account": "The Discord account is new",
    "spam": "Discord marks the account as a likely spammer",
    "no_avatar": "The account has no profile picture",
    "rush": "Joined while many others were joining",
    "failed": f"Got the challenge wrong {MAX_ATTEMPTS} times",
    "rejected": "Staff rejected this member before",
    "returned": "Left with an unanswered warning and came back",
    "asked": "Asked staff for help instead of reading the picture",
    "role_removed": "The verified role was taken away",
}


def describe(reasons: list[str]) -> list[str]:
    return [REASONS.get(reason, reason) for reason in reasons]


class Challenge:
    """Press the right emojis in the right order. Mistakes only show at the end."""

    def __init__(self):
        picker = secrets.SystemRandom()
        self.choices = picker.sample(EMOJIS, CHOICES)
        self.answer = picker.sample(self.choices, STEPS)
        self.pressed: list[str] = []

    @property
    def complete(self) -> bool:
        return len(self.pressed) >= STEPS

    @property
    def passed(self) -> bool:
        return self.pressed == self.answer

    def press(self, emoji: str) -> bool:
        """Record a press. False when the challenge was already complete."""
        if self.complete:
            return False
        self.pressed.append(emoji)
        return True


class ImageChallenge:
    """Type the code from a picture. It counts once, however often it is sent."""

    def __init__(self):
        self.code = new_code()
        self.used = False

    def matches(self, text: str) -> bool:
        return normalise(text) == self.code


def account_reasons(member, min_days: int, hold_without_avatar: bool) -> list[str]:
    """What Discord shows about the account itself."""
    reasons = []
    if min_days and time.time() - member.created_at.timestamp() < min_days * DAY:
        reasons.append("new_account")
    if member.public_flags.spammer:
        reasons.append("spam")
    if hold_without_avatar and member.avatar is None:
        reasons.append("no_avatar")
    return reasons
