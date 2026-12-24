"""More inputs: JSON and JSON Lines, Excel workbooks, zip files of CSV / Parquet files, SQL dump files and DuckDB
database files. Nothing is downloaded at run time: JSON is read with Python's own json module, SQL dumps with the
small parser below, DuckDB files with DuckDB itself, and Excel with openpyxl (an optional extra:
`pip install "relational-profiler[excel]"`).

- JSON: an array of objects is one table; an object whose values are arrays of objects is one table per key.
  Nested objects are flattened into columns named `a.b`. An array of objects inside a row becomes a child table
  (`orders_items`) with a column that points back at the parent row (declared, since the nesting says so): the
  parent's `id` or `<name>_id` field, or else its position in the file (`_row`). Arrays of plain values are kept
  as JSON text.
- JSON Lines (.jsonl, .ndjson): one object per line.
- Excel (.xlsx): one table per sheet, the first row holds the column names; formulas are read as their last
  computed values.
- zip: every CSV or Parquet file inside is one table.
- SQL dumps (.sql): CREATE TABLE and INSERT statements (and PostgreSQL COPY ... FROM stdin blocks); declared
  primary and foreign keys are read from the CREATE TABLE statements. Nothing in the file is run.
- DuckDB files (.duckdb, .ddb, or a .db file that is one): opened read-only; declared keys are read.
"""

from __future__ import annotations

import datetime as _dt
import gzip
import json
import re
import unicodedata
import zipfile
from pathlib import Path

import duckdb

from .loader import (CSV_EXTS, PARQUET_EXTS, Database, DeclaredFK, InputError, Table, affinity_hint, csv_cell,
                     short_error, plain_csv, ql, qi, stop_if_full, table_from_text, table_from_typed)
from .util import n_of
from .names import id_like_name, normalize, singular, table_stems

JSON_EXTS = (".json", ".json.gz")
JSONL_EXTS = (".jsonl", ".ndjson", ".jsonl.gz", ".ndjson.gz")
EXCEL_EXTS = (".xlsx", ".xlsm")
ZIP_EXTS = (".zip",)
SQL_EXTS = (".sql", ".sql.gz")
DUCKDB_EXTS = (".duckdb", ".ddb")
MAX_DEPTH = 4  # child tables of child tables...


