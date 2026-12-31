"""One class per platform: how to find an account, and what is new there.

Only official interfaces and public feeds are used. Platforms that offer
neither for other people's accounts are left out; the README names them.
"""

import asyncio
import re
import time
from dataclasses import dataclass, replace
from urllib.parse import quote, urlsplit

from . import feeds
from .errors import SourceError
from .feeds import Item, shorten, web_url
from .web import Web, gather_limited

KNOWN_YOUTUBE_CHANNEL = "UC_x5XG1OV2P6uZZ5FSM9Ttw"  # Google for Developers, only to try a key.
X_EPOCH_MS = 1288834974657


@dataclass(frozen=True)
class Target:
    key: str
    name: str
    url: str
    image: str = ""


@dataclass(frozen=True)
class Key:
    setting: str
    label: str


def _path(text: str, *hosts: str) -> str | None:
    """The path if this is a link to one of these websites."""
    address = text if "://" in text else f"https://{text}"
    try:
        parts = urlsplit(address)
        host = (parts.hostname or "").removeprefix("www.").removeprefix("m.")
    except ValueError:
        return None
    return parts.path.strip("/") if host in hosts else None


def _list(value) -> list[dict]:
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _str(value) -> str:
    return value if isinstance(value, str) else ""


class Platform:
    id = name = help = placeholder = ""
    colour = 0x4F46E5
    live = False
    keys: tuple[Key, ...] = ()
    needs_key = False
    hosts: tuple[str, ...] = ()
    text = "**{name}** posted something new: {title}"
    style = "card"
    extras: str | None = None  # The question about Shorts or reposts, if the platform has them.
    extras_default = False
    sample = Item("sample", "Title of the post", "https://example.com/post")
    sample_name = "Sample account"

    def __init__(self, web: Web, settings):
        self.web, self.settings = web, settings

    async def secrets(self) -> list[str]:
        return [(await self.settings.get(key.setting)).strip() for key in self.keys]

    async def connected(self) -> bool:
        return bool(self.keys) and all(await self.secrets())

    async def usable(self) -> bool:
        return not self.needs_key or await self.connected()

    def no_key(self) -> SourceError:
        return SourceError(f"{self.name} needs a key. Add it under Connections.", "key")

    def refused(self) -> SourceError:
        return SourceError(f"{self.name} refused the key. Check it under Connections.", "key")

    def interval(self, wanted: int, count: int) -> int:
        """Seconds between two checks, for this many accounts."""
        return wanted

    async def check(self, secrets: list[str]):
        """Raises when the platform refuses these keys."""

    async def resolve(self, text: str) -> Target:
        raise NotImplementedError

    async def fetch(self, key: str) -> list[Item]:
        raise NotImplementedError

    async def fetch_many(self, keys: list[str]) -> dict[str, list[Item] | SourceError]:
        """Newest first. For streams, the current one or nothing."""
        return dict(zip(keys, await gather_limited(self.fetch(key) for key in keys), strict=True))

    def forget(self, keys: set[str]):
        """Drop what is remembered about other accounts than these."""


class _Remembered:
    """Feeds as last received, so that unchanged ones need not be sent again."""

    def __init__(self, web: Web):
        self.web, self.known = web, {}

    async def read(self, url: str) -> feeds.Feed:
        tags, feed = self.known.get(url, ({}, None))
        answer = await self.web.page(url, headers=tags)
        if answer.status == 304 and feed is not None:
            return feed
        if answer.status in (404, 410):
            raise SourceError("There is nothing at that address (any more).", "missing")
        if answer.status != 200:
            raise SourceError(f"{urlsplit(url).hostname} refused the request (error {answer.status}).")
        # Podcasts with many episodes are large, and parsing would hold up the bot.
        feed = await asyncio.to_thread(feeds.parse, answer.body, answer.url)
        headers = {name.lower(): value for name, value in answer.headers.items()}
        tags = {"If-None-Match": headers.get("etag"), "If-Modified-Since": headers.get("last-modified")}
        self.known[url] = {name: value for name, value in tags.items() if value}, feed
        return feed

    def forget(self, urls: set[str]):
        self.known = {url: entry for url, entry in self.known.items() if url in urls}


