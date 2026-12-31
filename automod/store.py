"""The plugin's tables: the history of members, punishments that end, and copies of messages."""

import time

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE cases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        user_name TEXT NOT NULL,
        action TEXT NOT NULL,
        reason TEXT NOT NULL,
        by_id INTEGER NOT NULL,
        by_name TEXT NOT NULL,
        automatic INTEGER NOT NULL,
        ends_at INTEGER,
        created_at INTEGER NOT NULL
    );
    CREATE INDEX cases_by_user ON cases (user_id, id);
    CREATE INDEX cases_by_age ON cases (created_at);
    -- Bans that end, and mutes that are longer than Discord's own 28 days.
    CREATE TABLE running (
        user_id INTEGER NOT NULL,
        kind TEXT NOT NULL,
        user_name TEXT NOT NULL,
        ends_at INTEGER,
        applied_until INTEGER,
        retry_at INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, kind)
    );
    CREATE TABLE messages (
        id INTEGER PRIMARY KEY,
        channel_id INTEGER NOT NULL,
        author_id INTEGER NOT NULL,
        author_name TEXT NOT NULL,
        content TEXT NOT NULL,
        files TEXT NOT NULL,
        created_at INTEGER NOT NULL
    );
    CREATE INDEX messages_by_age ON messages (created_at);
    CREATE INDEX messages_by_author ON messages (author_id);
    """,
)
CASE = ("id", "user_id", "user_name", "action", "reason", "by_id", "by_name", "automatic", "ends_at", "created_at")
RUNNING = ("user_id", "kind", "user_name", "ends_at", "applied_until", "retry_at")
MESSAGE = ("id", "channel_id", "author_id", "author_name", "content", "files", "created_at")
MAX_COPIES = 100_000
FOREVER = 2**62


def _dicts(columns, rows) -> list[dict]:
    return [dict(zip(columns, row, strict=True)) for row in rows]


def _like(text: str) -> str:
    """A pattern for names that contain a text."""
    for char in "\\%_":
        text = text.replace(char, f"\\{char}")
    return f"%{text}%"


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

    # ---------------------------------------------------------------- history

    async def add_case(self, user_id, user_name, action, reason, by_id, by_name, automatic, ends_at=None) -> int:
        return await self.db.execute(
            "INSERT INTO cases (user_id, user_name, action, reason, by_id, by_name, automatic, ends_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, user_name, action, reason, by_id, by_name, int(automatic), ends_at, int(time.time())),
        )

    async def case(self, case_id: int) -> dict | None:
        rows = await self.db.fetchall(f"SELECT {', '.join(CASE)} FROM cases WHERE id = ?", (case_id,))  # noqa: S608
        return _dicts(CASE, rows)[0] if rows else None

    async def cases(self, user_id: int | None, limit: int) -> list[dict]:
        """The newest entries, of one member or of everybody."""
        rows = await self.db.fetchall(
            f"SELECT {', '.join(CASE)} FROM cases WHERE ?1 IS NULL OR user_id = ?1 "  # noqa: S608
            "ORDER BY id DESC LIMIT ?2", (user_id, limit),
        )
        return _dicts(CASE, rows)

    async def count(self, user_id: int) -> dict[str, int]:
        return dict(await self.db.fetchall(
            "SELECT action, COUNT(*) FROM cases WHERE user_id = ? GROUP BY action", (user_id,)
        ))

    async def warnings_since(self, user_id: int, since: float, action: str) -> int:
        """Warnings since a moment, and since they last led to this punishment by themselves."""
        (count,) = await self.db.fetchone(
            "SELECT COUNT(*) FROM cases WHERE user_id = ?1 AND action = 'warn' AND created_at > ?2 AND id > "
            "COALESCE((SELECT MAX(id) FROM cases WHERE user_id = ?1 AND action = ?3 AND automatic = 1), 0)",
            (user_id, int(since), action),
        )
        return count

    async def find_users(self, text: str, limit: int, action: str | None = None) -> list[dict]:
        """People in the history whose name contains a text, the latest first."""
        rows = await self.db.fetchall(
            "SELECT user_id, user_name, MAX(id) FROM cases WHERE user_name LIKE ?1 ESCAPE '\\' "
            "AND (?2 IS NULL OR action = ?2) GROUP BY user_id ORDER BY MAX(id) DESC LIMIT ?3",
            (_like(text), action, limit),
        )
        return [{"id": user_id, "name": name} for user_id, name, _ in rows]

    async def warned(self, user_ids: list[int]) -> dict[int, int]:
        """How many warnings these people have."""
        marks = ", ".join("?" * len(user_ids))
        return dict(await self.db.fetchall(
            f"SELECT user_id, COUNT(*) FROM cases WHERE action = 'warn' AND user_id IN ({marks}) "  # noqa: S608
            "GROUP BY user_id", user_ids,
        ))

    async def totals(self, since: float) -> dict[str, int]:
        return dict(await self.db.fetchall(
            "SELECT action, COUNT(*) FROM cases WHERE created_at > ? GROUP BY action", (int(since),)
        ))

    async def delete_case(self, case_id: int):
        await self.db.execute("DELETE FROM cases WHERE id = ?", (case_id,))

    async def forget(self, user_id: int) -> tuple[int, int]:
        """Delete everything about a member except a running punishment. Returns how much there was."""
        (cases,) = await self.db.fetchone("SELECT COUNT(*) FROM cases WHERE user_id = ?", (user_id,))
        (copies,) = await self.db.fetchone("SELECT COUNT(*) FROM messages WHERE author_id = ?", (user_id,))
        await self.db.execute("DELETE FROM cases WHERE user_id = ?", (user_id,))
        await self.db.execute("DELETE FROM messages WHERE author_id = ?", (user_id,))
        return cases, copies

    # ---------------------------------------------------- running punishments

    async def start(self, user_id: int, kind: str, name: str, ends_at: int | None, applied_until: int | None):
        await self.db.execute(
            "INSERT OR REPLACE INTO running (user_id, kind, user_name, ends_at, applied_until) VALUES (?, ?, ?, ?, ?)",
            (user_id, kind, name, ends_at, applied_until),
        )

    async def end(self, user_id: int, kind: str):
        await self.db.execute("DELETE FROM running WHERE user_id = ? AND kind = ?", (user_id, kind))

    async def retry(self, user_id: int, kind: str, at: float):
        await self.db.execute(
            "UPDATE running SET retry_at = ? WHERE user_id = ? AND kind = ?", (int(at), user_id, kind)
        )

    async def running(self, user_id: int | None = None) -> list[dict]:
        rows = await self.db.fetchall(
            f"SELECT {', '.join(RUNNING)} FROM running WHERE ?1 IS NULL OR user_id = ?1 "  # noqa: S608
            "ORDER BY COALESCE(ends_at, ?2), user_id", (user_id, FOREVER),
        )
        return _dicts(RUNNING, rows)

    async def due(self, now: float, ahead: int, limit: int) -> list[dict]:
        """What has to end now, and mutes that Discord would soon end too early."""
        rows = await self.db.fetchall(
            f"SELECT {', '.join(RUNNING)} FROM running WHERE retry_at <= ?1 "  # noqa: S608
            "AND (ends_at <= ?1 OR applied_until <= ?1 + ?2) ORDER BY ends_at LIMIT ?3", (int(now), ahead, limit),
        )
        return _dicts(RUNNING, rows)

    # ------------------------------------------------------ copies of messages

    async def keep(self, message_id, channel_id, author_id, author_name, content, files, created_at):
        await self.db.execute(
            "INSERT OR REPLACE INTO messages VALUES (?, ?, ?, ?, ?, ?, ?)",
            (message_id, channel_id, author_id, author_name, content, files, created_at),
        )

    async def copy(self, message_id: int) -> dict | None:
        rows = await self.db.fetchall(
            f"SELECT {', '.join(MESSAGE)} FROM messages WHERE id = ?", (message_id,)  # noqa: S608
        )
        return _dicts(MESSAGE, rows)[0] if rows else None

    async def take_copies(self, message_ids: list[int]) -> list[dict]:
        """The copies of these messages, oldest first, which are deleted with this."""
        found = []
        for start in range(0, len(message_ids), 500):
            part = message_ids[start:start + 500]
            where = f"WHERE id IN ({', '.join('?' * len(part))})"
            rows = await self.db.fetchall(f"SELECT {', '.join(MESSAGE)} FROM messages {where}", part)  # noqa: S608
            found += _dicts(MESSAGE, rows)
            if rows:
                await self.db.execute(f"DELETE FROM messages {where}", part)  # noqa: S608
        return sorted(found, key=lambda message: message["id"])

    async def clean(self, history_days: int, message_days: int | None):
        """Delete what is too old. Without `message_days`, no copies of messages are kept at all."""
        now = int(time.time())
        if history_days:
            await self.db.execute("DELETE FROM cases WHERE created_at < ?", (now - history_days * 86400,))
        if message_days is None:
            await self.db.execute("DELETE FROM messages")
            return
        await self.db.execute("DELETE FROM messages WHERE created_at < ?", (now - message_days * 86400,))
        await self.db.execute(
            "DELETE FROM messages WHERE id <= (SELECT id FROM messages ORDER BY id DESC LIMIT 1 OFFSET ?)",
            (MAX_COPIES,),
        )
