"""Birthdays, who was celebrated when, and which roles have to be taken back."""

from dataclasses import dataclass
from datetime import date

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE birthdays (
        user_id INTEGER PRIMARY KEY,
        day INTEGER NOT NULL,
        month INTEGER NOT NULL,
        year INTEGER,
        missing_since INTEGER
    );
    CREATE TABLE celebrated (
        user_id INTEGER PRIMARY KEY,
        on_day TEXT NOT NULL,
        told INTEGER NOT NULL
    );
    CREATE TABLE given (
        user_id INTEGER NOT NULL,
        role_id INTEGER NOT NULL,
        on_day TEXT NOT NULL,
        PRIMARY KEY (user_id, role_id)
    ) WITHOUT ROWID;
    """,
)


@dataclass(frozen=True)
class Birthday:
    user_id: int
    day: int
    month: int
    year: int | None = None


@dataclass(frozen=True)
class Party:
    """The last day on which somebody was celebrated, and whether the message was posted."""

    day: date
    told: bool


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

    # -------------------------------------------------------------- birthdays

    async def birthdays(self) -> list[Birthday]:
        return [Birthday(*row) for row in await self.db.fetchall("SELECT user_id, day, month, year FROM birthdays")]

    async def birthday(self, user_id: int) -> Birthday | None:
        row = await self.db.fetchone("SELECT user_id, day, month, year FROM birthdays WHERE user_id = ?", (user_id,))
        return Birthday(*row) if row else None

    async def save(self, entry: Birthday):
        await self.db.execute(
            "INSERT OR REPLACE INTO birthdays (user_id, day, month, year) VALUES (?, ?, ?, ?)",
            (entry.user_id, entry.day, entry.month, entry.year),
        )

    async def remove(self, user_id: int):
        await self.db.execute("DELETE FROM birthdays WHERE user_id = ?", (user_id,))

    async def forget_missing(self, present: set[int], now: int, patience: int):
        """Delete the birthdays of people who have been away for `patience` seconds."""
        rows = await self.db.fetchall("SELECT user_id, missing_since FROM birthdays")
        back = [(user_id,) for user_id, since in rows if since is not None and user_id in present]
        away = [(now, user_id) for user_id, since in rows if since is None and user_id not in present]
        over = [(user_id,) for user_id, since in rows
                if since is not None and user_id not in present and since <= now - patience]
        if back:
            await self.db.executemany("UPDATE birthdays SET missing_since = NULL WHERE user_id = ?", back)
        if away:
            await self.db.executemany("UPDATE birthdays SET missing_since = ? WHERE user_id = ?", away)
        if over:
            await self.db.executemany("DELETE FROM birthdays WHERE user_id = ?", over)

    # ------------------------------------------------------------ celebrations

    async def parties(self) -> dict[int, Party]:
        rows = await self.db.fetchall("SELECT user_id, on_day, told FROM celebrated")
        return {user_id: Party(date.fromisoformat(day), bool(told)) for user_id, day, told in rows}

    async def set_party(self, user_id: int, party: Party | None):
        if party is None:
            await self.db.execute("DELETE FROM celebrated WHERE user_id = ?", (user_id,))
            return
        await self.db.execute(
            "INSERT OR REPLACE INTO celebrated (user_id, on_day, told) VALUES (?, ?, ?)",
            (user_id, party.day.isoformat(), party.told),
        )

    async def forget_parties(self, before: date):
        await self.db.execute("DELETE FROM celebrated WHERE on_day < ?", (before.isoformat(),))

    # ------------------------------------------------------------------ roles

    async def given(self) -> dict[tuple[int, int], date]:
        rows = await self.db.fetchall("SELECT user_id, role_id, on_day FROM given")
        return {(user_id, role_id): date.fromisoformat(day) for user_id, role_id, day in rows}

    async def note_given(self, user_id: int, role_id: int, day: date):
        await self.db.execute(
            "INSERT OR REPLACE INTO given (user_id, role_id, on_day) VALUES (?, ?, ?)",
            (user_id, role_id, day.isoformat()),
        )

    async def note_taken(self, user_id: int, role_id: int):
        await self.db.execute("DELETE FROM given WHERE user_id = ? AND role_id = ?", (user_id, role_id))
