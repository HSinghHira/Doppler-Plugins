"""The ideas and the votes for them."""

import json
import time

# `status` is one of: waiting (staff have to let it through), open, approved, declined, done.
# `named` is whether others may see whose idea it is, as it was when it was sent.
# `channel` stays when the message is deleted, so that only an idea that was never shown has none.
# `issue` is empty, "wanted" (to be handed to GitHub Issues Writer) or "sent" (it takes care of it).
# `stale` counts changes that the message in Discord does not show yet.
STORED = (
    "id", "token", "user_id", "named", "category", "title", "body", "status", "answer", "decided_by", "created_at",
    "channel", "message", "review_channel", "review_message", "issue", "issue_state", "issue_number", "issue_url",
    "issue_problem", "stale",
)
COLUMNS = (*STORED, "up", "down")
SELECT = (
    f"SELECT {', '.join(STORED)}, "  # noqa: S608
    "(SELECT COUNT(*) FROM votes WHERE idea = ideas.id AND value = 1) AS up, "
    "(SELECT COUNT(*) FROM votes WHERE idea = ideas.id AND value = -1) AS down FROM ideas"
)
ORDERS = {"new": "id DESC", "votes": "up - down DESC, up DESC, id DESC"}

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE state (name TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE ideas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        token TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        named INTEGER NOT NULL,
        category TEXT NOT NULL,
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        status TEXT NOT NULL,
        answer TEXT NOT NULL DEFAULT '',
        decided_by TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL,
        channel INTEGER NOT NULL DEFAULT 0,
        message INTEGER NOT NULL DEFAULT 0,
        review_channel INTEGER NOT NULL DEFAULT 0,
        review_message INTEGER NOT NULL DEFAULT 0,
        issue TEXT NOT NULL DEFAULT '',
        issue_state TEXT NOT NULL DEFAULT '',
        issue_number INTEGER NOT NULL DEFAULT 0,
        issue_url TEXT NOT NULL DEFAULT '',
        issue_problem TEXT NOT NULL DEFAULT '',
        stale INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX ideas_by_user ON ideas (user_id, created_at);
    CREATE INDEX ideas_by_message ON ideas (message);
    CREATE TABLE votes (
        idea INTEGER NOT NULL, user_id INTEGER NOT NULL, value INTEGER NOT NULL,
        PRIMARY KEY (idea, user_id)
    ) WITHOUT ROWID;
    """,
)


def _idea(row) -> dict | None:
    return None if row is None else dict(zip(COLUMNS, row, strict=True))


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

    # ------------------------------------------------------------------ state

    async def remember(self, name: str, value):
        await self.db.execute("INSERT OR REPLACE INTO state (name, value) VALUES (?, ?)", (name, json.dumps(value)))

    async def recall(self, name: str):
        row = await self.db.fetchone("SELECT value FROM state WHERE name = ?", (name,))
        return json.loads(row[0]) if row else None

    # ------------------------------------------------------------------ ideas

    async def add(self, **values) -> int:
        values["created_at"] = int(time.time())
        return await self.db.execute(
            f"INSERT INTO ideas ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",  # noqa: S608
            tuple(values.values()),
        )

    async def get(self, idea_id: int) -> dict | None:
        return _idea(await self.db.fetchone(f"{SELECT} WHERE id = ?", (idea_id,)))

    async def change(self, idea_id: int, **values):
        """Also notes that the message in Discord has to be updated."""
        names = ", ".join(f"{name} = ?" for name in values)
        await self.db.execute(f"UPDATE ideas SET {names}, stale = stale + 1 WHERE id = ?",  # noqa: S608
                              (*values.values(), idea_id))

    async def delete(self, idea_id: int):
        await self.db.execute("DELETE FROM votes WHERE idea = ?", (idea_id,))
        await self.db.execute("DELETE FROM ideas WHERE id = ?", (idea_id,))

    async def page(self, statuses: tuple[str, ...], *, order: str = "new", search: str = "", skip: int = 0,
                   limit: int) -> list[dict]:
        marks = ", ".join("?" * len(statuses))
        wanted = "%" + search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = await self.db.fetchall(
            f"{SELECT} WHERE status IN ({marks}) AND (title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\') "
            f"ORDER BY {ORDERS[order]} LIMIT ? OFFSET ?", (*statuses, wanted, wanted, limit, skip)
        )
        return [_idea(row) for row in rows]

    async def of_user(self, user_id: int, limit: int) -> list[dict]:
        rows = await self.db.fetchall(f"{SELECT} WHERE user_id = ? ORDER BY id DESC LIMIT ?", (user_id, limit))
        return [_idea(row) for row in rows]

    async def count_since(self, user_id: int, moment: float) -> int:
        row = await self.db.fetchone("SELECT COUNT(*) FROM ideas WHERE user_id = ? AND created_at > ?",
                                     (user_id, moment))
        return row[0]

    async def counts(self) -> dict[str, int]:
        return dict(await self.db.fetchall("SELECT status, COUNT(*) FROM ideas GROUP BY status"))

    # --------------------------------------------------------------- messages

    async def stale(self) -> list[int]:
        return [row[0] for row in await self.db.fetchall("SELECT id FROM ideas WHERE stale > 0 ORDER BY id")]

    async def drawn(self, idea: dict):
        """The message shows `idea`. Changes since then are still to be done."""
        await self.db.execute("UPDATE ideas SET stale = 0 WHERE id = ? AND stale = ?", (idea["id"], idea["stale"]))

    async def gone(self, messages):
        """These messages were deleted in Discord."""
        await self.db.executemany("UPDATE ideas SET message = 0 WHERE message = ?", [(number,) for number in messages])

    # ------------------------------------------------------------------ votes

    async def vote_of(self, idea_id: int, user_id: int) -> int:
        row = await self.db.fetchone("SELECT value FROM votes WHERE idea = ? AND user_id = ?", (idea_id, user_id))
        return row[0] if row else 0

    async def vote(self, idea_id: int, user_id: int, value: int):
        """1 is for it, -1 against, and 0 takes the vote back."""
        if value:
            await self.db.execute("INSERT OR REPLACE INTO votes (idea, user_id, value) VALUES (?, ?, ?)",
                                  (idea_id, user_id, value))
        else:
            await self.db.execute("DELETE FROM votes WHERE idea = ? AND user_id = ?", (idea_id, user_id))
        await self.db.execute("UPDATE ideas SET stale = stale + 1 WHERE id = ?", (idea_id,))

    # ----------------------------------------------------------------- GitHub

    async def followed(self) -> list[dict]:
        """Ideas on their way to GitHub, and approved ones whose issue may be closed some day."""
        rows = await self.db.fetchall(
            f"{SELECT} WHERE issue = 'wanted' OR (issue = 'sent' AND (status = 'approved' OR issue_number = 0)) "
            "ORDER BY id")
        return [_idea(row) for row in rows]
