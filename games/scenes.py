"""More pictures of games as they stand, like pictures.py. Nothing here waits, so call it in a thread."""

from . import gif, layout
from .canvas import GOLD, GREEN, MUTED, RED, WHITE, Canvas, colours, indexed
from .pictures import DARK, TONES, W, _badge, _facts, times
from .rules import baccarat as house
from .rules import keno as lots
from .rules import pokerhands, videopoker
from .rules import tower as climb

# ------------------------------------------------------------------ Baccarat

_DEALT = (("player", 0), ("banker", 0), ("player", 1), ("banker", 1), ("player", 2), ("banker", 2))


def _card_at(side: str, place: int) -> tuple[int, int]:
    x, y = layout.BACCARAT_AT[side == "banker"]
    return x + place * 97, y


def baccarat(game: house.Baccarat, side: str, tone: str) -> bytes:
    """Both hands. `side` is what was bet on."""
    canvas = Canvas("baccarat/table")
    wide, high = layout.CARD_SMALLER
    data, across = bytearray(indexed("baccarat/table")[4]), canvas.width
    for name, cards in (("player", game.player), ("banker", game.banker)):
        for place, card in enumerate(cards):
            gif.paste(data, across, *_card_at(name, place), wide, indexed(f"baccarat/{card}")[4])
    canvas.data = colours(bytes(data), indexed("baccarat/table")[2])
    for name, cards in (("player", game.player), ("banker", game.banker)):
        x = layout.BACCARAT_AT[name == "banker"][0] + 140
        won = game.winner == name
        canvas.dot(x, 296, 66, GOLD if won else DARK, 1 if won else 0.7)
        canvas.text(house.points(cards), x, 296, 38, DARK if won else WHITE, "center")
        if side == name:
            _badge(canvas, "Your bet", x, 356, TONES[tone], 13, room=104)
    if side == "tie" or game.winner == "tie":
        _badge(canvas, "Tie", W / 2, 356, TONES[tone] if side == "tie" else GOLD, 15, room=72)
    return canvas.png()


def baccarat_movie(game: house.Baccarat) -> tuple[bytes, float]:
    """Each card lies there face down before it is turned over."""
    across, down, palette, _, scene = indexed("baccarat/table")
    movie = gif.Movie(across, down, palette)
    movie.add(0, 0, across, down, scene, 20)
    wide, high = layout.CARD_SMALLER
    seconds, hands = 0.2, {"player": game.player, "banker": game.banker}
    for side, place in _DEALT:
        if place < len(hands[side]):
            x, y = _card_at(side, place)
            movie.add(x, y, wide, high, indexed("baccarat/back")[4], 25)
            movie.add(x, y, wide, high, indexed(f"baccarat/{hands[side][place]}")[4], 35)
            seconds += 0.6
    return movie.finish(), seconds + 0.3


# ------------------------------------------------------------------ Video Poker

def video_poker(game: videopoker.VideoPoker, stake: int, words: str, tone: str) -> bytes:
    canvas, now = Canvas("videopoker/table"), videopoker.winning(game.cards)
    for index, (kind, pays) in enumerate(videopoker.PAYS.items()):
        x, y = 36 + index % 3 * 222, 44 + index // 3 * 56
        if kind == now:
            canvas.box(x - 10, y - 21, 212, 50, 12, GOLD if tone != "lost" else MUTED, 0.3)
        canvas.text(videopoker.label(kind), x, y - 6, 15, GOLD if kind == now else MUTED, room=194)
        if stake:
            canvas.text(f"{stake * pays // 100:,}", x, y + 15, 17, WHITE, room=120)
            canvas.text(times(pays), x + 192, y + 15, 15, GOLD if kind == now else MUTED, "right")
        else:
            canvas.text(times(pays), x, y + 15, 17, WHITE, room=120)
    left, top = layout.HOLD_AT
    for place, card in enumerate(game.cards):
        held = place in game.held
        x = left + place * layout.HOLD_STEP
        canvas.stamp(f"cards/{card}", x, top - (8 if held and not game.over else 0))
        if held:
            _badge(canvas, "Kept" if game.over else "Hold", x + layout.CARD[0] / 2, 370, GOLD, 13, room=70)
    canvas.text("Your hand", 618, 238, 14, MUTED, "center")
    canvas.text(videopoker.label(now) if now is not None else pokerhands.name(game.cards), 618, 268, 21,
                GOLD if now is not None else WHITE, "center", 150)
    canvas.text("You get" if game.over else "Worth now", 618, 312, 14, MUTED, "center")
    canvas.text(words, 618, 342, 24, TONES[tone], "center", 150)
    return canvas.png()


# ------------------------------------------------------------------ Tower

