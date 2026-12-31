"""Which newcomers still have to get roles. Only IDs and join times are kept, and only while they stay."""

import json
import time

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS newcomers (
        user_id INTEGER PRIMARY KEY,
        joined_at INTEGER NOT NULL,
        given TEXT NOT NULL DEFAULT '[]',
        done INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS plugin (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        installed_at INTEGER NOT NULL
    );
    """,
)


def _newcomer(row: tuple) -> dict:
    user_id, joined_at, given, done = row
    return {"user_id": user_id, "joined_at": joined_at, "given": json.loads(given), "done": bool(done)}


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
        await self.db.execute("INSERT OR IGNORE INTO plugin (id, installed_at) VALUES (1, ?)", (int(time.time()),))

    async def installed_at(self) -> int:
        return (await self.db.fetchone("SELECT installed_at FROM plugin WHERE id = 1"))[0]

    async def start(self, user_id: int, joined_at: int):
        """Begin anew, whatever an earlier stay looked like."""
        await self.db.execute(
            "INSERT OR REPLACE INTO newcomers (user_id, joined_at) VALUES (?, ?)", (user_id, joined_at)
        )

    async def get(self, user_id: int) -> dict | None:
        row = await self.db.fetchone(
            "SELECT user_id, joined_at, given, done FROM newcomers WHERE user_id = ?", (user_id,)
        )
        return _newcomer(row) if row else None

    async def all(self) -> dict[int, dict]:
        rows = await self.db.fetchall("SELECT user_id, joined_at, given, done FROM newcomers")
        return {row[0]: _newcomer(row) for row in rows}

    async def update(self, user_id: int, given: list[int], done: bool):
        await self.db.execute(
            "UPDATE newcomers SET given = ?, done = ? WHERE user_id = ?", (json.dumps(given), int(done), user_id)
        )

    async def forget(self, user_id: int):
        await self.db.execute("DELETE FROM newcomers WHERE user_id = ?", (user_id,))

    async def waiting(self) -> int:
        return (await self.db.fetchone("SELECT COUNT(*) FROM newcomers WHERE done = 0"))[0]
