"""The totals check: a number of the parent row against what its child rows add up to, along a link. Advisory only.

Real totals often differ for good reasons (tax, discounts, shipping, refunds, deleted or cancelled rows, rounding), so the result is
information ("matches in X% of rows, typical gap Y"), never an error unless the user asks for one with `--fail-on totals`.

Pairs are found by name. When the two names share a word (total ~ line_total), half of the rows adding up is enough to report the pair.
Names that only fit each other (total ~ amount, grand_total ~ subtotal, total ~ price) are reported when nearly all rows add up, several
of them from more than one child row, and no other column turns out to be a quantity that the child column has to be multiplied by
(`_adds_up_clearly`). totalforms.py finds the totals that need more than one column, and the counts and averages that a parent row
keeps; totalwhy.py looks for the reason when a total is off.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .keys import Link
from .conditions import as_written, check_condition, sql_condition
from .loader import Column, Database, InputError, Table, as_text, paired, qi, set_aside
from .names import id_like_name, normalize, singular, table_stems
from .sqlitetext import itself, stray_text
from .sqltext import _NAMED, engine, free_name, sql_join, sql_name, sql_one_per_key, sql_readable, sql_table, sql_unreadable
from .util import DATABASES, json_value, percent, rnd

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

# what is done with one more column: as the report says it, and in SQL. A share is 0.2, a percentage is 20
HOW = {"x": (" x {}", " * {}"), "+": (" + {}", " + {}"), "-": (" - {}", " - {}"),
       "x+": (" x (1 + {})", " * (1 + {})"), "x-": (" x (1 - {})", " * (1 - {})"),
       "%+": (" x (1 + {} / 100)", " * (1 + {} / 100.0)"), "%-": (" x (1 - {} / 100)", " * (1 - {} / 100.0)")}
SUM, COUNT, AVERAGE = "sum", "count", "average"


@dataclass
class TotalsSpec:
    parent_table: str
    parent_column: str
    child_table: str
    child_column: str  # "" when the child rows are only counted
    origin: str = "user"  # user (--total), config (the links file) or auto (found by name)
    tolerance: float | None = None  # per check, from the links file; None: the run's setting
    tolerance_pct: float | None = None
    where: dict[str, str] | None = None  # per check, added to (and overriding) the run's filters
    loose: bool = False  # auto: the names fit but share no word, so the numbers must be clear
    parts: tuple = ()  # more columns of the child row, (HOW, column): (("x", "unit_price"), ("x-", "discount"))
    plus: tuple = ()  # columns of the parent row that go with the sum: (("+", "shipping"), ("-", "voucher"))
    how: str = SUM  # sum, count or average
    written: str | None = None  # the child side as the user wrote it, when it can be read in two ways

    @property
    def id(self) -> str:
        child = f"{self.child_table}.{self.child_column}" if self.child_column else self.child_table
        inside, behind = ("".join(HOW[h][0].format(c) for h, c in more) for more in (self.parts, self.plus))
        return f"{self.parent_table}.{self.parent_column} = {self.how}({child}{inside}){behind}"

    @property
    def plain(self) -> bool:
        """One column against the sum of one other."""
        return self.how == SUM and not self.parts and not self.plus


@dataclass
class Check:
    """A totals check that is ready to run: the link to add up along, and what the run and the links file say about it."""
    spec: TotalsSpec
    link: Link
    where: dict[str, str]
    tol: float
    pct: float


# ------------------------------------------------------------------ what the user writes

_SHARE = re.compile(r"\(\s*1\s*([+-])\s*(.+?)\s*(/\s*100(?:\.0)?)?\s*\)")
_NEXT = re.compile(r"\s*[*\u00d7]\s*|\s+x\s+|\s+([+-])\s+(?![^(]*\))")
_CALL = re.compile(r"(sum|count|avg|average)\s*\(", re.I)


def _call(text: str) -> tuple[str, str, str] | None:
    """`sum(a x (1 - b)) + c` -> sum, `a x (1 - b)`, `+ c`."""
    m = _CALL.match(text)
    depth = 1
    for i in range(m.end() if m else len(text), len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if not depth:
            how, rest = m[1].lower(), text[i + 1:].strip()
            return {"sum": SUM, "count": COUNT}.get(how, AVERAGE), text[m.end():i].strip(), " " + re.sub(r"^([+-])\s*", r"\1 ", rest)
    return None


def _terms(text: str) -> list[tuple[str, str]]:
    """`quantity x unit_price x (1 - discount) + tax` -> x quantity, x unit_price, x- discount, + tax."""
    out, start, sign = [], 0, "x"
    for m in [*_NEXT.finditer(text), None]:
        term = text[start:m.start() if m else len(text)].strip()
        share = _SHARE.fullmatch(term) if sign == "x" else None
        if term:
            out.append((("%" if share[3] else "x") + share[1], share[2]) if share else (sign, term))
        if m:
            start, sign = m.end(), m[1] or "x"
    return out


def parse_total_spec(text: str) -> TotalsSpec:
    """`orders.total = order_items.line_total` (parent = child), or as the report writes it, with more columns:
    `orders.total = sum(order_items.quantity x unit_price) + shipping`, `customers.order_count = count(orders)`."""
    if "=" not in text:
        raise InputError(f"--total needs the form PARENT_TABLE.COLUMN=CHILD_TABLE.COLUMN, got: {text}")
    left, right = (s.strip() for s in text.split("=", 1))
    if _call(left) and not _call(right):
        left, right = right, left
    how, child, rest = _call(right) or (SUM, right, "")
    plus = _terms(rest)
    pt, dot, pc = left.rpartition(".")
    if not dot:
        raise InputError(f"--total: '{left}' must be TABLE.COLUMN")
    if how == COUNT:
        return TotalsSpec(pt.strip(), pc.strip(), child.removesuffix(".*").strip(), "", "user", plus=tuple(plus), how=how)
    (_, first), *parts = _terms(child) or [("x", "")]
    ct, dot, cc = first.rpartition(".")
    if not dot:
        raise InputError(f"--total: '{child}' must be TABLE.COLUMN")
    return TotalsSpec(pt.strip(), pc.strip(), ct.strip(), cc.strip(), "user", parts=tuple(parts), plus=tuple(plus), how=how,
                      written=child if parts else None)


def parse_where(text: str) -> tuple[str, str]:
    """`orders: status <> 'cancelled'` -> ("orders", "status <> 'cancelled'")."""
    if ":" not in text:
        raise InputError(f"--where needs the form 'TABLE: SQL condition', got: {text}")
    t, expr = text.split(":", 1)
    if not t.strip() or not expr.strip():
        raise InputError(f"--where needs the form 'TABLE: SQL condition', got: {text}")
    return t.strip(), expr.strip()


def _find_table(db: Database, name: str) -> Table:
    t = db.find_table(name)
    if t is None:
        raise InputError(f"--total: no table named '{name}'. Tables: {', '.join(x.name for x in db.tables)}")
    return t


def _resolve(db: Database, s: TotalsSpec) -> TotalsSpec:
    """The check with the names that its tables and columns really have."""
    if s.written:  # a column can be called "Price - EUR"
        table, _, column = s.written.rpartition(".")
        t = db.find_table(table)
        if t and column.lower() in [c.name.lower() for c in t.columns]:
            s = replace(s, child_table=table, child_column=column, parts=())
    pt, ct = _find_table(db, s.parent_table), _find_table(db, s.child_table)

    def number(t: Table, name: str) -> str:
        table, _, column = name.rpartition(".")
        c = t.find_column(column if table and db.find_table(table) is t else name, "--total")
        if not numeric(c):
            raise InputError(f"--total: {t.name}.{c.name} does not hold numbers (it is {c.type})")
        return c.name

    return replace(s, parent_table=pt.name, parent_column=number(pt, s.parent_column), child_table=ct.name,
                   child_column=number(ct, s.child_column) if s.child_column else "", origin=s.origin if s.origin != "auto" else "user",
                   parts=tuple((h, number(ct, c)) for h, c in s.parts), plus=tuple((h, number(pt, c)) for h, c in s.plus))


def _validate_where(db: Database, where: dict[str, str]) -> dict[str, str]:
    out = {}
    for tname, expr in where.items():
        t = db.find_table(tname)
        if t is None:
            raise InputError(f"--where: no table named '{tname}'. Tables: {', '.join(x.name for x in db.tables)}")
        check_condition(db.con, t, expr, "--where")
        out[t.name] = expr
    return out


# ------------------------------------------------------------------ pairs that are found by name

def numeric(c: Column) -> bool:
    return c.kind in ("integer", "decimal") and not c.is_text


def money_words(name: str) -> set[str]:
    return set(normalize(name).split("_")) & MONEY_WORDS


def subject(name: str, *tables: str) -> set[str]:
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
            if pc.name == l.parent_column or not numeric(pc) or id_like_name(pc.name):
                continue
            ptok = money_words(pc.name)
            if not ptok:
                continue
            for cc in ct.columns:
                if cc.name == l.child_column or not numeric(cc) or id_like_name(cc.name):
                    continue
                shared = ptok & money_words(cc.name)
                same_subject = (subject(pc.name, pt.name, ct.name) == subject(cc.name, pt.name, ct.name)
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


def _find_link(links: list[Link], parent: str, child: str) -> Link | None:
    cands = [l for l in links if l.parent_table == parent and l.child_table == child and l.status != "rejected"
             and not l.composite]  # the totals check sums along one column
    order = {"declared": 0, "configured": 0, "inferred": 1, "possible": 2}
    cands.sort(key=lambda l: (order[l.status], -(l.score or 0)))
    return cands[0] if cands else None


def run_totals(db: Database, links: list[Link], specs: list[TotalsSpec] | None = None,
               where: dict[str, str] | None = None, tolerance: float = DEFAULT_TOLERANCE,
               tolerance_pct: float = 0.0, auto: bool = True, include_values: bool = True) -> list[dict]:
    from .totalforms import better_form, more_totals

    where = _validate_where(db, where or {})
    todo = [replace(_resolve(db, s), where=_validate_where(db, s.where) if s.where else None) for s in specs or []]
    if auto:
        have = {(s.parent_table, s.parent_column, s.child_table, s.child_column) for s in todo}
        todo += [s for s in auto_specs(db, links)
                 if (s.parent_table, s.parent_column, s.child_table, s.child_column) not in have]

    def ready(s: TotalsSpec, link: Link) -> Check:
        return Check(s, link, {**where, **(s.where or {})}, tolerance if s.tolerance is None else s.tolerance,
                     tolerance_pct if s.tolerance_pct is None else s.tolerance_pct)

    results, loose = [], []
    for s in todo:
        if db.table(s.child_table).sampled:  # rows that were not read would be missing from every sum
            if s.origin != "auto":
                db.warnings.append(f"The totals check {s.id} was not done: only part of {s.child_table} was read. Leave out --sample to check it.")
            continue
        link = _find_link(links, s.parent_table, s.child_table)
        if link is None:
            raise InputError(
                f"--total: no link was found from {s.child_table} to {s.parent_table}, so there is nothing to sum "
                f"along. Check the table order: PARENT.column=CHILD.column."
            )
        check = ready(s, link)
        if s.loose:
            if share := _adds_up_clearly(db, check):
                loose.append((-share, len(loose), check))
            continue
        r = _run_one(db, check, include_values)
        if s.origin == "auto" and r["parents_compared"] and r["match_share"] < MIN_AUTO_MATCH and not any(
                x["pattern"] in ("ratio", "difference", "rounding", "status_value", "left_out", "copies") for x in r["explanations"]):
            continue  # the names looked like a total, the numbers say it is not one: nothing to report
        if s.origin == "auto" and r["parents_compared"] >= 5:
            whole, part = db.table(s.parent_table).column(s.parent_column), db.table(s.child_table).column(s.child_column)
            if whole.distinct == 1 and (r["match_share"] < 0.5 or part.distinct == 1 and part.low == whole.low):
                continue  # one amount for all rows is a fee or a price; it is a total only when most of them add up, and not a copy of it
        results.append((check, r))
    # Each total is explained once, and each child column explains one total: the pair that fits best.
    used = {(c.spec.parent_table, c.spec.parent_column, c.spec.child_table, "whole") for c, _ in results}
    used |= {(c.spec.parent_table, c.spec.child_column, c.spec.child_table, "part") for c, _ in results}
    for _, _, check in sorted(loose, key=lambda x: x[:2]):
        s = check.spec
        mine = {(s.parent_table, s.parent_column, s.child_table, "whole"), (s.parent_table, s.child_column, s.child_table, "part")}
        if not mine & used:
            used |= mine
            results.append((check, _run_one(db, check, include_values)))
    # A total can be more than the sum of one column: quantity x price, a discount, tax and shipping next to it.
    for i, (check, r) in enumerate(results):
        if r["mismatches"] and (more := better_form(db, check)):
            if check.spec.origin == "auto":
                check = replace(check, spec=more)
                results[i] = check, _run_one(db, check, include_values)
            else:
                _suggest(db, r, check, more)
    if auto:
        results += [(check, _run_one(db, check, include_values)) for check in more_totals(db, links, results, ready)]
    return [r for _, r in results]


def _suggest(db: Database, r: dict, check: Check, more: TotalsSpec) -> None:
    """The user named the pair, so it is checked as it is, and the report says what is missing in it."""
    left = db.con.execute(gaps_sql(db, replace(check, spec=more)) + "SELECT count(*) FILTER (WHERE bad) FROM m").fetchone()[0]
    n, bad = r["mismatches"] - left, r["mismatches"]
    r["explanations"].insert(0, {
        "pattern": "columns", "rows": n, "share": rnd(n / bad, 4),
        "message": f"{n:,} of {bad:,} gaps {'goes' if n == 1 else 'go'} away with {more.id}", "suggestion": f'--total "{more.id}"'})


def _adds_up_clearly(db: Database, check: Check) -> float | None:
    """The share of parents that add up, when it is clear enough to report a pair whose names share no word."""
    s, link = check.spec, check.link
    ct = db.table(s.child_table)
    base = gaps_sql(db, check)
    n, ok, several, totals = db.con.execute(
        base + "SELECT count(*), count(*) FILTER (WHERE NOT bad), count(*) FILTER (WHERE NOT bad AND n >= 2 AND pv <> 0), "
               "count(DISTINCT pv) FILTER (WHERE NOT bad AND n >= 2 AND pv <> 0) FROM m WHERE pv IS NOT NULL").fetchone()
    if not n or ok / n < CLEAR_MATCH or several < CLEAR_PARENTS or totals < 3:
        return None
    for c in ct.columns:  # a price per piece: right only while every quantity is 1
        if c.name in (s.child_column, link.child_column) or not numeric(c) or id_like_name(c.name):
            continue
        times = gaps_sql(db, replace(check, spec=replace(s, parts=(("x", c.name),))))
        child = paired(ct.column(link.child_column), db.table(s.parent_table).column(link.parent_column))("")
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


# ------------------------------------------------------------------ one check

def _double(column: str) -> str:
    return f"CAST({qi(column)} AS DOUBLE)"


def child_value(s: TotalsSpec) -> str:
    """What one child row adds, in DuckDB's SQL."""
    return "1" if s.how == COUNT else _double(s.child_column) + "".join(
        HOW[h][1].format(_double(c) if h == "x" else f"coalesce({_double(c)}, 0)") for h, c in s.parts)


