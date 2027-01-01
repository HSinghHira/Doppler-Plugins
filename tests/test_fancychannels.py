"""Fancy Channels: names, planned layouts, commands and the page's endpoints."""

import asyncio
import importlib

import discord
import fakes
import pytest
from conftest import ROOT

LOOK = {"emoji": "📢", "separator": "┋", "text": "Announcements", "font": "bold", "gap": "standard"}
FANCY = "📢┋𝐀𝐧𝐧𝐨𝐮𝐧𝐜𝐞𝐦𝐞𝐧𝐭𝐬"


class _Channel:
    """What every kind shares here. Names and places change as Discord would change them."""

    category_id = None
    category = property(lambda self: self.guild.get_channel(self.category_id))
    mention = property(lambda self: f"<#{self.id}>")

    def __init__(self, guild, name, position=0, category=None):
        self.guild, self.id, self.name, self.position = guild, fakes.next_id(), name, position
        self.category_id = category.id if category else None
        self.denied, self.edits, self.error, self.delay = {}, [], None, 0

    def deny(self, who, *permissions):
        self.denied[who.id] = permissions

    def permissions_for(self, who):
        return fakes.TextChannel.permissions_for(self, who)

    async def edit(self, *, reason, **options):
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        self.edits.append(options)
        self.name = options.get("name", self.name)
        if "category" in options:
            self.category_id = options["category"].id if options["category"] else None
        return self


class Text(_Channel, discord.TextChannel):
    _type = 0


class Voice(_Channel, discord.VoiceChannel):
    pass


class Stage(_Channel, discord.StageChannel):
    pass


class Forum(_Channel, discord.ForumChannel):
    pass


class Category(_Channel, discord.CategoryChannel):
    channels = property(lambda self: [c for c in self.guild.channels if c.category_id == self.id])


