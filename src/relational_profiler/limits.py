"""Two more kinds of rule, run and reported with the ones in rules.py:

- overlapping periods (kind "overlap"): a table with a start and an end date (contracts, prices, assignments, room
  bookings) usually holds one period at a time for each employee, product or room. Rows that start before the
  period before them has ended are listed. An empty end date means "still running";
- per-row limits (kind "row_limit"): an amount that cannot be more than another amount of the same row: a discount
  above the price, a refund above what was paid, more pieces returned than ordered, a minimum above its maximum.

Which column a period belongs to is found from the values. The proof is a comparison with chance: the same periods
are dealt out to the same entities at random, and the real data must overlap at least five times less often. A
customer's bookings do not pass that test; a room's do.

Rules the data cannot show can be named in the links file:

    rules:
      periods: ["contracts.employee_id: start_date to end_date"]
      limits: ["order_items.discount <= order_items.unit_price"]
"""

from __future__ import annotations

import re
from itertools import product

from .loader import Column, InputError, Table, qi
from .names import normalize
from .sqltext import free_name, sql_dates, sql_name, sql_readable, sql_table
from .util import example, json_value, n_of, percent, rnd

DATE_KINDS = ("date", "timestamp")
NUMERIC = ("integer", "decimal")
# (words of the start column, words of the end column)
PERIOD_WORDS = [
    ({"start", "started", "starts", "begin", "begins", "from", "since"},
     {"end", "ended", "ends", "finish", "until", "to", "thru", "through", "expires", "expiry", "expiration"}),
    ({"checkin", "arrival", "admitted", "admission"}, {"checkout", "departure", "discharged", "discharge"}),
    ({"rental", "rented", "borrowed", "loan", "loaned", "checkout"}, {"return", "returned"}),
    ({"hired", "hire", "joined"}, {"left", "terminated", "termination"}),
]
PERIOD_FILLERS = {"date", "at", "on", "time", "ts", "dt", "datetime", "day"}
PERIOD_TABLES = {"contract", "price", "pricing", "assignment", "subscription", "membership", "employment", "lease",
                 "tenancy", "salary", "rate", "tariff", "position", "booking", "reservation", "rental", "policy",
                 "coverage", "loan", "license", "licence", "history", "allocation", "occupancy", "shift", "stay",
                 "admission", "job", "role"}
# these may well have two at once: a customer books two rooms, a supplier has two contracts
MANY_AT_ONCE = {"customer", "client", "guest", "buyer", "user", "account", "borrower", "supplier", "vendor", "company"}
MIN_PAIRS = 20  # periods that follow another period of the same entity
MAX_OVERLAP = 0.02
BETTER_THAN_CHANCE = 5
EXAMPLES = 5


def _words(name: str) -> set[str]:
    n = normalize(name).replace("check_in", "checkin").replace("check_out", "checkout")
    return {w for w in n.split("_") if w}


# ------------------------------------------------------------------ overlapping periods

def find_period(t: Table) -> tuple[Column, Column] | None:
    """The start and end date columns of a table that holds periods."""
    cols = [c for c in t.columns if c.kind in DATE_KINDS and not c.is_text and c.profile and c.non_null > 0]
    for starts, ends in PERIOD_WORDS:
        pairs = [(a, b) for a, b in product(cols, cols) if a is not b
                 and _words(a.name) & starts and _words(b.name) & ends and not _words(a.name) & ends]
        same = [(a, b) for a, b in pairs
                if _words(a.name) - starts - PERIOD_FILLERS == _words(b.name) - ends - PERIOD_FILLERS]
        if same or pairs:
            return (same or pairs)[0]
    return None


