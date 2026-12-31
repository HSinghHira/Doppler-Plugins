"""The panels and where they are posted. Nothing about members is kept."""

import json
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
)

COLUMNS = "id, title, description, colour, style, max_roles, roles, channel_id, message_id"


def _panel(row: tuple) -> Panel:
    panel_id, title, description, colour, style, limit, roles, channel_id, message_id = row
    return Panel(
        id=panel_id, title=title, description=description, colour=colour, style=style, limit=limit,
        entries=tuple(Entry(**entry) for entry in json.loads(roles)), channel_id=channel_id, message_id=message_id,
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
                  panel.channel_id, panel.message_id)
        if panel.id:
            await self.db.execute(
                "UPDATE panels SET title = ?, description = ?, colour = ?, style = ?, max_roles = ?, roles = ?, "
                "channel_id = ?, message_id = ? WHERE id = ?", (*values, panel.id)
            )
            return panel
        panel_id = await self.db.execute(
            "INSERT INTO panels (title, description, colour, style, max_roles, roles, channel_id, message_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", values
        )
        return replace(panel, id=panel_id)

    async def delete(self, panel_id: int):
        await self.db.execute("DELETE FROM panels WHERE id = ?", (panel_id,))
