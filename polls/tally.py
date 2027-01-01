"""Counting votes. Knows nothing about Discord or the database.

A ballot is (weight, choices). Choices are answer IDs, for a ranking with the favourite first.
"""

from .spec import answers


def count(spec: dict, ballots: list[tuple[int, list[int]]]) -> dict:
    """The result so far. `order` lists the answers with the best one first."""
    ids = [option["id"] for option in answers(spec)]
    # An answer may have been removed after somebody voted for it.
    ballots = [(weight, kept) for weight, choices in ballots if (kept := [one for one in choices if one in ids])]
    total, rounds, average = sum(weight for weight, _ in ballots), [], None
    points = dict.fromkeys(ids, 0)
    for weight, choices in ballots:
        for one in choices[:1] if spec["kind"] == "rank" else choices:
            points[one] += weight
    if spec["kind"] == "rank":
        winners, rounds, order = _runoff(ids, ballots)
    else:
        best = max(points.values(), default=0)
        winners = [one for one in ids if best and points[one] == best]
        order = sorted(ids, key=lambda one: -points[one])
    if spec["kind"] == "rate":
        average = sum(one * points[one] for one in ids) / total if total else None
        order = ids
    return {
        "voters": len(ballots), "total": total, "winners": winners, "rounds": rounds, "order": order,
        "average": average, "points": points,
        "share": {one: points[one] / total if total else 0.0 for one in ids},
    }


def _runoff(ids: list[int], ballots: list) -> tuple[list[int], list[dict], list[int]]:
    """Instant runoff: the answer with the fewest votes drops out, and its votes go to the next choice of whoever
    gave them, until one answer has more than half."""
    if not ballots:
        return [], [], ids
    left, rounds, dropped = list(ids), [], []
    while True:
        points = dict.fromkeys(left, 0)
        for weight, choices in ballots:
            if (one := next((one for one in choices if one in points), None)) is not None:
                points[one] += weight
        best = max(left, key=points.get)
        rounds.append({"points": points, "out": []})
        if points[best] * 2 > sum(points.values()):
            winners = [best]
            break
        last = _last(left, points, rounds, ballots)
        if len(last) == len(left):
            winners = list(left)
            break
        rounds[-1]["out"] = last
        dropped = last + dropped
        left = [one for one in left if one not in last]
    rest = sorted((one for one in left if one not in winners), key=lambda one: -points[one])
    return winners, rounds, [*winners, *rest, *dropped]


def _last(left: list[int], points: dict, rounds: list[dict], ballots: list) -> list[int]:
    """Who drops out. Of several with the fewest votes, those that had fewer in an earlier round, and then those that
    are on fewer ballots. If that does not decide it either, all of them."""
    def lowest(among, number):
        least = min(map(number, among))
        return [one for one in among if number(one) == least]

    last = lowest(left, points.get)
    if len(left) == 2 and len(last) == 2:
        return last     # A tie between the last two stays one.
    for earlier in reversed(rounds[:-1]):
        last = lowest(last, earlier["points"].get)
    return lowest(last, lambda one: sum(weight for weight, choices in ballots if one in choices))
