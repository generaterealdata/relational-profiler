"""Whole rows that look wrong: copies of other rows, rows with next to nothing in them, a key or a number that two rows share, links that
a few rows leave empty, a column that is not filled any more, days without rows, a table that ends where a spreadsheet ends.

The results have the form of a rule, like those of values.py, and are listed with them.
"""

from __future__ import annotations

import math

from .loader import Column, Database, Table, has_value, natural, qi, set_aside
from .names import is_generic, names_key, normalize, reference_name
from .rules import EXAMPLES, _Ctx, _words, rule_result
from .sqltext import engine, free_name, sql_empty, sql_filled, sql_grouped, sql_literal, sql_name, sql_table, sql_when
from .util import joined, json_value, n_of, percent
from .values import DONE, FREE, PAST, PLANNED, visible

SHEET_ROWS = {65_535: "older Excel files", 65_536: "older Excel files", 1_048_575: "Excel", 1_048_576: "Excel"}  # with and without the names
OWN_NUMBERS = {"sku", "isbn", "ean", "upc", "gtin", "barcode", "uuid", "guid", "serial", "serial_no", "serial_number", "vin", "imei"}
# columns that are filled later than the row is written, or never: empty in new rows for a good reason
LATER = {"reason", "cancelled", "canceled", "closed", "ended", "returned", "refund", "refunded", "resolved", "completed", "delivered", "rating",
         "review", "score", "feedback", "result", "outcome", "status", "deleted", "winner", "grade", "invoice", "paid", "tracking"} | FREE
# when the row came into the table: something else after every load
WRITTEN = {"created", "inserted", "loaded", "imported", "updated", "modified", "changed", "added", "load", "import", "insert", "update", "etl"}
NOT_GROUPED = {"oracle": ("CLOB", "BLOB", "LONG", "XML", "JSON", "BFILE", "SDO"), "sqlserver": ("TEXT", "IMAGE", "XML", "GEO"),
               "postgresql": ("JSON", "XML", "POINT", "POLYGON", "LINE", "BOX", "PATH", "CIRCLE")}


def find_copies(db: Database) -> None:
    """Count the rows that are exact copies of other rows (Table.copies), where no column tells the rows apart."""
    for t in db.tables:
        if t.row_count > 1 and not any(c.profile and c.profile["unique"] and not c.profile["nulls"] for c in t.columns):
            times = _times(db.con, t.every, t.columns)
            t.copies = {"rows": n, "times": times} if (n := _extra(times)) else None


def _all_of(columns) -> str:
    """For the rows of Table.every: 12 kg and 13 kg are not the same, though neither is a number."""
    return f"hash({', '.join([qi(c.name) for c in columns] + [set_aside(c) for c in columns if c.aside])})"


def _times(con, rows: str, columns) -> dict[int, int]:
    """How often the rows are there: {1: 4300, 2: 700} when 700 different rows are there twice."""
    return dict(con.execute(f"SELECT n, count(*) FROM (SELECT count(*) AS n FROM {rows} GROUP BY {_all_of(columns)}) GROUP BY n").fetchall())


def _extra(times: dict[int, int]) -> int:
    """Rows that would go if each were there once."""
    return sum((n - 1) * rows for n, rows in times.items())


def _again(times: dict[int, int]) -> tuple[int, int, int] | None:
    """(how often, how many different rows, how many others there are that come again) when what is repeated is there equally often, and the
    rest once. So it is when a part of the data was loaded again; twenty seats in every row of a hall are no second load."""
    more = {n: rows for n, rows in times.items() if n > 1}
    often = max(more, key=more.get, default=0)
    if not more or often > 3 and times.get(1, 0) < more[often]:
        return None
    return often, more[often], sum(more.values()) - more[often]


def _not_by_chance(times: dict[int, int]) -> bool:
    """What is repeated by nature (a member, once for each visit) is there twice, three times, four times and so on. With so many
    pairs there would be some rows three times, too."""
    if not (again := _again(times)):
        return False
    often, rows, others = again
    expected = 2 / 3 * rows ** 2 / max(times.get(1, 0), 1) if often == 2 else rows
    return expected >= 10 and others <= 0.1 * expected


