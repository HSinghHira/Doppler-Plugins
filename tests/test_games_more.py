"""Games, second part: poker, the lottery and the others that came with 1.1."""

import asyncio
import random
import sqlite3
from itertools import pairwise
from types import SimpleNamespace

import discord
import fakes
import pytest
from test_games import Interaction, buttons, games, parts, text  # noqa: F401

from dopplerbot import database


def menus(view) -> dict:
    return {item.custom_id.split(":", 2)[2].partition("~")[0]: [option.value for option in item.options]
            for item in parts(view) if isinstance(item, discord.ui.Select)}


async def write(form, user, channel, words):
    form.field._value = words
    await form.on_submit(answer := Interaction(user, channel))
    return answer


# ---------------------------------------------------------------------------------- against the house


async def test_baccarat_needs_a_side(games):  # noqa: F811
    robin = await games.member()
    # The player has 9 and the banker 0, so nobody draws.
    games.rig(sample=lambda shoe, count: [8, 9, 9, 10, 1, 2])
    opened = await games.command(robin, play="baccarat", bet="100")
    assert buttons(opened.shown)["play"].disabled and await games.coins(robin) == 1000
    assert (await games.press(robin, "play")).last
    await games.press(robin, "side", "player")
    done = await games.press(robin, "play")
    assert "wins with 9 to 0" in text(done.shown) and await games.coins(robin) == 1100
    await games.press(robin, "table")
    await games.press(robin, "side", "tie")
    await games.press(robin, "play")
    assert await games.coins(robin) == 1000
    assert (await games.press(robin, "side", "nobody")).last


async def test_video_poker_holds_and_draws(games):  # noqa: F811
    robin = await games.member()
    first, new = [0, 13, 3, 20, 35], [26, 39, 5]       # Two aces, then the other two.
    games.rig(shuffle=lambda deck: deck.__setitem__(slice(None), [*range(40, 50), *new[::-1], *first[::-1]]))
    opened = await games.command(robin, play="videopoker", bet="100")
    session = games.session(robin)
    assert session.round.cards == first and session.round.held == {0, 1}     # A pair that pays is held already.
    assert "Change 3 cards" in buttons(opened.shown)["draw"].label
    await games.press(robin, "h2")
    await games.press(robin, "h2")
    done = await games.press(robin, "draw")
    assert "Four of a kind" in text(done.shown) and await games.coins(robin) == 1000 + 2400
    await games.press(robin, "play")
    assert (await games.press(robin, "h9")).last


async def test_tower_up_and_down(games):  # noqa: F811
    robin = await games.member()
    games.rig(sample=lambda doors, count: [0])
    await games.command(robin, play="tower", bet="100")
    session = games.session(robin)
    assert "at least one" in (await games.press(robin, "out")).last
    up = await games.press(robin, "d1")
    assert session.round.worth == 145 and "floor 2" in text(up.shown)     # 3 / 2 × 0.97
    await games.press(robin, "d2")
    await games.press(robin, "out")
    assert await games.coins(robin) == 900 + 218
    await games.press(robin, "play")
    await games.press(robin, "d1")
    assert "trap" in text((await games.press(robin, "d0")).shown) and await games.coins(robin) == 1018
    await games.press(robin, "play")
    for _ in range(8):
        top = await games.press(robin, "d1")
    assert "All the way up" in text(top.shown) and session.phase == "over"
    await games.press(robin, "play")
    assert "no such door" in (await games.press(robin, "d3")).last


async def test_keno_numbers(games):  # noqa: F811
    robin = await games.member()
    await games.command(robin, play="keno")
    session = games.session(robin)
    await games.press(robin, "lucky", "3")
    assert len(session.numbers) == 3
    form = (await games.press(robin, "numbers")).modal
    await write(form, robin, games.channel, "7, 3 7 40")
    assert session.numbers == [3, 7, 40]
    for wrong in ("", "0 1", "41", "1 2 3 4 5 6 7 8 9"):
        assert "from 1 to 40" in (await write(form, robin, games.channel, wrong)).last
    games.rig(sample=lambda numbers, count: [3, 7, 40, 1, 2, 4, 5, 6, 8, 9])
    done = await games.press(robin, "play")
    assert "3 of 3" in text(done.shown) and await games.coins(robin) == 900 + 1700