def tolerance_of(db: Database, check: Check) -> float:
    """How far apart the two may be. An average that is kept with one digit (4.3) can be 0.05 away from the exact one."""
    if check.spec.how != AVERAGE:
        return check.tol
    pt = db.table(check.spec.parent_table)
    digits = db.con.execute(f"SELECT max(length(rtrim(split_part(CAST({qi(check.spec.parent_column)} AS VARCHAR), '.', 2), '0'))) FROM {pt.sql}").fetchone()[0]
    return max(check.tol, 0.5 * 10 ** -(digits or 0))


def _lost(t: Table, *names: str) -> str:
    """The condition that a row of Table.every has an amount that could not be read (12 kg, NaN) in one of these columns: nobody knows what it
    adds up to."""
    return " OR ".join(f"{set_aside(c)} IS NOT NULL" for c in t.columns if c.name in names and c.aside)


def gaps_sql(db: Database, check: Check, once: bool = False) -> str:
    """`WITH ... m AS (...)`: one row per parent with its value pv, what the child rows give cs, and whether the two differ (bad).
    once: child rows that are exact copies of each other count once."""
    s, link, where = check.spec, check.link, check.where
    pt, ct = db.table(s.parent_table), db.table(s.child_table)
    lp, lc = pt.column(link.parent_column), ct.column(link.child_column)
    pf = f" AND ({as_written(pt, where[pt.name])})" if pt.name in where else ""
    cf = f" AND ({as_written(ct, where[ct.name])})" if ct.name in where else ""
    more = "".join(f", {_double(c)} AS p{i}" for i, (_, c) in enumerate(s.plus))
    lost, of_rows = _lost(pt, *(c for _, c in s.plus)), _lost(ct, s.child_column, *(c for _, c in s.parts))
    pv = f"CASE WHEN {lost} THEN NULL ELSE {_double(s.parent_column)} END" if lost else _double(s.parent_column)
    par = (f"SELECT {paired(lp, lc)('')} AS k, {as_text(lp, lc)('')} AS key, {pv} AS pv{more} FROM {pt.every} "
           f"WHERE {qi(lp.name)} IS NOT NULL{pf}")
    if pt.shares(lp.name):  # two rows with one key and different totals: nobody can say to which the child rows belong
        cols = ["pv"] + [f"p{i}" for i in range(len(s.plus))]
        par = (f"SELECT k, min(key) AS key, {', '.join(f'min({c}) AS {c}' for c in cols)} FROM ({par}) GROUP BY k "
               f"HAVING {' AND '.join(f'count(DISTINCT {c}) <= 1' for c in cols)}")
    rows = f"(SELECT DISTINCT * FROM {ct.every})" if once else ct.every
    pv, also = ("CASE WHEN ch.lost THEN NULL ELSE par.pv END", f", bool_or({of_rows}) AS lost") if of_rows else ("par.pv", "")
    cs = "coalesce(ch.s, 0)" + "".join(HOW[h][1].format(f"coalesce(par.p{i}, 0)") for i, (h, _) in enumerate(s.plus))
    return (
        f"WITH par AS ({par}), "
        f"ch AS (SELECT {paired(lc, lp)('')} AS k, {'avg' if s.how == AVERAGE else 'sum'}({child_value(s)}) AS s, count(*) AS n{also} FROM {rows} "
        f"WHERE {qi(lc.name)} IS NOT NULL{cf} GROUP BY 1), "
        f"j AS (SELECT par.k, par.key, {pv} AS pv, {cs} AS cs, ch.n IS NULL AS no_children, coalesce(ch.n, 0) AS n, "
        f"par.pv - ({cs}) AS gap FROM par LEFT JOIN ch ON par.k = ch.k{' WHERE ch.n IS NOT NULL' if s.how == AVERAGE else ''}), "
        f"m AS (SELECT *, pv IS NOT NULL AND abs(gap) > greatest({tolerance_of(db, check)!r}, {check.pct / 100.0!r} * abs(pv)) + 1e-9 AS bad FROM j) "
    )


