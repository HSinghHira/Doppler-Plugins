"""One-click setup, undo and the image captcha.

Channels here decide who sees them with discord.py's own permission code.
"""

import asyncio
import struct
import time
import zlib
from datetime import timedelta

import discord
import fakes
import pytest

from verifier import captcha

VIEW = discord.Permissions(view_channel=True).value
ALLOW, DENY = discord.PermissionOverwrite(view_channel=True), discord.PermissionOverwrite(view_channel=False)


class Role(fakes.Role):
    async def edit(self, *, permissions, reason):
        await asyncio.sleep(0)
        self.guild.log.append(("base", self.name, permissions.view_channel))
        self._permissions = permissions.value

    async def delete(self, *, reason):
        self.guild.roles.remove(self)


class _Rules:
    """Real permission rules over the fake's `permissions` dictionary."""

    error = None
    born = None

    @property
    def _overwrites(self):
        rows = [discord.abc._Overwrites({"id": who.id, "type": int(not isinstance(who, discord.Role)),
                                         "allow": o.pair()[0].value, "deny": o.pair()[1].value})
                for who, o in self.permissions.items()]
        return sorted(rows, key=lambda row: row.id != self.guild.id)

    created_at = property(lambda self: self.born)
    overwrites_for = discord.abc.GuildChannel.overwrites_for
    permissions_for = discord.abc.GuildChannel.permissions_for

    async def set_permissions(self, who, *, overwrite, reason):
        await asyncio.sleep(0)
        if self.error:
            raise self.error
        self.guild.log.append((self.name, who.name, overwrite.view_channel if overwrite else None))
        # Discord passes a category's change on to the channels that are synced with it.
        synced = [c for c in self.guild.channels if c.category is self and c.permissions == self.permissions]
        for channel in (self, *synced):
            if overwrite is None:
                if channel is self and who not in channel.permissions:
                    raise fakes.not_found()
                channel.permissions.pop(who, None)
            else:
                channel.permissions[who] = overwrite


class Channel(_Rules, fakes.TextChannel):
    pass


class Category(_Rules, fakes.CategoryChannel):
    category = category_id = None


class Server:
    """A server with public, private and staff channels, before anything is hidden."""

    def __init__(self, harness):
        self.h, self.guild = harness, harness.guild
        guild = self.guild
        guild.log = []
        everyone = Role(guild, "@everyone", guild.id, position=0, permissions=VIEW | discord.Permissions.text().value)
        guild.default_role = guild.everyone = everyone
        self.staff_role = Role(guild, "Staff", position=3)
        bot_role = Role(guild, "Doppler", position=5, permissions=discord.Permissions.all().value & ~8)
        guild.roles[:] = [everyone, self.staff_role, bot_role]
        guild.channels.clear()
        guild.rules_channel = None
        guild.by_category = self.by_category
        guild.create_role, guild.create_text_channel = self.create_role, self.create_text_channel
        harness.staff.roles = [self.staff_role]
        guild.me.roles = [bot_role]
        guild.me.guild_permissions = discord.Permissions(bot_role._permissions)
        self.general, self.rules = self.channel("general"), self.channel("rules")
        self.staff = self.channel("staff", {everyone: DENY, self.staff_role: ALLOW})
        self.robot = fakes.Member(guild, "Robot", joined_days=30)
        self.robot.bot = True
        guild.members.append(self.robot)
        self.new = fakes.Member(guild, "New")

    def by_category(self):
        channels = [c for c in self.guild.channels if not isinstance(c, Category)]
        groups = (None, *self.guild.categories)
        return [(group, [c for c in channels if c.category is group]) for group in groups]

    def channel(self, name, permissions=None, category=None, kind=Channel):
        channel = kind(self.guild, name)
        channel.permissions = dict(permissions or {})
        channel.born = discord.utils.utcnow() - timedelta(days=9)
        if category:
            channel.category, channel.category_id = category, category.id
        self.guild.channels.append(channel)
        return channel

    async def create_role(self, *, name, permissions, reason):
        role = Role(self.guild, name, permissions=permissions.value)
        self.guild.roles.append(role)
        return role

    async def create_text_channel(self, name, *, overwrites, position, reason):
        return self.channel(name, overwrites)

    @property
    def verified(self):
        return next((role for role in self.guild.roles if role.name == "Verified"), None)

    def sees(self, member) -> set[str]:
        member._roles = discord.utils.SnowflakeList(role.id for role in member.roles)
        member._permissions = 0
        member.is_timed_out = lambda: False
        return {c.name for c in self.guild.channels
                if not isinstance(c, Category) and c.permissions_for(member).view_channel}

    async def plan(self, keep=None):
        status, body = await self.h.call("POST", "/setup/plan", {} if keep is None else {"keep": keep})
        assert status == 200, body
        return body

    async def run(self, keep=None):
        plan = await self.plan(keep)
        assert plan["blockers"] == []
        chosen = [c["id"] for c in plan["channels"] if c["keep"]]
        status, body = await self.h.call("POST", "/setup", {"keep": chosen, "plan": plan["plan"]})
        assert status == 200, body
        return await self.finish()

    async def undo(self, **body):
        status, answer = await self.h.call("POST", "/setup/undo", body)
        assert status == 200, answer
        return await self.finish()

    async def finish(self):
        setup = self.h.service.setup
        await asyncio.wait_for(setup.task, 5)
        return setup.progress

    async def undo_offer(self):
        return (await self.h.call("GET", "/overview"))[1]["setup"]["undo"]


