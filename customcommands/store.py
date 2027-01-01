"""The server's own commands, and what locked channels were like before."""

import json

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE commands (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        spec TEXT NOT NULL,
        uses INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE locks (
        channel_id INTEGER PRIMARY KEY,
        rules TEXT NOT NULL
    );
    """,
)


def _command(row) -> dict:
    return {"id": row[0], "spec": json.loads(row[1]), "uses": row[2]}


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

    # --------------------------------------------------------------- commands

    async def commands(self) -> list[dict]:
        return [_command(row) for row in await self.db.fetchall("SELECT id, spec, uses FROM commands ORDER BY name")]

    async def add(self, spec: dict) -> int:
        await self.db.execute("INSERT INTO commands (name, spec) VALUES (?, ?)", (spec["name"], json.dumps(spec)))
        return (await self.db.fetchone("SELECT id FROM commands WHERE name = ?", (spec["name"],)))[0]

    async def change(self, command_id: int, spec: dict):
        await self.db.execute(
            "UPDATE commands SET name = ?, spec = ? WHERE id = ?", (spec["name"], json.dumps(spec), command_id)
        )

    async def used(self, command_id: int):
        await self.db.execute("UPDATE commands SET uses = uses + 1 WHERE id = ?", (command_id,))

    async def delete(self, command_id: int):
        await self.db.execute("DELETE FROM commands WHERE id = ?", (command_id,))

    # ------------------------------------------------------------------ locks

    async def lock(self, channel_id: int) -> list[dict] | None:
        row = await self.db.fetchone("SELECT rules FROM locks WHERE channel_id = ?", (channel_id,))
        return json.loads(row[0]) if row else None

    async def save_lock(self, channel_id: int, rules: list[dict]):
        await self.db.execute(
            "INSERT OR REPLACE INTO locks (channel_id, rules) VALUES (?, ?)", (channel_id, json.dumps(rules))
        )

    async def forget_lock(self, channel_id: int):
        await self.db.execute("DELETE FROM locks WHERE channel_id = ?", (channel_id,))
