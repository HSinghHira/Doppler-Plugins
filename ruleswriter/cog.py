"""Slash commands, and noticing when a message with rules is deleted."""

from dataclasses import replace

import discord
from discord import app_commands
from discord.ext import commands

from .library import examples
from .rules import (
    MAX_FOOTER,
    MAX_INTRO,
    MAX_RULE_TEXT,
    MAX_RULE_TITLE,
    MAX_RULES,
    MAX_TITLE,
    RulesError,
    RuleSet,
    build_embeds,
    clean_colour,
    clean_line,
    clean_rule,
    clean_text,
    clean_title,
)
from .service import NO_MENTIONS, RulesWriterService

EXAMPLES = [app_commands.Choice(name=name, value=key) for key, (name, _) in examples().items()]
LOOKS = [
    app_commands.Choice(name="Classic: bold names", value="classic"),
    app_commands.Choice(name="Headlines: large names", value="headlines"),
    app_commands.Choice(name="Quotes: a bar beside each text", value="quotes"),
    app_commands.Choice(name="Cards: one for each rule", value="cards"),
]
NUMBERINGS = [
    app_commands.Choice(name="1. 2. 3.", value="number"),
    app_commands.Choice(name="1️⃣ 2️⃣ 3️⃣", value="keycap"),
    app_commands.Choice(name="§1 §2 §3", value="paragraph"),
    app_commands.Choice(name="I. II. III.", value="roman"),
    app_commands.Choice(name="• • •", value="bullet"),
    app_commands.Choice(name="The emoji of each rule", value="icon"),
    app_commands.Choice(name="Nothing", value="none"),
]
Number = app_commands.Range[int, 1, MAX_RULES]


def typed(value: str) -> str:
    """Commands have one line, so \\n stands for a new one and a single - for nothing."""
    return "" if value.strip() == "-" else value.replace("\\n", "\n")


async def reply(interaction: discord.Interaction, text: str, **options):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(text[:2000], ephemeral=True, allowed_mentions=NO_MENTIONS, **options)
    except discord.NotFound:
        pass  # The interaction expired, so there is nobody left to tell.