def _second_time(con, rows: str, columns, times: dict[int, int], at: str = "row_number() OVER ()") -> tuple | None:
    """The rows come again further on in the same order, as after a second load: (the first and the last of them, the first and the last
    of their copies, whether these are all that lie between). at: what says where a row is, its number or its place in the file."""
    if not (again := _again(times)) or again[1] < 10 or again[2] > 0.1 * again[1]:
        return None
    n, same, far, a, b, c, d = con.execute(
        f"SELECT count(*), count(*) FILTER (WHERE b > before), median(b - a), min(a), max(a), min(b), max(b) FROM (SELECT a, b, lag(b) OVER (ORDER BY a) AS before "
        f"FROM (SELECT min(place) AS a, max(place) AS b FROM (SELECT {at} AS place, {_all_of(columns)} AS h FROM {rows}) GROUP BY h HAVING count(*) > 1))").fetchall()[0]
    if far is None or same < 0.95 * (n - 1) or far < 0.9 * n:
        return None
    return int(a), int(b), int(c), int(d), b - a == d - c == n - 1


def _result(ctx: _Ctx, t: Table, kind: str, what: str, c: Column | None, summary: str, n: int, rule: str, evidence, shown: str | None = None,
            sure: bool = True, examples=(), sql: str | None = None, cols=None) -> dict:
    evidence = list(evidence)
    if t.sampled:
        evidence.append(f"only {n_of(t.sampled['rows_read'], 'row')} of {t.name} were read, so there may be more")
    return rule_result(kind, f"{t.name}.{c.name} {what}" if c else f"{t.name} {what}", t.name, cols or ([c.name] if c else []), rule,
                       "high" if sure else "medium", evidence, t.row_count, n, list(examples),
                       sql or (f"SELECT *\nFROM {sql_table(t.name)}\nWHERE {shown};" if shown else None), summary)


# ------------------------------------------------------------------ keys and numbers that rows share

def _repeated_combinations(ctx: _Ctx, t: Table) -> list[dict]:
    """One row per country and year, and a second one for a few of them (composite._told_apart). There may be a reason: two polls on one day."""
    names = t.several.columns
    listed, given = ", ".join(map(qi, names)), ", ".join(sql_name(x) for x in names)
    found = ctx.db.con.execute(f"SELECT {listed}, count(*) FROM {t.sql} GROUP BY {listed} HAVING count(*) > 1 "
                               f"ORDER BY {natural(*map(qi, names))} LIMIT {EXAMPLES}").fetchall()
    n, rows = t.several.repeated, t.several.repeated + ctx.db.con.execute(
        f"SELECT count(*) FROM (SELECT {listed} FROM {t.sql} GROUP BY {listed} HAVING count(*) > 1)").fetchall()[0][0]
    shown = ctx.values_ok(t.name, *names)
    said = f": {', '.join(str(visible(v, 40)) for v in found[0][:-1])}" if len(found) == 1 and shown and not any(ctx.personal(t, t.column(x)) for x in names) else ""
    what = f"{', '.join(names[:-1])} and {names[-1]}"
    return [_result(ctx, t, "repeated_key", f"({', '.join(names)}) is not unique", None, f"{n_of(rows, 'row')} share their {what} with another row{said}; "
                    f"every other row has its own", rows, f"each row of {t.name} has its own {what}",
                    [f"{t.row_count - rows:,} of {n_of(t.row_count, 'row')} have a combination of their own", "the same thing may have been entered or loaded twice, "
                     "with other values"], sure=False, cols=list(names),
                    examples=[{**{x: json_value(v) for x, v in zip(names, row)}, free_name("rows", t): row[-1]} for row in found] if shown else [],
                    sql=f"SELECT t.*\nFROM {sql_table(t.name)} t\nJOIN (SELECT {given} FROM {sql_table(t.name)} GROUP BY {given} HAVING COUNT(*) > 1) d\n  ON "
                        + " AND ".join(f"d.{x} = t.{x}" for x in map(sql_name, names)) + f"\nORDER BY {', '.join(f't.{sql_name(x)}' for x in names)};")] if n else []


