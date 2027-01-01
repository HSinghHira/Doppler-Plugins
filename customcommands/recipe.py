"""What Auto Setup makes for Custom Commands."""

from .auto_setup import ROLE, STAFF, TEXT, Piece, Recipe


class CommandsSetup(Recipe):
    pieces = (
        Piece("staff", ROLE, "Staff role that sees the log", "Staff", optional=True),
        Piece("log", TEXT, "Log channel", "command-log", "log_channel_id", STAFF, topic="What staff did with commands.",
              intro=("🧰 Command log", "Who cleared, locked or unlocked a channel, or used `/say`, appears here.")),
    )
