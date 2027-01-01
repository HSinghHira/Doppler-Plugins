"""The slash commands, and every button of the games."""

import discord
from discord import app_commands
from discord.ext import commands

from .catalog import GAMES
from .errors import GameError
from .screen import PREFIX
from .service import GamesService


class GamesCog(commands.Cog):
    def __init__(self, service: GamesService):
        self.service = service

    @app_commands.command(name="games", description="Show all games, your results and the leaderboard")
    @app_commands.guild_only()
    async def games(self, interaction: discord.Interaction):
        async def work():
            lobby = self.service.lobby
            await lobby.show(interaction, await lobby.welcome(await self.service.config()))

        await self.service.answer(interaction, work())

    @app_commands.command(name="game", description="Play a game")
    @app_commands.describe(
        play="Which game", bet="For games with coins, such as 250, 2.5k, half or all",
        opponent="Whom to challenge, for games with two players",
    )
    @app_commands.guild_only()
    async def game(self, interaction: discord.Interaction, play: str, bet: app_commands.Range[str, 1, 15] | None = None,
                   opponent: discord.Member | None = None):
        wanted = play.strip().casefold()
        found = next((game.id for game in GAMES.values() if wanted in (game.id, game.name.casefold())), None)

        async def work():
            if found is None:
                raise GameError("There is no such game. Choose one from the list, or see them all with `/games`.")
            await self.service.launch(interaction, found, bet=bet, opponent=opponent)

        await self.service.answer(interaction, work())

    @game.autocomplete("play")
    async def _names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        """Only games that are on, so that turning one off takes effect at once."""
        off, wanted = (await self.service.config()).off, current.casefold()
        return [app_commands.Choice(name=f"{game.emoji} {game.name}", value=game.id) for game in GAMES.values()
                if game.id not in off and wanted in game.name.casefold()][:25]

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type is not discord.InteractionType.component:
            return
        custom_id = interaction.data.get("custom_id", "")
        if not custom_id.startswith(PREFIX):
            return
        key, _, action = custom_id.removeprefix(PREFIX).partition(":")
        value = next(iter(interaction.data.get("values", ())), "")
        # What follows a ~ only tells Discord that a menu is a new one.
        await self.service.answer(interaction, self.service.press(interaction, key, action.partition("~")[0], value))
