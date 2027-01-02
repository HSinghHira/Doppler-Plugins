"""The other plugins: channels they look after themselves, and settings that point at something deleted.

Restored channels and roles get new IDs from Discord. What a running plugin
declares in its settings can be pointed at the new ones, through the same
object that Doppler's own settings form uses. This never opens another
plugin's database, and never reads a secret.
"""

import re

from dopplerbot.plugins.api import PluginSetting, SettingType

OWN = "serverbackup"
READABLE = {SettingType.STRING, SettingType.TEXT, SettingType.INT, SettingType.CHANNEL, SettingType.CATEGORY,
            SettingType.ROLE}
ID = re.compile(r"(?<!\d)\d{17,20}(?!\d)")

# Plugins that keep channels or roles in lists of their own, which only they can change.
LISTS = {
    "applications": "the positions and the message to apply",
    "customcommands": "commands that use a channel or role",
    "economy": "the shop, items, role income, boosts and places without coins",
    "embedbuilder": "roles on buttons and the posted copies",
    "events": "the events and their messages",
    "games": "the lobby and the channels for games",
    "githubissues": "the message to report",
    "giveaways": "running giveaways",
    "invites": "the role rewards",
    "levels": "the role rewards and places without XP",
    "polls": "running and planned polls",
    "reactionroles": "the roles and the messages to react to",
    "reminders": "reminders in channels",
    "ruleswriter": "the posted rules",
    "scheduled": "the channel of each message",
    "serverguard": "the warning in the trap channel, and roles to give back",
    "serverstats": "counters for a role",
    "socialalerts": "the channel and role of each alert",
    "statsbot": "the activity roles, and channels and roles that do not count",
    "sticky": "the channel of each message",
    "suggestions": "the message to send ideas",
    "tempvoice": "the channels to join",
    "tickets": "the panels and their staff roles",
    "verifier": "the message to verify",
}


class Neighbours:
    def __init__(self, bot, log):
        self.bot, self.log = bot, log

    def _service(self, plugin_id: str):
        entry = self.bot.plugins.loaded.get(plugin_id)
        return getattr(getattr(entry, "instance", None), "service", None)

    async def passing(self) -> set[int]:
        """Channels that come and go by themselves, or that their own plugin makes again."""
        found = set()
        for plugin_id, ask in (("tempvoice", self._rooms), ("games", self._game_rooms),
                               ("tickets", self._tickets), ("serverstats", self._counters)):
            if (service := self._service(plugin_id)) is None:
                continue
            try:
                found |= await ask(service)
            except Exception as error:
                # It may be restarting, or a version that works differently.
                self.log.warning("%s did not say which channels are its own: %s", plugin_id, type(error).__name__)
        return found

    @staticmethod
    async def _rooms(service) -> set[int]:
        return set(service.rooms)

    @staticmethod
    async def _game_rooms(service) -> set[int]:
        # Versions before 1.6.0 have none.
        return set(getattr(getattr(service, "rooms", None), "rooms", ()))

    @staticmethod
    async def _tickets(service) -> set[int]:
        tickets, *_ = await service.search("all", "", "", 1_000_000, 0)
        return {ticket["thread_id"] for ticket in tickets if ticket["thread_id"]}

    @staticmethod
    async def _counters(service) -> set[int]:
        return {int(counter["channel_id"]) for counter in await service.describe()}

    # ---------------------------------------------------------------- settings

    async def outdated(self, moved: dict[int, int]) -> list[dict]:
        """Settings that still hold an old ID."""
        if not moved:
            return []
        found = []
        for plugin_id, entry in list(self.bot.plugins.loaded.items()):
            if plugin_id == OWN:
                continue
            settings = entry.instance.settings
            for setting in settings.schema:
                if setting.type not in READABLE:
                    continue
                try:
                    text = PluginSetting.serialize(await settings.get(setting.key))
                except Exception as error:
                    self.log.warning("A setting of %s could not be read: %s", plugin_id, type(error).__name__)
                    continue
                new = ID.sub(lambda match: str(moved.get(int(match[0]), match[0])), text)
                if new != text:
                    label = "a list of its own" if setting.hidden and setting.type not in (
                        SettingType.CHANNEL, SettingType.ROLE, SettingType.CATEGORY) else setting.to_dict()["label"]
                    found.append({"plugin": entry.manifest.name, "label": label, "key": setting.key, "value": new,
                                  "settings": settings})
        return found

    async def repoint(self, moved: dict[int, int]) -> list[str]:
        """Point those settings at the new IDs. Returns what was changed."""
        done = []
        for one in await self.outdated(moved):
            await one["settings"].set(one["key"], one["value"])
            done.append(f"{one['plugin']}: {one['label']}")
        return done

    def to_check(self) -> list[dict]:
        """Installed plugins whose own lists somebody has to look at."""
        manifests = self.bot.plugins.manifests
        return [{"plugin": manifests[plugin_id].name, "what": what}
                for plugin_id, what in LISTS.items() if plugin_id in manifests]
