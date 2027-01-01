"""Rules Writer: looks, limits, commands, posting and the page's endpoints."""

import asyncio
import base64
import importlib
import json
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20


class Message:
    """A posted message, which only changes through the calls the plugin makes."""

    def __init__(self, channel, embeds, files, allowed_mentions):
        self.id, self.channel, self.embeds = fakes.next_id(), channel, embeds
        self.files = {file.filename: file.fp.read() for file in files}
        self.allowed_mentions = allowed_mentions

    async def edit(self, *, embeds, attachments, allowed_mentions):
        await self.channel.work()
        if self not in self.channel.messages:
            raise fakes.not_found()
        self.embeds, self.files = embeds, {file.filename: file.fp.read() for file in attachments}

    async def delete(self):
        if self.channel.delete_error:
            raise self.channel.delete_error
        if self not in self.channel.messages:
            raise fakes.not_found()
        self.channel.messages.remove(self)


class Channel(fakes.TextChannel):
    delete_error = None

    async def work(self):
        await asyncio.sleep(0)
        if self.send_error:
            raise self.send_error

    async def send(self, *, embeds, files, allowed_mentions):
        await self.work()
        self.messages.append(Message(self, embeds, files, allowed_mentions))
        self.__dict__.setdefault("posted", []).append(self.messages[-1])
        return self.messages[-1]

    def get_partial_message(self, message_id):
        return next(message for message in self.posted if message.id == message_id)


class Interaction(fakes.Interaction):
    refuse = None

    async def _send(self, content=None, **options):
        if self.refuse and options.get("embeds"):
            raise self.refuse
        self.options = options
        await super()._send(content, **options)


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http = doppler, http
        self.bot, self.guild, self.registry = doppler.bot, doppler.guild, doppler.registry
        self.channel, self.other = self.add_channel("rules"), self.add_channel("general")
        self.guild.rules_channel, self.guild.emojis = self.channel, []
        self.admin = fakes.Member(self.guild, "Sam")
        self.admin.guild_permissions = discord.Permissions.all()
        self.robin = fakes.Member(self.guild, "Robin")

    service = property(lambda self: self.registry.loaded["ruleswriter"].instance.service)
    message = property(lambda self: self.channel.messages[-1])

    def add_channel(self, name):
        self.guild.channels.append(Channel(self.guild, name))
        return self.guild.channels[-1]

    async def call(self, method, path, body=None, status=200):
        async with self._http.request(method, f"/ruleswriter{path}", json=body) as response:
            answer = await response.json()
            assert response.status == status, answer
            return answer

    async def save(self, *rules, id=None, channel=None, status=200, **values):
        body = content(*rules, **values)
        channel_id = str(channel.id) if channel else None
        return await self.call("POST", "/rules/save", {"id": id, "rules": body, "channel_id": channel_id}, status)

    async def sets(self):
        return (await self.call("GET", "/rules"))["sets"]

    async def event(self, name, payload):
        for listener in self.bot.extra_events[f"on_{name}"]:
            await listener(payload)

    async def run(self, name, /, user=None, channel=None, refuse=None, **arguments):
        cog = self.bot.get_cog("RulesWriterCog")
        command = {command.qualified_name: command for command in cog.walk_app_commands()}[name]
        interaction = Interaction(user or self.admin, channel or self.channel)
        interaction.refuse = refuse
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction

    async def command(self, name, /, **options):
        return (await self.run(name, **options)).last


def content(*rules, **values):
    return {
        "title": "Server Rules", "intro": "", "footer": "", "colour": "#5865f2", "look": "classic",
        "numbering": "number", "image": "", "image_on_top": True, "thumbnail": "", "show_updated": False,
        "rules": [dict(zip(("title", "text", "emoji"), rule, strict=False)) for rule in rules], **values,
    }


@pytest.fixture
async def writer(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "ruleswriter")
    assert await doppler.registry.load("ruleswriter"), doppler.registry.errors
    return harness


TWO = (("Be kind", "Always.\nReally.", "🤝"), ("No spam", "", "📵"))