@pytest.fixture
async def server(verifier):
    server = Server(verifier)
    # me.permissions_for needs its real roles.
    server.sees(server.guild.me)
    await verifier.set(verified_role_id=0, review_channel_id=0, reviewer_role_id=server.staff_role.id)
    await verifier.store.clear_published()
    verifier.service.installed_at -= 60
    server.new.joined_at = discord.utils.utcnow()
    server.guild.members.append(server.new)
    await verifier.event("member_join", server.new)
    return server


# ------------------------------------------------------------------- setup

async def test_plan_changes_nothing(server):
    before = [dict(c.permissions) for c in server.guild.channels]
    plan = await server.plan()
    text = str(plan["steps"])
    assert "Create the role @Verified" in text and "#general" in text and "#staff" not in text
    assert "2 existing members and 2 bots" in text and plan["unverified"] == 1
    assert "changes" not in plan and {c["name"] for c in plan["channels"]} == {"general", "rules"}
    assert server.verified is None and server.guild.log == []
    assert [dict(c.permissions) for c in server.guild.channels] == before
    assert await server.undo_offer() is None


async def test_setup_and_undo(server):
    h = server.h
    people = (h.old, h.staff, server.robot, server.guild.me)
    seen = [server.sees(who) for who in people]
    progress = await server.run([str(server.rules.id)])
    assert progress["error"] is None and progress["running"] is False
    assert server.sees(server.new) == {"rules", "verify"}
    assert [server.sees(who) - {"verify"} for who in people] == seen
    later = server.channel("later")
    later.born = discord.utils.utcnow() + timedelta(minutes=1)
    assert "later" not in server.sees(server.new) and "later" in server.sees(h.old)

    problems = (await h.call("GET", "/overview"))[1]["problems"]
    assert not any("Unverified members can see" in problem["text"] for problem in problems)
    await h.service.begin(server.new)
    channel = next(c for c in server.guild.channels if c.name == "verify")
    assert channel.messages[0].buttons == ["Verify"]
    assert channel.permissions_for(server.new).send_messages is False

    offer = await server.undo_offer()
    assert offer["exposed"] == ["#later"] and offer["created"] == ["@Verified", "#verify"] and offer["edited"] == []
    progress = await server.undo(delete=True)
    assert progress["error"] is None and progress["notes"] == []
    assert server.verified is None and channel not in server.guild.channels
    assert server.sees(server.new) == {"general", "rules", "later"}
    assert server.rules.permissions == {} and server.sees(h.old) == {"general", "rules", "later"}
    assert await server.undo_offer() is None
    assert (await h.service.config())["verified_role_id"] == 0
    assert (await h.store.panel())["message_id"] is None
    assert (await h.call("POST", "/setup/undo", {}))[0] == 409


async def test_second_run_has_nothing_to_do(server):
    await server.run()
    plan = await server.plan()
    assert plan["steps"] == []
    status, body = await server.h.call("POST", "/setup", {"keep": [], "plan": plan["plan"]})
    assert status == 409 and "nothing left" in body["message"]


async def test_undo_can_keep_the_role_and_channel(server):
    await server.run()
    await server.undo()
    assert server.verified is not None and "verify" in server.sees(server.new)
    assert (await server.h.service.config())["verified_role_id"] == server.verified.id
    assert server.guild.default_role.permissions.view_channel


