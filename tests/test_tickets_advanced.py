"""Tickets 1.2.0: several panels, channels, staff per type, deleting, transcripts and the update to it."""

import asyncio
import json
import sqlite3

import discord
import fakes
import pytest
from conftest import ROOT


def category(label, **options):
    return {"label": label, "key": label.lower(), "emoji": "", "description": "", **options}


async def publish(tickets, name="Main", channel=None, panel_id=None, **changes):
    """Create or change a panel through the dashboard and publish it. Returns its message."""
    _, body = await tickets.call("GET", "/panels")
    panel = {**body["new_panel"], "name": name, **changes}
    if panel_id is None:
        status, body = await tickets.call("POST", "/panels", {"panel": panel})
        assert status == 200, body
        panel_id = body["id"]
    channel = channel or tickets.guild.channel(name.lower())
    status, body = await tickets.call(
        "POST", "/panels/publish", {"id": panel_id, "channel_id": str(channel.id), "panel": panel}
    )
    assert status == 200, body
    return channel.messages[-1]


async def open_from(tickets, message, user=None, slot=0, **form):
    user = user or tickets.owner
    pressed = await tickets.press(f"tickets:open:{slot}", user, message.channel, message)
    assert pressed.modal, pressed.last
    answer = await tickets.submit(pressed.modal, user, **form)
    assert "is ready" in answer.last, answer.last
    room_id = int(answer.last.split("<#")[1].rstrip(">"))
    room = tickets.guild.get_thread(room_id) or tickets.guild.get_channel(room_id)
    return await tickets.store.by_thread(room_id), room


def default_panel(name):
    from tickets.panel import DEFAULT_PANEL

    return {"panel": {**DEFAULT_PANEL, "name": name}}


@pytest.fixture
async def channels(tickets):
    """A panel whose tickets are channels, sorted into three categories."""
    parents = [tickets.guild.category(name) for name in ("New", "Claimed", "Closed")]
    keys = ("open_parent", "claimed_parent", "closed_parent")
    tickets.message = await publish(
        tickets, place="channels", **{key: str(parent.id) for key, parent in zip(keys, parents, strict=True)}
    )
    tickets.parents = parents
    return tickets


async def press_and_confirm(tickets, custom_id, user, room, button="confirm"):
    pressed = await tickets.press(custom_id, user, room)
    if pressed.view is None:
        return pressed
    answer = fakes.Interaction(user, room)
    await tickets._run(pressed.view, getattr(pressed.view, button), answer)
    return answer


# ------------------------------------------------------- updating from 1.1.0

@pytest.mark.parametrize("draft_changed", [False, True])
async def test_update_from_1_1_keeps_everything(doppler, http, draft_changed):
    harness = fakes.TicketsHarness(doppler, http)
    guild = doppler.guild
    doppler.install(ROOT / "tickets")
    thread = await harness.support.create_thread(
        name="ticket-0007 Old", type=discord.ChannelType.private_thread, invitable=False, auto_archive_duration=1,
        reason="",
    )
    old = {"title": "Help", "description": "", "colour": "#5865F2", "categories": [
        {"key": "general", "label": "General", "emoji": "💬", "description": ""},
        {"key": "abcd1234", "label": "Billing", "emoji": "", "description": "Money"},
    ]}
    message = fakes.Message(harness.support, embed=discord.Embed(title="Help"))
    harness.support.messages.append(message)

    from tickets.store import MIGRATIONS

    folder = doppler.savedata / "plugins" / "tickets"
    folder.mkdir(parents=True)
    with sqlite3.connect(folder / "data.db") as db:
        db.executescript(MIGRATIONS[0] + "PRAGMA user_version = 1;")
        now = 1_798_000_000
        db.execute(
            "INSERT INTO tickets (id, status, opener_id, opener_name, category_key, category_label, subject, thread_id,"
            " created_at, last_activity_at) VALUES (7, 'open', ?, 'Robin', 'general', 'General', 'Old', ?, ?, ?)",
            (harness.owner.id, thread.id, now, now),
        )
        db.execute("INSERT INTO events (ticket_id, kind, actor_id, actor_name, at) VALUES (7, 'opened', 5, 'Robin', 1)")
        db.execute(
            "UPDATE panel SET draft = ?, published = ?, channel_id = ?, message_id = ?",
            (json.dumps({**old, "title": "New"} if draft_changed else old), json.dumps(old), harness.support.id,
             message.id),
        )

    assert await doppler.registry.load("tickets"), doppler.registry.errors
    settings = harness.plugin.settings
    await settings.set("ticket_channel_id", harness.support.id)
    await settings.set("support_role_id", harness.staff_role.id)

    _, body = await harness.call("GET", "/panels")
    (panel,) = body["panels"]
    assert panel["published"] and panel["changed"] is draft_changed
    assert panel["panel"]["place"] == "threads" and panel["panel"]["style"] == "buttons"

    # The buttons that are already on the server still work.
    pressed = await harness.press("tickets:open:1", harness.stranger, harness.support, message)
    assert "is ready" in (await harness.submit(pressed.modal, harness.stranger)).last
    assert "already have" in (await harness.press("tickets:open:1", harness.owner, harness.support, message)).last

    # So does the old ticket.
    assert "claimed this" in (await harness.press("tickets:claim", harness.staff, thread)).last
    await harness.confirm_close(harness.owner, thread)
    assert thread.archived and thread.locked
    assert (await harness.call("POST", "/ticket/reopen", {"id": 7}))[0] == 200
    _, body = await harness.call("GET", "/ticket?id=7")
    assert [event["kind"] for event in body["events"]] == ["opened", "claimed", "closed", "reopened"]
    status, _ = await harness.call("PUT", "/panels", {"id": 1, "panel": panel["panel"]})
    assert status == 200 and guild.get_thread(thread.id) is thread


