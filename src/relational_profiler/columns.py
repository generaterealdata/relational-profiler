"""Per-column profiles: type, nulls, distinct count, min / max, top values, histograms, text lengths."""

from __future__ import annotations

import datetime as _dt
import math

from .loader import FEW, Column, Database, Table, qi
from .util import json_value, rnd

TOP_N, ALL_UP_TO = 5, 20  # the most frequent values of a column; all of them when there are so few
HIST_BINS = 12
LAST_SECOND = 253402300799  # 9999-12-31 23:59:59, the last one that Python knows; with parts of a second behind it, it would be rounded up
IN_USE = "year({}) BETWEEN 1000 AND 2199"  # other days stand for "not known" (0001-01-01) or "no end" (9999-12-31), or are mistakes (0024-05-01)
NOT_EXACT, MAX_DIGITS = 16, 38  # whole numbers from this length on can be the same as DOUBLE when they differ, and longer ones than this fit into no type
LARGE = 1_000_000  # rows: from here on, counting the different values of several columns at once takes much more memory and time than one after the other


def profile_columns(db: Database, include_values: bool = True) -> None:
    """Fill `column.profile` for every column of every table."""
    for t in db.each_table():
        _profile_table(db, t, include_values)


def _profile_table(db: Database, t: Table, include_values: bool) -> None:
    parts: list[str] = []
    large = t.row_count >= LARGE
    row: dict = {f"{k}{i}": 0 for i in range(len(t.columns)) for k in ("nn", "nd")}
    for i, c in enumerate(t.columns if t.row_count else []):
        q = qi(c.name)
        parts.append(f"count({q}) AS nn{i}")
        parts.append(f"count(DISTINCT {q}) AS nd{i}")
        if c.kind == "integer" and c.is_text:  # whole numbers kept as text: order them as numbers
            num = f"TRY_CAST(trim({q}) AS DOUBLE)"
            parts.append(f"arg_min({q}, {num}) AS mn{i}")
            parts.append(f"arg_max({q}, {num}) AS mx{i}")
        elif c.kind in ("integer", "decimal", "date", "timestamp", "boolean", "text"):
            parts.append(f"min({q}) AS mn{i}")
            parts.append(f"max({q}) AS mx{i}")
        if c.kind in ("integer", "decimal") and not c.is_text and not c.id_like:  # the average of a customerid says nothing
            parts.append(f"avg({q}) AS av{i}")
        if c.is_text:
            parts.append(f"min(length({q})) AS ln{i}")
            parts.append(f"max(length({q})) AS lx{i}")
            parts.append(f"avg(length({q})) AS la{i}")
            parts.append(f"count(*) FILTER (WHERE {q} <> trim({q})) AS ws{i}")
            folded = f"lower(trim({q}))"
            parts.append(f"count(*) FILTER (WHERE {folded} <> {q}) AS od{i}" if large else f"count(DISTINCT {folded}) AS nf{i}")
        if large or sum(p.startswith("count(DISTINCT") for p in parts) >= FEW - 1 or c is t.columns[-1]:
            res = db.con.execute(f"SELECT {', '.join(parts)} FROM {t.sql}")
            row |= dict(zip([d[0] for d in res.description], res.fetchone()))
            parts = []
        if large and c.is_text:  # order numbers have no capitals, and are counted once
            row[f"nf{i}"] = db.con.execute(f"SELECT count(DISTINCT {folded}) FROM {t.sql}").fetchone()[0] if row[f"od{i}"] else row[f"nd{i}"]
    rows = t.row_count
    for i, c in enumerate(t.columns):
        nn, nd, q = row[f"nn{i}"], row[f"nd{i}"], qi(c.name)
        if c.kind == "integer" and c.is_text and nn and NOT_EXACT <= row[f"lx{i}"] <= MAX_DIGITS:
            row[f"mn{i}"], row[f"mx{i}"] = db.con.execute(f"SELECT arg_min(v, n), arg_max(v, n) FROM (SELECT {q} AS v, TRY_CAST(trim({q}) AS HUGEINT) AS n FROM {t.sql})").fetchone()
        p = {
            "rows": rows,
            "nulls": rows - nn,
            "null_share": rnd((rows - nn) / rows) if rows else None,
            "distinct": nd,
            "distinct_share": rnd(nd / nn) if nn else None,
            "unique": bool(nn > 0 and nd == nn),
            "min": None,
            "max": None,
            "mean": None,
            "length": None,
            "top_values": [],
            "histogram": None,
            "warnings": list(c.notes),
        }
        if f"mn{i}" in row and include_values:
            p["min"], p["max"] = json_value(row[f"mn{i}"]), json_value(row[f"mx{i}"])
        elif f"mn{i}" in row and c.kind in ("integer", "decimal", "date", "timestamp") and not c.is_text:
            # numbers and dates are not personal values on their own; kept even with include_values off
            p["min"], p["max"] = json_value(row[f"mn{i}"]), json_value(row[f"mx{i}"])
        if f"av{i}" in row and row[f"av{i}"] is not None:
            p["mean"] = rnd(row[f"av{i}"], 6)
        if c.is_text and nn:
            p["length"] = {"min": row[f"ln{i}"], "max": row[f"lx{i}"], "avg": rnd(row[f"la{i}"], 2)}
            ws = row[f"ws{i}"]
            if ws:
                p["warnings"].append(f"{ws:,} {'value starts' if ws == 1 else 'values start'} or end"
                                     f"{'s' if ws == 1 else ''} with spaces")
            folded = row[f"nf{i}"]
            p["distinct_after_trim_and_case"] = folded
            if folded < nd:
                k = nd - folded
                p["warnings"].append(
                    f"{k:,} {'value differs' if k == 1 else 'values differ'} from another only by "
                    f"upper/lower case or spaces"
                )
        if nn == 0 and rows:
            p["warnings"].append("every value is empty (null)")
        elif nd == 1 and rows > 1:
            p["warnings"].append("one value only (a constant column)")
        if include_values and nn and nd < nn:
            p["top_values"] = _top_values(db, t, c, nd if nd <= ALL_UP_TO else TOP_N)
        if nn and not c.is_text and c.kind in ("integer", "decimal", "date", "timestamp"):
            c.low, c.high = row[f"mn{i}"], row[f"mx{i}"]
            p["histogram"] = _histogram(db, t, c, c.low, c.high) if nd > 1 and not c.id_like else None
            c.bins = [b["count"] for b in p["histogram"]["bins"]] if p["histogram"] else None
        if nn and nn == rows:
            c.always_filled = row[f"ln{i}"] > 0 and not row[f"ws{i}"] if c.is_text else c.kind not in ("integer", "decimal") or c.low > 0 or c.high < 0
        c.profile = p


