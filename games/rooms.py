"""Game rooms: text channels that members open from the lobby, and that close when nobody plays any more.

Each member can have one. Who sees the lobby sees the open rooms, too, until the owner makes theirs private.
"""

import asyncio
import secrets
import time
from dataclasses import dataclass, replace

import discord

from .catalog import CASINO, GAMES
from .errors import GameError
from .guard import operation
from .money import plain
from .screen import BLUE, GREEN, GREY, NOBODY, RED, Button, Menu, People, Screen, reply

NEEDED = (
    ("view_channel", "View Channel"), ("send_messages", "Send Messages"), ("embed_links", "Embed Links"),
    ("attach_files", "Attach Files"), ("read_message_history", "Read Message History"),
    ("manage_channels", "Manage Channels"), ("manage_roles", "Manage Roles"),
)
IN_CATEGORY = 50        # Discord's own limit.
GUESTS = 25
WAIT = 30               # Seconds before a member can open another room.
WARNING = 15 * 60       # So long before a room closes, its owner hears about it.
QUIET = 60              # Seconds after the last press until the menu comes back to the end of the room.
AGAIN = 300             # Seconds until something that Discord refused is tried again.
PATIENCE = 20           # discord.py would wait minutes for a rate limit to pass.
NAME = "🎮-{name}"


def _bits(*names: str) -> int:
    return discord.Permissions(**dict.fromkeys(names, True)).value


VIEW = _bits("view_channel")
PLAYER = _bits("view_channel", "send_messages", "read_message_history")
BOT = _bits(*(key for key, _ in NEEDED if key != "manage_roles"))
MANAGE_ROLES = _bits("manage_roles")        # Discord only lets administrators hand this out.
STAFF = ("manage_messages", "manage_channels", "moderate_members")


@dataclass(frozen=True)
class Room:
    channel_id: int
    owner_id: int
    active_at: int          # When somebody last played or wrote.
    private: bool = False
    panel_id: int = 0       # The message with the menu.
    notice_id: int = 0      # The one that says that the room is about to close.
    guests: tuple[int, ...] = ()


