"""What Auto Setup makes for Welcome."""

from .auto_setup import POSTING, TEXT, WAIT, Piece, Recipe


class WelcomeSetup(Recipe):
    pieces = (
        Piece("welcome", TEXT, "Welcome channel", "welcome", "welcome_channel_id", topic="Say hello to new members.",
              needs=(*POSTING, "attach_files"), intro=("👋 Welcome", "New members are welcomed here.")),
        Piece("goodbye", TEXT, "Goodbye channel", "goodbye", "goodbye_channel_id", optional=True, wanted=False,
              needs=(*POSTING, "attach_files"), topic="Who has left the server.",
              intro=("🚪 Goodbye", "Members who leave are mentioned here.")),
        Piece("wait", WAIT, "Members need this role first", setting="wait_role_id", gate=("welcome_when", "role")),
    )

    async def problems(self, guild):
        return self.service._problems(guild, await self.settings.all())
