"""Games, third part: those that came with 1.4."""

import random
import sys
import time

import discord
import pytest
from test_games import Interaction, buttons, games, parts, text  # noqa: F401
from test_games_more import menus, write

from dopplerbot import database


async def guess(games, member, word, owner=None):  # noqa: F811
    form = (await games.press(member, "guess", owner=owner)).modal
    return await write(form, member, games.channel, word)


# ------------------------------------------------------------------------------- Word Guess


def test_word_guess_marks_letters():
    from games.rules import wordguess

    # The answer has one S and two Es, so the second one of three would be too many.
    assert wordguess.compare("SPEED", "ERASE") == ["elsewhere", "wrong", "elsewhere", "elsewhere", "wrong"]
    assert wordguess.compare("GEESE", "ERASE") == ["wrong", "elsewhere", "wrong", "right", "right"]
    game = wordguess.WordGuess("ERASE")
    assert "5 letters" in game.problem("four") and "5 letters" in game.problem("caf\u00e9s")
    assert "not in the list" in game.problem("qqqqq") and game.problem(" speed ") is None
    game.guess("speed")
    assert "already" in game.problem("SPEED") and game.letters == {
        "S": "elsewhere", "P": "wrong", "E": "elsewhere", "D": "wrong"}
    game.guess("erase")
    assert game.solved and game.score == "2/6" and game.squares() == "🟨⬛🟨🟨⬛\n🟩🟩🟩🟩🟩"
    with pytest.raises(ValueError):
        game.guess("crane")
    answers = wordguess.answers()
    assert len(answers) == len(set(answers)) > 800 and set(answers) <= wordguess.known()
    assert all(len(word) == 5 and word.isalpha() and word.isupper() for word in wordguess.known())


async def test_word_guess_together(games):  # noqa: F811
    robin, kim = await games.member(coins=0), await games.member("Kim", 0)
    games.service.secret = lambda: "TOAST"
    opened = await games.command(robin, play="wordguess")
    assert "Word of the day" in text(opened.shown)
    assert "somebody else's" in (await games.press(kim, "start", owner=robin)).last
    await games.press(robin, "start")
    assert "not in the list" in (await guess(games, robin, "zzzzz")).last
    shown = await guess(games, kim, "roast", robin)
    assert "tried **ROAST**" in text(shown.shown) and "5 tries left" in text(shown.shown)
    done = await guess(games, robin, "toast")
    assert "Brilliant!" in text(done.shown) and await games.coins(kim) == await games.coins(robin) == 20
    assert (await games.store.total(kim.id, "wordguess"))["won"] == 1
    await games.press(kim, "again", owner=robin)
    for word in ("crane", "house", "light", "bread", "piano"):
        await guess(games, kim, word)
    lost = await guess(games, kim, "green")
    assert "The word was **TOAST**" in text(lost.shown) and await games.coins(kim) == 20
    await games.press(kim, "again")
    assert "gave up" in text((await games.press(kim, "stop")).shown)


async def test_word_of_the_day_is_saved_and_shared(games, monkeypatch):  # noqa: F811
    robin, kim = await games.member(coins=0), await games.member("Kim", 0)
    module = sys.modules[type(games.service).__module__.rsplit(".", 1)[0] + ".play.wordguess"]
    day = module.today()
    await games.command(robin, play="wordguess")
    games.rig(choice=lambda words: "TOAST")
    lobby = await games.press(kim, "daily", owner=robin)        # Anybody can, and only they see theirs.
    assert lobby.private and "Word of the day" in text(lobby.shown) and await games.store.word(day, None) == "TOAST"
    await guess(games, kim, "crane")
    assert await games.store.tries(day, kim.id) == ["CRANE"]
    old = games.session(kim)
    await games.press(kim, "daily", owner=robin)
    assert old.closed and games.session(kim).round.tries == ["CRANE"]       # It goes on where it stopped.
    done = await guess(games, kim, "toast")
    assert "TOAST" in text(done.shown) and "1 day in a row" in text(done.shown) and await games.coins(kim) == 20
    shared = await games.press(kim, "share")
    assert "2/6" in shared.last and "🟩🟩🟩🟩🟩" in shared.last and "TOAST" not in shared.last and not shared.private
    assert buttons(shared.shown or games.session(kim).origin.shown)["share"].disabled
    # Once more on the same day only shows the result.
    again = await games.press(kim, "daily", owner=robin)
    assert set(buttons(again.shown)) == {"share"}
    # The next day has another word, and the streak goes on. After a day without a word, it starts again.
    for later, word, streak in ((1, "HOUSE", 2), (3, "BREAD", 1)):
        monkeypatch.setattr(module, "today", lambda later=later: day + later)
        games.rig(choice=lambda words, word=word: word)
        await games.press(kim, "daily", owner=robin)
        await guess(games, kim, word)
        assert (await games.store.word_player(kim.id, day + later))["streak"] == streak
    assert (await games.store.word_player(kim.id, day + 3))["longest"] == 2
    await games.store.forget(kim.id)
    assert (await games.store.word_player(kim.id, day + 3))["played"] == 0
    assert await games.store.tries(day + 3, kim.id)        # So that nobody can play a word twice.
    await games.set(on_wordguess=False)
    assert "turned off" in (await games.press(kim, "daily", owner=robin)).last


