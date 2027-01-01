"""Brings back what somebody selected. It creates and changes, and never deletes a channel or role."""

import asyncio

import aiohttp
import discord

from .compare import CHANGED, CHANNEL, DELETED, HOLDERS, ROLE, Comparison, Item, Reach
from .snapshot import CATEGORY, MEDIA, NEWS, OPTIONS, POSTS, STAGE, TALK, TEXT

PATIENCE = 60         # Seconds for one request. Discord sometimes makes bots wait for hours.
RENAME_PATIENCE = 20  # Discord allows two new names in ten minutes.
MOST_LINES = 200
LOST = (aiohttp.ClientError, OSError, TimeoutError)
TOO_MANY = {30005: "The server has as many roles as Discord allows.",
            30013: "The server has as many channels as Discord allows."}


class Stopped(Exception):
    """Nothing more can be done in this run."""


def explain(error: Exception) -> str:
    if isinstance(error, TimeoutError):
        return "Discord did not answer in time. It limits how much a bot can do in a while, so try again later."
    code = getattr(error, "code", 0)
    if code in TOO_MANY:
        return TOO_MANY[code]
    if isinstance(error, discord.Forbidden):
        return "Discord refused. The bot lacks a permission here, or its role is not high enough."
    if isinstance(error, discord.NotFound):
        return "It was deleted in the meantime."
    if isinstance(error, discord.HTTPException) and error.text:
        return f"Discord refused: {' '.join(error.text.split())[:200]}"
    return "Discord could not be reached."


def order_roles(current: list[int], restored: list[int], saved: list[int], top: int) -> tuple[list[int], bool]:
    """Where restored roles belong, from the lowest up, and whether the bot's own role `top` was in the way.

    `current` are the other roles and `saved` the order in the backup, in which each
    restored role goes right above the nearest role that was below it.
    """
    order, capped = list(current), False
    for role_id in restored:
        below = next((one for one in reversed(saved[:saved.index(role_id)]) if one in order), None)
        place = order.index(below) + 1 if below is not None else 0
        limit = order.index(top) if top in order else len(order)
        capped |= place > limit
        order.insert(min(place, limit), role_id)
    return order, capped


