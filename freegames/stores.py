"""The stores, and how to recognise them in the text of a giveaway."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Shop:
    name: str
    words: tuple[str, ...]   # How giveaways name it, in lower case without punctuation.


# In the order of the daily message.
STORES = {
    "epic": Shop("Epic Games Store", ("epic games", "epic")),
    "steam": Shop("Steam", ("steam",)),
    "gog": Shop("GOG", ("gog",)),
    "ubisoft": Shop("Ubisoft Connect", ("ubisoft", "uplay")),
    "ea": Shop("EA app", ("origin", "ea", "ea app")),
    "battlenet": Shop("Battle.net", ("battlenet", "blizzard")),
    "itchio": Shop("itch.io", ("itchio",)),
    "indiegala": Shop("IndieGala", ("indiegala",)),
    "playstation": Shop("PlayStation", ("playstation", "ps4", "ps5", "psn")),
    "xbox": Shop("Xbox and Microsoft Store", ("xbox", "microsoft", "microsoft store", "windows store")),
    "switch": Shop("Nintendo Switch", ("nintendo", "switch")),
    "android": Shop("Google Play", ("android", "google play")),
    "ios": Shop("App Store", ("ios", "app store")),
    "other": Shop("Other stores", ()),
}


def recognise(text: str) -> list[str]:
    """The stores that a text such as "PC, Epic Games Store" names."""
    text = f" {re.sub(r'[^a-z0-9 ]', '', re.sub(r'[,/&|+-]', ' ', text.lower()))} "
    return [store for store, shop in STORES.items()
            if any(re.search(rf" {re.escape(word)}(?= |\d)", text) for word in shop.words)]
