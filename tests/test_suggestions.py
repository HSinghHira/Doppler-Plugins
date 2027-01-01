import asyncio
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT
from test_githubissues import REPO, TOKEN, FakeGitHub, Member

from dopplerbot.plugins import endpoints


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http = doppler, http
        self.bot, self.guild, self.registry = doppler.bot, doppler.guild, doppler.registry
        self.ideas, self.review = self.guild.channel("ideas"), self.guild.channel("review")
        self.decisions, self.chat = self.guild.channel("decisions"), self.guild.channel("chat")
        self.staff_role = self.guild.role("Staff")
        self.robin, self.kim = Member(self.guild, "Robin"), Member(self.guild, "Kim")
        self.alex = Member(self.guild, "Alex", roles=[self.staff_role])
        self.admin = Member(self.guild, "Sam", manage_guild=True)
        self.github = FakeGitHub()

    plugin = property(lambda self: self.registry.loaded["suggestions"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    issues = property(lambda self: self.registry.loaded["githubissues"].instance)

    async def prepare(self):
        """Stop the clock. Tests call draw() and follow() themselves."""
        for task in self.service._tasks:
            task.cancel()
        await asyncio.gather(*self.service._tasks, return_exceptions=True)
        return self

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    async def connect_github(self):
        self.doppler.install(ROOT / "githubissues")
        assert await self.registry.load("githubissues"), self.registry.errors
        self.issues.service._task.cancel()
        await asyncio.gather(self.issues.service._task, return_exceptions=True)
        self.issues.service.github._send = self.github.send
        await self.issues.settings.set("github_token", TOKEN)
        await self.issues.settings.set("repository", REPO)

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/suggestions{path}", **options) as response:
            return response.status, await response.json()

    async def command(self, name, user, **arguments):
        cog = self.bot.get_cog("SuggestionsCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(user, self.chat)
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction

    async def press(self, action, user, number=1):
        interaction = fakes.Interaction(user, self.ideas)
        interaction.type = discord.InteractionType.component
        interaction.data = {"custom_id": f"suggestions:{action}:{number}"}
        for listener in self.bot.extra_events["on_interaction"]:
            await listener(interaction)
        return interaction

    async def event(self, name, payload):
        for listener in self.bot.extra_events[f"on_{name}"]:
            await listener(payload)

    async def send(self, form, user):
        form.to_dict()      # What Discord would get.
        interaction = fakes.Interaction(user, self.chat)
        try:
            await form.on_submit(interaction)
        except Exception as error:
            await form.on_error(interaction, error)
        return interaction

    async def suggest(self, user=None, title="Movie night", body="Every Friday."):
        user = user or self.robin
        opened = await self.command("suggest", user)
        assert opened.modal, opened.last
        opened.modal.heading._value, opened.modal.content._value = title, body
        return await self.send(opened.modal, user)

    async def decide(self, choice, user=None, number=1, answer=""):
        user = user or self.alex
        form = (await self.press("decide", user, number)).modal
        assert choice in [option.value for option in form.decision.options]
        form.decision._values, form.answer._value = [choice], answer
        return await self.send(form, user)

    async def drawn(self, number=1):
        """The idea's message once it is up to date."""
        await self.service.draw()
        idea = await self.store.get(number)
        return next(message for message in self.ideas.messages if message.id == idea["message"])


@pytest.fixture
async def ideas(doppler, http, monkeypatch):
    threads = []

    async def create_thread(message, *, name):
        thread = fakes.Thread(message.channel, name, discord.ChannelType.public_thread, False)
        thread.id = message.id
        message.channel.guild.all_threads[thread.id] = thread
        threads.append(name)

    monkeypatch.setattr(fakes.Message, "create_thread", create_thread, raising=False)
    doppler.install(ROOT / "suggestions")
    assert await doppler.registry.load("suggestions"), doppler.registry.errors
    harness = await Harness(doppler, http).prepare()
    harness.threads = threads
    await harness.set(channel_id=harness.ideas.id, staff_role_id=harness.staff_role.id)
    return harness


def fields(message):
    return {field.name: field.value for field in message.embed.fields}


# ------------------------------------------------------------------- loading

async def test_loads_again_and_cleans_up(ideas):
    for _ in range(2):
        assert {command.name for command in ideas.bot.tree.get_commands()} == {
            "suggest", "suggestion", "suggestion-panel"}
        assert await ideas.registry.unload("suggestions")
        assert ideas.bot.tree.get_commands() == [] and endpoints.declared() == []
        assert not any(ideas.bot.extra_events.values())
        assert await ideas.registry.load("suggestions")


async def test_a_failed_start_leaves_nothing_behind(ideas):
    await ideas.registry.unload("suggestions")

    @discord.app_commands.command(name="suggestion-panel", description="Somebody else's")
    async def taken(interaction: discord.Interaction):
        pass

    ideas.bot.tree.add_command(taken)
    assert not await ideas.registry.load("suggestions")
    assert endpoints.declared() == [] and not any(ideas.bot.extra_events.values())
    ideas.bot.tree.remove_command("suggestion-panel")
    assert await ideas.registry.load("suggestions")


async def test_works_without_trust(ideas):
    ideas.doppler.set_trusted(False)
    assert await ideas.registry.reload("suggestions")
    await ideas.prepare()
    assert endpoints.declared() == []
    (entry,) = await ideas.registry.describe()
    assert len(entry["settings_schema"]) == sum(not setting.hidden for setting in ideas.plugin.SETTINGS)
    await ideas.suggest()
    assert ideas.ideas.messages


async def test_an_open_form_does_not_answer_after_a_reload(ideas):
    form = (await ideas.command("suggest", ideas.robin)).modal
    form.heading._value, form.content._value = "A", "B"
    await ideas.registry.unload("suggestions")
    assert form.is_finished() and "restarting" in (await ideas.send(form, ideas.robin)).last
    await ideas.registry.load("suggestions")


# ------------------------------------------------------------------- sending

async def test_an_idea_is_posted_with_buttons_and_a_thread(ideas):
    told = await ideas.suggest(None, "Movie  night", "See [this](https://evil.example)")
    (message,) = ideas.ideas.messages
    assert f"/{message.id}" in told.last and message.buttons == ["0", "0", "Staff"]
    assert message.embed.title == "Movie night" and "](" not in message.embed.description
    assert fields(message) == {"Idea by": f"<@{ideas.robin.id}>"}
    assert message.allowed_mentions.everyone is False and ideas.threads == ["Movie night"]


async def test_without_name_and_thread(ideas):
    await ideas.set(show_author=False, threads=False)
    form = (await ideas.command("suggest", ideas.robin)).modal
    assert "Only staff" in form.children[-1].description
    await ideas.suggest()
    await ideas.set(show_author=True)       # Does not reveal who sent the ones from before.
    await ideas.press("up", ideas.kim)
    assert fields(await ideas.drawn()) == {} and ideas.threads == []


async def test_categories(ideas):
    await ideas.set(categories=" Server, Bot ,, server,Bot," + "x" * 80)
    form = (await ideas.command("suggest", ideas.robin)).modal
    assert [option.label for option in form.category.options] == ["Server", "Bot", "server", "x" * 50]
    form.category._values, form.heading._value, form.content._value = ["1"], "Title", "Text"
    await ideas.send(form, ideas.robin)
    assert fields(ideas.ideas.messages[0])["Category"] == "Bot"


async def test_who_may_send_ideas(ideas):
    role = ideas.guild.role("Regulars")
    await ideas.set(author_role_id=role.id, daily_limit=2)
    assert "do not have the role" in (await ideas.command("suggest", ideas.robin)).last
    ideas.robin.roles.append(role)
    forms = [(await ideas.command("suggest", ideas.robin)).modal for _ in range(3)]
    for form in forms:
        form.heading._value, form.content._value = "A", "B"
    answers = await asyncio.gather(*(ideas.send(form, ideas.robin) for form in forms))
    assert sum("2 ideas in 24 hours" in answer.last for answer in answers) == 1 and len(ideas.ideas.messages) == 2
    for _ in range(3):
        assert "Thank you" in (await ideas.suggest(ideas.alex)).last


async def test_only_who_sees_the_channel_can_write_to_it(ideas):
    ideas.ideas.deny(ideas.robin, "view_channel")
    assert "once you can see" in (await ideas.command("suggest", ideas.robin)).last
    await ideas.set(channel_id=0)
    assert "tell the server's staff" in (await ideas.command("suggest", ideas.kim)).last
    assert "no longer exists" in (await ideas.command("suggest", ideas.admin)).last


async def test_an_idea_survives_when_it_cannot_be_posted(ideas):
    opened = await ideas.command("suggest", ideas.robin)
    opened.modal.heading._value, opened.modal.content._value = "A", "B"
    ideas.ideas.send_error = fakes.forbidden()
    assert "saved" in (await ideas.send(opened.modal, ideas.robin)).last
    (idea,) = (await ideas.call("GET", "/ideas"))[1]["ideas"]
    assert idea["lost"] and idea["url"] == ""
    assert (await ideas.call("POST", "/ideas/post", {"id": "1"}))[0] == 502
    ideas.ideas.send_error = None
    answers = await asyncio.gather(*(ideas.call("POST", "/ideas/post", {"id": "1"}) for _ in range(3)))
    assert [status for status, _ in answers] == [200] * 3 and len(ideas.ideas.messages) == 1


# -------------------------------------------------------------------- voting

async def test_voting(ideas):
    await ideas.suggest()
    assert "voted for" in (await ideas.press("up", ideas.kim)).last
    await asyncio.gather(*(ideas.press("up", Member(ideas.guild, f"M{n}")) for n in range(5)))
    assert (await ideas.drawn()).buttons == ["6", "0", "Staff"]
    assert "voted against" in (await ideas.press("down", ideas.kim)).last
    assert (await ideas.drawn()).buttons == ["5", "1", "Staff"]
    assert "taken back" in (await ideas.press("down", ideas.kim)).last
    assert (await ideas.drawn()).buttons == ["5", "0", "Staff"]
    assert await ideas.store.stale() == []


async def test_who_may_vote(ideas):
    await ideas.suggest()
    assert "your own idea" in (await ideas.press("up", ideas.robin)).last
    role = ideas.guild.role("Voters")
    await ideas.set(voter_role_id=role.id)
    assert "do not have the role" in (await ideas.press("up", ideas.kim)).last
    ideas.kim.roles.append(role)
    await ideas.press("up", ideas.kim)
    await ideas.decide("approved")
    assert "is over" in (await ideas.press("down", ideas.kim)).last
    assert "not exist" in (await ideas.press("up", ideas.kim, 99)).last
    assert (await ideas.store.get(1))["up"] == 1


async def test_a_failed_change_is_tried_again(ideas, monkeypatch):
    await ideas.suggest()
    await ideas.press("up", ideas.kim)
    with monkeypatch.context() as broken:
        broken.setattr(fakes.TextChannel, "get_partial_message", lambda *_: SimpleNamespace(edit=fail))
        await ideas.service.draw()
    assert await ideas.store.stale() == [1]
    await ideas.registry.reload("suggestions")      # The new tasks take care of what is left.
    for _ in range(50):
        await asyncio.sleep(0.01)
    assert await ideas.store.stale() == [] and ideas.ideas.messages[0].buttons == ["1", "0", "Staff"]


async def fail(**options):
    raise fakes.forbidden()


# ------------------------------------------------------------------ deciding

async def test_staff_decide(ideas):
    await ideas.set(decision_channel_id=ideas.decisions.id)
    await ideas.suggest()
    await ideas.press("up", ideas.kim)
    assert "Only staff" in (await ideas.press("decide", ideas.kim)).last
    assert "now: ✅ Approved" in (await ideas.decide("approved", answer="Starts [soon](https://a.example)")).last
    message = await ideas.drawn()
    assert message.buttons == ["Staff"] and fields(message)["Votes"] == "👍 1 · 👎 0"
    assert "Starts" in fields(message)["✅ Approved"] and "Alex" not in str(message.embed.to_dict())
    (listed,) = ideas.decisions.messages
    assert listed.embed.title == "✅ Approved: Movie night" and listed.embed.url.endswith(str(message.id))
    assert ideas.robin.inbox[0].startswith("Staff approved your idea **Movie night**.\n> Starts")

    await ideas.decide("done")
    assert "Starts" in fields(await ideas.drawn())["🎉 Done"] and "is done" in ideas.robin.inbox[1]
    await ideas.decide("open", answer="ignored")
    assert (await ideas.drawn()).buttons == ["1", "0", "Staff"] and (await ideas.store.get(1))["answer"] == ""
    assert len(ideas.robin.inbox) == 2 and len(ideas.decisions.messages) == 2


async def test_two_people_decide_at_once(ideas):
    await ideas.suggest()
    forms = [(await ideas.press("decide", ideas.alex)).modal for _ in range(2)]
    for form, choice in zip(forms, ("approved", "declined"), strict=True):
        form.decision._values, form.answer._value = [choice], ""
    answers = await asyncio.gather(*(ideas.send(form, ideas.alex) for form in forms))
    assert "now: ✅" in answers[0].last and "already changed" in answers[1].last
    assert len(ideas.robin.inbox) == 1


async def test_staff_check_first(ideas):
    await ideas.set(check_first=True, review_channel_id=ideas.review.id, decision_channel_id=ideas.decisions.id)
    assert "before others" in (await ideas.suggest()).last
    await ideas.suggest(title="Spam")
    assert ideas.ideas.messages == []
    assert [message.buttons for message in ideas.review.messages] == [["Let it through", "Decline"]] * 2
    assert "is over" in (await ideas.press("up", ideas.kim)).last
    assert "Only staff" in (await ideas.press("show", ideas.robin)).last
    answers = await asyncio.gather(*(ideas.press("show", ideas.alex) for _ in range(2)))
    assert sum("already changed" in answer.last for answer in answers) == 1
    assert len(ideas.ideas.messages) == 1 and "let your idea" in ideas.robin.inbox[0]

    form = (await ideas.press("refuse", ideas.alex, 2)).modal
    form.answer._value = "No ads"
    await ideas.send(form, ideas.alex)
    await ideas.service.draw()
    assert all(message.buttons == [] for message in ideas.review.messages)
    assert "Declined by Alex\nNo ads" in fields(ideas.review.messages[1])["State"]
    assert "No ads" in ideas.robin.inbox[1] and len(ideas.ideas.messages) == 1 and ideas.decisions.messages == []
    assert not (await ideas.service.ideas("declined", "new", "", 0))["ideas"][0]["lost"]
    await ideas.decide("approved", number=2)        # Staff changed their mind, so now everybody sees it.
    assert (await ideas.drawn(2)).buttons == ["Staff"]
    await ideas.suggest(ideas.alex)
    assert len(ideas.ideas.messages) == 3 and len(ideas.review.messages) == 2


async def test_no_private_messages_if_turned_off_or_from_oneself(ideas):
    await ideas.suggest(ideas.alex)
    await ideas.decide("declined")
    await ideas.set(tell_author=False)
    await ideas.suggest()
    await ideas.decide("declined", number=2)
    assert ideas.alex.inbox == ideas.robin.inbox == []


# ------------------------------------------------------------------ commands

async def test_lists(ideas):
    assert "no open ideas" in (await ideas.command("suggestion top", ideas.kim)).last
    assert "not sent an idea" in (await ideas.command("suggestion mine", ideas.kim)).last
    await ideas.suggest(title="First")
    await ideas.suggest(title="[Second](https://evil.example)")
    await ideas.press("up", ideas.kim, 2)
    await ideas.press("down", ideas.kim, 1)
    top = (await ideas.command("suggestion top", ideas.kim)).last
    assert top.index("Second") < top.index("First") and r"\[Second](" in top
    await ideas.decide("declined", number=1)
    assert "First" not in (await ideas.command("suggestion top", ideas.kim)).last
    assert "First · 👍 0 · 👎 1 · ❌ Declined" in (await ideas.command("suggestion mine", ideas.robin)).last
    ideas.ideas.deny(ideas.kim, "view_channel")
    assert "no open ideas" in (await ideas.command("suggestion top", ideas.kim)).last


async def test_long_titles_fit_into_one_message(ideas):
    for _ in range(10):
        await ideas.suggest(ideas.alex, "*" * 100)
    assert len((await ideas.command("suggestion mine", ideas.alex)).last) <= 2000


async def test_delete(ideas):
    await ideas.suggest()
    await ideas.press("up", ideas.kim)
    assert "your own" in (await ideas.command("suggestion delete", ideas.kim, number=1)).last
    await ideas.decide("approved")
    assert "only they" in (await ideas.command("suggestion delete", ideas.robin, number=1)).last
    await ideas.decide("open")
    assert "is deleted" in (await ideas.command("suggestion delete", ideas.robin, number=1)).last
    assert ideas.ideas.messages == [] and ideas.guild.all_threads == {}
    assert await ideas.store.db.fetchall("SELECT * FROM votes") == []
    await ideas.suggest()
    assert "is deleted" in (await ideas.command("suggestion delete", ideas.alex, number=2)).last
    assert "does not exist" in (await ideas.command("suggestion delete", ideas.alex, number=2)).last


async def test_deleted_messages_can_be_posted_again(ideas):
    await ideas.suggest()
    await ideas.suggest(title="Other")
    first, second = list(ideas.ideas.messages)
    ideas.ideas.messages.clear()
    await ideas.event("raw_message_delete", SimpleNamespace(message_id=first.id))
    await ideas.event("raw_bulk_message_delete", SimpleNamespace(message_ids={second.id}))
    assert all(idea["lost"] for idea in (await ideas.call("GET", "/ideas"))[1]["ideas"])
    await ideas.press("up", ideas.kim)
    assert (await ideas.call("POST", "/ideas/post", {"id": "1"}))[0] == 200
    assert ideas.ideas.messages[0].buttons == ["1", "0", "Staff"]


async def test_a_message_deleted_while_the_bot_was_away(ideas):
    await ideas.suggest()
    ideas.ideas.messages.clear()
    await ideas.decide("approved")
    await ideas.service.draw()
    assert await ideas.store.stale() == [] and (await ideas.store.get(1))["message"] == 0


# -------------------------------------------------------------------- GitHub

async def test_approved_ideas_become_issues(ideas):
    await ideas.connect_github()
    await ideas.suggest(body="Please, @torvalds")
    await ideas.press("up", ideas.kim)
    assert "GitHub issue [#1]" in (await ideas.decide("approved+issue")).last
    (issue,) = ideas.github.issues
    assert issue["title"] == "Movie night" and issue["labels"] == [{"name": "enhancement"}]
    assert issue["body"].startswith("**Votes on Discord:** 1 for, 0 against\n\nPlease, @\u200btorvalds")
    assert f"/{ideas.ideas.messages[0].id}" in issue["body"] and "Robin" not in issue["body"]
    assert "[#1]" in fields(await ideas.drawn())["On GitHub"]
    assert len(ideas.robin.inbox) == 1 and f"GitHub: https://github.com/{REPO}/issues/1" in ideas.robin.inbox[0]

    ideas.github.change(1, state="closed", state_reason="completed")
    await ideas.issues.service.sync()
    await ideas.service.follow()
    await ideas.service.follow()
    assert "🎉 Done" in fields(await ideas.drawn())
    assert len(ideas.robin.inbox) == 2 and "is done" in ideas.robin.inbox[1]
    await ideas.decide("approved")          # Reopened by staff. The closed issue does not undo that.
    await ideas.service.follow()
    assert (await ideas.store.get(1))["status"] == "approved" and len(ideas.github.issues) == 1


async def test_an_issue_that_is_not_planned_changes_nothing(ideas):
    await ideas.connect_github()
    await ideas.set(github_auto=True)
    await ideas.suggest()
    await ideas.decide("approved")
    ideas.github.change(1, state="closed", state_reason="not_planned")
    await ideas.issues.service.sync()
    await ideas.service.follow()
    assert (await ideas.store.get(1))["status"] == "approved"


async def test_the_name_is_shown_only_if_both_plugins_show_it(ideas):
    await ideas.connect_github()
    await ideas.set(github_auto=True)
    await ideas.issues.settings.set("show_name", True)
    await ideas.suggest()
    await ideas.set(show_author=False)
    await ideas.suggest()
    for number in (1, 2):
        await ideas.decide("approved", number=number)
    assert ["Robin" in issue["body"] for issue in ideas.github.issues] == [True, False]


async def test_waits_until_github_can_be_reached(ideas):
    await ideas.set(github_auto=True)
    await ideas.suggest()
    assert "Not on GitHub yet: GitHub Issues Writer" in (await ideas.decide("approved")).last
    assert "not running" in (await ideas.call("GET", "/overview"))[1]["notices"][0]
    await ideas.service.follow()
    await ideas.connect_github()
    ideas.github.broken = 503
    await ideas.service.follow()
    (idea,) = (await ideas.call("GET", "/ideas"))[1]["ideas"]
    assert idea["issue"]["sent"] and "error 503" in idea["issue"]["problem"] and idea["issue"]["number"] == 0
    ideas.github.broken = None
    await ideas.issues.service.retry()
    await ideas.service.follow()
    (idea,) = (await ideas.call("GET", "/ideas"))[1]["ideas"]
    assert idea["issue"]["number"] == 1 and idea["issue"]["problem"] == "" and len(ideas.github.issues) == 1


async def test_declining_cancels_what_was_not_handed_over(ideas):
    await ideas.set(github_auto=True)
    await ideas.suggest()
    await ideas.decide("approved")
    await ideas.decide("declined")
    await ideas.connect_github()
    await ideas.service.follow()
    assert ideas.github.issues == [] and (await ideas.store.get(1))["issue_problem"] == ""


async def test_make_an_issue_later(ideas):
    await ideas.connect_github()
    await ideas.suggest()
    assert (await ideas.call("POST", "/ideas/issue", {"id": "1"}))[0] == 409
    await ideas.decide("approved")
    assert ideas.github.issues == []
    await ideas.set(github_form="Nope")
    status, idea = await ideas.call("POST", "/ideas/issue", {"id": "1"})
    assert status == 200 and "no form called Nope" in idea["issue"]["problem"]
    assert "does not exist" in (await ideas.call("GET", "/overview"))[1]["notices"][0]
    await ideas.set(github_form="bug REPORT")
    assert (await ideas.call("POST", "/ideas/issue", {"id": "1"}))[1]["issue"]["number"] == 1
    assert (await ideas.call("POST", "/ideas/issue", {"id": "1"}))[0] == 409


async def test_a_report_deleted_before_it_reached_github(ideas):
    await ideas.connect_github()
    await ideas.suggest()
    ideas.github.broken = 422
    await ideas.decide("approved+issue")
    await ideas.issues.service.delete(1)
    await ideas.service.follow()
    idea = await ideas.store.get(1)
    assert idea["issue"] == "" and "was deleted" in idea["issue_problem"]


async def test_an_older_github_issues_writer_is_left_alone(ideas):
    await ideas.connect_github()
    del type(ideas.issues.service).hand_over
    await ideas.suggest()
    form = (await ideas.press("decide", ideas.alex)).modal
    assert [option.value for option in form.decision.options] == ["approved", "declined", "done"]


# ---------------------------------------------------------------------- page

async def test_the_page_replaces_the_form(ideas):
    (entry,) = await ideas.registry.describe()
    assert entry["settings_schema"] == []
    _, settings = await ideas.call("GET", "/settings")
    assert [field["key"] for field in settings["fields"]] == [
        setting.key for setting in ideas.plugin.SETTINGS if setting.key != "auto_setup"]
    assert settings["fields"][-1]["type"] == "string"
    await ideas.connect_github()
    _, settings = await ideas.call("PUT", "/settings", {"values": {"github_form": "feature request"}})
    assert settings["fields"][-1]["value"] == "Feature request"
    assert [choice["value"] for choice in settings["fields"][-1]["choices"]] == ["Bug report", "Feature request"]
    await ideas.set(github_form="Gone")
    _, settings = await ideas.call("GET", "/settings")
    assert settings["fields"][-1]["choices"][0] == {"value": "Gone", "label": "Gone (does not exist)"}


async def test_list_search_and_order(ideas):
    for number in range(22):
        await ideas.suggest(ideas.alex, f"Idea {number}", "100% sure" if number == 3 else "a_b")
    await ideas.press("up", ideas.kim, 5)
    _, first = await ideas.call("GET", "/ideas")
    _, rest = await ideas.call("GET", "/ideas?skip=20")
    assert first["more"] and not rest["more"] and len(first["ideas"]) == 20 and len(rest["ideas"]) == 2
    assert first["ideas"][0]["id"] == "22" and first["ideas"][0]["from"] == "Alex"
    assert (await ideas.call("GET", "/ideas?order=votes"))[1]["ideas"][0]["id"] == "5"
    _, found = await ideas.call("GET", "/ideas", params={"search": "0% S"})
    assert [idea["title"] for idea in found["ideas"]] == ["Idea 3"]
    assert (await ideas.call("GET", "/ideas", params={"search": "_%"}))[1]["ideas"] == []
    assert (await ideas.call("GET", "/ideas?filter=done"))[1]["ideas"] == []


async def test_decide_and_delete_on_the_page(ideas):
    await ideas.suggest()
    status, idea = await ideas.call(
        "POST", "/ideas/decide", {"id": "1", "status": "declined", "seen": "open", "answer": "Too expensive"})
    assert (status, idea["state"], idea["decided_by"]) == (200, "Declined", "Dashboard")
    assert (await ideas.call("POST", "/ideas/decide", {"id": "1", "status": "approved", "seen": "open"}))[0] == 409
    assert (await ideas.call("POST", "/ideas/delete", {"id": "1"}))[0] == 200 and ideas.ideas.messages == []


async def test_bad_requests(ideas):
    await ideas.suggest()
    good = {"id": "1", "status": "approved", "seen": "open"}
    for change in ({"id": 1}, {"id": "1" * 19}, {"id": "x"}, {"status": None}, {"status": "nope"}, {"issue": 1},
                   {"answer": 5}, {"answer": "x" * 1001}, {"answer": "\ud800"}, {"seen": None}):
        status, answer = await ideas.call("POST", "/ideas/decide", good | change)
        assert status in (400, 409) and answer["message"], change
    assert (await ideas.store.get(1))["status"] == "open"
    for query in ("filter=nope", "order=id", "skip=-1", "skip=", f"search={'x' * 101}"):
        assert (await ideas.call("GET", f"/ideas?{query}"))[0] == 400
    assert (await ideas.call("POST", "/ideas/delete", data="["))[0] == 400
    assert (await ideas.call("POST", "/ideas/delete", data="[]"))[0] == 400
    assert (await ideas.call("POST", "/ideas/delete", data=" " * 70_000))[0] == 413
    assert (await ideas.call("POST", "/ideas/delete", {"id": "99"}))[0] == 404


async def test_panel(ideas):
    assert "Manage Server" in (await ideas.command("suggestion-panel", ideas.alex)).last
    await ideas.command("suggestion-panel", ideas.admin)
    assert ideas.chat.messages[0].buttons == ["Suggest something"]
    assert (await ideas.press("new", ideas.robin, 0)).modal is not None
    body = {"channel_id": str(ideas.decisions.id), "title": "Ideas", "text": "", "button": "Go"}
    assert (await ideas.call("POST", "/panel", body)) == (200, {"channel": "decisions"})
    assert ideas.chat.messages == [] and ideas.decisions.messages[0].buttons == ["Go"]
    for change in ({"title": ""}, {"button": " "}, {"channel_id": "1"}, {"channel_id": ""}, {"text": 4}):
        assert (await ideas.call("POST", "/panel", body | change))[0] == 400
    _, overview = await ideas.call("GET", "/overview")
    assert overview["panel"] == {
        "channel_id": str(ideas.decisions.id), "title": "Ideas", "text": "", "button": "Go", "posted": True}
    assert (await ideas.call("POST", "/panel/delete", {}))[0] == 200 and ideas.decisions.messages == []


async def test_notices(ideas):
    await ideas.set(check_first=True, decision_channel_id=5)
    ideas.ideas.deny(ideas.guild.me, "create_public_threads")
    _, overview = await ideas.call("GET", "/overview")
    assert len(overview["notices"]) == 3 and "Create Public Threads in #ideas" in overview["notices"][1]
    ideas.bot.online.clear()
    _, overview = await ideas.call("GET", "/overview")
    assert not overview["connected"] and overview["channels"] == []
    assert (await ideas.call("GET", "/ideas"))[0] == 200
    ideas.bot.online.set()
