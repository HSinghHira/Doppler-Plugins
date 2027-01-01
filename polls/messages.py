"""What the bot posts, and what it answers privately."""

import discord

from .spec import answers, direct, most
from .store import ENDED, OPEN
from .when import REPEATS

# The cog answers buttons and menus by these IDs, so nothing has to be registered again after a restart.
# A poll's ID follows, and for VOTE, RANK and SAVE what was chosen.
PREFIX = "polls:"
VOTE, BALLOT, PICK, RANK, SAVE, CLEAR, MINE, WHO, ADD, NEW = (
    f"{PREFIX}{name}:" for name in ("vote", "ballot", "pick", "rank", "save", "clear", "mine", "who", "add", "new"))
NO_MENTIONS = discord.AllowedMentions.none()
MAX_CARD, MAX_REPLY = 4096, 1900
BAR = 10


def many(number: int, one: str, more: str | None = None) -> str:
    return f"{number:,} {one if number == 1 else more or one + 's'}"


def plain(text: str) -> str:
    return discord.utils.escape_markdown(text, ignore_links=False)


def short(text: str, longest: int) -> str:
    """Without formatting, and cut if it is too long."""
    return plain(text if len(text) <= longest else f"{text[:longest - 1]}…")


def fitted(make) -> str:
    """A private answer with names as long as Discord's limit allows. `make` takes the longest name."""
    for longest in (80, 40, 12):
        if len(text := make(longest)) <= MAX_REPLY:
            break
    return text


def percent(share: float) -> str:
    return f"{round(share * 100)}%"


def names(spec: dict) -> dict[int, str]:
    return {option["id"]: option["text"] for option in answers(spec)}


def public(poll: dict) -> bool:
    """Whether the message shows the result to everybody."""
    return poll["status"] == ENDED or poll["status"] == OPEN and poll["spec"]["results"] == "live"


def visible(poll: dict, voted: bool) -> bool:
    """Whether one member can see the result."""
    return public(poll) or poll["status"] == OPEN and poll["spec"]["results"] == "voted" and voted


# ----------------------------------------------------------------- the result

def rows(poll: dict, tally: dict, *, bars: bool = True, longest: int = 80) -> str:
    """Each answer with its votes. Once it is over, the best one comes first."""
    spec, lines = poll["spec"], []
    texts, ended = names(spec), poll["status"] == ENDED
    for one in tally["order"] if ended else texts:
        won = ended and one in tally["winners"] and spec["kind"] != "rate"
        head = f"{'🏆 ' if won else ''}**{short(texts[one], longest)}**"
        votes = f"{percent(tally['share'][one])} · {tally['points'][one]:,}"
        if bars:
            full = round(tally["share"][one] * BAR)
            lines.append(f"{head}\n{'▰' * full}{'▱' * (BAR - full)} {votes}")
        else:
            lines.append(f"{head}: {votes}")
    if spec["kind"] == "rank":
        lines.append("-# The numbers are first choices.")
    elif spec["kind"] == "choice" and most(spec) > 1:
        lines.append("-# Members could choose several, so this can be more than 100% in all.")
    return "\n".join(lines)


def outcome(spec: dict, tally: dict, show=lambda text: f"**{plain(text)}**", *, running: bool = False) -> str:
    """The result in one sentence. `show` decides what names look like."""
    texts, winners = names(spec), tally["winners"]
    if not tally["voters"]:
        return "Nobody has voted yet." if running else "Nobody voted."
    if spec["kind"] == "rate":
        average = show(f"{tally['average']:.1f}")
        text = f"⭐ {average} of {spec['scale']} on average, from {many(tally['voters'], 'member')}."
    elif len(winners) > 1:
        shown = [show(texts[one]) for one in (winners if len(winners) <= 4 else winners[:3])]
        if len(winners) > 4:
            shown.append(f"{len(winners) - 3} more")
        text = f"🤝 A tie between {', '.join(shown[:-1])} and {shown[-1]}."
    else:
        won = f"{'🏁' if running else '🏆'} {show(texts[winners[0]])} {'is ahead' if running else 'won'}"
        if spec["kind"] == "rank":
            last = tally["rounds"][-1]["points"]
            share = last[winners[0]] / sum(last.values())
            number = len(tally["rounds"])
            text = f"{won} with {percent(share)} of the votes" + (f" after {number} rounds." if number > 1 else ".")
        elif most(spec) > 1:
            text = f"{won}, chosen by {percent(tally['share'][winners[0]])}."
        else:
            text = f"{won} with {percent(tally['share'][winners[0]])} of the votes."
    if tally["voters"] < spec["quorum"] and not running:
        text += f"\n⚠️ Only {tally['voters']:,} of the {spec['quorum']:,} members it needs voted, so it does not count."
    return text


# ------------------------------------------------------------------- the card

