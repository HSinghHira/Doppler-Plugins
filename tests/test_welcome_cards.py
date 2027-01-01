"""Welcome's image cards, and the page they are designed on."""

import asyncio
import base64
import copy
import json
import shutil
import struct
import zlib

import discord
import fakes
import pytest
from conftest import ROOT
from test_welcome import Avatar, Harness, Member

from welcome import card, design, font, png

DESIGN = design.default("welcome")
PERSON = card.person("Robin", "robin", "The Den", 42)
WIDTH, HEIGHT = design.WIDTH, design.HEIGHT


def changed(**parts):
    """The default design with some parts replaced, such as avatar={"show": False}."""
    result = copy.deepcopy(DESIGN)
    for key, value in parts.items():
        result[key] = {**result[key], **value} if isinstance(value, dict) else value
    return result


def plain(color="#102030", texts=(), **parts):
    background = {"kind": "color", "color": color}
    return changed(background=background, dim=0, avatar={"show": False}, texts=list(texts), **parts)


def line(text="{name}", **parts):
    return {**DESIGN["texts"][0], "text": text, "shadow": False, **parts}


def pixels(picture):
    width, height, data = png.decode(picture)
    assert (width, height) == (WIDTH, HEIGHT)
    return lambda x, y: tuple(data[(y * WIDTH + x) * 3:][:3])


def raw_png(width, height, depth, color, rows, *extra, interlace=0):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, interlace)
    chunks = [chunk(b"IHDR", header), *(chunk(*item) for item in extra), chunk(b"IDAT", zlib.compress(rows))]
    return png.SIGNATURE + b"".join(chunks) + chunk(b"IEND", b"")


# ----------------------------------------------------------------- pictures


def test_png_round_trip():
    rgb = bytes((x * 7 + y * 13 + channel * 50) % 256 for y in range(9) for x in range(11) for channel in range(3))
    assert png.decode(png.encode(11, 9, rgb)) == (11, 9, rgb)


def test_png_row_filters():
    # The same two rows, written with each filter: 10 20 30 | 40 50 60, then 11 22 33 | 44 55 66.
    first = bytes([0, 10, 20, 30, 40, 50, 60])
    expected = bytes([10, 20, 30, 40, 50, 60, 11, 22, 33, 44, 55, 66])
    for second in (
        [1, 11, 22, 33, 33, 33, 33], [2, 1, 2, 3, 4, 5, 6],
        [3, 6, 12, 18, 19, 19, 20], [4, 1, 2, 3, 4, 5, 6],
    ):
        assert png.decode(raw_png(2, 2, 8, 2, first + bytes(second)))[2] == expected, second[0]


def test_png_kinds():
    black_white = png.decode(raw_png(3, 1, 1, 0, b"\0\xa0"))[2]
    assert black_white == b"\xff\xff\xff\0\0\0\xff\xff\xff"
    palette = png.decode(raw_png(2, 1, 8, 3, b"\0\0\1", (b"PLTE", bytes(range(6))), (b"tRNS", b"\0")), (9, 9, 9))[2]
    assert palette == bytes([9, 9, 9, 3, 4, 5])
    see_through = png.decode(raw_png(2, 1, 8, 6, bytes([0, 200, 0, 0, 255, 200, 0, 0, 0])), (1, 2, 3))[2]
    assert see_through == bytes([200, 0, 0, 1, 2, 3])
    assert png.decode(raw_png(1, 1, 16, 2, bytes([0, 1, 99, 2, 99, 3, 99])))[2] == bytes([1, 2, 3])


@pytest.mark.parametrize("data", [
    b"", b"GIF89a", png.SIGNATURE, raw_png(2, 2, 8, 2, b"\0"), raw_png(1, 1, 8, 2, b"\7\0\0\0"),
    raw_png(1, 1, 8, 3, b"\0\5", (b"PLTE", b"abc")), raw_png(1, 1, 8, 2, b"\0\0\0\0", interlace=1),
    raw_png(1, 1, 3, 2, b"\0\0\0\0"), raw_png(60000, 60000, 8, 2, b"\0"), raw_png(0, 1, 8, 2, b""),
    png.encode(4, 4, bytes(48))[:-30],
])
def test_bad_png_is_refused(data):
    with pytest.raises(png.ImageError):
        png.decode(data)


