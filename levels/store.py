"""XP, rewards, excluded places and card designs. Of members, only IDs, numbers and times are kept."""

import json
import time

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE members (
        user_id INTEGER PRIMARY KEY,
        xp INTEGER NOT NULL DEFAULT 0,
        messages INTEGER NOT NULL DEFAULT 0,
        earned_at INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE rewards (
        role_id INTEGER PRIMARY KEY,
        level INTEGER NOT NULL
    );
    CREATE TABLE given (
        user_id INTEGER NOT NULL,
        role_id INTEGER NOT NULL,
        PRIMARY KEY (user_id, role_id)
    );
    CREATE TABLE excluded (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL
    );
    CREATE TABLE designs (
        kind TEXT PRIMARY KEY,
        design TEXT NOT NULL
    );
    CREATE TABLE backgrounds (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        added_at INTEGER NOT NULL
    );
    """,
    # How wide the card was that a design was made for. Until 1.0.0, all were 1000 by 300 pixels.
    "ALTER TABLE designs ADD COLUMN width INTEGER NOT NULL DEFAULT 1000;",
)


def _member(row: tuple) -> dict:
    return dict(zip(("user_id", "xp", "messages", "earned_at"), row, strict=True))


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

    # ---------------------------------------------------------------- members

    async def get(self, user_id: int) -> dict:
        row = await self.db.fetchone(
            "SELECT user_id, xp, messages, earned_at FROM members WHERE user_id = ?", (user_id,)
        )
        return _member(row or (user_id, 0, 0, 0))

    async def all(self) -> list[dict]:
        """Everybody, most XP first."""
        rows = await self.db.fetchall(
            "SELECT user_id, xp, messages, earned_at FROM members ORDER BY xp DESC, messages DESC, user_id"
        )
        return [_member(row) for row in rows]

    async def count_message(self, user_id: int, xp: int, earned_at: int):
        await self.db.execute(
            "INSERT INTO members (user_id, xp, messages, earned_at) VALUES (?, ?, 1, ?) ON CONFLICT (user_id) "
            "DO UPDATE SET xp = excluded.xp, messages = messages + 1, earned_at = excluded.earned_at",
            (user_id, xp, earned_at),
        )

    async def set_xp(self, user_id: int, xp: int):
        await self.db.execute(
            "INSERT INTO members (user_id, xp) VALUES (?, ?) ON CONFLICT (user_id) DO UPDATE SET xp = excluded.xp",
            (user_id, xp),
        )

    async def reset_all(self):
        await self.db.execute("UPDATE members SET xp = 0, messages = 0, earned_at = 0")

    async def forget(self, user_ids: list[int]):
        for table in ("members", "given"):
            await self.db.executemany(
                f"DELETE FROM {table} WHERE user_id = ?", [(user_id,) for user_id in user_ids]  # noqa: S608
            )

    # ---------------------------------------------------------------- rewards

    async def rewards(self) -> dict[int, int]:
        """Role ID and the level it is given at, lowest level first."""
        return dict(await self.db.fetchall("SELECT role_id, level FROM rewards ORDER BY level, role_id"))

    async def set_reward(self, role_id: int, level: int):
        await self.db.execute("INSERT OR REPLACE INTO rewards (role_id, level) VALUES (?, ?)", (role_id, level))

    async def remove_reward(self, role_id: int):
        await self.db.execute("DELETE FROM rewards WHERE role_id = ?", (role_id,))
        await self.db.execute("DELETE FROM given WHERE role_id = ?", (role_id,))

    async def given(self, user_id: int) -> set[int]:
        rows = await self.db.fetchall("SELECT role_id FROM given WHERE user_id = ?", (user_id,))
        return {row[0] for row in rows}

    async def note_given(self, user_id: int, role_id: int):
        await self.db.execute("INSERT OR IGNORE INTO given (user_id, role_id) VALUES (?, ?)", (user_id, role_id))

    async def note_taken(self, user_id: int, role_id: int):
        await self.db.execute("DELETE FROM given WHERE user_id = ? AND role_id = ?", (user_id, role_id))

    async def forget_given(self, user_id: int):
        await self.db.execute("DELETE FROM given WHERE user_id = ?", (user_id,))

    # --------------------------------------------------------------- excluded

    async def excluded(self) -> dict[int, str]:
        return dict(await self.db.fetchall("SELECT id, kind FROM excluded ORDER BY kind, id"))

    async def exclude(self, item_id: int, kind: str):
        await self.db.execute("INSERT OR REPLACE INTO excluded (id, kind) VALUES (?, ?)", (item_id, kind))

    async def include(self, item_id: int):
        await self.db.execute("DELETE FROM excluded WHERE id = ?", (item_id,))

    # ------------------------------------------------------------------ cards

    async def designs(self) -> dict[str, tuple[int, dict]]:
        """The width of the card each design was made for, and the design."""
        rows = await self.db.fetchall("SELECT kind, width, design FROM designs")
        return {kind: (width, json.loads(text)) for kind, width, text in rows}

    async def save_design(self, kind: str, design: dict, width: int):
        await self.db.execute(
            "INSERT OR REPLACE INTO designs (kind, design, width) VALUES (?, ?, ?)", (kind, json.dumps(design), width)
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
