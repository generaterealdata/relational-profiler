"""Tables that are parts or versions of one table: a file for each month, the customers of last year and of this year, a sheet for each region.

They have the same columns, so each of them looks like the parent of all the others. None is: order 17 of January has nothing to do with
order 17 of February when the numbers begin again each month, and a customer who is missing in this year's list has simply left. So

- their own keys are not linked to each other (same_again);
- a column that fits several of them belongs to the one that is called like its own table (own_part_first): the order lines of March to the
  orders of March;
- a value that is only in another part is not broken, as long as the key means the same there (found_elsewhere): a payment in February for
  an order of January. The report says it in a note.

Nothing here applies to a link that the database declares, and to one that the links file names only the last point does.
"""

from __future__ import annotations

import re

from .loader import Column, Database, Table, as_text, qi
from .names import MONTH_NAMES, NEWER_WORDS, OLDER_WORDS, in_common, names_key, normalize, plain, singular
from .util import n_of, percent

ALIKE = 0.8  # the share of all columns that two tables have in common
ALIKE_NAMED = 0.5  # ...and when their names are the same but for a date or a word like "old": a column may have been added
SAME_ROWS = 0.5  # of the rows with the same key have the same name (or date, or total): they are the same thing...
SAME_LIST = 0.8  # ...and with so many of all their values the same, two tables are two versions of one list
COMPARED, FEW_VALUES = 10, 5  # columns, and the different values that one must have to say something about a row
IN_TWO = 0.01  # of the keys may be in more than one part: a late order that is in two months


def _shared(a: Table, b: Table) -> float:
    both = len(a.column_names & b.column_names)
    return both / len(a.column_names | b.column_names) if both >= 2 else 0.0


def one_name(a: Table, b: Table) -> bool:
    """Called the same but for a number, a month or a word like "old", with the same columns: orders_2025_01 and orders_2025_02."""
    return plain(a.name) == plain(b.name) and _shared(a, b) >= ALIKE_NAMED


def same_again(a: Table, b: Table, key: str) -> bool:
    """Two parts or versions of one table, or two tables of the same make (customer_contacts and supplier_contacts): neither refers to the
    other. Not so when the names say that the rows of one are a choice from the other: vip_customers and customers, or managers and
    employees with the key employee_id."""
    if a.name == b.name:
        return False
    if one_name(a, b):
        return True
    x, y = set(plain(a.name)), set(plain(b.name))
    if not x - y or not y - x or _shared(a, b) < ALIKE:
        return False
    return names_key(a.name, key) == names_key(b.name, key)


def _tokens(name: str) -> list[str]:
    return [w[:3] if w in MONTH_NAMES else singular(w) for w in re.findall("[^0-9_]+|[0-9]+", normalize(name))]


def likeness(a: str, b: str) -> tuple[bool, int]:
    """How much two table names have in common, the numbers in them first: order_lines_2025_03 and orders_2025_03."""
    x, y = _tokens(a), _tokens(b)
    when = "".join(w for w in x if w.isdigit())
    return bool(when) and when == "".join(w for w in y if w.isdigit()), len(set(x) & set(y))


def _age(name: str) -> tuple:
    """To put versions in order: customers_old, customers_2023, customers_2024, customers, customers_new."""
    words = re.findall("[^0-9_]+|[0-9]+", normalize(name))
    months = [i // 3 + 1 for w in words if w in MONTH_NAMES and (i := "janfebmaraprmayjunjulaugsepoctnovdec".find(w[:3])) >= 0]
    numbers = [int(w) for w in words if w.isdigit()] + months
    return -1 if OLDER_WORDS & set(words) else 2 if NEWER_WORDS & set(words) else 0 if numbers else 1, numbers


def own_part_first(tables: dict[str, Table], items: list, good) -> dict[tuple, int]:
    """items: the keys that one column could refer to, as ((child table, child column, parent table, parent column), what is known), the
    best first. Where several are the same key in parts of one table, puts the part that is called like the child table first, if it is
    good enough for a link; the names say nothing (orders beside customers_2024 and customers_2025), then the one with the most of the
    values, and of two versions with all of them the newer one. Returns the number of the group for each key that has such parts. Tables
    of the same make (order_items and invoice_items) are such a group only as far as the name of the child table tells them apart."""
    groups: list[list[int]] = []
    for i, (key, _) in enumerate(items):
        for g in groups:
            other = items[g[0]][0]
            if normalize(other[3]) == normalize(key[3]) and same_again(tables[other[2]], tables[key[2]], key[3]):
                g.append(i)
                break
        else:
            groups.append([i])
    out = {}
    for number, g in enumerate(groups):
        if len(g) > 1:
            newest = sorted((items[i] for i in g), key=lambda it: _age(it[0][2]), reverse=True)
            best = sorted(newest, key=lambda it: (not good(it[1]), [-int(x) for x in likeness(it[0][0], it[0][2])], -it[1]["score"], -it[1]["overlap"]))
            first = best[0][0]
            for i, it in zip(g, best):
                items[i], (child, _, parent, _) = it, it[0]
                if it[0] is first or one_name(tables[first[2]], tables[parent]) or likeness(child, first[2]) > likeness(child, parent):
                    out[it[0]] = number
    return out


def nearest(child: str, parents: list[str]) -> str:
    return max(parents, key=lambda p: likeness(child, p))


def said_of(names: list[str], more: int = 2) -> str:
    """orders_2025-01, orders_2025-02 and 4 more"""
    names = list(names)
    if len(names) <= more + 1:
        return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))
    return f"{', '.join(names[:more])} and {len(names) - more} more"


