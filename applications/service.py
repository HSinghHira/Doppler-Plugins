"""The way of an application from the form to the role. Commands, buttons and the page share this."""

import asyncio
import contextlib
import time
import weakref

import discord

from . import messages, spec
from .errors import ApplicationError
from .store import Store

VERIFIER_ID = "verifier"
PAUSE = 10 * 60              # Between two rounds of catching up.
DAY = 24 * 3600
PER_DAY = 5                  # Applications of one member, so that nobody floods staff by withdrawing and sending.
PAGE = 20
MAX_PANEL_TITLE, MAX_PANEL_TEXT, MAX_NOTE = 200, 2000, 500
FILTERS = {
    "waiting": ("waiting",), "accepted": ("accepted",), "rejected": ("rejected",),
    "all": ("waiting", "accepted", "rejected", "withdrawn", "left"),
}
DASHBOARD = "Dashboard"      # Doppler does not tell plugins who is signed in.

# (attribute on discord.Permissions, name shown in Discord)
# With these, somebody could take over the server. Accepting one wrong person must not be enough for that.
TOO_MUCH = (("administrator", "Administrator"), ("manage_guild", "Manage Server"), ("manage_roles", "Manage Roles"))
# Whoever accepts somebody in Discord needs these as well, if the role has them.
POWERS = (
    ("kick_members", "Kick Members"), ("ban_members", "Ban Members"), ("moderate_members", "Timeout Members"),
    ("manage_channels", "Manage Channels"), ("manage_messages", "Manage Messages"),
    ("manage_threads", "Manage Threads"), ("manage_webhooks", "Manage Webhooks"),
    ("manage_nicknames", "Manage Nicknames"), ("manage_expressions", "Manage Expressions"),
    ("manage_events", "Manage Events"), ("view_audit_log", "View Audit Log"), ("move_members", "Move Members"),
    ("mute_members", "Mute Members"), ("deafen_members", "Deafen Members"),
    ("mention_everyone", "Mention Everyone"),
)
FAILURES = (discord.HTTPException, OSError, TimeoutError)


def has_role(member, role_id: int) -> bool:
    return any(role.id == role_id for role in member.roles)


def days(number: int) -> str:
    return f"{number} day{'' if number == 1 else 's'}"


