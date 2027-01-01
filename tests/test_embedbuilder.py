"""Advanced Embed Builder: checking messages, posting and changing them, buttons, import, commands and endpoints."""

import asyncio
import base64
import importlib
import json
import os
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT
from discord.http import handle_message_parameters

from dopplerbot.plugins import endpoints

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


def sent(options):
    """What discord.py would send, worked out by discord.py."""
    options = {key: value for key, value in options.items()
               if key not in ("silent", "wait", "thread", "thread_name", "applied_tags")}
    with handle_message_parameters(**options) as parameters:
        if parameters.multipart:
            return json.loads(parameters.multipart[0]["value"])
        return parameters.payload


class Post:
    """A message in Discord."""

    def __init__(self, channel, payload, author, webhook_id=None):
        self.id, self.channel, self.author, self.webhook_id = fakes.next_id(), channel, author, webhook_id
        self.payload, self.pinned, self.published = payload, False, False
        self.type, self.attachments, self.silent, self.options = discord.MessageType.default, [], False, {}
        self.edits = 0

    content = property(lambda self: self.payload.get("content") or "")
    embeds = property(lambda self: [discord.Embed.from_dict({"type": "rich", **one}) for one in self.payload["embeds"]]
                      if self.payload.get("embeds") else [])
    flags = property(lambda self: discord.MessageFlags._from_value(self.payload.get("flags", 0)))
    components = property(lambda self: [SimpleNamespace(to_dict=lambda one=one: one)
                                        for one in self.payload.get("components", [])])

    def buttons(self):
        found = []

        def visit(one):
            if isinstance(one, dict):
                found.extend([one] if "custom_id" in one else [])
                list(map(visit, one.values()))
            elif isinstance(one, list):
                list(map(visit, one))
        visit(self.payload.get("components", []))
        return found

    async def pin(self):
        self.pinned = True

    async def publish(self):
        self.published = True


class Board:
    """Posting, in any kind of channel."""

    def begin(self):
        self.messages, self.hooks, self.fail = [], [], None

    def put(self, options, author, webhook_id=None):
        if self.fail:
            raise self.fail
        view = options.get("view")
        assert view is None or view.is_finished(), "discord.py would answer the buttons itself"
        post = Post(self, sent(options), author, webhook_id)
        post.silent, post.options = options.get("silent"), options
        self.messages.append(post)
        return post

    def find(self, message_id):
        if found := next((one for one in self.messages if one.id == message_id), None):
            return found
        raise fakes.not_found()

    async def change(self, message_id, options):
        await asyncio.sleep(0)
        if self.fail:
            raise self.fail
        post = self.find(message_id)
        post.payload, post.edits = sent(options), post.edits + 1

    async def send(self, **options):
        await asyncio.sleep(0)
        return self.put(options, self.guild.me)

    async def fetch_message(self, message_id):
        return self.find(message_id)

    def get_partial_message(self, message_id):
        async def edit(**options):
            await self.change(message_id, options)

        async def delete():
            self.messages.remove(self.find(message_id))
        return SimpleNamespace(edit=edit, delete=delete)

    async def webhooks(self):
        return list(self.hooks)

    async def create_webhook(self, *, name, reason):
        self.hooks.append(Hook(self, name))
        return self.hooks[-1]


class Hook:
    def __init__(self, channel, name, user=None):
        self.channel, self.name, self.id, self.token = channel, name, fakes.next_id(), "secret"
        self.user = user or channel.guild.me

    async def send(self, **options):
        author = SimpleNamespace(id=self.id, display_name=options["username"])
        return options.get("thread", self.channel).put(options, author, self.id)

    async def edit_message(self, message_id, thread=None, **options):
        await (thread or self.channel).change(message_id, options)

    async def delete_message(self, message_id, thread=None):
        where = thread or self.channel
        where.messages.remove(where.find(message_id))


class Channel(Board, fakes.TextChannel):
    def __init__(self, guild, name):
        super().__init__(guild, name)
        self.begin()
        self.news = False

    def is_news(self):
        return self.news


class Thread(Board, fakes.Thread):
    def __init__(self, parent, name):
        super().__init__(parent, name, discord.ChannelType.public_thread, True)
        self.begin()


class Forum(Board, discord.ForumChannel):
    def __init__(self, guild, name):
        self.guild, self.id, self.name, self.category_id = guild, fakes.next_id(), name, None
        self.begin()
        self._flags = 0
        self.tag = discord.ForumTag(name="News")
        self.tag.id = fakes.next_id()
        self._available_tags = {self.tag.id: self.tag}

    def permissions_for(self, who):
        return discord.Permissions.all()

    async def create_thread(self, *, name, applied_tags, **options):
        thread = Thread(self, name)
        self.guild.all_threads[thread.id] = thread
        post = thread.put(options, self.guild.me)
        post.id, post.tags = thread.id, applied_tags
        return thread, post


class Person(fakes.Member):
    async def remove_roles(self, *roles, reason):
        self.roles = [role for role in self.roles if role not in roles]

    async def add_roles(self, *roles, reason):
        await asyncio.sleep(0)
        self.roles += [role for role in roles if role not in self.roles]

    display_avatar = SimpleNamespace(url="https://cdn.discordapp.com/avatars/1/a.png")


