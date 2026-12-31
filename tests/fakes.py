"""Stand-ins for Discord. They subclass the real types, because the plugins check them."""

import asyncio
import itertools
from types import SimpleNamespace

import discord
from discord.ext import commands

_ids = itertools.count(1_234_567_890_123_456_701)


def next_id() -> int:
    return next(_ids)


def http_error(kind, status: int, code: int = 0):
    return kind(SimpleNamespace(status=status, reason="fake"), {"code": code, "message": "fake"})


def forbidden():
    return http_error(discord.Forbidden, 403, 50013)


def not_found():
    return http_error(discord.NotFound, 404, 10003)


class Role(discord.Role):
    def __init__(self, guild, name, role_id=None, mentionable=True):
        self.guild = guild
        self.id = role_id or next_id()
        self.name = name
        self.mentionable = mentionable


class Member:
    bot = False

    def __init__(self, guild, name, roles=(), admin=False, manage_guild=False):
        self.id = next_id()
        self.guild = guild
        self.display_name = name
        self.roles = list(roles)
        self.guild_permissions = discord.Permissions(administrator=admin, manage_guild=manage_guild or admin)
        self.mention = f"<@{self.id}>"


class Message:
    def __init__(self, channel, content=None, embed=None, view=None, allowed_mentions=None):
        self.id = next_id()
        self.channel = channel
        self.content = content
        self.embed = embed
        self.buttons = [item.label for item in view.children] if view else []
        self.allowed_mentions = allowed_mentions


class _Sends:
    async def send(self, content=None, *, embed=None, view=None, allowed_mentions=None):
        # Give simultaneous actions a chance to interleave, as real requests do.
        await asyncio.sleep(0)
        if self.send_error:
            raise self.send_error
        message = Message(self, content, embed, view, allowed_mentions)
        if view:
            self.guild.bot._connection.store_view(view, message.id)
        self.messages.append(message)
        return message


class TextChannel(_Sends, discord.TextChannel):
    category = None

    def __init__(self, guild, name):
        self.guild = guild
        self.id = next_id()
        self.name = name
        self.messages = []
        self.send_error = None
        self.denied = {}

    def deny(self, who, *permissions):
        self.denied[who.id] = permissions

    def permissions_for(self, who):
        permissions = discord.Permissions.all()
        permissions.update(**dict.fromkeys(self.denied.get(who.id, ()), False))
        return permissions

    async def create_thread(self, *, name, type, invitable, auto_archive_duration, reason):
        await asyncio.sleep(0)
        thread = Thread(self, name, type, invitable)
        self.guild.all_threads[thread.id] = thread
        return thread

    def get_partial_message(self, message_id):
        channel = self

        class Partial:
            id = message_id

            def __init__(self):
                self.channel = channel

            def _find(self):
                for message in channel.messages:
                    if message.id == message_id:
                        return message
                raise not_found()

            async def edit(self, *, embed, view):
                message = self._find()
                channel.guild.bot._connection.store_view(view, message.id)
                message.embed = embed
                message.buttons = [item.label for item in view.children]

            async def delete(self):
                channel.messages.remove(self._find())

        return Partial()


class Thread(_Sends, discord.Thread):
    parent = None

    def __init__(self, parent, name, kind, invitable):
        self.parent = parent
        self.guild = parent.guild
        self.id = next_id()
        self.name = name
        self._type = kind
        self.invitable = invitable
        self.archived = False
        self.locked = False
        self.last_message_id = None
        self.people = []
        self.messages = []
        self.send_error = None

    def permissions_for(self, who):
        return self.parent.permissions_for(who)

    async def add_user(self, member):
        self.people.append(member)

    async def remove_user(self, member):
        self.people.remove(member)

    async def edit(self, *, archived=None, locked=None):
        await asyncio.sleep(0)
        self.archived = self.archived if archived is None else archived
        self.locked = self.locked if locked is None else locked

    async def delete(self):
        self.guild.all_threads.pop(self.id)


class Guild:
    def __init__(self):
        self.id = next_id()
        self.bot = None
        self.everyone = Role(self, "@everyone", self.id)
        self.roles = [self.everyone]
        self.channels = []
        self.all_threads = {}
        self.me = Member(self, "Doppler")

    def channel(self, name):
        self.channels.append(TextChannel(self, name))
        return self.channels[-1]

    def role(self, name, **options):
        self.roles.append(Role(self, name, **options))
        return self.roles[-1]

    def get_channel(self, channel_id):
        return next((channel for channel in self.channels if channel.id == channel_id), None)

    def get_role(self, role_id):
        return next((role for role in self.roles if role.id == role_id), None)

    def get_thread(self, thread_id):
        thread = self.all_threads.get(thread_id)
        return thread if thread and not thread.archived else None

    def by_category(self):
        return [(None, self.channels)]


