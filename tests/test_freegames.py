"""Free Games Alert: reading the websites, the daily message, commands and the page's endpoints."""

import asyncio
import importlib
import json
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord
import fakes
import pytest
from conftest import ROOT

NOW = int(datetime(2027, 1, 1, 12, tzinfo=UTC).timestamp())
DAY = 86400


def iso(seconds):
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def epic(title, slug="a-game", start=-DAY, end=DAY, left=0, price="$19.99", now=NOW, **more):
    offer = {"startDate": iso(now + start), "endDate": iso(now + end), "discountSetting": {"discountPercentage": left}}
    return {
        "title": title, "offerType": "BASE_GAME", "productSlug": None, "offerMappings": [{"pageSlug": slug}],
        "catalogNs": {"mappings": None}, "categories": [{"path": "freegames"}],
        "keyImages": [{"type": "OfferImageWide", "url": "https://cdn1.epicgames.com/wide.jpg"}],
        "price": {"totalPrice": {"fmtPrice": {"originalPrice": price}}},
        "promotions": {"promotionalOffers": [{"promotionalOffers": [offer]}], "upcomingPromotionalOffers": []},
    } | more


def epic_answer(*items):
    return {"data": {"Catalog": {"searchStore": {"elements": list(items)}}}}


def steam_row(number, title, percent=100, price="$9.99"):
    return f"""<a href="https://store.steampowered.com/app/{number}/x/?snr=1" data-ds-appid="{number}"
      class="search_result_row"><div><img src="https://shared.akamai.steamstatic.com/{number}.jpg?t=1"></div>
      <span class="title">{title}</span><div class="discount_block" data-discount="{percent}">
      <div class="discount_pct">-{percent}%</div><div class="discount_original_price">{price}</div></div></a>"""


def steam_answer(*rows):
    return {"success": 1, "results_html": "".join(rows), "total_count": len(rows)}


def power(title, platforms="PC, Steam", number=1, **more):
    return {
        "id": number, "title": title, "worth": "$4.99", "image": "https://www.gamerpower.com/offers/1b/a.jpg",
        "open_giveaway_url": f"https://www.gamerpower.com/open/{number}", "type": "Game", "platforms": platforms,
        "end_date": "N/A", "status": "Active", "gamerpower_url": "https://www.gamerpower.com/a",
    } | more


def words(message):
    """All text of a message."""
    view = getattr(message, "view", message)
    assert view.content_length() <= 4000 and view.to_components()
    return "\n".join(item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay))


def parts(message, kind):
    return [item for item in message.view.walk_children() if isinstance(item, kind)]


class Harness:
    """The plugin with made-up websites instead of the real ones."""

    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.channel = self.guild.channel("free-games")
        self.role = self.guild.role("Gamers")
        self.staff = fakes.Member(self.guild, "Alex", manage_guild=True)
        self.emojis, self.emoji_error = [], None
        now = int(time.time())
        self.answers = {
            "epicgames": epic_answer(epic("Lantern", "lantern", now=now)),
            "998": steam_answer(steam_row(10, "Moss &amp; Co")), "21": steam_answer(steam_row(11, "Moss Hats")),
            "gamerpower": [power("Burrow (IndieGala) Giveaway", "PC, DRM-Free", 5)],
        }

        async def fetch():
            if self.emoji_error:
                raise self.emoji_error
            return list(self.emojis)

        async def create(*, name, image):
            assert image.startswith(b"\x89PNG") and len(image) < 256 * 1024 and 2 <= len(name) <= 32
            self.emojis.append(discord.PartialEmoji(name=name, id=fakes.next_id()))
            return self.emojis[-1]

        self.bot.fetch_application_emojis, self.bot.create_application_emoji = fetch, create

    plugin = property(lambda self: self.doppler.registry.loaded["freegames"].instance)
    service = property(lambda self: self.plugin.service)

    def module(self, name):
        return importlib.import_module(type(self.plugin).__module__.rpartition(".")[0] + "." + name)

    async def load(self):
        assert await self.doppler.registry.load("freegames"), self.doppler.registry.errors
        source_error = self.module("errors").SourceError

        async def answer(url, params=None):
            category = (params or {}).get("category1")
            answer = self.answers[next(key for key in self.answers if key in url or key == category)]
            if isinstance(answer, str):
                raise source_error(answer)
            return 200, answer

        self.service.web.json = answer
        # The tests decide when the clock ticks.
        self.service._task.cancel()
        return self

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/freegames{path}", **options) as response:
            return response.status, await response.json()

    async def command(self, name, user=None):
        interaction = fakes.Interaction(user or self.staff, self.channel)
        views = []

        async def send(content=None, *, view=None, **options):
            assert not (content and view)
            views.append(view)
            interaction.answers.append(content)

        interaction.followup.send = send
        cog = self.bot.get_cog("GamesCog")
        command = {command.name: command for command in cog.walk_app_commands()}[name]
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last, views[-1] if views else None

    def forget(self):
        """Ask the websites again."""
        self.service._asked.clear()

    async def due(self):
        return int((await self.service.store.state())["due"])


