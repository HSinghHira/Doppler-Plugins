"""Which messages were reposted, and which ones staff took down.

When a message was sent is not stored: Discord's IDs hold the time.
"""

from dataclasses import astuple, dataclass, fields

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE posts (
        message_id INTEGER PRIMARY KEY,
        channel_id INTEGER NOT NULL,
        author_id INTEGER NOT NULL,
        board_id INTEGER NOT NULL,
        post_id INTEGER NOT NULL UNIQUE,
        stars INTEGER NOT NULL,
        chosen INTEGER NOT NULL,
        excerpt TEXT NOT NULL
    );
    CREATE INDEX posts_by_stars ON posts (stars DESC, message_id DESC);
    CREATE TABLE blocked (
        message_id INTEGER PRIMARY KEY,
        channel_id INTEGER NOT NULL,
        author_id INTEGER NOT NULL
    );
    CREATE TABLE state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        alive INTEGER NOT NULL
    );
    """,
)
ORDERS = {"new": "message_id DESC", "top": "stars DESC, message_id DESC"}


@dataclass(frozen=True)
class Post:
    message_id: int
    channel_id: int
    author_id: int
    board_id: int
    post_id: int
    stars: int
    chosen: bool        # Added by staff, so it does not need stars.
    excerpt: str


@dataclass(frozen=True)
class Blocked:
    message_id: int
    channel_id: int
    author_id: int


_POST = ", ".join(field.name for field in fields(Post))


def _post(row) -> Post:
    post = Post(*row)
    return Post(**{**post.__dict__, "chosen": bool(post.chosen)})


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

    async def alive(self) -> int:
        row = await self.db.fetchone("SELECT alive FROM state")
        return row[0] if row else 0

    async def save_alive(self, moment: int):
        await self.db.execute("INSERT OR REPLACE INTO state (id, alive) VALUES (1, ?)", (moment,))

    # ------------------------------------------------------------------ posts

    async def post(self, message_id: int) -> Post | None:
        row = await self.db.fetchone(f"SELECT {_POST} FROM posts WHERE message_id = ?", (message_id,))  # noqa: S608
        return _post(row) if row else None

    async def by_post(self, post_id: int) -> Post | None:
        row = await self.db.fetchone(f"SELECT {_POST} FROM posts WHERE post_id = ?", (post_id,))  # noqa: S608
        return _post(row) if row else None

    async def posts(self, order: str = "new", limit: int = -1, offset: int = 0) -> list[Post]:
        rows = await self.db.fetchall(
            f"SELECT {_POST} FROM posts ORDER BY {ORDERS[order]} LIMIT ? OFFSET ?", (limit, offset)  # noqa: S608
        )
        return [_post(row) for row in rows]

    async def save_post(self, post: Post):
        marks = ", ".join("?" * len(fields(Post)))
        await self.db.execute(f"INSERT OR REPLACE INTO posts ({_POST}) VALUES ({marks})", astuple(post))  # noqa: S608

    async def delete_post(self, message_id: int):
        await self.db.execute("DELETE FROM posts WHERE message_id = ?", (message_id,))

    async def totals(self) -> tuple[int, int, int]:
        """How many messages, stars and authors."""
        return tuple(await self.db.fetchone(
            "SELECT COUNT(*), COALESCE(SUM(stars), 0), COUNT(DISTINCT author_id) FROM posts"
        ))

    async def authors(self, limit: int) -> list[tuple[int, int, int]]:
        """Author, stars and messages, most stars first."""
        return [tuple(row) for row in await self.db.fetchall(
            "SELECT author_id, SUM(stars) AS total, COUNT(*) AS number FROM posts "
            "GROUP BY author_id ORDER BY total DESC, number, author_id LIMIT ?", (limit,),
        )]

    # ---------------------------------------------------------------- blocked

    async def blocked(self, message_id: int) -> Blocked | None:
        row = await self.db.fetchone(
            "SELECT message_id, channel_id, author_id FROM blocked WHERE message_id = ?", (message_id,)
        )
        return Blocked(*row) if row else None

    async def all_blocked(self, limit: int) -> list[Blocked]:
        """The newest messages first."""
        return [Blocked(*row) for row in await self.db.fetchall(
            "SELECT message_id, channel_id, author_id FROM blocked ORDER BY message_id DESC LIMIT ?", (limit,)
        )]

    async def block(self, post: Post):
        await self.db.execute(
            "INSERT OR REPLACE INTO blocked (message_id, channel_id, author_id) VALUES (?, ?, ?)",
            (post.message_id, post.channel_id, post.author_id),
        )

    async def unblock(self, message_id: int):
        await self.db.execute("DELETE FROM blocked WHERE message_id = ?", (message_id,))