class YouTube(Platform):
    id, name, colour = "youtube", "YouTube", 0xFF0000
    hosts = ("youtube.com", "youtu.be")
    keys = (Key("youtube_key", "API key"),)
    help = (
        "Works without a key, but YouTube's public feeds fail for an hour or so on many days, which delays alerts. "
        "A free key avoids that: at console.cloud.google.com, create a project, enable YouTube Data API v3 and "
        "create an API key."
    )
    placeholder = "https://www.youtube.com/@channel"
    text = "**{name}** posted a new video: {title}\n{url}"
    style = "link"
    extras, extras_default = "Announce Shorts too", True
    sample = Item("sample", "We built a tiny house in 7 days", "https://www.youtube.com/watch?v=...")
    API = "https://www.googleapis.com/youtube/v3/"

    def __init__(self, web, settings):
        super().__init__(web, settings)
        self.feeds = _Remembered(web)
        self.shorts: dict[str, dict[str, bool]] = {}  # Per channel, which videos are Shorts.

    @staticmethod
    def _feed(channel: str) -> str:
        return f"https://www.youtube.com/feeds/videos.xml?channel_id={channel}"

    def forget(self, keys):
        self.feeds.forget({self._feed(key) for key in keys})
        self.shorts = {key: known for key, known in self.shorts.items() if key in keys}

    def interval(self, wanted, count):
        # A free key allows 10,000 requests a day. This leaves some for finding channels.
        return max(wanted, count * 10)

    async def _call(self, path: str, key: str, **params) -> dict:
        # In a header, because addresses end up in logs.
        answer = await self.web.api("GET", self.API + path, params=params, headers={"X-Goog-Api-Key": key})
        if answer.status == 200:
            return answer.json()
        reasons = {_str(entry.get("reason")) for entry in _list(_dict(answer.json().get("error")).get("errors"))}
        if reasons & {"quotaExceeded", "rateLimitExceeded", "dailyLimitExceeded"}:
            raise SourceError("YouTube's daily limit for this key is used up.", retry_after=3600)
        if answer.status == 404:
            raise SourceError("YouTube has no such channel.", "missing")
        raise self.refused()

    async def check(self, secrets):
        await self._call("channels", secrets[0], part="id", id=KNOWN_YOUTUBE_CHANNEL)

    async def resolve(self, text):
        path = _path(text, *self.hosts)
        name = text if path is None else path
        channel = re.fullmatch(r"(?:channel/)?(UC[\w-]{22})(?:/.*)?", name)
        handle = re.fullmatch(r"@([^\s/@?#]{3,60})(?:/.*)?", name)
        old = re.fullmatch(r"((?:user|c)/[^\s/?#]{1,100})(?:/.*)?", name)
        if not (channel or handle or old):
            raise SourceError("Enter the channel's address, such as https://www.youtube.com/@channel.", "missing")
        (key,) = await self.secrets()
        if key and not (old and name.startswith("c/")):
            which = {"id": channel[1]} if channel else {"forHandle": handle[1]} if handle else {
                "forUsername": old[1].removeprefix("user/")}
            found = _list((await self._call("channels", key, part="snippet", **which)).get("items"))
            if not found:
                raise SourceError("YouTube has no such channel.", "missing")
            about = _dict(found[0].get("snippet"))
            image = _dict(_dict(about.get("thumbnails")).get("default")).get("url")
            return self._target(_str(found[0].get("id")), _str(about.get("title")), web_url(image))
        channel_id = channel[1] if channel else await self._look_up(f"@{handle[1]}" if handle else old[1])
        try:
            return self._target(channel_id, (await self.feeds.read(self._feed(channel_id))).title)
        except SourceError as error:
            if error.kind == "missing":  # Also what YouTube answers while its feeds are down.
                raise SourceError(
                    "YouTube's feed for this channel does not answer. Either the channel does not exist, or the "
                    "feeds are down. Try again in an hour, or add a key under Connections."
                ) from None
            raise

    @staticmethod
    def _target(channel_id: str, name: str, image: str = "") -> Target:
        return Target(channel_id, name or "YouTube channel", f"https://www.youtube.com/channel/{channel_id}", image)

    async def _look_up(self, path: str) -> str:
        # Without this cookie, visitors from Europe get a page about cookies instead.
        answer = await self.web.page(
            f"https://www.youtube.com/{quote(path, safe='@/%')}", headers={"Cookie": "SOCS=CAI"}
        )
        if answer.status == 404:
            raise SourceError("YouTube has no such channel.", "missing")
        found = re.search(
            rb'(?:feeds/videos\.xml\?channel_id=|<link rel="canonical" href="https://www\.youtube\.com/channel/)'
            rb"(UC[\w-]{22})", answer.body,
        )
        if not found:
            raise SourceError(
                "YouTube did not say which channel this is. Use its address with the channel ID "
                "(youtube.com/channel/UC...), or add a key under Connections."
            )
        return found[1].decode()

    async def fetch(self, key):
        (secret,) = await self.secrets()
        if secret:
            return await self._from_api(key, secret)
        try:
            feed = await self.feeds.read(self._feed(key))
        except SourceError as error:
            if error.kind == "missing":
                raise SourceError("YouTube's feed for this channel does not answer.") from None
            raise
        return [
            replace(item, id=item.id.removeprefix("yt:video:"), extra="/shorts/" in item.url) for item in feed.items
        ]

    async def _from_api(self, channel: str, secret: str) -> list[Item]:
        async def uploads(prefix: str) -> list[dict]:
            data = await self._call(
                "playlistItems", secret, part="snippet,contentDetails", playlistId=prefix + channel[2:], maxResults="15"
            )
            return _list(data.get("items"))

        items = []
        for entry in await uploads("UU"):
            about, details = _dict(entry.get("snippet")), _dict(entry.get("contentDetails"))
            video = _str(details.get("videoId"))
            if not video:
                continue
            pictures = _dict(about.get("thumbnails"))
            image = next((_dict(pictures[size]).get("url") for size in ("maxres", "high", "medium", "default")
                          if size in pictures), "")
            items.append(Item(
                video, _str(about.get("title")) or "New video", f"https://www.youtube.com/watch?v={video}",
                feeds.timestamp(_str(details.get("videoPublishedAt")) or _str(about.get("publishedAt"))),
                shorten(_str(about.get("description")), feeds.MAX_TEXT), web_url(image),
            ))
        known = self.shorts.get(channel, {})
        if any(item.id not in known for item in items):  # Asking costs a request, so only when needed.
            shorts = set()
            try:  # YouTube keeps a channel's Shorts in a list of their own, if it has any.
                shorts = {_dict(entry.get("contentDetails")).get("videoId") for entry in await uploads("UUSH")}
            except SourceError as error:
                if error.kind != "missing":
                    raise
            known = self.shorts[channel] = {item.id: item.id in shorts for item in items}
        return [replace(item, extra=known[item.id]) for item in items]


