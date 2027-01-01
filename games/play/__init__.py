"""The games as they are played in Discord."""

from .blackjack import BlackjackTable
from .connect4 import Connect4Duel
from .crash import CrashTable
from .higherlower import HigherLowerTable
from .mines import MinesTable
from .plinko import PlinkoTable
from .roulette import RouletteTable
from .rps import RpsDuel
from .slots import SlotsTable
from .trivia import TriviaQuiz

TABLES = {
    "blackjack": BlackjackTable, "slots": SlotsTable, "roulette": RouletteTable, "crash": CrashTable,
    "mines": MinesTable, "plinko": PlinkoTable, "higherlower": HigherLowerTable, "rps": RpsDuel,
    "connect4": Connect4Duel, "trivia": TriviaQuiz,
}
