"""Whole numbers that do not match by chance.

Small numbers do it all the time, so a column of numbers is linked by its name (keys.py). Three kinds of numbers say something by themselves:

- keys far apart that follow no pattern, such as customer numbers of eight digits: hardly any other number is one of them. Numbers from 1 up are next
  to each other, and prices and sizes are round;
- numbers written with leading zeros (0000004969), when both columns have the same name: nobody counts or measures like that (keys.py);
- days written as numbers (20250314), when the table is a calendar. Any two tables of one year have the same days, so another table with one
  row per day is no better a parent here than it is for dates (datekeys.py).
"""

from __future__ import annotations

import math

from .datekeys import MIN_DAYS, is_calendar_of
from .loader import Column, Table
from .names import like_a_key, normalize

FAR_APART = 20  # half of the keys or more are at least so far from the one before
SAME_STEP = 0.1  # more of them are the same step apart: every hundredth number, the first of each month
ROUND = 0.3  # more of them can be divided by ten: these are amounts
PADDED = 0.05  # so many are written with leading zeros
MIN_DIFFERENT = 5
MIN_DIFFERENT_DAYS = 3
MIN_FOUND = 0.9
FIRST_DAY, LAST_DAY = 19000101, 21001231


class NumberKeys:
    """What is known about the numbers in each key, looked up when it is asked for. A key goes by its number in __rp_kv (keys.py)."""

    def __init__(self, con, parents: list[tuple[Table, Column]], bounds: dict[int, list]):
        self.con, self.parents, self.bounds = con, parents, bounds
        self.known: dict[int, str | None] = {}

    def _can_be_days(self, i: int) -> bool:
        least, largest = self.bounds.get(i) or (None, None)
        return least is not None and FIRST_DAY <= least and largest <= LAST_DAY

    def _look(self, i: int) -> str | None:
        least, largest = self.bounds.get(i) or (None, None)
        (t, c), days = self.parents[i], self._can_be_days(i)
        keys = max(c.distinct, t.estimated_rows or math.inf) if t.sampled else c.distinct  # those in between were not read
        if least is None or not keys or not days and (largest - least) / keys < FAR_APART:
            return None
        rows, step, common, tens, dates = self.con.execute(
            f"""WITH k AS (SELECT DISTINCT TRY_CAST(v AS HUGEINT) AS k FROM __rp_kv WHERE key_id = {i}),
                s AS (SELECT k, k - lag(k) OVER (ORDER BY k) AS step FROM k WHERE k IS NOT NULL)
            SELECT count(*), median(step), (SELECT max(n) FROM (SELECT count(*) AS n FROM s WHERE step IS NOT NULL GROUP BY step)), count(*) FILTER (WHERE k % 10 = 0),
                count(*) FILTER (WHERE (k // 100) % 100 BETWEEN 1 AND 12 AND k % 100 BETWEEN 1 AND 31) FROM s""").fetchall()[0]
        if days and dates == rows >= MIN_DAYS:
            return "calendar" if is_calendar_of(*self.parents[i]) else "days"
        return "far apart" if rows > 1 and step >= FAR_APART and common <= max(1, SAME_STEP * rows) and tens <= ROUND * rows else None

    def kind(self, i: int) -> str | None:
        """What the numbers of a key are: "far apart", "calendar", "days" (of a table that is none), or None, any others."""
        if i not in self.known:
            self.known[i] = self._look(i)
        return self.known[i]

    def only_days(self, i: int) -> bool:
        """A key of days written as numbers, in a table that is no calendar."""
        return self._can_be_days(i) and self.kind(i) == "days"

    def proof(self, i: int, different: int, found: int) -> str | None:
        """Why a column with so many different numbers, so many of which are in the key, refers to it, whatever it is called."""
        if different < MIN_DIFFERENT_DAYS or found < MIN_FOUND * different:
            return None
        (t, c), kind = self.parents[i], self.kind(i)
        if kind == "calendar":
            return f"{t.name} is a calendar, and the values are days, written as numbers"
        if kind == "far apart" and different >= MIN_DIFFERENT and (c.id_like or like_a_key(normalize(t.said[c.name]))):
            return f"found from the values only: the numbers in {t.name}.{c.name} are far apart and follow no pattern, so they do not match by chance"
        return None
