"""Patterns inside the data: rules the rows (almost) always follow, and the rows that break them. Advisory, like the
totals check: nothing here fails a run unless `--fail-on rules` is given, and then only rules whose column names
back up what the values show (confidence "high").

Rules (each with the rows that break it, and SQL that lists them):
- column rules: one column decides another inside a table (zip -> city, product_id -> unit_price);
- conditional rules: a status-like column decides whether another column is filled
  (status shipped -> shipped_at filled; refunded -> refund_amount filled and not 0);
- derived columns: line_total = quantity x unit_price, total = subtotal + tax + shipping, within a tolerance;
- date order inside a table found from the values (beyond the named pairs of datechecks.py);
- overlapping periods and per-row limits (limits.py);
- rare spellings: a value seen once or twice that is one letter away from a common value of the same column.

Design hints (never problems):
- copied columns: a column that repeats the parent row's value along a link (orders.customer_name and
  customers.name), and whether the copies still agree;
- code lists: a short list of codes kept only as text (orders.status), with no table that lists them.

The thresholds are deliberately strict; the bar is no wrong findings on real sample databases.
"""

from __future__ import annotations

from itertools import combinations, permutations

from .keys import Link
from .loader import Column, Database, Table, as_text, qi
from .names import normalize, split_key_suffix, table_stems
from .sqltext import sql_dates, sql_filled, sql_join, sql_literal, sql_name, sql_table
from .util import json_value, n_of, percent, rnd

RULE_KINDS = ("column_rule", "conditional", "derived", "date_order", "overlap", "row_limit", "rare_value")
DESIGN_KINDS = ("copied_column", "code_list")
MIN_ROWS = 30  # tables with fewer rows are not searched for rules
EXAMPLES = 5
MIN_COPY_SHARE = 0.8  # a column that agrees with its parent less often is another fact, not a copy
MAX_PRICE_CHANGES = 0.005  # more rows than this with another price: prices were changed, they are not wrong
ONE_OFF_SHARE = 0.7  # exceptions are errors when most stand alone; the same other value again and again is a change
MAX_HOLDING = 40  # rules that hold with no exceptions, kept in the result

NUMERIC = ("integer", "decimal")
DATES = ("date", "timestamp")

ZIP_WORDS = {"zip", "zipcode", "postal", "postcode"}
PLACE_WORDS = {"city", "town", "state", "province", "region", "country", "county", "district"}
ITEM_WORDS = {"product", "sku", "item", "article", "part", "track", "film", "book", "isbn", "service", "plan"}
ITEM_ATTRS = {"price", "cost", "rate", "name", "title", "description", "category", "weight", "unit", "brand"}
STATE_WORDS = {"status", "state", "stage", "phase", "outcome", "result"}
STATUS_WORDS = {"status", "state", "stage", "type", "kind", "flag", "phase", "outcome", "result"}
TARGET_WORDS = {"total", "amount", "sum", "net", "gross", "extended", "ext", "subtotal", "balance", "due",
                "payable", "charge", "value"}
OPERAND_WORDS = {"quantity", "qty", "units", "count", "price", "unit", "rate", "cost", "amount", "tax", "vat",
                 "shipping", "freight", "fee", "fees", "discount", "subtotal", "net", "gross", "tip", "surcharge",
                 "handling", "deposit", "hours", "total", "sum", "paid"}
DISCOUNT_WORDS = {"discount", "disc"}
QUANTITY_WORDS = {"quantity", "qty", "units", "count", "hours"}
PRICE_WORDS = {"price", "rate", "cost"}
CODE_WORDS = {"status", "type", "kind", "category", "stage", "level", "priority", "method", "mode", "class",
              "channel", "segment", "tier", "grade", "rating", "currency", "role", "plan", "source", "reason",
              "phase", "outcome"}
AUDIT_WORDS = {"update", "updated", "modified", "created", "inserted", "version", "timestamp", "ts", "lastupdate"}


def _words(name: str) -> set[str]:
    return {w for w in normalize(name).split("_") if w}




def _usable(c: Column) -> bool:
    return c.kind not in ("empty", "other") and bool(c.profile) and c.non_null >= MIN_ROWS


def _avg_len(c: Column) -> float:
    return ((c.profile or {}).get("length") or {}).get("avg") or 0


def _lev(a: str, b: str) -> int:
    """Edit distance: insert, delete or replace one character, or swap two neighbours (Grenada, Grneada)."""
    before, prev = [], list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            d = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                d = min(d, before[j - 2] + 1)
            cur.append(d)
        before, prev = prev, cur
    return prev[-1]


def _mode_share(db: Database, t: Table, c: Column) -> float:
    q = qi(c.name)
    top = db.con.execute(f"SELECT max(n) FROM (SELECT count(*) AS n FROM {t.sql} WHERE {q} IS NOT NULL "
                         f"GROUP BY {q})").fetchall()[0][0] or 0
    return top / c.non_null if c.non_null else 1.0


class _Ctx:
    def __init__(self, db: Database, links: list[Link], child_keys: dict, include_values: bool, hidden: set,
                 tolerance: float, tolerance_pct: float):
        self.db, self.links, self.keys = db, links, child_keys
        self.include_values, self.hidden = include_values, hidden
        self.tol, self.tol_pct = tolerance, tolerance_pct
        self.link_children = {(l.child_table, c) for l in links if l.accepted
                              for c in (l.child_columns or [l.child_column])}

    def personal(self, t: Table, c: Column) -> bool:
        return (t.name, c.name) in self.db.personal

    def values_ok(self, table: str, *cols: str) -> bool:
        return self.include_values and not any((table, c) in self.hidden for c in cols)

    def key(self, t: Table) -> str | None:
        return self.keys.get(t.name)

    def key_expr(self, t: Table, alias: str = "") -> str:
        k = self.key(t)
        return f"{alias}{qi(k)}" if k and (t.name, k) not in self.hidden else "NULL"


def rule_result(kind, rid, table, columns, rule, confidence, evidence, checked, exceptions, examples, sql, summary):
    return {"id": rid, "kind": kind, "table": table, "columns": columns, "rule": rule, "confidence": confidence,
            "evidence": evidence, "rows_checked": checked, "exceptions": exceptions,
            "share": rnd(exceptions / checked) if checked else None, "examples": examples,
            "sql": sql if exceptions else None, "summary": summary}


