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
    Game("baccarat", "Baccarat", CASINO, "🎴", "Player, banker or a tie? Closest to nine wins.",
         "Bet on the player, the banker or a tie. Two or three cards are added up, pictures and tens count nothing, "
         "and only the last digit matters. The side closer to 9 wins.\n"
         "The player pays 1:1, the banker 0.95:1 and a tie 9:1. With a tie, the other bets go back."),
    Game("videopoker", "Video Poker", CASINO, "🕹️", "Five cards, one change, and a hand that pays.",
         "You get five cards. Choose which ones to **hold**, and the others are changed once. "
         "A pair of jacks or better gives your bet back, and every better hand pays more."),
    Game("tower", "Tower", CASINO, "🗼", "Climb floor by floor, and do not open the wrong door.",
         "Each of the 8 floors has some doors, and some hide a trap. Every floor makes your bet worth more. "
         "**Cash out** before you fall, which loses everything."),
    Game("keno", "Keno", CASINO, "🔢", "Choose up to eight numbers. Ten are drawn.",
         "Choose 1 to 8 numbers from 1 to 40, or let luck choose them. Then ten are drawn. The more of yours "
         "are among them, the more you get."),
    Game("scratch", "Scratch Cards", CASINO, "🎫", "Scratch nine fields and find three of a kind.",
         "Your bet is the price of the card. Scratch the fields one by one or all at once. "
         "Three of the same symbol win."),
    Game("lottery", "Lottery", CASINO, "🎟️", "Everybody buys tickets, and three members share the pot.",
         "Buy tickets for the next draw. 70% of the pot go to the first prize, 20% to the second and 10% to the third. "
         "More tickets mean a better chance, but everybody wins only once."),
    Game("poker", "Poker", FRIENDS, "♠️", "Texas Hold'em for two to six, with bots if you like.",
         "Everybody gets two cards that only they can see, and five more come onto the table. The best five win "
         "the pot. The blinds double every six hands."),
    Game("tictactoe", "Tic-Tac-Toe", FRIENDS, "❌", "Three in a row wins, against a friend or the bot.",
         "Take turns. Whoever first has three in a row wins: across, down or diagonally."),
    Game("rps", "Rock Paper Scissors", FRIENDS, "✂️", "Against a friend or the bot.",
         "Both choose in secret. Rock beats scissors, scissors beat paper, and paper beats rock."),
    Game("connect4", "Connect 4", FRIENDS, "🔴", "Four in a row wins, against a friend or the bot.",
         "Drop discs in turns. Whoever first has four in a row wins: across, down or diagonally."),
    Game("hangman", "Hangman", QUIZ, "🎈", "Guess the word letter by letter, alone or together.",
         "Guess the word letter by letter. After seven mistakes, the game is over."),
    Game("counting", "Counting", QUIZ, "🔢", "Count up together, and get onto the podium every 100 numbers.",
         "Write the next number in the counting channel."),
    Game("trivia", "Trivia", QUIZ, "💡", "A quiz for everybody in the channel.",
         "Everybody in the channel can answer, once per question. Right answers give 100 points, and "
         "up to 50 more for being fast."),
)}
# Those where members choose how much to bet. In the lottery, every ticket costs the same.
BETTING = tuple(game.id for game in GAMES.values() if game.kind == CASINO and game.id != "lottery")
