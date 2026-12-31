"""Who may take which roles, and how panels change. Commands and buttons all end up here."""

import asyncio
import functools
import time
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
    MAX_TITLE,
    REACTIONS,
    Entry,
    Panel,
    RoleError,
    check_panel,
    clean_colour,
    clean_emoji,
    clean_line,
    clean_text,
    emoji_key,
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
REACTION_PERMISSIONS = (
    *POST_PERMISSIONS,
    ("read_message_history", "Read Message History"),
    ("add_reactions", "Add Reactions"),
    ("manage_messages", "Manage Messages"),  # To take back a member's earlier choice.
)
NEW_ROLE = -1  # On the dashboard page: create a role with the entry's label as its name.
OWN_REMOVAL_SECONDS = 30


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
        # Reactions this plugin just took away. Discord reports them like any
        # other, and they must not cost anybody a role.
        self._own_removals: dict[tuple[int, int, str], float] = {}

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

    # -------------------------------------------------------------- reactions

    @operation
    async def reacted(self, user_id: int, channel_id: int, message_id: int, emoji: str):
        """Somebody added a reaction to any message."""
        if await self._reaction_entry(message_id, emoji) is None:
            return
        guild = self._require_guild()
        message = guild.get_channel(channel_id).get_partial_message(message_id)
        async with self._lock(user_id):
            panel, entry = await self._reaction_entry(message_id, emoji) or (None, None)
            if panel is None:
                return
            member = await self._fresh(guild, user_id)
            if member.bot:
                return
            try:
                await self._check_member(guild, member)
                others = [other for other in panel.entries if other != entry] if panel.limit else []
                held = {role.id for role in member.roles}
                await self._take_choice(guild, member, panel, entry, others)
            except RoleError as error:
                # There is no private way to answer a reaction, so it disappears.
                self.log.info("A reaction on the panel %r was taken back: %s", panel.title, error.message)
                await self._take_back(message, user_id, [entry.emoji])
                return
            if others:
                await self._take_back(message, user_id, await self._earlier(message, held, others))

    async def _reaction_entry(self, message_id: int, emoji: str) -> tuple[Panel, Entry] | None:
        panel = await self.store.by_message(message_id)
        entry = panel.entry_for(emoji) if panel and panel.style == REACTIONS else None
        return (panel, entry) if entry else None

    async def _take_choice(self, guild, member, panel: Panel, entry: Entry, others: list[Entry]):
        add = []
        if entry.role_id:
            role = guild.get_role(entry.role_id)
            problem = await self._role_problem(guild, role) if role else "A role no longer exists."
            if problem:
                raise RoleError(problem)
            add = [role] if role not in member.roles else []
        taken = {other.role_id for other in others}
        remove = [role for _, role in await self._usable(guild, panel) if role.id in taken and role in member.roles]
        await self._change(member, add, remove, panel)

    @staticmethod
    async def _earlier(message, held: set[int], others: list[Entry]) -> list[str]:
        """The emojis this member may have chosen before.

        Their roles tell for answers with a role. For the rest, every emoji that
        somebody other than the bot used has to be tried.
        """
        found = [other.emoji for other in others if other.role_id in held]
        votes = {emoji_key(other.emoji): other.emoji for other in others if not other.role_id}
        if votes:
            try:
                reactions = (await message.fetch()).reactions
            except discord.HTTPException:
                return found
            for reaction in reactions:
                emoji = votes.get(emoji_key(str(reaction.emoji)))
                if emoji and reaction.count > int(reaction.me):
                    found.append(emoji)
        return found

    async def _take_back(self, message, user_id: int, emojis: list[str]):
        now = time.monotonic()
        self._own_removals = {key: until for key, until in self._own_removals.items() if until > now}
        for emoji in emojis:
            key = (message.id, user_id, emoji_key(emoji))
            self._own_removals[key] = now + OWN_REMOVAL_SECONDS
            try:
                await message.remove_reaction(emoji, discord.Object(user_id))
            except discord.HTTPException as error:
                self._own_removals.pop(key, None)
                if not isinstance(error, discord.NotFound):
                    self.log.warning("Could not take back a reaction. I need Manage Messages there: %s", error)

    @operation
    async def unreacted(self, user_id: int, message_id: int, emoji: str):
        """Somebody's reaction was removed from any message."""
        if self._own_removals.pop((message_id, user_id, emoji_key(emoji)), 0) > time.monotonic():
            return
        if await self._reaction_entry(message_id, emoji) is None:
            return
        guild = self._require_guild()
        async with self._lock(user_id):
            panel, entry = await self._reaction_entry(message_id, emoji) or (None, None)
            role = guild.get_role(entry.role_id) if entry else None
            if role is None or await self._role_problem(guild, role):
                return
            member = await self._fresh(guild, user_id)
            if not member.bot and role in member.roles:
                await self._change(member, [], [role], panel)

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
        check_panel(panel)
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

    async def _add_reactions(self, message, panel: Panel):
        """Add the reactions that are missing, and clear those that are no longer on the panel."""
        wanted = {emoji_key(entry.emoji): entry.emoji for entry in panel.entries} if panel.style == REACTIONS else {}
        present = {emoji_key(str(reaction.emoji)): reaction for reaction in message.reactions if reaction.me}
        for key, reaction in present.items():
            if key not in wanted:
                await message.clear_reaction(reaction.emoji)
        for key, emoji in wanted.items():
            if key in present:
                continue
            try:
                await message.add_reaction(emoji)
            except discord.HTTPException as error:
                if error.status == 400:
                    raise RoleError(f"Discord does not accept {emoji} as an emoji. Choose another one.") from error
                raise

    @staticmethod
    def _without_deleted(guild, panel: Panel) -> Panel:
        return replace(panel, entries=tuple(
            e for e in panel.entries if not e.role_id or guild.get_role(e.role_id) is not None
        ))

    async def _refresh(self, guild, panel: Panel) -> str:
        """Bring the posted message up to date."""
        if not panel.message_id:
            return ""
        channel = guild.get_channel(panel.channel_id)
        try:
            if channel is not None:
                message = channel.get_partial_message(panel.message_id)
                edited = await message.edit(embed=panel_embed(panel), view=panel_view(panel, guild))
                await self._add_reactions(edited, panel)
                return ""
        except RoleError as error:
            return f"\n⚠️ {error.message}"
        except discord.NotFound:
            pass
        except discord.HTTPException as error:
            self.log.warning("Could not update the panel %r: %s", panel.title, error)
            return (
                "\n⚠️ The posted panel could not be updated. Check my permissions there and the emojis."
            )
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
        async with self._panel_lock:
            panel = self._without_deleted(guild, await self._find(title))
            self._check_channel(guild, channel, panel)
            _, warnings = await self._post(guild, channel, panel)
        text = f"✅ Posted **{panel.title}**.{warnings}"
        return text + "".join(f"\n⚠️ {problem}" for problem in await self._problems(guild, panel))

    @staticmethod
    def missing_permissions(guild, channel, style: str) -> list[str]:
        granted = channel.permissions_for(guild.me)
        wanted = REACTION_PERMISSIONS if style == REACTIONS else POST_PERMISSIONS
        return [name for attribute, name in wanted if not getattr(granted, attribute)]

    def _check_channel(self, guild, channel, panel: Panel):
        if not isinstance(channel, discord.TextChannel):
            raise RoleError("A panel can only be posted in a text channel.")
        missing = self.missing_permissions(guild, channel, panel.style)
        if missing:
            raise RoleError(f"In #{channel.name} I am missing: {', '.join(missing)}.")
        if not panel.entries:
            raise RoleError("This panel has no roles yet. Add some on the dashboard or with `/role-panel add-role`.")

    async def _post(self, guild, channel, panel: Panel) -> tuple[Panel, str]:
        """Post a panel, save where it is, and take away its earlier message."""
        try:
            message = await channel.send(
                embed=panel_embed(panel), view=panel_view(panel, guild), allowed_mentions=NO_MENTIONS
            )
        except discord.HTTPException as error:
            raise RoleError(
                "Discord did not accept the panel. Check my permissions in this channel, and whether every emoji "
                "on the panel still exists."
            ) from error
        try:
            await self._add_reactions(message, panel)
        except (RoleError, discord.HTTPException) as error:
            await self._remove_message(guild, replace(panel, channel_id=channel.id, message_id=message.id))
            if isinstance(error, RoleError):
                raise
            raise RoleError("Discord did not let me add the reactions. Check my permissions there.") from error
        posted = await self.store.save(replace(panel, channel_id=channel.id, message_id=message.id))
        if await self._remove_message(guild, panel):
            return posted, ""
        return posted, "\n⚠️ The previous message could not be deleted. Delete it by hand; it no longer works."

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
            style = {REACTIONS: "emoji reactions", DROPDOWN: "dropdown menu"}.get(panel.style, BUTTONS)
            limit = f"at most {panel.limit} each" if panel.limit else "no limit"
            lines.append(f"**{panel.title}** ({style}, {limit}): {posted}")
            lines.append(f"Roles: {mentions(entry.role_id for entry in panel.entries if entry.role_id) or 'none yet'}")
            lines += [f"⚠️ {problem}" for problem in await self._problems(guild, panel) if problem != hold_up]
        return lines

    # -------------------------------------------------------------- dashboard

    @property
    def guild(self) -> discord.Guild | None:
        try:
            return self._require_guild()
        except RoleError:
            return None

    @operation
    async def page(self) -> tuple[str | None, list[tuple[Panel, list[str]]]]:
        """What is in the way of everything, and each panel with its own problems."""
        guild, panels = self._require_guild(), await self.store.all()
        hold_up = await self._hold_up(guild)
        return hold_up, [
            (panel, [problem for problem in await self._problems(guild, panel) if problem != hold_up])
            for panel in panels
        ]

    @operation
    async def role_choices(self) -> list[tuple[discord.Role, str | None]]:
        guild = self._require_guild()
        return [
            (role, await self._role_problem(guild, role))
            for role in sorted(guild.roles, reverse=True) if not role.is_default()
        ]

    @operation
    async def save_panel(self, panel_id: int, wanted: Panel, channel_id: int) -> tuple[int, str]:
        """Save what the page sent, and post it when a channel is given. Returns the panel's ID and warnings."""
        guild = self._require_guild()
        async with self._panel_lock:
            before = await self.store.get(panel_id) if panel_id else Panel(title="")
            if before is None:
                raise RoleError("This message was deleted in the meantime.", 404)
            if not panel_id and len(await self.store.all()) >= MAX_PANELS:
                raise RoleError(f"There can be at most {MAX_PANELS} panels. Delete one first.")
            await self._check_title(wanted.title, panel_id)
            panel = replace(wanted, id=before.id, channel_id=before.channel_id, message_id=before.message_id)
            await self._check_entries(guild, panel)
            channel = guild.get_channel(channel_id) if channel_id else None
            if channel_id or panel.message_id:
                target = channel if channel_id else guild.get_channel(panel.channel_id)
                if channel_id or target is not None:
                    self._check_channel(guild, target, panel)

            created: list[discord.Role] = []
            try:
                panel = await self._create_roles(guild, panel, created)
                if channel is not None and (not panel.message_id or channel.id != panel.channel_id):
                    panel, warnings = await self._post(guild, channel, panel)
                else:
                    panel = await self.store.save(panel)
                    warnings = await self._refresh(guild, panel)
                    if channel is not None and not (await self.store.get(panel.id)).message_id:
                        # Somebody deleted the message by hand, so this is a new start.
                        panel = replace(panel, channel_id=0, message_id=0)
                        panel, warnings = await self._post(guild, channel, panel)
            except Exception:
                await self._delete_roles(created)
                raise
        return panel.id, warnings.strip().replace("⚠️ ", "").replace("`", "")

    async def _check_entries(self, guild, panel: Panel):
        # Several new roles are not the same role twice.
        check_panel(replace(panel, entries=tuple(
            replace(entry, role_id=-index) if entry.role_id == NEW_ROLE else entry
            for index, entry in enumerate(panel.entries, start=1)
        )))
        for entry in panel.entries:
            if entry.role_id == NEW_ROLE:
                if not entry.label:
                    raise RoleError("Enter a text for every new role. It becomes the role's name.")
                if not guild.me.guild_permissions.manage_roles:
                    raise RoleError("The bot is missing the Manage Roles permission.")
            elif entry.role_id:
                role = guild.get_role(entry.role_id)
                problem = await self._role_problem(guild, role) if role else "A chosen role no longer exists."
                if problem:
                    raise RoleError(problem)

    async def _create_roles(self, guild, panel: Panel, created: list) -> Panel:
        entries = []
        for entry in panel.entries:
            if entry.role_id == NEW_ROLE:
                try:
                    role = await guild.create_role(name=entry.label, reason=f"Reaction Roles: for \"{panel.title}\"")
                except discord.HTTPException as error:
                    raise RoleError(f"Discord did not let me create the role {entry.label}.") from error
                created.append(role)
                entry = replace(entry, role_id=role.id, label="")
            entries.append(entry)
        # Discord announces new roles separately, and nothing works before that.
        for _ in range(50):
            if all(guild.get_role(role.id) for role in created):
                return replace(panel, entries=tuple(entries))
            await asyncio.sleep(0.1)
        raise RoleError("Discord is slow to create the roles. Try again in a moment.", 503)

    async def _delete_roles(self, roles):
        for role in roles:
            try:
                await role.delete(reason="Reaction Roles: the message could not be saved")
            except discord.HTTPException as error:
                self.log.warning("Could not delete the unused role %r: %s", role.name, error)

    @operation
    async def delete_panel(self, panel_id: int) -> str:
        guild = self._require_guild()
        async with self._panel_lock:
            panel = await self.store.get(panel_id)
            if panel is None:
                return ""
            await self.store.delete(panel.id)
            removed = await self._remove_message(guild, panel)
        return "" if removed else "Its message in Discord could not be deleted. Delete it by hand."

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
