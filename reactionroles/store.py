"""The panels and where they are posted. Nothing about members is kept."""

import json
import time
from dataclasses import replace

from .panel import Entry, Panel

# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS panels (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        colour INTEGER NOT NULL,
        style TEXT NOT NULL,
        max_roles INTEGER NOT NULL,
        roles TEXT NOT NULL,
        channel_id INTEGER NOT NULL DEFAULT 0,
        message_id INTEGER NOT NULL DEFAULT 0
    );
    """,
    """
    ALTER TABLE panels ADD COLUMN footer TEXT NOT NULL DEFAULT '';
    ALTER TABLE panels ADD COLUMN image TEXT NOT NULL DEFAULT '';
    ALTER TABLE panels ADD COLUMN thumbnail TEXT NOT NULL DEFAULT '';
    CREATE TABLE pictures (
        name TEXT PRIMARY KEY,
        data BLOB NOT NULL,
        uploaded_at INTEGER NOT NULL
    );
    """,
)
KEEP_UNUSED_SECONDS = 24 * 3600

COLUMNS = "id, title, description, colour, style, max_roles, roles, channel_id, message_id, footer, image, thumbnail"


def _panel(row: tuple) -> Panel:
    panel_id, title, description, colour, style, limit, roles, channel_id, message_id, *look = row
    footer, image, thumbnail = look
    return Panel(
        id=panel_id, title=title, description=description, colour=colour, style=style, limit=limit,
        entries=tuple(Entry(**entry) for entry in json.loads(roles)), channel_id=channel_id, message_id=message_id,
        footer=footer, image=image, thumbnail=thumbnail,
    )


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

    async def all(self) -> list[Panel]:
        return [_panel(row) for row in await self.db.fetchall(f"SELECT {COLUMNS} FROM panels ORDER BY id")]  # noqa: S608

    async def get(self, panel_id: int) -> Panel | None:
        row = await self.db.fetchone(f"SELECT {COLUMNS} FROM panels WHERE id = ?", (panel_id,))  # noqa: S608
        return _panel(row) if row else None

    async def by_message(self, message_id: int) -> Panel | None:
        row = await self.db.fetchone(f"SELECT {COLUMNS} FROM panels WHERE message_id = ?", (message_id,))  # noqa: S608
        return _panel(row) if row else None

    async def save(self, panel: Panel) -> Panel:
        """Add the panel when its ID is 0, or replace the stored one. Returns it with its ID."""
        roles = json.dumps([entry.__dict__ for entry in panel.entries], ensure_ascii=False)
        values = (panel.title, panel.description, panel.colour, panel.style, panel.limit, roles,
                  panel.channel_id, panel.message_id, panel.footer, panel.image, panel.thumbnail)
        if panel.id:
            await self.db.execute(
                "UPDATE panels SET title = ?, description = ?, colour = ?, style = ?, max_roles = ?, roles = ?, "
                "channel_id = ?, message_id = ?, footer = ?, image = ?, thumbnail = ? WHERE id = ?", (*values, panel.id)
            )
            return panel
        panel_id = await self.db.execute(
            "INSERT INTO panels (title, description, colour, style, max_roles, roles, channel_id, message_id, "
            "footer, image, thumbnail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values
        )
        return replace(panel, id=panel_id)

    async def delete(self, panel_id: int):
        await self.db.execute("DELETE FROM panels WHERE id = ?", (panel_id,))

    async def add_picture(self, name: str, data: bytes):
        await self.db.execute(
            "INSERT OR REPLACE INTO pictures (name, data, uploaded_at) VALUES (?, ?, ?)", (name, data, int(time.time()))
        )

    async def picture(self, name: str) -> bytes | None:
        row = await self.db.fetchone("SELECT data FROM pictures WHERE name = ?", (name,))
        return row[0] if row else None

    async def forget_unused_pictures(self):
        """Not at once, because somebody may still be editing the message that a new one is for."""
        used = {name for panel in await self.all() for name in panel.uploads.values()}
        old = int(time.time()) - KEEP_UNUSED_SECONDS
        for (name,) in await self.db.fetchall("SELECT name FROM pictures WHERE uploaded_at < ?", (old,)):
            if name not in used:
                await self.db.execute("DELETE FROM pictures WHERE name = ?", (name,))

    async def count_pictures(self) -> int:
        return (await self.db.fetchone("SELECT COUNT(*) FROM pictures"))[0]
