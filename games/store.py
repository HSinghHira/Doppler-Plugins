"""Rounds, totals, limits members gave themselves, and the server's own questions.

Coins are in Doppler's database and rounds in this one, so nothing can change both at once. `moving` says which
coins are on their way between the two: above zero when they are being taken, below when they are being paid. If the
bot stops in that moment, nobody can tell whether they arrived, and staff can decide.

A round is 'open' while somebody plays, a 'ticket' while it waits for the lottery, which outlives a restart, and then
'done', or 'unsure' until staff decide.
"""

import json
import time
from dataclasses import astuple, fields

DAY = 86_400
KEEP_DAYS = 90
KEEP_MISTAKES = 50      # In Counting.
# One script per schema version. Add to the end; never change a released one.
MIGRATIONS = (
    """
    CREATE TABLE rounds (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        game TEXT NOT NULL,
        stake INTEGER NOT NULL DEFAULT 0,
        payout INTEGER NOT NULL DEFAULT 0,
        moving INTEGER NOT NULL DEFAULT 0,
        state TEXT NOT NULL,
        result TEXT NOT NULL DEFAULT '',
        detail TEXT NOT NULL DEFAULT '',
        at INTEGER NOT NULL
    );
    CREATE INDEX rounds_by_user ON rounds (user_id, at);
    CREATE INDEX rounds_by_state ON rounds (state, at);
    CREATE TABLE totals (
        user_id INTEGER NOT NULL,
        game TEXT NOT NULL,
        played INTEGER NOT NULL DEFAULT 0,
        won INTEGER NOT NULL DEFAULT 0,
        lost INTEGER NOT NULL DEFAULT 0,
        staked INTEGER NOT NULL DEFAULT 0,
        returned INTEGER NOT NULL DEFAULT 0,
        best INTEGER NOT NULL DEFAULT 0,
        points INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, game)
    );
    CREATE TABLE own_limits (
        user_id INTEGER PRIMARY KEY,
        daily INTEGER NOT NULL DEFAULT 0,
        next_daily INTEGER NOT NULL DEFAULT 0,
        next_at INTEGER NOT NULL DEFAULT 0,
        break_until INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        question TEXT NOT NULL,
        answer TEXT NOT NULL,
        wrong1 TEXT NOT NULL,
        wrong2 TEXT NOT NULL DEFAULT '',
        wrong3 TEXT NOT NULL DEFAULT ''
    );
    """,
    # What an open bet would pay if the bot stopped now, and the draw and number of lottery tickets.
    """
    ALTER TABLE rounds ADD COLUMN worth INTEGER;
    ALTER TABLE rounds ADD COLUMN draw INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE rounds ADD COLUMN tickets INTEGER NOT NULL DEFAULT 0;
    CREATE INDEX rounds_by_draw ON rounds (draw) WHERE draw > 0;
    CREATE TABLE draws (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        due INTEGER NOT NULL,
        state TEXT NOT NULL DEFAULT 'open',
        pot INTEGER NOT NULL DEFAULT 0,
        tickets INTEGER NOT NULL DEFAULT 0,
        members INTEGER NOT NULL DEFAULT 0,
        winners TEXT NOT NULL DEFAULT '[]'
    );
    """,
    # Counting: where the count stands, the members, their last mistakes and the last podium.
    """
    CREATE TABLE counting (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        channel_id INTEGER NOT NULL,
        count INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL,
        seen_id INTEGER NOT NULL,
        lost_id INTEGER NOT NULL,
        used INTEGER NOT NULL,
        record INTEGER NOT NULL,
        record_id INTEGER NOT NULL,
        old_record INTEGER NOT NULL,
        since_id INTEGER NOT NULL
    );
    CREATE TABLE counters (
        user_id INTEGER PRIMARY KEY,
        counted INTEGER NOT NULL,
        mistakes INTEGER NOT NULL,
        highest INTEGER NOT NULL,
        mistake_id INTEGER NOT NULL,
        last_id INTEGER NOT NULL,
        first_places INTEGER NOT NULL,
        podiums INTEGER NOT NULL,
        new_counted INTEGER NOT NULL,
        new_mistakes INTEGER NOT NULL
    );
    CREATE TABLE count_mistakes (
        message_id INTEGER PRIMARY KEY,
        user_id INTEGER NOT NULL,
        wrote INTEGER NOT NULL,
        expected INTEGER NOT NULL,
        back_to INTEGER NOT NULL
    );
    CREATE TABLE podiums (
        message_id INTEGER PRIMARY KEY,
        number INTEGER NOT NULL,
        places TEXT NOT NULL
    );
    """,
    # Games without coins: wins in a row, the best multiplier in hundredths, and draws with free tickets.
    """
    ALTER TABLE totals ADD COLUMN streak INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE totals ADD COLUMN longest INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE totals ADD COLUMN times INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE draws ADD COLUMN free INTEGER NOT NULL DEFAULT 0;
    """,
    # Word Guess: the word of each day, what members tried, and how they do. Days are counted in UTC.
    """
    CREATE TABLE words (
        day INTEGER PRIMARY KEY,
        word TEXT NOT NULL
    );
    CREATE TABLE word_tries (
        day INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        tries TEXT NOT NULL,
        PRIMARY KEY (day, user_id)
    );
    CREATE TABLE word_players (
        user_id INTEGER PRIMARY KEY,
        played INTEGER NOT NULL,
        solved INTEGER NOT NULL,
        streak INTEGER NOT NULL,
        longest INTEGER NOT NULL,
        last_day INTEGER NOT NULL
    );
    """,
    # Game rooms. The guests are IDs with commas in between.
    """
    CREATE TABLE rooms (
        channel_id INTEGER PRIMARY KEY,
        owner_id INTEGER NOT NULL,
        active_at INTEGER NOT NULL,
        private INTEGER NOT NULL,
        panel_id INTEGER NOT NULL,
        notice_id INTEGER NOT NULL,
        guests TEXT NOT NULL
    );
    """,
)
WITHOUT_SWITCH = 3      # Up to this version, games with coins had no switch of their own.
ROUND = ("id", "user_id", "game", "stake", "payout", "moving", "state", "result", "detail", "at",
         "worth", "draw", "tickets")
DRAW = ("id", "due", "state", "pot", "tickets", "members", "winners", "free")
TOTAL = ("user_id", "game", "played", "won", "lost", "staked", "returned", "best", "points",
         "streak", "longest", "times")
QUESTION = ("id", "question", "answer", "wrong1", "wrong2", "wrong3")
# What the leaderboard can be sorted by.
SORTS = {
    "profit": "SUM(returned) - SUM(staked)", "won": "SUM(won)", "best": "MAX(best)", "played": "SUM(played)",
    "points": "SUM(points)", "streak": "MAX(longest)", "times": "MAX(times)",
}


def _rows(names: tuple, rows) -> list[dict]:
    return [dict(zip(names, row, strict=True)) for row in rows]


class Store:
    def __init__(self, db):
        self.db = db

    async def habits(self) -> dict | None:
        """What an older version was used for, or None when there was none."""
        (version,) = await self.db.fetchone("PRAGMA user_version")
        if not 1 <= version <= WITHOUT_SWITCH:
            return None
        (prizes,) = await self.db.fetchone("SELECT COUNT(*) FROM rounds WHERE stake = 0 AND payout > 0")
        return {"prizes": prizes > 0}

    async def migrate(self):
        (version,) = await self.db.fetchone("PRAGMA user_version")
        if version > len(MIGRATIONS):
            raise RuntimeError("The database was written by a newer version of this plugin.")
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            try:
                await self.db.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
            except Exception:
                # Not executescript(), which would commit the half-finished upgrade first.
                await self.db.execute("ROLLBACK")
                raise

    # ----------------------------------------------------------------- rounds

    async def begin(self, user_id: int, game: str, stake: int) -> int:
        return await self.db.execute(
            "INSERT INTO rounds (user_id, game, moving, state, at) VALUES (?, ?, ?, 'open', ?)",
            (user_id, game, stake, int(time.time())),
        )

    async def move(self, round_id: int, amount: int):
        """Coins are about to be taken, or with a number below zero, to be paid."""
        await self.db.execute("UPDATE rounds SET moving = ? WHERE id = ?", (amount, round_id))

    async def staked(self, round_id: int):
        """They were taken."""
        await self.db.execute("UPDATE rounds SET stake = stake + moving, moving = 0 WHERE id = ?", (round_id,))

    async def drop(self, round_id: int):
        await self.db.execute("DELETE FROM rounds WHERE id = ?", (round_id,))

    async def finish(self, round_id: int, payout: int, result: str, detail: str):
        await self.db.execute(
            "UPDATE rounds SET payout = ?, moving = 0, state = 'done', result = ?, detail = ?, at = ? WHERE id = ?",
            (payout, result, detail, int(time.time()), round_id),
        )

    async def add(self, user_id: int, game: str, result: str, detail: str = ""):
        """A round without coins."""
        await self.db.execute(
            "INSERT INTO rounds (user_id, game, state, result, detail, at) VALUES (?, ?, 'done', ?, ?, ?)",
            (user_id, game, result, detail, int(time.time())),
        )

    async def worth(self, amounts: dict[int, int]):
        """What open rounds would pay, all changed at once."""
        await self.db.executemany("UPDATE rounds SET worth = ? WHERE id = ?",
                                  [(amount, round_id) for round_id, amount in amounts.items()])

    async def later(self, round_id: int, worth: int | None):
        """It cannot be paid now. Without an amount, the bet goes back."""
        await self.db.execute("UPDATE rounds SET state = 'open', worth = ? WHERE id = ?", (worth, round_id))

    async def paid_tickets(self) -> int:
        (number,) = await self.db.fetchone("SELECT COUNT(*) FROM rounds WHERE state = 'ticket' AND stake > 0")
        return number

    async def unsure(self, round_id: int, detail: str):
        await self.db.execute("UPDATE rounds SET state = 'unsure', detail = ? WHERE id = ?", (detail, round_id))

    async def open_rounds(self) -> list[dict]:
        """Also lottery tickets whose coins were on their way."""
        return _rows(ROUND, await self.db.fetchall(
            f"SELECT {', '.join(ROUND)} FROM rounds "  # noqa: S608
            "WHERE state = 'open' OR state = 'ticket' AND moving != 0 ORDER BY id"))

    async def round(self, round_id: int) -> dict | None:
        rows = await self.db.fetchall(f"SELECT {', '.join(ROUND)} FROM rounds WHERE id = ?", (round_id,))  # noqa: S608
        return _rows(ROUND, rows)[0] if rows else None

    async def lost_today(self, user_id: int) -> int:
        """What a member lost in the last 24 hours, less what they won. Running bets count as lost."""
        (lost,) = await self.db.fetchone(
            "SELECT COALESCE(SUM(CASE WHEN state IN ('open', 'ticket') THEN stake + MAX(moving, 0) "
            "ELSE stake - payout END), 0) "
            "FROM rounds WHERE user_id = ? AND at > ? AND state != 'unsure' AND result != 'refund' AND "
            "(stake > 0 OR moving > 0)",
            (user_id, int(time.time()) - DAY),
        )
        return lost

    async def rewards_today(self, user_id: int, game: str) -> int:
        (sum_,) = await self.db.fetchone(
            "SELECT COALESCE(SUM(payout), 0) FROM rounds WHERE user_id = ? AND game = ? AND at > ? AND stake = 0",
            (user_id, game, int(time.time()) - DAY),
        )
        return sum_

    async def rounds(self, game: str, user_ids: list[int] | None, offset: int, limit: int) -> tuple[int, list[dict]]:
        """The newest first. Those that need a decision come before all others."""
        where, values = ["state IN ('done', 'unsure')"], []
        if game:
            where.append("game = ?")
            values.append(game)
        if user_ids is not None:
            where.append(f"user_id IN ({', '.join('?' * len(user_ids)) or 'NULL'})")
            values += user_ids
        rule = " AND ".join(where)
        (total,) = await self.db.fetchone(f"SELECT COUNT(*) FROM rounds WHERE {rule}", tuple(values))  # noqa: S608
        rows = await self.db.fetchall(
            f"SELECT {', '.join(ROUND)} FROM rounds WHERE {rule} "  # noqa: S608
            "ORDER BY state = 'unsure' DESC, at DESC, id DESC LIMIT ? OFFSET ?", (*values, limit, offset))
        return total, _rows(ROUND, rows)

    async def days(self, days: int) -> list[dict]:
        """Rounds and coins for each day, in UTC."""
        today = int(time.time()) // DAY
        rows = await self.db.fetchall(
            "SELECT at / 86400, COUNT(*), SUM(stake), SUM(payout), COUNT(DISTINCT user_id) FROM rounds "
            "WHERE state = 'done' AND result != 'refund' AND at >= ? GROUP BY at / 86400", ((today - days + 1) * DAY,))
        found = {day: values for day, *values in rows}
        names = ("rounds", "staked", "returned", "players")
        return [{"day": day * DAY, **dict(zip(names, found.get(day, (0, 0, 0, 0)), strict=True))}
                for day in range(today - days + 1, today + 1)]

    async def prune(self):
        await self.db.execute("DELETE FROM rounds WHERE state IN ('done', 'unsure') AND at < ?",
                              (int(time.time()) - KEEP_DAYS * DAY,))

    # ---------------------------------------------------------------- lottery

    async def draw(self) -> dict | None:
        """The draw that tickets are sold for, or whose prizes are still being paid."""
        return self._draw(await self.db.fetchall(
            f"SELECT {', '.join(DRAW)} FROM draws WHERE state IN ('open', 'drawn') ORDER BY id LIMIT 1"))  # noqa: S608

    async def last_draw(self) -> dict | None:
        return self._draw(await self.db.fetchall(
            f"SELECT {', '.join(DRAW)} FROM draws "  # noqa: S608
            "WHERE state = 'done' AND winners != '[]' ORDER BY id DESC LIMIT 1"))

    @staticmethod
    def _draw(rows) -> dict | None:
        found = _rows(DRAW, rows)
        return {**found[0], "winners": json.loads(found[0]["winners"])} if found else None

    async def open_draw(self, due: int, free: bool) -> int:
        return await self.db.execute("INSERT INTO draws (due, free) VALUES (?, ?)", (due, int(free)))

    async def drawn(self, draw_id: int, pot: int, tickets: int, members: int, winners: list):
        await self.db.execute("UPDATE draws SET state = 'drawn', pot = ?, tickets = ?, members = ?, winners = ? "
                              "WHERE id = ?", (pot, tickets, members, json.dumps(winners), draw_id))

    async def close_draw(self, draw_id: int):
        await self.db.execute("UPDATE draws SET state = 'done' WHERE id = ?", (draw_id,))
        # Only the last winners are still shown.
        await self.db.execute("DELETE FROM draws WHERE state = 'done' AND id < (SELECT MAX(id) FROM draws "
                              "WHERE state = 'done' AND winners != '[]')")

    async def drop_draw(self, draw_id: int):
        await self.db.execute("DELETE FROM draws WHERE id = ?", (draw_id,))

    async def tickets(self, draw_id: int) -> list[dict]:
        """One round for each member who has tickets."""
        return _rows(ROUND, await self.db.fetchall(
            f"SELECT {', '.join(ROUND)} FROM rounds WHERE draw = ? AND state = 'ticket' "  # noqa: S608
            "AND tickets > 0 ORDER BY id", (draw_id,)))

    async def bought(self, round_id: int, draw_id: int, tickets: int):
        """The coins were taken, so the tickets count."""
        await self.db.execute(
            "UPDATE rounds SET stake = stake + moving, moving = 0, state = 'ticket', draw = ?, tickets = tickets + ?, "
            "at = ? WHERE id = ?", (draw_id, tickets, int(time.time()), round_id))

    # ------------------------------------------------------------- word of the day

    async def word(self, day: int, choose) -> str:
        """The word of this day. `choose` gets those of the last year and returns a new one."""
        found = dict(await self.db.fetchall("SELECT day, word FROM words"))
        if day not in found:
            await self.db.execute("INSERT INTO words (day, word) VALUES (?, ?)", (day, choose(set(found.values()))))
            await self.db.execute("DELETE FROM words WHERE day < ?", (day - 365,))
            await self.db.execute("DELETE FROM word_tries WHERE day < ?", (day - 1,))
            return await self.word(day, choose)
        return found[day]

    async def tries(self, day: int, user_id: int) -> list[str]:
        row = await self.db.fetchone("SELECT tries FROM word_tries WHERE day = ? AND user_id = ?", (day, user_id))
        return row[0].split() if row else []

    async def save_tries(self, day: int, user_id: int, tries: list[str]):
        await self.db.execute("INSERT OR REPLACE INTO word_tries (day, user_id, tries) VALUES (?, ?, ?)",
                              (day, user_id, " ".join(tries)))

    async def word_player(self, user_id: int, day: int) -> dict:
        """`streak` is how many days in a row were solved, up to today or yesterday."""
        row = await self.db.fetchone(
            "SELECT played, solved, streak, longest, last_day FROM word_players WHERE user_id = ?", (user_id,))
        found = dict(zip(("played", "solved", "streak", "longest", "last_day"), row or (0,) * 5, strict=True))
        return found if found["last_day"] >= day - 1 else found | {"streak": 0}

    async def word_done(self, user_id: int, day: int, solved: bool) -> dict:
        row = await self.word_player(user_id, day)
        row["played"] += 1
        row["solved"] += solved
        row["streak"] = row["streak"] + 1 if solved else 0
        row["longest"], row["last_day"] = max(row["longest"], row["streak"]), day
        await self.db.execute(
            "INSERT OR REPLACE INTO word_players (user_id, played, solved, streak, longest, last_day) VALUES "
            "(?, ?, ?, ?, ?, ?)", (user_id, *row.values()))
        return row

    # ------------------------------------------------------------------ rooms

    async def rooms(self, kind) -> list:
        return [kind(channel_id, owner_id, active_at, bool(private), panel_id, notice_id,
                     tuple(int(guest) for guest in guests.split(",") if guest))
                for channel_id, owner_id, active_at, private, panel_id, notice_id, guests in await self.db.fetchall(
                    "SELECT channel_id, owner_id, active_at, private, panel_id, notice_id, guests FROM rooms")]

    async def save_room(self, room):
        await self.db.execute(
            "INSERT OR REPLACE INTO rooms (channel_id, owner_id, active_at, private, panel_id, notice_id, guests) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (room.channel_id, room.owner_id, room.active_at, room.private, room.panel_id, room.notice_id,
             ",".join(map(str, room.guests))))

    async def delete_room(self, channel_id: int):
        await self.db.execute("DELETE FROM rooms WHERE channel_id = ?", (channel_id,))

    # --------------------------------------------------------------- counting

    async def _put(self, table: str, row, key: tuple = ()):
        values = (*key, *astuple(row))
        names = ", ".join((*(["id"] if key else []), *(field.name for field in fields(row))))
        await self.db.execute(f"INSERT OR REPLACE INTO {table} ({names}) "  # noqa: S608
                              f"VALUES ({', '.join('?' * len(values))})", values)

    async def _all(self, kind, table: str, rest: str = "", values: tuple = ()) -> list:
        names = ", ".join(field.name for field in fields(kind))
        return [kind(*row) for row in await self.db.fetchall(f"SELECT {names} FROM {table} {rest}", values)]  # noqa: S608

    async def counting(self, kind):
        return next(iter(await self._all(kind, "counting")), None) or kind()

    async def save_counting(self, state):
        await self._put("counting", state, (1,))

    async def counter(self, kind, user_id: int):
        return next(iter(await self._all(kind, "counters", "WHERE user_id = ?", (user_id,))), None) or kind(user_id)

    async def counters(self, kind) -> list:
        """Everybody, most numbers first."""
        return await self._all(kind, "counters", "ORDER BY counted DESC, mistakes, last_id, user_id")

    async def save_counter(self, counter):
        await self._put("counters", counter)

    async def replace_counters(self, counters: list):
        await self.forget_counters(None)
        for counter in counters:
            await self.save_counter(counter)

    async def mistakes(self, kind) -> list:
        """The newest first."""
        return await self._all(kind, "count_mistakes", "ORDER BY message_id DESC")

    async def add_mistake(self, mistake):
        await self._put("count_mistakes", mistake)
        await self.db.execute("DELETE FROM count_mistakes WHERE message_id NOT IN (SELECT message_id FROM "
                              "count_mistakes ORDER BY message_id DESC LIMIT ?)", (KEEP_MISTAKES,))

    async def new_podium(self, number: int, message_id: int, best: list[tuple[int, int]], places: dict[int, int]):
        """Write it down, and start the next one from zero."""
        await self.db.execute("DELETE FROM podiums")    # Only the last one is shown.
        await self.db.execute("INSERT INTO podiums (message_id, number, places) VALUES (?, ?, ?)",
                              (message_id, number, json.dumps(best)))
        await self.db.executemany(
            "UPDATE counters SET podiums = podiums + 1, first_places = first_places + ? WHERE user_id = ?",
            [(int(place == 1), user) for user, place in places.items()])
        await self.db.execute("UPDATE counters SET new_counted = 0, new_mistakes = 0")

    async def last_podium(self) -> dict | None:
        row = await self.db.fetchone("SELECT message_id, number, places FROM podiums")
        return {"message_id": row[0], "number": row[1], "places": json.loads(row[2])} if row else None

    async def forget_counters(self, user_id: int | None):
        if user_id is None:
            for table in ("counters", "count_mistakes", "podiums"):
                await self.db.execute(f"DELETE FROM {table}")  # noqa: S608
            return
        for table in ("counters", "count_mistakes"):
            await self.db.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))  # noqa: S608
        await self.db.execute("DELETE FROM podiums WHERE places LIKE ?", (f"%[{user_id},%",))

    # ----------------------------------------------------------------- totals

    async def count(self, user_id: int, game: str, *, won: bool = False, lost: bool = False, staked: int = 0,
                    returned: int = 0, points: int = 0, times: int = 0):
        await self.db.execute(
            "INSERT INTO totals (user_id, game, played, won, lost, staked, returned, best, points, streak, longest, "
            "times) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (user_id, game) DO UPDATE SET "
            "played = played + 1, won = won + excluded.won, lost = lost + excluded.lost, "
            "staked = staked + excluded.staked, returned = returned + excluded.returned, "
            "best = MAX(best, excluded.best), points = points + excluded.points, "
            "streak = CASE WHEN excluded.won THEN streak + 1 WHEN excluded.lost THEN 0 ELSE streak END, "
            "longest = MAX(longest, CASE WHEN excluded.won THEN streak + 1 ELSE 0 END), "
            "times = MAX(times, excluded.times)",
            (user_id, game, int(won), int(lost), staked, returned, max(0, returned - staked), points, int(won),
             int(won), times if won else 0),
        )

    async def totals(self, user_id: int) -> list[dict]:
        return _rows(TOTAL, await self.db.fetchall(
            f"SELECT {', '.join(TOTAL)} FROM totals WHERE user_id = ? ORDER BY played DESC", (user_id,)))  # noqa: S608

    async def total(self, user_id: int, game: str) -> dict | None:
        return next((row for row in await self.totals(user_id) if row["game"] == game), None)

    async def standings(self, sort: str, game: str = "") -> list[dict]:
        """Everybody who has something to show, the best first."""
        names = ("user_id", "played", "won", "lost", "staked", "returned", "best", "points", "longest", "times",
                 "value")
        rows = await self.db.fetchall(
            "SELECT user_id, SUM(played), SUM(won), SUM(lost), SUM(staked), SUM(returned), "  # noqa: S608
            "MAX(best), SUM(points), MAX(longest), MAX(times), "
            f"{SORTS[sort]} AS value FROM totals {'WHERE game = ?' if game else ''} GROUP BY user_id "
            "ORDER BY value DESC, SUM(played) DESC, user_id", (game,) if game else ())
        return _rows(names, rows)

    async def by_game(self) -> dict[str, dict]:
        rows = await self.db.fetchall(
            "SELECT game, SUM(played), SUM(staked), SUM(returned), COUNT(*) FROM totals GROUP BY game")
        names = ("played", "staked", "returned", "players")
        return {game: dict(zip(names, values, strict=True)) for game, *values in rows}

    async def forget(self, user_id: int | None):
        """A member's statistics, or everybody's. Limits that members gave themselves stay."""
        for table in ("totals", "rounds"):
            rule = "state = 'done'" if table == "rounds" else "1"
            if user_id is not None:
                rule += " AND user_id = ?"
            await self.db.execute(f"DELETE FROM {table} WHERE {rule}",  # noqa: S608
                                  () if user_id is None else (user_id,))
        await self.forget_counters(user_id)
        # What was tried today stays, so that nobody can play the same word twice.
        await self.db.execute("DELETE FROM word_players WHERE ? IS NULL OR user_id = ?", (user_id, user_id))
        await self.db.execute("DELETE FROM draws WHERE state = 'done' AND winners LIKE ?",
                              ("%" if user_id is None else f"%[{user_id},%",))

    # ------------------------------------------------------------- own limits

    async def own(self, user_id: int) -> dict:
        row = await self.db.fetchone(
            "SELECT daily, next_daily, next_at, break_until FROM own_limits WHERE user_id = ?", (user_id,))
        found = dict(zip(("daily", "next_daily", "next_at", "break_until"), row or (0, 0, 0, 0), strict=True))
        if found["next_at"] and found["next_at"] <= time.time():
            found |= {"daily": found["next_daily"], "next_daily": 0, "next_at": 0}
        return found

    async def set_own(self, user_id: int, own: dict):
        await self.db.execute(
            "INSERT OR REPLACE INTO own_limits (user_id, daily, next_daily, next_at, break_until) VALUES "
            "(?, ?, ?, ?, ?)",
            (user_id, own["daily"], own["next_daily"], own["next_at"], own["break_until"]))

    # -------------------------------------------------------------- questions

    async def questions(self) -> list[dict]:
        return _rows(QUESTION, await self.db.fetchall(
            f"SELECT {', '.join(QUESTION)} FROM questions ORDER BY id DESC"))  # noqa: S608

    async def save_question(self, question: dict) -> int:
        values = tuple(question[key] for key in QUESTION[1:])
        if question.get("id"):
            await self.db.execute("UPDATE questions SET question = ?, answer = ?, wrong1 = ?, wrong2 = ?, wrong3 = ? "
                                  "WHERE id = ?", (*values, question["id"]))
            return question["id"]
        return await self.db.execute(
            "INSERT INTO questions (question, answer, wrong1, wrong2, wrong3) VALUES (?, ?, ?, ?, ?)", values)

    async def delete_questions(self, ids: list[int]):
        await self.db.executemany("DELETE FROM questions WHERE id = ?", [(number,) for number in ids])
