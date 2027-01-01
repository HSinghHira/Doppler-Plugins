"""The backups, and which new IDs restored channels and roles got."""

import hashlib
import json
import zlib

ABOUT = ("id", "created_at", "checked_at", "kind", "name", "kept", "roles", "channels", "size")
SELECT = f"SELECT {', '.join(ABOUT)} FROM backups"  # noqa: S608
AUTO, MANUAL, BEFORE = "auto", "manual", "before"

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE backups (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at INTEGER NOT NULL,
        checked_at INTEGER NOT NULL,           -- when the server was last exactly like this
        kind TEXT NOT NULL,                    -- auto, manual, or before (a restore)
        name TEXT NOT NULL DEFAULT '',
        kept INTEGER NOT NULL DEFAULT 0,       -- whether it stays until somebody deletes it
        roles INTEGER NOT NULL,
        channels INTEGER NOT NULL,
        size INTEGER NOT NULL,
        digest TEXT NOT NULL,
        data BLOB NOT NULL                     -- compressed JSON
    );
    CREATE TABLE moved (
        old_id INTEGER PRIMARY KEY,
        new_id INTEGER NOT NULL
    );
    CREATE TABLE restores (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        backup_id INTEGER NOT NULL,
        started_at INTEGER NOT NULL,
        finished_at INTEGER,
        status TEXT NOT NULL,                  -- running, done, stopped or interrupted
        report TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE state (name TEXT PRIMARY KEY, value TEXT NOT NULL);
    """,
)


def pack(snapshot: dict) -> tuple[str, bytes]:
    """The digest, by which two backups are compared, and the compressed data."""
    # Names may hold half an emoji, which only the escaped form can carry.
    text = json.dumps(snapshot, separators=(",", ":"), sort_keys=True).encode()
    return hashlib.sha256(text).hexdigest(), zlib.compress(text)


def _about(row: tuple) -> dict:
    found = dict(zip(ABOUT, row, strict=True))
    return {**found, "kept": bool(found["kept"])}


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
                # Not executescript(), which would commit the half-finished change first.
                await self.db.execute("ROLLBACK")
                raise

    # ---------------------------------------------------------------- backups

    async def all(self) -> list[dict]:
        return [_about(row) for row in await self.db.fetchall(f"{SELECT} ORDER BY id DESC")]

    async def get(self, backup_id: int) -> dict | None:
        row = await self.db.fetchone(f"{SELECT} WHERE id = ?", (backup_id,))
        return _about(row) if row else None

    async def latest(self) -> tuple[dict, str] | None:
        """The newest backup and its digest."""
        row = await self.db.fetchone("SELECT id, digest FROM backups ORDER BY id DESC LIMIT 1")
        return (await self.get(row[0]), row[1]) if row else None

    async def data(self, backup_id: int) -> dict:
        (blob,) = await self.db.fetchone("SELECT data FROM backups WHERE id = ?", (backup_id,))
        return json.loads(zlib.decompress(blob))

    async def add(self, now: int, kind: str, name: str, snapshot: dict, digest: str, blob: bytes) -> int:
        return await self.db.execute(
            "INSERT INTO backups (created_at, checked_at, kind, name, kept, roles, channels, size, digest, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now, now, kind, name, int(kind == MANUAL), len(snapshot["roles"]), len(snapshot["channels"]), len(blob),
             digest, blob))

    async def checked(self, backup_id: int, now: int):
        await self.db.execute("UPDATE backups SET checked_at = ? WHERE id = ?", (now, backup_id))

    async def change(self, backup_id: int, name: str, kept: bool):
        await self.db.execute("UPDATE backups SET name = ?, kept = ? WHERE id = ?", (name, int(kept), backup_id))

    async def delete(self, backup_id: int):
        await self.db.execute("DELETE FROM backups WHERE id = ?", (backup_id,))

    async def prune(self, keep: int, spare: int = 0):
        await self.db.execute(
            "DELETE FROM backups WHERE NOT kept AND id != ? AND id NOT IN "
            "(SELECT id FROM backups WHERE NOT kept ORDER BY id DESC LIMIT ?)", (spare, keep))

    async def count_kept(self) -> int:
        return (await self.db.fetchone("SELECT COUNT(*) FROM backups WHERE kept"))[0]

    # ---------------------------------------------------------------- new IDs

    async def moved(self) -> dict[int, int]:
        return dict(await self.db.fetchall("SELECT old_id, new_id FROM moved"))

    async def move(self, old_id: int, now_id: int, new_id: int):
        """`old_id` from a backup was last `now_id`, and is `new_id` from now on."""
        numbers = {"old": int(old_id), "now": int(now_id), "new": int(new_id)}
        await self.db.execute("UPDATE moved SET new_id = ? WHERE new_id = ?", (numbers["new"], numbers["now"]))
        await self.db.executemany("INSERT OR REPLACE INTO moved (old_id, new_id) VALUES (?, ?)",
                                  [(one, numbers["new"]) for one in {numbers["old"], numbers["now"]}])

    # --------------------------------------------------------------- restores

    async def begin(self, backup_id: int, now: int) -> int:
        await self.db.execute("DELETE FROM restores WHERE id NOT IN (SELECT id FROM restores ORDER BY id DESC LIMIT 9)")
        return await self.db.execute(
            "INSERT INTO restores (backup_id, started_at, status) VALUES (?, ?, 'running')", (backup_id, now))

    async def finish(self, restore_id: int, now: int, status: str, report: dict):
        await self.db.execute("UPDATE restores SET finished_at = ?, status = ?, report = ? WHERE id = ?",
                              (now, status, json.dumps(report), restore_id))

    async def tidy(self):
        """A restore that was running when the bot stopped."""
        await self.db.execute(
            "UPDATE restores SET status = 'interrupted', finished_at = started_at WHERE status = 'running'")

    async def last_restore(self) -> dict | None:
        row = await self.db.fetchone(
            "SELECT backup_id, started_at, finished_at, status, report FROM restores ORDER BY id DESC LIMIT 1")
        if row is None:
            return None
        return {"backup_id": row[0], "started_at": row[1], "finished_at": row[2], "status": row[3],
                "report": json.loads(row[4])}

    # ------------------------------------------------------------------ state

    async def read(self, name: str, default: str = "") -> str:
        row = await self.db.fetchone("SELECT value FROM state WHERE name = ?", (name,))
        return row[0] if row else default

    async def write(self, name: str, value: str):
        await self.db.execute("INSERT OR REPLACE INTO state (name, value) VALUES (?, ?)", (name, value))
