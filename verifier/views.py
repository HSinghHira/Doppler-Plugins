"""The panel's button, the emoji challenge and the review buttons.

Panel and review buttons have fixed custom ids and look everything up when they
are pressed, so they keep working after a restart or reload. A challenge only
lives in memory and has to be started again.
"""

import weakref

import discord

from .challenge import STEPS, Challenge
from .errors import VerifierError
from .service import VerifierService

START_ID = "verifier:start"
APPROVE_ID = "verifier:approve"
REJECT_ID = "verifier:reject"
CHALLENGE_SECONDS = 120

# The challenge each member has open. Doppler does not know about these, so the
# plugin stops them when it unloads.
_open: weakref.WeakValueDictionary = weakref.WeakValueDictionary()


def stop_waiting():
    for view in list(_open.values()):
        view.stop()
    _open.clear()


async def reply(interaction: discord.Interaction, text: str):
    """Answer privately, whether or not the interaction was answered before."""
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        else:
            await interaction.response.send_message(
                text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
            )
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


async def report(service: VerifierService, interaction: discord.Interaction, error: Exception):
    if isinstance(error, VerifierError):
        await reply(interaction, f"❌ {error.message}")
        return
    service.log.error("A verification action failed.", exc_info=error)
    await reply(interaction, "❌ Something went wrong. Please try again or tell an administrator.")


class _VerifierView(discord.ui.View):
    def __init__(self, service: VerifierService, timeout: float | None = None):
        super().__init__(timeout=timeout)
        self.service = service

    async def on_error(self, interaction, error, item):
        await report(self.service, interaction, error)


class PanelView(_VerifierView):
    def __init__(self, service: VerifierService, label: str = "Verify"):
        super().__init__(service)
        self.start.label = label

    @discord.ui.button(emoji="✅", style=discord.ButtonStyle.success, custom_id=START_ID)
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.service.begin(interaction.user)
        if isinstance(result, str):
            await reply(interaction, result)
            return
        earlier = _open.pop(interaction.user.id, None)
        if earlier is not None:
            earlier.stop()
        view = ChallengeView(self.service, result, interaction)
        _open[interaction.user.id] = view
        await interaction.followup.send(view.text, view=view, ephemeral=True)


class _EmojiButton(discord.ui.Button):
    def __init__(self, emoji: str, row: int):
        super().__init__(emoji=emoji, style=discord.ButtonStyle.secondary, row=row)
        self.choice = emoji

    async def callback(self, interaction: discord.Interaction):
        await self.view.pressed(interaction, self.choice)


class ChallengeView(_VerifierView):
    def __init__(self, service: VerifierService, challenge: Challenge, origin: discord.Interaction):
        super().__init__(service, timeout=CHALLENGE_SECONDS)
        self.challenge = challenge
        self.origin = origin
        for index, emoji in enumerate(challenge.choices):
            self.add_item(_EmojiButton(emoji, index // 4))

    @property
    def text(self) -> str:
        done = " ".join(self.challenge.pressed) or "nothing yet"
        return (
            f"Press these emojis in this order:\n# {'  '.join(self.challenge.answer)}\n"
            f"Pressed {len(self.challenge.pressed)} of {STEPS}: {done}"
        )

    async def pressed(self, interaction: discord.Interaction, emoji: str):
        if not self.challenge.press(emoji):
            await interaction.response.defer()  # A press too many, while the answer is being checked.
            return
        if not self.challenge.complete:
            await interaction.response.edit_message(content=self.text)
            return
        self.stop()
        await interaction.response.edit_message(content="Checking…", view=None)
        try:
            result = await self.service.answer(interaction.user, self.challenge.passed)
        except VerifierError as error:
            result = f"❌ {error.message}"
        await interaction.edit_original_response(content=result)

    async def on_timeout(self):
        try:
            await self.origin.edit_original_response(
                content="⌛ This check expired. Press the button on the panel to start again.", view=None
            )
        except discord.HTTPException:
            pass  # The member closed the message.


class ReviewView(_VerifierView):
    """Approve and Reject, on every message in the review channel."""

    @discord.ui.button(label="Approve", emoji="✅", style=discord.ButtonStyle.success, custom_id=APPROVE_ID)
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        user_id = await self.service.reviewed_member(interaction.user, interaction.message.id)
        await self.service.approve_as(interaction.user, user_id)
        await reply(interaction, f"✅ <@{user_id}> is verified.")

    @discord.ui.button(label="Reject and kick", emoji="🚫", style=discord.ButtonStyle.danger, custom_id=REJECT_ID)
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        user_id = await self.service.reviewed_member(interaction.user, interaction.message.id)
        await self.service.reject_as(interaction.user, user_id)
        await reply(interaction, f"🚫 <@{user_id}> was rejected and kicked.")
