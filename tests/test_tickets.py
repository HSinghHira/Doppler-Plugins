import asyncio
import json
import re
import sqlite3
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

from dopplerbot.plugins import endpoints

COMMANDS = ["ticket", "ticket-panel"]


def view_store(bot):
    return bot._connection._view_store


async def edited_panel(tickets, **changes):
    return {**(await tickets.service.panels())[0]["draft"], **changes}


# ------------------------------------------------------------------ lifecycle

async def test_reloading_leaves_nothing_behind(tickets):
    bot = tickets.bot
    _, thread = await tickets.open()
    for _ in range(3):
        old_task = tickets.plugin._housekeeping
        assert await tickets.registry.reload("tickets"), tickets.registry.errors
        assert old_task.done()
        assert sorted(command.name for command in bot.tree.get_commands()) == COMMANDS
        assert list(bot.cogs) == ["TicketsCog"]
        assert len(bot.extra_events["on_message"]) == 1
        assert len(view_store(bot).persistent_views) == 3
        assert len(endpoints.declared()) == 19
        running = [task for task in asyncio.all_tasks() if task.get_name() == "tickets-housekeeping"]
        assert len(running) == 1

    # Buttons on messages from before the reload still work.
    assert "claimed" in (await tickets.press("tickets:claim", tickets.staff, thread)).last
    assert "already have" in (await tickets.press_panel(tickets.owner)).last

    await tickets.registry.unload("tickets")
    assert bot.tree.get_commands() == [] and not bot.cogs and view_store(bot).persistent_views == []
    assert not bot.extra_events.get("on_message")


async def test_sent_messages_do_not_keep_their_own_views(tickets):
    """They would go on answering with old code after a reload."""
    await tickets.open()
    assert set(view_store(tickets.bot)._views) == {None}


async def test_setup_does_not_wait_for_login(doppler):
    doppler.bot.online.clear()
    doppler.install(ROOT / "tickets")
    assert await asyncio.wait_for(doppler.registry.load("tickets"), 5)


async def test_untrusted_source_keeps_discord_features(doppler, http, caplog):
    doppler.install(ROOT / "tickets")
    doppler.set_trusted(False)
    assert await doppler.registry.load("tickets")
    assert endpoints.declared() == []
    assert len([r for r in caplog.records if "not trusted" in r.message]) == 1
    tickets = await fakes.TicketsHarness(doppler, http).prepare()
    await tickets.open()


async def test_failed_setup_cleans_up(doppler, monkeypatch):
    doppler.install(ROOT / "tickets")
    real, calls = endpoints.register, []

    def fail_late(*args):
        calls.append(args)
        if len(calls) == 3:
            raise RuntimeError("boom")
        return real(*args)

    monkeypatch.setattr(endpoints, "register", fail_late)
    assert not await doppler.registry.load("tickets")
    assert endpoints.declared() == [] and doppler.bot.tree.get_commands() == []
    assert view_store(doppler.bot).persistent_views == []
    monkeypatch.setattr(endpoints, "register", real)
    assert await doppler.registry.load("tickets"), doppler.registry.errors


async def test_unload_waits_for_a_running_action(tickets):
    pressed = await tickets.press_panel(tickets.owner)
    task = asyncio.create_task(tickets.submit(pressed.modal, tickets.owner))
    await asyncio.sleep(0)
    await tickets.registry.unload("tickets")
    assert "is ready" in (await task).last
    await tickets.registry.load("tickets")
    assert len(await tickets.store.active()) == 1


async def test_actions_after_unload_are_refused(tickets):
    service = tickets.service
    await tickets.registry.unload("tickets")
    with pytest.raises(Exception, match="restarting"):
        await service.overview()


# ------------------------------------------------------------------ database

async def test_database_is_created(tickets):
    (version,) = await tickets.plugin.ctx.db.fetchone("PRAGMA user_version")
    tables = {row[0] for row in await tickets.plugin.ctx.db.fetchall("SELECT name FROM sqlite_master")}
    assert version == 2 and {"tickets", "events", "panels"} <= tables


