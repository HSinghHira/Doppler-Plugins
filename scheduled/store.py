"""The messages, when each is due next, and what became of the last post."""

import json

COLUMNS = ("id", "spec", "enabled", "next_at", "zone", "last_at", "last_message", "times", "problem")

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        spec TEXT NOT NULL,
        enabled INTEGER NOT NULL,
        next_at INTEGER,
        zone TEXT NOT NULL,
        last_at INTEGER,
        last_message TEXT NOT NULL DEFAULT '',
        times INTEGER NOT NULL DEFAULT 0,
        problem TEXT NOT NULL DEFAULT ''
    );
    """,
)


def _message(row: tuple) -> dict:
    message = dict(zip(COLUMNS, row, strict=True))
    return {**message, "spec": json.loads(message["spec"]), "enabled": bool(message["enabled"])}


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

    async def all(self) -> list[dict]:
        rows = await self.db.fetchall(f"SELECT {', '.join(COLUMNS)} FROM messages ORDER BY id")  # noqa: S608
        return [_message(row) for row in rows]

    async def get(self, message_id: int) -> dict | None:
        row = await self.db.fetchone(
            f"SELECT {', '.join(COLUMNS)} FROM messages WHERE id = ?", (message_id,))  # noqa: S608
        return _message(row) if row else None

    async def count(self) -> int:
        return (await self.db.fetchone("SELECT COUNT(*) FROM messages"))[0]

    async def add(self, spec: dict, enabled: bool, next_at: int | None, zone: str) -> int:
        await self.db.execute(
            "INSERT INTO messages (spec, enabled, next_at, zone) VALUES (?, ?, ?, ?)",
            (json.dumps(spec), enabled, next_at, zone),
        )
        # The service adds one at a time, so the newest is this one.
        return (await self.db.fetchone("SELECT MAX(id) FROM messages"))[0]

    async def change(self, message_id: int, **values):
        """Column names come from the service, never from a request."""
        if "spec" in values:
            values["spec"] = json.dumps(values["spec"])
        await self.db.execute(
            f"UPDATE messages SET {', '.join(f'{key} = ?' for key in values)} WHERE id = ?",  # noqa: S608
            (*values.values(), message_id),
        )

    async def delete(self, message_id: int):
        await self.db.execute("DELETE FROM messages WHERE id = ?", (message_id,))