def number_type(*cols: Column) -> str:
    """What the numbers of these columns are compared in: whole ones digit by digit, as every database does."""
    whole = all(c.kind == "integer" and (not c.is_text or ((c.profile or {}).get("length") or {"max": 0})["max"] <= MAX_DIGITS) for c in cols)
    return "HUGEINT" if whole else "DOUBLE"


def _top_values(db: Database, t: Table, c: Column, most: int) -> list[dict]:
    q = qi(c.name)
    rows = db.con.execute(
        f"SELECT {q}, count(*) AS n FROM {t.sql} WHERE {q} IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT {most}"
    ).fetchall()
    return [{"value": json_value(v), "count": n} for v, n in rows]


def number_expr(c: Column) -> str:
    q = qi(c.name)
    if c.kind == "date":
        return f"CAST(date_diff('day', DATE '1970-01-01', {q}) AS DOUBLE)"
    if c.kind == "timestamp":
        return f"CAST(epoch({q}) AS DOUBLE)"
    return f"CAST({q} AS DOUBLE)"


def _to_num(c: Column, v) -> float:
    if c.kind == "date":
        return float((v - _dt.date(1970, 1, 1)).days)
    if c.kind == "timestamp":
        return (v - _dt.datetime(1970, 1, 1)).total_seconds() if v.tzinfo is None else v.timestamp()
    return float(v)


def from_number(c: Column, x: float):
    if c.kind == "date":
        return (_dt.date(1970, 1, 1) + _dt.timedelta(days=math.floor(x))).isoformat()
    if c.kind == "timestamp":
        return (_dt.datetime(1970, 1, 1) + _dt.timedelta(seconds=min(x, LAST_SECOND))).isoformat(timespec="seconds")
    if c.kind == "integer":
        return int(round(x))
    return rnd(x, 6)


def _histogram(db: Database, t: Table, c: Column, mn, mx) -> dict | None:
    """How many rows each part between the smallest and the largest value has. Days that stand for something else (0001-01-01, 9999-12-31) would
    squeeze all others into one bar, so they are only counted (below, above)."""
    q, where, beside = qi(c.name), f"{qi(c.name)} IS NOT NULL", {}
    if c.kind in ("date", "timestamp") and (mn.year < 1000 or mx.year > 2199):
        where = IN_USE.format(q)
        mn, mx, below, above = db.con.execute(
            f"SELECT min({q}) FILTER (WHERE {where}), max({q}) FILTER (WHERE {where}), count(*) FILTER (WHERE year({q}) < 1000), "
            f"count(*) FILTER (WHERE year({q}) > 2199) FROM {t.sql}").fetchall()[0]
        if mn is None:
            return None
        beside = {"below": below, "above": above}
    lo, hi = _to_num(c, mn), _to_num(c, mx)
    span = hi - lo
    if not math.isfinite(span) or span <= 0:
        return None
    bins = HIST_BINS
    if c.kind in ("integer", "date") and span + 1 <= HIST_BINS:
        bins = int(span) + 1
        width = 1.0
    else:
        width = span / bins
    x = number_expr(c)
    rows = db.con.execute(
        f"SELECT least(CAST(floor(({x} - {lo!r}) / {width!r}) AS INTEGER), {bins - 1}) AS b, count(*) "
        f"FROM {t.sql} WHERE {where} GROUP BY 1 ORDER BY 1"
    ).fetchall()
    counts = [0] * bins
    for b, n in rows:
        if b is not None and 0 <= b < bins:
            counts[b] += n
    per_value = width == 1.0 and c.kind in ("integer", "date") and bins == int(span) + 1
    out = []
    for b in range(bins):
        start = lo + b * width
        end = start if per_value else (hi if b == bins - 1 else start + width)
        out.append({"from": from_number(c, start), "to": from_number(c, end), "count": counts[b]})
    return {"per_value": per_value, "bins": out, **beside}