async def test_upgrade_keeps_data_and_a_failed_one_changes_nothing(tickets, monkeypatch):
    ticket, _ = await tickets.open()
    module = __import__(type(tickets.store).__module__, fromlist=["MIGRATIONS"])
    first = module.MIGRATIONS
    db = tickets.plugin.ctx.db

    monkeypatch.setattr(module, "MIGRATIONS", (*first, "ALTER TABLE tickets ADD COLUMN extra TEXT; SELECT nope;"))
    with pytest.raises(sqlite3.OperationalError):
        await tickets.store.migrate()
    assert await db.fetchone("PRAGMA user_version") == (2,)
    assert "extra" not in [row[1] for row in await db.fetchall("PRAGMA table_info(tickets)")]

    monkeypatch.setattr(module, "MIGRATIONS", (*first, "ALTER TABLE tickets ADD COLUMN extra TEXT DEFAULT 'x';"))
    await tickets.store.migrate()
    assert await db.fetchone("PRAGMA user_version") == (3,)
    assert await db.fetchone("SELECT subject, extra FROM tickets") == (ticket["subject"], "x")

    monkeypatch.setattr(module, "MIGRATIONS", first)
    with pytest.raises(RuntimeError, match="newer version"):
        await tickets.store.migrate()


async def test_form_text_is_not_stored(tickets):
    await tickets.open(description="my secret words")
    await tickets.registry.unload("tickets")
    assert b"my secret words" not in (tickets.doppler.savedata / "plugins/tickets/data.db").read_bytes()


# ------------------------------------------------------------------- opening

async def test_opening_a_ticket(tickets):
    ticket, thread = await tickets.open(subject="Can't log in @everyone", description="Help <@&1>")
    assert thread.type is discord.ChannelType.private_thread and thread.invitable is False
    assert thread.people == [tickets.owner]
    first = thread.messages[0]
    assert first.buttons == ["Claim", "Close"]
    assert tickets.staff_role.mention in first.content and "@everyone" not in first.content
    allowed = first.allowed_mentions
    assert allowed.everyone is False
    assert allowed.users == [tickets.owner] and allowed.roles == [tickets.staff_role]
    assert ticket["opener_name"] == "Robin"
    assert [event["kind"] for event in await tickets.store.events(ticket["id"])] == ["opened"]


async def test_limit(tickets):
    _, thread = await tickets.open()
    assert "already have 1 open ticket" in (await tickets.press_panel(tickets.owner)).last
    await tickets.confirm_close(tickets.owner, thread)
    await tickets.plugin.settings.set("max_open_per_member", 2)
    await tickets.open()
    await tickets.open()
    assert "already have 2 open tickets" in (await tickets.press_panel(tickets.owner)).last


@pytest.mark.parametrize("value", [-5, 0, "", "abc"])
async def test_nonsense_limit_means_one(tickets, value):
    await tickets.plugin.settings.set("max_open_per_member", value)
    assert (await tickets.service.config())["max_open"] == 1


async def test_simultaneous_forms_create_one_ticket(tickets):
    await tickets.plugin.settings.set("max_open_per_member", 5)
    forms = [(await tickets.press_panel(tickets.owner)).modal for _ in range(4)]
    answers = await asyncio.gather(*(tickets.submit(form, tickets.owner) for form in forms))
    assert sum("is ready" in answer.last for answer in answers) == 1
    assert sum("already being created" in answer.last for answer in answers) == 3
    assert len(tickets.guild.all_threads) == 1


async def test_different_members_can_open_at_once(tickets):
    await asyncio.gather(tickets.open(tickets.owner), tickets.open(tickets.stranger))
    assert len(await tickets.store.active()) == 2


async def test_failed_opening_leaves_nothing(tickets, monkeypatch):
    form = (await tickets.press_panel(tickets.owner)).modal

    async def refuse(self, *args, **options):
        raise fakes.forbidden()

    with monkeypatch.context() as patch:
        patch.setattr(fakes.Thread, "send", refuse)
        assert "did not allow me" in (await tickets.submit(form, tickets.owner)).last
    assert not tickets.guild.all_threads
    assert await tickets.store.search("all", "", "", 10, 0) == ([], 0)
    await tickets.open()


