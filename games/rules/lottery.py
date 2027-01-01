"""The lottery: what is in the pot, and who wins it."""

SHARES = (70, 20, 10)   # Percent for the first, second and third prize.
KEPT = 5                # Percent of all tickets that nobody gets.


def pot(spent: int) -> int:
    return spent * (100 - KEPT) // 100


def draw(tickets: dict[int, int], rng) -> list[int]:
    """Up to three winners, each only once. More tickets mean a better chance."""
    left, winners = dict(tickets), []
    while left and len(winners) < len(SHARES):
        number = rng.randrange(sum(left.values()))
        for user, count in left.items():
            if number < count:
                winners.append(user)
                del left[user]
                break
            number -= count
    return winners


def prizes(amount: int, winners: int) -> list[int]:
    """The pot in parts. With fewer than three winners, the first gets what is left over."""
    parts = [amount * share // 100 for share in SHARES[:winners]]
    if parts:
        parts[0] += amount - sum(parts)
    return parts