# ------------------------------------------------------------------ a value that is in another part

def other_parts(db: Database, link) -> list[tuple[Table, list[Column]]]:
    """The other parts and versions of the parent table of a link, with their key, the nearest first. None for a link that the database
    declares: there the parent is the one table that it names."""
    t, out = db.table(link.parent_table), []
    key = [normalize(c) for c in link.parent_columns or [link.parent_column]]
    for other in () if link.declared else db.tables:
        if other.name not in (t.name, link.child_table) and other.row_count and one_name(t, other):
            by_name = {normalize(c.name): c for c in other.columns}
            if all(k in by_name for k in key):
                out.append((other, [by_name[k] for k in key]))
    place = {name: i for i, name in enumerate(sorted([t.name, *(o.name for o, _ in out)], key=_age))}
    return sorted(out, key=lambda x: abs(place[x[0].name] - place[t.name]))


def found_elsewhere(db: Database, link, others: list, missing: list[str], value: str, both) -> set[str]:
    """Which of these values of the child column, that are not in the parent table, are in its other parts, as long as a key means the same
    there; link.other_parts then says in which. value: such a value, over the child table t; both(columns): the value and the key of another
    part p as they are compared, or None when the source cannot compare the two."""
    from .filesource import fill

    out, t = set(), db.table(link.parent_table)
    key, child = [t.column(c) for c in link.parent_columns or [link.parent_column]], db.table(link.child_table)
    try:
        for other, columns in others:
            left, names = [v for v in missing if v not in out], [c.name for c in columns]
            if not left:
                break
            if (pair := both(columns)) is None:
                continue
            if other.sampled is not None:
                there = _in_whole_part(db, other, names, left)
            else:
                fill(db.con, "__rp_look", left)
                there = {r[0] for r in db.con.execute(
                    f"SELECT DISTINCT {value} FROM {child.sql} t WHERE {value} IN (SELECT v FROM __rp_look) AND {pair[0]} IN "
                    f"(SELECT {pair[1]} FROM {other.sql} p WHERE {' AND '.join(f'p.{qi(n)} IS NOT NULL' for n in names)})").fetchall()}
            if there:
                if not _same_things(db, t, key, other, columns):
                    return out  # the numbers begin again in each part, so finding one says nothing
                link.other_parts.append((other.name, names))
                out |= there
    finally:
        db.con.execute("DROP TABLE IF EXISTS __rp_look")
    return out


def _in_whole_part(db: Database, t: Table, names: list[str], values: list[str]) -> set[str]:
    """Only a sample of this part was read: look in the whole of it."""
    from .composite import SEP
    from .dbsource import LookupFailed

    try:
        if db.remote is None or not db.remote.has_index_on(t.name, names):
            return set()
        if len(names) == 1:
            return db.remote.lookup(t.name, names[0], values)
        return {SEP.join(x) for x in db.remote.lookup_tuples(t.name, names, [v.split(SEP) for v in values])}
    except LookupFailed:
        return set()


def _same_things(db: Database, a: Table, xs: list[Column], b: Table, ys: list[Column]) -> bool:
    """Customer 17 of last year is customer 17 of this year, and a day is the same day; or no number is in both parts. When the numbers begin
    again in each part, the rows with the same number have nothing else in common."""
    if len(xs) == 1 and xs[0].kind in ("date", "timestamp"):
        return True
    known, codes = (*sorted((a.name, b.name)), *(x.name for x in xs)), any(x.kind == "text" for x in (*xs, *ys))
    if known not in db.same_things:
        both, best, _ = _same_values(db.con, a, xs, b, ys)
        if not both:
            same = codes or a.sampled is None and b.sampled is None or any(_apart(db.con, a, x, b, y) for x, y in zip(xs, ys))
        else:
            same = codes if best is None else best >= SAME_ROWS
        db.same_things[known] = same
    return db.same_things[known]


def _apart(con, a: Table, x: Column, b: Table, y: Column) -> bool:
    """The numbers of one part begin after those of the other, also in the rows that were not read."""
    (low, high), (first, last) = (con.execute(f"SELECT min(v), max(v) FROM (SELECT TRY_CAST(CAST({qi(c.name)} AS VARCHAR) AS DOUBLE) AS v FROM {t.sql})").fetchall()[0]
                                  for t, c in ((a, x), (b, y)))
    return None not in (low, first) and (high < first or last < low)


