"""Date order checks, across a link and inside a table. Advisory, like the totals check.

- Across a link: a child's event date should not come before its parent's creation date: an order before the
  customer signed up, a payment before its order, a timesheet before the employee was hired.
- Inside a table: known sequences: ordered before shipped before delivered, created before updated, start before
  end, opened before closed, hired before left.

Pairs are found by column names and types (date or timestamp columns only), or named in the links file:

    dates:
      - orders.order_date >= customers.signup_date
      - check: orders.shipped_date >= orders.order_date
        tolerance_days: 1

When either side is a date (not a timestamp), the two are compared as dates, so an order at 10:00 on the day of
signup is not early.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .keys import Link
from .loader import Column, Database, InputError, Table, natural, one_per_key, paired, qi
from .names import normalize, table_stems
from .util import json_value, n_of, percent, rnd

WORST_ROWS = 5
DATE_KINDS = ("date", "timestamp")
STOP = {"at", "on", "date", "time", "ts", "dt", "datetime", "timestamp", "utc", "local"}
# a parent's creation date
CREATION = {"created", "create", "creation", "signup", "signed", "registered", "registration", "joined", "opened", "start",
            "started", "hired", "hire", "onboarded", "ordered", "placed", "since", "first"}
# a child's own event date (also its creation date)
EVENT = CREATION | {"paid", "payment", "shipped", "delivered", "sent", "booked", "issued", "invoiced", "completed",
                    "received", "logged", "posted", "visited", "occurred", "event", "transaction", "worked", "added"}
# dates that may well come before the parent's: not events of the child
NOT_EVENT = {"birth", "born", "dob", "birthday", "expires", "expiry", "expiration", "due", "until", "valid", "end",
             "ended", "deadline", "scheduled", "planned", "last", "deleted", "closed", "cancelled", "canceled",
             "updated", "modified", "effective", "from", "to", "previous", "prev"}
# sequences inside one table: (earlier words, later words)
SEQUENCES = [
    ({"order", "ordered", "placed"}, {"shipped", "dispatched"}),
    ({"shipped", "dispatched"}, {"delivered", "received"}),
    ({"order", "ordered", "placed"}, {"delivered"}),
    ({"created"}, {"updated", "modified"}),
    ({"created"}, {"deleted", "closed", "cancelled", "canceled"}),
    ({"start", "started", "begin", "begins", "from"}, {"end", "ended", "finish", "finished", "stop", "until", "to"}),
    ({"opened", "open"}, {"closed", "close"}),
    ({"hired", "hire", "joined"}, {"terminated", "left", "resigned", "fired"}),
    ({"issued", "invoiced", "invoice"}, {"paid"}),
    ({"birth", "born", "dob", "birthdate", "birthday"}, {"death", "died", "deceased"}),
    ({"birth", "born", "dob", "birthdate", "birthday"}, {"hire", "hired", "joined", "enrolled", "graduated"}),
]
# An order found by name that most rows break is a wrong assumption, not a list of errors; so is one that many rows break. (In data
# made at random it is about half of them.)
MOSTLY_BROKEN, OFTEN_BROKEN, MANY_ROWS = 0.5, 0.25, 10


def _wrong_assumption(violations: int, compared: int) -> bool:
    return bool(compared) and violations > (OFTEN_BROKEN if violations >= MANY_ROWS else MOSTLY_BROKEN) * compared


@dataclass
class DateSpec:
    later_table: str
    later_column: str
    earlier_table: str
    earlier_column: str
    origin: str = "auto"  # auto or config
    tolerance_days: float = 0.0
    link: Link | None = None


def _words(name: str) -> set[str]:
    return {w for w in normalize(name).split("_") if w and w not in STOP}


def _dated(t: Table) -> list[Column]:
    return [c for c in t.columns if c.kind in DATE_KINDS and not c.is_text and (c.profile or {}).get("rows", 1)
            and c.non_null > 0]


def _own_date(t: Table, c: Column) -> bool:
    """orders.order_date, payments.payment_at, events.event_time: the table's own date."""
    n = normalize(c.name)
    return any(n in (f"{s}_date", f"{s}_at", f"{s}_on", f"{s}_time", f"{s}_ts") for s in table_stems(t.name))


def _creation_rank(t: Table, c: Column) -> int | None:
    w = _words(c.name)
    if w & NOT_EVENT:
        return None
    if _own_date(t, c):
        return 0
    if w & CREATION:
        return 1
    return None


def _event_rank(t: Table, c: Column) -> int | None:
    w = _words(c.name)
    if w & NOT_EVENT:
        return None
    if _own_date(t, c):
        return 0
    if w & EVENT:
        return 1
    return None