async def test_missing_bot_permission_is_named(tickets):
    tickets.support.deny(tickets.guild.me, "manage_threads", "create_private_threads")
    answer = (await tickets.press_panel(tickets.owner)).last
    assert "Create Private Threads, Manage Threads" in answer


async def test_member_without_channel_access_is_told(tickets):
    tickets.support.deny(tickets.owner, "view_channel")
    assert "do not have access" in (await tickets.press_panel(tickets.owner)).last


async def test_unconfigured_channel(tickets):
    await tickets.plugin.settings.set("ticket_channel_id", 0)
    assert "not set up" in (await tickets.press_panel(tickets.owner)).last


# ------------------------------------------------------ claiming and closing

async def test_only_staff_and_admins_can_claim(tickets):
    ticket, thread = await tickets.open()
    for member in (tickets.owner, tickets.stranger):
        assert "Only support staff" in (await tickets.press("tickets:claim", member, thread)).last
    assert "claimed this ticket" in (await tickets.press("tickets:claim", tickets.staff, thread)).last
    assert "already claimed" in (await tickets.press("tickets:claim", tickets.admin, thread)).last
    assert (await tickets.store.get(ticket["id"]))["claimed_by"] == tickets.staff.id


async def test_everyone_as_support_role_makes_nobody_staff(tickets):
    await tickets.plugin.settings.set("support_role_id", tickets.guild.id)
    tickets.stranger.roles.append(tickets.guild.everyone)
    assert not await tickets.service.is_staff(tickets.stranger)
    assert any("cannot be @everyone" in p["text"] for p in await tickets.service.problems())


async def test_simultaneous_claims(tickets):
    ticket, thread = await tickets.open()
    answers = await asyncio.gather(*(tickets.press("tickets:claim", m, thread) for m in (tickets.staff, tickets.admin)))
    assert sum("claimed this ticket" in a.last and "❌" not in a.last for a in answers) == 1
    kinds = [event["kind"] for event in await tickets.store.events(ticket["id"])]
    assert kinds.count("claimed") == 1


@pytest.mark.parametrize("who", ["owner", "staff", "admin"])
async def test_closing(tickets, who):
    ticket, thread = await tickets.open(subject="Refund *now*")
    member = getattr(tickets, who)
    await tickets.confirm_close(member, thread)
    assert thread.archived and thread.locked
    closed = await tickets.store.get(ticket["id"])
    assert closed["status"] == "closed" and closed["closed_by_name"] == member.display_name
    summary = tickets.logs.messages[-1]
    assert "Refund" in summary.embed.description and summary.allowed_mentions.everyone is False


async def test_strangers_cannot_close(tickets):
    ticket, thread = await tickets.open()
    pressed = await tickets.press("tickets:close", tickets.stranger, thread)
    assert pressed.view is None and "Only the ticket's owner" in pressed.last
    assert (await tickets.store.get(ticket["id"]))["status"] == "open"


async def test_closing_needs_confirmation(tickets):
    _, thread = await tickets.open()
    pressed = await tickets.press("tickets:close", tickets.owner, thread)
    assert "Close this ticket?" in pressed.last and not thread.archived
    await pressed.view.cancel.callback(fakes.Interaction(tickets.owner, thread))
    assert not thread.archived


async def test_simultaneous_closes(tickets):
    ticket, thread = await tickets.open()
    await asyncio.gather(*(tickets.confirm_close(m, thread) for m in (tickets.owner, tickets.staff, tickets.admin)))
    assert len(tickets.logs.messages) == 1
    kinds = [event["kind"] for event in await tickets.store.events(ticket["id"])]
    assert kinds.count("closed") == 1


async def test_closing_without_permission_keeps_the_ticket_open(tickets):
    ticket, thread = await tickets.open()
    tickets.support.deny(tickets.guild.me, "manage_threads")
    assert "Manage Threads" in (await tickets.confirm_close(tickets.owner, thread)).last
    assert not thread.archived and (await tickets.store.get(ticket["id"]))["status"] == "open"


