import asyncio
import base64
import json
import sys
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT


class Member(fakes.Member):
    async def add_roles(self, *roles, reason):
        for role in roles:
            await super().add_roles(role, reason=reason)

    async def remove_roles(self, *roles, reason):
        await asyncio.sleep(0)
        if self.role_error:
            raise self.role_error
        self.roles = [role for role in self.roles if role not in roles]


class Reaction:
    def __init__(self, emoji):
        self.emoji, self.users = emoji, []

    count = property(lambda self: len(self.users))
    me = property(lambda self: BOT in self.users)


BOT = object()


class Message:
    """A posted message with reactions, which only change through the calls the plugin makes."""

    def __init__(self, sent, channel):
        self.__dict__.update(sent.__dict__)
        self.reactions, self.channel, self.calls = [], channel, []

    def _find(self, emoji):
        return next((reaction for reaction in self.reactions if reaction.emoji == emoji), None)

    async def fetch(self):
        return self

    async def add_reaction(self, emoji, user=BOT):
        await asyncio.sleep(0)
        if self.channel.reaction_error:
            raise self.channel.reaction_error
        if self._find(emoji) is None:
            self.reactions.append(Reaction(emoji))
        self._find(emoji).users.append(user)

    async def remove_reaction(self, emoji, member):
        await asyncio.sleep(0)
        self.calls.append(emoji)
        reaction = self._find(emoji)
        if reaction is None or member.id not in reaction.users:
            raise fakes.not_found()
        reaction.users.remove(member.id)

    async def clear_reaction(self, emoji):
        self.reactions.remove(self._find(emoji))

    async def edit(self, *, embed, view, attachments):
        if self not in self.channel.messages:
            raise fakes.not_found()
        self.files = {file.filename: file.fp.read() for file in attachments}
        self.embed, self.buttons = embed, [item.label for item in items(view)]
        return self

    async def delete(self):
        if self not in self.channel.messages:
            raise fakes.not_found()
        self.channel.messages.remove(self)

    def shown(self):
        return [reaction.emoji for reaction in self.reactions]


class Channel(fakes.TextChannel):
    def __init__(self, guild, name):
        super().__init__(guild, name)
        self.reaction_error, self.posted = None, []

    async def send(self, content=None, *, files=(), **options):
        sent = await super().send(content, **options)
        self.messages[self.messages.index(sent)] = message = Message(sent, self)
        message.files = {file.filename: file.fp.read() for file in files}
        self.posted.append(message)
        return message

    def get_partial_message(self, message_id):
        return next(message for message in self.posted if message.id == message_id)


class Interaction(fakes.Interaction):
    """Also keeps what was shown, and lets Discord refuse a message."""

    refuse = None

    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.type = discord.InteractionType.component
        self.shown = []

    async def _send(self, content=None, *, view=None, **options):
        if self.refuse and view:
            raise self.refuse
        self.shown.append(SimpleNamespace(view=view, embed=options.get("embed")))
        await super()._send(content, view=view, **options)


def items(view):
    return list(view.children) if view else []