def auto_specs(db: Database, links: list[Link]) -> list[DateSpec]:
    out: list[DateSpec] = []
    seen = set()
    for l in links:
        if not l.accepted or l.composite or l.child_table == l.parent_table:
            continue
        ct, pt = db.table(l.child_table), db.table(l.parent_table)
        if ct.column(l.child_column).kind in DATE_KINDS:
            continue  # linked by the day itself (to a calendar): its dates are not older or newer
        parents = sorted((r, c.position, c) for c in _dated(pt) if (r := _creation_rank(pt, c)) is not None)
        children = sorted((r, c.position, c) for c in _dated(ct) if (r := _event_rank(ct, c)) is not None)
        if not parents or not children:
            continue
        pc, cc = parents[0][2], children[0][2]
        key = (ct.name, cc.name, pt.name, pc.name)
        if key not in seen:
            seen.add(key)
            out.append(DateSpec(ct.name, cc.name, pt.name, pc.name, "auto", 0.0, l))
    for t in db.tables:
        cols = _dated(t)
        for early_words, late_words in SEQUENCES:
            early = [c for c in cols if _words(c.name) & early_words]
            late = [c for c in cols if _words(c.name) & late_words and not (_words(c.name) & early_words)]
            for e in early[:1]:
                for la in late[:1]:
                    key = (t.name, la.name, t.name, e.name)
                    if e.name != la.name and key not in seen:
                        seen.add(key)
                        out.append(DateSpec(t.name, la.name, t.name, e.name, "auto"))
    return out


_SPEC = re.compile(r"^\s*(?P<a>[^<>=]+?)\s*(?P<op>>=|<=)\s*(?P<b>[^<>=]+?)\s*$")


def parse_date_spec(text: str) -> DateSpec:
    """`orders.order_date >= customers.signup_date` (the later one first), or with <= the other way round."""
    m = _SPEC.match(text or "")
    if not m:
        raise InputError(f"dates: '{text}' must read later_table.column >= earlier_table.column")
    a, b = m.group("a"), m.group("b")
    if m.group("op") == "<=":
        a, b = b, a
    parts = []
    for side in (a, b):
        if "." not in side:
            raise InputError(f"dates: '{side}' must be table.column")
        t, c = side.rsplit(".", 1)
        parts.append((t.strip(), c.strip()))
    return DateSpec(parts[0][0], parts[0][1], parts[1][0], parts[1][1], "config")


def _find_link(links: list[Link], a: str, b: str) -> Link | None:
    """An accepted single-column link between two tables, either way round."""
    order = {"declared": 0, "configured": 0, "inferred": 1}
    cands = [l for l in links if l.accepted and not l.composite and
             {l.child_table, l.parent_table} == {a, b} and l.child_table != l.parent_table]
    cands.sort(key=lambda l: (order.get(l.status, 2), -(l.score or 0)))
    return cands[0] if cands else None


def run_date_checks(db: Database, links: list[Link], specs: list[DateSpec] | None, auto: bool,
                    include_values: bool, child_keys: dict, hidden: set | None = None) -> list[dict]:
    """hidden: (table, column) pairs whose values must not be shown."""
    todo: list[DateSpec] = []
    for s in specs or []:
        lt, et = db.find_table(s.later_table), db.find_table(s.earlier_table)
        for given, t in ((s.later_table, lt), (s.earlier_table, et)):
            if t is None:
                raise InputError(f"dates: no table named '{given}'. Tables: {', '.join(x.name for x in db.tables)}")
        later, earlier = lt.find_column(s.later_column, "dates"), et.find_column(s.earlier_column, "dates")
        for t, c in ((lt, later), (et, earlier)):
            if c.kind not in DATE_KINDS or c.is_text:
                raise InputError(f"dates: {t.name}.{c.name} does not hold dates (it is {c.type})")
        s.later_table, s.later_column, s.earlier_table, s.earlier_column = lt.name, later.name, et.name, earlier.name
        if lt.name != et.name:
            s.link = _find_link(links, lt.name, et.name)
            if s.link is None:
                raise InputError(f"dates: no link was found between {lt.name} and {et.name}, so their rows cannot "
                                 f"be paired; accept one in the links file")
        todo.append(s)
    if auto:
        have = {(s.later_table, s.later_column, s.earlier_table, s.earlier_column) for s in todo}
        todo += [s for s in auto_specs(db, links)
                 if (s.later_table, s.later_column, s.earlier_table, s.earlier_column) not in have]
    return [_run(db, s, include_values, child_keys, hidden or set()) for s in todo]


