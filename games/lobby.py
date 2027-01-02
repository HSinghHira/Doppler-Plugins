"""Choosing a game: the private overview of /games and the same message for everybody in a channel."""

import asyncio
import time

import discord

from . import canvas, money
from .catalog import CASINO, FRIENDS, GAMES, QUIZ
from .errors import GameError
from .pictures import times
from .screen import BLUE, GREY, Button, Form, Menu, Screen, reply

MISSING = (("view_channel", "View Channel"), ("send_messages", "Send Messages"), ("embed_links", "Embed Links"),
           ("attach_files", "Attach Files"))
HEADINGS = {CASINO: "Cards and luck", FRIENDS: "With a friend or the bot", QUIZ: "For everybody"}
EXPLAINED = 10      # With more games than this, the lobby only shows their names.
SHOWN = 10          # Open rooms that the lobby lists.
BOARDS = {"profit": "Most coins won", "best": "Largest wins", "won": "Most games won", "played": "Most games played",
          "points": "Most quiz points", "streak": "Most wins in a row", "times": "Best multipliers"}
FOR_COINS = ("profit", "best")       # Boards that only make sense with bets.
BREAKS = {1: "1 day", 7: "7 days", 30: "30 days", 365: "1 year"}


class Lobby:
    def __init__(self, service):
        self.service, self.store, self.log = service, service.store, service.log
        self._posting = asyncio.Lock()

    # ------------------------------------------------------------- the messages

    async def welcome(self, config) -> Screen:
        """All games that are on, with a button for each."""
        on, logos = [game for game in GAMES.values() if game.id not in config.off], self.service.logos.ready
        # Counting has a channel of its own, so it needs no button.
        counting, on = GAMES["counting"] in on, [game for game in on if game.id != "counting"]
        parts = []
        for kind, heading in HEADINGS.items():
            heading = "For coins, 18+ only" if kind == CASINO and config.gambling else heading
            games = [game for game in on if game.kind == kind]
            names = [f"{logos.get(game.id) or game.emoji} **{game.name}**" for game in games]
            if len(on) <= EXPLAINED:
                parts += ["\n".join([f"**{heading}**", *(
                    f"{name} · {game.describe(config.gambling)}" for name, game in zip(names, games, strict=True)
                    )])] if games else []
            elif games:
                parts.append(f"**{heading}**\n" + " · ".join(names))
        if counting and (channel := self.channel(config.counting_channel_id)):
            logo = logos.get("counting") or GAMES["counting"].emoji
            parts.append(f"{logo} **Counting** goes on in {channel.mention}")
        if rooms := self.service.rooms.visible():
            shown = " · ".join(f"<#{room.channel_id}>" for room in rooms[:SHOWN])
            more = f" and {len(rooms) - SHOWN:,} more" if len(rooms) > SHOWN else ""
            parts.append(f"**Open game rooms**\n{shown}{more}")
        buttons = [Button(f"go-{game.id}", game.name, GREY, logos.get(game.id) or game.emoji) for game in on]
        rows = [buttons[at:at + 5] for at in range(0, len(buttons), 5)]
        rows.append([Button("mine", "My results", BLUE, "📊"), Button("top", "Leaderboard", BLUE, "🏆"),
                     *([Button("limits", "My limits", BLUE, "🛟")] if config.gambling else [])])
        return Screen("lobby", "\n\n".join(parts) or "No game is turned on right now.",
                      await asyncio.to_thread(canvas.file, "covers/lobby"), rows,
                      "Or type /game and its name", alt="Games: pick a game and have fun")

    async def results(self, member) -> Screen:
        currency, rows = await self.service.currency(), await self.store.totals(member.id)
        gambling = (await self.service.config()).gambling
        lines = []
        for row in rows:
            if row["game"] not in GAMES:
                continue
            game = GAMES[row["game"]]
            logo = self.service.logos.ready.get(game.id) or game.emoji
            line = f"{logo} **{game.name}** · {row['played']:,} played · " \
                   f"{row['won']:,} won"
            if gambling and row["staked"]:
                change = row["returned"] - row["staked"]
                line += f" · {'+' if change > 0 else '−' if change < 0 else '±'}{abs(change):,}"
            if not gambling and row["times"]:
                line += f" · best {times(row['times'])}"
            if row["longest"] > 1:
                line += f" · {row['longest']:,} in a row"
            if row["points"]:
                line += f" · {row['points']:,} points"
            lines.append(line)
        staked, returned = (sum(row[key] for row in rows) for key in ("staked", "returned"))
        best = max((row["best"] for row in rows), default=0)
        below = ""
        if gambling and staked:
            change = returned - staked
            word = "ahead" if change >= 0 else "behind"
            below = f"Together {currency.plain(abs(change))} {word} · Largest win: {best:,}"
        return Screen("lobby", f"**Results of {money.plain(member.display_name)}**\n"
                      + ("\n".join(lines) or "Nothing played yet."), below=below)

    async def board(self, guild, sort: str) -> Screen:
        medals, lines = {0: "🥇", 1: "🥈", 2: "🥉"}, []
        gambling = (await self.service.config()).gambling
        boards = {key: name for key, name in BOARDS.items() if gambling or key not in FOR_COINS}
        sort = sort if sort in boards else next(iter(boards))
        for row in await self.store.standings(sort):
            member = guild.get_member(row["user_id"])
            if member is None or row["value"] <= 0:
                continue
            place = len(lines)
            medal = medals.get(place, f"**#{place + 1}**")
            lines.append(f"{medal} {money.plain(member.display_name)} · "
                         + (times(row["value"]) if sort == "times" else f"{row['value']:,}"))
            if len(lines) == 10:
                break
        return Screen("lobby", f"**{BOARDS[sort]}**\n" + ("\n".join(lines) or "Nobody yet. Be the first!"), rows=[
            Menu("top", "What to show", tuple((key, name, "") for key, name in boards.items()), sort)])

    async def limits(self, member) -> Screen:
        """What a member set for themselves, to stay in control."""
        currency, config = await self.service.currency(), await self.service.config()
        own = await self.store.own(member.id)
        lines = ["Games should stay fun. Set limits for yourself here. They count in all betting games."]
        if config.loss_day:
            lines.append(f"On this server, nobody can lose more than {currency.text(config.loss_day)} in 24 hours.")
        lines.append(f"Your own limit: {currency.text(own['daily'])} in 24 hours." if own["daily"] else
                     "You have no limit of your own.")
        if own["next_at"]:
            new = currency.text(own["next_daily"]) if own["next_daily"] else "no limit"
            lines.append(f"It changes to {new} <t:{own['next_at']}:R>.")
        if own["break_until"] > time.time():
            lines.append(f"⏸️ You are taking a break until <t:{own['break_until']}:f>.")
        return Screen("lobby", "\n".join(lines), rows=[
            [Button("daily", "Set my limit", BLUE, "🛟")],
            Menu("break", "Take a break from betting…", tuple((str(days), name, "Cannot be taken back")
                                                            for days, name in BREAKS.items())),
        ], below="A lower limit counts right away, a higher one after 24 hours")

    # ----------------------------------------------------------------- presses

    async def show(self, interaction: discord.Interaction, screen: Screen, *, fresh: bool = True):
        """Only for whoever asked. `fresh` posts a new message instead of changing the private one."""
        view, file = screen.view("lobby", self.service.logos.ready)
        if fresh:
            await interaction.response.send_message(view=view, ephemeral=True, **({"file": file} if file else {}))
        else:
            await interaction.response.edit_message(view=view, attachments=[file] if file else [])

    async def press(self, interaction: discord.Interaction, action: str, value: str):
        member = interaction.user
        if action.startswith("go-") and action[3:] in GAMES:
            # Everybody sees the lobby in a channel, so betting stays private there. Races are more fun together.
            game = action[3:]
            await self.service.launch(interaction, game, private=None if game == "horserace" else
                                      GAMES[game].kind == CASINO)
        elif action == "mine":
            await self.show(interaction, await self.results(member))
        elif action == "top":
            await self.show(interaction, await self.board(interaction.guild, value), fresh=not value)
        elif action in ("limits", "daily", "break") and not (await self.service.config()).gambling:
            await reply(interaction, "Games on this server are played just for fun, so there is nothing to limit.")
        elif action == "limits":
            await self.show(interaction, await self.limits(member))
        elif action == "daily":
            async def typed(answer, text):
                words = text.strip().casefold()
                amount = 0 if words in ("0", "none", "no", "off") else money.amount(text, 0, 0)
                if not amount and words in ("all", "max", "half", "everything"):
                    raise GameError("Write the limit as a number, or 0 for none.")
                await self.service.bank.set_daily(member.id, min(amount, 10**9))
                await self.show(answer, await self.limits(member), fresh=False)

            await interaction.response.send_modal(Form(
                self.service, "My limit", "Most coins to lose in 24 hours", typed,
                hint="500, 2k, or 0 for no limit", most=15))
        elif action == "break" and value.isdigit() and int(value) in BREAKS:
            await self.service.bank.take_break(member.id, int(value))
            await self.show(interaction, await self.limits(member), fresh=False)
        else:
            await reply(interaction, "❌ That is no longer possible.")

    # ------------------------------------------------------- the message in a channel

    def channel(self, channel_id: int) -> discord.TextChannel | None:
        guild = self.service.guild
        channel = guild.get_channel(channel_id) if guild and channel_id else None
        return channel if isinstance(channel, discord.TextChannel) else None

    def channel_problem(self, channel, what: str) -> str | None:
        permissions = channel.permissions_for(channel.guild.me)
        missing = [name for key, name in MISSING if not getattr(permissions, key)]
        return f"The bot cannot post {what} in #{channel.name}: missing {', '.join(missing)}." if missing else None

    async def _save(self, channel_id: int, message_id: int):
        if channel_id:
            await self.service.settings.set("lobby_channel_id", channel_id)
        await self.service.settings.set("lobby_message_id", message_id)

    async def publish(self, channel_id: int) -> dict:
        """Post the lobby, and delete the one before."""
        self.service.require_guild()
        channel = self.channel(channel_id)
        if channel is None:
            raise GameError("Choose a text channel for the lobby.")
        if problem := self.channel_problem(channel, "the lobby"):
            raise GameError(problem)
        async with self._posting:
            config = await self.service.config()
            view, file = (await self.welcome(config)).view("lobby", self.service.logos.ready)
            try:
                message = await channel.send(view=view, file=file)
            except (discord.HTTPException, OSError) as error:
                raise GameError(f"Discord did not accept the lobby ({type(error).__name__}).", 502) from error
            await self._delete(config)
            await self._save(channel.id, message.id)
        return {"channel_id": channel.id, "message_id": message.id}

    async def _delete(self, config):
        channel = self.channel(config.lobby_channel_id)
        if channel is not None and config.lobby_message_id:
            try:
                await channel.get_partial_message(config.lobby_message_id).delete()
            except discord.NotFound:
                pass
            except (discord.HTTPException, OSError) as error:
                self.log.warning("The old lobby could not be deleted (%s).", type(error).__name__)

    async def remove(self):
        async with self._posting:
            await self._delete(await self.service.config())
            await self._save(0, 0)

    async def refresh(self):
        """Bring the lobby up to date after games were turned on or off."""
        async with self._posting:
            config = await self.service.config()
            channel = self.channel(config.lobby_channel_id)
            if channel is None or not config.lobby_message_id:
                return
            view, file = (await self.welcome(config)).view("lobby", self.service.logos.ready)
            try:
                await channel.get_partial_message(config.lobby_message_id).edit(view=view, attachments=[file])
            except discord.NotFound:
                await self._save(0, 0)
            except (discord.HTTPException, OSError) as error:
                self.log.warning("The lobby could not be changed (%s).", type(error).__name__)