@pytest.fixture
async def games(doppler, http):
    doppler.install(ROOT / "freegames")
    return await Harness(doppler, http).load()


@pytest.fixture
async def ready(games):
    """With a channel, and a first tick that only plans."""
    await games.set(channel_id=games.channel.id)
    await games.service.tick()
    assert games.channel.messages == []
    return games


# ----------------------------------------------------------------- websites


async def test_epic_lists_only_what_is_free_now(games):
    read = games.module("sources").read_epic
    upcoming = epic("Mystery Game 17")
    upcoming["promotions"] = {"promotionalOffers": [], "upcomingPromotionalOffers": [{"promotionalOffers": []}]}
    found = read(epic_answer(
        epic("Lantern", "lantern"), epic("Half price", left=50), epic("Later", start=10, end=DAY),
        epic("Over", end=-10), upcoming, epic("No promotion", promotions=None), None, {"title": 5},
        epic("A set", "a-set", categories=[{"path": "bundles"}]), epic("Free anyway", price="0", offerMappings=[]),
        epic("Old", offerMappings=None, productSlug="old-game/home"), epic("Hats", offerType="ADD_ON"),
    ), NOW)
    assert [game.title for game in found] == ["Lantern", "A set", "Free anyway", "Old", "Hats"]
    assert found[0].url == "https://store.epicgames.com/en-US/p/lantern"
    assert (found[0].worth, found[0].ends, found[0].image) == (
        "$19.99", NOW + DAY, "https://cdn1.epicgames.com/wide.jpg")
    assert found[1].url.endswith("/bundles/a-set")
    assert found[2].url.endswith("/free-games") and found[2].worth == ""
    assert found[3].url.endswith("/p/old-game")
    assert [game.extra for game in found] == [False, False, False, False, True]


async def test_steam_lists_only_full_discounts(games):
    read = games.module("sources").read_steam
    found = read(steam_answer(steam_row(1, "Cheap", 80), steam_row(222, "Moss &amp; Co"), steam_row(3, "")), False)
    assert [(game.title, game.url, game.worth) for game in found] == [
        ("Moss & Co", "https://store.steampowered.com/app/222/", "$9.99")]
    assert found[0].image == "https://shared.akamai.steamstatic.com/222.jpg?t=1"
    assert read({"results_html": "\r\n", "total_count": 0}, False) == []


