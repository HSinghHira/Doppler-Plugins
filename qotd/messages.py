"""What the bot posts in Discord."""

from datetime import timedelta

import discord

PREFIX = "qotd:"
NO_MENTIONS = discord.AllowedMentions.none()
COLOUR, WAITING, GOOD, BAD = 0x5865F2, 0xFBBF24, 0x3FB950, 0xF87171
TITLE = "Question of the Day"
THREAD = "#{number}: {question}"
MAX_POLL_HOURS = 768


def one_line(text: str) -> str:
    return " ".join(text.split())


def excerpt(text: str, most: int) -> str:
    text = text.strip()
    return text if len(text) <= most else text[:most - 1].rstrip() + "…"


def plain(text: str) -> str:
    """Written by strangers, so without formatting or links."""
    return discord.utils.escape_markdown(one_line(text), ignore_links=False)


def honest(text: str) -> str:
    """Keeps formatting, but a link cannot hide behind other words."""
    return text.replace("](", "]\u200b(")


def wording(question: dict) -> str:
    return (plain if question["origin"] == "member" else honest)(question["text"])


def thread_name(template: str, number: int, question: str) -> str:
    """Only these two words are filled in, whatever else is in braces."""
    name = template.replace("{number}", str(number)).replace("{question}", question)
    return excerpt(one_line(name), 100) or f"Question {number}"


def _view(*buttons: discord.ui.Button) -> discord.ui.View:
    """The buttons are answered by their custom_id, also after a restart."""
    view = discord.ui.View(timeout=None)
    for button in buttons:
        view.add_item(button)
    view.stop()     # Otherwise discord.py would listen as well.
    return view


def _button(action: str, number: int, label: str, emoji=None, style=discord.ButtonStyle.secondary):
    return discord.ui.Button(label=label, emoji=emoji, style=style, custom_id=f"{PREFIX}{action}:{number}")


def card(question: dict, number: int, *, title: str, hint: str, credit: bool) -> discord.Embed:
    """The question as everybody sees it."""
    text = f"## {wording(question)}"
    if hint:
        text += f"\n-# {hint}"
    embed = discord.Embed(title=title or TITLE, description=text, colour=COLOUR)
    if credit and question["origin"] == "member" and question["user_id"]:
        embed.add_field(name="Suggested by", value=f"<@{question['user_id']}>")
    embed.set_footer(text=" · ".join(filter(None, (f"Question #{number}", question["category"]))))
    return embed


def buttons(*, suggest: bool, streaks: bool) -> discord.ui.View | None:
    wanted = []
    if streaks:
        wanted.append(_button("streak", 0, "My streak", "🔥"))
    if suggest:
        wanted.append(_button("new", 0, "Suggest a question", "💡"))
    return _view(*wanted) if wanted else None


def poll(question: dict, hours: int) -> discord.Poll:
    found = discord.Poll(excerpt(question["text"], 300), timedelta(hours=max(1, min(hours, MAX_POLL_HOURS))))
    for answer in question["answers"]:
        found.add_answer(text=answer)
    return found


def review(question: dict, outcome: str = "", good: bool = False) -> tuple[discord.Embed, discord.ui.View | None]:
    """A member's question, for staff. `outcome` is what became of it."""
    embed = discord.Embed(title="A member suggests a question", description=f"## {plain(question['text'])}",
                          colour=(GOOD if good else BAD) if outcome else WAITING)
    if question["answers"]:
        embed.add_field(name="Answers to vote for", value="\n".join(f"- {plain(one)}" for one in question["answers"]),
                        inline=False)
    embed.add_field(name="From", value=f"<@{question['user_id']}>")
    if outcome:
        embed.add_field(name="State", value=excerpt(outcome, 1024), inline=False)
        return embed, None
    number, style = question["id"], discord.ButtonStyle
    return embed, _view(
        _button("approve", number, "Approve", style=style.success),
        _button("first", number, "Approve and ask next", style=style.primary),
        _button("edit", number, "Edit"), _button("deny", number, "Deny", style=style.danger))


def warning(text: str) -> discord.Embed:
    return discord.Embed(title="⚠️ Question of the Day", description=excerpt(text, 4000), colour=WAITING)


def milestone(user_id: int, streak: int) -> str:
    return f"🔥 <@{user_id}> has answered **{streak} questions in a row**!"