async def test_update_without_a_panel(doppler, http):
    from tickets.store import MIGRATIONS

    harness = fakes.TicketsHarness(doppler, http)
    doppler.install(ROOT / "tickets")
    folder = doppler.savedata / "plugins" / "tickets"
    folder.mkdir(parents=True)
    with sqlite3.connect(folder / "data.db") as db:
        db.executescript(MIGRATIONS[0] + "PRAGMA user_version = 1;")
    assert await doppler.registry.load("tickets"), doppler.registry.errors
    assert (await harness.call("GET", "/panels"))[1]["panels"] == []
    assert (await harness.call("GET", "/overview"))[1]["problems"]
    await harness.prepare()  # Publishing without a panel makes the default one.
    await harness.open()


# --------------------------------------------------------------------- panels

async def test_several_panels(tickets):
    second = await publish(tickets, "Staff applications", categories=[category("Moderator")])
    first = tickets.panel_message
    ticket, _ = await open_from(tickets, second)
    assert ticket["category_label"] == "Moderator" and ticket["panel_id"] == 2
    ticket, _ = await open_from(tickets, first, tickets.stranger)
    assert ticket["panel_id"] == 1

    status, body = await tickets.call("POST", "/panels", default_panel("staff APPLICATIONS"))
    assert status == 409 and "already called" in body["message"]

    status, body = await tickets.call("POST", "/panels/delete", {"id": 2})
    assert status == 200 and body["warning"] is None and len(body["panels"]) == 1
    assert second not in second.channel.messages and first in first.channel.messages
    stale = await tickets.press("tickets:open:0", tickets.admin, second.channel, second)
    assert "out of date" in stale.last
    # Its tickets stay and can still be handled.
    assert (await tickets.call("POST", "/ticket/close", {"id": 1}))[0] == 200


async def test_at_most_ten_panels(tickets):
    for number in range(9):
        assert (await tickets.call("POST", "/panels", default_panel(str(number))))[0] == 200
    assert (await tickets.call("POST", "/panels", default_panel("x")))[0] == 409


async def test_panel_command_picks_a_panel(tickets):
    await publish(tickets, "Second")
    cog = tickets.bot.get_cog("TicketsCog")
    names = await cog.panel_names(None, "sec")
    assert [(choice.name, choice.value) for choice in names] == [("Second", 2)]
    other = tickets.guild.channel("other")
    assert "is posted" in (await tickets.command("ticket-panel", tickets.admin, other, panel=2)).last
    assert (await tickets.service.panels())[1]["channel_id"] == other.id
    assert "does not exist" in (await tickets.command("ticket-panel", tickets.admin, other, panel=99)).last