# -------------------------------------------------------------------- looks


@pytest.mark.parametrize(("look", "numbering", "expected"), [
    ("classic", "number", ["Hi\n\n**1. Be kind**\nAlways.\nReally.\n\n**2. No spam**"]),
    ("headlines", "icon", ["Hi\n\n### 🤝 Be kind\nAlways.\nReally.\n\n### 📵 No spam"]),
    ("quotes", "paragraph", ["Hi\n\n**§1 Be kind**\n> Always.\n> Really.\n\n**§2 No spam**"]),
    ("cards", "roman", ["Hi", "### I. Be kind\nAlways.\nReally.", "### II. No spam"]),
    ("classic", "none", ["Hi\n\n**Be kind**\nAlways.\nReally.\n\n**No spam**"]),
    ("classic", "keycap", ["Hi\n\n**1️⃣ Be kind**\nAlways.\nReally.\n\n**2️⃣ No spam**"]),
])
async def test_looks(writer, look, numbering, expected):
    await writer.save(*TWO, intro="Hi", look=look, numbering=numbering, channel=writer.channel)
    assert [embed.description for embed in writer.message.embeds] == expected
    assert writer.message.embeds[0].title == "Server Rules"


async def test_numbers_and_rules_without_a_name(writer):
    model = importlib.import_module(type(writer.service).__module__.replace(".service", ".rules"))
    rule = model.Rule()
    romans = [model.marker("roman", number, rule) for number in (4, 9, 14, 19, 25)]
    assert romans == ["IV.", "IX.", "XIV.", "XIX.", "XXV."]
    assert [model.marker("keycap", number, rule) for number in (10, 12)] == ["🔟", "1️⃣2️⃣"]
    await writer.save(("", "Only text"), channel=writer.channel, look="quotes")
    assert writer.message.embeds[0].description == "> **1.** Only text"


async def test_pictures_footer_and_date(writer):
    image = (await writer.call("POST", "/pictures", {"data": base64.b64encode(PNG).decode()}))["id"]
    values = {"image": image, "thumbnail": "https://example.com/a.png", "footer": "Bye", "show_updated": True}
    saved = await writer.save(*TWO, channel=writer.channel, **values)
    banner, main = writer.message.embeds
    assert banner.image.url == "attachment://image.png" and banner.description is None
    assert writer.message.files == {"image.png": PNG}
    assert main.thumbnail.url == "https://example.com/a.png" and main.footer.text == "Bye" and main.timestamp

    await writer.save(*TWO, id=saved["id"], **{**values, "image_on_top": False, "show_updated": False})
    [main] = writer.message.embeds
    assert main.image.url == "attachment://image.png" and main.timestamp is None
    shown = await writer.call("GET", f"/picture?id={image.removeprefix('upload:')}")
    assert base64.b64decode(shown["data"].split(",")[1]) == PNG


async def test_long_rules_continue_in_another_embed(writer):
    long = [(f"Rule {number}", "x" * 1000) for number in range(5)]
    await writer.save(*long, channel=writer.channel)
    first, second = writer.message.embeds
    assert first.title and not second.title
    assert first.description.endswith("x") and second.description.startswith("**5. Rule 4**")
    answer = await writer.save(*long, ("Rule 6", "x" * 1000), title="Longer", status=400)
    assert "too long" in answer["message"]


async def test_cards_fit_ten_embeds(writer):
    rules = [(f"Rule {number}",) for number in range(9)]
    await writer.save(*rules, look="cards", channel=writer.channel)
    assert len(writer.message.embeds) == 10
    answer = await writer.save(*rules, title="B", look="cards", image="https://example.com/a.png", status=400)
    assert "8 rules" in answer["message"]


async def test_every_example_can_be_posted(writer):
    library = await writer.call("GET", "/library")
    assert len({rule["id"] for rule in library["rules"]}) == len(library["rules"])
    for example in library["examples"]:
        if example["rules"]:
            await writer.call("POST", "/rules/save", {"rules": example, "channel_id": str(writer.channel.id)})
    assert len(writer.channel.messages) == len(library["examples"]) - 1


