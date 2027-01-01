"""Slash commands."""

import discord
from discord import app_commands
from discord.ext import commands

from .clearing import Job
from .errors import CommandError
from .messages import NO_MENTIONS, plain, roll
from .messages import chance as luck
from .service import CommandService
from .spec import MAX_INPUT, asks_for, describe
from .views import CommandForm, ConfirmClear, StopClear

Voice = discord.VoiceChannel | discord.StageChannel
Writable = discord.TextChannel | discord.VoiceChannel | discord.StageChannel | discord.Thread
ONLY = [
    app_commands.Choice(name="Messages from bots", value="bots"),
    app_commands.Choice(name="Messages with links", value="links"),
    app_commands.Choice(name="Messages with pictures or other files", value="files"),
]
AUDIENCE = {"everyone": "Everyone", "staff": "Manage Messages"}


async def reply(interaction: discord.Interaction, content: str | None = None, *, private: bool = True, **options):
    """Answer whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content, ephemeral=private, allowed_mentions=NO_MENTIONS, **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


def needs(**permissions):
    """Show a command only to people with these permissions, and check them when it is used."""
    def decorate(command):
        command = app_commands.default_permissions(**permissions)(command)
        return app_commands.checks.has_permissions(**permissions)(app_commands.guild_only()(command))
    return decorate


# The name is long, because Doppler refuses a second cog with the same name as another plugin's.
class CommandsCog(commands.Cog, name="Hira Custom Commands"):
    own = app_commands.Group(
        name="custom-command", description="Commands of your own", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: CommandService):
        self.service = service
        # Only the group is registered now. The service adds the others after all plugins have started.
        tools = {command.name: command for command in self.__cog_app_commands__ if command.name != self.own.name}
        self.__cog_app_commands__ = [
            command for command in self.__cog_app_commands__ if command.name == self.own.name
        ]
        service.connect(self, tools, self._build)

    @commands.Cog.listener()
    async def on_connect(self):
        self.service.open()

    async def _failed(self, interaction: discord.Interaction, error: Exception):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            missing = " and ".join(name.replace("_", " ").title().replace("Guild", "Server")
                                   for name in original.missing_permissions)
            await reply(interaction, f"❌ You need the {missing} permission to do that.")
        elif isinstance(original, CommandError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("A command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        await self._failed(interaction, error)

    async def _do(self, interaction: discord.Interaction, work):
        """Work that may take a while, and answers with a text."""
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
        except BaseException:
            work.close()
            raise
        await reply(interaction, await self.service.busy(work))

    # ------------------------------------------------------- the server's own

    def _build(self, command: dict) -> app_commands.Command:
        """A slash command from a spec. What it answers is looked up when it is used."""
        spec, command_id = command["spec"], command["id"]

        async def answer(interaction: discord.Interaction, member=None, text=None):
            try:
                await self.service.busy(self.service.answer(interaction, command_id, member, text))
            except Exception as error:
                await self._failed(interaction, error)

        # Discord shows the options that the function has, so there is one for each combination.
        async def with_both(
            interaction: discord.Interaction, member: discord.User, text: app_commands.Range[str, 1, MAX_INPUT]
        ):
            await answer(interaction, member, text)

        async def with_member(interaction: discord.Interaction, member: discord.User):
            await answer(interaction, member)

        async def with_text(interaction: discord.Interaction, text: app_commands.Range[str, 1, MAX_INPUT]):
            await answer(interaction, None, text)

        async def alone(interaction: discord.Interaction):
            await answer(interaction)

        asks_member, asks_text = asks_for(spec)
        callback = {(True, True): with_both, (True, False): with_member, (False, True): with_text,
                    (False, False): alone}[asks_member, asks_text]
        hints = {"member": "Who it is about"} if asks_member else {}
        if asks_text:
            hints["text"] = "What to fill in"
        built = app_commands.Command(
            name=spec["name"], description=describe(spec), callback=app_commands.describe(**hints)(callback)
        )
        built.guild_only = True
        if spec["who"] == "staff":
            built.default_permissions = discord.Permissions(manage_messages=True)

        @built.error
        async def failed(interaction: discord.Interaction, error: app_commands.AppCommandError):
            await self._failed(interaction, error)

        return built

    async def _names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        if not interaction.permissions.manage_guild:
            return []
        wanted = current.strip().lstrip("/").casefold()
        return [app_commands.Choice(name=f"/{command['spec']['name']}", value=str(command["id"]))
                for command in self.service.commands() if wanted in command["spec"]["name"]][:25]

    def _find(self, command: str) -> dict:
        wanted = command.strip().lstrip("/").casefold()
        for known in self.service.commands():
            if wanted in (str(known["id"]), known["spec"]["name"]):
                return known
        raise CommandError("You have no such command. Choose one of the suggestions.", 404)

    @own.command(name="add", description="Make a command. The dashboard page offers more choices")
    @app_commands.describe(
        private="Show the answer only to whoever uses it", staff_only="Only for members with Manage Messages",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def add(self, interaction: discord.Interaction, private: bool = False, staff_only: bool = False):
        await interaction.response.send_modal(CommandForm(
            self, None, {"private": private, "who": "staff" if staff_only else "everyone"},
        ))

    @own.command(name="edit", description="Change a command's name, description or answer")
    @app_commands.describe(command="Which one")
    @app_commands.autocomplete(command=_names)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def edit(self, interaction: discord.Interaction, command: str):
        found = self._find(command)
        await interaction.response.send_modal(CommandForm(self, found["id"], found["spec"]))

    async def save(self, interaction: discord.Interaction, command_id: int | None, values: dict):
        """What the form of `add` and `edit` does."""
        await interaction.response.defer(ephemeral=True, thinking=True)
        saved = await self.service.busy(self.service.save(command_id, values))
        wait = " It can take a minute until Discord shows it." if saved["waits"] else ""
        await reply(interaction, f"✅ Saved `/{saved['name']}`.{wait}")

    @own.command(name="delete", description="Delete a command")
    @app_commands.describe(command="Which one")
    @app_commands.autocomplete(command=_names)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def delete(self, interaction: discord.Interaction, command: str):
        await self._do(interaction, self._delete(self._find(command)["id"]))

    async def _delete(self, command_id: int) -> str:
        return f"✅ Deleted `/{await self.service.delete(command_id)}`."

    @own.command(name="list", description="Show your commands and any problems")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def show(self, interaction: discord.Interaction):
        overview = self.service.overview()
        lines = [f"⚠️ {overview['problem']}"] if overview["problem"] else []
        for command in overview["commands"]:
            spec = command["spec"]
            who = AUDIENCE.get(spec["who"]) or f"<@&{spec['role_id']}>"
            lines.append(f"`/{spec['name']}` · {who} · used {command['uses']:,} times")
            if command["problem"]:
                lines.append(f"-# ⚠️ {command['problem']}")
        if not overview["commands"]:
            lines.append("There are none yet. Use `/custom-command add` or the dashboard page.")
        lines += [f"⚠️ `/{tool['name']}`: {tool['problem']}" for tool in overview["tools"] if tool["problem"]]
        text = ""
        for line in lines:
            if len(text) + len(line) > 1900:
                text += "\n… and more on the dashboard page."
                break
            text += f"\n{line}"
        await reply(interaction, text.strip())

    # --------------------------------------------------------------- channels

    @app_commands.command(name="clear", description="Delete all messages in this channel, or only some of them")
    @app_commands.describe(
        amount="Only this many, the newest ones", member="Only messages from this person", only="Only some messages",
        pinned="Delete pinned messages, too",
    )
    @app_commands.choices(only=ONLY)
    @needs(manage_messages=True)
    async def clear(
        self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 1000] | None = None,
        member: discord.User | None = None, only: str | None = None, pinned: bool = False,
    ):
        job = Job(channel=interaction.channel, before=interaction.id, actor=interaction.user, amount=amount,
                  member=member, kind=only, pinned=pinned)
        self.service.require(job.channel, "read_message_history", "manage_messages")
        if self.service.clearing.running(job.channel.id):
            raise CommandError("This channel is already being cleared. You can stop that on the dashboard page.")
        if amount:
            await interaction.response.defer(ephemeral=True, thinking=True)
            await StopClear.begin(self.service, job, interaction)
            return
        rest = " Pinned messages are deleted, too." if pinned else " Pinned messages stay."
        view = ConfirmClear(self, job)
        await reply(
            interaction,
            f"⚠️ **Delete {job.target()} in {job.channel.mention}?**{rest} This cannot be undone.\n"
            "-# Panels and other posts from bots count as well. Messages older than 14 days go one by one, "
            "so a busy channel can take hours.", view=view,
        )

    def _text_channel(self, interaction: discord.Interaction, channel) -> discord.TextChannel:
        channel = channel or interaction.channel
        if not isinstance(channel, discord.TextChannel):
            raise CommandError("This works in normal text channels. Choose one with `channel`.")
        theirs = channel.permissions_for(interaction.user)
        if not (theirs.view_channel and theirs.manage_channels):
            raise CommandError(f"You need Manage Channels in {channel.mention}.", 403)
        return channel

    @app_commands.command(name="lock", description="Stop members from writing in a channel. They can still read it")
    @app_commands.describe(channel="Leave empty for this channel", reason="Shown in the channel")
    @needs(manage_channels=True)
    async def lock(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None,
                   reason: app_commands.Range[str, 1, 300] | None = None):
        where = self._text_channel(interaction, channel)
        await self._do(interaction, self.service.lock(where, interaction.user, reason))

    @app_commands.command(name="unlock", description="Undo /lock, so that everything is as before")
    @app_commands.describe(channel="Leave empty for this channel")
    @needs(manage_channels=True)
    async def unlock(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None):
        where = self._text_channel(interaction, channel)
        await self._do(interaction, self.service.unlock(where, interaction.user))

    @app_commands.command(name="say", description="Post a message as the bot")
    @app_commands.describe(message="Write \\n for a new line", channel="Leave empty for this channel")
    @needs(manage_messages=True)
    async def say(self, interaction: discord.Interaction, message: app_commands.Range[str, 1, 2000],
                  channel: Writable | None = None):
        await self._do(interaction, self.service.say(channel or interaction.channel, interaction.user, message))

    @app_commands.command(name="move-all", description="Move everybody from one voice channel to another")
    @app_commands.describe(to="Where to", origin="Where from. Leave empty for the channel you are in")
    @app_commands.rename(origin="from")
    @needs(move_members=True)
    async def move_all(self, interaction: discord.Interaction, to: Voice, origin: Voice | None = None):
        voice = getattr(interaction.user, "voice", None)
        origin = origin or (voice and voice.channel)
        if origin is None:
            raise CommandError("Join a voice channel first, or choose one with `from`.")
        await self._do(interaction, self.service.move_all(origin, to, interaction.user))

    # ---------------------------------------------------------------- for all

    @app_commands.command(name="avatar", description="Show a profile picture in full size")
    @app_commands.describe(member="Leave empty for your own")
    @app_commands.guild_only()
    async def avatar(self, interaction: discord.Interaction, member: discord.User | None = None):
        who = member or interaction.user
        embed = discord.Embed(title=plain(who.display_name)[:256], colour=0x5865F2)
        embed.set_image(url=who.display_avatar.with_size(1024).url)
        await reply(interaction, private=False, embed=embed)

    @app_commands.command(name="roll", description="Roll dice")
    @app_commands.describe(dice="Such as d20 or 2d6+1. Leave empty for one normal dice")
    @app_commands.guild_only()
    async def roll(self, interaction: discord.Interaction, dice: app_commands.Range[str, 1, 20] = "1d6"):
        if (result := roll(dice)) is None:
            raise CommandError("Write dice such as `d20` or `2d6+1`. There can be 20 dice with up to 1,000 sides.")
        rolled, more, total = result
        detail = " + ".join(map(str, rolled))
        if more:
            detail += f" {'+' if more > 0 else '−'} {abs(more)}"
        text = f"🎲 **{total}**"
        if len(rolled) > 1 or more:
            text += f"\n-# {dice.replace(' ', '').lower()}: {detail}"
        await reply(interaction, text, private=False)

    @app_commands.command(name="coin-flip", description="Flip a coin")
    @app_commands.guild_only()
    async def coin_flip(self, interaction: discord.Interaction):
        await reply(interaction, f"🪙 **{luck.choice(('Heads', 'Tails'))}**", private=False)


