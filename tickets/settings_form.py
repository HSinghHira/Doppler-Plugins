"""The plugin's settings, for the Settings part of its own dashboard page.

Every plugin with a page has the same copy of this file, because plugins cannot
import from each other. Change template/settings_form.py.tmpl, then copy it.
"""

import dataclasses

import discord

from dopplerbot.plugins.api import SettingType

MAX_LENGTH = 4000
EDITABLE = {
    SettingType.STRING, SettingType.TEXT, SettingType.INT, SettingType.BOOL, SettingType.SELECT,
    SettingType.CHANNEL, SettingType.ROLE,
}


class SettingsError(Exception):
    """A change that cannot be saved. The message is shown on the page."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


class SettingsForm:
    """Describes the declared settings for the page, and checks what it sends back.

    `voice` names channel settings that may also be a voice channel. `given`
    names role settings whose role the bot hands out, which Discord does not
    allow for roles that belong to an integration.
    """

    def __init__(self, plugin, voice=(), given=()):
        self.bot = plugin.bot
        self.settings = plugin.settings
        self.voice = frozenset(voice)
        self.given = frozenset(given)
        self.fields = {s.key: s for s in self.settings.schema if s.type in EDITABLE and not s.hidden}

    def hide_generated_form(self):
        """Take these settings out of Doppler's own form, so that they are in one place.

        Call this only once the page's endpoints are registered: without them
        that form is the only way to change anything. Values stay where they
        are. The schema is private; if it ever moves, both forms simply show.
        """
        schema = getattr(self.settings, "_schema", None)
        if isinstance(schema, dict):
            for key, setting in self.fields.items():
                schema[key] = dataclasses.replace(setting, hidden=True)

    # ---------------------------------------------------------------- reading

    @property
    def _guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    async def describe(self) -> dict:
        guild, values = self._guild, await self.settings.all()
        return {
            "connected": guild is not None,
            "fields": [self._describe(guild, setting, values[key]) for key, setting in self.fields.items()],
        }

    def _describe(self, guild, setting, value) -> dict:
        declared = setting.to_dict()
        field = {name: declared[name] for name in ("key", "type", "label", "description")}
        if setting.type is SettingType.INT:
            if setting.min is not None:
                value = max(value, setting.min)
            if setting.max is not None:
                value = min(value, setting.max)
            field |= {"min": setting.min, "max": setting.max}
        elif setting.type is SettingType.SELECT:
            field["choices"] = declared["choices"]
            if value not in [choice["value"] for choice in declared["choices"]]:
                value = declared["default"]
        elif setting.type in (SettingType.CHANNEL, SettingType.ROLE):
            field["choices"] = self._choices(guild, setting, value)
            value = str(value)  # Discord ids are too large for JavaScript numbers.
        return {**field, "value": value}

    def _choices(self, guild, setting, current: int) -> list[dict]:
        sign = "@" if setting.type is SettingType.ROLE else "#"
        usable = self._usable(guild, setting)
        choices = [{"value": "0", "label": "Not set"}]
        choices += [{"value": str(item.id), "label": f"{sign}{item.name}", "group": group} for group, item in usable]
        if current and all(item.id != current for _, item in usable):
            # Keep showing what is saved, so that it is not replaced unnoticed.
            find = (guild.get_role if setting.type is SettingType.ROLE else guild.get_channel) if guild else None
            item = find(current) if find else None
            if item is not None:
                label = f"{item.name} (cannot be used here)"
            else:
                label = f"ID {current}" + (" (deleted or hidden from the bot)" if guild else "")
            choices.append({"value": str(current), "label": label})
        return choices

    def _usable(self, guild, setting) -> list[tuple[str, object]]:
        """What this setting may point to, in the order Discord shows it."""
        if guild is None:
            return []
        if setting.type is SettingType.ROLE:
            return [
                ("", role) for role in sorted(guild.roles, reverse=True)
                if not role.is_default() and not (role.managed and setting.key in self.given)
            ]
        kinds = (discord.TextChannel, discord.VoiceChannel) if setting.key in self.voice else discord.TextChannel
        return [
            (category.name if category else "", channel)
            for category, channels in guild.by_category() for channel in channels if isinstance(channel, kinds)
        ]

    # ----------------------------------------------------------------- saving

    async def save(self, values):
        """Save the changed settings, or none of them if one is wrong."""
        if not isinstance(values, dict):
            raise SettingsError("'values' must be a JSON object.")
        checked = {}
        for key, value in values.items():
            if key not in self.fields:
                raise SettingsError("That setting does not exist.")
            checked[key] = self._check(self.fields[key], value)
        for key, value in checked.items():
            await self.settings.set(key, value)

    def _check(self, setting, value):
        label = setting.to_dict()["label"]
        if setting.type is SettingType.BOOL:
            if not isinstance(value, bool):
                raise SettingsError(f"{label} must be on or off.")
            return value
        if setting.type is SettingType.INT:
            return self._check_number(setting, label, value)
        if not isinstance(value, str):
            raise SettingsError(f"{label} must be text.")
        if setting.type is SettingType.SELECT:
            if value not in [choice for choice, _ in setting.choices]:
                raise SettingsError(f"{label} has no such choice.")
            return value
        if setting.type in (SettingType.CHANNEL, SettingType.ROLE):
            return self._check_id(setting, label, value)

        value = " ".join(value.split()) if setting.type is SettingType.STRING else value.replace("\r\n", "\n")
        if len(value) > MAX_LENGTH:
            raise SettingsError(f"{label} can have at most {MAX_LENGTH} characters.")
        try:
            value.encode()
        except UnicodeEncodeError:
            raise SettingsError(f"{label} contains characters that cannot be saved.") from None
        return value

    @staticmethod
    def _check_number(setting, label: str, value) -> int:
        low = -(2**63) if setting.min is None else setting.min
        high = 2**63 - 1 if setting.max is None else setting.max
        # bool is a kind of int in Python.
        if type(value) is not int or not low <= value <= high:
            limits = "" if setting.min is None or setting.max is None else f" from {setting.min} to {setting.max}"
            raise SettingsError(f"{label} must be a whole number{limits}.")
        return value

    def _check_id(self, setting, label: str, value: str) -> int:
        if value == "0":
            return 0
        guild = self._guild
        if guild is None:
            raise SettingsError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        for _, item in self._usable(guild, setting):
            if str(item.id) == value:
                return item.id
        raise SettingsError(f"{label}: that {setting.type.value} does not exist or cannot be used here.")