# ------------------------------------------------------------------ posting


async def test_save_post_update_move_and_delete(writer):
    saved = await writer.save(*TWO)
    assert writer.channel.messages == [] and (await writer.sets())[0]["channel_id"] is None
    await writer.save(*TWO, id=saved["id"], channel=writer.channel)
    message = writer.message
    assert message.allowed_mentions.everyone is False
    await writer.save(TWO[0], id=saved["id"])
    assert writer.channel.messages == [message] and "No spam" not in message.embeds[0].description

    await writer.save(*TWO, id=saved["id"], channel=writer.other)
    assert writer.channel.messages == [] and len(writer.other.messages) == 1
    [stored] = await writer.sets()
    assert stored["channel_name"] == "general" and stored["channel_id"] == str(writer.other.id)

    assert await writer.call("POST", "/rules/delete", {"id": saved["id"]}) == {"warning": None}
    assert writer.other.messages == [] and await writer.sets() == []
    await writer.call("POST", "/rules/delete", {"id": saved["id"]}, 404)
    await writer.save(*TWO, id=saved["id"], status=404)


async def test_a_message_that_cannot_be_deleted_is_reported(writer):
    saved = await writer.save(*TWO, channel=writer.channel)
    writer.channel.delete_error = fakes.forbidden()
    assert "by hand" in (await writer.save(*TWO, id=saved["id"], channel=writer.other))["warning"]
    writer.other.delete_error = fakes.forbidden()
    assert "by hand" in (await writer.call("POST", "/rules/delete", {"id": saved["id"]}))["warning"]


async def test_messages_deleted_in_discord(writer):
    saved = await writer.save(*TWO, channel=writer.channel)
    await writer.event("raw_message_delete", SimpleNamespace(message_id=1))
    assert (await writer.sets())[0]["channel_id"]
    message = writer.channel.messages.pop()
    await writer.event("raw_message_delete", SimpleNamespace(message_id=message.id))
    assert (await writer.sets())[0]["channel_id"] is None

    # While the bot was offline, nothing reports it.
    await writer.save(*TWO, id=saved["id"], channel=writer.channel)
    writer.channel.messages.clear()
    assert "Post the rules again" in (await writer.save(*TWO, id=saved["id"]))["warning"]
    await writer.save(*TWO, id=saved["id"], channel=writer.channel)
    writer.channel.messages.clear()
    assert (await writer.save(*TWO, id=saved["id"], channel=writer.channel))["warning"] is None
    assert len(writer.channel.messages) == 1
    await writer.event("raw_bulk_message_delete", SimpleNamespace(message_ids={writer.message.id, 5}))
    assert (await writer.sets())[0]["channel_id"] is None


async def test_a_deleted_channel(writer):
    saved = await writer.save(*TWO, channel=writer.channel)
    writer.guild.channels.remove(writer.channel)
    assert (await writer.sets())[0]["channel_id"] is None
    await writer.save(*TWO, id=saved["id"], channel=writer.channel, status=400)
    await writer.save(*TWO, id=saved["id"], channel=writer.other)
    assert len(writer.other.messages) == 1


async def test_nothing_is_saved_when_discord_refuses(writer):
    saved = await writer.save(*TWO, channel=writer.channel)
    for error, text in ((fakes.http_error(discord.HTTPException, 400), "pictures"), (fakes.forbidden(), "permissions")):
        writer.channel.send_error = writer.other.send_error = error
        assert text in (await writer.save(TWO[0], id=saved["id"], status=400))["message"]
        assert text in (await writer.save(TWO[0], title="B", channel=writer.other, status=400))["message"]
    [stored] = await writer.sets()
    assert len(stored["rules"]) == 2


async def test_missing_permissions_are_named(writer):
    writer.channel.deny(writer.guild.me, "embed_links", "attach_files")
    answer = await writer.save(*TWO, channel=writer.channel, status=400)
    assert answer["message"] == "In #rules I am missing: Embed Links."
    options = await writer.call("GET", "/options")
    assert options["channels"][0]["missing"] == ["Embed Links", "Attach Files"]
    assert options["rules_channel_id"] == str(writer.channel.id)
    await writer.save(channel=writer.other, status=400)


