"""The events, who signed up and who still has to be told something. Of members, only IDs and times are kept."""

import json

COLUMNS = ("id", "spec", "status", "host_id", "message", "created_at", "starts_at", "closed_at", "checked_at", "phase",
           "post", "stale", "problem")
SELECT = f"SELECT {', '.join(COLUMNS)} FROM events"  # noqa: S608
OPEN, GOING, WAITING = "open", "going", "waiting"

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        spec TEXT NOT NULL,
        status TEXT NOT NULL,                  -- new, open, ended or cancelled
        host_id INTEGER NOT NULL,
        message TEXT NOT NULL DEFAULT '',      -- "channel message"
        created_at INTEGER NOT NULL,
        starts_at INTEGER NOT NULL,
        closed_at INTEGER,
        checked_at INTEGER NOT NULL,           -- reminders that were due before this are done
        phase TEXT NOT NULL DEFAULT '',        -- what the message in Discord shows
        post INTEGER NOT NULL DEFAULT 0,       -- whether the clock still has to post it
        stale INTEGER NOT NULL DEFAULT 0,
        problem TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE signups (
        id INTEGER PRIMARY KEY AUTOINCREMENT,  -- also the order on the waiting list
        event_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        state TEXT NOT NULL,                   -- going or waiting
        signed_at INTEGER NOT NULL,
        UNIQUE (event_id, user_id)
    );
    CREATE TABLE notices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        kind TEXT NOT NULL,                    -- remind, up, moved or cancelled
        public INTEGER NOT NULL DEFAULT 0      -- 1 when a private message did not arrive
    );
    """,
)


def _event(row: tuple) -> dict:
    found = dict(zip(COLUMNS, row, strict=True))
    return {**found, "spec": json.loads(found["spec"]), "stale": bool(found["stale"]), "post": bool(found["post"])}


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

    # ----------------------------------------------------------------- events

    async def all(self) -> list[dict]:
        return [_event(row) for row in await self.db.fetchall(f"{SELECT} ORDER BY id")]

    async def open(self) -> list[dict]:
        return [_event(row) for row in await self.db.fetchall(f"{SELECT} WHERE status = 'open' ORDER BY id")]

    async def waiting(self) -> list[dict]:
        """Those that the clock has to look at."""
        return [_event(row) for row in await self.db.fetchall(f"{SELECT} WHERE status = 'open' OR stale ORDER BY id")]

    async def get(self, event_id: int) -> dict | None:
        row = await self.db.fetchone(f"{SELECT} WHERE id = ?", (event_id,))
        return _event(row) if row else None

    async def add(self, spec: dict, host_id: int, now: int, starts_at: int) -> int:
        return await self.db.execute(
            "INSERT INTO events (spec, status, host_id, created_at, starts_at, checked_at) "
            "VALUES (?, 'new', ?, ?, ?, ?)",
            (json.dumps(spec), host_id, now, starts_at, now),
        )

    async def change(self, event_id: int, **values):
        """Column names come from the service, never from a request."""
        if "spec" in values:
            values["spec"] = json.dumps(values["spec"])
        await self.db.execute(
            f"UPDATE events SET {', '.join(f'{key} = ?' for key in values)} WHERE id = ?",  # noqa: S608
            (*values.values(), event_id),
        )

    async def close(self, event_id: int, status: str, now: int, next_at: int | None, *, tell: bool = False):
        """End or cancel an event, and create the one that follows, which the clock then posts."""
        number, now = int(event_id), int(now)
        script = [f"UPDATE events SET status = '{status}', closed_at = {now}, post = 0, stale = 1, problem = '' "  # noqa: S608
                  f"WHERE id = {number};", f"DELETE FROM notices WHERE event_id = {number};"]  # noqa: S608
        if tell:
            script.append(self._tell(number, "cancelled"))
        if next_at is not None:
            script.append("INSERT INTO events (spec, status, host_id, created_at, starts_at, checked_at, post) "  # noqa: S608
                          f"SELECT spec, 'open', host_id, {now}, {int(next_at)}, {now}, 1 FROM events "
                          f"WHERE id = {number};")
        await self._together("\n".join(script))

    async def message_gone(self, message: str):
        await self.db.execute("UPDATE events SET message = '' WHERE message = ?", (message,))

    async def drop_unposted(self):
        """What was left behind when the bot stopped in the middle of posting."""
        await self.db.execute("DELETE FROM events WHERE status = 'new'")

    async def delete(self, event_id: int):
        number = int(event_id)
        await self._together(
            f"DELETE FROM signups WHERE event_id = {number};"  # noqa: S608
            f"DELETE FROM notices WHERE event_id = {number};"
            f"DELETE FROM events WHERE id = {number};"
        )

    async def old(self, closed_before: int) -> list[int]:
        rows = await self.db.fetchall(
            "SELECT id FROM events WHERE status != 'open' AND closed_at < ?", (closed_before,))
        return [row[0] for row in rows]

    # --------------------------------------------------------------- sign-ups

    async def signups(self, event_id: int) -> dict[str, list[int]]:
        """Who is going and who is waiting, each in the order in which they signed up."""
        rows = await self.db.fetchall(
            "SELECT user_id, state FROM signups WHERE event_id = ? ORDER BY id", (event_id,))
        return {state: [row[0] for row in rows if row[1] == state] for state in (GOING, WAITING)}

    async def counts(self) -> dict[tuple[int, str], int]:
        rows = await self.db.fetchall("SELECT event_id, state, COUNT(*) FROM signups GROUP BY event_id, state")
        return {(row[0], row[1]): row[2] for row in rows}

    async def of_member(self, user_id: int) -> dict[int, str]:
        return dict(await self.db.fetchall("SELECT event_id, state FROM signups WHERE user_id = ?", (user_id,)))

    async def enter(self, event_id: int, user_id: int, state: str, now: int) -> bool:
        """Whether they are in. In one statement, so that nobody gets in while the event is cancelled."""
        await self.db.execute(
            "INSERT OR IGNORE INTO signups (event_id, user_id, state, signed_at) "
            "SELECT id, ?, ?, ? FROM events WHERE id = ? AND status = 'open' AND starts_at > ?",
            (user_id, state, now, event_id, now),
        )
        return await self.db.fetchone(
            "SELECT 1 FROM signups WHERE event_id = ? AND user_id = ?", (event_id, user_id)) is not None

    async def leave(self, event_id: int, user_ids):
        ids = ", ".join(str(int(user_id)) for user_id in user_ids)
        await self._together(
            f"DELETE FROM signups WHERE event_id = {int(event_id)} AND user_id IN ({ids});"  # noqa: S608
            f"DELETE FROM notices WHERE event_id = {int(event_id)} AND user_id IN ({ids});"
        )

    async def move_up(self, event_id: int, user_ids):
        """Give members from the waiting list a place, and remember to tell them."""
        number, script = int(event_id), []
        for user_id in map(int, user_ids):
            script += [f"UPDATE signups SET state = 'going' WHERE event_id = {number} AND user_id = {user_id};",  # noqa: S608
                       f"INSERT INTO notices (event_id, user_id, kind) VALUES ({number}, {user_id}, 'up');"]  # noqa: S608
        await self._together("\n".join(script))

    # ---------------------------------------------------------------- notices

    @staticmethod
    def _tell(event_id: int, kind: str, state: str | None = None) -> str:
        only = f" AND state = '{state}'" if state else ""
        return (f"INSERT INTO notices (event_id, user_id, kind) SELECT event_id, user_id, '{kind}' "  # noqa: S608
                f"FROM signups WHERE event_id = {int(event_id)}{only} ORDER BY id;")

    async def remind(self, event_id: int, now: int, *, tell: bool):
        """Queue a reminder, and note in the same step that it was due."""
        script = f"UPDATE events SET checked_at = {int(now)} WHERE id = {int(event_id)};"  # noqa: S608
        await self._together(script + (self._tell(event_id, "remind", GOING) if tell else ""))

    async def moved(self, event_id: int):
        """Tell everybody that the time has changed. What was still to be said about the old one is not."""
        await self._together(
            f"DELETE FROM notices WHERE event_id = {int(event_id)} AND kind IN ('remind', 'moved');"  # noqa: S608
            + self._tell(event_id, "moved"))

    async def notices(self) -> list[dict]:
        rows = await self.db.fetchall("SELECT id, event_id, user_id, kind, public FROM notices ORDER BY id")
        return [dict(zip(("id", "event_id", "user_id", "kind", "public"), row, strict=True)) for row in rows]

    async def take(self, notices: list[dict]):
        await self.db.executemany("DELETE FROM notices WHERE id = ?", [(notice["id"],) for notice in notices])

    async def put_back(self, notices: list[dict], *, public: bool):
        """Under the same IDs, so that the order stays. Not for events that were deleted in the meantime."""
        await self.db.executemany(
            "INSERT OR IGNORE INTO notices (id, event_id, user_id, kind, public) "
            "SELECT ?, id, ?, ?, ? FROM events WHERE id = ?",
            [(notice["id"], notice["user_id"], notice["kind"], int(public), notice["event_id"]) for notice in notices],
        )
