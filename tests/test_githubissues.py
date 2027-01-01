import asyncio
import json
import time
from types import SimpleNamespace

import discord
import fakes
import pytest
from aiohttp import web as aioweb
from aiohttp.test_utils import TestServer
from conftest import ROOT

from dopplerbot.plugins import endpoints

TOKEN = "github_pat_secret"  # Not a real one.
REPO = "octocat/hello.world"


class FakeGitHub:
    """Answers like GitHub's API, from memory. `broken` is a status, an exception or a function to answer with."""

    def __init__(self):
        self.issues, self.requests, self.repositories = [], [], {REPO: {}}
        self.broken, self.headers, self.lose_answer, self.drop_labels = None, {}, False, False
        self.clock = time.time()

    async def send(self, method, path, token, params, body):
        await asyncio.sleep(0)
        self.requests.append((method, path, body))
        assert token == TOKEN
        if isinstance(self.broken, Exception):
            raise self.broken
        if self.broken:
            return self.broken, self.headers, b'{"message": "No."}'
        status, answer = self.answer(method, path.removeprefix("/repos/"), params or {}, body)
        if self.lose_answer and method == "POST":
            raise TimeoutError
        return status, self.headers, json.dumps(answer).encode()

    def answer(self, method, path, params, body):
        owner, name, *rest = path.split("/")
        repository = f"{owner}/{name}"
        if repository not in self.repositories:
            return 404, {"message": "Not Found"}
        if not rest:
            return 200, {"private": False, "has_issues": True, "archived": False, **self.repositories[repository]}
        if rest == ["labels"]:
            return 200, [{"name": "bug", "color": "d73a4a"}]
        mine = [issue for issue in self.issues if issue["repository"] == repository]
        if method == "POST":
            names = [] if self.drop_labels else body["labels"]
            issue = {"repository": repository, "number": len(mine) + 1, "title": body["title"], "body": body["body"],
                     "labels": [{"name": name} for name in names], "state": "open", "state_reason": None,
                     "updated_at": self.now()}
            self.issues.append(issue)
            return 201, issue
        found = sorted((issue for issue in mine if issue["updated_at"] >= params["since"]),
                       key=lambda issue: issue["updated_at"], reverse=params["direction"] == "desc")
        size, page = int(params["per_page"]), int(params["page"])
        return 200, found[(page - 1) * size:page * size]

    def now(self):
        self.clock += 1
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock))

    def change(self, number, **values):
        issue = next(issue for issue in self.issues if issue["number"] == number)
        issue.update(values, updated_at=self.now())

    @property
    def posts(self):
        return [request for request in self.requests if request[0] == "POST"]