def repeated_keys(ctx: _Ctx, keys: dict) -> list[dict]:
    """The key of a table, where a few rows share a value of it or have none (keys._own_key). Rows that are the same in every
    column are reported as copies, not here."""
    out = []
    for t in ctx.db.tables:
        if t.several and t.several.by_values and not t.several.unique and not t.copies:
            out += _repeated_combinations(ctx, t)
        k = next((k for k in keys.get(t.name, ()) if k.chosen), None)
        if not k or not k.spoiled:
            continue
        c, q, empty = t.column(k.column), qi(k.column), k.spoiled["empty"]
        shared = f"SELECT {q} AS v, count(*) AS n FROM {t.sql} WHERE {q} IS NOT NULL GROUP BY 1 HAVING count(*) > 1"
        values, rows = ctx.db.con.execute(f"SELECT count(*), coalesce(sum(n), 0) FROM ({shared})").fetchall()[0]
        if values and not ctx.db.con.execute(f"SELECT 1 FROM (SELECT DISTINCT * FROM {t.sql}) WHERE {q} IS NOT NULL GROUP BY {q} "
                                             f"HAVING count(*) > 1 LIMIT 1").fetchall():
            values = rows = 0  # only copies
        if not values and not empty:
            continue
        found = ctx.db.con.execute(f"SELECT v, n FROM ({shared}) ORDER BY n DESC, TRY_CAST(v AS DOUBLE) NULLS LAST, v LIMIT {EXAMPLES}").fetchall() if values else []
        listed = [str(visible(v, 40)) for v, _ in found]
        said = f": {', '.join(listed)}{', ...' if values > len(listed) else ''}" if ctx.include_values and not ctx.personal(t, c) and listed else ""
        parts = [f"{n_of(values, 'value')} {'is' if values == 1 else 'are'} used by more than one row ({rows:,} rows){said}"] * bool(values)
        parts += [f"{n_of(empty, 'row')} {'has' if empty == 1 else 'have'} none"] * bool(empty)
        s = sql_name(c.name)
        where = [f"{s} IN (SELECT {s} FROM {sql_table(t.name)} GROUP BY {s} HAVING COUNT(*) > 1)"] * bool(values) + [f"{s} IS NULL"] * bool(empty)
        out.append(_result(ctx, t, "repeated_key", "is not unique" if values else "is empty in some rows", c, f"this is the key of {t.name}, but "
                           + "; ".join(parts), int(rows) + empty, f"each row of {t.name} has its own {c.name}",
                           ["in all other rows it is different, and it is named after the table", "a row that refers to such a value could mean any of the "
                            "rows that have it"][:1 + bool(values)],
                           examples=[{c.name: visible(v), "rows": n} for v, n in found] if ctx.values_ok(t.name, c.name) else [],
                           sql=f"SELECT *\nFROM {sql_table(t.name)}\nWHERE {' OR '.join(where)}\nORDER BY {s};"))
    return out


