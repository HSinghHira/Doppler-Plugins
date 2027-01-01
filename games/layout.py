"""Where everything is on the pictures, for drawing them and for scripts/draw_games.py."""

import math

from .rules import roulette

WIDTH, HEIGHT = 720, 400
COVER = (720, 220)

# Cards: small ones for Blackjack, a large one for Higher or Lower.
CARD, BIG_CARD = (92, 130), (150, 212)

# Slots: the window of each reel, and the size of one symbol in it.
CELL = (124, 96)
REELS = tuple((52 + reel * 136, 56) for reel in range(3))

# Roulette, first the table with its fields, then the wheel.
FIELD, FIELD_AT = (46, 62), (84, 56)
WHEEL_AT, WHEEL_SIZE, POCKET, TRACK = (200, 200), 360, 118, 158


def spot(key: str) -> tuple[int, int]:
    """The middle of a field on the roulette table, where chips go."""
    (wide, high), (left, top) = FIELD, FIELD_AT
    if key == "n0":
        return left - 26, top + high * 3 // 2
    if key[0] == "n":
        number = int(key[1:])
        return left + (number - 1) // 3 * wide + wide // 2, top + (2 - (number - 1) % 3) * high + high // 2
    if key.startswith("column"):
        return left + 12 * wide + wide // 2, top + (3 - int(key[-1])) * high + high // 2
    if key.startswith("dozen"):
        return left + (int(key[-1]) - 1) * 4 * wide + 2 * wide, top + 3 * high + 26
    place = ("low", "even", "red", "black", "odd", "high").index(key)
    return left + place * 2 * wide + wide, top + 3 * high + 78


def pocket(number: int) -> float:
    """The angle of a number on the wheel, with 0 at the top, clockwise."""
    return roulette.WHEEL.index(number) * math.tau / len(roulette.WHEEL)


def on_wheel(angle: float, radius: float) -> tuple[int, int]:
    return round(WHEEL_AT[0] + math.sin(angle) * radius), round(WHEEL_AT[1] - math.cos(angle) * radius)


# Crash: the corner where the curve begins, and how far it can go.
CURVE_AT, CURVE = (64, 340), (520, 250)

# Mines: the first tile, and the distance between them.
TILE, TILE_STEP, TILES_AT = 66, 72, (338, 23)

# Plinko: pegs in rows that get wider, and the slots below.
PEGS_AT, PEG_STEP, ROW_STEP = (250, 44), 34, 24
SLOTS_TOP = PEGS_AT[1] + 12 * ROW_STEP - 2


def peg(row: int, place: int) -> tuple[int, int]:
    """Row 0 has 3 pegs, each row after it one more."""
    return PEGS_AT[0] + round((place - (row + 2) / 2) * PEG_STEP), PEGS_AT[1] + row * ROW_STEP


def plinko_slot(slot: int) -> int:
    """The middle of a slot."""
    return PEGS_AT[0] + (slot - 6) * PEG_STEP


# Connect 4: the middle of the hole at the bottom left, and the distance between holes.
HOLE, HOLE_STEP, HOLES_AT = 50, 58, (186, 351)

# Rock Paper Scissors: the middle of each hand.
HANDS_AT, HAND = ((180, 205), (540, 205)), 210

CARD_SMALLER = (86, 122)
# Baccarat: the first card of each side. The third lies next to them.
BACCARAT_AT = ((40, 128), (400, 128))

# Video Poker: the first card, and the distance between them.
HOLD_AT, HOLD_STEP = (24, 212), 100

# Poker: the middle of each seat around the table, and the cards on it.
SEATS_AT = ((360, 346), (106, 300), (106, 100), (360, 80), (614, 100), (614, 300))
BETS_AT = ((466, 306), (222, 262), (222, 138), (466, 106), (498, 138), (498, 262))
SMALL_CARD, BOARD_AT, BOARD_STEP = (46, 65), (229, 158), 53

# Tower: the lowest floor, its height and its full width.
TOWER_AT, FLOOR, TOWER_WIDE = (344, 340), 42, 336


def door(doors: int, floor: int, place: int) -> tuple[int, int, int]:
    """Left, top and width of a door."""
    wide = (TOWER_WIDE - 8 * (doors - 1)) // doors
    return TOWER_AT[0] + place * (wide + 8), TOWER_AT[1] - floor * FLOOR, wide


# Keno: the first number, and the distance between them.
BALL, BALL_STEP, BALLS_AT = 54, 58, (28, 44)


def ball(number: int) -> tuple[int, int]:
    """The top left corner of a number."""
    return BALLS_AT[0] + (number - 1) % 8 * BALL_STEP, BALLS_AT[1] + (number - 1) // 8 * (BALL_STEP + 8)


# Scratch cards: the first field, its size, and the distance between them.
FOIL, FOIL_STEP, FOILS_AT = (132, 92), (140, 100), (36, 72)

# Tic-Tac-Toe: the first field, and the distance between them.
MARK, MARK_STEP, MARKS_AT = 104, 116, (192, 32)

# Counting: the top of each step of the podium by its middle, the best one first, and the size of the pictures.
PODIUM_AT, FACES = ((360, 318), (150, 348), (570, 366)), (104, 88, 80)
PODIUM_HIGH = 460

# Word Guess: the first letter, its size and the distance between them, then the first key and its size.
LETTER, LETTER_STEP, LETTERS_AT = 54, 60, (36, 23)
KEY, KEY_STEP, KEYS_AT = (30, 44), 34, (366, 120)

# Guess the Flag.
FLAG, FLAG_AT = (400, 300), (160, 50)

# Horse Race: the first lane, its height, where noses are at the start and at the finish, and the size of a horse.
LANE_TOP, LANE, START_AT, FINISH_AT, HORSE = 58, 56, 128, 640, (96, 52)

# Battleship: the first field of each sea and the size of a field. Below, the same for the private picture.
FIELD_OF_SEA, SEAS_AT = 34, ((56, 92), (404, 92))
FLEET_FIELD, FLEET_AT = 40, (208, 56)

# Colour Clash: the cards, the seats around the table, and the pile and the stock in the middle.
CLASH_CARD, CLASH_SMALL = (88, 128), (26, 38)
CLASH_SEATS = ((360, 352), (110, 290), (110, 104), (360, 46), (610, 104), (610, 290))
PILE_AT, STOCK_AT = (372, 134), (262, 134)
