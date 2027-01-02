"""Games without coins, which is how every server starts, and the two switches that bring coins in."""

import random
import re
import sqlite3

import discord
import fakes
import pytest
from conftest import ROOT
from test_games import CASINO, Harness, buttons, games, rules, text  # noqa: F401
from test_games_more import due, menus, write

# Nothing in a game that is played for fun may sound like betting.
MONEY = re.compile(r"\b(coins?|bets?|cash|price|pays?|paid|wallet)\b|\*\* loses|🔞", re.IGNORECASE)


def clean(view):
    words = [text(view), *(button.label or "" for button in buttons(view).values())]
    words += [f"{option.label} {option.description}" for item in view.walk_children()
              if isinstance(item, discord.ui.Select) for option in item.options]
    assert not MONEY.search("\n".join(words)), "\n".join(words)


@pytest.fixture
async def fun(games):  # noqa: F811
    await games.set(gambling=False, prizes=False)
    return games


@pytest.mark.parametrize("game", CASINO)
async def test_every_casino_game_without_coins(fun, game):
    robin, luck = await fun.member(coins=0), random.Random(game)
    fun.rig()
    opened = await fun.command(robin, play=game)
    assert opened.last is None, opened.last
    clean(opened.shown)
    assert not {"bet", "half", "double"} & set(buttons(opened.shown))
    session = fun.session(robin)
    for _ in range(30):
        view = (await session._render())[0]
        usable = [action for action, button in buttons(view).items() if not button.disabled and action != "numbers"]
        if game == "roulette" and session.phase == "bet" and not session.chips:
            pressed = await fun.press(robin, "place", luck.choice(("red", "dozen2", "column1")))
        elif game == "baccarat" and not session.side:
            pressed = await fun.press(robin, "side", "banker")
        elif game == "horserace" and session.phase == "bet" and not session.ready():
            pressed = await fun.press(robin, "horse", luck.choice("012345"))
        elif session.phase != "play" and "play" in usable:
            pressed = await fun.press(robin, "play")
        else:
            pressed = await fun.press(robin, luck.choice([a for a in usable if a != "undo"]))
        assert pressed.last is None, pressed.last
        clean(pressed.shown)
    row = await fun.store.total(robin.id, game)
    assert row["played"] >= 3 and row["staked"] == row["returned"] == row["best"] == 0
    assert row["longest"] <= row["won"] and (row["times"] > 100) == (row["won"] > 0)
    assert await fun.coins(robin) == 0 and not await fun.store.open_rounds()
    _, page = await fun.call("GET", "/history")
    assert page["total"] == row["played"] and not any(one["stake"] or one["payout"] for one in page["rounds"])
    if session.task:
        session.task.cancel()


async def test_a_win_shows_the_multiplier_and_the_streak(fun):
    robin = await fun.member(coins=5)
    fun.rig(choices=lambda names, weights, k: ["seven"] * k)
    await fun.command(robin, play="slots")
    for _ in range(2):
        won = await fun.press(robin, "play")
    assert "Robin** wins with **250×**!" in text(won.shown) and "2 in a row" in text(won.shown)
    assert "best 250×" in text(won.shown)
    reels = iter(("cherry", "bell", "lemon"))
    fun.rig(choices=lambda names, weights, k: [next(reels)] * k)
    lost = await fun.press(robin, "play")
    assert "does not win this time" in text(lost.shown) and "0 in a row · longest streak 2" in text(lost.shown)
    assert await fun.coins(robin) == 5
    lobby = await fun.raw(robin, "games:lobby:mine")
    clean(lobby.shown)
    assert "best 250× · 2 in a row" in text(lobby.shown)
    top = await fun.raw(robin, "games:lobby:top")
    assert menus(top.shown)["top"] == ["won", "played", "points", "streak", "times"]
    assert "Robin · 250×" in text((await fun.raw(robin, "games:lobby:top", ("times",))).shown)
    for sort, value in (("streak", 2), ("times", 25_000)):
        assert (await fun.call("GET", f"/standings?sort={sort}"))[1]["members"][0]["value"] == value


