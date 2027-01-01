"""Daily rewards, the shop, purchases and the history. Wallets are Doppler's own, shared by all plugins."""

import time

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE daily (
        user_id INTEGER PRIMARY KEY,
        claimed_at INTEGER NOT NULL,
        streak INTEGER NOT NULL
    );
    CREATE TABLE items (
        role_id INTEGER PRIMARY KEY,
        price INTEGER NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        days INTEGER NOT NULL DEFAULT 0,
        places INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE purchases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        role_id INTEGER NOT NULL,
        price INTEGER NOT NULL,
        paid INTEGER NOT NULL DEFAULT 0,
        bought_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL DEFAULT 0,
        given_at INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX purchases_by_member ON purchases (user_id, role_id);
    CREATE TABLE excluded (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL
    );
    CREATE TABLE history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at INTEGER NOT NULL,
        kind TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        other_id INTEGER NOT NULL DEFAULT 0,
        amount INTEGER NOT NULL,
        note TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX history_by_time ON history (at);
    """,
)

ITEM = ("role_id", "price", "description", "days", "places")
PURCHASE = ("id", "user_id", "role_id", "price", "paid", "bought_at", "expires_at", "given_at")
ENTRY = ("id", "at", "kind", "user_id", "other_id", "amount", "note")


def _dicts(columns: tuple, rows: list[tuple]) -> list[dict]:
    return [dict(zip(columns, row, strict=True)) for row in rows]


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

    # ------------------------------------------------------------------ daily

    async def daily(self, user_id: int) -> tuple[int, int]:
        """When the last daily reward was taken, and how many days in a row."""
        row = await self.db.fetchone("SELECT claimed_at, streak FROM daily WHERE user_id = ?", (user_id,))
        return row or (0, 0)

    async def set_daily(self, user_id: int, claimed_at: int, streak: int):
        await self.db.execute(
            "INSERT OR REPLACE INTO daily (user_id, claimed_at, streak) VALUES (?, ?, ?)", (user_id, claimed_at, streak)
        )

    # ------------------------------------------------------------------- shop

    async def items(self) -> dict[int, dict]:
        """What is for sale by role ID, cheapest first."""
        rows = await self.db.fetchall(f"SELECT {', '.join(ITEM)} FROM items ORDER BY price, role_id")  # noqa: S608
        return {item["role_id"]: item for item in _dicts(ITEM, rows)}

    async def save_item(self, item: dict):
        await self.db.execute(
            f"INSERT OR REPLACE INTO items ({', '.join(ITEM)}) VALUES (?, ?, ?, ?, ?)",  # noqa: S608
            tuple(item[column] for column in ITEM),
        )

    async def remove_item(self, role_id: int):
        await self.db.execute("DELETE FROM items WHERE role_id = ?", (role_id,))

    # -------------------------------------------------------------- purchases

    async def _purchases(self, where: str = "1", values: tuple = ()) -> list[dict]:
        rows = await self.db.fetchall(
            f"SELECT {', '.join(PURCHASE)} FROM purchases WHERE {where} ORDER BY id DESC", values  # noqa: S608
        )
        return _dicts(PURCHASE, rows)

    async def purchases(self) -> list[dict]:
        """Everything that was paid for and has not ended, newest first."""
        return await self._purchases("paid = 1")

    async def purchase(self, purchase_id: int) -> dict | None:
        found = await self._purchases("id = ? AND paid = 1", (purchase_id,))
        return found[0] if found else None

    async def bought(self, user_id: int, role_id: int) -> list[dict]:
        return await self._purchases("user_id = ? AND role_id = ? AND paid = 1", (user_id, role_id))

    async def unpaid(self) -> list[dict]:
        return await self._purchases("paid = 0")

    async def holders(self, role_id: int, without: int = 0) -> int:
        """How many members have a place, including purchases that are going on right now."""
        (number,) = await self.db.fetchone(
            "SELECT COUNT(DISTINCT user_id) FROM purchases WHERE role_id = ? AND user_id != ?", (role_id, without)
        )
        return number

    async def reserve(self, user_id: int, role_id: int, price: int, bought_at: int, expires_at: int) -> int:
        return await self.db.execute(
            "INSERT INTO purchases (user_id, role_id, price, bought_at, expires_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, role_id, price, bought_at, expires_at),
        )

    async def note_paid(self, purchase_id: int):
        await self.db.execute("UPDATE purchases SET paid = 1 WHERE id = ?", (purchase_id,))

    async def note_given(self, purchase_id: int):
        await self.db.execute("UPDATE purchases SET given_at = ? WHERE id = ?", (int(time.time()), purchase_id))

    async def end(self, purchase_id: int):
        await self.db.execute("DELETE FROM purchases WHERE id = ?", (purchase_id,))

    # --------------------------------------------------------------- excluded

    async def excluded(self) -> dict[int, str]:
        return dict(await self.db.fetchall("SELECT id, kind FROM excluded ORDER BY kind, id"))

    async def exclude(self, item_id: int, kind: str):
        await self.db.execute("INSERT OR REPLACE INTO excluded (id, kind) VALUES (?, ?)", (item_id, kind))

    async def include(self, item_id: int):
        await self.db.execute("DELETE FROM excluded WHERE id = ?", (item_id,))

    # ---------------------------------------------------------------- history

    async def record(self, kind: str, user_id: int, amount: int, note: str = "", other_id: int = 0):
        await self.db.execute(
            "INSERT INTO history (at, kind, user_id, other_id, amount, note) VALUES (?, ?, ?, ?, ?, ?)",
            (int(time.time()), kind, user_id, other_id, amount, note),
        )

    async def history(self, kinds: tuple, user_id: int, offset: int, limit: int) -> tuple[int, list[dict]]:
        """How many entries fit, and some of them, newest first. 0 stands for everybody."""
        where = f"kind IN ({', '.join('?' * len(kinds))})"
        values = [*kinds]
        if user_id:
            where += " AND (user_id = ? OR other_id = ?)"
            values += [user_id, user_id]
        (total,) = await self.db.fetchone(f"SELECT COUNT(*) FROM history WHERE {where}", values)  # noqa: S608
        rows = await self.db.fetchall(
            f"SELECT {', '.join(ENTRY)} FROM history WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",  # noqa: S608
            (*values, limit, offset),
        )
        return total, _dicts(ENTRY, rows)

    async def prune_history(self, before: int):
        await self.db.execute("DELETE FROM history WHERE at < ?", (before,))
