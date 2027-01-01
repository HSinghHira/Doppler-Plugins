import asyncio
import time
from datetime import timedelta

import discord
import fakes
import pytest
from conftest import ROOT

from dopplerbot.plugins import endpoints


class Member(fakes.Member):
    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.inbox, self.closed = [], False
        self.guild.members.append(self)

    async def send(self, content, *, allowed_mentions):
        if self.closed:
            raise fakes.forbidden()
        self.inbox.append(content)


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http = doppler, http
        self.bot, self.guild, self.registry = doppler.bot, doppler.guild, doppler.registry
        self.guild.name = "Testers"
        self.guild.me.guild_permissions = discord.Permissions(manage_roles=True)
        self.guild.me.roles = [self.guild.role("Doppler", position=50)]
        self.lobby, self.review = self.guild.channel("lobby"), self.guild.channel("review")
        self.review.deny(self.guild.default_role, "view_channel")
        self.staff_role = self.guild.role("Staff", position=5)
        self.mod_role = self.guild.role("Moderator", position=4,
                                        permissions=discord.Permissions(kick_members=True).value)
        self.robin = Member(self.guild, "Robin", joined_days=100)
        self.admin = Member(self.guild, "Sam", admin=True)
        self.alex = Member(self.guild, "Alex", roles=[self.staff_role])
        self.alex.guild_permissions = discord.Permissions(kick_members=True)

    plugin = property(lambda self: self.registry.loaded["applications"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)

    async def prepare(self):
        """Without the background work, which tests start themselves."""
        self.service._task.cancel()
        await asyncio.gather(self.service._task, return_exceptions=True)
        return self

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    async def configure(self):
        await self.set(review_channel_id=self.review.id, staff_role_id=self.staff_role.id)
        await self.service.change_position(1, open=True, roles=[self.mod_role.id])
        return self

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/applications{path}", **options) as response:
            return response.status, await response.json()

    async def command(self, name, user, **arguments):
        cog = self.bot.get_cog("ApplicationsCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(user, self.lobby)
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

    async def send(self, form, user):
        form.to_dict()      # What Discord would get.
        interaction = fakes.Interaction(user, self.lobby)
        try:
            await form.on_submit(interaction)
        except Exception as error:
            await form.on_error(interaction, error)
        return interaction

    async def fill(self, form, user, text="Because."):
        for box in form.boxes:
            if isinstance(box, discord.ui.Select):
                box._values = ["1"]
            else:
                box._value = text
        return await self.send(form, user)

    async def apply(self, user=None, text="Because.", position="Moderator"):
        """Through both parts of the form."""
        user = user or self.robin
        opened = await self.command("apply", user, position=position)
        assert opened.modal, opened.last
        answer = await self.fill(opened.modal, user, text)
        while answer.view:
            pressed = fakes.Interaction(user, self.lobby)
            await answer.view.children[0].callback(pressed)
            answer = await self.fill(pressed.modal, user, text)
        return answer

    async def decide(self, action, application_id, user, note=""):
        pressed = await self.press(f"applications:{action}:{application_id}", user)
        if pressed.modal is None:
            return pressed
        pressed.modal.note._value = note
        return await self.send(pressed.modal, user)

    async def newest(self):
        return (await self.store.page(("waiting", "accepted", "rejected", "withdrawn", "left"), 2**62, 1))[0]


@pytest.fixture
async def team(doppler, http):
    doppler.install(ROOT / "applications")
    assert await doppler.registry.load("applications"), doppler.registry.errors
    return await (await Harness(doppler, http).prepare()).configure()


def sample(**values):
    return {"name": "Builder", "emoji": "", "description": "", "open": True, "roles": [], "min_days": 0,
            "accepted": "", "questions": [{"label": "Why?", "hint": "", "kind": "long", "required": True}], **values}


# ------------------------------------------------------------------- loading

async def test_loads_again_and_cleans_up(team):
    for _ in range(2):
        assert {command.name for command in team.bot.tree.get_commands()} == {
            "apply", "application", "application-admin"}
        assert await team.registry.unload("applications")
        assert team.bot.tree.get_commands() == [] and endpoints.declared() == []
        assert not team.bot.extra_events.get("on_interaction")
        assert await team.registry.load("applications")
    assert [position["name"] for position in team.service.positions.values()] == ["Moderator", "Helper"]


async def test_a_failed_start_leaves_nothing_behind(team):
    await team.registry.unload("applications")

    @discord.app_commands.command(name="application-admin", description="Somebody else's")
    async def taken(interaction: discord.Interaction):
        pass

    team.bot.tree.add_command(taken)
    assert not await team.registry.load("applications")
    assert [command.name for command in team.bot.tree.get_commands()] == ["application-admin"]
    assert endpoints.declared() == []
    assert not team.bot.extra_events.get("on_interaction") and not team.bot.extra_events.get("on_member_remove")
    team.bot.tree.remove_command("application-admin")
    assert await team.registry.load("applications")


async def test_works_without_trust(team):
    team.doppler.set_trusted(False)
    assert await team.registry.reload("applications")
    await team.prepare()
    assert endpoints.declared() == []
    (entry,) = await team.registry.describe()
    assert "review_channel_id" in {field["key"] for field in entry["settings_schema"]}
    await team.apply()
    assert len(team.review.messages) == 1
    # Without a page and a channel, nobody would ever see an application.
    await team.set(review_channel_id=0)
    assert "not set up" in (await team.command("apply", team.alex, position="Moderator")).last


async def test_newer_database_is_left_alone(team):
    await team.plugin.ctx.db.execute("PRAGMA user_version = 99")
    assert not await team.registry.reload("applications")
    assert "newer version" in team.registry.errors["applications"]


async def test_examples_do_not_come_back(team):
    for number in (1, 2):
        await team.service.delete_position(number)
    assert await team.registry.reload("applications")
    await team.prepare()
    assert team.service.positions == {}


async def test_open_forms_stop_with_the_plugin(team):
    await team.service.change_position(2, open=True)
    form = (await team.command("apply", team.robin, position="2")).modal
    await team.registry.unload("applications")
    assert form.is_finished() and "restarting" in (await team.fill(form, team.robin)).last


# ------------------------------------------------------------------ applying

async def test_from_the_form_to_the_role(team):
    opened = await team.command("apply", team.robin)       # Only one is open, so there is nothing to choose.
    assert opened.modal.title == "Moderator (1/2)" and len(opened.modal.boxes) == 5
    between = await team.fill(opened.modal, team.robin)
    assert "2 more questions" in between.last and await team.store.counts() == {}

    assert "Thank you" in (await team.apply()).last
    (message,) = team.review.messages
    assert message.buttons == ["Accept", "Reject"] and message.content == f"<@&{team.staff_role.id}>"
    assert message.allowed_mentions.roles[0].id == team.staff_role.id and message.allowed_mentions.users is False
    assert "**How old are you?**\n> 16 or 17" in message.embed.description
    application = await team.newest()
    assert len(application["answers"]) == 7

    await team.service.change_position(1, accepted="See #staff.")
    answer = await team.decide("accept", application["id"], team.alex, "Welcome!")
    assert answer.last == "✅ Accepted."
    assert team.mod_role in team.robin.roles
    assert team.robin.inbox == [
        "🎉 Your application as **Moderator** on Testers was accepted!\n\nSee #staff.\n\nWelcome!"]
    assert message.buttons == [] and "Accepted by Alex" in message.embed.fields[3].value
    assert "not waiting any more: Accepted" in (await team.decide("reject", application["id"], team.alex)).last


async def test_rejecting_and_applying_again(team):
    await team.apply()
    application = await team.newest()
    assert (await team.decide("reject", application["id"], team.alex, "Try later.")).last == "✅ Rejected."
    assert team.robin.inbox == ["Your application as **Moderator** on Testers was not accepted this time."
                                "\n\nTry later."]
    assert team.mod_role not in team.robin.roles
    assert "Try later." in (await team.command("application mine", team.robin)).last
    assert "again <t:" in (await team.command("apply", team.robin, position="1")).last
    await team.store.change(application["id"], decided_at=int(time.time()) - 31 * 86400)
    assert (await team.command("apply", team.robin, position="1")).modal


async def test_who_may_apply(team):
    async def told(**arguments):
        return (await team.command("apply", team.robin, **arguments)).last

    assert "closed" in await told(position="Helper") and "no such position" in await told(position="King")
    team.robin.joined_at = discord.utils.utcnow() - timedelta(days=13)
    assert "14 days" in await told()
    team.robin.joined_at -= timedelta(days=2)
    team.robin.pending = True
    assert "rules" in await told()
    team.robin.pending = False
    await team.set(needed_role_id=team.staff_role.id)
    assert "role that is needed" in await told()
    await team.set(needed_role_id=0)
    team.robin.roles.append(team.mod_role)
    assert "already have" in await told()
    team.robin.roles.remove(team.mod_role)
    await team.apply()
    assert "still waiting" in await told()
    await team.service.change_position(1, open=False)
    assert "closed" in await told()


async def test_choosing_between_open_positions(team):
    await team.service.change_position(2, open=True)
    offered = await team.command("apply", team.robin)
    assert [item.custom_id for item in offered.view.children] == ["applications:apply:1", "applications:apply:2"]
    assert (await team.press("applications:apply:2", team.robin)).modal.title == "Helper"


async def test_two_forms_at_once_are_one_application(team):
    forms = [(await team.command("apply", team.robin)).modal for _ in range(2)]
    for form in forms:
        form.position["questions"] = form.position["questions"][:5]
    answers = await asyncio.gather(*(team.fill(form, team.robin) for form in forms))
    assert sorted("Thank you" in answer.last for answer in answers) == [False, True]
    assert len(team.review.messages) == 1


async def test_a_limit_for_sending_again_and_again(team):
    for _ in range(5):
        await team.apply()
        told = await team.command("application withdraw", team.robin, application=str((await team.newest())["id"]))
        assert "withdrawn" in told.last
    assert "5 applications" in (await team.command("apply", team.robin)).last
    assert all(message.buttons == [] for message in team.review.messages)


async def test_withdrawing_only_your_own(team):
    await team.apply()
    number = str((await team.newest())["id"])
    for bad in (number, "x", "9" * 30):
        assert "❌" in (await team.command("application withdraw", team.alex, application=bad)).last
    assert (await team.newest())["status"] == "waiting"


async def test_spaces_are_no_answer(team):
    form = (await team.command("apply", team.robin)).modal
    assert "has no answer" in (await team.fill(form, team.robin, "   ")).last


async def test_closed_while_writing(team):
    form = (await team.command("apply", team.robin)).modal
    between = await team.fill(form, team.robin)
    await team.service.change_position(1, open=False)
    pressed = fakes.Interaction(team.robin, team.lobby)
    await between.view.children[0].callback(pressed)
    assert "closed" in (await team.fill(pressed.modal, team.robin)).last


# ------------------------------------------------------------------ deciding

async def test_who_may_decide(team):
    await team.apply()
    number = (await team.newest())["id"]
    assert "Only staff" in (await team.decide("accept", number, team.robin)).last
    assert "Only staff" in (await team.press(f"applications:read:{number}", team.robin)).last
    team.robin.roles.append(team.staff_role)
    assert "your own" in (await team.decide("accept", number, team.robin)).last
    team.robin.roles.remove(team.staff_role)
    # Nobody hands out more than they have themselves.
    team.alex.guild_permissions = discord.Permissions.none()
    assert "do not have yourself: Kick Members" in (await team.decide("accept", number, team.alex)).last
    assert (await team.newest())["status"] == "waiting" and team.mod_role not in team.robin.roles
    assert "Accepted" in (await team.decide("accept", number, team.admin)).last


async def test_staff_role_lost_while_the_form_is_open(team):
    await team.apply()
    form = (await team.press(f"applications:accept:{(await team.newest())['id']}", team.alex)).modal
    team.alex.roles.clear()
    assert "Only staff" in (await team.send(form, team.alex)).last


async def test_roles_that_cannot_be_given_leave_it_waiting(team):
    await team.apply()
    number = (await team.newest())["id"]
    team.mod_role.position = 60
    assert "Move the bot's own role" in (await team.decide("accept", number, team.admin)).last
    team.mod_role.position = 4
    team.mod_role._permissions = discord.Permissions(administrator=True).value
    assert "has Administrator" in (await team.decide("accept", number, team.admin)).last
    team.mod_role._permissions = 0
    team.robin.role_error = fakes.forbidden()
    assert "still waiting" in (await team.decide("accept", number, team.admin)).last
    team.guild.me.guild_permissions = discord.Permissions.none()
    assert "Manage Roles" in (await team.decide("accept", number, team.admin)).last
    assert (await team.newest())["status"] == "waiting" and team.robin.inbox == []


async def test_two_people_decide_at_once(team):
    await team.apply()
    number = (await team.newest())["id"]
    results = await asyncio.gather(team.service.accept(number, team.admin), team.service.reject(number, team.alex),
                                   return_exceptions=True)
    assert results[0] is None and "Accepted" in results[1].message
    assert len(team.robin.inbox) == 1


async def test_closed_messages_and_announcement(team):
    team.robin.closed = True
    news = team.guild.channel("news")
    await team.set(announce_channel_id=news.id)
    await team.apply()
    answer = await team.decide("accept", (await team.newest())["id"], team.alex)
    assert "tell them yourself" in answer.last
    (message,) = news.messages
    assert team.robin.mention in message.content and message.allowed_mentions.users == [team.robin]
    await team.set(tell_member=False)
    news.deny(team.guild.me, "send_messages")
    team.robin.roles.clear()
    await team.apply()
    assert "needs Send Messages in #news" in (await team.decide("accept", (await team.newest())["id"], team.alex)).last


async def test_members_who_leave(team):
    await team.apply()
    team.guild.members.remove(team.robin)
    number = (await team.newest())["id"]
    assert "not on the server" in (await team.decide("accept", number, team.alex)).last
    for listener in team.bot.extra_events["on_member_remove"]:
        await listener(team.robin)
    assert (await team.newest())["status"] == "left" and team.review.messages[0].buttons == []

    team.guild.members.append(team.robin)
    await team.apply()
    team.guild.members.remove(team.robin)
    team.guild.chunked = False      # Not everybody is known yet, so nobody is missing.
    await team.service.find_gone()
    assert (await team.newest())["status"] == "waiting"
    team.guild.chunked = True
    await team.service.find_gone()
    assert (await team.newest())["status"] == "left"


async def test_staff_get_what_could_not_be_posted(team):
    team.review.send_error = fakes.forbidden()
    assert "Thank you" in (await team.apply()).last
    await team.service.post_missing()
    team.review.send_error = None
    await asyncio.gather(team.service.post_missing(), team.service.post_missing())
    assert len(team.review.messages) == 1


async def test_answers_are_forgotten(team):
    await team.apply()
    number = (await team.newest())["id"]
    await team.decide("reject", number, team.alex)
    await team.service.forget_answers()
    assert (await team.newest())["answers"]
    await team.store.change(number, decided_at=int(time.time()) - 91 * 86400)
    await team.set(keep_days=0)
    await team.service.forget_answers()
    assert (await team.newest())["answers"]
    await team.set(keep_days=90)
    await team.service.forget_answers()
    assert (await team.newest())["answers"] == [] and "Because" not in team.review.messages[0].embed.description


async def test_addresses_can_be_opened(team):
    await team.apply(text="See https://example.test/my_old_server and ||this||")
    assert "https://example.test/my_old_server and \\|\\|this" in team.review.messages[0].embed.description


async def test_long_and_hostile_answers(team):
    await team.apply(text=("@everyone [x](https://x.test) **" + "*" * 1000)[:1000])
    (message,) = team.review.messages
    assert len(message.embed) <= 6000 and len(message.embed.description) <= 4096
    assert message.buttons == ["Accept", "Reject", "Read everything"]
    assert "> @everyone \\[x](https://x.test)" in message.embed.description
    shown = []
    interaction = fakes.Interaction(team.alex, team.review)

    async def keep(content=None, *, embed, **options):
        shown.append(embed.description)

    interaction.type = discord.InteractionType.component
    interaction.data = {"custom_id": f"applications:read:{(await team.newest())['id']}"}
    interaction.followup.send = keep
    for listener in team.bot.extra_events["on_interaction"]:
        await listener(interaction)
    assert len(shown) > 1 and all(len(text) <= 4096 for text in shown)


# --------------------------------------------------------------------- panel

async def test_the_panel_follows_the_positions(team):
    assert "Manage Server" in (await team.command("application-admin panel", team.robin)).last
    await team.command("application-admin panel", team.admin)
    (message,) = team.lobby.messages
    assert message.buttons == ["Moderator"] and message.embed.fields[0].name == "🛡️ Moderator"
    await team.command("application-admin open", team.admin, position="helper")
    assert message.buttons == ["Moderator", "Helper"]
    for name in ("1", "2"):
        await team.command("application-admin close", team.admin, position=name)
    assert message.buttons == ["Applications are closed"]
    await team.command("application-admin panel", team.admin)
    assert len(team.lobby.messages) == 1 and message not in team.lobby.messages
    team.lobby.messages.clear()     # Somebody deleted it.
    await team.command("application-admin open", team.admin, position="1")
    assert not (await team.service.overview())["panel"]["posted"]


async def test_admin_commands(team):
    boss = team.guild.role("Boss", permissions=discord.Permissions(administrator=True).value)
    assert "Administrator" in (await team.command("application-admin role", team.admin, position="2", role=boss)).last
    told = await team.command("application-admin role", team.admin, position="2", role=team.staff_role)
    assert told.last.startswith("✅") and team.service.positions[2]["roles"] == [team.staff_role.id]
    status = (await team.command("application-admin status", team.admin)).last
    assert "Helper**: closed" in status and "⚠️" not in status
    await team.command("application-admin role", team.admin, position="2")
    await team.command("application-admin open", team.admin, position="2")
    assert "Helper: no role is chosen" in (await team.command("application-admin status", team.admin)).last


async def test_notices(team):
    assert await team.service.notices() == []
    team.review.denied.clear()
    team.staff_role.mentionable = False
    team.registry.manifests["verifier"] = object()
    try:
        text = "\n".join(await team.service.notices())
    finally:
        del team.registry.manifests["verifier"]
    assert "Everybody can see #review" in text and "@Staff is not notified" in text and "Verifier" in text
    await team.set(review_channel_id=5, staff_role_id=6)
    text = "\n".join(await team.service.notices())
    assert "no longer exists" in text and "role that decides" in text


# ---------------------------------------------------------------------- page

async def test_deciding_on_the_page(team):
    await team.apply()
    _, listed = await team.call("GET", "/applications?filter=waiting")
    (entry,) = listed["applications"]
    assert entry["name"] == "Robin" and entry["user_id"] == str(team.robin.id) and entry["position_id"] == "1"
    assert entry["answers"][0] == {"question": "How old are you?", "answer": "16 or 17"}
    answer = await team.call("POST", "/applications/accept", {"id": entry["id"], "note": "Hi"})
    assert answer == (200, {"warning": None})
    assert (await team.call("POST", "/applications/reject", {"id": entry["id"]}))[0] == 409
    _, overview = await team.call("GET", "/overview")
    assert overview["counts"]["accepted"] == 1 and overview["positions"][0]["roles"] == [str(team.mod_role.id)]
    assert (await team.newest())["decided_by"] == "Dashboard"
    assert (await team.call("POST", "/applications/delete", {"id": entry["id"]}))[0] == 200
    assert team.review.messages == [] and (await team.call("GET", "/applications"))[1]["applications"] == []


async def test_pages_of_applications(team):
    for number in range(25):
        await team.store.add(1, "Moderator", number, f"Member {number}", [("Why?", "")])
    _, first = await team.call("GET", "/applications")
    _, second = await team.call("GET", f"/applications?before={first['applications'][-1]['id']}")
    assert (len(first["applications"]), first["more"], len(second["applications"]), second["more"]) == (
        20, True, 5, False)
    for bad in ("?filter=x", "?before=x", "?before=" + "9" * 30):
        assert (await team.call("GET", f"/applications{bad}"))[0] == 400


async def test_saving_positions(team):
    status, saved = await team.call("POST", "/positions/save", {"id": None, "position": sample(
        name=" Map  builder ", roles=[str(team.staff_role.id)] * 2,
        questions=[{"label": "Which?", "kind": "choice", "required": False, "options": ["A", "B"]}])})
    assert status == 200
    position = team.service.positions[int(saved["id"])]
    assert position["name"] == "Map builder" and position["roles"] == [team.staff_role.id]
    form = (await team.command("apply", team.robin, position="map builder")).modal
    assert "Thank you" in (await team.send(form, team.robin)).last      # The only question is optional.
    assert (await team.newest())["answers"] == [["Which?", ""]]
    assert (await team.call("POST", "/positions/delete", {"id": saved["id"]}))[0] == 409
    await team.service.reject((await team.newest())["id"])
    assert (await team.call("POST", "/positions/delete", {"id": saved["id"]}))[0] == 200
    assert (await team.call("POST", "/positions/delete", {"id": saved["id"]}))[0] == 404


async def test_bad_input(team):
    managed = team.guild.role("Bot")
    managed.managed = True
    ask = sample()["questions"][0]
    for bad in (None, sample(name=""), sample(name="x" * 41), sample(name="moderator"), sample(emoji="x"),
                sample(open=1), sample(min_days=True), sample(min_days=-1), sample(min_days="1"), sample(questions=[]),
                sample(questions=[ask] * 11), sample(questions=[{**ask, "kind": "x"}]),
                sample(questions=[{**ask, "kind": "choice", "options": ["A"]}]),
                sample(questions=[{**ask, "kind": "choice", "options": ["A", "A"]}]), sample(questions=["x"]),
                sample(roles=[team.staff_role.id]), sample(roles=["1", "2", "3", "4"]), sample(roles=[str(managed.id)]),
                sample(roles=[str(team.guild.id)]), sample(accepted="x" * 1001), sample(description="\ud800")):
        status, body = await team.call("POST", "/positions/save", {"id": None, "position": bad})
        assert status in (400, 409) and body["message"], bad
    assert (await team.call("POST", "/positions/save", {"id": None, "position": sample(roles=["5"])}))[0] == 404
    assert len(team.service.positions) == 2
    for bad in (5, True, "x", "", None, "9" * 30):
        assert (await team.call("POST", "/applications/accept", {"id": bad}))[0] == 400
    await team.apply()
    for bad in (5, None, "x" * 501):
        assert (await team.call("POST", "/applications/accept", {"id": "1", "note": bad}))[0] == 400
    assert (await team.call("POST", "/panel", {"channel_id": ""}))[0] == 400
    assert (await team.call("POST", "/panel", {"channel_id": "5", "title": "x"}))[0] == 400
    assert (await team.call("POST", "/panel", {"channel_id": str(team.lobby.id)}))[0] == 400
    assert (await team.call("POST", "/positions/save", data=b"{"))[0] == 400
    assert (await team.call("POST", "/positions/save", data=b"x" * 200_000))[0] == 413


async def test_no_more_than_ten_positions(team):
    for number in range(8):
        body = {"id": None, "position": sample(name=f"P{number}")}
        assert (await team.call("POST", "/positions/save", body))[0] == 200
    assert (await team.call("POST", "/positions/save", {"id": None, "position": sample()}))[0] == 400


async def test_the_page_replaces_the_form(team):
    (entry,) = await team.registry.describe()
    assert entry["settings_schema"] == []
    status, settings = await team.call("PUT", "/settings", {"values": {"wait_days": 3}})
    assert status == 200 and [field["key"] for field in settings["fields"]] == [
        s.key for s in team.plugin.SETTINGS if s.key != "auto_setup"]
    assert team.service._wake.is_set()


async def test_not_connected_yet(team):
    await team.apply()
    team.bot.online.clear()
    status, body = await team.call("GET", "/overview")
    assert status == 200 and body["connected"] is False and body["roles"] == [] and len(body["positions"]) == 2
    assert (await team.call("POST", "/applications/accept", {"id": "1"}))[0] == 503
    assert (await team.call("POST", "/panel", {"channel_id": str(team.lobby.id), "title": "x"}))[0] == 503


async def test_background_work_runs(team):
    team.review.send_error = fakes.forbidden()
    await team.apply()
    team.review.send_error = None
    team.service.begin()
    for _ in range(100):
        await asyncio.sleep(0.01)
        if team.review.messages:
            break
    assert len(team.review.messages) == 1
