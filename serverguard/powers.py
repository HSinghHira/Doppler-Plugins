"""Staff permissions: who has them, taking them away for a while and giving them back."""

import discord

NAMES = {
    "administrator": "Administrator", "manage_guild": "Manage Server", "manage_roles": "Manage Roles",
    "manage_channels": "Manage Channels", "manage_webhooks": "Manage Webhooks", "ban_members": "Ban Members",
    "kick_members": "Kick Members", "moderate_members": "Timeout Members", "manage_messages": "Manage Messages",
}
BITS = discord.Permissions(**dict.fromkeys(NAMES, True)).value


def names_of(permissions: discord.Permissions) -> list[str]:
    return [name for key, name in NAMES.items() if permissions.value & getattr(discord.Permissions, key).flag]


class Grip:
    """What the bot can take from one member."""

    def __init__(self, member):
        guild, me = member.guild, member.guild.me
        able = me.guild_permissions.manage_roles
        self.roles, self.own, self.stuck = [], [], []
        for role in member.roles:
            if role.is_default() or not role.permissions.value & BITS:
                continue
            if not able or role >= me.top_role:
                self.stuck.append(role)
            elif not role.managed:
                self.roles.append(role)
            elif member.bot and role.is_bot_managed():
                # A bot cannot lose its own role, but the role can lose its permissions.
                self.own.append(role)
            else:
                self.stuck.append(role)
        self.member, self.owner = member, member.id == guild.owner_id
        self.any = bool(self.roles or self.own or self.stuck)

    def obstacle(self) -> str:
        """Why the bot cannot stop this account, or nothing."""
        if self.owner:
            return "Nobody can stop the owner of a server."
        if not self.stuck:
            return ""
        if not self.member.guild.me.guild_permissions.manage_roles:
            return "The bot needs Manage Roles."
        above = [f"@{role.name}" for role in self.stuck if role >= self.member.guild.me.top_role]
        if above:
            return f"{', '.join(above)} is not below the bot's own role."
        return f"{', '.join(f'@{role.name}' for role in self.stuck)} belongs to an integration."

    def plan(self) -> dict:
        """What has to be given back later."""
        saved = {}
        if self.roles:
            saved["roles"] = [str(role.id) for role in self.roles]
        if self.own:
            saved["permissions"] = {str(role.id): str(role.permissions.value) for role in self.own}
        return saved

    async def take(self, reason: str) -> tuple[dict, list[str]]:
        """Take the staff roles away. Returns what was taken, and what went wrong."""
        planned, saved, problems = self.plan(), {}, []
        if self.roles:
            # All in one request, because every second counts.
            left = [role for role in self.member.roles if not role.is_default() and role not in self.roles]
            try:
                await self.member.edit(roles=left, reason=reason)
                saved["roles"] = planned["roles"]
            except discord.HTTPException:
                problems.append("Discord did not allow the bot to take the staff roles away.")
        for role in self.own:
            try:
                await role.edit(permissions=discord.Permissions(role.permissions.value & ~BITS), reason=reason)
                saved.setdefault("permissions", {})[str(role.id)] = planned["permissions"][str(role.id)]
            except discord.HTTPException:
                problems.append(f"Discord did not allow the bot to change @{role.name}.")
        if obstacle := self.obstacle():
            problems.append(obstacle)
        return saved, problems


async def give_back(member, saved: dict, reason: str) -> tuple[dict, list[str], list[str]]:
    """Returns what could not be given back, why, and what no longer exists."""
    guild, left, problems, gone = member.guild, {}, [], []
    for role_id in saved.get("roles", []):
        role = guild.get_role(int(role_id))
        if role is None:
            gone.append("A role they had no longer exists.")
            continue
        try:
            await member.add_roles(role, reason=reason)
        except discord.HTTPException:
            left.setdefault("roles", []).append(role_id)
            problems.append(f"The bot could not give @{role.name} back. It needs Manage Roles and a higher role.")
    for role_id, value in saved.get("permissions", {}).items():
        role = guild.get_role(int(role_id))
        if role is None:
            gone.append("The bot's own role no longer exists.")
            continue
        try:
            # Only what was taken. Somebody may have changed the rest since.
            await role.edit(permissions=discord.Permissions(role.permissions.value | int(value) & BITS), reason=reason)
        except discord.HTTPException:
            left.setdefault("permissions", {})[role_id] = value
            problems.append(f"The bot could not give @{role.name} its permissions back. It can only give those it "
                            "has itself.")
    return left, problems, gone