def _periods_sql(t: Table, entity: list[str], a: Column, b: Column, shuffled: bool = False) -> str:
    """One row per period with the one before it (of the same entity). shuffled: the entities dealt out at random. The columns of the
    table are in it too, so the names given here begin with rp_."""
    typ = "DATE" if "date" in (a.kind, b.kind) else "TIMESTAMP"
    s, e = f"CAST({qi(a.name)} AS {typ})", f"CAST({qi(b.name)} AS {typ})"
    ks = ", ".join(f"rp_k{i}" for i in range(len(entity)))
    sel = ", ".join(f"{qi(c)} AS rp_k{i}" for i, c in enumerate(entity))
    nn = " AND ".join(f"{qi(c)} IS NOT NULL" for c in entity)
    base = (f"SELECT *, {s} AS rp_s, {e} AS rp_e, {sel} FROM {t.sql} WHERE {nn} AND {s} IS NOT NULL "
            f"AND ({e} IS NULL OR {e} >= {s})")
    if shuffled:
        base = (f"SELECT x.rp_s, x.rp_e, y.* FROM (SELECT rp_s, rp_e, row_number() OVER (ORDER BY rp_s, rp_e) AS rp_n FROM ({base})) x "
                f"JOIN (SELECT {ks}, row_number() OVER (ORDER BY hash(concat_ws('|', {ks}, rp_r))) AS rp_n FROM "
                f"(SELECT {ks}, row_number() OVER (ORDER BY {ks}) AS rp_r FROM ({base}))) y ON x.rp_n = y.rp_n")
    return (f"SELECT *, lag(rp_s) OVER w AS rp_before_s, lag(rp_e) OVER w AS rp_before_e FROM ({base}) "
            f"WINDOW w AS (PARTITION BY {ks} ORDER BY rp_s, rp_e)")


OVERLAPS = "rp_before_s IS NOT NULL AND (rp_before_e IS NULL OR rp_before_e > rp_s)"


def _overlaps(ctx, t: Table, entity: list[str], a: Column, b: Column, shuffled: bool = False) -> tuple[int, int]:
    return ctx.db.con.execute(f"SELECT count(*) FILTER (WHERE rp_before_s IS NOT NULL), count(*) FILTER (WHERE {OVERLAPS}) "
                              f"FROM ({_periods_sql(t, entity, a, b, shuffled)})").fetchall()[0]


def _entities(ctx, t: Table, a: Column, b: Column) -> tuple[list[Column], list[Column]]:
    """Columns a period may belong to (links and IDs that repeat), and short code columns that may split it up
    (a price per product and currency)."""
    key = ctx.key(t)
    usable = [c for c in t.columns if c.name not in (key, a.name, b.name) and c.profile and c.non_null
              and c.kind in ("text", "integer") and 2 <= c.distinct <= c.non_null * 0.9]
    ids = [c for c in usable if (t.name, c.name) in ctx.link_children or c.id_like]
    ids.sort(key=lambda c: ((t.name, c.name) not in ctx.link_children, c.position))
    codes = [c for c in usable if c not in ids and c.is_text and c.distinct <= 50]
    return ids[:6], codes[:4]


def _splits(ctx, t: Table, entity: Column, a: Column, b: Column, others: list[Column]) -> Column | None:
    """A second column that tells the overlapping rows apart while ordinary neighbours share it: prices of one
    product overlap because they are in two currencies."""
    for c in others:
        if c is entity:
            continue
        q = qi(c.name)
        inner = _periods_sql(t, [entity.name], a, b)
        ordinary, bad = ctx.db.con.execute(
            f"SELECT avg(CAST(v = pv AS INTEGER)) FILTER (WHERE NOT o), avg(CAST(v = pv AS INTEGER)) FILTER (WHERE o) "
            f"FROM (SELECT {q} AS v, lag({q}) OVER (PARTITION BY rp_k0 ORDER BY rp_s, rp_e) AS pv, ({OVERLAPS}) AS o, rp_before_s "
            f"FROM ({inner})) WHERE rp_before_s IS NOT NULL").fetchall()[0]
        if ordinary is not None and bad is not None and ordinary >= 0.7 and bad <= 0.5:
            return c
    return None


def overlapping_periods(ctx, t: Table) -> list[dict]:
    period = find_period(t)
    if period is None:
        return []
    a, b = period
    ids, codes = _entities(ctx, t, a, b)
    passing: list[tuple] = []

    def judge(entity: list[Column]) -> bool:
        names = [c.name for c in entity]
        n, over = _overlaps(ctx, t, names, a, b)
        if n < MIN_PAIRS or over / n > MAX_OVERLAP:
            return False
        rn, chance = _overlaps(ctx, t, names, a, b, shuffled=True)
        if chance < 5 or chance / rn < BETTER_THAN_CHANCE * over / n:
            return False  # periods this short rarely meet anyway: no overlap proves nothing
        passing.append((names, n, over, chance / rn))
        return True

    for c in ids:
        n, over = _overlaps(ctx, t, [c.name], a, b)
        split = _splits(ctx, t, c, a, b, ids + codes) if n >= MIN_PAIRS and 0 < over <= 0.5 * n else None
        judge([c, split] if split else [c])
    if not passing:
        for i, c in enumerate(ids):
            for other in ids[i + 1:] + codes:
                if judge([c, other]):
                    break
            if passing:
                break
    words = _words(t.name)
    words |= {w[:-1] for w in words if w.endswith("s")} | {w[:-3] + "y" for w in words if w.endswith("ies")}
    hinted = bool(words & PERIOD_TABLES or _words(a.name) & {"valid", "effective"})
    out, seen = [], set()
    for names, n, over, chance in passing:
        if tuple(names) in seen:
            continue
        seen.add(tuple(names))
        many = _words(names[0]) & MANY_AT_ONCE
        conf = "high" if hinted and not many else "medium"
        ev = [f"{n_of(n, 'period')} {'follows' if n == 1 else 'follow'} another one with the same {' and '.join(names)}; {over:,} of them start before it "
              f"ended. Dealt out at random, {chance * 100:.0f}% would"]
        if conf == "high":
            ev.append("the names agree: a table of periods, with a start and an end")
        elif many:
            ev.append(f"one {names[0]} may well have two at the same time, so this is only listed")
        else:
            ev.append("found from the values only; the table's name does not say it")
        out.append(period_rule(ctx, t, names, a, b, conf, ev, n, over))
    return out


