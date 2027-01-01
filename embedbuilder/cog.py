"""Slash commands, presses on buttons and menus, and messages deleted in Discord."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import BuilderError
from .payload import PREFIX, Rendered
from .service import BuilderService
from .spec import CARDS, CLASSIC, EMBED_TEXTS, MAX_ADDRESS, MAX_NAME

NO_MENTIONS = discord.AllowedMentions.none()
MAX_MESSAGE = 2000
MAX_CHOICES = 25
CHANNELS = discord.TextChannel | discord.VoiceChannel | discord.StageChannel | discord.Thread


async def reply(interaction: discord.Interaction, text: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(text[:MAX_MESSAGE], ephemeral=True, allowed_mentions=NO_MENTIONS)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


async def explain(interaction: discord.Interaction, error: Exception, log):
    original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
    if isinstance(original, BuilderError):
        await reply(interaction, f"❌ {original.message}")
    elif isinstance(original, app_commands.MissingPermissions):
        await reply(interaction, "❌ You need the Manage Server permission to do that.")
    else:
        log.error("An Advanced Embed Builder action failed.", exc_info=original)
        await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")


def saved_as(name: str) -> str:
    return (f"It is saved as **{discord.utils.escape_markdown(name)}**. "
            "Change it on the Advanced Embeds page of the dashboard.")


async def show(interaction: discord.Interaction, rendered: Rendered, files: list[discord.File]):
    options = {"content": rendered.content, "embeds": rendered.embeds, "view": rendered.view, "files": files}
    await interaction.followup.send(
        ephemeral=True, allowed_mentions=NO_MENTIONS, **{key: value for key, value in options.items() if value})


class QuickForm(discord.ui.Modal):
    """A simple embed, without opening the dashboard."""

    def __init__(self, service: BuilderService):
        super().__init__(title="Create an embed", timeout=1800)
        self.service = service
        self.heading = discord.ui.TextInput(label="Title", max_length=EMBED_TEXTS["title"], required=False)
        self.body = discord.ui.TextInput(label="Text", style=discord.TextStyle.paragraph, max_length=4000,
                                         required=False)
        self.colour = discord.ui.TextInput(label="Colour", default="#5865F2", max_length=7, required=False)
        self.picture = discord.ui.TextInput(label="Picture", placeholder="https://…", required=False,
                                            max_length=MAX_ADDRESS)
        self.name = discord.ui.TextInput(label="Name, to find it again", required=False, max_length=MAX_NAME)
        for item in (self.heading, self.body, self.colour, self.picture, self.name):
            self.add_item(item)
        service.forms.add(self)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        heading, colour = self.heading.value.strip(), self.colour.value.strip()
        spec = {
            "name": self.name.value.strip() or heading[:MAX_NAME] or "Embed", "layout": CLASSIC,
            "embeds": [{"title": heading, "description": self.body.value, "image": self.picture.value,
                        "colour": f"#{colour.lstrip('#')}" if colour else ""}],
        }
        saved = await self.service.busy(self.service.save(None, None, spec))
        try:
            posted = await self.service.busy(self.service.post(int(saved["message"]["id"]), interaction.channel_id))
        except BuilderError as error:
            raise BuilderError(f"It is saved, but could not be posted. {error.message}", error.status) from None
        await reply(interaction, f"✅ Posted: {posted['url']}\n{saved_as(spec['name'])}")

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await explain(interaction, error, self.service.log)


class BuilderCog(commands.Cog):
    builder = app_commands.Group(
        name="embed-builder", description="Post and change messages from the Advanced Embeds page", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: BuilderService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        await explain(interaction, error, self.service.log)

    async def _names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        try:
            names = await self.service.busy(self.service.names(current))
        except BuilderError:
            return []  # The plugin is restarting.
        return [app_commands.Choice(name=name, value=str(number)) for number, name in names[:MAX_CHOICES]]

    async def _run(self, interaction: discord.Interaction, work):
        await interaction.response.defer(ephemeral=True, thinking=True)
        return await self.service.busy(work)

    # --------------------------------------------------------------- commands

    @builder.command(name="create", description="Write a simple embed and post it in this channel")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def create(self, interaction: discord.Interaction):
        await interaction.response.send_modal(QuickForm(self.service))

    @builder.command(name="post", description="Post a saved message")
    @app_commands.describe(message="The saved message", channel="Where to post it. This channel by default",
                           silent="Post it without a sound or pop-up")
    @app_commands.autocomplete(message=_names)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def post(self, interaction: discord.Interaction, message: str, channel: CHANNELS | None = None,
                   silent: bool = False):
        async def work():
            saved = await self.service.by_name(message)
            return await self.service.post(saved["id"], channel.id if channel else interaction.channel_id,
                                           silent=silent)
        posted = await self._run(interaction, work())
        lines = [f"✅ Posted: {posted['url']}", *(f"⚠️ {warning}" for warning in posted["warnings"])]
        await reply(interaction, "\n".join(lines))

    @builder.command(name="update", description="Make all posted copies look like the saved message does now")
    @app_commands.describe(message="The saved message")
    @app_commands.autocomplete(message=_names)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def update(self, interaction: discord.Interaction, message: str):
        async def work():
            return await self.service.update((await self.service.by_name(message))["id"])
        result = await self._run(interaction, work())
        changed = result["changed"]
        lines = [f"✅ {changed} posted {'copy is' if changed == 1 else 'copies are'} up to date."]
        lines += [f"⚠️ {problem}" for problem in result["failed"]]
        if result["left"]:
            lines.append(f"⏳ {result['left']} are left, because Discord is slow. Use the command again.")
        await reply(interaction, "\n".join(lines))

    @builder.command(name="show", description="Look at a saved message. Only you see it, and its buttons work")
    @app_commands.describe(message="The saved message")
    @app_commands.autocomplete(message=_names)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def show_message(self, interaction: discord.Interaction, message: str):
        async def work():
            saved = await self.service.by_name(message)
            return self.service.private(saved["id"], saved["spec"], interaction.user)
        await show(interaction, *await self._run(interaction, work()))

    @builder.command(name="import", description="Save a copy of a message from this server")
    @app_commands.describe(link="Right-click the message and choose Copy Message Link",
                           name="A name to find it again")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def import_message(self, interaction: discord.Interaction, link: str,
                             name: app_commands.Range[str, 1, MAX_NAME] | None = None):
        async def work():
            found = await self.service.read(link)
            spec = found["spec"] | ({"name": name} if name else {})
            await self.service.save(None, None, spec)
            return spec["name"], found["lost"]
        saved, lost = await self._run(interaction, work())
        await reply(interaction, "\n".join([
            f"✅ {saved_as(saved)}", *(f"⚠️ Left out: {one}" for one in lost)]))

    @builder.command(name="list", description="Show all saved messages")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def list_messages(self, interaction: discord.Interaction):
        overview = await self._run(interaction, self.service.overview())
        lines = []
        for one in overview["messages"]:
            notes = [f"posted {one['posts']}×" if one["posts"] else "not posted"]
            notes += [f"{one['outdated']} out of date"] if one["outdated"] else []
            notes += ["needs attention"] if one["trouble"] else []
            lines.append(f"- **{discord.utils.escape_markdown(one['name'])}** · {', '.join(notes)}")
        text = ""
        for position, line in enumerate(lines):
            if len(text) + len(line) > MAX_MESSAGE - 100:
                text += f"\nand {len(lines) - position} more on the dashboard."
                break
            text += f"\n{line}"
        await reply(interaction, text.strip() or "Nothing is saved yet. Start with `/embed-builder create`, or on the "
                                                 "Advanced Embeds page of the dashboard.")

    # ---------------------------------------------------------------- presses

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type is not discord.InteractionType.component:
            return
        custom_id = interaction.data.get("custom_id", "")
        if not custom_id.startswith(PREFIX):
            return
        try:
            await self._pressed(interaction, custom_id.removeprefix(PREFIX))
        except Exception as error:
            await explain(interaction, error, self.service.log)

    async def _pressed(self, interaction: discord.Interaction, custom_id: str):
        kind, _, rest = custom_id.partition(":")
        saved_id, _, key = rest.partition(":")
        if interaction.guild is None or not saved_id.isdigit():
            raise BuilderError("This button only works on the server.")
        private = interaction.message.flags.ephemeral
        if private:
            await interaction.response.defer()          # It may be replaced by the next page.
        else:
            await interaction.response.defer(ephemeral=True, thinking=True)
        chosen = next(iter(interaction.data.get("values", ())), "")

        async def work():
            result = await self.service.pressed(interaction.user, kind == "m", int(saved_id), key, chosen)
            target = result["show"]
            page = self.service.private(target["id"], target["spec"], interaction.user) if target else None
            return result["texts"], page
        texts, page = await self.service.busy(work())
        # Longer ones than Discord takes were cut already. Each is a message, so that none pushes another out.
        for text in texts:
            await reply(interaction, text)
        if page is None:
            return
        rendered, files = page
        # Discord cannot turn cards back into a message with embeds.
        if private and (rendered.layout == CARDS or not interaction.message.flags.components_v2):
            await interaction.edit_original_response(
                content=rendered.content, embeds=rendered.embeds, view=rendered.view, attachments=files,
                allowed_mentions=NO_MENTIONS)
        else:
            await show(interaction, rendered, files)

    # ------------------------------------------------------- deleted in Discord

    async def _forget(self, work):
        try:
            await self.service.busy(work)
        except BuilderError:
            pass  # The plugin is restarting. Updating finds out as well.

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self._forget(self.service.forget([payload.message_id]))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self._forget(self.service.forget(payload.message_ids))

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        await self._forget(self.service.forget_channel(channel.id))

    @commands.Cog.listener()
    async def on_raw_thread_delete(self, payload: discord.RawThreadDeleteEvent):
        await self._forget(self.service.forget_channel(payload.thread_id))
