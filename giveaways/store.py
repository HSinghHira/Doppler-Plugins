"""The giveaways, who entered and who won. Of members, only IDs and times are kept."""

import json

COLUMNS = ("id", "spec", "status", "host_id", "message", "started_at", "ends_at", "closed_at", "announce", "stale",
           "problem")
SELECT = f"SELECT {', '.join(COLUMNS)} FROM giveaways"  # noqa: S608

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE giveaways (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        spec TEXT NOT NULL,
        status TEXT NOT NULL,
        host_id INTEGER NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        started_at INTEGER NOT NULL,
        ends_at INTEGER NOT NULL,
        closed_at INTEGER,
        announce TEXT NOT NULL DEFAULT '',
        stale INTEGER NOT NULL DEFAULT 0,
        problem TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE entries (
        giveaway_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        entered_at INTEGER NOT NULL,
        PRIMARY KEY (giveaway_id, user_id)
    );
    CREATE TABLE winners (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        giveaway_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        told INTEGER NOT NULL DEFAULT 0,
        replaced INTEGER NOT NULL DEFAULT 0
    );
    """,
)


def _giveaway(row: tuple) -> dict:
    found = dict(zip(COLUMNS, row, strict=True))
    return {**found, "spec": json.loads(found["spec"]), "stale": bool(found["stale"])}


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
        """Run several statements completely or not at all."""
        try:
            await self.db.executescript(f"BEGIN;\n{script}\nCOMMIT;")
        except Exception:
            # Not executescript(), which would commit the half-finished change first.
            await self.db.execute("ROLLBACK")
            raise

    # -------------------------------------------------------------- giveaways

    async def all(self) -> list[dict]:
        return [_giveaway(row) for row in await self.db.fetchall(f"{SELECT} ORDER BY id")]

    async def waiting(self) -> list[dict]:
        """Those that the clock has to look at."""
        rows = await self.db.fetchall(f"{SELECT} WHERE status = 'open' OR announce != '' OR stale ORDER BY id")
        return [_giveaway(row) for row in rows]

    async def get(self, giveaway_id: int) -> dict | None:
        row = await self.db.fetchone(f"{SELECT} WHERE id = ?", (giveaway_id,))
        return _giveaway(row) if row else None

    async def count_open(self) -> int:
        return (await self.db.fetchone("SELECT COUNT(*) FROM giveaways WHERE status = 'open'"))[0]

    async def add(self, spec: dict, host_id: int, started_at: int, ends_at: int) -> int:
        return await self.db.execute(
            "INSERT INTO giveaways (spec, status, host_id, started_at, ends_at) VALUES (?, 'new', ?, ?, ?)",
            (json.dumps(spec), host_id, started_at, ends_at),
        )

    async def change(self, giveaway_id: int, **values):
        """Column names come from the service, never from a request."""
        if "spec" in values:
            values["spec"] = json.dumps(values["spec"])
        await self.db.execute(
            f"UPDATE giveaways SET {', '.join(f'{key} = ?' for key in values)} WHERE id = ?",  # noqa: S608
            (*values.values(), giveaway_id),
        )

    async def message_gone(self, message: str):
        await self.db.execute("UPDATE giveaways SET message = '' WHERE message = ?", (message,))

    async def drop_unposted(self):
        """What was left behind when the bot stopped in the middle of posting."""
        await self.db.execute("DELETE FROM giveaways WHERE status = 'new'")

    async def delete(self, giveaway_id: int):
        number = int(giveaway_id)
        await self._together(
            f"DELETE FROM entries WHERE giveaway_id = {number};"  # noqa: S608
            f"DELETE FROM winners WHERE giveaway_id = {number};"
            f"DELETE FROM giveaways WHERE id = {number};"
        )

    async def old(self, closed_before: int) -> list[int]:
        rows = await self.db.fetchall(
            "SELECT id FROM giveaways WHERE status != 'open' AND closed_at < ?", (closed_before,))
        return [row[0] for row in rows]

    # ---------------------------------------------------------------- entries

    async def enter(self, giveaway_id: int, user_id: int, now: int) -> bool:
        """Whether they are in. In one statement, so that nobody gets in while the winners are drawn."""
        await self.db.execute(
            "INSERT OR IGNORE INTO entries (giveaway_id, user_id, entered_at) "
            "SELECT id, ?, ? FROM giveaways WHERE id = ? AND status = 'open' AND ends_at > ?",
            (user_id, now, giveaway_id, now),
        )
        return await self.entered(giveaway_id, user_id)

    async def entered(self, giveaway_id: int, user_id: int) -> bool:
        return await self.db.fetchone(
            "SELECT 1 FROM entries WHERE giveaway_id = ? AND user_id = ?", (giveaway_id, user_id)) is not None

    async def leave(self, giveaway_id: int, user_id: int):
        await self.db.execute("DELETE FROM entries WHERE giveaway_id = ? AND user_id = ?", (giveaway_id, user_id))

    async def entries(self, giveaway_id: int) -> list[int]:
        rows = await self.db.fetchall(
            "SELECT user_id FROM entries WHERE giveaway_id = ? ORDER BY entered_at, user_id", (giveaway_id,))
        return [row[0] for row in rows]

    async def counts(self) -> dict[int, int]:
        return dict(await self.db.fetchall("SELECT giveaway_id, COUNT(*) FROM entries GROUP BY giveaway_id"))

    async def count(self, giveaway_id: int) -> int:
        return (await self.db.fetchone("SELECT COUNT(*) FROM entries WHERE giveaway_id = ?", (giveaway_id,)))[0]

    # ---------------------------------------------------------------- winners

    async def winners(self, giveaway_id: int) -> list[dict]:
        """Everybody who was ever drawn, also those who were replaced."""
        rows = await self.db.fetchall(
            "SELECT user_id, told, replaced FROM winners WHERE giveaway_id = ? ORDER BY id", (giveaway_id,))
        return [{"user_id": row[0], "told": bool(row[1]), "replaced": bool(row[2])} for row in rows]

    async def draw(self, giveaway_id: int, winners: list[int], replaced: list[int], announce: str,
                   closed_at: int | None = None):
        """Note the result of a draw. With `closed_at`, this also ends the giveaway."""
        number = int(giveaway_id)
        script = [f"UPDATE giveaways SET announce = '{announce}', stale = 1, problem = '' WHERE id = {number};"]  # noqa: S608
        if closed_at is not None:
            script.append(
                f"UPDATE giveaways SET status = 'ended', closed_at = {int(closed_at)} WHERE id = {number};")  # noqa: S608
        script += [f"UPDATE winners SET replaced = 1 WHERE giveaway_id = {number} AND user_id = {int(user_id)};"  # noqa: S608
                   for user_id in replaced]
        script += [f"INSERT INTO winners (giveaway_id, user_id) VALUES ({number}, {int(user_id)});"  # noqa: S608
                   for user_id in winners]
        await self._together("\n".join(script))

    async def told(self, giveaway_id: int):
        await self.db.execute("UPDATE winners SET told = 1 WHERE giveaway_id = ?", (giveaway_id,))
