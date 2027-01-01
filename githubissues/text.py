"""Turns what strangers write in Discord into text that is harmless on GitHub."""

import re

import discord

ZERO_WIDTH = "\u200b"
EMOJI = re.compile(r"<a?:(\w+):\d+>")
# In HTML, these stand for @, #, . and /, with which the rules below could be avoided.
ENTITY = re.compile(r"&(?=#|commat|num|period|sol)", re.IGNORECASE)
MENTION = re.compile(r"@(?=[A-Za-z0-9])")
ELSEWHERE = re.compile(r"(?<=[\w.-])#(?=\d)")
ADDRESS = re.compile(
    r"(?<![\w.-])(?:www\.)?github\.com/([\w.-]+/[\w.-]+)/(?=(?:issues|pull|discussions|commit)/)", re.IGNORECASE
)
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})", re.MULTILINE)


def one_line(text: str) -> str:
    return " ".join(EMOJI.sub(r":\1:", text).split())


def harmless(text: str, repository: str = "") -> str:
    """The same text, but it notifies nobody on GitHub and leaves no traces in other repositories.

    GitHub notifies whoever is named with an @, and links an issue back from every
    issue it mentions. An invisible character after the sign prevents both.
    """
    text = EMOJI.sub(r":\1:", text.replace("\r\n", "\n"))
    text = ENTITY.sub("&" + ZERO_WIDTH, text)
    text = MENTION.sub("@" + ZERO_WIDTH, text)
    text = ELSEWHERE.sub("#" + ZERO_WIDTH, text)
    text = text.replace("<!--", f"<{ZERO_WIDTH}!--")      # It would hide everything that follows.

    def redirect(match):
        own = match[1].lower() == repository.lower()
        return match[0] if own else f"redirect.github.com/{match[1]}/"   # Leads there without a link back.

    return ADDRESS.sub(redirect, text).strip()


def closed(text: str) -> str:
    """Close a code block that was left open, so that it does not swallow the next answer."""
    fence = ""
    for match in FENCE.finditer(text):
        if not fence:
            fence = match[1]
        elif match[1].startswith(fence):
            fence = ""
    return f"{text}\n{fence}" if fence else text


def body(answers: list[tuple[str, str]]) -> str:
    """Questions as headings. An answer without a question stands alone."""
    parts = []
    for question, answer in answers:
        answer = closed(answer.strip()) or "_No answer_"
        parts.append(f"### {question}\n\n{answer}" if question else answer)
    return "\n\n".join(parts)


def final(report: dict, repository: str) -> str:
    """What is sent to GitHub. The mark finds the issue again if GitHub's answer got lost."""
    credit = discord.utils.escape_markdown(one_line(report["credit"])).replace("<", "&lt;")
    foot = f"Reported on Discord by {harmless(credit)}" if credit else "Reported on Discord"
    if report["source"]:
        foot += f" · [message]({report['source']})"
    return f"{harmless(report['body'], repository)}\n\n---\n<sub>{foot}</sub>\n{mark(report)}"


def mark(report: dict) -> str:
    return f"<!-- doppler-report:{report['token']} -->"


def excerpt(text: str, most: int) -> str:
    text = text.strip()
    return text if len(text) <= most else text[:most - 1].rstrip() + "…"
