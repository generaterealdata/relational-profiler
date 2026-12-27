"""Rules between the rows of two linked tables, found from the data: nearly every order has order lines, an order has one invoice, a
shipped order has a shipment and a cancelled one has no payment, the last order date of a customer is the date of the last order, and
nobody is their own boss.

They are listed with the rules of rules.py, have the same form, and are as careful: a rule counts only when nearly all rows keep it,
and it is a finding (confidence "high") only when the names say the same as the data.
"""

from __future__ import annotations

import math

from .keys import Link
from .loader import Column, Table, as_text, paired, qi
from .names import called_after, made_of, normalize, singular
from .rules import DATES, EXAMPLES, PRICE_WORDS, STATE_WORDS, STATUS_WORDS, TARGET_WORDS, _Ctx, _is_state, _related, _words, rule_result
from .sqltext import sql_dates, sql_is_one_of, sql_join, sql_literal, sql_name, sql_table
from .util import example, json_value, n_of, percent

MIN_PARENTS = 50  # fewer rows say little about what is usual
FEW = 0.01  # the share of rows that may break a rule
RISING = {"parent", "manager", "supervisor", "boss", "reports_to", "superior", "mentor", "head", "lead", "leader", "root", "ancestor", "belongs_to"}
# what a state says about another table, where the two words are not alike
SAYS = {"paid": {"payment", "receipt", "transaction"}, "settled": {"payment"}, "shipped": {"shipment", "shipping", "delivery", "parcel", "dispatch"},
        "sent": {"shipment", "delivery", "mail", "dispatch"}, "delivered": {"delivery", "shipment"}, "billed": {"invoice", "bill"},
        "invoiced": {"invoice", "bill"}, "refunded": {"refund", "credit"}, "returned": {"return", "refund"}, "fulfilled": {"shipment", "delivery"},
        "rented": {"rental"}, "sold": {"sale", "order"}, "booked": {"booking"}, "tested": {"test", "result"}, "graded": {"grade", "result"}}
NOTHING_YET = {"cancelled", "canceled", "void", "voided", "draft", "rejected", "deleted", "declined", "failed", "open", "new", "pending", "planned"}
NEWEST, OLDEST = {"last", "latest", "recent", "newest"}, {"first", "earliest", "oldest"}  # customers.last_order_date
WHEN = {"date", "day", "time", "at", "on", "timestamp", "ts", "dt", "datetime", "most"}
MOVES = {"payment", "receipt", "transaction", "shipment", "shipping", "delivery", "invoice", "bill", "refund", "parcel", "dispatch"}


def _links(ctx: _Ctx) -> list[tuple[Link, Table, Table, Column, Column]]:
    """The links that the report believes, between tables that were read as a whole."""
    out = []
    for l in ctx.links:
        if l.accepted and not l.composite:
            child, parent = ctx.db.table(l.child_table), ctx.db.table(l.parent_table)
            if not child.sampled and not parent.sampled and not parent.shares(l.parent_column):
                out.append((l, child, parent, child.column(l.child_column), parent.column(l.parent_column)))
    return out


def _exists(child: Table, fk: Column, key: Column) -> str:
    """DuckDB: the row p of the parent has rows in the child table."""
    return f"{paired(key, fk)('p.')} IN (SELECT {paired(fk, key)('')} FROM {child.sql} WHERE {qi(fk.name)} IS NOT NULL)"


def _shown(child: Table, fk: Column, key: Column) -> str | None:
    on = sql_join(fk, key)
    return f"EXISTS (SELECT 1 FROM {sql_table(child.name)} c WHERE {on})" if on else None


def _expected(child: Table, parent: Table) -> bool:
    """It can be said at all how many rows belong to a row of the parent: it is called after it, or the parent holds things that
    happened on a day (orders, rentals). A list of cities or countries can hold more, or less, than what is used."""
    from .rowchecks import _main_date

    return bool(called_after(child.name, parent.name)) or _main_date(parent) is not None


def _rows(ctx: _Ctx, t: Table, where: str, *cols: Column) -> list[dict]:
    """A few rows of a parent table: their key, and these columns."""
    some = [c for c in cols if ctx.values_ok(t.name, c.name)]
    key = ctx.key(t)
    if not ctx.include_values or not (some or key and ctx.values_ok(t.name, key)):
        return []
    rows = ctx.db.con.execute(f"SELECT {', '.join([ctx.key_expr(t, 'p.')] + [f'p.{qi(c.name)}' for c in some])} FROM {t.sql} p WHERE {where} "
                              f"ORDER BY {ctx.by_key(t, alias='p.')} LIMIT {EXAMPLES}").fetchall()
    return [example(json_value(k), {c.name: json_value(v) for c, v in zip(some, vals)}) for k, *vals in rows]


