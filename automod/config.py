"""The settings as the plugin uses them, with every value brought back into range."""

import json
from dataclasses import dataclass, field

from .errors import ModerationError

MAX_RECENT = 50  # Messages remembered per member. Also the highest spam limit.
MAX_TIMEOUT_MINUTES = 28 * 24 * 60  # Discord's own limit.
MAX_CHANNELS = 100
MAX_ROLES = 25
ACTIONS = ("both", "delete", "warn")


@dataclass(frozen=True)
class Rule:
    """One filter. `keys` are the settings that belong to it on the page."""

    id: str
    name: str
    description: str
    keys: tuple[str, ...]


RULES = (
    Rule("words", "Banned words", "Words and phrases that members may not write.", ("banned_words",)),
    Rule("invites", "Invite links", "Invites to other servers.", ("block_invites", "allowed_invites")),
    Rule("links", "Links", "Addresses of websites.", ("block_links", "allowed_links")),
    Rule("spam", "Spam", "Many messages in a short time, also across channels.", ("spam_messages", "spam_seconds")),
    Rule("repeat", "Repeated messages", "The same text or file again and again.", ("repeat_limit",)),
    Rule("mentions", "Mentions", "Messages that notify many people.", ("mention_limit",)),
    Rule("caps", "Capital letters", "Messages that SHOUT.", ("caps_percent",)),
    Rule("emojis", "Emojis", "Messages full of emojis.", ("emoji_limit",)),
    Rule("spoilers", "Spoilers", "Messages with many hidden parts.", ("spoiler_limit",)),
    Rule("zalgo", "Distorted text", "Letters buried under stacked accents, also called zalgo.", ("block_zalgo",)),
)
EVERYWHERE = ("exempt_role_id", "notify")  # On the page, these are with the filters too.
LISTS = {"ignored_channels": MAX_CHANNELS, "immune_roles": MAX_ROLES, "unlogged_channels": MAX_CHANNELS}


@dataclass(frozen=True)
class RuleOptions:
    action: str = "both"
    channels: frozenset[int] = frozenset()
    roles: frozenset[int] = frozenset()


@dataclass(frozen=True)
class Step:
    """What repeat offenders get: after `count` warnings within `window` seconds."""

    action: str
    count: int
    window: int
    seconds: int | None = None


@dataclass(frozen=True)
class Config:
    log_channel_id: int
    exempt_role_id: int
    words: str
    block_invites: bool
    allowed_invites: str
    block_links: bool
    allowed_links: str
    spam_messages: int
    spam_seconds: int
    repeat_limit: int
    mention_limit: int
    caps_percent: int
    emoji_limit: int
    spoiler_limit: int
    block_zalgo: bool
    notify: bool
    dm_member: bool
    steps: tuple[Step, ...]  # The hardest first.
    log_messages: bool
    message_log_channel_id: int
    message_days: int
    history_days: int
    ignored: frozenset[int]
    immune: frozenset[int]
    unlogged: frozenset[int]
    rules: dict[str, RuleOptions] = field(default_factory=dict)

    def rule(self, rule_id: str) -> RuleOptions:
        return self.rules.get(rule_id) or RuleOptions()


def clamp(value: int, low: int, high: int) -> int:
    return min(max(value, low), high)


def limit(value: int, low: int, high: int) -> int:
    """Bring a limit back into range. 0 and below turn it off."""
    return 0 if value <= 0 else clamp(value, low, high)


def _load(value: str, kind: type):
    try:
        loaded = json.loads(value)
    except (TypeError, ValueError):
        return kind()
    return loaded if isinstance(loaded, kind) else kind()


def ids(value) -> frozenset[int]:
    """The usable IDs in a list."""
    if not isinstance(value, list):
        return frozenset()
    return frozenset(item for item in value if type(item) is int and 0 < item < 2**63)


def read_ids(value: str) -> frozenset[int]:
    return ids(_load(value, list))


def read_rules(value: str) -> dict[str, RuleOptions]:
    stored = _load(value, dict)
    found = {}
    for rule in RULES:
        options = stored.get(rule.id)
        if isinstance(options, dict):
            action = options.get("action")
            found[rule.id] = RuleOptions(
                action if action in ACTIONS else "both", ids(options.get("channels")), ids(options.get("roles"))
            )
    return found


def write_ids(values) -> str:
    return json.dumps(sorted(values))