class Restore:
    """One run. `done`, `total` and `doing` are its progress."""

    def __init__(self, guild, comparison: Comparison, items: list[Item], moved, reason: str):
        """`moved(old_id, now_id, new_id)` remembers a new ID, before anything else happens."""
        self.guild, self.comparison, self.items = guild, comparison, items
        self._note_moved, self.reason = moved, reason
        self.reach = Reach.of(guild)
        self.made: dict[int, object] = {}       # New roles and channels, which may not be in the cache yet.
        self.total, self.done, self.doing = sum(item.steps for item in items), 0, ""
        self.stop = False
        self._failures = 0                      # In a row, without an answer from Discord.
        self.report = {"roles": 0, "channels": 0, "changed": 0, "given": 0, "left": 0, "notes": [], "failed": []}

    # --------------------------------------------------------------- one step

    def note(self, text: str, failed: bool = False):
        lines = self.report["failed" if failed else "notes"]
        if len(lines) < MOST_LINES and text not in lines:
            lines.append(text)

    async def ask(self, name: str, request, patience: int = PATIENCE):
        """Send one request. None when it failed, which is noted."""
        try:
            async with asyncio.timeout(patience):
                answer = await request
        except (discord.HTTPException, *LOST) as error:
            self.note(f"{name}: {explain(error)}", failed=True)
            lost = isinstance(error, LOST) and patience == PATIENCE
            self._failures = self._failures + 1 if lost else 0
            if self._failures >= 3:
                raise Stopped from None
            return None
        self._failures = 0
        return answer if answer is not None else True

    def step(self, doing: str, count: int = 1):
        if self.stop or getattr(self.guild, "unavailable", False):
            raise Stopped
        self.doing = doing
        self.done += count

    def select(self, kind: str, state: str) -> list[Item]:
        return [item for item in self.items if item.type == kind and item.state == state]

    def find(self, old_id: int, is_role: bool):
        """A role or channel from the backup, as it is now."""
        if old_id in self.made:
            return self.made[old_id]
        now_id = self.comparison.now(old_id)
        return self.guild.get_role(now_id) if is_role else self.guild.get_channel(now_id)

    async def _made(self, saved: dict, new):
        self.made[saved["id"]] = new
        await self._note_moved(saved["id"], self.comparison.now(saved["id"]), new.id)

    # ---------------------------------------------------------------- the run

    async def run(self) -> bool:
        """Whether it got to the end."""
        try:
            # What was opened up by changing it is closed first.
            for item in self.select(ROLE, CHANGED):
                await self._change_role(item)
            await self._create_roles()
            for state in (DELETED, CHANGED):
                channels = self.select(CHANNEL, state)
                for item in sorted(channels, key=lambda one: one.saved["kind"] != CATEGORY):
                    await (self._create_channel if state == DELETED else self._change_channel)(item)
            for item in self.select(HOLDERS, DELETED) + self.select(HOLDERS, CHANGED):
                await self._give(item)
        except Stopped:
            return False
        return True

    # ------------------------------------------------------------------ roles

    async def _create_roles(self):
        items = sorted(self.select(ROLE, DELETED), key=lambda item: item.saved["position"])
        made = []
        for item in items:
            saved = item.saved
            self.step(f"Role {saved['name']}")
            primary, second, third = saved["colours"]
            options = {"secondary_colour": second, "tertiary_colour": third} if second is not None else {}
            if options and "ENHANCED_ROLE_COLORS" not in self.guild.features:
                options = {}
                self.note(f"@{saved['name']}: comes back with one colour, because the server has no colour "
                          "gradients any more.")
            if saved["emoji"] and "ROLE_ICONS" in self.guild.features:
                options["display_icon"] = saved["emoji"]
            role = await self.ask(f"@{saved['name']}", self.guild.create_role(
                name=saved["name"], permissions=discord.Permissions(saved["permissions"] & self.reach.role_bits),
                colour=primary, hoist=saved["hoist"], mentionable=saved["mentionable"], reason=self.reason, **options))
            if role is not None:
                await self._made(saved, role)
                self.report["roles"] += 1
                made.append(item)
        if made:
            await self._place_roles(made)
        changing = {item.saved["id"] for item in self.select(CHANNEL, CHANGED)
                    if any(name == "rules" for name, _ in item.changes)}
        for item in items:
            if item in made:
                await self._rules_of_role(item, changing)
            else:
                self.done += len(item.follow)

    async def _place_roles(self, made: list[Item]):
        self.doing = "Order of the roles"
        new = {self.made[item.saved["id"]].id: self.made[item.saved["id"]] for item in made}
        current = {role.id: role for role in sorted(self.guild.roles) if not role.is_default() and role.id not in new}
        saved = []
        for old in self.comparison.saved_roles.values():
            role = self.find(old["id"], True)
            saved.append(role.id if role else old["id"])
        top = self.guild.me.top_role.id
        order, capped = order_roles(list(current), list(new), saved, top)
        if capped:
            self.note("Some roles were above the bot's own role. They are right below it now. Drag them back in "
                      "Server Settings > Roles.")
        under = order[:order.index(top)] if top in order else order
        every = {**current, **new}
        await self.ask("Order of the roles", self.guild.edit_role_positions(
            {every[role_id]: place for place, role_id in enumerate(under, start=1)}, reason=self.reason))

    async def _rules_of_role(self, item: Item, changing: set[int]):
        """Deleting a role also took it out of every channel."""
        role = self.made[item.saved["id"]]
        for channel_id in item.follow:
            saved, channel = self.comparison.saved_channels[channel_id], self.find(channel_id, False)
            self.step(f"Permissions of {role.name} in {saved['name']}")
            if channel is None or channel_id in changing:
                continue   # Gone again, or it gets all of its permissions in a moment.
            allow, deny = next(tuple(rest) for is_role, target, *rest in saved["rules"]
                               if is_role and target == item.saved["id"])
            if deny & ~self.reach.rule_bits:
                self.note(f"@{role.name} in {channel.name}: the bot may not deny everything that was denied there. "
                          "Set its permissions yourself.", failed=True)
                continue
            await self.ask(f"@{role.name} in {channel.name}", channel.set_permissions(
                role, overwrite=self._overwrite(allow, deny), reason=self.reason))

    async def _change_role(self, item: Item):
        saved, role = item.saved, self.find(item.saved["id"], True)
        self.step(f"Role {saved['name']}")
        if role is None:
            return
        options = {}
        for name, _ in item.changes:
            if name == "permissions":
                wanted = saved["permissions"] & (self.reach.role_bits | role.permissions.value)
                if wanted != saved["permissions"]:
                    self.note(f"@{saved['name']}: without some permissions, because the bot does not have them itself.")
                options["permissions"] = discord.Permissions(wanted)
            elif name == "colours":
                options["colour"] = saved["colours"][0]
                if "ENHANCED_ROLE_COLORS" in self.guild.features:
                    options |= {"secondary_colour": saved["colours"][1], "tertiary_colour": saved["colours"][2]}
            else:
                options[name] = saved[name]
        if await self.ask(f"@{saved['name']}", role.edit(**options, reason=self.reason)) is not None:
            self.report["changed"] += 1

    async def _give(self, item: Item):
        role = self.find(item.saved["id"], True)
        if role is None:
            self.step(f"Members of {item.saved['name']}", len(item.members))
            self.note(f"@{item.saved['name']} could not be given back, because the role does not exist.", failed=True)
            return
        for member_id in item.members:
            self.step(f"Members of {role.name}")
            member = self.guild.get_member(member_id)
            if member is None:
                self.report["left"] += 1
            elif role not in member.roles and await self.ask(
                    f"@{role.name} for {member.display_name}", member.add_roles(role, reason=self.reason)) is not None:
                self.report["given"] += 1

    # --------------------------------------------------------------- channels

    def _overwrite(self, allow: int, deny: int) -> discord.PermissionOverwrite:
        return discord.PermissionOverwrite.from_pair(
            discord.Permissions(allow & self.reach.rule_bits), discord.Permissions(deny & self.reach.rule_bits))

    def _rules(self, saved: dict, channel=None) -> dict:
        """Everything to send to Discord. The bot keeps what it has in a channel that exists."""
        me, rules = self.guild.me, {}
        for is_role, target_id, allow, deny in saved["rules"]:
            # Also for members who left, so that a ban from a channel still counts when they return.
            target = self.find(target_id, True) if is_role else discord.Object(target_id, type=discord.Member)
            if target is not None and (target_id != me.id or channel is None):
                rules[target] = self._overwrite(allow, deny)
        for target, overwrite in channel.overwrites.items() if channel else ():
            if target.id == me.id:
                rules[target] = overwrite
        return rules

    def _emoji(self, text: str):
        """None when it was deleted, because Discord would refuse the whole channel."""
        emoji = discord.PartialEmoji.from_str(text) if text else None
        if emoji is not None and emoji.id and all(emoji.id != one.id for one in self.guild.emojis):
            return None
        return emoji

    def _options(self, saved: dict) -> dict:
        options = {name: saved[name] for name in OPTIONS[saved["kind"]] if saved.get(name) is not None}
        if saved["kind"] in TALK:
            options["bitrate"] = min(options.get("bitrate", 64000), int(self.guild.bitrate_limit))
            options["video_quality_mode"] = discord.VideoQualityMode(options.get("video_quality_mode", 1))
        if saved["kind"] in POSTS:
            options["available_tags"] = [
                discord.ForumTag(name=name, moderated=moderated, emoji=self._emoji(emoji))
                for name, moderated, emoji in saved["tags"]]
            if saved["kind"] != MEDIA:
                options["default_layout"] = discord.ForumLayoutType(saved["layout"] or 0)
            if saved["sort"] is not None:
                options["default_sort_order"] = discord.ForumOrderType(saved["sort"])
            if (emoji := self._emoji(saved["reaction"])) is not None:
                options["default_reaction_emoji"] = emoji
        return options

    async def _create_channel(self, item: Item):
        saved, guild = item.saved, self.guild
        kind, name = saved["kind"], saved["name"]
        self.step(f"{'Category' if kind == CATEGORY else 'Channel'} {name}")
        common = {"overwrites": self._rules(saved), "position": saved["position"], "reason": self.reason}
        if kind == CATEGORY:
            request = guild.create_category(name, **common)
        else:
            parent = self.find(saved["parent"], False) if saved["parent"] else None
            if saved["parent"] and parent is None:
                self.note(f"{name}: has no category now, because the one it was in does not exist.")
            common |= {"category": parent, **self._options(saved)}
            if kind in (TEXT, NEWS):
                news = kind == NEWS and "COMMUNITY" in guild.features
                if kind == NEWS and not news:
                    self.note(f"{name}: is a normal text channel now. Announcement channels need a Community server.")
                request = guild.create_text_channel(name, news=news, **common)
            elif kind in TALK:
                request = (guild.create_stage_channel if kind == STAGE else guild.create_voice_channel)(name, **common)
            else:
                request = guild.create_forum(name, media=kind == MEDIA, **common)
        channel = await self.ask(name, request)
        if channel is None:
            self.done += len(item.follow)
            return
        await self._made(saved, channel)
        self.report["channels"] += 1
        for child_id in item.follow:
            child = self.find(child_id, False)
            self.step(f"Channel {child.name if child else ''} back into {name}")
            if child is not None:
                await self.ask(child.name, child.edit(category=channel, reason=self.reason))

    async def _change_channel(self, item: Item):
        saved, channel = item.saved, self.find(item.saved["id"], False)
        self.step(f"Channel {saved['name']}")
        if channel is None:
            return
        options, rename = {}, False
        known = self._options(saved)
        for name, _ in item.changes:
            if name == "name":
                rename = True
            elif name == "parent":
                parent = self.find(saved["parent"], False) if saved["parent"] else None
                if saved["parent"] and parent is None:
                    self.note(f"{saved['name']}: stays where it is, because its category does not exist.")
                else:
                    options["category"] = parent
            elif name == "rules":
                options["overwrites"] = self._rules(saved, channel)
            else:
                options[name] = known.get(name, saved[name])
        # The name on its own, so that waiting for it does not hold up the permissions.
        worked = True
        if options:
            worked = await self.ask(saved["name"], channel.edit(**options, reason=self.reason)) is not None
        if rename:
            worked &= await self.ask(f"Name of {saved['name']}", channel.edit(name=saved["name"], reason=self.reason),
                                     RENAME_PATIENCE) is not None
        self.report["changed"] += worked
