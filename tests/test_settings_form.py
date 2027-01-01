"""The settings on the pages of Tickets and Verifier, which share settings_form.py."""

import discord
import fakes
import pytest
from conftest import ROOT

from dopplerbot import database

TEMPLATE = ROOT / "template" / "settings_form.py.tmpl"
COPIES = sorted(ROOT.glob("*/settings_form.py"))


class Voice(discord.VoiceChannel):
    category = None

    def __init__(self, guild, name):
        self.guild, self.id, self.name = guild, fakes.next_id(), name

    def permissions_for(self, who):
        return discord.Permissions.all()


async def generated_form(doppler, plugin_id):
    """The settings Doppler would show in its own form, and every stored value."""
    entry = next(entry for entry in await doppler.registry.describe() if entry["id"] == plugin_id)
    return [field["key"] for field in entry["settings_schema"]], entry["values"]


async def fields(harness):
    status, body = await harness.call("GET", "/settings")
    assert status == 200
    return {field["key"]: field for field in body["fields"]}


async def save(harness, **values):
    return await harness.call("PUT", "/settings", {"values": values})


def choices(field):
    return [choice["value"] for choice in field["choices"]]


@pytest.mark.parametrize("copy", COPIES, ids=lambda path: path.parent.name)
def test_copies_match_the_template(copy):
    assert copy.read_text(encoding="utf-8") == TEMPLATE.read_text(encoding="utf-8")


@pytest.mark.parametrize("plugin_id", ["tickets", "verifier"])
async def test_update_keeps_values_and_moves_the_form(doppler, plugin_id):
    stored = {
        "tickets": {"ticket_channel_id": "1234567890123456789", "auto_close_hours": "48", "max_open_per_member": "3"},
        "verifier": {"verified_role_id": "1234567890123456789", "check": "button", "hold_without_avatar": "true"},
    }[plugin_id]
    for key, value in stored.items():  # As an earlier version left them.
        await database.set_settings(key, value, plugin_id)
    doppler.install(ROOT / plugin_id)

    # Without trust there is no page, so Doppler's form has to stay.
    doppler.set_trusted(False)
    assert await doppler.registry.load(plugin_id)
    shown, before = await generated_form(doppler, plugin_id)
    assert shown == [key for key in before if key != "auto_setup"]

    doppler.set_trusted(True)
    assert await doppler.registry.reload(plugin_id)
    shown, after = await generated_form(doppler, plugin_id)
    assert shown == [] and after == before
    rows = await database.get_settings_by_category(plugin_id)
    assert {key: rows[key] for key in stored} == stored

    doppler.set_trusted(False)
    assert await doppler.registry.reload(plugin_id)
    assert (await generated_form(doppler, plugin_id))[0] == [key for key in before if key != "auto_setup"]


async def test_page_shows_and_saves_every_setting(tickets, verifier):
    for harness in (tickets, verifier):
        assert list(await fields(harness)) == [
                setting.key for setting in harness.plugin.SETTINGS if setting.key != "auto_setup"]
    shown = await fields(tickets)
    assert shown["ticket_channel_id"]["value"] == str(tickets.support.id)
    assert str(tickets.logs.id) in choices(shown["ticket_channel_id"])

    status, body = await save(tickets, support_role_id="0", max_open_per_member=5)
    assert status == 200 and body["problems"] == 1  # No support role.
    config = await tickets.service.config()
    assert (config["support_role_id"], config["max_open"]) == (0, 5)
    assert config["ticket_channel_id"] == tickets.support.id
    assert (await fields(tickets))["max_open_per_member"]["value"] == 5

    role = str(verifier.role.id)
    status, body = await save(verifier, check="button", hold_without_avatar=True, verified_role_id=role)
    assert status == 200 and body["problems"] == 0
    config = await verifier.service.config()
    assert config["check"] == "button" and config["hold_without_avatar"]
    assert config["verified_role_id"] == verifier.role.id


@pytest.mark.parametrize("key, value", [
    ("max_open_per_member", 0), ("max_open_per_member", 26), ("max_open_per_member", True),
    ("max_open_per_member", "3"), ("max_open_per_member", 1.5), ("max_open_per_member", None),
    ("ticket_channel_id", 0), ("ticket_channel_id", "1"), ("ticket_channel_id", ""), ("ticket_channel_id", None),
    ("nope", "1"), ("discord_bot_token", "x"),
])
async def test_wrong_values_change_nothing(tickets, key, value):
    before = await tickets.plugin.settings.all()
    status, body = await save(tickets, **{"auto_close_hours": 24, key: value})
    assert status == 400 and body["message"]
    assert await tickets.plugin.settings.all() == before


async def test_wrong_kinds_are_refused(verifier):
    for change in ({"check": "none"}, {"check": 1}, {"hold_without_avatar": "true"}, {"hold_without_avatar": 1}):
        assert (await save(verifier, **change))[0] == 400
    for body in ({}, {"values": []}, {"values": None}):
        assert (await verifier.call("PUT", "/settings", body))[0] == 400


async def test_only_usable_channels_and_roles(doppler, tickets, verifier):
    lounge = Voice(doppler.guild, "Lounge")
    doppler.guild.channels.append(lounge)
    everyone, booster = doppler.guild.everyone, doppler.guild.role("Booster")
    booster.managed = True

    # A summary can go to the chat of a voice channel; a ticket cannot.
    assert (await save(tickets, ticket_channel_id=str(lounge.id)))[0] == 400
    assert (await save(tickets, log_channel_id=str(lounge.id)))[0] == 200
    # Discord does not let a bot give out roles that belong to an integration.
    assert (await save(verifier, verified_role_id=str(booster.id)))[0] == 400
    assert (await save(verifier, reviewer_role_id=str(booster.id)))[0] == 200
    for harness, key in ((tickets, "support_role_id"), (verifier, "verified_role_id")):
        assert str(everyone.id) not in choices((await fields(harness))[key])
        assert (await save(harness, **{key: str(everyone.id)}))[0] == 400


async def test_deleted_channel_stays_visible_and_does_not_block_other_changes(tickets):
    gone = str(tickets.logs.id)
    tickets.guild.channels.remove(tickets.logs)
    log = (await fields(tickets))["log_channel_id"]
    assert log["value"] == gone and "deleted" in log["choices"][-1]["label"]
    assert (await save(tickets, max_open_per_member=2))[0] == 200
    assert (await fields(tickets))["log_channel_id"]["value"] == gone


async def test_values_that_doppler_did_not_check(verifier):
    await verifier.set(min_account_days=-5, rush_joins=10**9, check="nonsense")
    shown = await fields(verifier)
    assert (shown["min_account_days"]["value"], shown["rush_joins"]["value"]) == (0, 1000)
    assert shown["check"]["value"] == "emoji"


async def test_not_connected_yet(tickets):
    tickets.bot.online.clear()
    status, body = await tickets.call("GET", "/settings")
    assert status == 200 and body["connected"] is False
    channel = body["fields"][0]
    assert channel["value"] == str(tickets.support.id) and channel["value"] in choices(channel)
    assert (await save(tickets, ticket_channel_id=str(tickets.logs.id)))[0] == 503
    assert (await save(tickets, ticket_channel_id="0", max_open_per_member=2))[0] == 200
