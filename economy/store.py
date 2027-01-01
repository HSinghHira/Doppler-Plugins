"""Everything Economy remembers. Wallets are only here where Doppler has none of its own."""

import json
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
    """
    CREATE TABLE bank (
        user_id INTEGER PRIMARY KEY,
        balance INTEGER NOT NULL
    );
    CREATE TABLE pending (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        amount INTEGER NOT NULL,
        item_id INTEGER NOT NULL DEFAULT 0,
        number INTEGER NOT NULL DEFAULT 0,
        from_stock INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE goods (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        icon TEXT NOT NULL,
        description TEXT NOT NULL,
        price INTEGER NOT NULL,
        sell_price INTEGER NOT NULL,
        stock INTEGER NOT NULL,
        most INTEGER NOT NULL,
        listed INTEGER NOT NULL,
        instant INTEGER NOT NULL,
        tradable INTEGER NOT NULL,
        reusable INTEGER NOT NULL,
        use_wait INTEGER NOT NULL,
        need_role_id INTEGER NOT NULL,
        reply TEXT NOT NULL,
        effects TEXT NOT NULL
    );
    CREATE TABLE inventory (
        user_id INTEGER NOT NULL,
        item_id INTEGER NOT NULL,
        number INTEGER NOT NULL,
        used_at INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, item_id)
    );
    CREATE TABLE requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        item_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        note TEXT NOT NULL,
        at INTEGER NOT NULL,
        done_at INTEGER NOT NULL DEFAULT 0,
        channel_id INTEGER NOT NULL DEFAULT 0,
        message_id INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE activities (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT NOT NULL,
        name TEXT NOT NULL,
        active INTEGER NOT NULL,
        wait INTEGER NOT NULL,
        low INTEGER NOT NULL,
        high INTEGER NOT NULL,
        fail INTEGER NOT NULL,
        fine_low INTEGER NOT NULL,
        fine_high INTEGER NOT NULL,
        fine_percent INTEGER NOT NULL,
        defaults INTEGER NOT NULL,
        wins TEXT NOT NULL,
        losses TEXT NOT NULL
    );
    INSERT INTO activities VALUES (1, 'work', 'Work', 1, 60, 50, 150, 0, 0, 0, 0, 1, '[]', '[]');
    INSERT INTO activities VALUES (2, 'crime', 'Crime', 0, 240, 150, 400, 50, 10, 25, 1, 1, '[]', '[]');
    CREATE TABLE did (
        user_id INTEGER NOT NULL,
        what TEXT NOT NULL,
        at INTEGER NOT NULL,
        PRIMARY KEY (user_id, what)
    );
    CREATE TABLE incomes (
        role_id INTEGER PRIMARY KEY,
        amount INTEGER NOT NULL,
        hours INTEGER NOT NULL
    );
    CREATE TABLE boosts (
        role_id INTEGER PRIMARY KEY,
        percent INTEGER NOT NULL
    );
    CREATE TABLE effects (
        user_id INTEGER NOT NULL,
        kind TEXT NOT NULL,
        value INTEGER NOT NULL,
        until INTEGER NOT NULL,
        PRIMARY KEY (user_id, kind)
    );
    CREATE TABLE flows (
        day INTEGER NOT NULL,
        kind TEXT NOT NULL,
        plus INTEGER NOT NULL,
        minus INTEGER NOT NULL,
        PRIMARY KEY (day, kind)
    );
    CREATE TABLE started (user_id INTEGER PRIMARY KEY);
    CREATE TABLE marks (
        name TEXT PRIMARY KEY,
        value INTEGER NOT NULL
    );
    """,
    """
    CREATE TABLE wallets (
        user_id INTEGER PRIMARY KEY,
        balance INTEGER NOT NULL
    );
    """,
)

ITEM = ("role_id", "price", "description", "days", "places")
PURCHASE = ("id", "user_id", "role_id", "price", "paid", "bought_at", "expires_at", "given_at")
GOOD = ("id", "name", "icon", "description", "price", "sell_price", "stock", "most", "listed", "instant", "tradable",
        "reusable", "use_wait", "need_role_id", "reply", "effects")