async def test_simultaneous_saves(writer):
    saved = await writer.save(*TWO)
    await asyncio.gather(*(writer.save(*TWO, id=saved["id"], channel=writer.channel) for _ in range(5)))
    assert len(writer.channel.messages) == 1
    statuses = await asyncio.gather(*(
        writer._http.post("/ruleswriter/rules/save", json={"rules": content(title=f"T{n}")}) for n in range(15)
    ))
    assert sorted(response.status for response in statuses) == [200] * 9 + [400] * 6


# ---------------------------------------------------------------- bad input


@pytest.mark.parametrize("values", [
    {"title": " "}, {"title": 1}, {"title": "x" * 101}, {"intro": "x" * 1001}, {"intro": "\ud800"},
    {"colour": "red"}, {"look": "other"}, {"look": None}, {"numbering": []}, {"image_on_top": 1},
    {"show_updated": "yes"},
    {"image": "http://example.com/a.png"}, {"image": "upload:../x"}, {"thumbnail": "javascript:alert(1)"},
    {"image": "upload:" + "0" * 32 + ".png"}, {"rules": {}}, {"rules": ["x"]}, {"rules": [{}] * 26},
    {"rules": [{"title": "", "text": " "}]}, {"rules": [{"title": "a", "emoji": "abc"}]},
    {"rules": [{"title": "a", "emoji": "<:x:123456789012345678>"}]}, {"rules": [{"title": "x" * 101}]},
])
async def test_bad_rules_are_refused(writer, values):
    body = {"rules": {**content(*TWO), **values}, "channel_id": str(writer.channel.id)}
    await writer.call("POST", "/rules/save", body, 400)
    assert await writer.sets() == [] and writer.channel.messages == []


async def test_other_bad_requests(writer):
    for body in ([], {"rules": None}, {"rules": content(*TWO), "id": 5}, {"rules": content(*TWO), "channel_id": "x"}):
        await writer.call("POST", "/rules/save", body, 400)
    await writer.call("POST", "/rules/delete", {"id": True}, 400)
    for data in (None, "!", base64.b64encode(b"<svg>").decode()):
        await writer.call("POST", "/pictures", {"data": data}, 400)
    large = base64.b64encode(PNG + b"x" * 2 * 1024 * 1024).decode()
    assert "2 MB" in (await writer.call("POST", "/pictures", {"data": large}, 413))["message"]
    await writer.call("GET", "/picture?id=..%2Fx", status=400)
    await writer.call("GET", f"/picture?id={'0' * 32}.png", status=404)
    await writer.save(*TWO)
    assert "already" in (await writer.save(*TWO, title="SERVER rules", status=400))["message"]


async def test_not_connected(writer):
    writer.bot.online.clear()
    assert "connecting" in (await writer.call("GET", "/rules", status=503))["message"]


async def test_unused_pictures_are_forgotten(writer, monkeypatch):
    image = (await writer.call("POST", "/pictures", {"data": base64.b64encode(PNG).decode()}))["id"]
    await writer.service.store.db.execute("UPDATE pictures SET uploaded_at = 0")
    saved = await writer.save(*TWO, image=image)
    assert await writer.service.store.count_pictures() == 1
    await writer.save(*TWO, id=saved["id"])
    assert await writer.service.store.count_pictures() == 0


# ----------------------------------------------------------------- commands