async def test_scratch_cards(games):  # noqa: F811
    robin = await games.member()
    games.rig(randrange=lambda *_: 10, shuffle=lambda fields: None)      # Three sevens in the first fields.
    await games.command(robin, play="scratch", bet="10")
    await games.press(robin, "f0")
    assert "already" in (await games.press(robin, "f0")).last
    await games.press(robin, "f5")
    await games.press(robin, "f1")
    done = await games.press(robin, "f2")
    assert "wins" in text(done.shown) and await games.coins(robin) == 990 + 500
    # Whoever leaves a winning card still gets what is on it.
    await games.press(robin, "play")
    games.session(robin).touched -= 1000
    await games.service.tick()
    assert await games.coins(robin) == 1480 + 500


def test_more_odds():
    from games.rules import baccarat, keno, lottery, scratch, tower, videopoker
    from games.rules.cards import DECK
    for count in keno.PAYS:
        assert 0.955 < keno.returned(count) < 0.965, count
    assert scratch.returned() == pytest.approx(0.96)
    rng = random.Random(4)
    for _ in range(200):
        card = scratch.Card(rng)
        counts = {name: card.fields.count(name) for name in scratch.PRIZES}
        assert len(card.fields) == 9 and [name for name, count in counts.items() if count > 2] == \
            ([card.prize] if card.prize else [])
    for level, (_, doors, traps) in tower.LEVELS.items():
        for floor in range(1, tower.FLOORS + 1):
            assert 0.96 < ((doors - traps) / doors) ** floor * tower.multiplier(level, floor, 3) / 100 <= 0.97
    assert videopoker.winning([9, 22, 2, 3, 5]) is None and videopoker.winning([10, 23, 2, 3, 5]) == 1
    assert videopoker.advice([0, 9, 10, 11, 12]) == {0, 1, 2, 3, 4}
    assert set(DECK) == set(range(52))
    # The chances of Baccarat without cards that were dealt: every value has the same chance each time.
    chance, values = {"player": 0.0, "banker": 0.0, "tie": 0.0}, {value: 1 / 13 for value in range(1, 10)} | {0: 4 / 13}
    pairs = {}
    for one, first in values.items():
        for two, second in values.items():
            pairs[(one + two) % 10] = pairs.get((one + two) % 10, 0) + first * second
    for ours, a in pairs.items():
        for theirs, b in pairs.items():
            ends = [(ours, theirs, 1.0)]
            if max(ours, theirs) < 8:
                thirds = [(None, 1.0)] if ours > 5 else list(values.items())
                ends = []
                for third, c in thirds:
                    mine = (ours + (third or 0)) % 10
                    if baccarat.banker_draws(theirs, third):
                        ends += [(mine, (theirs + card) % 10, c * d) for card, d in values.items()]
                    else:
                        ends.append((mine, theirs, c))
            for mine, other, c in ends:
                chance["tie" if mine == other else "player" if mine > other else "banker"] += a * b * c
    assert sum(chance.values()) == pytest.approx(1)
    for side, pays in baccarat.PAYS.items():
        back = chance[side] * pays / 100 + (chance["tie"] if side != "tie" else 0)
        assert back == pytest.approx(baccarat.RETURNED[side], abs=0.005), side
    wins = {"a": 0, "b": 0}
    for _ in range(4000):
        first, second = lottery.draw({"a": 3, "b": 1}, rng)
        wins[first] += 1
        assert {first, second} == {"a", "b"}
    assert 0.72 < wins["a"] / 4000 < 0.78
    assert lottery.prizes(101, 2) == [81, 20] and lottery.prizes(100, 3) == [70, 20, 10] and lottery.prizes(9, 0) == []