def _repeated_numbers(ctx: _Ctx, t: Table) -> list[dict]:
    """Numbers and codes that nearly every row has for itself (invoice_no, sku), and a few that are used twice."""
    out = []
    for c in t.columns:
        p = c.profile
        if (not p or not c.is_text or c.kind not in ("integer", "text") or not reference_name(c.name) or c.name == ctx.key(t) or c.non_null < 50
                or p["unique"] or (t.name, c.name) in ctx.link_children or c.personal_data and c.personal_data["kind"] == "secret"):
            continue
        extra = c.non_null - c.distinct
        if extra > max(2, 0.005 * c.non_null) or t.copies and extra <= t.copies["rows"]:
            continue
        q, name = qi(c.name), normalize(c.name)
        found = ctx.db.con.execute(f"SELECT {q}, count(*) FROM {t.sql} WHERE {q} IS NOT NULL GROUP BY 1 HAVING count(*) > 1 "
                                   f"ORDER BY 2 DESC, 1").fetchall()
        rows = sum(n for _, n in found)
        own = names_key(t.name, c.name) or name in OWN_NUMBERS or name.split("_")[-1] in OWN_NUMBERS
        said = f": {', '.join(str(visible(v, 40)) for v, _ in found[:3])}{', ...' if len(found) > 3 else ''}" \
            if ctx.include_values and not ctx.personal(t, c) else ""
        s = sql_name(c.name)
        out.append(_result(ctx, t, "repeated_value", "is not unique", c, f"{n_of(len(found), 'value')} {'is' if len(found) == 1 else 'are'} used by more "
                           f"than one row ({rows:,} rows){said}", rows, f"each row of {t.name} has its own {c.name}",
                           [f"{c.distinct:,} of {n_of(c.non_null, 'row')} have a value of their own"], sure=own,
                           examples=[{c.name: visible(v), "rows": n} for v, n in found[:EXAMPLES]] if ctx.values_ok(t.name, c.name) else [],
                           sql=f"SELECT *\nFROM {sql_table(t.name)}\nWHERE {s} IN (SELECT {s} FROM {sql_table(t.name)} GROUP BY {s} HAVING COUNT(*) > 1)\n"
                               f"ORDER BY {s};"))
    return out


# ------------------------------------------------------------------ copies

