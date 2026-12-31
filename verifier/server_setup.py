"""One-click setup: the role, the channel, existing members, and only then hiding the rest.

Every permission that changes is written down first, so that undo can put it
back and a setup that was cut short leaves nothing unexplained. Only View
Channel is ever touched, and undo leaves alone what somebody changed since.
"""

import asyncio
import hashlib
import json
from contextlib import contextmanager

import discord

from .errors import VerifierError

ROLE_NAME = "Verified"
CHANNEL_NAME = "verify"
NEEDED = (
    ("manage_roles", "Manage Roles"),
    ("manage_channels", "Manage Channels"),
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("embed_links", "Embed Links"),
    ("read_message_history", "Read Message History"),
)
REASON = "Verifier setup"
UNDO_REASON = "Undoing the Verifier setup"


@contextmanager
def explain(action: str):
    try:
        yield
    except discord.Forbidden as error:
        raise VerifierError(
            f"Discord did not allow me to {action}. Check my permissions and that my role is high enough.", 409
        ) from error
    except discord.HTTPException as error:
        raise VerifierError(f"Discord could not {action} right now. Try again in a moment.", 502) from error


def is_category(channel) -> bool:
    return isinstance(channel, discord.CategoryChannel)


def label(channel) -> str:
    return f"{channel.name} (category)" if is_category(channel) else f"#{channel.name}"


def ordered(guild) -> list:
    """Every channel but the categories, in the order Discord shows them."""
    return [channel for _, channels in guild.by_category() for channel in channels if not is_category(channel)]


def view_of(channel, role) -> bool | None:
    """What a channel says about seeing it: allowed, denied, or nothing."""
    return channel.overwrites_for(role).view_channel


async def set_view(channel, role, value: bool | None, reason: str):
    """Change View Channel for a role in one channel, and nothing else there."""
    # SQLite returns 1 for True, which discord.py silently takes for "no rule".
    value = None if value is None else bool(value)
    overwrite = channel.overwrites_for(role)
    overwrite.view_channel = value
    empty = overwrite.is_empty()
    try:
        await channel.set_permissions(role, overwrite=None if empty else overwrite, reason=reason)
    except discord.NotFound:
        if not empty:
            raise
        # Already gone, for example because the category passed its change on.


async def set_base(role, value: bool, reason: str):
    permissions = role.permissions
    permissions.view_channel = value
    await role.edit(permissions=permissions, reason=reason)


def step(text: str, items=()) -> dict:
    return {"text": text, "items": list(items)}


