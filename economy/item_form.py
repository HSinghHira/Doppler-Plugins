"""Checking an item that staff made, and saying what it does."""

from .access import MAX_COINS
from .errors import ShopError
from .money import Currency, count

MAX_EFFECTS = 10
MAX_NUMBER = 100_000
TEXTS = {"name": 50, "icon": 64, "description": 300, "reply": 500}
NUMBERS = {
    "price": (1, MAX_COINS), "sell_price": (0, MAX_COINS), "stock": (-1, MAX_NUMBER), "most": (0, MAX_NUMBER),
    "use_wait": (0, 43_200),
}
# What an item can do when it is used, and the numbers each effect needs.
EFFECTS = {
    "role": {"days": (0, 365)},
    "take_role": {},
    "coins": {"low": (0, MAX_COINS), "high": (1, MAX_COINS)},
    "item": {"item_id": (1, 2**53), "number": (1, 100)},
    "boost": {"percent": (110, 1000), "hours": (1, 720)},
    "shield": {"hours": (1, 720)},
    "request": {},
}
WITH_ROLE = ("role", "take_role")


def number(raw: dict, key: str, low: int, high: int) -> int:
    value = raw.get(key)
    if type(value) is not int or not low <= value <= high:  # bool is a kind of int in Python.
        raise ShopError(f"The {key.replace('_', ' ')} must be a whole number from {low:,} to {high:,}.")
    return value


def text(raw: dict, key: str, most: int) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        raise ShopError(f"The {key} must be text.")
    value = " ".join(value.split()) if key != "reply" else value.replace("\r\n", "\n").strip()
    if len(value) > most:
        raise ShopError(f"The {key} can have at most {most} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise ShopError(f"The {key} contains characters that cannot be saved.") from None
    return value


def role_id(value) -> int:
    """IDs come as text, because they are too large for JavaScript's numbers."""
    if not isinstance(value, str) or not (value.isascii() and value.isdecimal()) or len(value) > 20 \
            or int(value) >= 2**63:
        raise ShopError("That is not a valid role.")
    return int(value)


def check(raw: dict, guild, config, goods: dict[int, dict]) -> dict:
    good = {key: text(raw, key, most) for key, most in TEXTS.items()}
    if not good["name"]:
        raise ShopError("The item needs a name.")
    good |= {key: number(raw, key, *limits) for key, limits in NUMBERS.items()}
    for key in ("listed", "instant", "tradable", "reusable"):
        if not isinstance(raw.get(key), bool):
            raise ShopError(f"'{key}' must be on or off.")
        good[key] = raw[key]
    if good["sell_price"] > good["price"]:
        raise ShopError("Selling it back cannot bring in more than it costs, or members could make coins for free.")
    need = good["need_role_id"] = role_id(raw.get("need_role_id", "0"))
    if need and guild.get_role(need) is None:
        raise ShopError("The role that members need does not exist.")
    effects = raw.get("effects")
    if not isinstance(effects, list) or len(effects) > MAX_EFFECTS:
        raise ShopError(f"An item can have up to {MAX_EFFECTS} effects.")
    good["effects"] = [_effect(effect, guild, config, goods) for effect in effects]
    for kind in ("boost", "shield"):
        if sum(effect["kind"] == kind for effect in good["effects"]) > 1:
            raise ShopError(f"An item can only have one {kind}.")
    if good["instant"] and not (good["effects"] or good["reply"]):
        raise ShopError("An item that is used right away needs an effect or a reply.")
    return good


def _effect(raw, guild, config, goods: dict[int, dict]) -> dict:
    kind = raw.get("kind") if isinstance(raw, dict) else None
    if not isinstance(kind, str) or kind not in EFFECTS:
        raise ShopError("There is no such effect.")
    effect = {"kind": kind, "chance": number(raw, "chance", 1, 100)}
    effect |= {key: number(raw, key, *limits) for key, limits in EFFECTS[kind].items()}
    if kind in WITH_ROLE:
        effect["role_id"] = role_id(raw.get("role_id"))
        role = guild.get_role(effect["role_id"])
        if problem := config.unfit(role):
            raise ShopError(problem)
    if kind == "coins" and effect["low"] > effect["high"]:
        raise ShopError("The lowest number of coins cannot be above the highest.")
    if kind == "item" and effect["item_id"] not in goods:
        raise ShopError("The item it contains does not exist.")
    return effect


def explain(effect: dict, goods: dict[int, dict], currency: Currency) -> str:
    """What an effect does, for members."""
    kind = effect["kind"]
    if kind == "role":
        said = f"gives you <@&{effect['role_id']}>" + (f" for {count(effect['days'], 'day')}" if effect["days"] else "")
    elif kind == "take_role":
        said = f"takes <@&{effect['role_id']}> away"
    elif kind == "coins":
        low, high = effect["low"], effect["high"]
        said = f"contains {currency.text(high)}" if low == high else f"contains {low:,} to {currency.text(high)}"
    elif kind == "item":
        good = goods.get(effect["item_id"])
        said = f"contains {effect['number']} × {good['name'] if good else 'something that is gone'}"
    elif kind == "boost":
        said = f"makes you earn {effect['percent']}% for {count(effect['hours'], 'hour')}"
    elif kind == "shield":
        said = f"protects you from robbery for {count(effect['hours'], 'hour')}"
    else:
        said = "tells staff, who take care of it"
    return said + (f" ({effect['chance']}% chance)" if effect["chance"] < 100 else "")