class Member(fakes.Member):
    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.inbox = []
        self.guild.members.append(self)

    async def send(self, content, *, allowed_mentions):
        self.inbox.append(content)


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http = doppler, http
        self.bot, self.guild, self.registry = doppler.bot, doppler.guild, doppler.registry
        self.feedback, self.review = self.guild.channel("feedback"), self.guild.channel("review")
        self.log = self.guild.channel("issues")
        self.staff_role = self.guild.role("Staff")
        self.robin, self.admin = Member(self.guild, "Robin"), Member(self.guild, "Sam", manage_guild=True)
        self.alex = Member(self.guild, "Alex", roles=[self.staff_role])
        self.github = FakeGitHub()

    plugin = property(lambda self: self.registry.loaded["githubissues"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)

    async def prepare(self):
        """Stop the clock and unplug the network."""
        self.service._task.cancel()
        await asyncio.gather(self.service._task, return_exceptions=True)
        self.service.github._send = self.github.send
        return self

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    async def configure(self):
        await self.set(github_token=TOKEN, repository=REPO, review_channel_id=self.review.id,
                       log_channel_id=self.log.id, staff_role_id=self.staff_role.id)
        return self

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/githubissues{path}", **options) as response:
            return response.status, await response.json()

    async def command(self, name, user, **arguments):
        cog = self.bot.get_cog("IssuesCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(user, self.feedback)
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction

    async def press(self, custom_id, user):
        interaction = fakes.Interaction(user, self.review)
        interaction.type, interaction.data = discord.InteractionType.component, {"custom_id": custom_id}
        for listener in self.bot.extra_events["on_interaction"]:
            await listener(interaction)
        return interaction

    async def fill(self, form, user, title="It crashes", *answers):
        assert form is not None
        form.to_dict()      # What Discord would get.
        form.heading._value = title
        for box, answer in zip(form.answers, answers or ("Every time.",), strict=False):
            box._value = answer
        return await self.send(form, user)

    async def send(self, form, user):
        interaction = fakes.Interaction(user, self.feedback)
        try:
            await form.on_submit(interaction)
        except Exception as error:
            await form.on_error(interaction, error)
        return interaction

    async def report(self, user=None, title="It crashes", *answers, kind="Bug report"):
        user = user or self.robin
        opened = await self.command("issue new", user, kind=kind)
        assert opened.modal, opened.last
        return await self.fill(opened.modal, user, title, *answers)

    async def newest(self):
        return (await self.store.page(("waiting", "queued", "failed", "rejected", "open", "closed"), 2**62, 1))[0]


@pytest.fixture
async def issues(doppler, http):
    doppler.install(ROOT / "githubissues")
    assert await doppler.registry.load("githubissues"), doppler.registry.errors
    return await (await Harness(doppler, http).prepare()).configure()


def texts():
    """The plugin's text module, as the loader named it."""
    import importlib
    return importlib.import_module("githubissues.text")


# ------------------------------------------------------------------- loading

def menus(bot):
    return [command.name for command in bot.tree.get_commands(type=discord.AppCommandType.message)]


async def test_loads_again_and_cleans_up(issues):
    for _ in range(2):
        assert {command.name for command in issues.bot.tree.get_commands()} == {
            "issue", "issue-panel", "Create GitHub issue"}
        assert await issues.registry.unload("githubissues")
        assert issues.bot.tree.get_commands() == [] and endpoints.declared() == []
        assert await issues.registry.load("githubissues")


async def test_a_failed_start_leaves_nothing_behind(issues):
    await issues.registry.unload("githubissues")

    @discord.app_commands.command(name="issue-panel", description="Somebody else's")
    async def taken(interaction: discord.Interaction):
        pass

    issues.bot.tree.add_command(taken)
    assert not await issues.registry.load("githubissues")
    assert menus(issues.bot) == [] and endpoints.declared() == []
    assert not issues.bot.extra_events.get("on_interaction")
    issues.bot.tree.remove_command("issue-panel")
    assert await issues.registry.load("githubissues")


async def test_works_without_trust(issues):
    issues.doppler.set_trusted(False)
    assert await issues.registry.reload("githubissues")
    await issues.prepare()
    assert endpoints.declared() == []
    (entry,) = await issues.registry.describe()
    assert {"github_token", "repository"} <= {field["key"] for field in entry["settings_schema"]}
    await issues.report(issues.admin)
    assert len(issues.github.issues) == 1


async def test_the_page_replaces_the_form(issues):
    (entry,) = await issues.registry.describe()
    assert entry["settings_schema"] == []
    _, settings = await issues.call("GET", "/settings")
    assert [field["key"] for field in settings["fields"]] == [
        setting.key for setting in issues.plugin.SETTINGS
        if setting.key not in ("github_token", "repository", "auto_setup")]
    assert (await issues.call("PUT", "/settings", {"values": {"repository": "a/b"}}))[0] == 400


# ----------------------------------------------------------------- reporting

async def test_staff_decide_about_reports_of_members(issues):
    told = await issues.report(None, "It  crashes", "Every time.", "", "2.1")
    assert "Staff will look" in told.last and issues.github.posts == []
    (message,) = issues.review.messages
    assert message.buttons == ["Create issue", "Reject"] and "Every time." in message.embed.description

    report = await issues.newest()
    assert "Only staff" in (await issues.press(f"githubissues:accept:{report['id']}", issues.robin)).last
    answer = await issues.press(f"githubissues:accept:{report['id']}", issues.alex)
    assert "Created issue [#1]" in answer.last
    (issue,) = issues.github.issues
    assert issue["title"] == "It crashes" and issue["labels"] == [{"name": "bug"}]
    assert issue["body"].startswith("### What happened?\n\nEvery time.\n\n### How can it be repeated?\n\n_No answer_")
    assert "Robin" not in issue["body"] and TOKEN not in issue["body"]
    assert message.buttons == [] and "decided by Alex" in message.embed.fields[2].value
    assert issues.robin.inbox == [
        f"Your report **It crashes** is now on GitHub: https://github.com/{REPO}/issues/1"]
    (listed,) = issues.log.messages
    assert listed.embed.title == "#1 It crashes" and "Open" in listed.embed.footer.text
    assert (await issues.newest())["body"] == ""    # GitHub has it now.
    assert "already decided" in (await issues.press(f"githubissues:accept:{report['id']}", issues.alex)).last


async def test_reports_of_staff_go_straight_to_github(issues):
    assert "Created issue [#1]" in (await issues.report(issues.alex)).last
    assert issues.review.messages == [] and issues.alex.inbox == []
    await issues.set(approval="nobody", show_name=True)
    assert "Created issue [#2]" in (await issues.report()).last
    assert "Reported on Discord by Robin" in issues.github.issues[1]["body"]


async def test_reject_with_a_reason(issues):
    await issues.report()
    report = await issues.newest()
    pressed = await issues.press(f"githubissues:reject:{report['id']}", issues.alex)
    pressed.modal.reason._value = "We have [this](https://evil.example) already"
    assert "rejected" in (await issues.send(pressed.modal, issues.alex)).last
    assert issues.github.posts == [] and issues.review.messages[0].buttons == []
    assert "did not accept" in issues.robin.inbox[0] and r"\[this](" in issues.robin.inbox[0]
    pressed.modal.reason._value = ""
    assert "already decided" in (await issues.send(pressed.modal, issues.alex)).last


async def test_two_people_decide_at_once(issues):
    await issues.report()
    report = await issues.newest()
    await asyncio.gather(*(issues.press(f"githubissues:accept:{report['id']}", issues.alex) for _ in range(3)))
    assert len(issues.github.issues) == 1


async def test_who_may_report(issues):
    role = issues.guild.role("Testers")
    await issues.set(reporter_role_id=role.id, daily_limit=2)
    assert "do not have the role" in (await issues.command("issue new", issues.robin, kind="Bug report")).last
    issues.robin.roles.append(role)
    forms = [(await issues.command("issue new", issues.robin, kind="Bug report")).modal for _ in range(3)]
    answers = await asyncio.gather(*(issues.fill(form, issues.robin) for form in forms))
    assert sum("2 reports in 24 hours" in answer.last for answer in answers) == 1
    assert "2 reports" in (await issues.command("issue new", issues.robin, kind="Bug report")).last
    for _ in range(3):
        assert "Created" in (await issues.report(issues.alex)).last
    await issues.set(github_token="")
    assert "not set up" in (await issues.command("issue new", issues.robin, kind="Bug report")).last


async def test_one_button_opens_a_popup(issues):
    await issues.command("issue-panel", issues.admin)
    assert issues.feedback.messages[0].buttons == ["Create a report"]
    for opened in (await issues.press("githubissues:report:0", issues.robin),
                   await issues.command("issue new", issues.robin)):
        form = opened.modal
        form.to_dict()
        assert [item.text for item in form.children] == ["Category", "Title", "Message"]
        assert [option.label for option in form.chosen.options] == ["Bug report", "Feature request"]
        assert not any(option.default for option in form.chosen.options)
    form.chosen._values = [form.chosen.options[1].value]
    form.heading._value, form.content._value = "Dark mode", "Please"
    assert "Staff will look" in (await issues.send(form, issues.robin)).last
    report = await issues.newest()
    assert (report["kind"], report["labels"], report["body"]) == ("Feature request", ["enhancement"], "Please")
    await issues.set(daily_limit=1)
    assert "1 report in" in (await issues.press("githubissues:report:0", issues.robin)).last


async def test_panels_from_the_first_version_stay(issues):
    message = await issues.feedback.send("old")
    await issues.store.remember("panel", {
        "channel_id": issues.feedback.id, "message_id": message.id, "title": "Hi", "text": ""})
    await issues.call("POST", "/kinds/save", {"id": None, "kind": kind()})
    assert message.buttons == ["Bug report", "Feature request", "Question"]


async def test_choosing_a_kind(issues):
    await issues.store.remember("panel", {**await issues.service.panel(), "style": "each"})
    asked = await issues.command("issue new", issues.robin)
    buttons = {item.label: item.custom_id for item in asked.view.children}
    assert list(buttons) == ["Bug report", "Feature request"] and asked.view.is_finished()
    form = (await issues.press(buttons["Feature request"], issues.robin)).modal
    assert form.title == "Feature request" and len(form.answers) == 2
    assert "not shown" in form.children[0].description
    assert "no such kind" in (await issues.command("issue new", issues.robin, kind="Nope")).last
    assert "does not exist" in (await issues.press("githubissues:new:99", issues.robin)).last
    cog = issues.bot.get_cog("IssuesCog")
    assert [choice.name for choice in await cog._kinds(None, "bug")] == ["🐛 Bug report"]


async def test_issue_from_a_message(issues):
    message = fakes.Message(issues.feedback, "The **button** is broken\nsince today, @everyone")
    message.author = issues.robin
    message.jump_url = "https://discord.com/channels/1/2/3"
    message.attachments = [SimpleNamespace(filename="screen.png")]
    menu = issues.bot.tree.get_command("Create GitHub issue", type=discord.AppCommandType.message)
    with pytest.raises(Exception, match="Only staff"):
        await menu.callback(fakes.Interaction(issues.robin, issues.feedback), message)
    opened = fakes.Interaction(issues.alex, issues.feedback)
    await menu.callback(opened, message)
    form = opened.modal
    form.to_dict()
    assert form.heading.default == "The **button** is broken" and "screen.png" in form.content.default
    form.chosen._values = [form.chosen.options[1].value]
    form.heading._value, form.content._value = form.heading.default, form.content.default
    assert "Created issue" in (await issues.send(form, issues.alex)).last
    (issue,) = issues.github.issues
    assert issue["labels"] == [{"name": "enhancement"}] and message.jump_url in issue["body"]
    assert "@everyone" not in issue["body"]


async def test_mine(issues):
    assert "not reported" in (await issues.command("issue mine", issues.robin)).last
    await issues.report(None, "[x](https://evil.example)")
    assert "Waiting for staff" in (mine := (await issues.command("issue mine", issues.robin)).last)
    assert r"\[x](" in mine


# ---------------------------------------------------------------------- text

@pytest.mark.parametrize("nasty", [
    "@torvalds", "hi @org/team", "&#64;torvalds", "&#x40;torvalds", "&commat;torvalds", r"\@torvalds", "a@torvalds",
])
def test_nobody_is_notified_on_github(issues, nasty):
    import html
    import re
    assert not re.search(r"@[A-Za-z0-9]", html.unescape(texts().harmless(nasty)))


def test_no_traces_in_other_repositories(issues):
    harmless = texts().harmless
    assert harmless("see other/repo#12") != "see other/repo#12"
    assert harmless("https://github.com/other/repo/issues/12") == "https://redirect.github.com/other/repo/issues/12"
    assert harmless("http://www.github.com/other/repo/pull/1") == "http://redirect.github.com/other/repo/pull/1"
    for own in ("like #12", f"https://github.com/{REPO}/issues/3", "https://a.example/?a=1&b=2", "R&D <b>"):
        assert harmless(own, REPO) == own
    assert harmless("<:party:123> <!-- hidden") == ":party: <\u200b!-- hidden"


def test_open_code_blocks_are_closed(issues):
    body = texts().body([("One", "```py\nprint()"), ("Two", "```\na\n```")])
    assert body == "### One\n\n```py\nprint()\n```\n\n### Two\n\n```\na\n```"


async def test_names_are_harmless(issues):
    await issues.set(show_name=True)
    issues.alex.display_name = "@torvalds <b>*x*"
    await issues.report(issues.alex)
    assert "by @\u200btorvalds &lt;b>\\*x\\*<" in issues.github.issues[0]["body"]


# ------------------------------------------------------------------ problems

async def test_sends_again_when_github_is_back(issues):
    issues.github.broken = 503
    told = await issues.report(issues.alex)
    assert "keeps trying" in told.last and "error 503" in told.last
    _, overview = await issues.call("GET", "/overview")
    assert overview["counts"]["queued"] == 1 and "error 503" in overview["notices"][0]
    issues.github.broken = None
    await issues.service.retry()
    await issues.service.retry()
    assert len(issues.github.issues) == 1 and "now on GitHub" in issues.alex.inbox[0]
    assert (await issues.call("GET", "/overview"))[1]["notices"] == []


@pytest.mark.parametrize("reload", [False, True])
async def test_a_lost_answer_does_not_make_two_issues(issues, reload):
    issues.github.lose_answer = True
    await issues.report(issues.alex)
    assert (await issues.newest())["status"] == "queued" and len(issues.github.issues) == 1
    issues.github.lose_answer = False
    if reload:
        assert await issues.registry.reload("githubissues")
        await issues.prepare()
    await issues.service.retry()
    report = await issues.newest()
    assert (report["status"], report["number"]) == ("open", 1) and len(issues.github.issues) == 1


@pytest.mark.parametrize(("status", "words"), [
    (301, "renamed"), (401, "accept the token"), (403, "read and write access"), (404, "does not show"),
    (410, "turned off"),
])
async def test_problems_are_explained(issues, status, words):
    issues.github.broken = status
    assert words in (await issues.report(issues.alex)).last
    assert (await issues.newest())["status"] == "queued"
    told = await issues.command("issue mine", issues.alex)
    assert words not in told.last


async def test_refused_text_is_not_sent_again_by_itself(issues):
    issues.github.broken = 422
    assert "did not accept" in (await issues.report(issues.alex)).last
    issues.github.broken = None
    await issues.service.retry()
    assert issues.github.issues == []
    report = await issues.newest()
    status, body = await issues.call("POST", "/reports/retry", {"id": str(report["id"])})
    assert status == 200 and body["number"] == 1
    assert (await issues.call("POST", "/reports/retry", {"id": str(report["id"])}))[0] == 409


@pytest.mark.parametrize(("status", "headers"), [
    (429, {"Retry-After": "120"}),
    (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(time.time()) + 300)}),
])
async def test_waits_when_github_asks_for_it(issues, status, headers):
    issues.github.broken, issues.github.headers = status, headers
    assert "slow down" in (await issues.report(issues.alex)).last
    issues.github.broken, issues.github.headers = None, {}
    asked = len(issues.github.requests)
    await issues.service.retry()
    await issues.service.sync()
    await issues.report(issues.alex)
    assert len(issues.github.requests) == asked
    issues.service.paused_until = 0
    await issues.service.retry()
    assert len(issues.github.issues) == 2


