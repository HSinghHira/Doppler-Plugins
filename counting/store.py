"""Where the count stands, and how members did. Of members, only IDs and numbers are kept.

Times are kept as the ID of the message they belong to: Discord's IDs hold the time.
"""

from dataclasses import astuple, dataclass, fields

KEEP_MISTAKES = 50

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        channel_id INTEGER NOT NULL,
        count INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL,
        seen_id INTEGER NOT NULL,
        lost_id INTEGER NOT NULL,
        used INTEGER NOT NULL,
        record INTEGER NOT NULL,
        record_id INTEGER NOT NULL,
        old_record INTEGER NOT NULL
    );
    CREATE TABLE members (
        user_id INTEGER PRIMARY KEY,
        counted INTEGER NOT NULL DEFAULT 0,
        mistakes INTEGER NOT NULL DEFAULT 0,
        highest INTEGER NOT NULL DEFAULT 0,
        mistake_id INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE mistakes (
        message_id INTEGER PRIMARY KEY,
        user_id INTEGER NOT NULL,
        wrote INTEGER NOT NULL,
        expected INTEGER NOT NULL,
        back_to INTEGER NOT NULL
    );
    """,
)


@dataclass(frozen=True)
class State:
    channel_id: int = 0
    count: int = 0          # The last correct number.
    user_id: int = 0        # Who wrote it, or 0 when anybody may go on.
    message_id: int = 0     # Where they wrote it.
    seen_id: int = 0        # The newest message with a number, right or wrong.
    lost_id: int = 0        # The last mistake.
    used: int = 0           # Second chances used up in this round.
    record: int = 0
    record_id: int = 0
    old_record: int = 0     # The record when this round began.


@dataclass(frozen=True)
class Player:
    user_id: int
    counted: int = 0
    mistakes: int = 0
    highest: int = 0
    mistake_id: int = 0


@dataclass(frozen=True)
class Mistake:
    message_id: int
    user_id: int
    wrote: int
    expected: int
    back_to: int


def _names(kind) -> str:
    return ", ".join(field.name for field in fields(kind))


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

    async def _put(self, table: str, row, key: tuple = ()):
        values = (*key, *astuple(row))
        names = ("id, " if key else "") + _names(type(row))
        marks = ", ".join("?" * len(values))
        await self.db.execute(f"INSERT OR REPLACE INTO {table} ({names}) VALUES ({marks})", values)  # noqa: S608

    async def state(self) -> State:
        row = await self.db.fetchone(f"SELECT {_names(State)} FROM state")  # noqa: S608
        return State(*row) if row else State()

    async def save_state(self, state: State):
        await self._put("state", state, (1,))

    async def player(self, user_id: int) -> Player:
        row = await self.db.fetchone(
            f"SELECT {_names(Player)} FROM members WHERE user_id = ?", (user_id,)  # noqa: S608
        )
        return Player(*row) if row else Player(user_id)

    async def players(self) -> list[Player]:
        """Everybody, most numbers first."""
        rows = await self.db.fetchall(
            f"SELECT {_names(Player)} FROM members ORDER BY counted DESC, mistakes, user_id"  # noqa: S608
        )
        return [Player(*row) for row in rows]

    async def save_player(self, player: Player):
        await self._put("members", player)

    async def mistakes(self) -> list[Mistake]:
        """The newest first."""
        rows = await self.db.fetchall(
            f"SELECT {_names(Mistake)} FROM mistakes ORDER BY message_id DESC"  # noqa: S608
        )
        return [Mistake(*row) for row in rows]

    async def add_mistake(self, mistake: Mistake):
        await self._put("mistakes", mistake)
        await self.db.execute(
            "DELETE FROM mistakes WHERE message_id NOT IN (SELECT message_id FROM mistakes "
            "ORDER BY message_id DESC LIMIT ?)", (KEEP_MISTAKES,),
        )

    async def forget_members(self):
        await self.db.execute("DELETE FROM members")
        await self.db.execute("DELETE FROM mistakes")