class Press:
    """A press on a button or a choice in a menu. `shown` is every private message, `page` the one replaced."""

    def __init__(self, user, post, custom_id, values=(), private=False):
        self.type, self.user, self.guild = discord.InteractionType.component, user, user.guild
        self.data = {"custom_id": custom_id, "values": list(values)}
        flags = post.flags
        flags.ephemeral = private
        self.message = SimpleNamespace(flags=flags)
        self.shown, self.page, self.deferred = [], None, None
        self.response = SimpleNamespace(is_done=lambda: self.deferred is not None, defer=self._defer)
        self.followup = SimpleNamespace(send=self._send)

    async def _defer(self, **options):
        self.deferred = options

    async def _send(self, content=None, *, ephemeral, **options):
        assert ephemeral
        view = options.get("view")
        assert view is None or view.is_finished()
        assert options["allowed_mentions"].to_dict()["parse"] == []
        self.shown.append(sent({"content": content, **options}))

    async def edit_original_response(self, **options):
        self.page = sent(options)

    @property
    def text(self):
        return "\n".join(one["content"] for one in self.shown if one.get("content"))


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        guild = self.guild
        guild.name, guild.member_count, guild.premium_subscription_count = "The {members} Tavern", 1284, 7
        guild.icon, guild.emojis, guild._members, guild.threads = None, [], {}, []
        guild.fetch_member = self.fetch_member
        guild.me.display_avatar = Person.display_avatar
        guild.me.roles = [guild.role("Doppler", position=5)]
        guild.me.guild_permissions = discord.Permissions(manage_roles=True)
        self.news, self.chat = Channel(guild, "news"), Channel(guild, "chat")
        guild.channels += [self.news, self.chat]
        self.role, self.other = guild.role("Gamers"), guild.role("Artists")
        self.staff, self.member = Person(guild, "Alex", manage_guild=True), Person(guild, "R_b_n")
        guild.members += [self.staff, self.member]

    async def fetch_member(self, user_id):
        return self.guild.get_member(user_id)

    plugin = property(lambda self: self.doppler.registry.loaded["embedbuilder"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)

    def module(self, name):
        return importlib.import_module(type(self.plugin).__module__.rpartition(".")[0] + "." + name)

    async def load(self):
        assert await self.doppler.registry.load("embedbuilder"), self.doppler.registry.errors
        return self

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/embedbuilder{path}", **options) as response:
            return response.status, await response.json()

    async def ok(self, method, path, body=None):
        status, answer = await self.call(method, path, body)
        assert status == 200, answer
        return answer

    async def refused(self, method, path, body=None, status=400):
        got, answer = await self.call(method, path, body)
        assert got == status, answer
        return answer["message"]

    async def save(self, message, before=None, **more):
        body = {"message": {"name": "Hello", **message}, **more}
        if before:
            body |= {"id": before["id"], "revision": before["revision"]}
        return (await self.ok("POST", "/messages/save", body))["message"]

    async def post(self, saved, channel=None, **options):
        return await self.ok("POST", "/messages/post",
                             {"id": saved["id"], "channel_id": str((channel or self.news).id), **options})

    async def press(self, post, user=None, button=0, values=(), private=False):
        interaction = Press(user or self.member, post, post.buttons()[button]["custom_id"], values, private)
        for listener in self.bot.extra_events["on_interaction"]:
            await listener(interaction)
        return interaction

    async def event(self, name, *arguments):
        for listener in self.bot.extra_events[f"on_{name}"]:
            await listener(*arguments)

    async def command(self, called, user=None, channel=None, **arguments):
        cog = self.bot.get_cog("BuilderCog")
        interaction = fakes.Interaction(user or self.staff, channel or self.news)
        command = {command.name: command for command in cog.walk_app_commands()}[called]
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction


@pytest.fixture
async def builder(doppler, http):
    doppler.install(ROOT / "embedbuilder")
    return await Harness(doppler, http).load()


def embed(**values):
    return {"embeds": [{"title": "Title", **values}]}


def press(label="Press", **values):
    return {"kind": "press", "label": label, **values}


def row(*buttons):
    return {"type": "buttons", "buttons": list(buttons)}


CARDS = {"layout": "cards", "blocks": [
    {"type": "text", "text": "# Above"},
    {"type": "group", "colour": "#FF0000", "blocks": [
        {"type": "section", "text": "Beside", "picture": "https://example.com/a.png", "alt": "A cat"},
        {"type": "line", "large": True}, {"type": "gallery", "pictures": [{"url": "https://example.com/b.png"}]},
        row(press(answer="Hi {user}, {user_name}")),
    ]},
]}


# ------------------------------------------------------------------- checking

@pytest.mark.parametrize("message, problem", [
    ({}, "empty"),
    ({"content": "x" * 2001}, "2000"),
    ({"content": 5}, "text"),
    ({"content": "\ud800"}, "cannot be saved"),
    ({"embeds": [{}]}, "Embed 1 is empty"),
    ({"embeds": [{"title": "x"}] * 11}, "10"),
    ({"embeds": [{"description": "x" * 4000}] * 2}, "6000"),
    (embed(colour="red"), "colour"),
    (embed(image="javascript:alert(1)"), "https"),
    (embed(image="upload:../../secrets.png"), "https"),
    (embed(fields=[{"name": "x", "value": ""}]), "field"),
    (embed(fields=[{"name": "x", "value": "y", "inline": 1}]), "true or false"),
    (embed(timestamp="2027-01-01"), "date"),
    (embed(timestamp=5), "date"),
    ({"content": "x", "rows": [row()]}, "empty row"),
    ({"content": "x", "rows": [row(*[press()] * 6)]}, "5"),
    ({"content": "x", "rows": [row({"kind": "press"})]}, "text or an emoji"),
    ({"content": "x", "rows": [row(press(emoji="smile"))]}, "not an emoji"),
    ({"content": "x", "rows": [row({"kind": "link", "label": "x"})]}, "leads"),
    ({"content": "x", "rows": [row(press(give=["1"], take=["1"]))]}, "two different"),
    ({"content": "x", "rows": [row(press(give=[1]))]}, "ID"),
    ({"content": "x", "rows": [{"type": "menu", "options": []}]}, "empty menu"),
    ({"content": "x", "rows": [{"type": "text", "text": "x"}]}, "buttons or a menu"),
    ({"content": "x", "sender": {"name": "Discord Team"}}, "Discord"),
    ({"content": "x", "ping": {"everyone": "yes"}}, "true or false"),
    ({"layout": "nope"}, "layout"),
    ({"layout": "cards", "blocks": []}, "empty"),
    ({"layout": "cards", "blocks": [{"type": "text", "text": "x" * 2001}] * 2}, "4000"),
    ({"layout": "cards", "blocks": [{"type": "line"}] * 41}, "40"),
    ({"layout": "cards", "blocks": [{"type": "section", "text": "x", "picture": "{server_icon}"}] * 14}, "42"),
    ({"layout": "cards", "blocks": [{"type": "group", "blocks": [{"type": "group", "blocks": []}]}]}, "cannot hold"),
    ({"layout": "cards", "blocks": ["x"]}, "JSON object"),
])
async def test_wrong_messages_are_explained(builder, message, problem):
    body = json.dumps({"message": {"name": "x", **message}})
    status, answer = await builder.call("POST", "/messages/save", data=body)
    assert status == 400 and problem in answer["message"], answer
    assert await builder.store.all() == []


async def test_bad_requests(builder):
    for path in ("/messages/save", "/messages/delete", "/messages/post", "/messages/update", "/posts/delete", "/import",
                 "/pictures"):
        for body in (b"{", b"[]", b"{}"):
            assert (await builder.call("POST", path, data=body))[0] == 400, path
    saved = await builder.save({"content": "x"})
    for channel in (5, "x", "", None, "9" * 20):
        await builder.refused("POST", "/messages/post", {"id": saved["id"], "channel_id": channel})
    for bad in ({"silent": 1}, {"pin": "x"}):
        await builder.refused("POST", "/messages/post", {"id": saved["id"], "channel_id": str(builder.news.id), **bad})
    await builder.refused("POST", "/messages/delete", {"id": saved["id"], "posts": None})
    await builder.refused("GET", "/message?id=99", status=404)
    await builder.refused("GET", "/message?id=x")
    await builder.refused("POST", "/messages/post", {"id": saved["id"], "channel_id": "123"}, 404)


# ------------------------------------------------------------ saving and posting

async def test_embed_arrives_complete(builder):
    saved = await builder.save({
        "content": "Hello {server}, {members} members, {boosts} {roles} {channels}",
        "embeds": [{"title": "T", "url": "https://example.com", "description": "<@&5> {today}", "colour": "#FF0000",
                    "author": "A", "author_url": "https://example.com/a", "footer": "{today}", "timestamp": "now",
                    "thumbnail": "https://example.com/t.png", "image": "{server_icon}",
                    "fields": [{"name": "N", "value": f"{{count:{builder.role.id}}}", "inline": True}]}],
    })
    await builder.post(saved, silent=True, pin=True)
    (post,) = builder.news.messages
    assert post.content == "Hello The {members} Tavern, 1,284 members, 7 3 2"
    (sent_embed,) = post.payload["embeds"]
    assert sent_embed["color"] == 0xFF0000 and sent_embed["fields"] == [{"name": "N", "value": "0", "inline": True}]
    assert sent_embed["description"].startswith("<@&5> <t:") and "20" in sent_embed["footer"]["text"]
    assert "image" not in sent_embed       # The server has no icon.
    assert post.silent and post.pinned and not post.published
    assert post.payload["allowed_mentions"]["parse"] == []


async def test_cards_arrive_complete(builder):
    await builder.post(await builder.save({**CARDS, "ping": {"roles": True}}))
    (post,) = builder.news.messages
    assert post.flags.components_v2 and "content" not in post.payload and "embeds" not in post.payload
    above, group = post.payload["components"]
    assert above == {"type": 10, "content": "# Above"}
    assert group["type"] == 17 and group["accent_color"] == 0xFF0000
    assert [one["type"] for one in group["components"]] == [9, 14, 12, 1]
    assert group["components"][0]["accessory"]["media"]["url"] == "https://example.com/a.png"
    assert post.payload["allowed_mentions"]["parse"] == ["roles"]


async def test_saving_keeps_versions_and_notices_other_changes(builder):
    first = await builder.save({"content": "One"})
    second = await builder.save({"content": "Two"}, first)
    assert second["revision"] == 2 and [one["revision"] for one in second["versions"]] == [2, 1]
    assert (await builder.save({"content": "Two"}, second))["revision"] == 2     # Nothing was different.
    assert (await builder.ok("GET", f"/version?id={first['id']}&revision=1"))["spec"]["content"] == "One"
    body = {"id": first["id"], "revision": 1, "message": {"name": "Hello", "content": "Three"}}
    assert "Somebody else" in await builder.refused("POST", "/messages/save", body, 409)
    same_name = {"message": {"name": "hello", "content": "x"}}
    assert "already" in await builder.refused("POST", "/messages/save", same_name, 409)
    for number in range(30):
        second = await builder.save({"content": f"Version {number}"}, second)
    assert len(second["versions"]) == 25
    await builder.refused("GET", f"/version?id={first['id']}&revision=1", status=404)


async def test_updating_copies(builder):
    saved = await builder.save({"content": "Old", "ping": {"everyone": True}})
    await builder.post(saved)
    await builder.post(saved, builder.chat)
    saved = await builder.save({"content": "New", **embed(), "ping": {"everyone": True}}, saved)
    assert [copy["outdated"] for copy in saved["posts"]] == [True, True]
    assert builder.news.messages[0].content == "Old"
    assert await builder.ok("POST", "/messages/update", {"id": saved["id"]}) == {"changed": 2, "failed": [], "left": 0}
    for channel in (builder.news, builder.chat):
        (post,) = channel.messages
        assert post.content == "New" and post.payload["embeds"]
        assert post.payload["allowed_mentions"]["parse"] == []       # A change never notifies.

    # One was deleted in Discord without the bot noticing, and the other is out of reach.
    builder.news.messages.clear()
    builder.chat.fail = fakes.forbidden()
    result = await builder.ok("POST", "/messages/update", {"id": saved["id"]})
    assert result["changed"] == 0 and len(result["failed"]) == 2
    (copy,) = (await builder.ok("GET", f"/message?id={saved['id']}"))["posts"]
    assert "does not let the bot" in copy["problem"]
    assert (await builder.ok("GET", "/overview"))["messages"][0]["trouble"]
    builder.chat.fail = None
    assert (await builder.ok("POST", "/messages/update", {"id": saved["id"]}))["changed"] == 1
    assert (await builder.ok("POST", "/posts/delete", {"id": copy["id"]}))["posts"] == []
    assert builder.chat.messages == []


async def test_embeds_can_become_cards_but_not_the_other_way(builder):
    saved = await builder.save({"content": "Old", **embed()})
    await builder.post(saved)
    saved = await builder.save(CARDS, saved)
    assert (await builder.ok("POST", "/messages/update", {"id": saved["id"]}))["changed"] == 1
    payload = builder.news.messages[0].payload
    assert payload["content"] is None and payload["embeds"] == [] and len(payload["components"]) == 2
    saved = await builder.save({"content": "Back"}, saved)
    result = await builder.ok("POST", "/messages/update", {"id": saved["id"]})
    assert result["changed"] == 0 and "posted as cards" in result["failed"][0]


async def test_deleting(builder):
    saved = await builder.save({"content": "x"})
    await builder.post(saved)
    await builder.ok("POST", "/messages/delete", {"id": saved["id"], "posts": False})
    assert len(builder.news.messages) == 1 and await builder.store.posts() == []
    saved = await builder.save({"content": "x"})
    await builder.post(saved, builder.chat)
    await builder.ok("POST", "/messages/delete", {"id": saved["id"], "posts": True})
    assert builder.chat.messages == [] and await builder.store.specs() == []


async def test_what_is_deleted_in_discord_is_forgotten(builder):
    saved = await builder.save({"content": "x"})
    for channel in (builder.news, builder.news, builder.chat):
        await builder.post(saved, channel)
    first, second = builder.news.messages
    await builder.event("raw_message_delete", SimpleNamespace(message_id=first.id))
    await builder.event("raw_bulk_message_delete", SimpleNamespace(message_ids={second.id}))
    assert len(await builder.store.posts()) == 1
    await builder.event("guild_channel_delete", builder.chat)
    assert await builder.store.posts() == []


async def test_problems_while_posting(builder):
    saved = await builder.save({"content": "x"})
    body = {"id": saved["id"], "channel_id": str(builder.news.id)}
    builder.news.deny(builder.guild.me, "send_messages", "embed_links")
    assert "Send Messages, Embed Links in #news" in await builder.refused("POST", "/messages/post", body, 403)
    builder.news.denied.clear()
    builder.news.fail = fakes.http_error(discord.HTTPException, 400, 50035)
    assert "did not accept" in await builder.refused("POST", "/messages/post", body, 502)
    builder.news.fail = OSError()
    assert "could not be reached" in await builder.refused("POST", "/messages/post", body, 502)
    assert await builder.store.posts() == []
    builder.bot.online.clear()
    await builder.refused("POST", "/messages/post", body, 503)
    await builder.refused("GET", "/options", status=503)
    assert (await builder.ok("GET", "/overview"))["connected"] is False
    assert (await builder.ok("GET", f"/message?id={saved['id']}"))["spec"]["content"] == "x"
    builder.bot.online.set()


async def test_announcements_are_published(builder):
    builder.news.news = True
    saved = await builder.save({"content": "x"})
    await builder.post(saved, publish=True)
    await builder.post(saved, builder.chat, publish=True)
    assert builder.news.messages[0].published and not builder.chat.messages[0].published


async def test_threads_and_forums(builder):
    thread, forum = Thread(builder.news, "side talk"), Forum(builder.guild, "ideas")
    builder.guild.all_threads[thread.id] = thread
    builder.guild.channels.append(forum)
    builder.guild.threads = [thread]
    shown = {one["name"]: one for one in (await builder.ok("GET", "/options"))["channels"]}
    assert shown["ideas"]["forum"] and shown["ideas"]["tags"][0]["name"] == "News" and "side talk" in shown
    saved = await builder.save({"content": "x"})
    await builder.post(saved, thread)
    await builder.post(saved, forum, title="A post", tags=[str(forum.tag.id)])
    posted = (await builder.store.posts())[1]
    room = builder.guild.all_threads[posted["channel_id"]]
    assert room.name == "A post" and room.messages[0].tags == [forum.tag]
    saved = await builder.save({"content": "y"}, saved)
    assert (await builder.ok("POST", "/messages/update", {"id": saved["id"]}))["changed"] == 2
    thread.archived = True
    result = await builder.ok("POST", "/messages/update", {"id": saved["id"]})
    assert result["changed"] == 1 and "closed" in result["failed"][0]


async def test_another_sender(builder):
    message = {"sender": {"name": "The Herald", "avatar": "https://example.com/h.png"}, "content": "x",
               "rows": [row(press(answer="Hi"))]}
    builder.news.hooks.append(Hook(builder.news, "Advanced Embed Builder", user=builder.staff))    # Not the bot's.
    saved = await builder.save(message)
    for _ in range(2):
        await builder.post(saved)
    assert len(builder.news.hooks) == 2
    post = builder.news.messages[0]
    assert post.payload["username"] == "The Herald" and post.payload["avatar_url"] == "https://example.com/h.png"
    assert (await builder.press(post)).text == "Hi"
    saved = await builder.save({**message, "content": "y"}, saved)
    assert (await builder.ok("POST", "/messages/update", {"id": saved["id"]}))["changed"] == 2
    assert post.content == "y"
    # No token ends up in the database or in an answer.
    everything = json.dumps([await builder.store.posts(), await builder.ok("GET", f"/message?id={saved['id']}")])
    assert "secret" not in everything
    builder.news.hooks.pop()
    result = await builder.ok("POST", "/messages/update", {"id": saved["id"]})
    assert "webhook" in result["failed"][0]
    await builder.ok("POST", "/messages/delete", {"id": saved["id"], "posts": True})
    assert builder.news.messages == []


# --------------------------------------------------------------------- buttons

async def test_buttons_answer_privately(builder):
    saved = await builder.save({**CARDS})
    await builder.post(saved)
    (post,) = builder.news.messages
    pressed = await builder.press(post)
    assert pressed.deferred == {"ephemeral": True, "thinking": True}
    assert pressed.text == f"Hi <@{builder.member.id}>, R\\_b\\_n"
    await builder.press(post)
    assert list((await builder.ok("GET", f"/message?id={saved['id']}"))["presses"].values()) == [2]

    # Buttons keep working after a change, and those that are gone say so.
    same = saved["spec"]
    same["blocks"][1]["blocks"][-1]["buttons"][0]["answer"] = "New"
    saved = await builder.save(same, saved)
    assert (await builder.press(post)).text == "New"
    await builder.save({"content": "No buttons"}, saved)
    assert "no longer in use" in (await builder.press(post)).text


async def test_menus_and_pages(builder):
    second = await builder.save({"name": "Second", **CARDS})
    first = await builder.save({"name": "First", **embed(), "rows": [{"type": "menu", "options": [
        {"label": "Next", "show": second["id"]}, {"label": "Text", "answer": "Answer"}]}]})
    await builder.post(first)
    (post,) = builder.news.messages
    following, text = (option["value"] for option in post.buttons()[0]["options"])
    assert (await builder.press(post, values=[text])).text == "Answer"
    opened = await builder.press(post, values=[following])
    (page,) = opened.shown
    assert page["flags"] == 1 << 15 and len(page["components"]) == 2
    # In a private message, the page turns instead.
    turned = await builder.press(post, values=[following], private=True)
    assert turned.deferred == {} and turned.page["components"] and turned.page["embeds"] == [] and not turned.shown
    # Cards cannot turn into embeds, so that one comes as a new message.
    second = await builder.save({**CARDS, "blocks": [row(press(show=first["id"]))], "name": "Second"}, second)
    await builder.post(second, builder.chat)
    back = await builder.press(builder.chat.messages[0], private=True)
    assert back.page is None and back.shown[0]["embeds"]
    await builder.ok("POST", "/messages/delete", {"id": first["id"], "posts": False})
    assert "Nothing is set up" in (await builder.press(builder.chat.messages[0])).text
    shown = await builder.ok("GET", f"/message?id={second['id']}")
    assert any("was deleted" in problem for problem in shown["problems"])


async def test_roles(builder):
    gamers, artists = str(builder.role.id), str(builder.other.id)
    saved = await builder.save({"content": "x", "rows": [row(
        press(switch=[gamers]), press(give=[gamers], take=[artists]), press(answer="Secret", needs=gamers))]})
    await builder.post(saved)
    (post,), member = builder.news.messages, builder.member
    assert "You need" in (await builder.press(post, button=2)).text
    assert "You now have" in (await builder.press(post)).text and member.roles == [builder.role]
    assert (await builder.press(post, button=2)).text == "Secret"
    assert "no longer have" in (await builder.press(post)).text and member.roles == []
    member.roles = [builder.other]
    await builder.press(post, button=1)
    assert member.roles == [builder.role]
    assert "already" in (await builder.press(post, button=1)).text
    # Two quick presses are two steps, not the same one twice.
    await asyncio.gather(builder.press(post), builder.press(post))
    assert member.roles == [builder.role]


async def test_roles_that_no_button_gives(builder):
    guild = builder.guild
    staff = guild.role("Staff", permissions=discord.Permissions(ban_members=True).value)
    high = guild.role("High", position=9)
    saved = await builder.save({"content": "x", "rows": [row(
        press("A", give=[str(staff.id)]), press("B", give=[str(high.id)]), press("C", give=["123456789012345678"]),
        press("D"))]})
    problems = " ".join(saved["problems"])
    for part in ("Ban Members", "above @High", "was deleted", "“D” does nothing"):
        assert part in problems
    await builder.post(saved)
    for button in range(3):
        assert "cannot be changed" in (await builder.press(builder.news.messages[0], button=button)).text
    assert builder.member.roles == []


async def test_nobody_gets_around_verifier(builder):
    saved = await builder.save({"content": "x", "rows": [row(
        press(give=[str(builder.role.id)]), press(answer="Anyone"), press(give=[str(builder.other.id)]))]})
    await builder.post(saved)
    (post,) = builder.news.messages
    builder.bot.plugins.manifests["verifier"] = SimpleNamespace(name="Verifier")
    try:
        assert "not set up" in (await builder.press(post)).text
        assert (await builder.press(post, button=1)).text == "Anyone"
        assert any("Verifier" in one for one in (await builder.ok("GET", f"/message?id={saved['id']}"))["problems"])
        await builder.ok("PUT", "/settings", {"values": {"who": "role", "required_role_id": str(builder.other.id)}})
        assert "You need" in (await builder.press(post)).text
        builder.member.roles = [builder.other]
        assert "You now have" in (await builder.press(post)).text
        # The role that lets people in is never handed out itself.
        assert "cannot be changed" in (await builder.press(post, button=2)).text
        await builder.ok("PUT", "/settings", {"values": {"who": "always"}})
        builder.member.pending = True
        assert "rules first" in (await builder.press(post)).text
    finally:
        del builder.bot.plugins.manifests["verifier"]


# -------------------------------------------------------------------- pictures

async def upload(builder, data=PNG):
    return (await builder.ok("POST", "/pictures", {"data": base64.b64encode(data).decode()}))["name"]


async def test_uploaded_pictures(builder):
    name = await upload(builder)
    assert (await builder.ok("GET", f"/picture?name={name}"))["data"].startswith("data:image/png;base64,")
    saved = await builder.save(embed(image=f"upload:{name}", thumbnail=f"upload:{name}"))
    await builder.post(saved)
    (post,) = builder.news.messages
    assert post.payload["embeds"][0]["image"]["url"] == f"attachment://{name}"
    assert [one["filename"] for one in post.payload["attachments"]] == [name]
    assert (await builder.ok("POST", "/messages/update", {"id": saved["id"]}))["changed"] == 1
    assert [one["filename"] for one in post.payload["attachments"]] == [name]
    builder.service.pictures.path(name).unlink()
    assert "no longer exists" in " ".join((await builder.ok("GET", f"/message?id={saved['id']}"))["problems"])
    assert (await builder.ok("POST", "/messages/update", {"id": saved["id"]}))["changed"] == 0


async def test_bad_pictures(builder):
    for data in (b"<svg/>", b"\x89PNG\r\n\x1a\n" + b"\0" * 2_200_000):
        status, _ = await builder.call("POST", "/pictures", {"data": base64.b64encode(data).decode()})
        assert status in (400, 413)
    assert (await builder.call("POST", "/pictures", data=b"x" * 3_500_000))[0] == 413
    await builder.refused("POST", "/pictures", {"data": "%%%"})
    for name in ("", "%2E%2E/%2E%2E/plugins.db", "a" * 32 + ".png"):
        await builder.refused("GET", f"/picture?name={name}", status=404)


async def test_unused_pictures_are_deleted_later(builder):
    used, unused, new = [await upload(builder) for _ in range(3)]
    saved = await builder.save(embed(image=f"upload:{used}"))
    await builder.save({"content": "An earlier version still has it"}, saved)
    pictures = builder.service.pictures
    for name in (used, unused):
        os.utime(pictures.path(name), (0, 0))
    await builder.service._tidy()
    assert pictures.path(used) and pictures.path(new) and not pictures.path(unused)


async def test_pictures_from_discord_messages_are_kept(builder, monkeypatch):
    asked = []

    async def fetch(url):
        if not builder.module("pictures").is_passing(url):
            return None
        asked.append(url)
        return await builder.service.pictures.add(PNG) if "good" in url else None
    monkeypatch.setattr(builder.service.pictures, "fetch", fetch)
    good, bad = (f"https://cdn.discordapp.com/attachments/1/2/{name}.png?ex=1" for name in ("good", "gone"))
    answer = await builder.ok("POST", "/messages/save", {"message": {"name": "x", "embeds": [
        {"image": good, "thumbnail": good}, {"image": bad}, {"image": "https://example.com/c.png"}]}})
    first, second, third = answer["message"]["spec"]["embeds"]
    assert answer["kept"] == 1 and first["image"].startswith("upload:") and first["thumbnail"] == first["image"]
    assert second["image"] == bad and third["image"] == "https://example.com/c.png"
    assert asked.count(good) == 1


@pytest.mark.parametrize("url", [
    "http://cdn.discordapp.com/attachments/1", "https://cdn.discordapp.com.evil.example/attachments/1",
    "https://cdn.discordapp.com@127.0.0.1/attachments/1", "https://127.0.0.1/attachments/1",
    "https://cdn.discordapp.com:8080/attachments/1", "https://cdn.discordapp.com/emojis/1.png", "https://[", "",
])
async def test_nothing_else_is_ever_fetched(builder, monkeypatch, url):
    def session(**options):
        raise AssertionError("asked")
    monkeypatch.setattr(builder.module("pictures").aiohttp, "ClientSession", session)
    assert await builder.service.pictures.fetch(url) is None


# ------------------------------------------------------------ import and export

DISCOHOOK = {"backups": [{"name": "Old hook", "messages": [{"data": {
    "content": "Hi", "username": "Herald", "embeds": [
        {"title": "T", "color": 0x00FF00, "footer": {"text": "F"}, "timestamp": "2026-01-01T00:00:00.000Z",
         "image": {"url": "attachment://a.png"}, "fields": [{"name": "a", "value": "b"}]}],
    "components": [{"type": 1, "components": [
        {"type": 2, "style": 5, "label": "Web", "url": "https://example.com", "emoji": {"name": "🌐"}},
        {"type": 2, "style": 3, "label": "Do", "custom_id": "x",
         "emoji": {"id": "123456789012345678", "name": "ee"}}]}],
}}, {"data": {}}]}]}


async def test_import_from_other_builders(builder):
    coded = base64.urlsafe_b64encode(json.dumps(DISCOHOOK).encode()).decode().rstrip("=")
    for text in (json.dumps(DISCOHOOK), f"https://discohook.app/?data={coded}"):
        answer = await builder.ok("POST", "/import", {"text": text})
        spec = answer["spec"]
        assert spec["name"] == "Old hook" and spec["sender"]["name"] == "Herald" and answer["adopt"] is None
        assert spec["embeds"][0]["colour"] == "#00ff00" and spec["embeds"][0]["timestamp"].startswith("2026-01-01")
        web, do = spec["rows"][0]["buttons"]
        assert web["url"] == "https://example.com" and do["emoji"] == "<:ee:123456789012345678>"
        assert len(answer["lost"]) == 3
    assert await builder.store.all() == []
    single = await builder.ok("POST", "/import", {"text": '{"title": "Just one", "color": "#abcdef"}'})
    assert single["spec"]["embeds"][0]["colour"] == "#abcdef"


@pytest.mark.parametrize("text", [
    "", "hello", "5", "[]", "{}", '{"content": 5}', "https://discohook.app/?share=abc", "https://x.example/?data=%%%",
    "[" * 100_000, '{"backups": [{"messages": [{"data": 5}]}]}', '{"doppler_embed_builder": 1}',
    "https://discord.com/channels/123456789012345678/123456789012345678/123456789012345678",
])
async def test_import_explains_what_is_wrong(builder, text):
    assert await builder.refused("POST", "/import", {"text": text})


async def test_export_can_be_imported_again(builder):
    other = await builder.save({"name": "Other", "content": "x"})
    message = {**CARDS, "blocks": [*CARDS["blocks"], row(press(show=other["id"], answer="Kept"))]}
    saved = await builder.save(message)
    answer = await builder.ok("GET", f"/export?id={saved['id']}")
    again = await builder.ok("POST", "/import", {"text": answer["own"]})
    assert again["spec"]["name"] == "Hello 2" and "open" in again["lost"][0]
    assert again["spec"]["blocks"][-1]["buttons"][0] | {"show": ""} == saved["spec"]["blocks"][-1]["buttons"][0] | {
        "show": ""}
    plain = await builder.ok("POST", "/import", {"text": answer["discord"]})
    assert [one["type"] for one in plain["spec"]["blocks"]] == ["text", "group", "buttons"]
    assert plain["spec"]["blocks"][1]["blocks"][:3] == saved["spec"]["blocks"][1]["blocks"][:3]


def link(builder, post):
    return f"https://discord.com/channels/{builder.guild.id}/{post.channel.id}/{post.id}"


async def test_taking_over_a_message_of_the_bot(builder):
    post = await builder.chat.send(content="Written by hand", embeds=[discord.Embed(title="T", colour=5)])
    answer = await builder.ok("POST", "/import", {"text": link(builder, post)})
    assert answer["adopt"] == {"channel_id": str(builder.chat.id), "message_id": str(post.id)}
    saved = await builder.save(answer["spec"], adopt=answer["adopt"])
    assert saved["posts"][0]["outdated"]
    saved = await builder.save({**answer["spec"], "content": "Changed"}, saved)
    await builder.ok("POST", "/messages/update", {"id": saved["id"]})
    assert post.content == "Changed"
    # It belongs to a message now, so no second one can have it.
    again = await builder.ok("POST", "/import", {"text": link(builder, post)})
    assert again["adopt"] is None
    body = {"message": again["spec"], "adopt": answer["adopt"]}
    assert "take over" in await builder.refused("POST", "/messages/save", body)


async def test_messages_that_are_only_copied(builder):
    strangers = builder.chat.put({"content": "Mine"}, builder.member)
    hook = builder.chat.put({"content": "x"}, SimpleNamespace(id=1, display_name="Discord Bot"), webhook_id=1)
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label="Open a ticket", custom_id="tickets:open:0"))
    view.stop()
    panel = await builder.chat.send(content="Tickets", view=view)     # Of another plugin.
    for post in (strangers, hook, panel):
        answer = await builder.ok("POST", "/import", {"text": link(builder, post)})
        assert answer["adopt"] is None and answer["spec"]["content"] == post.content
        place = {"channel_id": str(post.channel.id), "message_id": str(post.id)}
        await builder.refused("POST", "/messages/save", {"message": answer["spec"], "adopt": place})
    for bad in ("x", {}, {"channel_id": 1, "message_id": 2}):
        await builder.refused("POST", "/messages/save", {"message": {"name": "x", "content": "x"}, "adopt": bad})


