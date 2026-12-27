"""explore: charts and statistics for every column, how columns go together, and what the tables say across their links.

This module works out the numbers (one dict, Explore.data); statistics_html.py draws them. Personal data is left out of
the comparisons between columns, and with mask_pii it is counted and nothing else. Across tables, rows are only followed
from child to parent, along accepted links to a unique key, so a row is never counted twice.
"""

from __future__ import annotations

import datetime as _dt
import math
import os
from pathlib import Path

from . import __version__
from .columns import IN_USE, from_number, number_expr
from .composite import not_null, tuple_text
from .loader import WIDE, Column, Database, Table, qi, stack
from .notebook import Shown, counted
from .names import normalize, table_stems
from .pii import counts as pii_counts
from .pii import values_hidden
from .result import TOOL_URL, personal_data_findings, source_info, write_text
from .session import ReadHow, Session, config_for, open_data
from .util import joined, json_value, n_of, percent, personal_notice, rnd

BINS = 20  # about this many bars in a distribution
COMMON = 8  # common values shown per column
PATTERNS = 5
SOME_ROWS = 5_000  # random rows that show whether a column has common patterns at all
RELATION_ROWS = 50_000  # how columns go together is worked out on at most this many random rows
MAX_NUMBERS, MAX_CATEGORIES = 30, 20  # columns of a table compared with each other
MAX_GROUPS = 30  # a column with more different values is not a category
MIN_ROWS = 30  # fewer rows say nothing about how columns go together
MIN_STRENGTH = 0.3
MAX_RELATIONS, MAX_RELATION_CHARTS = 12, 3  # listed per table; drawn per table
MAX_ACROSS = 16  # charts of a number by a linked table's category
GROUPS_SHOWN = 10

ADDS_UP = ("total", "amount", "amt", "revenue", "sales", "subtotal", "sum", "paid", "spend", "spent", "cost", "profit", "fee",
           "freight", "value", "quantity", "qty", "units", "hours", "minutes", "points", "wins")
CATEGORY_WORDS = ("category", "type", "segment", "status", "country", "region", "department", "method", "class", "group", "genre",
                  "state", "channel", "kind", "level", "city", "brand", "gender", "language")
LABEL_WORDS = ("name", "title", "label", "description")


def explore(path: str | os.PathLike, *, include_values: bool = True, mask_pii: bool = False, tips: bool = True, name: str | None = None,
            config: str | os.PathLike | bool | None = None, schema: str | list[str] | None = None,
            sample: int | None = None, sample_method: str = "first", full: bool = False, max_rows: int | None = None,
            timeout: float | None = None, progress=None, generated_at: str | None = None) -> Explore:
    """Charts and statistics for the same inputs as profile(): a folder, a file, a database URL or DataFrames.

    The options mean the same as in profile(). include_values=False leaves out every text value (common values and the
    names of categories); numbers and dates keep their distributions. mask_pii=True shows no values and no charts of
    personal-data columns. Passwords and keys are never shown. Returns an Explore: write_html(), html(), data.
    """
    cfg = config_for(path, config)
    how = ReadHow(schema, sample, sample_method, full, False, max_rows, timeout)
    with open_data(path, how, cfg, ["read", "columns", "links", "orphans", "statistics"], progress=progress, name=name,
                   include_values=include_values, mask_pii=mask_pii) as s:
        return look(s, {"include_values": include_values, "mask_pii": mask_pii, "tips": tips}, generated_at)


def look(s: Session, settings: dict, generated_at: str | None = None) -> Explore:
    """The statistics of data that is open."""
    s.steps.start("statistics")
    tables = [_table(s, t) for t in s.db.each_table()]
    across, db = _across(s), s.db
    flags = personal_data_findings(s.pii, names_fail=bool(s.cfg and s.cfg.pii_names_fail))
    return Explore({
        "tool": {"name": "relational-profiler", "version": __version__, "url": TOOL_URL},
        "generated_at": generated_at or _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat(),
        "source": source_info(s), "settings": settings,
        "summary": {"tables": len(tables), "columns": sum(len(t["columns"]) for t in tables),
                    "rows": sum(t["rows"] for t in tables), "links": sum(1 for l in s.links if l.accepted),
                    "sampled_tables": sum(1 for t in tables if t["sample"]), **pii_counts(db, s.pii, settings["include_values"])},
        "tables": tables, "across": across, "findings": flags, "skipped": list(db.skipped), "notes": list(db.notes)})


class Explore(Shown):
    """The result of explore(): data (plain dicts and lists), html(), write_html(), and show() in a notebook."""

    def __init__(self, data: dict):
        self.data = data

    def __repr__(self) -> str:
        s = self.data["summary"]
        return f"<Explore of {self.data['source']['name']}: {counted((s['tables'], 'table'), (s['columns'], 'column'), (s['rows'], 'row'), (s['links'], 'link'))}>"

    def _summary(self) -> dict:
        from .page import meta_line

        d, s = self.data, self.data["summary"]
        notes = [("Note", f"{t['name']}.{c['name']}: {x}") for t in d["tables"] for c in t["columns"] for x in c["notes"]]
        shown = personal_notice(s["personal_data_shown"])
        notes = [("Note", shown)] * bool(shown) + notes
        return {"title": d["source"]["name"], "meta": meta_line(d), "items": notes,
                "tiles": [("Tables", f"{s['tables']:,}", n_of(s["rows"], "row"), ""), ("Columns", f"{s['columns']:,}", "", ""),
                          ("Links between tables", f"{s['links']:,}", "", ""),
                          ("Personal data", f"{s['personal_data_columns']:,}", "columns" + ("" if shown else ", no values shown"), "")],
                "hint": "<code>.show()</code> for the charts and statistics, <code>.write_html('explore.html')</code> to keep them"}

    def _page(self) -> str:
        return self.html()

    def html(self) -> str:
        from .statistics_html import render

        return render(self.data)

    def write_html(self, path) -> Path:
        return write_text(path, self.html())