async def test_log_channel_failure_does_not_stop_closing(tickets):
    ticket, _ = await tickets.open()
    tickets.logs.send_error = fakes.forbidden()
    status, body = await tickets.call("POST", "/ticket/close", {"id": ticket["id"]})
    assert status == 200 and "could not be posted" in body["warning"]
    assert (await tickets.store.get(ticket["id"]))["status"] == "closed"


# ------------------------------------------------------------ deleted threads

async def test_deleted_thread_closes_its_ticket(tickets):
    ticket, thread = await tickets.open()
    await thread.delete()
    await tickets.bot.get_cog("TicketsCog").on_raw_thread_delete(SimpleNamespace(thread_id=thread.id))
    closed = await tickets.store.get(ticket["id"])
    assert closed["status"] == "closed" and closed["thread_deleted"] == 1
    status, body = await tickets.call("POST", "/ticket/reopen", {"id": ticket["id"]})
    assert status == 409 and "deleted" in body["message"]
    await tickets.open()  # It no longer counts towards the limit.


async def test_thread_deleted_while_the_bot_was_away(tickets):
    ticket, thread = await tickets.open()
    await thread.delete()
    await tickets.registry.reload("tickets")
    for _ in range(50):
        if (await tickets.store.get(ticket["id"]))["status"] == "closed":
            break
        await asyncio.sleep(0.01)
    assert (await tickets.store.get(ticket["id"]))["thread_deleted"] == 1


async def test_closing_a_ticket_whose_thread_is_gone(tickets):
    ticket, thread = await tickets.open()
    await thread.delete()
    assert (await tickets.call("POST", "/ticket/close", {"id": ticket["id"]}))[0] == 200


async def test_unrelated_thread_events_are_ignored(tickets):
    await tickets.bot.get_cog("TicketsCog").on_raw_thread_delete(SimpleNamespace(thread_id=1))


# ----------------------------------------------------------------- inactivity

async def test_auto_close(tickets):
    ticket, thread = await tickets.open()
    db = tickets.plugin.ctx.db
    await db.execute("UPDATE tickets SET last_activity_at = last_activity_at - 7200")
    await tickets.service.close_inactive()
    assert not thread.archived  # Off by default.

    await tickets.plugin.settings.set("auto_close_hours", 1)
    message = SimpleNamespace(channel=thread, author=tickets.owner)
    await tickets.bot.get_cog("TicketsCog").on_message(message)
    await tickets.service.close_inactive()
    assert not thread.archived  # The message counted as activity.

    await db.execute("UPDATE tickets SET last_activity_at = last_activity_at - 7200")
    thread.last_message_id = discord.utils.time_snowflake(discord.utils.utcnow())
    await tickets.service.close_inactive()
    assert not thread.archived  # So does one the bot did not see.

    await db.execute("UPDATE tickets SET last_activity_at = last_activity_at - 7200")
    thread.last_message_id = None
    await tickets.service.close_inactive()
    assert thread.archived and (await tickets.store.get(ticket["id"]))["closed_by_name"] == "Automatic"


# ------------------------------------------------------------------ commands

async def test_ticket_panel_command(tickets):
    other = tickets.guild.channel("welcome")
    refused = await tickets.command("ticket-panel", tickets.staff, other)
    assert "Manage Server" in refused.last and not other.messages

    old = tickets.panel_message
    manager = fakes.Member(tickets.guild, "Lee", manage_guild=True)
    assert "is posted" in (await tickets.command("ticket-panel", manager, other)).last
    assert old not in tickets.support.messages and len(other.messages) == 1
    stale = await tickets.press("tickets:open:0", tickets.owner, tickets.support, old)
    assert "out of date" in stale.last
    await tickets.open()