async def test_lobby_without_coins(fun):
    robin = await fun.member()
    lobby = await fun.command(robin, name="games")
    clean(lobby.shown)
    assert "limits" not in buttons(lobby.shown)
    for action in ("limits", "daily", "break"):
        assert "just for fun" in (await fun.raw(robin, f"games:lobby:{action}", ("7",))).last
    await fun.set(gambling=True)
    lobby = await fun.command(robin, name="games")
    assert "18 or older" in text(lobby.shown) and "limits" in buttons(lobby.shown)
    assert "🔞 For adults only" in text((await fun.command(robin, play="mines")).shown)


async def test_a_button_from_before_the_switch_never_bets(fun):
    robin = await fun.member()
    fun.rig()
    await fun.command(robin, play="roulette")
    await fun.press(robin, "place", "red")
    await fun.set(gambling=True)
    now = await fun.press(robin, "play")
    session = fun.session(robin)
    assert session.phase == "bet" and not session.chips and await fun.coins(robin) == 1000
    assert "Each chip" in text(now.shown)
    await fun.press(robin, "place", "red")
    await fun.press(robin, "play")
    assert await fun.coins(robin) in (900, 1100)
    await fun.set(gambling=False)
    have = await fun.coins(robin)
    clean((await fun.press(robin, "play")).shown)
    assert await fun.coins(robin) == have


async def test_a_running_round_ends_the_way_it_began(fun):
    robin, kim = await fun.member(), await fun.member("Kim")
    fun.rig(sample=lambda doors, count: [0])
    await fun.command(kim, play="tower")
    await fun.press(kim, "play")
    await fun.set(gambling=True)
    await fun.command(robin, play="tower", bet="100")
    await fun.press(kim, "d1")
    assert "with **1.45×**" in text((await fun.press(kim, "out")).shown) and await fun.coins(kim) == 1000
    await fun.set(gambling=False)
    await fun.press(robin, "d1")
    await fun.press(robin, "out")
    assert await fun.coins(robin) == 1045


async def test_stopping_in_a_free_round_leaves_nothing_behind(fun):
    robin = await fun.member()
    await fun.command(robin, play="mines")
    await fun.press(robin, "play")
    await fun.doppler.registry.unload("games")
    await fun.doppler.registry.load("games")
    assert await fun.coins(robin) == 1000 and not await fun.store.totals(robin.id)


async def test_free_lottery(fun, monkeypatch):
    people = [await fun.member(name, coins=0) for name in ("Robin", "Kim", "Alex")]
    robin, kim, alex = people
    board, sent = fun.guild.channel("serious"), []
    await fun.set(lottery_channel_id=board.id, pot_extra=500)

    async def send(*, view, file, allowed_mentions):
        sent.append(view)

    monkeypatch.setattr(board, "send", send)
    opened = await fun.command(robin, play="lottery")
    clean(opened.shown)
    assert set(buttons(opened.shown)) == {"b1", "mine", "look"}
    for member in people:
        assert "You have a ticket" in (await fun.press(member, "b1", owner=robin)).last
    assert "already" in (await fun.press(kim, "b1", owner=robin)).last
    assert "3 members take part" in (await fun.press(kim, "mine", owner=robin)).last
    now = (await fun.call("GET", "/overview"))[1]["lottery"]
    assert now["free"] and now["tickets"] == 3 and now["pot"] == 500 or now["pot"] == 0
    # Coins were turned on in between: these tickets stay free, and new ones wait for the next draw.
    await fun.set(gambling=True)
    assert "the way it began" in (await fun.press(alex, "b1", owner=robin)).last
    await due(fun)
    await fun.service.tick()
    last = await fun.store.last_draw()
    assert [prize for _, prize in last["winners"]] == [0, 0] and last["free"]       # Not everybody wins.
    clean(sent[0])
    assert [await fun.coins(member) for member in people] == [0, 0, 0]
    assert sum([(await fun.store.total(member.id, "lottery"))["won"] for member in people]) == 2
    await fun.set(gambling=False)
    clean((await fun.command(robin, play="lottery")).shown)


async def test_free_lottery_needs_two(fun):
    robin = await fun.member()
    await fun.command(robin, play="lottery")
    await fun.press(robin, "b1")
    await due(fun)
    await fun.service.tick()
    assert await fun.store.last_draw() is None and await fun.store.draw() is None
    assert not await fun.store.totals(robin.id)


