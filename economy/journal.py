"""What happened, in words, and posting it in a channel for staff."""

import time

import discord

from .money import Currency, count, plain
from .shop import UNREACHABLE

AT_ONCE = 40
VERBS = {"give": "gave coins to", "take": "took coins from", "set": "set the coins of"}
COINS_MATTER = ("daily", "pay", "buy", "refund", "staff", "item_buy", "item_back", "trade", "rob", "caught",
                "staff_role")


def sentence(entry: dict, who: str, other: str, currency: Currency) -> str:
    """`who` and `other` are names. For the page they are plain, for Discord without formatting."""
    kind, note, amount = entry["kind"], entry["note"], entry["amount"]
    staff = other or "The dashboard"
    match kind:
        case "daily":
            return f"{who} took the daily reward ({note})"
        case "pay":
            return f"{who} paid {other}"
        case "buy":
            return f"{who} bought @{note}"
        case "refund":
            return f"{who} got the coins for @{note} back"
        case "ended":
            return f"Staff ended @{note} of {who}"
        case "expired":
            return f"The time of {who} with @{note} was over"
        case "interrupted":
            return (f"The bot stopped while {currency.plain(amount)} of {who} were on the way ({note}). "
                    "Ask whether anything is missing, and give it back if so")
        case "reset":
            return f"{staff} emptied all wallets" + (" and bank accounts" if note else "")
        case "reset_items":
            return f"{staff} took all items from everybody"
        case "forget":
            return f"{staff} forgot {count(int(note or 0), 'member')} who left"
        case "item_buy":
            return f"{who} bought {note}"
        case "item_back":
            return f"{who} sold {note} back to the shop"
        case "trade":
            return f"{who} sold {note} to {other}" if amount else f"{who} gave {note} to {other}"
        case "use":
            return f"{who} used {note}"
        case "staff_item":
            return f"{staff} changed the items of {who}: {note}"
        case "item_deleted":
            return f"The item {note} was deleted, also from everybody who had it"
        case "done":
            return f"{staff} took care of {note} for {who}"
        case "refused":
            return f"{staff} gave {note} back to {who}"
        case "rob":
            return f"{who} robbed {other}"
        case "caught":
            return f"{who} was caught robbing {other}"
        case "staff_role":
            return f"{staff} changed the coins of everybody with @{note}"
    return f"{staff} {VERBS.get(note, 'changed the coins of')} {who}"


class Journal:
    """Posts new entries once a minute, several in one message."""

    def __init__(self, service):
        self.service, self.store = service, service.store

    async def post(self, guild, config) -> str | None:
        """Returns what is in the way, if anything."""
        if not config.log_channel_id:
            await self.store.set_mark("posted", 0)
            return None
        posted = await self.store.mark("posted")
        if not posted:
            # Only what happens from now on. One more than nothing, as 0 means "off".
            await self.store.set_mark("posted", await self.store.last_entry() + 1)
            return None
        if problem := self.service.channel_problem(guild, config.log_channel_id, "the history"):
            return problem
        entries = await self.store.history_after(posted - 1, AT_ONCE)
        if not entries:
            return None
        currency, lines, last = await self.service.currency(), [], posted
        for entry in entries:
            line = self._line(entry, currency)
            if sum(map(len, lines)) + len(lines) + len(line) > 4000:
                break
            lines.append(line)
            last = entry["id"] + 1
        embed = discord.Embed(title="Economy", color=0x4F46E5, description="\n".join(lines))
        channel = self.service.channel(config.log_channel_id)
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            return f"Discord did not accept the history in #{channel.name} (error {error.status}, code {error.code})."
        except UNREACHABLE:
            return None  # Tried again in a minute.
        await self.store.set_mark("posted", last)
        return None

    def _line(self, entry: dict, currency: Currency) -> str:
        names = [plain(self.service.describe(entry[key])["name"]) if entry[key] else ""
                 for key in ("user_id", "other_id")]
        text = sentence({**entry, "note": plain(entry["note"])}, *names, currency)
        if entry["kind"] in COINS_MATTER and entry["amount"]:
            text += f": {entry['amount']:+,}" if entry["kind"] != "pay" else f": {entry['amount']:,}"
        return f"<t:{min(entry['at'], int(time.time()))}:t> {text}"[:1000]