async def test_add_and_remove(tickets):
    ticket, thread = await tickets.open()
    refused = await tickets.command("ticket add", tickets.owner, thread, member=tickets.stranger)
    assert "Only support staff" in refused.last
    await tickets.command("ticket add", tickets.staff, thread, member=tickets.stranger)
    assert tickets.stranger in thread.people
    await tickets.command("ticket remove", tickets.staff, thread, member=tickets.stranger)
    assert tickets.stranger not in thread.people
    assert "owner cannot" in (await tickets.command("ticket remove", tickets.staff, thread, member=tickets.owner)).last
    outside = await tickets.command("ticket add", tickets.staff, tickets.support, member=tickets.stranger)
    assert "not a ticket" in outside.last
    kinds = [event["kind"] for event in await tickets.store.events(ticket["id"])]
    assert kinds == ["opened", "member_added", "member_removed"]


def test_admin_command_is_restricted_in_discord_too(tickets):
    panel = tickets.bot.tree.get_command("ticket-panel")
    assert panel.default_permissions.manage_guild and panel.guild_only


# ------------------------------------------------------------------ endpoints

async def test_ids_are_strings_everywhere(tickets):
    ticket, thread = await tickets.open()
    await tickets.press("tickets:claim", tickets.staff, thread)
    channel = str(tickets.support.id)
    answers = [
        await tickets.call("GET", "/overview"),
        await tickets.call("GET", "/options"),
        await tickets.call("GET", "/tickets"),
        await tickets.call("GET", f"/ticket?id={ticket['id']}"),
        await tickets.call("GET", "/panels"),
        await tickets.call("PUT", "/panels", {"id": 1, "panel": await edited_panel(tickets)}),
        await tickets.call(
            "POST", "/panels/publish", {"id": 1, "channel_id": channel, "panel": await edited_panel(tickets)}
        ),
        await tickets.call("POST", "/panels", {"panel": await edited_panel(tickets, name="Second")}),
        await tickets.call("POST", "/panels/delete", {"id": 2}),
        await tickets.call("POST", "/ticket/close", {"id": ticket["id"]}),
        await tickets.call("POST", "/ticket/reopen", {"id": ticket["id"]}),
        await tickets.call("POST", "/ticket/close", {"id": ticket["id"]}),
        await tickets.call("POST", "/ticket/delete", {"id": ticket["id"]}),
        await tickets.call("GET", "/settings"),
        await tickets.call("PUT", "/settings", {"values": {"ticket_channel_id": channel}}),
    ]
    assert len(answers) == sum(
        "auto-setup" not in endpoint["path"] for endpoint in endpoints.declared()) + 1  # Closing is used twice.
    for status, body in answers:
        assert status == 200, body
        # No bare number is long enough to be a Discord id.
        assert not re.search(r"(?<![\"\d])\d{16,}(?![\"\d])", json.dumps(body)), body
    assert answers[3][1]["ticket"]["opener_id"] == str(tickets.owner.id)
    assert answers[3][1]["events"][1]["actor_id"] == str(tickets.staff.id)


@pytest.mark.parametrize("path", ["/ticket/close", "/ticket/reopen", "/ticket/delete", "/panels/delete"])
@pytest.mark.parametrize("bad", [None, True, 0, -1, 1.5, "x", "1; DROP", [], {}, 2**63, "9" * 40])
async def test_bad_ticket_ids(tickets, path, bad):
    assert (await tickets.call("POST", path, {"id": bad}))[0] == 400


async def test_unknown_ids(tickets):
    assert (await tickets.call("GET", "/ticket?id=99"))[0] == 404
    assert (await tickets.call("GET", "/ticket"))[0] == 400
    assert (await tickets.call("POST", "/ticket/close", {"id": 99}))[0] == 404
    assert (await tickets.call("POST", "/ticket/reopen", {"id": 99}))[0] == 404
    panel = await edited_panel(tickets)
    assert (await tickets.call("POST", "/panels/publish", {"id": 1, "channel_id": "123", "panel": panel}))[0] == 404
    body = {"id": 9, "channel_id": str(tickets.support.id), "panel": panel}
    assert (await tickets.call("POST", "/panels/publish", body))[0] == 404
    assert (await tickets.call("PUT", "/panels", body))[0] == 404
    assert (await tickets.call("POST", "/panels/delete", {"id": 9}))[0] == 404
    assert (await tickets.call("POST", "/ticket/delete", {"id": 99}))[0] == 404