def is_duckdb_file(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError:
        return False
    return len(head) == 12 and head[8:12] == b"DUCK"


def _open_text(path: Path):
    if path.name.lower().endswith(".gz"):
        return gzip.open(path, "rt", encoding="utf-8-sig")
    return open(path, encoding="utf-8-sig")


# ------------------------------------------------------------------ rows -> a typed table

def unique_table_name(db: Database, name: str, source: str) -> str:
    """Two tables of one name (compared without case): the later one gets _2, _3..., with a warning."""
    used = {t.name.lower() for t in db.tables}
    final, k = name, 2
    while final.lower() in used:
        final, k = f"{name}_{k}", k + 1
    if final != name:
        db.warnings.append(f"Two tables are named '{name}'; the one from {source} is shown as '{final}'.")
    return final

def _unique_names(names: list) -> list[str]:
    out, seen = [], {}
    for i, n in enumerate(names):
        n = "" if n is None else str(n).strip()
        if not n:
            n = f"column_{i + 1}"
        base, k = n, 2
        while n.lower() in seen:
            n, k = f"{base}_{k}", k + 1
        seen[n.lower()] = True
        out.append(n)
    return out


def _cell(v, id_like: bool) -> str:
    if isinstance(v, bool):
        return '"' + ("true" if v else "false") + '"'
    if isinstance(v, _dt.datetime):
        s = v.date().isoformat() if v.time() == _dt.time(0) and v.tzinfo is None else v.isoformat(sep=" ")
        return '"' + s + '"'
    if isinstance(v, (dict, list)):
        v = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    return csv_cell(v, id_like)


def load_rows(db: Database, name: str, source: str, fmt: str, columns: list[str], rows, tmp: Path,
              hints: dict | None = None, declared: dict | None = None) -> Table:
    """Rows (sequences in column order) into a typed table, through an all-text CSV like the SQLite reader."""
    name = unique_table_name(db, name, source)
    ident = f"t{len(db.tables)}"
    path = tmp / f"{ident}.csv"
    flags = [id_like_name(c) for c in columns]
    with open(path, "w", encoding="utf-8", newline="") as f:
        for row in rows:
            f.write(",".join(_cell(v, flags[j]) for j, v in enumerate(row)) + "\n")
    table = table_from_text(db, plain_csv(path, columns), ident, name, source, fmt, hints, declared,
                            path.stat().st_size)
    db.tables.append(table)
    return table


# ------------------------------------------------------------------ JSON

class _JsonTables:
    def __init__(self):
        self.tables: dict[str, dict] = {}  # name -> {"columns": [..], "rows": [dict], "counter": int}
        self.fks: list[tuple[str, str, str, str]] = []

    def table(self, name: str) -> dict:
        return self.tables.setdefault(name, {"columns": [], "rows": [], "counter": 0})

    def add(self, name: str, records: list, parent: tuple[str, str] | None = None, parent_values=None,
            depth: int = 0) -> None:
        """records: the objects of one table; parent: (link column, parent table); parent_values: per record."""
        t = self.table(name)
        flat, nested = [], []
        for rec in records:
            if not isinstance(rec, dict):
                rec = {"value": rec}
            row, kids = {}, {}
            _flatten(rec, "", row, kids)
            flat.append(row)
            nested.append(kids)
        key = _json_key(name, flat)
        has_kids = any(any(k.values()) for k in nested)
        for i, row in enumerate(flat):
            t["counter"] += 1
            if key is None and has_kids:
                row["_row"] = t["counter"]
            if parent:
                row = {parent[0]: parent_values[i], **row}
                flat[i] = row
            for c in row:
                if c not in t["columns"]:
                    t["columns"].append(c)
            t["rows"].append(row)
        if depth >= MAX_DEPTH:
            return
        key_col = key or "_row"
        fields = []
        for kids in nested:
            for f in kids:
                if f not in fields:
                    fields.append(f)
        for f in fields:
            child = f"{name}_{f.replace('.', '_')}"
            link = f"{singular(normalize(name))}_{key_col.lstrip('_')}" if key_col in ("id", "_row") else key_col
            recs, vals = [], []
            for row, kids in zip(flat, nested):
                for item in kids.get(f) or []:
                    recs.append(item)
                    vals.append(row.get(key_col))
            if any(isinstance(r, dict) and link in r for r in recs):
                link += "_parent"
            self.add(child, recs, (link, name), vals, depth + 1)
            if (child, link, name, key_col) not in self.fks:
                self.fks.append((child, link, name, key_col))


def _flatten(obj: dict, prefix: str, row: dict, kids: dict) -> None:
    for k, v in obj.items():
        name = f"{prefix}{k}"
        if isinstance(v, dict):
            if v:
                _flatten(v, name + ".", row, kids)
            else:
                row[name] = None
        elif isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            kids.setdefault(name, []).extend(v)
        else:
            row[name] = v


def _json_key(table: str, rows: list[dict]) -> str | None:
    """The field that names each record: id, or <table>_id / <table>Id, present and plain in every record."""
    if not rows:
        return None
    stems = table_stems(table.split("_")[-1]) | table_stems(table)
    names = []
    for c in rows[0]:
        n = normalize(c)
        if n == "id" or any(n == f"{s}_id" for s in stems):
            names.append(c)
    for c in names:
        if all(isinstance(r.get(c), (int, str)) and not isinstance(r.get(c), bool) for r in rows):
            return c
    return None


def read_json_file(path: Path, stem: str, lines: bool) -> _JsonTables:
    out = _JsonTables()
    with _open_text(path) as f:
        if lines:
            records = []
            for i, line in enumerate(f, 1):
                if line.strip():
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError as exc:
                        raise InputError(f"{path.name}, line {i}: not JSON ({exc.msg})") from None
            if not records:
                raise InputError("no records in it")
            out.add(stem, records)
            return out
        try:
            doc = json.load(f)
        except json.JSONDecodeError as exc:
            raise InputError(f"{path.name}: not JSON (line {exc.lineno}: {exc.msg})") from None
    tool = doc.get("tool") if isinstance(doc, dict) else None
    if isinstance(tool, dict) and tool.get("name") == "relational-profiler":
        raise InputError("a relational-profiler report, not data")
    if doc in ({}, [], None):
        raise InputError("no records in it")
    if isinstance(doc, list):
        out.add(stem, doc)
    elif isinstance(doc, dict) and doc and all(isinstance(v, list) and all(isinstance(x, dict) for x in v)
                                               for v in doc.values()):
        for k, v in doc.items():
            out.add(str(k), v)
    else:
        out.add(stem, [doc])
    return out


def add_json(db: Database, path: Path, stem: str, lines: bool, tmp: Path, fmt: str = "json") -> None:
    jt = read_json_file(path, stem, lines)
    used = {t.name.lower() for t in db.tables}
    renamed = {}
    for name, t in jt.tables.items():
        final = name
        k = 2
        while final.lower() in used:
            final, k = f"{name}_{k}", k + 1
        used.add(final.lower())
        renamed[name] = final
        cols = list(t["columns"]) or ["value"]
        load_rows(db, final, path.name, fmt, cols, ([r.get(c) for c in cols] for r in t["rows"]), tmp)
    for child, col, parent, pcol in jt.fks:
        db.declared_fks.append(DeclaredFK(renamed[child], [col], renamed[parent], [pcol]))


# ------------------------------------------------------------------ Excel

def add_excel(db: Database, path: Path, tmp: Path, prefix: str | None = None) -> None:
    """prefix: in a folder, tables are named <file>_<sheet> (or <file> for a workbook with one sheet)."""
    try:
        import openpyxl
    except ImportError:
        raise InputError('Excel files need openpyxl: pip install "relational-profiler[excel]"') from None
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises many kinds
        raise InputError(f"{path.name}: not a readable Excel workbook ({exc.__class__.__name__}: {exc})") from None
    try:
        sheets = wb.worksheets
        for ws in sheets:
            rows = ws.iter_rows(values_only=True)
            header = next(rows, None)
            if header is None or all(v is None for v in header):
                db.skipped.append({"file": f"{path.name} [{ws.title}]", "reason": "an empty sheet"})
                continue
            width = max(i + 1 for i, v in enumerate(header) if v is not None)
            cols = _unique_names(list(header[:width]))
            data = []
            for r in rows:
                r = list(r[:width]) + [None] * (width - len(r[:width]))
                if any(v is not None and v != "" for v in r):
                    data.append(r)
            if prefix is None:
                name = ws.title
            else:
                name = prefix if len(sheets) == 1 else f"{prefix}_{ws.title}"
            load_rows(db, name, f"{path.name} [{ws.title}]", "excel", cols, data, tmp)
    finally:
        wb.close()


# ------------------------------------------------------------------ zip

def add_zip(db: Database, path: Path, tmp: Path, add_file) -> None:
    """Every CSV or Parquet file inside the zip, as one table each (named after the file inside)."""
    from .loader import strip_ext

    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise InputError(f"{path.name}: not a readable zip file") from None
    used = {t.name.lower() for t in db.tables}
    with zf:
        members = sorted((m for m in zf.infolist() if not m.is_dir()), key=lambda m: m.filename.lower())
        for i, m in enumerate(members):
            base = m.filename.rsplit("/", 1)[-1]
            found = strip_ext(base)
            if base.startswith(".") or m.filename.startswith("__MACOSX/"):
                continue
            if not found or found[1] not in ("csv", "parquet"):
                db.skipped.append({"file": f"{path.name}/{m.filename}", "reason": "not a CSV or Parquet file"})
                continue
            stem, fmt = found
            name, k = stem, 2
            while name.lower() in used:
                name, k = f"{stem}_{k}", k + 1
            used.add(name.lower())
            out = tmp / f"zip{i}_{Path(base).name}"
            with zf.open(m) as src, open(out, "wb") as dst:
                while chunk := src.read(1 << 20):
                    dst.write(chunk)
            before = len(db.tables)
            add_file(db, out, name, fmt, f"{path.name}/{m.filename}", tmp)
            if fmt == "parquet" and len(db.tables) > before:  # a view over a temporary file: keep the rows instead
                ident = db.tables[-1].ident
                db.con.execute(f"CREATE TABLE {qi(ident + '_copy')} AS SELECT * FROM {qi(ident)}")
                db.con.execute(f"DROP VIEW {qi(ident)}")
                db.con.execute(f"ALTER TABLE {qi(ident + '_copy')} RENAME TO {qi(ident)}")


# ------------------------------------------------------------------ DuckDB files

def load_duckdb_file(db: Database, path: Path) -> None:
    con = db.con
    try:
        con.execute(f"ATTACH {ql(str(path))} AS rp_src (READ_ONLY)")
    except duckdb.Error as exc:
        raise InputError(f"Cannot open DuckDB file {path}: {short_error(exc)}") from None
    try:
        tables = con.execute("SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = 'rp_src' "
                             "ORDER BY 1, 2").fetchall()
        schemas = {s for s, _ in tables}
        names = {}
        for t, cols, parent, pcols in con.execute(
                "SELECT table_name, constraint_column_names, referenced_table, referenced_column_names FROM duckdb_constraints() "
                "WHERE database_name = 'rp_src' AND constraint_type = 'FOREIGN KEY'").fetchall():
            db.link_columns |= {(t.lower(), c.lower()) for c in cols} | {((parent or "").lower(), c.lower()) for c in pcols or []}
        for schema, tname in tables:
            name = tname if schemas == {"main"} or schema == "main" else f"{schema}.{tname}"
            names[(schema, tname)] = name
            ident = f"t{len(db.tables)}"
            try:
                table = table_from_typed(db, f"rp_src.{qi(schema)}.{qi(tname)}", ident, name, name, "duckdb",
                                         copy=True)
            except duckdb.Error as exc:
                stop_if_full(exc, f"reading {name}")
                db.skipped.append({"file": name, "reason": f"could not be read: {short_error(exc)}"})
                continue
            db.tables.append(table)
            table.comment = con.execute("SELECT comment FROM duckdb_tables() WHERE database_name = 'rp_src' AND schema_name = ? "
                                        "AND table_name = ?", [schema, tname]).fetchone()[0]
            for col, nullable, default, comment in con.execute(
                    "SELECT column_name, is_nullable, column_default, comment FROM duckdb_columns() WHERE database_name = 'rp_src' "
                    "AND schema_name = ? AND table_name = ?", [schema, tname]).fetchall():
                c = table.column(col)
                c.nullable, c.default, c.comment = nullable, default, comment
        for (v,) in con.execute("SELECT view_name FROM duckdb_views() WHERE database_name = 'rp_src' "
                                "AND NOT internal").fetchall():
            db.skipped.append({"file": v, "reason": "a view, not a table (views are not profiled)"})
        cons = con.execute(
            "SELECT schema_name, table_name, constraint_type, constraint_column_names, referenced_table, "
            "referenced_column_names FROM duckdb_constraints() WHERE database_name = 'rp_src' "
            "AND constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY')").fetchall()
    finally:
        if not any(t.sampled for t in db.tables):  # a sample keeps the file open for lookups
            con.execute("DETACH rp_src")
    by_name = {t.name: t for t in db.tables}
    for schema, tname, ctype, cols, ref_table, ref_cols in cons:
        name = names.get((schema, tname))
        if name not in by_name:
            continue
        if ctype == "PRIMARY KEY":
            by_name[name].declared_pk = list(cols)
        elif ref_table:
            parent = names.get((schema, ref_table), ref_table)
            db.declared_fks.append(DeclaredFK(name, list(cols), parent, list(ref_cols) or [None] * len(cols)))


# ------------------------------------------------------------------ SQL dumps

_IDENT = r'(?:`[^`]+`|"[^"]+"|\[[^\]]+\]|[A-Za-z_][\w$]*)'
_QNAME = rf"{_IDENT}(?:\s*\.\s*{_IDENT})*"
_CREATE = re.compile(rf"^\s*CREATE\s+(?:(?:GLOBAL\s+|LOCAL\s+)?(?:TEMPORARY|TEMP|UNLOGGED)\s+)?TABLE\s+"
                     rf"(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>{_QNAME})\s*\(", re.I | re.S)
_INSERT = re.compile(rf"^\s*(?:INSERT|REPLACE)\s+(?:IGNORE\s+|OR\s+\w+\s+)?INTO\s+(?P<name>{_QNAME})\s*"
                     r"(?:\((?P<cols>[^)]*)\))?\s*VALUES\s*", re.I | re.S)
_COPY = re.compile(rf"^\s*COPY\s+(?P<name>{_QNAME})\s*(?:\((?P<cols>[^)]*)\))?\s+FROM\s+stdin", re.I | re.S)
_ALTER = re.compile(rf"^\s*ALTER\s+TABLE\s+(?:ONLY\s+)?(?:IF\s+EXISTS\s+)?(?P<name>{_QNAME})\s+ADD\s+"
                    rf"(?:CONSTRAINT\s+{_IDENT}\s+)?(?P<what>PRIMARY\s+KEY|FOREIGN\s+KEY)\s*\((?P<cols>[^)]*)\)"
                    rf"(?:\s*REFERENCES\s+(?P<p>{_QNAME})\s*(?:\((?P<pc>[^)]*)\))?)?", re.I | re.S)
_COMMENT = re.compile(rf"^\s*COMMENT\s+ON\s+(?P<what>TABLE|COLUMN)\s+(?P<name>{_QNAME})\s+IS\s+(?P<text>.*)$", re.I | re.S)
_TEXT = r"'(?:[^'\\]|''|\\.)*'"
_BLOCK_START = re.compile(r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:DEFINER\s*=\s*\S+\s+)?"
                          r"(?:TRIGGER|PROCEDURE|FUNCTION|EVENT)\b", re.I)