class _WithToken(Platform):
    """Platforms that turn an ID and a secret into a token that lasts for a while."""

    live = needs_key = True
    TOKEN_URL = ""

    def __init__(self, web, settings):
        super().__init__(web, settings)
        self._token = None  # (the keys it was made with, the token, when it ends)
        self._lock = asyncio.Lock()

    async def _new_token(self, secrets: list[str]) -> tuple[str, float]:
        answer = await self.web.api("POST", self.TOKEN_URL, data={
            "client_id": secrets[0], "client_secret": secrets[1], "grant_type": "client_credentials",
        })
        if answer.status != 200:
            raise self.refused()
        data = answer.json()
        token, lasts = data.get("access_token"), data.get("expires_in")
        if not isinstance(token, str) or not token:
            raise SourceError(f"{self.name} gave no access.")
        return token, time.monotonic() + (lasts if isinstance(lasts, int) else 3600) - 60

    async def check(self, secrets):
        await self._new_token(secrets)

    async def _access(self) -> tuple[str, str]:
        secrets = await self.secrets()
        if not all(secrets):
            raise self.no_key()
        async with self._lock:
            if self._token is None or self._token[0] != secrets or self._token[2] <= time.monotonic():
                self._token = (secrets, *await self._new_token(secrets))
            return secrets[0], self._token[1]

    async def _call(self, url: str, params: list[tuple[str, str]]) -> list[dict]:
        for _ in range(2):
            client_id, token = await self._access()
            answer = await self.web.api(
                "GET", url, params=params, headers={"Authorization": f"Bearer {token}", "Client-Id": client_id}
            )
            if answer.status != 401:
                break
            self._token = None  # Taken back early, so get a new one.
        if answer.status == 401:
            raise self.refused()
        if answer.status == 403:
            raise SourceError(f"{self.name} blocked the request.")
        if answer.status in (400, 404):
            return []
        if answer.status != 200:
            raise SourceError(f"{self.name} refused the request (error {answer.status}).")
        return _list(answer.json().get("data"))

    async def _streams(self, keys: list[str]) -> dict[str, Item]:
        raise NotImplementedError

    async def fetch_many(self, keys):
        try:
            streams = {}
            for start in range(0, len(keys), 50):
                streams |= await self._streams(keys[start:start + 50])
        except SourceError as error:
            return dict.fromkeys(keys, error)
        return {key: [streams[key]] if key in streams else [] for key in keys}

    async def fetch(self, key):
        result = (await self.fetch_many([key]))[key]
        if isinstance(result, SourceError):
            raise result
        return result