def tower(game: climb.Tower, over: bool, facts) -> bytes:
    canvas, doors = Canvas("tower/scene"), game.doors
    for floor in range(climb.FLOORS):
        for place in range(doors):
            trap = place in game.traps[floor]
            if floor < len(game.way) and game.way[floor] == place:
                kind = "trap" if trap else "safe"
            elif over or floor < len(game.way):
                kind = "hole" if trap else "ghost"
            else:
                kind = "next" if floor == len(game.way) else "closed"
            x, y, _ = layout.door(doors, floor, place)
            canvas.stamp(f"tower/{kind}{doors}", x, y)
        tone = GOLD if floor < game.climbed else MUTED
        canvas.text(times(climb.multiplier(game.level, floor + 1, game.edge)), 320,
                    layout.door(doors, floor, 0)[1] + 18, 12, tone, "right", 60)
    _facts(canvas, 44, 122, facts, 200)
    return canvas.png()


# ------------------------------------------------------------------ Keno

def _tile(data: bytearray, across: int, number: int, kind: str):
    x, y = layout.ball(number)
    size = layout.BALL
    gif.paste(data, across, x, y, size, gif.cut(indexed(f"keno/{kind}")[4], across, x, y, size, size))


def _kind(number: int, chosen, drawn) -> str:
    return ("hit" if number in drawn else "picked") if number in chosen else "drawn" if number in drawn else "plain"


def keno(chosen, drawn, words: str, tone: str, label: str = "Pays") -> bytes:
    """The board, and beside it what so many hits pay."""
    across, _, palette, _, pixels = indexed("keno/plain")
    data = bytearray(pixels)
    for number in {*chosen, *drawn}:
        _tile(data, across, number, _kind(number, chosen, drawn))
    canvas = Canvas("keno/plain")
    canvas.data = colours(bytes(data), palette)
    hits = len(set(chosen) & set(drawn))
    canvas.text("Hits", 532, 92, 13, MUTED)
    canvas.text(label, 688, 92, 13, MUTED, "right")
    for index, (count, pays) in enumerate(sorted(lots.PAYS.get(len(chosen), {}).items(), reverse=True)):
        y = 118 + index * 30
        if drawn and count == hits:
            canvas.box(524, y - 14, 172, 28, 9, GOLD, 0.3)
        tone_here = GOLD if drawn and count == hits else WHITE
        canvas.text(count, 536, y, 17, tone_here)
        canvas.text(times(pays), 686, y, 17, tone_here, "right")
    canvas.text("You get" if drawn else "Your numbers", 610, 322, 13, MUTED, "center")
    canvas.text(words, 610, 350, 23, TONES[tone], "center", 176)
    return canvas.png()


def keno_movie(chosen, drawn) -> tuple[bytes, float]:
    """The numbers light up one after the other."""
    across, down, palette, _, pixels = indexed("keno/plain")
    data, size = bytearray(pixels), layout.BALL
    for number in chosen:
        _tile(data, across, number, "picked")
    movie = gif.Movie(across, down, palette)
    movie.add(0, 0, across, down, bytes(data), 50)
    for number in drawn:
        x, y = layout.ball(number)
        sheet = indexed(f"keno/{_kind(number, chosen, drawn)}")[4]
        movie.add(x, y, size, size, gif.cut(sheet, across, x, y, size, size), 32)
    return movie.finish(), 0.5 + 0.32 * len(drawn) + 0.3


# ------------------------------------------------------------------ Scratch Cards

def scratch(card, over: bool) -> bytes:
    canvas = Canvas("scratch/card")
    (left, top), (across, down), (wide, high) = layout.FOILS_AT, layout.FOIL_STEP, layout.FOIL
    for place, name in enumerate(card.fields):
        x, y = left + place % 3 * across, top + place // 3 * down
        opened = place in card.open
        if over and card.prize and place in card.winning:
            canvas.box(x - 4, y - 4, wide + 8, high + 8, 15, GOLD)
        # Fields that were left show faintly what was under them.
        canvas.stamp(f"scratch/{name}" if opened or over else "scratch/foil", x, y,
                     dim=0.55 if over and not opened else 0)
    return canvas.png()


# ------------------------------------------------------------------ Lottery

def lottery(facts) -> bytes:
    canvas = Canvas("lottery/pot")
    _facts(canvas, 52, 156, facts, 316, 70)
    return canvas.png()


def lottery_winners(winners: list[tuple[str, str]]) -> bytes:
    """Names and prizes above their steps, the first prize in the middle."""
    canvas = Canvas("lottery/winners")
    for (x, y), (name, prize) in zip(((360, 232), (160, 272), (560, 300)), winners, strict=False):
        canvas.text(name, x, y - 52, 24, WHITE, "center", 184)
        canvas.text(prize, x, y - 22, 22, GOLD, "center", 184)
    return canvas.png()


