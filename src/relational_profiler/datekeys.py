"""Dates as keys: tables with one row per day (a calendar, daily rates), and the links from other dates to them.

Dates overlap by chance even more than whole numbers do: two tables that cover the same year hold the same days. So a
link between dates is never made from the values alone. Only a calendar is linked by itself. Any other table with one row
per day (daily sales, daily rates) is "possible" at most: it often lacks the last days because it is filled later, and that
is no broken data. Links that are declared, or accepted in the links file, are checked whatever the table is.
"""

from __future__ import annotations

import re

from .loader import Column, Database, Table, as_text, qi
from .messy import DATEISH
from .names import name_support, normalize, singular
from .util import n_of, percent, rnd

DATE_KINDS = ("date", "timestamp")
CALENDAR_WORDS = {"calendar", "kalender", "calendrier", "calendario"}
# the names of what a calendar says about each day (month, day_of_week, is_holiday, fiscal_year) are made of these words
DAY_FACTS = {"year", "month", "week", "weekday", "quarter", "day", "weekend", "holiday", "workday", "semester", "season"}
FACT_WORDS = DAY_FACTS | {
    "of", "in", "is", "name", "number", "num", "no", "nr", "index", "id", "key", "code", "short", "long", "abbr", "label", "text",
    "description", "note", "comment", "date", "start", "end", "first", "last", "previous", "next", "half", "fiscal", "iso", "business",
    "working", "trading", "bank", "public", "school", "leap", "type"}
JOINED = re.compile(r"(day|week|month|quarter|year)(of|in|name|number|num|no|day|week|month|quarter|year)+")  # dayofweek, monthname
DAILY_WORDS = {"daily", "day", "date"}  # in the name of a table with one row per day
MIN_DAYS = 7  # rows before "one row per day" can be seen in the data
DENSE = 0.6  # the share of days between the first and the last that have a row: with working days only it is 0.71
MIN_OVERLAP = 0.9
SAME_NAME_MIN_OVERLAP = 0.7
FEW_MISSING = 2  # in a small table, one or two wrong days are more than a tenth
MIN_DIFFERENT = 3  # different days in the column
CALENDAR = 0.75
POSSIBLE = 0.50
WHAT = {"calendar": "is a calendar", "daily": "has one row per day", "dense": "has one row per day",
        "declared": "has this date as its declared primary key"}


def holds_dates(c: Column) -> bool:
    """Read as dates, or text that is written like dates but was kept as text."""
    return c.kind in DATE_KINDS or c.dateish


def is_birth_date(c: Column) -> bool:
    return (c.personal_data or {}).get("kind") == "date_of_birth"


def mark_id_dates(db: Database) -> None:
    """Text columns named like a key (day_id, date_key) are not read as dates; note which of them hold nothing else."""
    for t in db.tables:
        for c in t.columns:
            size = (c.profile or {}).get("length") or {}
            if c.kind == "text" and c.id_like and size.get("min") == size.get("max") == 10:
                seen = db.con.execute(f"SELECT {qi(c.name)} FROM {t.sql} WHERE {qi(c.name)} IS NOT NULL LIMIT 1000").fetchall()
                c.dateish = bool(seen) and all(DATEISH.match(r[0]) for r in seen)


def whole_days(db: Database, t: Table, c: Column) -> bool:
    """No value has a time other than midnight."""
    if c.kind != "timestamp":
        return True
    q = qi(c.name)
    return not db.con.execute(f"SELECT 1 FROM {t.sql} WHERE {q} <> date_trunc('day', {q}) LIMIT 1").fetchall()


def _fact(t: Table, c: Column) -> bool | None:
    """True: the column says something about the day itself (month, is_holiday). None: a remark, or yes or no, which says
    nothing about the table. False: anything else, such as an amount."""
    words = [singular(w) for w in normalize(t.said[c.name]).split("_")]
    if all(w in FACT_WORDS or w.isdigit() or JOINED.fullmatch(w) for w in words):
        return True if any(w in DAY_FACTS or JOINED.fullmatch(w) for w in words) else None
    return None if c.kind == "boolean" else False


