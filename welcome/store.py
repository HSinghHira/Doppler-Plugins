"""Who was welcomed, and the card designs. Of members, only IDs and times are kept, and only while they stay."""

import json
import time

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS newcomers (
        user_id INTEGER PRIMARY KEY,
        joined_at INTEGER NOT NULL,
        ready_at INTEGER,
        done INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS plugin (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        installed_at INTEGER NOT NULL,
        last_seen INTEGER NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS designs (
        kind TEXT PRIMARY KEY,
        design TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS backgrounds (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        added_at INTEGER NOT NULL
    );
    """,
)


def _newcomer(row: tuple) -> dict:
    user_id, joined_at, ready_at, done = row
    return {"user_id": user_id, "joined_at": joined_at, "ready_at": ready_at, "done": bool(done)}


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
        now = int(time.time())
        await self.db.execute(
            "INSERT OR IGNORE INTO plugin (id, installed_at, last_seen) VALUES (1, ?, ?)", (now, now)
        )

    async def times(self) -> tuple[int, int]:
        """When the plugin was installed, and when it last looked at the member list."""
        return await self.db.fetchone("SELECT installed_at, last_seen FROM plugin WHERE id = 1")

    async def seen(self, now: int):
        await self.db.execute("UPDATE plugin SET last_seen = ? WHERE id = 1", (now,))

    async def start(self, user_id: int, joined_at: int):
        """Begin anew, whatever an earlier stay looked like."""
        await self.db.execute(
            "INSERT OR REPLACE INTO newcomers (user_id, joined_at) VALUES (?, ?)", (user_id, joined_at)
        )

    async def get(self, user_id: int) -> dict | None:
        row = await self.db.fetchone(
            "SELECT user_id, joined_at, ready_at, done FROM newcomers WHERE user_id = ?", (user_id,)
        )
        return _newcomer(row) if row else None

    async def all(self) -> dict[int, dict]:
        rows = await self.db.fetchall("SELECT user_id, joined_at, ready_at, done FROM newcomers")
        return {row[0]: _newcomer(row) for row in rows}

    async def ready(self, user_id: int, ready_at: int):
        await self.db.execute("UPDATE newcomers SET ready_at = ? WHERE user_id = ?", (ready_at, user_id))

    async def finish(self, user_id: int):
        await self.db.execute("UPDATE newcomers SET done = 1 WHERE user_id = ?", (user_id,))

    async def forget(self, user_id: int):
        await self.db.execute("DELETE FROM newcomers WHERE user_id = ?", (user_id,))

    async def waiting(self) -> int:
        return (await self.db.fetchone("SELECT COUNT(*) FROM newcomers WHERE done = 0"))[0]

    async def designs(self) -> dict[str, dict]:
        return {kind: json.loads(text) for kind, text in await self.db.fetchall("SELECT kind, design FROM designs")}

    async def save_design(self, kind: str, design: dict):
        await self.db.execute(
            "INSERT OR REPLACE INTO designs (kind, design) VALUES (?, ?)", (kind, json.dumps(design))
        )

    async def backgrounds(self) -> list[dict]:
        rows = await self.db.fetchall("SELECT id, name FROM backgrounds ORDER BY added_at, id")
        return [{"id": row[0], "name": row[1]} for row in rows]

    async def add_background(self, background_id: str, name: str):
        await self.db.execute(
            "INSERT INTO backgrounds (id, name, added_at) VALUES (?, ?, ?)", (background_id, name, int(time.time()))
        )

    async def remove_background(self, background_id: str):
        await self.db.execute("DELETE FROM backgrounds WHERE id = ?", (background_id,))