# ------------------------------------------------------------------ a state that says whether there are rows

def _state_rules(ctx: _Ctx, child: Table, parent: Table, fk: Column, key: Column) -> tuple[list[dict], bool]:
    """(the rules, the state explains which rows have none)"""
    out, has, explains = [], _exists(child, fk, key), False
    about = {singular(w) for w in _words(child.name)} | _words(child.name)
    for s in parent.columns:
        if not (s.kind == "boolean" or s.is_text and 2 <= s.distinct <= 15 and (_words(s.name) & STATUS_WORDS or not s.id_like)) or s.name == key.name \
                or ctx.personal(parent, s) or not s.profile or s.distinct < 2:
            continue
        groups = ctx.db.con.execute(f"SELECT p.{qi(s.name)}, count(*), count(*) FILTER (WHERE {has}) FROM {parent.sql} p WHERE p.{qi(s.name)} IS NOT NULL "
                                    f"GROUP BY 1 ORDER BY 2 DESC, 1").fetchall()
        some = [(v, n, k) for v, n, k in groups if n >= 10]
        full = [x for x in some if x[2] >= 0.97 * x[1]]
        none = [x for x in some if x[2] <= 0.03 * x[1]]
        n_full, n_none = sum(x[1] for x in full), sum(x[1] for x in none)
        if min(n_full, n_none) < 10 or n_full + n_none < 30:
            continue
        explains = True
        without, extra = sum(n - k for _, n, k in full), sum(k for *_, k in none)
        exc, checked = without + extra, n_full + n_none
        full_words = set().union(*(_words(str(v)) for v, *_ in full)) if s.is_text else _words(s.name)
        none_words = set().union(*(_words(str(v)) for v, *_ in none)) if s.is_text else set()
        agree = bool(_related(full_words, about) or any(SAYS.get(w, set()) & about for w in full_words) or none_words & NOTHING_YET and about & MOVES)
        sure = agree and (s.kind == "boolean" or bool(_words(s.name) & STATE_WORDS) or _is_state(s, [v for v, *_ in full])) and exc <= FEW * checked
        if not sure and exc > 0.005 * checked:
            continue
        show, there = ctx.values_ok(parent.name, s.name), _shown(child, fk, key)

        def names(values) -> str:
            return " or ".join(str(v).lower() if isinstance(v, bool) else f"'{json_value(v)}'" for v, *_ in values[:6]) + (" or ..." if len(values) > 6 else "")

        rule = (f"when {s.name} is {names(full)}, {child.name} has rows for it; when {s.name} is {names(none)}, it has none" if show else
                f"{s.name} decides whether {child.name} has rows")
        parts, texts = [], []
        for values, wrong, count in ((full, "NOT ", without), (none, "", extra)):
            if count:
                listed = [v for v, *_ in values]
                parts.append(f"(p.{qi(s.name)} IN ({', '.join(_lit(v) for v in listed)}) AND {wrong}{has})")
                name = f"p.{sql_name(s.name)}"
                texts.append(f"({name} IN ({', '.join(sql_literal(v if isinstance(v, bool) else str(v)) for v in listed)}) AND {wrong}{there})")
        said = [f"{n_of(n, 'row')}{f' with {names(values)}' if show else ''} {'has' if n == 1 else 'have'} {what} {child.name}"
                for n, values, what in ((without, full, "no row in"), (extra, none, "rows in")) if n]
        summary = f"{' and '.join(said)} ({n_of(checked, 'row')} checked)" if exc else f"holds in all {n_of(checked, 'row')}"
        evidence = [f"{child.name} has rows for {percent(1 - without / n_full)} of the {n_of(n_full, 'row')} with the first values, and for "
                    f"{percent(extra / n_none)} of the {n_of(n_none, 'row')} with the others"]
        evidence += [f"the names agree: the state says what {child.name} holds"] if agree else ["found from the data; the names do not say it"]
        out.append(rule_result("state_rows", f"{parent.name}.{s.name} decides whether {child.name} has rows", parent.name, [s.name], rule, "high" if sure else "medium",
                               evidence, checked, exc, _rows(ctx, parent, " OR ".join(parts), s) if exc else [],
                               f"SELECT p.*\nFROM {sql_table(parent.name)} p\nWHERE {' OR '.join(texts)};" if exc and show and there else None, summary))
    return out, explains


def _lit(v) -> str:
    return str(v).lower() if isinstance(v, bool) else "'" + str(v).replace("'", "''") + "'"


