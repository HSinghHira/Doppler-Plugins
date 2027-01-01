"""Kinds of reports, the reports, and how far each repository was read."""

import json
import time

# `status` is one of:
#   waiting   staff have to decide
#   queued    on its way to GitHub, and tried again until it works
#   failed    GitHub refuses the text, so trying again by itself is pointless
#   rejected  by staff
#   open, closed   as on GitHub
COLUMNS = (
    "id", "token", "kind", "repository", "labels", "title", "body", "user_id", "credit", "source", "status", "problem",
    "tried", "number", "url", "outcome", "decided_by", "created_at", "review_channel", "review_message", "log_channel",
    "log_message", "origin",
)
SELECT = f"SELECT {', '.join(COLUMNS)} FROM reports"  # noqa: S608

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE kinds (id INTEGER PRIMARY KEY AUTOINCREMENT, spec TEXT NOT NULL);
    CREATE TABLE state (name TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        token TEXT NOT NULL,
        kind TEXT NOT NULL,
        repository TEXT NOT NULL,
        labels TEXT NOT NULL,
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        credit TEXT NOT NULL,
        source TEXT NOT NULL,
        status TEXT NOT NULL,
        problem TEXT NOT NULL DEFAULT '',
        tried TEXT NOT NULL DEFAULT '',
        number INTEGER NOT NULL DEFAULT 0,
        url TEXT NOT NULL DEFAULT '',
        outcome TEXT NOT NULL DEFAULT '',
        decided_by TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL,
        review_channel INTEGER NOT NULL DEFAULT 0,
        review_message INTEGER NOT NULL DEFAULT 0,
        log_channel INTEGER NOT NULL DEFAULT 0,
        log_message INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX reports_by_user ON reports (user_id, created_at);
    CREATE INDEX reports_by_number ON reports (repository, number);
    """,
    # What another plugin calls a report that it handed over, such as "suggestions:12".
    """
    ALTER TABLE reports ADD COLUMN origin TEXT NOT NULL DEFAULT '';
    CREATE UNIQUE INDEX reports_by_origin ON reports (origin) WHERE origin != '';
    """,
)


def _report(row) -> dict | None:
    if row is None:
        return None
    report = dict(zip(COLUMNS, row, strict=True))
    report["labels"] = json.loads(report["labels"])
    return report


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

    # ------------------------------------------------------------------ kinds

    async def kinds(self) -> dict[int, dict]:
        return {number: json.loads(spec) for number, spec in
                await self.db.fetchall("SELECT id, spec FROM kinds ORDER BY id")}

    async def add_kind(self, spec: dict) -> int:
        return await self.db.execute("INSERT INTO kinds (spec) VALUES (?)", (json.dumps(spec),))

    async def change_kind(self, kind_id: int, spec: dict):
        await self.db.execute("UPDATE kinds SET spec = ? WHERE id = ?", (json.dumps(spec), kind_id))

    async def delete_kind(self, kind_id: int):
        await self.db.execute("DELETE FROM kinds WHERE id = ?", (kind_id,))

    # ------------------------------------------------------------------ state

    async def remember(self, name: str, value):
        await self.db.execute("INSERT OR REPLACE INTO state (name, value) VALUES (?, ?)", (name, json.dumps(value)))

    async def recall(self, name: str):
        row = await self.db.fetchone("SELECT value FROM state WHERE name = ?", (name,))
        return json.loads(row[0]) if row else None

    # ---------------------------------------------------------------- reports

    async def add(self, **values) -> int:
        values["labels"] = json.dumps(values["labels"])
        values["created_at"] = int(time.time())
        return await self.db.execute(
            f"INSERT INTO reports ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",  # noqa: S608
            tuple(values.values()),
        )

    async def get(self, report_id: int) -> dict | None:
        return _report(await self.db.fetchone(f"{SELECT} WHERE id = ?", (report_id,)))

    async def by_number(self, repository: str, number: int) -> dict | None:
        return _report(await self.db.fetchone(f"{SELECT} WHERE repository = ? AND number = ?", (repository, number)))

    async def by_origin(self, origin: str) -> dict | None:
        return _report(await self.db.fetchone(f"{SELECT} WHERE origin = ? AND origin != ''", (origin,)))

    async def change(self, report_id: int, **values):
        names = ", ".join(f"{name} = ?" for name in values)
        await self.db.execute(f"UPDATE reports SET {names} WHERE id = ?", (*values.values(), report_id))  # noqa: S608

    async def delete(self, report_id: int):
        await self.db.execute("DELETE FROM reports WHERE id = ?", (report_id,))

    async def page(self, statuses: tuple[str, ...], before: int, limit: int) -> list[dict]:
        marks = ", ".join("?" * len(statuses))
        rows = await self.db.fetchall(
            f"{SELECT} WHERE status IN ({marks}) AND id < ? ORDER BY id DESC LIMIT ?", (*statuses, before, limit)
        )
        return [_report(row) for row in rows]

    async def queued(self) -> list[int]:
        return [row[0] for row in await self.db.fetchall("SELECT id FROM reports WHERE status = 'queued' ORDER BY id")]

    async def of_user(self, user_id: int, limit: int) -> list[dict]:
        rows = await self.db.fetchall(f"{SELECT} WHERE user_id = ? ORDER BY id DESC LIMIT ?", (user_id, limit))
        return [_report(row) for row in rows]

    async def count_since(self, user_id: int, moment: float) -> int:
        row = await self.db.fetchone("SELECT COUNT(*) FROM reports WHERE user_id = ? AND created_at > ?",
                                     (user_id, moment))
        return row[0]

    async def counts(self) -> dict[str, int]:
        return dict(await self.db.fetchall("SELECT status, COUNT(*) FROM reports GROUP BY status"))

    async def repositories(self) -> list[tuple[str, int]]:
        """Every repository with issues from here, and when the first one was reported."""
        return await self.db.fetchall(
            "SELECT repository, MIN(created_at) FROM reports WHERE number > 0 GROUP BY repository"
        )
