"""Reading RSS and Atom, which podcasts and YouTube use too."""

import hashlib
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from .errors import SourceError

MAX_ITEMS = 50
MAX_ID = 200
MAX_TEXT = 300
NAMESPACES = {
    "http://www.w3.org/2005/Atom": "",
    "http://purl.org/rss/1.0/": "",
    "http://www.itunes.com/dtds/podcast-1.0.dtd": "itunes:",
    "http://search.yahoo.com/mrss/": "media:",
    "http://purl.org/dc/elements/1.1/": "dc:",
    "http://purl.org/rss/1.0/modules/content/": "content:",
    "http://www.youtube.com/xml/schemas/2015": "yt:",
}


@dataclass(frozen=True)
class Item:
    id: str
    title: str
    url: str
    published: int | None = None
    text: str = ""
    image: str = ""
    game: str = ""
    extra: bool = False  # A Short or a repost, which an alert can leave out.


@dataclass(frozen=True)
class Feed:
    title: str
    url: str
    image: str
    items: list[Item] = field(default_factory=list)


class _Text(HTMLParser):
    BREAKS = {"p", "br", "div", "li", "h1", "h2", "h3", "h4", "tr"}

    def __init__(self):
        super().__init__()
        self.parts, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        self.hidden += tag in ("script", "style")
        if tag in self.BREAKS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def shorten(text: str, highest: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= highest else text[: highest - 1].rstrip() + "…"


def strip_html(text: str, highest: int = MAX_TEXT) -> str:
    parser = _Text()
    parser.feed(text[:20_000])
    parser.close()
    return shorten("".join(parser.parts), highest)


def web_url(url: str | None, base: str = "") -> str:
    """The address if it is a usable web address, otherwise nothing."""
    url = (url or "").strip()
    if not url:
        return ""
    try:
        url = urljoin(base, url)
        parts = urlsplit(url)
        usable = parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return ""
    return url if usable and len(url) <= 1500 and not re.search(r"[\s<>\x00-\x1f]", url) else ""


def timestamp(text: str | None) -> int | None:
    text = (text or "").strip()
    if not text:
        return None
    for read in (datetime.fromisoformat, parsedate_to_datetime):
        try:
            moment = read(text)
            return int((moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp())
        except (ValueError, TypeError, OverflowError, IndexError):
            continue
    return None


def _name(element) -> str:
    if not isinstance(element.tag, str):
        return ""
    if not element.tag.startswith("{"):
        return element.tag
    namespace, _, name = element.tag[1:].partition("}")
    return NAMESPACES.get(namespace, "other:") + name


def _all(element, *names) -> list:
    return [child for name in names for child in element if _name(child) == name]


def _text(element, *names) -> str:
    """The first of these that says something."""
    return next((text for child in _all(element, *names) if (text := "".join(child.itertext()).strip())), "")


def _link(element, base: str) -> str:
    for child in _all(element, "link"):
        if child.get("href") and child.get("rel", "alternate") != "alternate":
            continue
        if url := web_url(child.get("href") or child.text, base):
            return url
    return ""


def _image(element, base: str) -> str:
    for group in (element, *_all(element, "media:group")):
        for child in _all(group, "media:thumbnail", "media:content", "itunes:image", "enclosure"):
            kind = child.get("type") or child.get("medium") or ""
            if _name(child) in ("media:content", "enclosure") and not kind.startswith("image"):
                continue
            if url := web_url(child.get("url") or child.get("href"), base):
                return url
    return ""


def _item(element, base: str) -> Item | None:
    title = strip_html(_text(element, "title", "media:title"), 256)
    text = strip_html(_text(element, "description", "summary", "itunes:summary", "content:encoded", "content"))
    url = _link(element, base)
    identity = _text(element, "guid", "id") or url
    if not url:
        guid = next(iter(_all(element, "guid")), None)
        files = [child.get("url") for child in _all(element, "enclosure")]
        if guid is not None and guid.get("isPermaLink") != "false":
            files.insert(0, guid.text)
        url = next((found for file in files if (found := web_url(file))), "")
    identity = identity or url or title
    if not identity:
        return None
    if len(identity) > MAX_ID:
        identity = hashlib.sha256(identity.encode("utf-8", "replace")).hexdigest()
    published = timestamp(_text(element, "pubDate", "published", "dc:date", "updated"))
    return Item(identity, title or text or "New post", url, published, text, _image(element, base))


def newest_first(items: list[Item]) -> list[Item]:
    """Most feeds already are. Some podcasts list their first episode first."""
    if all(item.published is not None for item in items):
        items = sorted(items, key=lambda item: item.published, reverse=True)
    return items[:MAX_ITEMS]


def parse(data: bytes, base: str) -> Feed:
    # Feeds have no use for entities of their own, but attacks on parsers do.
    if b"<!ENTITY" in data:
        raise SourceError("That feed cannot be read.", "missing")
    try:
        root = ElementTree.fromstring(data.lstrip())  # noqa: S314 (entities are refused above)
    except (ElementTree.ParseError, ValueError, LookupError):
        raise SourceError("There is no RSS or Atom feed at that address.", "missing") from None
    kind = _name(root).lower()
    if kind == "feed":
        channel, entries = root, _all(root, "entry")
    elif kind.endswith("rss") or kind.endswith("rdf"):
        channel = next(iter(_all(root, "channel")), root)
        entries = _all(channel, "item") or _all(root, "item")
    else:
        raise SourceError("There is no RSS or Atom feed at that address.", "missing")
    unique = {}
    for item in filter(None, (_item(entry, base) for entry in entries)):
        unique.setdefault(item.id, item)
    image = _image(channel, base) or web_url(_text(channel, "logo", "icon"), base)
    for picture in _all(channel, "image"):
        image = image or web_url(_text(picture, "url"), base)
    title = strip_html(_text(channel, "title"), 100) or urlsplit(base).hostname or "Feed"
    return Feed(title, _link(channel, base) or base, image, newest_first(list(unique.values())))


def with_picture(items: list[Item], image: str) -> list[Item]:
    """Give episodes without a picture of their own the one of the show."""
    return [item if item.image else replace(item, image=image) for item in items]


class _Discovery(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and "alternate" in (attrs.get("rel") or "").lower().split() and re.search(
            r"application/(rss|atom)\+xml", (attrs.get("type") or "").lower()
        ):
            self.found.append(attrs.get("href"))


def discover(page: bytes, base: str) -> str:
    """The feed that a normal web page says it has, if any."""
    parser = _Discovery()
    parser.feed(page[:2_000_000].decode("utf-8", "replace"))
    return next((url for href in parser.found if (url := web_url(href, base))), "")
