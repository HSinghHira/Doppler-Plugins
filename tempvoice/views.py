"""The control panel in every temporary channel, and the forms and menus behind its buttons.

The buttons have fixed custom ids and look everything up when they are pressed,
so they keep working after a restart or reload.
"""

import weakref

import discord

from .errors import VoiceError
from .names import MAX_NAME, MAX_STATUS
from .service import MAX_LIMIT, VoiceService, plain

COLOUR = 0x4F46E5
QUALITIES = (8, 32, 64, 96, 128, 256, 384)    # kbps

# Forms and menus that are still waiting for someone. Doppler does not know
# about these, so the plugin stops them when it unloads.
_waiting: weakref.WeakSet = weakref.WeakSet()


def stop_waiting():
    for item in list(_waiting):
        item.stop()
    _waiting.clear()


async def reply(interaction: discord.Interaction, text: str | None = None, **options):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none(), **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


async def report(service: VoiceService, interaction: discord.Interaction, error: Exception):
    if isinstance(error, VoiceError):
        await reply(interaction, f"❌ {error.message}")
        return
    service.log.error("An action on a temporary channel failed.", exc_info=error)
    await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")


def describe_access(room) -> str:
    if room.hidden:
        return "👻 Hidden" + (" and locked" if room.locked else "") + ". Only people you allow can see it."
    return "🔒 Locked. Only people you allow can join." if room.locked else "🔓 Open"


def panel_embed(room, channel) -> discord.Embed:
    embed = discord.Embed(
        title="🎙️ Your voice channel", color=COLOUR,
        description=f"<@{room.owner_id}> owns this channel and controls it with the buttons below. "
                    "It is deleted when everybody has left.",
    )
    embed.add_field(name="Access", value=describe_access(room), inline=False)
    embed.add_field(name="Limit", value=str(channel.user_limit) if channel.user_limit else "None")
    embed.add_field(name="Quality", value=f"{channel.bitrate // 1000} kbps")
    for name, people in (("Allowed", room.allowed), ("Blocked", room.blocked)):
        if people:
            shown = " ".join(f"<@{user_id}>" for user_id in people[:10])
            more = f" and {len(people) - 10} more" if len(people) > 10 else ""
            embed.add_field(name=name, value=shown + more, inline=False)
    return embed


def controls_embed() -> discord.Embed:
    """Above the buttons that work for whichever channel somebody is in."""
    return discord.Embed(
        title="🎙️ Control your voice channel", color=COLOUR,
        description="Join a creator channel to get a voice channel of your own. Then use these buttons to rename it, "
                    "limit it, lock it, hide it or choose who can join.\n\n"
                    "They always change the channel you are in, and only its owner can use them. If the owner has "
                    "left, **Claim** makes it yours.",
    )


class _View(discord.ui.View):
    def __init__(self, service: VoiceService, timeout: float | None):
        super().__init__(timeout=timeout)
        self.service = service

    async def on_error(self, interaction, error, item):
        await report(self.service, interaction, error)


# What each of these buttons asks the service to do, and how the person to do it to is chosen.
PEOPLE = {
    "allow": ("Who should always be able to join?", "✅ {name} can always join now."),
    "block": ("Who should be kept out?", "🚫 {name} is kept out now."),
    "reset": ("Who should be neither allowed nor blocked?", "↩️ {name} is neither allowed nor blocked any more."),
    "kick": ("Who should leave the channel?", "👢 {name} was removed from the channel."),
    "transfer": ("Who should own the channel?", "👑 {name} owns the channel now."),
}


async def act_on(service: VoiceService, interaction: discord.Interaction, room_id: int, action: str, target):
    """For the menus and the commands."""
    await interaction.response.defer(ephemeral=True, thinking=True)
    if not hasattr(target, "guild_permissions"):
        raise VoiceError("That person is not on this server.")
    await getattr(service, action)(room_id, interaction.user, target)
    await reply(interaction, PEOPLE[action][1].format(name=plain(target.display_name)))


async def switch(service: VoiceService, interaction: discord.Interaction, room_id: int, key: str, value=None):
    """Lock or hide, or the opposite. Without a value, whatever it is not."""
    await interaction.response.defer(ephemeral=True, thinking=True)
    if value is None:
        room = await service.toggle(room_id, interaction.user, key)
    else:
        room = await service.close(room_id, interaction.user, **{key: value})
    await reply(interaction, {
        ("locked", True): "🔒 The channel is locked. Only people you allow can join, and whoever is inside now.",
        ("locked", False): "🔓 The channel is unlocked.",
        ("hidden", True): "👻 The channel is hidden. Only people you allow can see it, and whoever is inside now.",
        ("hidden", False): "👁️ The channel is visible again.",
    }[key, getattr(room, key)])


