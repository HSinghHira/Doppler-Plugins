"""Stand-ins for Discord. They subclass the real types, because the plugins check them."""

import asyncio
import itertools
from datetime import timedelta
from types import SimpleNamespace

import discord
from discord.ext import commands

from dopplerbot import database

_ids = itertools.count(1_234_567_890_123_456_701)


def next_id() -> int:
    return next(_ids)


def http_error(kind, status: int, code: int = 0):
    return kind(SimpleNamespace(status=status, reason="fake"), {"code": code, "message": "fake"})


def forbidden():
    return http_error(discord.Forbidden, 403, 50013)


def not_found():
    return http_error(discord.NotFound, 404, 10003)


async def settle(registry, rounds: int = 40):
    """Wait until background work is done, which is when nothing has used a database for a while.

    Counting only quiet rounds makes this work on a slow disk, where a fixed time would be too short.
    """
    quiet = 0
    async with asyncio.timeout(20):
        while quiet < rounds:
            await asyncio.sleep(0.001)
            databases = [loaded.instance.ctx._db for loaded in registry.loaded.values()]
            locks = [database._db_lock, *(db._lock for db in databases if db)]
            quiet = 0 if any(lock.locked() for lock in locks) else quiet + 1


class Role(discord.Role):
    def __init__(self, guild, name, role_id=None, mentionable=True, position=1, permissions=0):
        self.guild = guild
        self.id = role_id or next_id()
        self.name = name
        self.mentionable = mentionable
        self.position = position
        self._permissions = permissions
        self._colour = 0
        self.managed = False
        self.tags = None


class Member:
    bot = False
    pending = False
    avatar = "a picture"

    def __init__(self, guild, name, roles=(), admin=False, manage_guild=False, age_days=400, joined_days=0):
        self.id = next_id()
        self.created_at = discord.utils.utcnow() - timedelta(days=age_days)
        self.joined_at = discord.utils.utcnow() - timedelta(days=joined_days)
        self.public_flags = discord.PublicUserFlags()
        self.role_error = None
        self.kicked = None
        self.guild = guild
        self.display_name = name
        self.roles = list(roles)
        self.guild_permissions = discord.Permissions(administrator=admin, manage_guild=manage_guild or admin)
        self.mention = f"<@{self.id}>"

    @property
    def top_role(self):
        return max(self.roles, default=self.guild.everyone)

    async def add_roles(self, role, *, reason):
        await asyncio.sleep(0)
        if self.role_error:
            raise self.role_error
        if role not in self.roles:
            self.roles.append(role)

    async def kick(self, *, reason):
        await asyncio.sleep(0)
        if self.role_error:
            raise self.role_error
        self.kicked = reason
        self.guild.members.remove(self)


class Message:
    webhook_id = None

    def __init__(self, channel, content=None, embed=None, view=None, allowed_mentions=None, file=None):
        self.id = next_id()
        self.channel = channel
        self.content = content
        self.embed = embed
        self.file = file
        self.view = view
        self.buttons = _labels(view)
        self.allowed_mentions = allowed_mentions
        self.author = channel.guild.me
        self.created_at = discord.utils.utcnow()
        self.attachments, self.stickers = [], []
        self.pinned = self.published = self.silent = False

    @property
    def embeds(self):
        return [self.embed] if self.embed else []

    @property
    def clean_content(self):
        return self.content or ""

    async def edit(self, *, embed=None, view=None, attachments=(), allowed_mentions=None):
        self.embed, self.view = embed or self.embed, view or self.view

    async def pin(self):
        self.pinned = True

    async def publish(self):
        if self.channel.send_error:
            raise self.channel.send_error
        self.published = True


def _labels(view):
    """Labels of the buttons, or of the entries of a menu."""
    items = view.children if view and not isinstance(view, discord.ui.LayoutView) else []
    return [option.label if option else item.label for item in items for option in getattr(item, "options", [None])]