class RulesWriterCog(commands.Cog):
    rules = app_commands.Group(
        name="rules", description="Write and post the server's rules", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: RulesWriterService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            needed = ", ".join(name.replace("_", " ").title() for name in original.missing_permissions)
            text = f"❌ You need this permission to do that: {needed.replace('Guild', 'Server')}."
        elif isinstance(original, RulesError):
            text = f"❌ {original.message}"
        else:
            self.service.log.error("A Rules Writer command failed.", exc_info=original)
            text = "❌ Something went wrong. The details are in the bot's log."
        await reply(interaction, text)

    async def _show(self, interaction: discord.Interaction, text: str, rules: RuleSet):
        """Answer with a preview, which only the person who asked can see."""
        try:
            await reply(interaction, text, embeds=build_embeds(rules), files=await self.service.files(rules))
        except discord.HTTPException:
            await reply(interaction, f"{text}\n⚠️ Discord could not show the preview.")

    async def _change(self, interaction: discord.Interaction, title: str, done: str, changes):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self._show(interaction, *await self.service.change(title, done, changes))

    async def _titles(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        try:
            return [app_commands.Choice(name=title, value=title) for title in await self.service.titles(current)]
        except RulesError:
            return []  # The plugin is restarting.

    async def _rules(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        try:
            found = await self.service.suggestions(current)
        except RulesError:
            return []
        return [app_commands.Choice(name=name, value=value) for name, value in found]

    # ---------------------------------------------------------------- quoting

    @app_commands.command(name="rule", description="Remind members of one rule")
    @app_commands.describe(rule="The rule, or its number", member="Somebody to notify")
    @app_commands.autocomplete(rule=_rules)
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.checks.has_permissions(manage_messages=True)
    async def quote(self, interaction: discord.Interaction, rule: str, member: discord.Member | None = None):
        embed = await self.service.quote(rule)
        await interaction.response.send_message(
            f"{member.mention}, please keep this rule in mind:" if member else None, embed=embed,
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member] if member else False),
        )

    # ---------------------------------------------------------------- writing

    @rules.command(name="create", description="Start a set of rules. Members see it once you post it")
    @app_commands.describe(title="Shown at the top, and used to pick the rules in other commands",
                           example="Ready-made rules to start from")
    @app_commands.choices(example=EXAMPLES)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def create(
        self, interaction: discord.Interaction, title: app_commands.Range[str, 1, MAX_TITLE],
        example: str = "community",
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self._show(interaction, *await self.service.create(clean_title(title), example))

    @rules.command(name="add", description="Add a rule. Posted rules are updated right away")
    @app_commands.describe(rules="Where to add it", name="A few words, such as: Be respectful",
                           text="What it means. Type \\n for a new line", emoji="Shown if the rules use emojis",
                           position="Its number. At the end by default")
    @app_commands.autocomplete(rules=_titles)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def add(
        self, interaction: discord.Interaction, rules: str, name: app_commands.Range[str, 1, MAX_RULE_TITLE],
        text: app_commands.Range[str, 1, MAX_RULE_TEXT] = "", emoji: str = "", position: Number | None = None,
    ):
        rule = clean_rule(typed(name), typed(text), typed(emoji), self.service.bot)
        await self._change(
            interaction, rules, "The rule is added.", lambda found: self.service.insert(found, rule, position)
        )

    @rules.command(name="edit", description="Change a rule, or move it to another place")
    @app_commands.describe(rules="Which rules", number="The number of the rule", name="A new name. - removes it",
                           text="A new text. Type \\n for a new line, or - to remove it",
                           emoji="A new emoji. - removes it", position="Its new number")
    @app_commands.autocomplete(rules=_titles)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def edit(
        self, interaction: discord.Interaction, rules: str, number: Number,
        name: app_commands.Range[str, 1, MAX_RULE_TITLE] | None = None,
        text: app_commands.Range[str, 1, MAX_RULE_TEXT] | None = None,
        emoji: str | None = None, position: Number | None = None,
    ):
        if name is text is emoji is position is None:
            raise RulesError("Choose at least one thing to change.")

        def changes(found: RuleSet) -> RuleSet:
            old = self.service.rule(found, number)
            rule = clean_rule(*(
                before if new is None else typed(new)
                for new, before in ((name, old.title), (text, old.text), (emoji, old.emoji))
            ), self.service.bot)
            rest = replace(found, rules=(*found.rules[:number - 1], *found.rules[number:]))
            return self.service.insert(rest, rule, position or number)

        await self._change(interaction, rules, "The rule is changed.", changes)

    @rules.command(name="remove", description="Remove a rule. The ones below it move up")
    @app_commands.describe(rules="Which rules", number="The number of the rule")
    @app_commands.autocomplete(rules=_titles)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def remove(self, interaction: discord.Interaction, rules: str, number: Number):
        def changes(found: RuleSet) -> RuleSet:
            self.service.rule(found, number)
            return replace(found, rules=(*found.rules[:number - 1], *found.rules[number:]))

        await self._change(interaction, rules, "The rule is removed.", changes)

    @rules.command(name="design", description="Change the look and the texts around the rules")
    @app_commands.describe(rules="Which rules", look="How the rules are laid out", numbering="What is in front of them",
                           colour="Such as #5865F2", title="A new title",
                           intro="Text above the rules. Type \\n for a new line, or - to remove it",
                           footer="Small text below the rules. - removes it")
    @app_commands.choices(look=LOOKS, numbering=NUMBERINGS)
    @app_commands.autocomplete(rules=_titles)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def design(
        self, interaction: discord.Interaction, rules: str, look: str | None = None, numbering: str | None = None,
        colour: str | None = None, title: app_commands.Range[str, 1, MAX_TITLE] | None = None,
        intro: app_commands.Range[str, 1, MAX_INTRO] | None = None,
        footer: app_commands.Range[str, 1, MAX_FOOTER] | None = None,
    ):
        wanted = {
            "look": look, "numbering": numbering,
            "colour": None if colour is None else clean_colour(colour),
            "title": None if title is None else clean_title(title),
            "intro": None if intro is None else clean_text(typed(intro), "The introduction", MAX_INTRO),
            "footer": None if footer is None else clean_line(typed(footer), "The footer", MAX_FOOTER),
        }
        wanted = {key: value for key, value in wanted.items() if value is not None}
        if not wanted:
            raise RulesError("Choose at least one thing to change.")
        await self._change(interaction, rules, "The design is changed.", lambda found: replace(found, **wanted))

    # ---------------------------------------------------------------- posting

    @rules.command(name="post", description="Post rules in this channel, and remove them from where they were before")
    @app_commands.describe(rules="Which rules")
    @app_commands.autocomplete(rules=_titles)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def post(self, interaction: discord.Interaction, rules: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.post(rules, interaction.channel))

    @rules.command(name="delete", description="Delete a set of rules and its message")
    @app_commands.describe(rules="Which rules", confirm="Set to True to go ahead")
    @app_commands.autocomplete(rules=_titles)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def delete(self, interaction: discord.Interaction, rules: str, confirm: bool = False):
        await interaction.response.defer(ephemeral=True, thinking=True)
        found = await self.service.find(rules)
        if not confirm:
            await reply(interaction, f"This deletes **{found.title}** with all its rules, and its message. To go "
                                     "ahead, run the command again with `confirm` set to True.")
            return
        warning = await self.service.delete(found.id)
        await reply(interaction, f"⚠️ {warning}" if warning else f"✅ Deleted **{found.title}**.")

    @rules.command(name="list", description="Show all sets of rules and where they are posted")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def list_rules(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.overview())

    # ----------------------------------------------------------------- events

    async def _deleted(self, message_ids):
        try:
            await self.service.messages_deleted(message_ids)
        except RulesError:
            pass  # Restarting. The next save notices that the message is gone.

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self._deleted([payload.message_id])

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self._deleted(payload.message_ids)
