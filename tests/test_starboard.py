"""Starboard: counting stars, what may be shown, staff, catching up, commands and the page's endpoints."""

import asyncio
import importlib
import json
import sqlite3
import time
from datetime import timedelta
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT


class Reaction:
    """One emoji on a message, with the people who used it."""

    def __init__(self, emoji, burst=()):
        self.emoji, self.normal, self.burst = emoji, [], list(burst)

    count = property(lambda self: len(self.normal) + len(self.burst))
    burst_count = property(lambda self: len(self.burst))

    async def users(self, *, limit, type):
        await asyncio.sleep(0)
        for user in (self.burst if type is discord.ReactionType.burst else self.normal)[:limit]:
            yield user


def picture(name="cat.png", kind="image/png", spoiler=False):
    return SimpleNamespace(filename=name, content_type=kind, url=f"https://cdn.test/{name}", is_spoiler=lambda: spoiler)


class Message:
    type = discord.MessageType.default
    reference = poll = None

    def __init__(self, channel, author, content="", age=timedelta(0), embeds=(), attachments=()):
        self.created_at = discord.utils.utcnow() - age
        self.id = discord.utils.time_snowflake(self.created_at) + fakes.next_id() % 4000
        self.channel, self.guild, self.author, self.content = channel, channel.guild, author, content
        self.embeds, self.attachments = list(embeds), list(attachments)
        self.stickers, self.message_snapshots, self.reactions = [], [], []
        self.edits = 0

    clean_content = property(lambda self: self.content)
    jump_url = property(lambda self: f"https://discord.com/channels/{self.guild.id}/{self.channel.id}/{self.id}")

    async def edit(self, *, content, embeds, allowed_mentions):
        self.content, self.embeds = content, embeds
        self.edits += 1


class Place:
    """What channels and threads have in common."""

    nsfw = False
    broken = None

    def is_nsfw(self):
        return self.nsfw

    def write(self, author, content="", **options):
        self.messages.append(Message(self, author, content, **options))
        return self.messages[-1]

    async def send(self, content, *, embeds, view, allowed_mentions):
        await asyncio.sleep(0)
        assert allowed_mentions.to_dict() == {"parse": []} and view.is_finished()
        if self.send_error:
            raise self.send_error
        message = self.write(self.guild.me, content, embeds=embeds)
        message.button = view.children[0].url
        return message

    async def fetch_message(self, message_id):
        if self.broken:
            raise self.broken
        return await super().fetch_message(message_id)

    async def history(self, *, limit, after, oldest_first):
        assert oldest_first is False
        if self.broken:
            raise self.broken
        for message in [m for m in self.messages[::-1] if m.created_at > after][:limit]:
            yield message


class Channel(Place, fakes.TextChannel):
    pass


