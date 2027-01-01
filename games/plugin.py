"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .access import LIMITS
from .auto_setup import MEMORY, AutoSetup
from .catalog import BETTING, CASINO, GAMES
from .cog import GamesCog
from .endpoints import register
from .recipe import GamesSetup
from .service import GamesService


def _number(key: str, default: int, label: str, description: str) -> PluginSetting:
    low, high = LIMITS[key]
    return PluginSetting(
        key, SettingType.INT, default=default, label=label, description=description, min=low, max=high
    )


class GamesPlugin(Plugin):
    SETTINGS = (
        # On the page, these are in the Games tab.
        *(PluginSetting(
            f"on_{game.id}", SettingType.BOOL, default=game.kind != CASINO, label=game.name,
            description=game.about + (" Played for coins." if game.kind == CASINO else ""),
        ) for game in GAMES.values()),
        *(_number(f"most_{game}", 0, f"{GAMES[game].name}: highest bet", "0 uses the highest bet below.")
          for game in BETTING),
        _number("bet_min", 10, "Lowest bet", "In all games with coins."),
        _number("bet_max", 1000, "Highest bet", "For games that have no highest bet of their own."),
        _number("bet_first", 100, "Suggested bet", "What a game starts with when a member did not type a bet."),
        _number("loss_day", 5000, "Most a member can lose in 24 hours",
                "What they win counts against it. Then they cannot bet until enough time has passed. "
                "0 means no limit."),
        _number("win_max", 100_000, "Most a round can pay",
                "Protects your server's coins from a single lucky round. 0 means no limit."),
        _number("edge", 3, "Share the house keeps, in percent",
                "In Crash, Mines, Tower and Higher or Lower. With 3, 97% of all bets go back to members in the "
                "long run. The other games have fixed odds, which the Games tab shows."),
        _number("wait", 2, "Seconds between two rounds", "For games with coins."),
        PluginSetting(
            "bet_role_id", SettingType.ROLE, default=0, label="Role needed to bet",
            description="Everybody can bet without one. Games without bets are open to all.",
        ),
        PluginSetting(
            "stakes", SettingType.BOOL, default=False, label="Members can play each other for coins",
            description="In Poker, Tic-Tac-Toe, Rock Paper Scissors and Connect 4. All put in the same.",
        ),
        PluginSetting(
            "private", SettingType.BOOL, default=False, label="Only the player sees games with coins",
            description="Otherwise everybody can watch. Games started in the lobby are always private.",
        ),
        PluginSetting(
            "movies", SettingType.BOOL, default=True, label="Animations",
            description="Spinning reels, falling balls, drawn numbers and cards that are turned over. "
                        "Without them, results come right away.",
        ),
        _number("trivia_seconds", 20, "Seconds to answer a Trivia question", "Shorter once everybody has answered."),
        _number("trivia_coins", 10, "Coins for a right Trivia answer", "0 gives none."),
        _number("hangman_coins", 20, "Coins for a word in Hangman",
                "For each member who found a letter of a solved word, or the word. 0 gives none."),
        _number("trivia_day", 200, "Most coins from Trivia and from Hangman in 24 hours",
                "For each member and each of the two. 0 means no limit."),
        _number("ticket_price", 50, "Price of a lottery ticket", "For the tickets that are sold from now on."),
        _number("ticket_most", 50, "Most lottery tickets for a member", "In each draw."),
        _number("draw_hours", 24, "Hours until the lottery is drawn", "Counted from the first ticket."),
        _number("pot_extra", 0, "Coins you add to each pot",
                "New coins, as a gift. 95% of what the tickets cost are in it anyway."),
        PluginSetting(
            "lottery_channel_id", SettingType.CHANNEL, default=0, label="Channel for lottery results",
            description="Without one, members see the last winners when they open the lottery.",
        ),
        PluginSetting(
            "wins_channel_id", SettingType.CHANNEL, default=0, label="Channel for large wins",
            description="Tells everybody when a member wins a lot.",
        ),
        _number("wins_from", 5000, "A win is large from", "Coins on top of the bet."),
        # What the page looks after by itself.
        PluginSetting("lobby_channel_id", SettingType.CHANNEL, default=0, label="Lobby channel", hidden=True),
        PluginSetting("lobby_message_id", SettingType.INT, default=0, label="Lobby message", hidden=True),
        PluginSetting("channels", SettingType.STRING, default="", label="Channels for games", hidden=True),
        PluginSetting("no_questions", SettingType.STRING, default="", label="Trivia categories that are off",
                      hidden=True),
        MEMORY,
    )

    async def setup(self):
        self.service = GamesService(self)
        try:
            await self.service.start()
            await self.ctx.add_cog(GamesCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, GamesSetup(self))
            self.auto_setup.add_endpoints()
            self.service.begin()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.service.stop()
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.auto_setup.stop()
        # Let running presses finish and give open bets back before Doppler closes the database.
        await self.service.stop()