async def test_bad_bodies(tickets):
    for data in (b"", b"{", b"[]", b"null", b"\xff", b"[" * 5000):
        status, body = await tickets.call("POST", "/ticket/close", data=data)
        assert status == 400 and body["message"]
    assert (await tickets.call("PUT", "/panels", data=b" " * 70_000))[0] == 413
    ticket, _ = await tickets.open()
    for reason in (5, "x" * 201):
        assert (await tickets.call("POST", "/ticket/close", {"id": ticket["id"], "reason": reason}))[0] == 400


@pytest.mark.parametrize("query", ["status=x", "page=0", "page=x", "page=1000001", "q=" + "x" * 101])
async def test_bad_searches(tickets, query):
    assert (await tickets.call("GET", f"/tickets?{query}"))[0] == 400


@pytest.mark.parametrize("change", [
    {"title": ""}, {"title": 5}, {"title": "x" * 201}, {"description": None}, {"description": "x" * 2001},
    {"colour": "red"}, {"colour": 5}, {"categories": []}, {"categories": "x"}, {"categories": [5]},
    {"categories": [{"label": ""}]}, {"categories": [{"label": "x" * 81}]},
    {"categories": [{"label": "a"}, {"label": "A"}]}, {"categories": [{"label": str(n)} for n in range(11)]},
    {"categories": [{"label": "a", "emoji": "hello"}]}, {"categories": [{"label": "a", "emoji": 5}]},
    {"categories": [{"label": "a", "key": "../x"}]}, {"categories": [{"label": "a", "key": ["x"]}]},
    {"categories": [{"label": "a", "key": "k"}, {"label": "b", "key": "k"}]},
    {"categories": [{"label": "a", "greeting": 5}]}, {"categories": [{"label": "a", "greeting": "x" * 1001}]},
    {"categories": [{"label": "a", "roles": "1"}]}, {"categories": [{"label": "a", "roles": [1]}]},
    {"categories": [{"label": "a", "roles": ["1", "1"]}]}, {"categories": [{"label": "a", "roles": ["", "2"]}]},
    {"categories": [{"label": "a", "roles": [str(n) for n in range(6)]}]}, {"name": ""}, {"name": "x" * 51},
    {"style": "links"}, {"place": "forum"}, {"place": ["threads"]}, {"place": "channels"}, {"open_parent": 5},
    {"open_parent": "9" * 20}, {"placeholder": "x" * 101},
])
async def test_bad_panels(tickets, change):
    panel = await edited_panel(tickets, **change)
    assert (await tickets.call("PUT", "/panels", {"id": 1, "panel": panel}))[0] == 400
    body = {"id": 1, "channel_id": str(tickets.support.id), "panel": panel}
    assert (await tickets.call("POST", "/panels/publish", body))[0] == 400


@pytest.mark.parametrize("emoji", ["", "🎫", "1️⃣", "🇩🇪", "👩‍💻", "❤️", "👍🏽", "<:shop:123456789012345678>"])
async def test_good_emoji(tickets, emoji):
    panel = await edited_panel(tickets, categories=[{"label": "a", "emoji": emoji}])
    status, body = await tickets.call("PUT", "/panels", {"id": 1, "panel": panel})
    assert status == 200 and body["panels"][0]["panel"]["categories"][0]["emoji"] == emoji
    assert body["panels"][0]["panel"]["categories"][0]["key"]


async def test_publishing(tickets):
    first = tickets.panel_message
    panel = await edited_panel(tickets, categories=[{"label": "Billing"}, {"label": "Reports"}])
    body = {"id": 1, "channel_id": str(tickets.support.id), "panel": panel}
    status, answer = await tickets.call("POST", "/panels/publish", body)
    assert status == 200 and answer["updated"] and not answer["panels"][0]["changed"]
    assert tickets.panel_message is first and first.buttons == ["Billing", "Reports"]

    tickets.support.messages.clear()  # Deleted by hand: publishing posts it again.
    status, answer = await tickets.call("POST", "/panels/publish", body)
    assert status == 200 and not answer["updated"] and tickets.panel_message is not first

    tickets.logs.deny(tickets.guild.me, "embed_links")
    status, answer = await tickets.call("POST", "/panels/publish", {**body, "channel_id": str(tickets.logs.id)})
    assert status == 409 and "Embed Links" in answer["message"]