# ------------------------------------------------------------------ column rules (one column decides another)

def _fd_hint(a: str, b: str) -> str | None:
    """Names that back up "a decides b". A postal code or a city does not decide the country: the same code or city
    name is used in more than one country (Northwind: postal code 5022 in Venezuela and in Mexico)."""
    wa, wb = _words(a), _words(b)
    if wa & ZIP_WORDS and wb & (PLACE_WORDS - {"country"}):
        return "a postal code decides the place (within a country)"
    if wa & {"city", "town"} and wb & {"state", "province", "county", "district"}:
        return "a city decides its region (within a country)"
    if wa & {"state", "province", "region"} and wb & {"country"}:
        return "a state, province or region decides its country"
    if wa & {"country"} and wb & {"country", "currency", "continent"}:
        return "a country decides its name, code or currency"
    if wa & ITEM_WORDS and wb & ITEM_ATTRS:
        return "an item decides its own price, name or category"
    stem, suf = split_key_suffix(a)
    if suf in ("id", "key", "code", "ref", "ident", "uuid", "guid", "sku") and stem and normalize(b).startswith(stem + "_") and normalize(b) != normalize(a):
        return f"'{b}' is named after '{a}'"
    return None


def _parent_says(ctx: _Ctx, t: Table, a: Column, b: Column) -> str | None:
    """model_id -> models, and models has its own maker_id: every row with that model should have that maker."""
    for l in ctx.links:
        if l.accepted and not l.composite and l.child_table == t.name and l.child_column == a.name \
                and l.parent_table != t.name and b.id_like:
            for c in ctx.db.table(l.parent_table).columns:
                if normalize(c.name) == normalize(b.name) and c.name != l.parent_column:
                    return f"{a.name} refers to {l.parent_table}, which has its own {c.name}"
    return None


def _scope(t: Table, a: Column) -> Column | None:
    """Postal codes and city names are unique only within a country: when the table has a country column, a rule
    on them is checked per country."""
    if not _words(a.name) & (ZIP_WORDS | {"city", "town"}):
        return None
    for c in t.columns:
        if c is not a and "country" in _words(c.name) and c.profile and c.distinct >= 2:
            return c
    return None


