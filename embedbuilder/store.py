"""Saved messages, their earlier versions, where each was posted, and how often buttons were pressed."""

import json

SAVED = ("id", "name", "spec", "revision", "changed_at")
POST = ("id", "saved_id", "channel_id", "message_id", "webhook_id", "layout", "revision", "look", "posted_at",
        "problem")
KEEP_VERSIONS = 25

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS saved (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        spec TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 1,
        changed_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS versions (
        saved_id INTEGER NOT NULL,
        revision INTEGER NOT NULL,
        spec TEXT NOT NULL,
        saved_at INTEGER NOT NULL,
        PRIMARY KEY (saved_id, revision)
    );
    CREATE TABLE IF NOT EXISTS posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        saved_id INTEGER NOT NULL,
        channel_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL UNIQUE,
        webhook_id INTEGER NOT NULL DEFAULT 0,
        layout TEXT NOT NULL,
        revision INTEGER NOT NULL,
        look TEXT NOT NULL DEFAULT '',
        posted_at INTEGER NOT NULL,
        problem TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS posts_saved ON posts (saved_id);
    CREATE TABLE IF NOT EXISTS presses (
        saved_id INTEGER NOT NULL,
        key TEXT NOT NULL,
        times INTEGER NOT NULL,
        PRIMARY KEY (saved_id, key)
    );
    """,
)


def _saved(row: tuple) -> dict:
    saved = dict(zip(SAVED, row, strict=True))
    return {**saved, "spec": json.loads(saved["spec"])}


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

    # ---------------------------------------------------------- saved messages

    async def all(self) -> list[dict]:
        rows = await self.db.fetchall(f"SELECT {', '.join(SAVED)} FROM saved ORDER BY name COLLATE NOCASE")  # noqa: S608
        return [_saved(row) for row in rows]

    async def get(self, saved_id: int) -> dict | None:
        row = await self.db.fetchone(f"SELECT {', '.join(SAVED)} FROM saved WHERE id = ?", (saved_id,))  # noqa: S608
        return _saved(row) if row else None

    async def add(self, spec: dict, now: int) -> int:
        await self.db.execute("INSERT INTO saved (name, spec, changed_at) VALUES (?, ?, ?)",
                              (spec["name"], json.dumps(spec), now))
        # The service adds one at a time, so the newest is this one.
        (saved_id,) = await self.db.fetchone("SELECT MAX(id) FROM saved")
        await self._version(saved_id, 1, spec, now)
        return saved_id

    async def change(self, saved_id: int, revision: int, spec: dict, now: int):
        await self.db.execute("UPDATE saved SET name = ?, spec = ?, revision = ?, changed_at = ? WHERE id = ?",
                              (spec["name"], json.dumps(spec), revision, now, saved_id))
        await self._version(saved_id, revision, spec, now)

    async def _version(self, saved_id: int, revision: int, spec: dict, now: int):
        await self.db.execute("INSERT OR REPLACE INTO versions VALUES (?, ?, ?, ?)",
                              (saved_id, revision, json.dumps(spec), now))
        await self.db.execute("DELETE FROM versions WHERE saved_id = ? AND revision <= ?",
                              (saved_id, revision - KEEP_VERSIONS))

    async def delete(self, saved_id: int):
        for table in ("posts", "presses", "versions"):
            await self.db.execute(f"DELETE FROM {table} WHERE saved_id = ?", (saved_id,))  # noqa: S608
        await self.db.execute("DELETE FROM saved WHERE id = ?", (saved_id,))

    async def versions(self, saved_id: int) -> list[tuple[int, int]]:
        return await self.db.fetchall(
            "SELECT revision, saved_at FROM versions WHERE saved_id = ? ORDER BY revision DESC", (saved_id,))

    async def version(self, saved_id: int, revision: int) -> dict | None:
        row = await self.db.fetchone("SELECT spec FROM versions WHERE saved_id = ? AND revision = ?",
                                     (saved_id, revision))
        return json.loads(row[0]) if row else None

    async def specs(self) -> list[dict]:
        """Every message in every version, to find out which pictures are still needed."""
        rows = await self.db.fetchall("SELECT spec FROM versions UNION ALL SELECT spec FROM saved")
        return [json.loads(row[0]) for row in rows]

    # ------------------------------------------------------------------- posts

    async def posts(self, saved_id: int | None = None) -> list[dict]:
        where, values = ("", ()) if saved_id is None else (" WHERE saved_id = ?", (saved_id,))
        rows = await self.db.fetchall(f"SELECT {', '.join(POST)} FROM posts{where} ORDER BY id", values)  # noqa: S608
        return [dict(zip(POST, row, strict=True)) for row in rows]

    async def post(self, post_id: int) -> dict | None:
        row = await self.db.fetchone(f"SELECT {', '.join(POST)} FROM posts WHERE id = ?", (post_id,))  # noqa: S608
        return dict(zip(POST, row, strict=True)) if row else None

    async def posted(self, message_id: int) -> bool:
        return await self.db.fetchone("SELECT 1 FROM posts WHERE message_id = ?", (message_id,)) is not None

    async def add_post(self, **values):
        """Column names come from the service, never from a request."""
        await self.db.execute(
            f"INSERT INTO posts ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",  # noqa: S608
            tuple(values.values()),
        )

    async def change_post(self, post_id: int, **values):
        await self.db.execute(f"UPDATE posts SET {', '.join(f'{key} = ?' for key in values)} WHERE id = ?",  # noqa: S608
                              (*values.values(), post_id))

    async def forget_post(self, post_id: int):
        await self.db.execute("DELETE FROM posts WHERE id = ?", (post_id,))

    async def forget_messages(self, message_ids):
        await self.db.executemany("DELETE FROM posts WHERE message_id = ?", [(one,) for one in message_ids])

    async def forget_channel(self, channel_id: int):
        await self.db.execute("DELETE FROM posts WHERE channel_id = ?", (channel_id,))

    # ----------------------------------------------------------------- presses

    async def pressed(self, saved_id: int, key: str):
        await self.db.execute(
            "INSERT INTO presses VALUES (?, ?, 1) ON CONFLICT (saved_id, key) DO UPDATE SET times = times + 1",
            (saved_id, key))

    async def presses(self, saved_id: int) -> dict[str, int]:
        return dict(await self.db.fetchall("SELECT key, times FROM presses WHERE saved_id = ?", (saved_id,)))