def test_poker_hands_from_best_to_worst():
    from games.rules import pokerhands as hands

    def cards(words):
        return ["A23456789TJQK".index(word[0]) + 13 * "shdc".index(word[1]) for word in words.split()]

    order = ["As Ks Qs Js Ts 2d 3c", "9h 8h 7h 6h 5h Ad", "As 2s 3s 4s 5s", "9s 9h 9d 9c 2s", "8s 8h 8d 2c 2s 2d",
             "Kh Th 7h 4h 2h", "Ts 9h 8d 7c 6s", "As 2h 3d 4c 5s", "Qs Qh Qd 9c 2s", "Ks Kh 3d 3c 2s 2d",
             "As Ah 9d 5c 2s",
             "Ks Kh Qd Jc 9s", "As Kh Jd 5c 3s"]
    strengths = [hands.strength(cards(words)) for words in order]
    assert all(better > worse for better, worse in pairwise(strengths))
    assert hands.name(cards(order[0])) == "Royal flush"


# ------------------------------------------------------------------------------------- tic-tac-toe, hangman


async def test_tic_tac_toe(games):  # noqa: F811
    await games.set(stakes=True)
    robin, kim = await games.member(), await games.member("Kim")
    await games.command(robin, play="tictactoe", bet="100", opponent=kim)
    await games.press(kim, "accept", owner=robin)
    assert "not your turn" in (await games.press(kim, "p0", owner=robin)).last
    for ours, theirs in ((0, 3), (1, 4)):
        await games.press(robin, f"p{ours}")
        assert "taken" in (await games.press(kim, f"p{ours}", owner=robin)).last
        await games.press(kim, f"p{theirs}", owner=robin)
    won = await games.press(robin, "p2")
    assert "Robin** wins" in text(won.shown) and await games.coins(robin) == 1100 and await games.coins(kim) == 900


async def test_the_bot_cannot_be_beaten_when_it_tries(games):  # noqa: F811
    robin, luck = await games.member(), random.Random(6)
    await games.command(robin, play="tictactoe")
    await games.press(robin, "level", "hard")
    await games.press(robin, "bot")
    session = games.session(robin)
    for _ in range(12):
        while session.phase == "play":
            await games.press(robin, f"p{luck.choice([at for at in range(9) if session.board.cells[at] is None])}")
        assert session.winner != 0
        await games.press(robin, "again")
    from games.rules.tictactoe import TicTacToe
    for cells, best in (([0, 0, None, 1, 1, None, None, None, None], 5),
                        ([0, 0, None, None, 1, None, None, None, None], 2)):
        assert TicTacToe(1, cells).think("hard", luck) == best


async def test_hangman_together(games):  # noqa: F811
    robin, kim, alex = [await games.member(name, coins=0) for name in ("Robin", "Kim", "Alex")]
    games.service.word = lambda category: ("food", "ICE CREAM")
    await games.command(robin, play="hangman")
    assert "somebody else" in (await games.press(kim, "start", owner=robin)).last
    await games.press(robin, "start")
    session = games.session(robin)
    for user, letter in ((robin, "E"), (kim, "C"), (alex, "Z")):
        await games.press(user, f"l{letter}", owner=robin)
    assert "already" in (await games.press(kim, "lE", owner=robin)).last
    assert session.round.misses == 1 and session.round.shown[:4] == [None, "C", "E", " "]
    form = (await games.press(kim, "word", owner=robin)).modal
    wrong = await write(form, kim, games.channel, "ice cube")
    assert "is wrong" in text(wrong.shown) and session.round.misses == 2
    solved = await write(form, kim, games.channel, "icecream")
    assert "Solved! The word is **Ice cream**" in text(solved.shown)
    assert [await games.coins(member) for member in (robin, kim, alex)] == [20, 20, 0]
    assert "solved already" in (await write(form, kim, games.channel, "again")).last
    # Whoever wants to can go on, alone this time.
    await games.press(robin, "setup")
    await games.press(robin, "who", "me")
    await games.press(robin, "start")
    assert "somebody else's" in (await games.press(kim, "lA", owner=robin)).last
    for letter in "BDFGHJK":
        lost = await games.press(robin, f"l{letter}")
    assert "All balloons are gone" in text(lost.shown) and await games.coins(robin) == 20
    await games.press(robin, "again")
    gone = await games.press(robin, "stop")
    assert "gave up" in text(gone.shown) and session.phase == "over"