# ------------------------------------------------------------------ one table

def _table(s: Session, t: Table) -> dict:
    db = s.db
    linked = {c for l in s.links if l.accepted and l.child_table == t.name for c in (l.child_columns or [l.child_column])}
    keys = set(s.composite[t.name].columns) if t.name in s.composite else {s.chosen.get(t.name)}
    patterns = _patterns(db, t, [c for c in t.columns if c.is_text and c.distinct > 1 and s.include_values and not values_hidden(c, t.name, db)])
    columns = [_column(s, t, c, "key" if c.name in keys else "link" if c.name in linked else None, patterns.get(c.name)) for c in t.columns]
    relations, compared = _relations(s, t, columns)
    return {
        "name": t.name, "rows": t.row_count, "estimated_rows": t.estimated_rows, "sample": t.sampled,
        "key": sorted(k for k in keys if k), "columns": columns,
        "missing": _missing(db, t), "same_rows": _same_rows(db, t), "relations": relations, "compared": compared,
    }


def _same_rows(db: Database, t: Table) -> int | None:
    """Rows that are an exact copy of another one. A table with a column that is different in every row, or a key of several, cannot have any."""
    if not t.row_count or t.several and t.several.unique or any(c.profile and c.profile["unique"] and not c.profile["nulls"] for c in t.columns):
        return None
    return t.row_count - db.con.execute(f"SELECT count(*) FROM (SELECT DISTINCT * FROM {t.sql})").fetchone()[0]


def _missing(db: Database, t: Table, most: int = 8) -> list[dict]:
    """Which columns are empty together: [{"columns": [...], "rows": n}], the most frequent first."""
    some = [c.name for c in t.columns if 0 < c.profile["nulls"] < t.row_count]
    if not some:
        return []
    flags = joined([f"CASE WHEN {qi(c)} IS NULL THEN '1' ELSE '0' END" for c in some], " || ")
    rows = db.con.execute(f"SELECT {flags} AS p, count(*) AS n FROM {t.sql} GROUP BY 1 ORDER BY 2 DESC, 1").fetchall()
    return [{"columns": [c for c, x in zip(some, p) if x == "1"], "rows": n} for p, n in rows if "1" in p][:most]


# ------------------------------------------------------------------ one column

def _column(s: Session, t: Table, c: Column, role: str | None, patterns: list[dict] | None) -> dict:
    p, rows = c.profile, t.row_count
    if role is None and c.id_like:
        role = "identifier"
    out = {"name": c.name, "type": c.type, "role": role, "rows": rows, "empty": p["nulls"], "distinct": p["distinct"],
           "personal": c.personal_data["label"] if c.personal_data else None, "hidden": values_hidden(c, t.name, s.db), "number": None, "time": None, "text": None,
           "chart": None, "common": None, "notes": []}
    filled = rows - p["nulls"]
    notes = out["notes"]
    if not rows:
        return out
    if not filled:
        notes.append("Always empty")
        return out
    if p["nulls"] / rows >= 0.5:
        notes.append(f"Mostly empty: {share_of(p['nulls'], rows)} of the rows have no value")
    if out["hidden"]:
        return out  # counted, and nothing else
    values = s.include_values
    if p["distinct"] == 1:
        notes.append("Always the same value")
    elif c.kind in ("integer", "decimal") and not c.is_text and not c.id_like:
        out["number"], out["chart"] = _number(s.db, t, c, notes)
    elif c.kind in ("date", "timestamp"):
        out["time"], out["chart"] = _time(s.db, t, c, notes)
    if c.is_text or c.id_like or c.kind == "boolean" or p["distinct"] == 1:
        if p["distinct"] < filled or p["distinct"] == 1:
            out["common"] = _common(s.db, t, c, notes, values)
        if c.is_text and p["length"]:
            out["text"] = {**p["length"], "patterns": patterns}
            if role is None and p["distinct"] > MAX_GROUPS and p["length"]["min"] < p["length"]["max"]:
                out["chart"] = _lengths(s.db, t, c)
    if filled > 1 and p["distinct"] == filled and role != "key" and c.kind in ("text", "integer"):
        notes.append("Every value is different")
    return out


def share_of(n: float, of: float) -> str:
    return percent(n / of if of else 0)


TOO_LARGE = 1e150  # the square of such a number does not fit in a DOUBLE


