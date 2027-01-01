"""Who invited whom, bonuses, rewards and links. Of members, only IDs, numbers and times are kept."""

from .links import Link

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE joins (
        user_id INTEGER PRIMARY KEY,
        inviter_id INTEGER,
        code TEXT NOT NULL DEFAULT '',
        joined_at INTEGER NOT NULL,
        account_age INTEGER NOT NULL,
        returned INTEGER NOT NULL DEFAULT 0,
        void INTEGER NOT NULL DEFAULT 0,
        left_at INTEGER,
        counted_at INTEGER
    );
    CREATE INDEX joins_by_inviter ON joins (inviter_id);
    CREATE TABLE bonuses (
        user_id INTEGER PRIMARY KEY,
        amount INTEGER NOT NULL
    );
    CREATE TABLE rewards (
        role_id INTEGER PRIMARY KEY,
        invites INTEGER NOT NULL
    );
    CREATE TABLE given (
        user_id INTEGER NOT NULL,
        role_id INTEGER NOT NULL,
        gone INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, role_id)
    );
    CREATE TABLE links (
        code TEXT PRIMARY KEY,
        inviter_id INTEGER,
        uses INTEGER NOT NULL,
        max_uses INTEGER NOT NULL,
        expires_at INTEGER NOT NULL
    );
    CREATE TABLE notes (
        name TEXT PRIMARY KEY,
        value INTEGER NOT NULL
    );
    """,
)

# The one place that decides what a join is worth. ?1 is whether people who
# leave later keep counting, and ?2 how old an account must be, in seconds.
STATUS = """CASE
    WHEN inviter_id IS NULL THEN 'unknown'
    WHEN void = 2 THEN 'reset'
    WHEN void THEN 'void'
    WHEN counted_at IS NOT NULL THEN CASE WHEN left_at IS NULL OR ?1 THEN 'counted' ELSE 'lost' END
    WHEN returned THEN 'returned'
    WHEN account_age < ?2 THEN 'young'
    WHEN left_at IS NOT NULL THEN 'left'
    ELSE 'waiting'
