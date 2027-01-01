"""Checks the platforms, decides what is new and posts it. Commands and the page share this."""

import asyncio
import re
import time

import discord

from .errors import AlertError, SourceError
from .feeds import Item
from .messages import MAX_LENGTH, MENTIONS, compose
from .sources import PLATFORMS, detect
from .store import EDITABLE, Store
from .web import Web

MAX_ALERTS = 50
MAX_TEXT = 1000
MAX_LINK = 1500
MAX_KEY = 500
STYLES = ("card", "link")
TICK = 10
MOST_AT_ONCE = 5         # Posts per account and check. Older ones are left out.
TOO_OLD = 3 * 86400      # After a long time offline, older posts are no news.
SAME_STREAM = 10 * 60    # A stream that comes back this soon was only interrupted.
SLOWEST_RETRY = 30 * 60
WORRYING = 3             # Failures in a row before people are told about them.


class AlertService:
    def __init__(self, plugin):
        self.bot, self.settings, self.log = plugin.bot, plugin.settings, plugin.log
        self.store = Store(plugin.ctx.db)
        self.web = Web()
        self.platforms = {kind.id: kind(self.web, self.settings) for kind in PLATFORMS}
        self.stopping = False
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._due: dict[tuple[str, str], float] = {}
        self._failures: dict[tuple[str, str], tuple[int, str]] = {}
        self._undelivered: dict[int, str] = {}

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()

    async def stop(self):
        """Refuse new work and let database work finish before Doppler closes the database."""
        self.stopping = True
        await self.web.close()
        try:
            await asyncio.wait_for(self._idle.wait(), 5)
        except TimeoutError:
            self.log.warning("Stopped while a request was still running.")

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise AlertError("The plugin is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await work
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    async def run(self):
        await self.bot.wait_until_ready()
        while not self.stopping:
            try:
                await self.busy(self.tick())
            except Exception:
                self.log.exception("Checking for new posts failed.")
            await asyncio.sleep(TICK)

    # --------------------------------------------------------------- checking

    async def tick(self, now: float | None = None):
        """Check every account whose turn it is."""
        if not self.bot.is_ready() or not self.bot.guilds:
            return
        now = time.time() if now is None else now
        self.web.allow_local = await self.settings.get("local_feeds")
        minutes = {
            True: min(max(await self.settings.get("stream_minutes"), 1), 30),
            False: min(max(await self.settings.get("post_minutes"), 5), 120),
        }
        wanted: dict[str, dict[str, list[int]]] = {kind: {} for kind in self.platforms}
        for alert in await self.store.all():
            if alert["enabled"] and alert["platform"] in wanted:
                wanted[alert["platform"]].setdefault(alert["target"], []).append(alert["id"])
        current = {(kind, key) for kind, targets in wanted.items() for key in targets}
        for memory in (self._due, self._failures):
            for gone in memory.keys() - current:
                del memory[gone]
        await asyncio.gather(*(
            self._check_platform(self.platforms[kind], targets, minutes[self.platforms[kind].live] * 60, now)
            for kind, targets in wanted.items()
        ))

    async def _check_platform(self, platform, targets: dict[str, list[int]], every: int, now: float):
        platform.forget(set(targets))
        due = [key for key in targets if self._due.get((platform.id, key), 0) <= now]
        if not due:
            return
        every = platform.interval(every, len(targets))
        try:
            results = await platform.fetch_many(due)
        except Exception:
            # An answer in a form nobody expected must not stop the other platforms.
            self.log.exception("%s sent an answer that could not be read.", platform.name)
            results = dict.fromkeys(due, SourceError(f"{platform.name} sent an answer that could not be read."))
        for key, result in results.items():
            place = platform.id, key
            if isinstance(result, SourceError):
                count = self._failures.get(place, (0, ""))[0] + 1
                self._failures[place] = count, result.message
                wait = min(every * 2 ** min(count, 5), max(every, SLOWEST_RETRY))
                self._due[place] = now + max(wait, result.retry_after)
                if count == WORRYING:
                    self.log.warning("%s cannot be checked: %s", platform.name, result.message)
                continue
            self._failures.pop(place, None)
            self._due[place] = now + every
            for alert_id in targets[key]:
                if self.stopping:
                    return
                try:
                    await self._process(platform, alert_id, result, int(now))
                except Exception:
                    self.log.exception("Alert %s failed.", alert_id)

    async def _process(self, platform, alert_id: int, items: list[Item], now: int):
        alert = await self.store.get(alert_id)  # Again, because fetching took a while.
        if alert is None or not alert["enabled"]:
            return
        seen = await self.store.seen(alert_id)
        if not alert["ready"]:
            old = [item.id for item in items if item.published is None or not alert["since"] <= item.published <= now]
            floor = min((item.published for item in items if item.published is not None), default=0)
            await self.store.mark(alert_id, old, now)
            await self.store.begun(alert, floor)
            seen |= dict.fromkeys(old, now)
            alert["floor"] = floor

        fresh, skip = [], []
        for item in items:
            if item.id in seen:
                continue
            dated = item.published is not None
            # Deleting a post brings back an older one at the end of the list.
            old = dated and not platform.live and (item.published < alert["floor"] or item.published < now - TOO_OLD)
            interrupted = platform.live and now - alert["last_live"] < SAME_STREAM
            (skip if old or interrupted or (item.extra and not alert["extras"]) else fresh).append(item)
        skip += fresh[MOST_AT_ONCE:]
        await self.store.mark(alert_id, [item.id for item in skip], now)

        done = {item.id for item in skip}
        for item in reversed(fresh[:MOST_AT_ONCE]):
            if self.stopping:
                return
            if not await self._deliver(platform, alert, item):
                break
            await self.store.mark(alert_id, [item.id], now)
            done.add(item.id)
        if platform.live and any(item.id in seen or item.id in done for item in items):
            await self.store.live(alert_id, now)
        # Keep what is still listed, and forget the rest after a month.
        await self.store.mark(alert_id, [item.id for item in items if seen.get(item.id, now) < now - 86400], now)
        await self.store.prune(alert_id, now)

    async def _deliver(self, platform, alert: dict, item: Item) -> bool:
        """Whether this post is dealt with. Otherwise the next check tries again."""
        try:
            await self._send(platform, alert, item)
        except AlertError as error:
            if self._undelivered.get(alert["id"]) != error.message:
                self.log.warning("An alert for %s was not posted: %s", alert["name"], error.message)
            self._undelivered[alert["id"]] = error.message
            return error.status == 422  # Discord will never take this one.
        self._undelivered.pop(alert["id"], None)
        return True

    async def _send(self, platform, alert: dict, item: Item, notify: bool = True):
        channel = self._channel(alert)
        try:
            await channel.send(**compose(alert, item, platform, notify=notify))
        except discord.Forbidden:
            raise AlertError(f"Discord does not let the bot post in #{channel.name}.") from None
        except discord.NotFound:
            raise AlertError("The channel no longer exists.") from None
        except discord.HTTPException as error:
            if error.status == 400:
                raise AlertError("Discord did not accept the message for one of the posts.", 422) from None
            raise AlertError(f"Discord could not take the message (error {error.status}).", 502) from None
        except (OSError, TimeoutError):
            raise AlertError("Discord could not be reached.", 502) from None

    # --------------------------------------------------------------- Discord

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _connected(self) -> discord.Guild:
        if self.guild is None:
            raise AlertError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    def missing(self, channel) -> list[str]:
        permissions = channel.permissions_for(channel.guild.me)
        needed = [("view_channel", "View Channel"), ("send_messages", "Send Messages"), ("embed_links", "Embed Links")]
        return [name for key, name in needed if not getattr(permissions, key)]

    def _channel(self, alert: dict) -> discord.TextChannel:
        channel = self._connected().get_channel(alert["channel_id"])
        if not isinstance(channel, discord.TextChannel):
            raise AlertError("The channel no longer exists. Choose another one.")
        if missing := self.missing(channel):
            raise AlertError(f"The bot needs {', '.join(missing)} in #{channel.name}.")
        return channel

    def _mention_problem(self, alert: dict, channel) -> str | None:
        mention = alert["mention"]
        if mention == "none":
            return None
        may = channel.permissions_for(channel.guild.me).mention_everyone
        if mention in ("everyone", "here"):
            return None if may else f"Nobody is notified: the bot needs Mention Everyone in #{channel.name}."
        role = channel.guild.get_role(int(mention))
        if role is None:
            return "The role to notify no longer exists. Choose another one."
        if role.mentionable or may:
            return None
        return f"Nobody is notified: make @{role.name} mentionable, or give the bot Mention Everyone."

    # ----------------------------------------------------------------- alerts

    async def _problem(self, alert: dict) -> str | None:
        platform = self.platforms[alert["platform"]]
        if not await platform.usable():
            return platform.no_key().message
        if self.guild is not None:
            try:
                channel = self._channel(alert)
            except AlertError as error:
                return error.message
            if problem := self._mention_problem(alert, channel):
                return problem
        count, message = self._failures.get((alert["platform"], alert["target"]), (0, ""))
        if count >= WORRYING:
            return f"{message} It is tried again regularly."
        return self._undelivered.get(alert["id"])

    async def describe(self) -> list[dict]:
        described = []
        for alert in await self.store.all():
            channel = self.guild.get_channel(alert["channel_id"]) if self.guild else None
            described.append({
                **{key: alert[key] for key in ("platform", "name", "url", "mention", "style", "text", "extras",
                                               "enabled", "ready")},
                "id": str(alert["id"]), "channel_id": str(alert["channel_id"]),
                "channel_name": channel.name if channel else None,
                "live": alert["enabled"] and self.platforms[alert["platform"]].live
                and time.time() - alert["last_live"] < SAME_STREAM,
                "problem": await self._problem(alert) if alert["enabled"] else None,
            })
        return described

    async def overview(self) -> dict:
        platforms = []
        for platform in self.platforms.values():
            sample = platform.sample
            platforms.append({
                "id": platform.id, "name": platform.name, "live": platform.live, "usable": await platform.usable(),
                "placeholder": platform.placeholder, "help": platform.help if not platform.needs_key else "",
                "text": platform.text, "style": platform.style, "colour": f"#{platform.colour:06x}",
                "extras": platform.extras, "extras_default": platform.extras_default,
                "sample": {"title": sample.title, "url": sample.url, "game": sample.game},
            })
        return {
            "connected": self.guild is not None, "platforms": platforms, "alerts": await self.describe(),
            "limits": {"alerts": MAX_ALERTS, "text": MAX_TEXT, "link": MAX_LINK},
        }

    @staticmethod
    def _usual(item) -> str:
        return str(item.id) if item is not None else ""

    async def options(self) -> dict:
        guild = self._connected()
        everyone = guild.me.guild_permissions.mention_everyone
        return {
            # Only what exists: the form would otherwise show a deleted channel or role.
            "usual": {
                "channel_id": self._usual(guild.get_channel(await self.settings.get("default_channel_id"))),
                "mention": self._usual(guild.get_role(await self.settings.get("default_role_id"))) or "none",
            },
            "channels": [
                {"id": str(channel.id), "name": channel.name, "category": category.name if category else "",
                 "missing": self.missing(channel)}
                for category, channels in guild.by_category() for channel in channels
                if isinstance(channel, discord.TextChannel)
            ],
            "roles": [
                {"id": str(role.id), "name": role.name, "mentionable": role.mentionable or everyone}
                for role in sorted(guild.roles, reverse=True) if not role.is_default()
            ],
        }

    def _checked(self, values, platform, before: dict | None) -> dict:
        """The editable values, or an explanation of what is wrong with them."""
        if not isinstance(values, dict):
            raise AlertError("'alert' must be a JSON object.")
        guild = self._connected()
        channel_id, mention = values.get("channel_id"), values.get("mention", "none")
        if not isinstance(channel_id, str) or not re.fullmatch(r"\d{1,19}", channel_id, re.ASCII):
            raise AlertError("Choose a channel.")
        channel = guild.get_channel(int(channel_id))
        if not isinstance(channel, discord.TextChannel):
            raise AlertError("That channel does not exist or is not a text channel.")
        if mention not in MENTIONS:
            unchanged = before is not None and mention == before["mention"]
            is_id = isinstance(mention, str) and re.fullmatch(r"\d{1,19}", mention, re.ASCII)
            if not is_id or not (unchanged or guild.get_role(int(mention))) or int(mention) == guild.id:
                raise AlertError("That role does not exist.")
        style, text = values.get("style", platform.style), values.get("text", platform.text)
        if style not in STYLES:
            raise AlertError("Choose one of the offered styles.")
        if not isinstance(text, str) or len(text) > MAX_TEXT:
            raise AlertError(f"The message can have at most {MAX_TEXT} characters.")
        try:
            text = text.replace("\r\n", "\n").strip()
            text.encode()
        except UnicodeEncodeError:
            raise AlertError("The message contains characters that cannot be saved.") from None
        extras, enabled = values.get("extras", platform.extras_default), values.get("enabled", True)
        if not isinstance(extras, bool) or not isinstance(enabled, bool):
            raise AlertError("'extras' and 'enabled' must be true or false.")
        return {
            "channel_id": channel.id, "mention": mention, "style": style, "text": text,
            "extras": extras, "enabled": enabled,
        }

    async def _refuse_twin(self, platform: str, target: str, channel_id: int, own_id: int | None = None):
        for other in await self.store.all():
            if (other["platform"], other["target"], other["channel_id"]) == (platform, target, channel_id) \
                    and other["id"] != own_id:
                raise AlertError(f"{other['name']} is already announced in that channel.", 409)

    async def add(self, link, values, platform_id: str | None = None) -> dict:
        if not isinstance(link, str) or not link.strip() or len(link) > MAX_LINK:
            raise AlertError("Enter the address of the account.")
        link = link.strip()
        platform = self.platforms.get(platform_id or detect(link))
        if platform is None:
            raise AlertError("Choose one of the offered platforms.")
        checked = self._checked(values, platform, None)
        if len(await self.store.all()) >= MAX_ALERTS:
            raise AlertError(f"There can be at most {MAX_ALERTS} alerts. Delete one first.", 409)
        if not await platform.usable():
            raise platform.no_key()
        self.web.allow_local = await self.settings.get("local_feeds")
        found = await platform.resolve(link)
        await self._refuse_twin(platform.id, found.key, checked["channel_id"])
        try:
            await self.store.add({
                **checked, "platform": platform.id, "target": found.key, "name": found.name, "url": found.url,
                "image": found.image, "since": int(time.time()),
            })
        except Exception as error:
            if "UNIQUE" in str(error):  # Somebody pressed twice.
                raise AlertError(f"{found.name} is already announced in that channel.", 409) from None
            raise
        return {"name": found.name, "platform": platform.name}

    async def _get(self, alert_id: int) -> dict:
        alert = await self.store.get(alert_id)
        if alert is None:
            raise AlertError("That alert does not exist any more.", 404)
        return alert

    async def update(self, alert_id: int, values) -> dict:
        before = await self._get(alert_id)
        platform = self.platforms[before["platform"]]
        values = values if isinstance(values, dict) else {}
        kept = {**{key: before[key] for key in EDITABLE}, "channel_id": str(before["channel_id"])}
        checked = self._checked({**kept, **values}, platform, before)
        await self._refuse_twin(before["platform"], before["target"], checked["channel_id"], alert_id)
        if checked["enabled"] and not before["enabled"]:
            await self.store.restart(alert_id, int(time.time()))
            self._due.pop((before["platform"], before["target"]), None)
        await self.store.update(alert_id, checked)
        self._undelivered.pop(alert_id, None)
        return {"name": before["name"], "platform": platform.name}

    async def delete(self, alert_id: int) -> str:
        alert = await self._get(alert_id)
        await self.store.delete(alert_id)
        self._undelivered.pop(alert_id, None)
        return alert["name"]

    async def test(self, alert_id: int) -> str:
        """Post the newest item, or a sample when a channel is not live. Notifies nobody."""
        alert = await self._get(alert_id)
        platform = self.platforms[alert["platform"]]
        channel = self._channel(alert)
        self.web.allow_local = await self.settings.get("local_feeds")
        items = await platform.fetch(alert["target"])
        items = [item for item in items if alert["extras"] or not item.extra]
        if items:
            item, what = items[0], "The current stream" if platform.live else "The newest post"
        elif platform.live:
            sample = platform.sample
            item, what = Item("sample", sample.title, alert["url"], game=sample.game), "A sample"
        else:
            raise AlertError("There is no post yet that could be shown.")
        await self._send(platform, alert, item, notify=False)
        return f"{what} is posted in #{channel.name}. Nobody was notified."

    # ------------------------------------------------------------ connections

    async def connections(self) -> list[dict]:
        """Which platforms have their keys. The keys themselves never leave the bot."""
        return [
            {"id": platform.id, "name": platform.name, "needed": platform.needs_key, "help": platform.help,
             "connected": await platform.connected(),
             "keys": [{"id": key.setting, "label": key.label} for key in platform.keys]}
            for platform in self.platforms.values() if platform.keys
        ]

    async def connect(self, platform_id, values) -> str | None:
        """Check and save the keys. Returns a warning if they could not be checked."""
        platform = self.platforms.get(platform_id) if isinstance(platform_id, str) else None
        if platform is None or not platform.keys:
            raise AlertError("Choose one of the offered platforms.")
        if not isinstance(values, dict):
            raise AlertError("'keys' must be a JSON object.")
        secrets = []
        for key in platform.keys:
            value = values.get(key.setting)
            value = value.strip() if isinstance(value, str) else ""
            if not value:
                raise AlertError(f"{platform.name}: enter the {key.label.replace('Client', 'client')}.")
            if len(value) > MAX_KEY or not value.isascii() or not value.isprintable() or " " in value:
                raise AlertError(f"{key.label}: that does not look like one. Copy it again.")
            secrets.append(value)
        warning = None
        try:
            await platform.check(secrets)
        except SourceError as error:
            if error.kind == "key":
                raise AlertError(f"{platform.name} does not accept this. Copy it again.") from None
            warning = f"Saved, but it could not be checked: {error.message}"
        for key, value in zip(platform.keys, secrets, strict=True):
            await self.settings.set(key.setting, value)
        for place in [place for place in self._due if place[0] == platform.id]:
            del self._due[place]
        return warning

    async def disconnect(self, platform_id):
        platform = self.platforms.get(platform_id) if isinstance(platform_id, str) else None
        if platform is None:
            raise AlertError("Choose one of the offered platforms.")
        for key in platform.keys:
            await self.settings.set(key.setting, "")

    # --------------------------------------------------------------- commands

    async def status(self) -> str:
        alerts = await self.describe()
        if not alerts:
            return "Nothing is followed yet. Add something on the Social Alerts page or with `/alerts add`."
        lines = []
        for alert in alerts:
            mark = "⏸️" if not alert["enabled"] else "⚠️" if alert["problem"] else "🔴" if alert["live"] else "✅"
            place = f"<#{alert['channel_id']}>" if alert["channel_name"] else "a deleted channel"
            name = discord.utils.escape_markdown(alert["name"][:60], ignore_links=False)
            line = f"{mark} `{alert['id']}` **{name}** ({self.platforms[alert['platform']].name}) in {place}"
            lines.append(line + (f"\n-# {alert['problem']}" if alert["problem"] else ""))
        text = ""
        for index, line in enumerate(lines):
            if len(text) + len(line) > MAX_LENGTH - 60:
                return f"{text}\n… and {len(lines) - index} more on the page."
            text = f"{text}\n{line}".strip()
        return text