def _column_rules(ctx: _Ctx, t: Table) -> list[dict]:
    db, key = ctx.db, ctx.key(t)
    cols = [c for c in t.columns if _usable(c) and c.name != key and not _audit(c.name)]
    # a column whose values hardly repeat says little, unless the names back a pair up (airport_ref, airport_ident)
    a_cands = [c for c in cols if c.kind in ("text", "integer", "boolean") and 5 <= c.distinct <= c.non_null * 0.95
               and _avg_len(c) <= 60][:40]
    if not a_cands:
        return []
    b_all = [c for c in cols if c.distinct >= 2][:60]
    mode = {c.name: _mode_share(db, t, c) for c in b_all}
    found: dict[tuple[str, str], dict] = {}
    for a in a_cands:
        scope = _scope(t, a)
        bs = [b for b in b_all if b.name != a.name and b.distinct <= a.distinct * 1.05 + 2 and mode[b.name] < 0.9
              and not (scope and (b is scope or "country" in _words(b.name)))
              and (a.distinct <= a.non_null / 3 or _fd_hint(a.name, b.name))]
        if not bs:
            continue
        keys = ([_same(scope)] if scope else []) + [_same(a)]
        knn = " AND ".join(f"{k} IS NOT NULL" for k in keys)
        inner = ", ".join(f"count({qi(b.name)}) AS n{i}, count(DISTINCT {_same(b)}) AS d{i}" for i, b in enumerate(bs))
        outer = ", ".join(f"sum(n{i}) FILTER (WHERE n{i} >= 2), sum(n{i}) FILTER (WHERE n{i} >= 2 AND d{i} = 1)"
                          for i in range(len(bs)))
        row = db.con.execute(f"SELECT {outer} FROM (SELECT {inner} FROM {t.sql} WHERE {knn} "
                             f"GROUP BY {', '.join(keys)})").fetchall()[0]
        for i, b in enumerate(bs):
            grouped, pure = row[2 * i] or 0, row[2 * i + 1] or 0
            if grouped < 20 or pure / grouped < 0.5:
                continue
            g = _fd_groups(t, keys, _same(b))
            tot, top, groups = db.con.execute(
                f"{g}, m AS (SELECT {_ks(keys)}, sum(n) AS tot, max(n) AS top FROM g GROUP BY ALL) "
                f"SELECT coalesce(sum(tot), 0), coalesce(sum(top), 0), count(*) FROM m WHERE tot >= 2").fetchall()[0]
            if tot < 20 or groups < 5:
                continue
            agree = top / tot
            base_err, err = 1 - mode[b.name], 1 - agree
            if agree < 0.98 or err > 0.15 * base_err:
                continue
            found[(a.name, b.name)] = {"a": a, "b": b, "scope": scope, "keys": keys, "tot": int(tot),
                                       "exc": int(tot - top), "groups": int(groups)}
    out = []
    for (an, bn), f in found.items():
        both_ways = (bn, an) in found
        if both_ways and t.column(bn).position < t.column(an).position:
            continue  # reported once, from the column that comes first
        a, b, scope, keys = f["a"], f["b"], f["scope"], f["keys"]
        hint = _fd_hint(a.name, b.name) or _parent_says(ctx, t, a, b)
        if both_ways and not hint:
            hint = _fd_hint(b.name, a.name) or _parent_says(ctx, t, b, a)
        conf = "high" if hint else "medium"
        if conf == "medium" and f["exc"] and (f["exc"] / f["tot"] > 0.005):
            continue  # a pattern without names to back it: only near-perfect ones are listed
        one_off = _one_off_share(db, t, keys, _same(b)) if f["exc"] else 1.0
        if one_off < ONE_OFF_SHARE or (_words(b.name) & PRICE_WORDS and f["exc"] > MAX_PRICE_CHANGES * f["tot"]):
            conf = "medium"  # e.g. a product whose price was changed: a second price on many rows
        within = f" within each {scope.name}" if scope else ""
        ev = [f"{f['groups']:,} {a.name} values repeat in {n_of(f['tot'], 'row')}; in {percent(1 - f['exc'] / f['tot'])} of "
              f"them {b.name} is the same as in the other rows with that {a.name}{within}"]
        if both_ways:
            ev.append(f"it also holds the other way round: {b.name} decides {a.name}")
        if conf == "medium" and hint and one_off >= ONE_OFF_SHARE:
            ev.append(f"prices change over time, so {percent(f['exc'] / f['tot'])} of rows with another price are not "
                      f"taken for errors")
        elif one_off < ONE_OFF_SHARE:
            ev.append(f"only {percent(one_off)} of the differing values are one-offs; the others repeat, so {b.name} "
                      f"probably changes over time (a new price, a move) rather than being wrong")
        if hint:
            ev.append(f"the names agree: {hint}")
        else:
            ev.append("found from the values only; the column names do not say it")
        rule = f"each {a.name} has one {b.name}{within}" + (" (and the other way round)" if both_ways else "")
        examples = []
        if f["exc"] and ctx.values_ok(t.name, a.name, b.name, *([scope.name] if scope else [])):
            g = _fd_groups(t, keys, _same(b))
            ks = _ks(keys)
            join = " AND ".join(f"u.k{i} = r.k{i}" for i in range(len(keys)))
            rows = db.con.execute(
                f"{g}, r AS (SELECT {ks}, b, n, row_number() OVER (PARTITION BY {ks} ORDER BY n DESC, b) AS rn, "
                f"sum(n) OVER (PARTITION BY {ks}) AS tot FROM g) "
                f"SELECT r.k{len(keys) - 1}, {'r.k0' if scope else 'NULL'}, u.b, u.n, r.b, r.n FROM r "
                f"JOIN r AS u ON {join} AND u.rn = 1 "
                f"WHERE r.rn > 1 AND r.tot >= 2 ORDER BY r.n DESC, r.k{len(keys) - 1} LIMIT {EXAMPLES}").fetchall()
            examples = [{"value": json_value(x[0]), **({scope.name: json_value(x[1])} if scope else {}),
                         "usual": json_value(x[2]), "usual_rows": x[3], "other": json_value(x[4]),
                         "other_rows": x[5]} for x in rows]
        cols_k = ([scope] if scope else []) + [a]
        sb, st = sql_name(b.name), sql_table(t.name)
        part = ", ".join(f"{_same(c, 'x')} AS k{i}" if _varied(c) else f"{sql_name(c.name)} AS k{i}"
                         for i, c in enumerate(cols_k))
        ks = _ks(cols_k)
        value = f"{_same(b, 'x')}" if _varied(b) else sb
        on = " AND ".join(f"u.k{i} = {_same(c, 't.')}" for i, c in enumerate(cols_k))
        sql = "\n".join([
            "WITH counts AS (",
            f"  SELECT {part}, {value} AS v, COUNT(*) AS n FROM {st}",
            f"  WHERE {' AND '.join(f'{sql_name(c.name)} IS NOT NULL' for c in cols_k + [b])} "
            f"GROUP BY {', '.join(str(i + 1) for i in range(len(cols_k) + 1))}",
            "), usual AS (",
            f"  SELECT {ks}, v FROM (SELECT {ks}, v, ROW_NUMBER() OVER (PARTITION BY {ks} ORDER BY n DESC, v) AS r "
            f"FROM counts) x WHERE r = 1",
            ")",
            f"SELECT t.*, u.v AS {sql_name('usual_' + normalize(b.name))} FROM {st} t JOIN usual u ON {on}",
            f"WHERE {_same(b, 't.')} <> u.v",
            f"ORDER BY {', '.join(f't.{sql_name(c.name)}' for c in cols_k)};"])
        if f["exc"]:
            summary = (f"{n_of(f['exc'], 'row')} of {f['tot']:,} ({percent(f['exc'] / f['tot'])}) "
                       f"{'has' if f['exc'] == 1 else 'have'} a different {b.name} than the other rows with the same "
                       f"{a.name}{' and ' + scope.name if scope else ''}")
        else:
            summary = f"holds in all {n_of(f['tot'], 'row')} whose {a.name} repeats{within}"
        out.append(rule_result("column_rule", f"{t.name}.{a.name} decides {t.name}.{b.name}", t.name, [a.name, b.name],
                           rule, conf, ev, f["tot"], f["exc"], examples, sql, summary))
    return out


def _varied(c: Column) -> bool:
    """A text column that writes the same value in more than one way (Paris, PARIS, "Paris ")."""
    p = c.profile or {}
    return c.is_text and bool(p.get("distinct_after_trim_and_case")) and p["distinct_after_trim_and_case"] < p["distinct"]


def _same(c: Column, ref: str = "") -> str:
    """The SQL to compare a column's values by: without case and outer spaces when it mixes them. ref: "" for
    DuckDB, "x" for the report's SQL, "t." for the same with a table alias."""
    q = qi(c.name) if not ref else (ref if ref != "x" else "") + sql_name(c.name)
    return f"LOWER(TRIM({q}))" if _varied(c) else q


def _one_off_share(db: Database, t: Table, keys: list[str], qb: str) -> float:
    """Of the rows that differ from the usual value, the share whose value is seen once for its key while the usual
    one is seen at least three times: what a slip looks like."""
    ks = _ks(keys)
    odd, alone = db.con.execute(
        f"{_fd_groups(t, keys, qb)}, r AS (SELECT n, row_number() OVER (PARTITION BY {ks} ORDER BY n DESC, b) AS rn, "
        f"max(n) OVER (PARTITION BY {ks}) AS top FROM g) SELECT coalesce(sum(n), 0), "
        f"coalesce(sum(n) FILTER (WHERE n = 1 AND top >= 3), 0) FROM r WHERE rn > 1").fetchall()[0]
    return alone / odd if odd else 1.0


def _ks(keys: list[str]) -> str:
    return ", ".join(f"k{i}" for i in range(len(keys)))


def _fd_groups(t: Table, keys: list[str], qb: str) -> str:
    """`WITH g AS (...)`: rows counted by the deciding column(s) k0, k1... and the decided value b."""
    sel = ", ".join(f"{k} AS k{i}" for i, k in enumerate(keys))
    nn = " AND ".join(f"{k} IS NOT NULL" for k in keys + [qb])
    return f"WITH g AS (SELECT {sel}, {qb} AS b, count(*) AS n FROM {t.sql} WHERE {nn} GROUP BY ALL)"