async def test_missing_labels_are_mentioned(issues):
    issues.github.drop_labels = True
    assert "left out labels: bug" in (await issues.report(issues.alex)).last


async def test_channels_that_do_not_work(issues):
    issues.review.send_error = issues.log.send_error = fakes.forbidden()
    await issues.report()
    status, body = await issues.call("POST", "/reports/accept", {"id": str((await issues.newest())["id"])})
    assert status == 200 and body["number"] == 1
    issues.log.deny(issues.guild.me, "embed_links")
    assert "Embed Links in #issues" in (await issues.call("GET", "/overview"))[1]["notices"][0]


# ------------------------------------------------------------------ following

async def test_closed_issues(issues):
    await issues.report(issues.alex, "One")
    await issues.report(issues.alex, "Two")
    await issues.service.sync()
    assert issues.alex.inbox == []
    issues.github.change(1, state="closed", state_reason="not_planned", title="Better title")
    await issues.service.sync()
    await issues.service.sync()
    (told,) = issues.alex.inbox
    assert "Better title" in told and "not planned" in told
    assert "Not planned" in issues.log.messages[0].embed.footer.text
    issues.github.change(1, state="open", state_reason=None)
    await issues.service.sync()
    assert "Open" in issues.log.messages[0].embed.footer.text and len(issues.alex.inbox) == 1
    await issues.set(tell_reporter=False)
    issues.github.change(2, state="closed", state_reason="completed")
    await issues.service.sync()
    assert len(issues.alex.inbox) == 1
    assert (await issues.call("GET", "/overview"))[1]["counts"]["closed"] == 1