class _Sends:
    async def send(self, content=None, *, embed=None, view=None, allowed_mentions=None, file=None, silent=False,
                   reference=None):
        # Give simultaneous actions a chance to interleave, as real requests do.
        await asyncio.sleep(0)
        if self.send_error:
            raise self.send_error
        message = Message(self, content, embed, view, allowed_mentions, file)
        message.silent, message.reference = silent, reference
        if view and not view.is_finished():
            self.guild.bot._connection.store_view(view, message.id)
        self.messages.append(message)
        return message

    async def fetch_message(self, message_id):
        for message in self.messages:
            if message.id == message_id:
                return message
        raise not_found()

    async def history(self, *, limit):
        for message in self.messages[::-1][:limit]:
            yield message


class CategoryChannel(discord.CategoryChannel):
    channels = property(lambda self: [c for c in self.guild.channels if getattr(c, "category", None) is self])
    overwrites = property(lambda self: dict(self.permissions))

    def __init__(self, guild, name):
        self.permissions = {}
        self.guild = guild
        self.id = next_id()
        self.name = name
        self.denied = {}

    def deny(self, who, permission):
        TextChannel.deny(self, who, permission)

    def permissions_for(self, who):
        return TextChannel.permissions_for(self, who)

    async def create_text_channel(self, name, *, overwrites, reason):
        await asyncio.sleep(0)
        channel = self.guild.channel(name)
        channel.category, channel.category_id, channel.permissions = self, self.id, dict(overwrites)
        return channel


class TextChannel(_Sends, discord.TextChannel):
    category = None
    _type = discord.ChannelType.text.value
    overwrites = property(lambda self: {who: discord.PermissionOverwrite.from_pair(*overwrite.pair())
                                        for who, overwrite in self.permissions.items()})

    def __init__(self, guild, name):
        self.guild = guild
        self.id = next_id()
        self.name = name
        self.messages = []
        self.send_error = None
        self.denied = {}
        self.permissions = {}
        self.category_id = None
        self.last_message_id = None

    async def edit(self, *, name=None, category=None, overwrites=None, reason=None):
        await asyncio.sleep(0)
        self.name = name or self.name
        if category:
            self.category, self.category_id = category, category.id
        if overwrites:
            self.permissions = overwrites

    async def set_permissions(self, who, *, overwrite):
        self.permissions.pop(who, None)
        if overwrite:
            self.permissions[who] = overwrite

    async def delete(self, *, reason=None):
        self.guild.channels.remove(self)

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

            async def edit(self, *, view, embed=None, attachments=(), allowed_mentions=None):
                message = self._find()
                message.view = view or message.view
                if view and not view.is_finished():
                    channel.guild.bot._connection.store_view(view, message.id)
                message.embed = embed or message.embed
                message.buttons = _labels(view)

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

    async def edit(self, *, archived=None, locked=None, name=None):
        await asyncio.sleep(0)
        self.name = name or self.name
        self.archived = self.archived if archived is None else archived
        self.locked = self.locked if locked is None else locked

    async def delete(self, *, reason=None):
        self.guild.all_threads.pop(self.id)