def _same_values(con, a: Table, xs: list[Column], b: Table, ys: list[Column]) -> tuple[int, float | None, float]:
    """How many rows of the two have the same key, and how many of them have the same values, too: in the column that says the most about a
    row (a name, a date: one with many different values; None when there is nothing to compare), and in all columns taken together."""
    pairs = [(c, d) for c in a.columns if c.name not in {x.name for x in xs} and c.distinct >= FEW_VALUES
             for d in b.columns if normalize(d.name) == normalize(c.name) and d.distinct >= FEW_VALUES][:COMPARED]
    same = [f"CAST(a.{qi(c.name)} AS VARCHAR) IS NOT DISTINCT FROM CAST(b.{qi(d.name)} AS VARCHAR)" for c, d in pairs]
    counts = "".join(f", count(*) FILTER (WHERE {s}), count(DISTINCT a.{qi(c.name)}) FILTER (WHERE {s})" for s, (c, _) in zip(same, pairs))
    both, *n = con.execute(f"SELECT count(*){counts} FROM {a.sql} a JOIN {b.sql} b ON "
                           + " AND ".join(f"{as_text(x, y)('a.')} = {as_text(y, x)('b.')}" for x, y in zip(xs, ys))).fetchall()[0]
    if not both or not pairs:
        return both, None, 0.0
    equal, different = n[::2], n[1::2]
    return both, max((e / both for e, d in zip(equal, different) if d >= max(FEW_VALUES, 0.1 * e)), default=0.0), sum(equal) / both / len(pairs)


# ------------------------------------------------------------------ what the report says about them

def rows_elsewhere(links: list) -> list[dict]:
    """A note on the rows whose value is in another part of the parent table: one for all the parts of a child table."""
    groups: dict[tuple, list] = {}
    for l in links:
        if l.accepted and l.health and l.health["orphans"].get("in_other_parts"):
            groups.setdefault((plain(l.child_table), normalize(l.child_column), plain(l.parent_table)), []).append(l)
    out = []
    for g in groups.values():
        first, found = g[0], [l.health["orphans"]["in_other_parts"] for l in g]
        rows, tables = sum(x["rows"] for x in found), list(dict.fromkeys(t for x in found for t in x["tables"]))
        said = f"{n_of(rows, 'row')} {'has' if rows == 1 else 'have'} no match in"
        if len(g) == 1:
            said = (f"{first.child_table}.{first.child_column}: {said} {first.parent_table}, but in {said_of(tables)}, which "
                    f"{'look like other parts or versions' if len(tables) > 1 else 'looks like another part or version'} of it")
        else:
            said = (f"{first.child_table}.{first.child_column} and the same column of {n_of(len(g) - 1, 'more table')}: {said} the table that they are "
                    f"linked to, but in another part or version of it ({said_of(tables)})")
        out.append({"severity": "note", "kind": "other_part", "table": first.child_table, "rows": rows, "message": said, **({"link": first.id} if len(g) == 1 else {})})
    return out


def _typed(file: str) -> str:
    return f'"{file}"' if re.search(r"[^\w./-]", file) else file


def notes(db: Database, chosen: dict[str, str | None]) -> list[dict]:
    """Files that are parts of one table can be read as one, and two versions of a table can be compared: a note for each group of files."""
    if db.kind != "folder":
        return []
    groups: list[list[tuple[Table, Column]]] = []
    for t in db.tables:
        if t.format not in ("csv", "parquet") or not t.row_count or t.sampled or not chosen.get(t.name) or t.source.endswith(")"):
            continue
        key = t.column(chosen[t.name])
        for g in groups:
            if normalize(g[0][1].name) == normalize(key.name) and one_name(g[0][0], t):
                g.append((t, key))
                break
        else:
            groups.append([(t, key)])
    out = []
    for g in groups:
        if len(g) < 2:
            continue
        rows = " UNION ALL ".join(f"SELECT CAST({qi(c.name)} AS VARCHAR) AS v FROM {t.sql} WHERE {qi(c.name)} IS NOT NULL" for t, c in g)
        different, several = db.con.execute(f"SELECT count(*), count(*) FILTER (WHERE n > 1) FROM (SELECT count(*) AS n FROM ({rows}) GROUP BY v)").fetchall()[0]
        g.sort(key=lambda x: _age(x[0].name))
        names, key, folder = said_of([t.name for t, _ in g]), g[0][1].name, in_common([t.name for t, _ in g])
        if several <= IN_TWO * different:
            said = (f"{names} look like the parts of one table: they have the same columns, and {'no' if not several else f'only {several:,}'} {key} is in two of them. "
                    f"To have them checked as one, put the files into a folder of their own{f' ({folder}/)' if folder else ''}")
        elif several >= SAME_ROWS * different and all(_same_values(db.con, a, [x], b, [y])[2] >= SAME_LIST for (a, x), (b, y) in zip(g, g[1:])):
            said = (f"{names} look like versions of one table: {percent(several / different)} of the {n_of(different, key + ' value')} are in more than one of them. "
                    f"relational-profiler compare {_typed(g[-2][0].source)} {_typed(g[-1][0].source)} shows what changed")
        else:
            continue
        out.append({"severity": "note", "kind": "parts", "table": g[0][0].name, "message": said})
    return out


__all__ = ["found_elsewhere", "likeness", "nearest", "notes", "one_name", "other_parts", "own_part_first", "rows_elsewhere",
           "said_of", "same_again"]
