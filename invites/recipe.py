"""What Auto Setup makes for Invite Tracker."""

from .auto_setup import ROLE, STAFF, TEXT, WAIT, Piece, Recipe


class InvitesSetup(Recipe):
    pieces = (
        Piece("rewards", TEXT, "Channel for rewards", "invite-rewards", "announce_channel_id",
              topic="Who got a role for inviting people.",
              intro=("💌 Invite rewards", "Invite people to get roles. `/invites` shows how many you have, and "
                     "`/invite-leaderboard` who has the most.")),
        Piece("staff", ROLE, "Staff role that sees the log", "Staff", optional=True),
        Piece("log", TEXT, "Log channel for staff", "invite-log", "log_channel_id", STAFF, optional=True,
              topic="Who invited whom.", intro=("💌 Invite log", "Who invited each new member appears here.")),
        Piece("wait", WAIT, "Members need this role first", setting="need_role_id", gate=("who", "role"), must=True),
    )

    async def problems(self, guild):
        return self.service.problems(guild, await self.service.config())
