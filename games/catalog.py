"""Which games there are."""

from dataclasses import dataclass

CASINO, FRIENDS, QUIZ = "casino", "friends", "quiz"


@dataclass(frozen=True)
class Game:
    id: str
    name: str
    kind: str
    emoji: str      # While the logos are not uploaded yet.
    about: str
    rules: str


GAMES = {game.id: game for game in (
    Game("blackjack", "Blackjack", CASINO, "🃏", "Get closer to 21 than the dealer, without going over.",
         "Get closer to 21 than the dealer. Going over loses. Pictures count 10, an ace 1 or 11.\n"
         "**Hit** takes a card and **Stand** stops. **Double** doubles the bet for exactly one more card. "
         "**Split** makes two hands out of two cards of the same value, each with its own bet.\n"
         "A win pays as much as the bet, a blackjack one and a half times as much."),
    Game("slots", "Slots", CASINO, "🎰", "Three reels, five lines, and a star that stands for anything.",
         "Three of a kind on any of the five lines wins: three rows and two diagonals. The star stands for any symbol. "
         "Several lines can win at once."),
    Game("roulette", "Roulette", CASINO, "🎡", "Place chips on numbers and colours, then spin the wheel.",
         "Place up to 12 chips, then spin. Each chip costs your bet.\n"
         "Red, black, even, odd and halves pay 1:1. Dozens and rows pay 2:1, and a single number pays 35:1."),
    Game("crash", "Crash", CASINO, "🚀", "The multiplier grows until the rocket explodes. Get out in time.",
         "Your bet grows with the rocket. **Get out** before it explodes, which can happen at any moment, even right "
         "away. You can also choose where you want to get out automatically."),
    Game("mines", "Mines", CASINO, "💣", "Open tiles with gems, and stop before you hit a bomb.",
         "25 tiles hide gems and as many bombs as you choose. Each gem makes your bet worth more. "
         "**Cash out** before you hit a bomb, which loses everything."),
    Game("plinko", "Plinko", CASINO, "🎯", "Drop a ball through the pegs. The edges pay the most.",
         "The ball falls left or right at each of 12 pegs. Where it lands decides how much of your bet "
         "you get back. With more risk, the edges pay more and the middle less."),
    Game("higherlower", "Higher or Lower", CASINO, "🔼", "Is the next card higher or lower?",
         "Guess whether the next card is higher or lower. An ace is the lowest and a king the highest. "
         "Unlikely guesses pay more, and the same rank changes nothing. **Cash out** "
         "whenever you like, and skip up to three cards."),
    Game("rps", "Rock Paper Scissors", FRIENDS, "✂️", "Against a friend or the bot.",
         "Both choose in secret. Rock beats scissors, scissors beat paper, and paper beats rock."),
    Game("connect4", "Connect 4", FRIENDS, "🔴", "Four in a row wins, against a friend or the bot.",
         "Drop discs in turns. Whoever first has four in a row wins: across, down or diagonally."),
    Game("trivia", "Trivia", QUIZ, "💡", "A quiz for everybody in the channel.",
         "Everybody in the channel can answer, once per question. Right answers give 100 points, and "
         "up to 50 more for being fast."),
)}
BETTING = tuple(game.id for game in GAMES.values() if game.kind == CASINO)