def test_words_for_hangman():
    from games.play.hangman import CATEGORIES
    from games.rules.hangman import ALPHABET, Hangman, words
    from games.scenes import _lines, hangman
    found = words()
    assert set(found) == set(CATEGORIES)
    assert sum(map(len, found.values())) == len({word for category in found.values() for word in category})
    for category in found.values():
        for word in category:
            assert 4 <= len(word.replace(" ", "")) <= 16 and set(word) <= {*ALPHABET, " "}, word
            assert sum(map(len, _lines(list(word), 14))) <= len(word)
    game = Hangman("NORTHERN LIGHTS")
    for letter in "QWXYZ":
        game.letter(letter)
    assert hangman(game, game.word, "Nature").startswith(b"\x89PNG")


# ------------------------------------------------------------------------------------------------- poker


async def table(games, *members, bet="500"):  # noqa: F811
    """Members sit down and start."""
    await games.set(stakes=True)
    opened = await games.command(members[0], play="poker", **({"bet": bet} if bet else {}))
    session = games.session(members[0])
    for member in members[1:]:
        assert (await games.press(member, "join", owner=members[0])).last is None
    return opened, session


async def step(session):
    """What the clock does when a turn or a pause is over."""
    async with session.lock:
        await session.time_up()


async def test_poker_for_coins(games):  # noqa: F811
    robin, kim, alex = [await games.member(name) for name in ("Robin", "Kim", "Alex")]
    _, session = await table(games, robin, kim)
    assert "already" in (await games.press(kim, "join", owner=robin)).last
    assert "no coins" in (await games.press(robin, "bot")).last
    assert "opened this table" in (await games.press(kim, "start", owner=robin)).last
    await games.press(robin, "start")
    assert await games.coins(robin) == await games.coins(kim) == 500 and session.phase == "play"
    assert "still playing" in (await games.command(kim, play="slots", bet="10")).last
    now = session.players[session.table.turn]
    other = kim if now is robin else robin
    assert "not your turn" in (await games.press(other, "call", owner=robin)).last
    assert "not at this table" in (await games.press(alex, "cards", owner=robin)).last
    mine = await games.press(other, "cards", owner=robin)
    assert mine.private and mine.file.startswith(b"\x89PNG") and "hand 1" in text(mine.shown)
    # Everybody else only sees backs.
    assert "Your cards" not in str(session.origin.shown.to_components())
    shown = await games.press(now, "raise", "all", owner=robin)
    assert "all in" in (buttons(shown.shown)["call"].label or "").lower()
    before = mine.file
    await games.press(other, "call", owner=robin)
    assert session.table.over and len(session.table.board) == 5 and mine.file != before
    if len(session.table.able()) == 1:
        await step(session)
        assert session.phase == "over" and "The game is over" in text((await session._render())[0])
        assert sorted([await games.coins(robin), await games.coins(kim)]) == [500, 1500]
        assert not await games.store.open_rounds()
    session.task.cancel()


