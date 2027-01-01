"""Hands ideas to the GitHub Issues Writer plugin while it is running.

It has the token, the repository and the forms, sends again what got lost and
notices when an issue is closed. This only calls the methods it offers to other
plugins, and never opens its database.
"""

import asyncio

from .errors import SuggestionError

PLUGIN = "githubissues"
TIMEOUT = 40          # Seconds. The dashboard gives up after 60.


class GitHubIssues:
    def __init__(self, bot, log):
        self.bot, self.log = bot, log

    def _service(self):
        entry = self.bot.plugins.loaded.get(PLUGIN)
        service = getattr(getattr(entry, "instance", None), "service", None)
        return service if hasattr(service, "hand_over") else None      # Before 1.2.0, it took nothing over.

    async def _ask(self, method: str, *arguments, **options):
        service = self._service()
        if service is None:
            raise SuggestionError("GitHub Issues Writer 1.2.0 or newer is not running.", 503)
        try:
            return await asyncio.wait_for(service.busy(getattr(service, method)(*arguments, **options)), TIMEOUT)
        except TimeoutError:
            raise SuggestionError("GitHub takes long to answer. The bot tries again by itself.", 502) from None
        except Exception as error:
            # Its expected errors have a text for people. They are another class than ours.
            if isinstance(message := getattr(error, "message", None), str):
                raise SuggestionError(message, 502) from None
            self.log.warning("GitHub Issues Writer did not answer: %s", type(error).__name__)
            raise SuggestionError("GitHub Issues Writer did not answer. The reason is in the bot's log.", 502) from None

    async def offer(self) -> dict:
        """What the page and the forms have to know. Never fails."""
        nothing = {"running": False, "ready": False, "repository": "", "forms": []}
        try:
            return {"running": True, **await self._ask("offer")}
        except SuggestionError:
            return nothing

    @staticmethod
    def _origin(idea: dict) -> str:
        return f"suggestions:{idea['token']}"

    async def hand_over(self, idea: dict, form: str, *, name: str, source: str) -> dict:
        votes = f"**Votes on Discord:** {idea['up']} for, {idea['down']} against"
        return await self._ask("hand_over", self._origin(idea), form, idea["title"], f"{votes}\n\n{idea['body']}",
                               user_id=idea["user_id"], name=name, source=source, who=idea["decided_by"])

    async def look_up(self, idea: dict) -> dict | None:
        return await self._ask("handed_over", self._origin(idea))
