"""Custom Commands: the server's own commands, clearing and locking channels, registration and the page's endpoints."""

import asyncio
import importlib
import re
from datetime import timedelta
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

GROUP = "custom-command"
TOOLS = {"clear", "lock", "unlock", "say", "move-all", "avatar", "roll", "coin-flip"}


class Message:
    type = discord.MessageType.default

    def __init__(self, channel, author, content, age, pinned, files):
        self.id, self.channel, self.author, self.content = fakes.next_id(), channel, author, content
        self.created_at, self.pinned = discord.utils.utcnow() - timedelta(days=age), pinned
        self.attachments = ["a file"] * files
        self.error = None

    async def delete(self):
        await asyncio.sleep(0)
        if self.error:
            raise self.error
        self.channel.messages.remove(self)
        self.channel.single += 1


class Channel(fakes.TextChannel):
    members = ()

    def __init__(self, guild, name):
        super().__init__(guild, name)
        self.batches, self.single, self.sets, self.refuse = [], 0, 0, set()
        self.gate = None

    def write(self, author, content="Hi", age=0, pinned=False, files=0):
        self.messages.append(Message(self, author, content, age, pinned, files))
        return self.messages[-1]

    async def history(self, *, limit, before):
        assert limit is None
        for message in self.messages[::-1]:
            if self.gate:
                await self.gate.wait()
            if message.id < before.id:
                yield message

    async def delete_messages(self, messages, *, reason):
        await asyncio.sleep(0)
        assert 0 < len(messages) <= 100 and reason
        newest = discord.utils.utcnow() - timedelta(days=14)
        assert all(message.created_at > newest for message in messages)
        self.batches.append(len(messages))
        for message in messages:
            self.messages.remove(message)

    async def send(self, content=None, **options):
        message = await super().send(content, **options)
        message.jump_url = "https://discord.com/channels/1/2/3"
        return message

    async def set_permissions(self, who, *, overwrite, reason):
        await asyncio.sleep(0)
        self.sets += 1
        if self.sets in self.refuse:
            raise fakes.forbidden()
        await super().set_permissions(who, overwrite=overwrite)


