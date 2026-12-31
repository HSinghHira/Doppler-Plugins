"""Who may take which roles, and how panels change. Commands and buttons all end up here."""

import asyncio
import functools
from dataclasses import replace
from weakref import WeakValueDictionary

import discord

from .panel import (
    BUTTONS,
    DROPDOWN,
    MAX_DESCRIPTION,
    MAX_LABEL,
    MAX_PANELS,
    MAX_ROLE_DESCRIPTION,
    MAX_ROLES,
    MAX_TITLE,
    Entry,
    Panel,
    RoleError,
    clean_colour,
    clean_emoji,
    clean_line,
    clean_text,
    menu_view,
    panel_embed,
    panel_view,
)
from .store import Store

VERIFIER_ID = "verifier"
NO_MENTIONS = discord.AllowedMentions.none()

# (attribute on discord.Permissions, name shown in Discord)
# A role that anybody can take must not carry these.
STAFF_PERMISSIONS = (
    ("administrator", "Administrator"),
    ("manage_guild", "Manage Server"),
    ("manage_roles", "Manage Roles"),
    ("manage_channels", "Manage Channels"),
    ("manage_messages", "Manage Messages"),
    ("manage_threads", "Manage Threads"),
    ("manage_webhooks", "Manage Webhooks"),
    ("manage_nicknames", "Manage Nicknames"),
    ("manage_expressions", "Manage Expressions"),
    ("manage_events", "Manage Events"),
    ("kick_members", "Kick Members"),
    ("ban_members", "Ban Members"),
    ("moderate_members", "Timeout Members"),
    ("move_members", "Move Members"),
    ("mute_members", "Mute Members"),
    ("deafen_members", "Deafen Members"),
    ("view_audit_log", "View Audit Log"),
    ("mention_everyone", "Mention Everyone"),
)
POST_PERMISSIONS = (
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("embed_links", "Embed Links"),
)


def mentions(role_ids) -> str:
    return ", ".join(f"<@&{role_id}>" for role_id in role_ids)


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest.

    Only for methods called from outside the service: one that started may finish.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise RoleError("Reaction Roles is restarting. Try again in a moment.")
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


class ReactionRolesService:
    def __init__(self, plugin):
        self.bot = plugin.bot
        self.log = plugin.log
        self.settings = plugin.settings
        self.store = Store(plugin.ctx.db)
        self.stopping = False
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._panel_lock = asyncio.Lock()
        self._locks: WeakValueDictionary = WeakValueDictionary()

    async def start(self):
        await self.store.migrate()

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while roles were still being changed.")

    # ------------------------------------------------------------------ rules

    def _require_guild(self) -> discord.Guild:
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        # Without its own member the server is unavailable, and every role would look deleted.
        if guild is None or guild.me is None:
            raise RoleError("The bot is still connecting to Discord. Try again in a moment.")
        return guild

    @property
    def _verifier_installed(self) -> bool:
        # Installed rather than running: turning Verifier off for a moment, or
        # reloading it, must not let everybody who is still unverified in.
        return VERIFIER_ID in self.bot.plugins.manifests

    async def _hold_up(self, guild) -> str | None:
        """Why nobody can choose roles at the moment, for staff, or None."""
        who = await self.settings.get("who")
        if who == "role":
            role = guild.get_role(await self.settings.get("required_role_id"))
            if role is None or role.is_default():
                return "Choose the role that members need in the settings. Until then, nobody can choose roles."
        elif who != "always" and self._verifier_installed:
            return (
                "Verifier is installed, so nobody can choose roles before you decide how to combine the two. In the "
                "settings, set \"Who can choose roles\" to members with Verifier's verified role, or to everyone "
                "also before verification."
            )
        return None

    async def _check_member(self, guild, member):
        """Raise when this member may not choose roles now."""
        if member.pending:
            raise RoleError("Accept the server's rules first. Then you can choose roles.")
        if await self._hold_up(guild):
            raise RoleError("Choosing roles is not set up yet. Please tell an administrator.")
        if await self.settings.get("who") == "role":
            role_id = await self.settings.get("required_role_id")
            if all(role.id != role_id for role in member.roles):
                raise RoleError(f"You need the <@&{role_id}> role before you can choose roles here.")

    async def _role_problem(self, guild, role) -> str | None:
        """Why a role cannot be handed out, or None when it can."""
        if role.is_default():
            return "@everyone cannot be offered, because everybody already has it."
        if role.id == await self.settings.get("required_role_id"):
            return f"@{role.name} is the role that members need before they can choose, so it cannot be offered."
        if role.managed:
            return f"@{role.name} is managed by Discord or an integration, so it cannot be given."
        powers = [name for attribute, name in STAFF_PERMISSIONS if getattr(role.permissions, attribute)]
        if powers:
            return f"@{role.name} is not given because it has staff permissions: {', '.join(powers)}."
        if not guild.me.guild_permissions.manage_roles:
            return "The bot is missing the Manage Roles permission."
        if role >= guild.me.top_role:
            return f"Move the bot's own role above @{role.name} in Server Settings > Roles."
        return None

    async def _usable(self, guild, panel: Panel) -> list[tuple[Entry, discord.Role]]:
        roles = [(entry, guild.get_role(entry.role_id)) for entry in panel.entries]
        return [
            (entry, role) for entry, role in roles
            if role is not None and await self._role_problem(guild, role) is None
        ]

    # --------------------------------------------------------------- choosing

    def _lock(self, user_id: int) -> asyncio.Lock:
        return self._locks.setdefault(user_id, asyncio.Lock())

    @staticmethod
    async def _fresh(guild, user_id: int) -> discord.Member:
        """The member as Discord knows them now.

        An interaction carries the roles from the moment of the press, so two
        quick presses would otherwise get past a panel's limit.
        """
        try:
            return await guild.fetch_member(user_id)
        except discord.NotFound as error:
            raise RoleError("You are no longer on this server.") from error
        except discord.HTTPException as error:
            raise RoleError("Discord did not answer. Try again in a moment.") from error

    async def _change(self, member, add, remove, panel: Panel):
        reason = f"Reaction Roles: chosen on \"{panel.title}\""
        try:
            if add:
                await member.add_roles(*add, reason=reason)
            if remove:
                await member.remove_roles(*remove, reason=reason)
        except discord.HTTPException as error:
            self.log.warning("Discord refused a role change on the panel %r: %s", panel.title, error)
            if isinstance(error, discord.Forbidden):
                raise RoleError(
                    "I am not allowed to change this role. Please tell an administrator that I need the Manage Roles "
                    "permission, and that my own role must be above it."
                ) from error
            raise RoleError("Discord could not change your roles right now. Try again in a moment.") from error

    @operation
    async def toggle(self, user_id: int, message_id: int, role_id: int) -> str:
        """A press on a role's button."""
        guild = self._require_guild()
        async with self._lock(user_id):
            panel = await self.store.by_message(message_id)
            if panel is None:
                raise RoleError("This panel is no longer in use.")
            member = await self._fresh(guild, user_id)
            await self._check_member(guild, member)
            role = guild.get_role(role_id)
            if role is None or panel.entry(role_id) is None:
                raise RoleError("This role is no longer offered here.")
            problem = await self._role_problem(guild, role)
            if problem:
                self.log.warning("A role on the panel %r cannot be given: %s", panel.title, problem)
                raise RoleError("This role cannot be changed at the moment. Please tell an administrator.")

            if role in member.roles:
                await self._change(member, [], [role], panel)
                return f"➖ You no longer have {role.mention}."
            others = [other for _, other in await self._usable(guild, panel) if other in member.roles]
            if panel.limit == 1:
                await self._change(member, [role], others, panel)
                swapped = f" instead of {mentions(other.id for other in others)}" if others else ""
                return f"✅ You now have {role.mention}{swapped}."
            if panel.limit and len(others) >= panel.limit:
                raise RoleError(
                    f"You can have at most {panel.limit} roles from this panel. You have "
                    f"{mentions(other.id for other in others)}. Press one of those first to remove it."
                )
            await self._change(member, [role], [], panel)
            return f"✅ You now have {role.mention}. Press again to remove it."

    @operation
    async def open_menu(self, user_id: int, message_id: int) -> tuple[str, discord.ui.View]:
        """A press on "Choose roles"."""
        guild = self._require_guild()
        panel = await self.store.by_message(message_id)
        if panel is None:
            raise RoleError("This panel is no longer in use.")
        member = await self._fresh(guild, user_id)
        await self._check_member(guild, member)
        usable = await self._usable(guild, panel)
        if not usable:
            raise RoleError("No role can be chosen here at the moment. Please tell an administrator.")
        most = f" You can have at most {panel.limit}." if panel.limit and panel.limit < len(usable) else ""
        held = {role.id for _, role in usable if role in member.roles}
        return f"Select the roles you want and unselect the ones you do not.{most}", menu_view(panel, usable, held)

    @operation
    async def choose(
        self, user_id: int, panel_id: int, offered: set[int], chosen: set[int]
    ) -> tuple[str, discord.ui.View]:
        """A choice in the private menu.

        `offered` is what that menu listed. A role added to the panel since then
        was not turned down, so it is left alone.
        """
        guild = self._require_guild()
        async with self._lock(user_id):
            panel = await self.store.get(panel_id)
            if panel is None:
                raise RoleError("This panel is no longer in use.")
            member = await self._fresh(guild, user_id)
            await self._check_member(guild, member)
            usable = await self._usable(guild, panel)
            held = {role.id for _, role in usable if role in member.roles}
            add = [role for _, role in usable if role.id in chosen & offered and role.id not in held]
            remove = [role for _, role in usable if role.id in (held & offered) - chosen]
            result = (held | {role.id for role in add}) - {role.id for role in remove}
            if add and panel.limit and len(result) > panel.limit:
                raise RoleError(f"You can have at most {panel.limit} roles from this panel. Nothing was changed.")
            await self._change(member, add, remove, panel)
            if not usable:
                raise RoleError("No role can be chosen here at the moment. Please tell an administrator.")
            text = f"✅ Your roles from this panel: {mentions(sorted(result)) or 'none'}."
            missing = chosen - {role.id for _, role in usable}
            if missing:
                text += "\n⚠️ A role you selected is no longer offered."
            return text, menu_view(panel, usable, result)

    # ----------------------------------------------------------------- panels

    async def _find(self, title: str) -> Panel:
        for panel in await self.store.all():
            if panel.title.casefold() == title.strip().casefold():
                return panel
        raise RoleError("There is no panel with that title. `/role-panel list` shows them all.")

    async def _check_title(self, title: str, panel_id: int = 0):
        if any(p.title.casefold() == title.casefold() and p.id != panel_id for p in await self.store.all()):
            raise RoleError("There is already a panel with that title.")

    async def _apply(self, guild, panel: Panel, show) -> str:
        """Preview, save, and update the posted message. Returns warnings, each on a new line.

        The preview comes first because only Discord knows whether an emoji
        exists. If it refuses, nothing is saved.
        """
        panel = self._without_deleted(guild, panel)
        view = panel_view(panel, guild, preview=True)
        try:
            await show(panel_embed(panel), view)
        except discord.HTTPException as error:
            if error.status == 400:
                raise RoleError(
                    "Discord did not accept this, most likely because of an emoji. Nothing was changed."
                ) from error
            raise RoleError("Discord could not show the preview, so nothing was changed. Try again.") from error
        await self.store.save(panel)
        return await self._refresh(guild, panel)

    @staticmethod
    def _without_deleted(guild, panel: Panel) -> Panel:
        return replace(panel, entries=tuple(e for e in panel.entries if guild.get_role(e.role_id) is not None))

    async def _refresh(self, guild, panel: Panel) -> str:
        """Bring the posted message up to date."""
        if not panel.message_id:
            return ""
        channel = guild.get_channel(panel.channel_id)
        try:
            if channel is not None:
                message = channel.get_partial_message(panel.message_id)
                await message.edit(embed=panel_embed(panel), view=panel_view(panel, guild))
                return ""
        except discord.NotFound:
            pass
        except discord.HTTPException as error:
            self.log.warning("Could not update the panel %r: %s", panel.title, error)
            return "\n⚠️ The posted panel could not be updated. Check my permissions there, or post it again."
        await self.store.save(replace(panel, channel_id=0, message_id=0))
        return "\n⚠️ The posted panel was deleted. Post it again with `/role-panel post`."

    @operation
    async def titles(self, text: str) -> list[str]:
        return [panel.title for panel in await self.store.all() if text.casefold() in panel.title.casefold()]

    @operation
    async def create(self, show, title: str, description: str, style: str, limit: int, colour: str | None) -> str:
        guild = self._require_guild()
        panel = Panel(
            title=clean_line(title, "The title", MAX_TITLE, required=True),
            description=clean_text(description, "The description", MAX_DESCRIPTION), style=style, limit=limit,
        )
        if colour is not None:
            panel = replace(panel, colour=clean_colour(colour))
        async with self._panel_lock:
            if len(await self.store.all()) >= MAX_PANELS:
                raise RoleError(f"There can be at most {MAX_PANELS} panels. Delete one first.")
            await self._check_title(panel.title)
            await self._apply(guild, panel, show)
        return f"✅ Created **{panel.title}**. Add roles with `/role-panel add-role`, then post it."

    @operation
    async def edit(
        self, show, title: str, new_title: str | None, description: str | None, style: str | None,
        limit: int | None, colour: str | None,
    ) -> str:
        guild = self._require_guild()
        changes = {}
        if new_title is not None:
            changes["title"] = clean_line(new_title, "The title", MAX_TITLE, required=True)
        if description is not None:
            changes["description"] = clean_text(description, "The description", MAX_DESCRIPTION)
        if style is not None:
            changes["style"] = style
        if limit is not None:
            changes["limit"] = limit
        if colour is not None:
            changes["colour"] = clean_colour(colour)
        if not changes:
            raise RoleError("Choose at least one thing to change.")
        async with self._panel_lock:
            panel = replace(await self._find(title), **changes)
            await self._check_title(panel.title, panel.id)
            warnings = await self._apply(guild, panel, show)
        return f"✅ Changed **{panel.title}**.{warnings}"

    @operation
    async def add_role(
        self, show, staff, title: str, role, label: str | None, emoji: str | None, description: str | None
    ) -> str:
        """Add a role to a panel, or change how it is shown there."""
        guild = self._require_guild()
        problem = await self._role_problem(guild, role)
        if problem:
            raise RoleError(problem)
        # As in Discord itself, nobody hands out a role that they could not give by hand.
        if staff.id != guild.owner_id and role >= staff.top_role:
            raise RoleError(f"You can only offer roles below your own highest role, and @{role.name} is not.")
        changes = {}
        if label is not None:
            changes["label"] = clean_line(label, "The label", MAX_LABEL)
        if emoji is not None:
            changes["emoji"] = clean_emoji(emoji, self.bot)
        if description is not None:
            changes["description"] = clean_line(description, "The role's description", MAX_ROLE_DESCRIPTION)
        async with self._panel_lock:
            panel = self._without_deleted(guild, await self._find(title))
            known = panel.entry(role.id)
            entry = replace(known or Entry(role.id), **changes)
            if known:
                entries = tuple(entry if e.role_id == role.id else e for e in panel.entries)
            elif len(panel.entries) >= MAX_ROLES:
                raise RoleError(f"A panel can have at most {MAX_ROLES} roles. Create another panel.")
            else:
                entries = (*panel.entries, entry)
            panel = replace(panel, entries=entries)
            warnings = await self._apply(guild, panel, show)
        hint = "" if panel.message_id else " Post it with `/role-panel post` when it is ready."
        return f"✅ {'Changed' if known else 'Added'} {role.mention} on **{panel.title}**.{hint}{warnings}"

    @operation
    async def remove_role(self, show, title: str, role) -> str:
        guild = self._require_guild()
        async with self._panel_lock:
            panel = await self._find(title)
            if panel.entry(role.id) is None:
                raise RoleError(f"@{role.name} is not on that panel.")
            panel = replace(panel, entries=tuple(e for e in panel.entries if e.role_id != role.id))
            warnings = await self._apply(guild, panel, show)
        return f"✅ Removed {role.mention} from **{panel.title}**. Members who have it keep it.{warnings}"

    @operation
    async def post(self, channel, title: str) -> str:
        """Post a panel in a channel, and take away the one posted before."""
        guild = self._require_guild()
        if not isinstance(channel, discord.TextChannel):
            raise RoleError("A panel can only be posted in a text channel.")
        granted = channel.permissions_for(guild.me)
        missing = [name for attribute, name in POST_PERMISSIONS if not getattr(granted, attribute)]
        if missing:
            raise RoleError(f"In #{channel.name} I am missing: {', '.join(missing)}.")
        async with self._panel_lock:
            panel = self._without_deleted(guild, await self._find(title))
            if not panel.entries:
                raise RoleError("This panel has no roles yet. Add some with `/role-panel add-role`.")
            try:
                message = await channel.send(
                    embed=panel_embed(panel), view=panel_view(panel, guild), allowed_mentions=NO_MENTIONS
                )
            except discord.HTTPException as error:
                raise RoleError(
                    "Discord did not accept the panel. Check my permissions in this channel, and whether every emoji "
                    "on the panel still exists."
                ) from error
            await self.store.save(replace(panel, channel_id=channel.id, message_id=message.id))
            removed = await self._remove_message(guild, panel)
        text = f"✅ Posted **{panel.title}**."
        if not removed:
            text += "\n⚠️ The previous message could not be deleted. Delete it by hand; its buttons no longer work."
        return text + "".join(f"\n⚠️ {problem}" for problem in await self._problems(guild, panel))

    async def _remove_message(self, guild, panel: Panel) -> bool:
        channel = guild.get_channel(panel.channel_id) if panel.message_id else None
        if channel is None:
            return True
        try:
            await channel.get_partial_message(panel.message_id).delete()
        except discord.NotFound:
            pass
        except discord.HTTPException as error:
            self.log.warning("Could not delete the message of the panel %r: %s", panel.title, error)
            return False
        return True

    @operation
    async def delete(self, title: str, confirmed: bool) -> str:
        guild = self._require_guild()
        async with self._panel_lock:
            panel = await self._find(title)
            if not confirmed:
                return (
                    f"This deletes **{panel.title}** and its posted message. Members keep their roles. "
                    "To go ahead, run the command again with `confirm` set to True."
                )
            await self.store.delete(panel.id)
            removed = await self._remove_message(guild, panel)
        warning = "" if removed else "\n⚠️ Its message could not be deleted. Delete it by hand."
        return f"✅ Deleted **{panel.title}**.{warning}"

    async def _problems(self, guild, panel: Panel) -> list[str]:
        roles = [guild.get_role(entry.role_id) for entry in panel.entries]
        found = [await self._hold_up(guild)]
        found += [await self._role_problem(guild, role) for role in roles if role is not None]
        return list(dict.fromkeys(problem for problem in found if problem))

    @operation
    async def overview(self) -> list[str]:
        """Lines about every panel and anything that is in the way."""
        guild = self._require_guild()
        panels = await self.store.all()
        if not panels:
            return ["There are no panels yet. Create one with `/role-panel create`."]
        hold_up = await self._hold_up(guild)
        lines = [f"⚠️ {hold_up}"] if hold_up else []
        for panel in panels:
            panel = self._without_deleted(guild, panel)
            posted = "not posted"
            if panel.message_id:
                posted = f"https://discord.com/channels/{guild.id}/{panel.channel_id}/{panel.message_id}"
            style = "dropdown menu" if panel.style == DROPDOWN else BUTTONS
            limit = f"at most {panel.limit} each" if panel.limit else "no limit"
            lines.append(f"**{panel.title}** ({style}, {limit}): {posted}")
            lines.append(f"Roles: {mentions(entry.role_id for entry in panel.entries) or 'none yet'}")
            lines += [f"⚠️ {problem}" for problem in await self._problems(guild, panel) if problem != hold_up]
        return lines

    # ----------------------------------------------------------------- events

    @operation
    async def role_changed(self, role_id: int):
        """A role was renamed or deleted, so buttons that show it have to follow."""
        guild = self._require_guild()
        async with self._panel_lock:
            for panel in await self.store.all():
                if panel.entry(role_id) is None:
                    continue
                current = self._without_deleted(guild, panel)
                if current != panel:
                    await self.store.save(current)
                await self._refresh(guild, current)