# ------------------------------------------------------------------ rows that nearly all others have

def _no_rows(ctx: _Ctx, child: Table, parent: Table, fk: Column, key: Column, links: list) -> list[dict]:
    """An order without order lines, when all the others have some."""
    if parent.row_count < MIN_PARENTS or not _expected(child, parent):
        return []
    missing = f"p.{qi(key.name)} IS NOT NULL AND NOT {_exists(child, fk, key)}"
    n = ctx.db.con.execute(f"SELECT count(*) FROM {parent.sql} p WHERE {missing}").fetchall()[0][0]
    if not 0 < n <= max(1, FEW * parent.row_count) or _only_new(ctx, parent, key, missing):
        return []
    for _, other, same, ofk, okey in links:  # an order can have lines of another kind: order_items and order_services
        if same.name == parent.name and other.name != child.name and made_of(other.name, parent.name) and not ctx.db.con.execute(
                f"SELECT 1 FROM {parent.sql} p WHERE {missing} AND NOT {_exists(other, ofk, okey)} LIMIT 1").fetchall():
            return []
    sure, there = made_of(child.name, parent.name), _shown(child, fk, key)
    if not sure and _by_chance(parent.row_count, fk.non_null, n):
        return []
    return [rule_result("no_rows", f"{parent.name} without {child.name}", parent.name, [key.name], f"each row of {parent.name} has rows in {child.name}",
                        "high" if sure else "medium",
                        [f"{percent(1 - n / parent.row_count)} of the rows of {parent.name} have some, and those that have none are not the newest"]
                        + ([f"by its name, {child.name} holds what a row of {parent.name} is made of"] if sure else []), parent.row_count, n,
                        _rows(ctx, parent, missing), f"SELECT p.*\nFROM {sql_table(parent.name)} p\nWHERE NOT {there};" if there else None,
                        f"{n_of(n, 'row')} of {parent.row_count:,} {'has' if n == 1 else 'have'} no row in {child.name}, though all the others do")]


def _by_chance(parents: int, rows: int, none: int) -> bool:
    """Chance alone leaves about as many rows of the parent without any, when the rows of the child belong to one or the other at random:
    120 orders with 5 lines each on average, and one order without any. Far fewer than that is a rule, and far more is one that these
    rows break."""
    mean = parents * math.exp(-rows / parents)
    if mean <= 0:
        return False

    def share(k: int) -> float:
        return math.exp(k * math.log(mean) - mean - math.lgamma(k + 1))

    at_most = sum(share(k) for k in range(none + 1))
    return min(at_most, 1 - at_most + share(none)) > 0.01


def _only_new(ctx: _Ctx, t: Table, key: Column, where: str) -> bool:
    """All of these rows are among the newest, so what belongs to them may still come."""
    from .rowchecks import _main_date

    by = _main_date(t)
    order = qi(by.name) if by is not None else f"TRY_CAST({qi(key.name)} AS DOUBLE)" if key.kind == "integer" else None
    if order is None:
        return False
    since = ctx.db.con.execute(f"SELECT count(*) FILTER (WHERE {order} >= (SELECT min({order}) FROM {t.sql} p WHERE {where})) FROM {t.sql}").fetchall()[0][0]
    return since <= max(0.03 * t.row_count, 3)


# ------------------------------------------------------------------ two rows where the others have one

def _two_rows(ctx: _Ctx, child: Table, parent: Table, fk: Column, key: Column) -> list[dict]:
    """An order with two invoices, when all the others have one."""
    if fk.non_null < MIN_PARENTS or fk.name == ctx.key(child) or not _expected(child, parent):
        return []
    extra = fk.non_null - fk.distinct
    if not 0 < extra <= max(1, FEW * fk.non_null) or child.copies and extra <= child.copies["rows"]:
        return []
    q = qi(fk.name)
    groups, rows = ctx.db.con.execute(f"SELECT count(*), sum(n) FROM (SELECT count(*) AS n FROM {child.sql} WHERE {q} IS NOT NULL GROUP BY {q} HAVING count(*) > 1)").fetchall()[0]
    alike, amount = _full_amount_twice(ctx, child, parent, fk, key)
    shown = sql_name(fk.name)
    where = f"p.{qi(key.name)} IS NOT NULL AND {paired(key, fk)('p.')} IN (SELECT {paired(fk, key)('')} FROM {child.sql} WHERE {q} IS NOT NULL GROUP BY ALL HAVING count(*) > 1)"
    evidence = [f"{fk.distinct - groups:,} other rows of {parent.name} have exactly one"]
    if alike:
        evidence.append(f"in {n_of(alike, 'case')} each of them has the whole {amount} of the row in {parent.name}, so it was probably entered twice")
    return [rule_result("two_rows", f"{parent.name} with more than one row in {child.name}", child.name, [fk.name], f"each row of {parent.name} has one row in {child.name}",
                        "high" if alike else "medium", evidence, fk.non_null, int(rows), _rows(ctx, parent, where),
                        f"SELECT *\nFROM {sql_table(child.name)}\nWHERE {shown} IN (SELECT {shown} FROM {sql_table(child.name)} GROUP BY {shown} HAVING COUNT(*) > 1)\n"
                        f"ORDER BY {shown};",
                        f"{n_of(groups, 'row')} of {parent.name} {'has' if groups == 1 else 'have'} more than one row in {child.name} ({n_of(int(rows), 'row')}), "
                        f"though all the others have one")]