class Harness:
    """Drives Reaction Roles through the commands, presses and events people use."""

    def __init__(self, doppler, http):
        self.doppler, self.bot, self.guild, self.registry = doppler, doppler.bot, doppler.guild, doppler.registry
        self._http = http
        self.channel = self.add_channel("roles")
        self.red, self.blue, self.green = (self.guild.role(name) for name in ("Red", "Blue", "Green"))
        self.verified = self.guild.role("Verified")
        self.guild.me.roles = [self.guild.role("Doppler", position=5)]
        self.guild.me.guild_permissions = discord.Permissions(manage_roles=True)
        self.admin = Member(self.guild, "Sam", roles=[self.guild.role("Admin", position=3)])
        self.admin.guild_permissions = discord.Permissions(manage_roles=True)
        self.robin = Member(self.guild, "Robin")
        self.guild.members = [self.guild.me, self.admin, self.robin]
        self.guild.fetch_member = self.fetch_member
        self.guild.create_role = self.create_role
        self.guild.emojis = []

    plugin = property(lambda self: self.registry.loaded["reactionroles"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    message = property(lambda self: self.channel.messages[-1])

    def add_channel(self, name):
        self.guild.channels.append(Channel(self.guild, name))
        return self.guild.channels[-1]

    async def create_role(self, *, name, reason):
        role = self.guild.role(name)

        async def delete(*, reason):
            self.guild.roles.remove(role)

        role.__dict__["delete"] = delete
        return role

    async def call(self, method, path, body=None, status=200):
        async with self._http.request(method, f"/reactionroles{path}", json=body) as response:
            answer = await response.json()
            assert response.status == status, answer
            return answer

    async def react(self, emoji, member=None, message=None, kind="add"):
        """A member's reaction, reported to the plugin the way Discord does."""
        member, message = member or self.robin, message or self.message
        if kind == "add":
            await message.add_reaction(emoji, member.id)
        payload = SimpleNamespace(
            guild_id=self.guild.id, channel_id=message.channel.id, message_id=message.id, user_id=member.id,
            emoji=discord.PartialEmoji.from_str(emoji),
        )
        await self.event(f"raw_reaction_{kind}", payload)

    async def unreact(self, emoji, **options):
        message = options.get("message") or self.message
        found = message._find(emoji)
        if found and self.robin.id in found.users:
            found.users.remove(self.robin.id)
        await self.react(emoji, kind="remove", **options)

    async def save(self, *entries, status=200, id=None, channel=None, **values):
        keys = ("emoji", "role", "label", "action")
        panel = {"title": "Gender", "description": "", "colour": "#5865f2", "ways": ["reactions"], "limit": 0,
                 "entries": [dict(zip(keys, entry, strict=False)) for entry in entries], **values}
        channel_id = str(channel.id) if channel else None
        return await self.call("POST", "/panels/save", {"id": id, "panel": panel, "channel_id": channel_id}, status)

    async def fetch_member(self, user_id):
        await asyncio.sleep(0)
        member = self.guild.get_member(user_id)
        if member is None:
            raise fakes.not_found()
        return member

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, getattr(value, "id", value))

    async def event(self, name, *arguments):
        for listener in self.bot.extra_events[f"on_{name}"]:
            await listener(*arguments)

    async def run(self, name, user=None, refuse=None, channel=None, **arguments):
        cog = self.bot.get_cog("ReactionRolesCog")
        command = {command.name: command for command in cog.walk_app_commands()}[name]
        interaction = Interaction(user or self.admin, channel or self.channel)
        interaction.refuse = refuse
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction

    async def command(self, name, **options):
        return (await self.run(name, **options)).last

    async def panel(self, *roles, title="Colours", post=True, **options):
        assert "✅" in await self.command("create", title=title, **options)
        for role in roles:
            assert "✅" in await self.command("add-role", panel=title, role=role)
        if post:
            assert "✅" in await self.command("post", panel=title)
        return (await self.store.all())[-1]

    async def interact(self, custom_id, member=None, message=None, values=()):
        interaction = Interaction(member or self.robin, self.channel, message or self.message)
        interaction.data = {"custom_id": custom_id, "values": list(values)}
        await self.event("interaction", interaction)
        return interaction

    async def press(self, role, **options):
        return (await self.interact(f"reactionroles:role:{role.id}", **options)).last

    async def open(self, **options):
        return await self.interact("reactionroles:open", **options)

    async def choose(self, opened, *roles, member=None):
        """Submit the private menu the way Discord sends it back."""
        [menu] = items(opened.view)
        options = [discord.SelectOption(label=option.label, value=option.value) for option in menu.options]
        message = SimpleNamespace(id=1, components=[SimpleNamespace(children=[SimpleNamespace(options=options)])])
        return await self.interact(menu.custom_id, member, message, [str(role.id) for role in roles])


@pytest.fixture
async def roles(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "reactionroles")
    assert await doppler.registry.load("reactionroles"), doppler.registry.errors
    return harness


# ------------------------------------------------------------------- loading


async def test_panels_survive_a_reload_and_leave_nothing_behind(roles):
    await roles.panel(roles.red)
    for _ in range(2):
        assert await roles.registry.reload("reactionroles")
        assert [command.name for command in roles.bot.tree.get_commands()] == ["role-panel"]
    assert "now have" in await roles.press(roles.red)
    old = roles.service
    await roles.registry.unload("reactionroles")
    assert old.stopping and roles.bot.tree.get_commands() == []
    assert not any(roles.bot.extra_events.values())


async def test_works_from_an_untrusted_source(roles):
    roles.doppler.set_trusted(False)
    assert await roles.registry.reload("reactionroles")
    await roles.panel(roles.red)
    await roles.press(roles.red)
    assert roles.robin.roles == [roles.red]


async def test_failed_setup_can_be_tried_again(roles):
    await roles.plugin.ctx.db.execute("PRAGMA user_version = 99")
    assert not await roles.registry.reload("reactionroles")
    assert roles.bot.get_cog("ReactionRolesCog") is None


async def test_unloading_waits_for_a_running_press(roles):
    await roles.panel(roles.red)
    service = roles.service
    press = asyncio.create_task(roles.press(roles.red))
    await asyncio.sleep(0)
    await roles.registry.unload("reactionroles")
    assert "now have" in await press and roles.robin.roles == [roles.red]
    with pytest.raises(Exception, match="restarting"):
        await service.toggle(roles.robin.id, roles.message.id, roles.red.id)


# ------------------------------------------------------------------- buttons


async def test_buttons_give_and_take(roles):
    await roles.panel(roles.red, roles.blue)
    assert roles.message.buttons == ["Red", "Blue"]
    assert roles.message.allowed_mentions.roles is False
    for role in (roles.red, roles.blue):
        assert "now have" in await roles.press(role)
    assert roles.robin.roles == [roles.red, roles.blue]
    assert "no longer have" in await roles.press(roles.red)
    assert roles.robin.roles == [roles.blue]


async def test_a_limit_of_one_swaps(roles):
    await roles.panel(roles.red, roles.blue, limit=1)
    roles.robin.roles = [roles.green]
    await roles.press(roles.red)
    assert "instead of" in await roles.press(roles.blue)
    assert roles.robin.roles == [roles.green, roles.blue]


async def test_quick_presses_cannot_get_past_a_limit(roles):
    await roles.panel(roles.red, roles.blue, roles.green, limit=2)
    answers = await asyncio.gather(*(roles.press(role) for role in (roles.red, roles.blue, roles.green)))
    assert sum("at most 2" in answer for answer in answers) == 1 and len(roles.robin.roles) == 2

    await roles.command("edit", panel="Colours", limit=1)
    await asyncio.gather(*(roles.press(roles.green) for _ in range(2)))
    await roles.press(roles.green)
    assert roles.robin.roles == [roles.green]


async def test_other_buttons_and_commands_are_ignored(roles):
    await roles.panel(roles.red)
    assert (await roles.interact("tickets:open:0")).answers == []
    interaction = Interaction(roles.robin, roles.channel)
    interaction.type = discord.InteractionType.application_command
    await roles.event("interaction", interaction)
    assert interaction.answers == []


async def test_only_what_the_panel_offers(roles):
    await roles.panel(roles.red)
    old = roles.message
    assert "no longer offered" in await roles.press(roles.blue)
    assert "no longer in use" in await roles.press(roles.red, message=SimpleNamespace(id=5))
    assert "✅" in await roles.command("post", panel="Colours")
    assert roles.channel.messages == [roles.message] and old is not roles.message
    assert "no longer in use" in await roles.press(roles.red, message=old)
    assert roles.robin.roles == []


async def test_discord_refusing(roles):
    await roles.panel(roles.red)
    roles.robin.role_error = fakes.forbidden()
    assert "Manage Roles" in await roles.press(roles.red)
    roles.robin.role_error = fakes.http_error(discord.HTTPException, 500)
    assert "Try again" in await roles.press(roles.red)
    roles.guild.members.remove(roles.robin)
    assert "no longer on this server" in await roles.press(roles.red)


# ------------------------------------------------------------- dropdown menu


async def test_the_menu_starts_from_the_current_roles(roles):
    await roles.panel(roles.red, roles.blue, roles.green, style="dropdown")
    assert roles.message.buttons == ["Choose roles"]
    roles.robin.roles = [roles.verified, roles.red]
    opened = await roles.open()
    [menu] = items(opened.view)
    assert [option.default for option in menu.options] == [True, False, False]
    assert (menu.min_values, menu.max_values) == (0, 3)

    answer = await roles.choose(opened, roles.blue, roles.green)
    assert roles.robin.roles == [roles.verified, roles.blue, roles.green]
    assert [option.default for option in items(answer.view)[0].options] == [False, True, True]
    await roles.choose(answer)
    assert roles.robin.roles == [roles.verified]


async def test_the_menu_leaves_alone_what_it_did_not_list(roles):
    await roles.panel(roles.red, style="dropdown")
    roles.robin.roles = [roles.blue]
    opened = await roles.open()
    await roles.command("add-role", panel="Colours", role=roles.blue)
    await roles.choose(opened, roles.red)
    assert roles.robin.roles == [roles.blue, roles.red]
    # A role that was not on the menu cannot be asked for either.
    await roles.choose(opened, roles.red, roles.green)
    assert roles.green not in roles.robin.roles

    await roles.command("remove-role", panel="Colours", role=roles.red)
    assert "no longer offered" in (await roles.choose(opened, roles.red)).last
    await roles.command("delete", panel="Colours", confirm=True)
    assert "no longer in use" in (await roles.choose(opened)).last
    assert roles.robin.roles == [roles.blue, roles.red]


async def test_the_menu_keeps_to_the_limit(roles):
    await roles.panel(roles.red, roles.blue, roles.green, style="dropdown", limit=1)
    opened = await roles.open()
    assert "at most 1" in opened.last and items(opened.view)[0].max_values == 1
    assert "at most 1" in (await roles.choose(opened, roles.red, roles.blue)).last
    assert roles.robin.roles == []
    # Staff may have given more than the limit. Discord refuses a menu with
    # more selected options than its maximum.
    roles.robin.roles = [roles.red, roles.blue]
    opened = await roles.open()
    assert items(opened.view)[0].max_values == 2
    await roles.choose(opened, roles.blue)
    assert roles.robin.roles == [roles.blue]


# -------------------------------------------------------------- verification


async def test_verifier_is_never_bypassed_by_accident(roles):
    await roles.panel(roles.red)
    await roles.panel(roles.blue, title="Menu", style="dropdown")
    opened = await roles.open()
    buttons, menu = roles.channel.messages
    roles.doppler.install(ROOT / "verifier")
    # Not running, as during a reload or after somebody turned it off.
    assert "verifier" not in roles.registry.loaded
    assert "not set up" in await roles.press(roles.red, message=buttons)
    assert "not set up" in (await roles.open(message=menu)).last
    assert "not set up" in (await roles.choose(opened, roles.blue)).last
    assert "Verifier is installed" in await roles.command("list")
    assert "Verifier is installed" in await roles.command("post", panel="Menu")
    assert roles.robin.roles == []

    await roles.set(who="role", required_role_id=roles.verified)
    assert "You need" in await roles.press(roles.red, message=buttons)
    assert "You need" in (await roles.choose(opened, roles.blue)).last
    assert roles.robin.roles == []
    roles.robin.roles = [roles.verified]
    await roles.press(roles.red, message=buttons)
    await roles.choose(opened, roles.blue)
    assert roles.robin.roles == [roles.verified, roles.red, roles.blue]
    assert "⚠️" not in await roles.command("list")


async def test_choosing_before_verification_has_to_be_asked_for(roles):
    roles.doppler.install(ROOT / "verifier")
    await roles.set(who="always")
    await roles.panel(roles.red)
    await roles.press(roles.red)
    assert roles.robin.roles == [roles.red]


async def test_the_required_role_is_never_offered(roles):
    await roles.panel(roles.red, roles.verified)
    await roles.set(who="always", required_role_id=roles.verified)
    assert "cannot be changed" in await roles.press(roles.verified)
    assert "cannot be offered" in await roles.command("add-role", panel="Colours", role=roles.verified)
    assert "cannot be offered" in await roles.command("list")
    assert roles.robin.roles == []


@pytest.mark.parametrize("required", ["none", "deleted", "everyone"])
async def test_a_wrong_required_role_lets_nobody_choose(roles, required):
    await roles.panel(roles.red)
    roles.robin.roles = [roles.guild.everyone]
    await roles.set(who="role", required_role_id={"none": 0, "deleted": 5, "everyone": roles.guild.id}[required])
    assert "not set up" in await roles.press(roles.red)
    assert "Choose the role" in await roles.command("list")


async def test_rules_have_to_be_accepted_first(roles):
    await roles.panel(roles.red)
    roles.robin.pending = True
    assert "rules" in await roles.press(roles.red)
    assert roles.robin.roles == []


# --------------------------------------------------------------- safe roles


@pytest.mark.parametrize("problem, text", [
    ("staff", "staff permissions: Ban Members"), ("high", "above @Red"), ("managed", "managed"),
    ("permission", "Manage Roles"),
])
async def test_unsafe_or_impossible_roles(roles, problem, text):
    await roles.panel(roles.red)
    if problem == "staff":
        roles.red._permissions = discord.Permissions(ban_members=True).value
    elif problem == "high":
        roles.red.position = 9
    elif problem == "managed":
        roles.red.managed = True
    else:
        roles.guild.me.guild_permissions = discord.Permissions.none()
    assert "tell an administrator" in await roles.press(roles.red)
    assert roles.robin.roles == []
    assert text in await roles.command("list")
    assert text in await roles.command("add-role", panel="Colours", role=roles.red)
    await roles.command("edit", panel="Colours", style="dropdown")
    assert "No role can be chosen" in (await roles.open()).last


async def test_staff_cannot_offer_roles_above_their_own(roles):
    await roles.command("create", title="Colours")
    high = roles.guild.role("Manager", position=4)
    assert "below your own highest role" in await roles.command("add-role", panel="Colours", role=high)
    assert "@everyone" in await roles.command("add-role", panel="Colours", role=roles.guild.everyone)
    roles.guild.owner_id = roles.admin.id
    assert "Added" in await roles.command("add-role", panel="Colours", role=high)


async def test_commands_need_manage_roles(roles):
    calls = {
        "create": {"title": "Mine"}, "edit": {"panel": "Mine"}, "add-role": {"panel": "Mine", "role": roles.red},
        "remove-role": {"panel": "Mine", "role": roles.red}, "post": {"panel": "Mine"}, "delete": {"panel": "Mine"},
        "list": {},
    }
    group = roles.bot.tree.get_command("role-panel")
    assert {command.name for command in group.commands} == set(calls)
    for name, arguments in calls.items():
        assert "need the Manage Roles" in await roles.command(name, user=roles.robin, **arguments)
    assert group.default_permissions.manage_roles and await roles.store.all() == []


# ------------------------------------------------------------------- panels


async def test_changing_a_panel_updates_the_message(roles):
    await roles.panel(roles.red, description="Pick\\none")
    message = roles.message
    assert message.embed.description == "Pick\none"
    await roles.command(
        "add-role", panel="colours", role=roles.red, label="Crimson", emoji="🔴", description="The warm one"
    )
    await roles.command("add-role", panel="Colours", role=roles.blue)
    assert message.buttons == ["Crimson", "Blue"]
    assert message.embed.description == f"Pick\none\n\n<@&{roles.red.id}>: The warm one"
    # Left out options stay as they were, and - clears them.
    await roles.command("add-role", panel="Colours", role=roles.red, label="-")
    [red, _] = (await roles.store.all())[0].entries
    assert (red.label, red.emoji, red.description) == ("", "🔴", "The warm one")

    changed = await roles.command("edit", panel="Colours", title="Paint", description="-", colour="#ff0000")
    assert "Changed **Paint**" in changed
    assert (message.embed.title, message.embed.colour.value) == ("Paint", 0xFF0000)
    await roles.command("edit", panel="Paint", style="dropdown")
    assert message.buttons == ["Choose roles"] and message.embed.description is None
    await roles.command("remove-role", panel="Paint", role=roles.red)
    await roles.command("remove-role", panel="Paint", role=roles.blue)
    assert message.buttons == [] and roles.channel.messages == [message]


async def test_a_full_panel_fits_in_one_message(roles):
    many = [roles.guild.role("R" * 100) for _ in range(26)]
    await roles.panel(description="x" * 1000, post=False)
    for role in many[:25]:
        await roles.command("add-role", panel="Colours", role=role, description="y" * 80)
    assert "at most 25 roles" in await roles.command("add-role", panel="Colours", role=many[25])
    for style in ("buttons", "dropdown"):
        shown = (await roles.run("edit", panel="Colours", style=style)).shown[0]
        assert len(shown.embed.description or "") <= 4096
        rows = shown.view.to_components()
        assert len(rows) <= 5 and all(len(row["components"]) <= 5 for row in rows)
        assert all(item.disabled for item in items(shown.view)) and shown.view.is_finished()


async def test_a_refused_preview_changes_nothing(roles):
    await roles.panel(roles.red)
    before = await roles.store.all()
    for status, text in ((400, "because of an emoji"), (500, "Try again")):
        refuse = fakes.http_error(discord.HTTPException, status)
        assert text in await roles.command("add-role", panel="Colours", role=roles.blue, emoji="🟦", refuse=refuse)
    assert await roles.store.all() == before and roles.message.buttons == ["Red"]


@pytest.mark.parametrize("name, arguments, text", [
    ("create", {"title": "COLOURS"}, "already a panel"),
    ("create", {"title": "\\n"}, "cannot be empty"),
    ("create", {"title": "New", "colour": "red"}, "must look like"),
    ("edit", {"panel": "Colours"}, "at least one thing"),
    ("edit", {"panel": "Colours", "title": "Other"}, "already a panel"),
    ("edit", {"panel": "Nope", "limit": 1}, "no panel with that title"),
    ("add-role", {"panel": "Colours", "emoji": "fire"}, "single emoji"),
    ("add-role", {"panel": "Colours", "emoji": "<:mine:123456789012345678>"}, "from this server"),
    ("remove-role", {"panel": "Other"}, "not on that panel"),
    ("post", {"panel": "Other"}, "no roles yet"),
    ("post", {"panel": "Nope"}, "no panel with that title"),
    ("delete", {"panel": "Nope"}, "no panel with that title"),
])
async def test_mistakes_are_explained(roles, name, arguments, text):
    await roles.panel(roles.red)
    await roles.panel(title="Other", post=False)
    before = await roles.store.all()
    if name.endswith("-role"):
        arguments = {**arguments, "role": roles.red}
    assert text in await roles.command(name, **arguments)
    assert await roles.store.all() == before


async def test_the_number_of_panels_is_limited(roles):
    for number in range(25):
        await roles.panel(title=f"Panel {number}", post=False)
    assert "at most 25 panels" in await roles.command("create", title="One more")
    choices = await roles.bot.get_cog("ReactionRolesCog")._titles(None, "panel 1")
    assert [choice.value for choice in choices][:2] == ["Panel 1", "Panel 10"] and len(choices) == 11
    listed = await roles.run("list")
    assert all(len(answer) <= 2000 for answer in listed.answers)


async def test_posting(roles):
    await roles.panel(roles.red)
    other = roles.add_channel("other")
    other.deny(roles.guild.me, "embed_links")
    assert "missing: Embed Links" in await roles.command("post", panel="Colours", channel=other)
    other.denied.clear()
    other.send_error = fakes.forbidden()
    assert "did not accept" in await roles.command("post", panel="Colours", channel=other)
    other.send_error = None
    assert len(roles.channel.messages) == 1
    assert "✅" in await roles.command("post", panel="Colours", channel=other)
    assert roles.channel.messages == [] and len(other.messages) == 1
    assert str(other.messages[0].id) in await roles.command("list")
    thread = await other.create_thread(name="t", type=None, invitable=False, auto_archive_duration=60, reason="")
    assert "text channel" in await roles.command("post", panel="Colours", channel=thread)


async def test_a_message_deleted_by_hand(roles):
    await roles.panel(roles.red)
    roles.channel.messages.clear()
    assert "was deleted" in await roles.command("edit", panel="Colours", limit=1)
    assert "not posted" in await roles.command("list")
    assert "⚠️" not in await roles.command("post", panel="Colours")
    roles.guild.channels.remove(roles.channel)
    assert "was deleted" in await roles.command("edit", panel="Colours", limit=2)


async def test_deleting_needs_confirmation(roles):
    await roles.panel(roles.red)
    await roles.press(roles.red)
    assert "confirm" in await roles.command("delete", panel="Colours")
    assert len(roles.channel.messages) == 1
    assert "Deleted" in await roles.command("delete", panel="Colours", confirm=True)
    assert roles.channel.messages == [] and await roles.store.all() == []
    assert roles.robin.roles == [roles.red]
    assert "no panels yet" in await roles.command("list")


async def test_renamed_and_deleted_roles(roles):
    await roles.panel(roles.red, roles.blue)
    before = SimpleNamespace(name="Red")
    roles.red.name = "Scarlet"
    await roles.event("guild_role_update", before, roles.red)
    assert roles.message.buttons == ["Scarlet", "Blue"]
    roles.guild.roles.remove(roles.red)
    await roles.event("guild_role_delete", roles.red)
    assert roles.message.buttons == ["Blue"]
    assert [entry.role_id for entry in (await roles.store.all())[0].entries] == [roles.blue.id]


async def test_an_unavailable_server_does_not_empty_the_panels(roles):
    await roles.panel(roles.red)
    me, everything = roles.guild.me, roles.guild.roles
    roles.guild.me, roles.guild.roles = None, []
    assert "still connecting" in await roles.command("list")
    await roles.event("guild_role_delete", roles.red)
    roles.guild.me, roles.guild.roles = me, everything
    assert len((await roles.store.all())[0].entries) == 1


async def test_unexpected_errors_are_not_shown(roles, monkeypatch):
    await roles.panel(roles.red)

    async def broken(message_id):
        raise ValueError("a detail")

    monkeypatch.setattr(roles.store, "by_message", broken)
    answer = await roles.press(roles.red)
    assert "Something went wrong" in answer and "a detail" not in answer


async def test_what_discord_is_told(roles):
    """The commands and menus in Discord's own format, read back with discord.py's own types."""
    group = roles.bot.tree.get_command("role-panel").to_dict(roles.bot.tree)
    options = [option for command in group["options"] for option in command.get("options", [])]
    assert all(len(item["description"]) <= 100 for item in [*group["options"], *options])
    assert all(option["autocomplete"] for option in options if option["name"] == "panel")

    await roles.panel(roles.red, roles.blue, style="dropdown")
    opened = await roles.open()
    components = [discord.components._component_factory(row) for row in opened.view.to_components()]
    await roles.interact(
        items(opened.view)[0].custom_id, message=SimpleNamespace(id=1, components=components),
        values=[str(roles.blue.id)],
    )
    assert roles.robin.roles == [roles.blue]


# ---------------------------------------------------------- emoji reactions


def answers(roles):
    return ("👨", str(roles.red.id)), ("👩", str(roles.blue.id))


async def test_reacting_gives_the_role_and_unreacting_takes_it(roles):
    await roles.save(*answers(roles), channel=roles.channel)
    message = roles.message
    assert message.shown() == ["👨", "👩"] and message.buttons == []
    assert message.embed.description == f"👨 <@&{roles.red.id}>\n👩 <@&{roles.blue.id}>"
    await roles.react("👨")
    await roles.react("👩")
    assert roles.robin.roles == [roles.red, roles.blue]
    await roles.unreact("👨")
    assert roles.robin.roles == [roles.blue]
    # Other emojis and other messages are nobody's business.
    await roles.react("🔥")
    assert message._find("🔥").count == 1 and message.calls == []
    await roles.channel.send("hello")
    await roles.react("👨")
    assert roles.robin.roles == [roles.blue]


async def test_only_one_reaction(roles):
    await roles.save(*answers(roles), limit=1, channel=roles.channel)
    await roles.react("👨")
    await roles.react("👩")
    message = roles.message
    assert roles.robin.roles == [roles.blue]
    assert message._find("👨").count == 1 and message._find("👩").count == 2
    # Discord reports the reaction that the bot took away. Later ones are the member's own.
    roles.robin.roles.append(roles.red)
    await roles.react("👨", kind="remove")
    assert roles.red in roles.robin.roles
    await roles.react("👨", kind="remove")
    assert roles.robin.roles == [roles.blue]


async def test_quick_reactions_end_with_one_role(roles):
    await roles.save(*answers(roles), limit=1, channel=roles.channel)
    await asyncio.gather(roles.react("👨"), roles.react("👩"), roles.react("👨"))
    assert len(roles.robin.roles) == 1


async def test_a_poll_without_roles(roles):
    poll = (("👍", "none", "Yes"), ("👎", "none", "No"), ("🤷", str(roles.red.id), "Maybe"))
    await roles.save(*poll, limit=1, channel=roles.channel)
    message = roles.message
    for emoji in ("👍", "👎", "🤷", "👍"):
        await roles.react(emoji)
    assert [reaction.count for reaction in message.reactions] == [2, 1, 1] and roles.robin.roles == []
    assert "Maybe" in message.embed.description
    await roles.unreact("👍")
    assert "👍 Yes" in message.embed.description


async def test_a_refused_reaction_disappears(roles):
    await roles.save(*answers(roles), channel=roles.channel)
    roles.doppler.install(ROOT / "verifier")
    await roles.react("👨")
    await roles.set(who="role", required_role_id=roles.verified)
    await roles.react("👨")
    assert roles.robin.roles == [] and roles.message._find("👨").count == 1
    # Its removal is reported too, and must not cost a role that staff gave.
    roles.robin.roles = [roles.verified, roles.red]
    await roles.react("👨", kind="remove")
    assert roles.red in roles.robin.roles
    roles.blue._permissions = discord.Permissions(ban_members=True).value
    await roles.react("👩")
    assert roles.blue not in roles.robin.roles and roles.message._find("👩").count == 1


async def test_bots_are_ignored(roles):
    await roles.save(*answers(roles), channel=roles.channel)
    await roles.react("👨", member=roles.guild.me)
    roles.robin.bot = True
    await roles.react("👨")
    await roles.react("👨", kind="remove")
    assert roles.robin.roles == [] and roles.red not in roles.guild.me.roles


async def test_one_emoji_written_differently(roles, monkeypatch):
    monkeypatch.setattr(roles.bot, "get_emoji", lambda emoji_id: object())
    await roles.save(("❤️", str(roles.red.id)), ("<:old:123456789012345678>", str(roles.blue.id)), channel=roles.channel)
    await roles.react("❤")
    await roles.react("<:new:123456789012345678>")
    assert roles.robin.roles == [roles.red, roles.blue]


async def test_reactions_follow_changes(roles):
    panel_id = (await roles.save(*answers(roles), channel=roles.channel))["id"]
    message = roles.message
    await roles.save(("👨", str(roles.red.id)), ("🌈", str(roles.green.id)), id=panel_id)
    assert message.shown() == ["👨", "🌈"]
    roles.guild.roles.remove(roles.green)
    await roles.event("guild_role_delete", roles.green)
    assert message.shown() == ["👨"]
    await roles.save(("👨", str(roles.red.id)), id=panel_id, ways=["buttons"])
    assert message.shown() == [] and message.buttons == ["Red"] and roles.channel.messages == [message]


async def test_reactions_with_commands(roles):
    await roles.command("create", title="Colours", style="reactions")
    assert "needs an emoji" in await roles.command("add-role", panel="Colours", role=roles.red)
    assert "✅" in await roles.command("add-role", panel="Colours", role=roles.red, emoji="🔴")
    assert "different emoji" in await roles.command("add-role", panel="Colours", role=roles.blue, emoji="🔴")
    assert "✅" in await roles.command("post", panel="Colours")
    await roles.react("🔴")
    assert roles.robin.roles == [roles.red]
    assert "emoji reactions" in await roles.command("list")


# ----------------------------------------------------------- dashboard page


async def test_the_page_creates_roles(roles):
    result = await roles.save(("👨", "new", "Male"), ("👩", "new", "Female"), channel=roles.channel, limit=1)
    assert result["warning"] is None
    male = next(role for role in roles.guild.roles if role.name == "Male")
    await roles.react("👨")
    assert roles.robin.roles == [male]
    [panel] = (await roles.call("GET", "/panels"))["panels"]
    assert panel["id"] == result["id"] and panel["channel_name"] == "roles" and panel["problems"] == []
    assert panel["entries"][0] == {"role": str(male.id), "label": "", "emoji": "👨", "description": "",
                                   "action": "give"}


async def test_a_failed_post_leaves_nothing_behind(roles):
    before = list(roles.guild.roles)
    roles.channel.reaction_error = fakes.http_error(discord.HTTPException, 400, 10014)
    answer = await roles.save(("👨", "new", "Male"), channel=roles.channel, status=400)
    assert "does not accept 👨" in answer["message"]
    roles.channel.reaction_error = fakes.forbidden()
    await roles.save(("👨", "new", "Male"), channel=roles.channel, status=400)
    assert roles.guild.roles == before and roles.channel.messages == [] and await roles.store.all() == []


async def test_saving_moving_and_deleting(roles):
    panel_id = (await roles.save(*answers(roles)))["id"]
    assert roles.channel.messages == []
    await roles.save(*answers(roles), id=panel_id, channel=roles.channel)
    first = roles.message
    await roles.save(*answers(roles), id=panel_id, channel=roles.channel, title="Who are you?")
    assert roles.channel.messages == [first] and first.embed.title == "Who are you?"

    other = roles.add_channel("other")
    await roles.save(*answers(roles), id=panel_id, channel=other)
    assert roles.channel.messages == [] and other.messages[0].shown() == ["👨", "👩"]
    # Deleted by hand: posting to the same channel starts again.
    other.messages.clear()
    await roles.save(*answers(roles), id=panel_id, channel=other)
    assert len(other.messages) == 1 and len(await roles.store.all()) == 1

    assert await roles.call("POST", "/panels/delete", {"id": panel_id}) == {"warning": None}
    assert other.messages == [] and await roles.store.all() == []
    await roles.save(*answers(roles), id=panel_id, status=404)


async def test_the_page_explains_mistakes(roles):
    red = str(roles.red.id)
    staff = roles.guild.role("Mod", permissions=discord.Permissions(kick_members=True).value)
    for entries, values, text in (
        ([("👨", "")], {}, "Choose a role"), ([("👨", "new")], {}, "becomes the role's name"),
        ([("", red)], {}, "needs an emoji"), ([("👨", red), ("👨", "none", "x")], {}, "different emoji"),
        ([("👨", red), ("👩", red)], {}, "only once"), ([("👨", "none")], {}, "needs a text"),
        ([("👨", red)], {"limit": 2}, "either one"), ([("👨", "none", "x")], {"ways": ["buttons"]}, "only work with"),
        ([("👨", str(staff.id))], {}, "staff permissions"), ([("👨", "5")], {}, "no longer exists"),
        ([("👨", red)], {"title": " "}, "cannot be empty"), ([("👨", red)], {"limit": True}, "whole number"),
        ([("👨", red)], {"ways": ["x"]}, "at least one way"), ([("👨", red)], {"colour": "red"}, "colour"),
        ([("man", red)], {}, "single emoji"), ([("👨", red)], {"entries": 5}, "with entries"),
        ([("👨", red)], {"title": "\ud800"}, "cannot be saved"), ([], {}, "no roles yet"),
        ([("👨", "none", "x" * 80)] * 26, {}, "at most 25"),
        ([(chr(0x1F600 + n), "none", str(n)) for n in range(21)], {}, "at most 20"),
    ):
        answer = await roles.save(*entries, channel=roles.channel, status=400, **values)
        assert text in answer["message"], (entries, values)
    roles.channel.deny(roles.guild.me, "manage_messages")
    assert "Manage Messages" in (await roles.save(*answers(roles), channel=roles.channel, status=400))["message"]
    for body in ({"id": "x", "panel": {}}, {"panel": None}, []):
        await roles.call("POST", "/panels/save", body, 400)
    assert await roles.store.all() == [] and roles.channel.messages == []


async def test_what_the_page_can_offer(roles):
    roles.channel.deny(roles.guild.me, "add_reactions")
    options = await roles.call("GET", "/options")
    assert options["channels"][0]["missing"] == ["Add Reactions"]
    assert "Add Reactions" in options["only_for"]["reactions"]
    offered = {role["name"]: role for role in options["roles"]}
    assert "@everyone" not in offered and offered["Red"] == {
        "id": str(roles.red.id), "name": "Red", "problem": None,
    }
    assert "above @Doppler" in offered["Doppler"]["problem"]


async def test_settings_on_the_page(roles):
    roles.doppler.install(ROOT / "verifier")
    assert "Verifier" in (await roles.call("GET", "/panels"))["hold_up"]
    values = {"who": "role", "required_role_id": str(roles.verified.id)}
    assert (await roles.call("PUT", "/settings", {"values": values}))["hold_up"] is None
    assert await roles.plugin.settings.get("required_role_id") == roles.verified.id
    [plugin] = [p for p in await roles.registry.describe() if p["id"] == "reactionroles"]
    assert plugin["settings_schema"] == []


async def test_the_page_while_disconnected(roles):
    roles.bot.online.clear()
    for path in ("/panels", "/options"):
        assert "connecting" in (await roles.call("GET", path, status=400))["message"]
    assert (await roles.call("GET", "/settings"))["connected"] is False


# ------------------------------------------------ several ways on one message

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 1_200_000  # More than Doppler reads at once.


async def test_all_ways_on_one_message(roles):
    everything = [*answers(roles), ("👍", "none", "Just looking")]
    await roles.save(*everything, ways=["dropdown", "buttons", "reactions"], limit=1, channel=roles.channel)
    message = roles.message
    assert message.shown() == ["👨", "👩", "👍"] and message.buttons == ["Red", "Blue", "Choose roles"]
    await roles.react("👨")
    assert "instead of" in await roles.press(roles.blue)
    assert roles.robin.roles == [roles.blue] and message._find("👨").count == 1
    # The menu, a second press and a vote keep the reactions in step as well.
    await roles.react("👩")
    await roles.choose(await roles.open(), roles.red)
    assert roles.robin.roles == [roles.red] and message._find("👩").count == 1
    await roles.react("👍")
    assert roles.robin.roles == [] and message._find("👍").count == 2
    await roles.press(roles.red)
    assert roles.robin.roles == [roles.red] and message._find("👍").count == 1
    await roles.react("👨")
    await roles.press(roles.red)
    assert roles.robin.roles == [] and message._find("👨").count == 1
    assert "emoji reactions and buttons and dropdown menu" in await roles.command("list")


async def test_buttons_and_a_menu_leave_room_for_each_other(roles):
    many = [("", str(roles.guild.role(f"R{n}").id)) for n in range(25)]
    answer = await roles.save(*many, ways=["buttons", "dropdown"], channel=roles.channel, status=400)
    assert "at most 24" in answer["message"]
    await roles.save(*many[:24], ways=["buttons", "dropdown"], channel=roles.channel)
    assert len(roles.message.buttons) == 25


# ------------------------------------------------- answers that remove a role


async def test_a_reaction_that_removes_a_role(roles):
    red = str(roles.red.id)
    await roles.save(("🔔", red), ("🔕", red, "", "remove"), channel=roles.channel)
    message = roles.message
    assert message.embed.description.endswith(f"🔕 Remove <@&{red}>")
    await roles.react("🔔")
    await roles.react("🔕")
    assert roles.robin.roles == []
    # Both reactions are free to use again, and their removal changes nothing.
    assert [reaction.count for reaction in message.reactions] == [1, 1]
    roles.robin.roles = [roles.red]
    for emoji in ("🔔", "🔕"):
        await roles.react(emoji, kind="remove")
    assert roles.robin.roles == [roles.red]
    await roles.react("🔕", kind="remove")
    assert roles.robin.roles == [roles.red]


async def test_buttons_and_menu_that_remove_a_role(roles):
    red, blue = str(roles.red.id), str(roles.blue.id)
    entries = (("", red), ("", red, "", "remove"), ("", blue, "Leave blue", "remove"))
    await roles.save(*entries, ways=["buttons", "dropdown"], limit=1, channel=roles.channel)
    assert roles.message.buttons == ["Red", "Remove Red", "Leave blue", "Choose roles"]
    drop = f"reactionroles:drop:{blue}"
    assert "nothing changed" in (await roles.interact(drop)).last
    roles.robin.roles = [roles.blue]
    # Losing a role is not a choice, so it does not count for the limit.
    await roles.press(roles.red)
    assert roles.robin.roles == [roles.blue, roles.red]
    assert "no longer have" in (await roles.interact(drop)).last

    roles.robin.roles = [roles.blue, roles.red]
    opened = await roles.open()
    [menu] = items(opened.view)
    assert [(option.label, option.default) for option in menu.options] == [
        ("Red", True), ("Remove Red", False), ("Leave blue", False),
    ]
    assert menu.max_values == 3
    answer = await roles.choose(opened, roles.red, SimpleNamespace(id=-roles.blue.id))
    assert roles.robin.roles == [roles.red] and "Taken away" in answer.last
    await roles.choose(opened, roles.red, SimpleNamespace(id=-roles.red.id))
    assert roles.robin.roles == []


async def test_removing_answers_keep_to_the_rules(roles):
    red = str(roles.red.id)
    await roles.save(("🔕", red, "", "remove"), ways=["reactions", "buttons"], channel=roles.channel)
    roles.robin.roles = [roles.red]
    roles.doppler.install(ROOT / "verifier")
    await roles.react("🔕")
    assert "not set up" in (await roles.interact(f"reactionroles:drop:{red}")).last
    await roles.set(who="always")
    roles.red._permissions = discord.Permissions(ban_members=True).value
    await roles.react("🔕")
    assert "tell an administrator" in (await roles.interact(f"reactionroles:drop:{red}")).last
    assert roles.robin.roles == [roles.red] and roles.message._find("🔕").count == 1
    for entry, text in ((("🔕", "new", "x", "remove"), "already exists"),
                        (("🔕", "none", "x", "remove"), "needs a role"),
                        (("🔕", red, "", "steal"), "only give")):
        assert text in (await roles.save(entry, title="Other", status=400))["message"]


async def test_commands_can_add_an_answer_that_removes(roles):
    await roles.panel(roles.red)
    assert "✅" in await roles.command("add-role", panel="Colours", role=roles.red, action="remove", label="Bye")
    assert roles.message.buttons == ["Red", "Bye"]
    await roles.command("remove-role", panel="Colours", role=roles.red)
    assert roles.message.buttons == []


# ------------------------------------------------------------ message design


async def test_pictures_and_footer(roles):
    data = base64.b64encode(PNG).decode()
    upload = (await roles.call("POST", "/pictures", {"data": data}))["id"]
    look = {"image": upload, "thumbnail": "https://example.com/a.png?x=1", "footer": "Ask staff"}
    panel_id = (await roles.save(*answers(roles), channel=roles.channel, **look))["id"]
    message = roles.message
    assert message.files == {"image.png": PNG} and message.embed.image.url == "attachment://image.png"
    assert (message.embed.thumbnail.url, message.embed.footer.text) == (look["thumbnail"], "Ask staff")
    [panel] = (await roles.call("GET", "/panels"))["panels"]
    assert {key: panel[key] for key in look} == look
    shown = await roles.call("GET", f"/picture?id={upload.removeprefix('upload:')}")
    assert shown["data"] == f"data:image/png;base64,{data}"

    # Later changes keep the picture, and it is forgotten once nothing shows it.
    await roles.command("edit", panel="Gender", title="Who?")
    assert message.files == {"image.png": PNG} and message.embed.title == "Who?"
    await roles.store.db.execute("UPDATE pictures SET uploaded_at = 0")
    await roles.save(*answers(roles), id=panel_id, footer="x")
    assert message.files == {} and message.embed.image.url is None and await roles.store.count_pictures() == 0


async def test_wrong_pictures(roles):
    for data, status, text in (
        (b"<svg></svg>", 400, "Only PNG"), (b"", 400, "completely"), (PNG * 2, 413, "too large"),
        (PNG * 3, 413, "too large"),
    ):
        answer = await roles.call("POST", "/pictures", {"data": base64.b64encode(data).decode()}, status)
        assert text in answer["message"]
    for picture, text in (
        ("http://example.com/a.png", "https://"), ("javascript:alert(1)", "https://"), ("upload:../x", "https://"),
        ("https://a", "https://"), (f"upload:{'0' * 32}.png", "gone"),
    ):
        answer = await roles.save(*answers(roles), image=picture, channel=roles.channel, status=400)
        assert text in answer["message"], picture
    assert "at most 200" in (await roles.save(*answers(roles), footer="x" * 201, status=400))["message"]
    await roles.call("GET", "/picture?id=nope", status=400)
    await roles.call("GET", f"/picture?id={'0' * 32}.png", status=404)
    assert roles.channel.messages == [] and await roles.store.all() == []


async def test_uploads_need_attach_files(roles):
    upload = (await roles.call("POST", "/pictures", {"data": base64.b64encode(b"GIF89a").decode()}))["id"]
    roles.channel.deny(roles.guild.me, "attach_files")
    await roles.save(*answers(roles), channel=roles.channel)
    answer = await roles.save(*answers(roles), title="Two", thumbnail=upload, channel=roles.channel, status=400)
    assert "Attach Files" in answer["message"]


@pytest.mark.parametrize("style", ["reactions", "buttons", "dropdown"])
async def test_messages_from_earlier_versions_keep_working(roles, style):
    await roles.save(*answers(roles), ways=[style], channel=roles.channel)
    # The database exactly as version 1.1.0 left it.
    old = [{"role_id": role.id, "label": "", "emoji": emoji, "description": ""}
           for role, emoji in ((roles.red, "👨"), (roles.blue, "👩"))]
    store = roles.store
    await store.db.executescript("DROP TABLE panels; DROP TABLE pictures; PRAGMA user_version = 0;")
    await store.db.executescript(sys.modules[type(store).__module__].MIGRATIONS[0] + "PRAGMA user_version = 1;")
    await store.db.execute(
        "INSERT INTO panels (id, title, description, colour, style, max_roles, roles, channel_id, message_id) "
        "VALUES (1, 'Old', '', 0, ?, 1, ?, ?, ?)", (style, json.dumps(old), roles.channel.id, roles.message.id)
    )
    assert await roles.registry.reload("reactionroles"), roles.registry.errors
    if style == "reactions":
        await roles.react("👨")
    elif style == "buttons":
        await roles.press(roles.red)
    else:
        await roles.choose(await roles.open(), roles.red)
    assert roles.robin.roles == [roles.red]
    [panel] = (await roles.call("GET", "/panels"))["panels"]
    assert panel["ways"] == [style] and panel["entries"][0]["action"] == "give"