def _by_chance(ctx: _Ctx, t: Table, cols: list[Column], times: dict[int, int]) -> bool:
    """Do the equal rows need no other explanation than chance? In a table with few columns or few different values (answers to a survey,
    passengers without their names), rows are the same by chance. times: how often the rows are there (_times).

    Expected is, for a telling column: the pairs that agree in all the other columns, times the share that agrees in this one, too.
    That share is measured in pairs that agree in the simple columns (a fare is often the same within a class), without the equal
    rows themselves. Copies are many more than the highest of these numbers; or many fewer, in a table that is made to hold each
    combination once (students and their courses). Rows that are mostly empty prove nothing and are left out."""
    con, usual = ctx.db.con, [c for c in cols if 2 * c.non_null >= t.row_count] or cols
    filled = joined([f"CAST({qi(c.name)} IS NOT NULL AS INTEGER)" for c in usual])
    rows = f"{t.sql} WHERE {filled} >= {math.ceil(0.75 * len(usual))}"
    known: dict[frozenset, int] = {}
    if all(c.non_null == t.row_count for c in t.columns):
        known[frozenset(c.name for c in cols)] = sum(same * n * (n - 1) // 2 for n, same in times.items())

    def pairs(some) -> int:
        """How many pairs of rows are the same in these columns."""
        key = frozenset(c.name for c in some)
        if key not in known:
            by = f"GROUP BY hash({', '.join(qi(c) for c in sorted(key))})" if key else ""
            known[key] = int(con.execute(f"SELECT coalesce(sum(n * (n - 1) / 2), 0) FROM (SELECT CAST(count(*) AS DOUBLE) AS n FROM {rows} {by})").fetchall()[0][0])
        return known[key]

    equal = pairs(cols)
    if not equal or len(cols) == 1:
        return True
    telling = sorted(cols, key=lambda c: (-c.distinct, c.position))[:9]
    first, total = telling[0], pairs([])
    # where rows that are the same in the first column are the same in all others, too, it decides them, as a number does
    if all(pairs([first, c]) >= 0.9 * pairs([first]) for c in telling[1:]):
        own = names_key(t.name, first.name) or is_generic(first.name)
        return equal > 0.05 * t.row_count and not own
    simple = [c for c in cols if c.distinct <= 50]
    expected = at_least = 0.0
    for c in sorted(telling, key=lambda c: pairs([c]))[:5]:
        alone = pairs([c]) / total
        if alone > 0.1:
            continue  # nearly every row has the same value
        others = pairs([x for x in cols if x is not c])
        if equal < 5 * expected and not (others * alone >= 20 and equal <= others * alone / 5):
            continue  # they are not many more, and this column does not make them many fewer
        base = [x for x in simple if x is not c]
        share = max([alone] + [(pairs(b + [c]) - equal) / (pairs(b) - equal) for b in [base] + [[x] for x in base[:6]] if b and pairs(b) > equal])
        if share <= 0.1:
            expected, at_least = max(expected, others * share), max(at_least, others * alone)
    if not at_least:
        return True
    many = equal >= 5 * expected and equal * math.log(expected) - math.lgamma(equal + 1) <= math.log(0.01)
    return not (many or at_least >= 20 and equal <= at_least / 5)


def _how_often(n: int) -> str:
    return "twice" if n == 2 else f"{n} times"


def _where_again(place: str, ends: tuple, shown=lambda n: f"{n:,}") -> str:
    """rows 5,001 to 6,000 are the same as rows 2,001 to 3,000, in the same order"""
    a, b, c, d = map(shown, ends[:4])
    return f"{place} {c} to {d} {'are the same as' if ends[4] else 'repeat rows from'} {a} to {b}, in the same order"


def _copies(ctx: _Ctx, t: Table) -> list[dict]:
    some = [c for c in t.columns if c.distinct > 1]
    if t.copies and some:
        return _exact_copies(ctx, t, some)
    return [] if t.copies else _copies_with_new_keys(ctx, t, some)


def _exact_copies(ctx: _Ctx, t: Table, some: list[Column]) -> list[dict]:
    n, times = t.copies["rows"], t.copies["times"]
    whole = len(times) == 1 and sum(times.values()) >= 5
    ends = None if whole else _second_time(ctx.db.con, t.every, t.columns, times)
    loaded = bool(ends) or not whole and _not_by_chance(times)
    if not whole and not loaded and _by_chance(ctx, t, some, times):
        return []
    # a few rows, or rows that are there twice, were entered or loaded again; the same rows five or twenty times are how the table is
    often = sum(rows for k, rows in times.items() if k > 2)
    sure = whole or loaded or n <= 0.05 * t.row_count or often <= 0.02 * (often + times.get(2, 0))
    names, by = sql_grouped(t.columns)
    sql = None if _not_grouped(t.columns) else (
        f"SELECT {names}, COUNT(*) AS {free_name('copies', t)}\nFROM {sql_table(t.name)}\nGROUP BY {by}\nHAVING COUNT(*) > 1\nORDER BY COUNT(*) DESC;")
    summary, evidence = f"{n_of(n, 'row')} {'is an exact copy' if n == 1 else 'are exact copies'} of other rows", ["the same in every column, so nothing tells them apart"]
    if whole:
        summary = f"every row is there {min(times)} times: the data was probably loaded more than once"
    elif loaded:
        k, rows, others = _again(times)
        summary += f": a part of the data was probably loaded {_how_often(k)}"
        if ends and not ctx.db.server and t.format not in ("sqlite", "sql") and not t.sampled:
            evidence.append(_where_again("rows", ends))
        else:
            evidence.append(f"{n_of(rows, 'row')} {'is' if rows == 1 else 'are'} there {_how_often(k)} and {'nearly ' if others else ''}all others once")
    evidence.append("sums and counts that include them are too high" if sure else "many rows are there more than twice, so it may be how the table is meant")
    return [_result(ctx, t, "copied_rows", "copies of rows", None, summary, n, f"no two rows of {t.name} are the same in every column", evidence,
                    sql=sql, sure=sure, cols=[c.name for c in t.columns])]


def _not_grouped(columns) -> bool:
    """The database cannot group by one of these columns."""
    bad = NOT_GROUPED.get(engine(), ())
    return bool(bad) and any(c.kind == "other" or (c.declared_type or "").upper().startswith(bad) for c in columns)


def _says_nothing(c: Column) -> bool:
    """A key that is a word says something about the row. A number does not, nor do 32 or 36 letters and digits in every row (a UUID)."""
    size = (c.profile or {}).get("length") or {}
    return c.kind == "integer" or c.kind == "text" and size.get("min") == size.get("max") in (32, 36)


def _copies_with_new_keys(ctx: _Ctx, t: Table, some: list[Column]) -> list[dict]:
    """Rows that differ in nothing but the key: entered twice, or loaded again under new numbers."""
    key, con = ctx.key(t), ctx.db.con
    if not key or t.shares(key) or t.row_count < 30 or not _says_nothing(t.column(key)):
        return []
    rest = [c for c in some if c.name != key]
    written = [c for c in rest if c.kind in ("date", "timestamp") and _words(c.name) & WRITTEN]
    core = [c for c in rest if c not in written]
    if len(core) < 3:
        return []

    def filled(columns) -> tuple[str, int]:  # rows without anything in them are not copies
        return joined([f"CAST({has_value(c)} AS INTEGER)" for c in columns]), math.ceil(0.75 * len(columns))

    def result(columns: list[Column], times: dict[int, int], summary: str, evidence: list[str], sure: bool) -> list[dict]:
        n, k, (names, by) = _extra(times), sql_name(key), sql_grouped(columns)
        counted = joined([f"CASE WHEN {sql_filled(c)} THEN 1 ELSE 0 END" for c in columns], "\n    + " if len(columns) > 3 else " + ")
        where = "" if sum(k * rows for k, rows in times.items()) == t.row_count else f"WHERE {counted} >= {filled(columns)[1]}\n"
        sql = None if _not_grouped(columns) else (
            f"SELECT {names}, COUNT(*) AS {free_name('copies', t)}, MIN({k}) AS {free_name('first_one', t)}, MAX({k}) AS {free_name('last_one', t)}\n"
            f"FROM {sql_table(t.name)}\n{where}GROUP BY {by}\nHAVING COUNT(*) > 1\nORDER BY MIN({k});")
        return [_result(ctx, t, "copied_rows", "copies but for the key", t.column(key), f"{n_of(n, 'row')} {'is' if n == 1 else 'are'} the same as another row "
                        f"in every column but {summary}", n, f"no two rows of {t.name} differ in {key} only", evidence, sure=sure, sql=sql)]

    count, need = filled(core)
    rows = f"{t.every} WHERE {count} >= {need}"
    times = _times(con, rows, core)
    if not _extra(times):
        return []
    number = t.column(key).kind == "integer"
    ends = _second_time(con, rows, core, times, f"TRY_CAST({qi(key)} AS DOUBLE)" if number else "row_number() OVER ()")
    if ends:
        k = _again(times)[0]
        which = " and ".join(["this one", *(c.name for c in written)]) if len(written) < 3 else "this one and the times of writing"
        shown = ctx.values_ok(t.name, key) and not ctx.personal(t, t.column(key)) and number
        return result(core, times, f"{which}: {'a part of ' if times.get(1) else ''}the data was probably loaded {_how_often(k)}, with new numbers",
                      [_where_again(key, ends, str) if shown else "they come again in the same order"], True)
    if written:
        count, need = filled(rest)
        times = _times(con, f"{t.every} WHERE {count} >= {need}", rest)
    if not 0 < _extra(times) <= 0.05 * t.row_count or _by_chance(ctx, t, rest, times):
        return []
    return result(rest, times, "this one: probably entered twice", ["by chance, next to no rows would be the same in all the other columns"], False)


# ------------------------------------------------------------------ what is missing

def _empty_rows(ctx: _Ctx, t: Table) -> list[dict]:
    """Rows in which nearly everything is empty that all other rows have. A column with one value for all rows (a currency, a source) says
    nothing about a row."""
    full = [c for c in t.columns if c.name != ctx.key(t) and c.kind != "empty" and c.profile and c.profile["nulls"] <= 0.05 * t.row_count and c.distinct > 1]
    if len(full) < 3 or t.row_count < 30 or not any(c.profile["nulls"] for c in full):
        return []
    need = math.ceil(0.8 * len(full))
    empty = joined([f"CAST(NOT {has_value(c)} AS INTEGER)" if c.aside else f"CAST({qi(c.name)} IS NULL AS INTEGER)" for c in full])
    n = ctx.db.con.execute(f"SELECT count(*) FROM {t.every} WHERE {empty} >= {need}").fetchall()[0][0]
    if not n:
        return []
    examples = []
    if ctx.told_by(t) and ctx.include_values:
        examples = [{"key": json_value(x)} for x, in ctx.db.con.execute(f"SELECT {ctx.key_expr(t)} FROM {t.every} WHERE {empty} >= {need} "
                                                                       f"ORDER BY {ctx.by_key(t)} LIMIT {EXAMPLES}").fetchall()]
    counted = joined([f"CASE WHEN {sql_filled(c)} THEN 0 ELSE 1 END" for c in full], "\n    + " if len(full) > 3 else " + ")
    return [_result(ctx, t, "empty_rows", "nearly empty rows", None, f"{n_of(n, 'row')} {'is' if n == 1 else 'are'} nearly empty: at least {need} of the "
                    f"{len(full)} columns that the other rows fill have no value", n, f"the rows of {t.name} are filled",
                    ["left over from an import, or entered and never finished"], f"{counted} >= {need}", examples=examples, cols=[c.name for c in full])]


def _missing_links(ctx: _Ctx, t: Table) -> list[dict]:
    """A link that all rows have but a few."""
    out = []
    for name in dict.fromkeys(l.child_column for l in ctx.links if l.accepted and not l.composite and l.child_table == t.name != l.parent_table):
        c = t.column(name)
        n, gone = c.profile["nulls"] if c.profile else 0, f"NOT {has_value(c)}" if c.aside else f"{qi(name)} IS NULL"
        if n and c.aside:
            n = ctx.db.con.execute(f"SELECT count(*) FROM {t.every} WHERE {gone}").fetchall()[0][0]
        if not n or t.row_count < 200 or n > 0.005 * t.row_count:
            continue
        keys = []
        if ctx.told_by(t) not in ([], [name]) and ctx.include_values:
            keys = [{"key": json_value(k)} for k, in ctx.db.con.execute(f"SELECT {ctx.key_expr(t)} FROM {t.every} WHERE {gone} "
                                                                       f"ORDER BY {ctx.by_key(t)} LIMIT {EXAMPLES}").fetchall()]
        out.append(_result(ctx, t, "missing", "is missing", c, f"{n_of(n, 'row')} {'has' if n == 1 else 'have'} no value, though all the other "
                           f"{t.row_count - n:,} rows do", n, f"each row of {t.name} has a {name}", [f"it is a link, filled in {percent(c.non_null / t.row_count)} "
                           f"of the rows"], sql_empty(c), examples=keys))
    return out


# ------------------------------------------------------------------ over time

def _main_date(t: Table) -> Column | None:
    """The date on which the rows were written, or something happened."""
    dates = [c for c in t.columns if c.kind in ("date", "timestamp") and not c.is_text and c.non_null >= 0.98 * t.row_count and c.distinct >= 30
             and not _words(c.name) & (PAST | PLANNED - {"start", "from"})]
    return min(dates, key=lambda c: (not _words(c.name) & DONE, c.position), default=None)


def _over_time(ctx: _Ctx, t: Table) -> list[dict]:
    d = _main_date(t)
    if d is None or t.row_count < 200:
        return []
    con, day = ctx.db.con, f"CAST({qi(d.name)} AS DATE)"
    out = _days_without_rows(ctx, t, d, day)
    cols = [c for c in t.columns if c.profile and 0.05 * t.row_count <= c.profile["nulls"] < 0.95 * t.row_count and c.kind not in ("date", "timestamp", "boolean")
            and not _words(c.name) & LATER]
    for i in range(0, len(cols), 40):
        part = cols[i:i + 40]
        ends = con.execute(f"SELECT {', '.join(f'max({day}) FILTER (WHERE {qi(c.name)} IS NOT NULL)' for c in part)} FROM {t.sql}").fetchall()[0]
        for c, end in zip(part, ends):
            q = qi(c.name)
            after, before, filled, near, near_filled, last = con.execute(
                f"SELECT count(*) FILTER (WHERE d > e), count(*) FILTER (WHERE d <= e), count(v) FILTER (WHERE d <= e), count(*) FILTER (WHERE d BETWEEN e - 30 AND e), "
                f"count(v) FILTER (WHERE d BETWEEN e - 30 AND e), max(d) FROM (SELECT {day} AS d, {q} AS v, DATE '{end.isoformat()}' AS e FROM {t.sql})").fetchall()[0]
            if after < max(50, 0.05 * t.row_count) or (last - end).days < 30 or filled < 0.95 * before or before < 50 or near_filled < 0.9 * near:
                continue
            when = sql_when(d, True)
            out.append(_result(ctx, t, "stops", "is not filled any more", c, f"empty in all {after:,} rows after {end} ({d.name}), but filled in "
                               f"{percent(filled / before)} of the rows before", after, f"{c.name} is filled at all times",
                               ["something that fills it was probably changed or broke on that day"], f"{when} > {sql_literal(end)}" if when else None,
                               cols=[c.name, d.name]))
    return out


def _days_without_rows(ctx: _Ctx, t: Table, d: Column, day: str) -> list[dict]:
    """A hole of a week or more in a table that has rows nearly every day."""
    gaps = ctx.db.con.execute(f"SELECT d, next, date_diff('day', d, next) AS n FROM (SELECT d, lead(d) OVER (ORDER BY d) AS next FROM "
                              f"(SELECT DISTINCT {day} AS d FROM {t.sql} WHERE {qi(d.name)} IS NOT NULL)) WHERE next IS NOT NULL ORDER BY n DESC, d LIMIT 2").fetchall()
    if len(gaps) < 2 or gaps[0][2] < max(7, 3 * gaps[1][2]):
        return []
    start, end, n = gaps[0]
    days, before, after = ctx.db.con.execute(f"SELECT count(DISTINCT {day}), count(*) FILTER (WHERE {day} <= DATE '{start}'), count(*) FILTER (WHERE {day} >= "
                                             f"DATE '{end}') FROM {t.sql}").fetchall()[0]
    if days < 60 or min(before, after) < max(50, 0.1 * t.row_count) or (before + after) / days * (n - 1) < 20:
        return []
    return [_result(ctx, t, "gap", "days without rows", d, f"no rows from {start:%Y-%m-%d} to {end:%Y-%m-%d} ({n - 1:,} days in between), though no other "
                    f"break is longer than {n_of(gaps[1][2] - 1, 'day')}", 0, f"{t.name} has rows for all days",
                    [f"about {(before + after) / days:,.0f} rows a day before and after", "a file or a load was probably left out"], sure=False)]


def _sheet_end(ctx: _Ctx, t: Table) -> list[dict]:
    if t.format not in ("csv", "excel") or t.sampled or t.row_count not in SHEET_ROWS:
        return []
    return [_result(ctx, t, "row_count", "ends where a sheet ends", None, f"exactly {t.row_count:,} rows, as many as a sheet of {SHEET_ROWS[t.row_count]} can hold: "
                    f"the rest was probably cut off", t.row_count, f"{t.name} holds all rows", ["save the data from the program it comes from, not from a spreadsheet"])]


def look_at_rows(ctx: _Ctx, t: Table) -> list[dict]:
    out = _sheet_end(ctx, t) + _copies(ctx, t) + _empty_rows(ctx, t) + _repeated_numbers(ctx, t)
    return out + _missing_links(ctx, t) + _over_time(ctx, t)


__all__ = ["find_copies", "look_at_rows", "repeated_keys"]