async def test_follows_more_than_one_page(issues):
    await issues.report(issues.alex)
    for number in range(2, 252):
        issues.github.issues.append({"repository": REPO, "number": number, "title": "x", "state": "open",
                                     "updated_at": issues.github.now(), "pull_request": {}})
    issues.github.change(1, state="closed", state_reason="completed")
    await issues.service.sync()
    assert (await issues.newest())["status"] == "closed"


# ---------------------------------------------------------------- connection

async def test_connection(issues):
    await issues.call("POST", "/connection/delete", {})
    connect = {"token": f" {TOKEN} ", "repository": f"https://github.com/{REPO}.git"}
    issues.github.headers = {"GitHub-Authentication-Token-Expiration": "2027-06-30 10:00:00 UTC"}
    assert await issues.call("PUT", "/connection", connect) == (200, {"warning": None})
    _, overview = await issues.call("GET", "/overview")
    assert overview["connection"] == {
        "token": True, "repository": REPO, "private": False, "expires": "2027-06-30", "checked": True}
    assert TOKEN not in json.dumps([overview, await issues.call("GET", "/settings")])

    # A wrong one does not replace the one that works.
    status, body = await issues.call("PUT", "/connection", {"repository": "octocat/nope"})
    assert status == 502 and "does not show octocat/nope" in body["message"]
    assert (await issues.call("GET", "/overview"))[1]["connection"]["repository"] == REPO
    for bad in ({"repository": ""}, {"repository": "nope"}, {"repository": "a/.."}, {"repository": 1},
                {"repository": "a/b?c"}, {"token": "a b", "repository": REPO}, {"token": 5, "repository": REPO},
                {"token": "ä", "repository": REPO}, {"token": "a\nb", "repository": REPO}):
        assert (await issues.call("PUT", "/connection", bad))[0] == 400
    issues.github.broken = TimeoutError()
    status, body = await issues.call("PUT", "/connection", connect)
    assert status == 200 and "could not be checked" in body["warning"]


