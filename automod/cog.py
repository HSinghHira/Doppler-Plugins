"""Slash commands and Discord events."""

import discord
from discord import app_commands
from discord.ext import commands

from . import durations, info
from .checker import EDIT_AGE, Checker
from .errors import ModerationError, Stopping
from .messagelog import MessageLog
from .moderation import MAX_REASON, Actor, Moderation

Reason = app_commands.Range[str, 1, MAX_REASON]
WritableChannel = discord.TextChannel | discord.VoiceChannel | discord.StageChannel | discord.Thread | \
    discord.ForumChannel
MAX_SLOWMODE = 6 * 3600  # Discord's own limit.
DELETE_CHOICES = [
    app_commands.Choice(name="Nothing", value=0), app_commands.Choice(name="The last hour", value=3600),
    app_commands.Choice(name="The last 24 hours", value=86400),
    app_commands.Choice(name="The last 7 days", value=604800),
]


async def reply(interaction: discord.Interaction, text: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(text[:2000], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


def needs(**permissions):
    """Show a command only to people with these permissions, and check them when it is used."""
    def decorate(command):
        command = app_commands.default_permissions(**permissions)(command)
        return app_commands.checks.has_permissions(**permissions)(app_commands.guild_only()(command))
    return decorate


def actor_of(interaction: discord.Interaction) -> Actor:
    user = interaction.user
    return Actor(user.id, getattr(user, "name", None) or user.display_name, user)


class _Cog(commands.Cog):
    def __init__(self, moderation: Moderation, checker: Checker):
        self.moderation = moderation
        self.checker = checker

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            missing = " and ".join(name.replace("_", " ").title().replace("Guild", "Server")
                                   for name in original.missing_permissions)
            await reply(interaction, f"❌ You need the {missing.replace('Moderate', 'Timeout')} permission to do that.")
        elif isinstance(original, ModerationError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.moderation.log.error("A Moderation command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")


# The names are long, because Doppler refuses a second cog with the same name as another plugin's.
class CommandsCog(_Cog, name="Hira Moderation commands"):
    history = app_commands.Group(
        name="history", description="Warnings and punishments of a member", guild_only=True,
        default_permissions=discord.Permissions(moderate_members=True),
    )
    automod = app_commands.Group(
        name="automod", description="Filters for spam, links, banned words and more", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def leave_out(self, names: set[str]):
        """Do not register these commands. The list is what discord.py registers and removes again."""
        self.__cog_app_commands__ = [
            command for command in self.__cog_app_commands__ if command.name not in names
        ]

    async def _act(self, interaction, action: str, user, reason: str | None, **options):
        await interaction.response.defer(ephemeral=True, thinking=True)
        done = await self.moderation.act(action, user, actor_of(interaction), reason or "", **options)
        await reply(interaction, done)

    # ------------------------------------------------------------- punishments

    @app_commands.command(name="warn", description="Warn a member. It is added to their history")
    @app_commands.describe(member="Who to warn", reason="What for. They are told this")
    @needs(moderate_members=True)
    async def warn(self, interaction: discord.Interaction, member: discord.Member, reason: Reason):
        await self._act(interaction, "warn", member, reason)

    @app_commands.command(name="mute", description="Stop a member from writing and speaking")
    @app_commands.describe(
        member="Who to mute", duration="For example 10m, 2h or 7d. Leave empty to mute them until you unmute them",
        reason="What for. They are told this",
    )
    @needs(moderate_members=True)
    async def mute(
        self, interaction: discord.Interaction, member: discord.Member, duration: str | None = None,
        reason: Reason | None = None,
    ):
        await self._act(
            interaction, "mute", member, reason, seconds=durations.parse(duration) if duration else None
        )

    @app_commands.command(name="unmute", description="Let a muted member write and speak again")
    @app_commands.describe(member="Who to unmute", reason="Why. They are told this")
    @needs(moderate_members=True)
    async def unmute(self, interaction: discord.Interaction, member: discord.User, reason: Reason | None = None):
        await self._act(interaction, "unmute", member, reason)

    @app_commands.command(name="kick", description="Remove a member. They can come back with an invite")
    @app_commands.describe(member="Who to kick", reason="What for. They are told this")
    @needs(kick_members=True)
    async def kick(self, interaction: discord.Interaction, member: discord.Member, reason: Reason | None = None):
        await self._act(interaction, "kick", member, reason)

    @app_commands.command(name="ban", description="Ban somebody, for a time or for good")
    @app_commands.describe(
        user="Who to ban. An ID works for people who are not here",
        duration="For example 12h, 7d or 30d. Leave empty to ban them until you unban them",
        reason="What for. They are told this", delete_messages="Which of their messages to delete",
    )
    @app_commands.choices(delete_messages=DELETE_CHOICES)
    @needs(ban_members=True)
    async def ban(
        self, interaction: discord.Interaction, user: discord.User, duration: str | None = None,
        reason: Reason | None = None, delete_messages: int = 0,
    ):
        await self._act(
            interaction, "ban", user, reason, seconds=durations.parse(duration) if duration else None,
            delete_seconds=delete_messages,
        )

    @app_commands.command(name="unban", description="Let a banned person come back")
    @app_commands.describe(user="Their ID or username", reason="Why")
    @needs(ban_members=True)
    async def unban(self, interaction: discord.Interaction, user: str, reason: Reason | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        banned = await self.moderation.find_banned(user)
        await reply(interaction, await self.moderation.act("unban", banned, actor_of(interaction), reason or ""))

    @unban.autocomplete("user")
    async def _suggest_banned(self, interaction: discord.Interaction, current: str):
        # Discord offers this to everybody who sees the command, before the check above runs.
        if self.moderation.work.stopping or not interaction.permissions.ban_members:
            return []
        with self.moderation.work.one():
            people = await self.moderation.store.find_users(current[:100], 25, "ban")
        return [app_commands.Choice(name=person["name"][:100], value=str(person["id"])) for person in people]

    # ----------------------------------------------------------------- history

    @history.command(name="show", description="Show a member's warnings and punishments")
    @app_commands.describe(user="Whose history. An ID works for people who are not here")
    @app_commands.checks.has_permissions(moderate_members=True)
    async def history_show(self, interaction: discord.Interaction, user: discord.User):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.moderation.history(user))

    @history.command(name="remove", description="Remove one entry, for example a warning given by mistake")
    @app_commands.describe(entry="The number of the entry, without #")
    @app_commands.checks.has_permissions(moderate_members=True)
    async def history_remove(self, interaction: discord.Interaction, entry: app_commands.Range[int, 1, 2**53 - 1]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.moderation.remove_case(entry, actor_of(interaction)))

    @history.command(name="clear", description="Delete everything that is stored about somebody")
    @app_commands.describe(
        user="Whose history. An ID works for people who are not here", confirm="Set this to True to go ahead",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def history_clear(self, interaction: discord.Interaction, user: discord.User, confirm: bool = False):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not confirm:
            await reply(
                interaction, f"This deletes all entries and saved messages of {user.mention} for good. To go ahead, "
                             "run the command again with `confirm` set to True.",
            )
            return
        await reply(interaction, await self.moderation.forget(user.id, actor_of(interaction)))

    # ---------------------------------------------------------------- channels

    @app_commands.command(name="purge", description="Delete the newest messages in this channel")
    @app_commands.describe(amount="How many", member="Only delete messages from this person")
    @needs(manage_messages=True)
    async def purge(
        self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 500],
        member: discord.User | None = None,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(
            interaction, await self.moderation.purge(interaction.channel, amount, member, actor_of(interaction))
        )

    @app_commands.command(name="slowmode", description="Limit how often members can write in a channel")
    @app_commands.describe(
        interval="Time between two messages, for example 10s or 5m. Write off to end it",
        channel="Leave empty for this channel",
    )
    @needs(manage_channels=True)
    async def slowmode(
        self, interaction: discord.Interaction, interval: str, channel: WritableChannel | None = None
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        off = interval.strip().casefold() in ("off", "0", "0s")
        seconds = 0 if off else durations.parse(interval, MAX_SLOWMODE)
        await reply(
            interaction,
            await self.moderation.slowmode(channel or interaction.channel, seconds, actor_of(interaction)),
        )

    # ------------------------------------------------------------- information

    # These only show what everybody can see in Discord, so admins may offer them to all members
    # under Server Settings > Integrations. The history is only added for staff.

    @app_commands.command(name="user-info", description="Show when somebody joined, their roles and their history")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    async def user_info(self, interaction: discord.Interaction, user: discord.User):
        with self.moderation.work.one():
            embed = await info.about_user(self.moderation, user, interaction.permissions.moderate_members)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="role-info", description="Show a role's members, permissions and age")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    async def role_info(self, interaction: discord.Interaction, role: discord.Role):
        await interaction.response.send_message(embed=info.about_role(role), ephemeral=True)

    @app_commands.command(name="server-info", description="Show this server's owner, age and size")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    async def server_info(self, interaction: discord.Interaction):
        await interaction.response.send_message(embed=info.about_server(interaction.guild), ephemeral=True)

    # ----------------------------------------------------------------- filters

    @automod.command(name="status", description="Show the filters, and anything that keeps them from working")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.checker.status())

    @automod.command(name="test", description="Check what the filters say about a text, without posting it")
    @app_commands.describe(text="The text to check")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def test(self, interaction: discord.Interaction, text: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.checker.test(text))

    @automod.command(name="ignore", description="Choose a channel or category that all filters leave alone")
    @app_commands.describe(
        channel="The channel, or a category for all channels in it",
        ignored="Set this to False to check the channel again",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def ignore(self, interaction: discord.Interaction, channel: discord.abc.GuildChannel, ignored: bool = True):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.checker.ignore(channel, ignored))

    @automod.command(name="immune", description="Choose a role whose members cannot be punished")
    @app_commands.describe(role="The role", immune="Set this to False to take it off the list again")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def immune(self, interaction: discord.Interaction, role: discord.Role, immune: bool = True):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.checker.immune(role, immune))


class EventsCog(_Cog, name="Hira Moderation events"):
    def __init__(self, moderation: Moderation, checker: Checker, messages: MessageLog):
        super().__init__(moderation, checker)
        self.messages = messages

    @staticmethod
    async def _unless_stopping(work):
        try:
            await work
        except Stopping:
            pass

    @commands.Cog.listener("on_message")
    async def keep_copy(self, message: discord.Message):
        await self._unless_stopping(self.messages.remember(message))

    @commands.Cog.listener("on_message")
    async def check_message(self, message: discord.Message):
        await self._unless_stopping(self.checker.check(message))

    # The raw events, because the others only cover messages the bot still remembers.
    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent):
        edited_at = payload.message.edited_at
        if edited_at is not None and (discord.utils.utcnow() - edited_at).total_seconds() < EDIT_AGE:
            await self._unless_stopping(self.checker.check(payload.message, edited=True))
            await self._unless_stopping(self.messages.edited(payload.message))

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self._unless_stopping(self.messages.deleted([payload.message_id]))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self._unless_stopping(self.messages.deleted(payload.message_ids))

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        await self._unless_stopping(self.moderation.returned(member))

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if before.timed_out_until != after.timed_out_until:
            await self._unless_stopping(self.moderation.timeout_changed(after))

    @commands.Cog.listener()
    async def on_member_unban(self, guild: discord.Guild, user: discord.User):
        await self._unless_stopping(self.moderation.unbanned(user))