async def test_dropdown(tickets):
    message = await publish(tickets, style="dropdown", categories=[category("Billing"), category("Reports")])
    assert message.buttons == ["Billing", "Reports"]
    menu = tickets.bot._connection._view_store._views[None][(3, "tickets:menu")]
    menu._values = ["1"]
    chosen = await tickets.press("tickets:menu", tickets.owner, message.channel, message)
    assert chosen.modal.title == "Reports"
    ticket, _ = await finish(tickets, chosen)
    assert ticket["category_label"] == "Reports"
    # Clearing the choice must not leave a second listener behind.
    assert set(tickets.bot._connection._view_store._views) == {None}


async def finish(tickets, chosen):
    answer = await tickets.submit(chosen.modal, tickets.owner)
    room_id = int(answer.last.split("<#")[1].rstrip(">"))
    return await tickets.store.by_thread(room_id), tickets.guild.get_thread(room_id)


async def test_opening_message(tickets):
    greeting = "Hi {member}, {type} #{number} @everyone"
    message = await publish(tickets, categories=[category("Billing", greeting=greeting)])
    ticket, thread = await open_from(tickets, message)
    first = thread.messages[0]
    assert f"Hi {tickets.owner.mention}, Billing #{ticket['id']}" in first.content and first.pinned
    assert first.allowed_mentions.everyone is False


# ------------------------------------------------------------- staff per type

async def test_staff_roles_per_type(tickets):
    billing = tickets.guild.role("Billing team")
    clerk = fakes.Member(tickets.guild, "Billie", roles=[billing])
    message = await publish(tickets, categories=[category("Billing", roles=[str(billing.id)]), category("Other")])
    _, thread = await open_from(tickets, message)
    first = thread.messages[0]
    assert billing.mention in first.content and tickets.staff_role.mention not in first.content
    assert first.allowed_mentions.roles == [billing]
    assert "Only support staff" in (await tickets.press("tickets:claim", tickets.staff, thread)).last
    assert "claimed this" in (await tickets.press("tickets:claim", clerk, thread)).last
    refused = await tickets.command("ticket add", tickets.staff, thread, member=tickets.stranger)
    assert "Only support staff" in refused.last

    _, thread = await open_from(tickets, message, tickets.stranger, slot=1)
    assert "Only support staff" in (await tickets.press("tickets:claim", clerk, thread)).last
    assert "claimed this" in (await tickets.press("tickets:claim", tickets.staff, thread)).last

    tickets.guild.roles.remove(billing)
    assert any("Billing" in p["text"] and "no longer" in p["text"] for p in await tickets.service.problems())


# ------------------------------------------------------------------- channels

async def test_channel_ticket_from_start_to_end(channels):
    tickets, (new, claimed, closed) = channels, channels.parents
    ticket, room = await open_from(tickets, tickets.message)
    assert ticket["kind"] == "channel" and room.category is new and room.name == "ticket-0001-robin"
    rights = room.permissions
    assert rights[tickets.guild.everyone].view_channel is False
    assert rights[tickets.owner].send_messages and rights[tickets.staff_role].view_channel
    assert tickets.stranger not in rights
    assert rights[tickets.guild.me].view_channel and rights[tickets.guild.me].manage_channels

    await tickets.command("ticket add", tickets.staff, room, member=tickets.stranger)
    assert room.permissions[tickets.stranger].view_channel

    assert "claimed this" in (await tickets.command("ticket claim", tickets.staff, room)).last
    assert room.category is claimed and room.name == "claimed-0001-alex"
    assert room.messages[0].embed.fields[2].value == tickets.staff.mention

    await tickets.confirm_close(tickets.owner, room)
    assert room.category is closed and room.messages[-1].buttons == ["Reopen", "Delete"]
    for member in (tickets.owner, tickets.stranger):
        assert room.permissions[member].send_messages is False and room.permissions[member].view_channel
    assert room.permissions[tickets.staff_role].send_messages and room.permissions[tickets.guild.me].send_messages

    assert "Only support staff" in (await tickets.press("tickets:reopen", tickets.owner, room)).last
    assert "is open again" in (await tickets.press("tickets:reopen", tickets.staff, room)).last
    assert room.category is new and room.name == "ticket-0001-robin" and room.permissions[tickets.owner].send_messages
    assert room.messages[0].embed.fields[2].value == "Nobody yet"

    await tickets.command("ticket remove", tickets.staff, room, member=tickets.stranger)
    assert tickets.stranger not in room.permissions
    assert "not a ticket" in (await tickets.command("ticket claim", tickets.staff, tickets.logs)).last


