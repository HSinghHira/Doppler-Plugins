"""What happened, and what has to be given back when somebody is let in again."""

import json
import time

COLUMNS = ("id", "created_at", "kind", "user_id", "user_name", "is_bot", "measure", "ends_at", "saved", "details",
           "problem", "released_by", "channel_id", "message_id")
KEPT = 500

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
        """The names are columns, and always come from this plugin's code."""
        values = {key: json.dumps(value) if isinstance(value, dict) else value for key, value in values.items()}
        await self.db.execute(
            f"UPDATE incidents SET {', '.join(f'{key} = ?' for key in values)} WHERE id = ?",  # noqa: S608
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