# --------------------------------------------------------------------------- Guess the Flag


def test_flags_have_pictures_and_fair_choices():
    from games.canvas import ASSETS
    from games.rules import flags

    rng, found = random.Random(1), flags.all_flags()
    assert len(found) == len({flag.name for flag in found}) == 195 and len(flags.group("known")) == 79
    assert all((ASSETS / "flags" / f"{flag.code}.png").is_file() for flag in found)
    names = {flag.code: flag.name for flag in found}
    for group in flags.GROUPS:
        for flag in flags.group(group):
            question = flags.question(flag, group, rng)
            assert len(set(question.choices)) == 4 and question.choices[question.right] == flag.name
            for pair in flags.ALIKE:
                assert len({names[code] for code in pair} & set(question.choices)) < 2


async def test_flag_quiz(games):  # noqa: F811
    robin, kim = await games.member(coins=0), await games.member("Kim", 0)
    opened = await games.command(robin, play="flags")
    assert menus(opened.shown)["category"][:3] == ["all", "known", "europe"]
    await games.press(robin, "length", "3")
    await games.press(robin, "category", "africa")
    asked = await games.press(robin, "start")
    session = games.session(robin)
    question = session.questions[0]
    assert "Africa" in text(asked.shown) and asked.file.startswith(b"\x89PNG") and len(session.questions) == 3
    assert question.choices[question.right] not in str([item.description for item in parts(asked.shown)
                                                       if isinstance(item, discord.ui.MediaGallery)
                                                       for item in item.items])
    assert "You answered" in (await games.press(kim, f"a{question.right}", owner=robin)).last
    await games.press(robin, f"a{(question.right + 1) % 4}")
    await games.press(robin, "stop")
    assert session.phase == "over"


# ------------------------------------------------------------------------------ Horse Race


def test_a_race_is_fair():
    from games.rules import horserace

    rng = random.Random(4)
    for _ in range(50):
        race = horserace.Race(rng, 3)
        assert len(set(race.names)) == 6 and sum(map(race.chance, range(6))) == pytest.approx(1)
        for horse in range(6):
            assert race.chance(horse) * race.pays(horse) == pytest.approx(97, abs=0.3)
        ways = horserace.ways(race.run(), rng)
        assert sorted(race.order) == list(range(6)) and [race.worth(horse) > 0 for horse in race.order] == [True] + [
            False] * 5
        assert sorted(range(6), key=lambda horse: -ways[horse][-1]) == race.order
        assert all(before < after for way in ways for before, after in zip(way, way[1:], strict=False))


async def test_a_race_for_coins(games):  # noqa: F811
    robin, kim, alex = await games.member(), await games.member("Kim"), await games.member("Alex", 150)
    await games.set(movies=False, wait=0)
    opened = await games.command(robin, play="horserace", bet="100")
    session, before = games.session(robin), session_pays(games.session(robin))
    assert buttons(opened.shown)["play"].disabled and len(menus(opened.shown)["horse"]) == 7
    await games.press(robin, "horse", "0")
    await games.press(kim, "horse", "1", owner=robin)
    await games.press(alex, "horse", "1", owner=robin)
    assert "somebody else's" in (await games.press(kim, "play", owner=robin)).last
    # With a higher bet, the others have to agree again. Alex cannot pay it.
    await games.press(robin, "double")
    assert session._ready() == [] and "3 of you have to choose again" in text(session.origin.shown)
    await games.press(robin, "horse", "0")
    await games.press(kim, "horse", "1", owner=robin)
    assert "You only have" in (await games.press(alex, "horse", "1", owner=robin)).last
    await games.press(robin, "half")
    await games.press(robin, "horse", "0")
    await games.press(kim, "horse", "1", owner=robin)
    await games.press(alex, "horse", "none", owner=robin)
    await games.press(alex, "horse", "2", owner=robin)
    await database.set_balance(alex.id, 20)             # Spent somewhere else in the meantime.
    session.race.run = lambda: session.race.order.extend([1, 0, 2, 3, 4, 5])
    done = await games.press(robin, "play")
    assert "Alex could not take part" in text(done.shown) and await games.coins(alex) == 20
    assert await games.coins(robin) == 900 and await games.coins(kim) == 900 + before[1]
    assert "came 2nd" in text(done.shown) and not await games.store.open_rounds()
    new = await games.press(kim, "table", owner=robin)          # Anybody can go on with the next race.
    assert session.owner is kim and not session.riders and buttons(new.shown)["play"].disabled