def period_rule(ctx, t: Table, entity: list[str], a: Column, b: Column, conf: str, ev: list[str], n: int,
                over: int) -> dict:
    from .rules import rule_result

    who = " and ".join(entity)
    examples = []
    if over and ctx.values_ok(t.name, a.name, b.name):
        ok = [ctx.values_ok(t.name, c) for c in entity]
        ks = ", ".join(f"rp_k{i}" if good else "NULL" for i, good in enumerate(ok))
        rows = ctx.db.con.execute(f"SELECT {ctx.key_expr(t)}, rp_s, rp_e, rp_before_s, rp_before_e, {ks} FROM "
                                  f"({_periods_sql(t, entity, a, b)}) WHERE {OVERLAPS} "
                                  f"ORDER BY rp_s, {ctx.by_key(t, *(f'rp_k{i}' for i in range(len(entity))))} LIMIT {EXAMPLES}"
                                  ).fetchall()
        examples = [example(json_value(r[0]), {**{c: json_value(v) for c, v in zip(entity, r[5:])}, a.name: json_value(r[1]), b.name: json_value(r[2])},
                            previous_start=json_value(r[3]), previous_end=json_value(r[4])) for r in rows]
    st, (sa, sb) = sql_table(t.name), sql_dates(a, b) or (None, None)
    part, start, end = ", ".join(sql_name(c) for c in entity), free_name("previous_start", t), free_name("previous_end", t)
    sql = "\n".join([
        "SELECT * FROM (",
        f"  SELECT t.*, LAG({sa}) OVER w AS {start}, LAG({sb}) OVER w AS {end}",
        f"  FROM {st} t",
        f"  WHERE {' AND '.join(f'{sql_name(c)} IS NOT NULL' for c in entity)} AND {sa} IS NOT NULL "
        f"AND ({sb} IS NULL OR {sb} >= {sa})",
        f"  WINDOW w AS (PARTITION BY {part} ORDER BY {sa}, {sb})",
        ") p",
        f"WHERE {start} IS NOT NULL AND ({end} IS NULL OR {end} > {sa})",
        f"ORDER BY {part}, {sa};"]) if sa else None
    summary = (f"{n_of(over, 'row')} of {n:,} ({percent(over / n)}) {'starts' if over == 1 else 'start'} before the previous "
               f"period with the same {who} has ended" if over
               else f"no overlap in all {n_of(n, 'period')} with one before it")
    return rule_result("overlap", f"{t.name}.{', '.join(entity)} has one {a.name}..{b.name} period at a time", t.name,
                   entity + [a.name, b.name], f"periods ({a.name} to {b.name}) with the same {who} do not overlap", conf,
                   ev, n, over, examples, sql, summary)


# ------------------------------------------------------------------ per-row limits

MONEY = {"price", "total", "amount", "subtotal", "gross", "value", "charge", "list"}
BEFORE_DISCOUNT = {"price", "subtotal", "gross", "list"}  # a total is often what is left after the discount
SHARE_WORDS = {"pct", "percent", "percentage", "rate", "ratio", "share", "factor"}
REFUND = {"refund", "refunded", "chargeback"}
QUANTITY = {"quantity", "qty", "units", "count", "pieces"}
PART_OF_ORDER = {"returned", "shipped", "delivered", "cancelled", "canceled", "refunded", "backordered"}
LOW_HIGH = [({"min", "minimum"}, {"max", "maximum"}), ({"low", "lowest"}, {"high", "highest"}), ({"lower"}, {"upper"})]
BOUNDS = set().union(*(low | high for low, high in LOW_HIGH))
MAX_BROKEN = 0.01


