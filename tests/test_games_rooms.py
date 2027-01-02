"""Game rooms: channels that members open from the lobby, and that close when nobody plays any more."""

import asyncio
import sys
import time
from dataclasses import replace
from types import SimpleNamespace

import discord
import fakes
import pytest
from test_games import Interaction, buttons, games, parts, text  # noqa: F401

LOBBY = "games:lobby:go-"


class Rooms:
    def __init__(self, harness):
        self.games, self.guild = harness, harness.guild
        self.part = harness.service.rooms
        self.module = sys.modules[type(self.part).__module__]
        self.lobby = harness.channel

    rooms = property(lambda self: list(self.part.rooms.values()))

    async def press(self, user, action, *values, channel=None):
        channel = channel or self.channel(self.rooms[0])
        return await self.games.raw(user, f"games:room:{action}", values, channel=channel)

    def channel(self, room):
        return self.guild.get_channel(room.channel_id)

    async def open(self, user, game="trivia"):
        """Press a button in the lobby. Returns the answer and the member's room."""
        answer = await self.games.raw(user, LOBBY + game, channel=self.lobby)
        room = next((one for one in self.rooms if one.owner_id == user.id), None)
        return answer, room, room and self.channel(room)

    def age(self, channel, seconds):
        room = self.part.rooms[channel.id]
        self.part.rooms[channel.id] = replace(room, active_at=int(time.time()) - seconds)

    async def idle(self):
        """Nobody has pressed anything for a while, and all games are over."""
        for session in list(self.games.service.sessions.values()):
            await session.close()

    def sees(self, channel, *who):
        """What the channel itself says about seeing it: True, False, or None."""
        return [channel.permissions.get(one, discord.PermissionOverwrite()).view_channel for one in who]


@pytest.fixture
async def rooms(games):  # noqa: F811
    games.guild.me.guild_permissions = discord.Permissions.all()
    games.channel.category = games.guild.category("Fun")
    await games.set(lobby_channel_id=games.channel.id)
    status, places = await games.call("POST", "/lobby", {"channel": str(games.channel.id)})
    assert status == 200 and places["rooms"]["on"] and places["rooms"]["open"] == []
    return Rooms(games)


async def test_the_lobby_opens_a_room_for_the_game(rooms):
    g, robin = rooms.games, await rooms.games.member()
    before = len(rooms.lobby.messages)
    answer, room, channel = await rooms.open(robin)
    assert answer.shown is None and channel.mention in answer.last and "Trivia" in answer.last
    assert channel.category is rooms.lobby.category and channel.name == "🎮-Robin"
    assert len(rooms.lobby.messages) == before                      # The lobby is only for its buttons.
    menu, game = channel.messages
    assert menu.id == room.panel_id and "**Robin’s game room**" in text(menu.view) and "1 day" in text(menu.view)
    session = g.session(robin)
    assert game.view and session.channel_id == channel.id and not session.private and session.idle == 600
    # The next game goes into the same room, from the lobby, by command there and by command in the room.
    await rooms.open(robin, "rps")
    await g.command(robin, play="hangman", channel=rooms.lobby)
    assert len(rooms.rooms) == 1 and len(channel.messages) == 4
    here = await g.command(robin, play="slots", channel=channel)
    assert here.shown and not here.private
    # A command in another channel stays there.
    bo, chat = await g.member("Bo"), g.guild.channel("chat")
    assert (await g.command(robin, play="connect4", opponent=bo, channel=chat)).shown
    await g.service.tick()
    assert channel.mention in text(rooms.lobby.messages[0].view)


async def test_a_game_goes_on_in_the_room(rooms):
    """The bot posted it without an answer to a press, so it also has to change it that way."""
    g, robin = rooms.games, await rooms.games.member()
    _, _, channel = await rooms.open(robin, "slots")
    message, session = channel.messages[1], g.session(robin)
    first = message.view
    await session.update()
    assert message.view is not first
    pressed = await g.raw(robin, f"games:{session.key}:play", channel=channel)
    assert pressed.shown and (await g.store.totals(robin.id))[0]["played"] == 1
    await session.close()
    assert not buttons(pressed.shown)