async def test_write_rules_with_commands(writer):
    assert "✅" in await writer.command("rules create", title="House Rules", example="empty")
    title = {"rules": "house rules"}
    assert "✅" in await writer.command("rules add", **title, name="Second", text="a\\nb")
    assert "✅" in await writer.command("rules add", **title, name="First", position=1)
    assert "✅" in await writer.command("rules edit", **title, number=2, text="-", emoji="🤝", position=1)
    assert "no rule 9" in await writer.command("rules edit", **title, number=9, name="x")
    assert "at least one" in await writer.command("rules edit", **title, number=1)
    shown = await writer.run(
        "rules design", **title, look="headlines", numbering="icon", colour="#ff0000", intro="Hi\\nthere", footer="Bye",
    )
    [embed] = shown.options["embeds"]
    assert embed.description == "Hi\nthere\n\n### 🤝 Second\n\n### First" and embed.colour.value == 0xFF0000
    assert "✅" in await writer.command("rules remove", **title, number=2)
    assert "not posted" in await writer.command("rules list")
    assert "✅" in await writer.command("rules post", **title)
    assert "Second" in writer.message.embeds[0].description
    await writer.command("rules design", **title, title="Home Rules")
    assert writer.message.embeds[0].title == "Home Rules"
    assert str(writer.message.id) in await writer.command("rules list")

    assert "confirm" in await writer.command("rules delete", rules="Home Rules")
    assert writer.channel.messages
    assert "✅" in await writer.command("rules delete", rules="Home Rules", confirm=True)
    assert not writer.channel.messages
    assert "no rules" in await writer.command("rules list")
    assert "❌" in await writer.command("rules post", rules="Home Rules")


async def test_preview_that_discord_refuses(writer):
    error = fakes.http_error(discord.HTTPException, 400)
    text = await writer.command("rules create", title="A", example="friends", refuse=error)
    assert "✅" in text and "could not show" in text


async def test_commands_need_permissions(writer):
    for name, arguments in (("rules list", {}), ("rules create", {"title": "A"}), ("rule", {"rule": "1"})):
        assert "You need this permission" in await writer.command(name, user=writer.robin, **arguments)
    assert await writer.sets() == []
    cog = writer.bot.get_cog("RulesWriterCog")
    for command in cog.walk_app_commands():
        assert command.parent or command.default_permissions
        assert isinstance(command, discord.app_commands.Group) or command.checks


async def test_quote_a_rule(writer):
    assert "❌" in await writer.command("rule", rule="1")
    await writer.save(("Draft rule",), title="Drafts")
    await writer.save(*TWO, channel=writer.channel)
    said = await writer.run("rule", rule="1", member=writer.robin)
    assert writer.robin.mention in said.last and said.options["allowed_mentions"].users == [writer.robin]
    text = said.options["embed"].description
    assert text.startswith("**1. Be kind**") and str(writer.message.id) in text
    assert "ephemeral" not in said.options

    cog = writer.bot.get_cog("RulesWriterCog")
    found = await cog._rules(None, "spam")
    assert [choice.name for choice in found] == ["2. No spam (Server Rules)"]
    assert "No spam" in (await writer.run("rule", rule=found[0].value)).options["embed"].description
    draft = await writer.run("rule", rule=(await cog._rules(None, "draft"))[0].value)
    assert "Read all" not in draft.options["embed"].description
    for wrong in ("x", "9", "99:1", "0", "²"):
        assert "❌" in await writer.command("rule", rule=wrong)


# ------------------------------------------------------------------ loading


async def test_reload_untrusted_and_teardown(writer):
    await writer.save(*TWO, channel=writer.channel)
    service = writer.service
    writer.doppler.set_trusted(False)
    assert await writer.registry.reload("ruleswriter")
    await writer.call("GET", "/rules", status=404)
    assert "rules" in await writer.command("rules list")
    with pytest.raises(Exception, match="restarting"):
        await service.all()
    await writer.command("rules remove", rules="Server Rules", number=1)
    assert "**1. No spam**" in writer.message.embeds[0].description


async def test_fixture_matches_the_library(writer):
    """The preview must show the ready-made rules that the bot really has."""
    fixture = json.loads((ROOT / "tests" / "fixtures" / "ruleswriter.json").read_text(encoding="utf-8"))
    for path in ("/library", "/rules"):
        real, sample = await writer.call("GET", path), fixture["endpoints"][f"GET {path}"]
        assert sample.keys() == real.keys()
        assert sample == real if path == "/library" else sample["limits"] == real["limits"]
    assert fixture["endpoints"]["GET /options"].keys() == (await writer.call("GET", "/options")).keys()