def session_pays(session):
    return [session.race.pays(horse) for horse in range(6)]


async def test_a_race_for_fun_with_its_movie(games):  # noqa: F811
    await games.set(gambling=False, wait=0, movies=True)
    robin = await games.member(coins=0)
    opened = await games.command(robin, play="horserace")
    assert set(buttons(opened.shown)) == {"play"} and "Pays" not in str(opened.shown.to_components())
    await games.press(robin, "horse", "3")
    started = await games.press(robin, "play")
    session = games.session(robin)
    assert started.file.startswith(b"GIF") and "They are off" in text(started.shown)
    assert (await games.store.total(robin.id, "horserace"))["played"] == 1 and await games.coins(robin) == 0
    session.task.cancel()


async def test_a_race_gives_bets_back_when_discord_fails(games):  # noqa: F811
    robin = await games.member()
    await games.set(movies=False)
    await games.command(robin, play="horserace", bet="100")
    await games.press(robin, "horse", "3")
    session = games.session(robin)

    def broken():
        raise RuntimeError

    session.race.run = broken
    await games.press(robin, "play")
    assert await games.coins(robin) == 1000 and session.phase == "bet"


# ------------------------------------------------------------------------------ Battleship


def test_battleship_rules():
    from games.rules import battleship

    rng = random.Random(2)
    assert battleship.read("b3") == battleship.read(" 3 B") == 17 and battleship.name(17) == "B3"
    assert [battleship.read(words) for words in ("", "I1", "A9", "AA", "A10")] == [None] * 5
    average = {}
    for level in battleship.LEVELS:
        shots = []
        for _ in range(40):
            sea = battleship.Sea(battleship.arrange(rng))
            fields = [place for ship in sea.fleet for place in ship]
            assert len(fields) == len(set(fields)) == sum(battleship.SHIPS)
            for ship in sea.fleet:      # No ship touches another one.
                others = set(fields) - set(ship)
                assert others.isdisjoint(battleship._around(ship))
            while not sea.over:
                sea.fire(sea.aim(level, rng))
            shots.append(len(sea.shots))
        average[level] = sum(shots) / 40
    assert average["easy"] > average["medium"] > average["hard"]
    with pytest.raises(ValueError):
        sea.fire(sea.shots[0])


async def test_battleship_against_a_friend(games):  # noqa: F811
    await games.set(stakes=True)
    robin, kim = await games.member(), await games.member("Kim")
    await games.command(robin, play="battleship", bet="100", opponent=kim)
    await games.press(kim, "accept", owner=robin)
    session = games.session(robin)
    places = [(0, 1, 2, 3), (16, 17, 18), (32, 33, 34), (48, 49), (6, 7)]
    first = await games.press(robin, "fleet")
    assert first.private and set(buttons(first.shown)) == {"shuffle"}
    was = session.seas[0].fleet
    await games.press(robin, "shuffle")
    assert session.seas[0].fleet != was
    for sea in session.seas:
        sea.fleet = list(places)
    assert "not your turn" in (await games.press(kim, "x0", owner=robin)).last
    assert "column first" in (await games.press(robin, "y0")).last
    await games.press(robin, "x0")
    hit = await games.press(robin, "y0")
    assert "hits at A1" in text(hit.shown) and session.turn == 0            # After a hit, you shoot again.
    assert "stay where they are" in (await games.press(kim, "shuffle", owner=robin)).last
    assert "fleet" not in buttons((await games.press(kim, "fleet", owner=robin)).shown)
    form = (await games.press(robin, "type")).modal
    assert "A1 to H8" in (await write(form, robin, games.channel, "K1")).last
    miss = await write(form, robin, games.channel, "b2")
    assert "misses at B2" in text(miss.shown) and session.turn == 1
    assert "shot already" in (await write(form, robin, games.channel, "b4")).last
    for place in (place for ship in places for place in ship):
        await games.press(kim, f"x{place % 8}", owner=robin)
        done = await games.press(kim, f"y{place // 8}", owner=robin)
    assert "Kim** wins" in text(done.shown) and [await games.coins(who) for who in (robin, kim)] == [900, 1100]
    _, rounds = await games.store.rounds("battleship", None, 0, 5)
    assert all("0 to 5 ships sunk" in row["detail"] for row in rounds)


