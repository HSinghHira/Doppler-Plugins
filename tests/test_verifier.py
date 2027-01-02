import asyncio
import copy
import sqlite3
import time

import fakes
import pytest
from conftest import ROOT

from dopplerbot.plugins import endpoints


def view_store(bot):
    return bot._connection._view_store


async def finish_backfill(verifier):
    await asyncio.wait_for(verifier.service._backfill, 5)
    return verifier.service.backfill


async def backdate(verifier, member, hours):
    """Pretend that the plugin was installed, and the member joined, this long ago."""
    at = int(time.time()) - hours * 3600
    await verifier.plugin.ctx.db.execute("UPDATE members SET joined_at = ? WHERE user_id = ?", (at, member.id))
    verifier.service.installed_at = min(verifier.service.installed_at, at - 3600)


# ------------------------------------------------------------------ lifecycle

async def test_reloading_leaves_nothing_behind(verifier):
    bot = verifier.bot
    member = await verifier.join(age_days=1)
    await verifier.solve(member)
    for _ in range(2):
        old_task = verifier.plugin._housekeeping
        assert await verifier.registry.reload("verifier"), verifier.registry.errors
        assert old_task.done()
        assert sorted(command.name for command in bot.tree.get_commands()) == ["verify-member", "verify-panel"]
        assert len(bot.extra_events["on_member_join"]) == 1
        assert len(view_store(bot).persistent_views) == 2
        assert len(endpoints.declared()) == 20
    assert set(view_store(bot)._views) == {None}

    # Buttons on messages from before the reload still work.
    assert "is verified" in (await verifier.review("approve", verifier.staff)).last
    await verifier.registry.unload("verifier")
    assert bot.tree.get_commands() == [] and view_store(bot).persistent_views == []
    assert not bot.extra_events.get("on_member_join")


async def test_setup_does_not_wait_for_login(doppler):
    doppler.bot.online.clear()
    doppler.install(ROOT / "verifier")
    assert await asyncio.wait_for(doppler.registry.load("verifier"), 5)


async def test_untrusted_source_keeps_discord_features(doppler, http, caplog):
    harness = fakes.VerifierHarness(doppler, http)
    doppler.install(ROOT / "verifier")
    doppler.set_trusted(False)
    assert await doppler.registry.load("verifier")
    assert endpoints.declared() == []
    assert len([r for r in caplog.records if "not trusted" in r.message]) == 1
    await harness.prepare()
    member = await harness.join()
    assert "Welcome" in (await harness.solve(member)).last


async def test_failed_setup_cleans_up(doppler, monkeypatch):
    doppler.install(ROOT / "verifier")
    real, calls = endpoints.register, []

    def fail_late(*args):
        calls.append(args)
        if len(calls) == 3:
            raise RuntimeError("boom")
        return real(*args)

    monkeypatch.setattr(endpoints, "register", fail_late)
    assert not await doppler.registry.load("verifier")
    assert endpoints.declared() == [] and doppler.bot.tree.get_commands() == []
    monkeypatch.setattr(endpoints, "register", real)
    assert await doppler.registry.load("verifier"), doppler.registry.errors


async def test_unload_stops_challenges_and_refuses_late_work(verifier):
    member = await verifier.join()
    challenge = (await verifier.start(member)).view
    service, cog = verifier.service, verifier.bot.get_cog("VerifierCog")
    await verifier.registry.unload("verifier")
    assert challenge.is_finished()
    with pytest.raises(Exception, match="restarting"):
        await service.answer(member, True)
    await cog.on_member_join(member)  # Must stay quiet.


async def test_failed_upgrade_changes_nothing(verifier, monkeypatch):
    member = await verifier.join()
    module = __import__(type(verifier.store).__module__, fromlist=["MIGRATIONS"])
    db = verifier.plugin.ctx.db
    first = module.MIGRATIONS
    monkeypatch.setattr(module, "MIGRATIONS", (*first, "ALTER TABLE members ADD COLUMN extra TEXT; SELECT nope;"))
    with pytest.raises(sqlite3.OperationalError):
        await verifier.store.migrate()
    assert await db.fetchone("PRAGMA user_version") == (len(first),)
    monkeypatch.setattr(module, "MIGRATIONS", (*first, "ALTER TABLE members ADD COLUMN extra TEXT;"))
    await verifier.store.migrate()
    assert await db.fetchone("PRAGMA user_version") == (len(first) + 1,)
    assert await verifier.status(member) == "waiting"