@pytest.mark.parametrize("seed", range(6))
async def test_poker_never_loses_a_coin(games, seed):  # noqa: F811
    """Random moves, raises, members who leave and those who fall asleep. All coins are somewhere at any time."""
    luck = random.Random(seed)
    members = [await games.member(name) for name in ("Robin", "Kim", "Alex", "Jo")[:2 + seed % 3]]
    games.rig(shuffle=luck.shuffle, randrange=luck.randrange)
    _, session = await table(games, *members)
    await games.press(members[0], "start")
    session.task.cancel()
    for _ in range(400):
        if session.phase != "play":
            break
        at = session.table.turn
        if at is None or luck.random() < 0.1:
            await step(session)
        elif luck.random() < 0.03:
            who = luck.choice(session.players)
            assert (await games.press(who, "leave", owner=session.owner)).last is None
        else:
            who = session.people[at].member
            view = (await session._render())[0]
            sizes = [value for value in menus(view).get("raise", ()) if value != "own"]
            if sizes and luck.random() < 0.3:
                pressed = await games.press(who, "raise", luck.choice(sizes), owner=session.owner)
            else:
                pressed = await games.press(who, luck.choice(("call", "call", "fold")), owner=session.owner)
            assert pressed.last is None, pressed.last
        held = sum([await games.coins(member) for member in members])
        open_ = [person for person in session.people if person.bet is not None and person.bet.open]
        inside = sum(session.table.seats[at].chips for at, person in enumerate(session.people) if person in open_)
        pot = 0 if session.table.over else session.table.pot
        assert held + inside + pot == 1000 * len(members)
        worth = await games.store.open_rounds()
        assert sum(row["worth"] for row in worth) + held == 1000 * len(members)
    assert session.phase == "over" and not await games.store.open_rounds()
    assert sum([await games.coins(member) for member in members]) == 1000 * len(members)
    assert sum(row["stake"] for row in (await games.store.rounds("poker", None, 0, 10))[1]) == 500 * len(members)


@pytest.mark.parametrize("crash", [False, True])
async def test_poker_survives_a_restart(games, crash):  # noqa: F811
    """Everybody gets what they had before the hand that was interrupted."""
    robin, kim = await games.member(), await games.member("Kim")
    _, session = await table(games, robin, kim)
    await games.press(robin, "start")
    session.task.cancel()
    await games.press(session.players[session.table.turn], "fold", owner=robin)
    after = [seat.chips for seat in session.table.seats]
    assert sorted(after) == [495, 505]
    await step(session)
    await games.press(session.players[session.table.turn], "raise", "pot", owner=robin)
    if crash:       # Nothing of what is usually done at the end.
        games.service.sessions.clear()
    await games.doppler.registry.unload("games")
    await games.doppler.registry.load("games")
    assert [await games.coins(robin), await games.coins(kim)] == [500 + chips_ for chips_ in after]
    assert not await games.store.open_rounds()


async def test_poker_when_somebody_cannot_pay(games):  # noqa: F811
    robin, kim, alex = [await games.member(name) for name in ("Robin", "Kim", "Alex")]
    _, session = await table(games, robin, kim, alex)
    await database.set_balance(kim.id, 10)
    told = await games.press(robin, "start")
    assert "Kim stood up" in text(told.shown) and session.phase == "setup" and session.players == [robin, alex]
    assert await games.coins(robin) == await games.coins(alex) == 1000 and not await games.store.open_rounds()
    await games.press(robin, "leave")
    assert session.owner is alex
    await games.press(alex, "leave", owner=alex)
    assert not games.service.sessions


async def test_poker_with_bots_and_by_itself(games, monkeypatch):  # noqa: F811
    robin = await games.member()
    _, session = await table(games, robin, bet=None)
    assert "At least two" in (await games.press(robin, "start")).last
    for _ in range(5):
        await games.press(robin, "bot")
    assert "taken" in (await games.press(robin, "bot")).last
    for _ in range(3):
        await games.press(robin, "nobot")
    module = __import__("sys").modules[type(session).__module__]
    monkeypatch.setattr(module, "PAUSE", 0.01)
    monkeypatch.setattr(type(session), "bot_takes", 0.01)
    monkeypatch.setattr(__import__("sys").modules[type(session).__mro__[1].__module__], "THINK", 0.01)
    await games.press(robin, "start")
    assert await games.coins(robin) == 1000
    # Robin does nothing, so the clock plays for them and then lets them stand up.
    async with asyncio.timeout(40):
        await session.task
    assert session.phase == "over" and "did not react" in session.note
    assert "The game is over" in text(session.origin.shown)
    (row,) = await games.store.totals(robin.id)
    assert row["played"] == row["lost"] == 1 and row["staked"] == 0
    await games.press(robin, "again")
    assert session.phase == "setup" and len(session.people) == 3


