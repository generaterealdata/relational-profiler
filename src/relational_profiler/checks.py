"""Your own checks, from the "checks:" list of the links file (or profile(checks=[...])).

    checks:
      - never_empty: orders.customer_id
      - unique: order_items.(order_id, line_no)
      - one_of: orders.status
        values: [new, paid, shipped]
      - between: order_items.quantity
        min: 1
      - matches: products.sku
        pattern: "[A-Z]{3}-[0-9]{4}"
        allow: 1%
      - length: customers.country_code
        min: 2
        max: 2
      - row_count: orders
        min: 1000
      - newest: orders.order_date
        max_age_days: 7
        level: warn
      - compare: orders.shipped_date >= orders.order_date
      - condition: orders
        sql: total >= 0 OR status = 'refunded'

Each may have a filter (where), an allowed share or number of exceptions (allow), a level (fail or warn) and a name.
As in SQL, an empty value passes every check except never_empty.
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass, field

import duckdb

from .columns import number_type
from .conditions import as_written, check_condition, sql_condition, why_text
from .loader import DEC_RE, MESSY_FORMATS, Column, Database, InputError, Table, has_value, natural, short_error, qi, ql
from .sqltext import (TEXT_TYPE, engine, sql_as_number, sql_as_text, sql_dates, sql_empty, sql_exact, sql_filled, sql_is_one_of, sql_length, sql_literal, sql_name,
                      sql_no_match, sql_readable, sql_table, sql_when)
from .util import json_value, n_of, percent, rnd

OWN_KEYS = {"never_empty": set(), "unique": set(), "one_of": {"values"}, "between": {"min", "max"},
            "matches": {"pattern"}, "length": {"min", "max"}, "row_count": {"min", "max"}, "newest": {"max_age_days"},
            "compare": set(), "condition": {"sql"}}
SHARED_KEYS = {"where", "allow", "level", "name"}
WHOLE_TABLE = ("row_count", "newest")  # one answer for the table, no rows to list
CHECK_STATUSES = ("pass", "fail", "warn", "not_checked")
EXAMPLES = 10
VALUES_IN_TEXT = 6
_OPS = re.compile(r"^(?P<a>.+?)\s*(?P<op><>|!=|<=|>=|==|=|<|>)\s*(?P<b>.+)$")
_SEVERAL = re.compile(r"^(?P<t>.+)\.\((?P<c>[^()]+)\)$")


@dataclass
class CheckSpec:
    kind: str
    table: str
    columns: list[str] = field(default_factory=list)
    args: dict = field(default_factory=dict)
    where: str | None = None
    allow_rows: int = 0
    allow_share: float | None = None
    level: str = "fail"
    name: str | None = None
    place: str = "checks"  # where it is written, for error messages


# ------------------------------------------------------------------ reading them

def parse_checks(items, source: str = "checks") -> list[CheckSpec]:
    """The list as YAML or Python gives it, checked; anything unclear is an InputError that names the entry."""
    if items is None:
        return []
    if not isinstance(items, list):
        raise InputError(f"{source} must be a list of checks, each like 'never_empty: orders.customer_id'")
    out = []
    for i, item in enumerate(items, 1):
        out += _parse(item, f"{source}[{i}]")
    return out


def _parse(item, place: str) -> list[CheckSpec]:
    kinds = [k for k in item if k in OWN_KEYS] if isinstance(item, dict) else []
    if len(kinds) != 1:
        raise InputError(f"{place}: write one check per entry, as 'kind: table.column'. Kinds: {', '.join(OWN_KEYS)}")
    kind = kinds[0]
    unknown = set(item) - {kind} - OWN_KEYS[kind] - SHARED_KEYS
    if unknown:
        raise InputError(f"{place}: {kind} does not take {', '.join(sorted(map(str, unknown)))}. It takes: "
                         f"{', '.join(sorted(OWN_KEYS[kind] | SHARED_KEYS))}")
    args = {k: item[k] for k in OWN_KEYS[kind] if item.get(k) is not None}
    _validate_args(kind, args, place)
    where = item.get("where")
    if where is not None and not (isinstance(where, str) and where.strip()):
        raise InputError(f"{place}: where must be a condition in quotes, e.g. \"status <> 'cancelled'\"")
    level = item.get("level", "fail")
    if level not in ("fail", "warn"):
        raise InputError(f"{place}: level must be fail or warn, not {level!r}")
    rows, share = _allow(item.get("allow"), kind, place)
    targets = item[kind] if isinstance(item[kind], list) else [item[kind]]
    if not targets or (len(targets) > 1 and item.get("name")):
        raise InputError(f"{place}: a name fits one column; write the checks one by one")
    out = []
    for target in targets:
        if not isinstance(target, str) or not target.strip():
            raise InputError(f"{place}: {kind} needs a table and column, e.g. {kind}: orders.status")
        table, columns, more = _target(kind, target.strip(), place)
        out.append(CheckSpec(kind, table, columns, {**args, **more}, where.strip() if where else None, rows, share, level,
                             str(item["name"]) if item.get("name") else None, place))
    return out


def _target(kind: str, text: str, place: str) -> tuple[str, list[str], dict]:
    if kind in ("row_count", "condition"):
        return text, [], {}
    if kind == "compare":
        m = _OPS.match(text)
        sides = [x.strip().rsplit(".", 1) for x in (m["a"], m["b"])] if m else []
        if not m or any(len(s) != 2 for s in sides) or sides[0][0].lower() != sides[1][0].lower():
            raise InputError(f"{place}: compare takes two columns of one table, e.g. orders.shipped_date >= "
                             f"orders.order_date")
        return sides[0][0], [sides[0][1], sides[1][1]], {"op": {"==": "=", "!=": "<>"}.get(m["op"], m["op"])}
    several = _SEVERAL.match(text)
    if several:
        if kind != "unique":
            raise InputError(f"{place}: only unique takes several columns together")
        return several["t"].strip(), [c.strip() for c in several["c"].split(",") if c.strip()], {}
    if "." not in text:
        raise InputError(f"{place}: '{text}' must be table.column")
    table, column = (x.strip() for x in text.rsplit(".", 1))
    return table, [column], {}


def _validate_args(kind: str, args: dict, place: str) -> None:
    def number(key, whole=True):
        v = args.get(key)
        if v is not None and (isinstance(v, bool) or not isinstance(v, int if whole else (int, float)) or v < 0):
            raise InputError(f"{place}: {key} must be a {'whole ' if whole else ''}number of 0 or more, not {v!r}")

    if kind == "one_of":
        v = args.get("values")
        if not isinstance(v, list) or not v or any(x is None or isinstance(x, (list, dict)) for x in v):
            raise InputError(f"{place}: one_of needs values, a list such as [new, paid, shipped]")
        words = [x for x in v if isinstance(x, bool)]
        if words and len(words) != len(v):  # YAML reads a bare NO, yes or on as true / false
            raise InputError(f"{place}: YAML reads a bare yes, no, on or off as true or false: put it in quotes, e.g. "
                             f"values: [SE, \"NO\"]")
    elif kind in ("between", "length", "row_count"):
        if "min" not in args and "max" not in args:
            raise InputError(f"{place}: {kind} needs min, max or both")
        if kind != "between":
            number("min")
            number("max")
        lo, hi = args.get("min"), args.get("max")
        if type(lo) is type(hi) and isinstance(lo, (int, float)) and lo > hi:
            raise InputError(f"{place}: min {lo} is above max {hi}")
    elif kind == "matches":
        if not isinstance(args.get("pattern"), str):
            raise InputError(f"{place}: matches needs a pattern in quotes, e.g. pattern: \"[A-Z]{{3}}-[0-9]+\"")
        try:
            duckdb.sql(f"SELECT regexp_full_match('', {ql(args['pattern'])})").fetchall()
        except duckdb.Error as exc:
            raise InputError(f"{place}: the pattern is not valid: {short_error(exc)}") from None
    elif kind == "newest":
        if "max_age_days" not in args:
            raise InputError(f"{place}: newest needs max_age_days, e.g. max_age_days: 7")
        number("max_age_days", whole=False)
    elif kind == "condition" and not (isinstance(args.get("sql"), str) and args["sql"].strip()):
        raise InputError(f"{place}: condition needs sql, a condition that is true for every good row, e.g. sql: total >= 0")


def _allow(value, kind: str, place: str) -> tuple[int, float | None]:
    if value is None:
        return 0, None
    if kind in WHOLE_TABLE:
        raise InputError(f"{place}: {kind} looks at the table as a whole, so it takes no allow")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value, None
    m = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*%\s*", str(value))
    if m and float(m[1]) <= 100:
        return 0, float(m[1]) / 100
    raise InputError(f"{place}: allow must be a share such as 1% or a number of rows such as 5, not {value!r}")


# ------------------------------------------------------------------ running them

class Checker:
    def __init__(self, db: Database, chosen: dict, composite: dict, include_values: bool, today: _dt.date | None = None):
        self.db, self.include_values = db, include_values
        self.today = today or _dt.date.today()
        self.keys = {t.name: [chosen[t.name]] if chosen.get(t.name) else
                     list(composite[t.name].columns) if t.name in composite else [] for t in db.tables}

    def run(self, specs: list[CheckSpec]) -> list[dict]:
        found = [(s, *self._find(s)) for s in specs]  # every name is right before anything is counted
        out, seen = [], set()
        for i, (s, t, cols) in enumerate(found):
            self.db.part(i, len(found), t.name, 1)
            r = self._table_check(s, t, cols) if s.kind in WHOLE_TABLE else self._row_check(s, t, cols)
            if r["id"] in seen:
                raise InputError(f"{s.place}: this check is there twice ({r['id']}); give one of them another name")
            seen.add(r["id"])
            out.append(r)
        return out

    def _find(self, s: CheckSpec) -> tuple[Table, list[Column]]:
        t = self.db.find_table(s.table)
        if t is None:
            raise InputError(f"{s.place}: no table named '{s.table}'. Tables: {', '.join(x.name for x in self.db.tables)}")
        cols = [t.find_column(name, s.place) for name in s.columns]
        if s.where:
            check_condition(self.db.con, t, s.where, f"{s.place}: where")
        if s.kind == "condition":
            check_condition(self.db.con, t, s.args["sql"], f"{s.place}: sql")
        return t, cols

    def _shown(self, t: Table, name: str) -> bool:
        return self.include_values and (t.name, name) not in self.db.hidden

    def _result(self, s: CheckSpec, t: Table, cols: list[Column], rule: str, **more) -> dict:
        rule += f" (where {s.where})" if s.where else ""
        allowed = f"{s.allow_share * 100:g}%" if s.allow_share is not None else n_of(s.allow_rows, "row") \
            if s.allow_rows else None
        r = {"id": s.name or rule, "kind": s.kind, "table": t.name, "columns": [c.name for c in cols], "rule": rule,
             "where": s.where, "allowed": allowed, "level": s.level, "status": "pass", "rows_checked": None,
             "exceptions": None, "share": None, "examples": [], "sql": None, "summary": ""}
        r.update(more)
        if r["status"] == "broken":
            r["status"] = s.level
        return r

    # -------------------------------------------------------------- about the table as a whole
    def _table_check(self, s: CheckSpec, t: Table, cols: list[Column]) -> dict:
        filt = f" WHERE ({as_written(t, s.where)}\n)" if s.where else ""
        shown = f"\nWHERE {sql_condition(t, s.where)}" if s.where else ""
        if s.kind == "row_count":
            lo, hi = s.args.get("min"), s.args.get("max")
            rule = f"{t.name} has {_range(lo, hi, 'row')}"
            sql = f"SELECT COUNT(*) FROM {sql_table(t.name)}{shown};"
            n = self.db.con.execute(f"SELECT count(*) FROM {t.every}{filt}").fetchall()[0][0]
            if t.sampled:
                exact = t.full_sql is not None and not s.where
                if not exact and not (lo is not None and hi is None and n >= lo):
                    return self._result(s, t, cols, rule, status="not_checked", sql=sql,
                                        summary=f"not checked: only {n_of(t.row_count, 'row')} of {t.name} were read")
                n = t.estimated_rows if exact else n
            ok = (lo is None or n >= lo) and (hi is None or n <= hi)
            least = "at least " if t.sampled and t.full_sql is None else ""
            return self._result(s, t, cols, rule, status="pass" if ok else "broken", rows_checked=n, sql=sql,
                                summary=f"it has {least}{n_of(n, 'row')}")
        c = cols[0]
        days = s.args["max_age_days"]
        rule = f"the newest {t.name}.{c.name} is at most {days:g} day{'' if days == 1 else 's'} old"
        if c.kind not in ("date", "timestamp", "empty"):
            raise InputError(f"{s.place}: {t.name}.{c.name} does not hold dates (it is {c.type})")
        newest = sql_when(c) if c.text_date or c.gaps else sql_name(c.name)
        q, no_end = f"CAST({qi(c.name) if c.kind != 'empty' else 'NULL'} AS DATE)", _dt.date(9999, 1, 1)
        rows, top = self.db.con.execute(f"SELECT count(*), max({q}) FROM {t.every}{filt}").fetchall()[0]
        if top is not None and top >= no_end:  # 9999-12-31 says "no end", and such a check would always be fine
            top = self.db.con.execute(f"SELECT max({q}) FILTER (WHERE {q} < DATE '{no_end}') FROM {t.every}{filt}").fetchall()[0][0]
            shown = f"\nWHERE {f'({sql_condition(t, s.where)}) AND ' if s.where else ''}{newest} < {sql_literal(no_end)}"
        sql = f"SELECT MAX({newest}) FROM {sql_table(t.name)}{shown};" if newest else None
        if top is None and not t.sampled:  # nothing arrived at all: the check exists to notice exactly that
            return self._result(s, t, cols, rule, status="broken", rows_checked=rows, sql=sql,
                                summary="there are no rows" if not rows else "no row has a date")
        age = (self.today - top).days if top else None
        if t.sampled and (age is None or age > days):  # a newer one may be among the rows that were not read
            return self._result(s, t, cols, rule, status="not_checked", sql=sql,
                                summary=f"not checked: only {n_of(t.row_count, 'row')} of {t.name} were read")
        when = f"{n_of(age, 'day')} ago" if age > 0 else "today" if age == 0 else f"{n_of(-age, 'day')} ahead"
        return self._result(s, t, cols, rule, status="pass" if age <= days else "broken", rows_checked=rows, sql=sql,
                            summary=f"the newest is {top.isoformat()} ({when})" if
                            self.include_values and (t.name, c.name) not in self.db.personal else
                            "it is" if age <= days else "the newest is older")

    # -------------------------------------------------------------- row by row
    def _row_check(self, s: CheckSpec, t: Table, cols: list[Column]) -> dict:
        rule, usable, bad, text_usable, text_bad = getattr(self, f"_{s.kind}")(s, t, cols)
        filt = f"({as_written(t, s.where)}\n)" if s.where else "TRUE"
        checked, broken = self.db.con.execute(
            f"SELECT count(*) FILTER (WHERE {usable}), count(*) FILTER (WHERE {usable} AND {bad}) "
            f"FROM (SELECT * FROM {t.every} WHERE {filt}) t").fetchall()[0]
        repeats = None
        if s.kind == "unique" and broken:
            ks = ", ".join(qi(c.name) for c in cols)
            repeats = self.db.con.execute(f"SELECT count(*) FROM (SELECT DISTINCT {ks} FROM {t.every} t WHERE {filt} AND "
                                          f"{usable} AND {bad})").fetchall()[0][0]
        sql = None
        if text_bad is not None:
            where = " AND ".join(x for x in (f"({sql_condition(t, s.where)})" if s.where else "", text_usable, text_bad) if x)
            order = [c.name for c in cols] if s.kind == "unique" else self.keys[t.name]
            sql = f"SELECT *\nFROM {sql_table(t.name)}\nWHERE {where}" + \
                  (f"\nORDER BY {', '.join(sql_name(k) for k in order)}" if order else "") + ";"
        if not checked:
            why = "no rows" if not t.row_count else "no row passes the filter or has a value"
            return self._result(s, t, cols, rule, status="not_checked", rows_checked=0, sql=sql,
                                summary=f"not checked: {why}")
        if s.kind == "unique" and t.sampled and not broken:
            return self._result(s, t, cols, rule, status="not_checked", sql=sql,
                                summary=f"not checked: only {n_of(t.row_count, 'row')} of {t.name} were read, and a "
                                        f"repeated value may be among the others")
        extra = broken - repeats if repeats else broken  # of rows that repeat a value, the first of each is fine
        if extra and sql:
            self.db.exactly[sql] = t, f"{filt} AND {usable} AND {bad}", self._order(s, t, cols, "t.")
        share = extra / checked
        allowed = s.allow_share * checked if s.allow_share is not None else s.allow_rows
        ok = extra <= allowed
        r = self._result(s, t, cols, rule, status="pass" if ok else "broken", rows_checked=checked, exceptions=extra,
                         share=rnd(share), sql=sql if extra else None)
        read = " that were read" if t.sampled else ""
        if not extra:
            r["summary"] = f"holds in all {n_of(checked, 'row')}{read}"
        else:
            does = ("repeats a value of another row" if extra == 1 else "repeat a value of another row") \
                if s.kind == "unique" else "breaks it" if extra == 1 else "break it"
            r["summary"] = f"{extra:,} of {n_of(checked, 'row')}{read} ({percent(share)}) {does}"
            if r["allowed"]:
                r["summary"] += f"; allowed: {r['allowed']}"
            r["examples"] = self._examples(s, t, cols, f"{filt} AND {usable} AND {bad}")
        return r

    def _examples(self, s: CheckSpec, t: Table, cols: list[Column], bad: str) -> list[dict]:
        """The first bad rows: their key and the values the check is about, without the hidden ones."""
        if not self.include_values:
            return []
        about = cols or [c for c in t.columns
                         if re.search(rf"(?<![A-Za-z0-9_]){re.escape(c.name)}(?![A-Za-z0-9_])", s.args["sql"], re.I)]
        show = [k for k in self.keys[t.name] if self._shown(t, k)]
        keys = list(show)
        show += [c.name for c in about if self._shown(t, c.name) and c.name not in show]
        if not show:
            return []
        order = self._order(s, t, cols) if s.kind == "unique" or keys else natural(*map(qi, show))
        rows = self.db.con.execute(f"SELECT {', '.join(qi(k) for k in show)} FROM {t.every} t WHERE {bad} "
                                   f"ORDER BY {order} LIMIT {EXAMPLES}").fetchall()
        return [{k: json_value(v) for k, v in zip(show, r)} for r in rows]

    def _order(self, s: CheckSpec, t: Table, cols: list[Column], ref: str = "") -> str:
        """What the rows are sorted by: the key, and before it what should be unique."""
        return natural(*(ref + qi(k) for k in [*(c.name for c in cols if s.kind == "unique"), *self.keys[t.name]]))

    def _numbers(self, t: Table, c: Column) -> bool:
        """The column holds numbers, though it may be text in the source (a database can keep prices as text)."""
        return c.kind in ("integer", "decimal") or c.kind == "text" and self.db.con.execute(
            f"SELECT coalesce(bool_and(regexp_full_match(trim({qi(c.name)}), {ql(DEC_RE)})), FALSE) FROM {t.sql}").fetchall()[0][0]

    def _number(self, t: Table, c: Column) -> str:
        """The column in SQL that compares its numbers."""
        n = sql_name(c.name)
        text = c.is_text and t.format not in MESSY_FORMATS and not c.stored and TEXT_TYPE.search(c.declared_type or "")
        return sql_as_number(n, number_type(c) == "HUGEINT") if text else n

    def _loosely(self, t: Table, exact: str, loose: str, *cols: Column) -> bool:
        """The database would find other rows, as capitals, accents or spaces at the end do not count there. exact, loose: what is counted, both ways."""
        return any(c.loose_text and c.is_text for c in cols) and self.db.con.execute(f"SELECT ({exact}) <> ({loose}) FROM {t.every}").fetchall()[0][0]

    # Each returns: the rule in words; the rows it can judge and the bad ones, for DuckDB; the same two as SQL to show.
    def _never_empty(self, s, t, cols):
        c = cols[0]
        q, n = qi(c.name), sql_name(c.name)
        blank = f" OR trim({q}) = ''" if c.is_text else ""
        text = f"({n} IS NULL OR TRIM({n}) = '')" if c.is_text and c.kind == "text" and not c.stored else sql_empty(c)
        return f"{t.name}.{c.name} is never empty", "TRUE", f"(NOT {has_value(c)}{blank})" if c.aside else f"({q} IS NULL{blank})", "", text

    def _unique(self, s, t, cols):
        ks = ", ".join(qi(c.name) for c in cols)
        filled = " AND ".join(f"{qi(c.name)} IS NOT NULL" for c in cols)
        filt = f"({as_written(t, s.where)}\n) AND " if s.where else ""
        bad = f"({ks}) IN (SELECT ({ks}) FROM {t.every} WHERE {filt}{filled} GROUP BY {ks} HAVING count(*) > 1)"
        names = [sql_name(c.name) for c in cols]
        exact = [sql_exact(c) if self._loosely(t, f"count(DISTINCT {qi(c.name)})", f"count(DISTINCT {_loose(qi(c.name))})", c) else n for c, n in zip(cols, names)]
        source = f"{sql_table(t.name)}{f' WHERE ({sql_condition(t, s.where)})' if s.where else ''}"
        if len(cols) > 1 and engine() == "sqlserver":  # which cannot look up several columns in a list
            given, same = zip(*((f"{x} AS v{i}", f"x.v{i} = {x}") for i, x in enumerate(exact, 1)))
            text = f"EXISTS (SELECT 1 FROM (SELECT {', '.join(given)} FROM {source} GROUP BY {', '.join(exact)} HAVING COUNT(*) > 1) x WHERE {' AND '.join(same)})"
        else:
            if exact != names:  # MySQL wants plain names after GROUP BY
                source = f"(SELECT {', '.join(n if x == n else f'{x} AS {n}' for x, n in zip(exact, names))} FROM {source}) x"
            values, plain = ", ".join(exact), ", ".join(names)
            text = f"{values if len(cols) == 1 else f'({values})'} IN (SELECT {plain} FROM {source} GROUP BY {plain} HAVING COUNT(*) > 1)"
        what = f"{t.name}.{cols[0].name}" if len(cols) == 1 else f"{t.name}.({', '.join(c.name for c in cols)})"
        return f"{what} is unique", filled, bad, " AND ".join(sql_filled(c, read=True) for c in cols), text

    def _one_of(self, s, t, cols):
        c, values = cols[0], s.args["values"]
        q, n = qi(c.name), sql_name(c.name)
        if c.kind in ("integer", "decimal") and not c.is_text:
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
                raise InputError(f"{s.place}: {t.name}.{c.name} holds numbers, so the values must be numbers")
            bad = f"{q} NOT IN ({', '.join(repr(v) for v in values)})"
            text = f"{n} NOT IN ({', '.join(sql_literal(v) for v in values)})"
        else:
            words = [str(v).lower() if isinstance(v, bool) else str(v) for v in values]
            if c.kind != "boolean" and any(isinstance(v, bool) for v in values):
                raise InputError(f"{s.place}: YAML reads a bare yes, no, on or off as true or false: put it in quotes")
            bad = f"{_as_text(c)} NOT IN ({', '.join(ql(w) for w in words)})"
            text = f"{n} NOT IN ({', '.join(sql_literal(v if isinstance(v, bool) else str(v)) for v in values)})"
            if self._loosely(t, f"count(*) FILTER (WHERE {bad})", f"count(*) FILTER (WHERE {_loose(_as_text(c))} NOT IN ({', '.join(_loose(ql(w)) for w in words)}))", c):
                text = f"NOT {sql_is_one_of(c, words)}"
        listed = ", ".join(str(v) for v in values[:VALUES_IN_TEXT]) + (", ..." if len(values) > VALUES_IN_TEXT else "")
        if (t.name, c.name) in self.db.personal:  # the values allowed are personal data themselves
            listed = n_of(len(values), "value")
        if (t.name, c.name) in self.db.hidden:
            text = None
        return f"{t.name}.{c.name} is one of: {listed}", f"{q} IS NOT NULL", bad, sql_filled(c, read=True), text

    def _between(self, s, t, cols):
        c = cols[0]
        q, n = qi(c.name), sql_name(c.name)
        lo, hi = (self._bound(s, t, c, s.args.get(k)) for k in ("min", "max"))
        if c.kind in ("date", "timestamp"):
            col = f"CAST({q} AS DATE)"
            text = sql_when(c, as_date=True) if c.text_date or c.gaps or c.kind == "timestamp" else n
        else:
            col, text = (f"TRY_CAST({q} AS {number_type(c)})" if c.is_text else q), self._number(t, c)
        bad, tbad = [], []
        for v, op in ((lo, "<"), (hi, ">")):
            if v is not None:
                bad.append(f"{col} {op} {f'DATE {ql(v.isoformat())}' if isinstance(v, _dt.date) else repr(v)}")
                tbad.append(f"{text} {op} {sql_literal(v)}")
        return (f"{t.name}.{c.name} is {_range(s.args.get('min'), s.args.get('max'))}", f"{col} IS NOT NULL",
                f"({' OR '.join(bad)})", sql_filled(c, read=True), f"({' OR '.join(tbad)})" if text else None)

    def _bound(self, s, t, c: Column, v):
        """A min or max as the column's kind of value: a number, or a day ("today" is one)."""
        if v is None or c.kind == "empty":
            return v if v is None else 0
        if c.kind in ("date", "timestamp"):
            if v == "today":
                return self.today
            if isinstance(v, _dt.datetime):
                return v.date()
            if isinstance(v, _dt.date):
                return v
            try:
                return _dt.date.fromisoformat(str(v))
            except ValueError:
                raise InputError(f"{s.place}: {t.name}.{c.name} holds dates, so min and max must be dates such as "
                                 f"2025-01-31, or today; not {v!r}") from None
        if not self._numbers(t, c):
            raise InputError(f"{s.place}: {t.name}.{c.name} holds neither numbers nor dates (it is {c.type}); length and "
                             f"matches are for text{why_text(c)}")
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise InputError(f"{s.place}: {t.name}.{c.name} holds numbers, so min and max must be numbers, not {v!r}")
        return v

    def _matches(self, s, t, cols):
        c, pat = cols[0], s.args["pattern"]
        q, n, bad = qi(c.name), sql_name(c.name), f"NOT regexp_full_match({_as_text(c)}, {ql(pat)})"
        if self._loosely(t, f"count(*) FILTER (WHERE {bad})", f"count(*) FILTER (WHERE {bad[:-1]}, 'i'))", c):
            n = sql_exact(c)
        return (f"{t.name}.{c.name} matches {pat}", f"{q} IS NOT NULL", bad, sql_filled(c, read=True),
                sql_no_match(n if c.kind == "text" or c.text_date else sql_as_text(n), pat))

    def _length(self, s, t, cols):
        c, lo, hi = cols[0], s.args.get("min"), s.args.get("max")
        q, n = qi(c.name), sql_name(c.name)
        size, tsize = f"length({_as_text(c)})", sql_length(n if c.is_text or c.text_date else sql_as_text(n))
        bad = [x for x in (("<", lo), (">", hi)) if x[1] is not None]
        return (f"{t.name}.{c.name} has {_range(lo, hi, 'character')}", f"{q} IS NOT NULL",
                "(" + " OR ".join(f"{size} {op} {v}" for op, v in bad) + ")", sql_filled(c, read=True),
                "(" + " OR ".join(f"{tsize} {op} {v}" for op, v in bad) + ")")

    def _compare(self, s, t, cols):
        a, b, op = cols[0], cols[1], s.args["op"]

        def group(c):
            if c.kind == "empty":
                return None
            return "dates" if c.kind in ("date", "timestamp") else "numbers" if self._numbers(t, c) else "text"

        kinds = {group(c) for c in cols} - {None}
        if len(kinds) > 1:
            raise InputError(f"{s.place}: {t.name}.{a.name} ({a.type}) and {t.name}.{b.name} ({b.type}) cannot be compared{why_text(a, b)}")
        days = kinds == {"dates"} and {a.kind, b.kind} != {"timestamp"}
        side = [(f"CAST({qi(c.name)} AS DATE)" if days else f"TRY_CAST({qi(c.name)} AS {number_type(*cols)})"
                 if kinds == {"numbers"} else qi(c.name)) for c in cols]
        if any(c.text_date or c.gaps for c in cols) or {a.kind, b.kind} == {"timestamp"}:
            text = sql_dates(a, b)
        else:
            text = [sql_when(c, as_date=True) if days and c.kind == "timestamp" else self._number(t, c) if kinds == {"numbers"} else sql_name(c.name) for c in cols]
            if kinds == {"text"} and self._loosely(t, f"count(*) FILTER (WHERE {side[0]} {op} {side[1]})", f"count(*) FILTER (WHERE {_loose(side[0])} {op} {_loose(side[1])})", a, b):
                text = [sql_exact(c) for c in cols]
        return (f"{t.name}.{a.name} {op} {t.name}.{b.name}", f"{side[0]} IS NOT NULL AND {side[1]} IS NOT NULL",
                f"NOT ({side[0]} {op} {side[1]})", sql_readable(a, b).removeprefix(" AND "), text and f"NOT ({text[0]} {op} {text[1]})")

    def _condition(self, s, t, cols):
        sql = " ".join(s.args["sql"].split())
        return f"{t.name}: {sql}", "TRUE", f"coalesce(NOT ({as_written(t, s.args['sql'])}\n), FALSE)", "", f"NOT ({sql_condition(t, sql)})"