# ---------------------------------------------------------------- live messages

async def test_live_numbers(builder):
    live = await builder.save({"content": "{members} at {updated}", "live": True})
    still = await builder.save({"name": "Still", "content": "{members}"})
    await builder.post(live)
    await builder.post(still, builder.chat)
    (post,) = builder.news.messages
    await builder.service.refresh()
    assert post.edits == 0               # The time alone is no reason.
    builder.guild.member_count = 1285
    await builder.service.refresh()
    await builder.service.refresh()
    assert post.edits == 1 and post.content.startswith("1,285") and builder.chat.messages[0].edits == 0
    # What was saved but not sent out yet stays back.
    live = await builder.save({"content": "Draft {members}", "live": True}, live)
    builder.guild.member_count = 1286
    await builder.service.refresh()
    assert post.content.startswith("1,285")


# -------------------------------------------------------------------- commands

async def test_commands(builder):
    assert "Nothing is saved" in (await builder.command("list")).last
    saved = await builder.save({"content": "Hi {user_name}", "rows": [row(press(answer="x"))]})
    assert "✅ Posted: https://discord.com" in (await builder.command("post", message=saved["id"])).last
    assert "✅ Posted" in (await builder.command("post", message="hELLO", channel=builder.chat, silent=True)).last
    assert builder.chat.messages[0].silent
    assert "no saved message" in (await builder.command("post", message="Nope")).last
    await builder.save({"content": "New"}, saved)
    assert "2 out of date" in (await builder.command("list")).last
    assert "2 posted copies are up to date" in (await builder.command("update", message=saved["id"])).last
    assert (await builder.command("show", message=saved["id"])).last == "New"
    posted = builder.news.messages[0]
    assert "saved as **Copied**" in (await builder.command("import", link=link(builder, posted), name="Copied")).last
    assert len(await builder.store.posts()) == 2          # Importing by command does not take over messages.
    for name in ("list", "create"):
        assert "Manage Server" in (await builder.command(name, user=builder.member)).last
    cog = builder.bot.get_cog("BuilderCog")
    names = await cog._names(None, "cop")
    assert [choice.name for choice in names] == ["Copied"]


