"""Uploaded pictures. They are files in the plugin's data folder, and sent along with each message."""

import asyncio
import re
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
import discord

from .errors import BuilderError

MAX_SIZE = 2 * 1024 * 1024
MAX_FILES = 300
MAX_TOGETHER = 9 * 1024 * 1024      # Discord takes 10 MB in one message.
TIMEOUT = 15
SPARE = 24 * 3600                   # An upload that was not saved with a message yet may still be needed.
NAME = re.compile(r"[0-9a-f]{32}\.(png|jpg|gif|webp)")
TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
DISCORD_HOSTS = ("cdn.discordapp.com", "media.discordapp.net")


def kind_of(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def is_passing(url: str) -> bool:
    """Whether this is a file from a Discord message. Its address stops working after a day."""
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and parts.netloc in DISCORD_HOSTS and "/attachments/" in parts.path
    except ValueError:
        return False


class Pictures:
    def __init__(self, folder: Path):
        self.folder = folder

    def path(self, name: str) -> Path | None:
        """None when it does not exist. The name may come from a request."""
        path = self.folder / name
        return path if NAME.fullmatch(name) and path.is_file() else None

    async def add(self, data: bytes) -> str:
        if len(data) > MAX_SIZE:
            raise BuilderError(f"A picture can have at most {MAX_SIZE // 1024 // 1024} MB.", 413)
        if (kind := kind_of(data)) is None:
            raise BuilderError("That is not a PNG, JPG, GIF or WebP picture.")
        name = f"{uuid.uuid4().hex}.{kind}"

        def write():
            self.folder.mkdir(parents=True, exist_ok=True)
            if sum(1 for _ in self.folder.iterdir()) >= MAX_FILES:
                raise BuilderError(f"There are already {MAX_FILES} uploaded pictures. Delete messages that use some.")
            (self.folder / name).write_bytes(data)

        await asyncio.to_thread(write)
        return name

    async def read(self, name: str) -> tuple[str, bytes]:
        if (path := self.path(name)) is None:
            raise BuilderError("That picture does not exist any more.", 404)
        return TYPES[path.suffix[1:]], await asyncio.to_thread(path.read_bytes)

    def files(self, names: list[str]) -> list[discord.File]:
        """New ones for every message, because sending uses them up."""
        paths = [self.path(name) for name in names]
        if None in paths:
            raise BuilderError("An uploaded picture of this message no longer exists. Choose it again.")
        if sum(path.stat().st_size for path in paths) > MAX_TOGETHER:
            raise BuilderError("The uploaded pictures of this message are larger than Discord allows together.")
        return [discord.File(path, filename=path.name) for path in paths]

    async def tidy(self, needed: set[str]):
        """Delete uploads that no message needs, in any of its versions."""
        def clean():
            if not self.folder.is_dir():
                return
            for path in self.folder.iterdir():
                if path.name not in needed and path.stat().st_mtime < time.time() - SPARE:
                    path.unlink(missing_ok=True)

        await asyncio.to_thread(clean)

    async def fetch(self, url: str) -> str | None:
        """Keep a copy of a picture from a Discord message. None when that is not possible."""
        if not is_passing(url):      # Nothing else is ever asked, whatever somebody entered.
            return None
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as session, \
                    session.get(url, allow_redirects=False) as answer:
                if answer.status != 200:
                    return None
                data = b""
                async for piece in answer.content.iter_chunked(64 * 1024):
                    data += piece
                    if len(data) > MAX_SIZE:
                        return None
            return await self.add(data)
        except (aiohttp.ClientError, TimeoutError, OSError, ValueError, BuilderError):
            return None
