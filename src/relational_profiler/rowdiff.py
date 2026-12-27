"""Which rows are new, gone or changed between two copies of the same tables.

Two databases are never open at once: keep() saves the tables of the older one as Parquet files in a folder that is deleted at the end of
the run, and compare_rows() compares them with the newer one while that is open. Rows are matched by the key of the table; a table without
one, or whose key was given out again, is compared as whole rows.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from .loader import WIDE, Column, Table, _parquet_kind, in_source, qi, ql
from .session import Session
from .util import json_value, n_of

COLUMNS_SHOWN, EXAMPLES, KEYS_SHOWN = 8, 3, 5
SAME_IN_PARQUET = ("VARCHAR", "BOOLEAN", "DATE", "TIMESTAMP", "TIMESTAMP WITH TIME ZONE", "TIME", "BLOB", "DOUBLE", "FLOAT", "TINYINT", "SMALLINT",
                   "INTEGER", "BIGINT", "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT")  # types that come back as they were saved
MANY, NEARLY_ALL = 20, 0.9  # a key was given out again when nearly all of this many rows are other ones now; and a column that is another one
#                             in nearly all rows says nothing about a single row


@dataclass
class Kept:
    """One table of the older data."""
    name: str
    path: str
    columns: list[Column]
    rows: int
    key: list[str]
    sampled: bool
    hidden: set[str]


def _key_of(s: Session, t: Table) -> list[str]:
    if t.name in s.composite:
        return list(s.composite[t.name].columns)
    return [k] if (k := s.chosen.get(t.name)) else []


def _with_strays(t: Table) -> tuple[str, list[Column]]:
    """The table for a FROM, and its columns. Numbers with a few values among them that are none (35 EUR) are the text of the source here: 36 EUR is a
    change, too."""
    some = {c.name: c for c in t.columns if c.strays and c.strays["what"] == "numbers" and c.aside == "VARCHAR"}
    if not some:
        return t.sql, t.columns
    listed = ", ".join(f"{in_source(c)} AS {qi(c.name)}" if c.name in some else qi(c.name) for c in t.columns)
    return f"(SELECT {listed} FROM {t.every})", [replace(c, db_type="VARCHAR", kind="text") if c.name in some else c for c in t.columns]


def keep(s: Session, folder: str | Path) -> dict[str, Kept]:
    """Save every table that was read as a whole, for compare_rows(). Of passwords and keys only a hash is kept."""
    out = {}
    for i, t in enumerate(s.db.each_table()):
        file = str(Path(folder) / f"{i}.parquet")
        if not t.sampled and t.columns:
            source, columns = _with_strays(t)
            listed = ", ".join(f"{_saved(c).format(qi(c.name))} AS {qi(c.name)}" for c in columns)
            s.db.con.execute(f"COPY (SELECT {listed} FROM {source}) TO {ql(file)} (FORMAT parquet)")
        out[t.name] = Kept(t.name, file, _with_strays(t)[1], t.row_count, _key_of(s, t), bool(t.sampled), {c for n, c in s.db.hidden if n == t.name})
    return out


HASHED = "hash(CAST({} AS VARCHAR))"


def _saved(c: Column) -> str:
    """How a column is written into the Parquet file."""
    return HASHED if _secret(c) else "{}" if _plain(c) else "CAST({} AS VARCHAR)"


def _secret(c: Column) -> bool:
    return bool(c.personal_data) and c.personal_data["kind"] == "secret"


def _plain(c: Column) -> bool:
    return c.db_type.upper() in SAME_IN_PARQUET or c.db_type.upper().startswith("DECIMAL")


# ------------------------------------------------------------------ how two columns are compared

# a number and a text, 5 and '5.0'; but '007' and 7 are not the same, and long numbers are compared digit by digit
NUMBER_IN_TEXT = ("CASE WHEN regexp_matches(trim(CAST({0} AS VARCHAR)), '^[-+]?(0[0-9]|[0-9]{{16}})') THEN trim(CAST({0} AS VARCHAR)) "
                  "ELSE coalesce(CAST(TRY_CAST(trim(CAST({0} AS VARCHAR)) AS DOUBLE) AS VARCHAR), CAST({0} AS VARCHAR)) END")
OF_TYPE = "coalesce(CAST(TRY_CAST(CAST({{0}} AS VARCHAR) AS {}) AS VARCHAR), CAST({{0}} AS VARCHAR))"


class Pair:
    """A column that both tables have: SQL for its value on each side that can be compared (old, new), and for "it has changed"."""

    def __init__(self, old: Column, new: Column):
        self.name, self.old_name = new.name, old.name
        self.a, self.b = qi(old.name), qi(new.name)
        self.near = 0.0  # numbers that differ by less than this share are the same number, written with fewer digits
        self.forms = self._forms(old, new)

    def _forms(self, old: Column, new: Column) -> tuple[str, str]:
        if _secret(old) or _secret(new):
            return "{}" if _secret(old) else HASHED, HASHED
        if old.strays and old.is_text or new.strays and new.is_text:
            return (NUMBER_IN_TEXT,) * 2
        a, b = _parquet_kind(old.db_type), _parquet_kind(new.db_type)
        both, text = {a, b}, "CAST({} AS VARCHAR)"
        types = {old.db_type.upper(), new.db_type.upper()}
        if both <= {"integer", "decimal"} and types & {"DOUBLE", "FLOAT", "REAL"} or both == {"integer", "decimal"}:
            self.near = 1e-5 if types & {"FLOAT", "REAL"} else 1e-14
        if len(types) == 1 and _plain(new):
            return "{}", "{}"
        if both == {"integer"}:
            return text, text
        if both <= {"integer", "decimal"}:
            return ("CAST({} AS DOUBLE)",) * 2
        if both <= {"date", "timestamp"}:
            return ("CAST({} AS TIMESTAMP)",) * 2
        if both <= {"boolean", "integer", "decimal"}:  # true and 1
            return tuple("CAST(CAST({} AS INTEGER) AS DOUBLE)" if x == "boolean" else "CAST({} AS DOUBLE)" for x in (a, b))
        if "text" in both and both & {"integer", "decimal"}:
            return (NUMBER_IN_TEXT,) * 2
        if "text" in both and both & {"date", "timestamp", "boolean"}:
            return (OF_TYPE.format("BOOLEAN" if "boolean" in both else "TIMESTAMP"),) * 2
        return text, text

    def old(self, ref: str = "") -> str:
        return self.forms[0].format(ref + self.a)

    def new(self, ref: str = "") -> str:
        return self.forms[1].format(ref + self.b)

    def summed(self, side: str) -> str:
        """For a comparison of whole rows: a number without the digits that writing it down may lose."""
        x = getattr(self, side)()
        return f"printf('%.{5 if self.near > 1e-9 else 13}g', CAST({x} AS DOUBLE))" if self.near else x

    def changed(self) -> str:
        x, y = self.old("o."), self.new("n.")
        near = f" AND NOT coalesce(abs({x} - {y}) <= {self.near!r} * greatest(abs({x}), abs({y})), FALSE)" if self.near else ""
        return f"({x} IS DISTINCT FROM {y}{near})"


def _pairs(old: Kept, columns: list[Column]) -> list[Pair]:
    """The columns that both have, also when the capitals of a name differ."""
    there = {c.name: c for c in old.columns}
    loose = {c.name.lower(): c for c in old.columns}
    now = [c.name.lower() for c in columns]
    found = ((there.get(c.name) or (loose.get(c.name.lower()) if now.count(c.name.lower()) == 1 else None), c) for c in columns)
    return [Pair(a, c) for a, c in found if a is not None]


# ------------------------------------------------------------------ one table

def compare_rows(s: Session, kept: dict[str, Kept], names: dict[str, str] | None = None) -> list[dict]:
    """For every table that both have: how many rows are new, gone, changed and the same, and which columns changed. names: the name of a
    table here -> its name in the older data, where they differ."""
    return [_table(s, t, kept[old]) for t in s.db.each_table() if (old := (names or {}).get(t.name, t.name)) in kept]


def _table(s: Session, t: Table, old: Kept) -> dict:
    out = {"table": t.name, "key": None, "before": old.rows, "now": t.row_count, "added": None, "removed": None, "changed": None, "same": None, "columns": [],
           "added_keys": [], "removed_keys": [], "note": None}
    if old.sampled or t.sampled:
        return {**out, "note": "only a part of the rows was read, so they were not compared"}
    here, columns = _with_strays(t)
    pairs = _pairs(old, columns)
    if not pairs:
        return {**out, "note": "the two have no column in common, so the rows were not compared"}
    con, source = s.db.con, f"read_parquet({ql(old.path)})"
    try:
        for names in (_key_of(s, t), old.key):
            key = [p for n in names for p in pairs if n in (p.name, p.old_name)]
            if key and len(key) == len(names) and _is_key(con, source, key, "old") and _is_key(con, here, key, "new"):
                found = _by_key(s, t, here, old, source, pairs, key)
                common = found["changed"] + found["same"]
                if common >= MANY and found["changed"] >= NEARLY_ALL * common and len(pairs) > len(key):
                    rest = _whole_rows(con, here, source, [p for p in pairs if p not in key])
                    if rest["same"] >= 0.5 * common:
                        listed = ", ".join(p.name for p in key)
                        return {**out, **rest, "note": f"nearly every row has another {listed} now, so the rows were compared without it"}
                return {**out, **found, "key": [p.name for p in key]}
        return {**out, **_whole_rows(con, here, source, pairs), "note": "no key tells the rows apart, so they were compared as a whole"}
    finally:
        for name in ("rp_was", "rp_is", "rp_changed"):
            con.execute(f"DROP TABLE IF EXISTS {name}")


def _is_key(con, source: str, key: list[Pair], side: str) -> bool:
    cols = [getattr(p, side)() for p in key]
    filled = " AND ".join(f"{c} IS NOT NULL" for c in cols)
    each = cols[0] if len(cols) == 1 else f"({', '.join(cols)})"
    n, full, different = con.execute(f"SELECT count(*), count(*) FILTER (WHERE {filled}), count(DISTINCT {each}) FROM {source}").fetchall()[0]
    return n == full == different


def _whole_rows(con, here: str, source: str, pairs: list[Pair]) -> dict:
    def tally(side: str, frm: str) -> str:
        return f"(SELECT hash({', '.join(p.summed(side) for p in pairs)}) AS h, count(*) AS n FROM {frm} GROUP BY 1)"

    added, removed, same = con.execute(
        "SELECT coalesce(sum(greatest(coalesce(n.n, 0) - coalesce(o.n, 0), 0)), 0), coalesce(sum(greatest(coalesce(o.n, 0) - coalesce(n.n, 0), 0)), 0), "
        f"coalesce(sum(least(coalesce(o.n, 0), coalesce(n.n, 0))), 0) FROM {tally('old', source)} o FULL JOIN {tally('new', here)} n USING (h)").fetchall()[0]
    return {"added": int(added), "removed": int(removed), "changed": 0, "same": int(same)}


def _by_key(s: Session, t: Table, here: str, old: Kept, source: str, pairs: list[Pair], key: list[Pair]) -> dict:
    con, k = s.db.con, [f"k{i}" for i in range(len(key))]
    for name, side, frm in (("rp_was", "old", source), ("rp_is", "new", here)):
        listed = ", ".join(f"{getattr(p, side)()} AS {x}" for p, x in zip(key, k))
        con.execute(f"CREATE OR REPLACE TEMP TABLE {name} AS SELECT {listed}, hash({', '.join(getattr(p, side)() for p in pairs)}) AS h FROM {frm}")
    using = f"USING ({', '.join(k)})"
    added, removed = (con.execute(f"SELECT count(*) FROM {a} ANTI JOIN {b} {using}").fetchall()[0][0] for a, b in (("rp_is", "rp_was"), ("rp_was", "rp_is")))
    con.execute(f"CREATE OR REPLACE TEMP TABLE rp_changed AS SELECT {', '.join(k)} FROM rp_was JOIN rp_is {using} WHERE rp_was.h <> rp_is.h")
    hidden = {c for n, c in s.db.hidden if n == t.name} | {p.name for p in pairs if p.old_name in old.hidden}
    show_key = s.include_values and not {p.name for p in key} & hidden

    # the rows whose sum differs are looked at column by column; a number that differs in the last digit only has not changed
    on_old, on_new = (" AND ".join(f"{getattr(p, side)(ref)} = x.{c}" for p, c in zip(key, k)) for side, ref in (("old", "o."), ("new", "n.")))
    joined = f"FROM rp_changed x JOIN {source} o ON {on_old} JOIN {here} n ON {on_new}"
    others, counts = [p for p in pairs if p not in key], []
    for i in range(0, len(others), WIDE):
        part = others[i:i + WIDE]
        counts += con.execute(f"SELECT {', '.join(f'count(*) FILTER (WHERE {p.changed()})' for p in part)} {joined}").fetchall()[0]
    moved = sorted(((n, i, p) for i, (n, p) in enumerate(zip(counts, others)) if n), key=lambda x: (-x[0], x[1]))
    common = t.row_count - added
    everywhere = [(p, n) for n, _, p in moved if common >= MANY and n >= NEARLY_ALL * common]
    rest = [p for _, _, p in moved if p not in [x for x, _ in everywhere]]
    changed, apart = con.execute("SELECT " + ", ".join(f"count(*) FILTER (WHERE {' OR '.join(p.changed() for p in some) or 'FALSE'})" for some in (
        [p for _, _, p in moved], rest)) + f" {joined}").fetchall()[0] if moved else (0, 0)
    by, columns = ", ".join(f"x.{c}" for c in k), []
    for i, (n, _, p) in enumerate(moved):
        examples = []
        if i < COLUMNS_SHOWN and show_key and p.name not in hidden:
            examples = [{"key": _said(row[:len(k)]), "before": json_value(row[-2]), "now": json_value(row[-1])} for row in con.execute(
                f"SELECT {by}, o.{p.a}, n.{p.b} {joined} WHERE {p.changed()} ORDER BY {by} LIMIT {EXAMPLES}").fetchall()]
        columns.append({"column": p.name, "rows": n, "examples": examples})

    def some(a: str, b: str) -> list[str]:
        found = con.execute(f"SELECT {', '.join(k)} FROM {a} ANTI JOIN {b} {using} ORDER BY {', '.join(k)} LIMIT {KEYS_SHOWN}").fetchall() if show_key else []
        return [_said(r) for r in found]

    return {"added": added, "removed": removed, "changed": changed, "same": common - changed, "columns": columns,
            "added_keys": some("rp_is", "rp_was") if added else [], "removed_keys": some("rp_was", "rp_is") if removed else [],
            "note": _without(everywhere, common, apart) if everywhere and len(everywhere) < len(others) else None}


def _without(everywhere: list[tuple[Pair, int]], rows: int, apart: int) -> str:
    """The time of the export is another one in every row, and would hide the three rows in which something else has changed, too."""
    names, one = [p.name for p, _ in everywhere], len(everywhere) == 1
    listed = " and ".join(filter(None, (", ".join(names[:-1]), names[-1]))) if len(names) < 5 else f"{', '.join(names[:3])} and {len(names) - 3} more columns"
    return (f"{'every' if all(n == rows for _, n in everywhere) else 'nearly every'} row has another {listed}; without {'it' if one else 'them'}, "
            + (f"{n_of(apart, 'row')} changed and {rows - apart:,} are the same" if apart else "nothing changed"))


def _said(key) -> str:
    return ", ".join(str(json_value(v)) for v in key)


# ------------------------------------------------------------------ what it says

def the_same(r: dict) -> bool:
    return r["added"] == r["removed"] == r["changed"] == 0


def in_words(r: dict) -> str:
    """One line about one table: `customers: 12 new, 3 gone, 40 changed (city 25, phone 15), 345 the same`."""
    if r["added"] is None:
        return f"{r['table']}: {r['note']}"
    if the_same(r):
        return f"{r['table']}: {'all ' if r['same'] > 1 else ''}{n_of(r['same'], 'row')} the same" if r["same"] else f"{r['table']}: no rows"
    which = ", ".join(f"{c['column']} {c['rows']:,}" for c in r["columns"][:5]) + (", ..." if len(r["columns"]) > 5 else "")
    return (f"{r['table']}: {r['added']:,} new, {r['removed']:,} gone, " + (f"{r['changed']:,} changed{f' ({which})' if which else ''}, " if r["key"] else "")
            + f"{r['same']:,} the same")


__all__ = ["Kept", "compare_rows", "in_words", "keep", "the_same"]