async def test_quick_form(builder):
    form = (await builder.command("create")).modal
    form.heading._value, form.body._value, form.colour._value = "Quick", "Text", "ff0000"
    form.picture._value = form.name._value = ""
    interaction = fakes.Interaction(builder.staff, builder.news)
    await form.on_submit(interaction)
    assert "✅ Posted" in interaction.last and "**Quick**" in interaction.last
    assert builder.news.messages[0].payload["embeds"][0]["color"] == 0xFF0000
    builder.news.deny(builder.guild.me, "send_messages")
    form.name._value = "Another"
    interaction = fakes.Interaction(builder.staff, builder.news)
    try:
        await form.on_submit(interaction)
    except Exception as error:
        await form.on_error(interaction, error)
    assert "It is saved, but could not be posted" in interaction.last


# ------------------------------------------------------------------- lifecycle

async def test_templates_can_be_saved_and_posted(builder):
    for number, template in enumerate((await builder.ok("GET", "/overview"))["templates"]):
        saved = await builder.save({**template["message"], "name": f"Template {number}"})
        await builder.post(saved)
    assert len(builder.news.messages) == number + 1


async def test_reload_keeps_everything(builder):
    saved = await builder.save({"content": "x", "rows": [row(press(answer="Still here"))]})
    await builder.post(saved)
    assert await builder.doppler.registry.unload("embedbuilder")
    assert endpoints.declared() == [] and builder.bot.tree.get_commands() == []
    assert builder.bot.extra_events.get("on_interaction", []) == []
    await builder.load()
    assert (await builder.press(builder.news.messages[0])).text == "Still here"
    assert len((await builder.ok("GET", f"/message?id={saved['id']}"))["posts"]) == 1