# ------------------------------------------------------------------ verifying

async def test_member_passes_the_challenge(verifier):
    member = await verifier.join()
    assert await verifier.status(member) == "waiting"
    assert "Welcome" in (await verifier.solve(member)).last
    assert verifier.role in member.roles and await verifier.status(member) == "verified"
    assert "already verified" in (await verifier.start(member)).last
    assert verifier.reviews.messages == []


async def test_mistakes_show_only_at_the_end_and_lead_to_staff(verifier):
    member = await verifier.join()
    view = (await verifier.start(member)).view
    wrong = next(item for item in view.children if item.choice != view.challenge.answer[0])
    first = fakes.Interaction(member, verifier.verify)
    await verifier._run(view, wrong, first)
    assert "Pressed 1 of 3" in first.last

    assert "2 tries left" in (await verifier.solve(member, right=False)).last
    assert view.is_finished()  # A new challenge replaces the old one.
    assert "1 try left" in (await verifier.solve(member, right=False)).last
    assert "Staff" in (await verifier.solve(member, right=False)).last
    assert await verifier.status(member) == "held" and await verifier.reasons(member) == ["failed"]
    assert "Staff still have" in (await verifier.start(member)).last
    assert verifier.role not in member.roles


async def test_extra_presses_are_ignored(verifier):
    member = await verifier.join()
    view = (await verifier.start(member)).view
    items = [next(i for i in view.children if i.choice == emoji) for emoji in view.challenge.answer]
    answers = [fakes.Interaction(member, verifier.verify) for _ in range(4)]
    await asyncio.gather(*(
        verifier._run(view, item, answer) for item, answer in zip([*items, items[0]], answers, strict=True)
    ))
    assert "Welcome" in answers[2].last and answers[3].last is None


async def test_expired_challenge_says_so(verifier):
    started = await verifier.start(await verifier.join())
    await started.view.on_timeout()
    assert "expired" in started.last


async def test_one_press_mode(verifier):
    await verifier.set(check="button")
    member = await verifier.join()
    assert "Welcome" in (await verifier.start(member)).last


@pytest.mark.parametrize(("change", "settings", "reason"), [
    ({"age_days": 2}, {}, "new_account"),
    ({"age_days": 2}, {"min_account_days": 0}, None),
    ({"spammer": True}, {}, "spam"),
    ({"avatar": None}, {}, None),
    ({"avatar": None}, {"hold_without_avatar": True}, "no_avatar"),
])
async def test_suspicious_accounts_are_held(verifier, change, settings, reason):
    await verifier.set(**settings)
    member = await verifier.join(age_days=change.get("age_days", 400))
    member.avatar = change.get("avatar", "a picture")
    member.public_flags.spammer = change.get("spammer", False)
    await verifier.solve(member)
    assert await verifier.status(member) == ("held" if reason else "verified")
    assert await verifier.reasons(member) == ([reason] if reason else [])


async def test_pending_member_has_to_accept_the_rules(verifier):
    member = await verifier.join()
    member.pending = True
    assert "Accept the server's rules" in (await verifier.start(member)).last


async def test_join_rush_holds_everyone_in_it(verifier):
    await verifier.set(rush_joins=3)
    members = [await verifier.join(f"m{n}") for n in range(4)]
    assert [await verifier.reasons(member) for member in members] == [["rush"]] * 4
    assert len([m for m in verifier.reviews.messages if "joined within a minute" in m.content]) == 1
    assert (await verifier.call("GET", "/overview"))[1]["rush"] is True
    await verifier.solve(members[0])
    assert await verifier.status(members[0]) == "held"

    verifier.service._rush_until = 0
    verifier.service._joins.clear()
    assert await verifier.reasons(await verifier.join("later")) == []