def test_fonts_have_their_licence_and_draw():
    for name, (file, _) in font.FONTS.items():
        licence = font.FOLDER / f"{file.split('-')[0]}-OFL.txt"
        assert "SIL OPEN FONT LICENSE" in licence.read_text(encoding="utf-8")
        *_, mask = font.draw("Hello, Wörld 42", name, 40)
        assert max(mask) == 255 and 0 < font.measure("i", name, 40) <= font.measure("W", name, 40)


def test_letters_land_where_they_should():
    letter = line("I", x=500, y=180, size=100, font="rounded")
    draw = pixels(card.render(plain("#000000", [letter]), PERSON, (1, 1, b"abc")))
    assert draw(500, 180) == (255, 255, 255)
    assert draw(470, 180) == draw(530, 180) == draw(500, 120) == draw(500, 240) == (0, 0, 0)


def test_names():
    assert card.person("Żaneta", "zan", "x", 1)["name"] == "Żaneta"
    assert card.person("𝓡𝓸𝓫𝓲𝓷 🎉", "robin", "x", 1)["name"] == "𝓡𝓸𝓫𝓲𝓷 🎉"
    # Letters that no font here has: the username is always plain.
    for name in ("李雷", "🎉🎉", "علي", "Ann 李"):
        assert card.person(name, "someone", "x", 1)["name"] == "someone"
    assert font.missing("a🎉") == {"🎉"}
    assert font.measure("𝓡𝓸𝓫", "sans", 20) == font.measure("Rob", "sans", 20)


def test_long_text_is_made_to_fit():
    assert font.fit("Robin", "sans", 40, 500) == ("Robin", 40)
    text, size = font.fit("A rather long name", "sans", 40, 300)
    assert text == "A rather long name" and 20 <= size < 40 and font.measure(text, "sans", size) <= 300.01
    text, size = font.fit("W" * 60, "sans", 40, 300)
    assert text.endswith("…") and size == 20 and font.measure(text, "sans", size) <= 300


def test_every_layout_sample_and_shape_can_be_drawn():
    avatar = card.sample_avatar("juno")
    for layout in (*design.LAYOUTS.values(), {"design": design.default("goodbye")}):
        checked = design.clean(layout["design"], card.SAMPLES, font.FONTS, ())
        assert checked == layout["design"]
        assert card.render(checked, PERSON, avatar)
    for name in card.SAMPLES:
        assert len(card.sample_background(name)) == WIDTH * HEIGHT * 3
    # Over every edge at once.
    for shape in design.SHAPES:
        for x, y in ((0, 0), (WIDTH, HEIGHT)):
            wild = changed(
                avatar={"shape": shape, "x": x, "y": y, "size": 320, "ring": 24}, panel=90,
                texts=[line("Hello", x=x, y=y, size=140, align=align) for align in design.ALIGNMENTS],
            )
            assert card.render(wild, PERSON, avatar)


def test_background_and_picture():
    draw = pixels(card.render(plain("#102030"), PERSON, (1, 1, b"abc")))
    assert draw(0, 0) == draw(999, 359) == (0x10, 0x20, 0x30)
    gradient = {"kind": "gradient", "color": "#000000", "color2": "#ffffff"}
    for direction, low, high in (
        ("right", (0, 300), (999, 0)), ("down", (900, 0), (0, 359)), ("diagonal", (0, 0), (999, 359)),
    ):
        draw = pixels(card.render(changed(
            background={**gradient, "direction": direction}, dim=0, avatar={"show": False}, texts=[]
        ), PERSON, (1, 1, b"abc")))
        assert max(draw(*low)) <= 1 and min(draw(*high)) >= 254
    face = {"show": True, "x": 500, "y": 180, "size": 100, "ring": 10, "ring_color": "#00ff00"}
    chosen = plain("#000000")
    for shape, corner in (("circle", (0, 0, 0)), ("square", (255, 0, 0))):
        chosen["avatar"] = {**face, "shape": shape}
        draw = pixels(card.render(chosen, PERSON, (1, 1, b"\xff\0\0")))
        assert draw(500, 180) == (255, 0, 0) and draw(445, 180) == (0, 255, 0) and draw(452, 132) == corner