def _as_text(c: Column) -> str:
    """The value as text; for dates that the source stores as text, the text as it is there."""
    return c.text_date and c.text_date.text_again(qi(c.name)) or f"CAST({qi(c.name)} AS VARCHAR)"


def _loose(text: str) -> str:
    """A text without what does not count in most databases of MySQL and SQL Server."""
    return f"lower(strip_accents(rtrim({text})))"


def names_text(specs: list[CheckSpec]) -> list[str]:
    """What these checks say about values as text: their conditions, and the columns whose text they look at."""
    out = [x for s in specs for x in (s.where, s.args.get("sql")) if x]
    return out + [c for s in specs if s.kind in ("one_of", "matches", "length") for c in s.columns]


def _range(lo, hi, noun: str | None = None) -> str:
    """'between 1 and 10', 'at least 1 row', '2 to 5 characters'."""
    def one(v):
        return n_of(v, noun) if noun else f"{v:,}" if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)

    if lo is None:
        return f"at most {one(hi)}"
    if hi is None:
        return f"at least {one(lo)}"
    if noun:
        return one(lo) if lo == hi else f"{lo:,} to {one(hi)}"
    return f"between {one(lo)} and {one(hi)}"



def run_checks(db: Database, specs: list[CheckSpec], chosen: dict, composite: dict, include_values: bool,
               today: _dt.date | None = None) -> list[dict]:
    return Checker(db, chosen, composite, include_values, today).run(specs)
