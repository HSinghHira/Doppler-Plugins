"""The sticky messages, where each was posted last, and copies that still have to be deleted."""

import json

COLUMNS = ("channel_id", "spec", "enabled", "message_id", "posted_at", "problem")

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS stickies (
        channel_id INTEGER PRIMARY KEY,
        spec TEXT NOT NULL,
        enabled INTEGER NOT NULL,
        message_id INTEGER NOT NULL DEFAULT 0,
        posted_at REAL NOT NULL DEFAULT 0,
        problem TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS leftovers (
        message_id INTEGER PRIMARY KEY,
        channel_id INTEGER NOT NULL
    );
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

    async def all(self) -> list[dict]:
        rows = await self.db.fetchall(f"SELECT {', '.join(COLUMNS)} FROM stickies")  # noqa: S608
        stickies = [dict(zip(COLUMNS, row, strict=True)) for row in rows]
        return [{**sticky, "spec": json.loads(sticky["spec"]), "enabled": bool(sticky["enabled"])}
                for sticky in stickies]

    async def save(self, channel_id: int, spec: dict, enabled: bool):
        await self.db.execute(
            "INSERT INTO stickies (channel_id, spec, enabled) VALUES (?, ?, ?) "
            "ON CONFLICT (channel_id) DO UPDATE SET spec = excluded.spec, enabled = excluded.enabled",
            (channel_id, json.dumps(spec), enabled),
        )

    async def posted(self, channel_id: int, message_id: int, posted_at: float):
        """Where it is now. 0 stands for nowhere."""
        await self.db.execute(
            "UPDATE stickies SET message_id = ?, posted_at = ?, problem = '' WHERE channel_id = ?",
            (message_id, posted_at, channel_id),
        )

    async def trouble(self, channel_id: int, problem: str):
        await self.db.execute("UPDATE stickies SET problem = ? WHERE channel_id = ?", (problem, channel_id))

    async def delete(self, channel_id: int):
        await self.db.execute("DELETE FROM stickies WHERE channel_id = ?", (channel_id,))

    async def leave(self, channel_id: int, message_id: int):
        """Note a copy that has to be deleted, before trying to."""
        await self.db.execute("INSERT OR IGNORE INTO leftovers (message_id, channel_id) VALUES (?, ?)",
                              (message_id, channel_id))

    async def gone(self, message_id: int):
        await self.db.execute("DELETE FROM leftovers WHERE message_id = ?", (message_id,))

    async def leftovers(self) -> list[tuple[int, int]]:
        return await self.db.fetchall("SELECT channel_id, message_id FROM leftovers")