def _limits_for(t: Table, nums: list[Column]) -> list[tuple]:
    """(column, [(text, [columns multiplied])], confident, why): the column must not be above every one of the
    limits in its row."""
    out = []
    plain = [c for c in nums if not _words(c.name) & SHARE_WORDS]
    qty = [c for c in plain if _words(c.name) & QUANTITY and not _words(c.name) & (PART_OF_ORDER | BOUNDS)]
    for c in plain:
        w = _words(c.name)
        if w & ({"discount"} | REFUND):
            if (c.profile.get("max") or 0) <= 1:
                continue  # a share of the price (0.15), not an amount
            money = [m for m in plain if m is not c and _words(m.name) & MONEY
                     and not _words(m.name) & ({"discount", "tax", "count"} | REFUND | QUANTITY | BOUNDS)]
            if not money:
                continue
            tops = [(m.name, [m]) for m in money]
            tops += [(f"{q.name} x {m.name}", [q, m]) for q in qty for m in money if "price" in _words(m.name)]
            sure = bool(w & REFUND) or any(_words(m.name) & BEFORE_DISCOUNT for m in money)
            out.append((c, tops, sure, "a discount or refund is part of the price"))
        elif w & QUANTITY and w & PART_OF_ORDER:
            whole = [q for q in qty if _words(q.name) - QUANTITY - {"ordered"} == w - QUANTITY - PART_OF_ORDER]
            if whole:
                out.append((c, [(q.name, [q]) for q in whole], True, "a part of the pieces that were ordered"))
        for low, high in LOW_HIGH:
            if w & low:
                tops = [m for m in nums if m is not c and _words(m.name) & high and _words(m.name) - high == w - low]
                if tops:
                    out.append((c, [(tops[0].name, tops[:1])], True, "a minimum and its maximum"))
    return out


def row_limits(ctx, t: Table) -> list[dict]:
    nums = [c for c in t.columns if c.kind in NUMERIC and not c.is_text and c.profile and c.non_null >= 30
            and c.name != ctx.key(t) and c.distinct >= 2 and (t.name, c.name) not in ctx.link_children]
    out = []
    for c, tops, sure, why in _limits_for(t, nums):
        both_signs = why == "a minimum and its maximum"
        n, exc, used = _count_limit(ctx, t, c, tops, both_signs)
        if n < 30 or used < 10 or exc > max(1, MAX_BROKEN * n):
            continue
        ev = [f"{c.name} is not above {_or(tops)} in {n - exc:,} of {n_of(n, 'row')}", f"the names agree: {why}"]
        if not sure:
            ev.append("the amount may be what is left after the discount, so a big discount can be right: only listed")
        out.append(_limit_rule(ctx, t, c, tops, both_signs, "high" if sure else "medium", ev, n, exc))
    return out


def _or(tops: list) -> str:
    return " or ".join(x[0] for x in tops[:4]) + (" or ..." if len(tops) > 4 else "")


def _limit_cond(c: Column, tops: list, both_signs: bool, name) -> tuple[str, str]:
    """(rows that can be judged, rows above every limit). Rows with a negative amount (a credit note) are left out."""
    x = name(c.name)
    limits = [" * ".join(name(m.name) for m in cols) for _, cols in tops]
    filled = " AND ".join([f"{x} IS NOT NULL"] + [f"{name(m)} IS NOT NULL" for m in
                                                  sorted({m.name for _, cols in tops for m in cols})])
    if not both_signs:
        filled += "".join(f" AND {name(m)} >= 0" for m in sorted({m.name for _, cols in tops for m in cols}))
    return filled, " AND ".join(f"{x} > {lim}" for lim in limits)


def _count_limit(ctx, t: Table, c: Column, tops: list, both_signs: bool) -> tuple[int, int, int]:
    judged, above = _limit_cond(c, tops, both_signs, qi)
    return ctx.db.con.execute(f"SELECT count(*), count(*) FILTER (WHERE {above}), count(*) FILTER (WHERE "
                              f"{qi(c.name)} <> 0) FROM {t.sql} WHERE {judged}").fetchall()[0]


