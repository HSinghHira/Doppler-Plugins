"""The alerts, and which posts each of them has dealt with."""

import time

COLUMNS = (
    "id", "platform", "target", "name", "url", "image", "channel_id", "mention", "style", "text", "extras",
    "enabled", "since", "ready", "floor", "last_live",
)
EDITABLE = ("channel_id", "mention", "style", "text", "extras", "enabled")
KEEP_SEEN = 30 * 86400

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        platform TEXT NOT NULL,
        target TEXT NOT NULL,
        name TEXT NOT NULL,
        url TEXT NOT NULL,
        image TEXT NOT NULL,
        channel_id INTEGER NOT NULL,
        mention TEXT NOT NULL,
        style TEXT NOT NULL,
        text TEXT NOT NULL,
        extras INTEGER NOT NULL,
        enabled INTEGER NOT NULL,
        since INTEGER NOT NULL,
        ready INTEGER NOT NULL DEFAULT 0,
        floor INTEGER NOT NULL DEFAULT 0,
        last_live INTEGER NOT NULL DEFAULT 0,
        UNIQUE (platform, target, channel_id)
    );
    CREATE TABLE IF NOT EXISTS seen (
        alert_id INTEGER NOT NULL,
        item_id TEXT NOT NULL,
        seen_at INTEGER NOT NULL,
        PRIMARY KEY (alert_id, item_id)
    ) WITHOUT ROWID;
    """,
)


def _alert(row: tuple) -> dict:
    alert = dict(zip(COLUMNS, row, strict=True))
    return {**alert, **{key: bool(alert[key]) for key in ("extras", "enabled", "ready")}}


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

    async def all(self) -> list[dict]:
        rows = await self.db.fetchall(f"SELECT {', '.join(COLUMNS)} FROM alerts ORDER BY id")  # noqa: S608
        return [_alert(row) for row in rows]

    async def get(self, alert_id: int) -> dict | None:
        row = await self.db.fetchone(f"SELECT {', '.join(COLUMNS)} FROM alerts WHERE id = ?", (alert_id,))  # noqa: S608
        return _alert(row) if row else None

    async def add(self, alert: dict):
        columns = ("platform", "target", "name", "url", "image", *EDITABLE, "since")
        marks = ", ".join("?" * len(columns))
        await self.db.execute(
            f"INSERT INTO alerts ({', '.join(columns)}) VALUES ({marks})",  # noqa: S608
            tuple(alert[column] for column in columns),
        )

    async def update(self, alert_id: int, values: dict):
        await self.db.execute(
            f"UPDATE alerts SET {', '.join(f'{key} = ?' for key in EDITABLE)} WHERE id = ?",  # noqa: S608
            (*(values[key] for key in EDITABLE), alert_id),
        )

    async def restart(self, alert_id: int, now: int):
        """Announce only what appears from now on."""
        await self.db.execute("UPDATE alerts SET since = ?, ready = 0 WHERE id = ?", (now, alert_id))

    async def begun(self, alert: dict, floor: int):
        # `since` changes when somebody pauses and resumes meanwhile, which starts over.
        await self.db.execute(
            "UPDATE alerts SET ready = 1, floor = ? WHERE id = ? AND since = ?", (floor, alert["id"], alert["since"])
        )

    async def live(self, alert_id: int, now: int):
        await self.db.execute("UPDATE alerts SET last_live = ? WHERE id = ?", (now, alert_id))

    async def delete(self, alert_id: int):
        await self.db.execute("DELETE FROM alerts WHERE id = ?", (alert_id,))
        await self.db.execute("DELETE FROM seen WHERE alert_id = ?", (alert_id,))

    async def seen(self, alert_id: int) -> dict[str, int]:
        return dict(await self.db.fetchall("SELECT item_id, seen_at FROM seen WHERE alert_id = ?", (alert_id,)))

    async def mark(self, alert_id: int, item_ids: list[str], now: int | None = None):
        """Note posts as dealt with, unless the alert was deleted meanwhile."""
        now = int(time.time()) if now is None else now
        await self.db.executemany(
            "INSERT OR REPLACE INTO seen (alert_id, item_id, seen_at) "
            "SELECT id, ?, ? FROM alerts WHERE id = ?",
            [(item_id, now, alert_id) for item_id in item_ids],
        )

    async def prune(self, alert_id: int, now: int):
        """Forget posts that their platform has not listed for a month."""
        await self.db.execute("DELETE FROM seen WHERE alert_id = ? AND seen_at < ?", (alert_id, now - KEEP_SEEN))
