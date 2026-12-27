"""Numbers that a source with types stores as text, above all SQLite files that were filled from text files.

SQLite stores any value in any column. When the rows come from a CSV file, an empty field is the text '' there and not NULL, also in a column that
is declared INTEGER; and an import declares every column as text, as ANY or not at all, so that numbers can be text as well. Such columns are read like
those of the text file itself (messy.py): '' and words for empty are no value, and what holds nothing but numbers is a column of numbers.

SQL sees what is stored: '' is larger than every number, and '9' is larger than '10'. So the queries that are shown begin with a WITH that reads these
tables in the same way (`converted`), and give exactly the rows that were counted. The same is done for the text columns of DataFrames, Parquet files, DuckDB
files and SQL dumps that messy.read_text_numbers has read as numbers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .conditions import asks_for_empty
from .loader import Column, Table, affinity_hint, qi, ql
from .sqltext import _NAMED, engine, sql_as_number, sql_literal, sql_name, sql_own_name, sql_table

NUMBER_TYPE = re.compile(r"INT|REAL|FLOA|DOUB|NUM|DEC")
SIGNS = " $\u20ac\u00a3"  # what can stand before a number, besides the separators
LINE = 110  # characters


@dataclass
class Stored:
    """What the SQL has to do to read a column like the report."""
    empties: tuple[str, ...] = ()  # the texts in it that are no value
    leave_out: tuple[str, ...] = ()  # the signs in its numbers: 1,234.50
    comma: bool = False  # 12,5
    whole: bool = False  # a key made of whole numbers, none of them with a zero in front
    text: bool = False  # its numbers are stored as text
    hide: bool = False  # its values are not to be shown, in the SQL neither


def like_a_text_file(info: list, references: bool) -> bool:
    """Nothing is declared for a table but text columns, as an import does it: no key, no reference, no default, nothing that must be filled.
    info: the rows of PRAGMA table_info."""
    return bool(info) and not references and all(
        (affinity_hint(kind) == "text" or (kind or "").upper() in ("", "ANY")) and not (filled or key) and default is None for _, _, kind, filled, default, key in info)


def free_columns(declared: dict[str, str], imported: bool, linked: set[str]) -> dict[str, bool]:
    """The columns in which '' can stand for nothing -> whether they are declared as numbers. A TEXT column of a designed table is not among them, and
    neither is one that the database compares itself (linked)."""
    return {n: bool(NUMBER_TYPE.search(d.upper())) for n, d in declared.items() if (imported or affinity_hint(d) is None) and n.lower() not in linked}


def keep_reading(con, from_sql: str, cols: list[Column], ways: dict[str, str | None]) -> None:
    """Remember what was read as empty in these columns, and which signs their numbers have. ways: how the numbers are written (messy.read_as)."""
    if not cols:
        return
    parts = []
    for c in cols:
        q, strays = qi(c.name), f" AND trim({qi(c.name)}) NOT IN ({', '.join(ql(v) for v, _ in c.strays['values'])})" if c.strays else ""
        parts.append(f"list(DISTINCT {q}) FILTER (WHERE {q} IS NOT NULL AND ({c.read_expr or q}) IS NULL{strays})")
        parts.append("[" + ", ".join(f"bool_or(contains(trim({q}), {ql(x)}))" for x in SIGNS) + "]" if ways.get(c.name) else "NULL")
    row = con.execute(f"SELECT {', '.join(parts)} FROM {from_sql}").fetchall()[0]
    for c, empties, signs in zip(cols, row[::2], row[1::2]):
        c.stored = c.stored or Stored()
        c.stored.empties = tuple(sorted(empties or ()))
        if way := ways.get(c.name):
            c.stored.leave_out = (("," if way == "us" else "."), *(x for x, there in zip(SIGNS, signs) if there))
            c.stored.comma = way == "eu"


def look_at_numbers(src, t: Table, name: str) -> None:
    """Whether the numbers of a column are stored as text. src: the SQLite file. A column that is declared as numbers makes numbers of them, one that is
    declared as text makes text of all, and one without a type keeps what it is given."""
    for c in t.columns:
        kind = (c.declared_type or "").upper()
        if c.stored is None or c.kind not in ("integer", "decimal"):
            continue
        if kind in ("", "ANY"):
            q, but = qi(c.name), ", ".join(ql(x) for x in [*c.stored.empties, *(v for v, _ in (c.strays or {}).get("values", ()))])
            c.stored.text = src.execute(f"SELECT 1 FROM {qi(name)} WHERE typeof({q}) = 'text'{f' AND {q} NOT IN ({but}) AND trim({q}) NOT IN ({but})' if but else ''} "
                                        f"LIMIT 1").fetchone() is not None
        else:
            c.stored.text = affinity_hint(kind) == "text"
        if c.stored.text and not c.is_text and not any("read as numbers" in x for x in c.notes):
            c.notes.append("stored as text; read as numbers")


def _expression(c: Column, blank: bool = False) -> str | None:
    """The column as it was read, in SQL; None: as it is stored. blank: with the texts that were read as empty, for a condition that asks for them."""
    s, name = c.stored, sql_name(c.name)
    if s is None:
        return None
    if engine() != "sqlite":
        return _as_a_number(c)
    x, kept, odd = name, sorted({x.strip(" ") for x in s.empties}) if blank else [], []
    if c.kind == "boolean":  # true and false are 1 and 0 there
        x = f"CASE LOWER(TRIM({name})) WHEN 'true' THEN 1 WHEN 'false' THEN 0 END"
    elif s.empties and not blank:
        x = f"NULLIF({name}, '')" if s.empties == ("",) else f"CASE WHEN {name} NOT IN ({', '.join(map(sql_literal, s.empties))}) THEN {name} END"
    if s.text and c.kind in ("integer", "decimal") and (s.whole or not c.is_text):
        x = f"CAST({_bare(c, x)} AS {'INTEGER' if c.kind == 'integer' else 'REAL'})"
        odd = [v for v, _ in c.strays["values"]] if c.strays else []
        kept += odd if not _hides(c) else []
    if (kept or odd) and x != name:
        as_it_is = [f"TRIM({name}) IN ({', '.join(map(sql_literal, kept))})"] if kept else []
        as_it_is += [stray_text(c, name)] if odd and _hides(c) else []
        x = f"CASE WHEN {' OR '.join(as_it_is)} THEN {name} ELSE {x} END"
    return None if x == name else x


_NO_NUMBER = "[^0-9.eE+-]"  # a character that no number has


def _hides(c: Column) -> bool:
    return bool(c.stored and c.stored.hide and c.strays)


def _bare(c: Column, x: str) -> str:
    """The SQL for the text of a number without the signs that are left out."""
    for sign in c.stored.leave_out:
        x = f"REPLACE({x}, {sql_literal(sign)}, '')"
    return f"REPLACE({x}, ',', '.')" if c.stored.comma else x


def _plain(c: Column, v: str) -> str:
    for sign in c.stored.leave_out:
        v = v.replace(sign, "")
    return v.replace(",", ".") if c.stored.comma else v


def cannot_be_said(c: Column) -> bool:
    """Values that are not to be shown cannot be listed in a query. Then it asks for characters that no number has, where the engine can do that and all of
    these values have one."""
    return _hides(c) and (engine() in _NAMED and engine() != "sqlite" or not all(re.search(_NO_NUMBER, _plain(c, v)) for v, _ in c.strays["values"]))


def stray_text(c: Column, name: str) -> str:
    """The condition "this text is one of those that are no numbers", for a column that was read as numbers."""
    if not _hides(c):
        return f"TRIM({name}) IN ({', '.join(sql_literal(v) for v, _ in c.strays['values'])})"
    x, blanks = f"TRIM({_bare(c, name)})", sorted({v.strip(" ") for v in c.stored.empties if re.search(_NO_NUMBER, _plain(c, v.strip(" ")))})
    odd = f"{x} GLOB {sql_literal(f'*{_NO_NUMBER}*')}" if engine() == "sqlite" else f"regexp_matches({x}, {sql_literal(_NO_NUMBER)})"
    return f"{odd} AND TRIM({name}) NOT IN ({', '.join(map(sql_literal, blanks))})" if blanks else odd


_READ_ANYWAY = re.compile(r"[+-]?(inf(inity)?|nan)|(?=.*[0-9])[0-9a-fox_.+-]*", re.I)  # what DuckDB takes for a number, and the report does not: 1_000


def _as_a_number(c: Column) -> str:
    """A text column that was read as numbers, for all engines but SQLite: what is no number gives NULL."""
    s, x = c.stored, sql_name(c.name)
    others, out = sorted({v.strip(" ") for v in s.empties} | {v for v, _ in (c.strays or {}).get("values", ())}), _bare(c, x)
    if _hides(c):
        return f"CASE WHEN NOT regexp_matches(TRIM({out}), {sql_literal(_NO_NUMBER)}) THEN TRY_CAST({out} AS {c.db_type}) END"
    if engine() in _NAMED:
        out, others = sql_as_number(out, c.kind == "integer"), [v for v in others if v or engine() != "oracle"]
    else:
        out, others = f"TRY_CAST({out} AS {c.db_type})", [v for v in others if _READ_ANYWAY.fullmatch(_plain(c, v))]
    return f"CASE WHEN TRIM({x}) NOT IN ({', '.join(map(sql_literal, others))}) THEN {out} END" if others else out


_REPEATED = re.compile(r"\bGROUP BY [^()]+\bHAVING COUNT\(\*\) > 1")  # which rows are there more than once?


def _to_compare(c: Column) -> str:
    """For a query that looks for rows that are the same: 12 kg and 13 kg are not, though neither is a number."""
    x = sql_name(c.name)
    return "" if engine() in _NAMED else f"CASE WHEN {stray_text(c, x)} THEN {x} ELSE CAST({_as_a_number(c)} AS VARCHAR) END"


def _only_text(c: Column, sql: str) -> str | None:
    """For a query that asks for some texts of the column, or whether there is a value, and never for its numbers: the column with nothing for the texts
    that were read as empty ("" when it can stay as it is). None for all other queries."""
    name, ask = _said(c) + '"?', rf"(?:\w+\.)?\"?{_said(c)}\"?"
    texts, empty = (len(re.findall(x, sql, re.I)) for x in (rf"TRIM\({ask}\) IN \(", rf"{ask} IS (?:NOT )?NULL"))
    if texts + empty < len(re.findall(name, sql, re.I)):
        return None
    blanks = sorted({v.strip(" ") for v in c.stored.empties if v.strip(" ") or engine() != "oracle"})
    x = sql_name(c.name)
    return f"CASE WHEN TRIM({x}) NOT IN ({', '.join(map(sql_literal, blanks))}) THEN {x} END" if empty and blanks else ""


def _said(c: Column) -> str:
    """The pattern that finds the column in a query."""
    name = c.name.replace('"', '""')
    return rf"(?<![\w$]){re.escape(name)}(?![\w$])"


def _asks_for_blank(c: Column, sql: str) -> bool:
    return bool(c.stored and c.stored.empties) and any(asks_for_empty(c, sql[m.end():]) for m in re.finditer(_said(c) + "\"?", sql, re.I))


def itself(table: str) -> str:
    """The table for a FROM (alias c) that asks for its texts, also when WITH reads it under the same name."""
    name = sql_table(table)
    return f"{name if '.' in name else f'main.{name}'} AS c"


def converted(sql: str, tables: list[Table]) -> str | None:
    """The query with these tables read like the report did, where they are in it. None when it would have to show what is hidden."""
    read = []
    for t in tables:
        name = sql_table(t.name)
        place = rf"\b((?:FROM|JOIN)\s+){re.escape(name)}(?![\w$]| AS c\b)"
        if not re.search(place, sql, re.I):
            continue
        if any(cannot_be_said(c) and re.search(_said(c), sql, re.I) for c in t.columns):
            return None
        if engine() != "sqlite":
            said = [(c, _only_text(c, sql)) for c in t.columns if c.stored and re.search(_said(c), sql, re.I)]
            again = _REPEATED.search(sql)
            some = {c.name: x for c, text in said if (x := (_to_compare(c) if again and c.strays else _expression(c)) if text is None else text)}
            if some:
                own = sql_own_name(t.name)  # without the schema, which a name in WITH cannot have
                sql = re.sub(place, lambda m: m[1] + own, sql, flags=re.I) if own != name else sql
                read.append(f"{own} AS (\n  SELECT {_columns(t, some)}\n  FROM {name}\n)")
            continue
        lines, any_ = [""], False
        for i, c in enumerate(t.columns):
            x = _expression(c, _asks_for_blank(c, sql)) if re.search(_said(c), sql, re.I) else None
            text, any_ = (f"{x} AS {sql_name(c.name)}" if x else sql_name(c.name)) + "," * (i < len(t.columns) - 1), any_ or bool(x)
            if len(lines[-1]) + len(text) > LINE and lines[-1]:
                lines.append("")
            lines[-1] += " " * bool(lines[-1]) + text
        if any_:
            listed = "\n    ".join(lines)
            read.append(f"{name} AS (\n  SELECT {listed}\n  FROM main.{name}\n)")
    if not read:
        return sql
    return "WITH " + ",\n".join(read) + (",\n" + sql[5:] if sql.startswith("WITH ") else "\n" + sql)


def _columns(t: Table, some: dict[str, str]) -> str:
    """All columns of a table for SELECT, some of them as this SQL."""
    if engine() not in _NAMED:
        return f"* REPLACE ({', '.join(f'{x} AS {sql_name(n)}' for n, x in some.items())})"
    lines = [""]
    for i, c in enumerate(t.columns):
        text = (f"{some[c.name]} AS " if c.name in some else "") + sql_name(c.name) + "," * (i < len(t.columns) - 1)
        if len(lines[-1]) + len(text) > LINE and lines[-1]:
            lines.append("")
        lines[-1] += " " * bool(lines[-1]) + text
    return "\n    ".join(lines)


def convert_all(data: dict, tables: list[Table], exactly: dict) -> None:
    """Every query in the document, for the tables that hold something else than what was read. exactly: Database.exactly."""
    tables, seen = [t for t in tables if any(_expression(c) for c in t.columns)], set()

    def walk(x) -> None:
        if not isinstance(x, (dict, list)) or id(x) in seen:
            return
        seen.add(id(x))
        for k, v in x.items() if isinstance(x, dict) else enumerate(x):
            if k == "sql" and isinstance(v, str):
                x[k] = converted(v, tables)
                if v in exactly and x[k]:
                    exactly[x[k]] = exactly[v]
            else:
                walk(v)

    if tables:
        walk(data)