async def test_paid_tickets_are_still_drawn_for_coins(fun):
    robin, kim = await fun.member(), await fun.member("Kim")
    await fun.set(gambling=True)
    await fun.command(robin, play="lottery")
    for member in (robin, kim):
        await fun.press(member, "b10", owner=robin)
    await fun.set(gambling=False)
    assert "paid for" in (await fun.press(kim, "b1", owner=robin)).last
    await due(fun)
    await fun.service.tick()
    assert await fun.coins(robin) + await fun.coins(kim) == 1000 + 950


async def test_friends_play_without_coins(fun):
    robin, kim = await fun.member(), await fun.member("Kim")
    await fun.set(stakes=True)
    for game in ("poker", "connect4", "rps", "tictactoe"):
        assert "just for fun" in (await fun.command(robin, play=game, bet="50", opponent=kim)).last
    assert "1,000 chips that are worth nothing" in text((await fun.command(robin, play="poker")).shown)


async def test_coins_as_prizes_are_a_switch_of_their_own(fun):
    robin = await fun.member()
    about = text((await fun.command(robin, play="trivia")).shown) + text((await fun.command(
        robin, play="hangman")).shown)
    assert not MONEY.search(about)
    status, page = await fun.call("POST", "/switch", {"key": "prizes", "on": True})
    assert status == 200 and page["prizes"] and not page["gambling"]
    assert "brings" in text((await fun.command(robin, play="trivia")).shown)
    config = await fun.service.config()
    assert config.trivia_coins == 10 and config.counting_coins == 100 and not config.gambling


async def test_switching_gambling_on_needs_adults(fun):
    for body in ({"key": "gambling", "on": True}, {"key": "gambling", "on": True, "adults": "yes"},
                 {"key": "gambling"}, {"key": "stakes", "on": True}, {"key": ["prizes"], "on": True}):
        assert (await fun.call("POST", "/switch", body))[0] == 400
    assert not (await fun.service.config()).gambling
    assert not (await fun.call("GET", "/overview"))[1]["problems"]      # Nobody needs Economy.
    status, page = await fun.call("POST", "/switch", {"key": "gambling", "on": True, "adults": True})
    assert status == 200 and page["gambling"] and "Economy" in page["problems"][0]
    assert not (await fun.call("POST", "/switch", {"key": "gambling", "on": False}))[1]["gambling"]
    # The settings form is no way around it.
    assert (await fun.call("PUT", "/settings", {"values": {"gambling": True}}))[0] == 400


async def coinless(doppler, http, *plugins):
    """Games on a Doppler without wallets, next to what may bring some."""
    for plugin in plugins:
        doppler.install(ROOT / plugin)
        assert await doppler.registry.load(plugin), doppler.registry.errors
    return Harness(doppler, http)


def newcomer(games, name):  # noqa: F811
    member = fakes.Member(games.guild, name)
    member.name = name.lower()
    games.guild.members.append(member)
    return member


async def test_a_doppler_without_server_coins(doppler, http, without_coins):
    plain = await coinless(doppler, http, "games")
    assert doppler.registry.manifests["games"].api_version == "2.1"
    await plain.set(gambling=True, prizes=True)     # Such as from before the Economy plugin was removed.
    config = await plain.service.config()
    assert not config.gambling and not config.prizes and config.trivia_coins == 0
    _, page = await plain.call("GET", "/overview")
    assert not page["has_coins"] and not page["gambling"] and not page["prizes"] and not page["problems"]
    for body in ({"key": "gambling", "on": True, "adults": True}, {"key": "prizes", "on": True}):
        status, answer = await plain.call("POST", "/switch", body)
        assert status == 400 and "Economy" in answer["message"]
    robin = newcomer(plain, "Robin")
    opened = await plain.command(robin, play="slots")
    assert opened.last is None
    clean(opened.shown)
    spun = await plain.press(robin, "play")
    assert spun.last is None
    clean(spun.shown)


