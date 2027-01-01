"""Everything a ticket can go through, whoever asked for it.

Slash commands, buttons and dashboard endpoints all end up here, so the rules
are written once.
"""

import asyncio
import functools
from contextlib import contextmanager
from dataclasses import dataclass
from weakref import WeakValueDictionary

import discord

from .errors import TicketError
from .panel import DEFAULT_PANEL, MAX_PANELS, panel_embed, validate_panel
from .rooms import (
    CATEGORY_PERMISSIONS,
    MAX_CHANNELS_IN_CATEGORY,
    MOVE_PERMISSIONS,
    POST_PERMISSIONS,
    TICKET_CHANNEL_PERMISSIONS,
    missing_permissions,
    new_channel_overwrites,
    overwrites_when,
    person_overwrite,
    room_name,
)
from .store import TicketStore, now
from .transcript import as_file, participants, read_messages, render

WEEK = 7 * 24 * 3600
MAX_SUBJECT = 100
MAX_FORM_TEXT = 1000
MAX_REASON = 200
HIGHEST_LIMIT = 25
ARCHIVE_AFTER_MINUTES = 7 * 24 * 60

# Several tickets in a row from one panel make a member wait: after this many
# within COOLDOWN_WINDOW, for this many seconds.
COOLDOWN_WINDOW = 600
COOLDOWNS = ((5, 300), (4, 180), (3, 60))
# Discord allows two renames per ten minutes and makes the rest wait.
RENAME_PATIENCE = 5.0

NO_MENTIONS = discord.AllowedMentions.none()


@dataclass(frozen=True)
class Actor:
    """Who did something. Endpoints are not told which operator is signed in."""

    id: int | None
    name: str

    @classmethod
    def of(cls, user) -> "Actor":
        return cls(user.id, user.display_name[:100])


DASHBOARD = Actor(None, "Dashboard")
AUTOMATIC = Actor(None, "Automatic")


def is_admin(member) -> bool:
    return member.guild_permissions.administrator


