"""Slash commands, and the events that create and delete channels."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import VoiceError
from .service import MAX_BITRATE, MAX_LIMIT, MAX_TEMPLATE, MIN_BITRATE, VoiceService, plain
from .views import (
    COLOUR,
    act_on,
    ask_to_delete,
    claim,
    rename,
    reply,
    report,
    set_bitrate,
    set_limit,
    set_status,
    switch,
)


def _names(people: list[str]) -> str:
    shown = ", ".join(plain(name) for name in people[:15])
    return shown + (f" and {len(people) - 15} more" if len(people) > 15 else "")


class VoiceCog(commands.Cog):
    voice = app_commands.Group(name="voice", description="Your temporary voice channel", guild_only=True)
    staff = app_commands.Group(
        name="voice-admin", description="Set up temporary voice channels", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: VoiceService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            original = VoiceError("You need the Manage Server permission to do that.")
        await report(self.service, interaction, original)

    def _room(self, interaction) -> int:
        return self.service.find(interaction.user, interaction.channel_id)

    # ---------------------------------------------------------------- members

    @voice.command(name="name", description="Rename your voice channel")
    @app_commands.describe(name="The new name")
    async def name(self, interaction: discord.Interaction, name: app_commands.Range[str, 1, 100]):
        await rename(self.service, interaction, self._room(interaction), name)

    @voice.command(name="limit", description="Choose how many people can join your voice channel")
    @app_commands.describe(people="0 for no limit")
    async def limit(self, interaction: discord.Interaction, people: app_commands.Range[int, 0, MAX_LIMIT]):
        await set_limit(self.service, interaction, self._room(interaction), people)

    @voice.command(name="quality", description="Choose how good your voice channel sounds")
    @app_commands.describe(kbps="64 is Discord's default. Boosts allow more than 96.")
    async def quality(self, interaction: discord.Interaction, kbps: app_commands.Range[int, MIN_BITRATE, MAX_BITRATE]):
        await set_bitrate(self.service, interaction, self._room(interaction), kbps)

    @voice.command(name="status", description="Show what you are up to below your channel's name")
    @app_commands.describe(text="Leave empty to remove it")
    async def status(self, interaction: discord.Interaction, text: app_commands.Range[str, 0, 500] = ""):
        await set_status(self.service, interaction, self._room(interaction), text)

    @voice.command(name="lock", description="Only let people in whom you allow")
    async def lock(self, interaction: discord.Interaction):
        await switch(self.service, interaction, self._room(interaction), "locked", True)

    @voice.command(name="unlock", description="Let everybody in again")
    async def unlock(self, interaction: discord.Interaction):
        await switch(self.service, interaction, self._room(interaction), "locked", False)

    @voice.command(name="hide", description="Hide your voice channel from everybody you have not allowed")
    async def hide(self, interaction: discord.Interaction):
        await switch(self.service, interaction, self._room(interaction), "hidden", True)

    @voice.command(name="show", description="Make your voice channel visible again")
    async def show(self, interaction: discord.Interaction):
        await switch(self.service, interaction, self._room(interaction), "hidden", False)

    @voice.command(name="allow", description="Let somebody in, even if the channel is locked or hidden")
    @app_commands.describe(member="Who may join")
    async def allow(self, interaction: discord.Interaction, member: discord.Member):
        await act_on(self.service, interaction, self._room(interaction), "allow", member)

    @voice.command(name="block", description="Keep somebody out of your voice channel")
    @app_commands.describe(member="Who has to stay out")
    async def block(self, interaction: discord.Interaction, member: discord.Member):
        await act_on(self.service, interaction, self._room(interaction), "block", member)

    @voice.command(name="reset", description="Neither allow nor block somebody any more")
    @app_commands.describe(member="Whom to take off both lists")
    async def reset(self, interaction: discord.Interaction, member: discord.Member):
        await act_on(self.service, interaction, self._room(interaction), "reset", member)

    @voice.command(name="kick", description="Remove somebody from your voice channel")
    @app_commands.describe(member="Who has to leave")
    async def kick(self, interaction: discord.Interaction, member: discord.Member):
        await act_on(self.service, interaction, self._room(interaction), "kick", member)

    @voice.command(name="transfer", description="Give your voice channel to somebody in it")
    @app_commands.describe(member="The new owner")
    async def transfer(self, interaction: discord.Interaction, member: discord.Member):
        await act_on(self.service, interaction, self._room(interaction), "transfer", member)

    @voice.command(name="claim", description="Take over the channel you are in if its owner is gone")
    async def claim(self, interaction: discord.Interaction):
        await claim(self.service, interaction, self._room(interaction))

    @voice.command(name="info", description="Show who owns a voice channel and who can join it")
    async def info(self, interaction: discord.Interaction):
        room_id = self._room(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        room = await self.service.describe(room_id)
        access = " and ".join(word for word, on in (("locked", room["locked"]), ("hidden", room["hidden"])) if on)
        lines = [
            f"**Owner:** {plain(room['owner'])}{'' if room['owner_here'] else ' (not here)'}",
            f"**Access:** {access or 'open'}",
            f"**Limit:** {room['limit'] or 'none'}",
            f"**Created:** <t:{room['created_at']}:R>",
        ]
        owner = self.service.rooms.get(room_id)
        # Being blocked is between the owner and staff.
        if owner and owner.owner_id == interaction.user.id or await self.service.is_staff(interaction.user):
            lines += [f"**{key.title()}:** {_names(room[key])}" for key in ("allowed", "blocked") if room[key]]
        await reply(interaction, embed=discord.Embed(
            title=f"🎙️ {plain(room['name'])}"[:256], description="\n".join(lines), color=COLOUR))

    @voice.command(name="panel", description="Post the control panel again")
    async def panel(self, interaction: discord.Interaction):
        room_id = self._room(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.post_panel(room_id, interaction.user)
        await reply(interaction, f"✅ The control panel is in the chat of <#{room_id}>.")

    @voice.command(name="delete", description="Delete your voice channel")
    async def delete(self, interaction: discord.Interaction):
        room_id = self._room(interaction)
        async with self.service.control(room_id, interaction.user):
            pass    # Only asks people who may.
        await ask_to_delete(self.service, interaction, room_id)

    @voice.command(name="forget", description="Forget what is saved for your next channel")
    async def forget(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        had = await self.service.forget_member(interaction.user)
        await reply(interaction, "✅ Your next channel starts fresh." if had else "Nothing is saved for you.")

    # ------------------------------------------------------------------ staff

    @staff.command(name="setup", description="Create a channel that gives whoever joins it a channel of their own")
    @app_commands.describe(
        title="The name of the creator channel", category="Where to put it. Leave empty for a new category.",
        name="What new channels are called. {user} and {number} are replaced.",
        limit="How many people can join each new channel. 0 for no limit.",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def setup(
        self, interaction: discord.Interaction, title: app_commands.Range[str, 1, 100] = "➕ Create a channel",
        category: discord.CategoryChannel | None = None,
        name: app_commands.Range[str, 1, MAX_TEMPLATE] = "{user}'s channel",
        limit: app_commands.Range[int, 0, MAX_LIMIT] = 0,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        hub, _ = await self.service.create_hub(title, category.id if category else None, name=name, user_limit=limit)
        await self._done(interaction, hub, f"✅ Join <#{hub.channel_id}> to try it.")

    @staff.command(name="add", description="Turn a voice channel you have into a creator channel, or change it")
    @app_commands.describe(
        channel="Whoever joins this channel gets one of their own",
        name="What new channels are called. {user} and {number} are replaced.",
        limit="How many people can join each new channel. 0 for no limit.",
        role="Only members with this role can use it",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def add(
        self, interaction: discord.Interaction, channel: discord.VoiceChannel,
        name: app_commands.Range[str, 1, MAX_TEMPLATE] | None = None,
        limit: app_commands.Range[int, 0, MAX_LIMIT] | None = None, role: discord.Role | None = None,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        values = {"name": name, "user_limit": limit, "role_id": role.id if role else None}
        hub = await self.service.save_hub(
            channel.id, **{key: value for key, value in values.items() if value is not None})
        await self._done(interaction, hub, f"✅ Whoever joins <#{hub.channel_id}> gets a channel of their own.")

    async def _done(self, interaction, hub, text: str):
        problems = self.service.hub_problems(interaction.guild, hub, await self.service.config())
        await reply(interaction, "\n".join([text, *(f"⚠️ {problem}" for problem in problems)])[:2000])

    @staff.command(name="remove", description="Stop using a creator channel. The channel itself stays.")
    @app_commands.describe(channel="Which one")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def remove(self, interaction: discord.Interaction, channel: discord.VoiceChannel):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.remove_hub(channel.id)
        await reply(interaction, f"✅ <#{channel.id}> is a normal channel now.")

    @staff.command(name="list", description="Show all creator channels, temporary channels and problems")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def list(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        overview = await self.service.overview()
        lines = [f"⚠️ {note}" for note in overview["notes"]]
        for hub in overview["hubs"]:
            title = f"<#{hub['id']}>" if hub["channel"] else "A deleted channel"
            lines.append(f"{title} · {plain(hub['name'])} · {hub['rooms']} open")
            lines += [f"⚠️ {problem}" for problem in hub["problems"]]
        if not overview["hubs"]:
            lines += ["There are no creator channels yet. Start with `/voice-admin setup`."]
        if overview["rooms"]:
            lines += ["", "**Temporary channels**"]
            lines += [f"<#{room['id']}> · {plain(room['owner'])} · {len(room['people'])} inside"
                      for room in overview["rooms"]]
        text = ""
        for line in lines:
            if len(text) + len(line) > 3900:
                text += "…"
                break
            text += line + "\n"
        await reply(interaction, embed=discord.Embed(title="🎙️ Temp Voice Channels", description=text, color=COLOUR))

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        await self._handle(self.service.moved(member, before, after))

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        await self._handle(self.service.channel_deleted(channel))

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before, after):
        await self._handle(self.service.channel_changed(after))

    @commands.Cog.listener()
    async def on_member_join(self, member):
        await self._handle(self.service.member_joined(member))

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        await self._handle(self.service.member_left(member))

    @commands.Cog.listener()
    async def on_ready(self):
        # After a long interruption, Discord does not repeat what happened in the meantime.
        await self._handle(self.service.look())

    @staticmethod
    async def _handle(work):
        try:
            await work
        except VoiceError:
            pass  # The plugin is stopping.
