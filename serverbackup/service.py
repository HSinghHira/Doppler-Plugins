"""Makes backups on time and runs restores. Commands, the page and the clock all end up here."""

import asyncio
import contextlib
import time

import discord

from .compare import CHANGED, DELETED, HOLDERS, Comparison, Reach, describe
from .errors import BackupError
from .neighbours import Neighbours
from .restore import Restore
from .snapshot import people, take
from .store import AUTO, BEFORE, MANUAL, Store, pack

TICK = 60
RETRY = 15 * 60
MAX_NAME = 80
MAX_KEPT = 50
CONNECTING = "The bot is still connecting to Discord. Try again in a moment."
RUNNING = "A restore is running. Wait until it is done, or stop it."
NEEDED = (("manage_roles", "Manage Roles"), ("manage_channels", "Manage Channels"))


def many(number: int, word: str) -> str:
    return f"{number} {word}" if number == 1 else f"{number} {word}s"


def check_name(name) -> str:
    if not isinstance(name, str):
        raise BackupError("The name must be text.")
    name = " ".join(name.split())
    if len(name) > MAX_NAME:
        raise BackupError(f"The name can have at most {MAX_NAME} characters.")
    try:
        name.encode()
    except UnicodeEncodeError:
        raise BackupError("The name contains characters that cannot be saved.") from None
    return name


