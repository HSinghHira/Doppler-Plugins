"""Running games, who may play what, and what the page shows. Commands, buttons and the page all end up here."""

import asyncio
import random
import secrets
import time
from collections import deque
from weakref import WeakValueDictionary

import discord

from . import questions
from .access import MAX_COINS, Config, keep_habits
from .bank import Bank
from .catalog import BETTING, CASINO, GAMES
from .coins import MISSING, Coins
from .counting import Counting
from .errors import GameError
from .fun import Fun
from .guard import operation
from .lobby import Lobby
from .logos import Logos
from .lottery import Lottery
from .money import Currency, amount, plain
from .play import TABLES
from .play.session import IN_ROOM
from .play.wordguess import DailyWord
from .rooms import Rooms
from .rules import baccarat, flags, hangman, keno, lottery, plinko, scratch, slots, videopoker, wordguess
from .screen import NOBODY, reply
from .store import KEEP_DAYS, SORTS, Store

TICK = 5
MAX_SESSIONS = 300          # Messages that are still being played, on the whole server.
ASKED = 120                 # So many questions have to come before one is asked again.
STATISTICS_DAYS = 30


class GamesService:
    def __init__(self, plugin):
        self.bot, self.log, self.settings = plugin.bot, plugin.log, plugin.settings
        self.economy = Coins(plugin)
        self.rng = random.SystemRandom()
        self.store = Store(plugin.ctx.db)
        self.bank, self.logos, self.lobby = Bank(self), Logos(plugin.bot, plugin.log), Lobby(self)
        self.fun = Fun(self)
        self.lottery, self.counting, self.rooms = Lottery(self), Counting(self), Rooms(self)
        self.stopping = False
        self.running, self.idle = 0, asyncio.Event()    # For guard.py.
        self.idle.set()
        # From the settings, for what has no time to read them.
        self.edge, self.no_questions = 3, frozenset()
        self.sessions: dict[str, object] = {}
        self.forms: set = set()
        self.own_questions: list[dict] = []
        self.failure: str | None = None                 # Why the last large win was not announced.
        self._asked: deque[str] = deque(maxlen=ASKED)
        self._words: deque[str] = deque(maxlen=ASKED)
        self._flags: deque[str] = deque(maxlen=60)
        self._secret: deque[str] = deque(maxlen=ASKED)
        self._recent = {"roulette": deque(maxlen=6), "crash": deque(maxlen=7)}
        self._started: dict[int, float] = {}
        self._locks: WeakValueDictionary = WeakValueDictionary()
        self._tasks: list[asyncio.Task] = []
        self._pruned = 0.0

    @property
    def has_coins(self) -> bool:
        return self.economy.there

    async def start(self):
        await keep_habits(self.settings, await self.store.habits())
        await self.store.migrate()
        await self.bank.start()
        self.own_questions = await self.store.questions()
        await self.counting.start()
        await self.rooms.start()
        await self.config()

    def begin(self):
        """Only once everything is registered."""
        self._tasks = [asyncio.create_task(self._run(), name="games"),
                       asyncio.create_task(self._prepare(), name="games:logos")]

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        for form in list(self.forms):
            form.stop()
        try:
            await asyncio.wait_for(self.idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while a game was still being handled.")
        sessions = list(self.sessions.values())
        tasks = [*self._tasks, *(session.task for session in sessions if session.task)]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for session in sessions:
            session.closed = True
            try:
                await session.abandon()
            except Exception:
                self.log.exception("A bet could not be given back. It is tried again at the next start.")
        self.sessions.clear()

    def lock(self, user_id: int) -> asyncio.Lock:
        """Held while one member's coins change."""
        return self._locks.setdefault(user_id, asyncio.Lock())

    # ------------------------------------------------------------------- background

    async def _prepare(self):
        await self.bot.wait_until_ready()
        try:
            await self.counting.look()
        except GameError:
            return      # The plugin is stopping.
        except Exception:
            self.log.exception("Could not look for numbers written while the bot was away.")
        before = dict(self.logos.ready)
        await self.logos.prepare()
        if self.logos.ready != before:
            await self.lobby.refresh()

    async def _run(self):
        await self.bot.wait_until_ready()
        while True:
            await asyncio.sleep(TICK)
            try:
                await self.tick()
            except Exception:
                self.log.exception("Looking after the games failed. It is tried again in a moment.")

    async def tick(self):
        now = time.monotonic()
        for session in list(self.sessions.values()):
            if now - session.touched > session.idle and not session.lock.locked():
                try:
                    await session.expire()
                except Exception:
                    self.log.exception("A game of %s could not be ended. Its bets go back.", session.game)
                    self.forget(session)
                    await session.abandon()
        await self.bank.catch_up()
        if self.guild is not None:
            await self.lottery.tick()
            await self.counting.look()
            await self.rooms.tick()
        if now - self._pruned > 3600 or not self._pruned:
            self._pruned = now
            await self.store.prune()
            self._started = {user: at for user, at in self._started.items() if now - at < 3600}

    # ------------------------------------------------------------------------ setup

    async def config(self) -> Config:
        config = Config.read(await self.settings.all(), self.has_coins)
        self.edge, self.no_questions = config.edge, config.no_questions
        return config

    async def currency(self) -> Currency:
        return Currency(**await self.economy.currency())

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None while its members are not known yet."""
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        return guild if guild is not None and guild.chunked else None

    def require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise GameError("The bot is still connecting to Discord. Try again in a moment.", 503)
        return self.guild

    # --------------------------------------------------------------- starting a game

    def _place(self, interaction, config: Config):
        """Whether games are allowed in this channel, or the channel of this thread."""
        places = {interaction.channel_id, getattr(interaction.channel, "parent_id", None)}
        if config.channels and places.isdisjoint((*config.channels, config.lobby_channel_id)):
            raise GameError("Games are only played in " + ", ".join(f"<#{place}>" for place in config.channels[:10])
                            + ".")

    async def may_start(self, member, game: str, session):
        """Checks for every round, also when somebody plays again."""
        config = await self.config()
        if game in config.off:
            raise GameError(f"{GAMES[game].name} is turned off on this server.")
        if member.pending:
            raise GameError("Accept the server's rules first.")
        for other in self.sessions.values():
            if other is not session and other.busy and member.id in self._players(other):
                mine = "You are" if member.id == session.owner.id else f"{plain(member.display_name)} is"
                raise GameError(f"{mine} still playing {GAMES[other.game].name}. Finish that first.")
        left = config.wait - (time.monotonic() - self._started.get(member.id, -1e9))
        if GAMES[game].kind == CASINO and left > 0:
            raise GameError(f"Not so fast. You can play again in {int(left) + 1} seconds.")

    @staticmethod
    def _players(session) -> set[int]:
        people = getattr(session, "players", None)
        found = {session.owner.id}
        if isinstance(people, list):
            found |= {player.id for player in people if player}
        return found

    def note_start(self, member):
        self._started[member.id] = time.monotonic()

    @operation
    async def launch(self, interaction: discord.Interaction, game: str, *, bet: str | None = None, opponent=None,
                     private: bool | None = None):
        """Answer a command or the lobby with a new game, which may open in a room of its own."""
        config, member, kind = await self.config(), interaction.user, GAMES[game].kind
        if game in config.off:
            raise GameError(f"{GAMES[game].name} is turned off on this server.")
        if game == "counting":
            if opponent is not None or bet and bet.strip():
                raise GameError("Counting is played in its channel, without a bet or an opponent.")
            return await self.counting.show(interaction)
        here, apart = interaction.channel_id, self.rooms.wants(game, interaction.channel_id, config)
        if here in self.rooms.rooms:
            private = None
        elif not apart:
            self._place(interaction, config)
        if len(self.sessions) >= MAX_SESSIONS:
            raise GameError("Too many games are running right now. Try again in a few minutes.")
        key, stake = secrets.token_hex(5), None
        if opponent is not None:
            if kind != "friends":
                raise GameError(f"{GAMES[game].name} is not played against somebody.")
            if opponent.bot or opponent.id == member.id:
                raise GameError("Choose another member. To play against the bot, leave the opponent out.")
        if bet and bet.strip():
            if not config.gambling:
                raise GameError("Games on this server are played just for fun. Leave the bet out.")
            if kind == "quiz":
                raise GameError(f"{GAMES[game].name} is played without a bet.")
            if kind == CASINO and game not in BETTING:
                raise GameError(f"In {GAMES[game].name}, everybody pays the same. Leave the bet out.")
            if kind == "friends" and not config.stakes:
                raise GameError("Members cannot play each other for coins on this server. Leave the bet out.")
            stake = amount(bet, await self.economy.balance(member), config.highest(game))
            await self.bank.check(member, game, stake, config)
        room = None
        if apart:
            private = None
            # Making a channel can take longer than Discord waits for an answer.
            await interaction.response.defer(ephemeral=True, thinking=True)
            room = await self.rooms.enter(member, config, opponent)
        if kind == CASINO:
            session = TABLES[game](self, key, member)
            session.private = config.private if private is None else private
            await session.prepare(stake)
        elif kind == "friends":
            session = TABLES[game](self, key, member, stake or 0, opponent)
        else:
            session = TABLES[game](self, key, member)
        session.room, session.channel_id = room, room.id if room else here
        if session.channel_id in self.rooms.rooms:
            session.idle = IN_ROOM
        # Nobody needs two tables of the same game. The older one loses its buttons.
        for other in list(self.sessions.values()):
            if other.owner.id == member.id and other.game == game and not other.busy and not other.lock.locked():
                self.forget(other)
                other.closed = True
        self.sessions[key] = session
        try:
            async with session.lock:
                if kind == CASINO and stake is not None and session.ready():
                    await session.play(interaction)     # Everything is decided, so start right away.
                else:
                    await session.open(interaction)
        except BaseException:
            self.forget(session)
            raise
        self.rooms.played(session.channel_id)
        if room:
            logo = self.logos.ready.get(game) or GAMES[game].emoji
            await reply(interaction, f"{logo} **{GAMES[game].name}** is ready in {room.mention}.")

    def forget(self, session):
        self.sessions.pop(session.key, None)

    # ----------------------------------------------------------------------- presses

    @operation
    async def press(self, interaction: discord.Interaction, key: str, action: str, value: str):
        if interaction.guild is None:
            raise GameError("Games are played on the server.")
        if key == "lobby":
            return await self.lobby.press(interaction, action, value)
        if key == "room":
            return await self.rooms.press(interaction, action, value)
        if key == "counting":
            return await self.counting.press(interaction, action)
        session = self.sessions.get(key)
        if session is None:
            raise GameError("This game is over. Start a new one with `/game`. If the bot restarted in "
                            "between, your bet "
                            "went back to you.")
        self.rooms.played(interaction.channel_id)
        return await session.press(interaction, action, value)

    async def answer(self, interaction: discord.Interaction, work):
        """Do something for a press, a form or a command, and explain what went wrong."""
        try:
            await work
        except GameError as error:
            await reply(interaction, f"❌ {error.message}")
        except discord.NotFound:
            pass    # The message is gone, or Discord waited too long. Bets were handled already.
        except Exception:
            self.log.exception("A game failed.")
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    # ------------------------------------------------------------------ for the games

    def note_recent(self, game: str, value: int):
        self._recent[game].appendleft(value)

    def recent(self, game: str) -> list[int]:
        return list(self._recent[game])

    async def celebrate(self, member, game: str, paid: int, stake: int, detail: str):
        """Tell a channel about a large win."""
        config = await self.config()
        if not config.wins_channel_id or paid - stake < config.wins_from:
            return
        channel = self.lobby.channel(config.wins_channel_id)
        if channel is None:
            self.failure = "The channel for large wins no longer exists or is not a text channel."
            return
        currency = await self.currency()
        logo = self.logos.ready.get(game) or GAMES[game].emoji
        try:
            await channel.send(
                f"{logo} **{plain(member.display_name)}** won {currency.text(paid - stake)} in {GAMES[game].name}!\n-# "
                f"{detail}", allowed_mentions=NOBODY)
            self.failure = None
        except (discord.HTTPException, OSError) as error:
            self.failure = f"The last large win could not be announced in #{channel.name} ({type(error).__name__})."
            self.log.warning("%s", self.failure)

    # --------------------------------------------------------------------- questions

    def _pool(self) -> list[questions.Question]:
        own = [questions.Question("own", row["question"], tuple(filter(None, (
            row["answer"], row["wrong1"], row["wrong2"], row["wrong3"])))) for row in self.own_questions]
        return own + [question for question in questions.built_in() if question.category not in self.no_questions]

    def categories(self) -> dict[str, int]:
        """Each category that is asked, with its number of questions."""
        found = {}
        for question in self._pool():
            found[question.category] = found.get(question.category, 0) + 1
        return {key: found[key] for key in questions.CATEGORIES if key in found}

    def draw(self, category: str, count: int) -> list[questions.Question]:
        """Questions in random order. Those that were asked lately come last."""
        pool = [question for question in self._pool() if category in ("all", question.category)]
        if not pool:
            raise GameError("There are no questions in this category.")
        self.rng.shuffle(pool)
        asked = {text: place for place, text in enumerate(self._asked)}
        pool.sort(key=lambda question: asked.get(question.text, -1))
        chosen = pool[:count]
        self._asked.extend(question.text for question in chosen)
        return [questions.shuffled(question, self.rng) for question in chosen]

    def word(self, category: str) -> tuple[str, str]:
        """A word for Hangman with its category, and none that came lately."""
        pool = [(key, word) for key, found in hangman.words().items() if category in ("all", key) for word in found]
        new = [pair for pair in pool if pair[1] not in self._words]
        chosen = self.rng.choice(new or pool)
        self._words.append(chosen[1])
        return chosen

    def flags(self, group: str, count: int) -> list[questions.Question]:
        """Flags in random order. Those that were shown lately come last."""
        pool = flags.group(group)
        self.rng.shuffle(pool)
        shown = {code: place for place, code in enumerate(self._flags)}
        pool.sort(key=lambda flag: shown.get(flag.code, -1))
        self._flags.extend(flag.code for flag in pool[:count])
        return [flags.question(flag, group, self.rng) for flag in pool[:count]]

    def secret(self) -> str:
        """A word for Word Guess."""
        chosen = self.rng.choice([word for word in wordguess.answers() if word not in self._secret])
        self._secret.append(chosen)
        return chosen

    async def daily(self, interaction: discord.Interaction):
        """The word of the day, only for whoever asked. What they tried is saved."""
        if "wordguess" in (await self.config()).off:
            raise GameError("Word Guess is turned off on this server.")
        session = DailyWord(self, secrets.token_hex(5), interaction.user)
        await session.prepare()
        for other in list(self.sessions.values()):
            if isinstance(other, DailyWord) and other.owner.id == interaction.user.id:
                self.forget(other)
                other.closed = True
        self.sessions[session.key] = session
        try:
            async with session.lock:
                await session.open(interaction)
        except BaseException:
            self.forget(session)
            raise

    @operation
    async def save_questions(self, rows: list[dict], question_id: int = 0) -> int:
        if question_id:
            if all(row["id"] != question_id for row in self.own_questions):
                raise GameError("That question no longer exists.", 404)
            rows = [{**rows[0], "id": question_id}]
        elif len(self.own_questions) + len(rows) > questions.MAX_OWN:
            raise GameError(f"There can be up to {questions.MAX_OWN:,} questions of your own.")
        for row in rows:
            await self.store.save_question(row)
        self.own_questions = await self.store.questions()
        return len(rows)

    @operation
    async def delete_questions(self, ids: list[int]):
        await self.store.delete_questions(ids)
        self.own_questions = await self.store.questions()

    # ---------------------------------------------------------------------- the page

    @operation
    async def problems(self) -> list[str]:
        config, guild, found = await self.config(), self.guild, []
        if guild is None:
            return []
        betting = [game for game in BETTING if game not in config.off]
        if config.gambling and (betting or config.stakes) and "economy" not in self.bot.plugins.manifests:
            found.append("Members need coins to bet, and nothing gives them any yet. Install the Economy "
                         "plugin, where they earn coins by chatting, talking and with a daily reward.")
        if not self.has_coins and (waiting := await self.bank.waiting()):
            found.append(f"{waiting:,} {'bet' if waiting == 1 else 'bets'} cannot be paid or given back until the "
                         "Economy plugin, which keeps the coins, is turned on again.")
        if config.bet_role_id and guild.get_role(config.bet_role_id) is None:
            found.append("The role members need to bet no longer exists, so nobody can bet. Choose "
                         "another one in Settings.")
        if config.channels and not any(guild.get_channel(place) for place in config.channels):
            found.append("None of the channels for games exists any more, so nobody can play. Choose "
                         "others under Lobby.")
        for channel_id, what in ((config.wins_channel_id, "large wins"),
                                 ("lottery" not in config.off and config.lottery_channel_id, "lottery results"),
                                 (config.lobby_message_id and config.lobby_channel_id, "the lobby")):
            if not channel_id:
                continue
            channel = self.lobby.channel(channel_id)
            if channel is None:
                found.append(f"The channel for {what} no longer exists or is not a text channel.")
            elif problem := self.lobby.channel_problem(channel, what):
                found.append(problem)
        found += [*self.rooms.problems(config), *await self.counting.problems(config)]
        found += filter(None, (self.failure, self.lottery.failure))
        return found

    def _returns(self, game: str) -> str:
        """What goes back to the players in the long run."""
        if game in ("crash", "mines", "tower", "higherlower", "horserace"):
            return f"{100 - self.edge}%"
        if game == "plinko":
            shares = [plinko.returned(risk) * 100 for risk in plinko.TABLES]
            return f"{min(shares):.1f} to {max(shares):.1f}%"
        if game in ("keno", "baccarat"):
            shares = [share * 100 for share in (baccarat.RETURNED.values() if game == "baccarat" else
                                                map(keno.returned, keno.PAYS))]
            return f"{min(shares):.1f} to {max(shares):.1f}%"
        fixed = {"slots": f"{slots.returned() * 100:.1f}%", "roulette": "97.3%", "blackjack": "Up to 99.5%",
                 "videopoker": f"Up to {videopoker.RETURNED * 100:.1f}%", "scratch": f"{scratch.returned() * 100:.0f}%",
                 "lottery": f"{100 - lottery.KEPT}%"}
        return fixed.get(game, "")

    @operation
    async def overview(self) -> dict:
        config, counted = await self.config(), await self.store.by_game()
        values = await self.settings.all()
        empty = {"played": 0, "staked": 0, "returned": 0, "players": 0}
        channel = self.lobby.channel(config.lobby_channel_id)
        return {
            "connected": self.guild is not None,
            "gambling": config.gambling, "prizes": config.prizes, "has_coins": self.has_coins,
            "currency": (await self.currency()).describe(),
            "problems": await self.problems(),
            "games": [{
                "id": game.id, "name": game.name, "kind": game.kind, "about": game.describe(config.gambling),
                "on": game.id not in config.off, "bets": game.id in BETTING,
                "most": values.get(f"most_{game.id}", 0), "returns": self._returns(game.id),
                **counted.get(game.id, empty),
            } for game in GAMES.values()],
            "bet_max": config.bet_max,
            "days": await self.store.days(STATISTICS_DAYS),
            "lottery": await self.lottery.describe(),
            "playing": sum(session.busy for session in self.sessions.values()),
            "lobby": {"posted": bool(config.lobby_message_id), "channel_id": str(config.lobby_channel_id),
                      "channel": channel.name if channel else ""},
        }

    @operation
    async def change_game(self, game: str, on: bool | None, most: int | None):
        if on is not None:
            await self.settings.set(f"on_{game}", on)
        if most is not None:
            await self.settings.set(f"most_{game}", most)
        if on is not None:
            await self.lobby.refresh()

    @operation
    async def switch(self, key: str, on: bool):
        """Gambling or coins as prizes. Rounds that are running end the way they began."""
        if on and not self.has_coins:
            raise GameError(MISSING)
        await self.settings.set(key, on)
        await self.config()
        await self.lobby.refresh()

    def describe(self, user_id: int) -> dict:
        member = self.guild.get_member(user_id) if self.guild else None
        return {"id": str(user_id), "present": member is not None,
                "name": member.display_name if member else f"Member {user_id}"}

    def _named(self, search: str) -> set[int]:
        wanted = search.casefold()
        return {member.id for member in self.require_guild().members
                if wanted in member.display_name.casefold() or wanted in member.name.casefold()}

    @operation
    async def standings(self, sort: str, game: str, search: str, offset: int, limit: int) -> dict:
        rows = [row for row in await self.store.standings(sort if sort in SORTS else "profit", game)]
        rows = [{**row, "rank": rank} for rank, row in enumerate(rows, start=1)]
        if search:
            named = self._named(search)
            rows = [row for row in rows if row["user_id"] in named]
        return {"total": len(rows), "per_page": limit, "members": [
            {**{key: value for key, value in row.items() if key != "user_id"}, **self.describe(row["user_id"])}
            for row in rows[offset:offset + limit]]}

    @operation
    async def history(self, game: str, search: str, offset: int, limit: int) -> dict:
        named = sorted(self._named(search))[:500] if search else None
        total, rows = await self.store.rounds(game, named, offset, limit)
        return {"total": total, "per_page": limit, "days": KEEP_DAYS, "rounds": [{
            "id": str(row["id"]), "member": self.describe(row["user_id"]), "game": row["game"],
            "stake": row["stake"], "payout": row["payout"], "result": row["result"], "detail": row["detail"],
            "at": row["at"],
            "unsure": row["state"] == "unsure", "moving": row["moving"],
        } for row in rows]}

    @operation
    async def decide(self, round_id: int, pay: bool) -> dict:
        """Staff say what happens with a round that the bot stopped in: give back what may be missing, or not."""
        row = await self.store.round(round_id)
        if row is None or row["state"] != "unsure":
            raise GameError("That round has been decided already.", 404)
        missing = 0
        if pay and not self.has_coins:
            raise GameError(MISSING)
        if pay:
            # While paying, the whole payout may be missing. While taking, the bet so far and what was on its way.
            missing = -row["moving"] if row["moving"] < 0 else row["stake"] + row["moving"]
        async with self.lock(row["user_id"]):
            again = await self.store.round(round_id)
            if again["state"] != "unsure":
                raise GameError("That round has been decided already.", 404)
            # Noted first, so that nobody is paid twice.
            arrived = missing if pay else max(0, -row["moving"])
            await self.store.finish(round_id, arrived, "refund", row["detail"] + (". Staff paid it" if pay else
                                                                                ". Staff left it as it was"))
            if missing:
                await self.economy.add(row["user_id"], min(missing, MAX_COINS))
        return {"paid": missing}

    @operation
    async def forget_member(self, user_id: int | None):
        await self.store.forget(user_id)
