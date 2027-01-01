"""What happened, and what has to be given back when somebody is let in again."""

import json
import time

COLUMNS = ("id", "created_at", "kind", "user_id", "user_name", "is_bot", "measure", "ends_at", "saved", "details",
           "problem", "released_by", "channel_id", "message_id")
KEPT = 500
RAID = ("id", "state", "cause", "started_at", "until_at", "ended_at", "started_by", "ended_by", "saved", "problem",
        "channel_id", "message_id")
RAIDER = ("seq", "user_id", "name", "joined_at", "status")
KEPT_RAIDS = 10
KEPT_DAYS = 30              # How long it is known who came with a raid.

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS incidents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at INTEGER NOT NULL,
        kind TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        user_name TEXT NOT NULL,
        is_bot INTEGER NOT NULL,
        measure TEXT NOT NULL,
        ends_at INTEGER NOT NULL DEFAULT 0,
        saved TEXT NOT NULL DEFAULT '{}',
        details TEXT NOT NULL DEFAULT '{}',
        problem TEXT NOT NULL DEFAULT '',
        released_by TEXT NOT NULL DEFAULT '',
        channel_id INTEGER NOT NULL DEFAULT 0,
        message_id INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS incidents_user ON incidents (user_id);
    """,
    """
    CREATE TABLE IF NOT EXISTS raids (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        state TEXT NOT NULL,
        cause TEXT NOT NULL,
        started_at INTEGER NOT NULL,
        until_at INTEGER NOT NULL,
        ended_at INTEGER NOT NULL DEFAULT 0,
        started_by TEXT NOT NULL DEFAULT '',
        ended_by TEXT NOT NULL DEFAULT '',
        saved TEXT NOT NULL DEFAULT '{}',
        problem TEXT NOT NULL DEFAULT '',
        channel_id INTEGER NOT NULL DEFAULT 0,
        message_id INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS raiders (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        raid_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        joined_at INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'here',
        UNIQUE (raid_id, user_id)
    );
    CREATE INDEX IF NOT EXISTS raiders_user ON raiders (user_id);
    """,
)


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

    @staticmethod
    def _read(row) -> dict:
        incident = dict(zip(COLUMNS, row, strict=True))
        return {**incident, "is_bot": bool(incident["is_bot"]), "saved": json.loads(incident["saved"]),
                "details": json.loads(incident["details"])}

    async def _select(self, rest: str, values=()) -> list[dict]:
        rows = await self.db.fetchall(f"SELECT {', '.join(COLUMNS)} FROM incidents {rest}", values)  # noqa: S608
        return [self._read(row) for row in rows]

    async def add(self, kind: str, user_id: int, user_name: str, is_bot: bool, details: dict) -> int:
        number = await self.db.execute(
            "INSERT INTO incidents (created_at, kind, user_id, user_name, is_bot, measure, details) "
            "VALUES (?, ?, ?, ?, ?, 'none', ?)",
            (int(time.time()), kind, user_id, user_name[:100], int(is_bot), json.dumps(details)),
        )
        # What is still to be given back is never forgotten.
        await self.db.execute(
            "DELETE FROM incidents WHERE id <= ? AND NOT (measure = 'pause' AND saved != '{}')", (number - KEPT,))
        return number

    async def change(self, number: int, **values):
        await self._change("incidents", number, values)

    async def _change(self, table: str, number: int, values: dict):
        """The names are columns, and always come from this plugin's code."""
        values = {key: json.dumps(value) if isinstance(value, dict) else value for key, value in values.items()}
        await self.db.execute(
            f"UPDATE {table} SET {', '.join(f'{key} = ?' for key in values)} WHERE id = ?",  # noqa: S608
            (*values.values(), number),
        )

    async def get(self, number: int) -> dict | None:
        found = await self._select("WHERE id = ?", (number,))
        return found[0] if found else None

    async def of(self, user_id: int) -> list[dict]:
        """Of one account, the newest first."""
        return await self._select("WHERE user_id = ? ORDER BY id DESC", (user_id,))

    async def page(self, kind: str, before: int, most: int) -> list[dict]:
        return await self._select(
            "WHERE (? = 'all' OR kind = ?) AND (? = 0 OR id < ?) ORDER BY id DESC LIMIT ?",
            (kind, kind, before, before, most))

    async def totals(self) -> dict:
        rows = await self.db.fetchall("SELECT kind, COUNT(*) FROM incidents GROUP BY kind")
        (held,) = await self.db.fetchone(
            "SELECT COUNT(*) FROM incidents WHERE saved != '{}' AND (ends_at = 0 OR ends_at > ? OR measure = 'pause')",
            (int(time.time()),))
        return {"trap": 0, "staff": 0, **dict(rows), "held": held}

    # ------------------------------------------------------------------ raids

    async def add_raid(self, cause: str, until_at: int) -> int:
        now = int(time.time())
        number = await self.db.execute(
            "INSERT INTO raids (state, cause, started_at, until_at) VALUES ('noticed', ?, ?, ?)",
            (cause, now, until_at))
        await self.db.execute("DELETE FROM raids WHERE id <= ? AND saved = '{}'", (number - KEPT_RAIDS,))
        await self.db.execute(
            "DELETE FROM raiders WHERE raid_id NOT IN (SELECT id FROM raids WHERE started_at > ?)",
            (now - KEPT_DAYS * 86400,))
        return number

    async def _raids(self, rest: str, values=()) -> list[dict]:
        rows = await self.db.fetchall(f"SELECT {', '.join(RAID)} FROM raids {rest}", values)  # noqa: S608
        raids = [dict(zip(RAID, row, strict=True)) for row in rows]
        return [{**raid, "saved": json.loads(raid["saved"])} for raid in raids]

    async def raids(self, most: int) -> list[dict]:
        """The newest first."""
        return await self._raids("ORDER BY id DESC LIMIT ?", (most,))

    async def raid(self, number: int) -> dict | None:
        found = await self._raids("WHERE id = ?", (number,))
        return found[0] if found else None

    async def unrestored(self) -> list[dict]:
        return await self._raids("WHERE state = 'over' AND saved != '{}' ORDER BY id DESC")

    async def change_raid(self, number: int, **values):
        await self._change("raids", number, values)

    async def add_raider(self, raid_id: int, user_id: int, name: str, joined_at: int):
        """Somebody who comes back goes to the end of the list."""
        await self.db.execute(
            "INSERT OR REPLACE INTO raiders (raid_id, user_id, name, joined_at) VALUES (?, ?, ?, ?)",
            (raid_id, user_id, name[:100], joined_at))

    async def raiders(self, raid_id: int) -> list[dict]:
        rows = await self.db.fetchall(
            f"SELECT {', '.join(RAIDER)} FROM raiders WHERE raid_id = ? ORDER BY seq", (raid_id,))  # noqa: S608
        return [dict(zip(RAIDER, row, strict=True)) for row in rows]

    async def raider_counts(self, raid_id: int) -> dict:
        return dict(await self.db.fetchall(
            "SELECT status, COUNT(*) FROM raiders WHERE raid_id = ? GROUP BY status", (raid_id,)))

    async def last_raider(self, raid_id: int) -> int:
        (last,) = await self.db.fetchone("SELECT COALESCE(MAX(seq), 0) FROM raiders WHERE raid_id = ?", (raid_id,))
        return last

    async def mark_raiders(self, raid_id: int, user_ids: list[int], status: str):
        await self.db.executemany("UPDATE raiders SET status = ? WHERE raid_id = ? AND user_id = ?",
                                  [(status, raid_id, user_id) for user_id in user_ids])

    async def raider_left(self, user_id: int):
        await self.db.execute("UPDATE raiders SET status = 'left' WHERE user_id = ? AND status = 'here'", (user_id,))
