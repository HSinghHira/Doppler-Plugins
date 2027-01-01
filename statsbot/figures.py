"""Everything that is read from the numbers. Nothing here changes anything."""

import discord

from .clock import bucket_size, iso
from .store import NOBODY

TOP = 5
MEASURES = ("messages", "voice")
COUNTED = (discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.ForumChannel)


def kind_of(channel) -> str:
    return "voice" if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)) else "text"


class Figures:
    def __init__(self, service):
        self.service, self.store = service, service.store

    def _span(self, days: int) -> tuple[int, int]:
        today = self.service.today()
        return today - days + 1, today

    def series(self, first: int, last: int, size: int, numbers: dict, growth: dict | None = None) -> list[dict]:
        """One entry for each bar. What lies before the first counted day is left out, as nobody knows it."""
        bars, known = [], self.service.first_day
        for start in range(first, last + 1, size):
            days = range(max(start, known), min(start + size, last + 1))
            if not days:
                continue
            bar = {"from": iso(days[0]), "to": iso(days[-1])}
            for index, measure in enumerate(MEASURES):
                bar[measure] = sum(numbers.get(day, (0, 0))[index] for day in days)
            if growth is not None:
                rows = [growth[day] for day in days if day in growth]
                members = [row[2] for row in rows if row[2] is not None]
                bar |= {"joins": sum(row[0] for row in rows), "leaves": sum(row[1] for row in rows),
                        "members": members[-1] if members else None}
            bars.append(bar)
        return bars

    def _week(self, first: int, last: int, rows: list[tuple]) -> dict:
        """Averages for each hour of the week, from Monday 0:00."""
        first = max(first, self.service.first_day)
        times = [0] * 7
        for day in range(first, last + 1):
            times[(day + 6) % 7] += 1
        week = {measure: [[0.0] * 24 for _ in range(7)] for measure in MEASURES}
        for weekday, hour, *values in rows:
            for measure, value in zip(MEASURES, values, strict=True):
                week[measure][weekday][hour] = round(value / max(1, times[weekday]), 1)
        return week

    async def summary(self, guild, first: int, last: int, until_hour: int = 24) -> dict:
        """The sums of a period, and those of the one before if it was counted as well."""
        days = last - first + 1
        messages, voice = await self.store.totals(first, last)
        before = None
        if self.service.first_day < first - days:
            # Up to the same hour, because the last day may not be over.
            before = dict(zip(MEASURES, await self.store.totals(first - days, first - 1, until_hour), strict=True))
        growth = await self.store.growth(first, last)
        return {
            "messages": messages, "voice": voice, "before": before,
            "active": len(await self.store.people(first, last)),
            "joins": sum(row[0] for row in growth.values()), "leaves": sum(row[1] for row in growth.values()),
            "members": sum(not member.bot for member in guild.members),
        }

    async def overview(self, guild, days: int) -> dict:
        first, last = self._span(days)
        size = bucket_size(days)
        return {
            "totals": await self.summary(guild, first, last, self.service.now().hour + 1),
            "bar_days": size,
            "series": self.series(first, last, size, await self.store.by_day(first, last),
                                   await self.store.growth(first, last)),
            "week": self._week(first, last, await self.store.by_hour(first, last)),
            "channels": {m: await self.top_channels(guild, first, last, m) for m in MEASURES},
            "members": {m: await self.top_members(guild, first, last, m) for m in MEASURES},
        }

    async def _about(self, first: int, last: int, size: int, **who) -> dict:
        numbers = await self.store.by_day(first, last, **who)
        return {
            "messages": sum(value[0] for value in numbers.values()), "voice": sum(v[1] for v in numbers.values()),
            "active_days": sum(value != (0, 0) for value in numbers.values()),
            "bar_days": size, "series": self.series(first, last, size, numbers),
        }

    async def channel(self, channel, days: int) -> dict:
        first, last = self._span(days)
        who = {"channel_id": channel.id}
        return {
            **await self._about(first, last, bucket_size(days), **who),
            "id": str(channel.id), "name": channel.name, "kind": kind_of(channel),
            "week": self._week(first, last, await self.store.by_hour(first, last, **who)),
            "people": len(await self.store.people(first, last, **who)),
            "members": {m: await self.top_members(channel.guild, first, last, m, channel.id) for m in MEASURES},
        }

    async def member(self, member, days: int) -> dict:
        first, last = self._span(days)
        seen = (await self.store.last_days()).get(member.id)
        ranks = {}
        for measure in MEASURES:
            people = await self.members(member.guild, days, measure)
            ranks[measure] = next((entry["rank"] for entry in people if entry["id"] == str(member.id)), None)
        return {
            **await self._about(first, last, bucket_size(days), user_id=member.id),
            "id": str(member.id), "name": member.display_name, "username": member.name,
            "joined": iso(self._joined(member)) if member.joined_at else None,
            "last": iso(seen) if seen else None, "ranks": ranks,
            "channels": {m: await self.top_channels(member.guild, first, last, m, member.id) for m in MEASURES},
        }

    def _joined(self, member) -> int:
        return member.joined_at.astimezone(self.service.config.zone).toordinal()

    # ------------------------------------------------------------------ lists

    async def top_channels(
        self, guild, first: int, last: int, measure: str, user_id: int | None = None, show=lambda channel: True
    ) -> list[dict]:
        """The busiest channels that still exist. `show` keeps out those that readers may not know about."""
        index, found = MEASURES.index(measure), []
        places = await self.store.places(first, last, user_id)
        for channel_id, numbers in sorted(places.items(), key=lambda item: (-item[1][index], item[0])):
            channel = guild.get_channel(channel_id)
            if numbers[index] and channel is not None and show(channel):
                found.append({"id": str(channel_id), "name": channel.name, "kind": kind_of(channel),
                              "value": numbers[index]})
                if len(found) == TOP:
                    break
        return found

    async def top_members(
        self, guild, first: int, last: int, measure: str, channel_id: int | None = None
    ) -> list[dict]:
        index, found = MEASURES.index(measure), []
        people = await self.store.people(first, last, channel_id)
        for user_id, numbers in sorted(people.items(), key=lambda item: (-item[1][index], item[0])):
            member = guild.get_member(user_id)
            if numbers[index] and member is not None and not member.bot:
                found.append({"id": str(user_id), "name": member.display_name, "value": numbers[index]})
                if len(found) == TOP:
                    break
        return found

    async def channels(self, guild, days: int, sort: str) -> list[dict]:
        """All channels, also those where nothing happens. Deleted ones are one entry at the end."""
        first, last = self._span(days)
        places, seen = await self.store.places(first, last), await self.store.last_days_of_channels()
        rows = []
        for channel in guild.channels:
            if not isinstance(channel, COUNTED):
                continue
            messages, voice, people = places.pop(channel.id, (0, 0, 0))
            rows.append({
                "id": str(channel.id), "name": channel.name, "kind": kind_of(channel),
                "messages": messages, "voice": voice, "people": people,
                "last": iso(seen[channel.id]) if channel.id in seen else None,
                "left_out": self.service.place_excluded(channel),
            })
        rows.sort(key=lambda row: (-row[sort], -row["messages"] - row["voice"], row["name"].casefold()))
        gone = [numbers for numbers in places.values() if numbers[0] or numbers[1]]
        if gone:
            rows.append({
                "id": None, "name": f"Deleted channels ({len(gone)})", "kind": "gone", "people": None, "last": None,
                "messages": sum(n[0] for n in gone), "voice": sum(n[1] for n in gone), "left_out": False,
            })
        return rows

    async def members(self, guild, days: int, sort: str, search: str = "") -> list[dict]:
        """Everybody who did something, most active first. A search also finds the others."""
        first, last = self._span(days)
        people, seen = await self.store.people(first, last), await self.store.last_days()
        present = [member for member in guild.members if not member.bot]
        rows = []
        for member in present:
            messages, voice = people.get(member.id, (0, 0))
            rows.append({
                "id": str(member.id), "name": member.display_name, "username": member.name, "rank": None,
                "messages": messages, "voice": voice, "hidden": self.service.hides(member),
                "last": iso(seen[member.id]) if member.id in seen else None,
            })
        rows.sort(key=lambda row: (-row[sort], -row["messages"] - row["voice"], row["name"].casefold()))
        for rank, row in enumerate((row for row in rows if row[sort]), start=1):
            row["rank"] = rank
        if search:
            wanted = search.casefold()
            return [row for row in rows if wanted in row["name"].casefold() or wanted in row["username"].casefold()]
        return [row for row in rows if row["rank"]]

    async def quiet(self, guild, days: int) -> dict:
        """Members who did nothing for so long, or how many days are missing to say so."""
        today = self.service.today()
        missing = self.service.first_day + days - today
        if missing > 0:
            return {"missing_days": missing, "members": []}
        seen, rows = await self.store.last_days(), []
        for member in self.quiet_members(guild, days, seen):
            last = seen.get(member.id)
            rows.append({
                "id": str(member.id), "name": member.display_name, "username": member.name,
                "last": iso(last) if last else None, "joined": iso(self._joined(member)),
            })
        rows.sort(key=lambda row: (row["last"] or "", row["joined"]))
        return {"missing_days": 0, "members": rows}

    def quiet_members(self, guild, days: int, seen: dict[int, int]) -> list:
        """Only who was here all the time and is counted under their own name."""
        since = self.service.today() - days
        return [
            member for member in guild.members
            if not self.service.left_out(member) and not self.service.hides(member) and member.joined_at is not None
            and self._joined(member) <= since and seen.get(member.id, NOBODY) <= since
        ]

    async def busiest(self, first: int, last: int) -> tuple[int, int] | None:
        """The weekday and hour with the most messages, or the most voice time if nobody wrote."""
        rows = await self.store.by_hour(first, last)
        best = max(rows, key=lambda row: (row[2], row[3]), default=None)
        return (best[0], best[1]) if best and (best[2] or best[3]) else None
