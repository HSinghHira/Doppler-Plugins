"""Where free games are found. Epic and Steam are asked themselves; GamerPower lists the other stores.

Each reader takes a decoded answer and returns games, so that it can be tested
without the internet. Answers come from strangers: check every value.
"""

import html
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from urllib.parse import urlsplit

from .errors import SourceError
from .stores import recognise
from .web import Web

EPIC = "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
EPIC_PAGE = "https://store.epicgames.com/en-US/"
STEAM = "https://store.steampowered.com/search/results/"
STEAM_GAMES, STEAM_DLC = "998", "21"
GAMERPOWER = "https://www.gamerpower.com/api/giveaways"

# "Dungeons 3 (Epic Games) Giveaway", "Some Pack Steam Key Giveaway"
ENDING = re.compile(r"\s*(?:\(([^()]*)\))?\s*((?:steam\s+)?(?:dlc\s+)?(?:key\s+)?)giveaway\s*$", re.IGNORECASE)
STEAM_ROW = re.compile(
    r'<a\b[^>]*?href="https://store\.steampowered\.com/(app|sub|bundle)/(\d+).*?</a>', re.DOTALL
)


@dataclass(frozen=True)
class Game:
    store: str
    title: str
    url: str
    worth: str = ""            # Such as "$19.99". Empty when nobody says.
    ends: int | None = None
    image: str = ""
    extra: bool = False        # DLC or an in-game item, not a whole game.
    key: bool = False          # A code from another website, which can run out.
    where: str = ""            # The store's name, when it has no entry of its own.

    @property
    def id(self) -> str:
        name = "".join(letter for letter in self.title.casefold() if letter.isalnum())
        return f"{self.store}:{name or self.url}"[:200]

    @property
    def price(self) -> float:
        found = re.search(r"\d+(?:\.\d+)?", self.worth.replace(",", ""))
        return float(found[0]) if found else 0.0


def text(value, limit: int = 200) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def https(value, host: str | None = None) -> str:
    """The address if it is safe to put in a message, and on the expected website."""
    if not isinstance(value, str) or len(value) > 500 or not value.isascii() or not value.isprintable():
        return ""
    if re.search(r"[\s<>()\[\]\\\"]", value):
        return ""
    try:
        parts = urlsplit(value)
        found = parts.hostname
    except ValueError:
        return ""
    if parts.scheme != "https" or not found or (host and found != host and not found.endswith(f".{host}")):
        return ""
    return value


def money(value) -> str:
    value = text(value, 20)
    return value if re.search(r"[1-9]", value) else ""


def moment(value) -> int | None:
    """Seconds since 1970 of a date in UTC."""
    try:
        found = datetime.fromisoformat(value)
        return int((found if found.tzinfo else found.replace(tzinfo=UTC)).timestamp())
    except (TypeError, ValueError, OverflowError):
        return None


def records(value) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def part(value, *path) -> dict:
    """A nested object, or an empty one if anything on the way is missing."""
    for name in path:
        value = value.get(name) if isinstance(value, dict) else None
    return value if isinstance(value, dict) else {}


# -------------------------------------------------------------------- Epic


def read_epic(data, now: int) -> list[Game]:
    elements = part(data, "data", "Catalog", "searchStore").get("elements")
    if not isinstance(elements, list):
        raise SourceError("The answer from Epic Games has an unknown form.")
    games = []
    for item in records(elements):
        ends = _epic_end(item, now)
        title = text(item.get("title"))
        if ends is None or not title:
            continue
        images = {image.get("type"): https(image.get("url")) for image in records(item.get("keyImages"))
                  if isinstance(image.get("type"), str)}
        games.append(Game(
            "epic", title, _epic_link(item), money(part(item, "price", "totalPrice", "fmtPrice").get("originalPrice")),
            ends, next((images[kind] for kind in ("OfferImageWide", "DieselStoreFrontWide", "Thumbnail")
                        if images.get(kind)), ""),
            extra=item.get("offerType") in ("DLC", "ADD_ON", "CONSUMABLE", "VIRTUAL_CURRENCY"),
        ))
    return games


def _epic_end(item: dict, now: int) -> int | None:
    """When the running 100% discount ends. None if there is none, as for games that are only announced."""
    for group in records(part(item, "promotions").get("promotionalOffers")):
        for offer in records(group.get("promotionalOffers")):
            start, end = moment(offer.get("startDate")), moment(offer.get("endDate"))
            # What is left to pay, in percent.
            left = part(offer, "discountSetting").get("discountPercentage")
            if left == 0 and start is not None and end is not None and start <= now < end:
                return end
    return None