class Person(fakes.Member, discord.Member):
    """Locks tell members from roles by their type."""

    id = roles = guild_permissions = display_name = mention = created_at = public_flags = name = voice = None
    bot = display_avatar = avatar = None
    __hash__ = object.__hash__
    __eq__ = object.__eq__

    def __init__(self, guild, name, **options):
        fakes.Member.__init__(self, guild, name, **options)
        self.name = name.lower()


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.guild.name, self.guild.member_count = "Tavern", 1234
        self.general, self.log = self.add_channel("general"), self.add_channel("log")
        self.ann, self.staff, self.robot = (Person(self.guild, name) for name in ("Ann_a", "Sam", "Robot"))
        self.staff.guild_permissions = discord.Permissions(
            manage_messages=True, manage_channels=True, manage_guild=True, move_members=True)
        self.robot.bot = True
        self.guild.me = Person(self.guild, "Doppler", admin=True)
        self.guild.me.guild_permissions = discord.Permissions.all()
        self.guild.members = [self.ann, self.staff, self.robot, self.guild.me]
        self.synced, self.seen = [], 0
        self.bot.tree.sync = self._sync

    plugin = property(lambda self: self.doppler.registry.loaded["customcommands"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    names = property(lambda self: {command.name for command in self.bot.tree.get_commands()})
    job = property(lambda self: self.service.clearing.jobs[self.general.id])

    async def _sync(self, *, guild):
        self.synced.append({command.name for command in self.bot.tree.get_commands(guild=guild)})
        return []

    def add_channel(self, name):
        self.guild.channels.append(Channel(self.guild, name))
        return self.guild.channels[-1]

    def module(self, name):
        return importlib.import_module(f"doppler_plugins.customcommands.{name}")

    async def call(self, method, path, body=None):
        async with self._http.request(method, f"/customcommands{path}", json=body) as response:
            return response.status, await response.json()

    async def add(self, name="hello", text="Hello {name}!", **values):
        status, body = await self.call("POST", "/commands/save", {"command": {"name": name, "text": text, **values}})
        assert status == 200, body
        return body["id"]

    async def refused(self, **command):
        status, body = await self.call("POST", "/commands/save", {"command": {"name": "x", "text": "y", **command}})
        assert status in (400, 404, 409), body
        return body["message"]

    def interaction(self, user, channel=None):
        interaction = fakes.Interaction(user, channel or self.general)
        interaction.id = fakes.next_id()
        interaction.options = None

        async def send(content=None, **options):
            interaction._done = True
            interaction.answers.append(content)
            interaction.view, interaction.options = options.get("view"), options

        async def defer(**options):
            interaction._done = True

        interaction.response.send_message = interaction.response.edit_message = interaction.followup.send = send
        interaction.edit_original_response, interaction.response.defer = send, defer
        return interaction

    async def use(self, name, user=None, channel=None, **arguments):
        """Use a command the way discord.py calls it, with its checks and error handlers."""
        command = self.bot.tree.get_command(name.split()[0])
        for part in name.split()[1:]:
            command = command.get_command(part)
        interaction = self.interaction(user or self.ann, channel)
        try:
            if not await command._check_can_run(interaction):
                raise discord.app_commands.CheckFailure
            await command._do_call(interaction, arguments)
        except discord.app_commands.AppCommandError as error:
            await command._invoke_error_handlers(interaction, error)
        return interaction

    async def press(self, view, label, user=None):
        item = next(item for item in view.children if item.label == label)
        interaction = self.interaction(user or self.staff)
        try:
            await item.callback(interaction)
        except Exception as error:
            await view.on_error(interaction, error, item)
        return interaction

    async def finished(self):
        await self.job.task
        return self.job

    async def told(self):
        """Until Discord was told about the commands."""
        for _ in range(1000):
            await asyncio.sleep(0.001)
            if len(self.synced) > self.seen:
                self.seen = len(self.synced)
                return self.synced[-1]
        raise AssertionError("Discord was not told")


@pytest.fixture
async def mine(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "customcommands")
    assert await doppler.registry.load("customcommands"), doppler.registry.errors
    harness.module("registry").SETTLE = 0
    return harness


# -------------------------------------------------------------- the server's own


async def test_a_command_answers(mine):
    command_id = await mine.add(text="Hi {user} ({name}) on {server} with {members} in {channel}", description="Greets")
    assert "hello" in await mine.told()
    command = mine.bot.tree.get_command("hello")
    assert command.description == "Greets" and command.guild_only and command.default_permissions is None
    used = await mine.use("hello")
    assert used.last == f"Hi {mine.ann.mention} (Ann\\_a) on Tavern with 1,234 in {mine.general.mention}"
    assert used.options["allowed_mentions"].to_dict() == {"parse": []} and not used.options["ephemeral"]
    overview = (await mine.call("GET", "/overview"))[1]
    assert [(c["id"], c["uses"], c["asks"], c["problem"]) for c in overview["commands"]] == [(command_id, 1, [], None)]


async def test_options_follow_the_answer(mine):
    await mine.add(text="{user} hugs {member}: {input}")
    command = mine.bot.tree.get_command("hello")
    assert [(p.name, p.required) for p in command.parameters] == [("member", True), ("text", True)]
    used = await mine.use("hello", member=mine.staff, text="**[free](https://evil.test)** {server}")
    assert mine.staff.mention in used.last and "https://evil" not in used.last and "{server}" in used.last
    await mine.add("card", "", style="card", title="About {input}")
    assert [p.name for p in mine.bot.tree.get_command("card").parameters] == ["text"]


async def test_cards_and_several_answers(mine):
    await mine.add(text="One\n---\nTwo\n --- \n", private=True)
    assert {(await mine.use("hello")).last for _ in range(60)} == {"One", "Two"}
    await mine.add("site", "Look", style="card", title="Site", colour="#FF0000", image="https://x.test/a.png")
    used = await mine.use("site")
    embed = used.options["embed"]
    assert (embed.title, embed.description, embed.colour.value, embed.image.url) == (
        "Site", "Look", 0xFF0000, "https://x.test/a.png")


async def test_who_can_use_it(mine):
    role = mine.guild.role("Crew")
    await mine.add("crew", who="role", role_id=str(role.id))
    await mine.add("team", who="staff", private=True)
    assert f"<@&{role.id}>" in (await mine.use("crew")).last
    mine.ann.roles.append(role)
    assert (await mine.use("crew")).last == "Hello Ann\\_a!"
    assert "Manage Messages" in (await mine.use("team")).last
    assert (await mine.use("team", mine.staff)).options["ephemeral"]
    assert mine.bot.tree.get_command("team").default_permissions == discord.Permissions(manage_messages=True)
    mine.guild.roles.remove(role)
    problems = {c["spec"]["name"]: c["problem"] for c in (await mine.call("GET", "/overview"))[1]["commands"]}
    assert "no longer exists" in problems["crew"] and problems["team"] is None


async def test_pause_between_uses(mine):
    await mine.add()
    assert "Hello" in (await mine.use("hello")).last
    again = await mine.use("hello")
    assert "again" in again.last and again.options["ephemeral"]
    for _ in range(2):
        assert "Hello" in (await mine.use("hello", mine.staff)).last
    await mine.plugin.settings.set("cooldown", 0)
    for _ in range(2):
        assert "Hello" in (await mine.use("hello")).last


async def test_changing_only_the_answer_does_not_bother_discord(mine):
    command_id = await mine.add()
    await mine.told()
    command = mine.bot.tree.get_command("hello")
    saved = (await mine.call("POST", "/commands/save", {"id": command_id, "command": {
        "name": "hello", "text": "New"}}))[1]
    assert saved["waits"] is False and mine.bot.tree.get_command("hello") is command
    assert (await mine.use("hello")).last == "New"
    await asyncio.sleep(0.01)
    assert len(mine.synced) == 1

    saved = (await mine.call("POST", "/commands/save", {"id": command_id, "command": {
        "name": "/Good Bye", "text": "New"}}))[1]
    assert saved == {"id": command_id, "name": "good-bye", "waits": True}
    now = await mine.told()
    assert "good-bye" in now and "hello" not in now and "hello" not in mine.names
    assert (await mine.call("POST", "/commands/delete", {"id": command_id}))[1] == {"name": "good-bye"}
    assert await mine.told() == TOOLS | {GROUP}


async def test_names_that_are_taken(mine):
    await mine.add()
    assert "already have" in await mine.refused(name="hello")
    assert "ready-made" in await mine.refused(name="clear")
    assert "belongs to" in await mine.refused(name="ban")

    @discord.app_commands.command(name="other", description="x")
    async def other(interaction):
        pass

    mine.bot.tree.add_command(other)
    assert "Another plugin" in await mine.refused(name="other")


@pytest.mark.parametrize("command", [
    {"name": ""}, {"name": None}, {"name": "a" * 33}, {"name": "a.b"}, {"name": "\ud800"}, {"text": ""}, {"text": 1},
    {"text": "---\n---"}, {"text": "x" * 1801}, {"description": "x" * 101}, {"description": "\ud800"},
    {"style": "html"}, {"style": []}, {"who": "nobody"}, {"who": "role"}, {"who": "role", "role_id": 5},
    {"who": "role", "role_id": "5"}, {"private": 1}, {"style": "card", "image": "http://x.test/a.png"},
    {"style": "card", "colour": "red"}, {"style": "card", "title": "x" * 257},
])
async def test_bad_commands(mine, command):
    assert await mine.refused(**command)
    assert await mine.store.commands() == [] and mine.names == TOOLS | {GROUP}


async def test_everyone_is_not_a_role_to_choose(mine):
    assert "does not exist" in await mine.refused(who="role", role_id=str(mine.guild.id))


async def test_bad_requests(mine):
    for path, body in (
        ("/commands/save", {}), ("/commands/save", {"command": []}), ("/commands/save", {"id": 1, "command": {}}),
        ("/commands/delete", {"id": "9"}), ("/commands/delete", {"id": "²"}), ("/commands/delete", []),
        ("/tools/turn", {"name": "clear", "on": "no"}), ("/tools/turn", {"name": ["x"], "on": True}),
        ("/tools/turn", {"name": "nope", "on": True}), ("/clears/stop", {"channel_id": 5}),
        ("/clears/stop", {"channel_id": "5"}), ("/clears/stop", {"channel_id": "9" * 30}),
    ):
        status, answer = await mine.call("POST", path, body)
        assert status in (400, 404) and answer["message"], (path, body)
    status, _ = await mine.call("POST", "/commands/save", {"command": {"text": "x" * 70_000}})
    assert status == 413


async def test_limit_holds_for_simultaneous_requests(mine):
    answers = await asyncio.gather(*(
        mine.call("POST", "/commands/save", {"command": {"name": f"c{number}", "text": "x"}}) for number in range(30)
    ))
    assert sorted(status for status, _ in answers) == [200] * 25 + [400] * 5
    assert len(await mine.store.commands()) == 25


async def test_form_in_discord(mine):
    assert "Manage Server" in (await mine.use(f"{GROUP} add")).last
    form = (await mine.use(f"{GROUP} add", mine.staff, private=True)).modal
    assert not form.is_finished() and form in mine.service.views

    async def submit(form, **values):
        for name in ("name", "description", "answer"):
            getattr(form, name)._value = values.get(name, getattr(form, name).default or "")
        interaction = mine.interaction(mine.staff)
        try:
            await form.on_submit(interaction)
        except Exception as error:
            await form.on_error(interaction, error)
        return interaction.last

    assert "belongs to" in await submit(form, name="ban", answer="x")
    assert "Saved `/rules-link`" in await submit(form, name="/rules-link", answer="Look")
    assert (await mine.use("rules-link")).options["ephemeral"]

    edit = (await mine.use(f"{GROUP} edit", mine.staff, command="/rules-link")).modal
    assert "minute" not in await submit(edit, answer="Changed")
    assert (await mine.use("rules-link")).last == "Changed"
    assert (await mine.use("rules-link")).options["ephemeral"]  # What the form does not show stays.

    assert "rules-link" in (await mine.use(f"{GROUP} list", mine.staff)).last
    assert "no such command" in (await mine.use(f"{GROUP} delete", mine.staff, command="nope")).last
    assert "Deleted" in (await mine.use(f"{GROUP} delete", mine.staff, command="rules-link")).last
    assert "none yet" in (await mine.use(f"{GROUP} list", mine.staff)).last


# --------------------------------------------------------------------- clearing


async def test_clear_deletes_everything_after_asking(mine):
    for number in range(250):
        mine.general.write(mine.ann, str(number))
    old = [mine.general.write(mine.ann, age=age) for age in (400, 20, 15)]
    mine.general.messages[:0] = old
    del mine.general.messages[-3:]
    pinned = mine.general.write(mine.ann, pinned=True)
    asked = await mine.use("clear", mine.staff)
    assert "cannot be undone" in asked.last and "Pinned messages stay" in asked.last
    later = mine.general.write(mine.ann, "Written after the command")
    await mine.press(asked.view, "Delete them")
    job = await mine.finished()
    assert mine.general.messages == [pinned, later]
    assert (job.state, job.deleted, mine.general.batches, mine.general.single) == ("done", 253, [100, 100, 50], 3)
    assert "253 messages" in job.summary() and "1 message stayed" in job.summary()


async def test_clear_shows_progress_and_notes_it(mine):
    await mine.plugin.settings.set("log_channel_id", mine.log.id)
    mine.general.write(mine.ann)
    asked = await mine.use("clear", mine.staff, pinned=True)
    pressed = await mine.press(asked.view, "Delete them")
    await mine.finished()
    assert pressed.last.startswith("✅ Deleted 1 message in") and pressed.view is None
    assert not mine.service.views
    embed = mine.log.messages[0].embed
    assert "Deleted 1 message" in embed.description and embed.fields[0].value == mine.staff.mention


async def test_clear_cancel_and_permissions(mine):
    mine.general.write(mine.ann)
    assert "Manage Messages" in (await mine.use("clear")).last
    asked = await mine.use("clear", mine.staff)
    assert (await mine.press(asked.view, "Cancel")).last == "Nothing was deleted."
    mine.general.deny(mine.guild.me, "manage_messages")
    assert "The bot needs Manage Messages" in (await mine.use("clear", mine.staff)).last
    assert len(mine.general.messages) == 1 and not mine.service.clearing.jobs


async def test_clear_only_some(mine):
    write = mine.general.write
    link, file, robot, hi, new = (
        write(mine.ann, "see HTTPS://x.test"), write(mine.ann, files=1), write(mine.robot), write(mine.staff),
        write(mine.ann))
    for options, gone in (
        ({"only": "links"}, link), ({"only": "files"}, file), ({"only": "bots"}, robot), ({"member": mine.staff}, hi),
        ({}, new),
    ):
        # With an amount it starts right away.
        await mine.use("clear", mine.staff, amount=1, **options)
        assert (await mine.finished()).deleted == 1 and gone not in mine.general.messages
    await mine.use("clear", mine.staff, amount=5)
    assert "nothing to delete" in (await mine.finished()).summary()


async def test_clear_stops_when_asked(mine):
    for _ in range(300):
        mine.general.write(mine.ann)
    mine.general.gate = asyncio.Event()
    started = await mine.use("clear", mine.staff, amount=1000)
    assert "already being cleared" in (await mine.use("clear", mine.staff)).last
    clears = (await mine.call("GET", "/overview"))[1]["clears"]
    assert clears == [{"channel_id": str(mine.general.id), "channel": "general", "state": "running", "deleted": 0,
                       "failed": 0, "by": "Sam", "problem": None}]
    await mine.press(started.view, "Stop")
    mine.general.gate.set()
    assert (await mine.finished()).state == "stopped" and len(mine.general.messages) == 300
    assert "Stopped after deleting 0 messages" in started.last

    mine.general.gate.clear()
    await mine.use("clear", mine.staff, amount=1000)
    status, body = await mine.call("POST", "/clears/stop", {"channel_id": str(mine.general.id)})
    assert status == 200 and body["clears"][0]["state"] == "stopped"
    mine.general.gate.set()
    await mine.finished()


async def test_clear_survives_what_discord_refuses(mine):
    system = mine.general.write(mine.ann)
    system.type = discord.MessageType.recipient_add
    gone, stuck, fine = (mine.general.write(mine.ann, age=20) for _ in range(3))
    gone.error, stuck.error = fakes.not_found(), fakes.http_error(discord.HTTPException, 400)
    await mine.use("clear", mine.staff, amount=50)
    job = await mine.finished()
    assert (job.state, job.deleted, job.failed) == ("done", 1, 1)
    assert fine not in mine.general.messages and system in mine.general.messages

    mine.general.messages.clear()
    for _ in range(9):
        mine.general.write(mine.ann, age=20).error = stuck.error
    await mine.use("clear", mine.staff, amount=50)
    assert (await mine.finished()).failed == 5 and "refuses" in mine.job.summary()
    mine.general.messages[-1].error = fakes.forbidden()
    await mine.use("clear", mine.staff, amount=50)
    assert "Manage Messages" in (await mine.finished()).summary()
    assert "#general" in (await mine.call("GET", "/overview"))[1]["clears"][0]["problem"]


async def test_reload_ends_a_running_clear(mine):
    mine.general.write(mine.ann)
    mine.general.gate = asyncio.Event()
    started = await mine.use("clear", mine.staff, amount=5)
    job = mine.job
    assert await mine.doppler.registry.reload("customcommands")
    assert job.task.done() and "Stopped" in started.last and len(mine.general.messages) == 1


# ---------------------------------------------------------------------- locking


async def test_lock_and_unlock(mine):
    guild, channel = mine.guild, mine.general
    verified, staff = guild.role("Verified"), guild.role("Mods", permissions=discord.Permissions.manage_messages.flag)
    allow = discord.PermissionOverwrite(view_channel=True, send_messages=True)
    channel.permissions = {
        guild.everyone: discord.PermissionOverwrite(view_channel=False), verified: allow, staff: allow,
        mine.ann: discord.PermissionOverwrite(send_messages=True),
    }
    before = channel.overwrites
    mine.guild.me.guild_permissions.administrator = False
    assert "no longer write" in (await mine.use("lock", mine.staff, reason="Raid [x](https://x.test)")).last
    now = channel.overwrites
    assert now[guild.everyone].send_messages is False and now[guild.everyone].view_channel is False
    assert now[guild.everyone].create_public_threads is False
    assert now[verified].send_messages is None and now[verified].view_channel is True
    assert mine.ann not in now and now[staff].send_messages is True and now[guild.me].send_messages is True
    assert "Raid" in channel.messages[0].content and "https://x" not in channel.messages[0].content
    assert "already locked" in (await mine.use("lock", mine.staff)).last

    # It is remembered over a restart, and what somebody changed by hand in the meantime stays.
    assert await mine.doppler.registry.reload("customcommands")
    await mine.plugin.settings.set("announce_locks", False)
    now[verified].send_messages = False
    channel.permissions[verified] = now[verified]
    assert "as it was" in (await mine.use("unlock", mine.staff)).last
    assert channel.overwrites == before | {verified: now[verified]} and len(channel.messages) == 1
    assert "nothing to undo" in (await mine.use("unlock", mine.staff)).last


async def test_lock_again_after_opening_by_hand(mine):
    role = mine.guild.role("Verified")
    mine.general.permissions = {role: discord.PermissionOverwrite(send_messages=True)}
    before = mine.general.overwrites
    await mine.use("lock", mine.staff)
    del mine.general.permissions[mine.guild.everyone]
    assert "no longer write" in (await mine.use("lock", mine.staff)).last
    await mine.use("unlock", mine.staff)
    assert mine.general.overwrites == before


async def test_lock_is_all_or_nothing(mine):
    role = mine.guild.role("Verified")
    mine.general.permissions = {role: discord.PermissionOverwrite(send_messages=True)}
    before = mine.general.overwrites
    mine.general.refuse = {2}
    assert "needs Manage Roles" in (await mine.use("lock", mine.staff)).last
    assert mine.general.overwrites == before and await mine.store.lock(mine.general.id) is None

    mine.general.sets, mine.general.refuse = 0, {2, 3}
    assert "/unlock" in (await mine.use("lock", mine.staff)).last
    assert "as it was" in (await mine.use("unlock", mine.staff)).last
    assert mine.general.overwrites == before


async def test_lock_where_it_makes_no_sense(mine):
    mine.general.permissions = {mine.guild.everyone: discord.PermissionOverwrite(send_messages=False)}
    assert "anyway" in (await mine.use("lock", mine.staff)).last
    mine.log.deny(mine.staff, "manage_channels")
    assert "You need Manage Channels" in (await mine.use("lock", mine.staff, channel=mine.log)).last
    thread = fakes.Thread(mine.general, "a thread", discord.ChannelType.public_thread, True)
    interaction = mine.interaction(mine.staff, thread)
    cog = mine.service.registry.cog
    with pytest.raises(mine.module("errors").CommandError, match="normal text channels"):
        cog._text_channel(interaction, None)
    assert mine.general.sets == mine.log.sets == 0


# --------------------------------------------------------------- the other tools


async def test_say(mine):
    await mine.plugin.settings.set("log_channel_id", mine.log.id)
    role, quiet = mine.guild.role("Ping"), mine.guild.role("Quiet", mentionable=False)
    mine.general.deny(mine.staff, "mention_everyone")
    text = f"Hi\\n@everyone <@&{role.id}> <@&{quiet.id}>"
    assert "Posted" in (await mine.use("say", mine.staff, message=text)).last
    posted = mine.general.messages[0]
    assert posted.content.startswith("Hi\n@everyone")
    assert posted.allowed_mentions.to_dict() == {
        "parse": ["users"], "roles": [role.id], "replied_user": True}
    assert mine.log.messages[0].embed.fields[0].value == mine.staff.mention

    mine.general.deny(mine.staff, "send_messages")
    assert "yourself" in (await mine.use("say", mine.staff, message="x")).last
    assert "Manage Messages" in (await mine.use("say", message="x")).last
    assert len(mine.general.messages) == 1


async def test_move_all(mine):
    moved = []

    def voice(name, people=()):
        channel = mine.add_channel(name)
        channel.members = list(people)
        return channel

    def person(error=None):
        async def move_to(channel, *, reason):
            if error:
                raise error
            moved.append(channel)
        return SimpleNamespace(move_to=move_to)

    lobby, stage = voice("Lobby", [person(), person(), person(fakes.forbidden())]), voice("Stage")
    mine.staff.voice = None
    assert "Join a voice channel" in (await mine.use("move-all", mine.staff, to=stage)).last
    mine.staff.voice = SimpleNamespace(channel=lobby)
    answer = (await mine.use("move-all", mine.staff, to=stage)).last
    assert "Moved 2 members" in answer and "1 could not" in answer and moved == [stage, stage]
    assert "two different" in (await mine.use("move-all", mine.staff, to=lobby)).last
    assert "Nobody is in" in (await mine.use("move-all", mine.staff, to=lobby, origin=stage)).last
    stage.deny(mine.staff, "connect")
    assert "yourself" in (await mine.use("move-all", mine.staff, to=stage)).last


async def test_for_everybody(mine):
    picture = SimpleNamespace(with_size=lambda size: SimpleNamespace(url=f"https://cdn.test/{size}"))
    mine.staff.display_avatar = picture
    shown = await mine.use("avatar", member=mine.staff)
    assert shown.options["embed"].image.url == "https://cdn.test/1024" and not shown.options["ephemeral"]
    assert re.match(r"🎲 \*\*[1-6]\*\*$", (await mine.use("roll")).last)
    text = (await mine.use("roll", dice="2D6 + 3")).last
    first, second, total = (int(re.search(pattern, text)[1]) for pattern in (r": (\d)", r"\+ (\d) \+", r"\*\*(\d+)"))
    assert total == first + second + 3
    for bad in ("0d6", "21d6", "2d1", "2d1001", "six", "²d6"):
        assert "Write dice" in (await mine.use("roll", dice=bad)).last
    assert "**" in (await mine.use("coin-flip")).last


# ----------------------------------------------------------------- registration


async def test_turning_ready_made_commands_off(mine):
    status, body = await mine.call("POST", "/tools/turn", {"name": "say", "on": False})
    assert status == 200 and next(tool for tool in body["tools"] if tool["name"] == "say")["on"] is False
    assert "say" not in await mine.told()
    await mine.add("say", "Mine")
    assert await mine.doppler.registry.reload("customcommands")
    assert (await mine.use("say")).last == "Mine"
    status, body = await mine.call("POST", "/tools/turn", {"name": "say", "on": True})
    assert status == 409 and "Rename or delete" in body["message"]


async def test_other_plugins_come_first(doppler, http):
    """On a normal start this plugin loads early. Its names must not stop a later plugin."""
    harness = Harness(doppler, http)
    doppler.bot.online.clear()
    doppler.install(ROOT / "customcommands")
    assert await doppler.registry.load("customcommands")
    assert harness.names == {GROUP}

    @discord.app_commands.command(name="clear", description="x")
    async def clear(interaction):
        pass

    doppler.bot.tree.add_command(clear)
    await harness.service.registry.cog.on_connect()
    assert harness.names == TOOLS | {GROUP} and doppler.bot.tree.get_command("clear") is clear
    doppler.bot.online.set()
    tools = {tool["name"]: tool["problem"] for tool in (await harness.call("GET", "/overview"))[1]["tools"]}
    assert "Another plugin" in tools["clear"] and tools["lock"] is None
    await asyncio.sleep(0.01)
    assert harness.synced == []   # Doppler does it when the bot is ready.
    assert await doppler.registry.unload("customcommands")
    assert doppler.bot.tree.get_commands() == [clear]


async def test_registers_late_if_the_connection_was_missed(doppler, http):
    harness = Harness(doppler, http)
    doppler.bot.online.clear()
    doppler.install(ROOT / "customcommands")
    assert await doppler.registry.load("customcommands")
    harness.module("registry").SETTLE = 0
    doppler.bot.online.set()
    assert await harness.told() == TOOLS | {GROUP}


async def test_room_for_other_plugins(mine):
    async def nothing(interaction):
        pass

    for number in range(95 - len(mine.names)):
        mine.bot.tree.add_command(discord.app_commands.Command(name=f"n{number}", description="x", callback=nothing))
    await mine.add()
    assert "hello" not in mine.names
    assert "too many" in (await mine.call("GET", "/overview"))[1]["commands"][0]["problem"]


async def test_discord_refuses_the_commands(mine):
    async def refuse(*, guild):
        raise fakes.forbidden()

    mine.bot.tree.sync = refuse
    await mine.add()
    await asyncio.sleep(0.05)
    assert "did not take" in (await mine.call("GET", "/overview"))[1]["problem"]
    mine.bot.tree.sync = mine._sync
    # Saving anything tries again.
    command_id = (await mine.call("GET", "/overview"))[1]["commands"][0]["id"]
    await mine.call("POST", "/commands/save", {"id": command_id, "command": {"name": "hello", "text": "x"}})
    assert "hello" in await mine.told()
    assert (await mine.call("GET", "/overview"))[1]["problem"] is None


async def test_reload_keeps_commands_and_leaves_nothing_behind(mine):
    await mine.add()
    for _ in range(2):
        assert await mine.doppler.registry.reload("customcommands")
        assert mine.names == TOOLS | {GROUP, "hello"} and (await mine.use("hello")).last == "Hello Ann\\_a!"
    service = mine.service
    assert await mine.doppler.registry.unload("customcommands")
    assert mine.names == set() and not service.views
    with pytest.raises(Exception, match="restarting"):
        await service.busy(service.delete(1))


async def test_untrusted_source(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "customcommands")
    doppler.set_trusted(False)
    assert await doppler.registry.load("customcommands")
    assert (await harness.call("GET", "/overview"))[0] == 404
    assert harness.names == TOOLS | {GROUP}


async def test_not_connected_yet(mine):
    await mine.add()
    mine.bot.online.clear()
    status, body = await mine.call("GET", "/overview")
    assert status == 200 and body["connected"] is False and body["roles"] == [] and len(body["commands"]) == 1


async def test_newer_database_is_left_alone(mine):
    await mine.add()
    await mine.plugin.ctx.db.execute("PRAGMA user_version = 99")
    assert not await mine.doppler.registry.reload("customcommands")
    assert "newer version" in mine.doppler.registry.errors["customcommands"] and mine.names == set()


def test_names_of_this_repository_are_reserved():
    """A command with one of these names would stop that plugin from starting."""
    used = set()
    for path in ROOT.glob("*/cog.py"):
        if path.parent.name != "customcommands":
            text = path.read_text(encoding="utf-8")
            used |= set(re.findall(r'(?:app_commands\.command\(|Group\()\s*name="([a-z-]+)"', text))
    source = (ROOT / "customcommands" / "spec.py").read_text(encoding="utf-8")
    reserved = set(re.search(r'RESERVED = frozenset\("""(.+?)"""', source, re.DOTALL)[1].split())
    assert "purge" in used and used <= reserved, \
        f"Add to RESERVED in customcommands/spec.py: {', '.join(sorted(used - reserved))}"
