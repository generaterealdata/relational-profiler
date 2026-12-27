"""Why a total is off: common reasons, said in plain words, with something to try where there is one.

A reason is only given when it holds for most of the gaps, and it says for how many. The rows that differ are in the table rp_gaps
while this runs (totals._run_one).
"""

from __future__ import annotations

import math
import re

from .conditions import as_written
from .loader import Column, Database, Table, paired, qi
from .totals import AVERAGE, SUM, Check, child_value, gaps_sql, num, tolerance_of, what_is_added
from .util import n_of, rnd

MIN_PATTERN_ROWS = 3  # a ratio or a fixed difference needs at least this many gaps...
MIN_PATTERN_SHARE = 0.5  # ...and at least this share of them
STATUS_MAX_DISTINCT = 30
STATUS_MIN_SHARE_OF_GAPS = 0.6  # the value holds at least 60% of the gaps...
STATUS_MIN_BAD_SHARE = 0.8  # ...and at least 80% of the rows with that value differ


def _sql_text(v: str) -> str:
    return "'" + v.replace("'", "''") + "'"


def _where_name(name: str) -> str:
    return name if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name) else '"' + name.replace('"', '""') + '"'


def _all_but(c: Column, v: str | None) -> str:
    """The condition that leaves out the rows with this value, and no others."""
    if v is None:
        return f"{_where_name(c.name)} IS NOT NULL"
    return f"{_where_name(c.name)} {'IS DISTINCT FROM' if c.profile['nulls'] else '<>'} {_sql_text(v)}"


def _of(n: int, total: int) -> str:
    return f"{n:,} of {n_of(total, 'gap')}"


def _fmt_ratio(r: float) -> str:
    return f"{r:.4f}".rstrip("0").rstrip(".")


def _status_columns(db: Database, t: Table, *others: str) -> list[Column]:
    """Columns with a few different words or yes and no, that can say which rows count."""
    return [c for c in t.columns if c.name not in others and not c.id_like and (t.name, c.name) not in db.personal
            and c.kind in ("text", "boolean") and 2 <= c.distinct <= STATUS_MAX_DISTINCT]


def explain(db: Database, check: Check, bad: int, include_values: bool) -> list[dict]:
    con, s, where = db.con, check.spec, check.where
    pt, ct = db.table(s.parent_table), db.table(s.child_table)
    name, what = f"{s.parent_table}.{s.parent_column}", what_is_added(s)
    out: list[dict] = []

    def add(pattern, rows, message, suggestion=None):
        out.append({"pattern": pattern, "rows": rows, "share": rnd(rows / bad, 4), "message": message, "suggestion": suggestion})

    def enough(n: int) -> bool:
        return bool(n) and (n >= MIN_PATTERN_ROWS or n / bad >= MIN_PATTERN_SHARE)

    # 1. child rows that were loaded twice: without the copies it adds up
    if ct.copies:
        con.execute(f"CREATE OR REPLACE TEMP TABLE rp_once AS {gaps_sql(db, check, once=True)} SELECT k FROM m WHERE pv IS NOT NULL AND NOT bad")
        n = con.execute("SELECT count(*) FROM rp_gaps WHERE k IN (SELECT k FROM rp_once)").fetchone()[0]
        if enough(n):
            add("copies", n, f"{_of(n, bad)} {'goes' if n == 1 else 'go'} away when {ct.name} rows that are exact copies of each other are "
                             f"counted once: they were probably loaded or entered twice")
            con.execute("DELETE FROM rp_gaps WHERE k IN (SELECT k FROM rp_once)")  # no other reason is needed for them
        con.execute("DROP TABLE rp_once")

    # 2. the rows with one value of a status-like column: child rows that do not count (returned, not yet approved), or parent rows
    # that are to be left out of the check (cancelled). When both say the same, once is enough
    left, best = _left_out(db, check, bad), _one_state(db, check, bad)
    if left and best:
        left, best = (left, None) if left[2] >= best[2] else (None, best)
    if left:
        c, v, n = left
        cond = _all_but(c, v)
        if ct.name in where:
            cond = f"({where[ct.name]}) AND {cond}"
        shown = f"{c.name} = '{v}'" if include_values else f"one value of {c.name}"
        add("left_out", n, f"{_of(n, bad)} {'goes' if n == 1 else 'go'} away without the {ct.name} rows with {shown}: they probably do not count",
            f'--where "{ct.name}: {cond}"' if include_values else None)
        con.execute(f"DELETE FROM rp_gaps WHERE k IN ({_solved_by(db, check, c)} AND x.v = {_sql_text(v)})")

    # 3. the parent is 0 while child rows add up to more
    zero = con.execute("SELECT count(*) FROM rp_gaps WHERE pv = 0").fetchone()[0]
    zero_shown = enough(zero)
    if best:
        c, v, b, n, z = best
        shown = f"no {c.name}" if v is None else f"{c.name} = '{v}'" if include_values else f"the same {c.name}"
        cond = _all_but(c, v)
        if pt.name in where:
            cond = f"({where[pt.name]}) AND {cond}"
        detail = "every such row differs" if b == n else f"{b / n * 100:.0f}% of those rows differ"
        if zero_shown and z == zero:  # the zero parents are these rows: say it once
            detail += f", and {name} is 0 in {'all' if z == b else z} of them"
            zero_shown = False
        add("status_value", b, f"{_of(b, bad)} are rows with {shown} ({detail}): probably rows to leave out of the check",
            f'--where "{pt.name}: {cond}"' if include_values or v is None else None)
    if zero_shown:
        add("zero_parent", zero, f"{_of(zero, bad)} have {name} = 0 while child rows add up to more: perhaps rows that do not "
                                 f"count, such as cancelled ones; leave them out with --where \"{pt.name}: ...\"")

    # 4. parents with no child rows at all
    lonely = con.execute("SELECT count(*) FROM rp_gaps WHERE no_children").fetchone()[0]
    if enough(lonely):
        add("no_children", lonely, f"{_of(lonely, bad)} are {s.parent_table} rows with no {s.child_table} rows at all "
                                   f"({what.removeprefix('the ')} 0): deleted child rows, or a parent made without lines")

    if s.how == SUM:
        _amounts(con, s, bad, name, what, add)
    out.sort(key=lambda x: -x["rows"])
    return out