async def test_battleship_against_the_bot(games):  # noqa: F811
    robin = await games.member()
    await games.command(robin, play="battleship")
    await games.press(robin, "level", "hard")
    await games.press(robin, "bot")
    session = games.session(robin)
    for place in range(64):
        if session.phase != "play":
            break
        if place in session.seas[1].shots:
            continue
        await games.press(robin, f"x{place % 8}")
        shown = await games.press(robin, f"y{place // 8}")
        assert session.phase == "over" or session.turn == 0
    assert session.phase == "over" and "wins against" in text(shown.shown)
    await games.press(robin, "again")
    await games.press(robin, "resign")
    assert session.winner == 1


# ---------------------------------------------------------------------------- Colour Clash


def clash_with(hands, top, **more):
    from games.rules import colourclash as rules

    table = rules.Clash(random.Random(1), len(hands))
    table.hands = [[rules.Card(*card) for card in hand] for hand in hands]
    table.pile, table.turn = [rules.Card(*top)], 0
    for key, value in more.items():
        setattr(table, key, value)
    return table, rules


def test_colour_clash_rules():
    nine, block = ("red", "9"), ("red", "block")
    table, rules = clash_with([[nine, block, ("blue", "3"), ("", "+3")], [nine] * 2, [nine] * 2], ("red", "5"))
    assert {card.face for card in table.possible(0)} == {"9", "block", "+3"}
    assert table.play(rules.Card(*block)) == (1, 0) and table.turn == 2
    assert table.play(rules.Card(*nine)) is None and table.turn == 0
    with pytest.raises(ValueError):
        table.play(rules.Card("", "+3"))        # Without a colour.
    assert table.play(rules.Card("", "+3"), "blue") == (1, 3) and len(table.hands[1]) == 5
    assert table.top == ("blue", "+3") and table.turn == 2 and not table.possible(2)
    # With two players, turning around is another go.
    table, rules = clash_with([[("red", "turn"), nine], [nine]], ("red", "5"))
    assert table.play(rules.Card("red", "turn")) == (1, 0) and table.turn == 0 and table.way == -1
    table.play(rules.Card(*nine))
    assert table.winner == 0
    # A drawn card that fits can be played or kept, and nothing else.
    table, rules = clash_with([[nine, ("blue", "1")], [nine]], ("blue", "5"), stock=[rules.Card("blue", "2")])
    assert table.draw() == ("blue", "2") and table.possible(0) == [("blue", "2")] and table.turn == 0
    table.keep()
    assert table.turn == 1
    # An empty stock is filled with the cards below the top one, and jokers forget their colour.
    table.stock, table.pile = [], [rules.Card("green", "joker"), rules.Card("blue", "5")]
    assert table.draw() == ("", "joker")


def test_bots_finish_every_game():
    from games.rules import colourclash as rules

    rng = random.Random(6)
    for number in range(150):
        table, moves = rules.Clash(rng, 2 + number % 5), 0
        while not table.over:
            moves += 1
            assert moves < 3000
            if moves == 9 and number % 3 == 0 and len(table.playing()) > 2:
                table.leave(table.turn)
            elif choice := table.think():
                table.play(*choice)
            elif table.drawn:
                table.keep()
            else:
                table.draw()
            held = sum(len(hand) for hand in table.hands if hand is not None)
            assert held + len(table.pile) + len(table.stock) == len(rules.DECK) == 104


async def clash_table(games, *members, bet=None):  # noqa: F811
    await games.command(members[0], play="colourclash", bet=bet)
    for member in members[1:]:
        await games.press(member, "join", owner=members[0])
    await games.press(members[0], "start")
    session = games.session(members[0])
    return session, type(session.table.top)