FLAGS = ("listed", "instant", "tradable", "reusable")
ACTIVITY = ("id", "key", "name", "active", "wait", "low", "high", "fail", "fine_low", "fine_high", "fine_percent",
            "defaults", "wins", "losses")
REQUEST = ("id", "user_id", "item_id", "name", "note", "at", "done_at", "channel_id", "message_id")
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

    async def atomic(self, *steps: tuple):
        """Several changes, or none of them. Each step is a statement and its values, which must be numbers."""
        lines = []
        for statement, *values in steps:
            for value in values:
                statement = statement.replace("?", str(int(value)), 1)
            lines.append(statement + ";")
        try:
            await self.db.executescript("BEGIN;\n" + "\n".join(lines) + "\nCOMMIT;")
        except Exception:
            await self.db.execute("ROLLBACK")
            raise

    async def _save(self, table: str, columns: tuple, row: dict) -> int:
        """Add a row, or replace the one with this ID."""
        row_id = row.get("id")
        if row_id:
            changes = ", ".join(f"{column} = ?" for column in columns[1:])
            values = (*(row[column] for column in columns[1:]), row_id)
            await self.db.execute(f"UPDATE {table} SET {changes} WHERE id = ?", values)  # noqa: S608
            return row_id
        places = ", ".join("?" * (len(columns) - 1))
        return await self.db.execute(
            f"INSERT INTO {table} ({', '.join(columns[1:])}) VALUES ({places})",  # noqa: S608
            tuple(row[column] for column in columns[1:]),
        )

    # ---------------------------------------------------------------- wallets

    async def left_wallets(self) -> list[tuple[int, int]]:
        return await self.db.fetchall("SELECT user_id, balance FROM wallets")

    async def take_wallet(self, user_id: int, balance: int) -> int:
        """Its coins are on the way until the note with this ID is gone."""
        await self.atomic(
            ("INSERT INTO pending (user_id, amount) VALUES (?, ?)", user_id, balance),
            ("DELETE FROM wallets WHERE user_id = ?", user_id),
        )
        (note,) = await self.db.fetchone("SELECT MAX(id) FROM pending")
        return note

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

    async def history_after(self, entry_id: int, limit: int) -> list[dict]:
        rows = await self.db.fetchall(
            f"SELECT {', '.join(ENTRY)} FROM history WHERE id > ? ORDER BY id LIMIT ?", (entry_id, limit)  # noqa: S608
        )
        return _dicts(ENTRY, rows)

    async def last_entry(self) -> int:
        (number,) = await self.db.fetchone("SELECT COALESCE(MAX(id), 0) FROM history")
        return number

    async def prune(self, before: int):
        """Forget what is too old to matter."""
        await self.db.execute("DELETE FROM history WHERE at < ?", (before,))
        await self.db.execute("DELETE FROM requests WHERE done_at > 0 AND done_at < ?", (before,))
        await self.db.execute("DELETE FROM flows WHERE day < ?", (before // 86_400,))
        await self.db.execute("DELETE FROM effects WHERE until < ?", (int(time.time()),))

    # ------------------------------------------------------------------- bank

    async def banked(self, user_id: int) -> int:
        row = await self.db.fetchone("SELECT balance FROM bank WHERE user_id = ?", (user_id,))
        return row[0] if row else 0

    async def bank(self) -> dict[int, int]:
        return dict(await self.db.fetchall("SELECT user_id, balance FROM bank WHERE balance > 0"))

    async def empty_bank(self):
        await self.db.execute("DELETE FROM bank")

    # ------------------------------------------------- changes of two databases

    async def begin(self, user_id: int, amount: int, item_id: int = 0, number: int = 0) -> int:
        """Note coins that are about to move between a wallet and this database."""
        return await self.db.execute(
            "INSERT INTO pending (user_id, amount, item_id, number) VALUES (?, ?, ?, ?)",
            (user_id, amount, item_id, number),
        )

    async def pending(self) -> list[dict]:
        columns = ("id", "user_id", "amount", "item_id", "number", "from_stock")
        return _dicts(columns, await self.db.fetchall(f"SELECT {', '.join(columns)} FROM pending"))  # noqa: S608

    # ------------------------------------------------------------------ items

    async def goods(self) -> dict[int, dict]:
        rows = await self.db.fetchall(f"SELECT {', '.join(GOOD)} FROM goods ORDER BY price, name, id")  # noqa: S608
        goods = {good["id"]: good for good in _dicts(GOOD, rows)}
        for good in goods.values():
            good["effects"] = json.loads(good["effects"])
            good.update({flag: bool(good[flag]) for flag in FLAGS})
        return goods

    async def save_good(self, good: dict) -> int:
        return await self._save("goods", GOOD, {**good, "effects": json.dumps(good["effects"])})

    async def remove_good(self, item_id: int):
        await self.atomic(
            ("DELETE FROM goods WHERE id = ?", item_id), ("DELETE FROM inventory WHERE item_id = ?", item_id)
        )

    async def inventory(self, user_id: int) -> dict[int, int]:
        return dict(await self.db.fetchall(
            "SELECT item_id, number FROM inventory WHERE user_id = ? AND number > 0", (user_id,)
        ))

    async def owned(self, user_id: int, item_id: int) -> tuple[int, int]:
        """How many a member has, and when they last used one."""
        row = await self.db.fetchone(
            "SELECT number, used_at FROM inventory WHERE user_id = ? AND item_id = ?", (user_id, item_id)
        )
        return row or (0, 0)

    async def owners(self, item_id: int) -> list[tuple[int, int]]:
        return await self.db.fetchall(
            "SELECT user_id, number FROM inventory WHERE item_id = ? AND number > 0 ORDER BY number DESC, user_id",
            (item_id,),
        )

    async def owner_counts(self) -> dict[int, int]:
        return dict(await self.db.fetchall(
            "SELECT item_id, COUNT(*) FROM inventory WHERE number > 0 GROUP BY item_id"
        ))

    async def empty_inventories(self):
        await self.db.execute("DELETE FROM inventory")

    # --------------------------------------------------------------- requests

    async def add_request(self, user_id: int, item_id: int, name: str, note: str) -> int:
        return await self.db.execute(
            "INSERT INTO requests (user_id, item_id, name, note, at) VALUES (?, ?, ?, ?, ?)",
            (user_id, item_id, name, note, int(time.time())),
        )

    async def request(self, request_id: int) -> dict | None:
        rows = await self.db.fetchall(
            f"SELECT {', '.join(REQUEST)} FROM requests WHERE id = ?", (request_id,)  # noqa: S608
        )
        return _dicts(REQUEST, rows)[0] if rows else None

    async def requests(self, done: bool, offset: int, limit: int) -> tuple[int, list[dict]]:
        """Open ones with the oldest first, finished ones with the newest first."""
        where, order = ("done_at > 0", "done_at DESC") if done else ("done_at = 0", "id")
        (total,) = await self.db.fetchone(f"SELECT COUNT(*) FROM requests WHERE {where}")  # noqa: S608
        rows = await self.db.fetchall(
            f"SELECT {', '.join(REQUEST)} FROM requests WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",  # noqa: S608
            (limit, offset),
        )
        return total, _dicts(REQUEST, rows)

    async def note_posted(self, request_id: int, channel_id: int, message_id: int):
        await self.db.execute(
            "UPDATE requests SET channel_id = ?, message_id = ? WHERE id = ?", (channel_id, message_id, request_id)
        )

    async def close_request(self, request_id: int):
        await self.db.execute("UPDATE requests SET done_at = ? WHERE id = ?", (int(time.time()), request_id))

    # ---------------------------------------------------------------- earning

    async def activities(self) -> dict[int, dict]:
        rows = await self.db.fetchall(f"SELECT {', '.join(ACTIVITY)} FROM activities ORDER BY id")  # noqa: S608
        found = {row["id"]: row for row in _dicts(ACTIVITY, rows)}
        for row in found.values():
            row.update({key: bool(row[key]) for key in ("active", "fine_percent", "defaults")})
            row.update({key: json.loads(row[key]) for key in ("wins", "losses")})
        return found

    async def save_activity(self, activity: dict) -> int:
        texts = {key: json.dumps(activity[key]) for key in ("wins", "losses")}
        return await self._save("activities", ACTIVITY, {**activity, **texts})

    async def remove_activity(self, activity_id: int):
        await self.db.execute("DELETE FROM activities WHERE id = ?", (activity_id,))
        await self.db.execute("DELETE FROM did WHERE what = ?", (f"activity:{activity_id}",))

    async def did(self, user_id: int, what: str) -> int:
        """When a member last did something, or 0."""
        row = await self.db.fetchone("SELECT at FROM did WHERE user_id = ? AND what = ?", (user_id, what))
        return row[0] if row else 0

    async def all_who_did(self, what: str) -> dict[int, int]:
        return dict(await self.db.fetchall("SELECT user_id, at FROM did WHERE what = ?", (what,)))

    async def note_did(self, user_id: int, what: str, at: int):
        await self.db.execute("INSERT OR REPLACE INTO did (user_id, what, at) VALUES (?, ?, ?)", (user_id, what, at))

    async def incomes(self) -> dict[int, dict]:
        rows = await self.db.fetchall("SELECT role_id, amount, hours FROM incomes ORDER BY amount DESC, role_id")
        return {row[0]: {"amount": row[1], "hours": row[2]} for row in rows}

    async def set_income(self, role_id: int, amount: int, hours: int):
        await self.db.execute(
            "INSERT OR REPLACE INTO incomes (role_id, amount, hours) VALUES (?, ?, ?)", (role_id, amount, hours)
        )

    async def boosts(self) -> dict[int, int]:
        return dict(await self.db.fetchall("SELECT role_id, percent FROM boosts ORDER BY percent DESC, role_id"))

    async def set_boost(self, role_id: int, percent: int):
        await self.db.execute("INSERT OR REPLACE INTO boosts (role_id, percent) VALUES (?, ?)", (role_id, percent))

    async def remove_role(self, table: str, role_id: int):
        if table not in ("incomes", "boosts"):
            raise ValueError(table)
        await self.db.execute(f"DELETE FROM {table} WHERE role_id = ?", (role_id,))  # noqa: S608

    async def effect(self, user_id: int, kind: str) -> tuple[int, int]:
        """The value of something that still lasts and its end, or zeros."""
        row = await self.db.fetchone(
            "SELECT value, until FROM effects WHERE user_id = ? AND kind = ? AND until > ?",
            (user_id, kind, int(time.time())),
        )
        return row or (0, 0)

    async def set_effect(self, user_id: int, kind: str, value: int, until: int):
        await self.db.execute(
            "INSERT OR REPLACE INTO effects (user_id, kind, value, until) VALUES (?, ?, ?, ?)",
            (user_id, kind, value, until),
        )

    # ------------------------------------------------------------- statistics

    async def count_flow(self, kind: str, amount: int):
        """Coins that came into being or disappeared."""
        await self.db.execute(
            "INSERT INTO flows (day, kind, plus, minus) VALUES (?, ?, ?, ?) ON CONFLICT (day, kind) "
            "DO UPDATE SET plus = plus + excluded.plus, minus = minus + excluded.minus",
            (int(time.time()) // 86_400, kind, max(0, amount), max(0, -amount)),
        )

    async def flows(self, days: int) -> dict[str, tuple[int, int]]:
        rows = await self.db.fetchall(
            "SELECT kind, SUM(plus), SUM(minus) FROM flows WHERE day > ? GROUP BY kind",
            (int(time.time()) // 86_400 - days,),
        )
        return {kind: (plus, minus) for kind, plus, minus in rows}

    async def started(self) -> set[int]:
        return {row[0] for row in await self.db.fetchall("SELECT user_id FROM started")}

    async def note_started(self, user_id: int):
        await self.db.execute("INSERT OR IGNORE INTO started (user_id) VALUES (?)", (user_id,))

    async def mark(self, name: str) -> int:
        row = await self.db.fetchone("SELECT value FROM marks WHERE name = ?", (name,))
        return row[0] if row else 0

    async def set_mark(self, name: str, value: int):
        await self.db.execute("INSERT OR REPLACE INTO marks (name, value) VALUES (?, ?)", (name, value))