def _epic_link(item: dict) -> str:
    slugs = [
        mapping.get("pageSlug")
        for mapping in records(item.get("offerMappings")) + records(part(item, "catalogNs").get("mappings"))
    ]
    categories = [category.get("path") for category in records(item.get("categories"))]
    for slug in (*slugs, item.get("productSlug"), item.get("urlSlug") if not slugs else None):
        slug = slug.removesuffix("/home") if isinstance(slug, str) else ""
        if re.fullmatch(r"[A-Za-z0-9_-]{1,150}", slug):
            return f"{EPIC_PAGE}{'bundles' if 'bundles' in categories else 'p'}/{slug}"
    return f"{EPIC_PAGE}free-games"


# ------------------------------------------------------------------- Steam


def read_steam(data, extra: bool) -> list[Game]:
    page = data.get("results_html") if isinstance(data, dict) else None
    if not isinstance(page, str):
        raise SourceError("The answer from Steam has an unknown form.")
    games, rows = [], 0
    for found in STEAM_ROW.finditer(page):
        rows += 1
        row, kind, number = found[0], found[1], found[2]
        title = re.search(r'class="title"[^>]*>(.*?)</span>', row, re.DOTALL)
        # The search also returns games with a smaller discount that have a free part.
        if not title or not re.search(r'data-discount="100"|>\s*-100%\s*<', row):
            continue
        price = re.search(r'class="discount_original_price"[^>]*>(.*?)<', row, re.DOTALL)
        image = re.search(r'<img[^>]*?src="([^"]+)"', row)
        name = text(html.unescape(title[1]))
        if name:
            games.append(Game(
                "steam", name, f"https://store.steampowered.com/{kind}/{number}/",
                money(html.unescape(price[1])) if price else "",
                image=https(html.unescape(image[1]), "steamstatic.com") if image else "", extra=extra,
            ))
    if not rows and data.get("total_count"):
        raise SourceError("The answer from Steam has an unknown form.")
    return games


# -------------------------------------------------------------- GamerPower


def read_gamerpower(data, now: int) -> list[Game]:
    if not isinstance(data, list):
        raise SourceError("The answer from GamerPower has an unknown form.")
    games = []
    for item in records(data):
        full, kind = text(item.get("title")), text(item.get("type")).lower()
        url = https(item.get("open_giveaway_url"), "gamerpower.com") or https(item.get("gamerpower_url"),
                                                                              "gamerpower.com")
        ends = moment(item.get("end_date"))
        # "Early Access" stands for beta tests, which nobody can keep.
        if not full or not url or kind not in ("game", "dlc", "loot") or item.get("status", "Active") != "Active":
            continue
        if ends is not None and ends <= now:
            continue
        ending = ENDING.search(full)
        hint = text(ending[1]) if ending else ""
        title = full[:ending.start()] if ending and ending.start() else full
        # A title that names the store is more exact than the platforms: "(IndieGala)" has "PC, DRM-Free".
        found = recognise(hint)
        if not found:
            found = recognise(text(item.get("platforms"))) or ["other"]
            if hint and found != ["other"] and hint.lower() not in ("mobile", "pc"):
                title = f"{title} ({hint})"   # Part of the name, such as "(Remastered)".
        for store in found:
            games.append(Game(
                store, title, url, money(item.get("worth")), ends, https(item.get("image"), "gamerpower.com"),
                extra=kind != "game", key=bool(ending and re.search(r"\bkey\b", ending[2], re.IGNORECASE)),
                where=hint if store == "other" else "",
            ))
    return games


# --------------------------------------------------------------- together


async def ask_epic(web: Web, now: int) -> list[Game]:
    _, data = await web.json(EPIC, {"locale": "en-US", "country": "US", "allowCountries": "US"})
    return read_epic(data, now)


async def ask_steam(web: Web, now: int) -> list[Game]:
    games = []
    for category in (STEAM_GAMES, STEAM_DLC):
        _, data = await web.json(STEAM, {
            "query": "", "start": "0", "count": "50", "maxprice": "free", "specials": "1", "category1": category,
            "infinite": "1", "cc": "us", "l": "english",
        })
        games += read_steam(data, extra=category == STEAM_DLC)
    return games


async def ask_gamerpower(web: Web, now: int) -> list[Game]:
    status, data = await web.json(GAMERPOWER)
    # It answers 201 with a note instead of a list when there is nothing.
    return [] if status == 201 and isinstance(data, dict) else read_gamerpower(data, now)


# The stores' own answers come first, because they are the more exact ones.
SOURCES = {"Epic Games": ask_epic, "Steam": ask_steam, "GamerPower": ask_gamerpower}


def merge(games: list[Game]) -> list[Game]:
    """Each game once per store. What the first answer lacks is taken from the later ones."""
    found: dict[str, Game] = {}
    for game in games:
        known = found.get(game.id)
        found[game.id] = game if known is None else replace(
            known, worth=known.worth or game.worth, ends=known.ends or game.ends, image=known.image or game.image
        )
    return list(found.values())
