"""Numbers for each day, channel and member. What people write is never kept.

Days are counted from the year 1, as date.toordinal() does, in the operator's time zone.
"""

# Members who do not want their own statistics are counted together under this ID.
NOBODY = 0

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE daily (
        day INTEGER NOT NULL,
        channel_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        messages INTEGER NOT NULL DEFAULT 0,
        voice INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (day, channel_id, user_id)
    ) WITHOUT ROWID;
    CREATE INDEX daily_member ON daily (user_id, day);
    CREATE TABLE hourly (
        day INTEGER NOT NULL,
        hour INTEGER NOT NULL,
        channel_id INTEGER NOT NULL,
        messages INTEGER NOT NULL DEFAULT 0,
        voice INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (day, hour, channel_id)
    ) WITHOUT ROWID;
    CREATE TABLE growth (
        day INTEGER PRIMARY KEY,
        joins INTEGER NOT NULL DEFAULT 0,
        leaves INTEGER NOT NULL DEFAULT 0,
        members INTEGER
    );
    CREATE TABLE excluded (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL
    );
    CREATE TABLE rules (
        role_id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        amount INTEGER NOT NULL,
        days INTEGER NOT NULL
    );
    CREATE TABLE given (
        user_id INTEGER NOT NULL,
        role_id INTEGER NOT NULL,
        PRIMARY KEY (user_id, role_id)
    );
    CREATE TABLE notes (
        name TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
)
# The same rows in both tables of numbers.
_ADD = "DO UPDATE SET messages = messages + excluded.messages, voice = voice + excluded.voice"