async def test_colour_clash_for_coins(games):  # noqa: F811
    await games.set(stakes=True)
    robin, kim = await games.member(), await games.member("Kim")
    session, card = await clash_table(games, robin, kim, bet="100")
    table = session.table
    assert await games.coins(robin) == await games.coins(kim) == 900
    table.hands = [[card("red", "9"), card("", "joker")], [card("blue", "1"), card("blue", "2")]]
    table.pile, table.turn, table.stock = [card("red", "5")], 0, [card("green", "7")] * 9
    theirs = await games.press(kim, "cards", owner=robin)
    assert theirs.private and not menus(theirs.shown) and "Waiting for" in text(theirs.shown)
    assert "not your turn" in (await games.press(kim, "take", owner=robin)).last
    mine = await games.press(robin, "cards")
    assert set(menus(mine.shown)["put"]) == {"red|9", "red|joker", "yellow|joker", "green|joker", "blue|joker"}
    assert "does not fit" in (await games.press(robin, "put", "blue|1")).last
    played = await games.press(robin, "put", "blue|joker")
    assert "Waiting for" in text(played.shown) and "Last card!" in text(session.origin.shown)
    assert menus(theirs.shown)["put"] == ["blue|1", "blue|2"]       # Kim's own message knows it is their turn.
    await games.press(kim, "put", "blue|2", owner=robin)
    drew = await games.press(robin, "take")
    assert "Waiting for" in text(drew.shown) and len(table.hands[0]) == 2      # It did not fit, so Kim is next.
    won = await games.press(kim, "put", "blue|1", owner=robin)
    assert "You win" in text(won.shown) and "Kim" in text(session.origin.shown)
    assert [await games.coins(who) for who in (robin, kim)] == [900, 1100] and session.phase == "over"
    assert "over" in (await games.press(robin, "put", "red|9")).last
    assert "cards left" in text(session.origin.shown)


async def test_colour_clash_leaving_and_time(games):  # noqa: F811
    await games.set(stakes=True)
    robin, kim, alex = await games.member(), await games.member("Kim"), await games.member("Alex")
    session, _ = await clash_table(games, robin, kim, alex, bet="100")
    seat = session.turn
    await session.time_up()
    assert session.turn != seat and session.people[seat].missed == 1
    await games.press(robin, "leave")
    assert session.owner is kim and session.phase == "play" and await games.coins(robin) == 900
    session.people[session.turn].missed = 1
    last = next(member for member in (kim, alex) if member is not session.people[session.turn].member)
    await session.time_up()
    assert session.phase == "over" and await games.coins(last) == 900 + 300
    assert "did not react" in text(session.origin.shown)


async def test_colour_clash_with_bots_gets_a_new_message(games):  # noqa: F811
    robin = await games.member(coins=0)
    await games.command(robin, play="colourclash")
    await games.press(robin, "bot")
    await games.press(robin, "start")
    session = games.session(robin)
    card, table = type(session.table.top), session.table
    table.hands[0], table.pile, table.turn = [card("red", "9")] * 3, [card("red", "5")], 0
    old = session.origin
    await games.press(robin, "cards")
    session.shown_at = time.monotonic() - 13 * 60
    moved = await games.press(robin, "put", "red|9")
    assert "newer message" in text(old.shown) and not buttons(old.shown)
    assert session.origin is moved and not moved.private and "cards" in buttons(moved.shown)
    table.hands[1], table.turn = [card("red", "1")], 1
    await session.time_up()
    assert session.phase == "over" and "🥇 Bot Ada" in text(moved.shown)
    assert (await games.store.total(robin.id, "colourclash"))["lost"] == 1
    await games.press(robin, "again")
    await games.press(robin, "start")
    await games.press(robin, "leave")
    assert session.phase == "over"                  # Nobody wants to watch a bot play alone.


async def test_colour_clash_gives_bets_back_at_the_end(games):  # noqa: F811
    await games.set(stakes=True)
    robin, kim = await games.member(), await games.member("Kim")
    await clash_table(games, robin, kim, bet="100")
    await games.service.stop()
    assert await games.coins(robin) == await games.coins(kim) == 1000


# ---------------------------------------------------------------------------------- upgrades


async def test_new_games_do_not_turn_on_gambling():
    from games.access import keep_habits
    from games.catalog import GAMES

    class Settings:
        def __init__(self, **values):
            self.values = {"stakes": False, **{f"on_{game}": False for game in GAMES}, **values}

        async def all(self):
            return self.values

        async def set(self, key, value):
            self.values[key] = value

    quiet, lively = Settings(on_horserace=True), Settings(on_slots=True)
    for settings in (quiet, lively):
        await keep_habits(settings, {"prizes": False})
    assert "gambling" not in quiet.values and lively.values["gambling"]


assert Interaction