async def test_archived_repository(issues):
    issues.github.repositories[REPO] = {"archived": True}
    await issues.service.check()
    assert "archived" in (await issues.call("GET", "/overview"))[1]["notices"][0]


async def test_real_requests(issues, monkeypatch, caplog):
    """The part that the other tests replace, against a server on this computer."""
    seen = []

    async def answer(request):
        seen.append((request.method, request.path, dict(request.headers), await request.text()))
        if request.method == "POST":
            return aioweb.json_response({"number": 7, "labels": []}, status=201)
        return aioweb.Response(status=302, headers={"Location": "/elsewhere"})

    app = aioweb.Application()
    app.router.add_route("*", "/{tail:.*}", answer)
    async with TestServer(app) as server:
        import importlib
        module = importlib.import_module(type(issues.service).__module__.replace(".service", ".github"))
        monkeypatch.setattr(module, "API", str(server.make_url("")).rstrip("/"))
        github = module.GitHub()
        assert (await github.create(TOKEN, REPO, "Ä", "b", ["bug"]))["number"] == 7
        with pytest.raises(module.GitHubError, match="renamed"):
            await github.repository(TOKEN, REPO)
        await github.close()
        with pytest.raises(module.GitHubError, match="restarting"):
            await github.repository(TOKEN, REPO)
    assert len(seen) == 2       # The redirect was not followed.
    method, path, headers, body = seen[0]
    assert (method, path) == ("POST", f"/repos/{REPO}/issues")
    assert json.loads(body) == {"title": "Ä", "body": "b", "labels": ["bug"]}
    assert headers["Authorization"] == f"Bearer {TOKEN}" and headers["X-GitHub-Api-Version"] and headers["User-Agent"]
    github = module.GitHub()
    with pytest.raises(module.GitHubError, match="could not be reached") as caught:
        await github.repository(TOKEN, REPO)
    await github.close()
    assert TOKEN not in str(caught.value) + caplog.text