class Store:
    def __init__(self, db):
        self.db = db

    async def migrate(self):
        (version,) = await self.db.fetchone("PRAGMA user_version")
        if version > len(MIGRATIONS):
            raise RuntimeError("The database was written by a newer version of this plugin.")
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            await self._together(f"{script}\nPRAGMA user_version = {number};")

    async def _together(self, script: str):
        """Run all of it or nothing."""
        try:
            await self.db.executescript(f"BEGIN;\n{script}\nCOMMIT;")
        except Exception:
            # Not executescript(), which would commit the unfinished half first.
            await self.db.execute("ROLLBACK")
            raise

    # --------------------------------------------------------------- counting

    async def add_daily(self, numbers: dict[tuple, list[int]]):
        """Adds messages and seconds to each (day, channel, member)."""
        await self.db.executemany(
            "INSERT INTO daily (day, channel_id, user_id, messages, voice) VALUES (?, ?, ?, ?, ?) "  # noqa: S608
            f"ON CONFLICT (day, channel_id, user_id) {_ADD}", [(*key, *value) for key, value in numbers.items()],
        )

    async def add_hourly(self, numbers: dict[tuple, list[int]]):
        """Adds messages and seconds to each (day, hour, channel)."""
        await self.db.executemany(
            "INSERT INTO hourly (day, hour, channel_id, messages, voice) VALUES (?, ?, ?, ?, ?) "  # noqa: S608
            f"ON CONFLICT (day, hour, channel_id) {_ADD}", [(*key, *value) for key, value in numbers.items()],
        )

    async def add_growth(self, day: int, joins: int = 0, leaves: int = 0):
        await self.db.execute(
            "INSERT INTO growth (day, joins, leaves) VALUES (?, ?, ?) ON CONFLICT (day) "
            "DO UPDATE SET joins = joins + excluded.joins, leaves = leaves + excluded.leaves", (day, joins, leaves),
        )

    async def set_members(self, day: int, members: int):
        await self.db.execute(
            "INSERT INTO growth (day, members) VALUES (?, ?) "
            "ON CONFLICT (day) DO UPDATE SET members = excluded.members",
            (day, members),
        )

    async def forget_before(self, day: int):
        for table in ("daily", "hourly", "growth"):
            await self.db.execute(f"DELETE FROM {table} WHERE day < ?", (day,))  # noqa: S608

    async def make_anonymous(self, user_id: int):
        """The server's totals stay the same, but nobody can tell who it was."""
        user_id = int(user_id)
        await self._together(
            "INSERT INTO daily (day, channel_id, user_id, messages, voice) "  # noqa: S608
            f"SELECT day, channel_id, {NOBODY}, messages, voice FROM daily WHERE user_id = {user_id} "
            f"ON CONFLICT (day, channel_id, user_id) {_ADD};\n"
            f"DELETE FROM daily WHERE user_id = {user_id};"
        )

    async def start_over(self):
        await self._together("DELETE FROM daily; DELETE FROM hourly; DELETE FROM growth;")

    # ---------------------------------------------------------------- reading

    @staticmethod
    def _where(first: int, last: int, channel_id: int | None, user_id: int | None) -> tuple[str, list]:
        text, values = "day BETWEEN ? AND ?", [first, last]
        for column, value in (("channel_id", channel_id), ("user_id", user_id)):
            if value is not None:
                text += f" AND {column} = ?"
                values.append(value)
        return text, values

    async def by_day(
        self, first: int, last: int, channel_id: int | None = None, user_id: int | None = None
    ) -> dict[int, tuple[int, int]]:
        where, values = self._where(first, last, channel_id, user_id)
        rows = await self.db.fetchall(
            f"SELECT day, SUM(messages), SUM(voice) FROM daily WHERE {where} GROUP BY day", values)  # noqa: S608
        return {day: (messages, voice) for day, messages, voice in rows}

    async def totals(self, first: int, last: int, until_hour: int = 24) -> tuple[int, int]:
        """Messages and seconds. On the last day, only what came before that hour."""
        row = await self.db.fetchone(
            "SELECT COALESCE(SUM(messages), 0), COALESCE(SUM(voice), 0) FROM hourly "
            "WHERE day BETWEEN ? AND ? AND (day < ? OR hour < ?)", (first, last, last, until_hour))
        return row[0], row[1]

    async def by_hour(self, first: int, last: int, channel_id: int | None = None) -> list[tuple]:
        """(day of the week from 0 for Monday, hour, messages, seconds)."""
        where, values = self._where(first, last, channel_id, None)
        return await self.db.fetchall(
            f"SELECT (day + 6) % 7, hour, SUM(messages), SUM(voice) FROM hourly WHERE {where} "  # noqa: S608
            "GROUP BY 1, 2", values)

    async def people(self, first: int, last: int, channel_id: int | None = None) -> dict[int, tuple[int, int]]:
        where, values = self._where(first, last, channel_id, None)
        rows = await self.db.fetchall(
            f"SELECT user_id, SUM(messages), SUM(voice) FROM daily WHERE {where} AND user_id != {NOBODY} "  # noqa: S608
            "GROUP BY user_id", values)
        return {user_id: (messages, voice) for user_id, messages, voice in rows}

    async def places(self, first: int, last: int, user_id: int | None = None) -> dict[int, tuple[int, int, int]]:
        """Messages, seconds and the number of different people for each channel."""
        where, values = self._where(first, last, None, user_id)
        rows = await self.db.fetchall(
            "SELECT channel_id, SUM(messages), SUM(voice), "  # noqa: S608
            f"COUNT(DISTINCT NULLIF(user_id, {NOBODY})) FROM daily WHERE {where} GROUP BY channel_id", values)
        return {row[0]: row[1:] for row in rows}

    async def last_days(self) -> dict[int, int]:
        """The last day on which each member did anything."""
        return dict(await self.db.fetchall(
            f"SELECT user_id, MAX(day) FROM daily WHERE user_id != {NOBODY} GROUP BY user_id"))  # noqa: S608

    async def last_days_of_channels(self) -> dict[int, int]:
        return dict(await self.db.fetchall("SELECT channel_id, MAX(day) FROM daily GROUP BY channel_id"))

    async def growth(self, first: int, last: int) -> dict[int, tuple]:
        """Joins, leaves and members on each day. Members are None when the bot was away."""
        rows = await self.db.fetchall(
            "SELECT day, joins, leaves, members FROM growth WHERE day BETWEEN ? AND ?", (first, last))
        return {row[0]: row[1:] for row in rows}

    # --------------------------------------------------------------- excluded

    async def excluded(self) -> dict[int, str]:
        return dict(await self.db.fetchall("SELECT id, kind FROM excluded ORDER BY kind, id"))

    async def exclude(self, item_id: int, kind: str):
        await self.db.execute("INSERT OR REPLACE INTO excluded (id, kind) VALUES (?, ?)", (item_id, kind))

    async def include(self, item_id: int):
        await self.db.execute("DELETE FROM excluded WHERE id = ?", (item_id,))

    # ------------------------------------------------------------------ roles

    async def rules(self) -> dict[int, dict]:
        rows = await self.db.fetchall("SELECT role_id, kind, amount, days FROM rules ORDER BY kind, amount, role_id")
        return {row[0]: {"kind": row[1], "amount": row[2], "days": row[3]} for row in rows}

    async def set_rule(self, role_id: int, kind: str, amount: int, days: int):
        await self.db.execute(
            "INSERT OR REPLACE INTO rules (role_id, kind, amount, days) VALUES (?, ?, ?, ?)",
            (role_id, kind, amount, days))

    async def remove_rule(self, role_id: int):
        await self.db.execute("DELETE FROM rules WHERE role_id = ?", (role_id,))
        await self.db.execute("DELETE FROM given WHERE role_id = ?", (role_id,))

    async def given(self, role_id: int) -> set[int]:
        rows = await self.db.fetchall("SELECT user_id FROM given WHERE role_id = ?", (role_id,))
        return {row[0] for row in rows}

    async def note_given(self, user_id: int, role_id: int):
        await self.db.execute("INSERT OR IGNORE INTO given (user_id, role_id) VALUES (?, ?)", (user_id, role_id))

    async def note_taken(self, user_id: int, role_id: int):
        await self.db.execute("DELETE FROM given WHERE user_id = ? AND role_id = ?", (user_id, role_id))

    async def forget_given(self, user_id: int):
        await self.db.execute("DELETE FROM given WHERE user_id = ?", (user_id,))

    # ------------------------------------------------------------------ notes

    async def note(self, name: str) -> str | None:
        row = await self.db.fetchone("SELECT value FROM notes WHERE name = ?", (name,))
        return row[0] if row else None

    async def set_note(self, name: str, value: str | None):
        if value is None:
            await self.db.execute("DELETE FROM notes WHERE name = ?", (name,))
        else:
            await self.db.execute("INSERT OR REPLACE INTO notes (name, value) VALUES (?, ?)", (name, value))
