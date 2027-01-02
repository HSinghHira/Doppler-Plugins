"""Auto Setup as a message with buttons, for plugins without a dashboard page.

Auto Role and Server Log have the same copy of this file. Change
template/shared/auto_setup_command.py.tmpl, then run scripts/sync_shared.py.
"""

import discord

from .auto_setup import NEW, NONE, AutoSetup, AutoSetupError, explanation, nice

COLOUR = 0x4F46E5


def _embed(title: str, text: str) -> discord.Embed:
    return discord.Embed(title=title, description=text[:4000], colour=COLOUR)


def _check(member, plan: dict):
    """The bot must not do for somebody what they could not do themselves."""
    for need in plan["needs"]:
        if not getattr(member.guild_permissions, need):
            raise AutoSetupError(f"You need the {nice(need)} permission for this.", 403)


class SetupView(discord.ui.View):
    """Private, and only for whoever used the command."""

    def __init__(self, setup: AutoSetup, choices: dict, details: dict, plan: dict, undo: dict | None):
        super().__init__(timeout=300)
        self.setup, self.choices, self.details, self.plan = setup, choices, details, plan
        if plan["blockers"] or not plan["steps"]:
            self.remove_item(self.start)
        if undo is None:
            self.remove_item(self.undo)

    async def on_error(self, interaction, error, item):
        text = explanation(error)
        if text is None:
            self.setup.log.error("An Auto Setup button failed.", exc_info=error)
            text = "Something went wrong. The details are in the bot's log."
        await self._show(interaction, _embed("Auto Setup", f"❌ {text}"))

    async def _show(self, interaction, embed: discord.Embed):
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(embed=embed, view=None)
            else:
                await interaction.response.edit_message(embed=embed, view=None)
        except discord.HTTPException:
            pass    # The interaction expired, so there is nobody left to tell.

    async def _finish(self, interaction, done: str):
        await self.setup.task
        progress = self.setup.progress
        lines = [f"❌ It stopped. {progress['error']}" if progress["error"] else f"✅ {done}"]
        lines += [f"⚠️ {note}" for note in progress["notes"]]
        await self._show(interaction, _embed("Auto Setup", "\n".join(lines)))

    @discord.ui.button(label="Set up now", emoji="🪄", style=discord.ButtonStyle.primary)
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        _check(interaction.user, self.plan)
        await interaction.response.edit_message(embed=_embed("Auto Setup", "Setting everything up…"), view=None)
        await self.setup.start(self.choices, self.plan["plan"], self.details)
        await self._finish(interaction, "Everything is set up.")

    @discord.ui.button(label="Check permissions", emoji="🩺", style=discord.ButtonStyle.secondary)
    async def check(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        signs = {"error": "❌", "warning": "⚠️", "good": "✅"}
        items = (await self.setup.check())["items"]
        await self._show(interaction, _embed("Check permissions", "\n".join(
            f"{signs[item['level']]} {item['text']}" for item in items) or "There is nothing to check yet."))

    @discord.ui.button(label="Undo the last setup", style=discord.ButtonStyle.danger)
    async def undo(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        own = interaction.user.guild_permissions
        if not (own.manage_channels and own.manage_roles):
            raise AutoSetupError("You need the Manage Channels and Manage Roles permissions for this.", 403)
        await interaction.response.edit_message(embed=_embed("Auto Setup", "Taking it back…"), view=None)
        await self.setup.start_undo(True)
        await self._finish(interaction, "The setup is undone.")


async def show(setup: AutoSetup, interaction: discord.Interaction, names: dict, **pieces) -> SetupView:
    """Answer a command with the plan. `pieces` are what the person chose, and `names` what new ones are called."""
    choices = {key: str(item.id) if item is not None else NONE for key, item in pieces.items()}
    details = {key: {"name": name} for key, name in names.items() if name and key not in choices}
    # Who gives a name wants something new, also where something is in use already.
    choices.update(dict.fromkeys(details, NEW))
    plan, undo = await setup.plan(choices, details), await setup.undoable()
    taken = {row["key"]: row["value"] for row in plan["rows"]}
    for key, item in pieces.items():
        if item is not None and taken.get(key) != str(item.id):
            raise AutoSetupError(f"{item.name} cannot be used for this. The bot's role must be above a role it gives, "
                                 "and that role must not have staff permissions.")
    lines = [f"{number}. {step}" for number, step in enumerate(plan["steps"], start=1)]
    lines = lines or ["Everything is set up already."]
    lines += [f"❌ {text}" for text in plan["blockers"]] + [f"⚠️ {text}" for text in plan["warnings"]]
    if undo is not None:
        what = ", ".join(undo["created"])
        lines.append("\nUndo puts the settings back"
                     + (f", and the permissions of {', '.join(undo['permissions'])}" if undo["permissions"] else "")
                     + (f" and deletes {what}, with everything in them." if what else "."))
    view = SetupView(setup, choices, details, plan, undo)
    await interaction.followup.send(embed=_embed("🪄 Auto Setup", "\n".join(lines)), view=view, ephemeral=True,
                                    allowed_mentions=discord.AllowedMentions.none())
    return view
