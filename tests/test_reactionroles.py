import asyncio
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

    def __init__(self, doppler):
        self.doppler, self.bot, self.guild, self.registry = doppler, doppler.bot, doppler.guild, doppler.registry
        self.channel = self.guild.channel("roles")
        self.red, self.blue, self.green = (self.guild.role(name) for name in ("Red", "Blue", "Green"))
        self.verified = self.guild.role("Verified")
        self.guild.me.roles = [self.guild.role("Doppler", position=5)]
        self.guild.me.guild_permissions = discord.Permissions(manage_roles=True)
        self.admin = Member(self.guild, "Sam", roles=[self.guild.role("Admin", position=3)])
        self.admin.guild_permissions = discord.Permissions(manage_roles=True)
        self.robin = Member(self.guild, "Robin")
        self.guild.members = [self.guild.me, self.admin, self.robin]
        self.guild.fetch_member = self.fetch_member

    plugin = property(lambda self: self.registry.loaded["reactionroles"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    message = property(lambda self: self.channel.messages[-1])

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
async def roles(doppler):
    harness = Harness(doppler)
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
    other = roles.guild.channel("other")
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