class Twitch(_WithToken):
    id, name, colour = "twitch", "Twitch", 0x9146FF
    hosts = ("twitch.tv",)
    keys = (Key("twitch_client_id", "Client ID"), Key("twitch_client_secret", "Client secret"))
    help = (
        "Free. At dev.twitch.tv/console, register an application of the type Confidential with the redirect "
        "address http://localhost. Copy its client ID and create a secret."
    )
    placeholder = "https://www.twitch.tv/channel"
    text = "**{name}** is live on Twitch!"
    sample = Item("sample", "First playthrough, no spoilers please", "https://www.twitch.tv/...", game="Hollow Knight")
    TOKEN_URL = "https://id.twitch.tv/oauth2/token"  # noqa: S105 (an address)
    API = "https://api.twitch.tv/helix/"

    async def resolve(self, text):
        path = _path(text, *self.hosts)
        login = (text.removeprefix("@") if path is None else path.split("/")[0]).lower()
        if not re.fullmatch(r"[a-z0-9_]{2,25}", login):
            raise SourceError("Enter the channel's address, such as https://www.twitch.tv/channel.", "missing")
        found = await self._call(self.API + "users", [("login", login)])
        if not found:
            raise SourceError("Twitch has no such channel.", "missing")
        user = found[0]
        return Target(
            _str(user.get("id")), _str(user.get("display_name")) or login, f"https://www.twitch.tv/{login}",
            web_url(_str(user.get("profile_image_url"))),
        )

    async def _streams(self, keys):
        params = [("first", "100"), *(("user_id", key) for key in keys)]
        streams = {}
        for entry in await self._call(self.API + "streams", params):
            image = _str(entry.get("thumbnail_url")).replace("{width}", "1280").replace("{height}", "720")
            started = feeds.timestamp(_str(entry.get("started_at")))
            # Discord keeps pictures by address, and this one never changes.
            image = web_url(f"{image}?t={started}") if image else ""
            streams[_str(entry.get("user_id"))] = Item(
                _str(entry.get("id")), _str(entry.get("title")) or "Untitled stream",
                f"https://www.twitch.tv/{_str(entry.get('user_login'))}", started, image=image,
                game=_str(entry.get("game_name")),
            )
        return streams