async def test_synced_categories(server):
    """Discord passes a category's change on, also to a channel that should stay visible."""
    everyone = server.guild.default_role
    open_one = server.channel("Public", {everyone: ALLOW}, kind=Category)
    kept, chat = (server.channel(name, {everyone: ALLOW}, open_one) for name in ("info", "chat"))
    assert (await server.run([str(kept.id)]))["error"] is None
    assert server.sees(server.new) == {"info", "verify"}
    assert {"info", "chat", "general"} <= server.sees(server.h.old)
    await server.undo(delete=True)
    assert server.sees(server.new) == {"general", "rules", "info", "chat"}
    assert kept.permissions == chat.permissions == open_one.permissions == {everyone: ALLOW}
    assert all(c.overwrites_for(everyone).view_channel is True for c in (kept, chat, open_one))


async def test_channels_hidden_by_default_stay_hidden(server):
    """Where @everyone sees nothing by default, verified members must not gain staff channels."""
    everyone = server.guild.default_role
    everyone._permissions &= ~VIEW
    server.general.permissions = {everyone: ALLOW}
    server.rules.permissions = {server.staff_role: ALLOW}  # Private only because of the default.
    before = server.sees(server.h.old)
    assert (await server.run([]))["error"] is None
    assert server.sees(server.h.old) - {"verify"} == before == {"general"}
    assert server.sees(server.new) == {"verify"}
    await server.undo(delete=True)
    assert server.sees(server.new) == {"general"} and server.general.permissions == {everyone: ALLOW}


async def test_nothing_is_hidden_when_a_member_cannot_get_the_role(server):
    server.h.old.role_error = fakes.http_error(discord.HTTPException, 500)
    progress = await server.run()
    assert "no channel was hidden" in progress["error"] and server.guild.log == []
    assert server.sees(server.new) == {"general", "rules", "verify"}
    server.h.old.role_error = None
    assert (await server.run())["error"] is None
    assert server.sees(server.new) == {"verify"}
    assert [role.name for role in server.guild.roles].count("Verified") == 1


async def test_a_refused_channel_stops_before_the_rest_is_hidden(server):
    server.rules.error = fakes.forbidden()
    progress = await server.run([str(server.rules.id)])
    assert "#rules" in progress["error"]
    assert "general" in server.sees(server.new)
    server.rules.error = None
    await server.undo(delete=True)
    assert server.verified is None and server.sees(server.new) == {"general", "rules"}


async def test_changed_server_needs_a_new_look(server):
    plan = await server.plan()
    server.channel("surprise", {server.guild.default_role: ALLOW})
    status, body = await server.h.call("POST", "/setup", {"keep": [], "plan": plan["plan"]})
    assert status == 409 and "changed since you looked" in body["message"]
    assert server.verified is None and not server.h.service.setup.running


async def test_only_one_change_at_a_time(server):
    plan = await server.plan()
    body = {"keep": [], "plan": plan["plan"]}
    results = await asyncio.gather(*(server.h.call("POST", "/setup", body) for _ in range(2)))
    assert sorted(status for status, _ in results) == [200, 409]
    await server.finish()


async def test_blockers(server):
    server.guild.me.guild_permissions = discord.Permissions(manage_roles=True)
    plan = await server.plan()
    assert "Manage Channels" in plan["blockers"][0]
    assert (await server.h.call("POST", "/setup", {"keep": [], "plan": plan["plan"]}))[0] == 409
    server.guild.me.guild_permissions = discord.Permissions.all()
    server.general.permissions = {server.guild.default_role: ALLOW, server.guild.me: DENY}
    assert "#general" in str((await server.plan([]))["blockers"])


async def test_unload_stops_a_setup_and_undo_still_works(server):
    server.guild.members += [fakes.Member(server.guild, f"m{n}", joined_days=9) for n in range(50)]
    plan = await server.plan()
    await server.h.call("POST", "/setup", {"keep": [], "plan": plan["plan"]})
    task = server.h.service.setup.task
    for _ in range(40):
        await asyncio.sleep(0)
    await server.h.registry.unload("verifier")
    assert task.done()
    assert server.guild.default_role.permissions.view_channel
    assert await server.h.registry.load("verifier")
    if await server.undo_offer():
        await server.undo(delete=True)
    assert server.sees(server.h.old) == {"general", "rules"}


# -------------------------------------------------------------------- undo

async def test_undo_leaves_later_edits_alone(server):
    await server.run([str(server.rules.id)])
    everyone = server.guild.default_role
    server.rules.permissions[everyone] = DENY  # Made private by hand.
    server.general.permissions[server.verified] = discord.PermissionOverwrite(send_messages=False)
    assert (await server.undo_offer())["edited"] == ["@everyone in #rules"]
    progress = await server.undo(delete=True)
    assert server.rules.permissions == {everyone: DENY}
    assert any("#rules" in note for note in progress["notes"])
    assert any("@Verified was not deleted" in note and "#general" in note for note in progress["notes"])
    assert server.verified is not None and "general" in server.sees(server.new)