class Thread(Place, fakes.Thread):
    category_id = None

    def __init__(self, parent, name, private=False):
        kind = discord.ChannelType.private_thread if private else discord.ChannelType.public_thread
        super().__init__(parent, name, kind, False)
        self.parent_id = parent.id


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.guild.emojis, self.guild.threads = [], []
        self.board, self.general = self.add_channel("starboard"), self.add_channel("general")
        self.author, self.staff, *self.fans = (
            fakes.Member(self.guild, name) for name in ("Ann_a", "Sam", "Bo", "Cy", "Di", "Ed", "Flo", "Gus"))
        self.staff.guild_permissions = discord.Permissions(manage_guild=True)
        self.robot = fakes.Member(self.guild, "Robot")
        self.robot.bot = self.guild.me.bot = True
        self.guild.members = [self.author, self.staff, *self.fans, self.robot, self.guild.me]
        for member in self.guild.members:
            member.display_avatar = SimpleNamespace(url="https://cdn.test/avatar.png")

    plugin = property(lambda self: self.doppler.registry.loaded["starboard"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    shown = property(lambda self: self.board.messages)

    def add_channel(self, name):
        self.guild.channels.append(Channel(self.guild, name))
        return self.guild.channels[-1]

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    async def event(self, name, *arguments):
        for listener in self.bot.extra_events[f"on_{name}"]:
            await listener(*arguments)

    async def quiet(self):
        """Until every message that is waiting was handled."""
        for _ in range(2000):
            await asyncio.sleep(0.001)
            if not self.service._waiting and not self.service._running \
                    and all(task.done() for task in self.service._readers.values()):
                return
        raise AssertionError("still busy")

    def put(self, message, *people, emoji="⭐", burst=False):
        """Reactions the bot has not heard of."""
        found = next((r for r in message.reactions if r.emoji == emoji), None)
        if found is None:
            found = Reaction(emoji)
            message.reactions.append(found)
        (found.burst if burst else found.normal).extend(people)

    async def tell(self, kind, message, user=None, emoji="⭐"):
        payload = SimpleNamespace(
            guild_id=self.guild.id, channel_id=message.channel.id, message_id=message.id,
            user_id=user.id if user else 0, member=user, emoji=discord.PartialEmoji.from_str(emoji))
        await self.event(f"raw_reaction_{kind}", payload)

    async def star(self, message, *people, emoji="⭐", burst=False):
        for user in people:
            self.put(message, user, emoji=emoji, burst=burst)
            await self.tell("add", message, user, emoji)
        await self.quiet()
        return message

    async def unstar(self, message, *people):
        for user in people:
            message.reactions[0].normal.remove(user)
            await self.tell("remove", message, user)
        await self.quiet()

    async def famous(self, content="Hello", stars=3, channel=None, **options):
        message = (channel or self.general).write(self.author, content, **options)
        return await self.star(message, *self.fans[:stars])

    async def delete(self, message):
        message.channel.messages.remove(message)
        await self.event("raw_message_delete", SimpleNamespace(message_id=message.id))
        await self.quiet()

    async def call(self, method, path, body=None, status=200, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/starboard{path}", **options) as response:
            answer = await response.json()
            assert response.status == status, answer
            json.dumps(answer, allow_nan=False)
            return answer

    async def command(self, name, user, *args, channel=None):
        cog = self.bot.get_cog("StarboardCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(user, channel or self.general)
        sent = []

        async def send(content=None, **options):
            sent.append((content, options))

        interaction.followup.send = send
        defer = interaction.response.defer

        async def note(**options):
            interaction.private = options["ephemeral"]
            await defer(**options)

        interaction.response.defer = note
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, *args)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        content, options = sent[-1] if sent else (interaction.last, {})
        return SimpleNamespace(text=content, embed=options.get("embed"), private=getattr(interaction, "private", None))


@pytest.fixture
async def board(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "starboard")
    assert await doppler.registry.load("starboard"), doppler.registry.errors
    part(harness, "service").DELAY = 0.005
    await harness.set(channel_id=harness.board.id)
    await harness.quiet()
    return harness


def part(harness, name):
    return importlib.import_module(type(harness.plugin).__module__.rpartition(".")[0] + f".{name}")


# -------------------------------------------------------------------- emojis

def test_reading_emojis(board):
    emojis = part(board, "emojis")
    own = discord.PartialEmoji(name="pog", id=123456789012345678)
    flag, family = "\U0001f3f3\ufe0f\u200d\U0001f308", "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    for text, result in (
        ("⭐", ["⭐"]), (" ⭐  🌟,❤\ufe0f ", ["⭐", "🌟", "❤\ufe0f"]), ("❤\ufe0f ❤", ["❤\ufe0f"]), ("👍🏽", ["👍🏽"]),
        (flag, [flag]), (family, [family]), ("🇨🇦", ["🇨🇦"]), ("1\ufe0f\u20e3", ["1\ufe0f\u20e3"]),
        ("ℹ\ufe0f", ["ℹ\ufe0f"]), (":pog:", [str(own)]), (str(own), [str(own)]),
    ):
        assert emojis.read_emojis(text, [own]) == result
    for text in ("", " ", "star", "⭐⭐", ":nope:", "1", "!", "ä", "⭐ x", "🇨🇦⭐", "⭐ 🌟 💫 ❤️ 👍 🔥",
                 "<:other:123456789012345679>"):
        with pytest.raises(Exception, match=".") as caught:
            emojis.read_emojis(text, [own])
        assert type(caught.value).__name__ == "StarboardError"


# ------------------------------------------------------------------ counting

async def test_a_popular_message_is_reposted(board):
    message = await board.famous("Hello @everyone", stars=2, attachments=[picture()])
    assert board.shown == []
    await board.star(message, board.fans[2])
    (repost,) = board.shown
    assert repost.content == f"⭐ **3** · <#{board.general.id}>" and repost.button == message.jump_url
    (embed,) = repost.embeds
    assert embed.description == "Hello @everyone" and embed.author.name == "Ann_a"
    assert embed.image.url == "https://cdn.test/cat.png" and embed.timestamp == message.created_at

    await board.star(message, *board.fans[3:6])
    assert len(board.shown) == 1 and repost.content.startswith("🌟 **6**") and repost.edits == 1
    # Without "drop", it stays until nobody stars it.
    await board.unstar(message, *board.fans[:5])
    assert repost.content.startswith("⭐ **1**")
    await board.unstar(message, board.fans[5])
    assert board.shown == [] and await board.store.posts() == []


async def test_many_stars_at_once_make_one_repost(board):
    message = board.general.write(board.author, "Hi")
    for fan in board.fans:
        board.put(message, fan)
    await asyncio.gather(*(board.tell("add", message, fan) for fan in board.fans))
    await board.quiet()
    assert [repost.content[:8] for repost in board.shown] == ["🌟 **6** "]


async def test_who_counts(board):
    message = board.general.write(board.author, "Hi")
    await board.star(message, board.author, board.robot, *board.fans[:2])
    await board.star(message, *board.fans[:2], burst=True)  # The same people once more.
    await board.star(message, *board.fans[:5], emoji="❤️")   # Another emoji.
    assert board.shown == []
    await board.set(emojis="⭐ ❤")
    await board.star(message, board.fans[0], emoji="❤️")
    assert board.shown[0].content.startswith("⭐ **5**")
    await board.set(self_stars=True)
    await board.tell("add", message, board.fans[0])
    await board.quiet()
    assert board.shown[0].content.startswith("🌟 **6**")


async def test_stars_on_the_repost_count_for_the_original(board):
    message = await board.famous()
    repost = board.shown[0]
    await board.star(repost, board.fans[0], board.fans[4])
    assert repost.content.startswith("⭐ **4**") and len(board.shown) == 1
    await board.unstar(message, *board.fans[:3])
    assert repost.content.startswith("⭐ **2**")
    # Anything else in the highlights channel is not reposted there.
    await board.star(board.board.write(board.author, "Chat"), *board.fans[:4])
    assert len(board.shown) == 2


async def test_taking_down_with_too_few_stars(board):
    await board.set(drop=True)
    message = await board.famous()
    await board.unstar(message, board.fans[0])
    assert board.shown == []
    await board.star(message, board.fans[0])
    assert len(board.shown) == 1
    message.reactions.clear()
    await board.tell("clear", message)
    await board.quiet()
    assert board.shown == []


async def test_reactions_without_names_are_counted(board):
    part(board, "service").MAX_VOTERS = 2
    await board.famous(stars=5)
    assert "**5**" in board.shown[0].content


@pytest.mark.parametrize(("setting", "value", "options"), [
    ("max_days", 0, {"age": timedelta(days=31)}), ("threshold", 2, {"stars": 2}),
])
async def test_limits(board, setting, value, options):
    message = await board.famous(**options)
    assert board.shown == []
    await board.set(**{setting: value})
    await board.tell("add", message, board.fans[0])
    await board.quiet()
    assert len(board.shown) == 1


async def test_messages_by_bots_and_notices(board):
    message = board.general.write(board.robot, embeds=[discord.Embed(title="News", description="Text")])
    await board.star(message, *board.fans[:3])
    joined = board.general.write(board.author)
    joined.type = discord.MessageType.new_member
    await board.star(joined, *board.fans[:3])
    assert board.shown == []
    await board.set(bots=True)
    await board.star(message, board.fans[3])
    assert board.shown[0].embeds[0].description == "**News**\nText"


# ---------------------------------------------------------- what may be shown

async def test_private_channels_stay_private(board):
    secret = board.add_channel("staff")
    secret.deny(board.guild.default_role, "view_channel")
    message = await board.famous("Secret", channel=secret)
    assert board.shown == []
    answer = await board.call("POST", "/add", {"link": message.jump_url}, 400)
    assert answer["message"] == "That message cannot be shown: @everyone can see #starboard, but not its channel."

    # With a starboard that only the same people see, it is fine.
    board.board.deny(board.guild.default_role, "view_channel")
    await board.star(message, board.fans[3])
    assert [repost.embeds[0].description for repost in board.shown] == ["Secret"]
    # Until a role sees one of them, but not the other.
    team = board.guild.role("Team")
    secret.deny(team, "view_channel")
    other = await board.famous("Also secret", channel=secret)
    assert all("Also" not in repost.embeds[0].description for repost in board.shown)
    await board.set(private=True)
    await board.star(other, board.fans[3])
    assert "Also secret" in [repost.embeds[0].description for repost in board.shown]


async def test_a_highlight_goes_when_its_channel_becomes_private(board):
    message = await board.famous()
    board.general.deny(board.guild.default_role, "view_channel")
    await board.star(message, board.fans[3])
    assert board.shown == []


async def test_age_restricted_channels(board):
    board.general.nsfw = True
    message = await board.famous()
    assert board.shown == []
    board.board.nsfw = True
    await board.star(message, board.fans[3])
    assert len(board.shown) == 1


async def test_threads(board):
    private, archived = Thread(board.general, "psst", private=True), Thread(board.general, "old")
    board.guild.all_threads = {thread.id: thread for thread in (private, archived)}
    archived.archived = True
    private.archived = False
    await board.famous("Private", channel=private)
    assert board.shown == []
    await board.famous("Archived", channel=archived)
    assert [repost.embeds[0].description for repost in board.shown] == ["Archived"]
    await board.set(ignored=json.dumps([board.general.id]))
    await board.famous("Ignored with its channel", channel=archived)
    assert len(board.shown) == 1


async def test_ignored_channels_and_hidden_members(board):
    role = board.guild.role("Shy")
    await board.set(hidden_role_id=role.id)
    message = await board.famous()
    assert len(board.shown) == 1
    board.author.roles.append(role)
    await board.star(message, board.fans[3])
    assert board.shown == []
    await board.call("POST", "/add", {"link": message.jump_url}, 400)
    board.author.roles.clear()
    await board.call("PUT", "/channels", {"channels": [str(board.general.id)]})
    await board.star(message, board.fans[4])
    assert board.shown == []
    assert (await board.call("GET", "/channels"))["left_out"] == [{"name": "general", "reason": "it is ignored"}]


# ----------------------------------------------------------------- rendering

async def test_what_a_repost_shows(board):
    render = part(board, "messages")
    message = board.general.write(board.author, "x" * 3900, attachments=[
        *(picture(f"{n}.png") for n in range(6)), picture("SPOILER_x.png", spoiler=True),
        picture("a[b].mp4", "video/mp4"),
    ])
    message.type = discord.MessageType.reply
    message.reference = SimpleNamespace(jump_url="https://d.test/1", resolved=SimpleNamespace(
        author=SimpleNamespace(display_name="[Kim](https://evil.test)"), content="private words"))
    embeds = render.embeds(message, 12, 3)
    main = embeds[0]
    assert [embed.image.url[-5:] for embed in embeds] == ["0.png", "1.png", "2.png", "3.png"]
    assert len({embed.url for embed in embeds}) == 1 and main.colour.value == 0xFF9500
    assert sum(map(len, embeds)) < 6000 and "private words" not in main.description
    assert "](https://evil" not in main.description and "[x.png](https://cdn.test/SPOILER_x.png) (spoiler)" in \
        main.description and "a\\[b\\].mp4" in main.description
    assert render.header(12, "⭐", 3, 5) == "💫 **12** · <#5>" and render.header(12, "❤️", 3, 5) == "❤️ **12** · <#5>"


async def test_forwards_stickers_polls_and_links(board):
    render = part(board, "messages")
    message = board.general.write(board.author)
    message.message_snapshots = [SimpleNamespace(content="Copied", embeds=[], attachments=[picture()], stickers=[])]
    (embed,) = render.embeds(message, 3, 3)
    assert embed.description == "-# ↪️ Forwarded\nCopied" and embed.image.url
    assert render.excerpt(message) == "Copied"

    sticker = SimpleNamespace(format=discord.StickerFormatType.png, url="https://cdn.test/s.png")
    message = board.general.write(board.author)
    message.stickers = [sticker]
    assert render.embeds(message, 3, 3)[0].image.url == sticker.url and render.excerpt(message) == "Sticker"
    message.stickers, message.poll = [], SimpleNamespace(question="Tea?")
    assert render.embeds(message, 3, 3)[0].description == "📊 **Tea?**" and render.excerpt(message) == "Tea?"

    gif = discord.Embed.from_dict({"type": "gifv", "thumbnail": {"url": "https://cdn.test/g.gif"}})
    assert render.embeds(board.general.write(board.author, "gif", embeds=[gif]), 3, 3)[0].image.url.endswith("g.gif")
    assert render.excerpt(board.general.write(board.author, attachments=[picture("a.pdf", None)])) == "📎 a.pdf"


# ------------------------------------------------------- edits and deletions

async def test_edits_and_deletions(board):
    message = await board.famous("Old")
    message.content = "New"
    await board.event("raw_message_edit", SimpleNamespace(message_id=message.id))
    await board.quiet()
    assert board.shown[0].embeds[0].description == "New" and (await board.store.posts())[0].excerpt == "New"
    await board.delete(message)
    assert board.shown == [] and await board.store.posts() == []


async def test_keeping_deleted_messages(board):
    await board.set(keep_deleted=True)
    message = await board.famous()
    await board.delete(message)
    await board.star(board.shown[0], board.fans[4])
    assert len(board.shown) == 1


async def test_many_messages_deleted_at_once(board):
    messages = [await board.famous(str(n)) for n in range(3)]
    await board.event("raw_bulk_message_delete", SimpleNamespace(message_ids={m.id for m in messages[:2]}))
    assert [repost.embeds[0].description for repost in board.shown] == ["2"]


async def test_what_staff_delete_stays_away(board):
    message = await board.famous()
    await board.delete(board.shown[0])
    await board.star(message, board.fans[3])
    assert board.shown == []
    (entry,) = (await board.call("GET", "/overview"))["blocked"]
    assert entry["id"] == str(message.id) and entry["name"] == "Ann_a"
    await board.call("POST", "/allow", {"id": entry["id"]})
    await board.quiet()
    assert len(board.shown) == 1
    assert (await board.call("GET", "/overview"))["blocked"] == []


async def test_a_deleted_highlights_channel_is_replaced(board):
    message = await board.famous()
    board.guild.channels.remove(board.board)
    board.board = board.add_channel("new-board")
    await board.set(channel_id=board.board.id)
    await board.star(message, board.fans[3])
    assert len(board.shown) == 1


# ------------------------------------------------------------- catching up

async def reload(board):
    assert await board.doppler.registry.unload("starboard")
    assert await board.doppler.registry.load("starboard"), board.doppler.registry.errors
    part(board, "service").DELAY = 0.005


async def test_catching_up(board):
    kept, lost, dropped = [await board.famous(name) for name in ("kept", "lost", "dropped")]
    await board.doppler.registry.unload("starboard")
    board.put(kept, board.fans[3])
    board.general.messages.remove(lost)
    board.shown.pop()               # Staff deleted the repost of "dropped".
    missed = board.general.write(board.author, "missed")
    board.put(missed, *board.fans[:3])
    board.put(board.general.write(board.author, "few"), board.fans[0])
    board.put(board.general.write(board.author, "old", age=timedelta(days=3)), *board.fans[:3])
    assert await board.doppler.registry.load("starboard")
    part(board, "service").DELAY = 0.005
    await asyncio.sleep(1.6)        # The first messages were lined up with the normal delay.
    await board.quiet()
    assert [repost.embeds[0].description for repost in board.shown] == ["kept", "missed"]
    assert "**4**" in board.shown[0].content and (await board.store.blocked(dropped.id))


async def test_nothing_old_is_posted_on_the_first_start(doppler, http):
    harness = Harness(doppler, http)
    harness.put(harness.general.write(harness.author, "old"), *harness.fans[:5])
    doppler.install(ROOT / "starboard")
    doppler.bot.online.clear()
    assert await doppler.registry.load("starboard")
    await harness.set(channel_id=harness.board.id)
    doppler.bot.online.set()
    await harness.quiet()
    await harness.event("ready")
    await harness.quiet()
    assert await harness.store.alive() > time.time() - 60


async def test_the_moment_is_not_saved_while_disconnected(board):
    await board.store.save_alive(5)
    await board.event("disconnect")
    await board.service._heartbeat()
    assert await board.store.alive() == 5
    await board.event("resumed")
    await board.service._heartbeat()
    assert await board.store.alive() > 5


async def test_finding_earlier_messages(board):
    for n, age in enumerate((50, 20, 200)):
        board.put(board.general.write(board.author, str(n), age=timedelta(days=age)), *board.fans[:3])
    closed = board.add_channel("closed")
    closed.broken = fakes.forbidden()
    answer = await board.call("POST", "/scan", {"days": 90})
    assert answer["running"]
    await board.call("POST", "/scan", {"days": 90}, 409)
    await board.quiet()
    # The oldest first, and the age limit for new stars does not matter.
    assert [repost.embeds[0].description for repost in board.shown] == ["0", "1"]
    scan = (await board.call("GET", "/overview"))["scan"]
    assert scan == {"running": False, "done": 2, "total": 2, "found": 2, "posted": 2, "left": 0}
    for bad in (0, 366, True, "5", None, 1.5):
        await board.call("POST", "/scan", {"days": bad}, 400)


# --------------------------------------------------------------------- errors

async def test_missing_permissions_are_named(board):
    board.board.send_error = fakes.forbidden()
    message = await board.famous()
    (problem,) = (await board.call("GET", "/overview"))["problems"]
    assert problem == "Discord did not let the bot post in #starboard. Check its permissions there."
    await board.call("POST", "/add", {"link": message.jump_url}, 502)
    board.board.send_error = None
    await board.star(message, board.fans[3])
    assert len(board.shown) == 1 and (await board.call("GET", "/overview"))["problems"] == []
    board.board.deny(board.guild.me, "embed_links", "send_messages")
    assert (await board.call("GET", "/overview"))["problems"] == [
        "The bot is missing Send Messages, Embed Links in #starboard."]


async def test_problems_with_the_settings(board):
    await board.set(emojis="star")
    assert "⭐ counts" in (await board.call("GET", "/overview"))["problems"][0]
    await board.famous()
    assert len(board.shown) == 1
    await board.set(channel_id=board.guild.category("Chat").id)
    assert "no longer exists" in (await board.call("GET", "/overview"))["problems"][0]
    await board.set(channel_id=0)
    assert "Choose the highlights channel" in (await board.call("GET", "/overview"))["problems"][0]
    await board.set(ignored="nonsense", threshold=-4)
    await board.call("GET", "/channels")


# ---------------------------------------------------------- staff and the page

async def test_adding_and_taking_down(board):
    message = board.general.write(board.author, "Nice", age=timedelta(days=90))
    assert await board.call("POST", "/add", {"link": f" {message.jump_url} "}) == {"new": True}
    assert board.shown[0].content.startswith("⭐ **0**")
    # It needs no stars, now or later.
    await board.star(message, board.fans[0])
    await board.unstar(message, board.fans[0])
    assert board.shown[0].content.startswith("⭐ **0**")
    (post,) = (await board.call("GET", "/posts"))["posts"]
    assert post["chosen"] is True and post["id"] == str(message.id) and post["channel"] == "general"
    await board.call("POST", "/add", {"link": board.shown[0].jump_url}, 400)
    await board.call("POST", "/remove", {"id": post["id"]})
    await board.star(message, *board.fans)
    assert board.shown == []
    await board.call("POST", "/remove", {"id": post["id"]}, 404)
    assert await board.call("POST", "/add", {"link": message.jump_url}) == {"new": True}
    assert (await board.call("GET", "/overview"))["blocked"] == []


async def test_bad_requests(board):
    here = f"https://discord.com/channels/{board.guild.id}/{board.general.id}"
    for link in (None, 5, "", "hello", f"{here}/", "https://evil.test/channels/1/2/3",
                 f"https://discord.com/channels/{board.author.id}/{board.general.id}/{board.author.id}"):
        await board.call("POST", "/add", {"link": link}, 400)
    for link in (f"{here}/{board.author.id}", f"{here}/{'9' * 20}"):
        await board.call("POST", "/add", {"link": link}, 404)
    for bad in (None, 5, "", "x", "-1", "0", "9" * 30, "²", True):
        await board.call("POST", "/remove", {"id": bad}, 400)
        await board.call("POST", "/allow", {"id": bad}, 400)
    for query in ("?sort=x", "?offset=-1", "?offset=x", "?offset=99999999999"):
        await board.call("GET", f"/posts{query}", status=400)
    for channels in (None, "x", [1], ["5"], [None]):
        await board.call("PUT", "/channels", {"channels": channels}, 400)
    for data in (b"{", b"[]", b"[" * 60000):
        await board.call("POST", "/add", status=400, data=data)
    await board.call("POST", "/add", status=413, data=b" " * 70000)


async def test_lists(board):
    for n in range(27):
        await board.famous(str(n), stars=4 if n == 3 else 3)
    first = await board.call("GET", "/posts")
    rest = await board.call("GET", "/posts?sort=new&offset=25")
    assert first["total"] == 27 and [post["excerpt"] for post in first["posts"][:2] + rest["posts"]] == \
        ["26", "25", "1", "0"]
    assert (await board.call("GET", "/posts?sort=top"))["posts"][0]["excerpt"] == "3"
    overview = await board.call("GET", "/overview")
    assert overview["members"] == [{"rank": 1, "name": "Ann_a", "stars": 82, "posts": 27}]
    assert (overview["total"], overview["stars"], overview["authors"]) == (27, 82, 1)


async def test_settings(board):
    fields = {field["key"]: field for field in (await board.call("GET", "/settings"))["fields"]}
    assert "ignored" not in fields and fields["channel_id"]["value"] == str(board.board.id)
    saved = await board.call("PUT", "/settings", {"values": {"emojis": "🌟,❤️", "threshold": 5}})
    assert {field["key"]: field["value"] for field in saved["fields"]}["emojis"] == "🌟 ❤️"
    for values in ({"emojis": "star"}, {"emojis": 5}, {"threshold": 0}, {"ignored": "[]"}, None):
        await board.call("PUT", "/settings", {"values": values}, 400)


async def test_not_connected(board):
    board.bot.online.clear()
    assert await board.call("GET", "/overview") == {"connected": False}
    assert (await board.call("GET", "/channels"))["connected"] is False
    await board.call("GET", "/posts", status=503)
    await board.call("POST", "/scan", {"days": 5}, 503)


# ----------------------------------------------------------------- commands

async def test_member_commands(board):
    assert (await board.command("starboard random", board.author)).text == "No message has enough stars yet."
    assert "No message" in (await board.command("starboard top", board.author)).embed.description
    await board.famous("Look [here](https://evil.test)", stars=5)
    top = await board.command("starboard top", board.author)
    assert not top.private and "**5**" in top.embed.fields[0].value
    assert "\\[here\\](https:/\u200b/" in top.embed.fields[0].value
    assert top.embed.fields[1].value == "**1.** Ann\\_a: 5 stars"
    assert board.shown[0].jump_url in (await board.command("starboard random", board.author)).embed.description

    # Nobody learns about highlights that they cannot see.
    board.board.deny(board.guild.default_role, "view_channel")
    assert (await board.command("starboard top", board.author)).private
    board.board.deny(board.author, "view_channel")
    assert (await board.command("starboard random", board.author)).text == "No message has enough stars yet."


async def test_staff_commands(board):
    message = board.general.write(board.author, "Hi")
    refused = await board.command("starboard-admin add", board.author, message.jump_url)
    assert "Manage Server" in refused.text and board.shown == []
    board.general.deny(board.staff, "view_channel")
    assert "cannot see" in (await board.command("starboard-admin add", board.staff, message.jump_url)).text
    board.general.denied.clear()
    assert "is on the starboard" in (await board.command("starboard-admin add", board.staff, message.jump_url)).text
    assert "already" in (await board.command("starboard-admin add", board.staff, message.jump_url)).text
    assert "off the" in (await board.command("starboard-admin remove", board.staff, board.shown[0].jump_url)).text
    assert board.shown == []
    category = board.guild.category("Chat")
    board.general.category_id = category.id
    assert "do not get" in (await board.command("starboard-admin ignore", board.staff, category)).text
    assert "still" in (await board.command("starboard-admin ignore", board.staff, board.general, False)).text
    assert "can get" in (await board.command("starboard-admin ignore", board.staff, category, False)).text


# ---------------------------------------------------- loading and the database

async def test_reloading_and_an_untrusted_source(board):
    message = await board.famous()
    board.doppler.set_trusted(False)
    await reload(board)
    (entry,) = await board.doppler.registry.describe()
    assert "channel_id" in [field["key"] for field in entry["settings_schema"]]
    await board.call("GET", "/overview", status=404)
    await asyncio.sleep(1.6)
    await board.star(message, board.fans[3])
    assert "**4**" in board.shown[0].content and len(board.shown) == 1


async def test_stopping_waits_for_a_repost(board):
    message = board.general.write(board.author, "Hi")
    board.put(message, *board.fans[:3])
    send, reached = type(board.board).send, asyncio.Event()

    async def slow(*args, **options):
        reached.set()
        await asyncio.sleep(0.05)
        return await send(board.board, *args, **options)

    board.board.__dict__["send"] = slow
    await board.tell("add", message, board.fans[0])
    await reached.wait()
    store = board.store
    saved = []
    original = store.save_post

    async def save(post):
        await original(post)
        saved.append(post)

    store.save_post = save
    await board.doppler.registry.unload("starboard")
    assert len(saved) == len(board.shown) == 1


async def test_a_newer_database_is_refused(board):
    await board.doppler.registry.unload("starboard")
    (path,) = board.doppler.savedata.rglob("*.db")
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 99")
    db.close()
    assert not await board.doppler.registry.load("starboard")
    assert board.bot.get_cog("StarboardCog") is None
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 1")
    db.close()
    assert await board.doppler.registry.load("starboard")