@pytest.mark.parametrize("broken", [
    None, [], {}, changed(dim=True), changed(dim=91), changed(dim="5"), changed(dim=float("nan")),
    changed(background={"kind": "url"}), changed(background={"sample": "../x"}), changed(background={"color": "red"}),
    changed(background={"kind": "upload", "upload": "gone"}), changed(background={"kind": "upload", "upload": []}),
    changed(avatar={"size": 5000}), changed(avatar={"shape": []}), changed(avatar={"show": 1}),
    changed(texts="x"), changed(texts=[line()] * 7), changed(texts=[line("x" * 121)]), changed(texts=[line(5)]),
    changed(texts=[line(font="comic")]), changed(texts=[line(size=1)]), changed(texts=[None]),
])
def test_bad_designs_are_refused(broken):
    with pytest.raises(design.DesignError):
        design.clean(broken, card.SAMPLES, font.FONTS, ())


# ------------------------------------------------------------------- plugin


class CardHarness(Harness):
    async def call(self, method, path, body=None):
        async with self.http.request(method, f"/welcome{path}", json=body) as response:
            return response.status, await response.json()


@pytest.fixture
async def welcome(doppler, http):
    harness = CardHarness(doppler)
    harness.http = http
    doppler.install(ROOT / "welcome")
    assert await doppler.registry.load("welcome"), doppler.registry.errors
    await harness.set(welcome_channel_id=harness.hello, goodbye_channel_id=harness.bye)
    return harness


def attached(message):
    message.file.fp.seek(0)
    return message.file.fp.read()


async def test_image_cards_are_posted(welcome):
    member = await welcome.join()
    (message,) = welcome.hello.messages
    assert message.content == f"Welcome to **The Den**, {member.mention}!" and message.embed is None
    assert message.file.filename == "welcome.png" and message.file.description == "Welcome card for robin"
    expected = card.render(DESIGN, card.person("Robin", "robin", "The Den", 42), png.decode(Avatar.data))
    assert attached(message) == expected
    await welcome.leave(member)
    assert welcome.bye.messages[0].file.filename == "goodbye.png"
    assert member.display_avatar.reads == 1


async def test_goodbye_style(welcome):
    await welcome.set(goodbye_style="text")
    await welcome.leave(await welcome.join())
    assert welcome.hello.messages[0].file and welcome.bye.messages[0].file is None
    welcome.bye.deny(welcome.guild.me, "attach_files")
    assert "Attach Files" not in await welcome.command("status")
    welcome.hello.deny(welcome.guild.me, "attach_files")
    assert "missing: Attach Files" in await welcome.command("status")


@pytest.mark.parametrize("problem", [b"not a picture", fakes.not_found(), TimeoutError()])
async def test_an_unavailable_profile_picture_does_not_stop_the_card(welcome, problem):
    member = Member(welcome.guild, "Robin")
    member.display_avatar.data = problem
    welcome.guild.members.append(member)
    await welcome.event("member_join", member)
    assert welcome.hello.messages[0].file


async def test_the_text_is_posted_when_drawing_fails(welcome, monkeypatch):
    async def fail(*arguments):
        raise RuntimeError("broken")

    monkeypatch.setattr(welcome.service.cards, "for_member", fail)
    await welcome.join()
    (message,) = welcome.hello.messages
    assert message.content and message.file is None


async def test_preview_command_shows_the_image(welcome):
    cog = welcome.bot.get_cog("WelcomeCog")
    shown = await welcome.service.preview("welcome", welcome.admin)
    assert shown["file"].filename == "welcome.png" and cog


