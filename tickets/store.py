"""Tables and queries. Message contents are never written here."""

import json
import time

from .panel import complete

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS tickets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        status TEXT NOT NULL CHECK (status IN ('opening', 'open', 'closed')),
        opener_id INTEGER NOT NULL,
        opener_name TEXT NOT NULL,
        category_key TEXT NOT NULL,
        category_label TEXT NOT NULL,
        subject TEXT NOT NULL,
        thread_id INTEGER UNIQUE,
        thread_deleted INTEGER NOT NULL DEFAULT 0,
        claimed_by INTEGER,
        claimed_by_name TEXT,
        created_at INTEGER NOT NULL,
        last_activity_at INTEGER NOT NULL,
        closed_at INTEGER,
        closed_by_name TEXT,
        close_reason TEXT
    );
    CREATE INDEX IF NOT EXISTS tickets_status ON tickets (status, id);
    CREATE INDEX IF NOT EXISTS tickets_opener ON tickets (opener_id, status);
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticket_id INTEGER NOT NULL REFERENCES tickets (id),
        kind TEXT NOT NULL,
        actor_id INTEGER,
        actor_name TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        at INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS events_ticket ON events (ticket_id, id);
    CREATE TABLE IF NOT EXISTS panel (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        draft TEXT,
        published TEXT,
        channel_id INTEGER,
        message_id INTEGER
    );
    INSERT OR IGNORE INTO panel (id) VALUES (1);
    """,
    # 1.2.0: several panels, tickets in channels, staff roles per type.
    """
    CREATE TABLE panels (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        draft TEXT NOT NULL,
        published TEXT,
        channel_id INTEGER,
        message_id INTEGER
    );
    INSERT INTO panels (id, draft, published, channel_id, message_id)
        SELECT 1, COALESCE(draft, published), published, channel_id, message_id FROM panel
        WHERE COALESCE(draft, published) IS NOT NULL;
    DROP TABLE panel;
    ALTER TABLE tickets ADD COLUMN panel_id INTEGER;
    ALTER TABLE tickets ADD COLUMN kind TEXT NOT NULL DEFAULT 'thread';
    ALTER TABLE tickets ADD COLUMN message_id INTEGER;
    ALTER TABLE tickets ADD COLUMN roles TEXT NOT NULL DEFAULT '[]';
    UPDATE tickets SET panel_id = 1;
    """,
)

_COLUMNS = (
    "id", "status", "opener_id", "opener_name", "category_key", "category_label", "subject", "thread_id",
    "thread_deleted", "claimed_by", "claimed_by_name", "created_at", "last_activity_at", "closed_at",
    "closed_by_name", "close_reason", "panel_id", "kind", "message_id", "roles",
)
_SELECT = f"SELECT {', '.join(_COLUMNS)} FROM tickets"  # noqa: S608 - fixed column names

# What each filter on the page means. The values are fixed text, never input.
STATUS_FILTERS = {
    "all": "status != 'opening'",
    "open": "status = 'open' AND claimed_by IS NULL",
    "claimed": "status = 'open' AND claimed_by IS NOT NULL",
    "closed": "status = 'closed'",
}


def now() -> int:
    return int(time.time())


def _ticket(row: tuple | None) -> dict | None:
    """A row by name. `thread_id` is the thread or channel, whichever `kind` says."""
    if row is None:
        return None
    ticket = dict(zip(_COLUMNS, row, strict=True))
    ticket["roles"] = [int(role) for role in json.loads(ticket["roles"])]
    return ticket


class TicketStore:
    def __init__(self, db):
        self.db = db

    async def migrate(self):
        (version,) = await self.db.fetchone("PRAGMA user_version")
        if version > len(MIGRATIONS):
            raise RuntimeError("The ticket database was written by a newer version of this plugin.")
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            try:
                await self.db.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
            except Exception:
                # Not executescript(), which would commit the half-finished upgrade first.
                await self.db.execute("ROLLBACK")
                raise

    # ------------------------------------------------------------ one ticket

    async def get(self, ticket_id: int) -> dict | None:
        return _ticket(await self.db.fetchone(
            f"{_SELECT} WHERE id = ? AND status != 'opening'", (ticket_id,)
        ))

    async def by_thread(self, thread_id: int) -> dict | None:
        return _ticket(await self.db.fetchone(f"{_SELECT} WHERE thread_id = ?", (thread_id,)))

    async def reserve(self, opener_id: int, opener_name: str, panel_id: int, panel: dict, category: dict,
                      subject: str) -> dict:
        """A numbered row for a ticket whose thread or channel does not exist yet."""
        at = now()
        ticket_id = await self.db.execute(
            "INSERT INTO tickets (status, opener_id, opener_name, category_key, category_label, subject, "
            "created_at, last_activity_at, panel_id, kind, roles) VALUES ('opening', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (opener_id, opener_name, category["key"], category["label"], subject, at, at, panel_id,
             "channel" if panel["place"] == "channels" else "thread", json.dumps(category["roles"])),
        )
        return _ticket(await self.db.fetchone(f"{_SELECT} WHERE id = ?", (ticket_id,)))

    async def activate(self, ticket_id: int, thread_id: int, message_id: int):
        await self.db.execute(
            "UPDATE tickets SET status = 'open', thread_id = ?, message_id = ? WHERE id = ?",
            (thread_id, message_id, ticket_id),
        )

    async def discard(self, ticket_id: int):
        await self.db.execute("DELETE FROM tickets WHERE id = ? AND status = 'opening'", (ticket_id,))

    async def discard_unfinished(self):
        """Drop reservations left behind when the bot stopped halfway."""
        await self.db.execute("DELETE FROM tickets WHERE status = 'opening'")

    async def claim(self, ticket_id: int, user_id: int, name: str):
        await self.db.execute(
            "UPDATE tickets SET claimed_by = ?, claimed_by_name = ? WHERE id = ?", (user_id, name, ticket_id)
        )

    async def close(self, ticket_id: int, name: str, reason: str, thread_deleted: bool):
        await self.db.execute(
            "UPDATE tickets SET status = 'closed', closed_at = ?, closed_by_name = ?, close_reason = ?, "
            "thread_deleted = ? WHERE id = ?",
            (now(), name, reason, int(thread_deleted), ticket_id),
        )

    async def reopen(self, ticket_id: int):
        await self.db.execute(
            "UPDATE tickets SET status = 'open', closed_at = NULL, closed_by_name = NULL, close_reason = NULL, "
            "claimed_by = NULL, claimed_by_name = NULL, last_activity_at = ? WHERE id = ?",
            (now(), ticket_id),
        )

    async def mark_thread_deleted(self, ticket_id: int):
        await self.db.execute("UPDATE tickets SET thread_deleted = 1 WHERE id = ?", (ticket_id,))

    async def touch(self, ticket_id: int, at: int):
        await self.db.execute(
            "UPDATE tickets SET last_activity_at = MAX(last_activity_at, ?) WHERE id = ?", (at, ticket_id)
        )

    # ---------------------------------------------------------- many tickets

    async def active(self) -> list[dict]:
        return [_ticket(row) for row in await self.db.fetchall(f"{_SELECT} WHERE status = 'open' ORDER BY id")]

    async def active_count(self, opener_id: int) -> int:
        row = await self.db.fetchone(
            "SELECT COUNT(*) FROM tickets WHERE opener_id = ? AND status = 'open'", (opener_id,)
        )
        return row[0]

    async def has_open(self, opener_id: int, panel_id: int, category_key: str) -> bool:
        return await self.db.fetchone(
            "SELECT 1 FROM tickets WHERE opener_id = ? AND status = 'open' AND panel_id = ? AND category_key = ?",
            (opener_id, panel_id, category_key),
        ) is not None

    async def opened_since(self, opener_id: int, panel_id: int, since: int) -> tuple[int, int]:
        """How many tickets a member opened from a panel lately, and when the last one was."""
        return await self.db.fetchone(
            "SELECT COUNT(*), COALESCE(MAX(created_at), 0) FROM tickets "
            "WHERE opener_id = ? AND panel_id = ? AND created_at >= ? AND status != 'opening'",
            (opener_id, panel_id, since),
        )

    async def counts(self, closed_since: int) -> dict:
        row = await self.db.fetchone(
            "SELECT COALESCE(SUM(status = 'open' AND claimed_by IS NULL), 0), "
            "COALESCE(SUM(status = 'open' AND claimed_by IS NOT NULL), 0), "
            "COALESCE(SUM(status = 'closed' AND closed_at >= ?), 0) FROM tickets",
            (closed_since,),
        )
        return {"open": row[0], "claimed": row[1], "closed_this_week": row[2]}

    async def search(
        self, status: str, category: str, text: str, limit: int, offset: int
    ) -> tuple[list[dict], int]:
        where, params = [STATUS_FILTERS[status]], []
        if category:
            where.append("category_key = ?")
            params.append(category)
        if text:
            escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clause = (
                "subject LIKE ? ESCAPE '\\' OR opener_name LIKE ? ESCAPE '\\' "
                "OR claimed_by_name LIKE ? ESCAPE '\\' OR CAST(opener_id AS TEXT) = ?"
            )
            params += [f"%{escaped}%"] * 3 + [text]
            number = text.removeprefix("#")
            if number.isascii() and number.isdigit() and len(number) <= 18:
                clause += " OR id = ?"
                params.append(int(number))
            where.append(f"({clause})")
        # Only fixed text is joined here; every value is a parameter.
        condition = " AND ".join(where)
        (total,) = await self.db.fetchone(
            f"SELECT COUNT(*) FROM tickets WHERE {condition}", params  # noqa: S608
        )
        rows = await self.db.fetchall(
            f"{_SELECT} WHERE {condition} ORDER BY id DESC LIMIT ? OFFSET ?", [*params, limit, offset]
        )
        return [_ticket(row) for row in rows], total

    async def used_categories(self) -> list[dict]:
        """Every category that has a ticket, under its most recent label."""
        rows = await self.db.fetchall(
            "SELECT category_key, category_label FROM tickets "
            "WHERE id IN (SELECT MAX(id) FROM tickets WHERE status != 'opening' GROUP BY category_key) "
            "ORDER BY category_label"
        )
        return [{"key": key, "label": label} for key, label in rows]

    # ---------------------------------------------------------------- events

    async def add_event(self, ticket_id: int, kind: str, actor_id: int | None, actor_name: str, detail: str = ""):
        await self.db.execute(
            "INSERT INTO events (ticket_id, kind, actor_id, actor_name, detail, at) VALUES (?, ?, ?, ?, ?, ?)",
            (ticket_id, kind, actor_id, actor_name, detail, now()),
        )

    async def events(self, ticket_id: int) -> list[dict]:
        rows = await self.db.fetchall(
            "SELECT kind, actor_id, actor_name, detail, at FROM events WHERE ticket_id = ? ORDER BY id",
            (ticket_id,),
        )
        names = ("kind", "actor_id", "actor_name", "detail", "at")
        return [dict(zip(names, row, strict=True)) for row in rows]

    # ---------------------------------------------------------------- panels

    async def panels(self) -> list[dict]:
        rows = await self.db.fetchall("SELECT id, draft, published, channel_id, message_id FROM panels ORDER BY id")
        return [
            {
                "id": panel_id,
                "draft": complete(json.loads(draft)),
                "published": complete(json.loads(published)) if published else None,
                "channel_id": channel_id,
                "message_id": message_id,
            }
            for panel_id, draft, published, channel_id, message_id in rows
        ]

    async def add_panel(self, panel: dict) -> int:
        return await self.db.execute("INSERT INTO panels (draft) VALUES (?)", (json.dumps(panel),))

    async def delete_panel(self, panel_id: int):
        await self.db.execute("DELETE FROM panels WHERE id = ?", (panel_id,))

    async def save_draft(self, panel_id: int, panel: dict):
        await self.db.execute("UPDATE panels SET draft = ? WHERE id = ?", (json.dumps(panel), panel_id))

    async def forget_published(self, message_id: int):
        await self.db.execute(
            "UPDATE panels SET published = NULL, channel_id = NULL, message_id = NULL WHERE message_id = ?",
            (message_id,),
        )

    async def save_published(self, panel_id: int, panel: dict, channel_id: int, message_id: int):
        await self.db.execute(
            "UPDATE panels SET published = ?, channel_id = ?, message_id = ? WHERE id = ?",
            (json.dumps(panel), channel_id, message_id, panel_id),
        )