async def test_the_menu_of_the_room(rooms):
    g, robin, bo = rooms.games, await rooms.games.member(), await rooms.games.member("Bo")
    _, room, channel = await rooms.open(robin)
    panel = channel.messages[0]
    menu = next(item for item in parts(panel.view) if isinstance(item, discord.ui.Select))
    assert len(menu.options) == 24 and "counting" not in [option.value for option in menu.options]
    first = menu.custom_id
    played = await rooms.press(bo, first.rpartition(":")[2], "rps")             # Everybody can play.
    assert played.shown
    menu = next(item for item in parts(panel.view) if isinstance(item, discord.ui.Select))
    assert menu.custom_id != first                                  # So that the same game can be chosen again.
    assert "no such game" in (await rooms.press(bo, "play", "nonsense")).last
    for action in ("door", "invite", "shut", "shut-now"):
        assert "Only whoever opened" in (await rooms.press(bo, action)).last
    assert "no longer possible" in (await rooms.press(robin, "nonsense")).last
    assert "no game room" in (await rooms.press(robin, "door", channel=rooms.lobby)).last
    await g.service.tick()
    assert rooms.part.rooms[channel.id].panel_id == room.panel_id               # Somebody is still playing.
    await rooms.idle()
    await g.service.tick()
    newest = rooms.part.rooms[channel.id].panel_id
    assert channel.messages[-1].id == newest != room.panel_id and panel not in channel.messages


async def test_private_rooms_and_invitations(rooms):
    g, guild = rooms.games, rooms.guild
    robin, bo, cy = [await g.member(name) for name in ("Robin", "Bo", "Cy")]
    staff = guild.role("Team", permissions=discord.Permissions(manage_messages=True).value)
    regular = guild.role("Regular")
    show = discord.PermissionOverwrite(view_channel=True)
    rooms.lobby.permissions = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False, send_messages=False), regular: show}
    _, _, channel = await rooms.open(robin)
    everyone = channel.permissions[guild.default_role]
    # Who sees the lobby sees the room, and may write there even though the lobby is only for buttons.
    assert rooms.sees(channel, guild.default_role, regular, robin) == [False, True, True]
    assert everyone.send_messages is None and channel.permissions[robin].send_messages
    await g.service.tick()
    assert channel.mention in text(rooms.lobby.messages[0].view)
    shown = (await rooms.press(robin, "door")).shown
    assert "Only people who were invited" in text(shown) and rooms.rooms[0].private
    assert rooms.sees(channel, guild.default_role, regular, robin, staff, guild.me) == [False, None, True, True, True]
    await g.service.tick()
    assert channel.mention not in text(rooms.lobby.messages[0].view)

    asked = await rooms.press(robin, "invite")
    assert any(isinstance(item, discord.ui.UserSelect) for item in parts(asked.shown)) and asked.private
    await rooms.press(robin, "guest", str(bo.id))
    assert rooms.sees(channel, bo) == [True] and rooms.rooms[0].guests == (bo.id,)
    assert bo.mention in channel.messages[-1].content and channel.messages[-1].allowed_mentions.users == [bo]
    for wrong in ("nonsense", str(robin.id), "1"):
        assert "Choose another member" in (await rooms.press(robin, "guest", wrong)).last
    rooms.lobby.deny(cy, "view_channel")
    assert "cannot see the lobby" in (await rooms.press(robin, "guest", str(cy.id))).last
    # Whoever is challenged gets in, too.
    rooms.lobby.denied.clear()
    await g.command(robin, play="rps", opponent=cy, channel=rooms.lobby)
    assert rooms.sees(channel, cy) == [True]
    await rooms.press(robin, "door")
    assert rooms.sees(channel, regular) == [True] and not rooms.rooms[0].private


async def test_rooms_only_hand_out_what_the_bot_has(rooms):
    """Discord refuses a channel whose rules name permissions that the bot does not have."""
    guild, robin = rooms.guild, await rooms.games.member()
    mine = discord.Permissions(**dict.fromkeys(
        ("view_channel", "send_messages", "embed_links", "attach_files", "read_message_history", "manage_channels",
         "manage_roles"), True))
    guild.me.guild_permissions = mine
    muted = guild.role("Muted")
    rooms.lobby.category.permissions = {
        muted: discord.PermissionOverwrite(send_messages=False, add_reactions=False, manage_roles=True)}
    _, _, channel = await rooms.open(robin)
    assert channel.permissions[muted].send_messages is False
    for overwrite in channel.permissions.values():
        for part in overwrite.pair():
            assert not part.value & ~mine.value and not part.manage_roles