def _limit_rule(ctx, t: Table, c: Column, tops: list, both_signs: bool, conf: str, ev: list[str], n: int,
                exc: int) -> dict:
    from .rules import rule_result

    cols = [c.name] + [x for x in dict.fromkeys(m.name for _, ms in tops for m in ms)]
    judged, above = _limit_cond(c, tops, both_signs, qi)
    examples = []
    if exc and ctx.values_ok(t.name, *cols):
        rows = ctx.db.con.execute(f"SELECT {ctx.key_expr(t)}, {', '.join(qi(x) for x in cols)} FROM {t.sql} WHERE "
                                  f"{judged} AND {above} ORDER BY {qi(c.name)} DESC, "
                                  f"{ctx.by_key(t, *map(qi, cols[1:]))} LIMIT {EXAMPLES}").fetchall()
        examples = [example(json_value(r[0]), {x: rnd(v, 6) if isinstance(v, float) else json_value(v) for x, v in zip(cols, r[1:])}) for r in rows]
    judged, above = _limit_cond(c, tops, both_signs, sql_name)
    judged += sql_readable(*(x for x in t.columns if x.name in cols))
    sql = f"SELECT *\nFROM {sql_table(t.name)}\nWHERE {judged}\n  AND {above}\nORDER BY {sql_name(c.name)} DESC;"
    summary = (f"{n_of(exc, 'row')} of {n:,} ({percent(exc / n)}) {'has' if exc == 1 else 'have'} {c.name} above {_or(tops)}"
               if exc else f"holds in all {n_of(n, 'row')}")
    return rule_result("row_limit", f"{t.name}.{c.name} <= {_or(tops)}", t.name, cols,
                   f"{c.name} is not more than {_or(tops)}", conf, ev, n, exc, examples, sql, summary)


# ------------------------------------------------------------------ rules named in the links file

_PERIOD = re.compile(r"^\s*(?P<t>.+)\.(?P<e>[^.:]+)\s*:\s*(?P<a>.+?)\s+to\s+(?P<b>.+?)\s*$", re.IGNORECASE)
_LIMIT = re.compile(r"^\s*(?P<a>[^<>=]+?)\s*(?P<op><=|>=)\s*(?P<b>[^<>=]+?)\s*$")


def parse_period(text: str) -> tuple[str, list[str], str, str]:
    m = _PERIOD.match(text or "")
    if not m:
        raise InputError(f"rules.periods: '{text}' must read table.column: start_column to end_column, e.g. "
                         f"contracts.employee_id: start_date to end_date")
    return m["t"].strip(), [x.strip() for x in m["e"].split(",")], m["a"].strip(), m["b"].strip()


def parse_limit(text: str) -> tuple[str, str, str]:
    m = _LIMIT.match(text or "")
    parts = [x.rsplit(".", 1) for x in (m["a"], m["b"])] if m else []
    if not m or any(len(p) != 2 for p in parts) or parts[0][0].strip().lower() != parts[1][0].strip().lower():
        raise InputError(f"rules.limits: '{text}' must compare two columns of one table: table.column <= table.column")
    if m["op"] == ">=":
        parts.reverse()
    return parts[0][0].strip(), parts[0][1].strip(), parts[1][1].strip()


def _column(ctx, where: str, table: str, column: str, kinds: tuple, what: str) -> tuple[Table, Column]:
    t = ctx.db.find_table(table)
    if t is None:
        raise InputError(f"{where}: no table named '{table}'. Tables: {', '.join(x.name for x in ctx.db.tables)}")
    c = t.find_column(column, where)
    if kinds and (c.kind not in kinds or c.is_text):
        raise InputError(f"{where}: {t.name}.{c.name} does not hold {what} (it is {c.type})")
    return t, c


def named_rules(ctx, periods: list[str], limits: list[str]) -> list[dict]:
    out = []
    for text in periods:
        table, entity, a, b = parse_period(text)
        t, ca = _column(ctx, "rules.periods", table, a, DATE_KINDS, "dates")
        _, cb = _column(ctx, "rules.periods", table, b, DATE_KINDS, "dates")
        names = [_column(ctx, "rules.periods", table, x, (), "")[1].name for x in entity]
        n, over = _overlaps(ctx, t, names, ca, cb)
        out.append(period_rule(ctx, t, names, ca, cb, "high", ["named in the links file"], n, over))
    for text in limits:
        table, a, b = parse_limit(text)
        t, ca = _column(ctx, "rules.limits", table, a, NUMERIC, "numbers")
        _, cb = _column(ctx, "rules.limits", table, b, NUMERIC, "numbers")
        tops = [(cb.name, [cb])]
        n, exc, _ = _count_limit(ctx, t, ca, tops, True)
        out.append(_limit_rule(ctx, t, ca, tops, True, "high", ["named in the links file"], n, exc))
    return out
