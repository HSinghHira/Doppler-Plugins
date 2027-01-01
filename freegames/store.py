"""When the next message is due, and which games were posted before."""

KEEP_POSTED = 30 * 86400

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    ) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS posted (
        game_id TEXT PRIMARY KEY,
        listed_at INTEGER NOT NULL
    ) WITHOUT ROWID;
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

    async def state(self) -> dict[str, str]:
        return dict(await self.db.fetchall("SELECT key, value FROM state"))

    async def remember(self, **values):
        await self.db.executemany(
            "INSERT OR REPLACE INTO state (key, value) VALUES (?, ?)",
            [(key, str(value)) for key, value in values.items()],
        )

    async def posted(self) -> set[str]:
        return {game_id for (game_id,) in await self.db.fetchall("SELECT game_id FROM posted")}

    async def mark(self, game_ids: list[str], now: int):
        """Note games as posted. One that nobody lists for a month counts as new when it returns."""
        await self.db.executemany(
            "INSERT OR REPLACE INTO posted (game_id, listed_at) VALUES (?, ?)", [(game, now) for game in game_ids]
        )
        await self.db.execute("DELETE FROM posted WHERE listed_at < ?", (now - KEEP_POSTED,))