async def test_poker_raise_by_typing(games):  # noqa: F811
    robin, kim = await games.member(), await games.member("Kim")
    _, session = await table(games, robin, kim)
    await games.press(robin, "start")
    session.task.cancel()
    who = session.players[session.table.turn]
    form = (await games.press(who, "raise", "own", owner=robin)).modal
    assert "lowest is" in (await write(form, who, games.channel, "11")).last
    await write(form, who, games.channel, "60")
    assert session.table.highest == 60
    assert "time for that was over" in (await write(form, who, games.channel, "80")).last


# ----------------------------------------------------------------------------------------------- the lottery


async def due(games):  # noqa: F811
    await games.store.db.execute("UPDATE draws SET due = 1 WHERE state = 'open'")


async def test_lottery_from_ticket_to_prize(games, monkeypatch):  # noqa: F811
    robin, kim, alex = [await games.member(name) for name in ("Robin", "Kim", "Alex")]
    board = games.guild.channel("serious")
    await games.set(lottery_channel_id=board.id, pot_extra=100)
    sent = []

    async def send(*, view, file, allowed_mentions):
        sent.append((view, file, allowed_mentions))

    monkeypatch.setattr(board, "send", send)
    assert "pays the same" in (await games.command(robin, play="lottery", bet="10")).last
    opened = await games.command(robin, play="lottery")
    assert "24 hours after the first" in text(opened.shown)
    assert "You bought 5 tickets and have 5" in (await games.press(robin, "b5")).last
    await games.press(robin, "b1")
    await games.press(kim, "b10", owner=robin)
    form = (await games.press(alex, "other", owner=robin)).modal
    assert "only have" in (await write(form, alex, games.channel, "21")).last
    assert "up to 50" in (await write(form, alex, games.channel, "51")).last
    await write(form, alex, games.channel, "4")
    assert "6 of 20" in (await games.press(robin, "mine")).last
    assert [await games.coins(member) for member in (robin, kim, alex)] == [700, 500, 800]
    assert len(await games.store.tickets(1)) == 3 and await games.store.lost_today(robin.id) == 300
    now = (await games.call("GET", "/overview"))[1]["lottery"]
    assert (now["tickets"], now["members"], now["pot"]) == (20, 3, 950 + 100)
    assert (await games.call("GET", "/history"))[1]["total"] == 0       # Only once it was drawn.

    # A restart changes nothing, and turning the game off does not cheat anybody.
    await games.doppler.registry.unload("games")
    await games.doppler.registry.load("games")
    assert await games.coins(robin) == 700
    await games.service.tick()
    assert (await games.store.draw())["state"] == "open"
    await games.set(on_lottery=False)
    assert "turned off" in (await games.command(robin, play="lottery")).last
    await due(games)
    await games.service.tick()
    last = await games.store.last_draw()
    assert [prize for _, prize in last["winners"]] == [735, 210, 105] and await games.store.draw() is None
    assert sum([await games.coins(member) for member in (robin, kim, alex)]) == 2000 + 1050
    (view, file, mentions), = sent
    assert "735" in text(view) and len(mentions.users) == 3 and file.fp.read(4) == b"\x89PNG"
    assert sum([(await games.store.totals(member.id))[0]["played"] for member in (robin, kim, alex)]) == 3
    await games.set(on_lottery=True)
    assert "Last winners" in text((await games.command(robin, play="lottery")).shown)
    await games.call("POST", "/forget", {"member": str(robin.id)})
    assert await games.store.last_draw() is None


async def test_lottery_alone_is_free(games):  # noqa: F811
    robin = await games.member()
    await games.set(pot_extra=500)
    await games.command(robin, play="lottery")
    await games.press(robin, "b10")
    await due(games)
    assert "being drawn" in (await games.press(robin, "b1")).last
    await games.service.tick()
    assert await games.coins(robin) == 1000 and await games.store.last_draw() is None
    await games.press(robin, "b1")      # The next draw.
    assert (await games.store.draw())["id"] == 2