def _is_calendar(t: Table, key: Column, words: list[str], dense: bool) -> bool:
    """Named like a calendar, or it holds only facts about the day. daily_sales (day, month, weekday, revenue) is none."""
    if words and words[-1] in CALENDAR_WORDS or words in (["date"], ["day"]) and normalize(t.name) not in ("date", "dates", "day", "days"):
        return True  # calendar, fiscal_calendar, dim_date
    others = [c for c in t.columns if c is not key]
    if set(words) & CALENDAR_WORDS or words in (["date"], ["day"]):  # calendar_us; calendar_sales and days may hold amounts
        return not any(c.kind in ("integer", "decimal") and _fact(t, c) is False for c in others)
    facts = [_fact(t, c) for c in others]
    return dense and False not in facts and facts.count(True) >= 2


def _called(t: Table) -> list[str]:
    words = [singular(w) for w in re.sub("^dim(?=date|day|calendar)|(?<=date|.day)dim$", "", normalize(t.name)).split("_")]
    return [w for w in words if w not in ("dim", "tbl", "table", "lookup", "ref") and not w.isdigit()]


def is_calendar_of(t: Table, c: Column) -> bool:
    """The same for a table whose key holds days written as numbers (20250314)."""
    return _is_calendar(t, c, _called(t), dense=True)


def day_table(db: Database, t: Table, c: Column) -> str | None:
    """What a table with this date as its key is: a "calendar", "daily" (its name says so), "dense" (only the data says so:
    nearly every day has a row), or None, not a table about days. c: a column without repeated or empty values."""
    if not holds_dates(c) or not whole_days(db, t, c):
        return None
    words = _called(t)
    if _is_calendar(t, c, words, dense=False):
        return "calendar"
    first, last, rows = db.con.execute(
        f"SELECT min(d), max(d), count(d) FROM (SELECT TRY_CAST({qi(c.name)} AS DATE) AS d FROM {t.sql})").fetchall()[0]
    if rows < MIN_DAYS or rows / ((last - first).days + 1) < DENSE:
        return None
    if _is_calendar(t, c, words, dense=True):
        return "calendar"
    return "daily" if set(words) & DAILY_WORDS else "dense" if c.position == 0 else None


def date_links(db: Database, keys: dict, named: list[tuple], ignored, whole, computed: dict) -> None:
    """Add the links between dates to `computed` (see keys.find_links). named: declared and accepted links, which are
    compared whatever they are."""
    chosen = {t: next((k for k in ks if k.chosen), None) for t, ks in keys.items()}
    parents = []
    for t in db.tables:
        k = chosen.get(t.name)
        if k is None or not holds_dates(c := t.column(k.column)) or is_birth_date(c) or ignored(t.name, c.name):
            continue
        declared = k.declared and k.day_table in (None, "dense") and whole_days(db, t, c)
        what = "declared" if declared else k.day_table
        if what:
            parents.append((t, c, what))
    for ct in db.tables:
        for cc in ct.columns:
            wanted = [(db.table(d[2]), db.table(d[2]).column(d[3]), None) for d in named if d[:2] == (ct.name, cc.name)]
            wanted = [w for w in wanted if holds_dates(cc) or holds_dates(w[1])]
            if parents and holds_dates(cc) and cc.non_null and not is_birth_date(cc) and not ignored(ct.name, cc.name) \
                    and whole_days(db, ct, cc):
                own = chosen.get(ct.name)
                own = own if own and own.column == cc.name else None
                for p in parents:
                    # rates.rate_date is a key itself: it can only refer to the calendar, and the calendar to nothing
                    if p[0].name != ct.name and (own is None or (p[2] == "calendar" and own.day_table != "calendar")) \
                            and not any(w[1] is p[1] for w in wanted):
                        wanted.append(p)
            for pt, pc, what in wanted:
                key = (ct.name, cc.name, pt.name, pc.name)
                comp = _compare(db, ct, cc, pt, pc, what, whole)
                if comp and (key not in computed or computed[key]["score"] < comp["score"]):
                    computed[key] = comp