class Kick(_WithToken):
    id, name, colour = "kick", "Kick", 0x53FC18
    hosts = ("kick.com",)
    keys = (Key("kick_client_id", "Client ID"), Key("kick_client_secret", "Client secret"))
    help = (
        "Free. In your Kick account, turn on two-factor sign-in, open Settings > Developer and create an app. "
        "Copy its client ID and secret."
    )
    placeholder = "https://kick.com/channel"
    text = "**{name}** is live on Kick!"
    sample = Item("sample", "Late night ranked", "https://kick.com/...", game="Rocket League")
    TOKEN_URL = "https://id.kick.com/oauth/token"  # noqa: S105 (an address)
    API = "https://api.kick.com/public/v1/"

    async def resolve(self, text):
        path = _path(text, *self.hosts)
        slug = (text.removeprefix("@") if path is None else path.split("/")[0]).lower()
        if not re.fullmatch(r"[a-z0-9_-]{1,25}", slug):
            raise SourceError("Enter the channel's address, such as https://kick.com/channel.", "missing")
        found = [entry for entry in await self._call(self.API + "channels", [("slug", slug)])
                 if _str(entry.get("slug")).lower() == slug]
        if not found:
            raise SourceError("Kick has no such channel.", "missing")
        about = {}
        try:  # The channel itself has neither a display name nor a picture.
            users = await self._call(self.API + "users", [("id", str(found[0].get("broadcaster_user_id")))])
            about = users[0] if users else {}
        except SourceError:
            pass  # The alert works without them.
        return Target(
            slug, _str(about.get("name")) or slug, f"https://kick.com/{slug}",
            web_url(_str(about.get("profile_picture"))),
        )

    async def _streams(self, keys):
        streams = {}
        for entry in await self._call(self.API + "channels", [("slug", key) for key in keys]):
            stream, slug = _dict(entry.get("stream")), _str(entry.get("slug")).lower()
            if stream.get("is_live") is not True:
                continue
            start = _str(stream.get("start_time"))
            streams[slug] = Item(
                start or "live", _str(entry.get("stream_title")) or "Untitled stream", f"https://kick.com/{slug}",
                feeds.timestamp(start), image=web_url(_str(stream.get("thumbnail"))),
                game=_str(_dict(entry.get("category")).get("name")),
            )
        return streams


class Bluesky(Platform):
    id, name, colour = "bluesky", "Bluesky", 0x1185FE
    hosts = ("bsky.app",)
    placeholder = "https://bsky.app/profile/name.bsky.social"
    text = "**{name}** posted on Bluesky"
    extras = "Announce reposts too"
    sample = Item("sample", "Our autumn update is out today!", "https://bsky.app/profile/...")
    API = "https://public.api.bsky.app/xrpc/"

    async def _call(self, method: str, **params) -> dict:
        answer = await self.web.api("GET", self.API + method, params=params)
        if answer.status == 400:
            raise SourceError("Bluesky has no such account.", "missing")
        if answer.status != 200:
            raise SourceError(f"Bluesky refused the request (error {answer.status}).")
        return answer.json()

    async def resolve(self, text):
        path = _path(text, *self.hosts)
        handle = re.sub(r"^profile/", "", path).split("/")[0] if path is not None else text.removeprefix("@")
        if "." not in handle and not handle.startswith("did:"):
            handle += ".bsky.social"
        if not re.fullmatch(r"did:[a-z]+:[\w.:%-]{1,200}|[A-Za-z0-9.-]{3,253}", handle):
            raise SourceError("Enter the account's address or its handle, such as name.bsky.social.", "missing")
        profile = await self._call("app.bsky.actor.getProfile", actor=handle)
        did, name = _str(profile.get("did")), _str(profile.get("handle")) or handle
        if not did:
            raise SourceError("Bluesky has no such account.", "missing")
        return Target(
            did, shorten(_str(profile.get("displayName")), 100) or name, f"https://bsky.app/profile/{name}",
            web_url(_str(profile.get("avatar"))),
        )

    async def fetch(self, key):
        data = await self._call("app.bsky.feed.getAuthorFeed", actor=key, filter="posts_no_replies", limit="30")
        items = []
        for entry in _list(data.get("feed")):
            post, reason = _dict(entry.get("post")), _dict(entry.get("reason"))
            uri, record, author = _str(post.get("uri")), _dict(post.get("record")), _dict(post.get("author"))
            if not uri:
                continue
            repost = _str(reason.get("$type")).endswith("reasonRepost")
            embed = _dict(post.get("embed"))
            embed = _dict(embed.get("media")) or embed  # A quote together with pictures.
            pictures = _list(embed.get("images"))
            image = pictures[0].get("fullsize") if pictures else (
                embed.get("thumbnail") or _dict(embed.get("external")).get("thumb"))
            text = shorten(_str(record.get("text")), feeds.MAX_TEXT)
            who = _str(author.get("handle"))
            items.append(Item(
                f"repost:{uri}" if repost else uri,
                f"Reposted @{who}" if repost else shorten(text, 100) or "New post",
                f"https://bsky.app/profile/{who or _str(author.get('did'))}/post/{uri.rsplit('/', 1)[-1]}",
                feeds.timestamp(_str(reason.get("indexedAt") if repost else post.get("indexedAt"))),
                text, web_url(_str(image)), extra=repost,
            ))
        return items


