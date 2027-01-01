"""The games as they are played in Discord."""

from .baccarat import BaccaratTable
from .blackjack import BlackjackTable
from .connect4 import Connect4Duel
from .crash import CrashTable
from .hangman import HangmanGame
from .higherlower import HigherLowerTable
from .keno import KenoTable
from .lottery import LotteryBooth
from .mines import MinesTable
from .plinko import PlinkoTable
from .poker import PokerTable
from .roulette import RouletteTable
from .rps import RpsDuel
from .scratch import ScratchTable
from .slots import SlotsTable
from .tictactoe import TicTacToeDuel
from .tower import TowerTable
from .trivia import TriviaQuiz
from .videopoker import VideoPokerTable

TABLES = {
    "blackjack": BlackjackTable, "slots": SlotsTable, "roulette": RouletteTable, "crash": CrashTable,
    "mines": MinesTable, "plinko": PlinkoTable, "higherlower": HigherLowerTable, "baccarat": BaccaratTable,
    "videopoker": VideoPokerTable, "tower": TowerTable, "keno": KenoTable, "scratch": ScratchTable,
    "lottery": LotteryBooth, "poker": PokerTable, "tictactoe": TicTacToeDuel, "rps": RpsDuel,
    "connect4": Connect4Duel, "hangman": HangmanGame, "trivia": TriviaQuiz,
}