def span(hours: int) -> str:
    number, unit = (hours // 24, "day") if hours % 24 == 0 else (hours, "hour")
    return f"{number} {unit}{'' if number == 1 else 's'}"


def title(template: str, name: str) -> str:
    """Discord makes it lower case and turns spaces into dashes by itself."""
    return " ".join((template if "{name}" in template else NAME).replace("{name}", name).split())[:100]


def overwrites(guild, lobby, category, room: Room) -> dict:
    """Who sees the lobby sees the room. Everything else comes from the category."""
    mine = guild.me.guild_permissions
    usable = mine.value if mine.administrator else mine.value & ~MANAGE_ROLES
    wanted: dict = {}
    for place, bits in ((category, usable & ~VIEW if lobby else usable), (lobby, usable & VIEW)):
        for target, overwrite in place.overwrites.items() if place else ():
            if isinstance(target, discord.Object) or target.id == guild.me.id:
                continue
            pair = wanted.setdefault(target, [0, 0])
            for at, permissions in enumerate(overwrite.pair()):
                pair[at] |= permissions.value & bits
    if room.private:
        for target, pair in wanted.items():
            if isinstance(target, discord.Role):
                pair[0] &= ~VIEW
        wanted.setdefault(guild.default_role, [0, 0])[1] |= VIEW
        for role in guild.roles:
            if role != guild.default_role and any(getattr(role.permissions, name) for name in STAFF):
                pair = wanted.setdefault(role, [0, 0])
                pair[0], pair[1] = pair[0] | VIEW, pair[1] & ~VIEW
    for target, bits in ((guild.get_member(room.owner_id), PLAYER), (guild.me, BOT),
                         *((guild.get_member(guest), VIEW) for guest in room.guests)):
        if target is not None:
            pair, bits = wanted.setdefault(target, [0, 0]), bits & usable
            pair[0], pair[1] = pair[0] | bits, pair[1] & ~bits
    return {target: discord.PermissionOverwrite.from_pair(discord.Permissions(allow), discord.Permissions(deny))
            for target, (allow, deny) in wanted.items() if allow or deny}


class Rooms:
    def __init__(self, service):
        self.service, self.store, self.log = service, service.store, service.log
        self.rooms: dict[int, Room] = {}
        self.failure: str | None = None     # Discord's last refusal, for the page.
        self.changed = True                 # Whether the lobby has to be brought up to date.
        self._looked = False
        self._opening = asyncio.Lock()
        self._opened: dict[int, float] = {}
        self._unsaved: set[int] = set()
        self._played: set[int] = set()      # Rooms with a game below the menu.
        self._later: dict[int, float] = {}

    async def start(self):
        self.rooms = {room.channel_id: room for room in await self.store.rooms(Room)}

    # ------------------------------------------------------------------ basics

    def _note_failure(self, text: str):
        if text != self.failure:
            self.log.warning("%s", text)
        self.failure = text

    async def _ask(self, work):
        """Wait for Discord, but not for ever, and explain what it refuses."""
        try:
            return await asyncio.wait_for(work, PATIENCE)
        except TimeoutError:
            raise GameError("Discord is taking too long. Try again in a few minutes.", 503) from None
        except discord.Forbidden:
            raise GameError("The bot is not allowed to do that. Staff have to check its permissions.", 403) from None
        except (discord.HTTPException, OSError) as error:
            self.log.warning("Discord refused a change to a game room: %s", error)
            raise GameError("Discord refused that. Try again later.", 502) from None

    async def _quietly(self, work):
        """For what nothing depends on. Returns None when Discord refuses."""
        try:
            return await asyncio.wait_for(work, PATIENCE)
        except (TimeoutError, discord.HTTPException, OSError):
            return None

    async def _save(self, room: Room, **changes) -> Room:
        new = replace(room, **changes)
        self.rooms[new.channel_id] = new
        self._unsaved.discard(new.channel_id)
        await self.store.save_room(new)
        return new

    async def _forget(self, channel_id: int):
        if self.rooms.pop(channel_id, None):
            self.changed = True
            for known in (self._unsaved, self._played):
                known.discard(channel_id)
            self._later.pop(channel_id, None)
            await self.store.delete_room(channel_id)

    def _sessions(self, channel_id: int) -> list:
        return [session for session in self.service.sessions.values() if session.channel_id == channel_id]

    def _category(self, config, lobby) -> discord.CategoryChannel | None:
        chosen = self.service.guild.get_channel(config.room_category_id) if config.room_category_id else None
        return chosen if isinstance(chosen, discord.CategoryChannel) else lobby and lobby.category

    def problem(self, config) -> str | None:
        """Why there cannot be rooms, which is for staff to solve."""
        guild = self.service.guild
        category = self._category(config, self.service.lobby.channel(config.lobby_channel_id))
        everywhere = guild.me.guild_permissions
        here = category.permissions_for(guild.me) if category else everywhere
        names = [name for key, name in NEEDED if not (getattr(everywhere, key) and getattr(here, key))]
        where = f" in {category.name}" if category else ""
        return f"The bot is missing {', '.join(names)}{where}" if names else None

    def problems(self, config) -> list[str]:
        found = []
        if config.rooms and config.lobby_channel_id:
            if problem := self.problem(config):
                found.append(f"{problem}, so games cannot open in rooms of their own. Until then, they open in the "
                             "lobby. You can also turn off game rooms under Lobby.")
            if config.room_category_id and not isinstance(
                    self.service.guild.get_channel(config.room_category_id), discord.CategoryChannel):
                found.append("The category for game rooms no longer exists. New rooms are made next to the lobby.")
        return found + [self.failure] * bool(self.failure)

    def visible(self) -> list[Room]:
        """Rooms that everybody can go to, for the lobby."""
        guild = self.service.guild
        return [room for room in self.rooms.values()
                if not room.private and guild and guild.get_channel(room.channel_id)]

    # ------------------------------------------------------------- opening a room

    def wants(self, game: str, channel_id: int, config) -> bool:
        """Whether a game that somebody starts here belongs in a room of its own. The lobby is only for its buttons."""
        if not config.rooms or channel_id != config.lobby_channel_id:
            return False
        if game == "lottery" or GAMES[game].kind == CASINO and config.private:
            return False    # Only for whoever asked, so these never fill the lobby.
        return self.service.guild is not None and self.problem(config) is None

    async def enter(self, member, config, guest=None) -> discord.TextChannel:
        """The member's room. It is made when there is none."""
        guild = self.service.require_guild()
        async with self._opening:
            room = next((one for one in self.rooms.values() if one.owner_id == member.id), None)
            channel = guild.get_channel(room.channel_id) if room else None
            if room and channel is None:
                await self._forget(room.channel_id)
                room = None
            if room is None:
                room, channel = await self._open(guild, member, config)
        self.touch(channel.id)
        # Who sees the lobby is let into an open room anyway.
        if guest and self.rooms[channel.id].private and guest.id not in (*room.guests, room.owner_id):
            await self._let_in(self.rooms[channel.id], channel, guest, config)
        return channel

    async def _open(self, guild, member, config):
        if len(self.rooms) >= config.room_most:
            raise GameError("All game rooms are taken right now. Join one of them, or try again later.")
        if (left := self._opened.get(member.id, -1e9) + WAIT - time.monotonic()) > 0:
            raise GameError(f"You just opened a room. Try again in {int(left) + 1} seconds.")
        lobby = self.service.lobby.channel(config.lobby_channel_id)
        category = self._category(config, lobby)
        if category and len(category.channels) >= IN_CATEGORY:
            raise GameError(f"The category {category.name} is full, so there is no space for another room.")
        draft = Room(0, member.id, int(time.time()))
        channel = await self._ask(guild.create_text_channel(
            title(config.room_name, member.display_name), category=category,
            overwrites=overwrites(guild, lobby, category, draft), reason="A game room for a member"))
        room = replace(draft, channel_id=channel.id)
        try:
            await self._save(room)
            message = await self._ask(channel.send(view=self._panel(room, member, config), allowed_mentions=NOBODY))
            room = await self._save(room, panel_id=message.id)
        except BaseException:
            await self._quietly(channel.delete(reason="The game room could not be set up"))
            await self._forget(channel.id)
            raise
        now = time.monotonic()
        self._opened = {user: at for user, at in self._opened.items() if now - at < WAIT} | {member.id: now}
        self.failure, self.changed = None, True
        return room, channel

    def _panel(self, room: Room, owner, config, mark: str = "") -> discord.ui.LayoutView:
        """The menu of the room. Another `mark` makes Discord forget what was chosen."""
        options = tuple((game.id, f"{game.emoji} {game.name}", "") for game in GAMES.values()
                        if game.id not in config.off and game.id != "counting")
        name = plain(owner.display_name) if owner else "A member"
        who = ("🔒 Only people who were invited, and staff, see it." if room.private else
               "🌍 Everybody who sees the lobby can come in, watch and join.")
        text = f"**{name}’s game room**\n{who}\nChoose a game below. You can play as many as you like."
        screen = Screen("lobby", text, rows=[
            *([Menu(f"play~{mark}", "Choose a game…", options)] if options else []),
            [Button("door", "Open to everybody" if room.private else "Make it private", GREY,
                    "🌍" if room.private else "🔒"),
             Button("invite", "Invite", BLUE, "👋"), Button("shut", "Close the room", RED, "🗑️")],
        ], below=f"Closes by itself after {span(config.room_hours)} without a game or a message")
        return screen.view("room", self.service.logos.ready)[0]

    # ------------------------------------------------------------------- activity

    def touch(self, channel_id: int):
        """Somebody is here. Written down with the next tick."""
        if room := self.rooms.get(channel_id):
            self.rooms[channel_id] = replace(room, active_at=int(time.time()))
            self._unsaved.add(channel_id)

    def played(self, channel_id: int):
        if channel_id in self.rooms:
            self.touch(channel_id)
            self._played.add(channel_id)

    def interrupted(self):
        """The connection was lost, so messages may be missing."""
        self._looked = False

    async def gone(self, channel_id: int):
        """Somebody deleted the channel. Its games end by themselves, like all that nobody plays on."""
        await self._forget(channel_id)

    def _look(self, guild):
        """What happened while the bot was away: Discord knows when something was last written."""
        for room in list(self.rooms.values()):
            channel = guild.get_channel(room.channel_id)
            last = channel and channel.last_message_id
            if last and last not in (room.panel_id, room.notice_id):
                self._played.add(room.channel_id)
                written = int(discord.utils.snowflake_time(last).timestamp())
                if written > room.active_at:
                    self.rooms[room.channel_id] = replace(room, active_at=written)
                    self._unsaved.add(room.channel_id)
        self._looked = True

    async def tick(self):
        """Every few seconds."""
        guild = self.service.guild
        if guild is None or getattr(guild, "unavailable", False):
            return
        if self.rooms:
            if not self._looked:
                self._look(guild)
            config = await self.service.config()
            for channel_id in list(self.rooms):
                if self._later.get(channel_id, 0) > time.monotonic():
                    continue
                try:
                    await self._look_after(guild, channel_id, config)
                except GameError as error:
                    self._later[channel_id] = time.monotonic() + AGAIN
                    self._note_failure(f"A game room could not be closed. {error.message}")
        if self.changed:
            self.changed = False
            await self.service.lobby.refresh()

    async def _look_after(self, guild, channel_id: int, config):
        room, channel = self.rooms.get(channel_id), guild.get_channel(channel_id)
        if room is None:
            return
        if channel is None:
            return await self._forget(channel_id)
        sessions, now = self._sessions(channel_id), int(time.time())
        if any(session.busy for session in sessions):
            self.touch(channel_id)
            return
        closes = room.active_at + config.room_hours * 3600
        owner = guild.get_member(room.owner_id)
        if owner is None or now >= closes:
            return await self._close(room, channel, "Nobody played here any more" if owner else "Its owner left")
        if room.notice_id and closes - now > WARNING:
            await self._quietly(channel.get_partial_message(room.notice_id).delete())
            room = await self._save(self.rooms.get(channel_id, room), notice_id=0)
        elif not room.notice_id and closes - now <= WARNING:
            text = f"⏳ {owner.mention}, this room closes <t:{closes}:R>, because nobody plays here."
            view = Screen("lobby", text, rows=[[Button("stay", "Keep it open", GREEN, "✅")]]).view(
                "room", self.service.logos.ready)[0]
            message = await self._quietly(channel.send(view=view, allowed_mentions=discord.AllowedMentions(
                everyone=False, roles=False, users=[owner])))
            # Without an answer, this is not tried again: -1 is no message.
            room = await self._save(self.rooms.get(channel_id, room), notice_id=message.id if message else -1)
        quiet = all(time.monotonic() - session.touched > QUIET for session in sessions)
        if channel_id in self._played and quiet:
            self._played.discard(channel_id)
            await self._move_panel(self.rooms.get(channel_id, room), channel, owner, config)
        if channel_id in self._unsaved and channel_id in self.rooms:
            await self._save(self.rooms[channel_id])
        return None

    async def _move_panel(self, room: Room, channel, owner, config):
        """Games are posted below the menu, so it follows them."""
        message = await self._quietly(channel.send(view=self._panel(room, owner, config), allowed_mentions=NOBODY))
        if message is not None:
            old = room.panel_id
            await self._save(self.rooms.get(room.channel_id, room), panel_id=message.id)
            await self._quietly(channel.get_partial_message(old).delete())

    # ------------------------------------------------------------------- closing

    async def _close(self, room: Room, channel, reason: str):
        try:
            await asyncio.wait_for(channel.delete(reason=f"Game room closed: {reason}"[:500]), PATIENCE)
        except discord.NotFound:
            pass
        except (TimeoutError, discord.HTTPException, OSError) as error:
            raise GameError(f"Discord did not delete #{channel.name} ({type(error).__name__}).", 502) from None
        for session in self._sessions(room.channel_id):
            if not session.busy:
                session.closed = True
                self.service.forget(session)
        await self._forget(room.channel_id)
        self.failure = None

    def _check_quiet(self, channel_id: int):
        if any(session.busy for session in self._sessions(channel_id)):
            raise GameError("A game is still running in this room. Finish it first.")

    @operation
    async def close(self, channel_id: int, reason: str = "Closed by staff"):
        """For the page and the button. Running games have to end first, so that nobody gets out of a lost bet."""
        room = self.rooms.get(channel_id)
        if room is None:
            raise GameError("That room is closed already.", 404)
        self._check_quiet(channel_id)
        channel = self.service.require_guild().get_channel(channel_id)
        await (self._close(room, channel, reason) if channel else self._forget(channel_id))

    # ------------------------------------------------------------------- presses

    async def _set_rules(self, room: Room, channel, config):
        lobby = self.service.lobby.channel(config.lobby_channel_id)
        await self._ask(channel.edit(overwrites=overwrites(channel.guild, lobby, channel.category, room),
                                     reason="The owner of the game room changed who sees it"))

    async def _let_in(self, room: Room, channel, member, config) -> Room:
        if len(room.guests) >= GUESTS:
            raise GameError(f"You can invite up to {GUESTS} people.")
        room = replace(room, guests=(*room.guests, member.id))
        if room.private:    # Otherwise they see it anyway.
            await self._set_rules(room, channel, config)
        return await self._save(self.rooms.get(room.channel_id, room), guests=room.guests)

    async def press(self, interaction: discord.Interaction, action: str, value: str):
        room, channel, member = self.rooms.get(interaction.channel_id), interaction.channel, interaction.user
        if room is None:
            raise GameError("This is no game room any more.")
        config = await self.service.config()
        owner = channel.guild.get_member(room.owner_id)
        if action == "play":
            try:
                if value not in GAMES:
                    raise GameError("There is no such game.")
                await self.service.launch(interaction, value)
            finally:
                # Otherwise, Discord would not let anybody choose the same game again.
                room = self.rooms.get(room.channel_id, room)
                await self._quietly(channel.get_partial_message(room.panel_id).edit(
                    view=self._panel(room, owner, config, secrets.token_hex(4))))
            return
        if action == "stay":
            self.touch(room.channel_id)
            return await reply(interaction, "✅ The room stays open.")
        if member.id != room.owner_id and not interaction.permissions.manage_channels:
            raise GameError("Only whoever opened this room can do that.")
        self.touch(room.channel_id)
        if action == "door":
            await interaction.response.defer()
            room = replace(self.rooms[room.channel_id], private=not room.private)
            await self._set_rules(room, channel, config)
            room = await self._save(self.rooms.get(room.channel_id, room), private=room.private)
            self.changed = True
            await interaction.edit_original_response(view=self._panel(room, owner, config), allowed_mentions=NOBODY)
        elif action == "invite":
            await self._tell(interaction, Screen("lobby", "Whom do you want to invite? They are mentioned here.",
                                                 rows=[People("guest", "Choose a member…")]))
        elif action == "guest":
            await self._invite(interaction, room, value, config)
        elif action == "shut":
            self._check_quiet(room.channel_id)
            await self._tell(interaction, Screen("lobby", "Close this room? The channel and everything in it are "
                                                          "deleted.", rows=[[Button("shut-now", "Yes, close it", RED,
                                                                                    "🗑️")]]))
        elif action == "shut-now":
            self._check_quiet(room.channel_id)
            await interaction.response.defer()
            await self.close(room.channel_id, f"By {member.display_name}")
        else:
            raise GameError("That is no longer possible.")

    async def _tell(self, interaction, screen: Screen):
        await interaction.response.send_message(view=screen.view("room", self.service.logos.ready)[0], ephemeral=True)

    async def _invite(self, interaction, room: Room, value: str, config):
        channel = interaction.channel
        guest = channel.guild.get_member(int(value)) if value.isdigit() else None
        if guest is None or guest.bot or guest.id == room.owner_id:
            raise GameError("Choose another member of this server.")
        lobby = self.service.lobby.channel(config.lobby_channel_id)
        if guest.pending or lobby and not lobby.permissions_for(guest).view_channel:
            raise GameError("That member cannot see the lobby, so they cannot come here either.")
        await interaction.response.defer()
        if guest.id not in room.guests:
            await self._let_in(self.rooms[room.channel_id], channel, guest, config)
        await self._ask(channel.send(
            f"👋 {guest.mention}, **{plain(interaction.user.display_name)}** invites you to play here.",
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[guest])))
        self.played(channel.id)
        done = Screen("lobby", f"✅ {guest.mention} is invited.")
        await interaction.edit_original_response(view=done.view("room", self.service.logos.ready)[0],
                                                 allowed_mentions=NOBODY)

    # ------------------------------------------------------------------ the page

    async def describe(self, config) -> dict:
        guild, found, lobby = self.service.guild, [], self.service.lobby.channel(config.lobby_channel_id)
        for room in sorted(self.rooms.values(), key=lambda one: -one.active_at):
            channel = guild and guild.get_channel(room.channel_id)
            if channel:
                found.append({
                    "id": str(room.channel_id), "name": channel.name,
                    "owner": self.service.describe(room.owner_id)["name"], "private": room.private,
                    "playing": any(session.busy for session in self._sessions(room.channel_id)),
                    "closes_at": room.active_at + config.room_hours * 3600,
                })
        return {
            "on": config.rooms,
            "written_in": bool(config.rooms and lobby and lobby.permissions_for(guild.default_role).send_messages),
            "hours": config.room_hours, "most": config.room_most, "name": config.room_name,
            "category_id": str(config.room_category_id), "open": found,
            "categories": [{"id": str(one.id), "name": one.name} for one in guild.categories] if guild else [],
        }