class Server(fakes.Guild):
    features = ()
    create_error = None

    def make(self, kind, name, category=None, **options):
        self.channels.append(kind(self, name, len(self.channels), category))
        return self.channels[-1]

    async def _create(self, kind, name, *, reason, category=None):
        await asyncio.sleep(0)
        if self.create_error and name in self.create_error:
            raise self.create_error[name]
        return self.make(kind, name, category)

    def create_category(self, name, **options):
        return self._create(Category, name, **options)

    def create_voice_channel(self, name, **options):
        return self._create(Voice, name, **options)

    def create_stage_channel(self, name, **options):
        return self._create(Stage, name, **options)

    def create_forum(self, name, **options):
        return self._create(Forum, name, **options)

    async def create_text_channel(self, name, *, news, **options):
        channel = await self._create(Text, name, **options)
        channel._type = discord.ChannelType.news.value if news else 0
        return channel

    def by_category(self):
        def order(channel):
            return channel._sorting_bucket, channel.position, channel.id

        categories = sorted((c for c in self.channels if isinstance(c, Category)), key=order)
        loose = [c for c in self.channels if c.category_id is None and not isinstance(c, Category)]
        groups = [(None, loose)] if loose else []
        return [(c, sorted(channels, key=order)) for c, channels in [*groups, *((c, c.channels) for c in categories)]]

    def shape(self):
        """The server as people see it."""
        return [(c.name if c else None, [channel.name for channel in channels]) for c, channels in self.by_category()]


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.guild.__class__ = Server
        self.guild.me.guild_permissions = discord.Permissions(manage_channels=True)
        self.staff = fakes.Member(self.guild, "Alex")
        self.staff.guild_permissions = discord.Permissions(manage_channels=True)
        self.general = self.guild.make(Text, "general")
        self.info = self.guild.make(Category, "Info")
        self.rules = self.guild.make(Text, "rules", self.info)
        self.lounge = self.guild.make(Voice, "Lounge", self.info)
        self.games = self.guild.make(Category, "Games")
        self.sorts = []

        async def bulk(guild_id, payload, *, reason):
            self.sorts.append(payload)
            for row in payload:
                self.guild.get_channel(int(row["id"])).position = row["position"]

        self.bot.http.bulk_channel_update = bulk

    service = property(lambda self: self.doppler.registry.loaded["fancychannels"].instance.service)

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/fancychannels{path}", **options) as response:
            return response.status, await response.json()

    async def plan(self):
        """The current server as the page would send it back, with every entry by name."""
        _, overview = await self.call("GET", "/overview")
        layout, entries, categories = {"top": [], "categories": []}, {}, {}
        for channel in overview["channels"]:
            entry = {"key": channel["id"], "id": channel["id"], "kind": channel["kind"], "look": None}
            entries[channel["name"]] = entry
            if channel["kind"] == "category":
                categories[channel["id"]] = entry
                entry["channels"] = []
                layout["categories"].append(entry)
            else:
                parent = channel["category_id"]
                (categories[parent]["channels"] if parent else layout["top"]).append(entry)
        return {"version": overview["version"], "sync": False, "layout": layout}, entries

    async def apply(self, body):
        status, answer = await self.call("POST", "/apply", body)
        if status != 200:
            return status, answer
        await self.service._task
        return await self.call("GET", "/progress")

    async def command(self, name, user, /, **arguments):
        cog = self.bot.get_cog("ChannelsCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[f"fancy-channel {name}"]
        interaction = fakes.Interaction(user, self.general)
        try:
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last


def new(key, kind="text", channels=None, **look):
    entry = {"key": key, "id": None, "kind": kind, "look": {**LOOK, **look}}
    return {**entry, "channels": channels or []} if kind == "category" else entry


@pytest.fixture
async def server(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "fancychannels")
    assert await doppler.registry.load("fancychannels"), doppler.registry.errors
    return harness


@pytest.fixture
def names(server):
    return importlib.import_module(type(server.service).__module__.rsplit(".", 1)[0] + ".names")


# ---------------------------------------------------------------------- names


def test_the_requested_name(names):
    assert names.compose(LOOK, "text") == names.compose(LOOK, "category") == FANCY


@pytest.mark.parametrize(("look", "text", "voice"), [
    ({"text": "My Café & Bar!", "font": "normal"}, "📢┋my-café-bar", "📢┋My Café & Bar!"),
    ({"text": "News", "separator": "【】", "font": "normal"}, "【📢】news", "【📢】News"),
    ({"text": "News", "separator": "【】", "emoji": "", "font": "normal"}, "news", "News"),
    ({"text": "a b", "gap": "dot", "separator": "", "font": "normal"}, "📢a・b", "📢a・b"),
    ({"text": "Ab", "separator": " | ", "font": "wide"}, "📢-ａｂ", "📢 | Ａｂ"),
    ({"text": "é1", "emoji": "1️⃣", "separator": "", "font": "bold"}, "1️⃣𝐞\u0301𝟏", "1️⃣𝐞\u0301𝟏"),
])
def test_names_follow_discords_rules(names, look, text, voice):
    look = names.check_look({**LOOK, **look})
    assert names.compose(look, "text") == text
    assert names.compose(look, "voice") == voice


def test_every_font_can_be_read_back(names):
    for font in names.FONTS:
        for separator in ("", *names.SEPARATORS):
            look = {**LOOK, "font": font, "separator": separator, "text": "Zebra quiz 2"}
            for kind in ("text", "voice"):
                name = names.compose(look, kind)
                parts = names.take_apart(name, kind)
                assert names.compose(names.check_look(parts), kind) == name
                assert (parts["emoji"], parts["separator"], parts["font"]) == ("📢", separator, font)


@pytest.mark.parametrize("bad", [
    {"text": ""}, {"text": "  "}, {"text": 1}, {"text": "x" * 101}, {"text": "a\nb\x00"}, {"text": "\u202eabc"},
    {"text": "!!!"}, {"emoji": "abc"}, {"emoji": "<:cat:123456789012345678>"}, {"emoji": None},
    {"separator": "------"}, {"separator": None}, {"font": "comic"}, {"font": []}, {"gap": {}}, {"text": "x" * 51},
])
async def test_bad_names_are_refused(server, bad):
    body, _ = await server.plan()
    body["layout"]["top"].append(new("a", **bad))
    status, answer = await server.apply(body)
    assert status == 400 and answer["message"]
    assert len(server.guild.channels) == 5


def test_lone_surrogates_are_refused(names):
    with pytest.raises(names.ChannelError):
        names.check_look({**LOOK, "text": "\ud800"})


async def test_offered_emojis_are_usable(server, names):
    _, overview = await server.call("GET", "/overview")
    emojis = [item for group in overview["emojis"] for item in group["emojis"]]
    assert len(emojis) == len({item["emoji"] for item in emojis}) > 300
    for item in emojis:
        assert item["name"] and names.check_emoji(item["emoji"]) == item["emoji"]


# -------------------------------------------------------------------- layouts


async def test_one_request_creates_the_whole_plan(server):
    body, entries = await server.plan()
    entries["Info"]["channels"].insert(0, new("a"))
    body["layout"]["categories"].insert(0, new("c", "category", [
        new("v", "voice", text="Talk"), new("t", text="Chat", emoji="💬"), new("n", "announcement", text="News"),
        new("f", "forum", text="Help"), new("s", "stage", text="Show"),
    ], text="Community"))
    status, job = await server.apply(body)
    assert status == 200 and not job["running"] and job["problems"] == []
    assert set(job["created"]) == {"a", "c", "v", "t", "n", "f", "s"} and job["done"] == job["total"]
    # Voice channels go below the others, as Discord shows them.
    assert server.guild.shape() == [
        (None, ["general"]), ("📢┋𝐂𝐨𝐦𝐦𝐮𝐧𝐢𝐭𝐲", ["💬┋𝐂𝐡𝐚𝐭", "📢┋𝐍𝐞𝐰𝐬", "📢┋𝐇𝐞𝐥𝐩", "📢┋𝐓𝐚𝐥𝐤", "📢┋𝐒𝐡𝐨𝐰"]),
        ("Info", [FANCY, "rules", "Lounge"]), ("Games", []),
    ]
    kinds = {c["name"]: c["kind"] for c in (await server.call("GET", "/overview"))[1]["channels"]}
    assert kinds["📢┋𝐍𝐞𝐰𝐬"] == "announcement" and kinds["📢┋𝐇𝐞𝐥𝐩"] == "forum" and kinds["📢┋𝐒𝐡𝐨𝐰"] == "stage"
    assert len(server.sorts) == 1


@pytest.mark.parametrize("sync", [False, True])
async def test_moving_renaming_and_sorting(server, sync):
    body, entries = await server.plan()
    layout = body["layout"]
    layout["categories"].reverse()
    entries["Info"]["channels"].remove(entries["rules"])
    entries["Games"]["channels"].append(entries["rules"])
    layout["top"].clear()
    layout["categories"].append(new("c", "category", [entries["general"]], text="New"))
    entries["Lounge"]["look"] = {**LOOK, "text": "Lounge"}
    status, job = await server.apply({**body, "sync": sync})
    assert status == 200 and job["problems"] == [] and (job["moved"], job["renamed"]) == (2, 1)
    assert server.guild.shape() == [
        ("Games", ["rules"]), ("Info", ["📢┋𝐋𝐨𝐮𝐧𝐠𝐞"]), ("📢┋𝐍𝐞𝐰", ["general"]),
    ]
    assert server.rules.edits[0].get("sync_permissions", False) is sync


async def test_moving_out_of_a_category_never_syncs(server):
    body, entries = await server.plan()
    entries["Info"]["channels"].remove(entries["rules"])
    body["layout"]["top"].append(entries["rules"])
    _, job = await server.apply({**body, "sync": True})
    assert job["moved"] == 1 and server.rules.edits == [{"category": None}]


async def test_renaming_alone_sorts_nothing(server):
    body, entries = await server.plan()
    entries["Games"]["look"] = {**LOOK, "text": "Games"}
    _, job = await server.apply(body)
    assert job["renamed"] == 1 and server.sorts == [] and server.games.name == "📢┋𝐆𝐚𝐦𝐞𝐬"


async def test_a_changed_server_is_not_overwritten(server):
    body, _ = await server.plan()
    body["layout"]["top"].append(new("a"))
    server.guild.make(Text, "made-meanwhile")
    status, answer = await server.apply(body)
    assert status == 409 and "Refresh" in answer["message"] and len(server.guild.channels) == 6


async def test_malformed_layouts_change_nothing(server):
    async def attempt(change):
        body, entries = await server.plan()
        change(body, entries)
        status, answer = await server.apply(body)
        assert status in (400, 409) and answer["message"]

    for change in (
        lambda body, entries: None,                                                      # Nothing to do.
        lambda body, entries: body.update(layout=None),
        lambda body, entries: body.update(sync=1),
        lambda body, entries: body["layout"].update(top=None),
        lambda body, entries: body["layout"]["top"].append(7),
        lambda body, entries: body["layout"]["top"].clear(),                             # Leaves one out.
        lambda body, entries: body["layout"]["top"].append(dict(entries["rules"], key="twice")),
        lambda body, entries: body["layout"]["top"].append(dict(new("a"), id="123")),
        lambda body, entries: body["layout"]["top"].append(dict(new("a"), id=123)),
        lambda body, entries: body["layout"]["top"].append(dict(new("a"), id="²")),
        lambda body, entries: body["layout"]["top"].append(new("")),
        lambda body, entries: body["layout"]["top"].append(new("a", "category")),
        lambda body, entries: body["layout"]["top"].append(new("a", "thread")),
        lambda body, entries: body["layout"]["top"].append(dict(new("a"), look=None)),
        lambda body, entries: body["layout"]["top"].extend([new("a"), new("a")]),
        lambda body, entries: body["layout"]["categories"].append(dict(new("a"), channels=[])),
        lambda body, entries: entries["Games"]["channels"].extend(new(f"k{i}") for i in range(51)),
        lambda body, entries: body["layout"]["top"].extend(new(f"k{i}") for i in range(496)),
    ):
        await attempt(change)
    assert len(server.guild.channels) == 5 and server.sorts == []
    assert (await server.call("POST", "/apply", data=b"{"))[0] == 400
    assert (await server.call("POST", "/apply", []))[0] == 400
    assert (await server.call("POST", "/apply", data=b" " * 600_000))[0] == 413


async def test_missing_permissions_are_found_before_anything_changes(server):
    server.games.deny(server.guild.me, "manage_channels")
    body, entries = await server.plan()
    body["layout"]["top"].append(new("a"))
    entries["Games"]["channels"].append(new("b"))
    status, answer = await server.apply(body)
    assert status == 403 and "Manage Channels in Games" in answer["message"]
    assert len(server.guild.channels) == 5

    server.guild.me.guild_permissions = discord.Permissions.none()
    assert (await server.apply(body))[0] == 403


async def test_failures_are_reported_and_the_rest_goes_on(server):
    server.guild.create_error = {
        FANCY: fakes.forbidden(), "📢┋𝐅𝐨𝐫𝐮𝐦": fakes.http_error(discord.HTTPException, 400, 50024),
    }
    server.rules.error = fakes.http_error(discord.HTTPException, 500)
    body, entries = await server.plan()
    body["layout"]["categories"].append(new("c", "category", [new("child", text="Child")]))
    body["layout"]["top"] += [new("f", "forum", text="Forum"), new("ok", text="Fine")]
    entries["rules"]["look"] = LOOK
    status, job = await server.apply(body)
    assert status == 200 and list(job["created"]) == ["ok"] and job["renamed"] == 0
    assert job["done"] == job["total"] and len(job["problems"]) == 4
    assert any("its category is missing" in text for text in job["problems"])
    assert any("Community" in text for text in job["problems"])
    assert server.guild.shape()[0] == (None, ["general", "📢┋𝐅𝐢𝐧𝐞"])


async def test_only_one_layout_at_a_time_and_unloading_stops_it(server):
    server.rules.delay = 30
    body, entries = await server.plan()
    entries["rules"]["look"] = LOOK
    assert (await server.call("POST", "/apply", body))[1]["running"]
    assert (await server.call("POST", "/apply", body))[0] == 409
    assert "still working" in await server.command("create", server.staff, name="Later")
    service = server.service
    assert await server.doppler.registry.unload("fancychannels")
    assert service._task.done() and server.rules.name == "rules"


async def test_discords_long_waits_are_given_up(server, monkeypatch):
    monkeypatch.setattr(server.service, "ask_discord", lambda request, kind, patience=0: type(
        server.service).ask_discord(request, kind, 0.01))
    server.rules.delay = 30
    answer = await server.command("rename", server.staff, channel=server.rules, name="New")
    assert "10 minutes" in answer and server.rules.name == "rules" and not server.service._renaming


async def test_not_connected_yet(server):
    server.bot.online.clear()
    status, overview = await server.call("GET", "/overview")
    assert status == 200 and overview["connected"] is False and overview["channels"] == []
    assert (await server.apply({"version": "", "layout": {}}))[0] == 503


# ------------------------------------------------------------------- commands


async def test_create_command(server):
    answer = await server.command("create", server.staff, name="Announcements", emoji="📢")
    channel = server.guild.channels[-1]
    assert channel.name == FANCY and channel.mention in answer
    assert "already exists" in await server.command("create", server.staff, name="Announcements", emoji="📢")
    await server.command("create", server.staff, name="Team", type="category", separator="none", letters="small_caps")
    assert server.guild.channels[-1].name == "ᴛᴇᴀᴍ"
    await server.command("create", server.staff, name="Den", type="voice", category=server.games, letters="normal")
    assert server.guild.channels[-1].category is server.games and server.guild.channels[-1].name == "┋Den"
    assert "inside another" in await server.command(
        "create", server.staff, name="No", type="category", category=server.games)


async def test_simultaneous_creation_makes_one_channel(server):
    answers = await asyncio.gather(*(server.command("create", server.staff, name="Same") for _ in range(3)))
    assert sum("✅" in answer for answer in answers) == 1 and len(server.guild.channels) == 6


async def test_rename_command_keeps_what_is_not_given(server):
    await server.command("rename", server.staff, channel=server.rules, emoji="📜", separator="│", letters="bold")
    assert server.rules.name == "📜│𝐫𝐮𝐥𝐞𝐬"
    await server.command("rename", server.staff, channel=server.rules, name="House rules")
    assert server.rules.name == "📜│𝐇𝐨𝐮𝐬𝐞-𝐫𝐮𝐥𝐞𝐬"
    await server.command("rename", server.staff, channel=server.info, letters="script_bold")
    assert server.info.name == "𝓘𝓷𝓯𝓸"


async def test_commands_need_permission_where_it_counts(server):
    member = fakes.Member(server.guild, "Kim")
    assert "You need Manage Channels" in await server.command("create", member, name="Mine")
    server.games.deny(server.staff, "manage_channels")
    assert "You need" in await server.command("create", server.staff, name="Mine", category=server.games)
    assert "You need" in await server.command("rename", server.staff, channel=server.games, name="Mine")
    server.rules.deny(server.guild.me, "manage_channels")
    assert "The bot needs" in await server.command("rename", server.staff, channel=server.rules, name="Mine")
    assert len(server.guild.channels) == 5


async def test_separator_suggestions(server):
    cog = server.bot.get_cog("ChannelsCog")
    everything = await cog.suggest_separator(None, "")
    assert len(everything) == 25 and everything[0].value == "none"
    assert [choice.value for choice in await cog.suggest_separator(None, "~~")] == ["~~"]
    assert [choice.value for choice in await cog.suggest_separator(None, "┋")] == ["┋"]


# --------------------------------------------------------- settings and trust


async def test_settings_are_the_look_new_names_start_with(server):
    status, form = await server.call("GET", "/settings")
    assert status == 200 and [field["key"] for field in form["fields"]] == ["separator", "font", "gap"]
    await server.call("PUT", "/settings", {"values": {"separator": "none", "font": "mono"}})
    await server.command("create", server.staff, name="Code")
    assert server.guild.channels[-1].name == "𝙲𝚘𝚍𝚎"
    await server.service.settings.set("font", "gone")
    assert (await server.service.standard())["font"] == "normal"


async def test_works_untrusted_and_after_reloads(server):
    server.doppler.set_trusted(False)
    assert await server.doppler.registry.reload("fancychannels")
    assert (await server.call("GET", "/overview"))[0] == 404
    assert "✅" in await server.command("create", server.staff, name="Still works")
    server.doppler.set_trusted(True)
    assert await server.doppler.registry.reload("fancychannels")
    assert (await server.call("GET", "/overview"))[0] == 200
