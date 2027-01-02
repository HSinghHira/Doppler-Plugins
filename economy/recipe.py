"""What Auto Setup makes for Economy."""

from .auto_setup import STAFF, TEXT, WAIT, WRITE, Piece, Recipe


class EconomySetup(Recipe):
    pieces = (
        Piece("channel", TEXT, "Channel for coins and the shop", "economy", access=WRITE, topic="Coins and the shop.",
              uses=("commands",),
              intro=("🪙 Economy", "You earn by chatting and in voice channels.\n\n"
                     "`/daily` is your daily reward, and `/work` brings in more.\n"
                     "`/balance` shows how much you have.\n`/shop` is where you spend it.\n"
                     "`/inventory` shows your items, and `/item use` uses one.\n"
                     "`/pay` gives coins to somebody else.\n`/richest` shows who has the most.")),
        Piece("requests", TEXT, "Channel for requests to staff", "economy-requests", setting="request_channel_id",
              access=STAFF, optional=True, wanted=False, topic="Items that staff deliver."),
        Piece("log", TEXT, "Channel for the history", "economy-log", setting="log_channel_id", access=STAFF,
              optional=True, wanted=False, topic="What happens with coins and items."),
        Piece("wait", WAIT, "Members need this role first", setting="need_role_id", gate=("who", "role"), must=True),
    )

    async def problems(self, guild):
        return (await self.service.overview())["problems"]