@pytest.mark.parametrize(("title", "platforms", "expected"), [
    # Titles as GamerPower writes them.
    ("Anna's Quest (GOG) Giveaway", "PC, GOG", ("Anna's Quest", ["gog"])),
    ("Dire Echo (itchio) Giveaway", "PC, DRM-Free", ("Dire Echo", ["itchio"])),
    ("Calm (Itch.io) Giveaway", "PC, Itch.io", ("Calm", ["itchio"])),
    ("Exit Limbo: Opening (IndieGala) Giveaway", "PC, DRM-Free", ("Exit Limbo: Opening", ["indiegala"])),
    ("Calico (Mobile) Giveaway", "Android, iOS", ("Calico", ["android", "ios"])),
    ("Pack Steam Key Giveaway", "PC, Steam", ("Pack", ["steam"])),
    ("Express (Steam) DLC Giveaway", "PC, Steam", ("Express", ["steam"])),
    ("Blob (Epic Games) Giveaway", "PC, Epic Games Store", ("Blob", ["epic"])),
    ("Blob Giveaway", "Playstation 4, Playstation 5, Xbox One, Xbox Series X|S",
     ("Blob", ["playstation", "xbox"])),
    ("Blob Giveaway", "PC, Battle.net", ("Blob", ["battlenet"])),
    ("Blob Giveaway", "PC, Origin", ("Blob", ["ea"])),
    ("Blob Giveaway", "PC, Ubisoft", ("Blob", ["ubisoft"])),
    ("Blob Giveaway", "Nintendo Switch", ("Blob", ["switch"])),
    ("Blob (Remastered) Giveaway", "PC, Steam", ("Blob (Remastered)", ["steam"])),
    ("Blob (Humble Bundle) Giveaway", "PC, DRM-Free", ("Blob", ["other"])),
    ("Steamy Seagull", "PC", ("Steamy Seagull", ["other"])),
    ("Giveaway", "PC, Steam", ("Giveaway", ["steam"])),
])
async def test_gamerpower_titles_and_stores(games, title, platforms, expected):
    found = games.module("sources").read_gamerpower([power(title, platforms)], NOW)
    assert (found[0].title, [game.store for game in found]) == expected
    assert found[0].key is ("Key" in title)
    assert found[0].where == ("Humble Bundle" if "Humble" in title else "")


