"""Entrypoint: settings and registration."""

import asyncio

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import TicketsCog
from .endpoints import register_endpoints
from .recipe import TicketsSetup
from .service import HIGHEST_LIMIT, TicketService
from .views import ClosedView, PanelView, TicketView, stop_waiting


class TicketsPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "ticket_channel_id", SettingType.CHANNEL, default=0, label="Ticket channel",
            description="A text channel for panels that open tickets as threads. Each ticket becomes a private "
                        "thread in it, so members must be able to view it and send messages in threads.",
        ),
        PluginSetting(
            "support_role_id", SettingType.ROLE, default=0, label="Support role",
            description="Mentioned in new tickets. Members with it can claim, close, reopen and delete them. "
                        "Ticket types can have staff roles of their own instead.",
        ),
        PluginSetting(
            "log_channel_id", SettingType.CHANNEL, default=0, label="Log channel",
            description="Where a summary is posted when a ticket closes. Leave empty for no summaries.",
        ),
        PluginSetting(
            "transcript_channel_id", SettingType.CHANNEL, default=0, label="Transcript channel",
            description="When staff delete a ticket, its whole conversation is posted here as a file first. "
                        "Choose a channel only staff can see. Leave empty to save no conversations.",
        ),
        PluginSetting(
            "max_open_per_member", SettingType.INT, default=1, min=1, max=HIGHEST_LIMIT,
            label="Open tickets per member",
            description="How many tickets one member can have open at the same time.",
        ),
        PluginSetting(
            "one_per_type", SettingType.BOOL, default=False, label="One open ticket per type",
            description="Members can then only have one open ticket of each type in a panel. The limit above "
                        "still counts all their tickets.",
        ),
        PluginSetting(
            "auto_close_hours", SettingType.INT, default=0, min=0, max=8760,
            label="Close after inactive hours",
            description="0 turns this off. Tickets that are already inactive for this long close within "
                        "a few minutes of saving.",
        ),
        MEMORY,
    )

    _housekeeping: asyncio.Task | None = None

    async def setup(self):
        try:
            self.service = TicketService(self)
            self.service.make_panel_view = lambda panel: PanelView(self.service, panel)
            self.service.make_ticket_view = lambda: TicketView(self.service)
            self.service.make_closed_view = lambda: ClosedView(self.service)
            await self.service.start()

            await self.ctx.add_cog(TicketsCog(self.service))
            self.ctx.add_view(PanelView(self.service))
            self.ctx.add_view(TicketView(self.service))
            self.ctx.add_view(ClosedView(self.service))
            register_endpoints(self, self.service)
            self.auto_setup = AutoSetup(self, TicketsSetup(self))
            self.auto_setup.add_endpoints()
            self._housekeeping = asyncio.create_task(self.service.run(), name="tickets-housekeeping")
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.auto_setup.stop()
        # Let running actions finish before the housekeeping task is cancelled
        # and Doppler closes the database.
        await self.service.stop()
        stop_waiting()
        if self._housekeeping is not None:
            self._housekeeping.cancel()
            await asyncio.gather(self._housekeeping, return_exceptions=True)