# ------------------------------------------------------------------ conditional rules

def _filled(c: Column, ref: str = "", portable: bool = False) -> str:
    q = ref + (sql_name(c.name) if portable else qi(c.name))
    if portable and c.text_date:
        return sql_filled(c, ref)
    if c.is_text:
        return f"({q} IS NOT NULL AND TRIM({q}) <> '')"
    if c.kind in NUMERIC:
        return f"({q} IS NOT NULL AND {q} <> 0)"
    return f"{q} IS NOT NULL"


def _related(words_a: set[str], words_b: set[str]) -> bool:
    """shipped ~ shipped_at, refund ~ refunded: a shared start of four letters or more."""
    for x in words_a:
        for y in words_b:
            n = min(len(x), len(y))
            if n >= 4 and x[:max(4, n - 2)] == y[:max(4, n - 2)]:
                return True
    return False


def _is_state(s: Column, values) -> bool:
    """A state (status shipped, is_paid) promises that something happened. A type or kind only says which columns
    apply to the row, and those can still be empty for good reasons (a qualifying session without a lap time)."""
    if s.kind == "boolean" or _words(s.name) & STATE_WORDS:
        return True
    return any(w in ("paid", "sent") or (len(w) >= 5 and w.endswith("ed")) for v in values for w in _words(str(v)))


def _conditional_rules(ctx: _Ctx, t: Table) -> list[dict]:
    db, key = ctx.db, ctx.key(t)
    s_cands = []
    for c in t.columns:
        if not _usable(c) or c.name == key or ctx.personal(t, c):
            continue
        if c.kind == "boolean" or (c.is_text and 2 <= c.distinct <= 15 and _avg_len(c) <= 30
                                   and (not c.id_like or _words(c.name) & STATUS_WORDS)):
            s_cands.append(c)
    out = []
    for s in s_cands[:10]:
        xs = [c for c in t.columns if c.name not in (s.name, key) and c.kind not in ("empty", "other")
              and c.profile][:60]
        if not xs:
            continue
        qs = qi(s.name)
        aggs = ", ".join(f"count(*) FILTER (WHERE {_filled(x)})" for x in xs)
        groups = db.con.execute(f"SELECT {qs}, count(*), {aggs} FROM {t.sql} WHERE {qs} IS NOT NULL "
                                f"GROUP BY {qs} ORDER BY 2 DESC, 1").fetchall()
        found = []
        for i, x in enumerate(xs):
            full, empty, exc_full, exc_empty = [], [], 0, 0
            for g in groups:
                v, n, f = g[0], g[1], g[2 + i]
                if n < 10:
                    continue
                if f / n >= 0.97:
                    full.append((v, n))
                    exc_full += n - f
                elif f / n <= 0.03:
                    empty.append((v, n))
                    exc_empty += f
            if not empty:  # nearly every row has the same status: judge only the values the column is named after
                # a date or an amount only: "shipped" says something about shipped_at, nothing about ship_city
                full = [(v, n) for v, n in full if n >= MIN_ROWS and s.is_text and not x.is_text
                        and _related(_words(str(v)), _words(x.name))]
                exc_full = sum(g[1] - g[2 + i] for g in groups if g[0] in {v for v, _ in full})
                if full and exc_full and _is_state(s, [v for v, _ in full]) \
                        and exc_full <= 0.01 * sum(n for _, n in full):
                    found.append((sum(n for _, n in full), x, full, [], exc_full, 0, "high"))
                continue
            n_full, n_empty = sum(n for _, n in full), sum(n for _, n in empty)
            if not full or n_full < 10 or n_empty < 10 or n_full + n_empty < MIN_ROWS:
                continue
            checked, exc = n_full + n_empty, exc_full + exc_empty
            value_words = set().union(*(_words(str(v)) for v, _ in full + empty))
            hint = _related(value_words, _words(x.name)) or (s.kind == "boolean" and _related(_words(s.name),
                                                                                                _words(x.name)))
            conf = "high" if hint and _is_state(s, [v for v, _ in full]) and exc_full <= 0.01 * n_full and exc_empty <= 0.01 * n_empty else "medium"
            if conf == "medium" and exc and exc / checked > 0.005:
                continue
            found.append((checked, x, full, empty, exc_full, exc_empty, conf))
        found.sort(key=lambda r: (-r[0], r[1].position))
        for checked, x, full, empty, exc_full, exc_empty, conf in found[:3]:
            exc = exc_full + exc_empty
            n_full, n_empty = sum(n for _, n in full), sum(n for _, n in empty)
            show = ctx.values_ok(t.name, s.name)
            full_v, empty_v = [v for v, _ in full], [v for v, _ in empty]
            in_empty = ", ".join("?" for _ in empty_v)
            state, unset = "filled", "empty"
            if x.kind in NUMERIC and not x.is_text:
                state = "filled and not 0"
                if empty and db.con.execute(f"SELECT count(*) FILTER (WHERE {qi(x.name)} = 0) FROM {t.sql} "
                                            f"WHERE {qs} IN ({in_empty})", empty_v).fetchall()[0][0]:
                    unset = "empty or 0"

            def vals(items):
                return " or ".join(str(v).lower() if isinstance(v, bool) else f"'{json_value(v)}'" for v, _ in items[:6]) \
                    + (" or ..." if len(items) > 6 else "")
            if show:
                rule = f"when {s.name} is {vals(full)}, {x.name} is {state}"
                if empty:
                    rule += f"; when {s.name} is {vals(empty)}, it is {unset}"
            else:
                rule = (f"{x.name} is {state} for {n_of(len(full), 'value')} of {s.name} and "
                        f"{unset} for {n_of(len(empty), 'other')}")
            ev = [f"{n_of(n_full, 'row')} with {'those' if show else 'the first'} {s.name} values: {x.name} {state} in "
                  f"{percent(1 - exc_full / n_full)}"]
            if empty:
                ev.append(f"{n_of(n_empty, 'row')} with the other values: {x.name} {unset} in {percent(1 - exc_empty / n_empty)}")
            if conf == "high":
                ev.append(f"the names agree: {x.name} matches the {s.name} values")
            cond = (f"({sql_name(s.name)} IN ({', '.join(sql_literal(json_value(v)) for v in full_v)}) AND NOT "
                    f"{_filled(x, portable=True)})")
            if empty_v:
                cond += (f" OR ({sql_name(s.name)} IN ({', '.join(sql_literal(json_value(v)) for v in empty_v)}) "
                         f"AND {_filled(x, portable=True)})")
            sql = f"SELECT *\nFROM {sql_table(t.name)}\nWHERE {cond};"
            examples = []
            if exc and ctx.include_values:
                qx = qi(x.name)
                in_full = ", ".join("?" for _ in full_v)
                show_x = ctx.values_ok(t.name, x.name)
                other = f" OR ({qs} IN ({in_empty}) AND {_filled(x)})" if empty_v else ""
                rows = db.con.execute(
                    f"SELECT {ctx.key_expr(t)}, {qs}, {qx if show_x else 'NULL'} FROM {t.sql} "
                    f"WHERE ({qs} IN ({in_full}) AND NOT {_filled(x)}){other} "
                    f"LIMIT {EXAMPLES}", full_v + empty_v).fetchall()
                examples = [{"key": json_value(k), s.name: json_value(sv) if show else None,
                             x.name: json_value(xv) if show_x else None} for k, sv, xv in rows]
            summary = (f"{n_of(exc, 'row')} of {checked:,} ({percent(exc / checked)}) break{'s' if exc == 1 else ''} it"
                       if exc else f"holds in all {n_of(checked, 'row')}")
            out.append(rule_result("conditional", f"{t.name}.{s.name} decides whether {t.name}.{x.name} is filled",
                               t.name, [s.name, x.name], rule, conf, ev, checked, exc, examples,
                               sql if show else None, summary))
    return out