# ---------------------------------------------------------------------- page

def kind(**values):
    return {"name": "Question", "emoji": "❓", "repository": "", "labels": [" help "], "questions": [
        {"label": "What?", "hint": "", "long": True, "required": True}], **values}


async def test_forms_and_panel(issues):
    channel = str(issues.feedback.id)
    assert (await issues.call("POST", "/panel", {
        "channel_id": channel, "title": "Hi", "text": "There", "style": "each"}))[0] == 200
    assert issues.feedback.messages[0].buttons == ["Bug report", "Feature request"]
    status, saved = await issues.call("POST", "/kinds/save", {"id": None, "kind": kind(repository="other/repo")})
    assert status == 200 and "does not work yet" in saved["warning"]
    assert issues.feedback.messages[0].buttons == ["Bug report", "Feature request", "Question"]
    assert (await issues.command("issue new", issues.robin, kind=saved["id"])).modal.title == "Question"

    assert "posted" in (await issues.command("issue-panel", issues.admin)).last
    (message,) = issues.feedback.messages
    assert message.embed.title == "Hi" and len(message.buttons) == 3
    assert "Manage Server" in (await issues.command("issue-panel", issues.robin)).last

    assert await issues.registry.reload("githubissues")
    await issues.prepare()
    for number in ("1", "2"):
        assert (await issues.call("POST", "/kinds/delete", {"id": number}))[0] == 200
    assert (await issues.call("POST", "/kinds/delete", {"id": saved["id"]}))[0] == 400
    assert message.buttons == ["Question"]
    assert (await issues.call("POST", "/panel/delete", {}))[0] == 200 and issues.feedback.messages == []


