"""The counters: which channel shows what."""

COLUMNS = ("id", "channel_id", "kind", "role_id", "template", "name")

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS counters (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id INTEGER NOT NULL UNIQUE,
        kind TEXT NOT NULL,
        role_id INTEGER NOT NULL,
        template TEXT NOT NULL,
        name TEXT NOT NULL,
        UNIQUE (kind, role_id)
    );
    """,
)


class Store:
    """`name` is the channel's name as this plugin last left it, to notice when somebody renames the channel."""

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
        rows = await self.db.fetchall(f"SELECT {', '.join(COLUMNS)} FROM counters ORDER BY id")  # noqa: S608
        return [dict(zip(COLUMNS, row, strict=True)) for row in rows]

    async def get(self, counter_id: int) -> dict | None:
        return next((counter for counter in await self.all() if counter["id"] == counter_id), None)

    async def by_channel(self, channel_id: int) -> dict | None:
        return next((counter for counter in await self.all() if counter["channel_id"] == channel_id), None)

    async def add(self, channel_id: int, kind: str, role_id: int, template: str, name: str) -> int:
        return await self.db.execute(
            "INSERT INTO counters (channel_id, kind, role_id, template, name) VALUES (?, ?, ?, ?, ?)",
            (channel_id, kind, role_id, template, name),
        )

    async def save(self, counter: dict):
        await self.db.execute(
            "UPDATE counters SET channel_id = ?, template = ?, name = ? WHERE id = ?",
            (counter["channel_id"], counter["template"], counter["name"], counter["id"]),
        )

    async def delete(self, counter_id: int):
        await self.db.execute("DELETE FROM counters WHERE id = ?", (counter_id,))
