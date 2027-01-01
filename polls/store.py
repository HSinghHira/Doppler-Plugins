"""The polls and their votes. Of members, only IDs are kept, and for anonymous polls not even those after the end."""

import json

COLUMNS = ("id", "spec", "status", "author_id", "message", "created_at", "starts_at", "opened_at", "ends_at",
           "closed_at", "announce", "stale", "problem")
SELECT = f"SELECT {', '.join(COLUMNS)} FROM polls"  # noqa: S608
PLANNED, OPEN, ENDED, CANCELLED = "planned", "open", "ended", "cancelled"

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE polls (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        spec TEXT NOT NULL,
        status TEXT NOT NULL,                  -- new, planned, posting, open, ended or cancelled
        author_id INTEGER NOT NULL,            -- 0 for the dashboard
        message TEXT NOT NULL DEFAULT '',      -- "channel message"
        created_at INTEGER NOT NULL,
        starts_at INTEGER NOT NULL,            -- as planned, which polls that repeat are counted from
        opened_at INTEGER,                     -- when it was really posted
        ends_at INTEGER,                       -- NULL without an end
        closed_at INTEGER,
        announce INTEGER NOT NULL DEFAULT 0,   -- whether the result still has to be posted
        stale INTEGER NOT NULL DEFAULT 0,      -- whether the message shows old numbers
        problem TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE ballots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        poll_id INTEGER NOT NULL,
        user_id INTEGER,                       -- NULL once an anonymous poll is over
        choices TEXT NOT NULL,                 -- answer IDs, in order
        weight INTEGER NOT NULL,
        UNIQUE (poll_id, user_id)
    );
    CREATE TABLE added (
        poll_id INTEGER NOT NULL,              -- who has added an answer, also if staff removed it
        user_id INTEGER NOT NULL,
        PRIMARY KEY (poll_id, user_id)
    );
    """,
)


def _poll(row: tuple) -> dict:
    found = dict(zip(COLUMNS, row, strict=True))
    return {**found, "spec": json.loads(found["spec"]), "stale": bool(found["stale"]),
            "announce": bool(found["announce"])}


def _choices(text: str) -> list[int]:
    return [int(one) for one in text.split()]


class Store:
    def __init__(self, db):
        self.db = db

    async def migrate(self):
        (version,) = await self.db.fetchone("PRAGMA user_version")
        if version > len(MIGRATIONS):
            raise RuntimeError("The database was written by a newer version of this plugin.")
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            await self._together(f"{script}\nPRAGMA user_version = {number};")

    async def _together(self, script: str):
        """Run several statements completely or not at all."""
        try:
            await self.db.executescript(f"BEGIN;\n{script}\nCOMMIT;")
        except Exception:
            # Not executescript(), which would commit the half-finished change first.
            await self.db.execute("ROLLBACK")
            raise

    # ------------------------------------------------------------------ polls

    async def all(self) -> list[dict]:
        return [_poll(row) for row in await self.db.fetchall(f"{SELECT} ORDER BY id")]

    async def waiting(self) -> list[dict]:
        """Those that the clock has to look at."""
        return [_poll(row) for row in await self.db.fetchall(
            f"{SELECT} WHERE status IN ('planned', 'open') OR stale OR announce ORDER BY id")]

    async def get(self, poll_id: int) -> dict | None:
        row = await self.db.fetchone(f"{SELECT} WHERE id = ?", (poll_id,))
        return _poll(row) if row else None

    async def running(self) -> int:
        return (await self.db.fetchone("SELECT COUNT(*) FROM polls WHERE status IN ('planned', 'open')"))[0]

    async def add(self, spec: dict, status: str, author_id: int, now: int, starts_at: int) -> int:
        return await self.db.execute(
            "INSERT INTO polls (spec, status, author_id, created_at, starts_at) VALUES (?, ?, ?, ?, ?)",
            (json.dumps(spec), status, author_id, now, starts_at))

    async def change(self, poll_id: int, **values):
        """Column names come from the service, never from a request."""
        if "spec" in values:
            values["spec"] = json.dumps(values["spec"])
        await self.db.execute(
            f"UPDATE polls SET {', '.join(f'{key} = ?' for key in values)} WHERE id = ?",  # noqa: S608
            (*values.values(), poll_id))

    async def close(self, poll_id: int, status: str, now: int, *, announce: bool, without=(), forget: bool,
                    next_id: int | None):
        """End or cancel a poll. `without` are voters who left, `forget` takes away who voted, and `next_id` is the
        poll that follows, which was added as new."""
        number = int(poll_id)
        gone = ", ".join(str(int(user_id)) for user_id in without)
        script = [f"UPDATE polls SET status = '{status}', closed_at = {int(now)}, stale = 1, problem = '', "  # noqa: S608
                  f"announce = {int(announce)} WHERE id = {number};",
                  f"DELETE FROM ballots WHERE poll_id = {number} AND user_id IN ({gone});"]  # noqa: S608
        if forget:
            # Written again in an order that says nothing about who voted when.
            script += [
                "CREATE TEMP TABLE forgotten AS SELECT poll_id, choices, weight FROM ballots "  # noqa: S608
                f"WHERE poll_id = {number} ORDER BY choices, weight;",
                f"DELETE FROM ballots WHERE poll_id = {number};",  # noqa: S608
                "INSERT INTO ballots (poll_id, choices, weight) SELECT poll_id, choices, weight FROM forgotten;",
                "DROP TABLE forgotten;",
                f"DELETE FROM added WHERE poll_id = {number};",  # noqa: S608
            ]
        if next_id is not None:
            script.append(f"UPDATE polls SET status = 'planned' WHERE id = {int(next_id)};")  # noqa: S608
        await self._together("\n".join(script))

    async def message_gone(self, message: str):
        await self.db.execute("UPDATE polls SET message = '' WHERE message = ?", (message,))

    async def tidy(self):
        """What was left behind when the bot stopped in the middle of posting."""
        await self.db.execute("DELETE FROM polls WHERE status = 'new'")
        await self.db.execute("UPDATE polls SET status = 'planned' WHERE status = 'posting'")

    async def delete(self, poll_id: int):
        number = int(poll_id)
        await self._together("\n".join(
            f"DELETE FROM {table} WHERE {column} = {number};"  # noqa: S608
            for table, column in (("ballots", "poll_id"), ("added", "poll_id"), ("polls", "id"))))

    async def old(self, closed_before: int) -> list[int]:
        rows = await self.db.fetchall(
            "SELECT id FROM polls WHERE status IN ('ended', 'cancelled') AND closed_at < ?", (closed_before,))
        return [row[0] for row in rows]

    # ------------------------------------------------------------------ votes

    async def ballots(self, poll_id: int) -> list[tuple[int, list[int]]]:
        rows = await self.db.fetchall("SELECT weight, choices FROM ballots WHERE poll_id = ?", (poll_id,))
        return [(weight, _choices(choices)) for weight, choices in rows]

    async def voters(self, poll_id: int) -> list[dict]:
        rows = await self.db.fetchall(
            "SELECT user_id, weight, choices FROM ballots WHERE poll_id = ? AND user_id IS NOT NULL ORDER BY id",
            (poll_id,))
        return [{"user_id": user_id, "weight": weight, "choices": _choices(choices)}
                for user_id, weight, choices in rows]

    async def own(self, poll_id: int, user_id: int) -> list[int]:
        row = await self.db.fetchone(
            "SELECT choices FROM ballots WHERE poll_id = ? AND user_id = ?", (poll_id, user_id))
        return _choices(row[0]) if row else []

    async def of_member(self, user_id: int) -> set[int]:
        return {row[0] for row in await self.db.fetchall("SELECT poll_id FROM ballots WHERE user_id = ?", (user_id,))}

    async def counts(self) -> dict[int, int]:
        return dict(await self.db.fetchall("SELECT poll_id, COUNT(*) FROM ballots GROUP BY poll_id"))

    async def vote(self, poll_id: int, user_id: int, choices: list[int], weight: int):
        await self.db.execute(
            "INSERT INTO ballots (poll_id, user_id, choices, weight) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (poll_id, user_id) DO UPDATE SET choices = excluded.choices, weight = excluded.weight",
            (poll_id, user_id, " ".join(map(str, choices)), weight))

    async def unvote(self, poll_id: int, user_id: int):
        await self.db.execute("DELETE FROM ballots WHERE poll_id = ? AND user_id = ?", (poll_id, user_id))

    async def drop_answers(self, poll_id: int, removed: set[int]):
        """Take removed answers out of the votes."""
        rows = await self.db.fetchall("SELECT id, choices FROM ballots WHERE poll_id = ?", (poll_id,))
        script = []
        for ballot_id, text in rows:
            choices = _choices(text)
            if removed.isdisjoint(choices):
                continue
            kept = " ".join(str(one) for one in choices if one not in removed)
            script.append(f"UPDATE ballots SET choices = '{kept}' WHERE id = {ballot_id};" if kept  # noqa: S608
                          else f"DELETE FROM ballots WHERE id = {ballot_id};")  # noqa: S608
        if script:
            await self._together("\n".join(script))

    async def has_added(self, poll_id: int, user_id: int) -> bool:
        return await self.db.fetchone(
            "SELECT 1 FROM added WHERE poll_id = ? AND user_id = ?", (poll_id, user_id)) is not None

    async def note_added(self, poll_id: int, user_id: int):
        await self.db.execute("INSERT OR IGNORE INTO added (poll_id, user_id) VALUES (?, ?)", (poll_id, user_id))
