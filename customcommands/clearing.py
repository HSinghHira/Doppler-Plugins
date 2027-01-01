"""Emptying channels. It can take hours, so it goes on in the background.

Discord deletes up to 100 messages at once, but only those of the last 14 days. Older ones have to
go one by one, and discord.py waits whenever Discord asks it to slow down.
"""

import asyncio
import contextlib
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta

import discord

from .errors import CommandError

BULK_AGE = timedelta(days=14) - timedelta(minutes=10)
AT_ONCE = 100
REPORT_EVERY = 4
GIVE_UP_AFTER = 5       # Failures in a row.
KINDS = {"bots": "messages from bots", "links": "messages with links", "files": "messages with files"}
LINK = re.compile(r"https?://", re.IGNORECASE)


def count(number: int) -> str:
    return f"{number:,} {'message' if number == 1 else 'messages'}"


@dataclass(eq=False)
class Job:
    channel: discord.abc.Messageable
    before: int                         # Messages that are written later stay.
    actor: discord.abc.User
    amount: int | None = None
    member: discord.abc.User | None = None
    kind: str | None = None
    pinned: bool = False
    deleted: int = 0
    failed: int = 0
    kept: int = 0
    state: str = "running"              # Or done, stopped or failed.
    problem: str = ""
    report: Callable[[], Awaitable] | None = field(default=None, repr=False)     # Shows how far it is.
    task: asyncio.Task | None = field(default=None, repr=False)

    def wants(self, message) -> bool:
        if self.member is not None and message.author.id != self.member.id:
            return False
        if self.kind == "bots" and not message.author.bot:
            return False
        if self.kind == "links" and not LINK.search(message.content):
            return False
        if self.kind == "files" and not message.attachments:
            return False
        if message.pinned and not self.pinned:
            self.kept += 1
            return False
        return message.type.is_deletable()

    def target(self) -> str:
        """What is deleted, such as "the newest 20 messages with links from @Robin"."""
        what = KINDS.get(self.kind, "messages")
        whose = f" from {self.member.mention}" if self.member else ""
        if self.amount == 1:
            return f"the newest {what.replace('messages', 'message', 1)}{whose}"
        return f"{f'the newest {self.amount:,}' if self.amount else 'all'} {what}{whose}"

    def plain_problem(self) -> str | None:
        """For the page, which cannot show Discord's mentions."""
        return self.problem.replace(self.channel.mention, f"#{self.channel.name}") or None

    def summary(self) -> str:
        where = self.channel.mention
        if self.state == "running":
            return f"🧹 Deleting {self.target()} in {where}. {self.deleted:,} so far."
        if self.state == "failed":
            return f"❌ {self.problem} {count(self.deleted)} deleted until then."
        if not self.deleted and not self.failed and self.state == "done":
            text = f"There was nothing to delete in {where}."
        else:
            start = "✅ Deleted" if self.state == "done" else "⏹️ Stopped after deleting"
            text = f"{start} {count(self.deleted)} in {where}."
        if self.kept:
            text += f" {count(self.kept).capitalize()} stayed, because {'it is' if self.kept == 1 else 'they are'} " \
                    "pinned."
        if self.failed:
            text += f" Discord refused to delete {count(self.failed)}."
        return text


class Clearing:
    def __init__(self, log, finished: Callable[[Job], Awaitable]):
        self.log, self.finished = log, finished
        self.jobs: dict[int, Job] = {}      # By channel: the one that is running, or the last one.

    def running(self, channel_id: int) -> Job | None:
        job = self.jobs.get(channel_id)
        return job if job and job.state == "running" else None

    def start(self, job: Job):
        if self.running(job.channel.id):
            raise CommandError("This channel is already being cleared.")
        self.jobs.pop(job.channel.id, None)
        self.jobs[job.channel.id] = job
        for old in [key for key, item in self.jobs.items() if item.state != "running"][:-10]:
            del self.jobs[old]
        job.task = asyncio.create_task(self._run(job), name="customcommands-clear")

    def stop(self, channel_id: int) -> Job:
        """Ask a job to stop. It says so itself once the running request is over."""
        job = self.running(channel_id)
        if job is None:
            raise CommandError("This channel is not being cleared any more.", 404)
        job.state = "stopped"
        return job

    async def shut_down(self):
        jobs = [job for job in self.jobs.values() if job.task and not job.task.done()]
        for job in jobs:
            job.task.cancel()
        await asyncio.gather(*(job.task for job in jobs), return_exceptions=True)
        for job in jobs:
            job.state = "stopped"
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._tell(job), 3)

    async def _run(self, job: Job):
        try:
            await self._delete(job)
            if job.state == "running":
                job.state = "done"
        except CommandError as error:
            job.state, job.problem = "failed", error.message
        except discord.Forbidden:
            job.state = "failed"
            job.problem = f"The bot needs Read Message History and Manage Messages in {job.channel.mention}."
        except discord.NotFound:
            job.state, job.problem = "failed", "The channel does not exist any more."
        except (discord.HTTPException, OSError, TimeoutError) as error:
            self.log.warning("Clearing a channel stopped: %s", type(error).__name__)
            job.state, job.problem = "failed", "Discord reported an error. Use /clear again to go on."
        except Exception:
            self.log.exception("Clearing a channel failed.")
            job.state, job.problem = "failed", "Something went wrong. The details are in the bot's log."
        await self._tell(job)
        await self.finished(job)

    @staticmethod
    async def _tell(job: Job):
        if job.report is not None:
            await job.report()

    async def _delete(self, job: Job):
        found, batch, failures, told = 0, [], 0, time.monotonic()
        reason = f"{job.actor.name}: clear"
        async for message in job.channel.history(limit=None, before=discord.Object(job.before)):
            if job.state != "running":
                return
            if time.monotonic() - told > REPORT_EVERY:
                await self._tell(job)
                told = time.monotonic()
            if not job.wants(message):
                continue
            found += 1
            if discord.utils.utcnow() - message.created_at < BULK_AGE:
                batch.append(message)
                if len(batch) == AT_ONCE:
                    await self._together(job, batch, reason)
                    batch = []
            else:
                # Right away, before those that wait here become too old as well.
                await self._together(job, batch, reason)
                batch = []
                if await self._alone(job, message):
                    failures = 0
                elif (failures := failures + 1) == GIVE_UP_AFTER:
                    raise CommandError("Discord refuses to delete these messages.")
            if found == job.amount:
                break
        if job.state == "running":
            await self._together(job, batch, reason)

    @staticmethod
    async def _together(job: Job, batch: list, reason: str):
        if not batch:
            return
        try:
            await job.channel.delete_messages(batch, reason=reason)
        except discord.NotFound:
            if len(batch) > 1:
                raise
            return   # Somebody else was faster.
        job.deleted += len(batch)

    @staticmethod
    async def _alone(job: Job, message) -> bool:
        try:
            await message.delete()
        except discord.NotFound:
            return True
        except discord.Forbidden:
            raise
        except discord.HTTPException:
            job.failed += 1
            return False
        job.deleted += 1
        return True