def _real(c: Column) -> str:
    """number_expr without what would spoil every statistic: days that are none, and numbers of the size of the largest DOUBLE."""
    x = number_expr(c)
    if c.kind in ("date", "timestamp"):
        return f"CASE WHEN {IN_USE.format(qi(c.name))} THEN {x} END" if c.low.year < 1000 or c.high.year > 2199 else x
    return f"CASE WHEN abs({x}) < {TOO_LARGE!r} THEN {x} END" if max(abs(c.low), abs(c.high)) >= TOO_LARGE else x


def _number(db: Database, t: Table, c: Column, notes: list[str]) -> tuple[dict | None, dict | None]:
    ok = f"FROM (SELECT {_real(c)} AS x FROM {t.sql}) WHERE x IS NOT NULL"
    n, lo, hi, mean, sd, q, zeros, negative = db.con.execute(
        f"SELECT count(*), min(x), max(x), avg(x), stddev_samp(x), quantile_cont(x, [0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99]), "
        f"count(*) FILTER (WHERE x = 0), count(*) FILTER (WHERE x < 0) {ok}").fetchone()
    if not n or lo == hi:
        return None, None
    p1, p5, q1, median, q3, p95, p99 = q
    skew = None
    if n > 2 and sd:  # worked out on values scaled to the average, so that large numbers lose nothing
        m3 = db.con.execute(f"SELECT avg(((x - {mean!r}) / {sd!r}) ** 3) {ok}").fetchone()[0]
        skew = m3 * n * n / ((n - 1) * (n - 2))
    low, high = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
    outliers = db.con.execute(f"SELECT count(*) {ok} AND (x < {low!r} OR x > {high!r})").fetchone()[0] if q3 > q1 else 0
    stats = {"count": n, "min": lo, "max": hi, "mean": mean, "std": sd, "skew": skew, "p5": p5, "q1": q1, "median": median, "q3": q3,
             "p95": p95, "zeros": zeros, "negative": negative, "outliers": outliers}
    if zeros / n >= 0.5:
        notes.append(f"{share_of(zeros, n)} of the values are 0")
    elif skew is not None and abs(skew) >= 2:
        few, pull = ("large", "up") if skew > 0 else ("small", "down")
        notes.append(f"Very uneven: a few {few} values pull the average {pull}, so the middle value ({_short(median)}) says more "
                     f"than the average ({_short(mean)})")
    if outliers and outliers / n <= 0.05:
        notes.append(f"{n_of(outliers, 'value')} far away from the rest")
    if n < c.non_null:
        notes.append(f"{n_of(c.non_null - n, 'value')} larger than {TOO_LARGE:g} left out here")
    whole = c.kind == "integer"
    from_, to = _without_tails(lo, hi, p1, p99)
    if to - from_ < 1e-300:
        return stats, None  # nearer to each other than a step can be
    step = _nice((to - from_) / BINS, whole)
    if whole and to - from_ <= 40:
        step = 1
    start = math.floor(from_ / step) * step
    bins = int((to - start) / step) + 1
    counts = _count_bins(db, f"SELECT x {ok}", start, step, bins)
    below = db.con.execute(f"SELECT count(*) {ok} AND x < {start!r}").fetchone()[0] if from_ > lo else 0
    return stats, {"kind": "numbers", "start": start, "step": step, "counts": counts, "each": whole and step == 1,
                   "below": below, "above": n - sum(counts) - below}


def _without_tails(lo: float, hi: float, p1: float, p99: float) -> tuple[float, float]:
    """The range to draw: without the outermost 1% where that would squeeze everything else into one bar."""
    middle = p99 - p1
    if middle <= 0:
        return lo, hi
    return (p1 if p1 - lo > 2 * middle else lo), (p99 if hi - p99 > 2 * middle else hi)


def _nice(step: float, whole: bool = False) -> float:
    """The next round step: 1, 2, 2.5, 5, 10, ..."""
    if whole and step <= 1:
        return 1
    size = 10.0 ** math.floor(math.log10(step))
    out = next(m * size for m in (1, 2, 2.5, 5, 10) if m * size >= step * 0.999 and (not whole or m * size == int(m * size)))
    return int(round(out)) if whole else out


def _count_bins(db: Database, values: str, start: float, step: float, bins: int) -> list[int]:
    counts = [0] * bins
    for b, n in db.con.execute(
            f"SELECT CAST(floor((x - {start!r}) / {step!r} + 1e-9) AS BIGINT), count(*) FROM ({values}) "
            f"WHERE x >= {start!r} AND x < {start + step * (bins + 1)!r} GROUP BY 1").fetchall():
        if 0 <= b < bins:
            counts[b] = n
    return counts


def _short(x: float) -> str:
    from .charts import number

    return number(x)


PERIODS = (("day", 1, 92), ("week", 7, 250), ("month", 30.4, 4400), ("year", 365.25, math.inf))  # up to so many days