async def test_a_form_can_have_its_own_repository(issues):
    issues.github.repositories["octocat/website"] = {}
    await issues.call("POST", "/kinds/save", {"id": None, "kind": kind(repository="octocat/website")})
    await issues.report(issues.alex, kind="question")
    assert issues.github.issues[0]["repository"] == "octocat/website"
    assert issues.github.issues[0]["labels"] == [{"name": "help"}]


async def test_bad_forms(issues):
    question = {"label": "What?", "hint": "", "long": True, "required": True}
    for bad in (None, [], {}, kind(name=""), kind(name="x" * 41), kind(name="bug REPORT"), kind(name="\ud800"),
                kind(emoji="x"), kind(emoji=["x"]), kind(repository="x"), kind(labels="bug"), kind(labels=[1]),
                kind(labels=["x"] * 11), kind(labels=["x" * 51]), kind(questions=[]), kind(questions=[question] * 5),
                kind(questions=[1]), kind(questions=[{**question, "long": 1}]),
                kind(questions=[{**question, "label": "x" * 46}])):
        assert (await issues.call("POST", "/kinds/save", {"id": None, "kind": bad}))[0] == 400, bad
    for bad in (1, True, "x", "-1", "9" * 19, {}):
        assert (await issues.call("POST", "/kinds/save", {"id": bad, "kind": kind()}))[0] == 400
    assert (await issues.call("POST", "/kinds/save", {"id": "99", "kind": kind()}))[0] == 404
    for number in range(8):
        assert (await issues.call("POST", "/kinds/save", {"id": None, "kind": kind(name=f"Kind {number}")}))[0] == 200
    assert (await issues.call("POST", "/kinds/save", {"id": None, "kind": kind()}))[0] == 400
    for bad in ({}, {"channel_id": "1", "title": "x"}, {"channel_id": str(issues.log.id)},
                {"channel_id": str(issues.log.id), "title": "x" * 201},
                {"channel_id": str(issues.log.id), "title": "x", "text": 1},
                {"channel_id": str(issues.log.id), "title": "x", "style": "two"},
                {"channel_id": str(issues.log.id), "title": "x", "button": " "},
                {"channel_id": str(issues.log.id), "title": "x", "button": "x" * 61}):
        assert (await issues.call("POST", "/panel", bad))[0] == 400, bad