def _shown_sql(db: Database, check: Check) -> str | None:
    """SQL for the reader that lists the parent rows that differ, with what the total should be."""
    s, link = check.spec, check.link
    pt, ct = db.table(s.parent_table), db.table(s.child_table)
    lp, lc = pt.column(link.parent_column), ct.column(link.child_column)
    on, (only, other) = sql_join(lc, lp), (sql_condition(t, x) if (x := check.where.get(t.name)) else None for t in (pt, ct))
    if on is None or (only or other) and (db.kind in DATABASES or db.dump_engine) or only and pt.shares(lp.name):
        return None  # the conditions are DuckDB's SQL
    value = "COUNT(*)" if s.how == COUNT else sql_name(s.child_column) + "".join(
        HOW[h][1].format(sql_name(c) if h == "x" else f"COALESCE({sql_name(c)}, 0)") for h, c in s.parts)
    value = {SUM: f"SUM({value})", AVERAGE: f"AVG(1.0 * {value})"}.get(s.how, value)
    fk, total, found = sql_name(lc.name), f"p.{sql_name(s.parent_column)}", free_name("child_total", ct)
    lines = f"SELECT {fk}, {value} AS {found} FROM {sql_table(ct.name)}{f' WHERE {other}' if other else ''} GROUP BY {fk}"
    rows = f"(SELECT * FROM {sql_table(pt.name)} WHERE {only})" if only else sql_one_per_key(pt, lp.name, s.parent_column, *(c for _, c in s.plus))
    should = f"c.{found}" if s.how == AVERAGE else f"COALESCE(c.{found}, 0)"
    should += "".join(HOW[h][1].format(f"COALESCE(p.{sql_name(c)}, 0)") for h, c in s.plus)
    gap = f"ABS({total} - {f'({should})' if s.plus else should})"
    cond = f"{gap} > " + f"{tolerance_of(db, check) + 1e-9:.9f}".rstrip("0").rstrip(".")
    if check.pct:
        cond += f"\n  AND {gap} > ABS({total}) * {check.pct / 100:g}"
    if lp.profile and lp.profile["nulls"]:
        cond += f"\n  AND p.{sql_name(lp.name)} IS NOT NULL"
    cond += sql_readable(*(pt.column(c) for c in (s.parent_column, *(c for _, c in s.plus))), ref="p.")
    odd = [x for c in map(ct.column, filter(None, (s.child_column, *(c for _, c in s.parts)))) if c.aside and (x := sql_unreadable(c, "c.") or _left_empty(c))]
    if odd:
        texts = engine() not in _NAMED and any(ct.column(n).stored for n in (s.child_column, *(c for _, c in s.parts)) if n)
        cond += f"\n  AND NOT EXISTS (SELECT 1 FROM {itself(ct.name) if texts else f'{sql_table(ct.name)} c'} WHERE {on} AND ({' OR '.join(odd)}))"
    return (f"SELECT p.{sql_name(lp.name)}, {total}, {should} AS should_be\nFROM {rows} p\n{'' if s.how == AVERAGE else 'LEFT '}JOIN ({lines}) c ON {on}\n"
            f"WHERE {cond}\nORDER BY {gap} DESC;")