class X(Platform):
    id, name, colour = "x", "X (Twitter)", 0x71767B
    hosts = ("x.com", "twitter.com")
    keys = (Key("x_token", "Bearer token"),)
    needs_key = True
    help = (
        "Costs money. X charges for every post that is read: 0.005 US dollars each in October 2026, and 0.01 for "
        "finding an account. In the Developer Console at developer.x.com, create an app, buy credits and "
        "set a spending limit, then copy the app's bearer token. Replies and reposts are neither read nor announced."
    )
    placeholder = "https://x.com/name"
    text = "**{name}** posted on X\n{url}"
    style = "link"
    sample = Item("sample", "Doors open at 7. See you there!", "https://x.com/.../status/...")
    API = "https://api.x.com/2/users/"

    def __init__(self, web, settings):
        super().__init__(web, settings)
        self.known: dict[str, list[Item]] = {}

    def forget(self, keys):
        self.known = {key: items for key, items in self.known.items() if key in keys}

    async def _call(self, path: str, **params) -> dict:
        (token,) = await self.secrets()
        if not token:
            raise self.no_key()
        answer = await self.web.api(
            "GET", self.API + path, params=params, headers={"Authorization": f"Bearer {token}"}
        )
        if answer.status == 401:
            raise self.refused()
        if answer.status in (402, 403):
            raise SourceError("X refused the request. Check that your X account has credits left.", "key")
        if answer.status == 404:
            raise SourceError("X has no such account.", "missing")
        if answer.status != 200:
            raise SourceError(f"X refused the request (error {answer.status}).")
        return answer.json()

    async def resolve(self, text):
        path = _path(text, *self.hosts)
        name = text.removeprefix("@") if path is None else path.split("/")[0]
        if not re.fullmatch(r"\w{1,15}", name, re.ASCII):
            raise SourceError("Enter the account's address, such as https://x.com/name.", "missing")
        user = _dict((await self._call(f"by/username/{name}")).get("data"))
        if not re.fullmatch(r"\d{1,19}", _str(user.get("id"))):
            raise SourceError("X has no such account.", "missing")
        name = _str(user.get("username")) or name
        return Target(f"{user['id']}/{name}", _str(user.get("name")) or name, f"https://x.com/{name}")

    async def fetch(self, key):
        user_id, name = key.split("/")
        known = self.known.get(key, [])
        # Every post costs money, so only newer ones than those already here are asked for.
        newer = {"since_id": known[0].id, "max_results": "20"} if known else {"max_results": "5"}
        data = await self._call(f"{user_id}/tweets", exclude="replies,retweets", **newer)
        items = [
            Item(
                post["id"], shorten(_str(post.get("text")), 256) or "New post",
                f"https://x.com/{name}/status/{post['id']}",
                # The ID holds the time.
                ((int(post["id"]) >> 22) + X_EPOCH_MS) // 1000,
            )
            for post in _list(data.get("data")) if re.fullmatch(r"\d{1,19}", _str(post.get("id")))
        ]
        self.known[key] = sorted({item.id: item for item in (*items, *known)}.values(),
                                 key=lambda item: int(item.id), reverse=True)[:feeds.MAX_ITEMS]
        return self.known[key]