class Bot(commands.Bot):
    """A real Bot that never logs in."""

    def __init__(self, guild):
        super().__init__(command_prefix="!", intents=discord.Intents.none())
        self.guild = guild
        guild.bot = self
        self.online = asyncio.Event()
        self.online.set()

    @property
    def guilds(self):
        return [self.guild]

    @property
    def user(self):
        return self.guild.me

    def is_ready(self):
        return self.online.is_set()

    async def wait_until_ready(self):
        await self.online.wait()

    async def fetch_channel(self, channel_id):
        if channel_id not in self.guild.all_threads:
            raise not_found()
        return self.guild.all_threads[channel_id]


class Interaction:
    """Records every answer. `last` is the newest text the member saw."""

    def __init__(self, user, channel, message=None):
        self.user = user
        self.guild = user.guild
        self.permissions = user.guild_permissions
        self.channel = channel
        self.channel_id = channel.id
        self.message = message
        self.answers = []
        self.modal = None
        self.view = None
        self.response = SimpleNamespace(
            is_done=lambda: self._done, defer=self._defer, send_message=self._send, send_modal=self._modal,
            edit_message=self._send,
        )
        self.followup = SimpleNamespace(send=self._send)
        self._done = False

    async def _defer(self, **options):
        assert not self._done
        self._done = True

    async def _send(self, content=None, *, view=None, **options):
        self._done = True
        self.view = view
        self.answers.append(content)

    async def _modal(self, modal):
        self._done = True
        self.modal = modal

    @property
    def last(self):
        return self.answers[-1] if self.answers else None


class TicketsHarness:
    """Drives the plugin through the same buttons, forms and endpoints people use."""

    def __init__(self, doppler, http):
        self.doppler = doppler
        self.bot, self.guild, self.registry = doppler.bot, doppler.guild, doppler.registry
        self._http = http
        self.support = self.guild.channel("support")
        self.logs = self.guild.channel("ticket-log")
        self.staff_role = self.guild.role("Support")
        self.owner = Member(self.guild, "Robin")
        self.stranger = Member(self.guild, "Kim")
        self.staff = Member(self.guild, "Alex", roles=[self.staff_role])
        self.admin = Member(self.guild, "Sam", admin=True)

    @property
    def plugin(self):
        return self.registry.loaded["tickets"].instance

    @property
    def service(self):
        return self.plugin.service

    @property
    def store(self):
        return self.service.store

    async def prepare(self):
        await self.plugin.settings.set("ticket_channel_id", self.support.id)
        await self.plugin.settings.set("support_role_id", self.staff_role.id)
        await self.plugin.settings.set("log_channel_id", self.logs.id)
        await self.service.publish(self.support)
        return self

    @property
    def panel_message(self):
        return next(message for channel in self.guild.channels for message in channel.messages if message.buttons)

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/tickets{path}", **options) as response:
            return response.status, await response.json()

    async def press(self, custom_id, user, channel, message=None):
        """Press a button the way discord.py routes it, by custom id."""
        interaction = Interaction(user, channel, message or SimpleNamespace(id=0))
        views = self.bot._connection._view_store._views
        key = (discord.ComponentType.button.value, custom_id)
        item = views.get(interaction.message.id, {}).get(key) or views.get(None, {}).get(key)
        assert item is not None, f"nothing answers {custom_id}"
        await self._run(item.view, item, interaction)
        return interaction

    @staticmethod
    async def _run(view, item, interaction):
        try:
            await item.callback(interaction)
        except Exception as error:
            await view.on_error(interaction, error, item)

    async def press_panel(self, user, slot=0):
        message = self.panel_message
        return await self.press(f"tickets:open:{slot}", user, message.channel, message)

    async def submit(self, form, user, subject="Help", description="It broke"):
        form.subject._value, form.description._value = subject, description
        interaction = Interaction(user, self.support)
        try:
            await form.on_submit(interaction)
        except Exception as error:
            await form.on_error(interaction, error)
        return interaction

    async def open(self, user=None, **form):
        """Open a ticket and return it with its thread."""
        user = user or self.owner
        pressed = await self.press_panel(user)
        assert pressed.modal, pressed.last
        answer = await self.submit(pressed.modal, user, **form)
        assert "is ready" in answer.last, answer.last
        thread = list(self.guild.all_threads.values())[-1]
        return await self.store.by_thread(thread.id), thread

    async def confirm_close(self, user, thread):
        pressed = await self.press("tickets:close", user, thread)
        if pressed.view is None:
            return pressed
        answer = Interaction(user, thread)
        await self._run(pressed.view, pressed.view.confirm, answer)
        return answer

    async def command(self, name, user, channel, **arguments):
        cog = self.bot.get_cog("TicketsCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]
        interaction = Interaction(user, channel)
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction
