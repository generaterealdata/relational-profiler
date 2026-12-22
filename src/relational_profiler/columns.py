"""Per-column profiles: type, nulls, distinct count, min / max, top values, histograms, text lengths."""

from __future__ import annotations

import datetime as _dt
import math

from .loader import Column, Database, Table, qi
from .util import json_value, rnd

TOP_N = 5
HIST_BINS = 12


def profile_columns(db: Database, include_values: bool = True) -> None:
    """Fill `column.profile` for every column of every table."""
    for t in db.each_table():
        _profile_table(db, t, include_values)


def _profile_table(db: Database, t: Table, include_values: bool) -> None:
    if not t.columns:
        return
    parts = []
    for i, c in enumerate(t.columns):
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
        if c.kind in ("integer", "decimal") and not c.is_text:
            parts.append(f"avg({q}) AS av{i}")
        if c.is_text:
            parts.append(f"min(length({q})) AS ln{i}")
            parts.append(f"max(length({q})) AS lx{i}")
            parts.append(f"avg(length({q})) AS la{i}")
            parts.append(f"count(*) FILTER (WHERE {q} <> trim({q})) AS ws{i}")
            parts.append(f"count(DISTINCT lower(trim({q}))) AS nf{i}")
    res = db.con.execute(f"SELECT {', '.join(parts)} FROM {t.sql}")
    row = dict(zip([d[0] for d in res.description], res.fetchone()))
    rows = t.row_count
    for i, c in enumerate(t.columns):
        nn, nd = row[f"nn{i}"], row[f"nd{i}"]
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
            p["top_values"] = _top_values(db, t, c)
        if nn and nd > 1 and not c.is_text and c.kind in ("integer", "decimal", "date", "timestamp"):
            p["histogram"] = _histogram(db, t, c, row[f"mn{i}"], row[f"mx{i}"])
        c.profile = p


def _top_values(db: Database, t: Table, c: Column) -> list[dict]:
    q = qi(c.name)
    rows = db.con.execute(
        f"SELECT {q}, count(*) AS n FROM {t.sql} WHERE {q} IS NOT NULL GROUP BY {q} ORDER BY n DESC, {q} LIMIT {TOP_N}"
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
        return (_dt.datetime(1970, 1, 1) + _dt.timedelta(seconds=x)).isoformat(timespec="seconds")
    if c.kind == "integer":
        return int(round(x))
    return rnd(x, 6)


def _histogram(db: Database, t: Table, c: Column, mn, mx) -> dict | None:
    lo, hi = _to_num(c, mn), _to_num(c, mx)
    if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
        return None
    span = hi - lo
    bins = HIST_BINS
    if c.kind in ("integer", "date") and span + 1 <= HIST_BINS:
        bins = int(span) + 1
        width = 1.0
    else:
        width = span / bins
    x = number_expr(c)
    rows = db.con.execute(
        f"SELECT least(CAST(floor(({x} - {lo!r}) / {width!r}) AS INTEGER), {bins - 1}) AS b, count(*) "
        f"FROM {t.sql} WHERE {qi(c.name)} IS NOT NULL GROUP BY 1 ORDER BY 1"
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
    return {"per_value": per_value, "bins": out}