async def test_rooms_close_when_nobody_plays(rooms):
    g, robin = rooms.games, await rooms.games.member()
    await g.set(room_hours=2)
    _, _, channel = await rooms.open(robin)
    await rooms.idle()
    rooms.age(channel, 7200 - 600)
    await g.service.tick()
    warning = next(one for one in channel.messages if one.view and "this room closes" in text(one.view))
    assert warning.allowed_mentions.users == [robin] and "stay" in buttons(warning.view)
    await g.service.tick()
    assert sum("this room closes" in text(one.view) for one in channel.messages if one.view) == 1
    assert "stays open" in (await rooms.press(robin, "stay")).last
    await g.service.tick()
    assert warning not in channel.messages
    # A message counts, and is written down.
    rooms.age(channel, 7100)
    for listener in g.bot.extra_events["on_message"]:
        await listener(SimpleNamespace(
            guild=g.guild, author=robin, channel=channel, content="hi", webhook_id=None, id=fakes.next_id(),
            type=discord.MessageType.default, is_system=lambda: False))
    await g.service.tick()
    assert time.time() - (await g.store.rooms(rooms.module.Room))[0].active_at < 60
    rooms.age(channel, 7201)
    await g.service.tick()
    assert channel not in g.guild.channels and not rooms.rooms and not await g.store.rooms(rooms.module.Room)
    await g.service.tick()
    assert channel.mention not in text(rooms.lobby.messages[0].view)


async def test_a_running_game_keeps_its_room(rooms):
    g, robin = rooms.games, await rooms.games.member()
    _, _, channel = await rooms.open(robin, "mines")
    session = g.session(robin)
    await g.raw(robin, f"games:{session.key}:play", channel=channel)
    assert session.busy
    rooms.age(channel, 10 ** 6)
    await g.service.tick()
    assert channel in g.guild.channels
    for action in ("shut", "shut-now"):
        assert "still running" in (await rooms.press(robin, action)).last
    status, answer = await g.call("POST", "/rooms/close", {"id": str(channel.id)})
    assert status == 400 and "still running" in answer["message"]
    await session.abandon()
    await session.close()
    assert "shut-now" in buttons((await rooms.press(robin, "shut")).shown)
    await rooms.press(robin, "shut-now")
    assert channel not in g.guild.channels and not rooms.rooms


async def test_rooms_without_an_owner_or_a_channel(rooms):
    g = rooms.games
    robin, bo = await g.member(), await g.member("Bo")
    _, _, first = await rooms.open(robin)
    _, _, second = await rooms.open(bo)
    await rooms.idle()
    g.guild.members.remove(robin)
    g.guild.channels.remove(second)
    for listener in g.bot.extra_events["on_guild_channel_delete"]:
        await listener(second)
    assert [room.channel_id for room in rooms.rooms] == [first.id]
    await g.service.tick()
    assert not rooms.rooms and first not in g.guild.channels
    # Without the event, the next game notices.
    rooms.part._opened.clear()
    _, _, third = await rooms.open(bo)
    g.guild.channels.remove(third)
    rooms.part._opened.clear()
    _, room, fourth = await rooms.open(bo)
    assert fourth and room.channel_id != third.id and len(rooms.rooms) == 1


async def test_after_a_restart(rooms):
    """Rooms are still there, and Discord knows what was written in between."""
    g, robin = rooms.games, await rooms.games.member()
    _, room, channel = await rooms.open(robin)
    await rooms.part._save(replace(room, active_at=int(time.time()) - 10 ** 6, private=True, guests=(5, 7)))
    channel.last_message_id = discord.utils.time_snowflake(discord.utils.utcnow())
    await g.doppler.registry.unload("games")
    assert await g.doppler.registry.load("games"), g.doppler.registry.errors
    found = g.service.rooms.rooms[channel.id]
    assert found.private and found.guests == (5, 7)
    await g.service.tick()
    assert channel in g.guild.channels and time.time() - g.service.rooms.rooms[channel.id].active_at < 60


async def test_limits(rooms, monkeypatch):
    g = rooms.games
    robin, bo = await g.member(), await g.member("Bo")
    await g.set(room_most=1)
    _, _, channel = await rooms.open(robin)
    assert "All game rooms are taken" in (await rooms.open(bo))[0].last
    await rooms.idle()
    await rooms.press(robin, "shut-now")
    assert "just opened a room" in (await rooms.open(robin))[0].last
    monkeypatch.setattr(rooms.module, "IN_CATEGORY", 1)
    assert "is full" in (await rooms.open(bo))[0].last
    monkeypatch.setattr(rooms.module, "IN_CATEGORY", 50)

    async def refused(*_, **__):
        raise fakes.forbidden()

    monkeypatch.setattr(g.guild, "create_text_channel", refused)
    assert "not allowed" in (await rooms.open(bo))[0].last and not rooms.rooms
    assert not g.service.sessions