# ------------------------------------------------------------------ Poker

def poker(seats: list[dict], board: list[int], pot: str, words: str) -> bytes:
    """`seats` have a name, chips and more as text, and cards, where None is face down."""
    canvas = Canvas("poker/table")
    for index, card in enumerate(board):
        canvas.stamp(f"smallcards/{card}", layout.BOARD_AT[0] + index * layout.BOARD_STEP, layout.BOARD_AT[1])
    canvas.text(pot, W / 2, 244, 19, GOLD, "center", 200)
    canvas.text(words, W / 2, 140, 14, WHITE, "center", 220)
    wide = layout.SMALL_CARD[0]
    for seat, (x, y), (bx, by) in zip(seats, layout.SEATS_AT, layout.BETS_AT, strict=False):
        for index, card in enumerate(seat["cards"]):
            canvas.stamp(f"smallcards/{'back' if card is None else card}", x - wide - 2 + index * (wide + 4), y - 76,
                         dim=0.6 if seat["dull"] else 0)
        if seat["next"]:
            canvas.box(x - 79, y - 26, 158, 52, 16, GOLD)
        elif seat["won"]:
            canvas.box(x - 79, y - 26, 158, 52, 16, GREEN)
        canvas.box(x - 75, y - 22, 150, 44, 13, (38, 40, 74) if not seat["dull"] else (28, 29, 50))
        tone = MUTED if seat["dull"] else WHITE
        canvas.text(seat["name"], x, y - 9, 15, tone, "center", 136)
        canvas.text(seat["chips"], x, y + 10, 15, RED if seat["chips"] == "0" else GOLD if not seat["dull"] else MUTED,
                    "center", 136)
        if seat["dealer"]:
            canvas.stamp("poker/dealer", x + 75, y - 22, middle=True)
        if seat["said"]:
            _badge(canvas, seat["said"], x, y + 34, GREEN if seat["won"] else WHITE, 11, room=130)
        if seat["bet"]:
            canvas.box(bx - 34, by - 12, 68, 24, 12, DARK, 0.75)
            canvas.dot(bx - 22, by, 13, GOLD)
            canvas.text(seat["bet"], bx + 6, by, 13, WHITE, "center", 42)
    return canvas.png()


def poker_hand(cards: list[int], facts) -> bytes:
    """Only for whoever holds these two cards."""
    canvas = Canvas("poker/hand")
    for index, card in enumerate(cards):
        canvas.stamp(f"bigcards/{card}", 24 + index * 162, 125 - layout.BIG_CARD[1] / 2)
    _facts(canvas, 378, 56, facts, 300)
    return canvas.png()


# ------------------------------------------------------------------ Tic-Tac-Toe

def tic_tac_toe(game) -> bytes:
    canvas, line = Canvas("tictactoe/board"), game.line
    left, top = layout.MARKS_AT
    for place, player in enumerate(game.cells):
        x, y = left + place % 3 * layout.MARK_STEP, top + place // 3 * layout.MARK_STEP
        if line and place in line:
            canvas.box(x, y, layout.MARK, layout.MARK - 6, 20, GOLD, 0.45)
        if player is None:
            canvas.text(place + 1, x + layout.MARK / 2, y + layout.MARK / 2 - 3, 24, (62, 118, 112), "center")
        else:
            canvas.stamp(f"tictactoe/mark{player}", x, y - 3, dim=0.6 if line and place not in line else 0)
    return canvas.png()


# ------------------------------------------------------------------ Hangman

_BALLOONS = ((60, 66), (120, 44), (182, 62), (44, 132), (212, 130), (100, 112), (158, 116))


def _lines(shown: list[str | None], most: int) -> list[list[str | None]]:
    """The word, with a new line between two words when they do not fit into one."""
    lines, word = [[]], []
    for character in [*shown, " "]:
        if character != " ":
            word.append(character)
            continue
        if lines[-1] and len(lines[-1]) + 1 + len(word) > most:
            lines.append([])
        lines[-1] += [" ", *word] if lines[-1] else word
        word = []
    return lines