def _facts(poll: dict) -> list[str]:
    spec, lines = poll["spec"], []
    if poll["ends_at"]:
        lines.append(f"⏳ Ends <t:{poll['ends_at']}:R>, <t:{poll['ends_at']}:f>")
    if spec["kind"] == "rank":
        lines.append("🔢 Put the answers in order. Press **Vote** to start")
    elif spec["kind"] == "rate":
        lines.append(f"⭐ Rate it from 1 to {spec['scale']}")
    elif spec["most"] != 1:
        lines.append(f"☑️ Choose up to {spec['most']}" if spec["most"] else "☑️ Choose as many as you like")
    lines.append({"anonymous": "🕶️ Anonymous: staff do not see who voted for what either",
                  "staff": "🔎 Staff can see who voted for what",
                  "public": "👀 Everybody can see who voted for what"}[spec["privacy"]])
    if spec["results"] != "live":
        lines.append("📊 Vote to see the result" if spec["results"] == "voted" else "📊 The result comes at the end")
    if spec["roles"]:
        lines.append(f"🔒 For {' or '.join(f'<@&{role}>' for role in spec['roles'])}")
    if spec["member_days"]:
        lines.append(f"📆 For members who have been here for {many(spec['member_days'], 'day')}")
    for entry in spec["weights"]:
        lines.append(f"⚖️ Votes by <@&{entry['role_id']}> count {entry['votes']} times")
    if spec["quorum"]:
        lines.append(f"🎯 Counts if {many(spec['quorum'], 'member')} or more vote")
    if spec["repeat"]:
        lines.append(f"🔁 {REPEATS[spec['repeat']]}")
    return lines


def card(poll: dict, tally: dict) -> discord.Embed:
    spec = poll["spec"]
    # Names of answers can double in length when their formatting is taken out.
    for bars, longest in ((True, 80), (False, 80), (False, 30)):
        if public(poll):
            shown = rows(poll, tally, bars=bars, longest=longest)
        else:
            # A rating's answers are only numbers, which the buttons show.
            shown = "" if spec["kind"] == "rate" else "\n".join(
                f"• {short(text, longest)}" for text in names(spec).values())
        if poll["status"] == ENDED:
            facts = [outcome(spec, tally), f"⌛ Ended <t:{poll['closed_at']}:f>"]
        else:
            facts = _facts(poll) if poll["status"] == OPEN else ["🚫 This poll was cancelled."]
        description = "\n\n".join(filter(None, (spec["text"], shown, "\n".join(facts))))
        if len(description) <= MAX_CARD:
            break
    embed = discord.Embed(title=f"🗳️ {spec['question']}", colour=int(spec["colour"][1:], 16), description=description)
    embed.set_footer(text=f"{many(tally['voters'], 'member')} voted")
    if spec["image"]:
        embed.set_image(url=spec["image"])
    return embed


def _view(*items) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for item in items:
        view.add_item(item)
    view.stop()     # Otherwise discord.py would listen as well, also after a reload.
    return view


def _button(label: str, custom_id: str, style=discord.ButtonStyle.secondary, **options) -> discord.ui.Button:
    return discord.ui.Button(label=label, custom_id=custom_id, style=style, **options)