# ------------------------------------------------------------------ derived columns

def _numeric(ctx: _Ctx, t: Table) -> list[Column]:
    key = ctx.key(t)
    return [c for c in t.columns if c.kind in NUMERIC and not c.is_text and not c.id_like and c.name != key
            and _usable(c) and (c.distinct >= 2 or _words(c.name) & QUANTITY_WORDS)]


def _plausible(db: Database, t: Table, tgt: Column, ops: list[Column], forms: list, ctx: _Ctx) -> list:
    """The formulas that hold in most of a small random sample: the others need no pass over the whole table."""
    names = [tgt.name] + [o.name for o in ops]
    rows = db.con.execute(f"SELECT {', '.join(f'CAST({qi(n)} AS DOUBLE)' for n in names)} FROM {t.sql} "
                          f"WHERE {qi(tgt.name)} IS NOT NULL USING SAMPLE reservoir(400 ROWS) REPEATABLE (7)").fetchall()
    if len(rows) < 20:
        return forms
    data = [dict(zip(names, r)) for r in rows]
    out = []
    for f in forms:
        calc = compile(_python_formula(f[1]), "formula", "eval")
        tried = held = 0
        for d in data:
            if any(d[n] is None for n in f[2]):
                continue
            tried += 1
            want = d[tgt.name]
            held += abs(want - eval(calc, {"__builtins__": {}}, {"d": d})) <= max(  # noqa: S307 (our own text)
                ctx.tol, abs(want) * ctx.tol_pct / 100) + 1e-9
        if tried < 10 or held >= 0.8 * tried:
            out.append(f)
    return out


def _python_formula(expr: str) -> str:
    """'"a" * "b"' -> 'd["a"] * d["b"]': the quoted SQL names become look-ups."""
    out, i = [], 0
    while i < len(expr):
        if expr[i] != '"':
            out.append(expr[i])
            i += 1
            continue
        j, name = i + 1, []
        while True:
            if expr[j] == '"':
                if expr[j + 1:j + 2] != '"':
                    break
                j += 1
            name.append(expr[j])
            j += 1
        out.append(f"d[{''.join(name)!r}]")
        i = j + 1
    return "".join(out)


