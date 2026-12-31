"""Tables and queries. Challenge answers are never written here."""

import json
import time

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS members (
        user_id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        status TEXT NOT NULL
            CHECK (status IN ('waiting', 'held', 'verified', 'rejected', 'expired', 'left')),
        reasons TEXT NOT NULL DEFAULT '',
        attempts INTEGER NOT NULL DEFAULT 0,
        joined_at INTEGER NOT NULL,
        changed_at INTEGER NOT NULL,
        review_channel_id INTEGER,
        review_message_id INTEGER
    );
    CREATE INDEX IF NOT EXISTS members_status ON members (status, changed_at);
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        kind TEXT NOT NULL,
        actor_id INTEGER,
        actor_name TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        at INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS events_user ON events (user_id, id);
    CREATE INDEX IF NOT EXISTS events_kind ON events (kind, at);
    CREATE TABLE IF NOT EXISTS panel (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        installed_at INTEGER NOT NULL,
        draft TEXT,
        published TEXT,
        channel_id INTEGER,
        message_id INTEGER
    );
    INSERT OR IGNORE INTO panel (id, installed_at) VALUES (1, CAST(strftime('%s', 'now') AS INTEGER));
    """,
    # What one-click setup changed. "before" and "after" are View Channel:
    # 1 allowed, 0 denied, empty for no rule. For a created role, "before" is
    # the role that was chosen until then.
    """
    CREATE TABLE IF NOT EXISTS setup_changes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL CHECK (kind IN ('role', 'channel', 'base', 'overwrite')),
        target_id INTEGER NOT NULL,
        channel_id INTEGER,
        before INTEGER,
        after INTEGER,
        at INTEGER NOT NULL
    );
    """,
)

_COLUMNS = (
    "user_id", "name", "status", "reasons", "attempts", "joined_at", "changed_at", "review_channel_id",
    "review_message_id",
)
_SELECT = f"SELECT {', '.join(_COLUMNS)} FROM members"  # noqa: S608 - fixed column names

STATUSES = ("waiting", "held", "verified", "rejected", "expired", "left")


def now() -> int:
    return int(time.time())


def _record(row: tuple | None) -> dict | None:
    if row is None:
        return None
    record = dict(zip(_COLUMNS, row, strict=True))
    record["reasons"] = record["reasons"].split(",") if record["reasons"] else []
    return record


class VerifierStore:
    def __init__(self, db):
        self.db = db

    async def migrate(self):
        (version,) = await self.db.fetchone("PRAGMA user_version")
        if version > len(MIGRATIONS):
            raise RuntimeError("The verifier database was written by a newer version of this plugin.")
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            try:
                await self.db.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
            except Exception:
                # Not executescript(), which would commit the half-finished upgrade first.
                await self.db.execute("ROLLBACK")
                raise

    # --------------------------------------------------------------- members

    async def get(self, user_id: int) -> dict | None:
        return _record(await self.db.fetchone(f"{_SELECT} WHERE user_id = ?", (user_id,)))

    async def by_review(self, message_id: int) -> dict | None:
        return _record(await self.db.fetchone(f"{_SELECT} WHERE review_message_id = ?", (message_id,)))

    async def start(self, user_id: int, name: str, joined_at: int, reasons: list[str]):
        """A fresh record, replacing whatever an earlier stay left behind."""
        await self.db.execute(
            "INSERT OR REPLACE INTO members (user_id, name, status, reasons, joined_at, changed_at) "
            "VALUES (?, ?, 'waiting', ?, ?, ?)",
            (user_id, name, ",".join(reasons), joined_at, now()),
        )

    async def set_status(self, user_id: int, status: str, reasons: list[str] | None = None):
        await self.db.execute(
            "UPDATE members SET status = ?, reasons = COALESCE(?, reasons), changed_at = ? WHERE user_id = ?",
            (status, None if reasons is None else ",".join(reasons), now(), user_id),
        )

    async def set_attempts(self, user_id: int, attempts: int):
        await self.db.execute("UPDATE members SET attempts = ? WHERE user_id = ?", (attempts, user_id))

    async def set_review(self, user_id: int, channel_id: int | None, message_id: int | None):
        await self.db.execute(
            "UPDATE members SET review_channel_id = ?, review_message_id = ? WHERE user_id = ?",
            (channel_id, message_id, user_id),
        )

    async def mark_rush(self, user_ids: list[int]):
        """Also mark those who joined just before the rush was noticed."""
        await self.db.executemany(
            "UPDATE members SET reasons = TRIM(reasons || ',rush', ',') "
            "WHERE user_id = ? AND status = 'waiting' AND ',' || reasons || ',' NOT LIKE '%,rush,%'",
            [(user_id,) for user_id in user_ids],
        )

    async def all(self) -> dict[int, dict]:
        records = [_record(row) for row in await self.db.fetchall(_SELECT)]
        return {record["user_id"]: record for record in records}

    async def overdue(self, joined_after: int, joined_before: int) -> list[dict]:
        rows = await self.db.fetchall(
            f"{_SELECT} WHERE status = 'waiting' AND joined_at >= ? AND joined_at <= ? ORDER BY joined_at",
            (joined_after, joined_before),
        )
        return [_record(row) for row in rows]

    async def counts(self, since: int) -> dict:
        waiting, held = await self.db.fetchone(
            "SELECT COALESCE(SUM(status = 'waiting'), 0), COALESCE(SUM(status = 'held'), 0) FROM members"
        )
        verified, removed = await self.db.fetchone(
            "SELECT COALESCE(SUM(kind = 'verified'), 0), COALESCE(SUM(kind IN ('rejected', 'expired')), 0) "
            "FROM events WHERE kind IN ('verified', 'rejected', 'expired') AND at >= ?", (since,)
        )
        return {"waiting": waiting, "held": held, "verified_this_week": verified, "removed_this_week": removed}

    async def search(self, status: str, text: str, limit: int, offset: int) -> tuple[list[dict], int]:
        where, params = ["1"], []
        if status != "all":
            where.append("status = ?")
            params.append(status)
        if text:
            escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append("(name LIKE ? ESCAPE '\\' OR CAST(user_id AS TEXT) = ?)")
            params += [f"%{escaped}%", text]
        # Only fixed text is joined here; every value is a parameter.
        condition = " AND ".join(where)
        (total,) = await self.db.fetchone(
            f"SELECT COUNT(*) FROM members WHERE {condition}", params  # noqa: S608
        )
        rows = await self.db.fetchall(
            f"{_SELECT} WHERE {condition} ORDER BY changed_at DESC, user_id DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        )
        return [_record(row) for row in rows], total

    # ---------------------------------------------------------------- events

    async def add_event(self, user_id: int, kind: str, actor_id: int | None, actor_name: str, detail: str = ""):
        await self.db.execute(
            "INSERT INTO events (user_id, kind, actor_id, actor_name, detail, at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, kind, actor_id, actor_name, detail, now()),
        )

    async def events(self, user_id: int) -> list[dict]:
        """The newest 50, oldest first. Somebody can join and leave without end."""
        rows = await self.db.fetchall(
            "SELECT kind, actor_id, actor_name, detail, at FROM events WHERE user_id = ? ORDER BY id DESC LIMIT 50",
            (user_id,),
        )
        names = ("kind", "actor_id", "actor_name", "detail", "at")
        return [dict(zip(names, row, strict=True)) for row in reversed(rows)]

    # ----------------------------------------------------------------- panel

    async def installed_at(self) -> int:
        return (await self.db.fetchone("SELECT installed_at FROM panel WHERE id = 1"))[0]

    async def panel(self) -> dict:
        draft, published, channel_id, message_id = await self.db.fetchone(
            "SELECT draft, published, channel_id, message_id FROM panel WHERE id = 1"
        )
        return {
            "draft": json.loads(draft) if draft else None,
            "published": json.loads(published) if published else None,
            "channel_id": channel_id,
            "message_id": message_id,
        }

    async def save_draft(self, panel: dict):
        await self.db.execute("UPDATE panel SET draft = ? WHERE id = 1", (json.dumps(panel),))

    async def save_published(self, panel: dict, channel_id: int, message_id: int):
        await self.db.execute(
            "UPDATE panel SET published = ?, channel_id = ?, message_id = ? WHERE id = 1",
            (json.dumps(panel), channel_id, message_id),
        )

    async def clear_published(self):
        await self.db.execute(
            "UPDATE panel SET published = NULL, channel_id = NULL, message_id = NULL WHERE id = 1"
        )

    # ----------------------------------------------------------------- setup

    async def add_change(self, kind: str, target_id: int, channel_id: int | None, before, after):
        await self.db.execute(
            "INSERT INTO setup_changes (kind, target_id, channel_id, before, after, at) VALUES (?, ?, ?, ?, ?, ?)",
            (kind, target_id, channel_id, before, after, now()),
        )

    async def changes(self) -> list[dict]:
        names = ("id", "kind", "target_id", "channel_id", "before", "after", "at")
        rows = await self.db.fetchall(f"SELECT {', '.join(names)} FROM setup_changes ORDER BY id")  # noqa: S608
        return [dict(zip(names, row, strict=True)) for row in rows]

    async def drop_change(self, change_id: int):
        await self.db.execute("DELETE FROM setup_changes WHERE id = ?", (change_id,))