def buttons(poll: dict) -> discord.ui.View | None:
    spec, number, primary = poll["spec"], poll["id"], discord.ButtonStyle.primary
    who = [_button("Who voted", f"{WHO}{number}", row=4)] if spec["privacy"] == "public" else []
    if poll["status"] == ENDED and who:
        return _view(*who)
    if poll["status"] != OPEN:
        return None
    votes = [_button(option["text"], f"{VOTE}{number}:{option['id']}", primary, row=place // 5)
             for place, option in enumerate(answers(spec))] if direct(spec) else [
        _button("Vote", f"{BALLOT}{number}", discord.ButtonStyle.success, row=4)]
    add = [_button("Add an answer", f"{ADD}{number}", row=4)] if spec["suggest"] else []
    return _view(*votes, _button("My vote", f"{MINE}{number}", row=4), *who, *add)


def notify(mention: str) -> dict:
    """Who is told about a new poll."""
    allowed = discord.AllowedMentions.none()
    if mention == "none":
        return {"allowed_mentions": allowed}
    if mention in ("everyone", "here"):
        allowed.everyone = True
        return {"content": f"@{mention}", "allowed_mentions": allowed}
    allowed.roles = [discord.Object(int(mention))]
    return {"content": f"<@&{mention}>", "allowed_mentions": allowed}


def announcement(poll: dict, tally: dict) -> dict:
    """The result as a message of its own. With all numbers, if the poll itself is gone."""
    spec = poll["spec"]
    text = outcome(spec, tally)
    if not poll["message"] and tally["voters"]:
        text += f"\n\n{rows(poll, tally, bars=False, longest=40)}"
    embed = discord.Embed(title=f"📊 {spec['question']}", colour=int(spec["colour"][1:], 16), description=text)
    embed.set_footer(text=f"{many(tally['voters'], 'member')} voted")
    return {"embed": embed, "allowed_mentions": NO_MENTIONS}


# ------------------------------------------------------------ private answers

def own_vote(spec: dict, choices: list[int], longest: int = 80) -> str:
    """What a member voted for, in a few words."""
    texts = names(spec)
    chosen = [f"**{short(texts[one], longest)}**" for one in choices if one in texts]
    if spec["kind"] == "rank":
        return "Your order:\n" + "\n".join(f"{place}. {text}" for place, text in enumerate(chosen, start=1))
    if spec["kind"] == "rate":
        return f"You rated it {chosen[0]} of {spec['scale']}."
    return f"You voted for {', '.join(chosen)}."


def result(poll: dict, tally: dict, longest: int) -> str:
    """The numbers so far, for somebody who may see them."""
    text = rows(poll, tally, bars=longest == 80, longest=longest)
    if poll["spec"]["kind"] == "rate" and tally["voters"]:
        text += f"\n⭐ {tally['average']:.1f} of {poll['spec']['scale']} on average"
    if poll["spec"]["kind"] == "rank" and len(tally["winners"]) == 1:
        text += f"\n🏁 Ahead: **{short(names(poll['spec'])[tally['winners'][0]], longest)}**"
    return f"{text}\n-# {many(tally['voters'], 'member')} voted so far"


def take_back(poll: dict) -> discord.ui.Button:
    return _button("Take back my vote", f"{CLEAR}{poll['id']}", discord.ButtonStyle.danger)


def taking_back(poll: dict) -> discord.ui.View:
    return _view(take_back(poll))


def ballot(poll: dict, own: list[int]) -> tuple[str, discord.ui.View]:
    """A menu to choose several answers from."""
    spec, number = poll["spec"], most(poll["spec"])
    menu = discord.ui.Select(
        custom_id=f"{PICK}{poll['id']}", placeholder=f"Choose up to {number}", min_values=1, max_values=number,
        options=[discord.SelectOption(label=option["text"], value=str(option["id"]), default=option["id"] in own)
                 for option in spec["options"]])
    return (f"Choose up to {number}. Your vote counts as soon as you close the menu.",
            _view(menu, *([take_back(poll)] if own else [])))


def ranking(poll: dict, order: list[int], own: bool) -> tuple[str, discord.ui.View]:
    """The favourite first, then the next one. The order so far is in the IDs, so that nothing has to be remembered."""
    spec = poll["spec"]
    texts = names(spec)
    left = [option for option in spec["options"] if option["id"] not in order]
    so_far, items = ".".join(map(str, order)), []
    if left:
        place = len(order) + 1
        items.append(discord.ui.Select(
            custom_id=f"{RANK}{poll['id']}:{so_far}",
            placeholder="Choose your favourite" if place == 1 else f"Choose number {place}",
            options=[discord.SelectOption(label=option["text"], value=str(option["id"])) for option in left]))
    if order:
        items += [_button("Save my vote", f"{SAVE}{poll['id']}:{so_far}", discord.ButtonStyle.success),
                  _button("Start over", f"{RANK}{poll['id']}:")]
    elif own:
        items.append(take_back(poll))
    hint = ("Start with your favourite. If it drops out, your vote goes to your next one." if not order
            else "Add the next one, or save. You do not have to rank all of them." if left else "Save it to vote.")
    return fitted(lambda longest: "\n".join([
        *(f"{place}. **{short(texts[one], longest)}**" for place, one in enumerate(order, start=1)), hint,
    ])), _view(*items)


def voters(poll: dict, ballots: list[dict]) -> str:
    """Who voted for what, for polls where everybody may know."""
    spec, lines, length = poll["spec"], [], 0
    for one, text in names(spec).items():
        found = [vote["user_id"] for vote in ballots
                 if one in (vote["choices"][:1] if spec["kind"] == "rank" else vote["choices"])]
        if not found:
            continue
        head = f"**{short(text, 40)}** ({len(found):,}): "
        room, shown = (MAX_REPLY - length) - len(head) - 20, []
        for user_id in found:
            mention = f"<@{user_id}>"
            if len(mention) + 1 > room:
                break
            shown.append(mention)
            room -= len(mention) + 1
        if not shown:
            lines.append("…")
            break
        left = len(found) - len(shown)
        lines.append(head + " ".join(shown) + (f" and {left:,} more" if left else ""))
        length += len(lines[-1]) + 1
    if spec["kind"] == "rank" and lines:
        lines.append("-# These are the first choices.")
    return "\n".join(lines) or "Nobody has voted yet."


def add_form(poll: dict) -> discord.ui.Modal:
    form = discord.ui.Modal(title="Add an answer", custom_id=f"{NEW}{poll['id']}", timeout=None)
    form.add_item(discord.ui.Label(
        text="Your answer", component=discord.ui.TextInput(custom_id="answer", max_length=80),
        description="You can add one to this poll. Staff can see who added it."))
    form.stop()     # The cog answers by the ID here, too.
    return form