def _derived(ctx: _Ctx, t: Table) -> list[dict]:
    db = ctx.db
    nums = _numeric(ctx, t)
    targets = [c for c in nums if _words(c.name) & TARGET_WORDS]
    out = []
    for tgt in targets:
        ops = [c for c in nums if c.name != tgt.name]
        ops.sort(key=lambda c: (not (_words(c.name) & OPERAND_WORDS), c.position))
        ops = ops[:8]
        if len(ops) < 2:
            continue
        qt = qi(tgt.name)
        nz = db.con.execute("SELECT " + ", ".join(
            [f"count(*) FILTER (WHERE {qi(o.name)} <> 0)" for o in ops]
            + [f"count(*) FILTER (WHERE abs({qt} - {qi(o.name)}) <= {ctx.tol})" for o in ops]
            + [f"count(*) FILTER (WHERE {qt} <> 0)", f"count({qt})"]) + f" FROM {t.sql}").fetchall()[0]
        k = len(ops)
        t_nonzero, t_rows = nz[2 * k], nz[2 * k + 1]
        if not t_rows or t_nonzero < 0.5 * t_rows:
            continue
        copy = any(nz[k + i] > 0.5 * t_rows for i in range(k))
        if copy and not any(_words(o.name) & QUANTITY_WORDS for o in ops):
            continue  # the target mostly equals one column: a copy, not a sum or product
        live = [o for i, o in enumerate(ops) if nz[i] >= 0.1 * t_rows
                or (nz[i] and _words(o.name) & DISCOUNT_WORDS)]  # a discount is 0 on most rows, and still counts
        if len(live) < 2:
            continue
        q = {o.name: qi(o.name) for o in live}
        disc = [o for o in live if _words(o.name) & DISCOUNT_WORDS and o.profile.get("max") is not None
                and (o.profile.get("min") or 0) >= 0 and o.profile["max"] <= 1]
        forms: list[tuple[str, str, list[str], int]] = []  # (text, expr, operands, complexity)
        for a, b in combinations(live, 2):
            if a in disc or b in disc:
                continue
            forms.append((f"{a.name} x {b.name}", f"{q[a.name]} * {q[b.name]}", [a.name, b.name], 1))
            for d in disc:
                forms.append((f"{a.name} x {b.name} x (1 - {d.name})",
                              f"{q[a.name]} * {q[b.name]} * (1 - {q[d.name]})", [a.name, b.name, d.name], 3))
            forms.append((f"{a.name} + {b.name}", f"{q[a.name]} + {q[b.name]}", [a.name, b.name], 2))
        for a, b in permutations(live, 2):
            if a in disc or b in disc:
                continue
            forms.append((f"{a.name} - {b.name}", f"{q[a.name]} - {q[b.name]}", [a.name, b.name], 2))
        plain = [o for o in live if o not in disc]
        if len(plain) <= 8:
            for a, b, c in combinations(plain, 3):
                forms.append((f"{a.name} + {b.name} + {c.name}", f"{q[a.name]} + {q[b.name]} + {q[c.name]}",
                              [a.name, b.name, c.name], 4))
                for x, y, z in ((a, b, c), (a, c, b), (b, c, a)):
                    forms.append((f"{x.name} + {y.name} - {z.name}", f"{q[x.name]} + {q[y.name]} - {q[z.name]}",
                                  [x.name, y.name, z.name], 5))
        if copy:  # most quantities are 1, so the total equals the price: only quantity x price is believed
            forms = [f for f in forms if " x " in f[0] and len(f[2]) == 2
                     and any(_words(n) & QUANTITY_WORDS for n in f[2]) and any(_words(n) & PRICE_WORDS for n in f[2])]
        forms = _plausible(db, t, tgt, live, forms, ctx)
        if not forms:
            continue
        near = f"<= greatest({ctx.tol}, abs({qt}) * {ctx.tol_pct / 100})"
        aggs = []
        for _, expr, names, _ in forms:
            nn = " AND ".join([f"{qt} IS NOT NULL"] + [f"{qi(n)} IS NOT NULL" for n in names])
            aggs.append(f"count(*) FILTER (WHERE {nn})")
            aggs.append(f"count(*) FILTER (WHERE {nn} AND abs({qt} - ({expr})) {near})")
            # 0 = 0 + 0 proves nothing: the formula must also hold where two or more parts are not 0
            told = " + ".join(f"CAST({qi(n)} <> 0 AS INTEGER)" for n in names)
            aggs.append(f"count(*) FILTER (WHERE {nn} AND {told} >= 2)")
            aggs.append(f"count(*) FILTER (WHERE {nn} AND {told} >= 2 AND abs({qt} - ({expr})) {near})")
        res = db.con.execute(f"SELECT {', '.join(aggs)} FROM {t.sql}").fetchall()[0]
        best = None
        for i, (text, expr, names, cx) in enumerate(forms):
            n, m, tn, tm = res[4 * i: 4 * i + 4]
            if n < 20 or m / n < 0.95 or tn < 20 or tm / tn < 0.95:
                continue
            cand = (-(m / n), cx, i)
            if best is None or cand < best[0]:
                best = (cand, text, expr, names, n, m)
        if best is None:
            continue
        _, text, expr, names, n, m = best
        hint = all(_words(x) & OPERAND_WORDS for x in names)
        conf = "high" if hint else "medium"
        if conf == "medium" and m / n < 0.99:
            continue
        exc = n - m
        ev = [f"{tgt.name} = {text} in {m:,} of {n_of(n, 'row')} ({percent(m / n)}), within {ctx.tol:g}"
              + (f" or {ctx.tol_pct:g}%" if ctx.tol_pct else "")]
        if hint:
            ev.append("the names agree: these are amounts, prices, quantities or rates")
        examples = []
        if exc and ctx.values_ok(t.name, tgt.name, *names):
            rows = db.con.execute(
                f"SELECT {ctx.key_expr(t)}, {qt}, {expr} AS e FROM {t.sql} WHERE {qt} IS NOT NULL AND "
                + " AND ".join(f"{qi(x)} IS NOT NULL" for x in names)
                + f" AND NOT abs({qt} - ({expr})) {near} ORDER BY abs({qt} - ({expr})) DESC LIMIT {EXAMPLES}"
            ).fetchall()
            examples = [{"key": json_value(k), "value": json_value(v), "expected": rnd(e, 6),
                         "difference": rnd((v or 0) - (e or 0), 6)} for k, v, e in rows]
        sexpr = expr
        for x in names:
            sexpr = sexpr.replace(qi(x), sql_name(x))
        st, stg = sql_table(t.name), sql_table(tgt.name)
        cond = f"ABS({stg} - ({sexpr})) > {ctx.tol:g}"
        if ctx.tol_pct:
            cond += f" AND ABS({stg} - ({sexpr})) > ABS({stg}) * {ctx.tol_pct / 100:g}"
        sql = f"SELECT t.*, {sexpr} AS expected\nFROM {st} t\nWHERE {cond}\nORDER BY ABS({stg} - ({sexpr})) DESC;"
        summary = (f"{n_of(exc, 'row')} of {n:,} ({percent(exc / n)}) {'does' if exc == 1 else 'do'} not add up"
                   if exc else f"adds up in all {n_of(n, 'row')}")
        out.append(rule_result("derived", f"{t.name}.{tgt.name} = {text}", t.name, [tgt.name] + names,
                           f"{tgt.name} = {text}", conf, ev, n, exc, examples, sql, summary))
    return out


# ------------------------------------------------------------------ date order found from the values