async def test_gamerpower_leaves_out_what_cannot_be_used(games):
    read = games.module("sources").read_gamerpower
    assert read([
        power("Beta", type="Early Access"), power("Gone", status="Expired"),
        power("Over", end_date="2026-12-31 23:59:00"),
        power("Bad link", open_giveaway_url="javascript:alert(1)", gamerpower_url="https://evil.example/"),
        power("Bad host", open_giveaway_url="https://gamerpower.com.evil.example/", gamerpower_url=None),
        power("Breaks out", gamerpower_url=1, open_giveaway_url="https://www.gamerpower.com/a)[x](https://evil.example"),
        power(None), "text", None,
    ], NOW) == []
    game = read([power("Hats", type="DLC", worth="N/A", end_date="2027-01-02 00:00:00", image="http://x/")], NOW)[0]
    assert (game.extra, game.worth, game.ends, game.image) == (True, "", NOW + DAY // 2, "")


async def test_unknown_forms_are_errors(games):
    sources, error = games.module("sources"), games.module("errors").SourceError
    for read in (lambda: sources.read_epic({"data": None}, NOW), lambda: sources.read_steam([], False),
                 lambda: sources.read_steam({"results_html": "<p>new design</p>", "total_count": 3}, False),
                 lambda: sources.read_gamerpower({"status": 0}, NOW)):
        with pytest.raises(error):
            read()


async def test_same_game_from_two_websites_is_listed_once(games):
    sources = games.module("sources")
    merged = sources.merge(
        sources.read_steam(steam_answer(steam_row(1, "Moss: Courier", price="")), False)
        + sources.read_gamerpower([power("Moss Courier (Steam) Giveaway", end_date="2027-01-05 00:00:00"),
                                   power("Moss Courier (GOG) Giveaway")], NOW))
    assert [(game.store, game.worth) for game in merged] == [("steam", "$4.99"), ("gog", "$4.99")]
    assert merged[0].url.startswith("https://store.steampowered.com/") and merged[0].ends


async def test_requests_over_http(games, doppler):
    """The real client, against a server on this computer."""
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    async def answer(request):
        kind = request.match_info["kind"]
        if kind == "away":
            raise web.HTTPFound("/fine")
        bodies = {"fine": '{"a": 1}', "broken": "<html>", "large": " " * 9_000_000}
        return web.Response(text=bodies.get(kind, ""), status=500 if kind == "error" else 200)

    app = web.Application()
    app.router.add_get("/{kind}", answer)
    client = games.module("web").Web()
    async with TestServer(app) as server:
        assert await client.json(str(server.make_url("/fine")), {"q": "1"}) == (200, {"a": 1})
        for kind in ("broken", "large", "error", "away"):
            with pytest.raises(games.module("errors").SourceError):
                await client.json(str(server.make_url(f"/{kind}")))
    with pytest.raises(games.module("errors").SourceError):
        await client.json("http://127.0.0.1:1/")
    await client.close()


# ------------------------------------------------------------- the message


async def test_daily_message(ready):
    await ready.set(role_id=ready.role.id)
    due = await ready.due()
    await ready.service.tick(due - 1)
    assert ready.channel.messages == []
    await ready.service.tick(due + 5)
    await ready.service.tick(due + 30)
    (message,) = ready.channel.messages
    assert message.content is None and message.embed is None and message.allowed_mentions.roles == [ready.role]
    text = words(message)
    today = datetime.now(UTC)
    assert text.startswith(f"{ready.role.mention}\n# {today:%A}, {today.day} {today:%B %Y}\n### ")
    assert len(parts(message, discord.ui.Separator)) == 4   # Before every store and after the last one.
    logos = {emoji.name.removeprefix("freegames_v1_"): str(emoji) for emoji in ready.emojis}
    assert set(logos) == {"epic", "steam", "indiegala"}
    assert f"### {logos['epic']} Epic Games Store\n1️⃣ **[Lantern](https://store.epicgames.com/en-US/p/lantern)**" in text
    assert f"### {logos['steam']} Steam\n1️⃣ **[Moss & Co]" in text and "~~$9.99~~" in text
    assert f"### {logos['indiegala']} IndieGala" in text and "https://www.gamerpower.com)" in text
    assert "Moss Hats" not in text
    assert "-# 3 offers in 3 stores" in text
    assert parts(message, discord.ui.MediaGallery)[0].items[0].media.url == "https://cdn1.epicgames.com/wide.jpg"
    assert await ready.due() > due + 80000

    # The next day repeats what is still free and uploads no logo twice.
    ready.answers["gamerpower"].append(power("Fresh (GOG) Giveaway", number=6))
    ready.forget()
    await ready.service.tick(await ready.due())
    assert len(ready.channel.messages) == 2 and len(ready.emojis) == 4
    assert "Fresh" in words(ready.channel.messages[1]) and "Lantern" in words(ready.channel.messages[1])


async def test_only_new_games(ready):
    await ready.set(only_new=True, extras=True, replace=True)
    await ready.service.tick(await ready.due())
    assert "Moss Hats" in words(ready.channel.messages[0])
    await ready.service.tick(await ready.due())
    assert len(ready.channel.messages) == 1
    ready.answers["998"] = steam_answer(steam_row(10, "Moss &amp; Co"), steam_row(12, "Second"))
    ready.forget()
    await ready.service.tick(await ready.due())
    (message,) = ready.channel.messages   # The previous one is deleted.
    assert "Second" in words(message) and "Moss" not in words(message)


async def test_failed_websites_are_tried_again(ready):
    ready.answers["gamerpower"] = "www.gamerpower.com took too long to answer."
    due = await ready.due()
    await ready.service.tick(due)
    await ready.service.tick(due + 60)
    assert ready.service._attempts == 1 and ready.channel.messages == []
    assert "took too long" in (await ready.call("GET", "/overview"))[1]["trouble"][0]
    for minutes in (10, 20):
        ready.forget()
        await ready.service.tick(due + minutes * 60)
    (message,) = ready.channel.messages   # With what the others gave.
    assert "Lantern" in words(message) and "GamerPower" not in words(message)
    assert await ready.due() > due + 80000 and ready.service.problem == ""


async def test_discord_refuses(ready):
    due = await ready.due()
    ready.channel.send_error = fakes.forbidden()
    await ready.service.tick(due)
    assert await ready.due() == due and "does not let" in ready.service.problem
    ready.channel.send_error = None
    await ready.service.tick(due + 600)
    assert len(ready.channel.messages) == 1 and ready.service.problem == ""


async def test_gives_up_until_the_next_day(ready):
    due = await ready.due()
    ready.channel.deny(ready.guild.me, "embed_links")
    for attempt in range(24):
        await ready.service.tick(due + attempt * 600)
    assert await ready.due() > due + 80000 and ready.service._attempts == 0
    assert "Embed Links" in ready.service.problem


async def test_database_trouble_after_sending_does_not_post_twice(ready, monkeypatch):
    async def broken(*args):
        raise RuntimeError("disk full")

    due = await ready.due()
    monkeypatch.setattr(ready.service.store, "mark", broken)
    for minutes in (0, 10, 20):
        await ready.service.tick(due + minutes * 60)
    assert len(ready.channel.messages) == 1


async def test_logos_are_optional(ready):
    ready.emoji_error = fakes.http_error(discord.HTTPException, 500)
    await ready.service.tick(await ready.due())
    assert "### Epic Games Store\n" in words(ready.channel.messages[0])


async def test_changed_plan_and_restart(ready):
    due = await ready.due()
    await ready.doppler.registry.unload("freegames")
    await ready.load()
    await ready.service.tick(due - 10)
    assert await ready.due() == due
    await ready.set(time="03:00", timezone="Asia/Tokyo")
    await ready.service.tick(due + 10)   # The old time no longer counts.
    assert ready.channel.messages == []
    assert datetime.fromtimestamp(await ready.due(), ZoneInfo("Asia/Tokyo")).hour == 3
    await ready.service.tick(await ready.due() + 3 * 3600)   # Offline at that time.
    assert len(ready.channel.messages) == 1


async def test_next_time_follows_the_clock(games):
    next_time, berlin = games.module("service").next_time, ZoneInfo("Europe/Berlin")
    before = datetime(2027, 3, 27, 17, tzinfo=berlin).timestamp()   # Summer time starts the next night.
    assert next_time("17:00", berlin, before) - before == 23 * 3600
    assert next_time("17:00", UTC, NOW) - NOW == 5 * 3600
    zone = games.module("service").zone
    assert zone("utc") is UTC and zone("Mars/Base") is None and zone("../etc") is None and zone("Europe") is None


async def test_message_never_gets_too_long(games):
    compose, sources = games.module("messages").compose, games.module("sources")
    stores = games.module("stores").STORES
    many = [sources.Game(store, f"{index} [x](http://evil) @everyone {'*_' * 60}",
                         "https://www.gamerpower.com/open/" + "a" * 150, "$9.99", NOW, key=True)
            for store in stores for index in range(20)]
    logos = dict.fromkeys(stores, "<:freegames_v1_playstation:1234567890123456789>")
    role = SimpleNamespace(mention="<@&1234567890123456789>")
    view = compose(many, {game.id for game in many}, logos, role=role, today=datetime(2027, 9, 29, tzinfo=UTC).date(),
                    most=20, picture=True, credit=True)
    text = words(view)   # Also checks the length.
    assert "# Wednesday, 29 September 2027" in text
    assert all(f"> {shop.name}\n" in text for shop in stores.values())
    assert "@everyone" not in text and "http://evil" not in text and "[x]" not in text and "more" in text


async def test_numbers(games):
    number = games.module("messages").number
    assert [number(value) for value in (1, 9, 10, 12)] == ["1️⃣", "9️⃣", "🔟", "1️⃣2️⃣"]


# -------------------------------------------------------- commands, endpoints


async def test_commands(ready):
    _, view = await ready.command("free-games", fakes.Member(ready.guild, "Kim"))
    assert "Lantern" in words(view) and ready.channel.messages == []
    answer, _ = await ready.command("free-games-post", fakes.Member(ready.guild, "Kim"))
    assert "Manage Server" in answer and ready.channel.messages == []
    await ready.set(role_id=ready.role.id)
    answer, _ = await ready.command("free-games-post")
    assert answer == "✅ Posted in #free-games."
    assert "<@&" not in words(ready.channel.messages[0])
    await ready.set(**{f"store_{store}": False for store in ready.module("stores").STORES})
    assert "No games are free" in (await ready.command("free-games"))[0]


async def test_page(ready):
    status, body = await ready.call("GET", "/overview")
    json.dumps(body, allow_nan=False)
    assert status == 200 and body["connected"] and body["channel"] == "free-games" and body["trouble"] == []
    assert body["next_at"] == await ready.due() and body["posted_at"] is None
    assert [game["title"] for game in body["games"]] == ["Lantern", "Moss & Co", "Burrow"]
    status, body = await ready.call("POST", "/stores", {"store": "epic", "enabled": False})
    epic_store = body["stores"][0]
    assert epic_store == {"id": "epic", "name": "Epic Games Store", "enabled": False, "count": 1}
    assert [game["title"] for game in body["games"]] == ["Moss & Co", "Burrow"]
    assert await ready.call("POST", "/post") == (200, {"channel": "free-games"})
    assert "Lantern" not in words(ready.channel.messages[0])
    for bad in ({"store": "x", "enabled": True}, {"store": "epic", "enabled": 1}, {"store": []}, []):
        assert (await ready.call("POST", "/stores", bad))[0] == 400
    logos = (await ready.call("GET", "/logos"))[1]["logos"]
    assert set(logos) == set(ready.module("stores").STORES)


async def test_settings_on_the_page(games):
    _, body = await games.call("GET", "/settings")
    assert [field["key"] for field in body["fields"]] == [
        "channel_id", "time", "timezone", "role_id", "only_new", "extras", "per_store", "picture", "replace"]
    status, body = await games.call("PUT", "/settings", {"values": {"timezone": "Mars/Base", "time": "08:00"}})
    assert status == 400 and "time zone" in body["message"]
    assert await games.plugin.settings.get("time") == "17:00"
    values = {"timezone": "Europe/Berlin", "channel_id": str(games.channel.id)}
    assert (await games.call("PUT", "/settings", {"values": values}))[0] == 200
    assert (await games.call("PUT", "/settings", {"values": {"store_epic": False}}))[0] == 400
    assert (await games.call("GET", "/overview"))[1]["next_at"]
    assert "Choose a channel" not in str((await games.call("GET", "/overview"))[1]["trouble"])


async def test_post_without_a_channel(games):
    status, body = await games.call("POST", "/post")
    assert status == 400 and "Choose a channel" in body["message"]
    await games.service.tick()
    assert "due" not in await games.service.store.state()


async def test_not_connected_yet(games):
    games.bot.online.clear()
    status, body = await games.call("GET", "/overview")
    assert status == 200 and not body["connected"] and body["games"]
    await games.service.tick()


async def test_untrusted_source(doppler, http):
    doppler.install(ROOT / "freegames")
    doppler.set_trusted(False)
    harness = await Harness(doppler, http).load()
    assert (await harness.call("GET", "/overview"))[0] == 404
    assert [setting.key for setting in harness.plugin.settings.schema if setting.hidden] == ["auto_setup"]
    await harness.set(channel_id=harness.channel.id)
    await harness.service.tick()
    await harness.service.tick(await harness.due())
    assert len(harness.channel.messages) == 1


async def test_requests_run_once_and_are_reused(games):
    asked, answer = [], games.service.web.json

    async def count(url, params=None):
        asked.append(url)
        await asyncio.sleep(0)
        return await answer(url, params)

    games.service.web.json = count
    await asyncio.gather(*(games.service.collect() for _ in range(5)))
    await games.service.collect(force=True)
    assert len(asked) == 4   # Epic, Steam twice and GamerPower.


async def test_a_newer_database_is_refused(doppler, games):
    await games.plugin.ctx.db.execute("PRAGMA user_version = 99")
    await doppler.registry.unload("freegames")
    assert not await doppler.registry.load("freegames")
    assert doppler.bot.get_cog("GamesCog") is None


async def test_fixture_matches_the_answers(ready):
    sample = json.loads((ROOT / "tests/fixtures/freegames.json").read_text())["endpoints"]
    overview = (await ready.call("GET", "/overview"))[1]
    assert sample["GET /overview"].keys() == overview.keys()
    for name in ("stores", "games"):
        assert sample["GET /overview"][name][0].keys() == overview[name][0].keys()
    assert sample["GET /logos"] == (await ready.call("GET", "/logos"))[1]
    fields = (await ready.call("GET", "/settings"))[1]["fields"]
    for mine, real in zip(sample["GET /settings"]["fields"], fields, strict=True):
        assert {key: mine[key] for key in ("key", "type", "label", "description")} == {
            key: real[key] for key in ("key", "type", "label", "description")}