def _run(db: Database, s: DateSpec, include_values: bool, child_keys: dict, hidden: set) -> dict:
    from .sqltext import sql_dates_apart, sql_join, sql_name, sql_one_per_key, sql_table

    lt, et = db.table(s.later_table), db.table(s.earlier_table)
    lc, ec = lt.column(s.later_column), et.column(s.earlier_column)
    as_date = "date" in (lc.kind, ec.kind)
    typ = "DATE" if as_date else "TIMESTAMP"
    later, earlier = f"CAST(c.{qi(lc.name)} AS {typ})", f"CAST(p.{qi(ec.name)} AS {typ})"
    # whole seconds: DuckDB 1.x (the newest on Python 3.10) does not take a decimal number of days
    seconds = int(round(s.tolerance_days * 86400))
    tol = f" - INTERVAL {seconds} SECOND" if seconds else ""
    same = lt.name == et.name
    key_col = child_keys.get(lt.name)
    if same:
        frm = f"FROM {lt.sql} c"
        earlier = earlier.replace("p.", "c.")
        pair = "none needed"
    else:
        link = s.link
        child_is_later = link.child_table == lt.name
        lk, ek = (link.child_column, link.parent_column) if child_is_later else (link.parent_column, link.child_column)
        lk, ek = lt.column(lk), et.column(ek)
        parent = one_per_key(et, ek.name, ec.name) if child_is_later and ec.name != ek.name else et.sql
        frm = f"FROM {lt.sql} c JOIN {parent} p ON {paired(ek, lk)('p.')} = {paired(lk, ek)('c.')}"
        pair = sql_join(lk, ek)
    both = f"c.{qi(lc.name)} IS NOT NULL AND {'c' if same else 'p'}.{qi(ec.name)} IS NOT NULL"
    bad = f"{later} < {earlier}{tol}"
    compared, violations = db.con.execute(
        f"SELECT count(*), count(*) FILTER (WHERE {bad}) {frm} WHERE {both}").fetchone()
    worst = []
    values_ok = include_values and (lt.name, lc.name) not in hidden and (et.name, ec.name) not in hidden
    if violations and values_ok:
        k = f"c.{qi(key_col)}" if key_col and (lt.name, key_col) not in hidden else "NULL"
        days = f"date_diff('day', CAST({earlier} AS DATE), CAST({later} AS DATE))"
        worst = [{"key": json_value(kv), "later": json_value(a), "earlier": json_value(b), "days": d}
                 for kv, a, b, d in db.con.execute(
                     f"SELECT {k}, {later}, {earlier}, {days} AS d {frm} WHERE {both} AND {bad} "
                     f"ORDER BY d, {natural(k, later)} LIMIT {WORST_ROWS}").fetchall()]
    max_days = None
    if violations:
        max_days = db.con.execute(
            f"SELECT max(date_diff('day', CAST({later} AS DATE), CAST({earlier} AS DATE))) {frm} "
            f"WHERE {both} AND {bad}").fetchone()[0]
    # portable SQL that lists the rows to fix; none when dates kept as text cannot be converted safely there
    pair_sql = sql_dates_apart(lc, ec, seconds, "c.", "c." if same else "p.")
    first = f"c.{sql_name(key_col)}" if key_col else pair_sql and pair_sql[0]
    if pair_sql is None or pair is None:
        sql = None
    elif same:
        sql = "\n".join(["SELECT c.*", f"FROM {sql_table(lt.name)} c",
                         f"WHERE {pair_sql[0]} < {pair_sql[1]}",
                         f"ORDER BY {first};"])
    else:
        sql = "\n".join([
            f"SELECT c.*, p.{sql_name(ec.name)} AS {sql_name(et.name + '_' + ec.name)}",
            f"FROM {sql_table(lt.name)} c",
            f"JOIN {sql_table(et.name) if parent == et.sql else sql_one_per_key(et, ek.name, ec.name)} p ON {pair}",
            f"WHERE {pair_sql[0]} < {pair_sql[1]}",
            f"ORDER BY {first};"])
    sid = f"{lt.name}.{lc.name} >= {et.name}.{ec.name}"
    share = violations / compared if compared else None
    if not compared:
        summary = "no rows with both dates to compare"
    elif not violations:
        summary = f"in order in all {compared:,} {lt.name} rows compared"
    else:
        one = violations == 1
        whose = (f"the {ec.name} of {'its' if one else 'their'} {et.name} row" if not same
                 else f"{'its' if one else 'their'} {ec.name}")
        summary = (f"{violations:,} of {compared:,} {lt.name} rows ({percent(share)}) {'has' if one else 'have'} {lc.name} "
                   f"before {whose}" + (f"; up to {n_of(max_days, 'day')} early"
                                        if max_days else ""))
    return {
        "id": sid,
        "kind": "same_table" if same else "across_link",
        "later": {"table": lt.name, "column": lc.name},
        "earlier": {"table": et.name, "column": ec.name},
        "link": None if same else s.link.id,
        "origin": s.origin,
        "compared_as": typ.lower(),
        "tolerance_days": s.tolerance_days,
        "rows_compared": compared,
        "violations": violations,
        "likely_meaning_differs": s.origin == "auto" and _wrong_assumption(violations, compared),
        "share": rnd(share) if share is not None else None,
        "max_days_early": max_days,
        "child_key": key_col,
        "worst": worst,
        "sql": sql if violations else None,
        "summary": summary,
    }
