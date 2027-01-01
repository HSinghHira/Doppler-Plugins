"""Giveaways: entering, the draw, rerolls, other plugins, commands and the page's endpoints."""

import asyncio
import importlib
import time
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

from dopplerbot.plugins import endpoints

HOUR, DAY = 3600, 86400


class Person(fakes.Member):
    letters = None

    def __init__(self, guild, name, **options):
        super().__init__(guild, name, **options)
        self.name = name.lower()
        guild.members.append(self)

    async def send(self, content, **options):
        if self.letters is None:
            raise fakes.forbidden()
        self.letters.append(content)


class Channel(fakes.TextChannel):
    """Messages that can be linked to and deleted, as the plugin does."""

    edit_error = None

    async def send(self, *args, **options):
        message = await super().send(*args, **options)
        message.jump_url = f"https://discord.com/channels/{message.id}"
        return message

    def get_partial_message(self, message_id):
        partial = super().get_partial_message(message_id)
        edit = partial.edit

        async def checked(**options):
            if self.edit_error:
                raise self.edit_error
            await edit(**options)

        partial.edit = checked
        return partial


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.guild.name = "The {prize} Tavern"
        self.channel = Channel(self.guild, "giveaways")
        self.guild.channels.append(self.channel)
        self.role, self.other = self.guild.role("Gamers"), self.guild.role("Artists")
        self.staff = Person(self.guild, "Alex", manage_guild=True)

    plugin = property(lambda self: self.doppler.registry.loaded["giveaways"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    posts = property(lambda self: self.channel.messages)

    def module(self, name):
        return importlib.import_module(type(self.plugin).__module__.rpartition(".")[0] + "." + name)

    async def load(self):
        assert await self.doppler.registry.load("giveaways"), self.doppler.registry.errors
        # The tests decide when the clock ticks.
        self.service._task.cancel()
        return self

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/giveaways{path}", **options) as response:
            return response.status, await response.json()

    def spec(self, **values):
        return {"channel_id": str(self.channel.id), "prize": "Steam key"} | values

    async def ask(self, giveaway):
        return await self.call("POST", "/giveaways/start", {"giveaway": giveaway, "ends_at": int(time.time()) + DAY})

    async def start(self, **values):
        status, body = await self.ask(self.spec(**values))
        assert status == 200, body
        return body["id"]

    async def act(self, action, giveaway_id, **values):
        return await self.call("POST", f"/giveaways/{action}", {"id": giveaway_id, **values})

    async def press(self, user, giveaway_id, kind="enter"):
        interaction = fakes.Interaction(user, self.channel)
        interaction.type = discord.InteractionType.component
        interaction.data = {"custom_id": f"giveaways:{kind}:{giveaway_id}"}
        for listener in self.bot.extra_events["on_interaction"]:
            await listener(interaction)
        return interaction.last

    async def crowd(self, giveaway_id, number=3):
        people = [Person(self.guild, f"Player {index}") for index in range(number)]
        for person in people:
            assert "You are in" in await self.press(person, giveaway_id)
        return people

    async def shown(self, giveaway_id):
        _, body = await self.call("GET", "/overview")
        return next(shown for shown in body["giveaways"] if shown["id"] == giveaway_id)

    async def won(self, giveaway_id):
        return [int(winner["id"]) for winner in (await self.shown(giveaway_id))["winners"]]

    async def pass_time(self, giveaway_id):
        """Let the giveaway end by the clock."""
        await self.store.change(int(giveaway_id), ends_at=int(time.time()) - 1)
        return await self.service.tick()

    async def command(self, name, user=None, **arguments):
        interaction = fakes.Interaction(user or self.staff, self.channel)
        cog = self.bot.get_cog("GiveawayCog")
        command = {command.name: command for command in cog.walk_app_commands()}[name]
        try:
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last


@pytest.fixture
async def give(doppler, http):
    doppler.install(ROOT / "giveaways")
    return await Harness(doppler, http).load()


# ------------------------------------------------------------------- entering

async def test_start_posts_a_message_with_a_button(give):
    giveaway_id = await give.start(text="Any game you like", winners=2, mention=str(give.role.id),
                                   roles=[str(give.role.id)], level=0, member_days=7, colour="#FF0000")
    (post,) = give.posts
    assert post.content == give.role.mention and [role.id for role in post.allowed_mentions.roles] == [give.role.id]
    assert post.allowed_mentions.everyone is False and post.buttons == ["Enter"]
    assert post.embed.title == "🎁 Steam key" and post.embed.colour.value == 0xFF0000
    for part in ("Any game you like", "2 winners", "0 entries", give.role.mention, "at least 7 days"):
        assert part in post.embed.description
    # The cog answers the button. A view that discord.py keeps would answer as well.
    assert not give.bot._connection._view_store._views.get(post.id)
    assert (await give.shown(giveaway_id))["posted"] is True


async def test_enter_and_leave(give):
    giveaway_id = await give.start()
    robin = Person(give.guild, "Robin")
    assert "You are in" in await give.press(robin, giveaway_id)
    assert "already in" in await give.press(robin, giveaway_id)
    await give.service.tick()
    assert "1 entry" in give.posts[0].embed.description
    assert "You left" in await give.press(robin, giveaway_id, "leave")
    assert "not in this giveaway" in await give.press(robin, giveaway_id, "leave")
    give.service._redraw_at.clear()
    await give.service.tick()
    assert "0 entries" in give.posts[0].embed.description
    assert "does not exist" in await give.press(robin, 999)


async def test_entry_count_is_not_updated_for_every_press(give):
    giveaway_id = await give.start()
    await give.crowd(giveaway_id, 1)
    await give.service.tick()
    await give.crowd(giveaway_id, 2)
    assert await give.service.tick() <= 10
    assert "1 entry" in give.posts[0].embed.description
    await give.service.tick(time.time() + 11)
    assert "3 entries" in give.posts[0].embed.description


@pytest.mark.parametrize("mode, roles, ok", [
    ("any", [], False), ("any", ["role"], True), ("all", ["role"], False), ("all", ["role", "other"], True),
])
async def test_required_roles(give, mode, roles, ok):
    giveaway_id = await give.start(roles=[str(give.role.id), str(give.other.id)], roles_mode=mode)
    answer = await give.press(Person(give.guild, "Robin", roles=[getattr(give, role) for role in roles]), giveaway_id)
    assert ("You are in" if ok else "Missing") in answer


async def test_other_requirements(give):
    giveaway_id = await give.start(blocked=[str(give.other.id)], member_days=10, account_days=30)
    answer = await give.press(Person(give.guild, "New", age_days=5, joined_days=3, roles=[give.other]), giveaway_id)
    assert "Not for members" in answer and "3 of 10 days" in answer and "5 of 30 days" in answer
    pending = Person(give.guild, "Pending", joined_days=20)
    pending.pending = True
    assert "rules" in await give.press(pending, giveaway_id)
    assert "You are in" in await give.press(Person(give.guild, "Robin", joined_days=20), giveaway_id)


async def test_nobody_enters_after_the_end(give):
    giveaway_id = await give.start()
    await give.store.change(int(giveaway_id), ends_at=int(time.time()))
    assert "over" in await give.press(Person(give.guild, "Late"), giveaway_id)
    # Also not between the check and the entry.
    assert await give.store.enter(int(giveaway_id), 5, int(time.time())) is False


# ------------------------------------------------- Levels, Invites, Verifier

async def test_levels_and_invites(give):
    for plugin_id in ("levels", "invites"):
        status, body = await give.ask(give.spec(**{"level" if plugin_id == "levels" else plugin_id: 2}))
        assert status == 400 and "not running" in body["message"]
        give.doppler.install(ROOT / plugin_id)
        assert await give.doppler.registry.load(plugin_id), give.doppler.registry.errors
    levels, invites = (give.doppler.registry.loaded[name].instance.service for name in ("levels", "invites"))

    giveaway_id = await give.start(level=2, invites=3)
    robin = Person(give.guild, "Robin")
    answer = await give.press(robin, giveaway_id)
    assert "Level 0 of 2" in answer and "0 of 3 invites" in answer
    await levels.change_xp(robin, "give", 5000)
    await invites.change_bonus(robin, 3, True)
    give.service.neighbours._known.clear()
    assert "You are in" in await give.press(robin, giveaway_id)

    # A draw cannot wait for a plugin that was removed. Robin was checked on entering.
    await give.doppler.registry.unload("levels")
    assert "Levels is not running" in await give.press(Person(give.guild, "Kim"), giveaway_id)
    assert "Levels is not running" in (await give.shown(giveaway_id))["problem"]
    await give.act("end", giveaway_id)
    assert await give.won(giveaway_id) == [robin.id]


async def test_lost_invites_cost_the_prize(give):
    give.doppler.install(ROOT / "invites")
    await give.doppler.registry.load("invites")
    invites = give.doppler.registry.loaded["invites"].instance.service
    giveaway_id = await give.start(invites=3)
    robin = Person(give.guild, "Robin")
    await invites.change_bonus(robin, 3, True)
    await give.press(robin, giveaway_id)
    await invites.change_bonus(robin, 0, False)
    give.service.neighbours._known.clear()
    _, body = await give.act("end", giveaway_id)
    assert body["winners"] == [] and "nobody who entered can win" in give.posts[-1].content


async def test_verifier_has_to_be_considered(give):
    running = await give.start()
    give.doppler.install(ROOT / "verifier")
    status, body = await give.ask(give.spec())
    assert status == 400 and "Verifier" in body["message"]
    robin = Person(give.guild, "Robin")
    assert "Nobody can enter" in await give.press(robin, running)
    await give.call("PUT", "/settings", {"values": {"who": "role", "need_role_id": str(give.role.id)}})
    assert "Missing role" in await give.press(robin, running)
    robin.roles.append(give.role)
    assert "You are in" in await give.press(robin, running)
    await give.call("PUT", "/settings", {"values": {"who": "always"}})
    assert "You are in" in await give.press(Person(give.guild, "Kim"), running)


# ------------------------------------------------------------------- the draw

async def test_draw_at_the_end(give):
    giveaway_id = await give.start(winners=2)
    people = await give.crowd(giveaway_id, 5)
    await give.pass_time(giveaway_id)
    winners = await give.won(giveaway_id)
    assert len(set(winners)) == 2 and set(winners) <= {person.id for person in people}
    card, news = give.posts
    assert card.buttons == [] and "Won by" in card.embed.description and "5 entries" in card.embed.description
    assert all(f"<@{winner}>" in news.content for winner in winners) and "**Steam key**" in news.content
    assert {user.id for user in news.allowed_mentions.users} == set(winners)
    assert not news.allowed_mentions.everyone and not news.allowed_mentions.roles
    assert news.reference.message_id == card.id
    await give.service.tick()
    assert len(give.posts) == 2


async def test_only_who_still_qualifies_wins(give):
    giveaway_id = await give.start(winners=5, roles=[str(give.role.id)])
    stays, leaves, loses = (Person(give.guild, name, roles=[give.role]) for name in ("Stays", "Leaves", "Loses"))
    for person in (stays, leaves, loses):
        await give.press(person, giveaway_id)
    give.guild.members.remove(leaves)
    loses.roles.clear()
    _, body = await give.call("GET", f"/entries?id={giveaway_id}")
    assert [entry["problem"] for entry in body["entries"]] == [None, "Left the server", "Missing role: @Gamers"]
    await give.pass_time(giveaway_id)
    assert await give.won(giveaway_id) == [stays.id]


async def test_deleted_role_does_not_cost_the_prize(give):
    giveaway_id = await give.start(roles=[str(give.role.id)])
    robin = Person(give.guild, "Robin", roles=[give.role])
    await give.press(robin, giveaway_id)
    give.guild.roles.remove(give.role)
    robin.roles.clear()
    assert "no longer exists" in (await give.shown(giveaway_id))["problem"]
    assert "Missing" in await give.press(Person(give.guild, "Kim"), giveaway_id)
    await give.pass_time(giveaway_id)
    assert await give.won(giveaway_id) == [robin.id]


async def test_every_entry_can_win(give):
    giveaway_id = await give.start()
    people = await give.crowd(giveaway_id, 3)
    giveaway = await give.store.get(int(giveaway_id))
    drawn = {(await give.service._draw(giveaway, 1, set()))[0] for _ in range(100)}
    assert drawn == {person.id for person in people}


async def test_nobody_entered(give):
    giveaway_id = await give.start()
    await give.pass_time(giveaway_id)
    assert "nobody entered" in give.posts[-1].content
    status, body = await give.act("reroll", giveaway_id)
    assert status == 400 and "Nobody else" in body["message"]


async def test_discord_refuses_the_result(give):
    giveaway_id = await give.start()
    await give.crowd(giveaway_id, 3)
    give.channel.send_error = fakes.forbidden()
    await give.pass_time(giveaway_id)
    winners = await give.won(giveaway_id)
    assert len(winners) == 1 and "not announced yet" in (await give.shown(giveaway_id))["problem"]
    give.channel.send_error = None
    await give.service.tick()
    assert len(give.posts) == 1   # Not before the next attempt is due.
    await give.service.tick(time.time() + 301)
    assert await give.won(giveaway_id) == winners and f"<@{winners[0]}>" in give.posts[-1].content
    assert (await give.shown(giveaway_id))["problem"] is None


async def test_private_messages(give):
    await give.call("PUT", "/settings", {"values": {"dm": True}})
    giveaway_id = await give.start(winners=2)
    open_one, closed = await give.crowd(giveaway_id, 2)
    open_one.letters = []
    await give.pass_time(giveaway_id)
    assert len(open_one.letters) == 1 and "Steam key" in open_one.letters[0] and len(give.posts) == 2


async def test_win_message(give):
    status, body = await give.call("PUT", "/settings", {"values": {"win_message": "x" * 1001}})
    assert status == 400 and "1000" in body["message"]
    await give.call("PUT", "/settings", {"values": {"win_message": "**{prize}** from {host} on {server}. @everyone"}})
    giveaway_id = await give.start(prize="{winners}")
    (robin,) = await give.crowd(giveaway_id, 1)
    await give.act("end", giveaway_id)
    # Winners are always mentioned, and what is filled in is not filled in again.
    news = give.posts[-1]
    assert news.content == (f"<@{robin.id}> **{{winners}}** from The {{prize}} Tavern on The {{prize}} Tavern. "
                            "@everyone")
    assert news.allowed_mentions.everyone is False


# --------------------------------------------------------- rerolls and changes

async def test_reroll_one_winner(give):
    giveaway_id = await give.start(winners=2)
    people = await give.crowd(giveaway_id, 4)
    await give.act("end", giveaway_id)
    first, second = await give.won(giveaway_id)
    status, body = await give.act("reroll", giveaway_id, winner=str(first))
    assert status == 200 and len(body["new"]) == 1
    third = int(body["new"][0]["id"])
    assert third not in (first, second) and await give.won(giveaway_id) == [second, third]
    news = give.posts[-1]
    assert "New draw" in news.content and [user.id for user in news.allowed_mentions.users] == [third]
    assert f"<@{third}>" in give.posts[0].embed.description and f"<@{first}>" not in give.posts[0].embed.description

    status, body = await give.act("reroll", giveaway_id, winner=str(first))
    assert status == 400 and "not one of the winners" in body["message"]
    status, body = await give.act("reroll", giveaway_id)   # Two winners, but only one person is left.
    assert status == 400 and "Only 1 other member" in body["message"]
    await give.act("reroll", giveaway_id, winner=str(second))
    assert {first, second, *await give.won(giveaway_id)} == {person.id for person in people}
    status, body = await give.act("reroll", giveaway_id, winner=str(third))
    assert status == 400 and "Nobody else" in body["message"]


async def test_reroll_all_before_the_result_was_posted(give):
    giveaway_id = await give.start(winners=2)
    await give.crowd(giveaway_id, 4)
    give.channel.send_error = fakes.forbidden()
    await give.act("end", giveaway_id)
    old = await give.won(giveaway_id)
    give.channel.send_error = None
    assert (await give.act("reroll", giveaway_id))[1]["problem"] is None
    new = await give.won(giveaway_id)
    assert not set(old) & set(new) and len(give.posts) == 2
    assert all(f"<@{winner}>" in give.posts[-1].content for winner in new)
    assert not any(f"<@{winner}>" in give.posts[-1].content for winner in old)


async def test_simultaneous_ends_draw_once(give):
    giveaway_id = await give.start()
    await give.crowd(giveaway_id, 5)
    await give.store.change(int(giveaway_id), ends_at=int(time.time()) - 1)
    answers = await asyncio.gather(give.act("end", giveaway_id), give.act("end", giveaway_id), give.service.tick())
    assert sum(answer[0] == 200 for answer in answers[:2]) <= 1
    assert len(give.posts) == 2 and len(await give.store.winners(int(giveaway_id))) == 1


async def test_change_a_running_giveaway(give):
    giveaway_id = await give.start()
    await give.crowd(giveaway_id, 2)
    ends_at = (await give.shown(giveaway_id))["ends_at"]
    other = Channel(give.guild, "other")
    give.guild.channels.append(other)
    save = {"giveaway": give.spec(prize="Two keys", winners=2), "ends_at": ends_at + HOUR}
    status, _ = await give.act("save", giveaway_id, **save)
    assert status == 200 and give.posts[0].embed.title == "🎁 Two keys" and give.posts[0].buttons == ["Enter"]
    assert (await give.shown(giveaway_id))["entries"] == 2
    status, body = await give.act("save", giveaway_id, giveaway=give.spec(channel_id=str(other.id)), ends_at=ends_at)
    assert status == 400 and "stays in its channel" in body["message"]
    status, _ = await give.act("save", giveaway_id, giveaway=give.spec(), ends_at=int(time.time()))
    assert status == 400


async def test_cancel_and_delete(give):
    giveaway_id = await give.start()
    await give.crowd(giveaway_id, 2)
    assert (await give.act("delete", giveaway_id))[0] == 400
    assert (await give.act("cancel", giveaway_id))[0] == 200
    assert give.posts[0].buttons == [] and "cancelled" in give.posts[0].embed.description and len(give.posts) == 1
    for action in ("cancel", "end", "reroll", "post-again"):
        assert (await give.act(action, giveaway_id))[0] == 400
    assert (await give.act("delete", giveaway_id))[0] == 200
    assert await give.store.entries(int(giveaway_id)) == [] and (await give.act("cancel", giveaway_id))[0] == 404


@pytest.mark.parametrize("bulk", [True, False])
async def test_deleted_message_can_be_posted_again(give, bulk):
    giveaway_id = await give.start(mention="everyone")
    post = give.posts.pop()
    kind, payload = ("raw_bulk_message_delete", {"message_ids": {1, post.id}}) if bulk else (
        "raw_message_delete", {"message_id": post.id})
    for listener in give.bot.extra_events[f"on_{kind}"]:
        await listener(SimpleNamespace(channel_id=give.channel.id, **payload))
    shown = await give.shown(giveaway_id)
    assert shown["posted"] is False and "deleted" in shown["problem"]
    assert (await give.act("post-again", giveaway_id))[0] == 200
    assert give.posts[0].buttons == ["Enter"] and give.posts[0].content is None
    assert (await give.act("post-again", giveaway_id))[0] == 400


async def test_message_deleted_unnoticed(give):
    giveaway_id = await give.start()
    give.posts.clear()
    await give.crowd(giveaway_id, 1)
    await give.service.tick()
    assert (await give.shown(giveaway_id))["posted"] is False
    await give.pass_time(giveaway_id)
    assert give.posts[-1].reference is None and "Congratulations" in give.posts[-1].content


async def test_failed_update_is_tried_again(give):
    giveaway_id = await give.start()
    await give.crowd(giveaway_id, 1)
    give.channel.edit_error = fakes.http_error(discord.HTTPException, 500)
    await give.service.tick()
    give.channel.edit_error = None
    await give.service.tick(time.time() + 11)
    assert "0 entries" in give.posts[0].embed.description
    await give.service.tick(time.time() + 301)
    assert "1 entry" in give.posts[0].embed.description


async def test_failed_start_leaves_nothing(give):
    give.channel.send_error = fakes.forbidden()
    status, _ = await give.ask(give.spec())
    assert status == 403 and await give.store.all() == []


async def test_old_giveaways_are_forgotten(give):
    old, recent, running = [await give.start() for _ in range(3)]
    for giveaway_id in (old, recent):
        await give.crowd(giveaway_id, 1)
        await give.act("end", giveaway_id)
    await give.store.change(int(old), closed_at=int(time.time()) - 31 * DAY)
    give.service._clean_at = 0
    await give.service.tick()
    assert [giveaway["id"] for giveaway in await give.store.all()] == [int(recent), int(running)]
    assert await give.store.entries(int(old)) == [] and await give.store.winners(int(old)) == []


async def test_restart_keeps_everything(give):
    giveaway_id = await give.start()
    await give.crowd(giveaway_id, 3)
    await give.store.add(give.spec(), 0, 0, 0)   # The bot stopped while it was posting this one.
    assert await give.doppler.registry.reload("giveaways"), give.doppler.registry.errors
    give.service._task.cancel()
    assert len(await give.store.all()) == 1
    assert "You are in" in await give.press(Person(give.guild, "Robin"), giveaway_id)
    await give.pass_time(giveaway_id)
    assert len(await give.won(giveaway_id)) == 1


async def test_clock_runs_by_itself(doppler, http):
    doppler.install(ROOT / "giveaways")
    give = Harness(doppler, http)
    assert await doppler.registry.load("giveaways")
    giveaway_id = await give.start()
    await give.store.change(int(giveaway_id), ends_at=int(time.time()))
    give.service.wake()
    for _ in range(200):
        await asyncio.sleep(0.01)
        if len(give.posts) == 2:
            break
    assert "nobody entered" in give.posts[1].content


async def test_waits_until_members_are_known(give):
    giveaway_id = await give.start()
    await give.crowd(giveaway_id, 1)
    give.guild.chunked = False
    await give.pass_time(giveaway_id)
    assert (await give.store.get(int(giveaway_id)))["status"] == "open"
    give.guild.chunked = True
    await give.service.tick()
    assert len(await give.won(giveaway_id)) == 1


# --------------------------------------------------- the page and its requests

@pytest.mark.parametrize("values", [
    {"prize": " "}, {"prize": "x" * 201}, {"prize": 1}, {"prize": "\ud800"}, {"text": "x" * 1501},
    {"image": "http://x.com/a.png"}, {"image": "https://localhost"}, {"colour": "red"}, {"channel_id": 5},
    {"channel_id": "1"}, {"winners": 0}, {"winners": 21}, {"winners": True}, {"winners": "1"}, {"level": -1},
    {"invites": 1.5}, {"member_days": 2**70}, {"roles": "1"}, {"roles": [1]}, {"roles": ["1"]},
    {"roles": [str(number) for number in range(11)]}, {"roles_mode": "none"}, {"mention": "1"}, {"mention": None},
    {"mention": ["none"]}, {"roles_mode": []},
])
async def test_bad_giveaways(give, values):
    status, body = await give.ask(give.spec(**values))
    assert status == 400 and body["message"] and give.posts == []


async def test_bad_requests(give):
    role = str(give.role.id)
    for ends_at in (None, "1", True, 1.5, int(time.time()), int(time.time()) + 400 * DAY, 2**80):
        assert (await give.call("POST", "/giveaways/start", {"giveaway": give.spec(), "ends_at": ends_at}))[0] == 400
    for giveaway in (None, [], give.spec(roles=[role], blocked=[role]), give.spec(roles=[str(give.guild.id)])):
        status, _ = await give.ask(giveaway)
        assert status == 400
    for bad in (1, None, "", "x", "٣", "9" * 16):
        assert (await give.act("end", bad))[0] == 400
    assert (await give.call("POST", "/giveaways/end", data=b"{"))[0] == 400
    assert (await give.call("POST", "/giveaways/end", data=b"x" * 70_000))[0] == 413
    for query in ("", "?id=x", "?id=1&offset=-1"):
        assert (await give.call("GET", f"/entries{query}"))[0] == 400
    assert (await give.call("GET", "/entries?id=1"))[0] == 404


async def test_missing_permissions_and_limit(give):
    give.channel.deny(give.guild.me, "embed_links")
    status, body = await give.ask(give.spec())
    assert status == 403 and "Embed Links" in body["message"]
    _, options = await give.call("GET", "/options")
    assert options["channels"][0]["missing"] == ["Embed Links"] and options["levels"] is False
    assert all(isinstance(role["id"], str) for role in options["roles"])
    give.channel.denied.clear()
    give.module("service").MAX_OPEN = 1
    await give.start()
    assert (await give.ask(give.spec()))[0] == 400


async def test_entries_come_in_pages(give):
    giveaway_id = await give.start()
    await give.store.db.executemany("INSERT INTO entries VALUES (?, ?, ?)",
                                    [(int(giveaway_id), number, number) for number in range(1, 61)])
    _, body = await give.call("GET", f"/entries?id={giveaway_id}&offset=50")
    assert body["total"] == 60 and [entry["id"] for entry in body["entries"]] == [str(n) for n in range(51, 61)]


async def test_offline(give):
    giveaway_id = await give.start()
    give.bot.online.clear()
    assert (await give.call("GET", "/options"))[0] == 503
    status, body = await give.call("GET", "/overview")
    assert status == 200 and body["connected"] is False and len(body["giveaways"]) == 1
    assert (await give.act("end", giveaway_id))[0] == 503
    give.bot.online.set()
    assert (await give.store.get(int(giveaway_id)))["status"] == "open"


async def test_untrusted_source(doppler, http):
    doppler.install(ROOT / "giveaways")
    doppler.set_trusted(False)
    give = await Harness(doppler, http).load()
    assert endpoints.declared() == []
    (entry,) = await doppler.registry.describe()
    assert "win_message" in [field["key"] for field in entry["settings_schema"]]
    assert "runs in" in await give.command("start", prize="Key", duration="1d")


# ------------------------------------------------------------------- commands

@pytest.mark.parametrize("text, seconds", [
    ("30m", 1800), ("12h", 12 * HOUR), ("1d 12h", 36 * HOUR), ("2 weeks", 14 * DAY), ("1 day, 1 hour", 25 * HOUR),
    ("5mins", 300), ("", None), ("5", None), ("0m", None), ("1x", None), ("1d foo", None), ("soon", None),
])
async def test_durations(give, text, seconds):
    durations, errors = give.module("durations"), give.module("errors")
    if seconds is None:
        with pytest.raises(errors.GiveawayError):
            durations.parse(text)
    else:
        assert durations.parse(text) == seconds


async def test_commands(give):
    answer = await give.command("start", prize="*Key*", duration="1d", role=give.role, notify=give.role,
                                text="One\\nTwo")
    assert r"\*Key\*" in answer
    assert "One\nTwo" in give.posts[0].embed.description and f"<@{give.staff.id}>" in give.posts[0].embed.description
    (giveaway,) = await give.store.all()
    giveaway_id = str(giveaway["id"])
    people = [Person(give.guild, name, roles=[give.role]) for name in ("Robin", "Kim")]
    for person in people:
        await give.press(person, giveaway_id)
    assert "2 entered" in await give.command("list")

    cog, interaction = give.bot.get_cog("GiveawayCog"), fakes.Interaction(give.staff, give.channel)
    assert [choice.value for choice in await cog._open(interaction, "key")] == [giveaway_id]
    assert await cog._ended(interaction, "") == []
    assert await cog._open(fakes.Interaction(people[0], give.channel), "") == []

    assert "won by" in await give.command("end", giveaway=giveaway_id)
    (winner,) = await give.won(giveaway_id)
    other = next(person for person in people if person.id != winner)
    answer = await give.command("reroll", giveaway=giveaway_id, winner=SimpleNamespace(id=winner))
    assert f"<@{other.id}>" in answer and "won by" in await give.command("list")
    assert "Choose one" in await give.command("cancel", giveaway="Key")
    assert "already over" in await give.command("cancel", giveaway=giveaway_id)


async def test_commands_need_permission(give):
    robin = Person(give.guild, "Robin")
    for name, arguments in (("start", {"prize": "x", "duration": "1d"}), ("list", {}), ("end", {"giveaway": "1"}),
                            ("reroll", {"giveaway": "1"}), ("cancel", {"giveaway": "1"})):
        assert "Manage Server" in await give.command(name, robin, **arguments)
    give.role.mentionable = False
    give.channel.deny(give.staff, "mention_everyone")
    assert "cannot mention" in await give.command("start", prize="x", duration="1d", notify=give.role)
    give.channel.deny(give.staff, "send_messages")
    assert "cannot write" in await give.command("start", prize="x", duration="1d")
    assert give.posts == []