def _unquote(name: str) -> str:
    name = name.strip()
    if name[:1] in "`\"[" and len(name) >= 2:
        return name[1:-1]
    return name


def _last_part(qname: str) -> str:
    parts = re.findall(_IDENT, qname)
    return _unquote(parts[-1]) if parts else qname


def _split_top(text: str, sep: str = ",") -> list[str]:
    """Split at sep outside brackets and quotes."""
    out, depth, cur, q, i = [], 0, [], None, 0
    while i < len(text):
        ch = text[i]
        if q:
            cur.append(ch)
            if ch == q:
                if i + 1 < len(text) and text[i + 1] == q:
                    cur.append(text[i + 1])
                    i += 1
                else:
                    q = None
        elif ch in "'\"`":
            q = ch
            cur.append(ch)
        elif ch == "(":
            depth += 1
            cur.append(ch)
        elif ch == ")":
            depth -= 1
            cur.append(ch)
        elif ch == sep and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    if "".join(cur).strip():
        out.append("".join(cur))
    return out


def _statements(text: str, backslash: bool):
    """Statements of a dump, outside quotes and comments; COPY ... FROM stdin blocks come with their data lines;
    trigger and function bodies (BEGIN ... END, $$ ... $$) stay whole; DELIMITER lines are followed."""
    i, n, start, delim = 0, len(text), 0, ";"
    while i < n:
        ch = text[i]
        if ch in "'\"`":
            i += 1
            while i < n:
                if backslash and text[i] == "\\" and ch != "`":
                    i += 2
                    continue
                if text[i] == ch:
                    if i + 1 < n and text[i + 1] == ch:
                        i += 2
                        continue
                    break
                i += 1
            i += 1
            continue
        if ch == "-" and text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if ch == "#" and backslash:  # MySQL comment
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if ch == "/" and text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch == "$":
            m = re.match(r"\$[A-Za-z_]*\$", text[i:i + 64])
            if m:
                j = text.find(m.group(0), i + len(m.group(0)))
                i = n if j < 0 else j + len(m.group(0))
                continue
        if (ch in "Dd" and (i == 0 or text[i - 1] == "\n") and text[i:i + 10].upper() == "DELIMITER "):
            j = text.find("\n", i)
            j = n if j < 0 else j
            new = text[i + 10:j].strip()
            if text[start:i].strip():
                yield text[start:i]
            delim = new or ";"
            i = start = j + 1
            continue
        if text.startswith(delim, i):
            stmt = text[start:i]
            i += len(delim)
            if delim == ";" and _BLOCK_START.match(_strip_head(stmt)) and not re.search(r"\$[A-Za-z_]*\$", stmt) \
                    and re.search(r"\bBEGIN\b", stmt, re.I) and not re.search(r"\bEND\s*$", stmt, re.I):
                continue  # inside a trigger body: keep reading up to its END;
            start = i
            if _COPY.match(stmt):
                end = text.find("\n\\.", i)
                data = text[i:end if end >= 0 else n]
                yield (stmt, data)
                i = start = n if end < 0 else end + 3
                continue
            yield stmt
            continue
        i += 1
    if text[start:].strip():
        yield text[start:]


