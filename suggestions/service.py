"""What happens to an idea. Commands, buttons and the page share this.

Messages in Discord are not changed right away. Every change is noted in the
database, and one task brings the messages up to date, so that many votes at
once need only a few edits and none gets lost in a restart.
"""

import asyncio
import contextlib
import secrets
import time
import weakref

import discord

from . import messages
from .errors import SuggestionError
from .neighbour import GitHubIssues
from .store import ORDERS, Store

DAY = 24 * 3600
PAUSE = 60                 # Between two rounds of looking after GitHub and messages that could not be changed.
BREATH = 1.5               # Between two rounds of changing messages.
PAGE = 20
MAX_TITLE, MAX_TEXT, MAX_ANSWER = 100, 3000, 1000
MAX_CATEGORIES, MAX_CATEGORY = 25, 50
MAX_PANEL_TITLE, MAX_PANEL_TEXT, MAX_BUTTON, MAX_SEARCH = 200, 2000, 60, 100
NEXT = {        # What staff can make of an idea.
    "waiting": ("open", "declined"),
    "open": ("approved", "declined", "done"),
    "approved": ("done", "declined", "open"),
    "declined": ("approved", "open"),
    "done": ("approved", "open"),
}
FILTERS = {**{status: (status,) for status in NEXT}, "all": tuple(NEXT)}
TOLD = {"approved": "Staff approved your idea **{}**.", "declined": "Staff declined your idea **{}**.",
        "done": "Your idea **{}** is done."}
FAILURES = (discord.HTTPException, OSError, TimeoutError)