async def test_updating_from_the_first_version(welcome):
    """What 1.0.0 left behind: its tables, and a stored value for each of its settings."""
    await welcome.set(style="card", welcome_message="Hi {name}", card_color="#ff0000")
    db = welcome.plugin.ctx.db
    await db.executescript("DROP TABLE designs; DROP TABLE backgrounds; PRAGMA user_version = 1;")
    await welcome.store.start(5, 6)
    assert await welcome.registry.reload("welcome"), welcome.registry.errors
    assert (await welcome.store.get(5))["joined_at"] == 6
    member = await welcome.join()
    await welcome.leave(member)
    for message in (welcome.hello.messages[0], welcome.bye.messages[0]):
        assert message.file is None and message.embed.color.value == 0xFF0000
    assert welcome.greeted == ["Hi Robin"]


async def test_designs_are_saved_for_each_card(welcome):
    status, start = await welcome.call("GET", "/designer")
    assert status == 200 and start["designs"] == {kind: design.default(kind) for kind in design.KINDS}
    assert len(start["samples"]) == 8 and start["samples"][0]["thumbnail"].startswith("data:image/png;base64,")
    mine = plain("#123456")
    status, body = await welcome.call("PUT", "/design", {"kind": "goodbye", "design": {**mine, "extra": 1}})
    assert status == 200 and body["design"] == mine
    assert await welcome.registry.reload("welcome")
    designs = (await welcome.call("GET", "/designer"))[1]["designs"]
    assert designs == {"welcome": DESIGN, "goodbye": mine}
    await welcome.leave(await welcome.join())
    assert pixels(attached(welcome.bye.messages[0]))(5, 5) == (0x12, 0x34, 0x56)
    for bad in ({}, {"kind": "other", "design": mine}, {"kind": "welcome"}, {"kind": [], "design": mine}, []):
        assert (await welcome.call("PUT", "/design", bad))[0] == 400


async def test_preview_is_the_picture_that_is_posted(welcome):
    member = await welcome.join()
    body = {"kind": "welcome", "design": DESIGN, "member": str(member.id)}
    status, shown = await welcome.call("POST", "/preview", body)
    assert status == 200 and shown["left_out"] == ""
    assert shown["message"] == "Welcome to **The Den**, @Robin!"
    assert base64.b64decode(shown["image"].split(",")[1]) == attached(welcome.hello.messages[0])
    assert len(welcome.hello.messages) == 1

    sample = {"kind": "welcome", "design": changed(texts=[line("Hi 🎉 {name}")]), "sample": "otis", "name": "Zoë"}
    status, shown = await welcome.call("POST", "/preview", sample)
    assert status == 200 and shown["left_out"] == "🎉" and "@Zoë" in shown["message"]
    for bad in ({"member": "5"}, {"member": 5}, {"member": "x"}, {"sample": "x"}, {"sample": []}, {"name": "x" * 33},
                {"design": None}):
        assert (await welcome.call("POST", "/preview", {**body, **bad}))[0] in (400, 404), bad


async def test_finding_members(welcome):
    await welcome.join("Zoë")
    await welcome.join("Zoo Bot", bot=True)
    status, body = await welcome.call("GET", "/members?q=zo")
    assert status == 200 and [member["name"] for member in body["members"]] == ["Zoë"]
    assert isinstance(body["members"][0]["id"], str) and body["more"] is False
    welcome.bot.online.clear()
    assert (await welcome.call("GET", "/members"))[0] == 503
    assert (await welcome.call("GET", "/overview"))[1]["connected"] is False
    assert (await welcome.call("POST", "/preview", {"kind": "welcome", "design": DESIGN}))[0] == 200
    welcome.bot.online.set()


def upload_of(color):
    return base64.b64encode(png.encode(WIDTH, HEIGHT, bytes(color) * (WIDTH * HEIGHT))).decode()


async def test_own_backgrounds(welcome):
    status, body = await welcome.call("POST", "/backgrounds", {"name": " My\n picture ", "data": upload_of((1, 2, 3))})
    assert status == 200 and [item["name"] for item in body["uploads"]] == ["My picture"]
    upload = body["id"]
    mine = changed(background={"kind": "upload", "upload": upload}, dim=0, avatar={"show": False}, texts=[])
    assert (await welcome.call("PUT", "/design", {"kind": "welcome", "design": mine}))[0] == 200
    assert await welcome.registry.reload("welcome")
    await welcome.join()
    assert pixels(attached(welcome.hello.messages[0]))(500, 100) == (1, 2, 3)

    status, body = await welcome.call("POST", "/backgrounds/delete", {"id": upload})
    assert status == 400 and "welcome card uses" in body["message"]
    await welcome.call("PUT", "/design", {"kind": "welcome", "design": DESIGN})
    assert (await welcome.call("POST", "/backgrounds/delete", {"id": upload})) == (200, {"uploads": []})
    assert not list(welcome.service.cards.folder.iterdir())
    assert (await welcome.call("POST", "/backgrounds/delete", {"id": upload}))[0] == 400
    assert (await welcome.call("PUT", "/design", {"kind": "welcome", "design": mine}))[0] == 400