def _one_state(db: Database, check: Check, bad: int) -> tuple[Column, str, int, int, int] | None:
    """The value of a status-like column of the parent table that has most of the gaps: how many, of how many rows, and how many with 0."""
    s, link, best = check.spec, check.link, None
    pt = db.table(s.parent_table)
    key = paired(pt.column(link.parent_column), db.table(s.child_table).column(link.child_column))("")
    pf = f" AND ({as_written(pt, check.where[pt.name])})" if pt.name in check.where else ""
    once = "DISTINCT " if pt.shares(link.parent_column) else ""
    for c in _status_columns(db, pt, s.parent_column, link.parent_column):
        for v, b, n, z in db.con.execute(
                f"SELECT v, count(*) FILTER (WHERE g.k IS NOT NULL), count(*), count(*) FILTER (WHERE g.pv = 0) FROM (SELECT {once}{key} AS k, "
                f"CAST({qi(c.name)} AS VARCHAR) AS v FROM {pt.every} WHERE {qi(link.parent_column)} IS NOT NULL AND {qi(s.parent_column)} IS NOT NULL{pf}) "
                f"st LEFT JOIN rp_gaps g ON g.k = st.k GROUP BY 1 ORDER BY 2 DESC, 1").fetchall():
            if b >= 2 and b / bad >= STATUS_MIN_SHARE_OF_GAPS and b / n >= STATUS_MIN_BAD_SHARE and (best is None or b > best[2]):
                best = (c, v, b, n, z)
    return best


def _by_value(db: Database, check: Check, c: Column) -> str:
    """What the child rows with each value v of this column add up to (s), for each parent (k)."""
    s, ct = check.spec, db.table(check.spec.child_table)
    fk = ct.column(check.link.child_column)
    key = paired(fk, db.table(s.parent_table).column(check.link.parent_column))("")
    cf = f" AND ({as_written(ct, check.where[ct.name])})" if ct.name in check.where else ""
    return (f"(SELECT {key} AS k, CAST({qi(c.name)} AS VARCHAR) AS v, sum({child_value(s)}) AS s FROM {ct.every} WHERE {qi(fk.name)} IS NOT NULL "
            f"AND {qi(c.name)} IS NOT NULL{cf} GROUP BY 1, 2)")