class ApplicationService:
    def __init__(self, plugin):
        self.bot, self.log, self.settings = plugin.bot, plugin.log, plugin.settings
        self.store = Store(plugin.ctx.db)
        self.positions: dict[int, dict] = {}
        self.has_page = False
        self.open_views = weakref.WeakSet()  # Forms and buttons that must not answer after a reload.
        self.stopping = False
        self._deciding = asyncio.Lock()      # One change to an application at a time.
        self._posting = asyncio.Lock()       # So that staff do not get an application twice.
        self._editing = asyncio.Lock()
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()
        self.positions = await self.store.positions()
        if not self.positions and not await self.store.recall("started"):
            for first in spec.FIRST:
                await self.store.add_position(first)
            self.positions = await self.store.positions()
        await self.store.remember("started", True)

    def begin(self):
        self._task = asyncio.create_task(self._run(), name="applications-background")

    async def stop(self):
        """Refuse new work and let database work finish before Doppler closes the database."""
        self.stopping = True
        for view in list(self.open_views):
            view.stop()
        try:
            await asyncio.wait_for(self._idle.wait(), 5)
        except TimeoutError:
            self.log.warning("Stopped while a request was still running.")
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise ApplicationError("The plugin is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await work
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    def hurry(self):
        """Catch up now, for example because the settings changed."""
        self._wake.set()

    async def _run(self):
        await self.bot.wait_until_ready()
        while not self.stopping:
            self._wake.clear()
            for work in (self.find_gone, self.post_missing, self.forget_answers):
                try:
                    await self.busy(work())
                except Exception:
                    if not self.stopping:
                        self.log.exception("Background work failed.")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), PAUSE)

    async def find_gone(self):
        """Close the applications of members who left while the bot was offline."""
        guild = self.guild
        if guild is None or not guild.chunked:
            return
        for application in await self.store.waiting():
            if guild.get_member(application["user_id"]) is None:
                await self.left(application["user_id"])

    async def post_missing(self):
        """Show staff what could not be posted before."""
        if self.guild is None or not await self.settings.get("review_channel_id"):
            return
        for application in await self.store.waiting():
            if self.stopping:
                return
            if not application["review_message"] and not await self._ask_staff(application["id"]):
                return      # The others would fail as well.

    async def forget_answers(self):
        keep = max(0, min(3650, await self.settings.get("keep_days")))
        if not keep:
            return
        for application in await self.store.with_old_answers(time.time() - keep * DAY):
            if self.stopping:
                return
            await self.store.change(application["id"], answers="[]")
            await self._show_staff(application["id"])

    # ---------------------------------------------------------------- members

    async def is_staff(self, member) -> bool:
        permissions = member.guild_permissions
        if permissions.administrator or permissions.manage_guild:
            return True
        role_id = await self.settings.get("staff_role_id")
        return bool(role_id) and has_role(member, role_id)

    def position(self, position_id) -> dict:
        if (found := self.positions.get(position_id)) is None:
            raise ApplicationError("This position does not exist any more.", 404)
        return found

    async def may_apply(self, member, position_id: int) -> dict:
        """The position. Raises if they may not. Called before the form opens and again when it is sent."""
        position = self.position(position_id)
        name = messages.plain(position["name"])
        if not position["open"]:
            raise ApplicationError(f"Applications for **{name}** are closed at the moment.", 403)
        if not self.has_page and not await self.settings.get("review_channel_id"):
            raise ApplicationError("Applications are not set up yet. Please tell the server's staff.")
        if getattr(member, "pending", False):
            raise ApplicationError("Accept the server's rules first.", 403)
        needed = await self.settings.get("needed_role_id")
        if needed and not has_role(member, needed):
            raise ApplicationError("You do not have the role that is needed to apply.", 403)
        if position["roles"] and all(has_role(member, role_id) for role_id in position["roles"]):
            raise ApplicationError(f"You already have the role for **{name}**.", 409)
        if position["min_days"] and member.joined_at:
            ready = member.joined_at.timestamp() + position["min_days"] * DAY
            if ready > time.time():
                raise ApplicationError(f"For **{name}**, you must have been on this server for "
                                       f"{days(position['min_days'])}. You can apply <t:{int(ready) + 1}:R>.", 403)
        if any(application["position_id"] == position_id for application in await self.store.waiting(member.id)):
            raise ApplicationError(f"Your application for **{name}** is still waiting for staff.", 409)
        wait = max(0, min(365, await self.settings.get("wait_days")))
        if wait and (rejected := await self.store.last_rejection(member.id, position_id)):
            ready = rejected + wait * DAY
            if ready > time.time():
                raise ApplicationError(f"You can apply for **{name}** again <t:{ready + 1}:R>.", 429)
        if await self.store.count_since(member.id, time.time() - DAY) >= PER_DAY:
            raise ApplicationError(f"You can send {PER_DAY} applications in 24 hours. Please try again later.", 429)
        return position

    async def submit(self, member, position_id: int, answers: list[tuple[str, str]]) -> dict:
        async with self._deciding:       # So that two forms at once do not count as two applications.
            position = await self.may_apply(member, position_id)
            application_id = await self.store.add(
                position_id, position["name"], member.id, member.display_name, answers)
        await self._ask_staff(application_id)
        return await self.store.get(application_id)

    async def withdraw(self, member, application_id: int) -> dict:
        async with self._deciding:
            application = await self.store.get(application_id)
            if application is None or application["user_id"] != member.id:
                raise ApplicationError("You have no such application.", 404)
            if application["status"] != "waiting":
                raise ApplicationError("Staff have already decided about it.", 409)
            await self._close(application_id, "withdrawn")
        await self._show_staff(application_id)
        return application

    async def left(self, user_id: int):
        async with self._deciding:
            waiting = await self.store.waiting(user_id)
            for application in waiting:
                await self._close(application["id"], "left")
        for application in waiting:
            await self._show_staff(application["id"])

    async def _close(self, application_id: int, status: str, **values):
        await self.store.change(application_id, status=status, decided_at=int(time.time()), **values)

    # --------------------------------------------------------------- deciding

    async def undecided(self, application_id: int, staff=None) -> dict:
        """The application, if `staff` may decide about it. Without `staff`, the dashboard asks."""
        application = await self.store.get(application_id)
        if application is None:
            raise ApplicationError("That application does not exist any more.", 404)
        if staff is not None and application["user_id"] == staff.id:
            raise ApplicationError("You cannot decide about your own application.", 403)
        if application["status"] != "waiting":
            raise ApplicationError(
                f"This application is not waiting any more: {messages.STATES[application['status']]}.", 409)
        return application

    def role_problem(self, guild, role) -> str | None:
        """Why the bot cannot give this role, or None when it can."""
        if role is None:
            return "One of the roles no longer exists."
        if role.is_default():
            return "@everyone cannot be given."
        if role.managed:
            return f"@{role.name} is managed by Discord or an integration, so nobody can be given it."
        if powers := [name for attribute, name in TOO_MUCH if getattr(role.permissions, attribute)]:
            return f"@{role.name} has {', '.join(powers)}. The bot does not give such roles. Give it by hand."
        if not guild.me.guild_permissions.manage_roles and not guild.me.guild_permissions.administrator:
            return "The bot needs the Manage Roles permission."
        if role >= guild.me.top_role:
            return f"Move the bot's own role above @{role.name} in Server Settings > Roles."
        return None

    def _roles(self, guild, position: dict, staff) -> list:
        roles = [guild.get_role(role_id) for role_id in position["roles"]]
        for role in roles:
            if problem := self.role_problem(guild, role):
                raise ApplicationError(f"The role cannot be given. {problem}", 409)
            if staff is not None and not staff.guild_permissions.administrator:
                lacking = [name for attribute, name in POWERS if getattr(role.permissions, attribute)
                           and not getattr(staff.guild_permissions, attribute)]
                if lacking:
                    raise ApplicationError(f"@{role.name} has permissions that you do not have yourself: "
                                           f"{', '.join(lacking)}. Ask somebody who has them to accept this.", 403)
        return roles

    async def accept(self, application_id: int, staff=None, note="") -> str | None:
        """Give the roles, then store the decision. Returns a warning if something else did not work."""
        note = spec.text(note, "The message", MAX_NOTE)
        guild = self._connected()
        async with self._deciding:
            application = await self.undecided(application_id, staff)
            position = self.position(application["position_id"])
            member = guild.get_member(application["user_id"])
            if member is None:
                raise ApplicationError("This member is not on the server any more.", 409)
            for role in self._roles(guild, position, staff):
                if has_role(member, role.id):
                    continue
                try:
                    await member.add_roles(role, reason=f"Staff Applications: accepted as {position['name']}")
                except FAILURES as error:
                    self.log.warning("Role %s could not be given to %s: %s", role.id, member.id, error)
                    raise ApplicationError(f"Discord did not let the bot give @{role.name}. The application is still "
                                           "waiting, so you can try again.", 502) from None
            await self._close(application_id, "accepted", note=note,
                              decided_by=staff.display_name if staff else DASHBOARD)
        await self._show_staff(application_id)
        parts = [f"🎉 Your application as **{messages.plain(position['name'])}** on {messages.plain(guild.name)} was "
                 "accepted!", position["accepted"], note]
        warnings = [await self._tell(member, "\n\n".join(part for part in parts if part)),
                    await self._announce(member, position)]
        return " ".join(warning for warning in warnings if warning) or None

    async def reject(self, application_id: int, staff=None, note="") -> str | None:
        note = spec.text(note, "The message", MAX_NOTE)
        guild = self._connected()
        async with self._deciding:
            application = await self.undecided(application_id, staff)
            await self._close(application_id, "rejected", note=note,
                              decided_by=staff.display_name if staff else DASHBOARD)
        await self._show_staff(application_id)
        member = guild.get_member(application["user_id"])
        if member is None:
            return None
        content = (f"Your application as **{messages.plain(application['position'])}** on "
                   f"{messages.plain(guild.name)} was not accepted this time.")
        return await self._tell(member, f"{content}\n\n{note}".strip())

    async def delete(self, application_id: int):
        """Forget an application and remove its message. The member keeps their roles."""
        async with self._deciding, self._posting:
            application = await self.store.get(application_id)
            if application is None:
                raise ApplicationError("That application does not exist any more.", 404)
            await self.store.delete(application_id)
        await self._remove(application["review_channel"], application["review_message"])

    # ---------------------------------------------------------------- Discord

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _connected(self) -> discord.Guild:
        if self.guild is None:
            raise ApplicationError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    @staticmethod
    def missing(channel) -> list[str]:
        permissions = channel.permissions_for(channel.guild.me)
        needed = (("view_channel", "View Channel"), ("send_messages", "Send Messages"),
                  ("embed_links", "Embed Links"))
        return [name for key, name in needed if not getattr(permissions, key)]

    def _channel(self, channel_id: int) -> discord.TextChannel:
        channel = self._connected().get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise ApplicationError("The channel is not a text channel or no longer exists.")
        if missing := self.missing(channel):
            raise ApplicationError(f"The bot needs {', '.join(missing)} in #{channel.name}.", 403)
        return channel

    async def _edit(self, channel_id: int, message_id: int, **changes) -> bool:
        """Whether the message still exists, as far as is known."""
        channel = self.guild.get_channel(channel_id) if self.guild else None
        if channel is not None and message_id:
            try:
                await channel.get_partial_message(message_id).edit(**changes)
            except discord.NotFound:
                return False
            except FAILURES as error:
                self.log.warning("A message in #%s could not be changed: %s", channel.name, error)
        return True

    async def _remove(self, channel_id: int, message_id: int):
        channel = self.guild.get_channel(channel_id) if self.guild else None
        if channel is not None and message_id:
            with contextlib.suppress(*FAILURES):
                await channel.get_partial_message(message_id).delete()

    async def shown(self, application_id: int) -> tuple[discord.Embed, discord.ui.View | None]:
        application = await self.store.get(application_id)
        if application is None:
            raise ApplicationError("That application does not exist any more.", 404)
        return messages.review(application, self.guild.get_member(application["user_id"]) if self.guild else None)

    async def _ask_staff(self, application_id: int) -> bool:
        """Post it for staff, if there is a channel that works. The page names what is wrong with it."""
        channel_id = await self.settings.get("review_channel_id")
        if not channel_id:
            return False
        async with self._posting:
            application = await self.store.get(application_id)
            if application is None or application["review_message"] or application["status"] != "waiting":
                return True
            embed, view = await self.shown(application_id)
            role_id = await self.settings.get("staff_role_id")
            content, allowed = None, messages.NO_MENTIONS
            if role_id and await self.settings.get("ping_staff"):
                content = f"<@&{role_id}>"
                allowed = discord.AllowedMentions(everyone=False, users=False, roles=[discord.Object(role_id)])
            try:
                posted = await self._channel(channel_id).send(content, embed=embed, view=view,
                                                              allowed_mentions=allowed)
            except (ApplicationError, *FAILURES) as error:
                self.log.warning("An application could not be posted in channel %s: %s", channel_id, error)
                return False
            await self.store.change(application_id, review_channel=posted.channel.id, review_message=posted.id)
        # Somebody may have decided on the page in the meantime.
        newer = await self.store.get(application_id)
        if newer and newer["status"] != "waiting":
            await self._show_staff(application_id)
        return True

    async def _show_staff(self, application_id: int):
        application = await self.store.get(application_id)
        if application is not None and application["review_message"]:
            embed, view = await self.shown(application_id)
            await self._edit(application["review_channel"], application["review_message"], embed=embed, view=view)

    async def _tell(self, member, content: str) -> str | None:
        """Write to the member. Returns what staff should know if that does not work."""
        if not await self.settings.get("tell_member"):
            return None
        try:
            await member.send(messages.excerpt(content, 2000), allowed_mentions=messages.NO_MENTIONS)
        except FAILURES:
            return f"{member.display_name} does not accept direct messages, so please tell them yourself."
        return None

    async def _announce(self, member, position: dict) -> str | None:
        channel_id = await self.settings.get("announce_channel_id")
        if not channel_id:
            return None
        try:
            await self._channel(channel_id).send(
                f"🎉 Please welcome {member.mention} to the team as **{messages.plain(position['name'])}**!",
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member]))
        except (ApplicationError, *FAILURES) as error:
            why = f" {error.message}" if isinstance(error, ApplicationError) else ""
            return f"It could not be announced.{why}"
        return None

    # ------------------------------------------------------------------ panel

    async def panel(self) -> dict:
        return await self.store.recall("panel") or {
            "channel_id": 0, "message_id": 0, "title": messages.PANEL_TITLE, "text": messages.PANEL_TEXT}

    async def publish(self, channel_id: int, title=None, content=None) -> str:
        """Post the panel and remove the previous one. Returns the channel's name."""
        async with self._editing:
            old = await self.panel()
            title = old["title"] if title is None else spec.line(title, "The title", MAX_PANEL_TITLE, needed=False)
            content = old["text"] if content is None else spec.text(content, "The text", MAX_PANEL_TEXT)
            if not title and not content:
                raise ApplicationError("Write a title or a text.")
            channel = self._channel(channel_id)
            try:
                posted = await channel.send(embed=messages.panel(title, content, self.positions),
                                            view=messages.choices(self.positions),
                                            allowed_mentions=messages.NO_MENTIONS)
            except FAILURES:
                raise ApplicationError(f"The panel could not be posted in #{channel.name}.", 502) from None
            await self.store.remember("panel", {"title": title, "text": content, "channel_id": channel.id,
                                                "message_id": posted.id})
            await self._remove(old["channel_id"], old["message_id"])
            return channel.name

    async def remove_panel(self):
        async with self._editing:
            old = await self.panel()
            self._connected()
            await self.store.remember("panel", {**old, "channel_id": 0, "message_id": 0})
            await self._remove(old["channel_id"], old["message_id"])

    async def _refresh_panel(self):
        panel = await self.panel()
        if not await self._edit(panel["channel_id"], panel["message_id"], view=messages.choices(self.positions),
                                embed=messages.panel(panel["title"], panel["text"], self.positions)):
            await self.store.remember("panel", {**panel, "channel_id": 0, "message_id": 0})

    # -------------------------------------------------------------- positions

    async def save_position(self, position_id: int | None, values) -> dict:
        checked = spec.check(values)
        async with self._editing:
            old = self.position(position_id) if position_id is not None else None
            names = {position["name"].lower() for number, position in self.positions.items() if number != position_id}
            if checked["name"].lower() in names:
                raise ApplicationError("There is already a position with that name.")
            if old is None and len(self.positions) >= spec.MAX_POSITIONS:
                raise ApplicationError(f"There can be at most {spec.MAX_POSITIONS} positions.")
            added = [role_id for role_id in checked["roles"] if old is None or role_id not in old["roles"]]
            if added:
                guild = self._connected()
                for role_id in added:
                    self._assignable(guild, guild.get_role(role_id))
            if position_id is None:
                position_id = await self.store.add_position(checked)
            else:
                await self.store.change_position(position_id, checked)
            self.positions[position_id] = checked
            await self._refresh_panel()
        return {"id": str(position_id)}

    def _assignable(self, guild, role):
        """Raises for a role that can never be given. What can be fixed in Discord is a notice on the page."""
        if role is None:
            raise ApplicationError("That role does not exist.", 404)
        if role.is_default() or role.managed or any(getattr(role.permissions, key) for key, _ in TOO_MUCH):
            raise ApplicationError(self.role_problem(guild, role))

    async def change_position(self, position_id: int, **values):
        """Change single parts, for the commands."""
        position = self.position(position_id)
        merged = {**position, **values}
        await self.save_position(position_id, {**merged, "roles": [str(role_id) for role_id in merged["roles"]]})

    async def delete_position(self, position_id: int):
        async with self._editing, self._deciding:
            self.position(position_id)
            if waiting := sum(application["position_id"] == position_id for application in await self.store.waiting()):
                raise ApplicationError(
                    f"{waiting} application{'s are' if waiting != 1 else ' is'} waiting for this position. "
                    "Decide first. Until then, you can close the position.", 409)
            await self.store.delete_position(position_id)
            del self.positions[position_id]
            await self._refresh_panel()

    # ---------------------------------------------------------------- reading

    async def notices(self) -> list[str]:
        """What is in the way, for the page and for `/application-admin status`."""
        found, guild = [], self.guild
        if guild is None:
            return found
        config = await self.settings.all()
        review = config["review_channel_id"]
        if not review:
            found.append("No channel for new applications is set, so they only appear on this page." if self.has_page
                         else "Choose a channel for new applications in the settings. Until then, nobody can apply.")
        for channel_id, name in ((review, "new applications"), (config["announce_channel_id"], "welcoming new staff")):
            if channel_id:
                try:
                    self._channel(channel_id)
                except ApplicationError as error:
                    found.append(f"Channel for {name}: {error.message}")
        if review and (channel := guild.get_channel(review)) is not None \
                and channel.permissions_for(guild.default_role).view_channel:
            found.append(f"Everybody can see #{channel.name}, and with it all answers. Choose a private channel.")
        for key, name in (("staff_role_id", "role that decides"), ("needed_role_id", "role needed to apply")):
            if config[key] and guild.get_role(config[key]) is None:
                found.append(f"The {name} no longer exists. Choose another one in the settings.")
        staff = guild.get_role(config["staff_role_id"]) if config["staff_role_id"] else None
        if staff and config["ping_staff"] and not staff.mentionable \
                and not guild.me.guild_permissions.mention_everyone:
            found.append(f"@{staff.name} is not notified. Make the role mentionable or give the bot Mention Everyone.")
        opened = [position for position in self.positions.values() if position["open"]]
        plugins = getattr(getattr(self.bot, "plugins", None), "manifests", ())
        if opened and not config["needed_role_id"] and VERIFIER_ID in plugins:
            found.append("Members who are not verified can apply, too. To change that, choose Verifier's verified role "
                         "under \"Who can apply\" in the settings.")
        for position in opened:
            if not position["roles"]:
                found.append(f"{position['name']}: no role is chosen, so accepted members do not get one.")
            problems = [self.role_problem(guild, guild.get_role(role_id)) for role_id in position["roles"]]
            found += [f"{position['name']}: {problem}" for problem in problems if problem]
        return list(dict.fromkeys(found))

    async def overview(self) -> dict:
        guild, panel, counts = self.guild, await self.panel(), await self.store.counts()
        waiting: dict[int, int] = {}
        for application in await self.store.waiting():
            waiting[application["position_id"]] = waiting.get(application["position_id"], 0) + 1
        channels = [] if guild is None else [
            {"id": str(channel.id), "name": channel.name, "category": category.name if category else "",
             "missing": self.missing(channel)}
            for category, channels in guild.by_category() for channel in channels
            if isinstance(channel, discord.TextChannel)
        ]
        roles = [] if guild is None else [
            {"id": str(role.id), "name": role.name, "problem": self.role_problem(guild, role),
             "never": bool(role.managed or any(getattr(role.permissions, key) for key, _ in TOO_MUCH))}
            for role in sorted(guild.roles, reverse=True) if not role.is_default()
        ]
        return {
            "connected": guild is not None,
            "notices": await self.notices(),
            "counts": {status: counts.get(status, 0) for status in FILTERS["all"]},
            "positions": [{"id": str(number), **position, "roles": [str(role_id) for role_id in position["roles"]],
                           "waiting": waiting.get(number, 0)} for number, position in self.positions.items()],
            "panel": {"channel_id": str(panel["channel_id"] or ""), "title": panel["title"], "text": panel["text"],
                      "posted": bool(panel["message_id"])},
            "channels": channels, "roles": roles,
            "emojis": list(spec.EMOJIS),
            "limits": {"positions": spec.MAX_POSITIONS, "name": spec.MAX_NAME, "description": spec.MAX_DESCRIPTION,
                       "accepted": spec.MAX_ACCEPTED, "roles": spec.MAX_ROLES, "days": spec.MAX_DAYS,
                       "questions": spec.MAX_QUESTIONS, "per_form": spec.PER_FORM, "question": spec.MAX_QUESTION,
                       "hint": spec.MAX_HINT, "options": spec.MAX_OPTIONS, "option": spec.MAX_OPTION,
                       "panel_title": MAX_PANEL_TITLE, "panel_text": MAX_PANEL_TEXT, "note": MAX_NOTE},
        }

    async def applications(self, which, before: int) -> dict:
        if which not in FILTERS:
            raise ApplicationError("There is no such list.")
        found = await self.store.page(FILTERS[which], before, PAGE + 1)
        guild = self.guild
        listed = []
        for application in found[:PAGE]:
            member = guild.get_member(application["user_id"]) if guild else None
            listed.append({
                "id": str(application["id"]), "position_id": str(application["position_id"]),
                "position": application["position"],
                "name": member.display_name if member else application["name"], "user_id": str(application["user_id"]),
                "joined_at": int(member.joined_at.timestamp()) if member and member.joined_at else None,
                "account_at": int(member.created_at.timestamp()) if member else None,
                "answers": [{"question": question, "answer": answer} for question, answer in application["answers"]],
                "status": application["status"], "state": messages.STATES[application["status"]],
                "note": application["note"], "decided_by": application["decided_by"],
                "created_at": application["created_at"], "decided_at": application["decided_at"],
            })
        return {"applications": listed, "more": len(found) > PAGE}
