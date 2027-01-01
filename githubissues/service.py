"""The way of a report from Discord to GitHub. Commands, buttons and the page share this.

A report is stored first and sent afterwards, so that nothing is lost while
GitHub cannot be reached. Before sending one again whose outcome is unknown,
the bot looks for the mark it leaves in every issue.
"""

import asyncio
import contextlib
import secrets
import time
import weakref
from datetime import UTC, datetime

import discord

from . import messages, spec, text
from .errors import GitHubError, IssueError
from .github import GitHub
from .store import Store

PAUSE = 5 * 60               # Between two rounds of trying again and reading what changed on GitHub.
DAY = 24 * 3600
PAGE = 20
MAX_PAGES = 10
MAX_PANEL_TITLE, MAX_PANEL_TEXT, MAX_BUTTON, MAX_REASON = 200, 2000, 60, 500
FILTERS = {
    "waiting": ("waiting",), "trouble": ("queued", "failed"),
    "all": ("waiting", "queued", "failed", "rejected", "open", "closed"),
}


class IssueService:
    def __init__(self, plugin):
        self.bot, self.log, self.settings = plugin.bot, plugin.log, plugin.settings
        self.store = Store(plugin.ctx.db)
        self.github = GitHub()
        self.kinds: dict[int, dict] = {}
        self.forms = weakref.WeakSet()       # Open forms, which must not answer after a reload.
        self.connection: dict = {}           # What GitHub last said about the repository.
        self.trouble: dict[str, str] = {}    # Problems by repository.
        self.paused_until = 0.0
        self.stopping = False
        self._deciding = asyncio.Lock()      # Two people cannot decide about the same report.
        self._sending = asyncio.Lock()       # One issue at a time, as GitHub asks for.
        self._editing = asyncio.Lock()
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._task: asyncio.Task | None = None

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()
        self.kinds = await self.store.kinds()
        if not self.kinds:      # The last one cannot be deleted, so this is the first start.
            for first in spec.FIRST:
                await self.store.add_kind(first)
            self.kinds = await self.store.kinds()

    def begin(self):
        self._task = asyncio.create_task(self._run(), name="githubissues-background")

    async def stop(self):
        """Refuse new work and let database work finish before Doppler closes the database."""
        self.stopping = True
        for form in list(self.forms):
            form.stop()
        try:
            await asyncio.wait_for(self._idle.wait(), 5)
        except TimeoutError:
            self.log.warning("Stopped while a request was still running.")
        # Ends a request that still waits for GitHub. The mark tells later whether it arrived.
        await self.github.close()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._idle.wait(), 2)
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise IssueError("The plugin is restarting. Try again in a moment.", 503)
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
        while not self.stopping:
            for work in (self.check, self.retry, self.sync):
                try:
                    await self.busy(work())
                except Exception as error:
                    if not self.stopping and not isinstance(error, IssueError):
                        self.log.exception("Background work failed.")
            await asyncio.sleep(PAUSE)

    # ----------------------------------------------------------------- GitHub

    async def token(self) -> str:
        return (await self.settings.get("github_token") or "").strip()

    async def main_repository(self) -> str:
        try:
            return spec.repository(await self.settings.get("repository"))
        except IssueError:
            return ""

    async def _ask(self, repository: str, request):
        """Wait for a request unless GitHub asked for a break, and remember what is wrong with a repository."""
        if time.time() < self.paused_until:
            request.close()
            raise GitHubError("GitHub asked the bot to slow down. It goes on by itself in a while.")
        try:
            answer = await request
        except GitHubError as error:
            if error.wait:
                self.paused_until = time.time() + error.wait
            if not error.refused and not self.stopping:
                if self.trouble.get(repository) != error.message:
                    self.log.warning("GitHub, %s: %s", repository, error.message)
                self.trouble[repository] = error.message
            raise
        self.trouble.pop(repository, None)
        return answer

    async def check(self):
        """Look at the repository from the settings."""
        token, repository = await self.token(), await self.main_repository()
        if not token or not repository:
            self.connection = {}
            return
        if self.connection.get("repository") != repository:
            self.connection = {}
        found = await self._ask(repository, self.github.repository(token, repository))
        self.connection = {"repository": repository, **found}

    async def connect(self, token, repository) -> str | None:
        """Save both after trying them. Returns a warning if GitHub could not be asked."""
        repository = spec.repository(repository, needed=True)
        if token is None:
            token = await self.token()
        elif not isinstance(token, str) or len(token) > 500 or not token.strip().isascii() \
                or not token.strip().isprintable() or " " in token.strip():
            raise IssueError("That does not look like a token.")
        token = token.strip()
        if not token:
            raise IssueError("Enter a token.")
        warning, found = None, None
        try:
            found = await self.github.repository(token, repository)
        except GitHubError as error:
            if not error.unclear and not error.wait:
                raise
            warning = f"Saved, but it could not be checked: {error.message}"
        await self.settings.set("github_token", token)
        await self.settings.set("repository", repository)
        self.trouble.clear()
        self.connection = {"repository": repository, **found} if found else {}
        return warning

    async def disconnect(self):
        await self.settings.set("github_token", "")
        self.trouble.clear()
        self.connection = {}

    async def labels(self, repository) -> dict:
        repository = spec.repository(repository) or await self.main_repository()
        token = await self.token()
        if not token or not repository:
            raise IssueError("Connect a repository first.")
        found = await self._ask(repository, self.github.labels(token, repository))
        return {"repository": repository, "labels": found}

    # ---------------------------------------------------------------- members

    async def is_staff(self, member) -> bool:
        permissions = member.guild_permissions
        if permissions.administrator or permissions.manage_guild:
            return True
        role_id = await self.settings.get("staff_role_id")
        return bool(role_id) and any(role.id == role_id for role in member.roles)

    async def may_report(self, member):
        """Raises if they may not. Called before the form opens and again when it is sent."""
        if not await self.token() or not await self.main_repository():
            raise IssueError("Reports are not set up yet. Please tell the server's staff.")
        if await self.is_staff(member):
            return
        role_id = await self.settings.get("reporter_role_id")
        if role_id and all(role.id != role_id for role in member.roles):
            raise IssueError("You do not have the role that is needed to send reports.", 403)
        limit = max(1, min(50, await self.settings.get("daily_limit")))
        if await self.store.count_since(member.id, time.time() - DAY) >= limit:
            raise IssueError(f"You can send {limit} report{'s' if limit != 1 else ''} in 24 hours. "
                             "Please try again later.", 429)

    def kind(self, kind_id) -> dict:
        if (found := self.kinds.get(kind_id)) is None:
            raise IssueError("This kind of report does not exist any more.", 404)
        return found

    async def submit(self, member, kind: dict, title: str, answers: list[tuple[str, str]], *, source: str = "",
                     author=None) -> dict:
        """Store a report and send it if nobody has to check it. `author` wrote the message it was made from."""
        title = text.excerpt(text.one_line(title), spec.MAX_TITLE)
        if not title:
            raise IssueError("The title is missing.")
        async with self._deciding:       # So that the limit holds for two forms at once.
            await self.may_report(member)
            direct = await self.settings.get("approval") == "nobody" or await self.is_staff(member)
            credit = (author or member).display_name if await self.settings.get("show_name") else ""
            report_id = await self.store.add(
                token=secrets.token_hex(12), kind=kind["name"], repository=kind["repository"], labels=kind["labels"],
                title=title, body=text.body(answers), user_id=member.id, credit=credit, source=source,
                status="queued" if direct else "waiting",
            )
        if direct:
            return await self.send(report_id)
        await self._ask_staff(report_id)
        return await self.store.get(report_id)

    # ------------------------------------------------------ for other plugins

    async def offer(self) -> dict:
        """Whether another plugin can hand something over, and which forms there are."""
        repository = await self.main_repository()
        return {"ready": bool(await self.token() and repository), "repository": repository,
                "forms": [kind["name"] for kind in self.kinds.values()]}

    async def hand_over(self, origin: str, form: str, title: str, content: str, *, user_id: int, name: str = "",
                        source: str = "", who: str = "") -> dict:
        """Make an issue from something that staff have already approved in another plugin.

        `origin` is that plugin's name for it. Handing the same one over again does
        not make a second issue. `name` is only shown if the settings here allow it.
        That plugin also keeps the member up to date, so nothing is sent to them here.
        """
        kind = next((kind for kind in self.kinds.values() if kind["name"].lower() == form.strip().lower()), None)
        async with self._deciding:
            report = await self.store.by_origin(origin)
            if report is None:
                if not (await self.offer())["ready"]:
                    raise IssueError("GitHub Issues Writer is not connected to a repository yet.")
                if kind is None:
                    raise IssueError(f"GitHub Issues Writer has no form called {text.excerpt(form, 50) or '(none)'}.")
                report_id = await self.store.add(
                    token=secrets.token_hex(12), kind=kind["name"], repository=kind["repository"],
                    labels=kind["labels"], title=text.excerpt(text.one_line(title), spec.MAX_TITLE),
                    body=text.body([("", content)]), user_id=user_id, source=source, status="queued", decided_by=who,
                    credit=name if await self.settings.get("show_name") else "", origin=origin,
                )
            else:
                report_id = report["id"]
        return await self.send(report_id)

    async def handed_over(self, origin: str) -> dict | None:
        """What became of it. None if it was deleted here."""
        return await self.store.by_origin(origin)

    # ---------------------------------------------------------------- sending

    async def send(self, report_id: int) -> dict:
        """Create the issue if that is still to be done. What went wrong is in the report's `problem`."""
        async with self._sending:
            report = await self.store.get(report_id)
            if report is None:
                raise IssueError("That report does not exist any more.", 404)
            if report["status"] != "queued":
                return report
            try:
                await self._create(report)
            except GitHubError as error:
                changes = {"problem": error.message}
                if error.refused:
                    changes["status"] = "failed"
                await self.store.change(report_id, **changes)
                return await self.store.get(report_id)
        report = await self.store.get(report_id)
        await self._list_issue(report)
        return report

    async def _create(self, report: dict):
        token, repository = await self.token(), report["repository"] or await self.main_repository()
        if not token or not repository:
            raise GitHubError("No token or repository is set.")
        issue = None
        if report["tried"]:
            issue = await self._ask(report["tried"], self._find(token, report))
            repository = report["tried"] if issue else repository
        if issue is None:
            await self.store.change(report["id"], tried=repository)
            try:
                issue = await self._ask(repository, self.github.create(
                    token, repository, report["title"], text.final(report, repository), report["labels"]))
            except GitHubError as error:
                if not error.unclear:
                    await self.store.change(report["id"], tried="")
                raise
        have = {label["name"].lower() for label in issue.get("labels") or []
                if isinstance(label, dict) and isinstance(label.get("name"), str)}
        missing = [label for label in report["labels"] if label.lower() not in have]
        await self.store.change(
            report["id"], status="open", repository=repository, number=issue["number"], body="", tried="",
            url=f"https://github.com/{repository}/issues/{issue['number']}",
            problem=f"GitHub left out labels: {', '.join(missing)}. The token's account needs write access to the "
                    "repository." if missing else "",
        )

    async def _find(self, token: str, report: dict) -> dict | None:
        """The issue from an attempt whose answer got lost."""
        since = datetime.fromtimestamp(report["created_at"] - 3600, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        for page in range(1, MAX_PAGES + 1):
            issues = await self.github.issues(token, report["tried"], since=since, sort="created", direction="desc",
                                              page=str(page))
            for issue in issues:
                if text.mark(report) in (issue.get("body") or "") and type(issue.get("number")) is int:
                    return issue
            if len(issues) < 100:
                break
        return None

    async def retry(self):
        """Send what could not be sent before."""
        for report_id in await self.store.queued():
            if self.stopping or time.time() < self.paused_until:
                return
            report = await self.send(report_id)
            if report["status"] == "open":
                await self._sent_later(report)
            elif report["status"] == "queued" and not report["repository"]:
                return      # The others go to the same place.

    async def _sent_later(self, report: dict):
        await self._show_staff(report)
        await self.tell(report, f"Your report **{messages.plain(report['title'])}** is now on GitHub: {report['url']}")

    # --------------------------------------------------------------- deciding

    async def accept(self, report_id: int, who: str) -> dict:
        async with self._deciding:
            await self._undecided(report_id)
            await self.store.change(report_id, status="queued", decided_by=who)
        report = await self.send(report_id)
        if report["status"] == "open":
            await self._sent_later(report)
        else:
            await self._show_staff(report)
        return report

    async def reject(self, report_id: int, who: str, reason="") -> dict:
        reason = spec.line(reason, "The reason", MAX_REASON, needed=False)
        async with self._deciding:
            await self._undecided(report_id)
            await self.store.change(report_id, status="rejected", decided_by=who, body="")
        report = await self.store.get(report_id)
        await self._show_staff(report)
        why = f"\nReason: {messages.plain(reason)}" if reason else ""
        await self.tell(report, f"Staff did not accept your report **{messages.plain(report['title'])}**.{why}")
        return report

    async def _undecided(self, report_id: int):
        report = await self.store.get(report_id)
        if report is None:
            raise IssueError("That report does not exist any more.", 404)
        if report["status"] != "waiting":
            raise IssueError("Somebody has already decided about this report.", 409)

    async def try_again(self, report_id: int) -> dict:
        async with self._deciding:
            report = await self.store.get(report_id)
            if report is None:
                raise IssueError("That report does not exist any more.", 404)
            if report["status"] not in ("queued", "failed"):
                raise IssueError("This report does not have to be sent again.", 409)
            await self.store.change(report_id, status="queued")
        report = await self.send(report_id)
        if report["status"] == "open":
            await self._sent_later(report)
        return report

    async def delete(self, report_id: int):
        """Forget a report. An issue on GitHub stays."""
        async with self._deciding, self._sending:
            report = await self.store.get(report_id)
            if report is None:
                raise IssueError("That report does not exist any more.", 404)
            await self.store.delete(report_id)
        if report["status"] in ("waiting", "queued", "failed"):
            await self._remove(report["review_channel"], report["review_message"])

    # ------------------------------------------------------------- what's new

    async def sync(self):
        """Read which issues were closed, reopened or renamed."""
        token = await self.token()
        if not token:
            return
        for repository, first in await self.store.repositories():
            with contextlib.suppress(GitHubError):   # `_ask` remembers it, and the next round tries again.
                await self._sync(token, repository, first)

    async def _sync(self, token: str, repository: str, first: int):
        name = f"synced:{repository}"
        since = await self.store.recall(name) or datetime.fromtimestamp(first, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        for page in range(1, MAX_PAGES + 1):
            issues = await self._ask(repository, self.github.issues(
                token, repository, since=since, sort="updated", direction="asc", page=str(page)))
            for issue in issues:
                if "pull_request" not in issue and type(issue.get("number")) is int:
                    await self._update(repository, issue)
            if issues and isinstance(latest := issues[-1].get("updated_at"), str):
                await self.store.remember(name, latest)
            if len(issues) < 100:
                return

    async def _update(self, repository: str, issue: dict):
        report = await self.store.by_number(repository, issue["number"])
        if report is None:
            return
        status = "closed" if issue.get("state") == "closed" else "open"
        outcome = str(issue.get("state_reason") or "") if status == "closed" else ""
        title = issue["title"] if isinstance(issue.get("title"), str) and issue["title"] else report["title"]
        new = {"status": status, "outcome": outcome, "title": title}
        if all(report[key] == value for key, value in new.items()):
            return
        await self.store.change(report["id"], **new)
        just_closed = status == "closed" and report["status"] != "closed"
        report |= new
        await self._edit(report["log_channel"], report["log_message"], embed=messages.listing(report), view=None)
        if just_closed:
            await self.tell(report, f"Your report **{messages.plain(title)}** was closed on GitHub "
                                    f"({messages.state(report).lower()}): {report['url']}")

    # ---------------------------------------------------------------- Discord

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _connected(self) -> discord.Guild:
        if self.guild is None:
            raise IssueError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    @staticmethod
    def missing(channel) -> list[str]:
        permissions = channel.permissions_for(channel.guild.me)
        needed = (("view_channel", "View Channel"), ("send_messages", "Send Messages"),
                  ("embed_links", "Embed Links"))
        return [name for key, name in needed if not getattr(permissions, key)]

    def _channel(self, channel_id: int) -> discord.TextChannel:
        channel = self._connected().get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise IssueError("The channel is not a text channel or no longer exists.")
        if missing := self.missing(channel):
            raise IssueError(f"The bot needs {', '.join(missing)} in #{channel.name}.", 403)
        return channel

    async def _post(self, key: str, embed, view=None) -> discord.Message | None:
        """Post in the channel from a setting, if there is one that works. The page names what is wrong with it."""
        channel_id = await self.settings.get(key)
        if not channel_id:
            return None
        try:
            return await self._channel(channel_id).send(embed=embed, view=view, allowed_mentions=messages.NO_MENTIONS)
        except (IssueError, discord.HTTPException, OSError, TimeoutError) as error:
            self.log.warning("A message could not be posted in channel %s: %s", channel_id, error)
            return None

    async def _edit(self, channel_id: int, message_id: int, **changes):
        channel = self.guild.get_channel(channel_id) if self.guild else None
        if channel is not None and message_id:
            with contextlib.suppress(discord.HTTPException, OSError, TimeoutError):
                await channel.get_partial_message(message_id).edit(**changes)

    async def _remove(self, channel_id: int, message_id: int):
        channel = self.guild.get_channel(channel_id) if self.guild else None
        if channel is not None and message_id:
            with contextlib.suppress(discord.HTTPException, OSError, TimeoutError):
                await channel.get_partial_message(message_id).delete()

    async def _ask_staff(self, report_id: int):
        report = await self.store.get(report_id)
        embed, view = messages.review(report)
        if posted := await self._post("review_channel_id", embed, view):
            await self.store.change(report_id, review_channel=posted.channel.id, review_message=posted.id)
            # Somebody may have decided on the page in the meantime.
            newer = await self.store.get(report_id)
            if newer and newer["status"] != "waiting":
                await self._show_staff(newer)

    async def _show_staff(self, report: dict):
        embed, view = messages.review(report)
        await self._edit(report["review_channel"], report["review_message"], embed=embed, view=view)

    async def _list_issue(self, report: dict):
        if report["status"] == "open" and not report["log_message"] \
                and (posted := await self._post("log_channel_id", messages.listing(report))):
            await self.store.change(report["id"], log_channel=posted.channel.id, log_message=posted.id)

    async def tell(self, report: dict, content: str):
        """Write to the member, who may have left or not accept messages. Other plugins do this for what is theirs."""
        member = self.guild.get_member(report["user_id"]) if self.guild else None
        if member is None or report["origin"] or not await self.settings.get("tell_reporter"):
            return
        with contextlib.suppress(discord.HTTPException, OSError, TimeoutError):
            await member.send(text.excerpt(content, 2000), allowed_mentions=messages.NO_MENTIONS)

    # ------------------------------------------------------------------ panel

    async def panel(self) -> dict:
        """`style` is "one" for a single button, or "each" for a button for every form."""
        found = await self.store.recall("panel") or {
            "channel_id": 0, "message_id": 0, "title": messages.PANEL_TITLE, "text": messages.PANEL_TEXT}
        # Version 1.0.0 only had the second style. Its panels stay as they are.
        return {"style": "each" if found["message_id"] else "one", "button": messages.PANEL_BUTTON, **found}

    async def publish(self, channel_id: int, title=None, content=None, style=None, button=None) -> str:
        """Post the panel and remove the previous one. Returns the channel's name."""
        async with self._editing:
            old = await self.panel()
            title = old["title"] if title is None else spec.line(title, "The title", MAX_PANEL_TITLE, needed=False)
            if content is None:
                content = old["text"]
            if not isinstance(content, str) or len(content) > MAX_PANEL_TEXT:
                raise IssueError(f"The text can have at most {MAX_PANEL_TEXT} characters.")
            content = content.replace("\r\n", "\n").strip()
            try:
                content.encode()
            except UnicodeEncodeError:
                raise IssueError("The text contains characters that cannot be saved.") from None
            if not title and not content:
                raise IssueError("Write a title or a text.")
            style = old["style"] if style is None else style
            if style not in ("one", "each"):
                raise IssueError("Choose one of the offered styles.")
            button = old["button"] if button is None else spec.line(button, "The button's text", MAX_BUTTON)
            new = {"title": title, "text": content, "style": style, "button": button}
            channel = self._channel(channel_id)
            try:
                posted = await channel.send(embed=messages.panel(title, content),
                                            view=messages.buttons(new, self.kinds),
                                            allowed_mentions=messages.NO_MENTIONS)
            except (discord.HTTPException, OSError, TimeoutError):
                raise IssueError(f"The panel could not be posted in #{channel.name}.", 502) from None
            await self.store.remember("panel", {**new, "channel_id": channel.id, "message_id": posted.id})
            await self._remove(old["channel_id"], old["message_id"])
            return channel.name

    async def remove_panel(self):
        async with self._editing:
            old = await self.panel()
            self._connected()
            await self.store.remember("panel", {**old, "channel_id": 0, "message_id": 0})
            await self._remove(old["channel_id"], old["message_id"])

    async def _refresh_panel(self):
        panel = await self.panel()
        await self._edit(panel["channel_id"], panel["message_id"], embed=messages.panel(panel["title"], panel["text"]),
                         view=messages.buttons(panel, self.kinds))

    # ------------------------------------------------------------------ kinds

    async def save_kind(self, kind_id: int | None, values) -> dict:
        checked = spec.check(values)
        async with self._editing:
            if kind_id is not None:
                self.kind(kind_id)
            names = {kind["name"].lower() for number, kind in self.kinds.items() if number != kind_id}
            if checked["name"].lower() in names:
                raise IssueError("There is already a kind with that name.")
            if kind_id is None:
                if len(self.kinds) >= spec.MAX_KINDS:
                    raise IssueError(f"There can be at most {spec.MAX_KINDS} kinds of reports.")
                kind_id = await self.store.add_kind(checked)
            else:
                await self.store.change_kind(kind_id, checked)
            self.kinds[kind_id] = checked
            await self._refresh_panel()
        warning = None
        if checked["repository"] and (token := await self.token()):
            try:
                await self._ask(checked["repository"], self.github.repository(token, checked["repository"]))
            except GitHubError as error:
                warning = f"Saved, but the repository does not work yet: {error.message}"
        return {"id": str(kind_id), "warning": warning}

    async def delete_kind(self, kind_id: int):
        async with self._editing:
            self.kind(kind_id)
            if len(self.kinds) == 1:
                raise IssueError("This is the last kind of report. Change it instead.")
            await self.store.delete_kind(kind_id)
            del self.kinds[kind_id]
            await self._refresh_panel()

    # ---------------------------------------------------------------- reading

    async def notices(self) -> list[str]:
        """What is in the way, for the page."""
        found = []
        if not await self.token() or not await self.main_repository():
            found.append("Connect GitHub first, under Connection.")
        found += [f"{repository}: {problem}" for repository, problem in self.trouble.items()]
        if self.connection and self.connection["archived"]:
            found.append(f"{self.connection['repository']} is archived, so nobody can add issues.")
        elif self.connection and not self.connection["issues"]:
            found.append(f"Issues are turned off in {self.connection['repository']}.")
        for key, name in (("review_channel_id", "reports to check"), ("log_channel_id", "the list of issues")):
            channel_id = await self.settings.get(key)
            if channel_id and self.guild is not None:
                try:
                    self._channel(channel_id)
                except IssueError as error:
                    found.append(f"Channel for {name}: {error.message}")
        return found

    async def overview(self) -> dict:
        guild, panel, counts = self.guild, await self.panel(), await self.store.counts()
        channels = [] if guild is None else [
            {"id": str(channel.id), "name": channel.name, "category": category.name if category else "",
             "missing": self.missing(channel)}
            for category, channels in guild.by_category() for channel in channels
            if isinstance(channel, discord.TextChannel)
        ]
        return {
            "connected": guild is not None,
            "notices": await self.notices(),
            "connection": {
                "token": bool(await self.token()), "repository": await self.main_repository(),
                "private": self.connection.get("private"), "expires": self.connection.get("expires") or None,
                "checked": bool(self.connection),
            },
            "counts": {status: counts.get(status, 0) for status in FILTERS["all"]},
            "kinds": [{"id": str(kind_id), **kind} for kind_id, kind in self.kinds.items()],
            "panel": {"channel_id": str(panel["channel_id"] or ""), "title": panel["title"], "text": panel["text"],
                      "style": panel["style"], "button": panel["button"], "posted": bool(panel["message_id"])},
            "channels": channels,
            "emojis": list(spec.EMOJIS),
            "limits": {"kinds": spec.MAX_KINDS, "name": spec.MAX_NAME, "questions": spec.MAX_QUESTIONS,
                       "question": spec.MAX_QUESTION, "hint": spec.MAX_HINT, "labels": spec.MAX_LABELS,
                       "label": spec.MAX_LABEL, "panel_title": MAX_PANEL_TITLE, "panel_text": MAX_PANEL_TEXT,
                       "button": MAX_BUTTON, "reason": MAX_REASON},
        }

    async def reports(self, which, before: int) -> dict:
        if which not in FILTERS:
            raise IssueError("There is no such list.")
        found = await self.store.page(FILTERS[which], before, PAGE + 1)
        guild = self.guild
        names = {report["user_id"]: guild.get_member(report["user_id"]) if guild else None for report in found}
        return {
            "reports": [{
                "id": str(report["id"]), "kind": report["kind"], "title": report["title"], "body": report["body"],
                "from": names[report["user_id"]].display_name if names[report["user_id"]] else None,
                "status": report["status"], "state": messages.state(report), "problem": report["problem"],
                "number": report["number"], "url": report["url"],
                "repository": report["repository"] or await self.main_repository(),
                "decided_by": report["decided_by"], "created_at": report["created_at"],
            } for report in found[:PAGE]],
            "more": len(found) > PAGE,
        }