def _time(db: Database, t: Table, c: Column, notes: list[str]) -> tuple[dict | None, dict | None]:
    x, q, real = number_expr(c), qi(c.name), _real(c)
    n, lo, hi, median, first, last, tails = db.con.execute(
        f"SELECT count({q}), min({x}), max({x}), quantile_cont({x}, 0.5), min({real}), max({real}), quantile_cont({real}, [0.01, 0.99]) FROM {t.sql}").fetchone()
    day = 1 if c.kind == "date" else 86400
    from_, to = (lo, lo) if first is None else _without_tails(first, last, *tails)
    unit = next(u for u, _, most in PERIODS if (to - from_) / day <= most)
    first, last = (_dt.date.fromisoformat(str(from_number(c, v))[:10]) for v in (from_, to))
    marks = _periods(first, last, unit)
    found = dict(db.con.execute(
        f"SELECT CAST(date_trunc('{unit}', {q}) AS DATE), count(*) FROM {t.sql} WHERE {q} IS NOT NULL GROUP BY 1").fetchall())
    counts = [found.get(m, 0) for m in marks]
    stats = {"min": from_number(c, lo), "median": from_number(c, median), "max": from_number(c, hi), "unit": unit,
             "empty_periods": counts.count(0), "periods": len(counts)}
    if 0 < counts.count(0) <= len(counts) / 2 and n >= 5 * len(counts):
        notes.append(f"No rows in {counts.count(0)} of {n_of(len(counts), unit)}")
    return stats, {"kind": "time", "unit": unit, "marks": [m.isoformat() for m in marks], "counts": counts,
                   "below": sum(k for d, k in found.items() if d < marks[0]),
                   "above": sum(k for d, k in found.items() if d > marks[-1])}


def _periods(first: _dt.date, last: _dt.date, unit: str) -> list[_dt.date]:
    d = {"day": first, "week": first - _dt.timedelta(first.weekday()), "month": first.replace(day=1),
         "year": first.replace(month=1, day=1)}[unit]
    out = []
    while d <= last:
        out.append(d)
        if d.year == _dt.MAXYEAR:
            break  # there is no next year
        if unit in ("day", "week"):
            d += _dt.timedelta(1 if unit == "day" else 7)
        elif unit == "month":
            d = (d.replace(day=28) + _dt.timedelta(4)).replace(day=1)
        else:
            d = d.replace(year=d.year + 1)
    return out


def _common(db: Database, t: Table, c: Column, notes: list[str], values: bool) -> list[dict] | None:
    q = qi(c.name)
    rows = db.con.execute(f"SELECT {q}, count(*) FROM {t.sql} WHERE {q} IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1 "
                          f"LIMIT {COMMON}").fetchall()
    filled = t.row_count - c.profile["nulls"]
    if len(rows) > 1 and rows[0][1] / filled >= 0.95:
        notes.append(f"Nearly always the same value: {share_of(rows[0][1], filled)} of the rows")
    if c.distinct > MAX_GROUPS and rows[0][1] < 0.02 * filled:
        return None  # no value stands out, so a list of some of them would say nothing
    return [{"value": json_value(v, 60), "rows": n} for v, n in rows] if values else None


def _patterns(db: Database, t: Table, cols: list[Column]) -> dict[str, list[dict]]:
    """What the values of text columns look like: A a capital, a a small letter, 9 a digit; ... for more of the same when lengths vary."""
    shape, short, out = "left(v, 40)", "p", {}
    for of, to in (("[0-9]", "9"), (r"\p{Lu}", "A"), (r"[\p{Ll}\p{Lo}]", "a")):
        shape = f"regexp_replace({shape}, '{of}', '{to}', 'g')"
    for letter in "Aa9":
        short = f"regexp_replace({short}, '{letter}{{2,}}', '{letter}\u2026', 'g')"

    def most_common(part: list[Column], rows: str) -> list[list[dict]]:
        vary = ", ".join(str(i) for i, c in enumerate(part) if c.profile["length"]["min"] != c.profile["length"]["max"]) or "-1"
        found: list[list[dict]] = [[] for _ in part]
        each = f"SELECT i, v, count(*) AS k FROM {stack([f'CAST({qi(c.name)} AS VARCHAR)' for c in part], rows)} WHERE v IS NOT NULL GROUP BY 1, 2"
        for i, x, n in db.con.execute(  # each value once: the patterns take most of the time
                f"SELECT i, CASE WHEN i IN ({vary}) THEN {short} ELSE p END AS x, sum(k) AS n FROM (SELECT i, {shape} AS p, k FROM ({each})) GROUP BY 1, 2 "
                f"QUALIFY row_number() OVER (PARTITION BY i ORDER BY n DESC, x) <= {PATTERNS} ORDER BY i, n DESC, x").fetchall():
            found[i].append({"pattern": x, "rows": n})
        return found

    for start in range(0, len(cols), WIDE):
        part = cols[start:start + WIDE]
        if t.row_count > 10 * SOME_ROWS:  # random keys and free text have no common form, and some of the rows show that
            some = f"(SELECT {', '.join(qi(c.name) for c in part)} FROM {t.sql} USING SAMPLE reservoir({SOME_ROWS} ROWS) REPEATABLE (7))"
            filled = db.con.execute(f"SELECT {', '.join(f'count({qi(c.name)})' for c in part)} FROM {some}").fetchall()[0]
            part = [c for c, x, n in zip(part, most_common(part, some), filled) if n < SOME_ROWS / 10 or sum(r["rows"] for r in x) >= 0.4 * n]
        # free text: no pattern says much
        out |= {c.name: x for c, x in zip(part, most_common(part, t.sql) if part else []) if x and sum(r["rows"] for r in x) >= 0.6 * c.non_null}
    return out


