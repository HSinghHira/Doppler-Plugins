"""The questions, what was asked, and who answered."""

import json
import time

# `status` is "waiting" (a member's, which staff have to approve) or "ready".
# `asked` is whether it had its turn in this round. `front` puts a question before the others: the lowest comes first.
# `origin` is "staff", "library" or "member".
QUESTION = ("id", "text", "category", "answers", "origin", "user_id", "status", "asked", "times", "front",
            "created_at", "review_channel", "review_message")
NEW = ("key", "text", "category", "answers", "origin", "user_id", "status", "created_at", "rank")
# `place` is the channel or thread in which members answer.
POST = ("id", "question", "text", "category", "asked_at", "channel", "message", "place", "poll")
PERSON = ("user_id", "answers", "streak", "best", "last_post", "suggested_at")
ORDERS = {"shuffle": "front, rank, id", "order": "front, id"}
FILTERS = {"all": "1", "upcoming": "status = 'ready' AND NOT asked", "asked": "status = 'ready' AND asked",
           "waiting": "status = 'waiting'"}
RANDOM = "abs(random() % 1000000007)"

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE state (name TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT NOT NULL UNIQUE,
        text TEXT NOT NULL,
        category TEXT NOT NULL,
        answers TEXT NOT NULL,
        origin TEXT NOT NULL,
        user_id INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL,
        asked INTEGER NOT NULL DEFAULT 0,
        times INTEGER NOT NULL DEFAULT 0,
        front INTEGER NOT NULL DEFAULT 0,
        rank INTEGER NOT NULL,
        created_at INTEGER NOT NULL,
        review_channel INTEGER NOT NULL DEFAULT 0,
        review_message INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE posts (
        id INTEGER PRIMARY KEY,
        question INTEGER NOT NULL,
        text TEXT NOT NULL,
        category TEXT NOT NULL,
        asked_at INTEGER NOT NULL,
        channel INTEGER NOT NULL,
        message INTEGER NOT NULL,
        place INTEGER NOT NULL,
        poll INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE answers (
        post INTEGER NOT NULL, user_id INTEGER NOT NULL,
        PRIMARY KEY (post, user_id)
    ) WITHOUT ROWID;
    CREATE TABLE people (
        user_id INTEGER PRIMARY KEY,
        answers INTEGER NOT NULL DEFAULT 0,
        streak INTEGER NOT NULL DEFAULT 0,
        best INTEGER NOT NULL DEFAULT 0,
        last_post INTEGER NOT NULL DEFAULT 0,
        suggested_at INTEGER NOT NULL DEFAULT 0
    );
    """,
)


def key_of(text: str) -> str:
    """The same for questions that only differ in their spelling of spaces, signs and capitals."""
    return "".join(filter(str.isalnum, text.casefold())) or text.casefold()


def _question(row) -> dict | None:
    if row is None:
        return None
    found = dict(zip(QUESTION, row, strict=True))
    return {**found, "answers": json.loads(found["answers"]), "asked": bool(found["asked"])}


def _search(search: str) -> str:
    return "%" + search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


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

    async def remember(self, name: str, value):
        await self.db.execute("INSERT OR REPLACE INTO state (name, value) VALUES (?, ?)", (name, json.dumps(value)))

    async def recall(self, name: str):
        row = await self.db.fetchone("SELECT value FROM state WHERE name = ?", (name,))
        return json.loads(row[0]) if row else None

    async def _number(self, query: str, values: tuple = ()) -> int:
        return (await self.db.fetchone(query, values))[0] or 0

    # -------------------------------------------------------------- questions

    async def add(self, questions: list[dict]):
        """The service leaves out those that are there already."""
        now = int(time.time())
        await self.db.executemany(
            f"INSERT OR IGNORE INTO questions ({', '.join(NEW)}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, {RANDOM})",  # noqa: S608
            [(key_of(one["text"]), one["text"], one["category"], json.dumps(one["answers"]), one["origin"],
              one.get("user_id", 0), one.get("status", "ready"), now) for one in questions])

    async def _first(self, where: str, values: tuple = ()) -> dict | None:
        return _question(await self.db.fetchone(
            f"SELECT {', '.join(QUESTION)} FROM questions WHERE {where}", values))  # noqa: S608

    async def get(self, question_id: int) -> dict | None:
        return await self._first("id = ?", (question_id,))

    async def same(self, text: str) -> dict | None:
        return await self._first("key = ?", (key_of(text),))

    async def keys(self) -> set[str]:
        return {row[0] for row in await self.db.fetchall("SELECT key FROM questions")}

    async def change(self, question_id: int, **values):
        """Column names come from the service, never from a request."""
        if "text" in values:
            values["key"] = key_of(values["text"])
        if "answers" in values:
            values["answers"] = json.dumps(values["answers"])
        await self.db.execute(
            f"UPDATE questions SET {', '.join(f'{name} = ?' for name in values)} WHERE id = ?",  # noqa: S608
            (*values.values(), question_id))

    async def delete(self, question_id: int):
        await self.db.execute("DELETE FROM questions WHERE id = ?", (question_id,))

    async def clear(self, category: str | None = None, origin: str | None = None):
        """Delete questions that do not wait for staff."""
        await self.db.execute(
            "DELETE FROM questions WHERE status = 'ready' AND category = coalesce(?, category) "
            "AND origin = coalesce(?, origin)", (category, origin))

    async def page(self, which: str, category: str, search: str, order: str, skip: int, limit: int) -> list[dict]:
        order = ORDERS[order] if which == "upcoming" else "id DESC"
        rows = await self.db.fetchall(
            f"SELECT {', '.join(QUESTION)} FROM questions WHERE {FILTERS[which]} "  # noqa: S608
            f"AND (? = '' OR category = ?) AND text LIKE ? ESCAPE '\\' ORDER BY {order} LIMIT ? OFFSET ?",
            (category, category, _search(search), limit, skip))
        return [_question(row) for row in rows]

    async def everything(self) -> list[dict]:
        rows = await self.db.fetchall(
            f"SELECT {', '.join(QUESTION)} FROM questions WHERE status = 'ready' ORDER BY category, id")  # noqa: S608
        return [_question(row) for row in rows]

    async def counts(self) -> dict[str, int]:
        return {which: await self._number(f"SELECT COUNT(*) FROM questions WHERE {where}")  # noqa: S608
                for which, where in FILTERS.items()}

    async def categories(self) -> list[tuple[str, int]]:
        return await self.db.fetchall(
            "SELECT category, COUNT(*) FROM questions GROUP BY category ORDER BY category COLLATE NOCASE")

    async def put_first(self, question_id: int):
        await self.db.execute(
            "UPDATE questions SET asked = 0, front = (SELECT min(front) FROM questions) - 1 WHERE id = ?",
            (question_id,))

    async def had_its_turn(self, question_id: int, *, posted: bool):
        await self.db.execute("UPDATE questions SET asked = 1, front = 0, times = times + ? WHERE id = ?",
                              (int(posted), question_id))

    async def new_round(self):
        """All questions again, in a new order that does not begin with the one asked last."""
        await self.db.execute(
            f"UPDATE questions SET asked = 0, rank = CASE WHEN id = (SELECT question FROM posts ORDER BY id DESC "  # noqa: S608
            f"LIMIT 1) THEN 1000000008 ELSE {RANDOM} END WHERE status = 'ready'")

    async def waiting_of(self, user_id: int) -> int:
        return await self._number("SELECT COUNT(*) FROM questions WHERE status = 'waiting' AND user_id = ?",
                                  (user_id,))

    # ------------------------------------------------------------------ posts

    async def latest(self, count: int = 1) -> list[dict]:
        rows = await self.db.fetchall(
            f"SELECT {', '.join(POST)} FROM posts ORDER BY id DESC LIMIT ?", (count,))  # noqa: S608
        return [dict(zip(POST, row, strict=True)) for row in rows]

    async def add_post(self, **values):
        await self.db.execute(
            f"INSERT INTO posts ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",  # noqa: S608
            tuple(values.values()))

    async def change_post(self, number: int, **values):
        await self.db.execute(
            f"UPDATE posts SET {', '.join(f'{name} = ?' for name in values)} WHERE id = ?",  # noqa: S608
            (*values.values(), number))

    async def answered(self, number: int) -> set[int]:
        return {row[0] for row in await self.db.fetchall("SELECT user_id FROM answers WHERE post = ?", (number,))}

    # ----------------------------------------------------------------- people

    async def person(self, user_id: int) -> dict:
        row = await self.db.fetchone(
            f"SELECT {', '.join(PERSON)} FROM people WHERE user_id = ?", (user_id,))  # noqa: S608
        return dict(zip(PERSON, row, strict=True)) if row else {**dict.fromkeys(PERSON, 0), "user_id": user_id}

    async def note_answer(self, user_id: int, number: int, streak: int):
        await self.db.execute("INSERT OR IGNORE INTO answers (post, user_id) VALUES (?, ?)", (number, user_id))
        await self.db.execute(
            "INSERT INTO people (user_id, answers, streak, best, last_post) VALUES (?, 1, ?, ?, ?) "
            "ON CONFLICT (user_id) DO UPDATE SET answers = answers + 1, streak = excluded.streak, "
            "best = max(best, excluded.best), last_post = excluded.last_post", (user_id, streak, streak, number))

    async def note_suggestion(self, user_id: int):
        now = int(time.time())
        await self.db.execute("INSERT INTO people (user_id, suggested_at) VALUES (?, ?) "
                              "ON CONFLICT (user_id) DO UPDATE SET suggested_at = excluded.suggested_at",
                              (user_id, now))

    async def broken(self, number: int) -> list[int]:
        """Who did not answer the question before this one, and had a streak until then."""
        return [row[0] for row in await self.db.fetchall(
            "SELECT user_id FROM people WHERE streak > 0 AND last_post < ?", (number - 1,))]

    async def end_streak(self, user_id: int, number: int):
        """Unless they have answered this question in the meantime."""
        await self.db.execute("UPDATE people SET streak = 0 WHERE user_id = ? AND last_post < ?",
                              (user_id, number - 1))

    async def top(self, by: str, number: int) -> list[dict]:
        """Everybody, best first. A streak is over when the question before the newest was not answered."""
        streak = "CASE WHEN last_post >= ? THEN streak ELSE 0 END"
        order = {"streak": "3 DESC, best DESC, answers DESC", "answers": "answers DESC, 3 DESC, best DESC"}[by]
        rows = await self.db.fetchall(
            f"SELECT user_id, answers, {streak}, best FROM people WHERE answers > 0 "  # noqa: S608
            f"ORDER BY {order}, user_id", (number - 1,))
        return [dict(zip(("user_id", "answers", "streak", "best"), row, strict=True)) for row in rows]

    async def forget_answers(self):
        await self.db.execute("DELETE FROM answers")
        await self.db.execute("UPDATE people SET answers = 0, streak = 0, best = 0, last_post = 0")