def _left_empty(c) -> str | None:
    """sql_unreadable for a text file: who reads the column as numbers has nothing there. None when other rows are empty, too. Where the column of a
    source with types is read by the query itself (sqlitetext.py), the texts can be asked for."""
    if c.stored and c.strays and engine() not in _NAMED:
        return stray_text(c, f"c.{sql_name(c.name)}")
    return f"c.{sql_name(c.name)} IS NULL" if c.strays and c.profile and c.profile["nulls"] == c.strays["rows"] else None


def _exact_sql(db: Database, check: Check) -> str:
    """DuckDB's SQL for the rows that _shown_sql lists, with what only Table.every knows: which rows had an amount that could not be read."""
    s, pt, ct = check.spec, db.table(check.spec.parent_table), db.table(check.spec.child_table)
    added = [ct.column(c) for c in (s.child_column, *(c for _, c in s.parts)) if c] + [pt.column(c) for _, c in s.plus]
    should = "CAST(cs AS HUGEINT)" if s.how != AVERAGE and all(c.kind == "integer" for c in added) else "cs"
    return (f"{gaps_sql(db, check)}SELECT key AS {qi(check.link.parent_column)}, CAST(pv AS {pt.column(s.parent_column).db_type}) AS {qi(s.parent_column)}, "
            f"{should} AS should_be FROM m WHERE bad ORDER BY round(abs(gap), 6) DESC, key")