class ServerSetup:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.task: asyncio.Task | None = None
        self.progress = self._progress(None, False)

    @staticmethod
    def _progress(kind: str | None, running: bool) -> dict:
        return {"kind": kind, "running": running, "text": "", "done": 0, "total": 0, "error": None, "notes": []}

    @property
    def running(self) -> bool:
        return self.progress["running"]

    # --------------------------------------------------------------- planning

    async def plan(self, keep: list[int] | None = None) -> dict:
        """Everything setup would do now. Nothing is changed."""
        guild = self.service._require_guild()
        everyone, me = guild.default_role, guild.me
        role_id = (await self.service.config())["verified_role_id"]
        role = guild.get_role(role_id) if role_id else None
        stored = await self.store.panel()
        panel_channel = guild.get_channel(stored["channel_id"]) if stored["message_id"] else None

        channels = ordered(guild)
        visible = [c for c in channels if c.permissions_for(everyone).view_channel]
        if keep is None:
            keep = [guild.rules_channel.id] if guild.rules_channel else []
        kept = {channel.id for channel in visible if channel.id in keep}
        if panel_channel is not None:
            kept.add(panel_channel.id)

        changes, touched = self._changes(guild, role, channels, kept)
        hidden = [channel for channel in visible if channel.id not in kept]
        members = await self.service._existing(guild, role.id if role else 0)
        bots = [m for m in guild.members if m.bot and (role is None or role not in m.roles)]
        blockers = self._blockers(guild, role, role_id, me, touched)

        name = role.name if role else ROLE_NAME
        steps = []
        if role is None:
            steps.append(step(f"Create the role @{name}."))
        if panel_channel is None:
            steps.append(step(f"Create the channel #{CHANNEL_NAME}, where everyone can read but not write, "
                              "and post the panel there."))
        if members or bots:
            who = [f"{len(members)} existing member{'' if len(members) == 1 else 's'}"] if members else []
            who += [f"{len(bots)} bot{'' if len(bots) == 1 else 's'}"] if bots else []
            steps.append(step(f"Give @{name} to {' and '.join(who)}. If this fails for anyone, setup stops here."))
        if changes:
            open_ones = [label(c) for c in channels if c.id in kept]
            if open_ones:
                steps.append(step("Keep these channels visible to everyone:", open_ones))
            if hidden:
                steps.append(step("Hide these channels from unverified members:", map(label, hidden)))
            if any(change["kind"] == "base" and change["target"] == everyone.id for change in changes):
                steps.append(step(f"Take View Channel from @everyone in the server's role settings and give it to "
                                  f"@{name}. Channels made later are then hidden as well."))
            categories = [c for c in guild.categories if any(change["channel"] == c.id for change in changes)]
            if categories:
                steps.append(step("Remove View Channel for @everyone from these categories:",
                                  (category.name for category in categories)))

        left_out = sum(
            not m.bot and (role is None or role not in m.roles) for m in guild.members
        ) - len(members)
        fingerprint = json.dumps([role_id if role else 0, panel_channel.id if panel_channel else 0,
                                  sorted(kept), changes])
        return {
            "blockers": blockers,
            "steps": steps,
            "unverified": left_out,
            "channels": [
                {
                    "id": str(channel.id), "name": channel.name,
                    "category": channel.category.name if channel.category else "",
                    "keep": channel.id in kept,
                    "fixed": panel_channel is not None and channel.id == panel_channel.id,
                }
                for channel in visible
            ],
            "plan": hashlib.sha256(fingerprint.encode()).hexdigest(),
            "changes": changes,
        }

    @staticmethod
    def _changes(guild, role, channels, kept: set[int]) -> tuple[list[dict], list]:
        """The permission changes in the order they are made. The target 0 is the verified role."""
        everyone = guild.default_role
        changes, touched = [], []

        def change(kind, target, channel, before, after):
            changes.append({"kind": kind, "target": target, "channel": channel.id if channel else None,
                            "before": before, "after": after})
            if channel is not None and channel not in touched:
                touched.append(channel)

        # When @everyone sees channels by default, moving that default to the
        # verified role shows nobody anything new. When it does not, channels
        # may be private because of that, so each one is handled by itself.
        by_default = everyone.permissions.view_channel
        if by_default and role is not None and not role.permissions.view_channel:
            change("base", 0, None, False, True)

        def close(channel):
            if not by_default and (role is None or view_of(channel, role) is None):
                change("overwrite", 0, channel, None, True)
            change("overwrite", everyone.id, channel, True, None)

        # Discord passes a category's change on to channels that are synced
        # with it, so categories come first and kept channels are set again.
        changed = set()
        for category in guild.categories:
            if view_of(category, everyone):
                close(category)
                changed.add(category.id)
        for channel in channels:
            view = view_of(channel, everyone)
            if channel.id in kept:
                if view is not True or channel.category_id in changed:
                    change("overwrite", everyone.id, channel, view, True)
            elif view:
                close(channel)
        # Last, because this is what hides most channels.
        if by_default:
            change("base", everyone.id, None, True, False)
        return changes, touched

    def _blockers(self, guild, role, role_id: int, me, touched) -> list[str]:
        blockers = []
        granted = me.guild_permissions
        missing = [name for attribute, name in NEEDED if not getattr(granted, attribute)]
        if missing:
            blockers.append(f"Give the bot these permissions in Server Settings > Roles: {', '.join(missing)}.")
        elif role is not None and (problem := self.service._role_problem(guild, role_id)):
            blockers.append(problem)
        if guild.default_role.permissions.administrator:
            blockers.append("@everyone has the Administrator permission, so no channel can be hidden. Remove it first.")
        if not guild.chunked:
            blockers.append("The bot is still loading the member list. Try again in a minute.")
        closed = [
            label(channel) for channel in touched
            if not (channel.permissions_for(me).view_channel and channel.permissions_for(me).manage_roles)
        ]
        if closed and not missing:
            blockers.append(f"The bot needs View Channel and Manage Permissions in: {', '.join(closed)}.")
        return blockers

    # ---------------------------------------------------------------- running

    def _begin(self, kind: str):
        if self.running or self.service.backfill["running"]:
            raise VerifierError("Verifier is already changing the server. Wait until it is done.", 409)
        # Set before anything is awaited, so that a second press cannot start another.
        self.progress = self._progress(kind, True)

    async def start(self, keep: list[int], shown: str) -> dict:
        """Carry out the plan the operator has seen, or refuse if it is not the same any more."""
        self._begin("setup")
        try:
            plan = await self.plan(keep)
            if plan["blockers"]:
                raise VerifierError(plan["blockers"][0], 409)
            if plan["plan"] != shown:
                raise VerifierError("The server has changed since you looked. Check the changes again.", 409)
            if not plan["steps"]:
                raise VerifierError("There is nothing left to set up.", 409)
        except BaseException:
            self.progress["running"] = False
            raise
        self.task = asyncio.create_task(self._run(self._setup(plan["changes"])), name="verifier-setup")
        return self.progress

    async def _run(self, work):
        progress = self.progress
        try:
            await work
        except VerifierError as error:
            progress["error"] = error.message
        except Exception:
            self.service.log.exception("The server setup failed.")
            progress["error"] = "Something went wrong. The details are in the bot's log."
        finally:
            progress["running"] = False

    def _doing(self, text: str, total: int = 0):
        self.progress.update(text=text, done=0, total=total)

    async def _setup(self, changes: list[dict]):
        guild = self.service._require_guild()
        role = await self.service.guarded(self._ensure_role, guild)
        panel_channel = await self.service.guarded(self._ensure_panel, guild)
        await self._give_everyone(guild, role)

        targets = {0: role, guild.default_role.id: guild.default_role}
        self._doing("Changing who can see the channels", len(changes))
        for change in changes:
            target = targets[change["target"]]
            if change["kind"] == "base" and target.is_default():
                await self._check_before_hiding(guild, role, panel_channel)
            await self.service.guarded(self._apply, guild, change, target)
            self.progress["done"] += 1

    async def _ensure_role(self, guild) -> discord.Role:
        role_id = (await self.service.config())["verified_role_id"]
        role = guild.get_role(role_id) if role_id else None
        if role is not None:
            return role
        self._doing("Creating the role")
        # Seeing channels by default is only passed on when everyone has it.
        permissions = discord.Permissions(view_channel=guild.default_role.permissions.view_channel)
        with explain("create the role"):
            role = await guild.create_role(name=ROLE_NAME, permissions=permissions, reason=REASON)
        await self.store.add_change("role", role.id, None, role_id, None)
        await self.service.settings.set("verified_role_id", role.id)
        # discord.py only knows the role once Discord has announced it as well.
        for _ in range(50):
            if guild.get_role(role.id) is not None:
                return role
            await asyncio.sleep(0.1)
        raise VerifierError("Discord is slow to confirm the new role. Run the setup again in a minute.", 502)

    async def _ensure_panel(self, guild) -> discord.TextChannel:
        self._doing("Posting the panel")
        stored = await self.store.panel()
        channel = guild.get_channel(stored["channel_id"]) if stored["message_id"] else None
        if channel is None:
            overwrites = {
                guild.default_role: discord.PermissionOverwrite(
                    view_channel=True, read_message_history=True, send_messages=False, add_reactions=False,
                    create_public_threads=False, create_private_threads=False,
                ),
                guild.me: discord.PermissionOverwrite(
                    view_channel=True, read_message_history=True, send_messages=True, embed_links=True
                ),
            }
            with explain("create the verification channel"):
                channel = await guild.create_text_channel(
                    CHANNEL_NAME, overwrites=overwrites, position=0, reason=REASON
                )
            await self.store.add_change("channel", channel.id, None, None, None)
        else:
            try:
                with explain("find the panel"):
                    await channel.fetch_message(stored["message_id"])
                return channel
            except VerifierError as error:
                if not isinstance(error.__cause__, discord.NotFound):
                    raise
        await self.service.post_panel(channel)
        return channel

    async def _give_everyone(self, guild, role):
        """Nothing is hidden before everybody who was here has the role."""
        def lacking() -> list:
            return [member for member in guild.members if member.bot and role not in member.roles]

        members = await self.service._existing(guild, role.id) + lacking()
        self._doing("Giving the role to existing members", len(members))
        failed = 0
        for member in members:
            try:
                await self.service._backfill_one(member, role)
            except VerifierError as error:
                if error.status != 404:  # Not there any more, so nothing to give.
                    if self.service.stopping or error.status == 409:
                        raise
                    failed += 1
            self.progress["done"] += 1
        if failed:
            raise VerifierError(
                f"{failed} member{'' if failed == 1 else 's'} could not get the role, so no channel was hidden. "
                "Run the setup again.", 502
            )

    async def _check_before_hiding(self, guild, role, panel_channel):
        if guild.get_role(role.id) is None or guild.get_channel(panel_channel.id) is None:
            raise VerifierError("The role or the verification channel was deleted meanwhile, so setup stopped.", 409)
        problem = self.service._role_problem(guild, role.id)
        if problem:
            raise VerifierError(f"Setup stopped before hiding channels. {problem}", 409)

    async def _apply(self, guild, change: dict, target):
        if change["kind"] == "base":
            with explain(f"change the permissions of {'@everyone' if target.is_default() else '@' + target.name}"):
                await self.store.add_change("base", target.id, None, change["before"], change["after"])
                await set_base(target, change["after"], REASON)
            return
        channel = guild.get_channel(change["channel"])
        if channel is None:
            return  # Deleted meanwhile.
        with explain(f"change the permissions of {label(channel)}"):
            await self.store.add_change("overwrite", target.id, channel.id, change["before"], change["after"])
            await set_view(channel, target, change["after"], REASON)

    # ------------------------------------------------------------------- undo

    def _state(self, guild, change: dict):
        """The role and channel a change is about, and what it says now. None if either is gone."""
        role = guild.get_role(change["target_id"])
        channel = guild.get_channel(change["channel_id"]) if change["channel_id"] else None
        if role is None or (change["channel_id"] and channel is None):
            return None
        return role, channel, view_of(channel, role) if channel else role.permissions.view_channel

    async def undo_plan(self) -> dict | None:
        """What undo would put back, or None when setup changed nothing."""
        guild = self.service.guild
        changes = await self.store.changes()
        if guild is None or not changes:
            return None
        back, edited, live = [], [], {}
        opened_at = None
        for change in reversed(changes):
            if change["kind"] not in ("base", "overwrite") or (state := self._state(guild, change)) is None:
                continue
            role, channel, now_is = state
            # Later changes are undone first, so an earlier one meets their result.
            key = (role.id, channel.id if channel else None)
            now_is = live.get(key, now_is)
            name = "@everyone" if role.is_default() else f"@{role.name}"
            text = f"{name} in {label(channel)}" if channel else f"{name} in the server's role settings"
            if now_is == change["before"]:
                continue
            if now_is != change["after"]:
                if text not in edited:
                    edited.append(text)
                continue
            live[key] = change["before"]
            if text not in back:
                back.append(text)
            if channel is None and role.is_default():
                opened_at = change["at"]
        exposed = [
            label(channel) for channel in ordered(guild)
            if opened_at is not None and channel.created_at.timestamp() > opened_at
            and view_of(channel, guild.default_role) is None
        ]
        created = []
        for change in changes:
            if change["kind"] == "role" and (role := guild.get_role(change["target_id"])):
                created.append(f"@{role.name}")
            elif change["kind"] == "channel" and (channel := guild.get_channel(change["target_id"])):
                created.append(label(channel))
        if not (back or edited or created):
            return None
        return {"back": back, "edited": edited, "exposed": exposed, "created": created}

    async def start_undo(self, delete: bool) -> dict:
        self._begin("undo")
        try:
            guild = self.service._require_guild()
            changes = await self.store.changes()
            if not changes:
                raise VerifierError("There is no setup to undo.", 409)
            missing = [name for attribute, name in NEEDED[:2] if not getattr(guild.me.guild_permissions, attribute)]
            if missing:
                raise VerifierError(f"The bot is missing: {', '.join(missing)}.", 409)
        except BaseException:
            self.progress["running"] = False
            raise
        self.task = asyncio.create_task(self._run(self._undo(guild, changes, delete)), name="verifier-undo")
        return self.progress

    async def _undo(self, guild, changes: list[dict], delete: bool):
        notes = self.progress["notes"]
        self._doing("Putting the permissions back", len(changes))
        # Backwards, so that everyone can see the server again before anything else.
        for change in reversed(changes):
            if change["kind"] in ("base", "overwrite"):
                await self.service.guarded(self._revert, guild, change, notes)
            self.progress["done"] += 1
        # Only reached when everything above worked.
        for change in reversed(changes):
            if change["kind"] in ("role", "channel"):
                await self.service.guarded(self._remove_created, guild, change, delete, notes)

    async def _revert(self, guild, change: dict, notes: list[str]):
        state = self._state(guild, change)
        if state is not None:
            role, channel, now_is = state
            where = label(channel) if channel else "the server's role settings"
            name = "@everyone" if role.is_default() else f"@{role.name}"
            if now_is == change["after"] and now_is != change["before"]:
                with explain(f"change the permissions of {name} in {where}"):
                    if channel is None:
                        await set_base(role, bool(change["before"]), UNDO_REASON)
                    else:
                        await set_view(channel, role, change["before"], UNDO_REASON)
            elif now_is != change["before"]:
                notes.append(f"Left as it is, because somebody changed it since: {name} in {where}.")
        await self.store.drop_change(change["id"])

    async def _remove_created(self, guild, change: dict, delete: bool, notes: list[str]):
        if change["kind"] == "channel":
            channel = guild.get_channel(change["target_id"])
            if delete and channel is not None:
                with explain(f"delete #{channel.name}"):
                    await channel.delete(reason=UNDO_REASON)
                if (await self.store.panel())["channel_id"] == channel.id:
                    await self.store.clear_published()
        else:
            role = guild.get_role(change["target_id"])
            if delete and role is not None:
                used = [label(c) for c in guild.channels if role in c.overwrites]
                if used:
                    notes.append(f"@{role.name} was not deleted, because it has permissions in: {', '.join(used)}.")
                else:
                    with explain(f"delete @{role.name}"):
                        await role.delete(reason=UNDO_REASON)
                    if (await self.service.config())["verified_role_id"] == role.id:
                        await self.service.settings.set("verified_role_id", change["before"] or 0)
        await self.store.drop_change(change["id"])

    async def stop(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
