"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .cog import ChannelsCog
from .endpoints import register
from .fonts import FONTS, dress
from .names import GAPS
from .service import ChannelService, separator_choices


class FancyChannelsPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "separator", SettingType.SELECT, default="┋", label="Separator", choices=separator_choices(),
            description="What new names start with between the emoji and the text. Every channel can differ.",
        ),
        PluginSetting(
            "font", SettingType.SELECT, default="bold", label="Letters",
            choices=tuple((font, dress(name, font)) for font, (name, _) in FONTS.items()),
            description="The letters new names start with.",
        ),
        PluginSetting(
            "gap", SettingType.SELECT, default="standard", label="Between words",
            choices=tuple((gap, name) for gap, (name, _) in GAPS.items()),
            description="Text channels, announcement channels and forums cannot have spaces in their name.",
        ),
    )

    async def setup(self):
        try:
            self.service = ChannelService(self)
            await self.ctx.add_cog(ChannelsCog(self.service))
            register(self, self.service)
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.service.stop()
