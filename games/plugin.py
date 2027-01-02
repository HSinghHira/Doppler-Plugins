"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .access import CHOICES, LIMITS
from .auto_setup import MEMORY, AutoSetup
from .catalog import BETTING, GAMES
from .cog import GameRoomCog
from .endpoints import register
from .recipe import GamesSetup
from .rooms import NAME
from .service import GamesService


def _number(key: str, default: int, label: str, description: str) -> PluginSetting:
    low, high = LIMITS[key]
    return PluginSetting(
        key, SettingType.INT, default=default, label=label, description=description, min=low, max=high
    )


def _choice(key: str, label: str, description: str) -> PluginSetting:
    choices = CHOICES[key]
    return PluginSetting(
        key, SettingType.SELECT, default=choices[0][0], label=label, description=description, choices=choices
    )


class GamesPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "gambling", SettingType.BOOL, default=False, label="Gambling with server coins (18+ servers only)",
            description="Only allowed on servers where every member is 18 or older. Members can lose the coins they "
                        "bet, and gambling can be addictive. Without it, all games are played just for fun.",
        ),
        PluginSetting(
            "prizes", SettingType.BOOL, default=False, label="Coins as prizes",
            description="Trivia, Guess the Flag, Hangman, Word Guess and the Counting podium give coins. Nobody can "
                        "lose any.",
        ),
        # On the page, these are in the Games tab.
        *(PluginSetting(
            f"on_{game.id}", SettingType.BOOL, default=game.id != "counting", label=game.name, description=game.about,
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
        _number("edge", 3, "Advantage of the house, in percent",
                "In Crash, Mines, Tower, Higher or Lower and Horse Race. A higher number makes them a little harder. "
                "With 3, 97% of all bets go back to members in the long run."),
        _number("wait", 2, "Seconds between two rounds", "In the games under Cards and luck."),
        PluginSetting(
            "bet_role_id", SettingType.ROLE, default=0, label="Role needed to bet",
            description="Everybody can bet without one. Games without bets are open to all.",
        ),
        PluginSetting(
            "stakes", SettingType.BOOL, default=False, label="Members can play each other for coins",
            description="In all games under With friends. All put in the same.",
        ),
        PluginSetting(
            "private", SettingType.BOOL, default=False, label="Only the player sees games with coins",
            description="Otherwise everybody can watch. Games started in the lobby are always "
                        "private, except Horse Race.",
        ),
        PluginSetting(
            "movies", SettingType.BOOL, default=True, label="Animations",
            description="Spinning reels, falling balls, drawn numbers and cards that are turned over. "
                        "Without them, results come right away.",
        ),
        _number("trivia_seconds", 20, "Seconds to answer a question",
                "In Trivia and Guess the Flag. Shorter once everybody has answered."),
        _number("trivia_coins", 10, "Coins for a right answer", "In Trivia and Guess the Flag. 0 gives none."),
        _number("hangman_coins", 20, "Coins for a word",
                "For each member who helped to solve it in Hangman or Word Guess. 0 gives none."),
        _number("trivia_day", 200, "Most coins as prizes in 24 hours",
                "For each member and each game. 0 means no limit."),
        PluginSetting(
            "counting_channel_id", SettingType.CHANNEL, default=0, label="Counting channel",
            description="A text channel of its own, where members count. Another one keeps the count.",
        ),
        _number("counting_every", 100, "Podium every so many numbers",
                "Posts a picture with the three who counted the most since the last one. 0 turns it off."),
        _number("counting_coins", 100, "Coins for each podium",
                "First place gets 50%, second 30% and third 20%. 0 gives none."),
        _choice("counting_mistake", "After a wrong number", "What it costs the whole server."),
        _number("counting_chances", 0, "Second chances",
                "How many wrong numbers are forgiven before the count is lost. Then they start anew."),
        _choice("counting_turns", "Two numbers in a row by the same member", "Whether members have to take turns."),
        _number("counting_pause", 0, "Pause after a mistake, in minutes",
                "During this time, numbers by whoever made the mistake do not count. 0 turns it off."),
        PluginSetting(
            "counting_sums", SettingType.BOOL, default=True, label="Accept sums",
            description="Members can write 6*7 or (5+3)^2 instead of the number. A wrong sum costs nothing.",
        ),
        PluginSetting(
            "counting_banners", SettingType.BOOL, default=True, label="Banner pictures",
            description="One with the rules when Counting is new in a channel or turned on again, and one whenever "
                        "the count starts again from 1.",
        ),
        PluginSetting(
            "counting_reactions", SettingType.BOOL, default=True, label="React to numbers",
            description="✅ for a right number, 🏆 above the record, 💯 for full hundreds and ❌ for a mistake.",
        ),
        PluginSetting(
            "counting_guard", SettingType.BOOL, default=True, label="Say when the last number is deleted or edited",
            description="So that nobody can trick others into a mistake.",
        ),
        PluginSetting(
            "counting_tidy", SettingType.BOOL, default=False, label="Delete everything else in the counting channel",
            description="Chat and numbers that do not count are deleted. Mistakes stay, and so does anything "
                        "written by bots and by members with Manage Messages.",
        ),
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
        # On the page, these are in the Lobby tab.
        PluginSetting(
            "rooms", SettingType.BOOL, default=True, label="Game rooms",
            description="Games from the lobby open in a temporary channel that belongs to the member, so the lobby "
                        "stays free. The bot needs Manage Channels and Manage Roles.",
        ),
        PluginSetting(
            "room_category_id", SettingType.CATEGORY, default=0, label="Category for game rooms",
            description="Without one, rooms are made in the lobby's category.",
        ),
        _number("room_hours", 24, "Hours until an empty game room closes",
                "Counted from the last game or message. 168 hours are a week."),
        _number("room_most", 25, "Most game rooms at the same time", "Each member can have one."),
        PluginSetting(
            "room_name", SettingType.STRING, default=NAME, label="Name of a game room",
            description="{name} stands for the member.",
        ),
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
            await self.ctx.add_cog(GameRoomCog(self.service))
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