async def test_a_lost_background_file_is_replaced_by_its_colour(welcome):
    _, body = await welcome.call("POST", "/backgrounds", {"name": "x", "data": upload_of((1, 2, 3))})
    background = {"kind": "upload", "upload": body["id"], "color": "#0a0b0c"}
    mine = changed(background=background, dim=0, avatar={"show": False}, texts=[])
    await welcome.call("PUT", "/design", {"kind": "welcome", "design": mine})
    shutil.rmtree(welcome.service.cards.folder)
    assert await welcome.registry.reload("welcome")
    await welcome.join()
    assert pixels(attached(welcome.hello.messages[0]))(0, 0) == (10, 11, 12)


async def test_bad_uploads_are_refused(welcome):
    small = base64.b64encode(png.encode(2, 2, bytes(12))).decode()
    for data in (None, 5, "", "%%%", "aGVsbG8=", small):
        assert (await welcome.call("POST", "/backgrounds", {"name": "x", "data": data}))[0] == 400
    # More than the 1 MB that aiohttp reads by default is fine, more than the plugin's own limit is not.
    noise = base64.b64encode(png.encode(WIDTH, HEIGHT, bytes(range(251)) * 4303 + bytes(27), level=0)).decode()
    assert len(noise) > 1024**2
    assert (await welcome.call("POST", "/backgrounds", {"name": "x", "data": noise}))[0] == 200
    assert (await welcome.call("POST", "/backgrounds", {"name": "x", "data": "A" * 4 * 1024**2}))[0] == 413
    good = upload_of((0, 0, 0))
    results = await asyncio.gather(*(
        welcome.call("POST", "/backgrounds", {"name": "x", "data": good}) for _ in range(13)
    ))
    assert sorted(status for status, _ in results) == [200] * 11 + [400] * 2


async def test_settings_are_on_the_page(welcome):
    status, body = await welcome.call("GET", "/settings")
    keys = [field["key"] for field in body["fields"]]
    assert status == 200 and keys == [setting.key for setting in type(welcome.plugin).SETTINGS if not setting.hidden]
    (entry,) = await welcome.registry.describe()
    assert entry["settings_schema"] == []
    status, body = await welcome.call("PUT", "/settings", {"values": {"style": "text", "welcome_channel_id": "0"}})
    assert status == 200 and body["problems"] == 0
    assert (await welcome.call("GET", "/overview"))[1]["on"] == {"welcome": False, "goodbye": True}
    assert (await welcome.call("PUT", "/settings", {"values": {"style": "x"}}))[0] == 400


async def test_untrusted_source_keeps_the_generated_form(welcome):
    welcome.doppler.set_trusted(False)
    assert await welcome.registry.reload("welcome")
    (entry,) = await welcome.registry.describe()
    assert len(entry["settings_schema"]) == sum(not setting.hidden for setting in type(welcome.plugin).SETTINGS)
    await welcome.join()
    assert welcome.hello.messages[0].file


def test_page_only_uses_designs_the_server_accepts():
    """The text that the page adds itself."""
    page = (ROOT / "welcome" / "page.html").read_text(encoding="utf-8")
    added = page.split("texts.push(", 1)[1].split(");", 1)[0]
    for key in DESIGN["texts"][0]:
        added = added.replace(f"{key}: ", f'"{key}": ')
    design.clean(changed(texts=[json.loads(added.replace("'", '"'))]), card.SAMPLES, font.FONTS, ())


def test_discord_file_description_is_supported():
    assert discord.File(__file__, description="x").description == "x"