def _lengths(db: Database, t: Table, c: Column) -> dict:
    lo, hi = c.profile["length"]["min"], c.profile["length"]["max"]
    p1, p99 = db.con.execute(f"SELECT unnest(quantile_cont(length({qi(c.name)}), [0.01, 0.99])) FROM {t.sql}").fetchall()
    from_, to = _without_tails(lo, hi, p1[0], p99[0])
    step = 1 if to - from_ <= 40 else _nice((to - from_) / BINS, True)
    start = math.floor(from_ / step) * step
    values = f"SELECT CAST(length({qi(c.name)}) AS DOUBLE) AS x FROM {t.sql} WHERE {qi(c.name)} IS NOT NULL"
    counts = _count_bins(db, values, start, step, int((to - start) / step) + 1)
    return {"kind": "lengths", "start": start, "step": step, "counts": counts, "each": step == 1, "below": 0,
            "above": c.non_null - sum(counts)}


# ------------------------------------------------------------------ how the columns of a table go together

def _is_number(s: Session, t: Table, c: Column) -> bool:
    return (c.kind in ("integer", "decimal", "date", "timestamp") and not c.is_text and not c.id_like
            and (t.name, c.name) not in s.db.personal and c.distinct > 2)


def _is_category(s: Session, t: Table, c: Column) -> bool:
    """A few different values that come back again and again, and are not a key or a number; of people only those that may be shown, by their whole names."""
    at = (t.name, c.name)
    return ((c.is_text or c.kind == "boolean" or (c.kind == "integer" and c.distinct == 2)) and (at not in s.db.personal or c.full_names and at not in s.db.hidden)
            and 2 <= c.distinct <= MAX_GROUPS and c.distinct * 5 <= c.non_null and c.name != s.chosen.get(t.name))


def _relations(s: Session, t: Table, shown: list[dict]) -> tuple[list[dict], dict]:
    """The pairs of columns that go together, the strongest first, and what was compared.

    Number with number: Spearman's rank correlation. Category with category: Cramer's V, corrected for small tables
    (Bergsma 2013). Number by category: the correlation ratio, corrected in the same spirit (epsilon squared). A pair counts
    from a strength of 0.3, and only when chance alone would hardly give it."""
    db, links = s.db, {x["name"] for x in shown if x["role"] == "link"}
    numbers = [c for c in t.columns if c.name not in links and _is_number(s, t, c)][:MAX_NUMBERS]
    groups = [c for c in t.columns if c.name not in links and _is_category(s, t, c)][:MAX_CATEGORIES]
    if t.row_count < MIN_ROWS or len(numbers) + len(groups) < 2:
        return [], {"rows": 0, "columns": 0}
    part = f" USING SAMPLE reservoir({RELATION_ROWS} ROWS) REPEATABLE (42)" if t.row_count > RELATION_ROWS else ""
    cols = [f"{_real(c)} AS n{i}" for i, c in enumerate(numbers)] + \
           [f"CAST({qi(c.name)} AS VARCHAR) AS g{i}" for i, c in enumerate(groups)]
    db.con.execute(f"CREATE OR REPLACE TEMP TABLE __rp_pairs AS SELECT {', '.join(cols)} FROM {t.sql}{part}")
    n = min(t.row_count, RELATION_ROWS)
    try:
        found = _number_pairs(db, numbers) + _category_pairs(db, groups) + _number_by_category(db, numbers, groups)
        found.sort(key=lambda r: (-abs(r["strength"]), r["columns"]))
        found = found[:MAX_RELATIONS]
        for r in found[:MAX_RELATION_CHARTS]:
            r["chart"] = _relation_chart(s, r, numbers, groups)
    finally:
        db.con.execute("DROP TABLE __rp_pairs")
    return found, {"rows": n, "columns": len(numbers) + len(groups)}


def _rank(col: str) -> str:
    """The average rank, as pandas ranks ties."""
    return f"rank() OVER (ORDER BY {col}) + (count(*) OVER (PARTITION BY {col}) - 1) / 2.0"


def _number_pairs(db: Database, numbers: list[Column]) -> list[dict]:
    out, con = [], db.con
    whole = [i for i, c in enumerate(numbers) if not c.profile["nulls"]]
    values: dict[tuple, tuple] = {}
    pairs = [(i, j) for k, i in enumerate(whole) for j in whole[k + 1:]]
    if pairs:  # columns without empty values can be ranked once, for all pairs
        ranks = ", ".join(f"{_rank(f'n{i}')} AS n{i}" for i in whole)
        for start in range(0, len(pairs), 100):
            some = pairs[start:start + 100]
            row = con.execute(f"SELECT count(*), {', '.join(f'corr(n{i}, n{j})' for i, j in some)} "
                              f"FROM (SELECT {ranks} FROM __rp_pairs)").fetchone()
            values.update({p: (r, row[0]) for p, r in zip(some, row[1:])})
    for i in range(len(numbers)):
        for j in range(i + 1, len(numbers)):
            if (i, j) not in values:
                values[(i, j)] = con.execute(
                    f"SELECT corr(a, b), count(*) FROM (SELECT {_rank(f'n{i}')} AS a, {_rank(f'n{j}')} AS b FROM __rp_pairs "
                    f"WHERE n{i} IS NOT NULL AND n{j} IS NOT NULL)").fetchone()
    for (i, j), (r, n) in values.items():
        if r is not None and not math.isnan(r) and n >= MIN_ROWS and abs(r) >= max(MIN_STRENGTH, 3.5 / math.sqrt(n - 1)):
            out.append({"columns": [numbers[i].name, numbers[j].name], "measure": "Spearman's rank correlation",
                        "kind": "numbers", "strength": rnd(r), "rows": n})
    return out