class Steam(Platform):
    id, name, colour = "steam", "Game updates (Steam)", 0x66C0F4
    hosts = ("store.steampowered.com", "steamcommunity.com")
    placeholder = "https://store.steampowered.com/app/620"
    text = "News for **{name}**: {title}"
    sample = Item("sample", "Patch notes for version 1.4", "https://store.steampowered.com/news/app/...")
    API = "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/"

    async def resolve(self, text):
        path = _path(text, *self.hosts)
        found = re.fullmatch(r"\d{1,10}", text) or re.search(r"(?:^|/)app/(\d{1,10})(?:/|$)", path or "")
        if not found:
            raise SourceError(
                "Enter the game's address in the Steam store, such as https://store.steampowered.com/app/620.",
                "missing",
            )
        app_id = str(int(found[found.lastindex or 0]))
        await self.fetch(app_id)
        name, image = f"Steam app {app_id}", ""
        try:  # The store knows the name. Without it, alerts still work.
            answer = await self.web.api(
                "GET", "https://store.steampowered.com/api/appdetails", params={"appids": app_id, "filters": "basic"}
            )
            about = _dict(_dict(answer.json().get(app_id)).get("data"))
            name, image = shorten(_str(about.get("name")), 100) or name, web_url(_str(about.get("header_image")))
        except SourceError:
            pass
        return Target(app_id, name, f"https://store.steampowered.com/app/{app_id}", image)

    async def fetch(self, key):
        # Only what the studio writes itself, without articles from magazines.
        answer = await self.web.api("GET", self.API, params={
            "appid": key, "count": "20", "maxlength": "300", "feeds": "steam_community_announcements",
        })
        if answer.status in (400, 403, 404):
            raise SourceError("Steam has no news for this game.", "missing")
        if answer.status != 200:
            raise SourceError(f"Steam refused the request (error {answer.status}).")
        items = []
        for entry in _list(_dict(answer.json().get("appnews")).get("newsitems")):
            date = entry.get("date")
            text = re.sub(r"\[/?[a-z0-9*]+(?:=[^\]]*)?\]|\{STEAM_CLAN_IMAGE\}\S*", " ", _str(entry.get("contents")))
            items.append(Item(
                _str(entry.get("gid")) or _str(entry.get("url")), _str(entry.get("title")) or "News",
                web_url(_str(entry.get("url"))), date if type(date) is int else None, feeds.strip_html(text),
            ))
        return feeds.newest_first([item for item in items if item.id])


class Rss(Platform):
    id, name, colour = "rss", "RSS feed", 0xEE802F
    placeholder = "https://example.com/feed.xml"
    help = "Any RSS or Atom feed. The address of a website often works too, if it says where its feed is."
    text = "New from **{name}**: {title}"
    sample = Item("sample", "Ten things we learned this year", "https://example.com/ten-things")

    def __init__(self, web, settings):
        super().__init__(web, settings)
        self.feeds = _Remembered(web)

    def forget(self, keys):
        self.feeds.forget(keys)

    async def resolve(self, text):
        url = text if "://" in text else f"https://{text}"
        self.web.check(url)
        try:
            feed = await self.feeds.read(url)
        except SourceError as error:
            if error.kind != "missing":
                raise
            answer = await self.web.page(url)
            found = await asyncio.to_thread(feeds.discover, answer.body, answer.url)
            if answer.status != 200 or not found:
                raise
            url, feed = found, await self.feeds.read(found)
        return Target(url, feed.title, feed.url, feed.image)

    async def fetch(self, key):
        return (await self.feeds.read(key)).items


class Podcast(Rss):
    id, name, colour = "podcast", "Podcast", 0x9933CC
    hosts = ("podcasts.apple.com",)
    help = "The podcast's page on Apple Podcasts, or its RSS feed. Shows that are only on Spotify have neither."
    placeholder = "https://podcasts.apple.com/us/podcast/.../id..."
    text = "🎙️ New episode of **{name}**: {title}"
    sample = Item("sample", "Episode 42: The answer", "https://example.com/episodes/42")

    async def resolve(self, text):
        path = _path(text, *self.hosts)
        if path is None:
            return await super().resolve(text)
        found = re.search(r"id(\d{1,15})$", path)
        if not found:
            raise SourceError("Open the podcast itself on Apple Podcasts and copy that address.", "missing")
        answer = await self.web.api(
            "GET", "https://itunes.apple.com/lookup", params={"id": found[1], "entity": "podcast"}
        )
        shows = _list(answer.json().get("results")) if answer.status == 200 else []
        address = next((url for show in shows if (url := web_url(_str(show.get("feedUrl"))))), "")
        if not address:
            raise SourceError("Apple Podcasts does not say where this podcast's feed is.", "missing")
        return await super().resolve(address)

    async def fetch(self, key):
        feed = await self.feeds.read(key)
        return feeds.with_picture(feed.items, feed.image)


PLATFORMS = (YouTube, Twitch, Kick, Bluesky, X, Steam, Podcast, Rss)


def detect(text: str) -> str:
    """Which platform a link belongs to. Anything unknown may be a feed."""
    return next((kind.id for kind in PLATFORMS if kind.hosts and _path(text, *kind.hosts) is not None), Rss.id)