def _date_order(ctx: _Ctx, t: Table, named: set) -> list[dict]:
    db = ctx.db
    cols = [c for c in t.columns if c.kind in DATES and not c.is_text and _usable(c)][:12]
    pairs = [(a, b) for a, b in combinations(cols, 2)
             if (t.name, a.name, b.name) not in named and (t.name, b.name, a.name) not in named]
    if not pairs:
        return []
    aggs = []
    for a, b in pairs:
        typ = "DATE" if "date" in (a.kind, b.kind) else "TIMESTAMP"
        x, y = f"CAST({qi(a.name)} AS {typ})", f"CAST({qi(b.name)} AS {typ})"
        aggs += [f"count(*) FILTER (WHERE {x} IS NOT NULL AND {y} IS NOT NULL)",
                 f"count(*) FILTER (WHERE {x} <= {y})", f"count(*) FILTER (WHERE {x} >= {y})",
                 f"count(*) FILTER (WHERE {x} = {y})"]
    res = db.con.execute(f"SELECT {', '.join(aggs)} FROM {t.sql}").fetchall()[0]
    out = []
    for i, (a, b) in enumerate(pairs):
        n, le, ge, eq = res[4 * i: 4 * i + 4]
        if n < MIN_ROWS or eq / n >= 0.95:
            continue
        if le / n >= 0.99:
            early, late, ok = a, b, le
        elif ge / n >= 0.99:
            early, late, ok = b, a, ge
        else:
            continue
        exc = n - ok
        conf = "high" if n >= 200 and exc / n <= 0.005 else "medium"
        typ = "DATE" if "date" in (a.kind, b.kind) else "TIMESTAMP"
        x, y = f"CAST({qi(early.name)} AS {typ})", f"CAST({qi(late.name)} AS {typ})"
        examples = []
        if exc and ctx.values_ok(t.name, early.name, late.name):
            rows = db.con.execute(
                f"SELECT {ctx.key_expr(t)}, {x}, {y}, date_diff('day', CAST({y} AS DATE), CAST({x} AS DATE)) AS d "
                f"FROM {t.sql} WHERE {y} < {x} ORDER BY d DESC LIMIT {EXAMPLES}").fetchall()
            examples = [{"key": json_value(k), early.name: json_value(e), late.name: json_value(lv), "days": d}
                        for k, e, lv, d in rows]
        both = sql_dates(early, late)
        sql = f"SELECT *\nFROM {sql_table(t.name)}\nWHERE {both[1]} < {both[0]}\nORDER BY {both[0]};" if both else None
        ev = [f"{late.name} is on or after {early.name} in {ok:,} of {n_of(n, 'row')} with both dates ({percent(ok / n)})",
              "found from the values; the column names do not say it"]
        summary = (f"{n_of(exc, 'row')} of {n:,} ({percent(exc / n)}) {'has' if exc == 1 else 'have'} {late.name} before "
                   f"{early.name}" if exc else f"holds in all {n_of(n, 'row')} with both dates")
        out.append(rule_result("date_order", f"{t.name}.{late.name} >= {t.name}.{early.name}", t.name,
                           [late.name, early.name], f"{late.name} is never before {early.name}", conf, ev, n, exc,
                           examples, sql, summary))
    return out


# ------------------------------------------------------------------ rare spellings

def _rare_values(ctx: _Ctx, t: Table) -> list[dict]:
    db, key = ctx.db, ctx.key(t)
    out = []
    for c in t.columns:
        folded = (c.profile or {}).get("distinct_after_trim_and_case") or c.distinct
        if (not c.is_text or c.name == key or ctx.personal(t, c) or not _usable(c)
                or not 3 <= folded <= 40 or c.non_null < 100 or c.id_like):
            continue
        counts = db.con.execute(f"SELECT {qi(c.name)}, count(*) FROM {t.sql} WHERE {qi(c.name)} IS NOT NULL "
                                f"GROUP BY 1 ORDER BY 2 DESC, 1").fetchall()  # the same order in every run
        freq = [(str(v), n) for v, n in counts if n >= 10]
        hits = []
        for v, n in counts:
            v = str(v)
            if n > 2 or n > 0.005 * c.non_null:
                continue
            r = v.strip().lower()
            if len(r) < 5:
                continue
            for fv, fn in freq:
                f = fv.strip().lower()
                if fn < 20 * n or f == r:
                    continue  # same after case and spaces: already a column warning
                d = _lev(r, f)
                if d == 1 or (d == 2 and len(r) >= 10):
                    hits.append((v, n, fv, fn))
                    break
        if not hits:
            continue
        exc = sum(h[1] for h in hits)
        show = ctx.include_values
        if show:
            rule = "; ".join(f"'{json_value(v)}' ({n_of(n, 'row')}) looks like a misspelling of '{json_value(fv)}' "
                             f"({n_of(fn, 'row')})" for v, n, fv, fn in hits[:EXAMPLES])
        else:
            rule = f"{n_of(len(hits), 'rare value')} one letter away from a common value"
        ev = [f"{c.name} holds {n_of(c.distinct, 'different value')} in {n_of(c.non_null, 'row')}; the rare ones are seen at most "
              f"twice, the common ones at least 20 times as often, and they differ by one letter (two for long "
              f"values)"]
        examples = ([{"value": json_value(v), "rows": n, "common": json_value(fv), "common_rows": fn}
                     for v, n, fv, fn in hits[:EXAMPLES]] if show else [])
        sql = (f"SELECT *\nFROM {sql_table(t.name)}\nWHERE {sql_name(c.name)} IN "
               f"({', '.join(sql_literal(v) for v, *_ in hits)});") if show else None
        out.append(rule_result("rare_value", f"{t.name}.{c.name} rare spellings", t.name, [c.name], rule, "high", ev,
                           c.non_null, exc, examples, sql,
                           f"{n_of(exc, 'row')} {'holds' if exc == 1 else 'hold'} a rare spelling of a common value"))
    return out


# ------------------------------------------------------------------ design hints

def _audit(name: str) -> bool:
    n = normalize(name)
    return bool(_words(name) & AUDIT_WORDS) or n in ("last_update", "lastupdate", "rowversion")