class BackupService:
    def __init__(self, plugin):
        self.bot, self.settings, self.log = plugin.bot, plugin.settings, plugin.log
        self.store = Store(plugin.ctx.db)
        self.neighbours = Neighbours(plugin.bot, plugin.log)
        self.stopping = False
        self.run: Restore | None = None            # The restore that is running.
        self._run_backup = 0
        self._job: asyncio.Task | None = None
        self._lock = asyncio.Lock()                # Held while a backup is made or a restore begins.
        self._retry_at = 0.0
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._changed = asyncio.Event()
        self._task: asyncio.Task | None = None

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()
        await self.store.tidy()

    def begin(self):
        self._task = asyncio.create_task(self._clock(), name="serverbackup-background")

    async def stop(self, patience: float = 8.0):
        """Refuse new work and let running work finish before Doppler closes the database."""
        self.stopping = True
        if self.run is not None:
            self.run.stop = True
        try:
            async with asyncio.timeout(patience):
                await self._idle.wait()
                if self._job is not None:
                    await asyncio.wait([self._job])
        except TimeoutError:
            self.log.warning("Stopped while a backup or restore was still running.")
        for task in (self._task, self._job):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise BackupError("The plugin is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await work
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    def settings_changed(self):
        self._retry_at = 0.0
        self._changed.set()

    async def _clock(self):
        await self.bot.wait_until_ready()
        while not self.stopping:
            self._changed.clear()
            try:
                await self.busy(self.tick())
            except Exception:
                if not self.stopping:
                    self._retry_at = time.time() + RETRY
                    self.log.exception("The automatic backup failed.")
                    with contextlib.suppress(Exception):
                        await self.store.write("problem", "The last automatic backup failed. The details are in the "
                                                          "bot's log. It is tried again every 15 minutes.")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), TICK)

    # ------------------------------------------------------------------ setup

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None while its members are not known yet."""
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        if guild is None or not guild.chunked or getattr(guild, "unavailable", False):
            return None
        return guild

    def _connected(self) -> discord.Guild:
        if self.guild is None:
            raise BackupError(CONNECTING, 503)
        return self.guild

    async def every(self) -> int:
        """Hours between backups, or 0."""
        value = await self.settings.get("every")
        return int(value) if value in ("6", "12", "24", "168") else 0

    async def keep(self) -> int:
        return min(max(await self.settings.get("keep"), 3), 200)

    async def next_at(self) -> int | None:
        if not (hours := await self.every()):
            return None
        return int(await self.store.read("automatic_at", "0")) + hours * 3600

    # ---------------------------------------------------------------- backups

    async def tick(self):
        """Make the automatic backup when it is time."""
        due = await self.next_at()
        if due is None or max(due, self._retry_at) > time.time() or self.run is not None or self.guild is None:
            return
        async with self._lock:
            if self.run is None:
                await self._save(AUTO)
                await self.store.write("automatic_at", str(int(time.time())))
                await self.store.write("problem", "")

    async def _save(self, kind: str, name: str = "", spare: int = 0) -> dict:
        """Write down the server as it is now. Nothing is saved twice, except on request.

        `spare` is not deleted to make room.
        """
        guild, now = self._connected(), int(time.time())
        skip = await self.neighbours.passing()
        snapshot = take(guild, members=await self.settings.get("members"), skip=skip)
        digest, blob = await asyncio.to_thread(pack, snapshot)
        latest = await self.store.latest()
        if latest and latest[1] == digest and kind != MANUAL:
            await self.store.checked(latest[0]["id"], now)
            return await self.store.get(latest[0]["id"])
        if latest and kind == AUTO:
            await self._protect(latest[0], snapshot, skip)
        number = await self.store.add(now, kind, name, snapshot, digest, blob)
        await self.store.prune(await self.keep(), spare)
        return await self.store.get(number)

    async def _protect(self, previous: dict, snapshot: dict, skip):
        """Keep the last good backup after an attack, however long it takes until somebody notices."""
        saved = await self.store.data(previous["id"])
        lost = Comparison(saved, snapshot, await self.store.moved(), skip=skip).deleted
        if not previous["kept"] and (lost >= 10 or lost >= 3 and lost * 10 >= previous["roles"] + previous["channels"]):
            name = previous["name"] or f"Before {lost} channels and roles were deleted"
            await self.store.change(previous["id"], name, True)

    async def create(self, name="") -> dict:
        name = check_name(name)
        async with self._lock:
            self._check_free()
            await self._room()
            return await self._save(MANUAL, name)

    async def _room(self):
        if await self.store.count_kept() >= MAX_KEPT:
            raise BackupError(f"At most {MAX_KEPT} backups can be kept. Delete one first.")

    def _check_free(self):
        if self.run is not None:
            raise BackupError(RUNNING, 409)

    async def get(self, backup_id: int) -> dict:
        if (backup := await self.store.get(backup_id)) is None:
            raise BackupError("That backup does not exist any more.", 404)
        return backup

    async def edit(self, backup_id: int, name, kept) -> dict:
        name = check_name(name)
        if not isinstance(kept, bool):
            raise BackupError("'kept' must be true or false.")
        async with self._lock:
            if kept and not (await self.get(backup_id))["kept"]:
                await self._room()
            await self.store.change(backup_id, name, kept)
            return await self.get(backup_id)

    async def delete(self, backup_id: int):
        async with self._lock:
            await self.get(backup_id)
            if self.run is not None and self._run_backup == backup_id:
                raise BackupError(RUNNING, 409)
            await self.store.delete(backup_id)

    # -------------------------------------------------------------- comparing

    async def compare(self, backup_id: int) -> tuple[dict, Comparison]:
        backup, guild = await self.get(backup_id), self._connected()
        skip = await self.neighbours.passing()
        comparison = Comparison(
            await self.store.data(backup_id), take(guild, skip=skip), await self.store.moved(), Reach.of(guild),
            people(guild), backup["checked_at"], skip)
        return backup, comparison

    async def plan(self, backup_id: int) -> dict:
        """For the page."""
        backup, comparison = await self.compare(backup_id)
        return {
            "backup": backup, "added": [one["name"] for one in comparison.added][:100],
            "added_count": len(comparison.added),
            "items": [describe(item, comparison.saved_channels) for item in comparison.items],
            "to_check": self.neighbours.to_check(),
        }

    def trouble(self, guild) -> list[str]:
        permissions, found = guild.me.guild_permissions, []
        if lacking := [name for key, name in NEEDED if not getattr(permissions, key)]:
            found.append(f"To restore, the bot needs {' and '.join(lacking)} in Server Settings > Roles. "
                         "Backups work without.")
        elif not permissions.administrator:
            found.append("Without Administrator, Discord only lets the bot restore permissions that it has itself. "
                         "What that leaves out is shown before you restore.")
        above = [role for role in guild.roles if role > guild.me.top_role]
        if above:
            one = len(above) == 1
            found.append(f"{many(len(above), 'role')} {'is' if one else 'are'} above the bot's own, so the bot cannot "
                         f"change {'it' if one else 'them'} or give {'it' if one else 'them'} to members. Drag the "
                         "bot's role to the top in Server Settings > Roles.")
        return found

    async def overview(self) -> dict:
        guild, last = self.guild, await self.store.last_restore()
        backups = await self.store.all()
        result = {
            "connected": guild is not None, "backups": backups,
            "every": await self.every(), "next_at": await self.next_at(), "keep": await self.keep(),
            "problem": await self.store.read("problem"), "trouble": self.trouble(guild) if guild else [],
            "running": self.progress(), "last": last if last and last["status"] != "running" else None,
            "outdated": [], "limits": {"name": MAX_NAME, "kept": MAX_KEPT},
        }
        if guild is not None and self.run is None:
            result["outdated"] = [f"{one['plugin']}: {one['label']}"
                                  for one in await self.neighbours.outdated(await self._replaced(guild))]
        return result

    # -------------------------------------------------------------- restoring

    def progress(self) -> dict | None:
        if self.run is None:
            return None
        return {"backup_id": self._run_backup, "done": self.run.done, "total": self.run.total,
                "doing": self.run.doing, "stopping": self.run.stop}

    async def _replaced(self, guild) -> dict[int, int]:
        """Old IDs that are gone, with new ones that exist."""
        def exists(number):
            return guild.get_channel(number) is not None or guild.get_role(number) is not None

        made = {one.id for one in self.run.made.values()} if self.run else set()
        return {old: new for old, new in (await self.store.moved()).items()
                if not exists(old) and (new in made or exists(new))}

    async def repoint(self) -> list[str]:
        self._check_free()
        return await self.neighbours.repoint(await self._replaced(self._connected()))

    async def restore(self, backup_id: int, keys: list[str] | None, by: str, *, settings: bool = True) -> int:
        """Begin in the background. Without `keys`, everything that was deleted. Returns the number of steps."""
        async with self._lock:
            self._check_free()
            guild = self._connected()
            permissions = guild.me.guild_permissions
            if lacking := [name for key, name in NEEDED if not getattr(permissions, key)]:
                raise BackupError(f"The bot needs {' and '.join(lacking)} in Server Settings > Roles.", 403)
            _, comparison = await self.compare(backup_id)
            wanted = None if keys is None else set(keys)
            items = [item for item in comparison.items if not item.blocked
                     and (item.selected if wanted is None else item.key in wanted)]
            # A deleted role can only be given back together with the role itself.
            roles = {item.saved["id"] for item in items if item.type != HOLDERS}
            items = [item for item in items if item.type != HOLDERS or item.state == CHANGED
                     or item.saved["id"] in roles]
            if not items:
                raise BackupError("There is nothing to restore. Compare again to see how the server is now.", 409)
            # So that what is changed now can be looked up, and put back.
            await self._save(BEFORE, "Before a restore", spare=backup_id)
            restore_id = await self.store.begin(backup_id, int(time.time()))
            self.run = Restore(guild, comparison, items, self.store.move, f"Server Backup, started by {by}"[:400])
            self._run_backup = backup_id
            self._job = asyncio.create_task(self._work(self.run, restore_id, settings), name="serverbackup-restore")
            return self.run.total

    async def _work(self, run: Restore, restore_id: int, settings: bool):
        status = "interrupted"
        try:
            finished = await run.run()
            status = "done" if finished else "stopped"
            if settings and not self.stopping:
                run.doing = "Settings of other plugins"
                run.report["settings"] = await self.neighbours.repoint(await self._replaced(run.guild))
        except Exception:
            self.log.exception("A restore failed.")
            run.note("Something went wrong. The details are in the bot's log.", failed=True)
        try:
            kinds = [item for item in run.items if item.state == DELETED and item.type != HOLDERS]
            run.report["to_check"] = self.neighbours.to_check() if kinds else []
            await self.store.finish(restore_id, int(time.time()), status, run.report)
        except Exception:
            self.log.exception("The result of a restore could not be saved.")
        finally:
            self.run = None

    def cancel(self):
        if self.run is None:
            raise BackupError("No restore is running.", 409)
        self.run.stop = True