async def test_leaving_does_not_wipe_warnings(verifier):
    member = await verifier.join(age_days=1)
    await verifier.solve(member)
    await verifier.leave(member)
    assert await verifier.status(member) == "left"
    assert verifier.reviews.messages[-1].buttons == []
    await verifier.join(member=member)
    assert await verifier.reasons(member) == ["returned"]


@pytest.mark.parametrize("breakage", ["none", "gone", "everyone", "powerful", "above", "permission", "discord"])
async def test_a_role_that_cannot_be_given(verifier, breakage):
    member = await verifier.join()
    if breakage == "none":
        await verifier.set(verified_role_id=0)
    elif breakage == "gone":
        verifier.guild.roles.remove(verifier.role)
    elif breakage == "everyone":
        await verifier.set(verified_role_id=verifier.guild.id)
    elif breakage == "powerful":
        verifier.role._permissions = fakes.discord.Permissions(ban_members=True).value
    elif breakage == "above":
        verifier.role.position = 9
    elif breakage == "permission":
        verifier.guild.me.guild_permissions = fakes.discord.Permissions(kick_members=True)
    else:
        member.role_error = fakes.forbidden()
        assert "Manage Roles" in (await verifier.solve(member)).last
        assert await verifier.status(member) == "waiting"
        return
    assert "not set up" in (await verifier.start(member)).last
    problems = (await verifier.call("GET", "/overview"))[1]["problems"]
    assert problems[0]["level"] == "error"
    assert (await verifier.call("POST", "/existing", {}))[0] == 409
    assert verifier.service.backfill["running"] is False


# ------------------------------------------------------------------ reviewing

async def test_staff_approve_and_reject(verifier):
    first, second = await verifier.join("One", age_days=1), await verifier.join("Two", age_days=1)
    await verifier.solve(first)
    await verifier.solve(second)
    one, two = verifier.reviews.messages
    assert "Only review staff" in (await verifier.review("approve", first, one)).last
    assert "is verified" in (await verifier.review("approve", verifier.staff, one)).last
    assert verifier.role in first.roles and one.buttons == []
    assert "already finished" in (await verifier.review("reject", verifier.staff, one)).last
    assert first.kicked is None

    assert "kicked" in (await verifier.review("reject", verifier.staff, two)).last
    assert "Alex" in second.kicked and await verifier.status(second) == "rejected"
    await verifier.event("member_remove", second)
    assert await verifier.status(second) == "rejected"
    await verifier.join(member=second)
    assert await verifier.reasons(second) == ["rejected"]
    await verifier.leave(second)
    await verifier.join(member=second)
    assert await verifier.reasons(second) == ["rejected"]


async def test_simultaneous_decisions_count_once(verifier):
    member = await verifier.join(age_days=1)
    await verifier.solve(member)
    results = await asyncio.gather(
        verifier.call("POST", "/member/approve", {"id": str(member.id)}),
        verifier.call("POST", "/member/reject", {"id": str(member.id)}),
    )
    assert sorted(status for status, _ in results) == [200, 409]
    assert (member.kicked is None) == (verifier.role in member.roles)


async def test_reject_without_permission_changes_nothing(verifier):
    member = await verifier.join(age_days=1)
    await verifier.solve(member)
    member.role_error = fakes.forbidden()
    status, body = await verifier.call("POST", "/member/reject", {"id": str(member.id)})
    assert status == 409 and "Kick Members" in body["message"]
    assert await verifier.status(member) == "held"


async def test_broken_review_channel_still_holds(verifier):
    verifier.reviews.send_error = fakes.forbidden()
    member = await verifier.join(age_days=1)
    assert "Staff" in (await verifier.solve(member)).last
    assert await verifier.status(member) == "held"


