"""The reminders, and the time zones that members chose."""

COLUMNS = ("id", "user_id", "text", "link", "channel_id", "repeat", "zone", "first_at", "next_at", "snooze_at",
           "created_at", "last_at", "times", "problem")
_SELECT = f"SELECT {', '.join(COLUMNS)} FROM reminders "  # noqa: S608
_WAITING = "(next_at IS NOT NULL OR snooze_at IS NOT NULL)"
_DUE = "MIN(COALESCE(next_at, snooze_at), COALESCE(snooze_at, next_at))"

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS reminders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        text TEXT NOT NULL,
        link TEXT NOT NULL DEFAULT '',
        channel_id INTEGER NOT NULL DEFAULT 0,
        repeat TEXT NOT NULL DEFAULT '',
        zone TEXT NOT NULL,
        first_at INTEGER NOT NULL,
        next_at INTEGER,
        snooze_at INTEGER,
        created_at INTEGER NOT NULL,
        last_at INTEGER,
        times INTEGER NOT NULL DEFAULT 0,
        problem TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS reminders_user ON reminders (user_id);
    CREATE TABLE IF NOT EXISTS zones (user_id INTEGER PRIMARY KEY, zone TEXT NOT NULL);
    """,
)


def due(reminder: dict) -> int | None:
    """When it comes next: at its own time, or when it was put off to."""
    return min((at for at in (reminder["next_at"], reminder["snooze_at"]) if at is not None), default=None)


def _reminders(rows) -> list[dict]:
    return [dict(zip(COLUMNS, row, strict=True)) for row in rows]


class Store:
    def __init__(self, db):
        self.db = db

    async def migrate(self):
        (version,) = await self.db.fetchone("PRAGMA user_version")
        if version > len(MIGRATIONS):
            raise RuntimeError("The database was written by a newer version of this plugin.")
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            try:
                await self.db.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
            except Exception:
                # Not executescript(), which would commit the half-finished upgrade first.
                await self.db.execute("ROLLBACK")
                raise

    async def get(self, reminder_id: int) -> dict | None:
        found = _reminders(await self.db.fetchall(f"{_SELECT} WHERE id = ?", (reminder_id,)))
        return found[0] if found else None

    async def waiting(self, user_id: int | None = None) -> list[dict]:
        """Those still to come, soonest first."""
        rows = await self.db.fetchall(
            f"{_SELECT} WHERE {_WAITING} AND (?1 IS NULL OR user_id = ?1) ORDER BY {_DUE}, id", (user_id,))
        return _reminders(rows)

    async def count(self, user_id: int) -> int:
        return (await self.db.fetchone(
            f"SELECT COUNT(*) FROM reminders WHERE user_id = ? AND {_WAITING}", (user_id,)))[0]  # noqa: S608

    async def missed(self, user_id: int | None = None) -> list[dict]:
        """Those that are over, but never reached the member."""
        rows = await self.db.fetchall(
            f"{_SELECT} WHERE NOT {_WAITING} AND problem != '' AND (?1 IS NULL OR user_id = ?1) "
            "ORDER BY last_at DESC, id", (user_id,))
        return _reminders(rows)

    async def due(self, now: int) -> list[int]:
        rows = await self.db.fetchall(
            f"SELECT id FROM reminders WHERE {_WAITING} AND {_DUE} <= ? ORDER BY {_DUE}, id", (now,))  # noqa: S608
        return [row[0] for row in rows]

    async def soonest(self, after: int) -> int | None:
        return (await self.db.fetchone(
            f"SELECT MIN({_DUE}) FROM reminders WHERE {_WAITING} AND {_DUE} > ?", (after,)))[0]  # noqa: S608

    async def add(self, **values) -> int:
        """Column names come from the service, never from a request."""
        await self.db.execute(
            f"INSERT INTO reminders ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",  # noqa: S608
            tuple(values.values()),
        )
        # The service adds one at a time, so the newest is this one.
        return (await self.db.fetchone("SELECT MAX(id) FROM reminders"))[0]

    async def change(self, reminder_id: int, **values):
        await self.db.execute(
            f"UPDATE reminders SET {', '.join(f'{key} = ?' for key in values)} WHERE id = ?",  # noqa: S608
            (*values.values(), reminder_id),
        )

    async def delete(self, reminder_id: int):
        await self.db.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))

    async def delete_old(self, before: int):
        await self.db.execute(
            f"DELETE FROM reminders WHERE NOT {_WAITING} AND COALESCE(last_at, created_at) < ?", (before,))  # noqa: S608

    async def zone(self, user_id: int) -> str | None:
        row = await self.db.fetchone("SELECT zone FROM zones WHERE user_id = ?", (user_id,))
        return row[0] if row else None

    async def set_zone(self, user_id: int, zone: str | None):
        if zone is None:
            await self.db.execute("DELETE FROM zones WHERE user_id = ?", (user_id,))
        else:
            await self.db.execute("INSERT OR REPLACE INTO zones (user_id, zone) VALUES (?, ?)", (user_id, zone))