def _copied_columns(ctx: _Ctx) -> list[dict]:
    db = ctx.db
    out, seen = [], set()
    for l in ctx.links:
        if not l.accepted or l.composite or l.child_table == l.parent_table:
            continue
        ct, pt = db.table(l.child_table), db.table(l.parent_table)
        stems = table_stems(pt.name)
        for c in ct.columns:
            if c.name in (l.child_column, ctx.key(ct)) or _audit(c.name) or not _usable(c) or c.id_like:
                continue
            nc = normalize(c.name)
            for p in pt.columns:
                if p.name in (l.parent_column, ctx.key(pt)) or _audit(p.name) or p.id_like or not p.profile:
                    continue
                np_ = normalize(p.name)
                if not (nc == np_ or nc in {f"{s}_{np_}" for s in stems}):
                    continue
                same_kind = ((c.is_text or c.kind == "text") == (p.is_text or p.kind == "text")
                             and (c.kind in DATES) == (p.kind in DATES))
                if not same_kind or p.distinct < 2 or (ct.name, c.name, pt.name, p.name) in seen:
                    continue
                if _mode_share(db, pt, p) >= 0.5:
                    continue
                seen.add((ct.name, c.name, pt.name, p.name))
                qc, qp = f"c.{qi(c.name)}", f"p.{qi(p.name)}"
                if c.kind in NUMERIC and not c.is_text and not p.is_text:
                    same = f"abs({qc} - {qp}) <= 0.000001"
                elif c.kind in DATES:
                    same = f"CAST({qc} AS TIMESTAMP) = CAST({qp} AS TIMESTAMP)"
                else:
                    same = f"CAST({qc} AS VARCHAR) = CAST({qp} AS VARCHAR)"
                lc, lp = ct.column(l.child_column), pt.column(l.parent_column)
                join = (f"FROM {ct.sql} c JOIN {pt.sql} p ON {as_text(lp, lc)('p.')} = {as_text(lc, lp)('c.')} WHERE {qc} IS NOT NULL AND {qp} IS NOT NULL")
                n, agree = db.con.execute(f"SELECT count(*), count(*) FILTER (WHERE {same}) {join}").fetchall()[0]
                if n < 20 or agree / n < MIN_COPY_SHARE:
                    continue
                exc = n - agree
                examples = []
                if exc and ctx.values_ok(ct.name, c.name) and ctx.values_ok(pt.name, p.name):
                    rows = db.con.execute(f"SELECT {ctx.key_expr(ct, 'c.')}, {qc}, {qp} {join} AND NOT ({same}) "
                                          f"LIMIT {EXAMPLES}").fetchall()
                    examples = [{"key": json_value(k), "copy": json_value(a), "parent": json_value(b)}
                                for k, a, b in rows]
                sp = sql_name(p.name)
                on = sql_join(lc, lp)
                both = sql_dates(c, p, "c.", "p.", by_day=False) if c.kind in DATES else (f"c.{sql_name(c.name)}", f"p.{sp}")
                sql = "\n".join([f"SELECT c.*, p.{sp} AS {sql_name(normalize(pt.name) + '_' + np_)}",
                                 f"FROM {sql_table(ct.name)} c",
                                 f"JOIN {sql_table(pt.name)} p ON {on}",
                                 f"WHERE {both[0]} <> {both[1]};"]) if both and on else None
                ev = [f"along the link {l.id}, {ct.name}.{c.name} equals {pt.name}.{p.name} in {agree:,} of {n:,} "
                      f"rows ({percent(agree / n)})"]
                if exc:
                    ev.append("the rows that differ are either a snapshot (the value when the row was written, as a "
                              "price at the time of an order) or a copy that was not updated")
                else:
                    ev.append(f"the value could be read from {pt.name} instead of being stored twice")
                summary = (f"{n_of(exc, 'row')} of {n:,} ({percent(exc / n)}) differ from {pt.name}.{p.name}" if exc
                           else f"the same as {pt.name}.{p.name} in all {n_of(n, 'row')}")
                out.append(rule_result("copied_column", f"{ct.name}.{c.name} copies {pt.name}.{p.name}", ct.name,
                                   [c.name], f"{ct.name}.{c.name} repeats {pt.name}.{p.name}", "high", ev, n, exc,
                                   examples, sql, summary))
    return out


def _code_lists(ctx: _Ctx, t: Table) -> list[dict]:
    key = ctx.key(t)
    out = []
    for c in t.columns:
        if (not c.is_text or c.name == key or ctx.personal(t, c) or (t.name, c.name) in ctx.link_children
                or not _usable(c) or c.non_null < 100 or not 2 <= c.distinct <= 12 or _avg_len(c) > 20
                or not _words(c.name) & CODE_WORDS):
            continue
        vals = []
        if ctx.include_values:
            vals = [json_value(v) for (v,) in ctx.db.con.execute(
                f"SELECT {qi(c.name)} FROM {t.sql} WHERE {qi(c.name)} IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC, 1"
            ).fetchall()]
        listed = f" ({', '.join(str(v) for v in vals)})" if vals else ""
        out.append(rule_result(
            "code_list", f"{t.name}.{c.name} code list", t.name, [c.name],
            f"{t.name}.{c.name} holds a fixed list of {n_of(c.distinct, 'code')}{listed}", "medium",
            [f"{n_of(c.distinct, 'different short value')} in {n_of(c.non_null, 'row')}, and no other table lists them",
             "a lookup table (with a link) or a CHECK constraint would keep new rows to the same list"],
            c.non_null, 0, [], None, f"{n_of(c.distinct, 'code')} kept only as text"))
    return out


# ------------------------------------------------------------------ all of it

def run_rules(db: Database, links: list[Link], child_keys: dict, date_results: list[dict], include_values: bool,
              hidden: set, tolerance: float, tolerance_pct: float, ignore: list[str] | None = None,
              auto: bool = True, periods: list[str] | None = None, limits: list[str] | None = None) -> list[dict]:
    """periods / limits: rules named in the links file; auto=False runs only those."""
    from .limits import named_rules, overlapping_periods, row_limits

    ctx = _Ctx(db, links, child_keys, include_values, hidden, tolerance, tolerance_pct)
    named = {(r["later"]["table"], r["later"]["column"], r["earlier"]["column"])
             for r in date_results if r["kind"] == "same_table"}
    found: list[dict] = []
    for t in db.each_table() if auto else ():
        if t.row_count < MIN_ROWS or t.sampled:
            continue  # a sample is not the whole table: a rule found in part of it says little
        found += _column_rules(ctx, t)
        found += _conditional_rules(ctx, t)
        found += _derived(ctx, t)
        found += _date_order(ctx, t, named)
        found += overlapping_periods(ctx, t)
        found += row_limits(ctx, t)
        found += _rare_values(ctx, t)
        found += _code_lists(ctx, t)
    if auto:
        found += _copied_columns(ctx)
    asked = named_rules(ctx, periods or [], limits or [])
    ids = {r["id"] for r in asked}
    found = [r for r in found if r["id"] not in ids] + asked
    skip = {x.lower() for x in ignore or []}
    found = [r for r in found if r["id"].lower() not in skip]
    order = {k: i for i, k in enumerate(RULE_KINDS + DESIGN_KINDS)}
    found.sort(key=lambda r: (r["kind"] in DESIGN_KINDS, not r["exceptions"], r["confidence"] != "high",
                              order[r["kind"]], r["table"], r["id"]))
    holding = [r for r in found if r["kind"] in RULE_KINDS and not r["exceptions"]]
    drop = {id(r) for r in holding[MAX_HOLDING:]}
    return [r for r in found if id(r) not in drop]