async def test_commands(verifier):
    admin = fakes.Member(verifier.guild, "Sam", admin=True)
    member = await verifier.join(age_days=1)
    assert "Manage Server" in (await verifier.command("verify-panel", member, verifier.verify)).last
    old = verifier.verify.messages[0]
    assert "is posted" in (await verifier.command("verify-panel", admin, verifier.verify)).last
    assert old not in verifier.verify.messages and len(verifier.verify.messages) == 1

    refused = await verifier.command("verify-member", member, verifier.verify, member=member)
    assert "Only review staff" in refused.last and verifier.role not in member.roles
    assert "is verified" in (
        await verifier.command("verify-member", verifier.staff, verifier.verify, member=member)
    ).last
    assert await verifier.status(member) == "verified"


async def test_role_changes_by_hand(verifier):
    member = await verifier.join()
    before = copy.copy(member)
    before.roles, member.roles = [], [verifier.role]
    await verifier.event("member_update", before, member)
    assert await verifier.status(member) == "verified"

    before.roles, member.roles = [verifier.role], []
    await verifier.event("member_update", before, member)
    assert await verifier.reasons(member) == ["role_removed"]
    await verifier.solve(member)
    assert await verifier.status(member) == "held"


# ----------------------------------------------------------- existing members

async def test_existing_members_get_the_role(verifier):
    newcomer = await verifier.join()
    robot = fakes.Member(verifier.guild, "Bot", joined_days=30)
    robot.bot = True
    verifier.guild.members.append(robot)
    # An existing member who tried the button is still an existing member.
    await verifier.start(verifier.old)
    assert (await verifier.call("GET", "/overview"))[1]["existing"]["count"] == 2
    results = await asyncio.gather(*(verifier.call("POST", "/existing", {}) for _ in range(2)))
    assert sorted(status for status, _ in results) == [200, 409]
    assert await finish_backfill(verifier) == {
        "running": False, "total": 2, "done": 2, "failed": 0, "error": None,
    }
    assert verifier.role in verifier.old.roles and verifier.role in verifier.staff.roles
    assert verifier.role not in newcomer.roles and verifier.role not in robot.roles
    assert await verifier.status(verifier.old) == "verified"


async def test_backfill_stops_when_discord_refuses(verifier):
    verifier.staff.role_error = fakes.forbidden()
    await verifier.call("POST", "/existing", {})
    progress = await finish_backfill(verifier)
    assert "Manage Roles" in progress["error"] and verifier.role not in verifier.old.roles


async def test_backfill_ends_with_the_plugin(verifier):
    verifier.guild.members += [fakes.Member(verifier.guild, f"m{n}", joined_days=9) for n in range(50)]
    await verifier.call("POST", "/existing", {})
    task = verifier.service._backfill
    await verifier.registry.unload("verifier")
    assert task.done()


# ---------------------------------------------------------------- housekeeping

async def test_catching_up_after_being_away(verifier):
    gone, helped = await verifier.join("Gone"), await verifier.join("Helped")
    verifier.guild.members.remove(gone)
    helped.roles.append(verifier.role)
    missed = fakes.Member(verifier.guild, "Missed")
    verifier.guild.members.append(missed)
    await verifier.service.reconcile()
    assert await verifier.status(gone) == "left"
    assert await verifier.status(helped) == "verified"
    assert await verifier.status(missed) == "waiting"
    assert await verifier.store.get(verifier.old.id) is None


async def test_overdue_members_are_kicked(verifier):
    late, held, recent = [await verifier.join(name, age_days=age) for name, age in
                          (("Late", 400), ("Held", 1), ("Recent", 400))]
    await verifier.solve(held)
    await verifier.start(verifier.old)
    await backdate(verifier, late, 30)
    await backdate(verifier, held, 30)
    await verifier.service.kick_overdue()
    assert late.kicked is None  # Off by default.

    await verifier.set(kick_after_hours=24)
    await verifier.set(verified_role_id=0)
    await verifier.service.kick_overdue()
    assert late.kicked is None  # Nobody could have verified.

    await verifier.set(verified_role_id=verifier.role.id)
    await verifier.service.kick_overdue()
    assert "24 hours" in late.kicked and await verifier.status(late) == "expired"
    assert held.kicked is None and recent.kicked is None and verifier.old.kicked is None


