"""Polls: voting, counting, what stays secret, planning, repeating, commands and the page's endpoints."""

import importlib
import itertools
import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import discord
import fakes
import pytest
from conftest import ROOT
from test_giveaways import Channel, Person

from dopplerbot.plugins import endpoints

MINUTE, HOUR, DAY = 60, 3600, 86400
BERLIN = ZoneInfo("Europe/Berlin")


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.channel = Channel(self.guild, "polls")
        self.guild.channels.append(self.channel)
        self.role, self.other = self.guild.role("Gamers"), self.guild.role("Booster")
        self.staff = Person(self.guild, "Alex", manage_guild=True)
        self.people = [Person(self.guild, f"Voter {number}") for number in range(6)]

    plugin = property(lambda self: self.doppler.registry.loaded["polls"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    posts = property(lambda self: self.channel.messages)

    def module(self, name):
        return importlib.import_module(type(self.plugin).__module__.rpartition(".")[0] + "." + name)

    async def load(self):
        assert await self.doppler.registry.load("polls"), self.doppler.registry.errors
        # The tests decide when the clock ticks.
        self.service._task.cancel()
        return self

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/polls{path}", **options) as response:
            return response.status, await response.json()

    async def set(self, **values):
        status, body = await self.call("PUT", "/settings", {"values": values})
        assert status == 200, body

    def spec(self, *answers, **values):
        return {"channel_id": str(self.channel.id), "question": "What do we eat?",
                "options": [{"text": text} for text in answers or ("Pizza", "Pasta", "Salad")]} | values

    async def ask(self, poll, ahead=None):
        starts_at = None if ahead is None else int(time.time()) + ahead
        return await self.call("POST", "/polls/create", {"poll": poll, "starts_at": starts_at})

    async def create(self, *answers, ahead=None, **values):
        status, body = await self.ask(self.spec(*answers, **values), ahead)
        assert status == 200, body
        return body["id"]

    async def act(self, action, poll_id, **values):
        return await self.call("POST", f"/polls/{action}", {"id": poll_id, **values})

    async def save(self, poll_id, starts_at=None, **changes):
        """Change some things, the way the page does: with everything else as it was."""
        poll = await self.shown(poll_id)
        return await self.act("save", poll_id, poll=poll["spec"] | changes, starts_at=starts_at or poll["starts_at"])

    async def interact(self, user, custom_id, values=(), typed=None):
        interaction = fakes.Interaction(user, self.channel)
        interaction.type = discord.InteractionType.component
        interaction.data = {"custom_id": f"polls:{custom_id}", "values": list(values)}
        if typed is not None:
            interaction.type = discord.InteractionType.modal_submit
            field = {"type": 4, "custom_id": "answer", "value": typed}
            interaction.data = {"custom_id": f"polls:{custom_id}", "components": [{"type": 18, "component": field}]}
        for listener in self.bot.extra_events["on_interaction"]:
            await listener(interaction)
        return interaction

    async def press(self, user, custom_id, **options):
        return (await self.interact(user, custom_id, **options)).last

    async def rank(self, user, poll_id, *order):
        """Put answers in order through the menus, like a member."""
        found = await self.interact(user, f"ballot:{poll_id}")
        for one in order:
            menu = found.view.children[0]
            assert str(one) in [option.value for option in menu.options]
            found = await self.interact(user, menu.custom_id.removeprefix("polls:"), [str(one)])
        save = next(item for item in found.view.children if getattr(item, "label", "") == "Save my vote")
        return await self.press(user, save.custom_id.removeprefix("polls:"))

    async def shown(self, poll_id):
        _, body = await self.call("GET", "/overview")
        return next(shown for shown in body["polls"] if shown["id"] == poll_id)

    async def results(self, poll_id):
        status, body = await self.call("GET", f"/results?id={poll_id}")
        assert status == 200, body
        return body

    async def tick(self, ahead=0):
        return await self.service.tick(time.time() + ahead)

    async def command(self, name, user=None, **arguments):
        interaction = fakes.Interaction(user or self.staff, self.channel)
        cog = self.bot.get_cog("PollCog")
        command = {command.name: command for command in cog.walk_app_commands()}[name]
        try:
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last


@pytest.fixture
async def polls(doppler, http, monkeypatch):
    threads = []

    async def create_thread(message, *, name):
        threads.append(name)

    monkeypatch.setattr(fakes.Message, "create_thread", create_thread, raising=False)
    doppler.install(ROOT / "polls")
    harness = await Harness(doppler, http).load()
    harness.threads = threads
    return harness


# ------------------------------------------------------------------- voting

async def test_one_answer(polls):
    poll_id = await polls.create(text="Be **honest**", mention=str(polls.role.id), thread=True)
    (post,) = polls.posts
    assert post.buttons == ["Pizza", "Pasta", "Salad", "My vote"] and post.content == f"<@&{polls.role.id}>"
    assert "Be **honest**" in post.embed.description and polls.threads == ["What do we eat?"]
    one, two, three = polls.people[:3]
    assert "voted for **Pizza**" in await polls.press(one, f"vote:{poll_id}:1")
    await polls.press(two, f"vote:{poll_id}:1")
    await polls.press(three, f"vote:{poll_id}:2")
    await polls.press(three, f"vote:{poll_id}:3")      # Changes their mind.
    await polls.press(two, f"vote:{poll_id}:1")        # Takes it back.
    await polls.tick()
    assert "**Pizza**\n▰▰▰▰▰▱▱▱▱▱ 50% · 1" in post.embed.description and "**Pasta**\n▱" in post.embed.description
    assert post.embed.footer.text == "2 members voted"
    assert "was removed" in await polls.press(one, f"vote:{poll_id}:9")
    assert "does not exist" in await polls.press(one, "vote:99:1")
    assert await polls.press(one, "nonsense:1") and await polls.press(one, "vote:x:1")
    assert (await polls.results(poll_id))["voters"] == 2


async def test_several_answers(polls):
    poll_id = await polls.create(most=2)
    assert polls.posts[0].buttons == ["Vote", "My vote"] and "Choose up to 2" in polls.posts[0].embed.description
    one, two = polls.people[:2]
    found = await polls.interact(one, f"ballot:{poll_id}")
    menu = found.view.children[0]
    assert found.view.is_finished() and menu.max_values == 2 and len(found.view.children) == 1
    assert "**Pizza**, **Salad**" in await polls.press(one, f"pick:{poll_id}", values=["1", "3"])
    await polls.press(two, f"pick:{poll_id}", values=["3"])
    assert "up to 2" in await polls.press(two, f"pick:{poll_id}", values=["1", "2", "3"])
    assert "Press Vote" in await polls.press(two, f"vote:{poll_id}:1")
    found = await polls.interact(one, f"ballot:{poll_id}")
    assert [option.default for option in found.view.children[0].options] == [True, False, True]
    result = await polls.results(poll_id)
    assert [(row["text"], row["share"]) for row in result["rows"]] == [("Salad", 1), ("Pizza", .5), ("Pasta", 0)]
    assert "taken back" in await polls.press(one, f"clear:{poll_id}")
    assert "not voted" in await polls.press(one, f"clear:{poll_id}")
    # No limit at all.
    free = await polls.create(most=0)
    assert "**Salad**" in await polls.press(one, f"pick:{free}", values=["1", "2", "3"])


async def test_ranking(polls):
    poll_id = await polls.create(kind="rank")
    votes = [(1,), (1, 2), (2, 1), (2, 3), (3, 2)]
    for person, order in zip(polls.people, votes, strict=False):
        assert "Your order" in await polls.rank(person, poll_id, *order)
    # Salad drops out, and its vote goes to Pasta.
    result = await polls.results(poll_id)
    assert result["rows"][0]["text"] == "Pasta" and [found["out"] for found in result["rounds"]] == [["Salad"], []]
    found = await polls.interact(polls.people[0], f"ballot:{poll_id}")
    assert "stays as it is" in found.last and [item.label for item in found.view.children[1:]] == ["Take back my vote"]
    found = await polls.interact(polls.people[0], f"rank:{poll_id}:3.1", ["2"])
    assert "1. **Salad**\n2. **Pizza**\n3. **Pasta**" in found.last
    assert [item.label for item in found.view.children] == ["Save my vote", "Start over"]
    assert (await polls.act("end", poll_id))[1]["result"] == "🏆 Pasta won with 60% of the votes after 2 rounds."


async def test_rating(polls):
    poll_id = await polls.create(kind="rate", scale=5, options=[])
    assert polls.posts[0].buttons == ["1", "2", "3", "4", "5", "My vote"]
    for person, number in zip(polls.people, (5, 4, 4), strict=False):
        assert f"You rated it **{number}** of 5" in await polls.press(person, f"vote:{poll_id}:{number}")
    result = await polls.results(poll_id)
    assert round(result["average"], 2) == 4.33 and "4.3 of 5" in result["outcome"]
    assert [row["text"] for row in result["rows"]] == ["1", "2", "3", "4", "5"]


def test_counting():
    spec_module = importlib.import_module("polls.spec")
    count = importlib.import_module("polls.tally").count
    assert spec_module.MAX_ID == 99

    def ranked(number, *ballots):
        spec = {"kind": "rank", "options": [{"id": one, "text": str(one), "by": ""} for one in range(1, number + 1)]}
        return count(spec, [(1, list(ballot)) for ballot in ballots])

    assert ranked(2)["winners"] == [] and ranked(2)["order"] == [1, 2]
    assert ranked(2, (1,), (2,))["winners"] == [1, 2]
    assert ranked(3, (1,), (2,), (3,))["winners"] == [1, 2, 3]
    # 2 and 3 both have the fewest, but 3 is on more ballots.
    found = ranked(3, (1, 3), (1, 3), (2, 3), (3, 2), (1,), (3,), (2,))
    assert found["rounds"][0]["out"] == [2] and found["winners"] == [1, 3]
    # Tied for last in every way, so both drop out together.
    found = ranked(3, (1,), (1,), (1,), (2,), (2,), (3,), (3,))
    assert found["rounds"][0]["out"] == [2, 3] and found["winners"] == [1]
    assert sorted(found["order"]) == [1, 2, 3]
    # Every possible election of four voters ends, with all answers in the order exactly once.
    orders = [order for size in (1, 2, 3) for order in itertools.permutations((1, 2, 3), size)]
    for ballots in itertools.combinations_with_replacement(orders, 4):
        found = ranked(3, *ballots)
        assert found["winners"] and sorted(found["order"]) == [1, 2, 3], ballots
        assert found["order"][:len(found["winners"])] == found["winners"], ballots


async def test_weights(polls):
    poll_id = await polls.create(weights=[{"role_id": str(polls.other.id), "votes": 3},
                                          {"role_id": str(polls.role.id), "votes": 2}])
    assert "count 3 times" in polls.posts[0].embed.description
    booster, one, two = polls.people[:3]
    booster.roles = [polls.other, polls.role]
    assert "counts 3 times" in await polls.press(booster, f"vote:{poll_id}:1")
    for person in (one, two):
        await polls.press(person, f"vote:{poll_id}:2")
    result = await polls.results(poll_id)
    assert result["rows"][0] == {"id": 1, "text": "Pizza", "points": 3, "share": .6, "won": True}
    assert result["voters"] == 3 and result["total"] == 5


async def test_requirements(polls):
    poll_id = await polls.create(roles=[str(polls.role.id)], member_days=7)
    person = polls.people[0]
    assert "You need the role" in await polls.press(person, f"vote:{poll_id}:1")
    person.roles = [polls.role]
    assert "for 7 days" in await polls.press(person, f"vote:{poll_id}:1")
    veteran = Person(polls.guild, "Olli", roles=[polls.role], joined_days=8)
    veteran.pending = True
    assert "rules" in await polls.press(veteran, f"vote:{poll_id}:1")
    veteran.pending = False
    assert "voted for" in await polls.press(veteran, f"vote:{poll_id}:1")
    veteran.roles = []      # Their vote is still theirs to take back.
    assert "taken back" in await polls.press(veteran, f"clear:{poll_id}")


async def test_verifier_holds_votes_up(polls):
    poll_id = await polls.create()
    polls.doppler.registry.manifests["verifier"] = None
    assert "Nobody can vote" in await polls.press(polls.people[0], f"vote:{poll_id}:1")
    assert (await polls.ask(polls.spec()))[0] == 400
    await polls.set(who="role", need_role_id=str(polls.role.id))
    assert "You need the role" in await polls.press(polls.people[0], f"vote:{poll_id}:1")
    polls.people[0].roles = [polls.role]
    assert "voted for" in await polls.press(polls.people[0], f"vote:{poll_id}:1")
    await polls.set(who="always")
    assert "voted for" in await polls.press(polls.people[1], f"vote:{poll_id}:1")
    del polls.doppler.registry.manifests["verifier"]


# ------------------------------------------------------- who sees what

async def test_result_after_voting(polls):
    poll_id = await polls.create(results="voted", privacy="public")
    await polls.press(polls.people[0], f"vote:{poll_id}:1")
    await polls.tick()
    assert "%" not in polls.posts[0].embed.description and "• Pizza" in polls.posts[0].embed.description
    late = polls.people[1]
    assert "as soon as you have voted" in await polls.press(late, f"mine:{poll_id}")
    assert "after you have voted" in await polls.press(late, f"who:{poll_id}")
    assert "50% · 1" in await polls.press(late, f"vote:{poll_id}:2")
    assert "50% · 1" in await polls.press(late, f"mine:{poll_id}")
    assert f"**Pizza** (1): <@{polls.people[0].id}>" in await polls.press(late, f"who:{poll_id}")


async def test_result_at_the_end(polls):
    poll_id = await polls.create(results="end", privacy="public", length=60)
    await polls.press(polls.people[0], f"vote:{poll_id}:1")
    found = await polls.interact(polls.people[0], f"mine:{poll_id}")
    assert "when the poll is over" in found.last and "%" not in found.last
    assert found.view.children[0].label == "Take back my vote"
    assert "when the poll is over" in await polls.press(polls.people[0], f"who:{poll_id}")
    await polls.tick(HOUR + 1)
    card, announced = polls.posts
    assert "🏆 **Pizza**\n" in card.embed.description and "won with 100%" in card.embed.description
    assert card.buttons == ["Who voted"] and "won with 100%" in announced.embed.description
    assert announced.reference.message_id == card.id and announced.allowed_mentions.everyone is False
    assert f"<@{polls.people[0].id}>" in await polls.press(polls.people[1], f"who:{poll_id}")
    for custom_id in (f"vote:{poll_id}:2", f"clear:{poll_id}", f"ballot:{poll_id}"):
        assert "is over" in await polls.press(polls.people[0], custom_id)
    await polls.tick(2 * HOUR)
    assert len(polls.posts) == 2


async def test_anonymous_votes_lose_their_names(polls):
    poll_id = await polls.create(suggest=True)
    assert "Anonymous" in polls.posts[0].embed.description
    for person, answer in zip(polls.people, (2, 1, 2, 1), strict=False):
        await polls.press(person, f"vote:{poll_id}:{answer}")
    await polls.press(polls.people[0], f"new:{poll_id}", typed="Soup")
    status, body = await polls.call("GET", f"/people?id={poll_id}")
    assert status == 403 and "anonymous" in body["message"]
    assert "does not show" in await polls.press(polls.people[0], f"who:{poll_id}")
    gone = polls.people[3]
    polls.guild.members.remove(gone)        # Left while the bot was offline.
    await polls.act("end", poll_id)
    rows = await polls.store.db.fetchall("SELECT user_id, choices FROM ballots ORDER BY id")
    assert rows == [(None, "1"), (None, "2"), (None, "2")], "sorted, so that the order says nothing either"
    assert await polls.store.db.fetchall("SELECT * FROM added") == []
    assert str(polls.people[0].id) not in json.dumps((await polls.store.get(int(poll_id)))["spec"])
    assert (await polls.results(poll_id))["rows"][0]["text"] == "Pasta"


async def test_staff_see_votes(polls):
    poll_id = await polls.create(privacy="staff", kind="rank")
    await polls.rank(polls.people[0], poll_id, 3, 1)
    _, body = await polls.call("GET", f"/people?id={poll_id}&offset=0")
    assert body["people"] == [{"id": str(polls.people[0].id), "name": "Voter 0", "present": True, "weight": 1,
                               "choices": ["Salad", "Pizza"]}]
    assert "does not show" in await polls.press(polls.people[1], f"who:{poll_id}")


async def test_members_who_leave_take_their_vote_along(polls):
    running, over = await polls.create(privacy="staff"), await polls.create(privacy="staff")
    person = polls.people[0]
    for poll_id in (running, over):
        await polls.press(person, f"vote:{poll_id}:1")
    await polls.act("end", over)
    for listener in polls.bot.extra_events["on_member_remove"]:
        await listener(person)
    assert (await polls.results(running))["voters"] == 0 and (await polls.results(over))["voters"] == 1


# ----------------------------------------------------- answers by members

async def test_members_add_answers(polls):
    poll_id = await polls.create("Pizza", suggest=True, privacy="staff")
    assert polls.posts[0].buttons[-1] == "Add an answer"
    one, two = polls.people[:2]
    form = (await polls.interact(one, f"add:{poll_id}")).modal
    assert form.custom_id == f"polls:new:{poll_id}" and form.is_finished()
    for bad in ("", "  ", "x" * 81, "pizza", "see https://x.com", "discord.gg/abc", "<@1>", "@everyone", "[a](b)"):
        assert (await polls.press(one, f"new:{poll_id}", typed=bad)).startswith("❌"), bad
    assert "is added" in await polls.press(one, f"new:{poll_id}", typed="*Soup*")
    assert "already added" in await polls.press(one, f"add:{poll_id}")
    assert "already added" in await polls.press(one, f"new:{poll_id}", typed="Tea")
    await polls.tick()
    assert "*Soup*" in polls.posts[0].buttons and "**\\*Soup\\***" in polls.posts[0].embed.description
    shown = await polls.shown(poll_id)
    assert shown["spec"]["options"][1] == {"id": 2, "text": "*Soup*", "by": "Voter 0"}
    await polls.press(two, f"vote:{poll_id}:2")
    # Staff remove it, and the vote for it with it. Nobody gets a second try.
    assert (await polls.save(poll_id, options=shown["spec"]["options"][:1]))[0] == 200
    assert (await polls.results(poll_id))["voters"] == 0
    assert "already added" in await polls.press(one, f"add:{poll_id}")
    closed = await polls.create()
    assert "cannot add" in await polls.press(one, f"add:{closed}")


async def test_moderation_filters_apply_to_added_answers(polls):
    polls.doppler.install(ROOT / "automod")
    assert await polls.doppler.registry.load("automod"), polls.doppler.registry.errors
    await polls.doppler.registry.loaded["automod"].instance.settings.set("banned_words", "badword")
    poll_id = await polls.create(suggest=True)
    assert "filters" in await polls.press(polls.people[0], f"new:{poll_id}", typed="a badword here")
    assert "is added" in await polls.press(polls.people[0], f"new:{poll_id}", typed="Soup")


async def test_an_answer_added_while_staff_edit_is_kept(polls):
    poll_id = await polls.create(suggest=True)
    old = await polls.shown(poll_id)
    await polls.press(polls.people[0], f"new:{poll_id}", typed="Soup")
    edited = old["spec"] | {"options": [*old["spec"]["options"][:2], {"id": None, "text": "Curry"}]}
    assert (await polls.act("save", poll_id, poll=edited))[0] == 200
    options = (await polls.shown(poll_id))["spec"]["options"]
    assert [(option["id"], option["text"]) for option in options] == [
        (1, "Pizza"), (2, "Pasta"), (5, "Curry"), (4, "Soup")]
    assert (await polls.act("save", poll_id, poll=old["spec"]))[0] == 409   # Salad is gone.


# ------------------------------------------------------- planning and changing

async def test_planned(polls):
    poll_id = await polls.create(ahead=HOUR, length=60)
    assert polls.posts == [] and (await polls.shown(poll_id))["status"] == "planned"
    assert await polls.tick() == 20
    polls.channel.send_error = fakes.forbidden()
    await polls.tick(HOUR + 1)
    assert "not posted yet" in (await polls.shown(poll_id))["problem"]
    polls.channel.send_error = None
    await polls.tick(HOUR + 2)
    assert polls.posts == [], "it waits five minutes"
    now = time.time() + 2 * HOUR
    await polls.service.tick(now)
    shown = await polls.shown(poll_id)
    assert len(polls.posts) == 1 and shown["problem"] is None and shown["ends_at"] == int(now) + HOUR
    other = await polls.create(ahead=DAY)
    assert (await polls.act("post", other))[0] == 200 and len(polls.posts) == 2
    third = await polls.create(ahead=DAY)
    status, _ = await polls.save(third, int(time.time()) + 2 * DAY, kind="rank")
    assert status == 200 and (await polls.shown(third))["spec"]["kind"] == "rank"
    assert (await polls.act("cancel", third))[0] == 200 and await polls.store.get(int(third)) is None


async def test_repeating(polls):
    await polls.set(timezone="Europe/Berlin")
    poll_id = await polls.create(ahead=HOUR, length=7 * 1440, repeat=7, suggest=True, mention=str(polls.role.id))
    first = (await polls.shown(poll_id))["starts_at"]
    await polls.service.tick(first + 5)
    await polls.press(polls.people[0], f"new:{poll_id}", typed="Soup")
    ends_at = (await polls.shown(poll_id))["ends_at"]
    at = datetime.fromtimestamp(ends_at, BERLIN)
    assert (at.hour, at.minute) == ((start := datetime.fromtimestamp(first, BERLIN)).hour, start.minute)
    await polls.service.tick(ends_at + 1)       # Closes, and plans the next one for the same moment.
    await polls.service.tick(ends_at + 2)
    following = str(int(poll_id) + 1)
    shown = await polls.shown(following)
    assert shown["status"] == "open" and shown["starts_at"] == ends_at and shown["voters"] == 0
    assert [option["text"] for option in shown["spec"]["options"]] == ["Pizza", "Pasta", "Salad"]
    assert polls.posts[-1].content == f"<@&{polls.role.id}>"
    await polls.act("cancel", following)
    assert [poll["status"] for poll in await polls.store.all()] == ["ended", "cancelled"]


async def test_changing(polls):
    poll_id = await polls.create(length=60)
    assert (await polls.save(poll_id, kind="rank"))[0] == 200
    await polls.save(poll_id, kind="choice", most=1)
    await polls.press(polls.people[0], f"vote:{poll_id}:1")
    for fixed in ({"kind": "rank"}, {"most": 2}, {"privacy": "public"},
                  {"weights": [{"role_id": str(polls.role.id), "votes": 2}]}):
        status, body = await polls.save(poll_id, **fixed)
        assert status == 400 and "voted already" in body["message"]
    assert (await polls.save(poll_id, question="Lunch?", length=120))[0] == 200
    shown = await polls.shown(poll_id)
    assert shown["ends_at"] == shown["opened_at"] + 2 * HOUR and "Lunch?" in polls.posts[0].embed.title
    await polls.store.change(int(poll_id), opened_at=int(time.time()) - HOUR)
    assert "over already" in (await polls.save(poll_id, length=5))[1]["message"]
    elsewhere = polls.guild.channel("elsewhere")
    assert "stays in its channel" in (await polls.save(poll_id, channel_id=str(elsewhere.id)))[1]["message"]
    assert (await polls.save(poll_id, length=0))[0] == 200 and (await polls.shown(poll_id))["ends_at"] is None


async def test_ties_quorum_and_nobody(polls):
    poll_id = await polls.create(quorum=3)
    await polls.press(polls.people[0], f"vote:{poll_id}:1")
    await polls.press(polls.people[1], f"vote:{poll_id}:2")
    _, body = await polls.act("end", poll_id)
    assert "A tie between Pizza and Pasta." in body["result"] and "Only 2 of the 3" in body["result"]
    quiet = await polls.create(announce=False)
    before = len(polls.posts)
    assert (await polls.act("end", quiet))[1]["result"] == "Nobody voted."
    assert len(polls.posts) == before and (await polls.act("end", quiet))[0] == 400


async def test_result_is_announced_later(polls):
    poll_id = await polls.create()
    await polls.press(polls.people[0], f"vote:{poll_id}:1")
    polls.channel.send_error = fakes.forbidden()
    assert "not announced yet" in (await polls.act("end", poll_id))[1]["problem"]
    polls.channel.send_error = None
    polls.posts.clear()
    for listener in polls.bot.extra_events["on_raw_message_delete"]:
        message = (await polls.store.get(int(poll_id)))["message"].split()
        await listener(discord.RawMessageDeleteEvent({"channel_id": message[0], "id": message[1]}))
    await polls.tick(10 * MINUTE)
    (announced,) = polls.posts
    assert "**Pizza**: 100% · 1" in announced.embed.description, "all numbers, because the poll itself is gone"
    assert (await polls.shown(poll_id))["problem"] is None


async def test_deleted_message(polls):
    poll_id = await polls.create(mention=str(polls.role.id))
    assert (await polls.act("post", poll_id))[0] == 400
    await polls.press(polls.people[0], f"vote:{poll_id}:1")
    polls.posts.clear()
    await polls.tick()
    assert "was deleted" in (await polls.shown(poll_id))["problem"]
    assert (await polls.act("post", poll_id))[0] == 200
    assert polls.posts[0].content is None and "100% · 1" in polls.posts[0].embed.description


async def test_updates_are_spaced_out(polls):
    poll_id = await polls.create()
    await polls.press(polls.people[0], f"vote:{poll_id}:1")
    await polls.tick()
    await polls.press(polls.people[1], f"vote:{poll_id}:1")
    assert 5 < await polls.tick(1) <= 10 and "1 member voted" in polls.posts[0].embed.footer.text
    await polls.tick(11)
    assert "2 members voted" in polls.posts[0].embed.footer.text


async def test_old_polls_are_forgotten(polls):
    old, recent = await polls.create(), await polls.create()
    for poll_id in (old, recent):
        await polls.press(polls.people[0], f"vote:{poll_id}:1")
        assert (await polls.act("delete", poll_id))[0] == 400
        await polls.act("end", poll_id)
    await polls.store.change(int(old), closed_at=int(time.time()) - 91 * DAY)
    polls.service._clean_at = 0
    await polls.tick()
    assert [poll["id"] for poll in await polls.store.all()] == [int(recent)]
    assert (await polls.act("delete", recent))[0] == 200
    assert await polls.store.db.fetchall("SELECT * FROM ballots") == []


async def test_reload_keeps_everything(polls):
    poll_id = await polls.create(most=2)
    await polls.press(polls.people[0], f"pick:{poll_id}", values=["1"])
    spec = (await polls.store.get(int(poll_id)))["spec"]
    await polls.store.add(spec, "new", 0, 0, 0)          # The bot stopped while it was posting this one,
    await polls.store.add(spec, "posting", 0, 0, 2**40)  # and this one, which was planned.
    assert await polls.doppler.registry.reload("polls"), polls.doppler.registry.errors
    polls.service._task.cancel()
    assert [poll["status"] for poll in await polls.store.all()] == ["open", "planned"]
    assert "voted for **Pizza**" in await polls.press(polls.people[0], f"mine:{poll_id}")
    assert [command.name for command in polls.bot.tree.get_commands()].count("poll") == 1


async def test_longest_poll_fits(polls):
    answers = [f"{number:02}" + "*" * 78 for number in range(20)]
    for kind in ("choice", "rank"):
        poll_id = await polls.create(*answers, kind=kind, most=0, text="*" * 1000, privacy="public", results="voted",
                                     roles=[str(polls.role.id)])
        person = Person(polls.guild, "Robin", roles=[polls.role])
        if kind == "choice":
            text = await polls.press(person, f"pick:{poll_id}", values=[str(number) for number in range(1, 21)])
        else:
            text = await polls.press(person, f"save:{poll_id}:{'.'.join(map(str, range(1, 21)))}")
        menu = await polls.interact(person, f"ballot:{poll_id}")
        longest = ".".join(str(number) for number in range(80, 99))
        assert len(f"polls:rank:{'9' * 15}:{longest}") <= 100
        for answer in (text, menu.last, *[await polls.press(person, f"{name}:{poll_id}") for name in ("mine", "who")]):
            assert answer.startswith("❌") is False and len(answer) <= 2000
        await polls.act("end", poll_id)
    for post in polls.posts:
        assert len(post.embed.description) <= 4096 and len(post.embed) <= 6000


# ------------------------------------------------------------------ commands

async def test_create_command(polls):
    answer = await polls.command("create", question="Lunch?", answers="Pizza | Pasta |", kind="several", length="3d",
                                 votes="staff", results="end", add=True, notify=polls.role)
    assert "is posted in" in answer
    poll = (await polls.store.all())[0]
    assert poll["spec"] | {"length": 4320, "most": 0, "privacy": "staff", "suggest": True} == poll["spec"]
    assert poll["author_id"] == polls.staff.id and len(poll["spec"]["options"]) == 2
    assert "is posted" in await polls.command("create", question="Good?", kind="rate10", length="0")
    assert "is planned" in await polls.command("create", question="A?", answers="a|b", start="tomorrow 20:00")
    for wrong in ({"answers": "one"}, {"answers": "a|A"}, {"answers": "a|b", "length": "long"},
                  {"answers": "a|b", "start": "soon"}, {"answers": "a|b", "length": "1m"}):
        assert (await polls.command("create", question="A?", **wrong)).startswith("❌"), wrong


async def test_commands_need_permission(polls):
    poll_id, robin = await polls.create(), polls.people[0]
    for name, arguments in (("create", {"question": "x"}), ("end", {"poll": poll_id}), ("cancel", {"poll": poll_id})):
        assert "Manage Messages" in await polls.command(name, robin, **arguments)
    polls.channel.deny(polls.staff, "send_messages")
    assert "cannot write" in await polls.command("create", question="x", answers="a|b")
    polls.channel.deny(polls.staff, "mention_everyone")
    polls.role.mentionable = False
    assert "cannot mention" in await polls.command("create", question="x", answers="a|b", notify=polls.role)
    assert "suggested polls" in await polls.command("end", poll="What")
    assert "Nobody voted" in await polls.command("end", poll=poll_id)


async def test_polls_command(polls):
    robin = polls.people[0]
    assert "no polls" in await polls.command("polls", robin)
    first, second = await polls.create(question="First"), await polls.create(question="Second", length=0)
    await polls.press(robin, f"vote:{first}:1")
    text = await polls.command("polls", robin)
    assert text.index("First") < text.index("Second") and "✅ You voted" in text and "no end" in text
    polls.channel.deny(robin, "view_channel")
    assert "no polls" in await polls.command("polls", robin)
    cog = polls.bot.get_cog("PollCog")
    choices = await cog._open(fakes.Interaction(polls.staff, polls.channel), "sec")
    assert [choice.value for choice in choices] == [second]
    assert await cog._open(fakes.Interaction(robin, polls.channel), "") == []


# --------------------------------------------------- the page and its requests

@pytest.mark.parametrize("values", [
    {"question": " "}, {"question": "x" * 201}, {"question": 1}, {"question": "\ud800"}, {"text": "x" * 1001},
    {"image": "http://x.com/a.png"}, {"colour": "red"}, {"channel_id": 5}, {"channel_id": "1"}, {"options": "ab"},
    {"options": [{"text": "a"}]}, {"options": [{"text": "a"}, {"text": "A "}]}, {"options": [{"text": ""}] * 2},
    {"options": [{"text": str(number)} for number in range(21)]}, {"options": [{"text": "x" * 81}, {"text": "b"}]},
    {"options": [{"id": 1, "text": "a"}, {"text": "b"}]}, {"options": [{"id": True, "text": "a"}, {"text": "b"}]},
    {"options": [1, 2]}, {"kind": "x"}, {"kind": ["rank"]}, {"most": -1}, {"most": True}, {"kind": "rate", "scale": 7},
    {"kind": "rate", "scale": "5"}, {"privacy": "none"}, {"results": None}, {"suggest": 1}, {"thread": "yes"},
    {"roles": ["1"]}, {"roles": [1]}, {"mention": "1"}, {"mention": ["none"]}, {"member_days": -1}, {"quorum": 1.5},
    {"weights": [{"role_id": "1", "votes": 2}]}, {"weights": [{}]}, {"weights": {"a": 1}}, {"length": 4},
    {"length": 129601}, {"length": True}, {"repeat": 2}, {"repeat": True}, {"repeat": 7, "length": 0},
    {"repeat": 1, "length": 1441},
])
async def test_bad_polls(polls, values):
    status, body = await polls.ask(polls.spec(**values))
    assert status in (400, 409) and body["message"] and polls.posts == [] and await polls.store.all() == []


async def test_bad_requests(polls):
    for starts_at in ("1", True, 1.5, int(time.time()), int(time.time()) + 400 * DAY, 2**80):
        status, _ = await polls.call("POST", "/polls/create", {"poll": polls.spec(), "starts_at": starts_at})
        assert status == 400
    for poll in (None, [], polls.spec(roles=[str(polls.guild.id)])):
        assert (await polls.ask(poll))[0] == 400
    for bad in (1, None, "", "x", "٣", "9" * 16):
        assert (await polls.act("cancel", bad))[0] == 400
    poll_id = await polls.create()
    assert (await polls.act("save", poll_id, poll=None))[0] == 400
    assert (await polls.call("POST", "/polls/cancel", data=b"{"))[0] == 400
    assert (await polls.call("POST", "/polls/cancel", data=b"x" * 70_000))[0] == 413
    for path in ("/people", "/people?id=x", "/people?id=1&offset=-1", "/results"):
        assert (await polls.call("GET", path))[0] == 400
    assert (await polls.call("GET", "/results?id=99"))[0] == 404
    assert "time zone" in (await polls.call("PUT", "/settings", {"values": {"timezone": "Mars"}}))[1]["message"]


async def test_missing_permissions_and_limit(polls):
    polls.channel.deny(polls.guild.me, "create_public_threads")
    status, body = await polls.ask(polls.spec(thread=True))
    assert status == 403 and "Create Public Threads" in body["message"]
    _, options = await polls.call("GET", "/options")
    assert options["channels"] == [{"id": str(polls.channel.id), "name": "polls", "category": "", "missing": [],
                                    "threads": False}]
    polls.module("service").MAX_OPEN = 1
    await polls.create()
    assert (await polls.ask(polls.spec()))[0] == 400


async def test_offline(polls):
    poll_id = await polls.create()
    polls.bot.online.clear()
    assert (await polls.call("GET", "/options"))[0] == 503
    status, body = await polls.call("GET", "/overview")
    assert status == 200 and body["connected"] is False and len(body["polls"]) == 1
    for action in ("end", "cancel"):
        assert (await polls.act(action, poll_id))[0] == 503
    polls.bot.online.set()
    assert (await polls.store.get(int(poll_id)))["status"] == "open"


async def test_untrusted_source(doppler, http):
    doppler.install(ROOT / "polls")
    doppler.set_trusted(False)
    await Harness(doppler, http).load()
    assert endpoints.declared() == []
    (entry,) = await doppler.registry.describe()
    assert "who" in [field["key"] for field in entry["settings_schema"]]