END"""
COLUMNS = ("user_id", "inviter_id", "code", "joined_at", "account_age", "left_at", "status")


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

    async def note(self, name: str, default: int = 0) -> int:
        row = await self.db.fetchone("SELECT value FROM notes WHERE name = ?", (name,))
        return row[0] if row else default

    async def set_note(self, name: str, value: int):
        await self.db.execute("INSERT OR REPLACE INTO notes (name, value) VALUES (?, ?)", (name, value))

    # ------------------------------------------------------------------ joins

    async def times(self) -> dict[int, tuple[int, int | None]]:
        """When everybody joined and left."""
        rows = await self.db.fetchall("SELECT user_id, joined_at, left_at FROM joins")
        return {row[0]: (row[1], row[2]) for row in rows}

    async def joined(self, user_id, inviter_id, code: str, joined_at: int, account_age: int, returned: bool):
        """Whoever comes back stays with their first inviter, and the days start again."""
        await self.db.execute(
            "INSERT INTO joins (user_id, inviter_id, code, joined_at, account_age, returned) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (user_id) DO UPDATE SET joined_at = excluded.joined_at, left_at = NULL",
            (user_id, inviter_id, code, joined_at, account_age, returned),
        )

    async def assign(self, user_id: int, inviter_id: int | None, joined_at: int, account_age: int):
        """Staff know who it was. The member still has to stay, with an account that is old enough."""
        await self.db.execute(
            "INSERT INTO joins (user_id, inviter_id, joined_at, account_age) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (user_id) DO UPDATE SET inviter_id = excluded.inviter_id, code = '', returned = 0, void = 0, "
            "joined_at = excluded.joined_at, left_at = NULL, counted_at = NULL",
            (user_id, inviter_id, joined_at, account_age),
        )

    async def left(self, user_id: int, left_at: int):
        await self.db.execute("UPDATE joins SET left_at = ? WHERE user_id = ?", (left_at, user_id))

    async def still_here(self, user_id: int):
        await self.db.execute("UPDATE joins SET left_at = NULL WHERE user_id = ?", (user_id,))

    async def set_void(self, user_id: int, void: bool):
        await self.db.execute("UPDATE joins SET void = ? WHERE user_id = ?", (void, user_id))

    async def ripe(self, joined_before: int, min_age: int) -> list[tuple[int, int, int]]:
        """Who has stayed long enough: member, inviter and when the member joined."""
        return await self.db.fetchall(
            f"SELECT user_id, inviter_id, joined_at FROM joins WHERE joined_at <= ?3 AND {STATUS} = 'waiting'",  # noqa: S608
            (True, min_age, joined_before),
        )

    async def count(self, user_id: int, counted_at: int):
        await self.db.execute("UPDATE joins SET counted_at = ? WHERE user_id = ?", (counted_at, user_id))

    async def statuses(self, keep: bool, min_age: int) -> list[tuple[int, str, int]]:
        """How many people with each status every inviter has."""
        return await self.db.fetchall(
            f"SELECT inviter_id, {STATUS}, COUNT(*) FROM joins WHERE inviter_id IS NOT NULL GROUP BY 1, 2",  # noqa: S608
            (keep, min_age),
        )

    async def joins(self, keep: bool, min_age: int, where: str = "1", value: int = 0, offset: int = 0,
                    limit: int = 1) -> tuple[int, list[dict]]:
        """Newest first. `where` is one of the service's own conditions, and may use ?3."""
        (total,) = await self.db.fetchone(
            f"SELECT COUNT(*) FROM joins WHERE ({where}) AND ?3 IS NOT NULL", (keep, min_age, value)  # noqa: S608
        )
        rows = await self.db.fetchall(
            f"SELECT user_id, inviter_id, code, joined_at, account_age, left_at, {STATUS} FROM joins "  # noqa: S608
            f"WHERE {where} ORDER BY joined_at DESC, user_id DESC LIMIT ?4 OFFSET ?5",
            (keep, min_age, value, limit, offset),
        )
        return total, [dict(zip(COLUMNS, row, strict=True)) for row in rows]

    async def start_over(self):
        await self.db.execute("UPDATE joins SET void = 2 WHERE inviter_id IS NOT NULL")
        await self.db.execute("DELETE FROM bonuses")

    # ---------------------------------------------------------------- bonuses

    async def bonuses(self) -> dict[int, int]:
        return dict(await self.db.fetchall("SELECT user_id, amount FROM bonuses"))

    async def set_bonus(self, user_id: int, amount: int):
        await self.db.execute("INSERT OR REPLACE INTO bonuses (user_id, amount) VALUES (?, ?)", (user_id, amount))

    async def add_bonus(self, user_id: int, amount: int, highest: int):
        await self.db.execute(
            "INSERT INTO bonuses (user_id, amount) VALUES (?1, ?2) ON CONFLICT (user_id) "
            "DO UPDATE SET amount = MAX(-?3, MIN(?3, amount + ?2))", (user_id, amount, highest),
        )

    # ---------------------------------------------------------------- rewards

    async def rewards(self) -> dict[int, int]:
        """Role ID and how many invites it takes, fewest first."""
        return dict(await self.db.fetchall("SELECT role_id, invites FROM rewards ORDER BY invites, role_id"))

    async def set_reward(self, role_id: int, invites: int):
        await self.db.execute("INSERT OR REPLACE INTO rewards (role_id, invites) VALUES (?, ?)", (role_id, invites))

    async def remove_reward(self, role_id: int):
        await self.db.execute("DELETE FROM rewards WHERE role_id = ?", (role_id,))
        await self.db.execute("DELETE FROM given WHERE role_id = ?", (role_id,))

    async def given(self) -> dict[int, dict[int, bool]]:
        """For each member the roles they were given, and whether those were lost by leaving the server."""
        found: dict[int, dict[int, bool]] = {}
        for user_id, role_id, gone in await self.db.fetchall("SELECT user_id, role_id, gone FROM given"):
            found.setdefault(user_id, {})[role_id] = bool(gone)
        return found

    async def note_given(self, user_id: int, role_id: int):
        await self.db.execute("INSERT OR REPLACE INTO given (user_id, role_id) VALUES (?, ?)", (user_id, role_id))

    async def note_taken(self, user_id: int, role_id: int):
        await self.db.execute("DELETE FROM given WHERE user_id = ? AND role_id = ?", (user_id, role_id))

    async def note_gone(self, user_id: int):
        await self.db.execute("UPDATE given SET gone = 1 WHERE user_id = ?", (user_id,))

    # ------------------------------------------------------------------ links

    async def links(self) -> dict[str, Link]:
        rows = await self.db.fetchall("SELECT code, inviter_id, uses, max_uses, expires_at FROM links")
        return {row[0]: Link(*row) for row in rows}

    async def save_links(self, links: dict[str, Link], before: dict[str, Link]):
        await self.db.executemany("DELETE FROM links WHERE code = ?", [(code,) for code in before if code not in links])
        await self.db.executemany(
            "INSERT OR REPLACE INTO links (code, inviter_id, uses, max_uses, expires_at) VALUES (?, ?, ?, ?, ?)",
            [(link.code, link.inviter_id, link.uses, link.max_uses, link.expires_at)
             for code, link in links.items() if before.get(code) != link],
        )