def write_rules(rules: dict[str, RuleOptions]) -> str:
    return json.dumps({
        rule_id: {"action": options.action, "channels": sorted(options.channels), "roles": sorted(options.roles)}
        for rule_id, options in rules.items()
    })


async def read(settings) -> Config:
    values = await settings.all()
    days = 86400
    window = clamp(values["count_days"], 1, 365) * days
    ban_days = limit(values["ban_days"], 1, 365)
    return Config(
        log_channel_id=values["log_channel_id"],
        exempt_role_id=values["exempt_role_id"],
        words=values["banned_words"],
        block_invites=values["block_invites"],
        allowed_invites=values["allowed_invites"],
        block_links=values["block_links"],
        allowed_links=values["allowed_links"],
        spam_messages=limit(values["spam_messages"], 3, MAX_RECENT),
        spam_seconds=clamp(values["spam_seconds"], 1, 60),
        repeat_limit=limit(values["repeat_limit"], 2, 20),
        mention_limit=limit(values["mention_limit"], 1, 50),
        caps_percent=limit(values["caps_percent"], 50, 100),
        emoji_limit=limit(values["emoji_limit"], 1, 100),
        spoiler_limit=limit(values["spoiler_limit"], 1, 50),
        block_zalgo=values["block_zalgo"],
        notify=values["notify"],
        dm_member=values["dm_member"],
        steps=(
            Step("ban", limit(values["ban_after"], 1, 50), window, ban_days * days or None),
            Step("kick", limit(values["kick_after"], 1, 50), window),
            Step(
                "mute", limit(values["timeout_after"], 1, 20), clamp(values["timeout_hours"], 1, 720) * 3600,
                clamp(values["timeout_minutes"], 1, MAX_TIMEOUT_MINUTES) * 60,
            ),
        ),
        log_messages=values["log_messages"],
        message_log_channel_id=values["message_log_channel_id"] or values["log_channel_id"],
        message_days=clamp(values["message_days"], 1, 30),
        history_days=limit(values["history_days"], 1, 3650),
        ignored=read_ids(values["ignored_channels"]),
        immune=read_ids(values["immune_roles"]),
        unlogged=read_ids(values["unlogged_channels"]),
        rules=read_rules(values["rules"]),
    )


# ------------------------------------------------------------------ from the page


def _check_ids(value, known: set[int], most: int, what: str) -> frozenset[int]:
    """IDs that the page sent as text. `known` has what exists, and what was saved before."""
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ModerationError(f"{what} must be a list of IDs.")
    if len(set(value)) > most:
        raise ModerationError(f"{what}: there can be at most {most}.")
    names = {str(item): item for item in known}
    if any(item not in names for item in value):
        raise ModerationError(f"{what}: one of them no longer exists. Refresh the page.")
    return frozenset(names[item] for item in value)


def check_lists(sent, config: Config, channels: set[int], roles: set[int]) -> dict[str, str]:
    """The values to store for the lists in a request, by setting."""
    if not isinstance(sent, dict) or not sent.keys() <= LISTS.keys():
        raise ModerationError("That list does not exist.")
    saved = {
        "ignored_channels": config.ignored, "immune_roles": config.immune, "unlogged_channels": config.unlogged,
    }
    return {
        key: write_ids(_check_ids(
            value, (roles if key == "immune_roles" else channels) | saved[key], LISTS[key],
            "The roles" if key == "immune_roles" else "The channels",
        ))
        for key, value in sent.items()
    }


def check_rules(sent, config: Config, channels: set[int], roles: set[int]) -> str:
    """The value to store for the filters in a request. Filters that are not mentioned stay as they are."""
    if not isinstance(sent, dict) or not sent.keys() <= {rule.id for rule in RULES}:
        raise ModerationError("That filter does not exist.")
    rules = dict(config.rules)
    for rule_id, options in sent.items():
        if not isinstance(options, dict) or options.get("action") not in ACTIONS:
            raise ModerationError("Choose what the filter does.")
        before = config.rule(rule_id)
        rules[rule_id] = RuleOptions(
            options["action"],
            _check_ids(options.get("channels"), channels | before.channels, MAX_CHANNELS, "The channels"),
            _check_ids(options.get("roles"), roles | before.roles, MAX_ROLES, "The roles"),
        )
    return write_rules(rules)