def _full_amount_twice(ctx: _Ctx, child: Table, parent: Table, fk: Column, key: Column) -> tuple[int, str]:
    """(how many rows of the parent have their whole amount in more than one row of the child, the name of the amount). Two payments of
    half the amount are right; two of the whole amount are one too many."""
    def amounts(t: Table) -> list[Column]:
        return [c for c in t.columns if c.kind in ("integer", "decimal") and not c.is_text and not c.id_like and c.distinct >= 10
                and _words(c.name) & (TARGET_WORDS | PRICE_WORDS)][:4]

    q = f"c.{qi(fk.name)}"
    for a in amounts(child):
        for b in amounts(parent):
            same = f"abs(c.{qi(a.name)} - p.{qi(b.name)}) <= 0.005 AND p.{qi(b.name)} <> 0"
            one, equal, twice = ctx.db.con.execute(
                f"SELECT count(*) FILTER (WHERE n = 1), count(*) FILTER (WHERE n = 1 AND k = 1), count(*) FILTER (WHERE n > 1 AND k > 1) FROM (SELECT count(*) AS n, "
                f"count(*) FILTER (WHERE {same}) AS k FROM {child.sql} c JOIN {parent.sql} p ON {paired(key, fk)('p.')} = {paired(fk, key)('c.')} GROUP BY {q})").fetchall()[0]
            if one and equal >= 0.9 * one:
                return twice, a.name
    return 0, ""


# ------------------------------------------------------------------ the first and the last date

def _kept_dates(ctx: _Ctx, child: Table, parent: Table, fk: Column, key: Column) -> list[dict]:
    """customers.last_order_date: the date of the newest order of that customer, as long as nobody forgets to change it."""
    out = []
    for p in parent.columns:
        w = _words(p.name)
        if p.kind not in DATES or p.is_text or bool(w & NEWEST) == bool(w & OLDEST) or p.distinct < 10:
            continue
        pick, best = "max" if w & NEWEST else "min", None
        for c in child.columns:
            if c.kind not in DATES or c.is_text or c.distinct < 10 or c.name == fk.name:
                continue
            typ = "DATE" if "date" in (c.kind, p.kind) else "TIMESTAMP"
            rows = (f"(SELECT p.{qi(key.name)} AS k, CAST(p.{qi(p.name)} AS {typ}) AS v, x.v AS w, x.n FROM {parent.sql} p LEFT JOIN (SELECT {paired(fk, key)('')} AS k, "
                    f"{pick}(CAST({qi(c.name)} AS {typ})) AS v, count(*) AS n FROM {child.sql} WHERE {qi(fk.name)} IS NOT NULL GROUP BY 1) x "
                    f"ON x.k = {paired(key, fk)('p.')} WHERE p.{qi(key.name)} IS NOT NULL AND (p.{qi(p.name)} IS NOT NULL OR x.v IS NOT NULL))")
            n, same, several = ctx.db.con.execute(f"SELECT count(*), count(*) FILTER (WHERE v = w), count(*) FILTER (WHERE v = w AND n > 1) FROM {rows}").fetchall()[0]
            if n >= 20 and same >= 0.95 * n and several >= 10 and (best is None or same > best[2]):
                best = c, n, same, rows
        if best is None:
            continue
        c, n, same, rows = best
        exc, what = n - same, "newest" if pick == "max" else "oldest"
        sure = not (w - NEWEST - OLDEST - WHEN) - {singular(x) for x in _words(child.name)} - _words(child.name) - _words(c.name)
        examples = []
        if exc and ctx.values_ok(parent.name, key.name, p.name) and ctx.values_ok(child.name, c.name):
            examples = [example(json_value(k), {p.name: json_value(v)}, should_be=json_value(x)) for k, v, x in ctx.db.con.execute(
                f"SELECT k, v, w FROM {rows} WHERE v IS DISTINCT FROM w ORDER BY TRY_CAST(CAST(k AS VARCHAR) AS DOUBLE) NULLS LAST, k LIMIT {EXAMPLES}").fetchall()]
        on, both, sql = sql_join(fk, key), sql_dates(p, c, "p.", "c."), None
        if on and both:
            sql = (f"SELECT p.*, c.should_be\nFROM {sql_table(parent.name)} p\nLEFT JOIN (SELECT {sql_name(fk.name)}, {pick.upper()}({both[1]}) AS should_be "
                   f"FROM {sql_table(child.name)} c GROUP BY {sql_name(fk.name)}) c ON {on}\nWHERE {both[0]} <> c.should_be\n   OR ({both[0]} IS NULL AND "
                   f"c.should_be IS NOT NULL)\n   OR ({both[0]} IS NOT NULL AND c.should_be IS NULL);")
        out.append(rule_result("kept_date", f"{parent.name}.{p.name} is the {what} {child.name}.{c.name}", parent.name, [p.name],
                               f"{p.name} is the {what} {c.name} of the {child.name} rows", "high" if sure else "medium",
                               [f"the two dates are the same in {same:,} of {n_of(n, 'row')} ({percent(same / n)})"]
                               + (["the names say the same"] if sure else []), n, exc, examples, sql,
                               f"{n_of(exc, 'row')} of {n:,} {'has' if exc == 1 else 'have'} another date" if exc else f"holds in all {n_of(n, 'row')}"))
    return out


