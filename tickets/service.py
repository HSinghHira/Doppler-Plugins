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
from .panel import DEFAULT_PANEL, panel_embed, validate_panel
from .store import TicketStore, now

WEEK = 7 * 24 * 3600
MAX_SUBJECT = 100
MAX_FORM_TEXT = 1000
MAX_REASON = 200
HIGHEST_LIMIT = 25
ARCHIVE_AFTER_MINUTES = 7 * 24 * 60

# (attribute on discord.Permissions, name shown in Discord)
TICKET_CHANNEL_PERMISSIONS = (
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("send_messages_in_threads", "Send Messages in Threads"),
    ("create_private_threads", "Create Private Threads"),
    ("manage_threads", "Manage Threads"),
    ("embed_links", "Embed Links"),
    ("read_message_history", "Read Message History"),
)
POST_PERMISSIONS = (
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("embed_links", "Embed Links"),
)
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


def missing_permissions(channel, member, wanted) -> list[str]:
    granted = channel.permissions_for(member)
    return [name for attribute, name in wanted if not getattr(granted, attribute)]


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
        # Threads of tickets that are not closed, so on_message can ignore
        # every other thread without a query.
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
            "max_open": min(max(values["max_open_per_member"], 1), HIGHEST_LIMIT),
            "auto_close_hours": max(values["auto_close_hours"], 0),
        }

    async def is_staff(self, member) -> bool:
        if is_admin(member):
            return True
        role_id = (await self.config())["support_role_id"]
        # @everyone has the server's own id; choosing it must not make everyone staff.
        return bool(role_id) and role_id != member.guild.id and any(r.id == role_id for r in member.roles)

    async def _ticket_channel(self, guild) -> discord.TextChannel:
        channel = guild.get_channel((await self.config())["ticket_channel_id"])
        if not isinstance(channel, discord.TextChannel):
            raise TicketError("Tickets are not set up yet. An administrator has to choose a ticket channel.", 409)
        return channel

    async def _find_thread(self, guild, ticket: dict) -> discord.Thread | None:
        """The ticket's thread, or None when it has been deleted."""
        thread = guild.get_thread(ticket["thread_id"])
        if thread is not None:
            return thread
        # Archived threads are not in the cache.
        try:
            found = await self.bot.fetch_channel(ticket["thread_id"])
        except discord.NotFound:
            return None
        except discord.Forbidden as error:
            raise TicketError(
                "I cannot see this ticket's thread. I need the View Channel and Manage Threads permissions.", 409
            ) from error
        except discord.HTTPException as error:
            raise TicketError("Discord could not load this ticket's thread. Try again in a moment.", 502) from error
        return found if isinstance(found, discord.Thread) else None

    async def _get(self, ticket_id: int) -> dict:
        ticket = await self.store.get(ticket_id)
        if ticket is None:
            raise TicketError("That ticket does not exist.", 404)
        return ticket

    @operation
    async def ticket_in(self, thread_id: int) -> dict:
        """The open ticket that belongs to a thread."""
        ticket = await self.store.by_thread(thread_id)
        if ticket is None:
            raise TicketError("This is not a ticket. Use this inside a ticket thread.", 404)
        if ticket["status"] == "closed":
            raise TicketError("This ticket is already closed.", 409)
        return ticket

    # ---------------------------------------------------------------- opening

    @operation
    async def check_can_open(self, member, slot: int, message_id: int) -> dict:
        """The category behind a panel button, if this member may use it now."""
        category, _ = await self._check_can_open(member, slot, message_id)
        return category

    async def _check_can_open(self, member, slot: int, message_id: int):
        panel = await self.store.panel()
        categories = (panel["published"] or {}).get("categories", [])
        if panel["message_id"] != message_id or slot >= len(categories):
            raise TicketError("This panel is out of date. Please use the newest one.", 409)

        channel = await self._ticket_channel(member.guild)
        # Someone who cannot see the channel would never see their own ticket.
        if missing_permissions(channel, member, (
            ("view_channel", ""), ("send_messages_in_threads", ""),
        )):
            raise TicketError(
                "You do not have access to the channel where tickets are created. "
                "Ask an administrator to let you view it and send messages in threads.", 409
            )
        missing = missing_permissions(channel, member.guild.me, TICKET_CHANNEL_PERMISSIONS)
        if missing:
            raise TicketError(
                f"I cannot create tickets yet. An administrator has to give me: {', '.join(missing)}.", 409
            )
        limit = (await self.config())["max_open"]
        if await self.store.active_count(member.id) >= limit:
            plural = "ticket" if limit == 1 else "tickets"
            raise TicketError(f"You already have {limit} open {plural}. Close one before opening another.", 409)
        return categories[slot], channel

    @operation
    async def open(self, member, slot: int, message_id: int, subject: str, description: str) -> discord.Thread:
        lock = self._lock("member", member.id)
        if lock.locked():
            raise TicketError("Your ticket is already being created.", 409)
        async with lock:
            category, channel = await self._check_can_open(member, slot, message_id)
            subject = " ".join(subject.split())[:MAX_SUBJECT]
            description = description.strip()[:MAX_FORM_TEXT]
            if not subject or not description:
                raise TicketError("Please fill in both the subject and the description.")

            opener = Actor.of(member)
            ticket_id = await self.store.reserve(opener.id, opener.name, category, subject)
            thread = None
            try:
                with explain("create your ticket", "Create Private Threads"):
                    thread = await channel.create_thread(
                        name=f"ticket-{ticket_id:04d} {subject}"[:100],
                        type=discord.ChannelType.private_thread,
                        invitable=False,
                        auto_archive_duration=ARCHIVE_AFTER_MINUTES,
                        reason=f"Ticket {ticket_id} opened by {member.id}",
                    )
                    await thread.add_user(member)
                    await self._post_ticket_message(thread, ticket_id, member, category, subject, description)
                await self.store.activate(ticket_id, thread.id)
            except BaseException:
                # Nobody should be left with half a ticket that counts towards their limit.
                if thread is not None:
                    try:
                        await thread.delete()
                    except discord.HTTPException:
                        self.log.warning("Could not delete the thread of failed ticket %s.", ticket_id)
                await self.store.discard(ticket_id)
                raise
            self.active_threads[thread.id] = ticket_id
            await self.store.add_event(ticket_id, "opened", opener.id, opener.name)
            return thread

    async def _post_ticket_message(self, thread, ticket_id, member, category, subject, description):
        role = member.guild.get_role((await self.config())["support_role_id"])
        if role is not None and role.is_default():
            role = None
        embed = discord.Embed(
            title=f"Ticket {ticket_id}: {discord.utils.escape_markdown(subject)}"[:256],
            description=description,
            colour=discord.Colour.blurple(),
        )
        embed.add_field(name="Category", value=f"{category['emoji']} {category['label']}".strip())
        embed.add_field(name="Opened by", value=member.mention)
        view = self.make_ticket_view()
        try:
            await thread.send(
                content=" ".join(filter(None, (member.mention, role.mention if role else ""))),
                embed=embed,
                view=view,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=[member], roles=[role] if role else False
                ),
            )
        finally:
            # Sending registers this view for the message. The persistent one
            # answers instead, and is the only one Doppler removes on unload.
            view.stop()

    # --------------------------------------------------------------- claiming

    @operation
    async def claim(self, ticket_id: int, member):
        if not await self.is_staff(member):
            raise TicketError("Only support staff and administrators can claim tickets.", 403)
        async with self._lock("ticket", ticket_id):
            ticket = await self._get(ticket_id)
            if ticket["status"] == "closed":
                raise TicketError("This ticket is already closed.", 409)
            if ticket["claimed_by"] == member.id:
                raise TicketError("You have already claimed this ticket.", 409)
            if ticket["claimed_by"] is not None:
                raise TicketError(f"<@{ticket['claimed_by']}> has already claimed this ticket.", 409)
            actor = Actor.of(member)
            await self.store.claim(ticket_id, actor.id, actor.name)
            await self.store.add_event(ticket_id, "claimed", actor.id, actor.name)

    # ---------------------------------------------------------------- closing

    async def may_close(self, ticket: dict, member) -> bool:
        return member.id == ticket["opener_id"] or await self.is_staff(member)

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

            thread = await self._find_thread(guild, ticket)
            if inactive_since is not None and thread is not None:
                await self._note_activity(ticket, thread)
                if (await self._get(ticket_id))["last_activity_at"] >= inactive_since:
                    return None
            if thread is not None:
                await self._archive(thread, guild, actor, reason)

            await self.store.close(ticket_id, actor.name, reason, thread_deleted=thread is None)
            await self.store.add_event(ticket_id, "closed", actor.id, actor.name, reason)
            self.active_threads.pop(ticket["thread_id"], None)
            return await self._post_summary(guild, await self._get(ticket_id))

    async def _archive(self, thread, guild, actor: Actor, reason: str):
        if missing_permissions(thread, guild.me, (("manage_threads", ""),)):
            raise TicketError("I need the Manage Threads permission to close this ticket.", 409)
        with explain("close this ticket's thread", "Manage Threads"):
            if thread.archived:
                await thread.edit(archived=False)
            name = f"<@{actor.id}>" if actor.id else f"**{actor.name}**"
            text = f"🔒 Ticket closed by {name}."
            if reason:
                text += f" Reason: {discord.utils.escape_markdown(reason)}"
            await thread.send(text, allowed_mentions=NO_MENTIONS)
            await thread.edit(archived=True, locked=True)

    async def _post_summary(self, guild, ticket: dict) -> str | None:
        channel_id = (await self.config())["log_channel_id"]
        if not channel_id:
            return None
        channel = guild.get_channel(channel_id)
        failure = "The ticket was closed, but its summary could not be posted in the log channel."
        if not isinstance(channel, (discord.TextChannel, discord.VoiceChannel)):
            self.log.warning("The log channel is missing or is not a text channel.")
            return failure
        embed = discord.Embed(
            title=f"Ticket {ticket['id']} closed",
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
            embed.add_field(name="Thread", value=f"<#{ticket['thread_id']}>")
        try:
            await channel.send(embed=embed, allowed_mentions=NO_MENTIONS)
        except discord.HTTPException as error:
            self.log.warning("Could not post a ticket summary in the log channel: %s", error)
            return failure
        return None

    @operation
    async def reopen(self, ticket_id: int, actor: Actor):
        guild = self._require_guild()
        async with self._lock("ticket", ticket_id):
            ticket = await self._get(ticket_id)
            if ticket["status"] != "closed":
                raise TicketError("This ticket is already open.", 409)
            thread = None if ticket["thread_deleted"] else await self._find_thread(guild, ticket)
            if thread is None:
                await self.store.mark_thread_deleted(ticket_id)
                raise TicketError("This ticket's thread was deleted, so it cannot be reopened.", 409)
            with explain("reopen this ticket's thread", "Manage Threads"):
                await thread.edit(archived=False, locked=False)
            await self.store.reopen(ticket_id)
            await self.store.add_event(ticket_id, "reopened", actor.id, actor.name)
            self.active_threads[thread.id] = ticket_id
            try:
                await thread.send(f"🔓 Ticket reopened by **{actor.name}**.", allowed_mentions=NO_MENTIONS)
            except discord.HTTPException as error:
                self.log.warning("Could not announce that ticket %s was reopened: %s", ticket_id, error)

    # ---------------------------------------------------------------- members

    @operation
    async def change_member(self, ticket: dict, thread, member, actor: Actor, add: bool):
        async with self._lock("ticket", ticket["id"]):
            if (await self._get(ticket["id"]))["status"] == "closed":
                raise TicketError("This ticket is already closed.", 409)
            if not add and member.id == ticket["opener_id"]:
                raise TicketError("The ticket's owner cannot be removed. Close the ticket instead.")
            if add and thread.parent and missing_permissions(
                thread.parent, member, (("view_channel", ""),)
            ):
                raise TicketError(f"{member.mention} cannot see {thread.parent.mention}, so they cannot join.", 409)
            with explain("change who is in this ticket", "Manage Threads"):
                if thread.archived:
                    await thread.edit(archived=False)
                if add:
                    await thread.add_user(member)
                else:
                    await thread.remove_user(member)
            await self.store.add_event(
                ticket["id"], "member_added" if add else "member_removed", actor.id, actor.name,
                f"{member.display_name[:100]} ({member.id})",
            )

    # ----------------------------------------------------------- housekeeping

    @operation
    async def thread_deleted(self, thread_id: int):
        """Somebody deleted a thread. Close its ticket, if it had one."""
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
            reason = "The thread was deleted"
            await self.store.close(ticket_id, AUTOMATIC.name, reason, thread_deleted=True)
            await self.store.add_event(ticket_id, "closed", None, AUTOMATIC.name, reason)
            guild = self.guild
            if guild is not None:
                await self._post_summary(guild, await self._get(ticket_id))

    async def _note_activity(self, ticket: dict, thread):
        """Messages sent while the bot was away still count as activity."""
        if thread.last_message_id:
            sent = int(discord.utils.snowflake_time(thread.last_message_id).timestamp())
            await self.store.touch(ticket["id"], sent)

    @operation
    async def message_sent(self, thread_id: int):
        ticket_id = self.active_threads.get(thread_id)
        if ticket_id is not None:
            await self.store.touch(ticket_id, now())

    @operation
    async def reconcile(self):
        """Catch up with whatever happened to the threads while the bot was away."""
        for ticket in await self.store.active():
            guild = self.guild
            if guild is None or self.stopping:
                return
            try:
                thread = await self._find_thread(guild, ticket)
            except TicketError as error:
                self.log.warning("Could not check ticket %s: %s", ticket["id"], error)
                continue
            if thread is None:
                await self._thread_gone(ticket["id"])
            else:
                await self._note_activity(ticket, thread)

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
    async def panel(self) -> dict:
        stored = await self.store.panel()
        stored["draft"] = stored["draft"] or DEFAULT_PANEL
        return stored

    @operation
    async def save_panel(self, raw) -> dict:
        panel = validate_panel(raw)
        await self.store.save_draft(panel)
        return panel

    @operation
    async def publish(self, channel, raw=None, always_new: bool = False) -> dict:
        """Post the panel in a channel, or update the one that is already there."""
        if not isinstance(channel, discord.TextChannel):
            raise TicketError("The panel can only be posted in a text channel.")
        missing = missing_permissions(channel, channel.guild.me, POST_PERMISSIONS)
        if missing:
            raise TicketError(f"In #{channel.name} I am missing: {', '.join(missing)}.", 409)

        async with self._panel_lock:
            stored = await self.store.panel()
            panel = validate_panel(raw) if raw is not None else stored["draft"] or DEFAULT_PANEL
            await self.store.save_draft(panel)

            old_message = None
            if stored["message_id"]:
                old_channel = channel.guild.get_channel(stored["channel_id"])
                if old_channel is not None:
                    old_message = old_channel.get_partial_message(stored["message_id"])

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

            await self.store.save_published(panel, channel.id, message.id)

            warning = None
            if old_message is not None and not updated:
                try:
                    await old_message.delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException as error:
                    self.log.warning("Could not delete the previous ticket panel: %s", error)
                    warning = "The previous panel could not be deleted. Its buttons no longer work."
            return {"panel": panel, "updated": updated, "message_id": message.id, "warning": warning}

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
        config = await self.config()
        problems = []

        def add(level: str, text: str):
            problems.append({"level": level, "text": text})

        channel = guild.get_channel(config["ticket_channel_id"])
        if not config["ticket_channel_id"]:
            add("error", "Choose a ticket channel in the plugin's settings.")
        elif channel is None:
            add("error", "The ticket channel no longer exists or the bot cannot see it.")
        elif not isinstance(channel, discord.TextChannel):
            add("error", "The ticket channel must be a normal text channel.")
        else:
            missing = missing_permissions(channel, guild.me, TICKET_CHANNEL_PERMISSIONS)
            if missing:
                add("error", f"In #{channel.name} the bot is missing: {', '.join(missing)}.")

        role = guild.get_role(config["support_role_id"])
        if not config["support_role_id"]:
            add("error", "Choose a support role in the plugin's settings. Until then only administrators are staff.")
        elif role is None:
            add("error", "The support role no longer exists.")
        elif role.is_default():
            add("error", "The support role cannot be @everyone.")
        elif isinstance(channel, discord.TextChannel):
            if not role.mentionable and not channel.permissions_for(guild.me).mention_everyone:
                add("warning", f"@{role.name} will not be notified. Make the role mentionable, or give the bot "
                               f"the Mention Everyone permission in #{channel.name}.")

        log_channel = guild.get_channel(config["log_channel_id"])
        if not config["log_channel_id"]:
            add("warning", "No log channel is set, so summaries of closed tickets are not posted.")
        elif not isinstance(log_channel, (discord.TextChannel, discord.VoiceChannel)):
            add("error", "The log channel no longer exists or is not a text channel.")
        else:
            missing = missing_permissions(log_channel, guild.me, POST_PERMISSIONS)
            if missing:
                add("error", f"In #{log_channel.name} the bot is missing: {', '.join(missing)}.")

        if not (await self.store.panel())["message_id"]:
            add("warning", "No panel is published yet, so members cannot open tickets.")
        return problems

    @operation
    async def options(self) -> list[dict]:
        """Text channels the panel can go to, in the order Discord shows them."""
        guild = self._require_guild()
        return [
            {
                "id": str(channel.id),
                "name": channel.name,
                "category": channel.category.name if channel.category else "",
                "usable": not missing_permissions(channel, guild.me, POST_PERMISSIONS),
            }
            for _, channels in guild.by_category()
            for channel in channels
            if isinstance(channel, discord.TextChannel)
        ]

    @operation
    async def search(self, status: str, category: str, text: str, limit: int, offset: int):
        tickets, total = await self.store.search(status, category, text, limit, offset)
        return tickets, total, await self.store.used_categories()

    @operation
    async def details(self, ticket_id: int) -> tuple[dict, list[dict]]:
        return await self._get(ticket_id), await self.store.events(ticket_id)