async def test_deleted_channel_closes_its_ticket(channels):
    ticket, room = await open_from(channels, channels.message)
    await room.delete()
    await channels.bot.get_cog("TicketsCog").on_guild_channel_delete(room)
    closed = await channels.store.get(ticket["id"])
    assert closed["status"] == "closed" and closed["close_reason"] == "The channel was deleted"


async def test_channel_problems(channels):
    new, claimed, closed = channels.parents
    new.deny(channels.guild.me, "manage_roles")
    pressed = await channels.press("tickets:open:0", channels.owner, channels.message.channel, channels.message)
    assert "Manage Roles" in pressed.last
    claimed.deny(channels.guild.me, "manage_channels")
    channels.guild.channels.remove(closed)
    text = " ".join(problem["text"] for problem in await channels.service.problems())
    assert "Manage Roles" in text and "In the category Claimed" in text and "closed tickets of Main no longer" in text

    channels.guild.channels.remove(new)
    pressed = await channels.press("tickets:open:0", channels.owner, channels.message.channel, channels.message)
    assert "no longer exists" in pressed.last


async def test_full_category(channels):
    for number in range(50):
        await channels.parents[0].create_text_channel(str(number), overwrites={}, reason="")
    pressed = await channels.press("tickets:open:0", channels.owner, channels.message.channel, channels.message)
    assert "no room" in pressed.last
    assert any("is full" in problem["text"] for problem in await channels.service.problems())


async def test_failed_move_does_not_stop_closing(channels, monkeypatch):
    ticket, room = await open_from(channels, channels.message)
    real = fakes.TextChannel.edit

    async def edit(self, **changes):
        if "category" in changes:
            raise fakes.forbidden()
        await real(self, **changes)

    monkeypatch.setattr(fakes.TextChannel, "edit", edit)
    await channels.confirm_close(channels.owner, room)
    assert (await channels.store.get(ticket["id"]))["status"] == "closed"


async def test_slow_rename_is_given_up(tickets, monkeypatch):
    ticket, thread = await tickets.open()
    monkeypatch.setattr(__import__(type(tickets.service).__module__, fromlist=["x"]), "RENAME_PATIENCE", 0.01)

    async def wait_for_rate_limit(self, **changes):
        await asyncio.sleep(60)

    monkeypatch.setattr(fakes.Thread, "edit", wait_for_rate_limit)
    assert "claimed this" in (await tickets.press("tickets:claim", tickets.staff, thread)).last
    assert (await tickets.store.get(ticket["id"]))["claimed_by"] == tickets.staff.id


# --------------------------------------------------------------------- limits

async def test_one_open_ticket_per_type(tickets):
    message = await publish(tickets, categories=[category("A"), category("B")])
    await tickets.plugin.settings.set("max_open_per_member", 5)
    await tickets.plugin.settings.set("one_per_type", True)
    await open_from(tickets, message, slot=0)
    again = await tickets.press("tickets:open:0", tickets.owner, message.channel, message)
    assert "of this type" in again.last
    await open_from(tickets, message, slot=1)
    await tickets.open()  # The same key in another panel is another type.


async def test_opening_many_in_a_row_means_waiting(tickets):
    await tickets.plugin.settings.set("max_open_per_member", 25)
    for _ in range(3):
        await tickets.open()
    assert "several tickets in a row" in (await tickets.press_panel(tickets.owner)).last
    await tickets.open(tickets.stranger)  # Nobody else has to wait.
    db = tickets.plugin.ctx.db
    await db.execute("UPDATE tickets SET created_at = created_at - 61")
    await tickets.open()
    assert "in a row" in (await tickets.press_panel(tickets.owner)).last
    await db.execute("UPDATE tickets SET created_at = created_at - 601")
    await tickets.open()


# -------------------------------------------------------- deleting, transcripts

