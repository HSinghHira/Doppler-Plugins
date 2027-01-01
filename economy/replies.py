"""What the bot says about work and crime. Staff can add their own on the page."""

import random

from .money import plain

MAX_REPLIES = 50
MAX_LENGTH = 300

WORK = (
    "You walk nine dogs at once and only lose your dignity. They pay you {amount}.",
    "You fix a printer by looking at it sternly. The office collects {amount} for you.",
    "You translate a cat's meowing for its owner. That is worth {amount}.",
    "You deliver pizza through a thunderstorm. The tip alone is {amount}.",
    "You find the missing semicolon after four hours. Your boss pays you {amount}.",
    "You hold a sign at a crossing and wave at everybody. You earn {amount}.",
    "You paint a fence, and then the neighbour's fence by mistake. Both pay, {amount} in all.",
    "You test mattresses all day. Somebody has to, and it brings in {amount}.",
    "You sort a library by smell. Nobody knows why, but they pay {amount}.",
    "You teach a parrot some manners. It thanks you, and its owner gives you {amount}.",
    "You water plants that turn out to be plastic. You still get {amount}.",
    "You play the second tree from the left in a school play. The fee is {amount}.",
)
CRIME = (
    "You sell sand at the beach and nobody notices. You walk away with {amount}.",
    "You swap all the price tags in a toy shop. Somehow you come out {amount} ahead.",
    "You run a lemonade stand without a permit and make {amount}.",
    "You smuggle homemade snacks into the cinema and sell them for {amount}.",
    "You find the biscuits that grandma hid and resell them for {amount}.",
    "You win a staring contest by wearing glasses with painted eyes. The prize is {amount}.",
    "You rent out a parking space that is not yours. It brings in {amount}.",
    "You return library books that are ten years late, through the window. Somebody pays you {amount} for the show.",
)
CAUGHT = (
    "You hide behind a lamp post that is thinner than you. The fine is {amount}.",
    "Your getaway car is a shopping trolley with a broken wheel. You pay {amount}.",
    "You leave a business card at the scene. That costs you {amount}.",
    "The guard dog recognises you from yesterday's walk. You pay {amount}.",
    "You post a selfie too early. The fine is {amount}.",
    "You trip over your own disguise. That will be {amount}.",
    "You ask a police officer for directions to the escape route. They charge you {amount}.",
    "The loot is a box of left shoes, and you still pay {amount}.",
)
# For activities of your own that have no replies yet.
ANY_WIN = ("**{activity}** goes well. You earn {amount}.",)
ANY_LOSS = ("**{activity}** goes wrong. You lose {amount}.",)


def choose(activity: dict, won: bool) -> str:
    own = activity["wins" if won else "losses"]
    built_in = {("work", True): WORK, ("crime", True): CRIME, ("crime", False): CAUGHT}.get(
        (activity["key"], won), ANY_WIN if won else ANY_LOSS
    )
    texts = list(own)
    if not own or (activity["defaults"] and activity["key"]):
        texts += built_in
    return random.choice(texts)  # noqa: S311


def fill_in(text: str, amount: str, member, activity: str) -> str:
    """Members' names are strangers' text, so they go in last and lose their formatting."""
    for key, value in (("{amount}", amount), ("{activity}", activity), ("{name}", plain(member.display_name))):
        text = text.replace(key, value)
    return text[:1900]
