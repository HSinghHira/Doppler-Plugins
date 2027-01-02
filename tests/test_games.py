"""Games: the rules, coins that never get lost, and every game played through its buttons."""

import asyncio
import random
import time
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

from dopplerbot import database

CASINO = ("blackjack", "slots", "roulette", "crash", "mines", "plinko", "higherlower", "baccarat", "videopoker",
          "tower", "keno", "scratch", "horserace")


class Interaction(fakes.Interaction):
    """Keeps the newest message, the way Discord shows it to everybody, and private answers apart."""

    def __init__(self, user, channel, custom_id=None, values=()):
        super().__init__(user, channel)
        self.type = discord.InteractionType.component
        self.data = {"custom_id": custom_id, "values": list(values)}
        self.response = SimpleNamespace(
            is_done=lambda: self._done, defer=self._defer, send_message=self._new, send_modal=self._modal,
            edit_message=self._edit,
        )
        self.followup = SimpleNamespace(send=self._new)
        self.edit_original_response = self._edit
        self.shown, self.private, self.file, self.mentions, self.error = None, None, None, None, None

    async def _new(self, content=None, *, view=None, file=None, ephemeral=False, allowed_mentions=None):
        assert not self._done or view is None
        self._done, self.private, self.mentions = True, ephemeral, allowed_mentions
        if view is not None:
            self._take(view, file)
        self.answers.append(content)

    async def _edit(self, *, view, attachments=(), allowed_mentions=None):
        if self.error:
            raise self.error
        self._done = True
        self._take(view, next(iter(attachments), None))

    def _take(self, view, file):
        assert view.is_finished() and view.total_children_count <= 40
        assert view.content_length() <= 4000
        view.to_components()
        self.shown, self.file = view, file.fp.getvalue() if file else None


def parts(view):
    return list(view.walk_children())


def text(view) -> str:
    return "\n".join(item.content for item in parts(view) if isinstance(item, discord.ui.TextDisplay))