async def test_a_room_that_cannot_be_set_up_is_taken_away(rooms, monkeypatch):
    g, robin = rooms.games, await rooms.games.member()
    made = g.guild.create_text_channel

    async def broken(*args, **kwargs):
        channel = await made(*args, **kwargs)
        channel.send_error = fakes.forbidden()
        return channel

    monkeypatch.setattr(g.guild, "create_text_channel", broken)
    before = list(g.guild.channels)
    assert "not allowed" in (await rooms.open(robin))[0].last
    assert g.guild.channels == before and not rooms.rooms and not await g.store.rooms(rooms.module.Room)


async def test_without_permission_games_open_in_the_lobby(rooms):
    g, robin = rooms.games, await rooms.games.member()
    g.guild.me.guild_permissions = discord.Permissions.all() & ~discord.Permissions(manage_channels=True)
    answer, room, _ = await rooms.open(robin)
    assert answer.shown and room is None
    assert (await rooms.open(robin, "slots"))[0].private                # Betting is private there, as before.
    problems = (await g.call("GET", "/overview"))[1]["problems"]
    assert any("Manage Channels" in problem and "Game rooms" not in problem for problem in problems)
    await g.set(rooms=False)
    assert not any("Manage Channels" in one for one in (await g.call("GET", "/overview"))[1]["problems"])
    g.guild.me.guild_permissions = discord.Permissions.all()
    answer, room, _ = await rooms.open(robin, "rps")
    assert answer.shown and room is None


async def test_private_bets_stay_private(rooms):
    g, robin = rooms.games, await rooms.games.member()
    await g.set(private=True)
    answer, room, _ = await rooms.open(robin, "slots")
    assert answer.private and answer.shown and room is None


async def test_a_room_that_discord_keeps(rooms, monkeypatch):
    g, robin = rooms.games, await rooms.games.member()
    _, _, channel = await rooms.open(robin)
    await rooms.idle()
    tries = []

    async def refused(*, reason=None):
        tries.append(reason)
        raise fakes.forbidden()

    monkeypatch.setattr(channel, "delete", refused)
    rooms.age(channel, 10 ** 6)
    await g.service.tick()
    await g.service.tick()
    assert len(tries) == 1 and rooms.rooms                              # Tried again later, not every few seconds.
    assert any("could not be closed" in one for one in (await g.call("GET", "/overview"))[1]["problems"])


async def test_the_page(rooms):
    g, robin = rooms.games, await rooms.games.member()
    place = g.guild.category("Rooms")
    _, _, channel = await rooms.open(robin)
    good = {"on": True, "hours": 72, "most": 5, "name": "play-{name}", "category_id": str(place.id)}
    status, answer = await g.call("POST", "/rooms", good)
    shown = answer["rooms"]
    assert status == 200 and {key: shown[key] for key in good} == good
    assert shown["open"][0]["name"] == channel.name and shown["open"][0]["owner"] == "Robin"
    assert shown["written_in"] and {one["name"] for one in shown["categories"]} == {"Fun", "Rooms"}
    bo = await g.member("Bo")
    _, _, second = await rooms.open(bo)
    assert second.category is place and second.name == "play-Bo" and "3 days" in text(second.messages[0].view)
    for wrong in ({"on": 1}, {"hours": 0}, {"hours": 721}, {"hours": True}, {"most": 51}, {"most": "5"},
                  {"name": "room"}, {"name": "{name}" + "x" * 50}, {"name": None}, {"category_id": "x"},
                  {"category_id": str(channel.id)}):
        assert (await g.call("POST", "/rooms", good | wrong))[0] in (400, 404), wrong
    await rooms.idle()
    status, answer = await g.call("POST", "/rooms/close", {"id": str(channel.id)})
    assert status == 200 and [one["owner"] for one in answer["rooms"]["open"]] == ["Bo"]
    assert (await g.call("POST", "/rooms/close", {"id": str(channel.id)}))[0] == 404
    # These settings are in one place only.
    fields = [field["key"] for field in (await g.call("GET", "/settings"))[1]["fields"]]
    assert not [key for key in fields if key.startswith("room")]
    assert all(setting.hidden for setting in g.plugin.settings.schema if setting.key.startswith("room"))


async def test_pressing_twice_opens_one_room(rooms):
    g, robin = rooms.games, await rooms.games.member()
    answers = await asyncio.gather(*(g.raw(robin, LOBBY + game, channel=rooms.lobby) for game in ("rps", "trivia")))
    assert len(rooms.rooms) == 1 and all(rooms.channel(rooms.rooms[0]).mention in one.last for one in answers)
