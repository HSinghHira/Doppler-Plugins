import asyncio
import json
import time
from urllib.parse import urlsplit

import discord
import fakes
import pytest
from aiohttp import web as aioweb
from aiohttp.test_utils import TestServer
from conftest import ROOT

HOUR, DAY = 3600, 86400
CHANNEL = "UC" + "a" * 22


def iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def rss(*items, title="The Blog", extra=""):
    """Items are (id, title, time) or (id, title, None)."""
    entries = "".join(
        f"<item><guid isPermaLink='false'>{i}</guid><title>{t}</title><link>https://blog.example/{i}</link>"
        + (f"<pubDate>{time.strftime('%a, %d %b %Y %H:%M:%S GMT', time.gmtime(at))}</pubDate>" if at else "")
        + "</item>" for i, t, at in items
    )
    return f"<?xml version='1.0'?><rss version='2.0'><channel><title>{title}</title>{extra}{entries}</channel></rss>"


class Harness:
    """Drives Social Alerts through its endpoints, commands and checks. `net` answers instead of the internet."""

    def __init__(self, doppler, http):
        self.doppler, self._http = doppler, http
        self.bot, self.guild, self.registry = doppler.bot, doppler.guild, doppler.registry
        self.news = self.guild.channel("news")
        self.role = self.guild.role("Fans")
        self.guild.me.guild_permissions = discord.Permissions.all()
        self.admin = fakes.Member(self.guild, "Sam", manage_guild=True)
        self.net, self.requests = {}, []
        self.now = time.time()

    plugin = property(lambda self: self.registry.loaded["socialalerts"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    messages = property(lambda self: self.news.messages)

    async def prepare(self):
        """Stop the clock and unplug the network."""
        self.plugin._background.cancel()
        await asyncio.gather(self.plugin._background, return_exceptions=True)
        web = type(self.service.web)
        module = __import__(web.__module__, fromlist=["Answer"])

        async def request(method, url, limit, **options):
            parts = urlsplit(url)
            self.requests.append((method, url, options))
            answer = self.net.get(parts.hostname + parts.path, 404)
            answer = answer(options) if callable(answer) else answer
            if isinstance(answer, Exception):
                raise answer
            status, body = (answer, "{}") if isinstance(answer, int) else (200, answer)
            body = body if isinstance(body, str) else json.dumps(body)
            return module.Answer(status, {}, body.encode(), url)

        self.service.web._request = request
        self.source_error = module.SourceError
        return self

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/socialalerts{path}", **options) as response:
            return response.status, await response.json()

    async def add(self, platform, link, expect=200, **alert):
        status, body = await self.call("POST", "/alerts/save", {
            "id": None, "platform": platform, "link": link, "alert": {"channel_id": str(self.news.id), **alert},
        })
        assert status == expect, body
        return body

    async def feed(self, *items, **alert):
        """Follow a blog that already has these items, and look at it once."""
        self.net["blog.example/feed"] = rss(*items)
        await self.add("rss", "https://blog.example/feed", **alert)
        await self.check(0)
        assert self.messages == []

    async def check(self, later=HOUR):
        self.now += later
        await self.service.tick(self.now)

    async def overview(self):
        return (await self.call("GET", "/overview"))[1]

    async def problem(self):
        return (await self.overview())["alerts"][0]["problem"]

    async def command(self, name, user=None, **arguments):
        cog = self.bot.get_cog("AlertsCog")
        command = {command.name: command for command in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(user or self.admin, self.news)
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last


@pytest.fixture
async def alerts(doppler, http):
    doppler.install(ROOT / "socialalerts")
    assert await doppler.registry.load("socialalerts"), doppler.registry.errors
    return await Harness(doppler, http).prepare()


# ------------------------------------------------------------------ lifecycle

async def test_reloading_leaves_nothing_behind(alerts):
    for _ in range(2):
        background, web = alerts.plugin._background, alerts.service.web
        assert await alerts.registry.reload("socialalerts")
        assert background.done() and web._closed
        assert [command.name for command in alerts.bot.tree.get_commands()] == ["alerts"]


async def test_unloading_does_not_wait_for_slow_websites(alerts):
    async def never(*args, **options):
        await asyncio.sleep(0.2)
        raise alerts.source_error("closed")

    alerts.service.web._request = never
    adding = asyncio.create_task(alerts.call("POST", "/alerts/save", {
        "platform": "rss", "link": "https://slow.example", "alert": {"channel_id": str(alerts.news.id)}}))
    await asyncio.sleep(0.05)
    assert await alerts.registry.unload("socialalerts")
    assert (await adding)[0] == 502


async def test_untrusted_source_works_with_commands(alerts):
    alerts.doppler.set_trusted(False)
    assert await alerts.registry.reload("socialalerts")
    await alerts.prepare()
    alerts.net["blog.example/feed"] = rss(("1", "Old", alerts.now - HOUR))
    assert "The Blog" in await alerts.command("add", link="https://blog.example/feed", channel=alerts.news)
    (entry,) = await alerts.registry.describe()
    assert "youtube_key" in [field["key"] for field in entry["settings_schema"]]


async def test_failed_setup_can_be_tried_again(alerts):
    await alerts.plugin.ctx.db.execute("PRAGMA user_version = 99")
    assert not await alerts.registry.reload("socialalerts")
    assert alerts.bot.get_cog("AlertsCog") is None


# --------------------------------------------------------------- what is new

async def test_only_new_posts_are_announced_once_and_in_order(alerts):
    await alerts.feed(("1", "Old", alerts.now - DAY), ("2", "Undated", None))
    alerts.net["blog.example/feed"] = rss(
        ("4", "Newer", alerts.now + 200), ("3", "New", alerts.now + 100), ("1", "Old", alerts.now - DAY))
    await alerts.check()
    await alerts.check()
    assert [message.embed.title for message in alerts.messages] == ["New", "Newer"]
    assert alerts.messages[0].content == "New from **The Blog**: New"
    assert alerts.messages[0].embed.url == "https://blog.example/3"
    # Survives a restart.
    assert await alerts.registry.reload("socialalerts")
    await alerts.prepare()
    await alerts.check()
    assert len(alerts.messages) == 2


async def test_older_posts_that_come_back_are_ignored(alerts):
    await alerts.feed(("9", "Kept", alerts.now - 100))
    alerts.net["blog.example/feed"] = rss(("9", "Kept", alerts.now - 100), ("8", "Was cut off", alerts.now - 200))
    await alerts.check()
    assert alerts.messages == []


async def test_long_absence_does_not_flood(alerts):
    await alerts.feed()
    week = [(str(n), f"Post {n}", alerts.now + n * HOUR) for n in range(1, 169)][::-1]
    alerts.net["blog.example/feed"] = rss(*week)
    await alerts.check(7 * DAY)
    assert [message.embed.title for message in alerts.messages] == [f"Post {n}" for n in range(164, 169)]
    await alerts.check()
    assert len(alerts.messages) == 5


async def test_posts_from_before_the_first_answer_are_not_lost(alerts):
    """YouTube's feed can be down while somebody adds an alert."""
    await alerts.feed()
    alert = (await alerts.store.all())[0]
    await alerts.store.restart(alert["id"], int(alerts.now))
    alerts.net["blog.example/feed"] = alerts.source_error("down")
    await alerts.check()
    alerts.net["blog.example/feed"] = rss(("2", "Meanwhile", alerts.now - 60), ("1", "Before", alerts.now - 2 * HOUR))
    await alerts.check()
    assert [message.embed.title for message in alerts.messages] == ["Meanwhile"]


async def test_pausing_skips_what_appears_meanwhile(alerts):
    await alerts.feed()
    ident = (await alerts.overview())["alerts"][0]["id"]
    assert (await alerts.call("POST", "/alerts/save", {"id": ident, "alert": {"enabled": False}}))[0] == 200
    alerts.net["blog.example/feed"] = rss(("1", "Missed", alerts.now - 5))
    await alerts.check()
    assert (await alerts.call("POST", "/alerts/save", {"id": ident, "alert": {"enabled": True}}))[0] == 200
    await alerts.check()
    assert alerts.messages == []


async def test_failed_posts_are_tried_again(alerts):
    await alerts.feed()
    alerts.net["blog.example/feed"] = rss(("1", "Hello", alerts.now + 1))
    alerts.news.deny(alerts.guild.me, "embed_links")
    await alerts.check()
    assert alerts.messages == [] and "Embed Links" in await alerts.problem()
    alerts.news.denied = {}
    alerts.news.send_error = fakes.http_error(discord.DiscordServerError, 503)
    await alerts.check()
    assert "503" in await alerts.problem()
    alerts.news.send_error = None
    await alerts.check()
    assert len(alerts.messages) == 1 and await alerts.problem() is None


async def test_a_post_discord_refuses_does_not_block_the_next(alerts):
    await alerts.feed()
    alerts.net["blog.example/feed"] = rss(("1", "Bad", alerts.now + 1))
    alerts.news.send_error = fakes.http_error(discord.HTTPException, 400)
    await alerts.check()
    alerts.news.send_error = None
    await alerts.check()
    assert alerts.messages == []


async def test_failures_slow_down_and_are_reported(alerts):
    await alerts.feed()
    alerts.net["blog.example/feed"] = alerts.source_error("blog.example is down.")
    alerts.requests.clear()
    for _ in range(12):  # Two hours, at 10 minutes each.
        await alerts.check(600)
    assert 4 <= len(alerts.requests) <= 6
    assert (await alerts.problem()).startswith("blog.example is down.")
    alerts.net["blog.example/feed"] = alerts.source_error("Wait.", retry_after=6 * HOUR)
    await alerts.check(HOUR)
    alerts.requests.clear()
    await alerts.check(5 * HOUR)
    assert alerts.requests == []


async def test_unexpected_answers_do_not_stop_other_platforms(alerts, monkeypatch):
    await alerts.feed()
    alerts.net["public.api.bsky.app/xrpc/app.bsky.actor.getProfile"] = {"did": "did:plc:a", "handle": "a.b"}
    await alerts.add("bluesky", "a.b")

    async def broken(keys):
        raise KeyError("surprise")

    monkeypatch.setattr(alerts.service.platforms["bluesky"], "fetch_many", broken)
    alerts.net["blog.example/feed"] = rss(("1", "Hello", alerts.now + 1))
    await alerts.check()
    assert len(alerts.messages) == 1


async def test_deleted_while_checking(alerts):
    await alerts.feed()
    ident = (await alerts.overview())["alerts"][0]["id"]
    alerts.net["blog.example/feed"] = rss(("1", "Hello", alerts.now + 1))
    assert (await alerts.call("POST", "/alerts/delete", {"id": ident}))[0] == 200
    await alerts.service._process(alerts.service.platforms["rss"], int(ident), [], int(alerts.now))
    await alerts.store.mark(int(ident), ["1"])
    assert await alerts.store.seen(int(ident)) == {}


async def test_two_channels_share_one_request(alerts):
    await alerts.feed()
    other = alerts.guild.channel("other")
    await alerts.add("rss", "https://blog.example/feed", channel_id=str(other.id))
    alerts.net["blog.example/feed"] = rss(("1", "Hello", alerts.now + 1))
    await alerts.check()
    alerts.net["blog.example/feed"] = rss(("2", "Again", alerts.now + 1), ("1", "Hello", alerts.now - HOUR))
    alerts.requests.clear()
    await alerts.check()
    assert len(alerts.requests) == 1 and other.messages[-1].embed.title == "Again"


# ------------------------------------------------------------------- messages

async def test_strangers_cannot_format_or_notify(alerts):
    await alerts.feed(mention="everyone", text="{title} {name} {title}")
    alerts.net["blog.example/feed"] = rss(("1", "@everyone **x** {name} https://evil.example", alerts.now + 1))
    await alerts.check()
    (message,) = alerts.messages
    body = message.content.removeprefix("@everyone ")
    assert "@everyone" not in body and "**" not in body and "://" not in body and "{name}" in body
    assert message.allowed_mentions.to_dict() == {"parse": ["everyone"]}


async def test_role_and_link_style(alerts):
    await alerts.feed(mention=str(alerts.role.id), style="link", text="Look: {title}")
    alerts.net["blog.example/feed"] = rss(("1", "Hello", alerts.now + 1))
    await alerts.check()
    (message,) = alerts.messages
    assert message.content == f"<@&{alerts.role.id}> Look: Hello\nhttps://blog.example/1" and message.embed is None
    assert message.allowed_mentions.to_dict() == {"parse": [], "roles": [alerts.role.id]}
    alerts.role.mentionable = False
    alerts.news.deny(alerts.guild.me, "mention_everyone")
    assert "mentionable" in await alerts.problem()
    alerts.guild.roles.remove(alerts.role)
    assert "no longer exists" in await alerts.problem()


async def test_a_card_has_only_one_preview(alerts):
    await alerts.feed(text="[{title}]({url})")
    alerts.net["blog.example/feed"] = rss(("1", "Hello", alerts.now + 1))
    await alerts.check()
    assert alerts.messages[0].content == "[Hello](<https://blog.example/1>)"


async def test_posting_the_newest_notifies_nobody(alerts):
    alerts.net["blog.example/feed"] = rss(("1", "Hello", alerts.now - 5))
    await alerts.add("rss", "https://blog.example/feed", mention="everyone")
    ident = (await alerts.overview())["alerts"][0]["id"]
    status, body = await alerts.call("POST", "/alerts/test", {"id": ident})
    assert status == 200 and "#news" in body["message"]
    (message,) = alerts.messages
    assert "@everyone" not in message.content and message.allowed_mentions.to_dict() == {"parse": []}


# ------------------------------------------------------------------- streams

def twitch(alerts, stream=None):
    alerts.net["id.twitch.tv/oauth2/token"] = {"access_token": "app-token", "expires_in": 5000000}
    alerts.net["api.twitch.tv/helix/users"] = lambda options: {"data": [
        {"id": "77", "login": "robin", "display_name": "Robin", "profile_image_url": "https://cdn.example/r.png"}]
        if ("login", "robin") in options["params"] else []}
    alerts.net["api.twitch.tv/helix/streams"] = {"data": [{
        "id": stream, "user_id": "77", "user_login": "robin", "title": "Speedrun", "game_name": "Portal 2",
        "started_at": iso(alerts.now), "thumbnail_url": "https://cdn.example/{width}x{height}.jpg"}] if stream else []}


async def test_twitch(alerts):
    twitch(alerts)
    await alerts.add("twitch", "https://www.twitch.tv/robin", expect=400)  # No key yet.
    await alerts.set(twitch_client_id="id", twitch_client_secret="hidden")
    await alerts.add("twitch", "https://www.twitch.tv/Robin?x=1")
    await alerts.add("twitch", "nobody_here", expect=400)
    await alerts.check(0)
    twitch(alerts, "s1")
    for _ in range(3):
        await alerts.check(120)
    (message,) = alerts.messages
    assert message.content == "**Robin** is live on Twitch!"
    assert message.embed.title == "Speedrun" and message.embed.fields[0].value == "Portal 2"
    assert message.embed.image.url.startswith("https://cdn.example/1280x720.jpg?t=")
    assert (await alerts.overview())["alerts"][0]["live"]
    # Interrupted for a moment: Twitch counts it as another stream, people do not.
    twitch(alerts, "s2")
    await alerts.check(120)
    twitch(alerts)
    await alerts.check(120)
    assert len(alerts.messages) == 1
    twitch(alerts, "s3")
    await alerts.check(3 * HOUR)
    assert len(alerts.messages) == 2


async def test_stream_announcement_is_retried(alerts):
    twitch(alerts)
    await alerts.set(twitch_client_id="id", twitch_client_secret="hidden")
    await alerts.add("twitch", "robin")
    await alerts.check(0)
    twitch(alerts, "s1")
    alerts.news.send_error = fakes.forbidden()
    await alerts.check(120)
    alerts.news.send_error = None
    await alerts.check(120)
    assert len(alerts.messages) == 1


async def test_already_live_when_added(alerts):
    alerts.now -= HOUR
    twitch(alerts, "s1")
    await alerts.set(twitch_client_id="id", twitch_client_secret="hidden")
    await alerts.add("twitch", "robin")
    await alerts.check(HOUR)
    await alerts.check(120)
    assert alerts.messages == []


async def test_expired_token_is_replaced_once(alerts):
    twitch(alerts)
    await alerts.set(twitch_client_id="id", twitch_client_secret="hidden")
    await alerts.add("twitch", "robin")
    alerts.requests.clear()
    alerts.net["api.twitch.tv/helix/streams"] = 401
    await alerts.check()
    assert [url for method, url, _ in alerts.requests if method == "POST"] == ["https://id.twitch.tv/oauth2/token"]
    assert len(alerts.requests) == 3


async def test_kick(alerts):
    def channels(live):
        return {"data": [{"broadcaster_user_id": 5, "slug": "robin", "stream_title": "Ranked",
                          "category": {"name": "Chess"}, "stream": {
                              "is_live": live, "start_time": iso(alerts.now), "thumbnail": "https://cdn.example/k.jpg"}}]}

    alerts.net["id.kick.com/oauth/token"] = {"access_token": "app-token", "expires_in": 5000}
    alerts.net["api.kick.com/public/v1/channels"] = channels(False)
    alerts.net["api.kick.com/public/v1/users"] = {"data": [{"name": "Robin", "profile_picture": "https://cdn.example/r"}]}
    await alerts.set(kick_client_id="id", kick_client_secret="hidden")
    await alerts.add("kick", "https://kick.com/robin")
    await alerts.add("kick", "https://kick.com/somebody", expect=400)
    await alerts.check(0)
    alerts.net["api.kick.com/public/v1/channels"] = channels(True)
    await alerts.check(120)
    await alerts.check(120)
    (message,) = alerts.messages
    assert message.content == "**Robin** is live on Kick!" and message.embed.fields[0].value == "Chess"


# --------------------------------------------------------------------- posts

def youtube_feed(*videos):
    entries = "".join(
        f"<entry><id>yt:video:{v}</id><yt:videoId>{v}</yt:videoId><title>{v} title</title>"
        f"<link rel='alternate' href='https://www.youtube.com/{'shorts/' if short else 'watch?v='}{v}'/>"
        f"<published>{iso(at)}</published><media:group><media:title>x</media:title>"
        f"<media:thumbnail url='https://i.example/{v}.jpg'/></media:group></entry>" for v, short, at in videos)
    return ("<feed xmlns:yt='http://www.youtube.com/xml/schemas/2015' xmlns:media='http://search.yahoo.com/mrss/' "
            f"xmlns='http://www.w3.org/2005/Atom'><title>Robin</title>{entries}</feed>")


async def test_youtube_without_a_key(alerts):
    alerts.net["www.youtube.com/@robin"] = (
        f'<html><link rel="canonical" href="https://www.youtube.com/channel/{CHANNEL}"></html>')
    alerts.net["www.youtube.com/feeds/videos.xml"] = youtube_feed()
    await alerts.add("youtube", "https://www.youtube.com/@robin/videos", extras=False)
    await alerts.check(0)
    alerts.net["www.youtube.com/feeds/videos.xml"] = youtube_feed(
        ("s1", True, alerts.now + 2), ("v1", False, alerts.now + 1))
    await alerts.check()
    (message,) = alerts.messages
    assert message.content.endswith("v1 title\nhttps://www.youtube.com/watch?v=v1") and message.embed is None
    alerts.net["www.youtube.com/feeds/videos.xml"] = 404
    for _ in range(3):
        await alerts.check()
    assert "does not answer" in await alerts.problem()
    assert "Try again" in (await alerts.add("youtube", "UC" + "b" * 22, expect=502))["message"]


async def test_youtube_with_a_key(alerts):
    def playlist(options):
        assert options["headers"] == {"X-Goog-Api-Key": "hidden"}
        kind = options["params"]["playlistId"].removesuffix("a" * 22)
        videos = {"UU": ["v2", "s2"], "UUSH": ["s2"]}[kind] if alerts.fresh else []
        return {"items": [{"snippet": {"title": f"{v} title", "thumbnails": {"high": {"url": "https://i.example/v"}}},
                           "contentDetails": {"videoId": v, "videoPublishedAt": iso(alerts.now)}} for v in videos]}

    alerts.fresh = False
    await alerts.set(youtube_key="hidden")
    base = "www.googleapis.com/youtube/v3/"
    alerts.net[base + "channels"] = {"items": [{"id": CHANNEL, "snippet": {"title": "Robin"}}]}
    alerts.net[base + "playlistItems"] = playlist
    await alerts.add("youtube", "@robin", extras=False)
    await alerts.check(0)
    alerts.fresh = True
    await alerts.check()
    assert [message.content.split("\n")[1] for message in alerts.messages] == ["https://www.youtube.com/watch?v=v2"]
    alerts.requests.clear()
    await alerts.check()
    assert len(alerts.requests) == 1  # The Shorts are only looked up for new videos.


async def test_bluesky(alerts):
    def post(ident, at, repost=False):
        entry = {"post": {"uri": f"at://did:plc:a/app.bsky.feed.post/{ident}", "indexedAt": iso(at),
                          "author": {"handle": "robin.example"}, "record": {"text": f"Text {ident}"},
                          "embed": {"images": [{"fullsize": "https://cdn.example/full"}]}}}
        reason = {"$type": "app.bsky.feed.defs#reasonRepost", "indexedAt": iso(at)}
        return {**entry, "reason": reason} if repost else entry

    base = "public.api.bsky.app/xrpc/app.bsky."
    alerts.net[base + "actor.getProfile"] = {"did": "did:plc:a", "handle": "robin.example", "displayName": "Robin"}
    alerts.net[base + "feed.getAuthorFeed"] = {"feed": []}
    await alerts.add("bluesky", "https://bsky.app/profile/robin.example")
    await alerts.check(0)
    alerts.net[base + "feed.getAuthorFeed"] = {
        "feed": [post("r", alerts.now + 2, True), post("p", alerts.now + 1), "odd", {"post": 5}]}
    await alerts.check()
    (message,) = alerts.messages
    assert message.embed.url == "https://bsky.app/profile/robin.example/post/p"
    assert message.embed.image.url == "https://cdn.example/full"


async def test_x_reads_only_new_posts(alerts):
    def ident(at):
        return str(((int(at) * 1000 - 1288834974657) << 22) + 1)

    posts = [ident(alerts.now - HOUR)]
    asked = []

    def tweets(options):
        params = options["params"]
        asked.append(params.get("since_id"))
        return {"data": [{"id": i, "text": "Hi"} for i in posts if int(i) > int(params.get("since_id", 0))]}

    alerts.net["api.x.com/2/users/by/username/robin"] = {"data": {"id": "12", "name": "Robin", "username": "robin"}}
    alerts.net["api.x.com/2/users/12/tweets"] = tweets
    await alerts.set(x_token="hidden")
    await alerts.add("x", "https://twitter.com/robin")
    await alerts.check(0)
    posts.append(ident(alerts.now + 5))
    alerts.news.send_error = fakes.http_error(discord.DiscordServerError, 500)
    await alerts.check()
    alerts.news.send_error = None
    await alerts.check()  # X does not send it again, but it is not lost.
    assert asked == [None, posts[0], posts[1]]
    assert alerts.messages[0].content.endswith(f"https://x.com/robin/status/{posts[1]}")


async def test_steam(alerts):
    news = {"appnews": {"newsitems": []}}
    alerts.net["api.steampowered.com/ISteamNews/GetNewsForApp/v2/"] = news
    alerts.net["store.steampowered.com/api/appdetails"] = {"620": {"data": {"name": "Portal 2"}}}
    await alerts.add("steam", "https://store.steampowered.com/app/620/Portal_2/")
    await alerts.add("steam", "620", expect=409)
    await alerts.check(0)
    news["appnews"]["newsitems"] = [{"gid": "1", "title": "Update", "url": "https://steam.example/1",
                                     "contents": "[b]Fixed[/b] a <i>bug</i>", "date": int(alerts.now) + 1}]
    await alerts.check()
    assert alerts.messages[0].content == "News for **Portal 2**: Update"
    assert alerts.messages[0].embed.description == "Fixed a bug"


async def test_podcast_from_apple(alerts):
    alerts.net["itunes.apple.com/lookup"] = {"results": [{"feedUrl": "https://blog.example/feed"}]}
    alerts.net["blog.example/feed"] = rss(title="The Show", extra="<image><url>https://cdn.example/s.png</url></image>")
    await alerts.add("podcast", "https://podcasts.apple.com/us/podcast/the-show/id123?i=5")
    await alerts.check(0)
    alerts.net["blog.example/feed"] = rss(("1", "Pilot", alerts.now + 1), title="The Show",
                                          extra="<image><url>https://cdn.example/s.png</url></image>")
    await alerts.check()
    assert "**The Show**" in alerts.messages[0].content
    assert alerts.messages[0].embed.image.url == "https://cdn.example/s.png"


async def test_feed_found_through_its_website(alerts):
    alerts.net["blog.example"] = alerts.net["blog.example/"] = (
        "<!doctype html><head><link rel=alternate type=application/rss+xml href=/feed></head>")
    alerts.net["blog.example/feed"] = rss()
    assert (await alerts.add("rss", "blog.example"))["name"] == "The Blog"
    alerts.net["plain.example"] = "<!doctype html><p>Hi"
    assert "no RSS" in (await alerts.add("rss", "plain.example", expect=400))["message"]


async def test_reading_unusual_feeds(alerts):
    feeds = __import__(type(alerts.service).__module__.rsplit(".", 1)[0] + ".feeds", fromlist=["parse"])
    first_to_last = feeds.parse(rss(("1", "A", 100), ("2", "B", 200)).encode(), "https://a.example")
    assert [item.id for item in first_to_last.items] == ["2", "1"]
    rdf = (b"<rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#' xmlns='http://purl.org/rss/1.0/'>"
           b"<channel><title>Old style</title></channel><item><title>A &amp;amp; B</title>"
           b"<link>/a</link></item></rdf:RDF>")
    feed = feeds.parse(rdf, "https://a.example/x")
    assert feed.title == "Old style" and feed.items[0].url == "https://a.example/a" and feed.items[0].title == "A & B"
    bad = b"<rss><channel><item><title>T</title><link>javascript:alert(1)</link></item><item/></channel></rss>"
    (item,) = feeds.parse(bad, "https://a.example").items
    assert item.url == ""
    for broken in (b"", b"<html/>", b"<!DOCTYPE x [<!ENTITY a 'b'>]><rss/>", b"\xff\xfe"):
        with pytest.raises(feeds.SourceError):
            feeds.parse(broken, "https://a.example")


# --------------------------------------------------------- keys and endpoints

async def test_keys_are_checked_and_never_shown(alerts, caplog):
    twitch(alerts)
    keys = {"twitch_client_id": "my-id", "twitch_client_secret": "my-secret"}
    alerts.net["id.twitch.tv/oauth2/token"] = 403
    status, body = await alerts.call("PUT", "/connections", {"platform": "twitch", "keys": keys})
    assert status == 400 and await alerts.plugin.settings.get("twitch_client_secret") == ""
    alerts.net["id.twitch.tv/oauth2/token"] = alerts.source_error("down")
    status, body = await alerts.call("PUT", "/connections", {"platform": "twitch", "keys": keys})
    assert status == 200 and "could not be checked" in body["warning"]
    answers = [await alerts.call("GET", path) for path in ("/connections", "/overview", "/settings", "/options")]
    assert "my-secret" not in str(answers) + str(body) + caplog.text and "my-id" not in str(answers)
    assert next(p for p in answers[0][1]["platforms"] if p["id"] == "twitch")["connected"]
    (entry,) = await alerts.registry.describe()
    assert entry["settings_schema"] == []
    status, body = await alerts.call("POST", "/connections/delete", {"platform": "twitch"})
    assert await alerts.plugin.settings.get("twitch_client_secret") == ""
    for bad in ({}, {"platform": "rss"}, {"platform": ["x"]}, {"platform": "x", "keys": {"x_token": "a b"}},
                {"platform": "x", "keys": {"x_token": 5}}, {"platform": "x", "keys": []}):
        assert (await alerts.call("PUT", "/connections", bad))[0] == 400


async def test_bad_requests(alerts):
    await alerts.feed()
    ident = (await alerts.overview())["alerts"][0]["id"]
    voice = alerts.guild.category("Voice")
    for bad in ({"channel_id": "1"}, {"channel_id": 5}, {"channel_id": str(voice.id)}, {"mention": "5"},
                {"mention": ["x"]}, {"mention": str(alerts.guild.id)}, {"style": "x"}, {"text": "x" * 1001},
                {"text": "\ud800"}, {"extras": 1}, {"enabled": "yes"}):
        assert (await alerts.call("POST", "/alerts/save", {"id": ident, "alert": bad}))[0] == 400, bad
    for bad in (5, True, "", "x", "٣", "9" * 30):
        assert (await alerts.call("POST", "/alerts/delete", {"id": bad}))[0] == 400, bad
    assert (await alerts.call("POST", "/alerts/delete", {"id": "999"}))[0] == 404
    assert (await alerts.call("POST", "/alerts/save", {"platform": "nope", "link": "x"}))[0] == 400
    assert (await alerts.call("POST", "/alerts/save", data=b"["))[0] == 400
    assert (await alerts.call("POST", "/alerts/save", data=b" " * 40000))[0] == 413
    for link in ("", 5, "x" * 2000, "ftp://a.example", "http://[", "http://127.0.0.1/feed", "http://[::1]/", "a b"):
        await alerts.add("rss", link, expect=400)
    for platform, link in (("youtube", "https://vimeo.com/x"), ("bluesky", "a/b"), ("steam", "portal")):
        await alerts.add(platform, link, expect=400)


async def test_adding_twice_at_once(alerts):
    alerts.net["blog.example/feed"] = rss()
    body = {"platform": "rss", "link": "https://blog.example/feed", "alert": {"channel_id": str(alerts.news.id)}}
    answers = await asyncio.gather(*(alerts.call("POST", "/alerts/save", body) for _ in range(4)))
    assert sorted(status for status, _ in answers) == [200, 409, 409, 409]


async def test_not_connected_yet(alerts):
    await alerts.feed()
    alerts.bot.online.clear()
    assert (await alerts.overview())["connected"] is False
    assert (await alerts.call("GET", "/options"))[0] == 503
    await alerts.check()


async def test_commands(alerts):
    stranger = fakes.Member(alerts.guild, "Kim")
    alerts.net["blog.example/feed"] = rss(("1", "Hello", alerts.now - 5))
    link = {"link": "https://blog.example/feed", "channel": alerts.news}
    assert "Manage Server" in await alerts.command("add", stranger, **link)
    alerts.role.mentionable = False
    alerts.news.deny(alerts.admin, "mention_everyone")
    assert "Mention Everyone" in await alerts.command("add", notify=alerts.role, **link)
    assert "Nothing is followed" in await alerts.command("list")
    assert "The Blog" in await alerts.command("add", **link)
    assert "`1` **The Blog** (RSS feed)" in await alerts.command("list")
    assert "Nobody was notified" in await alerts.command("test", number=1)
    assert "not followed any more" in await alerts.command("remove", number=1)
    assert "does not exist" in await alerts.command("remove", number=1)


def test_links_are_recognised():
    from socialalerts.sources import detect
    links = {
        "https://www.youtube.com/@a": "youtube", "https://m.twitch.tv/a": "twitch", "kick.com/a": "kick",
        "https://bsky.app/profile/a.b": "bluesky", "https://twitter.com/a": "x", "https://x.com/a": "x",
        "https://store.steampowered.com/app/1": "steam", "https://podcasts.apple.com/us/podcast/a/id1": "podcast",
        "https://example.com/feed": "rss", "http://[": "rss",
    }
    assert {link: detect(link) for link in links} == links


# --------------------------------------------------- the real network code

async def test_requests_stay_out_of_private_networks():
    from socialalerts.web import SourceError, Web, is_public
    for address in ("127.0.0.1", "10.0.0.1", "192.168.1.5", "169.254.169.254", "::1", "::ffff:10.0.0.1", "fe80::1%eth0",
                    "224.0.0.1", "0.0.0.0", "x"):
        assert not is_public(address), address
    assert is_public("1.1.1.1") and is_public("2606:4700:4700::1111")

    seen = []

    async def handler(request):
        seen.append(request.headers.get("If-None-Match"))
        if request.path == "/loop":
            raise aioweb.HTTPFound("/loop")
        if request.path == "/away":
            raise aioweb.HTTPFound("/feed")
        if request.path == "/big":
            return aioweb.Response(body=b"x" * 5000)
        if request.path == "/busy":
            return aioweb.Response(status=429, headers={"Retry-After": "99"})
        return aioweb.Response(text=rss(), headers={"ETag": '"1"'}, status=304 if seen[-1] else 200)

    app = aioweb.Application()
    app.router.add_get("/{tail:.*}", handler)
    web = Web()
    async with TestServer(app) as server:
        base = f"http://localhost:{server.port}"  # A name that leads to a private address.
        with pytest.raises(SourceError, match="private network"):
            await web.page(base)
        with pytest.raises(SourceError):
            await web.page(base.replace("localhost", "127.1"))
        assert seen == []
        web.allow_local = True
        assert (await web.page(f"{base}/away")).url == f"{base}/feed"
        with pytest.raises(SourceError, match="too often"):
            await web.page(f"{base}/loop")
        with pytest.raises(SourceError, match="too large"):
            await web.page(f"{base}/big", limit=1000)
        with pytest.raises(SourceError) as error:
            await web.page(f"{base}/busy")
        assert error.value.retry_after == 99

        from socialalerts.sources import Rss
        source = Rss(web, None)
        seen.clear()
        first = await source.feeds.read(f"{base}/feed")
        assert await source.feeds.read(f"{base}/feed") is first and seen == [None, '"1"']
    with pytest.raises(SourceError, match="could not be reached"):
        await web.page(base)
    await web.close()
    with pytest.raises(SourceError, match="restarting"):
        await web.page(base)