# ------------------------------------------------------------------- endpoints

async def test_overview_is_clean_and_names_problems(verifier):
    _, body = await verifier.call("GET", "/overview")
    # In the fakes a role sees every channel it is not denied.
    assert body["problems"] == []
    verifier.verify.deny(verifier.guild.everyone, "view_channel")
    verifier.general.denied.clear()
    verifier.guild.me.guild_permissions = fakes.discord.Permissions(manage_roles=True)
    text = " ".join(problem["text"] for problem in (await verifier.call("GET", "/overview"))[1]["problems"])
    assert "New members cannot see the panel" in text and "can see #general." in text and "Kick Members" in text


async def test_not_connected_yet(verifier):
    verifier.bot.online.clear()
    status, body = await verifier.call("GET", "/overview")
    assert status == 200 and body["connected"] is False and body["existing"]["count"] == 0
    for method, path, payload in (
        ("GET", "/options", None), ("POST", "/existing", {}), ("POST", "/member/approve", {"id": "5"}),
    ):
        assert (await verifier.call(method, path, payload))[0] == 503


async def test_member_list(verifier):
    members = [await verifier.join(name) for name in ("50%_off", "Robin")]
    status, body = await verifier.call("GET", "/members")
    assert status == 200 and body["total"] == 2 and all(isinstance(m["id"], str) for m in body["members"])
    for query, total in ({"q": "50%_"}, 1), ({"q": "%"}, 1), ({"q": str(members[1].id)}, 1), ({"status": "held"}, 0):
        assert (await verifier.call("GET", "/members", params=query))[1]["total"] == total
    _, body = await verifier.call("GET", "/member", params={"id": str(members[0].id)})
    assert body["events"][0]["kind"] == "joined" and body["events"][0]["actor_id"] == str(members[0].id)


async def test_bad_input_is_refused(verifier):
    member = await verifier.join()
    for query in ({"status": "x"}, {"page": "0"}, {"page": "x"}, {"q": "x" * 101}):
        assert (await verifier.call("GET", "/members", params=query))[0] == 400
    for bad in (True, 0, -1, 2**63, None, "x", 1.5):
        assert (await verifier.call("POST", "/member/approve", {"id": bad}))[0] == 400
    assert (await verifier.call("POST", "/member/approve", {"id": "5"}))[0] == 409
    assert (await verifier.call("POST", "/member/reject", {"id": "5"}))[0] == 404
    for reason in (5, "x" * 201):
        assert (await verifier.call("POST", "/member/reject", {"id": str(member.id), "reason": reason}))[0] == 400
    assert (await verifier.call("POST", "/member/reject", data=b"{"))[0] == 400
    assert member.kicked is None


async def test_panel_editor(verifier):
    _, body = await verifier.call("GET", "/panel")
    panel = body["panel"]
    for change in ({"title": ""}, {"title": "x" * 201}, {"colour": "red"}, {"button": " "}, {"description": 1}):
        assert (await verifier.call("PUT", "/panel", {"panel": {**panel, **change}}))[0] == 400
    status, body = await verifier.call("PUT", "/panel", {"panel": {**panel, "button": "Let me in"}})
    assert status == 200 and body["changed"] is True

    target = {"channel_id": str(verifier.verify.id), "panel": body["panel"]}
    status, body = await verifier.call("POST", "/panel/publish", target)
    assert status == 200 and body["updated"] is True and body["changed"] is False
    assert verifier.verify.messages[0].buttons == ["Let me in"]
    assert set(view_store(verifier.bot)._views) == {None}
    assert (await verifier.call("POST", "/panel/publish", {**target, "channel_id": "5"}))[0] == 404
    verifier.general.deny(verifier.guild.me, "send_messages")
    status, body = await verifier.call("POST", "/panel/publish", {**target, "channel_id": str(verifier.general.id)})
    assert status == 409 and "Send Messages" in body["message"]
