"""Saved messages and their posted copies. Commands, buttons and the page share this."""

import asyncio
import contextlib
import copy
import json
import time
from weakref import WeakValueDictionary

import discord

from . import convert
from .errors import BuilderError
from .payload import PLACEHOLDERS, Context, Rendered, fill, look, render
from .pictures import MAX_SIZE, Pictures
from .places import KINDS, MAX_TITLE, Places, missing
from .roles import Roles
from .spec import LIMITS, MAX_SENDER, ROLE_LISTS, UPLOAD, check, pictures_in, pressable, texts_in, uploads_in
from .store import KEEP_VERSIONS, Store
from .templates import TEMPLATES

MAX_SAVED = 200
MAX_POSTS = 25            # Copies of one message.
PATIENCE = 45             # The dashboard gives up on a request after 60 seconds.
SLOW = 15                 # Publishing may wait for an hour when Discord's limit is reached.
FIRST_LOOK = 60
LIVE = (10, 1440)
RESTARTING = "The plugin is restarting. Try again in a moment."


class BuilderService:
    def __init__(self, plugin):
        self.bot, self.settings, self.log = plugin.bot, plugin.settings, plugin.log
        self.store = Store(plugin.ctx.db)
        self.pictures = Pictures(plugin.ctx.data_dir / "pictures")
        self.places = Places(self.bot, self.pictures)
        self.roles = Roles(self.bot, self.settings, self.log)
        self.stopping = False
        self.forms: set = set()              # Forms that are open in Discord, to be stopped with the plugin.
        self._lock = asyncio.Lock()          # Held while messages are saved, posted or changed.
        self._people: WeakValueDictionary = WeakValueDictionary()
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._task: asyncio.Task | None = None

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()

    def begin(self):
        self._task = asyncio.create_task(self._run(), name="embedbuilder-live")

    async def stop(self):
        """Refuse new work and let database work finish before Doppler closes the database."""
        self.stopping = True
        for form in list(self.forms):
            form.stop()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        try:
            await asyncio.wait_for(self._idle.wait(), 8)
        except TimeoutError:
            self.log.warning("Stopped while a message was still being posted or changed.")

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise BuilderError(RESTARTING, 503)
        self._running += 1
        self._idle.clear()
        try:
            return await work
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    async def _run(self):
        await self.bot.wait_until_ready()
        wait = FIRST_LOOK
        while not self.stopping:
            await asyncio.sleep(wait)
            try:
                await self.busy(self.refresh())
                await self.busy(self._tidy())
                minutes = await self.settings.get("live_minutes")
                wait = min(max(minutes, LIVE[0]), LIVE[1]) * 60
            except Exception:
                wait = LIVE[0] * 60
                if not self.stopping:
                    self.log.exception("Keeping live messages up to date failed.")

    async def _tidy(self):
        await self.pictures.tidy(set().union(*map(uploads_in, await self.store.specs())))

    # ---------------------------------------------------------------- reading

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    async def _get(self, saved_id: int) -> dict:
        if (saved := await self.store.get(saved_id)) is None:
            raise BuilderError("That message does not exist any more.", 404)
        return saved

    def _context(self, posted_at: int | None = None, user=None) -> Context:
        now = int(time.time())
        return Context(self.places.connected(), posted_at or now, now, user)

    async def names(self, search: str = "") -> list[tuple[int, str]]:
        search = search.casefold()
        return [(saved["id"], saved["name"]) for saved in await self.store.all() if search in saved["name"].casefold()]

    async def by_name(self, value: str) -> dict:
        """What somebody chose from the list of a command, or typed themselves."""
        saved = await self.store.all()
        found = [one for one in saved if str(one["id"]) == value] or [
            one for one in saved if one["name"].casefold() == value.strip().casefold()]
        if not found:
            raise BuilderError("There is no saved message with this name.", 404)
        return found[0]

    def _place(self, guild, channel_id: int) -> str | None:
        channel = guild and (guild.get_channel(channel_id) or guild.get_thread(channel_id))
        return channel.name if channel else None

    async def overview(self) -> dict:
        guild, posts, saved = self.guild, await self.store.posts(), await self.store.all()
        known, messages = {one["id"] for one in saved}, []
        hold_up = await self.roles.hold_up(guild) if guild else None
        for one in saved:
            own, spec = [post for post in posts if post["saved_id"] == one["id"]], one["spec"]
            messages.append({
                "id": str(one["id"]), "name": one["name"], "layout": spec["layout"], "live": spec["live"],
                "changed_at": one["changed_at"], "posts": len(own),
                "outdated": sum(post["revision"] != one["revision"] for post in own),
                "trouble": bool(any(post["problem"] for post in own) or guild and await self._problems(
                    guild, spec, known, hold_up)),
                "excerpt": " ".join(next((text for text in texts_in(spec) if text), "").split())[:120],
            })
        return {
            "connected": guild is not None, "messages": messages,
            "limits": LIMITS | {"messages": MAX_SAVED, "posts": MAX_POSTS, "post_title": MAX_TITLE, "upload": MAX_SIZE,
                                "versions": KEEP_VERSIONS},
            "templates": [{**one, "message": self.complete(one["message"])} for one in TEMPLATES],
            "placeholders": [{"word": f"{{{word}}}", "about": about} for word, about in PLACEHOLDERS.items()],
            "server": self._server(guild),
        }

    @staticmethod
    def complete(message: dict) -> dict:
        return {**check({**message, "name": "x"}), "name": ""}

    @staticmethod
    def _server(guild) -> dict | None:
        """What the preview fills in."""
        if guild is None:
            return None
        return {
            "name": guild.name, "icon": guild.icon.url if guild.icon else None, "members": guild.member_count or 0,
            "boosts": guild.premium_subscription_count, "roles": len(guild.roles) - 1,
            "channels": sum(not isinstance(one, discord.CategoryChannel) for one in guild.channels),
        }

    async def options(self) -> dict:
        guild = self.places.connected()
        channels = [(category, channel) for category, found in guild.by_category() for channel in found
                    if isinstance(channel, KINDS)]
        described = []
        for category, channel in channels:
            forum = isinstance(channel, discord.ForumChannel)
            described.append({
                "id": str(channel.id), "name": channel.name, "category": category.name if category else "",
                "missing": missing(channel), "webhook": not missing(channel, webhook=True),
                "news": isinstance(channel, discord.TextChannel) and channel.is_news(), "forum": forum,
                "needs_tag": forum and channel.flags.require_tag,
                "tags": [{"id": str(tag.id), "name": tag.name} for tag in channel.available_tags] if forum else [],
            })
        for thread in sorted(guild.threads, key=lambda one: one.name.casefold()):
            described.append({"id": str(thread.id), "name": thread.name, "missing": missing(thread), "forum": False,
                              "category": "Threads", "webhook": thread.parent is not None and not missing(
                                  thread.parent, webhook=True), "news": False, "needs_tag": False, "tags": []})
        return {
            "channels": described,
            "roles": [{"id": str(role.id), "name": role.name, "colour": str(role.colour),
                       "members": len(role.members), "problem": await self.roles.problem(guild, role)}
                      for role in sorted(guild.roles, reverse=True) if not role.is_default()],
            "emojis": [{"name": emoji.name, "code": str(emoji), "url": emoji.url} for emoji in guild.emojis
                       if emoji.is_usable()],
        }

    async def message(self, saved_id: int) -> dict:
        """Everything the editor shows about one message."""
        saved, guild, presses = await self._get(saved_id), self.guild, await self.store.presses(saved_id)
        posts = await self.store.posts(saved_id)
        known = {number for number, _ in await self.names()}
        return {
            "id": str(saved_id), "revision": saved["revision"], "spec": saved["spec"],
            "problems": await self._problems(guild, saved["spec"], known, await self.roles.hold_up(guild))
            if guild else [],
            "posts": [{
                "id": str(post["id"]), "channel": self._place(guild, post["channel_id"]),
                "url": f"https://discord.com/channels/{guild.id if guild else '@me'}/{post['channel_id']}/"
                       f"{post['message_id']}",
                "posted_at": post["posted_at"], "outdated": post["revision"] != saved["revision"],
                "problem": post["problem"],
            } for post in posts],
            "presses": presses,
            "versions": [{"revision": revision, "saved_at": moment}
                         for revision, moment in await self.store.versions(saved_id)],
        }

    async def _problems(self, guild, spec: dict, known: set[int], hold_up: str | None) -> list[str]:
        """What will not work although it can be saved."""
        found, roles = [], set()
        for _, one in pressable(spec):
            chosen = [int(role) for key in ROLE_LISTS for role in one[key]]
            roles.update(chosen)
            label = one["label"] or one["emoji"]
            if one["needs"] and guild.get_role(int(one["needs"])) is None:
                found.append(f"Nobody can use “{label}”, because the role it needs was deleted.")
            if one["show"] and int(one["show"]) not in known:
                found.append(f"The message that “{label}” opens was deleted.")
            if not (chosen or one["answer"] or one["show"]):
                found.append(f"“{label}” does nothing yet. Choose what happens when somebody presses it.")
        for role_id in sorted(roles):
            role = guild.get_role(role_id)
            if problem := await self.roles.problem(guild, role) if role else "A button uses a role that was deleted.":
                found.append(problem)
        if roles and hold_up:
            found.append(hold_up)
        if any(self.pictures.path(name) is None for name in uploads_in(spec)):
            found.append("An uploaded picture no longer exists. Choose it again.")
        return list(dict.fromkeys(found))

    # ----------------------------------------------------------------- saving

    async def save(self, saved_id: int | None, revision, values, adopt=None) -> dict:
        """Save a message, also as a new one. `adopt` is a posted message that belongs to it from now on."""
        spec = check(values)
        kept = await self._keep_pictures(spec)
        async with self._lock:
            now = int(time.time())
            if any(name.casefold() == spec["name"].casefold() and number != saved_id
                   for number, name in await self.names()):
                raise BuilderError(f"There is already a message called “{spec['name']}”. Choose another name.", 409)
            if saved_id is None:
                if len(await self.names()) >= MAX_SAVED:
                    raise BuilderError(f"There can be at most {MAX_SAVED} messages. Delete one first.")
                place = await self._adoptable(adopt) if adopt is not None else None
                saved_id = await self.store.add(spec, now)
                if place:
                    await self.store.add_post(saved_id=saved_id, revision=0, posted_at=now, **place)
            else:
                saved = await self._get(saved_id)
                if type(revision) is not int or revision != saved["revision"]:
                    raise BuilderError("Somebody else has changed this message in the meantime. Use Refresh to see "
                                       "their version. Yours is lost then, so copy what you need first.", 409)
                if spec != saved["spec"]:
                    await self.store.change(saved_id, revision + 1, spec, now)
        return {"message": await self.message(saved_id), "kept": kept}

    async def _keep_pictures(self, spec: dict) -> int:
        """Addresses of files in Discord messages stop working after a day, so keep the pictures themselves."""
        kept: dict[str, str] = {}
        for place, key in pictures_in(spec):
            url = place[key]
            if url not in kept and (name := await self.pictures.fetch(url)):
                kept[url] = UPLOAD + name
            place[key] = kept.get(url, url)
        return len(kept)

    async def delete(self, saved_id: int, posts) -> dict:
        """Delete a message, and if asked its posted copies as well."""
        if not isinstance(posts, bool):
            raise BuilderError("'posts' must be true or false.")
        async with self._lock:
            saved = await self._get(saved_id)
            if posts:
                for post in await self.store.posts(saved_id):
                    await self.places.delete(post)
                    await self.store.forget_post(post["id"])
            await self.store.delete(saved_id)
        return {"name": saved["name"]}

    async def version(self, saved_id: int, revision: int) -> dict:
        if (spec := await self.store.version(saved_id, revision)) is None:
            raise BuilderError("That version does not exist any more.", 404)
        return {"spec": spec}

    # ---------------------------------------------------------------- posting

    async def post(self, saved_id: int, channel_id: int, *, silent=False, publish=False, pin=False, title="",
                   tags=()) -> dict:
        for name, value in (("silent", silent), ("publish", publish), ("pin", pin)):
            if not isinstance(value, bool):
                raise BuilderError(f"'{name}' must be true or false.")
        async with self._lock:
            saved, channel = await self._get(saved_id), await self.places.find(channel_id)
            spec = saved["spec"]
            if len(await self.store.posts(saved_id)) >= MAX_POSTS:
                raise BuilderError(f"A message can be posted in at most {MAX_POSTS} places. Delete a copy first.")
            chosen = self._tags(channel, tags)
            title = " ".join(title.split())[:MAX_TITLE] if isinstance(title, str) else ""
            context = self._context()
            place = await self.places.send(
                channel, spec, render(saved_id, spec, context), silent=silent,
                title=title or spec["name"][:MAX_TITLE], tags=chosen)
            where, message_id, webhook_id, message = place
            await self.store.add_post(
                saved_id=saved_id, channel_id=where, message_id=message_id, webhook_id=webhook_id,
                layout=spec["layout"], revision=saved["revision"], look=look(saved_id, spec, context),
                posted_at=context.now)
        warnings = []
        if pin and (trouble := await self._afterwards(message.pin(), "pinned. The bot needs Pin Messages")):
            warnings.append(trouble)
        if publish and isinstance(channel, discord.TextChannel) and channel.is_news() and (
                trouble := await self._afterwards(message.publish(), "published. Discord allows 10 an hour")):
            warnings.append(trouble)
        return {"channel": channel.name, "warnings": warnings,
                "url": f"https://discord.com/channels/{channel.guild.id}/{where}/{message_id}"}

    @staticmethod
    async def _afterwards(work, what: str) -> str | None:
        try:
            await asyncio.wait_for(work, SLOW)
        except (discord.HTTPException, OSError, TimeoutError):
            return f"It was posted, but not {what}."
        return None

    @staticmethod
    def _tags(channel, tags) -> list[discord.ForumTag]:
        if not isinstance(channel, discord.ForumChannel):
            return []
        if not isinstance(tags, list | tuple) or len(tags) > 5:
            raise BuilderError("Choose at most 5 tags.")
        chosen = [tag for tag in channel.available_tags if str(tag.id) in tags]
        if channel.flags.require_tag and not chosen:
            raise BuilderError(f"#{channel.name} needs at least one tag for each post.")
        return chosen

    async def update(self, saved_id: int) -> dict:
        """Make all posted copies look like the message does now."""
        started, changed, failed, left = time.monotonic(), 0, [], 0
        async with self._lock:
            saved = await self._get(saved_id)
            # First those that are behind, so that pressing again gets to the rest.
            posts = sorted(await self.store.posts(saved_id), key=lambda post: post["revision"] == saved["revision"])
            for post in posts:
                if time.monotonic() - started > PATIENCE:
                    left += 1
                elif problem := await self._change(saved, post):
                    failed.append(problem)
                else:
                    changed += 1
        return {"changed": changed, "failed": list(dict.fromkeys(failed)), "left": left}

    async def _change(self, saved: dict, post: dict, rendered: Rendered | None = None) -> str | None:
        """Returns why it did not work. A copy that no longer exists is forgotten."""
        spec, context = saved["spec"], self._context(post["posted_at"])
        try:
            await self.places.change(post, rendered or render(saved["id"], spec, context))
        except BuilderError as error:
            if error.status == 404:
                await self.store.forget_post(post["id"])
                return "A copy was deleted in Discord, so it is no longer listed."
            if error.message != post["problem"]:
                self.log.warning("A posted copy of %r could not be changed: %s", saved["name"], error.message)
                await self.store.change_post(post["id"], problem=error.message)
            return error.message
        await self.store.change_post(post["id"], revision=saved["revision"], layout=spec["layout"], problem="",
                                     look=look(saved["id"], spec, context))
        return None

    async def refresh(self):
        """Change copies of live messages whose numbers are different by now."""
        for saved in await self.store.all():
            if not saved["spec"]["live"]:
                continue
            for post in await self.store.posts(saved["id"]):
                if self.stopping or self.guild is None:
                    return
                async with self._lock:
                    # Either may have been changed or deleted while another one was busy.
                    fresh, post = await self.store.get(saved["id"]), await self.store.post(post["id"])
                    # Somebody who saved without updating the copies may not be done yet.
                    if not fresh or not post or post["revision"] != fresh["revision"]:
                        continue
                    try:
                        now = look(saved["id"], fresh["spec"], self._context(post["posted_at"]))
                        if now != post["look"]:
                            await self._change(fresh, post)
                    except BuilderError as error:
                        self.log.warning("The live message %r was not changed: %s", fresh["name"], error.message)

    async def remove_post(self, post_id: int) -> dict:
        async with self._lock:
            if (post := await self.store.post(post_id)) is None:
                raise BuilderError("That copy is not listed any more.", 404)
            await self.places.delete(post)
            await self.store.forget_post(post_id)
        return await self.message(post["saved_id"])

    # ------------------------------------------------------ import and export

    async def read(self, text) -> dict:
        """A message from a link or from JSON, for the editor. Nothing is saved."""
        if not isinstance(text, str) or not text.strip():
            raise BuilderError("Paste a link to a message, or its JSON.")
        adopt = None
        if link := convert.LINK.fullmatch(text.strip()):
            data, name, lost, adopt = await self._from_discord(*map(int, link.groups()))
        else:
            data, name, lost = convert.parse(text)
            data = copy.deepcopy(data)
        name = self._free_name(" ".join(name.split())[:LIMITS["name"]] or "Imported message",
                               {known.casefold() for _, known in await self.names()})
        spec = check({**data, "name": name})
        if convert.without_targets(spec):
            lost.append("Which messages its buttons open. Choose them again in the editor.")
        return {"spec": spec, "lost": lost, "adopt": adopt}

    @staticmethod
    def _free_name(name: str, taken: set[str]) -> str:
        if name.casefold() not in taken:
            return name
        return next(free for number in range(2, MAX_SAVED + 3)
                    if (free := f"{name[:LIMITS['name'] - 5]} {number}").casefold() not in taken)

    async def _message(self, guild_id: int, channel_id: int, message_id: int) -> tuple:
        if guild_id != self.places.connected().id:
            raise BuilderError("That message is on another server. Copy its JSON in an embed builder and paste that.")
        channel = await self.places.find(channel_id)
        if isinstance(channel, discord.ForumChannel):
            raise BuilderError("That is a forum and not a message.")
        try:
            return channel, await channel.fetch_message(message_id)
        except discord.NotFound:
            raise BuilderError("That message does not exist any more.", 404) from None
        except discord.Forbidden:
            raise BuilderError(f"The bot needs View Channel and Read Message History in #{channel.name}.",
                               403) from None
        except (discord.HTTPException, OSError, TimeoutError):
            raise BuilderError("Discord did not answer. Try again in a moment.", 502) from None

    async def _from_discord(self, guild_id: int, channel_id: int, message_id: int) -> tuple:
        channel, message = await self._message(guild_id, channel_id, message_id)
        reader, components = convert.Reader(), [one.to_dict() for one in message.components]
        data = {
            "content": message.content, "components": components, "flags": message.flags.value,
            # Previews of links are not part of a message.
            "embeds": [embed.to_dict() for embed in message.embeds if embed.type == "rich"],
        }
        spec = reader.message(data)
        if message.attachments:
            reader.lost("Attached files. Upload pictures again in the editor.")
        if message.webhook_id:
            # Discord does not allow every name here that some apps have.
            with contextlib.suppress(BuilderError):
                sender = {"name": message.author.display_name[:MAX_SENDER], "avatar": ""}
                check({"name": "x", "content": "x", "sender": sender})
                spec["sender"] = sender
        mine = await self._is_mine(channel, message, components)
        adopt = {"channel_id": str(channel_id), "message_id": str(message_id)} if mine else None
        return spec, "", reader.left_out, adopt

    async def _is_mine(self, channel, message, components: list[dict]) -> bool:
        """Whether the bot can change this message without breaking something of another plugin."""
        if convert.custom_ids(components) or await self.store.posted(message.id):
            return False
        if message.webhook_id:
            return await self.places.owns_webhook(channel, message.webhook_id)
        return message.author.id == self.bot.user.id and message.type is discord.MessageType.default

    async def _adoptable(self, adopt) -> dict:
        """Look again, because the page only says which message it means."""
        ids = [adopt.get(key) for key in ("channel_id", "message_id")] if isinstance(adopt, dict) else []
        if len(ids) != 2 or any(not isinstance(one, str) or not one.isascii() or not one.isdigit() or len(one) > 19
                                for one in ids):
            raise BuilderError("'adopt' must name a channel and a message.")
        channel, message = await self._message(self.places.connected().id, *map(int, ids))
        if not await self._is_mine(channel, message, [one.to_dict() for one in message.components]):
            raise BuilderError("The bot cannot take over this message. Save it without that, and post it again.")
        return {"channel_id": channel.id, "message_id": message.id, "webhook_id": message.webhook_id or 0,
                "layout": "cards" if message.flags.components_v2 else "classic"}

    async def export(self, saved_id: int) -> dict:
        saved = await self._get(saved_id)
        rendered = render(saved_id, saved["spec"], self._context())
        return {
            "own": json.dumps({convert.OWN: 1, "message": saved["spec"]}, ensure_ascii=False, indent=2),
            "discord": json.dumps(rendered.payload(), ensure_ascii=False, indent=2),
            "uploads": len(rendered.uploads),
        }

    # ---------------------------------------------------------------- presses

    def private(self, saved_id: int, spec: dict, user) -> tuple[Rendered, list[discord.File]]:
        """A message as only one member sees it."""
        rendered = render(saved_id, spec, self._context(user=user))
        return rendered, self.pictures.files(rendered.uploads)

    async def pressed(self, user, menu: bool, saved_id: int, key: str, chosen: str) -> dict:
        """What a press leads to: `texts` to answer with, and the saved message to `show`."""
        saved, guild = await self.store.get(saved_id), self.places.connected()
        wanted = (key, chosen) if menu else ("", key)
        action = next((one for where, one in pressable(saved["spec"]) if (where, one["key"]) == wanted),
                      None) if saved else None
        if action is None or action.get("disabled"):
            raise BuilderError("This button is no longer in use.")
        if action["needs"] and all(str(role.id) != action["needs"] for role in user.roles):
            raise BuilderError(f"You need the <@&{action['needs']}> role for this.")
        texts = []
        if any(action[key] for key in ROLE_LISTS):
            async with self._people.setdefault(user.id, asyncio.Lock()):
                texts = await self.roles.change(guild, user.id, action, saved["name"])
        if action["answer"]:
            answer = fill(action["answer"], self._context(user=user))
            texts = [answer if len(answer) <= 2000 else answer[:1999] + "…", *texts]
        target = await self.store.get(int(action["show"])) if action["show"] else None
        if not texts and target is None:
            raise BuilderError("Nothing is set up for this yet. Please tell an administrator.")
        await self.store.pressed(saved_id, action["key"])
        return {"texts": texts, "show": target}

    # ------------------------------------------------------- deleted in Discord

    async def forget(self, message_ids):
        await self.store.forget_messages(message_ids)

    async def forget_channel(self, channel_id: int):
        await self.store.forget_channel(channel_id)
