"""The sets of rules, where they are posted, and their uploaded pictures. Nothing about members is kept."""

import json
import time
from dataclasses import asdict, replace

from .rules import Rule, RuleSet

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE rule_sets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content TEXT NOT NULL,
        channel_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    );
    CREATE TABLE pictures (
        name TEXT PRIMARY KEY,
        data BLOB NOT NULL,
        uploaded_at INTEGER NOT NULL
    );
    """,
)
KEEP_UNUSED_SECONDS = 24 * 3600
OWN_COLUMNS = ("id", "channel_id", "message_id", "updated_at")


def _rule_set(row: tuple) -> RuleSet:
    content = json.loads(row[0])
    content["rules"] = tuple(Rule(**rule) for rule in content["rules"])
    return RuleSet(**content, **dict(zip(OWN_COLUMNS, row[1:], strict=True)))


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

    async def all(self) -> list[RuleSet]:
        rows = await self.db.fetchall(
            "SELECT content, id, channel_id, message_id, updated_at FROM rule_sets ORDER BY id"
        )
        return [_rule_set(row) for row in rows]

    async def save(self, rules: RuleSet) -> RuleSet:
        """Add the set when its ID is 0, or replace the stored one. Returns it with its ID."""
        content = {key: value for key, value in asdict(rules).items() if key not in OWN_COLUMNS}
        values = (json.dumps(content, ensure_ascii=False), rules.channel_id, rules.message_id, rules.updated_at)
        if rules.id:
            await self.db.execute(
                "UPDATE rule_sets SET content = ?, channel_id = ?, message_id = ?, updated_at = ? WHERE id = ?",
                (*values, rules.id),
            )
            return rules
        set_id = await self.db.execute(
            "INSERT INTO rule_sets (content, channel_id, message_id, updated_at) VALUES (?, ?, ?, ?)", values
        )
        return replace(rules, id=set_id)

    async def delete(self, set_id: int):
        await self.db.execute("DELETE FROM rule_sets WHERE id = ?", (set_id,))

    async def forget_messages(self, message_ids):
        """These messages no longer exist, so the sets are not posted any more."""
        await self.db.executemany(
            "UPDATE rule_sets SET channel_id = 0, message_id = 0 WHERE message_id = ?",
            [(message_id,) for message_id in message_ids if message_id],
        )

    async def add_picture(self, name: str, data: bytes):
        await self.db.execute(
            "INSERT OR REPLACE INTO pictures (name, data, uploaded_at) VALUES (?, ?, ?)", (name, data, int(time.time()))
        )

    async def picture(self, name: str) -> bytes | None:
        row = await self.db.fetchone("SELECT data FROM pictures WHERE name = ?", (name,))
        return row[0] if row else None

    async def forget_unused_pictures(self):
        """Not at once, because somebody may still be editing the rules that a new one is for."""
        used = {name for rules in await self.all() for name in rules.uploads.values()}
        old = int(time.time()) - KEEP_UNUSED_SECONDS
        for (name,) in await self.db.fetchall("SELECT name FROM pictures WHERE uploaded_at < ?", (old,)):
            if name not in used:
                await self.db.execute("DELETE FROM pictures WHERE name = ?", (name,))

    async def count_pictures(self) -> int:
        return (await self.db.fetchone("SELECT COUNT(*) FROM pictures"))[0]
