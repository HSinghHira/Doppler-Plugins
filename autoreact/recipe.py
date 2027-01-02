"""What Auto Setup makes for Auto React: channels in which every message gets reactions."""

from .auto_setup import READ, ROLE, TEXT, WRITE, Piece, Recipe

NEEDS = ("view_channel", "send_messages", "embed_links", "read_message_history", "add_reactions")
# For each channel: the rule it gets, and how the plan describes it.
RULES = {
    "pictures": ({"name": "Pictures", "what": ["pictures"], "emojis": ["❤️", "🔥", "👏"]}, "every picture and video"),
    "votes": ({"name": "Votes", "emojis": ["👍", "👎"], "replies": False}, "every message that is not a reply"),
    "news": ({"name": "News", "emojis": ["🎉", "👀"], "who": "all"}, "every announcement"),
}


class ReactSetup(Recipe):
    pieces = (
        Piece("pictures", TEXT, "Channel for pictures", "showcase", access=WRITE, optional=True, needs=NEEDS,
              topic="Show your pictures and videos.",
              intro=("🖼️ Showcase", "Post your pictures and videos here. Each one gets a few reactions to start with.")),
        Piece("votes", TEXT, "Channel to vote on ideas", "votes", access=WRITE, optional=True, needs=NEEDS,
              topic="Write an idea, and everybody votes with 👍 or 👎.",
              intro=("🗳️ Votes", "Write one idea in each message. Everybody can vote with 👍 or 👎. To talk about an "
                                 "idea, reply to it.")),
        Piece("news", TEXT, "Channel for announcements", "announcements", access=READ, optional=True, wanted=False,
              needs=NEEDS, topic="News about the server.",
              intro=("📢 Announcements", "News about the server appears here.")),
        Piece("quiet", ROLE, "Role that never gets reactions", "No Auto Reactions", "ignored_role_id", optional=True,
              wanted=False),
    )

    async def _rule(self, key: str) -> dict | None:
        return next((rule for rule in await self.service.all_rules() if rule["origin"] == key), None)

    async def current(self, piece):
        rule = await self._rule(piece.key) if piece.key in RULES else None
        guild = self.service.guild
        places = [int(channel_id) for channel_id in rule["channels"]] if rule and guild else []
        return next((place for place in places if guild.get_channel(place)), 0)

    async def _open(self, using) -> list[tuple[str, dict | None]]:
        """The channels without their rule, and the rule that only lacks the channel."""
        found = []
        for key in RULES:
            if using.get(key):
                rule = await self._rule(key)
                if rule is None or not (rule["everywhere"] or str(using[key]) in rule["channels"]):
                    found.append((key, rule))
        return found

    async def steps(self, using, names):
        return [f"React with {' '.join((rule or RULES[key][0])['emojis'])} to {RULES[key][1]} in {names[key]}."
                for key, rule in await self._open(using)]

    async def finish(self, guild, using, done):
        for key, rule in await self._open(using):
            channel_id = str(using[key])
            if rule is None:
                new = await self.service.save(None, {**RULES[key][0], "origin": key, "channels": [channel_id]})
                done.setdefault("rules", []).append(new["id"])
            else:
                await self.service.save(rule["id"], {**rule, "channels": [*rule["channels"], channel_id]})
                done.setdefault("channels", []).append([rule["id"], channel_id])
        return []

    async def undo(self, guild, done):
        known = {rule["id"]: rule for rule in await self.service.all_rules()}
        for rule_id in done.get("rules", ()):
            if rule_id in known:
                await self.service.delete(rule_id)
        for rule_id, channel_id in done.get("channels", ()):
            rule = next((rule for rule in await self.service.all_rules() if rule["id"] == rule_id), None)
            if rule is None or channel_id not in rule["channels"]:
                continue
            if rest := [place for place in rule["channels"] if place != channel_id]:
                await self.service.save(rule_id, {**rule, "channels": rest})
            else:
                await self.service.delete(rule_id)

    async def problems(self, guild):
        return [f"{rule['name'] or 'A rule'}: {problem}" for rule in await self.service.all_rules()
                for problem in self.service.problems(rule)]
