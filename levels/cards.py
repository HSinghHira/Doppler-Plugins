"""The saved designs, the operator's own backgrounds, and the finished pictures."""

import asyncio
import secrets
from collections import OrderedDict

import aiohttp
import discord

from . import card, design, font, png
from .errors import LevelsError
from .messages import values

MAX_UPLOADS = 12
MAX_NAME = 60
# Shown when Discord does not hand out somebody's picture.
NO_PICTURE = (1, 1, bytes((0x4F, 0x46, 0xE5)))


class Recent(OrderedDict):
    """Keeps the last few things that were expensive to get."""

    def __init__(self, amount: int):
        super().__init__()
        self.amount = amount

    def put(self, key, value):
        self[key] = value
        self.move_to_end(key)
        while len(self) > self.amount:
            self.popitem(last=False)
        return value


class Cards:
    def __init__(self, store, folder, log):
        self.store, self.folder, self.log = store, folder / "backgrounds", log
        self._pictures = Recent(16)
        self._uploads = Recent(2)
        self._thumbnails: dict[str, bytes] = {}
        self._samples: dict[str, bytes] | None = None
        # Drawing keeps one core busy, so it is done one card at a time.
        self._drawing = asyncio.Lock()
        self._library = asyncio.Lock()

    # ---------------------------------------------------------------- designs

    async def designs(self) -> dict[str, dict]:
        saved = {
            kind: chosen if width == design.WIDTH else design.shrink(chosen)
            for kind, (width, chosen) in (await self.store.designs()).items()
        }
        return {kind: saved.get(kind) or design.default(kind) for kind in design.KINDS}

    async def check(self, raw) -> dict:
        uploads = {row["id"] for row in await self.store.backgrounds()}
        try:
            return design.clean(raw, card.SAMPLES, font.FONTS, uploads)
        except design.DesignError as error:
            raise LevelsError(str(error)) from None

    async def save(self, kind: str, raw) -> dict:
        async with self._library:  # So that the background is not deleted meanwhile.
            checked = await self.check(raw)
            await self.store.save_design(kind, checked, design.WIDTH)
        return checked

    # ------------------------------------------------------------ backgrounds

    def _path(self, upload: str):
        return self.folder / f"{upload}.png"

    async def _upload(self, upload: str) -> bytes | None:
        if upload in self._uploads:
            return self._uploads[upload]
        try:
            data = await asyncio.to_thread(self._path(upload).read_bytes)
            picture = await asyncio.to_thread(png.decode, data)
            if picture[:2] != (design.WIDTH, design.HEIGHT):  # Uploaded when cards were larger.
                picture = (design.WIDTH, design.HEIGHT, await asyncio.to_thread(card.cover, picture))
        except (OSError, png.ImageError):
            self.log.warning("A background picture of a card is missing. A plain colour is used instead.")
            return None
        return self._uploads.put(upload, picture[2])

    async def backgrounds(self) -> list[dict]:
        """The operator's own pictures, with small versions."""
        found = []
        for row in await self.store.backgrounds():
            if row["id"] not in self._thumbnails:
                pixels = await self._upload(row["id"])
                if pixels is None:
                    continue
                self._thumbnails[row["id"]] = await asyncio.to_thread(card.thumbnail, pixels)
            found.append({**row, "thumbnail": self._thumbnails[row["id"]]})
        return found

    async def samples(self) -> dict[str, bytes]:
        if self._samples is None:
            self._samples = {
                name: await asyncio.to_thread(lambda name=name: card.thumbnail(card.sample_background(name)))
                for name in card.SAMPLES
            }
        return self._samples

    async def add_background(self, name: str, data: bytes) -> str:
        def prepare() -> bytes:
            if png.size(data) != (design.WIDTH, design.HEIGHT):
                raise png.ImageError(f"The picture must be {design.WIDTH} by {design.HEIGHT} pixels.")
            # Written anew, so that nothing but the picture itself is kept.
            return png.encode(design.WIDTH, design.HEIGHT, png.decode(data)[2])

        def write(path, content: bytes):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)

        async with self._library:
            if len(await self.store.backgrounds()) >= MAX_UPLOADS:
                raise LevelsError(f"There are already {MAX_UPLOADS} pictures. Delete one first.")
            try:
                content = await asyncio.to_thread(prepare)
            except png.ImageError as error:
                raise LevelsError(str(error)) from None
            upload = secrets.token_hex(8)
            try:
                await asyncio.to_thread(write, self._path(upload), content)
            except OSError as error:
                self.log.error("A background picture could not be saved.", exc_info=error)
                raise LevelsError("The picture could not be saved. The details are in the bot's log.") from error
            await self.store.add_background(upload, " ".join(name.split())[:MAX_NAME] or "Picture")
        return upload

    async def remove_background(self, upload: str):
        async with self._library:
            if upload not in {row["id"] for row in await self.store.backgrounds()}:
                raise LevelsError("That picture no longer exists.")
            for kind, (_, saved) in (await self.store.designs()).items():
                if saved["background"]["kind"] == "upload" and saved["background"]["upload"] == upload:
                    raise LevelsError(
                        f"The saved {design.KINDS[kind]} uses this picture. Choose another background first."
                    )
            await self.store.remove_background(upload)
            self._uploads.pop(upload, None)
            self._thumbnails.pop(upload, None)
            await asyncio.to_thread(self._path(upload).unlink, missing_ok=True)

    # ---------------------------------------------------------------- drawing

    async def _picture(self, member) -> tuple[int, int, bytes]:
        try:
            asset = member.display_avatar.replace(size=256, format="png")
            if asset.url in self._pictures:
                return self._pictures[asset.url]
            data = await asyncio.wait_for(asset.read(), 10)
            return self._pictures.put(asset.url, await asyncio.to_thread(png.decode, data))
        except (discord.DiscordException, aiohttp.ClientError, TimeoutError, png.ImageError) as error:
            self.log.warning("The profile picture of member %s could not be used: %s", member.id, type(error).__name__)
            return NO_PICTURE

    async def _draw(self, chosen: dict, known: dict, picture, share: float) -> bytes:
        back = chosen["background"]
        upload = await self._upload(back["upload"]) if back["kind"] == "upload" else None
        async with self._drawing:
            return await asyncio.to_thread(card.render, chosen, known, picture, share, upload)

    @staticmethod
    def _known(name: str, username: str, server: str, standing: dict) -> dict:
        # Usernames only have plain letters, so they can always be drawn.
        shown = name if font.drawable(name) else username
        return values(shown, username, server, standing["xp"], standing["rank"], standing["messages"])

    async def for_member(self, kind: str, member, standing: dict) -> bytes:
        chosen = (await self.designs())[kind]
        picture = await self._picture(member) if chosen["avatar"]["show"] else NO_PICTURE
        known = self._known(member.display_name, member.name, member.guild.name, standing)
        return await self._draw(chosen, known, picture, card.share(standing["xp"]))

    async def preview(
        self, raw, guild, member=None, standing: dict | None = None, sample: str = "mika", name: str = ""
    ) -> tuple[bytes, str, dict]:
        """A picture of a design that need not be saved, the characters it leaves out, and the filled-in values."""
        chosen = await self.check(raw)
        if member is not None:
            shown, username, picture = member.display_name, member.name, await self._picture(member)
        else:
            shown, username, picture = card.PEOPLE[sample], sample, card.sample_avatar(sample)
            standing = card.STANDINGS[sample]
        known = self._known(name or shown, username, guild.name if guild else "Your server", standing)
        return await self._draw(chosen, known, picture, card.share(standing["xp"])), card.undrawable(chosen, known), \
            known