async def test_list_of_reports(issues):
    await issues.set(daily_limit=50)
    for number in range(25):
        await issues.report(None, f"Report {number}")
    _, first = await issues.call("GET", "/reports?filter=waiting")
    assert len(first["reports"]) == 20 and first["more"]
    assert first["reports"][0]["title"] == "Report 24" and first["reports"][0]["from"] == "Robin"
    _, rest = await issues.call("GET", f"/reports?filter=waiting&before={first['reports'][-1]['id']}")
    assert len(rest["reports"]) == 5 and not rest["more"]
    assert (await issues.call("GET", "/reports?filter=nope"))[0] == 400
    assert (await issues.call("GET", "/reports?before=x"))[0] == 400
    newest = first["reports"][0]["id"]
    assert (await issues.call("POST", "/reports/reject", {"id": newest, "reason": "No"}))[0] == 200
    assert (await issues.newest())["decided_by"] == "Dashboard"
    assert (await issues.call("POST", "/reports/delete", {"id": first["reports"][1]["id"]}))[0] == 200
    assert len(issues.review.messages) == 24
    for path in ("accept", "reject", "retry", "delete"):
        assert (await issues.call("POST", f"/reports/{path}", {"id": "999"}))[0] == 404
        assert (await issues.call("POST", f"/reports/{path}", {"id": 1}))[0] == 400
        assert (await issues.call("POST", f"/reports/{path}", data=b"{"))[0] == 400


async def test_labels(issues):
    status, body = await issues.call("GET", "/labels")
    assert (status, body) == (200, {"repository": REPO, "labels": [{"name": "bug", "colour": "#d73a4a"}]})
    assert (await issues.call("GET", "/labels?repository=octocat%2Fnope%2Ejs"))[0] == 502


async def test_before_the_bot_is_connected(issues):
    issues.bot.online.clear()
    status, overview = await issues.call("GET", "/overview")
    assert status == 200 and not overview["connected"] and overview["channels"] == []
    assert (await issues.call("POST", "/panel", {"channel_id": "1", "title": "x"}))[0] == 503
    assert (await issues.call("GET", "/reports"))[0] == 200


async def test_reload_while_github_does_not_answer(issues):
    """The request is cut off, and the report is still there afterwards."""
    started = asyncio.Event()

    async def hang(*_):
        started.set()
        await asyncio.sleep(0.2)
        raise TimeoutError

    issues.service.github._send = hang
    form = (await issues.command("issue new", issues.alex, kind="Bug report")).modal
    sending = asyncio.create_task(issues.fill(form, issues.alex))
    await started.wait()
    assert await issues.registry.reload("githubissues")
    await sending
    await issues.prepare()
    await issues.service.retry()
    assert (await issues.newest())["status"] == "open" and len(issues.github.issues) == 1


# ------------------------------------------------------------- other plugins

async def test_other_plugins_hand_over_what_they_approved(issues):
    assert await issues.service.offer() == {
        "ready": True, "repository": REPO, "forms": ["Bug report", "Feature request"]}
    idea = {"user_id": issues.robin.id, "name": "Robin", "source": "https://discord.com/channels/1/2/3", "who": "Alex"}
    reports = await asyncio.gather(*(
        issues.service.hand_over("other:1", "feature REQUEST", "Dark mode", "Please, @torvalds", **idea)
        for _ in range(3)))
    (issue,) = issues.github.issues
    assert {report["number"] for report in reports} == {1} and issue["labels"] == [{"name": "enhancement"}]
    assert idea["source"] in issue["body"] and "@torvalds" not in issue["body"] and "Robin" not in issue["body"]
    issues.github.change(1, state="closed", state_reason="completed")
    await issues.service.sync()
    assert (await issues.service.handed_over("other:1"))["outcome"] == "completed"
    assert issues.robin.inbox == [] and await issues.service.handed_over("other:2") is None


async def test_handing_over_needs_a_form_and_a_repository(issues):
    with pytest.raises(Exception, match="no form called Nope"):
        await issues.service.hand_over("other:1", "Nope", "A", "B", user_id=1)
    await issues.set(github_token="")
    with pytest.raises(Exception, match="not connected"):
        await issues.service.hand_over("other:1", "Bug report", "A", "B", user_id=1)
    assert await issues.service.handed_over("other:1") is None


async def test_upgrades_a_database_from_before_other_plugins(issues):
    await issues.report()
    db = issues.store.db
    await db.executescript("DROP INDEX reports_by_origin; ALTER TABLE reports DROP COLUMN origin; "
                           "PRAGMA user_version = 1;")
    assert await issues.registry.reload("githubissues"), issues.registry.errors
    assert (await issues.newest())["origin"] == "" and (await issues.newest())["title"] == "It crashes"