_HEAD_COMMENT = re.compile(r"^(?:\s+|--[^\n]*(?:\n|$)|#[^\n]*(?:\n|$)|/\*.*?\*/)+", re.S)


def _strip_head(stmt: str) -> str:
    """A statement without the comments and blank lines before it."""
    m = _HEAD_COMMENT.match(stmt)
    return stmt[m.end():] if m else stmt


def _value(tok: str, backslash: bool):
    """One literal of a VALUES list; raises ValueError when it is not a plain literal."""
    t = tok.strip()
    if not t:
        raise ValueError("empty")
    up = t.upper()
    if up == "NULL":
        return None
    if up in ("TRUE", "FALSE"):
        return up == "TRUE"
    m = re.match(r"^(?:_\w+\s*|[NEe])?'(.*)'(?:::[\w ]+(?:\[\])?)?$", t, re.S)
    if m:
        s = m.group(1)
        if backslash or t[:1] in "Ee":
            s = re.sub(r"\\(.)", lambda x: {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "Z": "\x1a"}.get(
                x.group(1), x.group(1)), s, flags=re.S)
        return s.replace("''", "'")
    m = re.match(r"^[Xx]'([0-9A-Fa-f]*)'$", t)
    if m:
        return m.group(1).lower()
    if re.match(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$", t):
        return t
    m = re.match(r"^\(?\s*([+-]?\d+(?:\.\d+)?)\s*\)?(?:::[\w ]+)?$", t)
    if m:
        return m.group(1)
    raise ValueError(t[:40])


def _tuples(text: str, backslash: bool) -> list[list[str]]:
    """The rows of `(...), (...)` after VALUES, as raw literal texts."""
    rows, i, n = [], 0, len(text)
    while i < n:
        while i < n and text[i] in " \t\r\n,":
            i += 1
        if i >= n or text[i] == ";":
            break
        if text[i] != "(":
            raise ValueError("not a list of rows")
        i += 1
        cur, row, depth = [], [], 0
        while i < n:
            ch = text[i]
            if ch == "'":
                j = i + 1
                while j < n:
                    if backslash and text[j] == "\\":
                        j += 2
                        continue
                    if text[j] == "'":
                        if j + 1 < n and text[j + 1] == "'":
                            j += 2
                            continue
                        break
                    j += 1
                cur.append(text[i:j + 1])
                i = j + 1
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    row.append("".join(cur))
                    i += 1
                    break
                depth -= 1
            elif ch == "," and depth == 0:
                row.append("".join(cur))
                cur = []
                i += 1
                continue
            cur.append(ch)
            i += 1
        rows.append(row)
    return rows


def _copy_rows(data: str) -> list[list]:
    out = []
    for line in data.split("\n"):
        if not line or line == "\\.":
            continue
        vals = []
        for v in line.split("\t"):
            if v == "\\N":
                vals.append(None)
            else:
                vals.append(re.sub(r"\\(.)", lambda x: {"n": "\n", "t": "\t", "r": "\r"}.get(x.group(1), x.group(1)),
                                   v))
        out.append(vals)
    return out


class _Dump:
    def __init__(self):
        self.tables: dict[str, dict] = {}  # lower name -> {name, columns, types, pk, fks, rows}
        self.skipped = 0
        self.engine: str | None = None  # what wrote it, for the SQL that is offered; None: the file does not show it

    def table(self, name: str) -> dict:
        return self.tables.setdefault(name.lower(), {"name": name, "columns": [], "types": {}, "pk": [], "fks": [], "rows": [],
                                                     "required": set(), "defaults": {}, "comments": {}, "comment": None})

    def create(self, stmt: str) -> None:
        m = _CREATE.match(stmt)
        name = _last_part(m.group("name"))
        body = stmt[m.end():]
        depth, end = 1, None
        for i, ch in enumerate(body):  # the closing bracket of the column list (quotes ignored: rare in DDL)
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        t = self.table(name)
        t["name"] = name
        if about := re.search(rf"\bCOMMENT\s*=?\s*({_TEXT})", body[end:] if end is not None else "", re.I):
            t["comment"] = _value(about.group(1), True)
        for item in _split_top(body[:end]):
            s = item.strip()
            s = re.sub(r"^CONSTRAINT\s+" + _IDENT + r"\s+", "", s, flags=re.I)
            up = s.upper()
            if up.startswith("PRIMARY KEY"):
                t["pk"] = [_unquote(c) for c in _split_top(s[s.index("(") + 1:s.rindex(")")])]
            elif up.startswith("FOREIGN KEY"):
                m2 = re.match(rf"FOREIGN\s+KEY\s*\((?P<c>[^)]*)\)\s*REFERENCES\s+(?P<p>{_QNAME})\s*"
                              r"(?:\((?P<pc>[^)]*)\))?", s, re.I | re.S)
                if m2:
                    cols = [_unquote(c) for c in m2.group("c").split(",")]
                    pcs = [_unquote(c) for c in m2.group("pc").split(",")] if m2.group("pc") else [None] * len(cols)
                    t["fks"].append((cols, _last_part(m2.group("p")), pcs))
            elif re.match(r"^(UNIQUE|KEY|INDEX|CHECK|FULLTEXT|SPATIAL|EXCLUDE|PERIOD)\b", up):
                continue
            else:
                m3 = re.match(rf"^(?P<c>{_IDENT})\s*(?P<rest>.*)$", s, re.S)
                if not m3:
                    continue
                col = _unquote(m3.group("c"))
                rest = m3.group("rest")
                if col in t["types"]:
                    continue  # the same CREATE TABLE twice
                typ = re.match(r"^([A-Za-z][\w ]*?(?:\([^)]*\))?)(?=\s+(?:NOT|NULL|DEFAULT|PRIMARY|REFERENCES|UNIQUE|"
                               r"CHECK|COLLATE|CHARACTER|AUTO_INCREMENT|AUTOINCREMENT|GENERATED|COMMENT|CONSTRAINT|"
                               r"ON|UNSIGNED|SIGNED)\b|\s*$)", rest.strip(), re.I | re.S)
                if col not in t["columns"]:
                    t["columns"].append(col)
                t["types"][col] = (typ.group(1) if typ else rest.split(" ")[0]).strip()
                self._extras(t, col, rest)
                if re.search(r"\bPRIMARY\s+KEY\b", rest, re.I):
                    t["pk"] = [col]
                m4 = re.search(rf"\bREFERENCES\s+(?P<p>{_QNAME})\s*(?:\((?P<pc>[^)]*)\))?", rest, re.I | re.S)
                if m4:
                    t["fks"].append(([col], _last_part(m4.group("p")),
                                     [_unquote(m4.group("pc").split(",")[0])] if m4.group("pc") else [None]))

    def _extras(self, t: dict, col: str, rest: str) -> None:
        """NOT NULL, DEFAULT and COMMENT of a column."""
        words = re.sub(_TEXT, lambda m: "~" * len(m.group(0)), rest)  # without texts, which may hold such words
        if re.search(r"\bNOT\s+NULL\b", words, re.I):
            t["required"].add(col)
        if m := re.search(r"\bDEFAULT\s+", words, re.I):
            stop = re.search(r"\s(?:NOT\s+NULL|NULL|PRIMARY\s+KEY|REFERENCES|UNIQUE|CHECK|COLLATE|AUTO_INCREMENT|GENERATED|COMMENT|"
                             r"CONSTRAINT|ON\s+UPDATE)\b", words[m.end():] + " ", re.I)
            t["defaults"][col] = rest[m.end():m.end() + stop.start() if stop else None].strip()
        if m := re.search(r"\bCOMMENT\s+(~+)", words, re.I):
            t["comments"][col] = _value(rest[m.start(1):m.end(1)], True)

    def comment(self, stmt: str) -> None:
        """COMMENT ON TABLE t IS '...' and COMMENT ON COLUMN t.c IS '...' (PostgreSQL, Oracle)."""
        m = _COMMENT.match(stmt)
        parts = [_unquote(x) for x in re.findall(_IDENT, m.group("name"))]
        text = _value(m.group("text"), False)
        if m.group("what").upper() == "TABLE":
            self.table(parts[-1])["comment"] = text
        elif len(parts) > 1:
            self.table(parts[-2])["comments"][parts[-1]] = text

    def alter(self, stmt: str) -> None:
        """pg_dump adds keys after the data: ALTER TABLE ONLY t ADD CONSTRAINT c PRIMARY KEY / FOREIGN KEY ..."""
        m = _ALTER.match(stmt)
        t = self.table(_last_part(m.group("name")))
        cols = [_unquote(c) for c in m.group("cols").split(",")]
        if m.group("what").upper().startswith("PRIMARY"):
            t["pk"] = cols
        elif m.group("p"):
            pcs = [_unquote(c) for c in m.group("pc").split(",")] if m.group("pc") else [None] * len(cols)
            t["fks"].append((cols, _last_part(m.group("p")), pcs))

    def insert(self, stmt: str, backslash: bool) -> None:
        m = _INSERT.match(stmt)
        name = _last_part(m.group("name"))
        t = self.table(name)
        cols = [_unquote(c) for c in m.group("cols").split(",")] if m.group("cols") else None
        rows = [[_value(v, backslash) for v in r] for r in _tuples(stmt[m.end():], backslash)]
        self._add(t, cols, rows)

    def copy(self, stmt: str, data: str) -> None:
        m = _COPY.match(stmt)
        t = self.table(_last_part(m.group("name")))
        cols = [_unquote(c) for c in m.group("cols").split(",")] if m.group("cols") else None
        self._add(t, cols, _copy_rows(data))

    def _add(self, t: dict, cols: list[str] | None, rows: list[list]) -> None:
        cols = cols or list(t["columns"])
        if not cols:
            raise ValueError("no column names: the INSERT has none and no CREATE TABLE names them")
        for r in rows:
            if len(r) != len(cols):
                raise ValueError(f"a row has {n_of(len(r), 'value')} for {n_of(len(cols), 'column')}")
        for c in cols:
            if c not in t["columns"]:
                t["columns"].append(c)
        t["rows"].append((cols, rows))


_WROTE = {"postgresql": r"(?m)^-- PostgreSQL database dump|^SET client_encoding|^SELECT pg_catalog[.]|FROM stdin;",
          "sqlite": r"(?im)^PRAGMA foreign_keys|sqlite_sequence|AUTOINCREMENT"}


def read_dump(paths: list[Path]) -> tuple[_Dump, list[dict]]:
    dump, skipped = _Dump(), []
    for path in paths:
        with _open_text(path) as f:
            text = f.read()
        head = text[:65536]
        backslash = "`" in head or "ENGINE=" in head.upper() or "/*!40" in head
        dump.engine = dump.engine or ("mysql" if backslash else next((e for e, rx in _WROTE.items() if re.search(rx, text)), None))
        for item in _statements(text, backslash):
            stmt, data = item if isinstance(item, tuple) else (item, None)
            stmt = _strip_head(stmt)
            try:
                if data is not None:
                    dump.copy(stmt, data)
                elif _CREATE.match(stmt):
                    dump.create(stmt)
                elif _INSERT.match(stmt):
                    dump.insert(stmt, backslash)
                elif _ALTER.match(stmt):
                    dump.alter(stmt)
                elif _COMMENT.match(stmt):
                    dump.comment(stmt)
            except (ValueError, AttributeError, IndexError) as exc:
                first = " ".join(stmt.split())[:60]
                skipped.append({"file": path.name, "reason": f"a statement was not read ({first}...): {exc}"})
    return dump, skipped


def add_dump(db: Database, paths: list[Path], tmp: Path) -> None:
    dump, skipped = read_dump(paths)
    db.skipped += skipped[:20]
    if len(skipped) > 20:
        db.skipped.append({"file": paths[0].name, "reason": f"{n_of(len(skipped) - 20, 'more statement')} were not read"})
    source = paths[0].name if len(paths) == 1 else f"{len(paths)} .sql files"
    for t in dump.tables.values():
        for cols, parent, pcols in t["fks"]:
            key = [c for c in pcols if c] or dump.tables.get(parent.lower(), {}).get("pk", [])
            db.link_columns |= {(t["name"].lower(), c.lower()) for c in cols} | {(parent.lower(), c.lower()) for c in key}
    for t in dump.tables.values():
        if not t["columns"]:
            continue
        cols = t["columns"]

        def rows(t=t, cols=cols):
            for given, rs in t["rows"]:
                pos = [given.index(c) if c in given else None for c in cols]
                for r in rs:
                    yield [r[p] if p is not None else None for p in pos]

        hints = {c: h for c, d in t["types"].items() if (h := affinity_hint(d))}
        try:
            table = load_rows(db, t["name"], source, "sql", cols, rows(), tmp, hints=hints, declared=t["types"])
        except duckdb.Error as exc:
            stop_if_full(exc, f"reading {t['name']}")
            db.skipped.append({"file": t["name"], "reason": f"could not be read: {short_error(exc)}"})
            continue
        table.declared_pk = [c for c in t["pk"] if c in cols]
        table.comment = t["comment"]
        for c in table.columns:
            c.nullable = None if c.name not in t["types"] else c.name not in t["required"] and c.name not in t["pk"]
            c.default, c.comment = t["defaults"].get(c.name), t["comments"].get(c.name)
        for cols_fk, parent, pcols in t["fks"]:
            db.declared_fks.append(DeclaredFK(t["name"], cols_fk, parent, pcols))
    if db.tables and all(t.format == "sql" for t in db.tables):
        db.dump_engine = dump.engine or "sqldump"


def extension_kind(filename: str) -> tuple[str, str] | None:
    """(stem, format) for the formats of this module."""
    filename = unicodedata.normalize("NFC", filename)  # as in strip_ext
    low = filename.lower()
    for exts, fmt in ((JSONL_EXTS, "jsonl"), (JSON_EXTS, "json"), (EXCEL_EXTS, "excel"), (ZIP_EXTS, "zip"),
                      (SQL_EXTS, "sql"), (DUCKDB_EXTS, "duckdb")):
        for ext in exts:
            if low.endswith(ext):
                return filename[: -len(ext)], fmt
    return None


__all__ = ["CSV_EXTS", "PARQUET_EXTS", "add_dump", "add_excel", "add_json", "add_zip", "extension_kind",
           "is_duckdb_file", "load_duckdb_file", "load_rows"]