def _category_pairs(db: Database, groups: list[Column]) -> list[dict]:
    out = []
    for i in range(len(groups)):
        for j in range(i + 1, len(groups)):
            cells = db.con.execute(f"SELECT g{i}, g{j}, count(*) FROM __rp_pairs WHERE g{i} IS NOT NULL AND g{j} IS NOT NULL "
                                   f"GROUP BY 1, 2").fetchall()
            left, right = {}, {}
            for a, b, k in cells:
                left[a], right[b] = left.get(a, 0) + k, right.get(b, 0) + k
            n, r, c = sum(left.values()), len(left), len(right)
            if n < MIN_ROWS or r < 2 or c < 2:
                continue
            chi2 = n * (sum(k * k / (left[a] * right[b]) for a, b, k in cells) - 1)
            freedom = (r - 1) * (c - 1)
            phi2 = max(0.0, chi2 / n - freedom / (n - 1))
            r2, c2 = r - (r - 1) ** 2 / (n - 1), c - (c - 1) ** 2 / (n - 1)
            v = math.sqrt(phi2 / min(r2 - 1, c2 - 1)) if min(r2, c2) > 1 else 0.0
            if v >= MIN_STRENGTH and _not_chance(chi2, freedom):
                out.append({"columns": [groups[i].name, groups[j].name], "measure": "Cram\u00e9r's V", "kind": "categories",
                            "strength": rnd(min(v, 1.0)), "rows": n})
    return out


def _number_by_category(db: Database, numbers: list[Column], groups: list[Column]) -> list[dict]:
    out = []
    for j, g in enumerate(groups):
        if not numbers:
            break
        parts = ", ".join(f"count(n{i}), avg(n{i}), var_pop(n{i})" for i in range(len(numbers)))
        rows = db.con.execute(f"SELECT {parts} FROM __rp_pairs WHERE g{j} IS NOT NULL GROUP BY g{j}").fetchall()
        for i, c in enumerate(numbers):
            some = [(n, m, v) for n, m, v in (r[3 * i:3 * i + 3] for r in rows) if n]
            n, k = sum(x[0] for x in some), len(some)
            if n < MIN_ROWS or k < 2 or n <= k:
                continue
            mean = sum(a * m for a, m, _ in some) / n
            between, inside = sum(a * (m - mean) ** 2 for a, m, _ in some), sum(a * v for a, _, v in some)
            if between + inside <= 0:
                continue
            eta2 = between / (between + inside)
            strength = math.sqrt(max(0.0, 1 - (1 - eta2) * (n - 1) / (n - k)))
            if strength >= MIN_STRENGTH and _not_chance(eta2 * (n - 1), k - 1):
                out.append({"columns": [c.name, g.name], "measure": "correlation ratio", "kind": "number by category",
                            "strength": rnd(strength), "rows": n})
    return out


def _not_chance(chi2: float, freedom: int) -> bool:
    return chi2 > freedom + 3.5 * math.sqrt(2 * freedom)


def _relation_chart(s: Session, r: dict, numbers: list[Column], groups: list[Column]) -> dict | None:
    con = s.db.con
    n_at, g_at = {c.name: f"n{i}" for i, c in enumerate(numbers)}, {c.name: f"g{i}" for i, c in enumerate(groups)}
    a, b = r["columns"]
    if r["kind"] == "numbers":  # how many rows fall in each square of a grid
        size, axes = 12, []
        for name in (a, b):
            col = next(c for c in numbers if c.name == name)
            lo, hi, p1, p99 = con.execute(f"SELECT min({n_at[name]}), max({n_at[name]}), quantile_cont({n_at[name]}, 0.01), "
                                          f"quantile_cont({n_at[name]}, 0.99) FROM __rp_pairs").fetchone()
            lo, hi = _without_tails(lo, hi, p1, p99)
            axes.append((lo, (hi - lo) / size, [str(from_number(col, lo))[:10], str(from_number(col, hi))[:10]]
                         if col.kind in ("date", "timestamp") else [lo, hi]))
        (x0, dx, x_ends), (y0, dy, y_ends) = axes

        def at(col, start, step):
            return f"least({size - 1}, CAST(floor(({col} - {start!r}) / {step!r}) AS INTEGER))"

        x, y = n_at[a], n_at[b]
        cells = con.execute(
            f"SELECT {at(x, x0, dx)}, {at(y, y0, dy)}, count(*) FROM __rp_pairs WHERE {x} BETWEEN {x0!r} AND {x0 + size * dx!r} "
            f"AND {y} BETWEEN {y0!r} AND {y0 + size * dy!r} GROUP BY 1, 2 ORDER BY 1, 2").fetchall()
        return {"kind": "grid", "size": size, "x": x_ends, "y": y_ends, "cells": [list(c) for c in cells]}
    if not s.include_values:
        return None  # the names of the categories are values
    if r["kind"] == "categories":
        tops = [[v for v, _ in con.execute(f"SELECT {g_at[c]}, count(*) AS n FROM __rp_pairs WHERE {g_at[c]} IS NOT NULL "
                                           f"GROUP BY 1 ORDER BY n DESC, 1 LIMIT {COMMON}").fetchall()] for c in (a, b)]
        found = {(x, y): n for x, y, n in con.execute(
            f"SELECT {g_at[a]}, {g_at[b]}, count(*) FROM __rp_pairs GROUP BY 1, 2").fetchall()}
        whole = {x: sum(n for (p, q), n in found.items() if p == x and q is not None) for x in tops[0]}
        return {"kind": "table", "rows": [json_value(x, 40) for x in tops[0]], "columns": [json_value(y, 40) for y in tops[1]],
                "shares": [[rnd(found.get((x, y), 0) / whole[x]) if whole[x] else 0 for y in tops[1]] for x in tops[0]]}
    x, g = n_at[a], g_at[b]
    col = next(c for c in numbers if c.name == a)
    dates = col.kind in ("date", "timestamp")
    rows = con.execute(f"SELECT {g}, count(*) AS n, quantile_cont({x}, [0.25, 0.5, 0.75]) FROM __rp_pairs WHERE {x} IS NOT NULL "
                       f"AND {g} IS NOT NULL GROUP BY 1 ORDER BY n DESC, 1 LIMIT {COMMON}").fetchall()
    return {"kind": "ranges", "groups": [{"value": json_value(v, 40), "rows": n, "q1": q[0], "median": q[1], "q3": q[2],
                                          "labels": [str(from_number(col, z))[:10] for z in q] if dates else None}
                                         for v, n, q in sorted(rows, key=lambda r: -r[2][1])]}