async def test_untrusted_source_still_works_in_discord(builder):
    saved = await builder.save({"content": "x", "rows": [row(press(answer="Yes"))]})
    await builder.post(saved)
    await builder.doppler.registry.unload("embedbuilder")
    builder.doppler.set_trusted(False)
    await builder.load()
    assert endpoints.declared() == []
    assert (await builder.press(builder.news.messages[0])).text == "Yes"
    (entry,) = await builder.doppler.registry.describe()
    assert {one["key"] for one in entry["settings_schema"]} == {"who", "required_role_id", "live_minutes"}


async def test_simultaneous_requests(builder):
    saved = await builder.save({"content": "x"})
    bodies = [{"id": saved["id"], "revision": 1, "message": {"name": "Hello", "content": str(n)}} for n in range(4)]
    answers = await asyncio.gather(*(builder.call("POST", "/messages/save", body) for body in bodies))
    assert sorted(status for status, _ in answers) == [200, 409, 409, 409]
    message = {"sender": {"name": "Herald", "avatar": ""}, "name": "Hooked", "content": "x"}
    hooked = await builder.save(message)
    await asyncio.gather(*(builder.post(hooked) for _ in range(3)))
    assert len(builder.news.hooks) == 1 and len(await builder.store.posts()) == 3


async def test_stopping(builder):
    service = builder.service
    service.stopping = True
    assert "restarting" in await builder.refused("GET", "/overview", status=503)
    service.stopping = False