def text(value, label: str, most: int, *, line: bool = True) -> str:
    if not isinstance(value, str):
        raise SuggestionError(f"{label} must be text.")
    value = messages.one_line(value) if line else value.replace("\r\n", "\n").strip()
    if len(value) > most:
        raise SuggestionError(f"{label} can have at most {most} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise SuggestionError(f"{label} contains characters that cannot be saved.") from None
    return value


class SuggestionService:
    def __init__(self, plugin):
        self.bot, self.log, self.settings = plugin.bot, plugin.log, plugin.settings
        self.store = Store(plugin.ctx.db)
        self.github = GitHubIssues(plugin.bot, plugin.log)
        self.forms = weakref.WeakSet()       # Open forms, which must not answer after a reload.
        self.stopping = False
        self._deciding = asyncio.Lock()      # Votes and decisions, one after the other.
        self._posting = asyncio.Lock()
        self._changed = asyncio.Event()
        self._later: set[int] = set()        # Ideas whose message could not be changed just now.
        self._handing: set[int] = set()      # Ideas that are being handed over right now.
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._tasks: list[asyncio.Task] = []

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()

    def begin(self):
        self._tasks = [asyncio.create_task(self._draw_forever(), name="suggestions-messages"),
                       asyncio.create_task(self._follow_forever(), name="suggestions-github")]

    async def stop(self):
        """Refuse new work and let database work finish before Doppler closes the database."""
        self.stopping = True
        for form in list(self.forms):
            form.stop()
        try:
            await asyncio.wait_for(self._idle.wait(), 5)
        except TimeoutError:
            self.log.warning("Stopped while a request was still running.")
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise SuggestionError("The plugin is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await work
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    async def _quietly(self, work):
        """For work in the background, which goes on after an error."""
        try:
            return await self.busy(work)
        except Exception as error:
            if not self.stopping and not isinstance(error, SuggestionError):
                self.log.exception("Background work failed.")

    # ---------------------------------------------------------------- Discord

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _connected(self) -> discord.Guild:
        if self.guild is None:
            raise SuggestionError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    @staticmethod
    def missing(channel, *, threads: bool = False) -> list[str]:
        permissions = channel.permissions_for(channel.guild.me)
        needed = [("view_channel", "View Channel"), ("send_messages", "Send Messages"), ("embed_links", "Embed Links")]
        if threads:
            needed.append(("create_public_threads", "Create Public Threads"))
        return [name for key, name in needed if not getattr(permissions, key)]

    def _channel(self, channel_id: int) -> discord.TextChannel:
        channel = self._connected().get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise SuggestionError("The channel is not a text channel or no longer exists.")
        if missing := self.missing(channel):
            raise SuggestionError(f"The bot needs {', '.join(missing)} in #{channel.name}.", 403)
        return channel

    def _partial(self, channel_id: int, message_id: int) -> discord.PartialMessage | None:
        channel = self.guild.get_channel(channel_id) if self.guild and message_id else None
        return channel.get_partial_message(message_id) if channel is not None else None

    async def _post(self, key: str, embed, view=None) -> discord.Message | None:
        """Post in the channel from a setting, if there is one that works. The page names what is wrong with it."""
        channel_id = await self.settings.get(key)
        if not channel_id:
            return None
        try:
            return await self._channel(channel_id).send(embed=embed, view=view, allowed_mentions=messages.NO_MENTIONS)
        except (SuggestionError, *FAILURES) as error:
            self.log.warning("A message could not be posted in channel %s: %s", channel_id, error)
            return None

    async def _tell(self, idea: dict, content: str):
        """Write to the author, who may have left or not accept messages."""
        member = self.guild.get_member(idea["user_id"]) if self.guild else None
        if member is None or not await self.settings.get("tell_author"):
            return
        with contextlib.suppress(*FAILURES):
            await member.send(messages.excerpt(content, 2000), allowed_mentions=messages.NO_MENTIONS)

    def url(self, idea: dict) -> str:
        return messages.jump_url(self.guild.id, idea) if self.guild else ""

    # -------------------------------------------------------------- new ideas

    async def is_staff(self, member) -> bool:
        permissions = member.guild_permissions
        if permissions.administrator or permissions.manage_guild:
            return True
        role_id = await self.settings.get("staff_role_id")
        return bool(role_id) and any(role.id == role_id for role in member.roles)

    async def categories(self) -> list[str]:
        found = (messages.one_line(name)[:MAX_CATEGORY].strip()
                 for name in (await self.settings.get("categories")).split(","))
        return list(dict.fromkeys(name for name in found if name))[:MAX_CATEGORIES]

    async def may_suggest(self, member):
        """Raises if they may not. Called before the form opens and again when it is sent."""
        staff = await self.is_staff(member)
        try:
            channel = self._channel(await self.settings.get("channel_id"))
        except SuggestionError as error:
            why = f" {error.message}" if staff else " Please tell the server's staff."
            raise SuggestionError(f"Suggestions are not set up yet.{why}") from None
        # Somebody who is not verified yet must not write to everybody this way.
        if not channel.permissions_for(member).view_channel:
            raise SuggestionError("You can send ideas once you can see the channel for them.", 403)
        if staff:
            return
        role_id = await self.settings.get("author_role_id")
        if role_id and all(role.id != role_id for role in member.roles):
            raise SuggestionError("You do not have the role that is needed to send ideas.", 403)
        limit = max(1, min(50, await self.settings.get("daily_limit")))
        if await self.store.count_since(member.id, time.time() - DAY) >= limit:
            raise SuggestionError(f"You can send {limit} idea{'s' if limit != 1 else ''} in 24 hours. "
                                  "Please try again later.", 429)

    async def submit(self, member, title: str, body: str, category: str = "") -> dict:
        title, body = text(title, "The title", MAX_TITLE), text(body, "The text", MAX_TEXT, line=False)
        if not title or not body:
            raise SuggestionError("Write a title and a text.")
        async with self._deciding:       # So that the limit holds for two forms at once.
            await self.may_suggest(member)
            wait = await self.settings.get("check_first") and not await self.is_staff(member)
            idea_id = await self.store.add(
                token=secrets.token_hex(12), user_id=member.id, named=int(await self.settings.get("show_author")),
                category=category, title=title, body=body, status="waiting" if wait else "open",
            )
        if wait:
            await self._ask_staff(idea_id)
        else:
            await self._show(idea_id)
        return await self._get(idea_id)

    async def _get(self, idea_id: int) -> dict:
        if (idea := await self.store.get(idea_id)) is None:
            raise SuggestionError("That idea does not exist any more.", 404)
        return idea

    async def _ask_staff(self, idea_id: int):
        idea = await self._get(idea_id)
        if posted := await self._post("review_channel_id", *messages.review(idea)):
            # Somebody may have decided on the page in the meantime, which change() lets the message catch up with.
            await self.store.change(idea_id, review_channel=posted.channel.id, review_message=posted.id)
            self._changed.set()

    async def _show(self, idea_id: int) -> bool:
        """Post an idea that is not in Discord. Whether it is there now."""
        async with self._posting:
            idea = await self._get(idea_id)
            if self._partial(idea["channel"], idea["message"]):
                return True
            if (posted := await self._post("channel_id", *messages.card(idea))) is None:
                return False
            await self.store.change(idea_id, channel=posted.channel.id, message=posted.id)
            self._changed.set()
        if await self.settings.get("threads"):
            try:
                await posted.create_thread(name=idea["title"])
            except FAILURES as error:
                self.log.warning("No thread could be opened for idea %s: %s", idea_id, error)
        return True

    async def show_again(self, idea_id: int):
        """For an idea whose message was deleted or could not be posted."""
        idea = await self._get(idea_id)
        if idea["status"] == "waiting":
            raise SuggestionError("Let the idea through first.", 409)
        self._channel(await self.settings.get("channel_id"))       # Says what is wrong, if anything is.
        if not await self._show(idea_id):
            raise SuggestionError("Discord did not accept the message. Try again in a moment.", 502)

    # ----------------------------------------------------------------- voting

    async def vote(self, member, idea_id: int, value: int) -> int:
        """Vote, change the vote or take it back. Returns the vote that counts now."""
        async with self._deciding:
            idea = await self._get(idea_id)
            if idea["status"] != "open":
                raise SuggestionError("Voting on this idea is over.", 409)
            if idea["user_id"] == member.id:
                raise SuggestionError("You cannot vote on your own idea.", 403)
            role_id = await self.settings.get("voter_role_id")
            if role_id and all(role.id != role_id for role in member.roles):
                raise SuggestionError("You do not have the role that is needed to vote.", 403)
            if await self.store.vote_of(idea_id, member.id) == value:
                value = 0
            await self.store.vote(idea_id, member.id, value)
        self._changed.set()
        return value

    # --------------------------------------------------------------- deciding

    async def decide(self, idea_id: int, status, answer="", *, seen=None, who: str, actor: int = 0,
                     issue: bool = False) -> dict:
        """`seen` is the state that whoever decides was looking at, and `issue` sends it to GitHub in any case."""
        answer = text(answer, "The answer", MAX_ANSWER, line=False)
        async with self._deciding:
            idea = await self._get(idea_id)
            before = idea["status"]
            if seen is not None and seen != before:
                raise SuggestionError(f"Somebody has already changed this idea. It is now: {messages.state(idea)}.",
                                      409)
            if status not in NEXT[before]:
                raise SuggestionError("That is not possible for this idea.", 409)
            changes = {"status": status, "decided_by": who, "answer": answer}
            if status == "done" and not answer:
                changes["answer"] = idea["answer"]
            elif status == "open":
                changes["answer"] = ""
            if status not in ("approved", "done") and idea["issue"] == "wanted":
                changes |= {"issue": "", "issue_problem": ""}
            elif status == "approved" and not idea["issue"] and (issue or await self.settings.get("github_auto")):
                changes["issue"] = "wanted"
            await self.store.change(idea_id, **changes)
        self._changed.set()
        if status != "declined" and not idea["channel"]:      # Nobody but staff has seen it until now.
            await self._show(idea_id)
        idea = await self._get(idea_id)
        if changes.get("issue"):
            idea = await self._hand_over(idea)
        if status != "open" and before != "waiting":
            await self._post("decision_channel_id", messages.decision(idea, self.url(idea)))
        if idea["user_id"] != actor:
            await self._tell_decision(idea, before)
        return idea

    async def _tell_decision(self, idea: dict, before: str):
        title, url = messages.plain(idea["title"]), self.url(idea)
        if idea["status"] in TOLD:
            lines = [TOLD[idea["status"]].format(title)]
            if idea["answer"]:
                lines.append(f"> {messages.honest(messages.one_line(idea['answer']))}")
            if idea["issue_url"]:
                lines.append(f"GitHub: {idea['issue_url']}")
        elif before == "waiting":
            lines = [f"Staff let your idea **{title}** through. Others can vote on it now."]
        else:
            return
        await self._tell(idea, "\n".join([*lines, url] if url else lines))

    async def delete(self, idea_id: int, member=None):
        """Without `member`, somebody on the page does it."""
        async with self._deciding, self._posting:
            idea = await self._get(idea_id)
            if member is not None and not await self.is_staff(member):
                if idea["user_id"] != member.id:
                    raise SuggestionError("You can only delete your own ideas.", 403)
                if idea["status"] not in ("waiting", "open"):
                    raise SuggestionError("Staff have already decided about it, so only they can delete this idea.",
                                          403)
            await self.store.delete(idea_id)
        for channel, message in ((idea["channel"], idea["message"]), (idea["review_channel"], idea["review_message"])):
            if partial := self._partial(channel, message):
                with contextlib.suppress(*FAILURES):
                    await partial.delete()
        # A thread has the ID of the message it was opened from.
        if idea["message"] and self.guild and (thread := self.guild.get_thread(idea["message"])):
            with contextlib.suppress(*FAILURES):
                await thread.delete(reason="Its idea was deleted")

    # --------------------------------------------------------------- messages

    async def _draw_forever(self):
        await self.bot.wait_until_ready()
        self._changed.set()       # There may be something left from before.
        while True:
            await self._changed.wait()
            self._changed.clear()
            await self._quietly(self.draw())
            await asyncio.sleep(BREATH)

    async def draw(self):
        """Bring the messages in Discord up to date."""
        for idea_id in await self.store.stale():
            if self.stopping:
                return
            if idea_id not in self._later and not await self._draw(idea_id):
                self._later.add(idea_id)

    async def _draw(self, idea_id: int) -> bool:
        idea = await self.store.get(idea_id)
        if idea is None:
            return True
        done = await self._edit(idea["channel"], idea["message"], *messages.card(idea))
        done &= await self._edit(idea["review_channel"], idea["review_message"], *messages.review(idea))
        if done:
            await self.store.drawn(idea)
        return done

    async def _edit(self, channel_id: int, message_id: int, embed, view) -> bool:
        """False if it has to be tried again."""
        partial = self._partial(channel_id, message_id)
        if partial is None:
            return True      # It is not there any more, or never was.
        try:
            await partial.edit(embed=embed, view=view)
        except discord.NotFound:
            await self.store.gone([message_id])
        except FAILURES as error:
            self.log.warning("The message of an idea could not be changed: %s", error)
            return False
        return True

    # ----------------------------------------------------------------- GitHub

    async def _follow_forever(self):
        await self.bot.wait_until_ready()
        while True:
            await self._quietly(self.follow())
            self._later.clear()
            self._changed.set()
            await asyncio.sleep(PAUSE)

    async def follow(self):
        """Hand over what could not be before, and look what became of the issues."""
        if not (await self.github.offer())["running"]:
            return
        for idea in await self.store.followed():
            if self.stopping:
                return
            if idea["id"] in self._handing:
                continue
            if idea["issue"] == "wanted":
                idea = await self._hand_over(idea)
                if idea["issue_number"]:
                    await self._tell(idea, f"Your idea **{messages.plain(idea['title'])}** is now on GitHub: "
                                           f"{idea['issue_url']}")
                continue
            try:
                report = await self.github.look_up(idea)
            except SuggestionError:
                return
            await self._record(idea, report)

    async def _hand_over(self, idea: dict) -> dict:
        member = self.guild.get_member(idea["user_id"]) if self.guild else None
        self._handing.add(idea["id"])
        try:
            report = await self.github.hand_over(
                idea, await self.settings.get("github_form"), source=self.url(idea),
                name=member.display_name if member and idea["named"] else "")
        except SuggestionError as error:
            await self._note(idea, issue_problem=error.message)
        else:
            await self._record(idea, report)
        finally:
            self._handing.discard(idea["id"])
        return await self._get(idea["id"])

    async def _note(self, idea: dict, **values):
        """Save what is different."""
        if any(idea[name] != value for name, value in values.items()):
            await self.store.change(idea["id"], **values)
            self._changed.set()

    async def _record(self, idea: dict, report: dict | None):
        if report is None:
            if not idea["issue_number"]:
                await self._note(idea, issue="", issue_state="",
                                 issue_problem="It was deleted in GitHub Issues Writer before it reached GitHub.")
            return
        closed = report["status"] == "closed" and idea["issue_state"] != "closed"
        await self._note(idea, issue="sent", issue_state=report["status"], issue_number=report["number"],
                         issue_url=report["url"], issue_problem=report["problem"])
        if closed and report["outcome"] in ("", "completed"):
            with contextlib.suppress(SuggestionError):        # Staff were faster.
                await self.decide(idea["id"], "done", seen="approved", who="GitHub")

    async def make_issue(self, idea_id: int) -> dict:
        async with self._deciding:
            idea = await self._get(idea_id)
            if idea["status"] not in ("approved", "done"):
                raise SuggestionError("Approve the idea first.", 409)
            if idea["issue"] == "sent":
                raise SuggestionError("This idea is already with GitHub Issues Writer.", 409)
            await self.store.change(idea_id, issue="wanted")
        return await self._hand_over(await self._get(idea_id))

    # ------------------------------------------------------------------ panel

    async def panel(self) -> dict:
        return await self.store.recall("panel") or {
            "channel_id": 0, "message_id": 0, "title": messages.PANEL_TITLE, "text": messages.PANEL_TEXT,
            "button": messages.PANEL_BUTTON}

    async def publish(self, channel_id: int, **values) -> str:
        """Post the panel and remove the previous one. Returns the channel's name."""
        async with self._posting:
            old = await self.panel()
            new = {
                "title": text(values.get("title", old["title"]), "The title", MAX_PANEL_TITLE),
                "text": text(values.get("text", old["text"]), "The text", MAX_PANEL_TEXT, line=False),
                "button": text(values.get("button", old["button"]), "The button's text", MAX_BUTTON),
            }
            if not new["title"] and not new["text"]:
                raise SuggestionError("Write a title or a text.")
            if not new["button"]:
                raise SuggestionError("The button needs a text.")
            channel = self._channel(channel_id)
            embed, view = messages.panel(new)
            try:
                posted = await channel.send(embed=embed, view=view, allowed_mentions=messages.NO_MENTIONS)
            except FAILURES:
                raise SuggestionError(f"The panel could not be posted in #{channel.name}.", 502) from None
            await self.store.remember("panel", {**new, "channel_id": channel.id, "message_id": posted.id})
            await self._remove_panel(old)
            return channel.name

    async def remove_panel(self):
        async with self._posting:
            old = await self.panel()
            self._connected()
            await self.store.remember("panel", {**old, "channel_id": 0, "message_id": 0})
            await self._remove_panel(old)

    async def _remove_panel(self, panel: dict):
        if partial := self._partial(panel["channel_id"], panel["message_id"]):
            with contextlib.suppress(*FAILURES):
                await partial.delete()

    # ---------------------------------------------------------------- reading

    async def top(self, member, limit: int) -> list[dict]:
        """The open ideas with the most votes, without those the member cannot see."""
        guild = self._connected()
        found = []
        for idea in await self.store.page(("open",), order="votes", limit=100):
            channel = guild.get_channel(idea["channel"]) if idea["message"] else None
            if channel is not None and channel.permissions_for(member).view_channel:
                found.append(idea)
        return found[:limit]

    async def notices(self, github: dict) -> list[str]:
        """What is in the way, for the page."""
        found = []
        get = self.settings.get
        if not await get("channel_id"):
            found.append("Choose a channel for ideas under Settings. Until then, nobody can send any.")
        if await get("check_first") and not await get("review_channel_id"):
            found.append("There is no channel for ideas to check, so staff only see them on this page.")
        for key, name in (("channel_id", "ideas"), ("review_channel_id", "ideas to check"),
                          ("decision_channel_id", "decisions")):
            channel_id = await get(key)
            if not channel_id or self.guild is None:
                continue
            try:
                channel = self._channel(channel_id)
                if key == "channel_id" and await get("threads") and self.missing(channel, threads=True):
                    found.append(f"The bot needs Create Public Threads in #{channel.name} to open threads.")
            except SuggestionError as error:
                found.append(f"Channel for {name}: {error.message}")
        if await get("github_auto") and not github["ready"]:
            found.append("Approved ideas wait for GitHub: " + (
                "GitHub Issues Writer is not connected to a repository." if github["running"]
                else "GitHub Issues Writer 1.2.0 or newer is not running."))
        elif github["ready"] and not github["form_exists"]:
            found.append("The form chosen for GitHub does not exist in GitHub Issues Writer. Choose another one under "
                         "Settings.")
        return found

    async def github_state(self) -> dict:
        offer = await self.github.offer()
        form = (await self.settings.get("github_form")).strip().lower()
        return {**offer, "form_exists": form in [name.lower() for name in offer["forms"]]}

    async def overview(self) -> dict:
        guild, panel, counts = self.guild, await self.panel(), await self.store.counts()
        github = await self.github_state()
        channels = [] if guild is None else [
            {"id": str(channel.id), "name": channel.name, "category": category.name if category else "",
             "missing": self.missing(channel)}
            for category, channels in guild.by_category() for channel in channels
            if isinstance(channel, discord.TextChannel)
        ]
        return {
            "connected": guild is not None,
            "notices": await self.notices(github),
            "counts": {status: counts.get(status, 0) for status in NEXT},
            "github": {"ready": github["ready"] and github["form_exists"], "repository": github["repository"],
                       "auto": await self.settings.get("github_auto")},
            "panel": {"channel_id": str(panel["channel_id"] or ""), "title": panel["title"], "text": panel["text"],
                      "button": panel["button"], "posted": bool(panel["message_id"])},
            "channels": channels,
            "limits": {"answer": MAX_ANSWER, "panel_title": MAX_PANEL_TITLE, "panel_text": MAX_PANEL_TEXT,
                       "button": MAX_BUTTON, "search": MAX_SEARCH},
        }

    def describe(self, idea: dict) -> dict:
        """For the page."""
        member = self.guild.get_member(idea["user_id"]) if self.guild else None
        here = self._partial(idea["channel"], idea["message"]) is not None
        return {
            "id": str(idea["id"]), "title": idea["title"], "body": idea["body"], "category": idea["category"],
            "from": member.display_name if member else None, "named": bool(idea["named"]),
            "status": idea["status"], "state": messages.STATES[idea["status"]][1], "answer": idea["answer"],
            "decided_by": idea["decided_by"], "created_at": idea["created_at"], "up": idea["up"], "down": idea["down"],
            "url": self.url(idea) if here else "",
            # Nobody misses an idea that was declined before it was shown.
            "lost": self.guild is not None and not here and idea["status"] != "waiting"
            and bool(idea["channel"] or idea["status"] != "declined"),
            "issue": {"wanted": idea["issue"] == "wanted", "sent": idea["issue"] == "sent",
                      "number": idea["issue_number"], "url": idea["issue_url"], "problem": idea["issue_problem"]},
        }

    async def ideas(self, which, order, search, skip: int) -> dict:
        if which not in FILTERS or order not in ORDERS:
            raise SuggestionError("There is no such list.")
        found = await self.store.page(FILTERS[which], order=order, search=text(search, "The search", MAX_SEARCH),
                                      skip=skip, limit=PAGE + 1)
        return {"ideas": [self.describe(idea) for idea in found[:PAGE]], "more": len(found) > PAGE}