def _solved_by(db: Database, check: Check, c: Column, what: str = "x.k") -> str:
    """The gaps that are as large as what the child rows with one value of this column add up to."""
    return (f"SELECT {what} FROM rp_gaps g JOIN {_by_value(db, check, c)} x ON x.k = g.k "
            f"WHERE x.s <> 0 AND abs(g.gap + x.s) <= {tolerance_of(db, check)!r} + 1e-9")


def _left_out(db: Database, check: Check, bad: int) -> tuple[Column, str, int] | None:
    """The value of a status-like column of the child table whose rows make the gaps."""
    s, con, best = check.spec, db.con, None
    if s.how == AVERAGE or any(h not in "+-" for h, _ in s.plus):
        return None
    for c in _status_columns(db, db.table(s.child_table), check.link.child_column):
        found = con.execute(f"{_solved_by(db, check, c, 'x.v, count(*) AS n')} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 1").fetchall()
        if not found or found[0][1] < 2 or found[0][1] / bad < STATUS_MIN_SHARE_OF_GAPS or best and found[0][1] <= best[2]:
            continue
        v, n = found[0]
        counted = con.execute(f"SELECT count(*) FROM {_by_value(db, check, c)} x WHERE v = {_sql_text(v)} AND s <> 0 AND k NOT IN (SELECT k FROM rp_gaps)").fetchone()[0]
        if counted <= n / 4:  # in the rows that add up, such rows are not counted either: there are none
            best = (c, v, n)
    return best


def _amounts(con, s, bad: int, name: str, what: str, add) -> None:
    """Patterns in the size of the gaps. A zero parent or no children says nothing about tax or fees."""
    real = "pv <> 0 AND NOT no_children AND cs <> 0"

    def fits(r0: float) -> int:
        return con.execute(f"SELECT count(*) FROM rp_gaps WHERE {real} AND abs(pv - {r0!r} * cs) <= greatest(0.015 * greatest(n, 1), "
                           f"0.0005 * abs(pv))").fetchone()[0]

    # 5. constant ratio: tax, a surcharge or a discount
    best = None
    for r0, in con.execute(f"SELECT round(pv / cs, 3) AS r FROM rp_gaps WHERE {real} GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 3").fetchall():
        if r0 is not None and abs(r0 - 1) >= 0.001 and r0 > 0:
            n = fits(r0)
            if best is None or n > best[0]:
                best = (n, r0)
    if best and best[0] >= MIN_PATTERN_ROWS and best[0] / bad >= MIN_PATTERN_SHARE:
        n, r = best
        for digits in (2, 3):  # the simplest ratio that fits as many rows: 1.18, not 1.1797
            if fits(round(r, digits)) >= n:
                r = round(r, digits)
                break
        why = (f"tax or a surcharge of {(r - 1) * 100:.4g}%" if r > 1 else f"a discount of {(1 - r) * 100:.4g}%")
        add("ratio", n, f"{name} = {_fmt_ratio(r)} \u00d7 {what} in {n / bad * 100:.0f}% of gaps ({n:,} of {bad:,}): looks like {why}")

    # 6. constant difference: a fixed fee (shipping) or a fixed deduction
    row = con.execute(f"SELECT round(gap, 2) AS d, count(*) AS c FROM rp_gaps WHERE {real} GROUP BY 1 ORDER BY c DESC, 1 LIMIT 1").fetchone()
    if row and row[1] >= MIN_PATTERN_ROWS and row[1] / bad >= MIN_PATTERN_SHARE and abs(row[0]) > 0:
        d, n = row
        sign, why = ("+", "a fixed fee such as shipping") if d > 0 else ("\u2212", "a fixed deduction such as a voucher")
        add("difference", n, f"{name} = {what} {sign} {num(abs(d))} in {n / bad * 100:.0f}% of gaps ({n:,} of {bad:,}): looks like {why}")

    # 7. rounding-sized gaps: about a cent per child row
    n, worst = con.execute("SELECT count(*), max(abs(gap)) FROM rp_gaps WHERE abs(gap) <= greatest(0.05, 0.01 * n)").fetchone()
    if n and n / bad >= MIN_PATTERN_SHARE:
        tol = math.ceil(worst * 100 - 1e-9) / 100
        add("rounding", n, f"{_of(n, bad)} are rounding-sized (at most {num(worst)}): probably rounding of each child row", f"--tolerance {tol:g}")