def buttons(view) -> dict:
    """Buttons by what they do."""
    return {item.custom_id.split(":", 2)[2]: item for item in parts(view) if isinstance(item, discord.ui.Button)}


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self.http, self.bot, self.guild = doppler, http, doppler.bot, doppler.guild
        self.channel = self.guild.channel("games")
        self.emojis = []

        async def fetch():
            return list(self.emojis)

        async def create(*, name, image):
            assert image.startswith(b"\x89PNG") and len(image) < 256_000
            self.emojis.append(discord.PartialEmoji(name=name, id=fakes.next_id()))
            return self.emojis[-1]

        self.bot.fetch_application_emojis, self.bot.create_application_emoji = fetch, create

    plugin = property(lambda self: self.doppler.registry.loaded["games"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)
        await self.service.config()

    async def member(self, name="Robin", coins=1000, **options):
        member = fakes.Member(self.guild, name, **options)
        member.name = name.lower()
        self.guild.members.append(member)
        await database.set_balance(member.id, coins)
        return member

    async def coins(self, member) -> int:
        return await database.get_balance(member.id)

    async def command(self, user, name="game", channel=None, **arguments):
        interaction = Interaction(user, channel or self.channel)
        cog = self.bot.get_cog("GameRoomCog")
        await next(c for c in cog.walk_app_commands() if c.name == name).callback(cog, interaction, **arguments)
        return interaction

    async def raw(self, user, custom_id, values=(), channel=None):
        interaction = Interaction(user, channel or self.channel, custom_id, values)
        for listener in self.bot.extra_events["on_interaction"]:
            await listener(interaction)
        return interaction

    def session(self, user):
        return next(session for session in self.service.sessions.values() if session.owner.id == user.id)

    async def press(self, user, action, *values, owner=None):
        return await self.raw(user, f"games:{self.session(owner or user).key}:{action}", values)

    async def call(self, method, path, body=None):
        async with self.http.request(method, f"/games{path}", **({} if body is None else {"json": body})) as response:
            return response.status, await response.json()

    def rig(self, **methods):
        """Decide what chance brings."""
        rng = random.Random(7)
        for name, method in methods.items():
            setattr(rng, name, method)
        self.service.rng = rng
        for session in self.service.sessions.values():
            session.rng = rng


@pytest.fixture
async def games(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "games")
    assert await doppler.registry.load("games"), doppler.registry.errors
    await harness.set(**{f"on_{game}": True for game in (*CASINO, "lottery")}, gambling=True, prizes=True,
                      movies=False, wait=0, loss_day=0)
    return harness


@pytest.fixture
def rules(games):
    """The modules of the loaded plugin."""
    import sys
    name = type(games.service).__module__.rpartition(".")[0]
    return SimpleNamespace(**{part: sys.modules[f"{name}.rules.{part}"] for part in
                              ("blackjack", "slots", "roulette", "crash", "mines", "plinko", "higherlower", "connect4",
                               "rps")},
                           pictures=sys.modules[f"{name}.pictures"], questions=sys.modules[f"{name}.questions"],
                           trivia=sys.modules[f"{name}.play.trivia"], session=sys.modules[f"{name}.play.session"],
                           crash_table=sys.modules[f"{name}.play.crash"], gif=sys.modules[f"{name}.gif"],
                           lobby=sys.modules[f"{name}.lobby"], money=sys.modules[f"{name}.money"],
                           errors=sys.modules[f"{name}.errors"])


# -------------------------------------------------------------------- playing, by pressing buttons


async def test_a_new_server_has_games_but_no_gambling(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "games")
    assert await doppler.registry.load("games"), doppler.registry.errors
    await harness.set(stakes=True)
    config = await harness.service.config()
    assert config.off == {"counting"} and not config.gambling and not config.prizes and not config.stakes
    assert config.trivia_coins == config.hangman_coins == config.counting_coins == 0
    robin = await harness.member()
    assert "just for fun" in (await harness.command(robin, play="slots", bet="10")).last
    await harness.set(on_slots=False)
    assert "turned off" in (await harness.command(robin, play="slots")).last
    assert await harness.coins(robin) == 1000


@pytest.mark.parametrize("game", CASINO)
async def test_every_casino_game_keeps_count_of_coins(games, game):
    """Play many rounds at random. Coins, rounds and totals have to agree all the time."""
    robin, luck = await games.member(coins=100_000), random.Random(3)
    games.rig()
    opened = await games.command(robin, play=game)
    assert any(words in text(opened.shown) for words in ("Your bet", "Each chip", "Each bet"))
    assert opened.file.startswith(b"\x89PNG") and not opened.private
    rounds = 0
    for _ in range(100):
        session = games.session(robin)
        view = (await session._render())[0]
        usable = [action for action, button in buttons(view).items()
                  if not button.disabled and action not in ("bet", "numbers")]
        if game == "roulette" and session.phase == "bet" and not session.chips:
            pressed = await games.press(robin, "place", luck.choice(("red", "dozen2", "column1")))
        elif game == "baccarat" and not session.side:
            pressed = await games.press(robin, "side", "banker")
        elif game == "horserace" and session.phase == "bet" and not session.ready():
            pressed = await games.press(robin, "horse", luck.choice("012345"))
        elif session.phase != "play" and "play" in usable:
            pressed = await games.press(robin, "play")
        else:
            pressed = await games.press(robin, luck.choice([a for a in usable if a not in ("half", "double", "undo")
                                                            or session.phase == "play"]))
        assert pressed.last is None, pressed.last
        rows = await games.store.totals(robin.id)
        rounds = rows[0]["played"] if rows else 0
        running = session.bet.stake if session.phase == "play" else 0
        change = sum(row["returned"] - row["staked"] for row in rows)
        assert await games.coins(robin) == 100_000 + change - running
        assert bool(await games.store.open_rounds()) == (session.phase == "play")
    assert rounds >= 5
    if game == "crash":
        await games.service.stop()


async def test_a_typed_bet_starts_right_away(games):
    robin = await games.member()
    games.rig(choices=lambda names, weights, k: ["seven"] * k)
    played = await games.command(robin, play="Slots", bet="100")
    assert "wins" in text(played.shown) and "5 " not in text(played.shown).splitlines()[0]
    assert await games.coins(robin) == 1000 - 100 + 25_000
    (row,) = await games.store.totals(robin.id)
    assert (row["played"], row["won"], row["staked"], row["returned"], row["best"]) == (1, 1, 100, 25_000, 24_900)


async def test_animations_show_the_result_afterwards(games, rules, monkeypatch):
    robin = await games.member()
    await games.set(movies=True)
    naps = []
    real = asyncio.sleep

    async def nap(seconds):
        naps.append(seconds)
        await real(0)

    for game in ("slots", "plinko", "keno"):
        played = await games.command(robin, play=game, bet="50")
        session = games.session(robin)
        assert played.file.startswith(b"GIF89a") and session.phase == "movie"
        assert "loses" not in text(played.shown) and "wins" not in text(played.shown)
        assert not await games.store.open_rounds()      # Settled before anybody sees it.
        assert "Wait" in (await games.press(robin, "play")).last
        session.task.cancel()
        monkeypatch.setattr(asyncio, "sleep", nap)
        session.phase = "over"
        await session.reveal(played, lambda: rules.pictures.machine_movie([["star"] * 3] * 3), "")
        await session.task
        monkeypatch.setattr(asyncio, "sleep", real)
        assert naps and played.file.startswith(b"\x89PNG") and "play" in buttons(played.shown)
        games.service.forget(session)


async def test_blackjack_double_and_split(games, rules):
    robin = await games.member()
    eights = [7, 20]    # Two eights for the player, 10 and 7 for the dealer.

    def shuffle(shoe):
        shoe[:] = [9] * 20 + [1, 2, 1, 2, 9, 6, 9, 9, 9][::-1] + [6, eights[1], 9, eights[0]]

    games.rig(shuffle=shuffle)
    opened = await games.command(robin, play="blackjack", bet="100")
    session = games.session(robin)
    assert session.round.hands[0].cards == eights and not buttons(opened.shown)["split"].disabled
    assert await games.coins(robin) == 900
    await games.press(robin, "split")
    assert await games.coins(robin) == 800 and len(session.round.hands) == 2 and session.bet.stake == 200
    await games.press(robin, "double")
    assert await games.coins(robin) == 700 and session.round.hands[0].stake == 200
    await games.press(robin, "stand")
    assert session.phase == "over" and session.round.over
    paid = session.round.payout()
    assert await games.coins(robin) == 700 + paid
    assert "not possible" not in (await games.press(robin, "play")).answers


def test_blackjack_hands():
    from games.rules.blackjack import Blackjack, Hand, total
    assert total([0, 12]) == (21, True) and total([0, 0, 8]) == (21, True) and total([0, 12, 11, 5]) == (27, False)
    game = Blackjack(random.Random(1), 100)
    game.dealer, game.over = [9, 7], True       # 18
    for cards, outcome, back in (([0, 12], "blackjack", 250), ([9, 8], "won", 200), ([9, 7], "push", 100),
                                 ([9, 6], "lost", 0), ([9, 8, 7], "lost", 0), ([4, 6, 8], "won", 200)):
        game.hands = [Hand(cards, 100)]
        assert (game.outcome(game.hands[0]), game.payout()) == (outcome, back)
    game.dealer = [0, 12]
    for cards, outcome in (([0, 11], "push"), ([6, 6, 6], "lost")):
        assert game.outcome(Hand(cards, 100)) == outcome
    for seed in range(300):     # Whatever anybody presses, every game ends properly.
        rng = random.Random(seed)
        game = Blackjack(rng, 10)
        while not game.over:
            game.act(rng.choice([choice for choice, possible in game.choices().items() if possible]))
        assert 1 <= len(game.hands) <= 4 and 0 <= game.payout() <= 2.5 * sum(hand.stake for hand in game.hands)
        dealer = total(game.dealer)[0]
        assert dealer >= 17 or all(hand.bust or game.outcome(hand) == "blackjack" for hand in game.hands)


async def test_roulette_places_chips_and_pays_them(games):
    robin = await games.member(coins=1000)
    await games.command(robin, play="roulette", bet="10")
    assert buttons((await games.press(robin, "half")).shown)["play"].disabled       # No chip yet.
    first = await games.press(robin, "place", "red")
    menu = next(item for item in parts(first.shown) if isinstance(item, discord.ui.Select))
    form = (await games.raw(robin, menu.custom_id, ["number"])).modal
    answer = Interaction(robin, games.channel)
    form.field._value = "7, 17 32"
    await form.on_submit(answer)
    session = games.session(robin)
    assert [spot for spot, _ in session.chips] == ["red", "n7", "n17", "n32"] and session.cost == 40
    await games.press(robin, "undo")
    form.field._value = "99"
    await form.on_submit(wrong := Interaction(robin, games.channel))
    assert "no field" in wrong.last and session.cost == 30
    games.rig(randrange=lambda *_: 7)
    done = await games.press(robin, "play")
    assert await games.coins(robin) == 1000 - 30 + 20 + 360 and "**7**" in text(done.shown)
    await games.press(robin, "table")
    for _ in range(9):
        await games.press(robin, "place", "black")
    assert "up to 12" in (await games.press(robin, "place", "black")).last


async def test_mines_opens_tiles_and_cashes_out(games, rules):
    robin = await games.member()
    games.rig(sample=lambda tiles, count: [0, 1, 2][:count])
    await games.command(robin, play="mines", bet="100")
    assert "at least one" in (await games.press(robin, "out")).last
    await games.press(robin, "t5")
    assert "open already" in (await games.press(robin, "t5")).last
    shown = await games.press(robin, "t6")
    worth = rules.mines.multiplier(3, 2, 3)
    assert f"{worth:,}"[:1] in buttons(shown.shown)["out"].label and len(buttons(shown.shown)) == 27
    await games.press(robin, "out")
    assert await games.coins(robin) == 900 + worth
    await games.press(robin, "play")
    boom = await games.press(robin, "t0")
    assert "Boom" in text(boom.shown) and await games.coins(robin) == 800 + worth
    for bad in ("t25", "t-1", "tx", "nope"):
        await games.press(robin, "play")
        assert (await games.press(robin, bad)).last


async def test_crash_by_hand_and_by_itself(games, rules, monkeypatch):
    monkeypatch.setattr(rules.crash_table, "TICK", 0.02)
    monkeypatch.setattr(rules.crash, "GROWTH", 8.0)
    robin = await games.member()
    games.rig(random=lambda: 0.95)      # Explodes at 19.4×.
    flight = await games.command(robin, play="crash", bet="100")
    session = games.session(robin)
    await asyncio.sleep(0.15)
    pressed = await games.press(robin, "out")
    assert 100 < session.reached < 1940 and "Out at" in text(pressed.shown)
    assert await games.coins(robin) == 900 + session.reached
    assert flight.file                          # It changed while it flew.

    await games.press(robin, "table")
    await games.press(robin, "target", "200")
    before = await games.coins(robin)
    await games.press(robin, "play")
    await session.task
    assert session.reached == 200 and await games.coins(robin) == before + 100

    games.rig(random=lambda: 0.01)      # Explodes right away.
    await games.press(robin, "play")
    await session.task
    assert session.reached == 100 and session.paid == 0 and await games.coins(robin) == before

    await games.press(robin, "table")
    await games.press(robin, "target", "0")
    await games.set(win_max=300)
    games.rig(random=lambda: 0.95)
    await games.press(robin, "play")
    await session.task
    assert session.paid == 300          # The most a round can pay ends the flight.


async def test_higher_or_lower(games):
    robin, cards = await games.member(), iter([6, 9, 9, 12, 0, 5])
    games.rig(randrange=lambda *_: next(cards))
    await games.command(robin, play="higherlower", bet="100")
    await games.press(robin, "higher")          # 7 to 10: fair is 12 / 6, so 2 × 0.97.
    session = games.session(robin)
    assert session.round.worth == 194
    same = await games.press(robin, "lower")
    assert "same rank" in text(same.shown) and session.round.worth == 194
    await games.press(robin, "skip")            # A king.
    assert buttons((await session._render())[0])["higher"].disabled and "skip" in buttons((await session._render())[0])
    assert "not possible" in (await games.press(robin, "higher")).last
    await games.press(robin, "out")
    assert await games.coins(robin) == 900 + 194


# ------------------------------------------------------------------------------------- against others


async def test_rock_paper_scissors_for_coins(games):
    robin, kim, alex = await games.member(), await games.member("Kim"), await games.member("Alex")
    refused = await games.command(robin, play="rps", bet="100", opponent=kim)
    assert "cannot play each other for coins" in refused.last
    await games.set(stakes=True)
    asked = await games.command(robin, play="rps", bet="100", opponent=kim)
    assert kim.mention in text(asked.shown) and asked.mentions.users == [kim]
    assert "for Kim" in (await games.press(alex, "accept", owner=robin)).last
    assert "Somebody else" in (await games.press(robin, "accept")).last
    await games.press(robin, "length", "2")
    await games.press(kim, "accept", owner=robin)
    assert await games.coins(robin) == await games.coins(kim) == 900
    assert "not part of this game" in (await games.press(alex, "rock", owner=robin)).last
    chosen = await games.press(robin, "rock")
    assert "has chosen" in text(chosen.shown) and "Rock against" not in text(chosen.shown)
    assert "already" in (await games.press(robin, "paper")).last
    await games.press(kim, "scissors", owner=robin)
    await games.press(robin, "paper")
    draw = await games.press(kim, "paper", owner=robin)
    assert "draw" in text(draw.shown)
    await games.press(robin, "paper")
    end = await games.press(kim, "rock", owner=robin)
    assert "Robin** wins" in text(end.shown) and await games.coins(robin) == 1100 and await games.coins(kim) == 900
    await games.press(kim, "again", owner=robin)
    session = games.session(kim)
    assert session.phase == "invite" and session.opponent is robin
    await games.press(robin, "decline", owner=kim)
    assert not games.service.sessions and not await games.store.open_rounds()


async def test_a_duel_refunds_when_one_cannot_pay(games):
    await games.set(stakes=True)
    robin, kim = await games.member(), await games.member("Kim", coins=5)
    await games.command(robin, play="connect4", bet="100")
    assert "Kim: You only have" in (await games.press(kim, "accept", owner=robin)).last
    assert await games.coins(robin) == 1000 and await games.coins(kim) == 5 and not await games.store.open_rounds()


async def test_connect_four(games):
    robin, kim = await games.member(), await games.member("Kim")
    await games.command(robin, play="connect4", opponent=kim)
    await games.press(kim, "accept", owner=robin)
    assert "not your turn" in (await games.press(kim, "c0", owner=robin)).last
    for _ in range(3):
        await games.press(robin, "c0")
        await games.press(kim, "c1", owner=robin)
    won = await games.press(robin, "c0")
    assert "Robin** wins" in text(won.shown)
    assert {row["game"]: row["won"] for row in await games.store.totals(robin.id)} == {"connect4": 1}
    # The other one goes first next time.
    await games.press(robin, "again")
    await games.press(kim, "accept", owner=robin)
    assert "not your turn" in (await games.press(robin, "c0")).last
    await games.press(robin, "resign")
    assert (await games.store.totals(kim.id))[0]["won"] == 1


async def test_connect_four_against_the_bot(games):
    robin = await games.member()
    await games.command(robin, play="connect4")
    await games.press(robin, "level", "hard")
    await games.press(robin, "bot")
    session = games.session(robin)
    for _ in range(21):
        if session.phase != "play":
            break
        await games.press(robin, f"c{session.board.open()[0]}")
        assert session.phase == "over" or session.board.turn == 0
    assert session.phase == "over"


def test_the_bot_sees_four_in_a_row():
    from games.rules.connect4 import Connect4
    rng = random.Random(1)
    board = Connect4([[0, 0, 0], [1, 1], [1], [], [], [], []], turn=1)
    assert board.think("hard", rng) == 0            # It has to block.
    board = Connect4([[0, 0, 0], [1, 1, 1], [], [], [], [], []], turn=1)
    assert board.think("hard", rng) == 1            # Winning is better than blocking.
    assert board.columns == [[0, 0, 0], [1, 1, 1], [], [], [], [], []]
    with pytest.raises(ValueError):
        board.drop(7)
    for line, moves in (("across", (0, 0, 1, 1, 2, 2, 3)), ("up", (0, 1, 1, 2, 2, 3, 2, 3, 3, 6, 3)),):
        board = Connect4()
        for column in moves:
            assert board.line is None, line
            board.drop(column)
        assert board.line, line


async def quiz(games, rules, monkeypatch):
    monkeypatch.setattr(rules.trivia, "PAUSE", 0.05)
    monkeypatch.setattr(rules.trivia, "AFTER_ANSWER", 0.15)


async def test_trivia_for_everybody(games, rules, monkeypatch):
    await quiz(games, rules, monkeypatch)
    robin, kim = await games.member(coins=0), await games.member("Kim", coins=0)
    opened = await games.command(robin, play="trivia")
    assert "270 questions" in str([option.description for item in parts(opened.shown) if hasattr(item, "options")
                                   for option in item.options])
    await games.press(robin, "length", "3")
    assert "somebody else" in (await games.press(kim, "start", owner=robin)).last
    started = await games.press(robin, "start")
    session = games.session(robin)
    for number in range(3):
        async with asyncio.timeout(3):
            while session.at != number or session.phase != "asking":    # noqa: ASYNC110
                await asyncio.sleep(0.01)
        right = session.questions[number].right
        answer = await games.press(robin, f"a{right}")
        assert answer.private and "You answered" in answer.last
        assert "already" in (await games.press(robin, f"a{right}")).last
        await games.press(kim, f"a{(right + 1) % 4}", owner=robin)
    await asyncio.wait_for(session.task, 3)
    assert "The quiz is over" in text(started.shown) and "🥇 Robin" in text(started.shown)
    assert await games.coins(robin) == 30 and await games.coins(kim) == 0
    (row,) = await games.store.totals(robin.id)
    assert row["won"] == 1 and 300 <= row["points"] <= 450
    # No more than the daily limit.
    await games.set(trivia_day=35)
    assert await games.service.bank.reward(robin, "trivia", 30, 35) == 5
    assert await games.service.bank.reward(robin, "trivia", 30, 35) == 0


def test_built_in_questions():
    from games import questions
    found = questions.built_in()
    assert len(found) == 270 and len({question.text for question in found}) == 270
    for question in found:
        assert question.category in questions.CATEGORIES and len(set(question.choices)) == 4, question
        assert len(question.text) <= questions.MAX_QUESTION and max(map(len, question.choices)) <= questions.MAX_ANSWER
        mixed = questions.shuffled(question, random.Random(len(question.text)))
        assert mixed.choices[mixed.right] == question.choices[0]


# ------------------------------------------------------------------------------ bets, limits and stops


async def test_bets_are_checked(games):
    robin = await games.member(coins=500)
    for bet, problem in (("5", "lowest bet"), ("5000", "highest bet"), ("600", "only have"), ("lots", "as a number"),
                         ("-5", "as a number"), ("1.5", "whole number")):
        assert problem in (await games.command(robin, play="plinko", bet=bet)).last, bet
    assert await games.coins(robin) == 500 and not games.service.sessions
    await games.set(most_plinko=50)
    assert "**50**" in (await games.command(robin, play="plinko", bet="60")).last
    role = games.guild.role("Adults")
    await games.set(bet_role_id=role.id)
    assert role.mention in (await games.command(robin, play="plinko", bet="20")).last
    robin.roles.append(role)
    assert (await games.command(robin, play="plinko", bet="20")).last is None
    assert "without a bet" in (await games.command(robin, play="trivia", bet="20")).last
    assert "not played against" in (await games.command(robin, play="plinko", opponent=robin)).last
    assert "no such game" in (await games.command(robin, play="chess")).last


def test_reading_amounts():
    from games import money
    from games.errors import GameError
    for words, value in (("250", 250), ("1,000", 1000), ("2.5k", 2500), ("half", 400),
                         ("ALL", 800), ("1m", 1_000_000), ("٣", 3)):
        assert money.amount(words, 800, 1000) == value
    for words in ("", "1e5", "1,00", "0.0001k", "9" * 13):
        with pytest.raises(GameError):
            money.amount(words, 800, 1000)
    assert [money.short(value) for value in (5, 999, 1500, 20_000, 2_500_000)] == ["5", "999", "1.5k", "20k", "2.5M"]


async def test_limits_for_losses(games):
    robin = await games.member(coins=10_000)
    await games.set(loss_day=250)
    games.rig(randrange=lambda *_: 0)
    for _ in range(2):
        await games.command(robin, play="roulette", bet="100")
        await games.press(robin, "place", "red")
        await games.press(robin, "play")
    assert await games.coins(robin) == 9_800
    assert "You can still bet" in (await games.press(robin, "play")).last
    assert "still bet" in (await games.command(robin, play="slots", bet="51")).last
    await games.service.bank.set_daily(robin.id, 200)
    assert "reached your limit" in (await games.command(robin, play="slots", bet="10")).last
    # Raising a limit of one's own takes a day.
    own = await games.service.bank.set_daily(robin.id, 5000)
    assert own["daily"] == 200 and own["next_daily"] == 5000 and own["next_at"] > time.time() + 86_000
    await games.service.bank.take_break(robin.id, 7)
    assert "taking a break" in (await games.command(robin, play="slots", bet="10")).last
    assert (await games.service.bank.take_break(robin.id, 1))["break_until"] > time.time() + 6 * 86_400


async def test_two_rounds_at_once_take_the_bet_once(games):
    robin = await games.member(coins=100)
    await games.command(robin, play="mines")
    session = games.session(robin)
    answers = await asyncio.gather(*(games.press(robin, "play") for _ in range(4)))
    assert session.phase == "play" and await games.coins(robin) == 0
    assert sum(answer.last is not None for answer in answers) == 3
    assert "still playing" in (await games.command(robin, play="blackjack", bet="10")).last
    assert len(await games.store.open_rounds()) == 1


async def test_others_cannot_press(games):
    robin, kim = await games.member(), await games.member("Kim")
    await games.command(robin, play="mines", bet="100")
    assert "somebody else's game" in (await games.press(kim, "t3", owner=robin)).last
    assert "is over" in (await games.raw(kim, "games:0123456789:t3")).last
    assert (await games.raw(kim, "other:thing")).answers == []


@pytest.mark.parametrize("game", ["blackjack", "mines", "higherlower"])
async def test_nobody_plays_on(games, rules, game):
    robin = await games.member()
    games.rig(shuffle=lambda shoe: shoe.__setitem__(slice(-4, None), [6, 9, 9, 9]))
    opened = await games.command(robin, play=game, bet="100")
    session = games.session(robin)
    session.touched -= 1000
    await games.service.tick()
    assert not games.service.sessions and not await games.store.open_rounds() and not buttons(opened.shown)
    # Blackjack stands with 20 against 17. The others give the bet back.
    assert await games.coins(robin) == (1100 if game == "blackjack" else 1000)


async def test_a_duel_runs_out_of_time(games):
    await games.set(stakes=True)
    robin, kim = await games.member(), await games.member("Kim")
    await games.command(robin, play="rps", bet="100", opponent=kim)
    await games.press(kim, "accept", owner=robin)
    await games.press(robin, "rock")
    games.session(robin).touched -= 1000
    await games.service.tick()
    assert await games.coins(robin) == 1100 and await games.coins(kim) == 900
    await games.command(robin, play="rps", bet="100", opponent=kim)
    await games.press(kim, "accept", owner=robin)
    games.session(robin).touched -= 1000
    await games.service.tick()
    assert await games.coins(robin) == 1100 and not await games.store.open_rounds()


async def test_unloading_gives_bets_back(games):
    await games.set(stakes=True)
    robin, kim = await games.member(), await games.member("Kim")
    await games.command(robin, play="mines", bet="100")
    await games.command(kim, play="crash", bet="100")
    old = games.session(robin).key
    assert await games.doppler.registry.unload("games")
    assert await games.coins(robin) == await games.coins(kim) == 1000
    assert await games.doppler.registry.load("games"), games.doppler.registry.errors
    gone = await games.raw(robin, f"games:{old}:t1")
    assert "went back to you" in gone.last
    assert not await games.store.totals(robin.id) and await games.store.lost_today(robin.id) == 0


async def test_after_a_crash_of_the_bot(games):
    """What was certain is given back. What was on its way is for staff to decide."""
    robin = await games.member()
    store = games.store
    sure, taking, paying = [await store.begin(robin.id, "mines", 100) for _ in range(3)]
    await store.staked(sure)
    await store.staked(paying)
    await store.move(paying, -300)
    await games.doppler.registry.unload("games")
    await games.doppler.registry.load("games")
    assert await games.coins(robin) == 1100
    status, history = await games.call("GET", "/history")
    unsure = {int(row["id"]): row for row in history["rounds"] if row["unsure"]}
    assert status == 200 and set(unsure) == {taking, paying} and history["rounds"][0]["unsure"]
    assert (await games.call("POST", "/decide", {"id": str(paying), "pay": True}))[1] == {"paid": 300}
    assert (await games.call("POST", "/decide", {"id": str(paying), "pay": True}))[0] == 404
    assert (await games.call("POST", "/decide", {"id": str(taking), "pay": False}))[1] == {"paid": 0}
    assert await games.coins(robin) == 1400


async def test_a_failing_message_never_keeps_a_bet(games):
    robin = await games.member()
    await games.command(robin, play="mines")
    interaction = Interaction(robin, games.channel, f"games:{games.session(robin).key}:play")
    interaction.error = fakes.not_found()
    for listener in games.bot.extra_events["on_interaction"]:
        await listener(interaction)
    assert await games.coins(robin) == 1000 and not await games.store.open_rounds()


# ------------------------------------------------------------------------------------------- the lobby


async def test_lobby_and_private_answers(games):
    robin = await games.member()
    lobby = await games.command(robin, "games")
    assert "before you hit a bomb" not in text(lobby.shown)     # All 25 games are on, so it is kept short.
    await games.set(**{f"on_{game}": False for game in (*CASINO, "flags", "wordguess") if game != "mines"})
    assert "before you hit a bomb" in text((await games.command(robin, "games")).shown)
    await games.set(**{f"on_{game}": True for game in CASINO})
    assert lobby.private and len([key for key in buttons(lobby.shown) if key.startswith("go-")]) == 24
    assert "go-counting" not in buttons(lobby.shown)
    casino, quiz_ = await games.raw(robin, "games:lobby:go-slots"), await games.raw(robin, "games:lobby:go-trivia")
    assert casino.private and not quiz_.private
    await games.command(robin, play="slots", bet="100")
    assert "1 played" in text((await games.raw(robin, "games:lobby:mine")).shown)
    for sort in ("", "best", "won", "played", "points", "nonsense"):
        assert (await games.raw(robin, "games:lobby:top", [sort] if sort else [])).shown
    await games.raw(robin, "games:lobby:break", ["7"])
    limits = await games.raw(robin, "games:lobby:limits")
    assert "taking a break" in text(limits.shown)
    form = (await games.raw(robin, "games:lobby:daily")).modal
    form.field._value = "2k"
    await form.on_submit(answer := Interaction(robin, games.channel))
    assert "**2,000** coins in 24 hours" in text(answer.shown)
    assert (await games.raw(robin, "games:lobby:go-nothing")).last


async def test_lobby_in_a_channel_follows_the_settings(games, monkeypatch):
    sent = []

    async def send(content=None, *, view=None, file=None, **_):
        message = fakes.Message(games.channel, content, view=view, file=file)
        games.channel.messages.append(message)
        sent.append(view)
        return message

    monkeypatch.setattr(games.channel, "send", send)
    partial = games.channel.get_partial_message

    def patched(message_id):
        found = partial(message_id)

        async def edit(*, view, attachments):
            assert attachments
            sent.append(view)
        found.edit = edit
        return found

    monkeypatch.setattr(games.channel, "get_partial_message", patched)
    status, places = await games.call("POST", "/lobby", {"channel": str(games.channel.id)})
    assert status == 200 and places["lobby"]["posted"] and len(games.channel.messages) == 1
    await games.call("POST", "/game", {"id": "crash", "on": False})
    assert "go-crash" not in buttons(sent[-1]) and "go-mines" in buttons(sent[-1])
    await games.call("POST", "/lobby", {"channel": str(games.channel.id)})
    assert len(games.channel.messages) == 1
    other = games.guild.channel("chat")
    await games.call("POST", "/places", {"channels": [str(other.id)]})
    robin = await games.member()
    assert (await games.command(robin, play="rps")).last is None        # The lobby's own channel is fine.
    third = games.guild.channel("serious")
    assert f"<#{other.id}>" in (await games.command(robin, play="rps", channel=third)).last
    assert (await games.call("POST", "/lobby/delete", {}))[1]["lobby"]["posted"] is False
    assert not games.channel.messages
    games.channel.deny(games.guild.me, "attach_files")
    status, answer = await games.call("POST", "/lobby", {"channel": str(games.channel.id)})
    assert status == 400 and "Attach Files" in answer["message"]


async def test_large_wins_are_announced(games):
    wins = games.guild.channel("big-wins")
    await games.set(wins_channel_id=wins.id, wins_from=1000)
    robin = await games.member("*Robin* <@123456789012345678>")
    games.rig(choices=lambda names, weights, k: ["seven"] * k)
    await games.command(robin, play="slots", bet="100")
    (message,) = wins.messages
    assert "24,900" in message.content and "<@1234" not in message.content and message.allowed_mentions.users is False
    wins.send_error = fakes.forbidden()
    await games.press(robin, "play")
    assert any("big-wins" in problem for problem in (await games.call("GET", "/overview"))[1]["problems"])


async def test_logos_become_emojis(games):
    async with asyncio.timeout(5):
        while len(games.service.logos.ready) < 25:      # noqa: ASYNC110
            await asyncio.sleep(0.01)
    robin = await games.member()
    shown = (await games.command(robin, "games")).shown
    assert "games_v1_slots" in text(shown) and buttons(shown)["go-slots"].emoji.id
    await games.service.logos.prepare()
    assert len(games.emojis) == 26


async def test_autocomplete_offers_what_is_on(games):
    await games.set(on_crash=False)
    cog = games.bot.get_cog("GameRoomCog")
    found = [choice.value for choice in await cog._names(None, "")]
    assert "crash" not in found and len(found) == 23
    assert [choice.value for choice in await cog._names(None, "conn")] == ["connect4"]


# ------------------------------------------------------------------------------------ rules and pictures


def test_odds_are_what_the_page_says():
    from fractions import Fraction

    from games.rules import crash, higherlower, mines, plinko, roulette, slots
    assert 0.96 < slots.returned() < 0.97
    for risk in plinko.TABLES:
        assert 0.97 < plinko.returned(risk) < 0.98 and len(plinko.slots(risk)) == 13
    for spot in roulette.SPOTS.values():
        assert Fraction(len(spot.numbers) * (spot.pays + 1), 37) == Fraction(36, 37)
    for bombs in mines.BOMBS:
        chance = Fraction(1)
        for opened in range(1, 26 - bombs):
            chance *= Fraction(26 - bombs - opened, 26 - opened)
            back = chance * mines.multiplier(bombs, opened, 3) / 100
            assert Fraction(97, 100) - Fraction(1, 100) < back <= Fraction(97, 100)
    rng = random.Random(5)
    points = [crash.crash_point(rng, 3) for _ in range(200_000)]
    for target in crash.TARGETS:
        share = sum(crash.survives(target, point) for point in points) * target / 100 / len(points)
        assert share == pytest.approx(0.97, abs=0.05), target
    for card in range(13):
        game = higherlower.HigherLower(rng, 3)
        game.cards = [card]
        for guess in ("higher", "lower"):
            if chance := game.chances(guess):
                assert chance * game.after(guess) / 100 <= Fraction(97, 100)


def test_pictures_and_animations():
    from games import gif, pictures
    from games.canvas import WHITE
    from games.rules import mines, roulette
    rng = random.Random(2)
    for number in (0, 17, 36):
        data, seconds = pictures.wheel_movie(number)
        assert data.startswith(b"GIF89a") and len(data) < 500_000 and 2 < seconds < 6
        assert pictures.wheel(number, [number] * 6, "+1", "won").startswith(b"\x89PNG")
    assert len(pictures.betting([(spot, "1.5k") for spot in roulette.SPOTS])) < 1_000_000
    for state in ("flying", "saved", "crashed"):
        for now in (100, 101, 250, 10_000):
            assert pictures.crash(now, state, "x", [100, 250]).startswith(b"\x89PNG")
    game = mines.Mines(rng, 24, 3)
    game.open(next(tile for tile in range(25) if tile not in game.hidden))
    assert pictures.mines(game, True, [("Bombs", "24", WHITE)])
    # Packed pixels can be read again.
    pixels = bytes(rng.choices(range(256), k=5000)) + bytes(5000)
    assert unpack(gif.pack(pixels)) == pixels


def unpack(data: bytes) -> bytes:
    """A plain reader for the compression in GIF."""
    size, at, stream = data[0], 1, bytearray()
    while data[at]:
        stream += data[at + 1:at + 1 + data[at]]
        at += data[at] + 1
    bits, where = int.from_bytes(stream, "little"), 0
    clear, out, width, table, before = 1 << size, bytearray(), size + 1, [], None
    while True:
        code = bits >> where & (1 << width) - 1
        where += width
        if code == clear:
            table = [bytes((value,)) for value in range(clear)] + [b"", b""]
            width, before = size + 1, None
            continue
        if code == clear + 1:
            return bytes(out)
        entry = table[code] if code < len(table) else before + before[:1]
        out += entry
        if before is not None and len(table) < 4096:
            table.append(before + entry[:1])
        before = entry
        if len(table) == 1 << width and width < 12:
            width += 1


@pytest.mark.parametrize("name", ["png.py", "font.py"])
def test_shared_files_are_the_same(name):
    assert (ROOT / "games" / name).read_text() == (ROOT / "levels" / name).read_text()


def test_all_games_fit_together():
    from games.canvas import file
    from games.catalog import GAMES
    for game in GAMES:
        assert file(f"covers/{game}").startswith(b"\x89PNG") and file(f"logos/{game}").startswith(b"\x89PNG")
    page = (ROOT / "games" / "page.html").read_text()
    assert all(f'id="logo-{game}"' in page for game in GAMES)


# --------------------------------------------------------------------------------------------- the page


async def test_overview_and_switches(games):
    status, overview = await games.call("GET", "/overview")
    assert status == 200 and len(overview["games"]) == 25 and len(overview["days"]) == 30
    assert any("Economy" in problem for problem in overview["problems"])
    status, overview = await games.call("POST", "/game", {"id": "slots", "on": False, "most": 250})
    slots = next(game for game in overview["games"] if game["id"] == "slots")
    assert status == 200 and not slots["on"] and slots["most"] == 250
    for body in ({"id": "nope"}, {"id": "slots", "on": 1}, {"id": "slots", "most": -1}, {"id": "slots", "most": True},
                 {"id": "rps", "most": 5}, {}, []):
        assert (await games.call("POST", "/game", body))[0] in (400, 404), body


async def test_settings_are_in_one_place(games):
    status, form = await games.call("GET", "/settings")
    keys = {field["key"] for field in form["fields"]}
    assert status == 200 and "bet_max" in keys and not any(key.startswith(("on_", "most_")) for key in keys)
    (entry,) = await games.doppler.registry.describe()
    assert entry["settings_schema"] == []
    await games.call("PUT", "/settings", {"values": {"edge": 10}})
    assert games.service.edge == 10
    assert (await games.call("PUT", "/settings", {"values": {"on_slots": True}}))[0] == 400


async def test_untrusted_source_still_plays(doppler, http):
    doppler.set_trusted(False)
    harness = Harness(doppler, http)
    doppler.install(ROOT / "games")
    assert await doppler.registry.load("games"), doppler.registry.errors
    (entry,) = await doppler.registry.describe()
    assert any(setting["key"] == "on_slots" for setting in entry["settings_schema"])
    robin = await harness.member()
    assert (await harness.command(robin, play="rps")).shown


async def test_standings_and_history(games):
    robin, kim = await games.member(), await games.member("Kim")
    for member in (robin, kim):
        for _ in range(3):
            await games.command(member, play="plinko", bet="10")
    status, board = await games.call("GET", "/standings?sort=played&game=plinko")
    assert status == 200 and board["total"] == 2 and board["members"][0]["played"] == 3
    assert (await games.call("GET", "/standings?search=ki"))[1]["members"][0]["name"] == "Kim"
    status, history = await games.call("GET", "/history?game=plinko&search=robin")
    assert history["total"] == 3 and isinstance(history["rounds"][0]["member"]["id"], str)
    for bad in ("/standings?sort=x", "/standings?page=0", "/history?game=x", "/history?page=-1"):
        assert (await games.call("GET", bad))[0] in (400, 404)
    await games.call("POST", "/forget", {"member": str(robin.id)})
    assert (await games.call("GET", "/history"))[1]["total"] == 3
    await games.call("POST", "/forget", {"member": "all"})
    assert (await games.call("GET", "/standings"))[1]["total"] == 0
    for bad in ({"member": robin.id}, {"member": "x"}, {}):
        assert (await games.call("POST", "/forget", bad))[0] == 400


async def test_own_questions(games):
    question = {"question": " Who  built this? ", "answer": "Hira", "wrong1": "Kim", "wrong2": "", "wrong3": "Alex"}
    assert (await games.call("POST", "/questions", question))[0] == 200
    (row,) = (await games.call("GET", "/questions"))[1]["questions"]
    assert row["question"] == "Who built this?" and row["wrong2"] == "Alex" and isinstance(row["id"], str)
    assert (await games.call("POST", "/questions", {**row, "answer": "Us"}))[0] == 200
    assert games.service.own_questions[0]["answer"] == "Us" and "own" in games.service.categories()
    for bad in ({}, {**question, "wrong1": "hira"}, {**question, "answer": "x" * 81}, {**question, "question": 5},
                {**question, "wrong1": "", "wrong3": ""}, {**question, "answer": "\ud800"}, {**question, "id": "999"}):
        assert (await games.call("POST", "/questions", bad))[0] in (400, 404), bad
    lines = "What is 1 + 1? | 2 | 3 | 4 | 5\n\nIs water wet? | Yes | No"
    assert (await games.call("POST", "/questions/import", {"text": lines}))[1] == {"added": 2}
    status, answer = await games.call("POST", "/questions/import", {"text": "Fine? | Yes | No\nBroken"})
    assert status == 400 and "Line 2" in answer["message"] and len(games.service.own_questions) == 3
    (short,) = [q for q in games.service.draw("own", 15) if "wet" in q.text]
    assert len(short.choices) == 2 and short.choices[short.right] == "Yes"
    await games.call("POST", "/categories", {"off": ["science", "food"]})
    assert not {"science", "food"} & set(games.service.categories())
    assert (await games.call("POST", "/categories", {"off": ["own"]}))[0] == 400
    ids = [row["id"] for row in (await games.call("GET", "/questions"))[1]["questions"]]
    await games.call("POST", "/questions/delete", {"ids": ids})
    assert games.service.own_questions == []


async def test_places_are_checked(games):
    voice = games.guild.category("Voice")
    for bad in ([str(voice.id)], ["5"], [games.channel.id], "x", [str(games.channel.id)] * 51):
        assert (await games.call("POST", "/places", {"channels": bad}))[0] in (400, 404)
    assert (await games.call("GET", "/places"))[1]["channels"] == []


async def test_reload_and_newer_database(games):
    for _ in range(2):
        assert await games.doppler.registry.unload("games")
        assert games.bot.tree.get_commands() == []
        assert await games.doppler.registry.load("games"), games.doppler.registry.errors
    await games.store.db.execute("PRAGMA user_version = 99")
    await games.doppler.registry.unload("games")
    assert not await games.doppler.registry.load("games")
    assert "newer version" in str(games.doppler.registry.errors)
    assert games.bot.tree.get_commands() == []