def _compare(db: Database, ct: Table, cc: Column, pt: Table, pc: Column, what: str | None, whole) -> dict | None:
    v, k = as_text(cc, pc)(""), as_text(pc, cc)("")
    if pt.sampled and k != f"CAST({qi(pc.name)} AS VARCHAR)":
        return None  # the lookups in the full key compare the values as they were read
    cd, e = db.con.execute(
        f"SELECT count(*), count(*) FILTER (WHERE v IN (SELECT {k} FROM {pt.sql} WHERE {qi(pc.name)} IS NOT NULL)) "
        f"FROM (SELECT DISTINCT {v} AS v FROM {ct.sql} WHERE {qi(cc.name)} IS NOT NULL)").fetchall()[0]
    pd, note = pc.distinct, None
    if pt.sampled and whole is not None:
        if what not in (None, "declared") and whole.is_key(pt.name, [pc.name]) is False:
            return None  # a row per day in the rows that were read, and more in the others
        found, note = whole.values(ct.name, cc.name, pt.name, pc.name)
        e, pd = e if found is None else found, max(pd, pt.estimated_rows or 0)
    if not cd or (not e and what):
        return None
    share = e / cd
    ns, nreason = name_support(ct.name, cc.name, pt.name, pc.name)
    same_name = normalize(cc.name) == normalize(pc.name)
    fits = share >= (SAME_NAME_MIN_OVERLAP if same_name else MIN_OVERLAP) or (
        what == "calendar" and cd - e <= FEW_MISSING and share >= SAME_NAME_MIN_OVERLAP)
    enough = cd >= MIN_DIFFERENT
    guard = reason = None
    if what is None:  # declared, or accepted in the links file
        score = 0.5 * share + 0.3 * ns + 0.2
    elif what == "calendar" and fits and enough:
        score = CALENDAR - 0.3 * (1 - share)
    elif share < SAME_NAME_MIN_OVERLAP:
        return None
    else:
        score, reason = POSSIBLE * share, "dates, which overlap by chance"
        guard = ("held back: two columns of dates often hold the same days by chance, and "
                 + (f"{pt.name} is no calendar" if what != "calendar" else f"only {n_of(cd, 'different day')} can be compared"
                    if not enough else f"{percent(1 - share)} of the days are missing there")
                 + f"; the score is at most {POSSIBLE:.2f}")
    evidence = [f"{e:,} of {n_of(cd, 'different value')} ({percent(share)}) are found in {pt.name}.{pc.name}"]
    evidence += [note] if note else []
    if what:
        evidence.append(f"{pt.name} {WHAT[what]}, and {pc.name} is its key")
    evidence += [f"name: {nreason}", "type: both hold dates" if holds_dates(cc) and holds_dates(pc) else "type: one holds dates, the other not",
                 f"{n_of(cd, 'different value')} here, {n_of(pd, 'key')} there"] + ([guard] if guard else [])
    return {"score": rnd(score, 3), "evidence": evidence, "guard": guard, "reason": reason, "overlap": share, "name": ns,
            "held": what not in (None, "calendar"),  # possible at most, also with a low --min-score
            "parts": {"overlap": rnd(share, 4), "name": rnd(ns, 3), "type": 1.0, "distinct_ratio": 1.0 if cd <= pd else 0.5},
            "match": {"child_distinct": cd, "parent_distinct": pd, "matched_distinct": e, "containment": rnd(share, 4),
                      "after_trim_and_case": rnd(share, 4), "after_leading_zeros": rnd(share, 4)}, "parent_ref": None}
