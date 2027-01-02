"""Reactions that have to go away again, and how many messages each rule has reacted to.

The rules themselves are in a hidden setting, where Server Backup can point
them at restored channels and roles.
"""

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS removals (
        message_id INTEGER NOT NULL,
        channel_id INTEGER NOT NULL,
        emoji TEXT NOT NULL,
        due REAL NOT NULL,
        tries INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (message_id, emoji)
    );
    CREATE INDEX IF NOT EXISTS removals_due ON removals (due);
    CREATE TABLE IF NOT EXISTS counts (
        rule_id TEXT PRIMARY KEY,
        messages INTEGER NOT NULL,
        last REAL NOT NULL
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

    async def plan_removals(self, message_id: int, channel_id: int, dues: dict[str, float]):
        await self.db.executemany(
            "INSERT OR REPLACE INTO removals (message_id, channel_id, emoji, due) VALUES (?, ?, ?, ?)",
            [(message_id, channel_id, emoji, due) for emoji, due in dues.items()],
        )

    async def due(self, now: float, limit: int) -> list[tuple[int, int, str, int]]:
        return await self.db.fetchall(
            "SELECT message_id, channel_id, emoji, tries FROM removals WHERE due <= ? ORDER BY due LIMIT ?",
            (now, limit),
        )

    async def next_due(self) -> float | None:
        return (await self.db.fetchone("SELECT MIN(due) FROM removals"))[0]

    async def removed(self, message_id: int, emoji: str):
        await self.db.execute("DELETE FROM removals WHERE message_id = ? AND emoji = ?", (message_id, emoji))

    async def forget(self, message_ids):
        """The messages are gone, and their reactions with them."""
        await self.db.executemany("DELETE FROM removals WHERE message_id = ?", [(one,) for one in message_ids])

    async def postpone(self, message_id: int, emoji: str, due: float):
        await self.db.execute("UPDATE removals SET due = ?, tries = tries + 1 WHERE message_id = ? AND emoji = ?",
                              (due, message_id, emoji))

    async def count(self, rule_ids, now: float):
        await self.db.executemany(
            "INSERT INTO counts (rule_id, messages, last) VALUES (?, 1, ?) "
            "ON CONFLICT (rule_id) DO UPDATE SET messages = messages + 1, last = excluded.last",
            [(rule_id, now) for rule_id in rule_ids],
        )

    async def counts(self) -> dict[str, tuple[int, float]]:
        rows = await self.db.fetchall("SELECT rule_id, messages, last FROM counts")
        return {rule_id: (messages, last) for rule_id, messages, last in rows}

    async def forget_rule(self, rule_id: str):
        await self.db.execute("DELETE FROM counts WHERE rule_id = ?", (rule_id,))