async def test_lottery_goes_on_after_a_crash(games):  # noqa: F811
    """The winners were certain, and one of them was paid already."""
    robin, kim = await games.member(), await games.member("Kim")
    await games.command(robin, play="lottery")
    for member in (robin, kim):
        await games.press(member, "b10", owner=robin)
    await due(games)
    lottery = games.service.lottery
    await lottery._decide(await games.store.draw())
    winners = dict((await games.store.draw())["winners"])
    assert sorted(winners.values()) == [190, 760]
    settle, paid = games.service.bank.settle, []

    async def once(bet, *args, **options):
        if paid:
            raise RuntimeError("The power went out")
        paid.append(bet.user_id)
        return await settle(bet, *args, **options)

    games.service.bank.settle = once
    with pytest.raises(RuntimeError):
        await games.service.tick()
    await games.doppler.registry.unload("games")
    await games.doppler.registry.load("games")
    await games.service.tick()
    assert [await games.coins(member) for member in (robin, kim)] == [500 + winners[robin.id], 500 + winners[kim.id]]
    assert await games.store.draw() is None


async def test_lottery_ticket_that_was_interrupted(games):  # noqa: F811
    robin = await games.member()
    await games.command(robin, play="lottery")
    await games.press(robin, "b1")
    (row,) = await games.store.tickets(1)
    await games.store.move(row["id"], 250)
    await games.doppler.registry.unload("games")
    await games.doppler.registry.load("games")
    (found,) = (await games.call("GET", "/history"))[1]["rounds"]
    assert found["unsure"] and not await games.store.tickets(1)
    assert (await games.call("POST", "/decide", {"id": found["id"], "pay": True}))[1] == {"paid": 300}


async def test_upgrade_from_the_first_version(games, tmp_path):  # noqa: F811
    module = __import__("sys").modules[type(games.store).__module__]
    db = sqlite3.connect(tmp_path / "old.db", isolation_level=None)
    db.executescript(module.MIGRATIONS[0] + "PRAGMA user_version = 1;")
    db.execute("INSERT INTO rounds (user_id, game, stake, state, at) VALUES (1, 'slots', 50, 'done', 5)")

    async def fetchone(*args):
        return db.execute(*args).fetchone()

    async def fetchall(*args):
        return db.execute(*args).fetchall()

    async def script(words):
        db.executescript(words)

    store = module.Store(SimpleNamespace(fetchone=fetchone, fetchall=fetchall, executescript=script))
    await store.migrate()
    row = await store.round(1)
    assert row["stake"] == 50 and row["worth"] is None and await store.draw() is None
    db.close()


async def test_places_are_checked(games):  # noqa: F811
    lost = fakes.next_id()
    await games.set(lottery_channel_id=lost)
    assert any("lottery results" in problem for problem in (await games.call("GET", "/overview"))[1]["problems"])


def test_more_pictures():
    from games import scenes
    from games.canvas import WHITE
    from games.rules import baccarat, keno, scratch, tictactoe, tower, videopoker
    rng = random.Random(3)
    hand = baccarat.Baccarat(rng, "tie")
    for data, seconds in (scenes.baccarat_movie(hand), scenes.keno_movie([1, 2, 40], keno.draw(rng))):
        assert data.startswith(b"GIF89a") and len(data) < 300_000 and 2 < seconds < 6
    pictures = [scenes.baccarat(hand, "tie", "won"), scenes.keno([1], [], "1", ""),
                scenes.scratch(scratch.Card(rng), True),
                scenes.video_poker(videopoker.VideoPoker(rng), 100, "0", "lost"), scenes.lottery([("Pot", "1", WHITE)]),
                scenes.lottery_winners([("A very long name that does not fit", 10**9)]),
                scenes.tic_tac_toe(tictactoe.TicTacToe())]
    pictures += [scenes.tower(tower.Tower(rng, level, 3), True, [("Level", level, WHITE)]) for level in tower.LEVELS]
    assert all(picture.startswith(b"\x89PNG") for picture in pictures)
