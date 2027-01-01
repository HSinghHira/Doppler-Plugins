"""Finding out which invite link somebody used.

Discord does not say it. It only counts how often each link was used, so the
counts from before and after somebody joined are compared.
"""

from dataclasses import dataclass, replace

# A link for a single use disappears when it is used. One that somebody deleted
# longer ago than this cannot be the one.
JUST_DELETED = 30
# When two people join at once, the second use shows up before the second join.
# After this many seconds without that join, the use is written off.
LATE = 60


@dataclass(frozen=True)
class Link:
    code: str
    inviter_id: int | None  # None for the server's own address, widgets and links made by bots.
    uses: int = 0
    max_uses: int = 0
    expires_at: int = 0
    deleted_at: float = 0


@dataclass(frozen=True)
class Credit:
    inviter_id: int | None = None
    code: str = ""


class Links:
    def __init__(self):
        self.known: dict[str, Link] | None = None  # None while nothing is known to compare with.
        self._late: dict[str, int] = {}
        self._late_at = 0.0

    def forget(self):
        self.known, self._late = None, {}

    def created(self, link: Link):
        if self.known is not None:
            self.known.setdefault(link.code, link)

    def deleted(self, code: str, now: float):
        if self.known and code in self.known:
            self.known[code] = replace(self.known[code], deleted_at=now)

    def used(self, current: dict[str, Link], people: int, now: float) -> dict[str, int]:
        """How often each link was used since the last time, as far as it is not explained yet."""
        if self.known is None:
            return {}
        if self._late and now - self._late_at > LATE:
            for code, uses in self._late.items():
                if code in self.known:
                    self.known[code] = replace(self.known[code], uses=max(uses, self.known[code].uses))
            self._late = {}
        found = {}
        for code, link in current.items():
            before = self.known[code].uses if code in self.known else 0
            if link.uses > before:
                found[code] = link.uses - before
        if sum(found.values()) < people:
            for code, link in self.known.items():
                left = link.max_uses - link.uses
                expired = 0 < link.expires_at <= now
                recent = not link.deleted_at or now - link.deleted_at <= JUST_DELETED
                if code not in current and 0 < left <= people and recent and not expired:
                    found[code] = left
        return found

    def credit(self, current: dict[str, Link], people: int, now: float, live: bool) -> Credit:
        """Whose link these people used. Nobody's, if it could have been more than one person's.

        `live` means that all of them were seen joining just now, so that uses
        nobody accounts for belong to somebody whose join is still to come.
        """
        used = self.used(current, people, now)
        links = {code: current.get(code) or self.known[code] for code in used}
        owners = {link.inviter_id or link.code for link in links.values()}
        total = sum(used.values())
        sure = len(owners) == 1 and total >= people
        self.known, self._late = dict(current), {}
        if not sure:
            return Credit()
        if live and total > people:
            extra = total - people
            self._late_at = now
            for code in used:
                if code in current and extra:
                    part = min(extra, used[code])
                    extra -= part
                    self._late[code] = current[code].uses
                    self.known[code] = replace(current[code], uses=current[code].uses - part)
        code, link = next(iter(links.items()))
        return Credit(link.inviter_id, code if len(links) == 1 else "")