async def test_a_draft_does_not_change_the_published_buttons(tickets):
    draft = await edited_panel(tickets, categories=[{"label": "Other"}])
    status, body = await tickets.call("PUT", "/panels", {"id": 1, "panel": draft})
    assert status == 200 and body["panels"][0]["changed"]
    ticket, _ = await tickets.open()
    assert ticket["category_label"] == "General support"


async def test_close_and_reopen_from_the_dashboard(tickets):
    ticket, thread = await tickets.open()
    assert (await tickets.call("POST", "/ticket/close", {"id": ticket["id"], "reason": "Done"}))[0] == 200
    assert (await tickets.call("POST", "/ticket/close", {"id": ticket["id"]}))[0] == 409
    assert (await tickets.call("POST", "/ticket/reopen", {"id": ticket["id"]}))[0] == 200
    assert not thread.archived and not thread.locked
    assert (await tickets.call("POST", "/ticket/reopen", {"id": ticket["id"]}))[0] == 409
    _, body = await tickets.call("GET", f"/ticket?id={ticket['id']}")
    assert [(e["kind"], e["actor_name"]) for e in body["events"][1:]] == [
        ("closed", "Dashboard"), ("reopened", "Dashboard"),
    ]


async def test_search_and_counts(tickets):
    first, thread = await tickets.open(subject="100% broken")
    await tickets.press("tickets:claim", tickets.staff, thread)
    second, _ = await tickets.open(tickets.stranger, subject="under_score")

    async def found(query):
        status, body = await tickets.call("GET", f"/tickets?{query}")
        assert status == 200
        return [ticket["id"] for ticket in body["tickets"]]

    assert await found("") == [second["id"], first["id"]]
    assert await found("status=claimed") == [first["id"]]
    assert await found("status=open") == [second["id"]]
    assert await found("q=100%25") == [first["id"]]
    assert await found("q=_") == [second["id"]]
    assert await found("q=robin") == [first["id"]]
    assert await found(f"q=%23{second['id']}") == [second["id"]]
    assert await found("category=general") == [second["id"], first["id"]]
    assert await found("category=nope") == []
    assert await found("page=2") == []
    _, overview = await tickets.call("GET", "/overview")
    assert overview["counts"] == {"open": 1, "claimed": 1, "closed_this_week": 0}
    assert overview["problems"] == []


async def test_overview_lists_what_is_missing(tickets):
    tickets.support.deny(tickets.guild.me, "manage_threads", "mention_everyone")
    tickets.staff_role.mentionable = False
    await tickets.plugin.settings.set("log_channel_id", 0)
    _, body = await tickets.call("GET", "/overview")
    text = " ".join(problem["text"] for problem in body["problems"])
    assert "Manage Threads" in text and "will not be notified" in text and "No log channel" in text


async def test_endpoints_while_disconnected(tickets):
    ticket, _ = await tickets.open()
    tickets.bot.online.clear()
    status, body = await tickets.call("GET", "/overview")
    assert status == 200 and body["connected"] is False and body["problems"]
    assert (await tickets.call("GET", "/tickets"))[0] == 200
    assert (await tickets.call("GET", "/options"))[0] == 503
    assert (await tickets.call("POST", "/ticket/close", {"id": ticket["id"]}))[0] == 503


async def test_unexpected_errors_are_not_shown(tickets, monkeypatch):
    async def explode(*args):
        raise RuntimeError("token=hunter2")

    monkeypatch.setattr(tickets.store, "counts", explode)
    status, body = await tickets.call("GET", "/overview")
    assert status == 500 and "hunter2" not in body["message"]
