"""Which roles buttons may hand out, and handing them out."""

import discord

from .errors import BuilderError

VERIFIER = "verifier"
# A role that anybody can take must not carry these. (attribute of discord.Permissions, name in Discord)
POWERS = (
    ("administrator", "Administrator"), ("manage_guild", "Manage Server"), ("manage_roles", "Manage Roles"),
    ("manage_channels", "Manage Channels"), ("manage_messages", "Manage Messages"),
    ("manage_threads", "Manage Threads"), ("manage_webhooks", "Manage Webhooks"),
    ("manage_nicknames", "Manage Nicknames"), ("manage_expressions", "Manage Expressions"),
    ("manage_events", "Manage Events"), ("kick_members", "Kick Members"), ("ban_members", "Ban Members"),
    ("moderate_members", "Timeout Members"), ("move_members", "Move Members"), ("mute_members", "Mute Members"),
    ("deafen_members", "Deafen Members"), ("view_audit_log", "View Audit Log"),
    ("mention_everyone", "Mention Everyone"),
)


class Roles:
    def __init__(self, bot, settings, log):
        self.bot, self.settings, self.log = bot, settings, log

    async def hold_up(self, guild) -> str | None:
        """Why no button gives roles at the moment, for staff, or None."""
        who = await self.settings.get("who")
        if who == "role":
            role = guild.get_role(await self.settings.get("required_role_id"))
            if role is None or role.is_default():
                return "Choose the role that members need in the settings. Until then, buttons give no roles."
        # Installed rather than running: reloading Verifier must not let everybody in who is still unverified.
        elif who != "always" and VERIFIER in self.bot.plugins.manifests:
            return ("Verifier is installed, so buttons give no roles before you decide how to combine the two. Choose "
                    "in the settings who can get roles.")
        return None

    async def problem(self, guild, role) -> str | None:
        """Why a role cannot be handed out, or None when it can."""
        if role.is_default():
            return "@everyone cannot be given, because everybody already has it."
        if role.id == await self.settings.get("required_role_id"):
            return f"@{role.name} is the role that members need before they get others, so no button can change it."
        if role.managed:
            return f"@{role.name} belongs to Discord or an integration, so it cannot be given."
        if powers := [name for key, name in POWERS if getattr(role.permissions, key)]:
            return f"@{role.name} is not given because it has staff permissions: {', '.join(powers)}."
        if not guild.me.guild_permissions.manage_roles:
            return "The bot needs the Manage Roles permission to give roles."
        if role >= guild.me.top_role:
            return f"Move the bot's own role above @{role.name} in Server Settings > Roles."
        return None

    async def change(self, guild, user_id: int, actions: dict, name: str) -> list[str]:
        """Do what a button says about roles. Returns what to tell the member."""
        try:
            # An interaction carries the roles from the moment of the press. Two quick presses need the real ones.
            member = await guild.fetch_member(user_id)
        except discord.NotFound:
            raise BuilderError("You are no longer on this server.") from None
        except (discord.HTTPException, OSError, TimeoutError):
            raise BuilderError("Discord did not answer. Try again in a moment.") from None
        if member.pending:
            raise BuilderError("Accept the server's rules first. Then you can get roles.")
        if await self.hold_up(guild):
            raise BuilderError("Roles are not set up here yet. Please tell an administrator.")
        if await self.settings.get("who") == "role":
            needed = await self.settings.get("required_role_id")
            if all(role.id != needed for role in member.roles):
                raise BuilderError(f"You need the <@&{needed}> role before you can get roles here.")
        add, remove = [], []
        for key in ("give", "take", "switch"):
            for role_id in map(int, actions[key]):
                role = guild.get_role(role_id)
                trouble = await self.problem(guild, role) if role else "A role of this button was deleted."
                if trouble:
                    self.log.warning("A button of the message %r cannot change a role: %s", name, trouble)
                    raise BuilderError("This role cannot be changed at the moment. Please tell an administrator.")
                has = role in member.roles
                if not has and key != "take":
                    add.append(role)
                elif has and key != "give":
                    remove.append(role)
        reason = f"Advanced Embed Builder: a button of \"{name}\""
        try:
            if add:
                await member.add_roles(*add, reason=reason)
            if remove:
                await member.remove_roles(*remove, reason=reason)
        except discord.Forbidden:
            raise BuilderError("I am not allowed to change this role. Please tell an administrator.") from None
        except (discord.HTTPException, OSError, TimeoutError):
            raise BuilderError("Discord could not change your roles right now. Try again in a moment.") from None
        lines = []
        if add:
            lines.append(f"✅ You now have {', '.join(role.mention for role in add)}.")
        if remove:
            lines.append(f"➖ You no longer have {', '.join(role.mention for role in remove)}.")
        return lines or ["Your roles are already as this button would make them."]