def hangman(game, answer: str, category: str) -> bytes:
    """Somebody floats on balloons, and each mistake pops one."""
    canvas, fallen = Canvas("hangman/sky"), game.lost
    left = len(_BALLOONS) - game.misses
    x, y = 128, 282 if not fallen else 318
    for px, py in _BALLOONS[:max(0, left)]:
        canvas.stroke([(px, py + 32), (x, y - 44)], 1.6, WHITE)
    for index, (px, py) in enumerate(_BALLOONS[:max(0, left)]):
        canvas.stamp(f"hangman/balloon{index}", px, py, middle=True)
    canvas.stamp(f"hangman/{'sad' if fallen else 'happy'}", x, y, middle=True)
    canvas.text(category, 480, 56, 17, GOLD, "center", 400)
    shown = list(answer) if game.over else game.shown
    lines = _lines(shown, 14)
    longest = max(map(len, lines))
    step = min(38, 404 / longest)
    for row, line in enumerate(lines):
        middle = 166 + (row - (len(lines) - 1) / 2) * 62
        start = 480 - step * (len(line) - 1) / 2
        for index, character in enumerate(line):
            at = start + index * step
            if character == " ":
                continue
            found = character is not None and (not game.over or game.solved or character in game.guessed)
            canvas.box(at - step * 0.4, middle + 20, step * 0.8, 4, 2, WHITE, 0.8)
            if character is not None:
                canvas.text(character, at, middle, step * 0.86, WHITE if found else RED, "center")
    wrong = [letter for letter in game.guessed if letter not in game.word]
    canvas.text("Wrong letters", 480, 272, 13, MUTED, "center")
    canvas.text("  ".join(wrong) or "None yet", 480, 300, 21, RED if wrong else MUTED, "center", 400)
    return canvas.png()


# ------------------------------------------------------------------ Counting

_STEPS = (GOLD, (203, 213, 225), (217, 138, 84))


def duration(seconds: int) -> str:
    """The two largest parts, such as 3 h 20 min."""
    for size, big, small, name in ((86_400, "day", 3600, " h"), (3600, "h", 60, " min")):
        if seconds >= size:
            number = seconds // size
            word = f"{big}s" if big == "day" and number != 1 else big
            rest = seconds % size // small
            return f"{number} {word}" + (f" {rest}{name}" if rest else "")
    return f"{seconds // 60} min"


def podium(number: int, best: list[tuple[str, int, int, tuple | None]], words: str) -> bytes:
    """`best` are up to three names with their right and wrong numbers and their picture."""
    canvas = Canvas("counting/podium")
    canvas.text(f"{number:,}", 360, 58, 64, WHITE, "center", 330)
    canvas.box(360 - 190, 98, 380, 26, 13, DARK, 0.45)
    canvas.text(words, 360, 111, 13, WHITE, "center", 350)
    for place, ((x, top), size, (name, right, wrong, face)) in enumerate(
            zip(layout.PODIUM_AT, layout.FACES, best, strict=False)):
        middle = top - 44 - size / 2
        canvas.dot(x, middle, size + 10, _STEPS[place])
        if face:
            canvas.face(face, x, middle, size)
        else:
            canvas.dot(x, middle, size, (88, 28, 135))
            canvas.text(next((letter for letter in name if letter.isalnum()), "?").upper(), x, middle, size * 0.5,
                        WHITE, "center")
        if place == 0:
            canvas.stamp("counting/crown", x, middle - size / 2 - 14, middle=True)
        canvas.dot(x + size * 0.36, middle + size * 0.36, 30, _STEPS[place])
        canvas.text(str(place + 1), x + size * 0.36, middle + size * 0.36, 18, DARK, "center")
        canvas.text(name, x, top - 22, 20 if place else 22, WHITE, "center", 186)
        canvas.text(f"{right:,}", x, top + 42, 40, WHITE, "center", 150)
        canvas.text("right" if not wrong else f"right, {wrong:,} wrong", x, top + 74, 13, WHITE, "center", 150)
    return canvas.png()


def start_over(reached: int, record: int, best: bool) -> bytes:
    """Somebody made a mistake, and everybody starts from 1."""
    canvas = Canvas("counting/again")
    canvas.text("Back to 1", 44, 84, 62, WHITE, room=400)
    canvas.text("The count starts again. Who goes first?", 44, 136, 17, WHITE, room=400)
    for index, (label, value, tone) in enumerate((
            ("You made it to", f"{reached:,}", WHITE), ("New record!" if best else "Record", f"{record:,}", GOLD))):
        canvas.text(label, 44 + index * 190, 196, 14, GOLD if best and index else MUTED)
        canvas.text(value, 44 + index * 190, 230, 34, tone, room=170)
    return canvas.png()


def counting(number: int, facts, share: float) -> bytes:
    """The next number, and how far it is to the next podium."""
    canvas = Canvas("counting/board")
    canvas.text("Next number", 44, 62, 17, MUTED)
    canvas.text(f"{number:,}", 44, 122, 84, WHITE, room=380)
    for index, (label, value, tone) in enumerate(facts):
        canvas.text(label, 44 + index * 190, 196, 14, MUTED)
        canvas.text(value, 44 + index * 190, 221, 24, tone, room=170)
    canvas.box(44, 250, 380, 14, 7, DARK, 0.5)
    if share:
        canvas.box(44, 250, max(14, 380 * share), 14, 7, GOLD)
    return canvas.png()
