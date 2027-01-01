"""A planned layout of the whole server: checking it, and making the server look like it."""

import asyncio
from dataclasses import dataclass, field

from .errors import ChannelError
from .names import check_look, compose

KINDS = {
    "text": "Text channel",
    "voice": "Voice channel",
    "announcement": "Announcement channel",
    "forum": "Forum",
    "stage": "Stage",
    "category": "Category",
}
# Discord lists these below the other channels of a category, whatever their position.
BELOW = frozenset({"voice", "stage"})
MOST_IN_CATEGORY = 50
MOST_ITEMS = 1000
CREATE_PATIENCE = 120   # Seconds. Many new channels at once make Discord slow them down.
SETTLE = 5


class Job:
    """How far the bot is. The page asks for this, because big layouts take longer than one request may."""

    def __init__(self, total: int = 0):
        self.total, self.done = total, 0
        self.running = total > 0
        self.text = ""
        self.created: dict[str, str] = {}
        self.renamed = self.moved = 0
        self.problems: list[str] = []

    def describe(self) -> dict:
        return {
            "running": self.running, "total": self.total, "done": self.done, "text": self.text,
            "created": self.created, "renamed": self.renamed, "moved": self.moved, "problems": self.problems,
        }


@dataclass
class Item:
    key: str
    kind: str
    id: int | None
    name: str | None      # The name to give it, or None to keep the one it has.
    label: str
    parent_id: int | None = None
    children: list["Item"] = field(default_factory=list)