async def test_undo_keeps_other_permissions_of_a_channel(server):
    everyone = server.guild.default_role
    server.general.permissions = {everyone: discord.PermissionOverwrite(view_channel=True, add_reactions=False)}
    await server.run()
    assert server.general.permissions[everyone] == discord.PermissionOverwrite(add_reactions=False)
    server.general.permissions[everyone].embed_links = False
    await server.undo()
    assert server.general.permissions[everyone] == discord.PermissionOverwrite(
        view_channel=True, add_reactions=False, embed_links=False
    )


async def test_undo_can_be_tried_again(server):
    await server.run([str(server.rules.id)])
    server.rules.error = fakes.forbidden()
    assert "#rules" in (await server.undo(delete=True))["error"]
    assert "general" in server.sees(server.new) and server.verified is not None  # Everyone sees the server first.
    server.rules.error = None
    assert (await server.undo(delete=True))["error"] is None
    assert server.verified is None and server.rules.permissions == {}


async def test_bad_setup_input(server):
    call = server.h.call
    for body in ({"keep": "x"}, {"keep": [True]}, {"keep": ["x"]}, {"keep": ["1"] * 1001}):
        assert (await call("POST", "/setup/plan", body))[0] == 400
    for body in ({}, {"keep": [], "plan": 5}, {"keep": [], "plan": "x"}, {"plan": "x" * 64}):
        assert (await call("POST", "/setup", body))[0] == 400
    assert (await call("POST", "/setup/undo", {"delete": "yes"}))[0] == 400
    server.h.bot.online.clear()
    assert (await call("POST", "/setup/plan", {}))[0] == 503


# ----------------------------------------------------------------- captcha

def test_picture_is_a_valid_png():
    for code in ("".join(captcha.LETTERS)[:5], "".join(captcha.LETTERS)[-5:], captcha.new_code()):
        started = time.perf_counter()
        data = captcha.draw(code)
        assert time.perf_counter() - started < 2
        assert data.startswith(b"\x89PNG\r\n\x1a\n") and struct.unpack(">II", data[16:24]) == (360, 120)
        size, = struct.unpack(">I", data[33:37])
        assert len(zlib.decompress(data[41:41 + size])) == 120 * (360 * 3 + 1)
    assert not set("0O1IL2Z5S8BUV") & (set(captcha.LETTERS) - {"L"})


async def submit(verifier, form, member, text):
    form.code._value = text
    interaction = fakes.Interaction(member, verifier.verify)
    await form.on_submit(interaction)
    return interaction


async def picture(verifier, member):
    """Press the panel's button and open the form under the picture."""
    started = await verifier.start(member)
    opened = fakes.Interaction(member, verifier.verify)
    await verifier._run(started.view, started.view.enter, opened)
    return started.view, opened.modal


async def test_image_captcha(verifier):
    await verifier.set(check="image")
    member = await verifier.join()
    view, form = await picture(verifier, member)
    code = view.challenge.code
    assert code not in view.text
    assert "2 tries left" in (await submit(verifier, form, member, "00000")).last
    assert "does not count" in (await submit(verifier, form, member, code)).last  # One answer for each picture.

    old_view, old_form = await picture(verifier, member)
    view, form = await picture(verifier, member)
    assert "does not count" in (await submit(verifier, form=old_form, member=member, text=old_view.challenge.code)).last
    spaced = f" {view.challenge.code[:2].lower()} {view.challenge.code[2:]}"
    assert "Welcome" in (await submit(verifier, form, member, spaced)).last


async def test_simultaneous_answers_count_once(verifier):
    await verifier.set(check="image")
    member = await verifier.join()
    view, form = await picture(verifier, member)
    again = fakes.Interaction(member, verifier.verify)
    await verifier._run(view, view.enter, again)
    await asyncio.gather(*(submit(verifier, f, member, "00000") for f in (form, again.modal)))
    assert (await verifier.store.get(member.id))["attempts"] == 1


async def test_members_who_cannot_see_pictures_can_ask_staff(verifier):
    await verifier.set(check="image")
    member = await verifier.join()
    view = (await verifier.start(member)).view
    interaction = fakes.Interaction(member, verifier.verify)
    await verifier._run(view, view.ask, interaction)
    assert "Staff" in interaction.last and await verifier.reasons(member) == ["asked"]
    assert len(verifier.reviews.messages) == 1


async def test_unload_stops_an_open_form(verifier):
    await verifier.set(check="image")
    view, form = await picture(verifier, await verifier.join())
    await verifier.registry.unload("verifier")
    assert view.is_finished() and form.is_finished()