class Guild:
    filesize_limit = 10_000_000
    categories = property(lambda self: [c for c in self.channels if isinstance(c, CategoryChannel)])

    def __init__(self):
        self.id = next_id()
        self.bot = None
        self.chunked = True
        self.owner_id = None
        self.members = []
        self.everyone = self.default_role = Role(self, "@everyone", self.id, position=0)
        self.roles = [self.everyone]
        self.channels = []
        self.all_threads = {}
        self.me = Member(self, "Doppler")

    def channel(self, name):
        self.channels.append(TextChannel(self, name))
        return self.channels[-1]

    async def create_text_channel(self, name, *, category=None, overwrites, reason):
        await asyncio.sleep(0)
        channel = self.channel(name)
        channel.category, channel.category_id = category, category and category.id
        channel.permissions = dict(overwrites)
        return channel

    def category(self, name):
        self.channels.append(CategoryChannel(self, name))
        return self.channels[-1]

    def role(self, name, **options):
        self.roles.append(Role(self, name, **options))
        return self.roles[-1]

    def get_channel(self, channel_id):
        return next((channel for channel in self.channels if channel.id == channel_id), None)

    def get_role(self, role_id):
        return next((role for role in self.roles if role.id == role_id), None)

    def get_member(self, user_id):
        return next((member for member in self.members if member.id == user_id), None)

    async def fetch_member(self, user_id):
        raise not_found()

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
        if channel := self.guild.get_channel(channel_id):
            return channel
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
        self.edit_original_response = self._send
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
        channels = [channel for channel in self.guild.channels if isinstance(channel, TextChannel)]
        return next(message for channel in channels for message in channel.messages if message.buttons)

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/tickets{path}", **options) as response:
            return response.status, await response.json()

    async def press(self, custom_id, user, channel, message=None):
        """Press a button the way discord.py routes it, by custom id."""
        interaction = Interaction(user, channel, message or SimpleNamespace(id=0))
        views = self.bot._connection._view_store._views
        kind = discord.ComponentType.select if custom_id == "tickets:menu" else discord.ComponentType.button
        key = (kind.value, custom_id)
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
        room_id = int(answer.last.split("<#")[1].rstrip(">"))
        return await self.store.by_thread(room_id), self.guild.get_thread(room_id) or self.guild.get_channel(room_id)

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


class VerifierHarness:
    """Drives Verifier through the same events, buttons and endpoints people use."""

    press = TicketsHarness.press
    _run = staticmethod(TicketsHarness._run)

    def __init__(self, doppler, http):
        self.doppler = doppler
        self.bot, self.guild, self.registry = doppler.bot, doppler.guild, doppler.registry
        self._http = http
        self.verify = self.guild.channel("verify")
        self.reviews = self.guild.channel("reviews")
        self.general = self.guild.channel("general")
        for channel in (self.reviews, self.general):
            channel.deny(self.guild.everyone, "view_channel")
        self.role = self.guild.role("Verified")
        self.staff_role = self.guild.role("Staff")
        self.guild.me.roles = [self.guild.role("Doppler", position=5)]
        self.guild.me.guild_permissions = discord.Permissions(manage_roles=True, kick_members=True)
        self.staff = Member(self.guild, "Alex", roles=[self.staff_role], joined_days=30)
        self.old = Member(self.guild, "Olli", joined_days=30)
        self.guild.members = [self.guild.me, self.staff, self.old]
        self.guild.me.bot = True

    plugin = property(lambda self: self.registry.loaded["verifier"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    async def prepare(self):
        await self.set(
            verified_role_id=self.role.id, review_channel_id=self.reviews.id, reviewer_role_id=self.staff_role.id
        )
        await self.service.publish(self.verify)
        return self

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/verifier{path}", **options) as response:
            return response.status, await response.json()

    async def event(self, name, *arguments):
        for listener in self.bot.extra_events[f"on_{name}"]:
            await listener(*arguments)

    async def join(self, name="Robin", member=None, **options):
        member = member or Member(self.guild, name, **options)
        self.guild.members.append(member)
        await self.event("member_join", member)
        return member

    async def leave(self, member):
        self.guild.members.remove(member)
        await self.event("member_remove", member)

    async def start(self, member):
        return await self.press("verifier:start", member, self.verify)

    async def solve(self, member, right=True):
        """Go through the challenge. Returns the interaction of the last press."""
        started = await self.start(member)
        assert started.view, started.last
        answer = list(started.view.challenge.answer)
        for emoji in answer if right else reversed(answer):
            item = next(item for item in started.view.children if item.choice == emoji)
            interaction = Interaction(member, self.verify)
            await self._run(started.view, item, interaction)
        return interaction

    async def status(self, member):
        return (await self.store.get(member.id))["status"]

    async def reasons(self, member):
        return (await self.store.get(member.id))["reasons"]

    async def review(self, action, user, message=None):
        return await self.press(f"verifier:{action}", user, self.reviews, message or self.reviews.messages[-1])

    async def command(self, name, user, channel, **arguments):
        cog = self.bot.get_cog("VerifierCog")
        command = {command.name: command for command in cog.walk_app_commands()}[name]
        interaction = Interaction(user, channel)
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction
