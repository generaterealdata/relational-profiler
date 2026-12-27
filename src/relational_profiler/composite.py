"""Keys and links of more than one column.

- Declared composite primary keys are checked: unique and never empty, as a combination.
- A table with no single-column key gets the smallest combination of key-like columns (2, then 3) that is unique
  and never empty in the data: film_actor (actor_id, film_id).
- A table with a reference and a number that counts 1, 2, 3 within it (the payments of an order) has the two as its key, whatever the number is
  called and however seldom it is more than 1 (_numbered_within).
- A table without IDs still has rows that stand for something: a country and a year, a station and an hour. The fewest
  columns that tell all rows apart are its key, too, when chance would have made some of the rows the same (_told_apart).
  Such a key names a row for the reader and for a comparison; it is never used to find links.
- Declared composite foreign keys are checked for orphans, tuple by tuple. A tuple with an empty part is not
  checked (as databases do: MATCH SIMPLE).
- Composite links are found in the data only by name: a table that holds every column of another table's
  composite key, under the same names, is a candidate. It becomes a link when nearly all of its tuples are found, and
  not by chance: two tables can both have a row per employee and day, or number their rows 1, 2, 3 (_doubt). A summary of each store and
  day is filled later than the sales, so it is no parent of theirs, as in datekeys.py.
- When the parent was read as a sample, the tuples are looked up on the server through an index that covers the
  key's columns, as for single columns (health.py). So is a key that was found in the rows that were read (whole.py).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import combinations

from .datekeys import is_birth_date
from .keys import NO_KEY_WARNING, KeyCandidate, Link, under
from .loader import Column, Database, Table, comparable, has_value, in_source, qi
from .names import ROW_NUMBERS, called_after, id_like_name, normalize, singular, without_beginning
from .parts import found_elsewhere, nearest, one_name, other_parts
from .util import json_value, n_of, percent, rnd, used_keys

MAX_KEY_COLUMNS = 3  # combinations tried for an inferred key
MAX_CANDIDATE_COLUMNS = 8  # key-like columns of one table that are combined
MIN_FOUND = 0.9  # of the tuples of a link that nothing declares; a table with the same key as the other one needs more
MIN_FOUND_SAME_KEY = 0.98
MIN_POSSIBLE = 0.5  # with less than this it is not even worth a look
MORE_TO_ASK = 3  # combinations of a table that was read in part
FEW_IN_A_ROW = 1000  # a number that says which place a row has is not larger, as a rule
ORPHAN_SAMPLES = 5
ORPHAN_ROW_SAMPLES = 10
SEP = "\u241f"  # joins the parts of a tuple into one text value (a character no key holds)

# What one row stands for, in a table without IDs
MAX_TOGETHER = 4  # columns
MAX_TELLING = 9  # columns that are combined
ROWS_ENOUGH = 30
COUNTED = 0.9  # of the groups of rows have the numbers 1, 2, 3: in the others, a row may be missing
BY_CHANCE = 10  # pairs of rows that chance would make the same: with fewer, columns that tell all rows apart prove nothing
COMPLETE = 0.95  # of the combinations that can be: when each country has each year, a second row stands out in a small table as well
FIRST_PART = 20_000  # rows of a large table that are looked at first: most combinations are there twice already
SHORT_TEXT = 40
TIMES = {"year", "years", "yr", "month", "months", "quarter", "week", "day", "weekday", "hour", "minute", "date", "time", "datetime", "season",
         "semester", "term", "period", "decade", "wave"}
SUMS_UP = {"daily", "weekly", "monthly", "quarterly", "yearly", "annual", "hourly", "summary", "stat", "statistic", "total", "aggregate", "aggregated", "agg", "rollup",
           "kpi", "metric", "snapshot"}  # in the name of a table with a row for each store and day
PLACES = {"position", "seq", "sequence", "rank", "line", "step", "place", "sort", "level", "stage", "episode", "number", "game", "match", "lap",
          "stop", "round", "age"}


@dataclass
class CompositeKey:
    table: str
    columns: list[str]
    origin: str  # declared or inferred
    unique: bool
    rows_with_empty: int = 0
    repeated: int = 0
    reasons: list[str] = field(default_factory=list)
    by_values: bool = False  # no names say it: the values do (_told_apart, _numbered_within)

    def as_dict(self) -> dict:
        return {"columns": list(self.columns), "origin": self.origin, "unique": self.unique,
                "rows_with_empty": self.rows_with_empty, "repeated": self.repeated, "reasons": list(self.reasons)}


def display(columns: list[str]) -> str:
    return "(" + ", ".join(columns) + ")"


def tuple_text(alias: str, columns: list[str], keys: list | None = None) -> str:
    """The parts of a tuple as one text value, for DISTINCT, IN and joins in DuckDB. keys: the parent's key columns,
    to compare the way the database does."""
    parts = [f"CAST({alias}.{qi(c)} AS VARCHAR)" for c in columns]
    if keys:
        parts = [comparable(p, k) for p, k in zip(parts, keys)]
    return "concat_ws('" + SEP + "', " + ", ".join(parts) + ")"


def not_null(alias: str, columns: list[str]) -> str:
    return " AND ".join(f"{alias}.{qi(c)} IS NOT NULL" for c in columns)


def blank_part(tuple_: str) -> str:
    """The condition that a part of a tuple (tuple_text) is '' or spaces."""
    return f"regexp_matches({tuple_}, '(^|{SEP}) *({SEP}|$)')"


def _check_unique(db: Database, t: Table, columns: list[str]) -> tuple[int, int, int]:
    """(rows with an empty part, repeated combinations, rows) for a combination of columns."""
    parts = [in_source(c, "t.") if c.aside else f"t.{qi(c.name)}" for c in map(t.column, columns)]  # 0000-00-00 is as good as any other part of a key
    rows, empty = db.con.execute(
        f"SELECT count(*), count(*) FILTER (WHERE {' OR '.join(f'{x} IS NULL' for x in parts)}) FROM {t.every} t").fetchone()
    distinct = db.con.execute(f"SELECT count(*) FROM (SELECT DISTINCT {', '.join(parts)} FROM {t.every} t "
                              f"WHERE {' AND '.join(f'{x} IS NOT NULL' for x in parts)})").fetchone()[0]
    return empty, (rows - empty) - distinct, rows


# ------------------------------------------------------------------ keys

def find_composite_keys(db: Database, keys: dict[str, list[KeyCandidate]], links: list[Link], whole=None) -> dict[str, CompositeKey]:
    """Declared composite keys (checked), and inferred ones for tables with no single-column key. Also kept as Table.several."""
    out: dict[str, CompositeKey] = {}
    link_children = {(l.child_table, l.child_column) for l in links if l.accepted}
    for t in db.tables:
        if len(t.declared_pk) > 1:
            cols = list(t.declared_pk)
            empty, repeated, _ = _check_unique(db, t, cols)
            ok = empty == 0 and repeated == 0
            ck = CompositeKey(t.name, cols, "declared", ok, empty, repeated, ["declared primary key"])
            if t.row_count == 0:
                ck.reasons.append("the table is empty")
            elif ok:
                ck.reasons.append("unique and never empty in the data")
            else:
                t.warnings.append(f"Declared primary key {display(cols)} is not unique and never empty in the data "
                                  f"({n_of(empty, 'row')} with an empty part, {n_of(repeated, 'repeated combination')}).")
            out[t.name] = t.several = ck
            continue
        own = next((k for k in keys.get(t.name, []) if k.chosen), None)
        poor = _poor_key(db, t, own, links) if own else None
        if t.row_count == 0 or (own and not poor) or t.declared_pk:
            continue
        found = _infer_key(db, t, link_children, whole) if poor in (None, "time") else None
        if not found and poor in (None, "time"):
            found = _numbered_within(db, t, link_children, whole)
        if not found and poor != "time":
            found = _told_apart(db, t, link_children, over_time=poor == "amount")
        if found and own:
            own.chosen = False
            found.reasons.remove("no single column is")
        if found:
            out[t.name] = t.several = found
    return out


def _poor_key(db: Database, t: Table, own: KeyCandidate, links: list[Link]) -> str | None:
    """A column that is different in every row, and still says nothing about what a row is, so that a key of several columns is a better
    one: a "time" in a table that is not about days, an "amount" (how many people live there), a "count" of the rows."""
    c = t.column(own.column)
    if own.declared or own.day_table:
        return None
    if c.kind in ("date", "timestamp"):
        return "time"
    if c.kind != "integer" or any(l.accepted and (l.parent_table, l.parent_column) == (t.name, c.name) for l in links):
        return None
    if normalize(c.name) in ROW_NUMBERS:
        number = f"TRY_CAST(CAST({qi(c.name)} AS VARCHAR) AS BIGINT)"
        low, high = db.con.execute(f"SELECT min({number}), max({number}) FROM {t.sql}").fetchall()[0]
        return "count" if low in (0, 1) and high - low + 1 == t.row_count else None
    if c.id_like or id_like_name(c.name) or _name_words(c.name) & (TIMES | PLACES) or c.is_text or c.high is None:
        return None
    return "amount" if c.high - c.low >= 2 * t.row_count else None


def _name_words(name: str) -> set[str]:
    return set(normalize(name).split("_"))


def _never_empty(db: Database, t: Table, c: Column) -> bool:
    """A value that could not be read (30 February) is there, and can be a part of a key."""
    return not (c.profile or {}).get("nulls") or bool(c.aside) and db.con.execute(f"SELECT coalesce(bool_and({has_value(c)}), TRUE) FROM {t.every}").fetchall()[0][0]


def _infer_key(db: Database, t: Table, link_children: set, whole=None) -> CompositeKey | None:
    cands, asked = [], 0
    for c in t.columns:
        p = c.profile or {}
        if c.kind not in ("integer", "text", "date") or (p.get("distinct") or 0) < 2 or not _never_empty(db, t, c):
            continue
        is_link = (t.name, c.name) in link_children
        if not (is_link or c.id_like or id_like_name(c.name)):
            continue
        cands.append((0 if is_link else 1, c.position, c.name))
    cands.sort()
    names = [n for _, _, n in cands[:MAX_CANDIDATE_COLUMNS]]
    for size in range(2, MAX_KEY_COLUMNS + 1):
        for combo in combinations(names, size):
            cols = sorted(combo, key=lambda n: t.column(n).position)
            empty, repeated, _ = _check_unique(db, t, cols)
            if empty == 0 and repeated == 0:
                if t.sampled and whole is not None and any(t.column(c).profile["unique"] for c in cols):
                    # one of them alone is different in every row that was read, and still no key: this says nothing about them together
                    asked += 1
                    if asked > MORE_TO_ASK or not whole.is_key(t.name, cols):
                        continue
                links = [c for c in cols if (t.name, c) in link_children]
                reasons = ["unique and never empty in the " + ("rows that were read" if t.sampled else "data"), "no single column is"]
                if len(links) == len(cols):
                    reasons.append("every column of it links to another table: a link table")
                return CompositeKey(t.name, cols, "inferred", True, 0, 0, reasons)
    return None


def _numbered_within(db: Database, t: Table, link_children: set, whole=None) -> CompositeKey | None:
    """A reference and a running number: the rows with the same reference are 1, 2, 3 (or 0, 1, 2). Most references may have one row only."""
    n = t.row_count
    if n < ROWS_ENOUGH:
        return None

    def usable(c: Column) -> bool:
        return c.kind in ("integer", "text") and bool(c.profile) and not (c.personal_data and c.personal_data["kind"] == "secret") and _never_empty(db, t, c)

    ids = [c for c in t.columns if ((t.name, c.name) in link_children or c.id_like or id_like_name(c.name)) and usable(c) and 2 <= c.distinct < n]
    counts = [c for c in t.columns if c.kind == "integer" and (t.name, c.name) not in link_children and usable(c) and 2 <= c.distinct < n and not _name_words(c.name) & TIMES]
    ids.sort(key=lambda c: ((t.name, c.name) not in link_children, c.position))
    counts.sort(key=lambda c: (not _name_words(c.name) & (PLACES | {"sequential", "no", "nr", "num", "index", "idx"}), c.position))
    for number in counts[:MAX_CANDIDATE_COLUMNS]:
        v = f"TRY_CAST(CAST({qi(number.name)} AS VARCHAR) AS BIGINT)"
        first, last, firsts = db.con.execute(f"SELECT min({v}), max({v}), count(*) FILTER (WHERE {v} = (SELECT min({v}) FROM {t.sql})) FROM {t.sql}").fetchall()[0]
        if first not in (0, 1) or last - first < (2 if first == 0 else 1):  # 0 and 1 are no and yes
            continue
        for c in ids[:MAX_CANDIDATE_COLUMNS]:
            if c is number or not COUNTED * c.distinct <= firsts <= c.distinct:
                continue
            groups, several, rows, counted, both = db.con.execute(
                f"SELECT count(*), count(*) FILTER (WHERE n > 1), coalesce(sum(n) FILTER (WHERE n > 1), 0), count(*) FILTER (WHERE ok), count(*) FILTER (WHERE ok AND n > 1) "
                f"FROM (SELECT count(*) AS n, min(v) = {first} AND max(v) - min(v) + 1 = count(*) AS ok FROM (SELECT {qi(c.name)} AS k, {v} AS v FROM {t.sql}) GROUP BY k)").fetchall()[0]
            if several < 3 or rows < BY_CHANCE or counted < COUNTED * groups or both < COUNTED * several:
                continue
            cols = [x.name for x in sorted((c, number), key=lambda x: x.position)]
            empty, repeated, _ = _check_unique(db, t, cols)
            if empty or repeated or t.sampled and whole is not None and not whole.is_key(t.name, cols):
                continue
            return CompositeKey(t.name, cols, "inferred", True, 0, 0, ["unique and never empty in the " + ("rows that were read" if t.sampled else "data"),
                                "no single column is", f"{number.name} counts {first}, {first + 1}, {first + 2} within each {c.name}"], by_values=True)
    return None


def _told_apart(db: Database, t: Table, link_children: set, over_time: bool = False) -> CompositeKey | None:
    """What one row stands for in a table without IDs: the fewest columns that are different in every row together. IDs are tried first, then
    times, short texts and places in a row. Each of them must be needed: without it, and with its values dealt out at random, some rows would
    be the same. A row or two that are there twice all the same are errors in the key, when it says of what and when (a country and a year).
    over_time: only with a time among them."""
    n, some = t.row_count, []
    for c in t.columns:
        p = c.profile
        if n < ROWS_ENOUGH or not p or not 2 <= p["distinct"] <= 0.95 * n or c.kind not in ("integer", "text", "date", "timestamp") \
                or is_birth_date(c) or c.personal_data and c.personal_data["kind"] == "secret" or not _never_empty(db, t, c):
            continue
        words = _name_words(c.name)
        if (t.name, c.name) in link_children or c.id_like or id_like_name(c.name):
            rank = 0
        elif c.kind in ("date", "timestamp") or words & TIMES:
            rank = 1
        elif c.kind == "text" and (p["length"] or {}).get("avg", 0) <= SHORT_TEXT:
            rank = 2
        elif c.kind == "integer" and words & PLACES:
            rank = 3
        else:
            continue
        some.append((rank, -p["distinct"], c))
    some = sorted(sorted(some, key=lambda x: x[:2])[:MAX_TELLING], key=lambda x: (x[0], x[2].position))
    if len(some) < 2:
        return None
    source = t.sql if not any(x[2].aside for x in some) else \
        f"(SELECT {', '.join(f'{in_source(c)} AS {qi(c.name)}' if c.aside else qi(c.name) for c in (x[2] for x in some))} FROM {t.every})"
    different = {c.name: db.con.execute(f"SELECT count(DISTINCT {qi(c.name)}) FROM {source}").fetchall()[0][0] if c.profile["nulls"] else c.distinct for c in (x[2] for x in some)}
    few, part = max(2, 0.001 * n), f"(SELECT {', '.join(qi(x[2].name) for x in some)} FROM {source} LIMIT {FIRST_PART})"

    def twice(cols, rows: str = source) -> int:
        """How many rows more there are than combinations."""
        return db.con.execute(f"SELECT (SELECT count(*) FROM {rows}) - (SELECT count(*) FROM (SELECT DISTINCT {', '.join(qi(c.name) for c in cols)} "
                              f"FROM {rows}))").fetchall()[0][0]

    known: dict[frozenset, float] = {}

    def pairs(cols) -> float:
        """How many pairs of rows are the same in these columns."""
        names = frozenset(c.name for c in cols)
        if names not in known:
            known[names] = db.con.execute(f"SELECT coalesce(sum(n * (n - 1) / 2), 0) FROM (SELECT CAST(count(*) AS DOUBLE) AS n FROM {source} "
                                          f"GROUP BY {', '.join(map(qi, sorted(names)))})").fetchall()[0][0]
        return known[names]

    def by_chance(cols) -> float:
        """How many pairs of rows would be the same if one of the columns had nothing to do with the others."""
        return min(pairs([x for x in cols if x is not c]) * pairs([c]) for c in cols) / (n * (n - 1) / 2)

    least = twice([x[2] for x in some])
    if least > few:
        return None
    told: list[set] = []  # combinations that tell the rows apart anyway: more columns add nothing
    for size in range(2, min(MAX_TOGETHER, len(some)) + 1):
        nearly = []
        for combo in combinations(some, size):
            cols, when = sorted((x[2] for x in combo), key=lambda c: c.position), any(x[0] == 1 for x in combo)
            names, most = {c.name for c in cols}, few if when and any(x[0] in (0, 2) for x in combo) else 0
            people = [x for x in combo if (t.name, x[2].name) in db.personal]  # two can have the same name, but hardly in one year, for one order or in one place
            if over_time and not when or people and not any(x[0] != 2 and x not in people for x in combo) or least > most or any(x <= names for x in told) \
                    or math.prod(different[c.name] for c in cols) < n - most or n > FIRST_PART and twice(cols, part) > most:
                continue
            left = twice(cols)
            if left > most:
                continue
            chance = by_chance(cols)
            if not left:
                told.append(names)
                if chance >= BY_CHANCE:
                    return CompositeKey(t.name, [c.name for c in cols], "inferred", True, 0, 0, _why(chance), by_values=True)
            elif (chance >= 100 * left or chance >= BY_CHANCE * left and n - left >= COMPLETE * math.prod(c.distinct for c in cols)) \
                    and not any(c.profile["nulls"] for c in cols):
                nearly.append((left, cols, chance))
        if nearly:
            left, cols, chance = min(nearly, key=lambda x: x[0])
            return CompositeKey(t.name, [c.name for c in cols], "inferred", False, 0, left, _why(chance, left), by_values=True)
    return None


def _why(chance: float, left: int = 0) -> list[str]:
    return [f"unique but for {n_of(left, 'repeated combination')}, and never empty" if left else "unique and never empty in the data", "no single column is",
            f"by chance, about {n_of(round(chance), 'pair')} of rows would be the same in them"]


# ------------------------------------------------------------------ links

def composite_links(db: Database, ckeys: dict[str, CompositeKey], min_score: float, whole=None) -> list[Link]:
    """Declared composite foreign keys, and composite links found by name. A key that turns out to be none in the whole table is taken out of
    `ckeys`."""
    out: list[Link] = []
    declared_pairs = set()
    for fk in db.declared_fks:
        if len(fk.child_columns) < 2:
            continue
        ct, pt = db.find_table(fk.child_table), db.find_table(fk.parent_table)
        if ct is None or pt is None:
            db.warnings.append(f"Declared foreign key {fk.child_table}{display(fk.child_columns)} -> "
                               f"{fk.parent_table}: a table was not read; not checked.")
            continue
        pcols = list(fk.parent_columns)
        if any(c is None for c in pcols):
            pcols = list(pt.declared_pk)
        if len(pcols) != len(fk.child_columns) or not _has_columns(ct, fk.child_columns) or not _has_columns(pt, pcols):
            db.warnings.append(f"Declared foreign key {fk.child_table}{display(fk.child_columns)} -> {pt.name}"
                               f"{display(pcols)}: the columns do not match; not checked.")
            continue
        link = _link(ct.name, list(fk.child_columns), pt.name, pcols, "declared")
        link.declared = True
        link.evidence = ["declared as a foreign key in the database", f"a key of {n_of(len(pcols), 'column')}"]
        out.append(link)
        declared_pairs.add((ct.name, tuple(fk.child_columns), pt.name))

    for ck in list(ckeys.values()):
        if not ck.unique or ck.by_values:  # two tables with a row per country and year do not refer to each other
            continue
        pt = db.table(ck.table)
        short = dict(zip([c.name for c in pt.columns], without_beginning([c.name for c in pt.columns])))
        want = [normalize(short[c]) for c in ck.columns]
        for ct in db.tables:
            if ct.name == pt.name or one_name(ct, pt):  # the order lines of two months
                continue
            by_name = {normalize(n): c.name for c, n in zip(ct.columns, without_beginning([c.name for c in ct.columns]))}
            if not all(w in by_name for w in want):
                continue
            ccols = [by_name[w] for w in want]
            if (ct.name, tuple(ccols), pt.name) in declared_pairs:
                continue
            if pt.sampled and whole is not None and ck.origin == "inferred" and whole.is_key(pt.name, ck.columns) is False:
                del ckeys[pt.name]
                pt.several = None
                pt.warnings += [NO_KEY_WARNING] * (NO_KEY_WARNING not in pt.warnings)
                break
            scored = _score(db, ct, ccols, pt, ck.columns, whole)
            if scored is None:
                continue
            score, evidence, match = scored
            if match["containment"] < MIN_POSSIBLE:
                continue
            doubt = _doubt(db, ct, ccols, pt, list(ck.columns), match)
            status = "inferred" if score >= min_score and not doubt else "possible"
            link = _link(ct.name, ccols, pt.name, list(ck.columns), status)
            link.score, link.evidence, link.match = score, evidence, match
            link.parts = {"overlap": match["containment"], "name": 1.0, "type": 1.0,
                          "distinct_ratio": 1.0 if match["child_distinct"] <= max(match["parent_distinct"], 1) else 0.5}
            if status == "possible":
                link.note = doubt or under(score, min_score)
            out.append(link)
    return [l for l in out if l.declared or not _in_another_part(db, l, out)]


def _in_another_part(db: Database, link: Link, links: list[Link]) -> bool:
    """The same columns fit another part of the parent table, one that is called more like the child: the notes of March belong to the
    order lines of March."""
    rivals = [l for l in links if l.child_table == link.child_table and l.child_columns == link.child_columns and (l.accepted or not link.accepted)
              and (l is link or one_name(db.table(l.parent_table), db.table(link.parent_table)))]
    return nearest(link.child_table, [l.parent_table for l in sorted(rivals, key=lambda l: not l.accepted)]) != link.parent_table


def _doubt(db: Database, ct: Table, ccols: list[str], pt: Table, pcols: list[str], match: dict) -> str | None:
    """Why the same names and matching values are not enough for a link. A table that is called after the other one
    (order_lines, order_line_notes) needs only that its tuples are found."""
    share, named = match["containment"], bool(called_after(ct.name, pt.name))
    if share < MIN_FOUND:
        return f"only {percent(share)} of the combinations are in {pt.name}: two tables with the same columns can be about different things"
    if named:
        return None
    if any(set(normalize(c).split("_")) & TIMES for c in pcols) and {singular(w) for w in normalize(pt.name).split("_")} & SUMS_UP:
        return f"{pt.name} is called like a summary, which is filled later than the rows it sums up: what is missing there is no broken data"
    if ct.sampled or pt.sampled:  # the rows in between were not read, so nobody can count them
        if own := next((c for c in ccols if _place(ct.column(c))), None):
            return f"{own} can count 1, 2, 3 in both tables, so its numbers can match by chance, and only a part of the rows was read"
    elif own := _own_numbers(db, ct, ccols, pt, pcols):
        return f"{own} counts 1, 2, 3 in both tables, so its numbers can match by chance"
    rows = db.con.execute(f"SELECT count(*) FROM {ct.sql} t WHERE {not_null('t', ccols)}").fetchone()[0]
    if rows == match["child_distinct"] and share < MIN_FOUND_SAME_KEY:
        return f"{display(ccols)} is different in every row of {ct.name} too, and {percent(1 - share)} of them are not in {pt.name}"
    return None


def _place(c: Column) -> bool:
    """Small numbers that can say which place a row has among others: a position, a line, or what is not named like an ID."""
    words = _name_words(c.name)
    return c.kind == "integer" and c.high is not None and c.high <= FEW_IN_A_ROW and not words & TIMES and bool(
        words & PLACES or normalize(c.name) in ROW_NUMBERS or not (c.id_like or id_like_name(c.name)))


def _own_numbers(db: Database, ct: Table, ccols: list[str], pt: Table, pcols: list[str]) -> str | None:
    """A column of the child that numbers its own rows: 1, 2, 3 within each value of the other columns. A table with the
    same count of rows as the parent in each of them, and counts that differ, does hold the numbers of the parent."""
    def groups(t: Table, cols: list[str], i: int) -> str:
        rest = ", ".join(f"CAST(t.{qi(c)} AS VARCHAR) AS k{j}" for j, c in enumerate(cols) if j != i)
        by = ", ".join(f"k{j}" for j in range(len(cols)) if j != i)
        return (f"SELECT {by}, count(v) AS n, min(v) AS lo, max(v) AS hi, count(*) AS rows FROM (SELECT DISTINCT {rest}, "
                f"TRY_CAST(CAST(t.{qi(cols[i])} AS VARCHAR) AS BIGINT) AS v FROM {t.sql} t WHERE {not_null('t', cols)}) GROUP BY {by}")

    for i, name in enumerate(ccols):
        if ct.column(name).kind != "integer":
            continue
        by = ", ".join(f"k{j}" for j in range(len(ccols)) if j != i)
        all_of_them, several, counted, same, sizes = db.con.execute(
            f"SELECT count(*), count(*) FILTER (WHERE c.rows > 1), count(*) FILTER (WHERE c.n = c.rows AND c.lo IN (0, 1) AND c.hi - c.lo + 1 = c.n), "
            f"count(*) FILTER (WHERE c.rows = p.rows), count(DISTINCT c.rows) FROM ({groups(ct, ccols, i)}) c LEFT JOIN ({groups(pt, pcols, i)}) p USING ({by})").fetchone()
        if 2 * several >= all_of_them and counted >= 0.9 * all_of_them and not (same >= 0.95 * all_of_them and sizes >= 3):
            return name
    return None


def _has_columns(t: Table, cols) -> bool:
    names = {c.name for c in t.columns}
    return all(c in names for c in cols)


def _link(ct: str, ccols: list[str], pt: str, pcols: list[str], status: str) -> Link:
    link = Link(ct, display(ccols), pt, display(pcols), status=status)
    link.child_columns, link.parent_columns = list(ccols), list(pcols)
    return link


def _score(db: Database, ct: Table, ccols: list[str], pt: Table, pcols: list[str], whole):
    con = db.con
    child = (f"SELECT DISTINCT {tuple_text('t', ccols)} AS v FROM {ct.sql} t WHERE {not_null('t', ccols)}")
    parent = (f"SELECT DISTINCT {tuple_text('p', pcols)} AS v FROM {pt.sql} p WHERE {not_null('p', pcols)}")
    cd, blank = con.execute(f"SELECT count(*), count(*) FILTER (WHERE {blank_part('v')}) FROM ({child})").fetchone()
    pd = con.execute(f"SELECT count(*) FROM ({parent})").fetchone()[0]
    found, meant = con.execute(f"SELECT count(*), count(*) FILTER (WHERE {blank_part('v')}) FROM ({child}) c WHERE c.v IN ({parent})").fetchone()
    cd -= blank - meant  # a blank part that the parent has as well belongs to the key
    if cd == 0:
        return None
    evidence = []
    if pt.sampled and whole is not None:
        on_server, note = whole.combinations(ct.name, ccols, pt.name, pcols)
        if on_server is not None:
            found = on_server
        pd = max(pd, pt.estimated_rows or 0)
        if note:
            evidence.append(note)
    share = found / cd
    score = round(0.5 * share + 0.3 + 0.1 + 0.1 * (1.0 if cd <= max(pd, 1) else 0.5), 3)
    evidence.insert(0, f"{found:,} of {n_of(cd, 'different combination')} ({percent(share)}) are found in "
                       f"{pt.name}{display(pcols)}")
    evidence += [f"name: {ct.name} holds every column of {pt.name}'s key {display(pcols)}, under the same names",
                 f"{n_of(cd, 'different combination')} here, {n_of(pd, 'key')} there"]
    match = {"child_distinct": cd, "parent_distinct": pd, "matched_distinct": found, "containment": rnd(share, 4),
             "after_trim_and_case": rnd(share, 4), "after_leading_zeros": rnd(share, 4)}
    return score, evidence, match


# ------------------------------------------------------------------ health

def orphan_sql(db: Database, link: Link, child_key: str | None) -> str:
    from .sqltext import sql_name, sql_not_blank, sql_table

    def pairs(key: list[str]) -> str:
        return " AND ".join(f"p.{sql_name(p)} = c.{sql_name(c)}" for c, p in zip(link.child_columns, key))

    order = sql_name(child_key) if child_key else ", ".join(f"c.{sql_name(c)}" for c in link.child_columns)
    order = f"c.{order}" if child_key else order
    return "\n".join([
        "SELECT c.*",
        f"FROM {sql_table(link.child_table)} c",
        "WHERE " + " AND ".join(f"c.{sql_name(c)} IS NOT NULL" for c in link.child_columns),
        *(f"  AND {sql_not_blank(c, 'c.')}" for c in map(db.table(link.child_table).column, link.child_columns) if link.blank and c.is_text),
        *(f"  AND NOT EXISTS (SELECT 1 FROM {sql_table(t)} p WHERE {pairs(cols)})" for t, cols in [(link.parent_table, link.parent_columns), *link.other_parts]),
        f"ORDER BY {order};",
    ])


def check(db: Database, link: Link, include_values: bool, child_key: str | None) -> dict:
    """Orphans, cardinality and coverage for a link of more than one column."""
    from .dbsource import LookupFailed
    from .filesource import fill
    from .health import without_blank

    con = db.con
    ct, pt = db.table(link.child_table), db.table(link.parent_table)
    if child_key is not None and not _has_columns(ct, [child_key]):
        child_key = None
    cv = tuple_text("t", link.child_columns)
    complete = not_null("t", link.child_columns)
    total, nn = con.execute(f"SELECT count(*), count(*) FILTER (WHERE {complete}) FROM {ct.sql} t").fetchone()
    h = {
        "child_rows": total,
        "child_nulls": total - nn,
        "orphans": {"rows": 0, "share": rnd(0.0) if nn else None, "distinct_values": 0, "samples": [],
                    "fixed_by_trim_and_case": 0, "fixed_by_leading_zeros": 0, "child_key": child_key,
                    "rows_by_key": [], "sql": None},
        "cardinality": None,
        "optional": total - nn > 0,
        "children_per_parent": None,
        "join_coverage": {"parent_keys": 0, "parents_with_children": 0, "share": None},
        "self_reference": False,
        "self_pointing_rows": None,
        "sampled": {"child": ct.sampled is not None, "parent": pt.sampled is not None},
    }
    o = h["orphans"]
    keys = [pt.column(c) for c in link.parent_columns]
    same = tuple_text("t", link.child_columns, keys)
    parent_set = (f"SELECT DISTINCT {tuple_text('p', link.parent_columns, keys)} AS v FROM {pt.sql} p "
                  f"WHERE {not_null('p', link.parent_columns)}")
    missing = None
    if pt.sampled is not None and db.remote is not None:
        o["checked"] = True
        o["checked_on_server"] = db.kind_of_remote == "server"
        o["checked_in_full_file"] = db.kind_of_remote == "file"
        o["estimated_rows"] = None
        h["join_coverage"] = used_keys(pt, None)
        if not db.remote.has_index_on(pt.name, link.parent_columns):
            reason = (f"{pt.name} was read as a sample and has no index on {display(link.parent_columns)}, so looking "
                      f"the combinations up would scan the whole table on the server; use --full to count orphans")
            o.update(rows=None, share=None, checked=False, not_checked_reason=reason, sql=orphan_sql(db, link, child_key),
                     suggested_index=db.remote.index_suggestion(pt.name, link.parent_columns))
            return h
        tuples = [r[0] for r in con.execute(f"SELECT DISTINCT {cv} FROM {ct.sql} t WHERE {complete}").fetchall()]
        try:
            found = db.remote.lookup_tuples(pt.name, link.parent_columns, [v.split(SEP) for v in tuples])
        except LookupFailed as exc:
            o.update(rows=None, share=None, checked=False, not_checked_reason=f"the lookup {db.remote.where} failed: {exc}",
                     sql=orphan_sql(db, link, child_key), suggested_index=None)
            return h
        found_v = {SEP.join(t) for t in found}
        missing = [v for v in tuples if v not in found_v]
        link.missing = missing = missing if link.declared else [v for v in missing if all(x.strip(" ") for x in v.split(SEP))]
        blank = [v for v in tuples if v not in found_v and v not in set(missing)]
    fill(con, "__rp_cmissing", missing or [])
    try:
        if missing is None:
            con.execute(f"INSERT INTO __rp_cmissing SELECT DISTINCT {cv} FROM {ct.sql} t WHERE {complete} "
                        f"AND {same} NOT IN ({parent_set})")
            blank = [] if link.declared else [r[0] for r in con.execute(f"DELETE FROM __rp_cmissing WHERE {blank_part('v')} RETURNING v").fetchall()]
        if blank:
            fill(con, "__rp_cblank", blank)
            link.blank = con.execute(f"SELECT count(*) FROM {ct.sql} t WHERE {complete} AND {cv} IN (SELECT v FROM __rp_cblank)").fetchone()[0]
            complete += f" AND {cv} NOT IN (SELECT v FROM __rp_cblank)"
            nn, h["child_nulls"], h["optional"] = nn - link.blank, h["child_nulls"] + link.blank, True
            without_blank(link)
        nowhere = "SELECT v FROM __rp_cmissing"
        if others := other_parts(db, link):
            gone = [r[0] for r in con.execute(nowhere).fetchall()]
            there = found_elsewhere(db, link, others, gone, cv, lambda keys: (tuple_text("t", link.child_columns, keys), tuple_text("p", [k.name for k in keys], keys)))
            if there:
                link.missing = [v for v in gone if v not in there]
                fill(con, "__rp_elsewhere", there)
                nowhere += " WHERE v NOT IN (SELECT v FROM __rp_elsewhere)"
                rows = con.execute(f"SELECT count(*) FROM {ct.sql} t WHERE {complete} AND {cv} IN (SELECT v FROM __rp_elsewhere)").fetchone()[0]
                o["in_other_parts"] = {"rows": rows, "tables": [t for t, _ in link.other_parts]}
        bad = f"SELECT t.*, {cv} AS __v FROM {ct.sql} t WHERE {complete} AND {cv} IN ({nowhere})"
        orphans, distinct = con.execute(f"SELECT count(*), count(DISTINCT __v) FROM ({bad})").fetchone()
        o.update(rows=orphans, share=rnd(orphans / nn) if nn else None, distinct_values=distinct,
                 sql=orphan_sql(db, link, child_key) if orphans else None)
        if missing is not None and ct.sampled is not None and ct.estimated_rows and nn:
            o["estimated_rows"] = int(round(orphans / nn * ct.estimated_rows))
        if orphans and include_values:
            o["samples"] = [{"value": json_value(display(v.split(SEP))), "count": n} for v, n in con.execute(
                f"SELECT __v, count(*) AS n FROM ({bad}) GROUP BY 1 ORDER BY n DESC, 1 LIMIT {ORPHAN_SAMPLES}"
            ).fetchall()]
            if child_key is not None:
                k = qi(child_key)
                o["rows_by_key"] = [{"key": json_value(kv), "value": display(v.split(SEP))} for kv, v in con.execute(
                    f"SELECT {k}, __v FROM ({bad}) ORDER BY TRY_CAST(CAST({k} AS VARCHAR) AS DOUBLE) NULLS LAST, "
                    f"CAST({k} AS VARCHAR) LIMIT {ORPHAN_ROW_SAMPLES}").fetchall()]
        good = f"{cv} NOT IN (SELECT v FROM __rp_cmissing)"
        mn, avg, mx, with_children = con.execute(
            f"SELECT min(n), avg(n), max(n), count(*) FROM (SELECT {same} AS v, count(*) AS n FROM {ct.sql} t "
            f"WHERE {complete} AND {good} GROUP BY 1)").fetchone()
        if with_children:
            h["children_per_parent"] = {"min": mn, "avg": rnd(avg, 3), "max": mx}
            h["cardinality"] = "1:1" if (mx or 0) <= 1 else "1:N"
        if pt.sampled is None:
            parent_keys = con.execute(f"SELECT count(*) FROM ({parent_set})").fetchone()[0]
            h["join_coverage"] = {"parent_keys": parent_keys, "parents_with_children": with_children or 0,
                                  "share": rnd((with_children or 0) / parent_keys) if parent_keys else None}
        else:
            h["join_coverage"] = used_keys(pt, with_children if ct.sampled is None else None)
    finally:
        for tmp in ("__rp_cmissing", "__rp_cblank", "__rp_elsewhere"):
            con.execute(f"DROP TABLE IF EXISTS {tmp}")
    return h


def missing_rows_query(db: Database, link: Link) -> str:
    """For --orphans-out: the full rows of a composite link's orphans (fills __rp_cmissing first)."""
    con = db.con
    ct, pt = db.table(link.child_table), db.table(link.parent_table)
    cv = tuple_text("t", link.child_columns)
    complete = not_null("t", link.child_columns)
    from .filesource import fill

    fill(con, "__rp_cmissing", link.missing or [])
    if link.missing is None:
        keys = [pt.column(c) for c in link.parent_columns]
        parent = (f"SELECT {tuple_text('p', link.parent_columns, keys)} FROM {pt.sql} p "
                  f"WHERE {not_null('p', link.parent_columns)}")
        con.execute(f"INSERT INTO __rp_cmissing SELECT DISTINCT {cv} FROM {ct.sql} t WHERE {complete} "
                    f"AND {tuple_text('t', link.child_columns, keys)} NOT IN ({parent}){f' AND NOT {blank_part(cv)}' if link.blank else ''}")
    return f"SELECT t.* FROM {ct.sql} t WHERE {complete} AND {cv} IN (SELECT v FROM __rp_cmissing)"