@contextmanager
def explain(action: str, permission: str):
    """Turn Discord's refusals into something a person can act on."""
    try:
        yield
    except discord.Forbidden as error:
        raise TicketError(
            f"Discord did not allow me to {action}. Check that I have the {permission} permission.", 409
        ) from error
    except discord.NotFound as error:
        raise TicketError(f"I could not {action} because it no longer exists.", 404) from error
    except discord.HTTPException as error:
        raise TicketError(f"Discord could not {action} right now. Try again in a moment.", 502) from error


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest.

    Only for methods called from outside the service: one that started may finish.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise TicketError("Tickets is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


class TicketService:
    def __init__(self, plugin):
        self.bot = plugin.bot
        self.log = plugin.log
        self.settings = plugin.settings
        self.store = TicketStore(plugin.ctx.db)
        # Builds the buttons under a message; set by the plugin so that this
        # module does not depend on the views, which depend on it.
        self.make_panel_view = None
        self.make_ticket_view = None
        self.make_closed_view = None
        # Threads and channels of tickets that are not closed, so on_message can
        # ignore every other one without a query.
        self.active_threads: dict[int, int] = {}
        self.stopping = False
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._locks: WeakValueDictionary = WeakValueDictionary()
        self._panel_lock = asyncio.Lock()

    async def start(self):
        await self.store.migrate()
        await self.store.discard_unfinished()
        self.active_threads = {ticket["thread_id"]: ticket["id"] for ticket in await self.store.active()}

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while a ticket action was still running.")

    def _lock(self, kind: str, key: int) -> asyncio.Lock:
        return self._locks.setdefault((kind, key), asyncio.Lock())

    # ---------------------------------------------------------------- lookups

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None while it is not connected."""
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _require_guild(self) -> discord.Guild:
        guild = self.guild
        if guild is None:
            raise TicketError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return guild

    async def config(self) -> dict:
        """Settings with out-of-range numbers brought back into range."""
        values = await self.settings.all()
        return {
            "ticket_channel_id": values["ticket_channel_id"],
            "support_role_id": values["support_role_id"],
            "log_channel_id": values["log_channel_id"],
            "transcript_channel_id": values["transcript_channel_id"],
            "one_per_type": values["one_per_type"],
            "max_open": min(max(values["max_open_per_member"], 1), HIGHEST_LIMIT),
            "auto_close_hours": max(values["auto_close_hours"], 0),
        }

    async def _staff_roles(self, guild, chosen: list[int]) -> list[discord.Role]:
        """The roles that handle a ticket: those of its type, or else the support role."""
        role_ids = chosen or [(await self.config())["support_role_id"]]
        roles = [guild.get_role(role_id) for role_id in role_ids]
        # Choosing @everyone must not make everyone staff.
        return [role for role in roles if role is not None and not role.is_default()]

    async def is_staff(self, member, chosen: list[int] = ()) -> bool:
        if is_admin(member):
            return True
        wanted = {role.id for role in await self._staff_roles(member.guild, list(chosen))}
        return any(role.id in wanted for role in member.roles)

    async def _require_staff(self, ticket: dict, member, action: str):
        if not await self.is_staff(member, ticket["roles"]):
            raise TicketError(f"Only support staff and administrators can {action}.", 403)

    async def _ticket_channel(self, guild) -> discord.TextChannel:
        channel = guild.get_channel((await self.config())["ticket_channel_id"])
        if not isinstance(channel, discord.TextChannel):
            raise TicketError("Tickets are not set up yet. An administrator has to choose a ticket channel.", 409)
        return channel

    async def _find_room(self, guild, ticket: dict) -> discord.Thread | discord.TextChannel | None:
        """The ticket's thread or channel, or None when it has been deleted."""
        room = guild.get_thread(ticket["thread_id"]) or guild.get_channel(ticket["thread_id"])
        if room is not None:
            return room
        # Archived threads are not in the cache.
        try:
            found = await self.bot.fetch_channel(ticket["thread_id"])
        except discord.NotFound:
            return None
        except discord.Forbidden as error:
            raise TicketError(
                f"I cannot see this ticket's {ticket['kind']}. Check that I have the View Channel and "
                "Manage Threads permissions.", 409
            ) from error
        except discord.HTTPException as error:
            raise TicketError(f"Discord could not load this ticket's {ticket['kind']}. Try again in a moment.",
                              502) from error
        return found if isinstance(found, (discord.Thread, discord.TextChannel)) else None

    async def _get(self, ticket_id: int) -> dict:
        ticket = await self.store.get(ticket_id)
        if ticket is None:
            raise TicketError("That ticket does not exist.", 404)
        return ticket

    @operation
    async def ticket_in(self, room_id: int, closed: bool = False, number: int | None = None) -> dict:
        """The open or closed ticket that belongs to a thread or channel, or has this number."""
        ticket = await (self.store.by_thread(room_id) if number is None else self._get(number))
        if ticket is None:
            raise TicketError("This is not a ticket. Use this inside a ticket.", 404)
        if closed and ticket["status"] != "closed":
            raise TicketError("This ticket is still open. Close it first.", 409)
        if not closed and ticket["status"] == "closed":
            raise TicketError("This ticket is already closed.", 409)
        return ticket

    # ---------------------------------------------------------------- opening

    @operation
    async def check_can_open(self, member, slot: int, message_id: int) -> dict:
        """The type behind a panel's button or menu entry, if this member may use it now."""
        return (await self._check_can_open(member, slot, message_id))[1]

    async def _check_can_open(self, member, slot: int, message_id: int):
        """The panel, the type and the channel or category in which its ticket will open."""
        stored = next((p for p in await self.store.panels() if p["message_id"] == message_id), None)
        types = stored["published"]["categories"] if stored else []
        if not 0 <= slot < len(types):
            raise TicketError("This panel is out of date. Please use the newest one.", 409)
        category = types[slot]
        parent = await self._check_parent(member, stored["published"])

        config = await self.config()
        limit = config["max_open"]
        if await self.store.active_count(member.id) >= limit:
            plural = "ticket" if limit == 1 else "tickets"
            raise TicketError(f"You already have {limit} open {plural}. Close one before opening another.", 409)
        if config["one_per_type"] and await self.store.has_open(member.id, stored["id"], category["key"]):
            raise TicketError("You already have an open ticket of this type.", 409)

        recent, last = await self.store.opened_since(member.id, stored["id"], now() - COOLDOWN_WINDOW)
        pause = next((seconds for count, seconds in COOLDOWNS if recent >= count), 0)
        if last + pause > now():
            raise TicketError(f"You opened several tickets in a row. You can open the next one <t:{last + pause}:R>.",
                              429)
        return stored, category, parent

    async def _check_parent(self, member, panel: dict):
        guild = member.guild
        if panel["place"] == "channels":
            parent = guild.get_channel(int(panel["open_parent"]))
            if not isinstance(parent, discord.CategoryChannel):
                raise TicketError("Tickets are not set up yet. The category for new tickets no longer exists.", 409)
            if len(parent.channels) >= MAX_CHANNELS_IN_CATEGORY:
                raise TicketError("There is no room for another ticket right now. Please tell an administrator.", 409)
            missing = missing_permissions(parent, guild.me, CATEGORY_PERMISSIONS)
        else:
            parent = await self._ticket_channel(guild)
            # Someone who cannot see the channel would never see their own ticket.
            if missing_permissions(parent, member, (("view_channel", ""), ("send_messages_in_threads", ""))):
                raise TicketError(
                    "You do not have access to the channel where tickets are created. "
                    "Ask an administrator to let you view it and send messages in threads.", 409
                )
            missing = missing_permissions(parent, guild.me, TICKET_CHANNEL_PERMISSIONS)
        if missing:
            raise TicketError(
                f"I cannot create tickets yet. An administrator has to give me: {', '.join(missing)}.", 409
            )
        return parent

    @operation
    async def open(self, member, slot: int, message_id: int, subject: str, description: str):
        """Create a ticket. Returns its thread or channel."""
        lock = self._lock("member", member.id)
        if lock.locked():
            raise TicketError("Your ticket is already being created.", 409)
        async with lock:
            stored, category, parent = await self._check_can_open(member, slot, message_id)
            subject = " ".join(subject.split())[:MAX_SUBJECT]
            description = description.strip()[:MAX_FORM_TEXT]
            if not subject or not description:
                raise TicketError("Please fill in both the subject and the description.")

            opener = Actor.of(member)
            chosen = {**category, "roles": [int(role) for role in category["roles"]]}
            ticket = await self.store.reserve(
                opener.id, opener.name, stored["id"], stored["published"], chosen, subject
            )
            roles = await self._staff_roles(member.guild, ticket["roles"])
            room = None
            try:
                needed = "Manage Channels" if ticket["kind"] == "channel" else "Create Private Threads"
                with explain("create your ticket", needed):
                    room = await self._create_room(parent, ticket, member, roles)
                    message = await self._post_ticket_message(room, ticket, member, category, roles, description)
                await self.store.activate(ticket["id"], room.id, message.id)
            except BaseException:
                # Nobody should be left with half a ticket that counts towards their limit.
                if room is not None:
                    try:
                        await room.delete()
                    except discord.HTTPException:
                        self.log.warning("Could not delete the %s of failed ticket %s.", ticket["kind"], ticket["id"])
                await self.store.discard(ticket["id"])
                raise
            self.active_threads[room.id] = ticket["id"]
            await self.store.add_event(ticket["id"], "opened", opener.id, opener.name)
            try:
                await message.pin()
            except discord.HTTPException as error:
                self.log.warning("Could not pin the first message of ticket %s: %s", ticket["id"], error)
            return room

    async def _create_room(self, parent, ticket: dict, member, roles):
        reason = f"Ticket {ticket['id']} opened by {member.id}"
        if ticket["kind"] == "channel":
            return await parent.create_text_channel(
                room_name(ticket), overwrites=new_channel_overwrites(parent, member.guild, member, roles),
                reason=reason,
            )
        thread = await parent.create_thread(
            name=room_name(ticket), type=discord.ChannelType.private_thread, invitable=False,
            auto_archive_duration=ARCHIVE_AFTER_MINUTES, reason=reason,
        )
        try:
            await thread.add_user(member)
        except discord.HTTPException:
            await thread.delete()
            raise
        return thread

    async def _post_ticket_message(self, room, ticket: dict, member, category: dict, roles, description: str):
        embed = discord.Embed(
            title=f"Ticket {ticket['id']}: {discord.utils.escape_markdown(ticket['subject'])}"[:256],
            description=description,
            colour=discord.Colour.blurple(),
        )
        embed.add_field(name="Category", value=f"{category['emoji']} {category['label']}".strip())
        embed.add_field(name="Opened by", value=member.mention)
        embed.add_field(name="Claimed by", value="Nobody yet")
        greeting = category["greeting"]
        for name, value in (
            ("{member}", member.mention), ("{type}", category["label"]), ("{number}", str(ticket["id"])),
        ):
            greeting = greeting.replace(name, value)
        mentions = " ".join([member.mention, *(role.mention for role in roles)])
        view = self.make_ticket_view()
        try:
            return await room.send(
                content=f"{mentions}\n{greeting}".strip()[:2000],
                embed=embed,
                view=view,
                allowed_mentions=discord.AllowedMentions(everyone=False, users=[member], roles=roles or False),
            )
        finally:
            # Sending registers this view for the message. The persistent one
            # answers instead, and is the only one Doppler removes on unload.
            view.stop()

    # --------------------------------------------------------------- claiming

    @operation
    async def claim(self, ticket_id: int, member):
        async with self._lock("ticket", ticket_id):
            ticket = await self._get(ticket_id)
            await self._require_staff(ticket, member, "claim tickets")
            if ticket["status"] == "closed":
                raise TicketError("This ticket is already closed.", 409)
            if ticket["claimed_by"] == member.id:
                raise TicketError("You have already claimed this ticket.", 409)
            if ticket["claimed_by"] is not None:
                raise TicketError(f"<@{ticket['claimed_by']}> has already claimed this ticket.", 409)
            actor = Actor.of(member)
            await self.store.claim(ticket_id, actor.id, actor.name)
            await self.store.add_event(ticket_id, "claimed", actor.id, actor.name)

    @operation
    async def show_state(self, ticket_id: int):
        """Show who claimed an open ticket in its first message, its name and its category.

        The ticket itself is already saved, so nothing here is worth failing for.
        """
        guild = self.guild
        if guild is None:
            return
        async with self._lock("ticket", ticket_id):
            ticket = await self._get(ticket_id)
            if ticket["status"] == "closed":
                return
            try:
                room = await self._find_room(guild, ticket)
                if room is None:
                    return
                if ticket["message_id"]:
                    await self._show_claim(room, ticket)
                await self._move(guild, room, ticket, "claimed_parent" if ticket["claimed_by"] else "open_parent")
                if room.name != room_name(ticket):
                    await asyncio.wait_for(room.edit(name=room_name(ticket)), RENAME_PATIENCE)
            except TimeoutError:
                self.log.info("Ticket %s keeps its name, because Discord limits renaming.", ticket_id)
            except (TicketError, discord.HTTPException) as error:
                self.log.warning("Could not show the state of ticket %s: %s", ticket_id, error)

    @staticmethod
    async def _show_claim(room, ticket: dict):
        message = await room.fetch_message(ticket["message_id"])
        if not message.embeds:
            return
        embed = message.embeds[0]
        value = f"<@{ticket['claimed_by']}>" if ticket["claimed_by"] else "Nobody yet"
        for index, field in enumerate(embed.fields):
            if field.name == "Claimed by":
                embed.set_field_at(index, name=field.name, value=value)
                await message.edit(embed=embed)
                return

    async def _move(self, guild, room, ticket: dict, key: str):
        """Move a ticket's channel to the Discord category its panel has for this state."""
        if ticket["kind"] != "channel":
            return
        panel = next((p["published"] for p in await self.store.panels() if p["id"] == ticket["panel_id"]), None)
        parent = guild.get_channel(int(panel[key])) if panel and panel[key] else None
        if isinstance(parent, discord.CategoryChannel) and room.category_id != parent.id:
            try:
                await room.edit(category=parent)
            except discord.HTTPException as error:
                self.log.warning("Could not move ticket %s to the category %s: %s", ticket["id"], parent.id, error)

    # ---------------------------------------------------------------- closing

    async def may_close(self, ticket: dict, member) -> bool:
        return member.id == ticket["opener_id"] or await self.is_staff(member, ticket["roles"])

    @operation
    async def close_as(self, ticket_id: int, member):
        """Close on behalf of a member, checking that they still may."""
        if not await self.may_close(await self._get(ticket_id), member):
            raise TicketError("Only the ticket's owner, support staff and administrators can close it.", 403)
        return await self._close(ticket_id, Actor.of(member), "")

    @operation
    async def close(self, ticket_id: int, actor: Actor, reason: str = "") -> str | None:
        """Close a ticket. Returns a warning when the log entry could not be posted."""
        return await self._close(ticket_id, actor, reason)

    async def _close(self, ticket_id: int, actor: Actor, reason: str, inactive_since: int | None = None):
        guild = self._require_guild()
        async with self._lock("ticket", ticket_id):
            ticket = await self._get(ticket_id)
            if ticket["status"] == "closed":
                raise TicketError("This ticket is already closed.", 409)

            room = await self._find_room(guild, ticket)
            if inactive_since is not None and room is not None:
                await self._note_activity(ticket, room)
                if (await self._get(ticket_id))["last_activity_at"] >= inactive_since:
                    return None
            if room is not None:
                await self._lock_room(room, guild, ticket, actor, reason)

            await self.store.close(ticket_id, actor.name, reason, thread_deleted=room is None)
            await self.store.add_event(ticket_id, "closed", actor.id, actor.name, reason)
            self.active_threads.pop(ticket["thread_id"], None)
            return await self._post_summary(guild, await self._get(ticket_id))

    async def _lock_room(self, room, guild, ticket: dict, actor: Actor, reason: str):
        is_thread = ticket["kind"] == "thread"
        wanted = (("manage_threads", "Manage Threads"),) if is_thread else CATEGORY_PERMISSIONS
        missing = missing_permissions(room, guild.me, wanted)
        if missing:
            raise TicketError(f"To close this ticket I still need: {', '.join(missing)}.", 409)

        name = f"<@{actor.id}>" if actor.id else f"**{actor.name}**"
        text = f"🔒 Ticket closed by {name}."
        if reason:
            text += f" Reason: {discord.utils.escape_markdown(reason)}"
        view = self.make_closed_view()
        try:
            with explain("close this ticket", "Manage Threads" if is_thread else "Manage Channels"):
                if is_thread:
                    if room.archived:
                        await room.edit(archived=False)
                    await room.send(text, view=view, allowed_mentions=NO_MENTIONS)
                    await room.edit(archived=True, locked=True)
                else:
                    await room.edit(overwrites=overwrites_when(room, guild, closed=True))
                    await room.send(text, view=view, allowed_mentions=NO_MENTIONS)
                    await self._move(guild, room, ticket, "closed_parent")
        finally:
            view.stop()  # See _post_ticket_message.

    async def _post_summary(self, guild, ticket: dict) -> str | None:
        embed = self._summary(ticket, "closed")
        if not await self._post_log(embed):
            return "The ticket was closed, but its summary could not be posted in the log channel."
        return None

    async def _post_log(self, embed: discord.Embed) -> bool:
        """Whether the log channel has the entry, or none is chosen."""
        channel_id = (await self.config())["log_channel_id"]
        if not channel_id:
            return True
        channel = self._require_guild().get_channel(channel_id)
        if not isinstance(channel, (discord.TextChannel, discord.VoiceChannel)):
            self.log.warning("The log channel is missing or is not a text channel.")
            return False
        try:
            await channel.send(embed=embed, allowed_mentions=NO_MENTIONS)
        except discord.HTTPException as error:
            self.log.warning("Could not post a ticket summary in the log channel: %s", error)
            return False
        return True

    @staticmethod
    def _summary(ticket: dict, state: str) -> discord.Embed:
        embed = discord.Embed(
            title=f"Ticket {ticket['id']} {state}",
            description=discord.utils.escape_markdown(ticket["subject"]),
            colour=discord.Colour.dark_grey(),
        )
        embed.add_field(name="Category", value=ticket["category_label"])
        embed.add_field(name="Opened by", value=f"<@{ticket['opener_id']}>")
        embed.add_field(
            name="Claimed by", value=f"<@{ticket['claimed_by']}>" if ticket["claimed_by"] else "Nobody"
        )
        embed.add_field(name="Closed by", value=discord.utils.escape_markdown(ticket["closed_by_name"]))
        embed.add_field(name="Opened", value=f"<t:{ticket['created_at']}:f>")
        embed.add_field(name="Closed", value=f"<t:{ticket['closed_at']}:f>")
        if ticket["close_reason"]:
            embed.add_field(
                name="Reason", value=discord.utils.escape_markdown(ticket["close_reason"]), inline=False
            )
        if not ticket["thread_deleted"]:
            embed.add_field(name=ticket["kind"].capitalize(), value=f"<#{ticket['thread_id']}>")
        return embed

    @operation
    async def reopen_as(self, ticket_id: int, member):
        await self._require_staff(await self._get(ticket_id), member, "reopen tickets")
        await self._reopen(ticket_id, Actor.of(member))

    @operation
    async def reopen(self, ticket_id: int, actor: Actor):
        await self._reopen(ticket_id, actor)

    async def _closed_room(self, guild, ticket: dict, action: str):
        if ticket["status"] != "closed":
            raise TicketError(f"Only closed tickets can be {action}.", 409)
        room = None if ticket["thread_deleted"] else await self._find_room(guild, ticket)
        if room is None:
            await self.store.mark_thread_deleted(ticket["id"])
            raise TicketError(f"This ticket's {ticket['kind']} was deleted, so it cannot be {action}.", 409)
        return room

    async def _reopen(self, ticket_id: int, actor: Actor):
        guild = self._require_guild()
        async with self._lock("ticket", ticket_id):
            ticket = await self._get(ticket_id)
            room = await self._closed_room(guild, ticket, "reopened")
            if ticket["kind"] == "thread":
                with explain("reopen this ticket", "Manage Threads"):
                    await room.edit(archived=False, locked=False)
            else:
                with explain("reopen this ticket", "Manage Roles"):
                    await room.edit(overwrites=overwrites_when(room, guild, closed=False))
            await self.store.reopen(ticket_id)
            await self.store.add_event(ticket_id, "reopened", actor.id, actor.name)
            self.active_threads[room.id] = ticket_id
            name = f"<@{actor.id}>" if actor.id else f"**{actor.name}**"
            try:
                await room.send(f"🔓 Ticket reopened by {name}.", allowed_mentions=NO_MENTIONS)
            except discord.HTTPException as error:
                self.log.warning("Could not announce that ticket %s was reopened: %s", ticket_id, error)

    # --------------------------------------------------------------- deleting

    async def saves_transcripts(self) -> bool:
        return bool((await self.config())["transcript_channel_id"])

    @operation
    async def check_can_delete(self, ticket: dict, member):
        await self._require_staff(ticket, member, "delete tickets")

    @operation
    async def delete_as(self, ticket_id: int, member):
        await self._require_staff(await self._get(ticket_id), member, "delete tickets")
        await self._delete(ticket_id, Actor.of(member))

    @operation
    async def delete(self, ticket_id: int, actor: Actor) -> bool:
        """Delete a closed ticket's thread or channel. Returns whether a transcript was posted."""
        return await self._delete(ticket_id, actor)

    async def _delete(self, ticket_id: int, actor: Actor) -> bool:
        guild = self._require_guild()
        async with self._lock("ticket", ticket_id):
            ticket = await self._get(ticket_id)
            room = await self._closed_room(guild, ticket, "deleted")
            is_thread = ticket["kind"] == "thread"
            needed = ("manage_threads", "Manage Threads") if is_thread else ("manage_channels", "Manage Channels")
            name = needed[1]
            if missing_permissions(room, guild.me, (needed,)):
                raise TicketError(f"I need the {name} permission to delete this ticket.", 409)

            # Anything that goes wrong with the transcript keeps the ticket.
            saved = await self._post_transcript(guild, room, ticket, actor)
            with explain("delete this ticket", name):
                await room.delete(reason=f"Ticket {ticket_id} deleted by {actor.name}")
            await self.store.mark_thread_deleted(ticket_id)
            await self.store.add_event(
                ticket_id, "deleted", actor.id, actor.name, "Transcript posted" if saved else ""
            )
            if not saved:
                embed = self._summary({**ticket, "thread_deleted": 1}, "deleted")
                embed.add_field(name="Deleted by", value=discord.utils.escape_markdown(actor.name))
                await self._post_log(embed)
            return saved

    async def _post_transcript(self, guild, room, ticket: dict, actor: Actor) -> bool:
        channel_id = (await self.config())["transcript_channel_id"]
        if not channel_id:
            return False
        kept = "The ticket was not deleted."
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise TicketError(f"The transcript channel no longer exists. {kept}", 409)
        missing = missing_permissions(channel, guild.me, (*POST_PERMISSIONS, ("attach_files", "Attach Files")))
        if missing:
            raise TicketError(f"In #{channel.name} I am missing: {', '.join(missing)}. {kept}", 409)
        try:
            messages, shortened = await read_messages(room)
            page = render(ticket, await self.store.events(ticket["id"]), messages, shortened)
            file = await asyncio.to_thread(as_file, ticket, page, guild.filesize_limit)
            if file is None:
                raise TicketError(f"The transcript is too large for this server. {kept}", 409)
            embed = self._summary({**ticket, "thread_deleted": 1}, "deleted")
            embed.add_field(name="Deleted by", value=discord.utils.escape_markdown(actor.name))
            counts = [
                f"{discord.utils.escape_markdown(name)}: {count}" for name, count in participants(messages)[:15]
            ]
            embed.add_field(name="Messages", value="\n".join(counts)[:1024] or "None", inline=False)
            await channel.send(embed=embed, file=file, allowed_mentions=NO_MENTIONS)
        except discord.HTTPException as error:
            raise TicketError(f"The transcript could not be made or posted in #{channel.name}. {kept}", 502) from error
        return True

    # ---------------------------------------------------------------- members

    @operation
    async def change_member(self, ticket: dict, room, member, actor: Actor, add: bool):
        async with self._lock("ticket", ticket["id"]):
            if (await self._get(ticket["id"]))["status"] == "closed":
                raise TicketError("This ticket is already closed.", 409)
            if not add and member.id == ticket["opener_id"]:
                raise TicketError("The ticket's owner cannot be removed. Close the ticket instead.")
            if ticket["kind"] == "thread":
                if add and room.parent and missing_permissions(room.parent, member, (("view_channel", ""),)):
                    raise TicketError(f"{member.mention} cannot see {room.parent.mention}, so they cannot join.", 409)
                with explain("change who is in this ticket", "Manage Threads"):
                    if room.archived:
                        await room.edit(archived=False)
                    await (room.add_user(member) if add else room.remove_user(member))
            else:
                with explain("change who is in this ticket", "Manage Roles"):
                    overwrite = person_overwrite(room, room.guild.me) if add else None
                    await room.set_permissions(member, overwrite=overwrite)
            await self.store.add_event(
                ticket["id"], "member_added" if add else "member_removed", actor.id, actor.name,
                f"{member.display_name[:100]} ({member.id})",
            )

    # ----------------------------------------------------------- housekeeping

    @operation
    async def thread_deleted(self, thread_id: int):
        """Somebody deleted a thread or channel. Close its ticket, if it had one."""
        ticket = await self.store.by_thread(thread_id)
        if ticket is not None:
            await self._thread_gone(ticket["id"])

    async def _thread_gone(self, ticket_id: int):
        async with self._lock("ticket", ticket_id):
            ticket = await self._get(ticket_id)
            self.active_threads.pop(ticket["thread_id"], None)
            if ticket["status"] == "closed":
                await self.store.mark_thread_deleted(ticket_id)
                return
            reason = f"The {ticket['kind']} was deleted"
            await self.store.close(ticket_id, AUTOMATIC.name, reason, thread_deleted=True)
            await self.store.add_event(ticket_id, "closed", None, AUTOMATIC.name, reason)
            guild = self.guild
            if guild is not None:
                await self._post_summary(guild, await self._get(ticket_id))

    async def _note_activity(self, ticket: dict, room):
        """Messages sent while the bot was away still count as activity."""
        if room.last_message_id:
            sent = int(discord.utils.snowflake_time(room.last_message_id).timestamp())
            await self.store.touch(ticket["id"], sent)

    @operation
    async def message_sent(self, thread_id: int):
        ticket_id = self.active_threads.get(thread_id)
        if ticket_id is not None:
            await self.store.touch(ticket_id, now())

    @operation
    async def reconcile(self):
        """Catch up with whatever happened to the tickets while the bot was away."""
        for ticket in await self.store.active():
            guild = self.guild
            if guild is None or self.stopping:
                return
            try:
                room = await self._find_room(guild, ticket)
            except TicketError as error:
                self.log.warning("Could not check ticket %s: %s", ticket["id"], error)
                continue
            if room is None:
                await self._thread_gone(ticket["id"])
            else:
                await self._note_activity(ticket, room)

    @operation
    async def close_inactive(self):
        hours = (await self.config())["auto_close_hours"]
        if not hours or self.guild is None:
            return
        cutoff = now() - hours * 3600
        for ticket in await self.store.active():
            if self.stopping:
                return
            if ticket["last_activity_at"] >= cutoff:
                continue
            try:
                await self._close(
                    ticket["id"], AUTOMATIC, f"No activity for {hours} hours", inactive_since=cutoff
                )
            except TicketError as error:
                self.log.warning("Could not close inactive ticket %s: %s", ticket["id"], error)

    async def run(self, interval: float = 300.0):
        """The background task. It must not hold up setup(), so it waits here."""
        await self.bot.wait_until_ready()
        first = True
        while not self.stopping:
            try:
                if first:
                    await self.reconcile()
                    first = False
                await self.close_inactive()
            except TicketError:
                return  # The plugin is stopping.
            except Exception:
                self.log.exception("Ticket housekeeping failed. It will run again.")
            await asyncio.sleep(interval)

    # ------------------------------------------------------------------ panel

    @operation
    async def panels(self) -> list[dict]:
        return await self.store.panels()

    async def _panel(self, panel_id: int) -> dict:
        for stored in await self.store.panels():
            if stored["id"] == panel_id:
                return stored
        raise TicketError("That panel does not exist any more.", 404)

    async def _check_panel(self, raw, panel_id: int | None) -> dict:
        """A valid panel whose name no other panel has."""
        panel = validate_panel(raw)
        for other in await self.store.panels():
            if other["id"] != panel_id and other["draft"]["name"].casefold() == panel["name"].casefold():
                raise TicketError(f"Another panel is already called {panel['name']}.", 409)
        return panel

    async def _create_panel(self, raw) -> int:
        panel = await self._check_panel(raw, None)
        if len(await self.store.panels()) >= MAX_PANELS:
            raise TicketError(f"There can be at most {MAX_PANELS} panels.", 409)
        return await self.store.add_panel(panel)

    @operation
    async def create_panel(self, raw) -> int:
        async with self._panel_lock:
            return await self._create_panel(raw)

    @operation
    async def save_panel(self, panel_id: int, raw):
        async with self._panel_lock:
            await self._panel(panel_id)
            await self.store.save_draft(panel_id, await self._check_panel(raw, panel_id))

    @operation
    async def delete_panel(self, panel_id: int) -> str | None:
        """Delete a panel and its message. Its tickets stay. Returns a warning, if any."""
        async with self._panel_lock:
            stored = await self._panel(panel_id)
            message = None
            if stored["message_id"]:
                message = self._panel_message(self._require_guild(), stored)
            await self.store.delete_panel(panel_id)
            return await self._delete_message(message)

    @staticmethod
    def _panel_message(guild, stored: dict):
        channel = guild.get_channel(stored["channel_id"]) if stored["message_id"] else None
        return channel.get_partial_message(stored["message_id"]) if channel else None

    async def _delete_message(self, message) -> str | None:
        if message is None:
            return None
        try:
            await message.delete()
        except discord.NotFound:
            pass
        except discord.HTTPException as error:
            self.log.warning("Could not delete a ticket panel: %s", error)
            return "The previous message could not be deleted. It no longer works."
        return None

    @operation
    async def reset_menu(self, message_id: int):
        """Clear what a member picked in a dropdown, so that they can pick it again."""
        guild = self.guild
        for stored in await self.store.panels():
            if stored["message_id"] == message_id and stored["published"]["style"] == "dropdown" and guild:
                message, view = self._panel_message(guild, stored), self.make_panel_view(stored["published"])
                try:
                    if message is not None:
                        await message.edit(view=view)
                except discord.HTTPException:
                    pass  # Only the look of the menu depends on this.
                finally:
                    view.stop()

    @operation
    async def forget_message(self, message_id: int):
        """A panel's message was deleted. The panel stays, and can be published again."""
        async with self._panel_lock:
            await self.store.forget_published(message_id)

    @operation
    async def publish(self, channel, panel_id: int | None = None, raw=None, always_new: bool = False) -> dict:
        """Post a panel in a channel, or update the message that is already there."""
        if not isinstance(channel, discord.TextChannel):
            raise TicketError("The panel can only be posted in a text channel.")
        missing = missing_permissions(channel, channel.guild.me, POST_PERMISSIONS)
        if missing:
            raise TicketError(f"In #{channel.name} I am missing: {', '.join(missing)}.", 409)

        async with self._panel_lock:
            if panel_id is None:
                existing = await self.store.panels()
                panel_id = existing[0]["id"] if existing else await self._create_panel(DEFAULT_PANEL)
            stored = await self._panel(panel_id)
            panel = stored["draft"]
            if raw is not None:
                panel = await self._check_panel(raw, panel_id)
                await self.store.save_draft(panel_id, panel)

            old_message = self._panel_message(channel.guild, stored)
            view = self.make_panel_view(panel)
            message, updated = None, False
            try:
                with self._explain_panel():
                    if old_message is not None and old_message.channel.id == channel.id and not always_new:
                        try:
                            await old_message.edit(embed=panel_embed(panel), view=view)
                            message, updated = old_message, True
                        except discord.NotFound:
                            old_message = None  # Deleted by hand, so post it again.
                    if message is None:
                        message = await channel.send(
                            embed=panel_embed(panel), view=view, allowed_mentions=NO_MENTIONS
                        )
            finally:
                view.stop()  # See _post_ticket_message.

            await self.store.save_published(panel_id, panel, channel.id, message.id)
            warning = None if updated else await self._delete_message(old_message)
            return {"id": panel_id, "updated": updated, "message_id": message.id, "warning": warning}

    @staticmethod
    @contextmanager
    def _explain_panel():
        try:
            yield
        except discord.Forbidden as error:
            raise TicketError(
                "Discord did not allow me to post the panel. Check my View Channel, Send Messages and "
                "Embed Links permissions there.", 409
            ) from error
        except discord.HTTPException as error:
            if error.status == 400:
                raise TicketError("Discord rejected the panel. Check that every emoji still exists.") from error
            raise TicketError("Discord could not post the panel right now. Try again in a moment.", 502) from error

    # --------------------------------------------------------------- overview

    @operation
    async def overview(self) -> dict:
        return {
            "connected": self.guild is not None,
            "counts": await self.store.counts(now() - WEEK),
            "problems": await self._problems(),
        }

    @operation
    async def problems(self) -> list[dict]:
        return await self._problems()

    async def _problems(self) -> list[dict]:
        """What is missing before tickets work, most important first."""
        guild = self.guild
        if guild is None:
            return [{"level": "error", "text": "The bot is not connected to Discord yet."}]
        config, stored = await self.config(), await self.store.panels()
        published = [panel["published"] for panel in stored if panel["message_id"]]
        # Before anything is published, look at what is being prepared.
        panels = published or [panel["draft"] for panel in stored] or [DEFAULT_PANEL]
        problems = []

        def add(level: str, text: str):
            problem = {"level": level, "text": text}
            if problem not in problems:
                problems.append(problem)

        channel = guild.get_channel(config["ticket_channel_id"])
        if any(panel["place"] == "threads" for panel in panels):
            self._check_thread_channel(guild, config, channel, add)
        for panel in panels:
            if panel["place"] == "channels":
                self._check_categories(guild, panel, add)

        support = guild.get_role(config["support_role_id"])
        if any(not category["roles"] for panel in panels for category in panel["categories"]):
            if not config["support_role_id"]:
                add("error", "Choose a support role in the settings. Until then only administrators are staff.")
            elif support is None:
                add("error", "The support role no longer exists.")
            elif support.is_default():
                add("error", "The support role cannot be @everyone.")
        for panel in panels:
            place = channel if panel["place"] == "threads" else guild.get_channel(int(panel["open_parent"]))
            for category in panel["categories"]:
                roles = [guild.get_role(int(role)) for role in category["roles"]] or [support]
                if category["roles"] and None in roles:
                    add("error", f"A staff role of \"{category['label']}\" in {panel['name']} no longer exists.")
                if place is None or place.permissions_for(guild.me).mention_everyone:
                    continue
                for role in roles:
                    if role is not None and not role.is_default() and not role.mentionable:
                        add("warning", f"@{role.name} will not be notified. Make the role mentionable, or give the "
                                       f"bot the Mention Everyone permission in {place.name}.")

        self._check_log_channel(guild, "log", config["log_channel_id"], POST_PERMISSIONS, add)
        if config["transcript_channel_id"]:
            wanted = (*POST_PERMISSIONS, ("attach_files", "Attach Files"))
            self._check_log_channel(guild, "transcript", config["transcript_channel_id"], wanted, add)
        if not published:
            add("warning", "No panel is published yet, so members cannot open tickets.")
        return sorted(problems, key=lambda problem: problem["level"] != "error")

    @staticmethod
    def _check_thread_channel(guild, config, channel, add):
        if not config["ticket_channel_id"]:
            add("error", "Choose a ticket channel in the settings.")
        elif channel is None:
            add("error", "The ticket channel no longer exists or the bot cannot see it.")
        elif not isinstance(channel, discord.TextChannel):
            add("error", "The ticket channel must be a normal text channel.")
        else:
            missing = missing_permissions(channel, guild.me, TICKET_CHANNEL_PERMISSIONS)
            if missing:
                add("error", f"In #{channel.name} the bot is missing: {', '.join(missing)}.")
            elif missing_permissions(channel, guild.me, (("pin_messages", ""),)):
                add("warning", f"The first message of a ticket is not pinned. Give the bot Pin Messages in "
                               f"#{channel.name}.")

    @staticmethod
    def _check_categories(guild, panel: dict, add):
        for key, use, wanted in (
            ("open_parent", "new", CATEGORY_PERMISSIONS),
            ("claimed_parent", "claimed", MOVE_PERMISSIONS),
            ("closed_parent", "closed", MOVE_PERMISSIONS),
        ):
            parent = guild.get_channel(int(panel[key])) if panel[key] else None
            level = "error" if key == "open_parent" else "warning"
            if panel[key] and not isinstance(parent, discord.CategoryChannel):
                add(level, f"The category for {use} tickets of {panel['name']} no longer exists.")
            elif parent is not None:
                missing = missing_permissions(parent, guild.me, wanted)
                if missing:
                    add(level, f"In the category {parent.name} the bot is missing: {', '.join(missing)}.")
                elif len(parent.channels) >= MAX_CHANNELS_IN_CATEGORY:
                    add(level, f"The category {parent.name} is full. Discord allows {MAX_CHANNELS_IN_CATEGORY} "
                               "channels in one. Delete closed tickets.")

    @staticmethod
    def _check_log_channel(guild, use: str, channel_id: int, wanted, add):
        channel = guild.get_channel(channel_id)
        if not channel_id:
            add("warning", "No log channel is set, so summaries of closed tickets are not posted.")
        elif not isinstance(channel, (discord.TextChannel, discord.VoiceChannel)):
            add("error", f"The {use} channel no longer exists or is not a text channel.")
        else:
            missing = missing_permissions(channel, guild.me, wanted)
            if missing:
                add("error", f"In #{channel.name} the bot is missing: {', '.join(missing)}.")

    @operation
    async def options(self) -> dict:
        """What the panel editor can offer, in the order Discord shows it."""
        guild = self._require_guild()
        return {
            "channels": [
                {
                    "id": str(channel.id),
                    "name": channel.name,
                    "category": channel.category.name if channel.category else "",
                    "usable": not missing_permissions(channel, guild.me, POST_PERMISSIONS),
                }
                for _, channels in guild.by_category()
                for channel in channels
                if isinstance(channel, discord.TextChannel)
            ],
            "categories": [{"id": str(category.id), "name": category.name} for category in guild.categories],
            "roles": [
                {"id": str(role.id), "name": role.name}
                for role in sorted(guild.roles, reverse=True) if not role.is_default()
            ],
        }

    @operation
    async def search(self, status: str, category: str, text: str, limit: int, offset: int):
        tickets, total = await self.store.search(status, category, text, limit, offset)
        return tickets, total, await self.store.used_categories()

    @operation
    async def details(self, ticket_id: int) -> tuple[dict, list[dict]]:
        return await self._get(ticket_id), await self.store.events(ticket_id)
