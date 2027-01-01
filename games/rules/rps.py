"""Rock Paper Scissors, as the first to win one, two or three rounds."""

HANDS = {"rock": "Rock", "paper": "Paper", "scissors": "Scissors"}
BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}
LENGTHS = {1: "One round", 2: "First to 2", 3: "First to 3"}


def winner(one: str, other: str) -> int | None:
    """0 or 1 for who wins, or None for a draw."""
    if one == other:
        return None
    return 0 if BEATS[one] == other else 1
