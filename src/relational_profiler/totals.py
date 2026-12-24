"""The totals check: a parent number against the sum of its child rows, along a link. Advisory only.

Real totals often differ for good reasons (tax, discounts, shipping, refunds, deleted or cancelled rows,
rounding), so the result is information ("matches in X% of rows, typical gap Y"), never an error unless the user
asks for one with `--fail-on totals`.

Pairs are found by name. When the two names share a word (total ~ line_total), half of the rows adding up is enough to
report the pair. Names that only fit each other (total ~ amount, grand_total ~ subtotal, total ~ price) are reported when
nearly all rows add up, several of them from more than one child row, and no other column turns out to be a quantity that
the child column has to be multiplied by (`_adds_up_clearly`).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

import duckdb

from .keys import Link
from .loader import Column, Database, InputError, as_text, as_written, qi
from .names import id_like_name, normalize, singular, table_stems
from .util import json_value, n_of, rnd

MONEY_WORDS = {"total", "amount", "amt", "subtotal", "sum", "value", "net", "gross"}
# words that say nothing about WHAT is added up: order_total, line_total, grand_total and total_amount can all match
PLAIN_WORDS = {"grand", "overall", "final", "all", "full", "line", "item", "row", "order", "invoice", "sub", "ext",
               "extended", "lifetime", "spent", "spend", "paid", "usd", "eur", "gbp", "price", "cost", "sales", "sale"}
# names that fit each other without sharing a word: a total of the parent, and what each child row adds to it
WHOLE_WORDS = {"total", "subtotal", "amount", "sum"}
PART_WORDS = MONEY_WORDS | {"price", "cost", "charge"}
QUANTITY_WORDS = {"quantity", "qty", "units", "count", "pieces", "hours", "days", "nights", "seats", "tickets"}
CLEAR_MATCH = 0.9
CLEAR_PARENTS = 5  # parents with two or more child rows that add up to a total other than 0
MAX_LOOSE_PER_LINK = 12
MIN_AUTO_MATCH = 0.5  # a pair found by name that adds up in fewer rows, with no reason found, is not a total
WORST_ROWS = 5
MAX_AUTO_PER_LINK = 3  # pairs of different names; pairs with the same name are all checked, up to:
MAX_SAME_NAME_PER_LINK = 20
DEFAULT_TOLERANCE = 0.01


@dataclass
class TotalsSpec:
    parent_table: str
    parent_column: str
    child_table: str
    child_column: str
    origin: str = "user"  # user (--total), config (the links file) or auto (found by name)
    tolerance: float | None = None  # per check, from the links file; None: the run's setting
    tolerance_pct: float | None = None
    where: dict[str, str] | None = None  # per check, added to (and overriding) the run's filters
    loose: bool = False  # auto: the names fit but share no word, so the numbers must be clear


def parse_total_spec(text: str) -> TotalsSpec:
    """`orders.total=order_items.line_total` (parent = child)."""
    if "=" not in text:
        raise InputError(f"--total needs the form PARENT_TABLE.COLUMN=CHILD_TABLE.COLUMN, got: {text}")
    left, right = (s.strip() for s in text.split("=", 1))
    if left.lower().startswith("sum(") and left.endswith(")"):
        left, right = right, left
    if right.lower().startswith("sum(") and right.endswith(")"):
        right = right[4:-1].strip()
    parts = []
    for side in (left, right):
        if "." not in side:
            raise InputError(f"--total: '{side}' must be TABLE.COLUMN")
        t, c = side.rsplit(".", 1)
        parts.append((t.strip(), c.strip()))
    return TotalsSpec(parts[0][0], parts[0][1], parts[1][0], parts[1][1], "user")


def parse_where(text: str) -> tuple[str, str]:
    """`orders: status <> 'cancelled'` -> ("orders", "status <> 'cancelled'")."""
    if ":" not in text:
        raise InputError(f"--where needs the form 'TABLE: SQL condition', got: {text}")
    t, expr = text.split(":", 1)
    if not t.strip() or not expr.strip():
        raise InputError(f"--where needs the form 'TABLE: SQL condition', got: {text}")
    return t.strip(), expr.strip()


def _numeric(c: Column) -> bool:
    return c.kind in ("integer", "decimal") and not c.is_text


def _money_tokens(name: str) -> set[str]:
    toks = set(normalize(name).split("_"))
    return toks & MONEY_WORDS


def _subject(name: str, *tables: str) -> set[str]:
    """What a total is a total of: total_tax -> {tax}, orders.order_total -> {}, total_race_wins -> {race, win}."""
    own = {w for t in tables for s in table_stems(t) for w in s.split("_")}
    return {singular(w) for w in normalize(name).split("_")} - MONEY_WORDS - PLAIN_WORDS - own


def auto_specs(db: Database, links: list[Link]) -> list[TotalsSpec]:
    """Pairs that look like a total and its parts: names share a money word (total ~ line_total), or fit without one
    (total ~ amount): those are marked as loose."""
    out = []
    for l in links:
        if not l.accepted or l.child_table == l.parent_table or l.composite:
            continue
        pt, ct = db.table(l.parent_table), db.table(l.child_table)
        pairs, loose = [], []
        for pc in pt.columns:
            if pc.name == l.parent_column or not _numeric(pc) or id_like_name(pc.name):
                continue
            ptok = _money_tokens(pc.name)
            if not ptok:
                continue
            for cc in ct.columns:
                if cc.name == l.child_column or not _numeric(cc) or id_like_name(cc.name):
                    continue
                shared = ptok & _money_tokens(cc.name)
                same_subject = (_subject(pc.name, pt.name, ct.name) == _subject(cc.name, pt.name, ct.name)
                                or normalize(pc.name) == normalize(cc.name))
                if shared and same_subject:
                    exact = normalize(pc.name) == normalize(cc.name)
                    pairs.append((0 if "total" in shared else 1, 0 if not exact else 1, pc.name, cc.name))
                elif same_subject and ptok & WHOLE_WORDS and set(normalize(cc.name).split("_")) & PART_WORDS:
                    loose.append((0 if "total" in ptok else 1, pc.name, cc.name))
        pairs.sort()
        same = [p for p in pairs if p[1]][:MAX_SAME_NAME_PER_LINK]
        for _, _, pcol, ccol in same + [p for p in pairs if not p[1]][:MAX_AUTO_PER_LINK]:
            out.append(TotalsSpec(pt.name, pcol, ct.name, ccol, "auto"))
        out += [TotalsSpec(pt.name, pcol, ct.name, ccol, "auto", loose=True)
                for _, pcol, ccol in sorted(loose)[:MAX_LOOSE_PER_LINK]]
    return out


def _validate_where(db: Database, where: dict[str, str]) -> dict[str, str]:
    out = {}
    for tname, expr in where.items():
        t = db.find_table(tname)
        if t is None:
            raise InputError(f"--where: no table named '{tname}'. Tables: {', '.join(x.name for x in db.tables)}")
        try:
            db.con.execute(f"SELECT count(*) FROM {t.sql} WHERE ({as_written(t, expr)})").fetchone()
        except duckdb.Error as exc:
            raise InputError(f"--where for {t.name} is not a valid condition: {str(exc).splitlines()[0]}") from exc
        out[t.name] = expr
    return out


def _find_link(links: list[Link], parent: str, child: str) -> Link | None:
    cands = [l for l in links if l.parent_table == parent and l.child_table == child and l.status != "rejected"
             and not l.composite]  # the totals check sums along one column
    order = {"declared": 0, "configured": 0, "inferred": 1, "possible": 2}
    cands.sort(key=lambda l: (order[l.status], -(l.score or 0)))
    return cands[0] if cands else None


def run_totals(db: Database, links: list[Link], specs: list[TotalsSpec] | None = None,
               where: dict[str, str] | None = None, tolerance: float = DEFAULT_TOLERANCE,
               tolerance_pct: float = 0.0, auto: bool = True, include_values: bool = True) -> list[dict]:
    where = _validate_where(db, where or {})
    todo: list[TotalsSpec] = []
    for s in specs or []:
        pt, ct = db.find_table(s.parent_table), db.find_table(s.child_table)
        for name, t in ((s.parent_table, pt), (s.child_table, ct)):
            if t is None:
                raise InputError(f"--total: no table named '{name}'. Tables: {', '.join(x.name for x in db.tables)}")
        for t, col in ((pt, s.parent_column), (ct, s.child_column)):
            try:
                c = t.column(col)
            except KeyError:
                raise InputError(f"--total: table {t.name} has no column '{col}'") from None
            if not _numeric(c):
                raise InputError(f"--total: {t.name}.{col} does not hold numbers (it is {c.type})")
        own_where = _validate_where(db, s.where) if s.where else None
        todo.append(TotalsSpec(pt.name, pt.column(s.parent_column).name, ct.name, ct.column(s.child_column).name,
                               s.origin if s.origin != "auto" else "user", s.tolerance, s.tolerance_pct, own_where))
    if auto:
        have = {(s.parent_table, s.parent_column, s.child_table, s.child_column) for s in todo}
        todo += [s for s in auto_specs(db, links)
                 if (s.parent_table, s.parent_column, s.child_table, s.child_column) not in have]

    results, loose = [], []
    for s in todo:
        if db.table(s.child_table).sampled:  # rows that were not read would be missing from every sum
            if s.origin != "auto":
                db.warnings.append(f"The totals check {s.parent_table}.{s.parent_column} = sum({s.child_table}."
                                   f"{s.child_column}) was not done: only part of {s.child_table} was read. Leave out "
                                   f"--sample to check it.")
            continue
        link = _find_link(links, s.parent_table, s.child_table)
        if link is None:
            raise InputError(
                f"--total: no link was found from {s.child_table} to {s.parent_table}, so there is nothing to sum "
                f"along. Check the table order: PARENT.column=CHILD.column."
            )
        w = dict(where)
        w.update(s.where or {})
        tol = tolerance if s.tolerance is None else s.tolerance
        pct = tolerance_pct if s.tolerance_pct is None else s.tolerance_pct
        values = include_values and (s.parent_table, link.parent_column) not in db.hidden
        if s.loose:
            if share := _adds_up_clearly(db, s, link, w, tol, pct):
                loose.append((-share, len(loose), s, link, w, tol, pct, values))
            continue
        r = _run_one(db, s, link, w, tol, pct, values, include_values)
        if s.origin == "auto" and r["parents_compared"] and r["match_share"] < MIN_AUTO_MATCH and not any(
                x["pattern"] in ("ratio", "difference", "rounding", "status_value") for x in r["explanations"]):
            continue  # the names looked like a total, the numbers say it is not one: nothing to report
        results.append(r)
    # Each total is explained once, and each child column explains one total: the pair that fits best.
    used = {(r["parent"]["table"], r["parent"]["column"], r["child"]["table"], "whole") for r in results}
    used |= {(r["parent"]["table"], r["child"]["column"], r["child"]["table"], "part") for r in results}
    for _, _, s, link, w, tol, pct, values in sorted(loose, key=lambda x: x[:2]):
        mine = {(s.parent_table, s.parent_column, s.child_table, "whole"), (s.parent_table, s.child_column, s.child_table, "part")}
        if not mine & used:
            used |= mine
            results.append(_run_one(db, s, link, w, tol, pct, values, include_values))
    return results


def _adds_up_clearly(db, s: TotalsSpec, link: Link, where, tol_abs, tol_pct) -> float | None:
    """The share of parents that add up, when it is clear enough to report a pair whose names share no word."""
    ct = db.table(s.child_table)
    base = _gaps_sql(db, s, link, where, tol_abs, tol_pct)
    n, ok, several, totals = db.con.execute(
        base + "SELECT count(*), count(*) FILTER (WHERE NOT bad), count(*) FILTER (WHERE NOT bad AND n >= 2 AND pv <> 0), "
               "count(DISTINCT pv) FILTER (WHERE NOT bad AND n >= 2 AND pv <> 0) FROM m WHERE pv IS NOT NULL").fetchone()
    if not n or ok / n < CLEAR_MATCH or several < CLEAR_PARENTS or totals < 3:
        return None
    for c in ct.columns:  # a price per piece: right only while every quantity is 1
        if c.name in (s.child_column, link.child_column) or not _numeric(c) or id_like_name(c.name):
            continue
        times = _gaps_sql(db, s, link, where, tol_abs, tol_pct, by=c.name)
        child = as_text(ct.column(link.child_column), db.table(s.parent_table).column(link.parent_column))("")
        joined = (f"{base}, x AS ({times} SELECT k, bad FROM m), q AS (SELECT {child} AS k, "
                  f"bool_or({qi(c.name)} <> 1) AS many FROM {ct.sql} GROUP BY 1) ")
        solved, many, wrong = db.con.execute(
            joined + "SELECT count(*) FILTER (WHERE m.bad AND NOT x.bad AND q.many), count(*) FILTER (WHERE q.many), "
                     "count(*) FILTER (WHERE q.many AND m.bad) FROM m JOIN x USING (k) JOIN q USING (k) "
                     "WHERE m.pv IS NOT NULL").fetchone()
        named = set(normalize(c.name).split("_")) & QUANTITY_WORDS
        if solved or (named and many and wrong / many > 1 - CLEAR_MATCH):
            return None
    return ok / n


def _gaps_sql(db, s: TotalsSpec, link: Link, where, tol_abs, tol_pct, by: str | None = None) -> str:
    """`WITH ... m AS (...)`: one row per parent with its value pv, the child sum cs and whether they differ (bad).
    by: a child column to multiply by before adding up."""
    pt, ct = db.table(s.parent_table), db.table(s.child_table)
    pk, fk = qi(link.parent_column), qi(link.child_column)
    lp, lc = pt.column(link.parent_column), ct.column(link.child_column)
    pcol, ccol = qi(s.parent_column), qi(s.child_column)
    part = f"CAST({ccol} AS DOUBLE)" + (f" * CAST({qi(by)} AS DOUBLE)" if by else "")
    pf = f" AND ({as_written(pt, where[pt.name])})" if pt.name in where else ""
    cf = f" AND ({as_written(ct, where[ct.name])})" if ct.name in where else ""
    rel = tol_pct / 100.0
    return (
        f"WITH par AS (SELECT {as_text(lp, lc)('')} AS k, CAST({pcol} AS DOUBLE) AS pv FROM {pt.sql} "
        f"WHERE {pk} IS NOT NULL{pf}), "
        f"ch AS (SELECT {as_text(lc, lp)('')} AS k, sum({part}) AS s, count(*) AS n FROM {ct.sql} "
        f"WHERE {fk} IS NOT NULL{cf} GROUP BY 1), "
        f"j AS (SELECT par.k, par.pv, coalesce(ch.s, 0) AS cs, ch.n IS NULL AS no_children, coalesce(ch.n, 0) AS n, "
        f"par.pv - coalesce(ch.s, 0) AS gap FROM par LEFT JOIN ch ON par.k = ch.k), "
        f"m AS (SELECT *, pv IS NOT NULL AND abs(gap) > greatest({tol_abs!r}, {rel!r} * abs(pv)) + 1e-9 AS bad FROM j) "
    )


def _run_one(db, s: TotalsSpec, link: Link, where, tol_abs, tol_pct, show_keys: bool, include_values: bool) -> dict:
    pt, ct = db.table(s.parent_table), db.table(s.child_table)
    base = _gaps_sql(db, s, link, where, tol_abs, tol_pct)
    (compared, parent_nulls, matches, no_children, typical_gap, typical_rel, higher, lower,
     total_gap) = db.con.execute(
        base + "SELECT count(*) FILTER (WHERE pv IS NOT NULL), count(*) FILTER (WHERE pv IS NULL), "
        "count(*) FILTER (WHERE pv IS NOT NULL AND NOT bad), count(*) FILTER (WHERE no_children AND pv IS NOT NULL), "
        "median(abs(gap)) FILTER (WHERE bad), median(gap / nullif(cs, 0)) FILTER (WHERE bad), "
        "count(*) FILTER (WHERE bad AND gap > 0), count(*) FILTER (WHERE bad AND gap < 0), "
        "sum(abs(gap)) FILTER (WHERE bad) FROM m"
    ).fetchone()
    worst = []
    if show_keys and compared - matches > 0:
        worst = [{"key": json_value(k), "parent_value": rnd(pv, 6), "child_sum": rnd(cs, 6), "gap": rnd(g, 6)}
                 for k, pv, cs, g in db.con.execute(
                     base + f"SELECT k, pv, cs, gap FROM m WHERE bad "
                            f"ORDER BY abs(gap) DESC, TRY_CAST(k AS DOUBLE) NULLS LAST, k LIMIT {WORST_ROWS}"
                 ).fetchall()]
    share = matches / compared if compared else None
    mism = compared - matches
    summary = _summary(pt.name, compared, share, mism, typical_gap, typical_rel, higher, lower)
    explanations = _explain(db, base, s, link, where, mism, include_values) if mism else []
    return {
        "id": f"{s.parent_table}.{s.parent_column} = sum({s.child_table}.{s.child_column})",
        "parent": {"table": s.parent_table, "column": s.parent_column, "key": link.parent_column},
        "child": {"table": s.child_table, "column": s.child_column, "key": link.child_column},
        "link": link.id,
        "origin": s.origin,
        "filters": {"parent": where.get(pt.name), "child": where.get(ct.name)},
        "tolerance": {"absolute": tol_abs, "percent": tol_pct},
        "parents_compared": compared,
        "parent_nulls": parent_nulls,
        "matches": matches,
        "match_share": rnd(share) if share is not None else None,
        "mismatches": mism,
        "parents_without_children": no_children,
        "typical_gap": rnd(typical_gap, 6),
        "typical_gap_share": rnd(typical_rel, 4),
        "parent_higher": higher,
        "parent_lower": lower,
        "total_gap": rnd(total_gap, 6),
        "worst": worst,
        "summary": summary,
        "explanations": explanations,
    }


# ------------------------------------------------------------------ explaining the gaps

MIN_PATTERN_ROWS = 3  # a ratio or a fixed difference needs at least this many gaps...
MIN_PATTERN_SHARE = 0.5  # ...and at least this share of them
STATUS_MAX_DISTINCT = 30
STATUS_MIN_SHARE_OF_GAPS = 0.6  # the value holds at least 60% of the gaps...
STATUS_MIN_BAD_SHARE = 0.8  # ...and at least 80% of the rows with that value differ


def _sql_text(v: str) -> str:
    return "'" + v.replace("'", "''") + "'"


def _where_name(name: str) -> str:
    return name if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name) else '"' + name.replace('"', '""') + '"'


def _of(n: int, total: int) -> str:
    return f"{n:,} of {n_of(total, 'gap')}"


def _fmt_ratio(r: float) -> str:
    s = f"{r:.4f}".rstrip("0").rstrip(".")
    return s


def _status_columns(db: Database, pt, s: TotalsSpec, link: Link) -> list[Column]:
    out = []
    for c in pt.columns:
        if c.name in (s.parent_column, link.parent_column) or c.id_like or (pt.name, c.name) in db.personal:
            continue
        p = c.profile or {}
        if c.kind in ("text", "boolean") and 2 <= (p.get("distinct") or 0) <= STATUS_MAX_DISTINCT:
            out.append(c)
    return out


def _explain(db: Database, base: str, s: TotalsSpec, link: Link, where: dict, bad: int, include_values: bool) -> list[dict]:
    """Common reasons for totals gaps, said in plain words, with a suggestion where there is one."""
    con = db.con
    pt = db.table(s.parent_table)
    key = as_text(pt.column(link.parent_column), db.table(s.child_table).column(link.child_column))("")
    out: list[dict] = []

    def add(pattern, rows, message, suggestion=None):
        out.append({"pattern": pattern, "rows": rows, "share": rnd(rows / bad, 4), "message": message,
                    "suggestion": suggestion})

    # 1. the gaps sit in one value of a status-like column of the parent table
    best = None
    for c in _status_columns(db, pt, s, link):
        rows = con.execute(
            base + f", st AS (SELECT {key} AS k, CAST({qi(c.name)} AS VARCHAR) AS v "
                   f"FROM {pt.sql}) "
                   "SELECT st.v, count(*) FILTER (WHERE m.bad), count(*), count(*) FILTER (WHERE m.bad AND m.pv = 0) "
                   "FROM m JOIN st ON m.k = st.k WHERE m.pv IS NOT NULL GROUP BY 1"
        ).fetchall()
        for v, b, n, z in rows:
            if b >= 2 and b / bad >= STATUS_MIN_SHARE_OF_GAPS and b / n >= STATUS_MIN_BAD_SHARE:
                if best is None or b > best[2]:
                    best = (c, v, b, n, z)

    # 2. the parent is 0 while child rows add up to more
    zero = con.execute(base + "SELECT count(*) FROM m WHERE bad AND pv = 0").fetchone()[0]
    zero_shown = zero and (zero >= MIN_PATTERN_ROWS or zero / bad >= MIN_PATTERN_SHARE)
    pname = f"{s.parent_table}.{s.parent_column}"
    if best:
        c, v, b, n, z = best
        shown = f"no {c.name}" if v is None else f"{c.name} = '{v}'" if include_values else f"the same {c.name}"
        cond = (f"{_where_name(c.name)} <> {_sql_text(v)}" if v is not None
                else f"{_where_name(c.name)} IS NOT NULL")
        if pt.name in where:
            cond = f"({where[pt.name]}) AND {cond}"
        detail = "every such row differs" if b == n else f"{b / n * 100:.0f}% of those rows differ"
        if zero_shown and z == zero:  # the zero parents are these rows: say it once
            detail += f", and {pname} is 0 in {'all' if z == b else z} of them"
            zero_shown = False
        add("status_value", b,
            f"{_of(b, bad)} are rows with {shown} ({detail}): probably rows to leave out of the check",
            f'--where "{pt.name}: {cond}"' if include_values or v is None else None)
    if zero_shown:
        add("zero_parent", zero, f"{_of(zero, bad)} have {pname} = 0 while child rows add up to more: probably "
                                 f"cancelled or void rows; leave them out with --where \"{pt.name}: ...\"")

    # 3. parents with no child rows at all
    lonely = con.execute(base + "SELECT count(*) FROM m WHERE bad AND no_children").fetchone()[0]
    if lonely and (lonely >= MIN_PATTERN_ROWS or lonely / bad >= MIN_PATTERN_SHARE):
        add("no_children", lonely, f"{_of(lonely, bad)} are {s.parent_table} rows with no {s.child_table} rows at all "
                                   f"(child sum 0): deleted child rows, or a parent made without lines")

    # The patterns below look at real gaps only: a zero parent or no children says nothing about tax or fees.
    real = "bad AND pv <> 0 AND NOT no_children AND cs <> 0"
    # 4. constant ratio: tax, a surcharge or a discount
    cands = [r for (r,) in con.execute(
        base + f"SELECT round(pv / cs, 3) AS r FROM m WHERE {real} GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 3"
    ).fetchall()]
    def fits(r0: float) -> int:
        return con.execute(
            base + f"SELECT count(*) FROM m WHERE {real} AND "
                   f"abs(pv - {r0!r} * cs) <= greatest(0.015 * greatest(n, 1), 0.0005 * abs(pv))"
        ).fetchone()[0]

    best_ratio = None
    for r0 in cands:
        if r0 is None or abs(r0 - 1) < 0.001 or r0 <= 0:
            continue
        n = fits(r0)
        if best_ratio is None or n > best_ratio[0]:
            best_ratio = (n, r0)
    if best_ratio and best_ratio[0] >= MIN_PATTERN_ROWS and best_ratio[0] / bad >= MIN_PATTERN_SHARE:
        n, r = best_ratio
        for digits in (2, 3):  # the simplest ratio that fits as many rows: 1.18, not 1.1797
            if fits(round(r, digits)) >= n:
                r = round(r, digits)
                break
        what = (f"tax or a surcharge of {(r - 1) * 100:.4g}%" if r > 1 else f"a discount of {(1 - r) * 100:.4g}%")
        add("ratio", n, f"{s.parent_table}.{s.parent_column} = {_fmt_ratio(r)} \u00d7 the child sum in "
                        f"{n / bad * 100:.0f}% of gaps ({n:,} of {bad:,}): looks like {what}")

    # 5. constant difference: a fixed fee (shipping) or a fixed deduction
    row = con.execute(
        base + f"SELECT round(gap, 2) AS d, count(*) AS c FROM m WHERE {real} GROUP BY 1 ORDER BY c DESC, 1 LIMIT 1"
    ).fetchone()
    if row and row[1] >= MIN_PATTERN_ROWS and row[1] / bad >= MIN_PATTERN_SHARE and abs(row[0]) > 0:
        d, n = row
        what = "a fixed fee such as shipping" if d > 0 else "a fixed deduction such as a voucher"
        sign = "+" if d > 0 else "\u2212"
        add("difference", n, f"{s.parent_table}.{s.parent_column} = the child sum {sign} {_num(abs(d))} in "
                             f"{n / bad * 100:.0f}% of gaps ({n:,} of {bad:,}): looks like {what}")

    # 6. rounding-sized gaps: about a cent per child row
    rn, worst = con.execute(
        base + "SELECT count(*), max(abs(gap)) FROM m WHERE bad AND abs(gap) <= greatest(0.05, 0.01 * n)"
    ).fetchone()
    if rn and rn / bad >= MIN_PATTERN_SHARE:
        tol = math.ceil(worst * 100 - 1e-9) / 100
        add("rounding", rn, f"{_of(rn, bad)} are rounding-sized (at most {_num(worst)}): probably rounding of each "
                            f"child row", f"--tolerance {tol:g}")

    out.sort(key=lambda x: -x["rows"])
    return out


def _num(x: float) -> str:
    if x is None:
        return "-"
    if abs(x - round(x)) < 1e-9:
        return f"{int(round(x)):,}"
    return f"{x:,.2f}"


def _summary(parent, compared, share, mism, gap, rel, higher, lower) -> str:
    if not compared:
        return f"no {parent} rows to compare"
    pct = f"{share * 100:.1f}%".replace(".0%", "%")
    s = f"matches in {pct} of {compared:,} {parent} rows"
    if mism:
        s += f"; typical gap {_num(gap)}"
        if rel is not None:
            r = abs(rel)
            if 0.995 <= r <= 1.005:
                s += " (as large as the child sum)"
            elif r < 10:
                s += f" ({r * 100:.1f}% of the child sum)".replace(".0%", "%")
            else:
                s += f" ({r:,.0f} times the child sum)"
        if higher and not lower:
            s += "; the parent is higher in every mismatch"
        elif lower and not higher:
            s += "; the parent is lower in every mismatch"
        else:
            s += f"; parent higher in {higher:,}, lower in {lower:,}"
    return s