class PanelView(_View):
    def __init__(self, service: VoiceService, room=None):
        super().__init__(service, timeout=None)
        if room is not None and room.locked:
            self.lock.label, self.lock.emoji = "Unlock", "🔓"
        if room is not None and room.hidden:
            self.hide.label, self.hide.emoji = "Show", "👁️"

    def _room(self, interaction) -> int:
        """The buttons are in the channel's own chat, or in a channel for everybody's."""
        return self.service.find(interaction.user, interaction.channel_id)

    async def _owner(self, interaction) -> int:
        """Before a form or a menu opens, so that nobody fills it in for nothing."""
        room_id = self._room(interaction)
        async with self.service.control(room_id, interaction.user):
            return room_id

    async def _form(self, interaction, form):
        _waiting.add(form)
        await interaction.response.send_modal(form)

    @discord.ui.button(label="Name", emoji="✏️", custom_id="tempvoice:name", row=0)
    async def name(self, interaction: discord.Interaction, button: discord.ui.Button):
        room_id = await self._owner(interaction)
        await self._form(interaction, NameForm(self.service, room_id, interaction.guild.get_channel(room_id).name))

    @discord.ui.button(label="Limit", emoji="👥", custom_id="tempvoice:limit", row=0)
    async def limit(self, interaction: discord.Interaction, button: discord.ui.Button):
        room_id = await self._owner(interaction)
        await self._form(interaction, LimitForm(self.service, room_id,
                                                interaction.guild.get_channel(room_id).user_limit))

    @discord.ui.button(label="Status", emoji="💬", custom_id="tempvoice:status", row=0)
    async def status(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._form(interaction, StatusForm(self.service, await self._owner(interaction)))

    @discord.ui.button(label="Lock", emoji="🔒", custom_id="tempvoice:lock", row=0)
    async def lock(self, interaction: discord.Interaction, button: discord.ui.Button):
        await switch(self.service, interaction, self._room(interaction), "locked")

    @discord.ui.button(label="Hide", emoji="👻", custom_id="tempvoice:hide", row=0)
    async def hide(self, interaction: discord.Interaction, button: discord.ui.Button):
        await switch(self.service, interaction, self._room(interaction), "hidden")

    async def _choose(self, interaction, action: str):
        menu = PersonMenu(self.service, await self._owner(interaction), action)
        _waiting.add(menu)
        await reply(interaction, PEOPLE[action][0], view=menu)

    @discord.ui.button(label="Allow", emoji="➕", custom_id="tempvoice:allow", row=1)
    async def allow(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._choose(interaction, "allow")

    @discord.ui.button(label="Block", emoji="🚫", custom_id="tempvoice:block", row=1)
    async def block(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._choose(interaction, "block")

    @discord.ui.button(label="Reset", emoji="↩️", custom_id="tempvoice:reset", row=1)
    async def reset(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._choose(interaction, "reset")

    @discord.ui.button(label="Kick", emoji="👢", custom_id="tempvoice:kick", row=1)
    async def kick(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._choose(interaction, "kick")

    @discord.ui.button(label="Transfer", emoji="👑", custom_id="tempvoice:transfer", row=2)
    async def transfer(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._choose(interaction, "transfer")

    @discord.ui.button(label="Claim", emoji="🙋", custom_id="tempvoice:claim", row=2)
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button):
        await claim(self.service, interaction, self._room(interaction))

    @discord.ui.button(label="Quality", emoji="🎚️", custom_id="tempvoice:quality", row=2)
    async def quality(self, interaction: discord.Interaction, button: discord.ui.Button):
        menu = QualityMenu(self.service, await self._owner(interaction), interaction.guild.bitrate_limit)
        _waiting.add(menu)
        await reply(interaction, "How good should it sound? Lower values help with a slow connection.", view=menu)

    @discord.ui.button(label="Delete", emoji="🗑️", custom_id="tempvoice:delete", row=2,
                       style=discord.ButtonStyle.danger)
    async def delete(self, interaction: discord.Interaction, button: discord.ui.Button):
        await ask_to_delete(self.service, interaction, await self._owner(interaction))


def controls_view(service: VoiceService) -> PanelView:
    """The same buttons, for every channel at once, so they cannot show how one of them is set."""
    view = PanelView(service)
    view.lock.label, view.hide.label = "Lock or unlock", "Hide or show"
    return view


async def claim(service: VoiceService, interaction: discord.Interaction, room_id: int):
    await interaction.response.defer(ephemeral=True, thinking=True)
    await service.claim(room_id, interaction.user)
    await reply(interaction, "👑 The channel is yours now.")


async def ask_to_delete(service: VoiceService, interaction: discord.Interaction, room_id: int):
    confirmation = ConfirmDelete(service, room_id)
    _waiting.add(confirmation)
    await reply(interaction, "Delete this channel? Everybody in it is disconnected.", view=confirmation)


class PersonMenu(_View):
    def __init__(self, service: VoiceService, room_id: int, action: str):
        super().__init__(service, timeout=300)
        self.room_id, self.action = room_id, action

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Choose a member")
    async def choose(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        await act_on(self.service, interaction, self.room_id, self.action, select.values[0])


class QualityMenu(_View):
    def __init__(self, service: VoiceService, room_id: int, most: float):
        super().__init__(service, timeout=300)
        self.room_id = room_id
        self.choose.options = [
            discord.SelectOption(label=f"{kbps} kbps", value=str(kbps)) for kbps in QUALITIES if kbps * 1000 <= most
        ]

    @discord.ui.select(placeholder="Choose the sound quality")
    async def choose(self, interaction: discord.Interaction, select: discord.ui.Select):
        await set_bitrate(self.service, interaction, self.room_id, int(select.values[0]))


class ConfirmDelete(_View):
    def __init__(self, service: VoiceService, room_id: int):
        super().__init__(service, timeout=120)
        self.room_id = room_id

    @discord.ui.button(label="Delete channel", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        # Answered first: the message may be in the channel that is about to go.
        await interaction.response.edit_message(content="Deleting this channel…", view=None)
        await self.service.delete(self.room_id, interaction.user)

    @discord.ui.button(label="Keep it", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="The channel stays.", view=None)


class _Form(discord.ui.Modal):
    def __init__(self, service: VoiceService, room_id: int):
        super().__init__(timeout=900)
        self.service, self.room_id = service, room_id

    async def on_error(self, interaction, error):
        await report(self.service, interaction, error)


class NameForm(_Form, title="Name your channel"):
    text = discord.ui.TextInput(label="Name", max_length=MAX_NAME)

    def __init__(self, service, room_id, current: str):
        super().__init__(service, room_id)
        self.text.default = current[:MAX_NAME]

    async def on_submit(self, interaction: discord.Interaction):
        await rename(self.service, interaction, self.room_id, self.text.value)


class LimitForm(_Form, title="Limit your channel"):
    text = discord.ui.TextInput(label=f"How many people? 0 to {MAX_LIMIT}, 0 for no limit", max_length=2)

    def __init__(self, service, room_id, current: int):
        super().__init__(service, room_id)
        self.text.default = str(current)

    async def on_submit(self, interaction: discord.Interaction):
        text = self.text.value.strip()
        if not text.isdecimal():
            raise VoiceError(f"Write a whole number from 0 to {MAX_LIMIT}.")
        await set_limit(self.service, interaction, self.room_id, int(text))


class StatusForm(_Form, title="What are you up to?"):
    text = discord.ui.TextInput(
        label="Status", placeholder="Shown below the channel's name. Leave empty to remove it.",
        max_length=MAX_STATUS, required=False, style=discord.TextStyle.paragraph,
    )

    async def on_submit(self, interaction: discord.Interaction):
        await set_status(self.service, interaction, self.room_id, self.text.value)


# What the forms and the /voice commands both do.


async def rename(service: VoiceService, interaction: discord.Interaction, room_id: int, name: str):
    await interaction.response.defer(ephemeral=True, thinking=True)
    name = await service.rename(room_id, interaction.user, name)
    await reply(interaction, f"✏️ The channel is called **{plain(name)}** now.")


async def set_limit(service: VoiceService, interaction: discord.Interaction, room_id: int, limit: int):
    await interaction.response.defer(ephemeral=True, thinking=True)
    limit = await service.set_limit(room_id, interaction.user, limit)
    await reply(interaction, f"👥 Up to {limit} people can join now." if limit else "👥 There is no limit any more.")


async def set_bitrate(service: VoiceService, interaction: discord.Interaction, room_id: int, kbps: int):
    await interaction.response.defer(ephemeral=True, thinking=True)
    kbps = await service.set_bitrate(room_id, interaction.user, kbps)
    await reply(interaction, f"🎚️ The quality is {kbps} kbps now.")


async def set_status(service: VoiceService, interaction: discord.Interaction, room_id: int, text: str):
    await interaction.response.defer(ephemeral=True, thinking=True)
    text = await service.set_status(room_id, interaction.user, text)
    await reply(interaction, "💬 The status is set." if text else "💬 The status is removed.")
