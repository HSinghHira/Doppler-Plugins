"""Positions and the applications for them."""

import json
import time

# `status` is one of:
#   waiting    staff have to decide
#   accepted, rejected
#   withdrawn  by the member
#   left       the member left the server before staff decided
COLUMNS = (
    "id", "position_id", "position", "user_id", "name", "answers", "status", "note", "decided_by", "created_at",
    "decided_at", "review_channel", "review_message",
)
SELECT = f"SELECT {', '.join(COLUMNS)} FROM applications"  # noqa: S608

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE positions (id INTEGER PRIMARY KEY AUTOINCREMENT, spec TEXT NOT NULL);
    CREATE TABLE state (name TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE applications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        position_id INTEGER NOT NULL,
        position TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        answers TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'waiting',
        note TEXT NOT NULL DEFAULT '',
        decided_by TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL,
        decided_at INTEGER NOT NULL DEFAULT 0,
        review_channel INTEGER NOT NULL DEFAULT 0,
        review_message INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX applications_by_user ON applications (user_id, created_at);
    CREATE INDEX applications_by_status ON applications (status, id);
    """,
)


def _application(row) -> dict | None:
    if row is None:
        return None
    application = dict(zip(COLUMNS, row, strict=True))
    application["answers"] = json.loads(application["answers"])
    return application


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

    # -------------------------------------------------------------- positions

    async def positions(self) -> dict[int, dict]:
        return {number: json.loads(spec) for number, spec in
                await self.db.fetchall("SELECT id, spec FROM positions ORDER BY id")}

    async def add_position(self, spec: dict) -> int:
        return await self.db.execute("INSERT INTO positions (spec) VALUES (?)", (json.dumps(spec),))

    async def change_position(self, position_id: int, spec: dict):
        await self.db.execute("UPDATE positions SET spec = ? WHERE id = ?", (json.dumps(spec), position_id))

    async def delete_position(self, position_id: int):
        await self.db.execute("DELETE FROM positions WHERE id = ?", (position_id,))

    # ------------------------------------------------------------------ state

    async def remember(self, name: str, value):
        await self.db.execute("INSERT OR REPLACE INTO state (name, value) VALUES (?, ?)", (name, json.dumps(value)))

    async def recall(self, name: str):
        row = await self.db.fetchone("SELECT value FROM state WHERE name = ?", (name,))
        return json.loads(row[0]) if row else None

    # ----------------------------------------------------------- applications

    async def add(self, position_id: int, position: str, user_id: int, name: str, answers: list) -> int:
        return await self.db.execute(
            "INSERT INTO applications (position_id, position, user_id, name, answers, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (position_id, position, user_id, name, json.dumps(answers), int(time.time())),
        )

    async def get(self, application_id: int) -> dict | None:
        return _application(await self.db.fetchone(f"{SELECT} WHERE id = ?", (application_id,)))

    async def change(self, application_id: int, **values):
        names = ", ".join(f"{name} = ?" for name in values)
        await self.db.execute(f"UPDATE applications SET {names} WHERE id = ?",  # noqa: S608
                              (*values.values(), application_id))

    async def delete(self, application_id: int):
        await self.db.execute("DELETE FROM applications WHERE id = ?", (application_id,))

    async def page(self, statuses: tuple[str, ...], before: int, limit: int) -> list[dict]:
        marks = ", ".join("?" * len(statuses))
        rows = await self.db.fetchall(
            f"{SELECT} WHERE status IN ({marks}) AND id < ? ORDER BY id DESC LIMIT ?", (*statuses, before, limit)
        )
        return [_application(row) for row in rows]

    async def waiting(self, user_id: int | None = None) -> list[dict]:
        """The oldest first."""
        rows = await self.db.fetchall(f"{SELECT} WHERE status = 'waiting' AND (? IS NULL OR user_id = ?) ORDER BY id",
                                      (user_id, user_id))
        return [_application(row) for row in rows]

    async def of_user(self, user_id: int, limit: int) -> list[dict]:
        rows = await self.db.fetchall(f"{SELECT} WHERE user_id = ? ORDER BY id DESC LIMIT ?", (user_id, limit))
        return [_application(row) for row in rows]

    async def count_since(self, user_id: int, moment: float) -> int:
        row = await self.db.fetchone("SELECT COUNT(*) FROM applications WHERE user_id = ? AND created_at > ?",
                                     (user_id, moment))
        return row[0]

    async def last_rejection(self, user_id: int, position_id: int) -> int:
        row = await self.db.fetchone(
            "SELECT MAX(decided_at) FROM applications WHERE user_id = ? AND position_id = ? AND status = 'rejected'",
            (user_id, position_id))
        return row[0] or 0

    async def counts(self) -> dict[str, int]:
        return dict(await self.db.fetchall("SELECT status, COUNT(*) FROM applications GROUP BY status"))

    async def with_old_answers(self, moment: float) -> list[dict]:
        rows = await self.db.fetchall(f"{SELECT} WHERE status != 'waiting' AND decided_at < ? AND answers != '[]' "
                                      "ORDER BY id LIMIT 50", (moment,))
        return [_application(row) for row in rows]