def _run_one(db: Database, check: Check, include_values: bool) -> dict:
    from .totalwhy import explain

    s, link = check.spec, check.link
    pt, ct = db.table(s.parent_table), db.table(s.child_table)
    base = gaps_sql(db, check)
    (compared, parent_nulls, matches, no_children, typical_gap, typical_rel, higher, lower,
     total_gap) = db.con.execute(
        base + "SELECT count(*) FILTER (WHERE pv IS NOT NULL), count(*) FILTER (WHERE pv IS NULL), "
        "count(*) FILTER (WHERE pv IS NOT NULL AND NOT bad), count(*) FILTER (WHERE no_children AND pv IS NOT NULL), "
        "median(abs(gap)) FILTER (WHERE bad), median(gap / nullif(cs, 0)) FILTER (WHERE bad), "
        "count(*) FILTER (WHERE bad AND gap > 0), count(*) FILTER (WHERE bad AND gap < 0), "
        "sum(abs(gap)) FILTER (WHERE bad) FROM m"
    ).fetchone()
    mism = compared - matches
    worst, explanations = [], []
    if mism:  # the rows that differ are kept: every reason that is tried looks at them again
        db.con.execute(f"CREATE OR REPLACE TEMP TABLE rp_gaps AS {base} SELECT * FROM m WHERE bad")
        try:
            if include_values and not {(pt.name, link.parent_column), (pt.name, s.parent_column)} & db.hidden:
                worst = [{"key": json_value(k), "parent_value": rnd(pv, 6), "child_sum": rnd(cs, 6), "gap": rnd(g, 6)}
                         for k, pv, cs, g in db.con.execute(
                             f"SELECT key, pv, cs, gap FROM rp_gaps ORDER BY round(abs(gap), 6) DESC, TRY_CAST(key AS DOUBLE) NULLS LAST, key LIMIT {WORST_ROWS}"
                         ).fetchall()]
            explanations = explain(db, check, mism, include_values)
        finally:
            db.con.execute("DROP TABLE IF EXISTS rp_gaps")
    share, shown = matches / compared if compared else None, _shown_sql(db, check) if mism else None
    if shown and (_lost(ct, s.child_column, *(c for _, c in s.parts)) or _lost(pt, s.parent_column, *(c for _, c in s.plus))):
        db.exactly[shown] = _exact_sql(db, check)
    summary = _summary(pt.name, compared, share, mism, typical_gap, typical_rel, higher, lower, what_is_added(s))
    return {
        "id": s.id,
        "parent": {"table": s.parent_table, "column": s.parent_column, "key": link.parent_column, "columns": [s.parent_column, *(c for _, c in s.plus)]},
        "child": {"table": s.child_table, "column": s.child_column or None, "key": link.child_column,
                  "columns": [s.child_column, *(c for _, c in s.parts)] if s.child_column else []},
        "how": s.how,
        "link": link.id,
        "origin": s.origin,
        "filters": {"parent": check.where.get(pt.name), "child": check.where.get(ct.name)},
        "tolerance": {"absolute": tolerance_of(db, check), "percent": check.pct},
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
        "sql": shown,
    }


def what_is_added(s: TotalsSpec) -> str:
    """What the parent number is compared with, in words."""
    return {COUNT: "the count", AVERAGE: "the average"}.get(s.how) or ("the sum" if s.plus else "the child sum")


def num(x: float) -> str:
    if x is None:
        return "-"
    if abs(x - round(x)) < 1e-9:
        return f"{int(round(x)):,}"
    return f"{x:,.2f}"


def _summary(parent, compared, share, mism, gap, rel, higher, lower, what) -> str:
    if not compared:
        return f"no {parent} rows to compare"
    s = f"matches in {percent(share)} of {compared:,} {parent} rows"
    if mism:
        s += f"; typical gap {num(gap)}"
        if rel is not None:
            r = abs(rel)
            if 0.995 <= r <= 1.005:
                s += f" (as large as {what})"
            elif r < 10:
                s += f" ({r * 100:.1f}% of {what})".replace(".0%", "%")
            else:
                s += f" ({r:,.0f} times {what})"
        if higher and not lower:
            s += "; the parent is higher in every mismatch"
        elif lower and not higher:
            s += "; the parent is lower in every mismatch"
        else:
            s += f"; parent higher in {higher:,}, lower in {lower:,}"
    return s