# ------------------------------------------------------------------ loops

def _loops(ctx: _Ctx, t: Table, up: Column, key: Column) -> list[dict]:
    """A is the parent of B and B the parent of A. Every step doubles the distance that is looked ahead, so after a few steps only rows
    that lead into a loop are left."""
    name = normalize(up.name)
    if not any(name == r or name.startswith(r + "_") or name.endswith("_" + r) for r in RISING):
        return []
    con, k, u = ctx.db.con, as_text(key, up)(""), as_text(up, key)("")
    con.execute(f"CREATE OR REPLACE TEMP TABLE rp_up AS SELECT {k} AS k, {u} AS u FROM {t.sql} WHERE {qi(up.name)} IS NOT NULL AND {k} <> {u}")
    try:
        for _ in range(math.ceil(math.log2(t.row_count + 2)) + 1):
            if not con.execute("SELECT 1 FROM rp_up LIMIT 1").fetchall():
                return []
            con.execute("CREATE OR REPLACE TEMP TABLE rp_up AS SELECT a.k, b.u FROM rp_up a JOIN rp_up b ON a.u = b.k")
        found = [x for x, in con.execute("SELECT DISTINCT u FROM rp_up ORDER BY TRY_CAST(u AS DOUBLE) NULLS LAST, u").fetchall()]
    finally:
        con.execute("DROP TABLE IF EXISTS rp_up")
    if not found:
        return []
    n, few = len(found), found[:30]
    inside, plain = ", ".join(_lit(x) for x in few), ", ".join(few)
    shown = None
    if n <= 30 and ctx.values_ok(t.name, key.name):
        shown = f"SELECT *\nFROM {sql_table(t.name)}\nWHERE {sql_is_one_of(key, few) if key.is_text else f'{sql_name(key.name)} IN ({plain})'};"
    return [rule_result("loop", f"{t.name}.{up.name} goes in a circle", t.name, [up.name], f"following {up.name} from row to row comes to an end", "high",
                        [f"{up.name} refers to {key.name} of the same table; from each of these rows it leads back to the row itself",
                         "a program that follows it never stops, and totals per level are wrong"], up.non_null, n,
                        _rows(ctx, t, f"CAST(p.{qi(key.name)} AS VARCHAR) IN ({inside})", up), shown,
                        f"{n_of(n, 'row')} {'is' if n == 1 else 'are'} part of a circle: {up.name} leads back to where it started")]


def relation_rules(ctx: _Ctx) -> list[dict]:
    """The rules between linked tables, link by link."""
    out, links = [], _links(ctx)
    for _, child, parent, fk, key in links:
        if child.name == parent.name:
            out += _loops(ctx, parent, fk, key)
            continue
        states, explained = _state_rules(ctx, child, parent, fk, key)
        out += states
        if not explained:
            out += _no_rows(ctx, child, parent, fk, key, links)
        out += _two_rows(ctx, child, parent, fk, key) + _kept_dates(ctx, child, parent, fk, key)
    return out


__all__ = ["relation_rules"]