async def test_coins_of_the_economy_plugin(doppler, http, without_coins):
    both = await coinless(doppler, http, "economy", "games")
    registry = doppler.registry
    wallets = registry.loaded["economy"].instance.wallets
    await registry.loaded["economy"].instance.settings.set("currency_name", "gems")
    robin = newcomer(both, "Robin")
    await wallets.add(robin, 100)
    status, page = await both.call("POST", "/switch", {"key": "gambling", "on": True, "adults": True})
    assert status == 200 and page["gambling"] and page["has_coins"] and not page["problems"]
    assert page["currency"]["name"] == "gems"
    bank = both.service.bank
    with pytest.raises(Exception, match="You only have .*100.* gems"):
        await bank.open(robin, "slots", 101)
    won, back, lost = [await bank.open(robin, "slots", 20) for _ in range(3)]
    assert await wallets.balance(robin) == 40

    # The Economy plugin is updated or turned off while they play.
    await registry.unload("economy")
    assert await bank.settle(won, 50) == 50
    await bank.refund(back, "Nobody played on")
    await bank.settle(lost, 0)
    assert [row["id"] for row in await both.store.open_rounds()] == [won.id, back.id]
    assert not (await both.store.total(robin.id, "slots"))["won"]
    _, page = await both.call("GET", "/overview")
    assert not page["gambling"] and "2 bets" in page["problems"][0]
    await both.service.tick()
    assert len(await both.store.open_rounds()) == 2

    # Also when this plugin starts first.
    await registry.reload("games")
    assert len(await both.store.open_rounds()) == 2
    assert await registry.load("economy")
    for _ in range(2):      # Nobody is paid twice.
        await both.service.tick()
        assert await registry.loaded["economy"].instance.wallets.balance(robin) == 40 + 50 + 20
    assert not await both.store.open_rounds()
    row = await both.store.total(robin.id, "slots")
    assert (row["played"], row["won"], row["lost"]) == (2, 1, 1)
    assert (await both.call("GET", "/overview"))[1]["gambling"]


async def test_a_paid_draw_waits_for_the_coins(doppler, http, without_coins):
    both = await coinless(doppler, http, "economy", "games")
    registry, people = doppler.registry, [newcomer(both, name) for name in ("Robin", "Kim")]
    for member in people:
        await registry.loaded["economy"].instance.wallets.add(member, 100)
    await both.set(gambling=True)
    for member in people:
        await both.service.lottery.buy(member, 1)
    price, draw = (await both.service.config()).ticket_price, await both.store.draw()
    await both.store.db.execute("UPDATE draws SET due = 1")
    await registry.unload("economy")
    await both.service.lottery.tick()
    assert (await both.store.draw())["id"] == draw["id"]
    assert "2 bets" in (await both.call("GET", "/overview"))[1]["problems"][0]
    with pytest.raises(Exception, match="waits until"):
        await both.service.lottery.buy(people[0], 1)
    await registry.load("economy")
    await both.service.lottery.tick()
    assert await both.store.draw() is None
    wallets = registry.loaded["economy"].instance.wallets
    assert sum([await wallets.balance(member) for member in people]) > 200 - 2 * price


@pytest.mark.parametrize(("bets", "rewards"), [(True, True), (False, True), (False, False)])
async def test_servers_from_before_the_switch(fun, bets, rewards):
    robin, registry = await fun.member(), fun.doppler.registry
    await fun.set(**{f"on_{game}": bets and game == "slots" for game in (*CASINO, "lottery")})
    if rewards:
        await fun.service.bank.reward(robin, "trivia", 10, 200)
    database = fun.plugin.ctx.db._path if hasattr(fun.plugin.ctx.db, "_path") else fun.plugin.ctx.db.path
    await registry.unload("games")
    with sqlite3.connect(database) as db:
        for column in ("streak", "longest", "times"):
            db.execute(f"ALTER TABLE totals DROP COLUMN {column}")
        db.execute("ALTER TABLE draws DROP COLUMN free")
        for table in ("words", "word_tries", "word_players", "rooms"):
            db.execute(f"DROP TABLE {table}")
        db.execute("PRAGMA user_version = 3")
    db.close()
    assert await registry.load("games"), registry.errors
    await fakes.settle(registry)
    config = await fun.service.config()
    assert (config.gambling, config.prizes) == (bets, rewards)
    # Only once: whoever turns it off afterwards keeps it off.
    await fun.set(gambling=False)
    await registry.unload("games")
    await registry.load("games")
    assert not (await fun.service.config()).gambling


async def test_keno_numbers_without_coins(fun):
    robin = await fun.member()
    await fun.command(robin, play="keno")
    form = (await fun.press(robin, "numbers")).modal
    await write(form, robin, fun.channel, "3 7 40")
    fun.rig(sample=lambda numbers, count: [3, 7, 40, 1, 2, 4, 5, 6, 8, 9])
    assert "with **17×**" in text((await fun.press(robin, "play")).shown)
