"""A deleted ticket's conversation as one HTML file. Nothing is kept by the plugin."""

import html
import io
import zipfile
from collections import Counter
from datetime import UTC, datetime

import discord

MAX_MESSAGES = 5000

_STYLE = (
    "body{margin:0 auto;max-width:860px;padding:24px;background:#1e1f22;color:#dbdee1;"
    "font:15px/1.5 system-ui,sans-serif}"
    "h1{color:#fff;font-size:22px}table{border-collapse:collapse;margin:0 0 24px}td{padding:4px 16px 4px 0;"
    "vertical-align:top}td:first-child,time{color:#a3a8b0}article{padding:10px 0;border-top:1px solid #3f4147}"
    "article p{margin:2px 0;white-space:pre-wrap;overflow-wrap:anywhere}b{color:#fff}"
    ".embed{margin:6px 0;padding:8px 12px;background:#2b2d31;border-left:4px solid #5865f2;border-radius:4px}"
)
_KINDS = {
    "opened": "Opened", "claimed": "Claimed", "closed": "Closed", "reopened": "Reopened",
    "member_added": "Member added", "member_removed": "Member removed",
}


async def read_messages(room) -> tuple[list, bool]:
    """The newest messages, oldest first, and whether there were more."""
    messages = [message async for message in room.history(limit=MAX_MESSAGES + 1)]
    return messages[:MAX_MESSAGES][::-1], len(messages) > MAX_MESSAGES


def participants(messages) -> list[tuple[str, int]]:
    names, counts = {}, Counter()
    for message in messages:
        names[message.author.id] = message.author.display_name
        counts[message.author.id] += 1
    return [(names[user_id], count) for user_id, count in counts.most_common()]


def _time(moment) -> str:
    return f"<time>{moment:%Y-%m-%d %H:%M} UTC</time>"


def _paragraph(text: str) -> str:
    return f"<p>{html.escape(text)}</p>" if text else ""


def _message(message) -> str:
    parts = [f"<b>{html.escape(message.author.display_name)}</b> {_time(message.created_at)}"]
    # Shows names instead of ids for mentions.
    parts.append(_paragraph(message.clean_content))
    for embed in message.embeds:
        fields = "".join(_paragraph(f"{field.name}: {field.value}") for field in embed.fields)
        parts.append(f'<div class="embed">{_paragraph(embed.title or "")}{_paragraph(embed.description or "")}'
                     f"{fields}</div>")
    parts += [_paragraph(f"📎 {file.filename} ({file.size} bytes)") for file in message.attachments]
    parts += [_paragraph(f"Sticker: {sticker.name}") for sticker in message.stickers]
    return f"<article>{''.join(parts)}</article>"


def render(ticket: dict, events: list[dict], messages: list, shortened: bool) -> str:
    title = html.escape(f"Ticket {ticket['id']}: {ticket['subject']}")
    rows = [("Type", ticket["category_label"]), ("Opened by", f"{ticket['opener_name']} ({ticket['opener_id']})")]
    for event in events:
        moment = datetime.fromtimestamp(event["at"], UTC)
        detail = f": {event['detail']}" if event["detail"] else ""
        kind = _KINDS.get(event["kind"], event["kind"])
        rows.append((kind, f"{event['actor_name']}, {moment:%Y-%m-%d %H:%M} UTC{detail}"))
    rows += [("Messages", f"{name}: {count}") for name, count in participants(messages)]
    table = "".join(f"<tr><td>{html.escape(name)}</td><td>{html.escape(value)}</td></tr>" for name, value in rows)
    note = _paragraph(f"Only the newest {MAX_MESSAGES} messages are included.") if shortened else ""
    return (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{title}</title>'
        # Opened from disk, so nothing a member wrote may run or load.
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        f"<style>{_STYLE}</style></head><body><h1>{title}</h1><table>{table}</table>{note}"
        f"{''.join(map(_message, messages))}</body></html>"
    )


def as_file(ticket: dict, page: str, limit: int) -> discord.File | None:
    """The page, zipped when it is too large for the server, or None when even that is."""
    name, data = f"ticket-{ticket['id']:04d}.html", page.encode("utf-8", "replace")
    if len(data) > limit:
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(name, data)
        name, data = f"{name.removesuffix('.html')}.zip", packed.getvalue()
        if len(data) > limit:
            return None
    return discord.File(io.BytesIO(data), filename=name)
