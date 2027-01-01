"""Who takes part, and which roles can be sold."""

from dataclasses import dataclass, fields

VERIFIER_ID = "verifier"
MAX_COINS = 1_000_000_000

# (attribute on discord.Permissions, name shown in Discord)
# Nobody may buy their way into the staff.
STAFF_PERMISSIONS = (
    ("administrator", "Administrator"),
    ("manage_guild", "Manage Server"),
    ("manage_roles", "Manage Roles"),
    ("manage_channels", "Manage Channels"),
    ("manage_messages", "Manage Messages"),
    ("manage_threads", "Manage Threads"),
    ("manage_webhooks", "Manage Webhooks"),
    ("manage_nicknames", "Manage Nicknames"),
    ("manage_expressions", "Manage Expressions"),
    ("manage_events", "Manage Events"),
    ("kick_members", "Kick Members"),
    ("ban_members", "Ban Members"),
    ("moderate_members", "Timeout Members"),
    ("move_members", "Move Members"),
    ("mute_members", "Mute Members"),
    ("deafen_members", "Deafen Members"),
    ("view_audit_log", "View Audit Log"),
    ("mention_everyone", "Mention Everyone"),
)
# The lowest and highest value of each number in the settings.
LIMITS = {
    "chat_min": (0, 10_000), "chat_max": (0, 10_000), "chat_wait": (10, 3600), "voice_coins": (0, 10_000),
    "daily_coins": (0, 1_000_000), "streak_bonus": (0, 100_000), "streak_days": (1, 365),
    "start_coins": (0, 1_000_000), "max_coins": (0, MAX_COINS), "rob_wait": (1, 720), "rob_fail": (0, 100),
    "rob_share": (1, 100), "rob_fine": (0, 100), "rob_safe": (0, 720), "rob_least": (1, 1_000_000),
}


def has_role(member, role_id: int) -> bool:
    return any(role.id == role_id for role in member.roles)


@dataclass(frozen=True)
class Config:
    chat_min: int
    chat_max: int
    chat_wait: int
    voice_coins: int
    daily_coins: int
    streak_bonus: int
    streak_days: int
    start_coins: int
    max_coins: int
    rob_wait: int
    rob_fail: int
    rob_share: int
    rob_fine: int
    rob_safe: int
    rob_least: int
    allow_pay: bool
    bank: bool
    rob: bool
    income_auto: bool
    rob_immune_role_id: int
    log_channel_id: int
    request_channel_id: int
    who: str
    need_role_id: int

    @classmethod
    def read(cls, values: dict) -> "Config":
        """The settings, brought back into range: Doppler's own form does not check them."""
        numbers = {key: max(low, min(high, values[key])) for key, (low, high) in LIMITS.items()}
        numbers["chat_max"] = max(numbers["chat_min"], numbers["chat_max"])
        known = {field.name for field in fields(cls)}
        return cls(**{key: value for key, value in {**values, **numbers}.items() if key in known})

    def need_problem(self, guild) -> str | None:
        """Why nobody can take part, or None."""
        if self.who != "role":
            return None
        role = guild.get_role(self.need_role_id) if self.need_role_id else None
        if role is None:
            return "Choose the role members need to take part in the settings. Until then, nobody can."
        if role.is_default():
            return "The role members need cannot be @everyone. Until you change it, nobody can take part."
        return None

    def takes_part(self, member) -> bool:
        if member.bot or member.pending or self.need_problem(member.guild):
            return False
        return self.who != "role" or has_role(member, self.need_role_id)

    def shop_waits(self, bot) -> bool:
        # Installed rather than running: reloading Verifier must not let
        # everybody who is still unverified in.
        return self.who == "everyone" and VERIFIER_ID in bot.plugins.manifests

    def unfit(self, role) -> str | None:
        """Why this role can never be sold, or None."""
        if role is None:
            return "This role no longer exists. Remove it from the shop."
        if role.is_default():
            return "@everyone cannot be sold, because everybody already has it."
        if role.managed:
            return f"@{role.name} is managed by Discord or an integration, so it cannot be sold."
        if self.who == "role" and role.id == self.need_role_id:
            return f"@{role.name} cannot be sold because members need it to take part."
        powers = [name for attribute, name in STAFF_PERMISSIONS if getattr(role.permissions, attribute)]
        if powers:
            return f"@{role.name} cannot be sold because it has staff permissions: {', '.join(powers)}."
        return None


def out_of_reach(guild, role) -> str | None:
    """Why the bot can neither give nor take this role, or None."""
    if not guild.me.guild_permissions.manage_roles:
        return "The bot is missing the Manage Roles permission, so it cannot give or take roles."
    if role >= guild.me.top_role:
        return f"Move the bot's own role above @{role.name} in Server Settings > Roles."
    return None