# ------------------------------------------------------------------ across tables

def _across(s: Session) -> dict:
    links = [l for l in s.links if l.accepted]
    out = {"children": [], "groups": [], "left_out": []}
    unique: dict[tuple, bool] = {}
    for l in links:
        ct, pt = s.db.table(l.child_table), s.db.table(l.parent_table)
        if ct.sampled or pt.sampled:
            out["left_out"].append(l.id)
        elif ct.row_count and pt.row_count:
            out["children"].append(_children(s.db, l, ct, pt))
    out["children"].sort(key=lambda x: -x["rows"])
    wanted = []
    for ct in s.db.tables:
        if ct.sampled is None and ct.row_count >= MIN_ROWS:
            wanted += _paths(s, ct, links, unique)[:2]
    wanted.sort(key=lambda w: (len(w["path"]) > 1, -w["table"].row_count))
    if s.include_values:
        out["groups"] = [g for g in (_by_group(s, w) for w in wanted[:MAX_ACROSS]) if g]
    return out


def _key_columns(l) -> tuple[list[str], list[str]]:
    return l.child_columns or [l.child_column], l.parent_columns or [l.parent_column]


def _children(db: Database, l, ct: Table, pt: Table) -> dict:
    """How many child rows each parent has, parents without any included."""
    cc, pc = _key_columns(l)
    keys = [pt.column(c) for c in pc]
    pairs = db.con.execute(
        f"SELECT coalesce(c.n, 0) AS n, count(*) FROM (SELECT DISTINCT {tuple_text('t', pc, keys)} AS k FROM {pt.sql} t "
        f"WHERE {not_null('t', pc)}) p LEFT JOIN (SELECT {tuple_text('t', cc, keys)} AS k, count(*) AS n FROM {ct.sql} t "
        f"WHERE {not_null('t', cc)} GROUP BY 1) c ON c.k = p.k GROUP BY 1 ORDER BY 1").fetchall()
    parents, rows = sum(k for _, k in pairs), sum(n * k for n, k in pairs)

    def quantile(share: float) -> int:
        seen = 0
        for n, k in pairs:
            seen += k
            if seen >= share * parents:
                return n
        return 0

    most = pairs[-1][0]
    top = quantile(0.99) if most > 3 * max(1, quantile(0.99)) else most
    least = pairs[0][0]
    step = 1 if top - least <= 30 else _nice((top - least) / BINS, True)
    start = least // step * step
    counts = [0] * ((top - start) // step + 1)
    for n, k in pairs:
        if (n - start) // step < len(counts):
            counts[(n - start) // step] += k
    chart = {"kind": "children", "start": start, "step": step, "counts": counts, "each": step == 1, "below": 0,
             "above": parents - sum(counts)}
    return {"link": l.id, "child": ct.name, "parent": pt.name, "column": ", ".join(cc), "status": l.status, "parents": parents,
            "rows": rows, "without": pairs[0][1] if pairs[0][0] == 0 else 0, "mean": rnd(rows / parents), "median": quantile(0.5),
            "max": most, "chart": chart if parents >= 8 and most > least else None}


def _words(name: str) -> set[str]:
    return set(normalize(name).split("_"))


def _measure(s: Session, t: Table) -> tuple[Column | None, str]:
    """The number to add up for a table: an amount by its name, or None: count the rows."""
    best = [(min(ADDS_UP.index(w) for w in found), c.position, c) for c in t.columns
            if c.kind in ("integer", "decimal") and not c.is_text and not c.id_like and (t.name, c.name) not in s.db.personal
            and (found := _words(c.name) & set(ADDS_UP)) and not _words(c.name) & {"unit", "per", "rate", "pct", "percent"}]
    return (min(best, key=lambda x: x[:2])[2], "sum") if best else (None, "count")


def _label_column(s: Session, t: Table) -> Column | None:
    """The column of a linked table to group by: a category, or the name in a small list (categories.category_name)."""
    linked = {c for l in s.links if l.accepted and l.child_table == t.name for c in (l.child_columns or [l.child_column])}
    if t.row_count <= MAX_GROUPS:
        for c in t.columns:
            if c.is_text and not c.id_like and 2 <= c.distinct == t.row_count and (t.name, c.name) not in s.db.personal and \
                    (_words(c.name) & set(LABEL_WORDS) or normalize(c.name) in table_stems(t.name)):
                return c
    found = [(min((CATEGORY_WORDS.index(w) for w in _words(c.name) & set(CATEGORY_WORDS)), default=99), c.distinct, c.position, c)
             for c in t.columns if c.name not in linked and _is_category(s, t, c)]
    return min(found, key=lambda x: x[:3])[3] if found else None


def _paths(s: Session, ct: Table, links: list, unique: dict) -> list[dict]:
    """Linked tables whose category this table can be grouped by, one or two links up. Only from child to parent, and only to
    a key without repeats, so a row stays one row."""
    def up(name: str, seen: set):
        for l in links:
            pt = s.db.table(l.parent_table)
            if l.child_table == name and l.parent_table not in seen and pt.sampled is None and _unique(s.db, l, unique):
                yield l, pt

    measure, how = _measure(s, ct)
    first = list(up(ct.name, {ct.name}))
    ways = [([l], pt) for l, pt in first]
    ways += [([l, l2], pt2) for l, pt in first for l2, pt2 in up(pt.name, {ct.name, pt.name})]
    found: dict[str, tuple] = {}
    for path, pt in ways:
        c = _label_column(s, pt)
        if c is not None and pt.name not in found:
            plain = not _words(c.name) & set(CATEGORY_WORDS + LABEL_WORDS)  # nothing in its name says that it groups rows
            found[pt.name] = ((plain, len(path)), {"table": ct, "measure": measure, "how": how, "path": path, "to": pt, "by": c})
    return [w for _, w in sorted(found.values(), key=lambda x: x[0])]


def _unique(db: Database, l, known: dict) -> bool:
    _, pc = _key_columns(l)
    at = (l.parent_table, tuple(pc))
    if at not in known:
        t = db.table(l.parent_table)
        text = tuple_text("t", pc, [t.column(c) for c in pc])
        n, d = db.con.execute(f"SELECT count(*), count(DISTINCT {text}) FROM {t.sql} t WHERE {not_null('t', pc)}").fetchone()
        known[at] = n == d
    return known[at]


def _by_group(s: Session, w: dict) -> dict | None:
    """A number of one table by a category of a linked one. Rows that lead to no parent are a group of their own, so the
    groups add up to the whole."""
    db, ct, m = s.db, w["table"], w["measure"]
    joins, last = "", "t"
    for i, l in enumerate(w["path"]):
        cc, pc = _key_columns(l)
        pt = db.table(l.parent_table)
        keys = [pt.column(c) for c in pc]
        joins += (f" LEFT JOIN {pt.sql} p{i} ON {not_null(last, cc)} AND {not_null(f'p{i}', pc)} AND "
                  f"{tuple_text(last, cc, keys)} = {tuple_text(f'p{i}', pc, keys)}")
        last = f"p{i}"
    value = f"round(fsum(CAST(t.{qi(m.name)} AS DOUBLE)), 6)" if m is not None else "count(*)"
    _, pc = _key_columns(w["path"][-1])
    rows = db.con.execute(
        f"SELECT CASE WHEN {last}.{qi(pc[0])} IS NULL THEN 1 WHEN {last}.{qi(w['by'].name)} IS NULL THEN 2 ELSE 0 END, "
        f"CAST({last}.{qi(w['by'].name)} AS VARCHAR), coalesce({value}, 0), count(*) FROM {ct.sql} t{joins} "
        f"GROUP BY 1, 2 ORDER BY 1, 3 DESC, 2").fetchall()
    named = [r for r in rows if r[0] == 0]
    if len(named) < 2 or any(r[2] < 0 or not math.isfinite(r[2]) for r in rows):
        return None
    groups = [{"value": json_value(r[1], 40), "total": r[2], "rows": r[3]} for r in named[:GROUPS_SHOWN]]
    for rest, label in ((named[GROUPS_SHOWN:], f"{len(named) - GROUPS_SHOWN} others"),
                        ([r for r in rows if r[0] == 2], f"no {w['by'].name}"),
                        ([r for r in rows if r[0] == 1], f"no row in {w['to'].name}")):
        if rest:
            groups.append({"value": None, "label": label, "total": rnd(sum(r[2] for r in rest), 6), "rows": sum(r[3] for r in rest)})
    return {"table": ct.name, "measure": m.name if m is not None else None, "how": w["how"], "by_table": w["to"].name,
            "by": w["by"].name, "links": [l.id for l in w["path"]], "groups": groups, "total": rnd(sum(g["total"] for g in groups), 6)}