async def test_only_closed_tickets_can_be_deleted_by_staff(tickets):
    ticket, thread = await tickets.open()
    assert "still open" in (await tickets.command("ticket delete", tickets.staff, thread)).last
    assert (await tickets.call("POST", "/ticket/delete", {"id": ticket["id"]}))[0] == 409
    await tickets.confirm_close(tickets.owner, thread)
    assert "Only support staff" in (await press_and_confirm(tickets, "tickets:delete", tickets.owner, thread)).last

    pressed = await tickets.press("tickets:delete", tickets.staff, thread)
    assert "No transcript" in pressed.last
    kept = await press_and_confirm(tickets, "tickets:delete", tickets.staff, thread, "cancel")
    assert "not deleted" in kept.last and thread.id in tickets.guild.all_threads
    assert "is deleted" in (await press_and_confirm(tickets, "tickets:delete", tickets.staff, thread)).last
    assert not tickets.guild.all_threads
    assert (await tickets.store.events(ticket["id"]))[-1]["kind"] == "deleted"
    assert "deleted" in tickets.logs.messages[-1].embed.title
    for path in ("/ticket/delete", "/ticket/reopen"):
        assert (await tickets.call("POST", path, {"id": ticket["id"]}))[0] == 409


async def test_commands_with_a_number_work_anywhere(tickets):
    ticket, thread = await tickets.open()
    await tickets.confirm_close(tickets.owner, thread)
    number = ticket["id"]
    refused = await tickets.command("ticket reopen", tickets.owner, tickets.logs, number=number)
    assert "Only support staff" in refused.last
    assert "open again" in (await tickets.command("ticket reopen", tickets.staff, tickets.logs, number=number)).last
    assert not thread.archived
    assert "does not exist" in (await tickets.command("ticket reopen", tickets.staff, tickets.logs, number=99)).last


async def with_transcripts(tickets):
    channel = tickets.guild.channel("transcripts")
    await tickets.plugin.settings.set("transcript_channel_id", channel.id)
    return channel


async def test_transcript(tickets):
    channel = await with_transcripts(tickets)
    ticket, thread = await tickets.open(subject="<b>Help</b>", description="From the form")
    said = fakes.Message(thread, "<script>alert(1)</script>")
    said.author = tickets.owner
    thread.messages.append(said)
    await tickets.confirm_close(tickets.staff, thread)
    status, body = await tickets.call("POST", "/ticket/delete", {"id": ticket["id"]})
    assert status == 200 and body["transcript"] is True

    post = channel.messages[-1]
    assert post.file.filename == "ticket-0001.html"
    page = post.file.fp.read().decode()
    assert "&lt;script&gt;alert(1)" in page and "<script" not in page and "<b>Help" not in page
    assert "From the form" in page and "default-src 'none'" in page
    assert "Opened by" in page and "Robin: 1" in page and "Ticket closed by" in page
    assert "Robin: 1" in post.embed.fields[-1].value
    assert "Dashboard" in [field.value for field in post.embed.fields]
    await tickets.registry.unload("tickets")
    assert b"alert(1)" not in (tickets.doppler.savedata / "plugins/tickets/data.db").read_bytes()


@pytest.mark.parametrize("problem", ["permission", "sending", "size", "gone"])
async def test_ticket_is_kept_when_its_transcript_fails(tickets, problem):
    channel = await with_transcripts(tickets)
    ticket, thread = await tickets.open()
    await tickets.confirm_close(tickets.staff, thread)
    if problem == "permission":
        channel.deny(tickets.guild.me, "attach_files")
    elif problem == "sending":
        channel.send_error = fakes.forbidden()
    elif problem == "size":
        tickets.guild.filesize_limit = 10
    else:
        tickets.guild.channels.remove(channel)
    status, body = await tickets.call("POST", "/ticket/delete", {"id": ticket["id"]})
    assert status in (409, 502) and "not deleted" in body["message"]
    assert thread.id in tickets.guild.all_threads
    assert not (await tickets.store.get(ticket["id"]))["thread_deleted"]


async def test_large_transcript_is_zipped(tickets):
    channel = await with_transcripts(tickets)
    ticket, thread = await tickets.open()
    thread.messages += [fakes.Message(thread, "x" * 1000) for _ in range(50)]
    await tickets.confirm_close(tickets.staff, thread)
    tickets.guild.filesize_limit = 20_000
    assert (await tickets.call("POST", "/ticket/delete", {"id": ticket["id"]}))[0] == 200
    assert channel.messages[-1].file.filename == "ticket-0001.zip"
