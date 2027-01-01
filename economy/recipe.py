"""What Auto Setup makes for Economy."""

from .auto_setup import TEXT, WAIT, WRITE, Piece, Recipe


class EconomySetup(Recipe):
    pieces = (
        Piece("channel", TEXT, "Channel for coins and the shop", "economy", access=WRITE, topic="Coins and the shop.",
              intro=("🪙 Economy", "You earn by chatting and in voice channels.\n\n"
                     "`/daily` is your daily reward.\n`/balance` shows how much you have.\n"
                     "`/shop` is where you spend it.\n`/pay` gives some to somebody else.\n"
                     "`/richest` shows who has the most.")),
        Piece("wait", WAIT, "Members need this role first", setting="need_role_id", gate=("who", "role"), must=True),
    )

    async def problems(self, guild):
        return (await self.service.overview())["problems"]
