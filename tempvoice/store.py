"""Creator channels, the temporary channels that exist, and what members want theirs to be like."""

import json
from dataclasses import dataclass, fields

from .access import Rule, unpack

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE hubs (
        channel_id INTEGER PRIMARY KEY,
        category_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        user_limit INTEGER NOT NULL,
        bitrate INTEGER NOT NULL,
        locked INTEGER NOT NULL,
        hidden INTEGER NOT NULL,
        role_id INTEGER NOT NULL,
        most INTEGER NOT NULL,
        source TEXT NOT NULL
    );
    CREATE TABLE rooms (
        channel_id INTEGER PRIMARY KEY,
        hub_id INTEGER NOT NULL,
        number INTEGER NOT NULL,
        owner_id INTEGER NOT NULL,
        created_at INTEGER NOT NULL,
        rules TEXT NOT NULL,
        locked INTEGER NOT NULL,
        hidden INTEGER NOT NULL,
        allowed TEXT NOT NULL,
        guests TEXT NOT NULL,
        blocked TEXT NOT NULL,
        panel_id INTEGER NOT NULL,
        empty_since INTEGER NOT NULL,
        owner_left_at INTEGER NOT NULL
    );
    CREATE TABLE profiles (
        user_id INTEGER PRIMARY KEY,
        name TEXT,
        user_limit INTEGER,
        bitrate INTEGER,
        locked INTEGER,
        hidden INTEGER,
        allowed TEXT NOT NULL,
        blocked TEXT NOT NULL
    );
    CREATE TABLE totals (id INTEGER PRIMARY KEY CHECK (id = 1), created INTEGER NOT NULL);
    INSERT INTO totals VALUES (1, 0);
    """,
)


@dataclass(frozen=True)
class Hub:
    """A channel that gives whoever joins it a channel of their own."""

    channel_id: int
    category_id: int = 0        # 0 means next to the creator channel.
    name: str = "{user}'s channel"
    user_limit: int = 0
    bitrate: int = 0            # In kbps. 0 means Discord's default.
    locked: bool = False
    hidden: bool = False
    role_id: int = 0            # Who may use it. 0 means everybody who can join.
    most: int = 0               # Channels at the same time. 0 means no limit.
    source: str = "hub"         # Whose permissions are copied: hub or category.


@dataclass(frozen=True)
class Room:
    channel_id: int
    hub_id: int
    number: int
    owner_id: int
    created_at: int
    rules: tuple[Rule, ...] = ()
    locked: bool = False
    hidden: bool = False
    allowed: tuple[int, ...] = ()
    guests: tuple[int, ...] = ()    # Were inside when it was locked or hidden, so they may come back.
    blocked: tuple[int, ...] = ()
    panel_id: int = 0
    empty_since: int = 0
    owner_left_at: int = 0


@dataclass(frozen=True)
class Profile:
    """What a member chose for their last channels. None means they never did."""

    user_id: int
    name: str | None = None
    user_limit: int | None = None
    bitrate: int | None = None
    locked: bool | None = None
    hidden: bool | None = None
    allowed: tuple[int, ...] = ()
    blocked: tuple[int, ...] = ()


_TABLES = {Hub: "hubs", Room: "rooms", Profile: "profiles"}
_LISTS = ("allowed", "guests", "blocked")


def _write(name: str, value):
    if name == "rules":
        return json.dumps([rule.pack() for rule in value])
    return json.dumps(value) if name in _LISTS else value


def _read(name: str, value):
    if name == "rules":
        return unpack(json.loads(value))
    if name in _LISTS:
        return tuple(json.loads(value))
    return bool(value) if name in ("locked", "hidden") and value is not None else value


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

    async def _all(self, kind, where: str = "", values: tuple = ()) -> list:
        names = [field.name for field in fields(kind)]
        rows = await self.db.fetchall(
            f"SELECT {', '.join(names)} FROM {_TABLES[kind]} {where}", values  # noqa: S608
        )
        return [kind(*(_read(name, value) for name, value in zip(names, row, strict=True))) for row in rows]

    async def save(self, item):
        names = [field.name for field in fields(item)]
        await self.db.execute(
            f"INSERT OR REPLACE INTO {_TABLES[type(item)]} ({', '.join(names)}) "  # noqa: S608
            f"VALUES ({', '.join('?' * len(names))})",
            tuple(_write(name, getattr(item, name)) for name in names),
        )

    async def hubs(self) -> list[Hub]:
        return await self._all(Hub, "ORDER BY rowid")

    async def delete_hub(self, channel_id: int):
        await self.db.execute("DELETE FROM hubs WHERE channel_id = ?", (channel_id,))

    async def rooms(self) -> list[Room]:
        return await self._all(Room)

    async def delete_room(self, channel_id: int):
        await self.db.execute("DELETE FROM rooms WHERE channel_id = ?", (channel_id,))

    async def profile(self, user_id: int) -> Profile:
        found = await self._all(Profile, "WHERE user_id = ?", (user_id,))
        return found[0] if found else Profile(user_id)

    async def delete_profile(self, user_id: int) -> bool:
        had = await self.db.fetchone("SELECT 1 FROM profiles WHERE user_id = ?", (user_id,))
        await self.db.execute("DELETE FROM profiles WHERE user_id = ?", (user_id,))
        return had is not None

    async def count_profiles(self) -> int:
        return (await self.db.fetchone("SELECT COUNT(*) FROM profiles"))[0]

    async def delete_profiles(self):
        await self.db.execute("DELETE FROM profiles")

    async def created(self) -> int:
        return (await self.db.fetchone("SELECT created FROM totals"))[0]

    async def count_created(self):
        await self.db.execute("UPDATE totals SET created = created + 1")