class Plan:
    def __init__(self, layout, channels: list[dict]):
        """Check what the page sent against the channels there are. Nothing is changed."""
        self._known = {channel["id"]: channel for channel in channels}
        self._keys: set[str] = set()
        self._ids: set[int] = set()
        if not isinstance(layout, dict):
            raise ChannelError("The layout must be a JSON object.")
        self.top = self._items(layout.get("top"), category=False)
        self.categories = self._items(layout.get("categories"), category=True)
        if len(self._ids) != len(self._known):
            raise ChannelError("The layout leaves out channels that the server has. Press Refresh.", 409)

        places = [(None, self.top), *((category, category.children) for category in self.categories)]
        everything = [*self.categories, *(item for _, children in places for item in children)]
        self.new = sum(item.id is None for item in everything)
        self.renames = [item for item in everything if item.id is not None and item.name is not None]
        self.moves = [
            (item, category) for category, children in places for item in children
            if item.id is not None and (
                item.parent_id is not None if category is None
                else category.id is None or category.id != item.parent_id
            )
        ]
        self.reorders = self._order() != [channel["id"] for channel in channels]
        for category in self.categories:
            if len(category.children) > MOST_IN_CATEGORY:
                raise ChannelError(f"{category.label} can hold at most {MOST_IN_CATEGORY} channels.")
        self._check_permissions(places)
        self.total = self.new + len(self.renames) + len(self.moves) + bool(self.reorders)
        if not self.total:
            raise ChannelError("There is nothing to change.")

    def _items(self, entries, category: bool) -> list[Item]:
        if not isinstance(entries, list) or len(entries) > MOST_ITEMS:
            raise ChannelError("The layout's channels must be a list.")
        items = [self._item(entry, category) for entry in entries]
        # The order Discord shows them in anyway.
        return sorted(items, key=lambda item: item.kind in BELOW)

    def _item(self, entry, category: bool) -> Item:
        if not isinstance(entry, dict):
            raise ChannelError("Every channel must be a JSON object.")
        key, channel_id, kind, look = (entry.get(name) for name in ("key", "id", "kind", "look"))
        if not isinstance(key, str) or not 0 < len(key) <= 40 or key in self._keys:
            raise ChannelError("Every channel needs a 'key' of its own.")
        self._keys.add(key)
        known = None
        if channel_id is not None:
            known = self._known.get(channel_id) if isinstance(channel_id, str) else None
            if known is None or int(channel_id) in self._ids:
                raise ChannelError("The layout names a channel that the server does not have. Press Refresh.", 409)
            self._ids.add(int(channel_id))
            kind = known["kind"]
        elif not isinstance(kind, str) or kind not in KINDS:
            raise ChannelError("Choose one of the offered channel types.")
        if (kind == "category") != category:
            raise ChannelError("A category cannot be inside another one, and channels cannot hold channels.")

        name = None
        if look is not None or known is None:
            try:
                name = compose(check_look(look), kind)
            except ChannelError as error:
                text = look.get("text") if isinstance(look, dict) else None
                shown = known["name"] if known else text if isinstance(text, str) and text.strip() else None
                raise ChannelError(f"{shown[:60]}: {error.message}" if shown else error.message) from None
            if known and name == known["name"]:
                name = None
        parent = known and known["category_id"]
        return Item(
            key, kind, int(channel_id) if known else None, name, name or known["name"], int(parent) if parent else None,
            self._items(entry.get("channels"), category=False) if category else [],
        )

    def _order(self) -> list[str | None]:
        rows = list(self.top)
        for category in self.categories:
            rows += [category, *category.children]
        return [str(item.id) if item.id else None for item in rows]

    def _check_permissions(self, places):
        """Find out before anything changes, rather than stopping halfway."""
        touched = {item.id: item for item in [*self.renames, *(item for item, _ in self.moves)]}
        for category, children in places:
            arrives = any(item.id is None or item.parent_id != category.id for item in children) if category else False
            if arrives and category.id is not None:
                touched[category.id] = category
        for item in touched.values():
            known = self._known[str(item.id)]
            if known["missing"]:
                raise ChannelError(f"The bot needs {' and '.join(known['missing'])} in {known['name']}.", 403)

    # ----------------------------------------------------------- carrying out

    async def carry_out(self, service, guild, job: Job, sync: bool, reason: str):
        """Create, move, sort and rename. One failure does not stop the others, and is reported."""
        made: dict[str, object] = {}

        async def attempt(text: str, item: Item, work):
            job.text = f"{text} {item.label}"
            try:
                return await work
            except ChannelError as error:
                job.problems.append(f"{item.label}: {error.message}")
                return None
            finally:
                job.done += 1

        async def create(item: Item, category):
            request = service.make(guild, item.name, item.kind, category, reason)
            channel = await attempt("Creating", item, service.ask_discord(request, item.kind, CREATE_PATIENCE))
            if channel is not None:
                made[item.key] = channel
                job.created[item.key] = str(channel.id)

        for category in self.categories:
            if category.id is None:
                await create(category, None)
        places = {category.key: made.get(category.key) or guild.get_channel(category.id or 0)
                  for category in self.categories}
        for category, children in [(None, self.top), *((c, c.children) for c in self.categories)]:
            place = places[category.key] if category else None
            for item in children:
                if item.id is not None:
                    continue
                if category and place is None:
                    job.done += 1
                    job.problems.append(f"{item.label}: left out, because its category is missing.")
                    continue
                await create(item, place)

        for item, category in self.moves:
            place, channel = places[category.key] if category else None, guild.get_channel(item.id)
            if channel is None or (category and place is None):
                job.done += 1
                job.problems.append(f"{item.label}: not moved, because it or its category is missing.")
                continue
            # Without "sync", the channel keeps its own permissions, and nobody sees more or less than before.
            options = {"sync_permissions": True} if sync and place else {}
            request = channel.edit(category=place, reason=reason, **options)
            failed = len(job.problems)
            await attempt("Moving", item, service.ask_discord(request, item.kind))
            job.moved += len(job.problems) == failed

        if self.reorders:
            job.text = "Sorting the channels"
            try:
                await self._sort(service, guild, made, reason)
            except ChannelError as error:
                job.problems.append(f"The channels could not be sorted: {error.message}")
            job.done += 1

        for item in self.renames:
            channel = guild.get_channel(item.id)
            if channel is None:
                job.done += 1
                job.problems.append(f"{item.label}: not renamed, because the channel is gone.")
            elif await attempt("Renaming", item, service.give_name(channel, item.name, reason)):
                job.renamed += 1
        job.text = ""

    async def _sort(self, service, guild, made: dict, reason: str):
        """Put everything in order with one request. discord.py can only move one channel at a time."""
        rows = list(self.top)
        for category in self.categories:
            rows += category.children
        groups = (
            self.categories, [item for item in rows if item.kind not in BELOW],
            [item for item in rows if item.kind in BELOW],
        )
        wanted = {}
        for group in groups:
            ids = [item.id or getattr(made.get(item.key), "id", None) for item in group]
            wanted |= {channel_id: index for index, channel_id in enumerate(filter(None, ids))}
        payload = [{"id": str(channel_id), "position": index} for channel_id, index in wanted.items()]
        await service.ask_discord(
            service.bot.http.bulk_channel_update(guild.id, payload, reason=reason), "text", CREATE_PATIENCE
        )
        # Discord reports the new positions a moment later. Until then, the page would show the old ones.
        for _ in range(SETTLE * 4):
            if all(getattr(guild.get_channel(i), "position", index) == index for i, index in wanted.items()):
                return
            await asyncio.sleep(0.25)
