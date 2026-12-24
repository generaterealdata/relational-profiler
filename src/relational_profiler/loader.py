"""Read a folder of data files, a single file, or a SQLite file into DuckDB tables (more formats: formats.py).

Rules that matter:
- Nothing is downloaded at run time: DuckDB extension auto-install and auto-load are switched off, and SQLite is
  read with Python's own `sqlite3` module.
- ID-like columns are read as text, so `00123` stays `00123`.
- CSV types are decided on all values with strict patterns, never by rounding casts. Words for empty (N/A, NULL),
  thousands separators and day/month dates are understood (messy.py), and a note says so.
- Large input (LARGE_BYTES and up) is worked on in a temporary database file, not in memory, with a memory limit
  taken from what the PC has free. When that is still not enough, the run stops with advice, never a crash.
- With a sample, only some rows of a large table are loaded; the whole file stays readable for key lookups
  (filesource.py).
"""

from __future__ import annotations

import codecs
import gzip
import os
import re
import shutil
import sqlite3
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from .names import id_like_name

CSV_EXTS = (".csv", ".tsv", ".csv.gz", ".tsv.gz", ".txt.gz")
PARQUET_EXTS = (".parquet", ".pq")
SQLITE_EXTS = (".sqlite", ".sqlite3", ".db", ".db3", ".sqlitedb")
SQLITE_MAGIC = b"SQLite format 3\x00"
SUPPORTED_EXTS = CSV_EXTS + PARQUET_EXTS + SQLITE_EXTS + (".json", ".jsonl", ".ndjson", ".xlsx", ".zip", ".sql",
                                                         ".duckdb", ".ddb")
# sub-folders never read as tables: tool and output folders
SKIP_FOLDERS = {"node_modules", "venv", "env", "relational-profiler-demo", "orphans", "site-packages"}

INT_RE = r"[+-]?[0-9]+"
LEADING_ZERO_RE = r"[+-]?0[0-9]+"
DEC_RE = r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?"
DATE_RE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
TS_RE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?"
MAX_INT_DIGITS = 18

KIND_TO_TYPE = {
    "integer": "integer", "decimal": "decimal", "text": "text", "date": "date",
    "timestamp": "timestamp", "boolean": "boolean", "empty": "empty", "other": "other",
}


class InputError(Exception):
    """The input cannot be read (missing path, unknown format, bad SQL filter...)."""


MEMORY_VARIABLE = "RELATIONAL_PROFILER_MEMORY"
LARGE_BYTES = 200_000_000  # estimated size of the uncompressed input from which a temporary database file is used
UNPACKED = {".gz": 6, ".parquet": 5, ".pq": 5, ".zip": 5}


def stop_if_full(exc: BaseException, doing: str = "") -> None:
    """Raise a clear InputError when an error means "out of memory" or "out of disk space"; otherwise do nothing."""
    msg = str(exc).lower()
    where = f" while {doing}" if doing else ""
    if isinstance(exc, (duckdb.OutOfMemoryException, MemoryError)) or "out of memory" in msg:
        raise InputError(
            f"Not enough memory{where}. Read part of each table with --sample 1000000 (links are still checked against "
            f"the parents' full keys), leave the largest tables out (ignore: tables: in relational-profiler.yml), or "
            f"close other programs. {MEMORY_VARIABLE}=4GB sets how much memory may be used.") from None
    if "no space left" in msg or "not enough space" in msg or getattr(exc, "errno", None) == 28:
        raise InputError(
            f"Not enough disk space{where}: temporary files are written to {tempfile.gettempdir()}. Free some space, "
            f"point the TEMP (Windows) or TMPDIR variable at another drive, or use --sample 1000000.") from None


def free_memory() -> int | None:
    """Bytes of memory free right now, or None when the system does not say."""
    try:
        if os.name == "nt":
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (n, ctypes.c_ulonglong) for n in ("total", "avail", "ptotal", "pavail", "vtotal", "vavail", "ext")]

            st = Status()
            st.length = ctypes.sizeof(Status)
            return st.avail if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)) else None
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _input_bytes(path: Path) -> int:
    files = [path] if path.is_file() else [f for f in path.rglob("*") if f.is_file() and not f.name.startswith(".")]
    total = 0
    for f in files:
        if f != path and not strip_ext(f.name) and not f.name.lower().endswith((".zip", ".sql", ".json", ".jsonl")):
            continue
        try:
            total += f.stat().st_size * UNPACKED.get(f.suffix.lower(), 1)
        except OSError:
            continue
    return total


def qi(name: str) -> str:
    """Quote an identifier for DuckDB SQL."""
    return '"' + name.replace('"', '""') + '"'


def as_text(c: Column, other: Column):
    """How the values of c are written when a link compares them with the other column: a function of the alias ("t." or
    "") that gives text. Dates that the source keeps as text are that text again where the other side is text, and a time
    that is compared with a day is the day."""
    def text(ref: str) -> str:
        q = ref + qi(c.name)
        if c.kind == "timestamp" and other.kind == "date":
            return f"CAST(CAST({q} AS DATE) AS VARCHAR)"
        return c.text_date and other.kind == "text" and c.text_date.text_again(q) or f"CAST({q} AS VARCHAR)"

    return text


def comparable(expr: str, key: Column) -> str:
    """A value as the database compares it with this key: without regard to case and trailing spaces where the column's
    collation says so. A declared link that the server is happy with must not look broken."""
    return f"lower(rtrim({expr}))" if key.loose_text and key.is_text else expr


_WORDS = re.compile(r"""'(?:[^']|'')*'|--[^\n]*|(?:(?:"[^"]+"|[A-Za-z_]\w*)\s*\.\s*)?("(?:[^"]|"")+"|[A-Za-z_]\w*)""")


def as_written(t: Table, sql: str) -> str:
    """A condition that the user wrote, for the loaded table. Where the source stores dates as text, the condition was
    written for that text (created LIKE '2025-%'), so the column is turned back into it."""
    dates = {c.name.lower(): c.text_date for c in t.columns if c.text_date and c.text_date.text_again("x")}
    if not dates:
        return sql

    def one(m) -> str:
        name = (m[1] or "").strip('"').lower()
        before, after = sql[:m.start()].rstrip().lower(), sql[m.end():].lstrip()
        if name not in dates or after[:1] == "(" or (m[1][0] != '"' and (after[:1] == "'" or re.search(r"(\bas|::)$", before))):
            return m[0]  # another word, a function, or the type in DATE '2025-01-01' and CAST(x AS date)
        return dates[name].text_again(m[0])

    return _WORDS.sub(one, sql)


def ql(value: str) -> str:
    """Quote a string literal for DuckDB SQL."""
    return "'" + value.replace("'", "''") + "'"


@dataclass
class Column:
    name: str
    position: int
    kind: str  # integer, decimal, text, date, timestamp, boolean, empty, other
    db_type: str  # the DuckDB type the values are stored as
    id_like: bool = False
    text_reason: str | None = None  # why the values were kept as text
    declared_type: str | None = None  # SQLite declared type, or the Parquet type
    profile: dict | None = None  # filled by columns.profile_columns
    personal_data: dict | None = None  # filled by pii.detect: what personal data the column seems to hold
    notes: list[str] = field(default_factory=list)  # how the values were read (messy.py), shown with the column
    nullable: bool | None = None  # False: declared NOT NULL; None: the source declares nothing
    default: str | None = None  # the declared default, as SQL
    comment: str | None = None  # the comment in the database
    loose_text: bool = False  # the database compares it without regard to case and trailing spaces
    read_expr: str | None = None  # the SQL that reads the column from its source; None: as it is
    text_date: object = None  # messy.TextDate: the source stores these dates as text, written this way
    dateish: bool = False  # kept as text, but (nearly) every value is written like a date

    @property
    def non_null(self) -> int:
        return self.profile["rows"] - self.profile["nulls"] if self.profile else 0

    @property
    def distinct(self) -> int:
        return self.profile["distinct"] if self.profile else 0

    @property
    def type(self) -> str:
        """The friendly type shown in reports: what the values are, and 'text' if stored as text."""
        if self.db_type == "VARCHAR" and self.kind == "integer":
            return "text"
        return KIND_TO_TYPE.get(self.kind, "other")

    @property
    def is_text(self) -> bool:
        return self.db_type == "VARCHAR"


@dataclass
class Table:
    name: str
    ident: str
    source: str
    format: str
    columns: list[Column]
    row_count: int = 0
    declared_pk: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    comment: str | None = None  # the comment in the database
    estimated_rows: int | None = None  # databases: the server's own estimate
    sampled: dict | None = None  # {"rows_read", "estimated_rows"} when only part of the table was read
    full_sql: str | None = None  # files read as a sample: what to select from to see every row

    def column(self, name: str) -> Column:
        for c in self.columns:
            if c.name == name:
                return c
        raise KeyError(name)

    @property
    def sql(self) -> str:
        return qi(self.ident)


@dataclass
class DeclaredFK:
    child_table: str
    child_columns: list[str]
    parent_table: str
    parent_columns: list[str]


@dataclass
class ReadOptions:
    """How files are read. sample: at most this many rows per table; ignore(table name): leave the table out; mentioned:
    the words in the user's own conditions, in lower case."""
    sample: int | None = None
    method: str = "first"  # first or random
    ignore: object = None
    progress: object = None  # progress.Steps
    mentioned: set = field(default_factory=set)


@dataclass
class Database:
    con: duckdb.DuckDBPyConnection
    path: str
    kind: str  # folder, csv, parquet, sqlite, postgresql, mysql
    tables: list[Table] = field(default_factory=list)
    declared_fks: list[DeclaredFK] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: tuple = ()  # databases: how the data was read, where the reader should know
    server: str | None = None  # databases: "PostgreSQL 17.12"
    remote: object = None  # databases: dbsource.Remote, lookups on the server; closed by profile()
    personal: set = field(default_factory=set)  # (table, column) of personal data and secrets (pii.py)
    hidden: set = field(default_factory=set)  # the ones whose values must not appear in any output
    database: str | None = None  # databases: the database name
    server_names: dict = field(default_factory=dict)  # table -> (schema, name), where SQL needs the schema
    dump_engine: str | None = None  # SQL dumps: the kind of database that wrote it, when the file shows it
    link_columns: set = field(default_factory=set)  # (table, column), lower case, of declared links; filled before reading
    read: ReadOptions = field(default_factory=lambda: ReadOptions())
    steps: object = None  # progress.Steps: what the run is doing, for the progress bar
    tmp: object = None  # a TemporaryDirectory kept until close(): the working file, or the files behind a sample

    def text_dates(self, table: str, whole: bool = True) -> dict:
        """What messy.read_text_dates must know about a table: see there."""
        return {"keep": {c for t, c in self.link_columns if t == table.lower()}, "mentioned": self.read.mentioned, "whole": whole}

    def part(self, done: float, total: float, detail: str = "", size: float = 0) -> None:
        """Tell the progress bar how far the current step is (see progress.Steps.part)."""
        if self.steps is not None:
            self.steps.part(done, total, detail, size)

    def each_table(self):
        """The tables one by one, with the progress bar moving by their size."""
        sizes = [t.row_count * (len(t.columns) + 1) for t in self.tables]
        for i, t in enumerate(self.tables):
            self.part(sum(sizes[:i]), sum(sizes), t.name, sizes[i])
            yield t

    @property
    def kind_of_remote(self) -> str | None:
        """Where the full keys of sampled tables are looked up: "server", "file" or None (nothing was sampled)."""
        return None if self.remote is None else "file" if self.remote.where == "in the whole file" else "server"

    def close(self) -> None:
        self.con.close()
        if self.remote is not None:
            self.remote.close()
        if self.tmp is not None:
            self.tmp.cleanup()
            self.tmp = None

    def table(self, name: str) -> Table:
        for t in self.tables:
            if t.name == name:
                return t
        raise KeyError(name)

    def find_table(self, name: str) -> Table | None:
        for t in self.tables:
            if t.name == name:
                return t
        lowered = [t for t in self.tables if t.name.lower() == name.lower()]
        return lowered[0] if len(lowered) == 1 else None


def connect(folder: Path | None = None) -> duckdb.DuckDBPyConnection:
    """A DuckDB that will never fetch an extension: in memory, or (folder given) in a working file there."""
    config = {"autoinstall_known_extensions": False, "autoload_known_extensions": False}
    asked = os.environ.get(MEMORY_VARIABLE, "").strip()
    if asked:
        if not re.fullmatch(r"[0-9]+(\.[0-9]+)? *([MG]i?B)", asked, re.I):
            raise InputError(f"{MEMORY_VARIABLE} must be a size such as 800MB or 4GB, not '{asked}'")
        config["memory_limit"] = asked.replace(" ", "")
    if folder is not None:
        config["temp_directory"] = str(folder / "spill")
        if not asked:
            free = free_memory()
            if free:  # leave a quarter of what is free to everything else; less than 600 MB is too little to work in
                config["memory_limit"] = f"{max(600, int(free * 0.75 / 1e6))}MB"
                config["threads"] = max(1, min(os.cpu_count() or 1, int(free * 0.75 / 2.5e8)))
    con = duckdb.connect(":memory:" if folder is None else str(folder / "work.duckdb"), config=config)
    try:
        con.execute("SET enable_progress_bar = false")  # long queries must not draw a bar in the user's terminal
    except duckdb.Error:  # in a notebook without ipywidgets DuckDB has no bar, and refuses the setting
        pass
    try:  # times with a time zone, and texts that mix them with times without one, give the same report on every computer
        con.execute("SET TimeZone = 'UTC'")
    except duckdb.Error:  # a DuckDB built without time zones, which works in UTC anyway
        pass
    return con


def strip_ext(filename: str) -> tuple[str, str] | None:
    """(table name, csv or parquet), or None. macOS can store an accented letter as two characters; the name uses one,
    as people type it."""
    filename = unicodedata.normalize("NFC", filename)
    low = filename.lower()
    for ext in CSV_EXTS:
        if low.endswith(ext):
            return filename[: -len(ext)], "csv"
    for ext in PARQUET_EXTS:
        if low.endswith(ext):
            return filename[: -len(ext)], "parquet"
    return None


def _is_doc_file(name: str) -> bool:
    """README, LICENSE, NOTICE, Markdown files and the links file sit next to data; they are skipped without a
    note."""
    low = name.lower()
    if low in ("relational-profiler.yml", "relational-profiler.yaml", "descriptions.yml"):
        return True
    return low.endswith(".md") or low.split(".")[0] in ("readme", "license", "licence", "notice", "changelog")


def _is_sqlite(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(16) == SQLITE_MAGIC
    except OSError:
        return False


def load(path: str | os.PathLike, options: ReadOptions | None = None) -> Database:
    """Read a folder, a CSV/Parquet file or a SQLite file into a fresh DuckDB. Close the result with close()."""
    p = Path(path)
    if not p.exists():
        raise InputError(f"Path not found: {p}")
    options = options or ReadOptions()
    if options.sample is not None and options.sample < 1:
        raise InputError("--sample must be at least 1 row")
    if options.method not in ("first", "random"):
        raise InputError("--sample-method must be 'first' or 'random'")
    keep = tempfile.TemporaryDirectory(prefix="relational-profiler-", ignore_cleanup_errors=True)
    tmp = Path(keep.name)
    size = _input_bytes(p)
    large = size >= LARGE_BYTES
    if options.progress:  # a first guess: files are read at about 50 MB a second, and all checks take ten times that
        options.progress.expect(size / (5e7 if options.sample is not None else 5e6))
    db = None
    try:
        db = Database(con=connect(tmp if large else None), path=str(p), kind="folder", read=options)
        _load_into(db, p, tmp)
    except BaseException as exc:
        if db is not None:
            db.con.close()
        keep.cleanup()
        stop_if_full(exc, f"reading {p.name}")
        raise
    if large or options.sample is not None:
        db.tmp = keep
    else:
        keep.cleanup()
    if not db.tables:
        db.close()
        detail = "; ".join(f"{s['file']}: {s['reason']}" for s in db.skipped[:10])
        raise InputError(f"No tables could be read from {p}." + (f" Skipped: {detail}" if detail else ""))
    return db


def _load_into(db: Database, p: Path, tmp: Path) -> None:
    from . import formats as fm

    if p.is_dir():
        _load_folder(db, p, tmp)
    elif _is_sqlite(p) or (p.suffix.lower() in SQLITE_EXTS and p.stat().st_size == 0):
        db.kind = "sqlite"
        _load_sqlite(db, p, tmp)
    elif fm.is_duckdb_file(p) or p.name.lower().endswith(fm.DUCKDB_EXTS):
        db.kind = "duckdb"
        fm.load_duckdb_file(db, p)
    elif (other := fm.extension_kind(p.name)) is not None:
        stem, fmt = other
        db.kind = {"jsonl": "json", "sql": "sqldump"}.get(fmt, fmt)
        if fmt in ("json", "jsonl"):
            fm.add_json(db, p, stem, fmt == "jsonl", tmp)
        elif fmt == "excel":
            fm.add_excel(db, p, tmp)
        elif fmt == "zip":
            fm.add_zip(db, p, tmp, _add_file)
        elif fmt == "sql":
            fm.add_dump(db, [p], tmp)
    else:
        found = strip_ext(p.name)
        if not found:
            raise InputError(f"Not a file relational-profiler reads: {p}. Supported: a folder, "
                             f"{', '.join(SUPPORTED_EXTS)}")
        stem, fmt = found
        db.kind = fmt
        _add_file(db, p, stem, fmt, p.name, tmp)


def table_from_text(db: Database, scan: str, ident: str, name: str, source: str, fmt: str,
                    hints: dict | None = None, declared: dict | None = None, size: int = 0) -> Table:
    """A typed table from all-text rows. scan: SQL after FROM (a read_csv call); size: bytes, when known."""
    con, n = db.con, db.read.sample
    total = con.execute(f"SELECT count(*) FROM {scan}").fetchall()[0][0] if n is not None else None
    if total is None or total <= n:
        if size >= LARGE_BYTES / 4:  # read the file twice instead of keeping an all-text copy of it
            return _typed_from(con, scan, ident, name, source, fmt, hints, declared, db.text_dates(name))
        part = ""
    else:
        part = _sample_clause(db)
    raw = f"raw_{ident}"
    con.execute(f"CREATE TEMP TABLE {qi(raw)} AS SELECT * FROM {scan}{part}")
    table = typed_from_raw(con, raw, ident, name, source, fmt, text_hint=hints, declared=declared,
                           text_dates=db.text_dates(name))
    if part:
        _mark_sampled(db, table, total, scan)
    return table


def _sample_clause(db: Database) -> str:
    n = int(db.read.sample)
    return f" LIMIT {n}" if db.read.method == "first" else f" USING SAMPLE reservoir({n} ROWS) REPEATABLE (42)"


def _mark_sampled(db: Database, table: Table, total: int, full_sql: str) -> None:
    table.full_sql = full_sql
    table.estimated_rows = total
    table.sampled = {"rows_read": table.row_count, "estimated_rows": total, "method": db.read.method, "note": None}


def table_from_typed(db: Database, scan: str, ident: str, name: str, source: str, fmt: str,
                     copy: bool = False) -> Table:
    """A table from a source that has types (Parquet, a DuckDB table). copy: load the rows, do not keep a view."""
    con, n = db.con, db.read.sample
    total = con.execute(f"SELECT count(*) FROM {scan}").fetchall()[0][0] if n is not None else None
    part = "" if total is None or total <= n else _sample_clause(db)
    src = scan
    if part or copy:
        src = qi(f"src_{ident}")
        con.execute(f"CREATE TABLE {src} AS SELECT * FROM {scan}{part}")
    table = _typed_view(con, src, ident, name, source, fmt, db.text_dates(name))
    if part:
        _mark_sampled(db, table, total, scan)
    return table


def _to_utf8(path: Path, tmp: Path) -> tuple[Path, str] | None:
    """A UTF-8 copy of a text file in another encoding, and the encoding's name; None when it is UTF-8 already.
    A byte-order mark names UTF-16; anything else that is not UTF-8 is read as Windows-1252 (Excel's "CSV" on
    Windows)."""
    opener = gzip.open if path.name.lower().endswith(".gz") else open
    with opener(path, "rb") as f:
        head = f.read(4)
        if head[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
            enc, label = "utf-16", "UTF-16"
        else:
            f.seek(0)
            dec = codecs.getincrementaldecoder("utf-8")()
            try:
                while chunk := f.read(1 << 20):
                    dec.decode(chunk)
                dec.decode(b"", final=True)
                return None
            except UnicodeDecodeError:
                enc, label = "cp1252", "Windows-1252"
            f.seek(0)
            while chunk := f.read(1 << 20):
                if b"\x00" in chunk:
                    return None  # not text at all
    out = tmp / (path.name.rsplit(".gz", 1)[0] + ".utf8.csv")
    with opener(path, "rt", encoding=enc, errors="replace", newline="") as src, \
            open(out, "w", encoding="utf-8", newline="") as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    return out, label


def _load_folder(db: Database, folder: Path, tmp: Path) -> None:
    from . import formats as fm

    used: dict[str, int] = {}
    dumps: list[Path] = []
    entries = sorted(folder.iterdir(), key=lambda e: e.name.lower())
    sizes = [_input_bytes(e) for e in entries]
    for i, entry in enumerate(entries):
        if entry.name.startswith("._"):  # what macOS keeps beside each file on a network or USB drive; not data
            continue
        if db.read.progress:
            db.read.progress.part(sum(sizes[:i]), sum(sizes), entry.name, sizes[i])
        if entry.is_dir():
            if not entry.name.startswith((".", "_")) and entry.name not in SKIP_FOLDERS:
                _add_subfolder(db, entry)
            continue
        other = None if strip_ext(entry.name) else fm.extension_kind(entry.name)
        if other is not None and not _is_sqlite(entry):
            stem, fmt = other
            try:
                if fmt in ("json", "jsonl"):
                    fm.add_json(db, entry, stem, fmt == "jsonl", tmp)
                elif fmt == "excel":
                    fm.add_excel(db, entry, tmp, prefix=stem)
                elif fmt == "zip":
                    fm.add_zip(db, entry, tmp, _add_file)
                elif fmt == "sql":
                    dumps.append(entry)  # all .sql files of a folder are one dump (schema.sql + data.sql)
                elif fmt == "duckdb":
                    db.skipped.append({"file": entry.name,
                                       "reason": "DuckDB files are profiled on their own; pass the file path"})
            except (InputError, duckdb.Error) as exc:
                stop_if_full(exc, f"reading {entry.name}")
                db.skipped.append({"file": entry.name, "reason": short_error(exc)})
            continue
        found = strip_ext(entry.name)
        if not found:
            if not entry.name.startswith(".") and not _is_doc_file(entry.name):
                if _is_sqlite(entry):
                    reason = "SQLite files are profiled on their own; pass the file path"
                elif fm.is_duckdb_file(entry):
                    reason = "DuckDB files are profiled on their own; pass the file path"
                else:
                    reason = "not a file relational-profiler reads"
                db.skipped.append({"file": entry.name, "reason": reason})
            continue
        stem, fmt = found
        key = stem.lower()
        name = stem
        if key in used:
            used[key] += 1
            name = f"{stem}_{used[key]}"
            db.warnings.append(f"Two files are named '{stem}'; {entry.name} is shown as table '{name}'.")
        else:
            used[key] = 1
        _add_file(db, entry, name, fmt, entry.name, tmp)
    if dumps:
        try:
            fm.add_dump(db, dumps, tmp)
        except (InputError, duckdb.Error) as exc:
            stop_if_full(exc, "reading the SQL dump")
            db.skipped.append({"file": ", ".join(d.name for d in dumps), "reason": short_error(exc)})


def _add_subfolder(db: Database, folder: Path) -> None:
    """A sub-folder is one table: every CSV (or every Parquet) file under it, at any depth, with the columns of all
    of them (missing ones empty). Folder names like year=2025 (Hive-style partitions) become columns."""
    from .formats import unique_table_name

    files, other = [], 0
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder).parts
        if not p.is_file() or any(x.startswith((".", "_")) for x in rel):
            continue
        found = strip_ext(p.name)
        if found:
            files.append((p, found[1]))
        elif not _is_doc_file(p.name):
            other += 1
    if not files:
        db.skipped.append({"file": folder.name + "/", "reason": "a folder with no CSV or Parquet files"})
        return
    kinds = [k for _, k in files]
    fmt = max(("csv", "parquet"), key=kinds.count)
    chosen = [p for p, k in files if k == fmt]
    if len(chosen) < len(files):
        db.skipped.append({"file": folder.name + "/", "reason": f"{len(files) - len(chosen)} files of another format "
                                                                 f"than the {len(chosen)} {fmt} files were left out"})
    hive = any("=" in part for p in chosen for part in p.relative_to(folder).parts[:-1])
    listing = "[" + ", ".join(ql(str(p)) for p in chosen) + "]"
    name = unique_table_name(db, unicodedata.normalize("NFC", folder.name), folder.name + "/")
    parts = []
    for p in chosen:
        for part in p.relative_to(folder).parts[:-1]:
            k = part.split("=", 1)[0]
            if "=" in part and k not in parts:
                parts.append(k)
    source = (f"{folder.name}/ ({len(chosen)} {fmt} file{'s' if len(chosen) != 1 else ''}"
              + (f", partitioned by {', '.join(parts)})" if parts else ")"))
    if _left_out(db, name, source):
        return
    ident = f"t{len(db.tables)}"
    opts = f"union_by_name=true, hive_partitioning={'true' if hive else 'false'}"
    try:
        if fmt == "csv":
            table = table_from_text(db, f"read_csv({listing}, all_varchar=true, header=true, {opts}, "
                                        f"hive_types_autocast=false)", ident, name, source, "csv",
                                    size=sum(p.stat().st_size for p in chosen))
        else:
            table = table_from_typed(db, f"read_parquet({listing}, {opts})", ident, name, source, "parquet")
    except duckdb.Error as exc:
        stop_if_full(exc, f"reading {folder.name}/")
        db.skipped.append({"file": folder.name + "/", "reason": f"could not be read: {short_error(exc)}"})
        return
    db.tables.append(table)


def _left_out(db: Database, name: str, source: str) -> bool:
    """A table named in ignore.tables is not read at all, so a large one costs nothing."""
    if db.read.ignore is None or not db.read.ignore(name):
        return False
    db.skipped.append({"file": source, "reason": "ignored in relational-profiler.yml"})
    return True


def _add_file(db: Database, path: Path, name: str, fmt: str, source: str, tmp: Path | None = None) -> None:
    if _left_out(db, name, source):
        return
    ident = f"t{len(db.tables)}"
    size = path.stat().st_size * UNPACKED.get(path.suffix.lower(), 1)
    if db.read.progress and size >= LARGE_BYTES / 4:
        db.read.progress.say(f"Reading {source} ({size / 1e9:.1f} GB)")
    read = "read_csv({}, all_varchar=true, header=true)"
    try:
        if fmt == "csv":
            try:
                table = table_from_text(db, read.format(ql(str(path))), ident, name, source, "csv", size=size)
            except duckdb.Error as exc:
                stop_if_full(exc, f"reading {source}")
                copy = _to_utf8(path, tmp or path.parent) if tmp else None
                if copy is None:
                    raise
                db.con.execute(f"DROP TABLE IF EXISTS {qi('raw_' + ident)}")
                table = table_from_text(db, read.format(ql(str(copy[0]))), ident, name, source, "csv", size=size)
                db.warnings.append(f"{source} is not in UTF-8 and was read as {copy[1]}; if accented letters look "
                                   f"wrong, save the file as UTF-8")
        else:
            table = table_from_typed(db, f"read_parquet({ql(str(path))})", ident, name, source, "parquet")
    except duckdb.Error as exc:
        stop_if_full(exc, f"reading {source}")
        db.skipped.append({"file": source, "reason": f"could not be read: {short_error(exc)}"})
        return
    db.tables.append(table)


_QUOTED_PATH = re.compile(r"""(["'])(?:[A-Za-z]:|[\\/]).*[\\/]([^\\/]+?)\1""")


def short_error(exc: Exception) -> str:
    """The first line of an error, for the outputs. DuckDB repeats the full path of a file it cannot read; only the file
    name is kept, because the folders can hold a person's user name."""
    msg = str(exc).strip().splitlines()
    return _QUOTED_PATH.sub(r"\1\2\1", msg[0])[:300] if msg else exc.__class__.__name__


_PLAIN_CHARS = re.compile(r"[0-9+\-.,/: eETZ$€£]+$")


def _surely_text(values, hint: str | None, messy: bool = False) -> bool:
    """True when a value seen is no number, date or true/false, so the column cannot be read as one."""
    from .messy import MAYBE_NULL_WORDS, NULL_WORDS

    if hint == "other":
        return False
    for x in values:
        v = x.strip().lower() if x is not None else ""
        if not v or v in ("true", "false") or (messy and (v in NULL_WORDS or v in MAYBE_NULL_WORDS)):
            continue
        if not _PLAIN_CHARS.match(x.strip()):
            return True
    return False


def _possible(values) -> set[str]:
    """The types that every value seen fits. A type counts only when all values of a column fit it, so one value that
    does not fit saves testing the whole column. Dates go with timestamps: a column may mix the two."""
    can = {"int", "dec", "bool", "date", "ts"}
    for x in values:
        v = x.strip() if x is not None else ""
        if x is None:
            continue
        if not re.fullmatch(INT_RE, v):
            can.discard("int")
        if not re.fullmatch(DEC_RE, v):
            can.discard("dec")
        if v.lower() not in ("true", "false"):
            can.discard("bool")
        if not re.fullmatch(DATE_RE, v):
            if not re.fullmatch(TS_RE, v):
                can -= {"date", "ts"}
        if not can:
            break
    return can


def _infer_columns(con, raw: str, names: list[str], text_hint: dict[str, str] | None = None,
                   messy: bool = False, text_dates: dict | None = None) -> list[Column]:
    """Decide the type of every column of an all-text table (raw: SQL after FROM), with one aggregate query, and a
    second one over the columns left as text: all of them when the source is a text file, otherwise the ones that may
    hold dates (messy.py). text_dates: see messy.read_text_dates."""
    text_hint = text_hint or {}
    if not names:
        return []
    # The type tests only matter when every value passes, so a first look at some rows rules most of them out.
    look = list(zip(*con.execute(f"SELECT * FROM {raw} LIMIT 1000").fetchall())) or [()] * len(names)
    parts = []
    for i, n in enumerate(names):
        v, can = f"v{i}", _possible(look[i])

        def all_like(kind: str, rx: str, more: str = "") -> str:
            return f"count(*) FILTER (WHERE regexp_full_match({v}, '{rx}'){more})" if kind in can else "0"

        parts.append(
            f"count({v}) AS nn{i}, {all_like('int', INT_RE)} AS ni{i}, "
            f"count(*) FILTER (WHERE left({v}, 1) IN ('0', '+', '-') AND regexp_full_match({v}, '{LEADING_ZERO_RE}')) "
            f"AS nz{i}, " + (f"coalesce(max(length(ltrim({v}, '+-'))) FILTER (WHERE regexp_full_match({v}, '{INT_RE}')), 0)"
                             if "int" in can else "0") + f" AS li{i}, "
            f"{all_like('dec', DEC_RE)} AS nd{i}, "
            + (f"count(*) FILTER (WHERE lower({v}) IN ('true', 'false'))" if "bool" in can else "0") + f" AS nb{i}, "
            + all_like("date", DATE_RE, f" AND try_cast({v} AS DATE) IS NOT NULL") + f" AS ndt{i}, "
            + all_like("ts", TS_RE, f" AND try_cast({v} AS TIMESTAMP) IS NOT NULL") + f" AS nts{i}")
    trimmed = ", ".join(f"trim({qi(n)}) AS v{i}" for i, n in enumerate(names))
    row = con.execute(f"SELECT {', '.join(parts)} FROM (SELECT {trimmed} FROM {raw})").fetchone()
    cols = []
    for i, n in enumerate(names):
        nn, ni, nz, li, nd, nb, ndt, nts = row[i * 8: i * 8 + 8]
        idl = id_like_name(n)
        hint = text_hint.get(n)
        all_int = nn > 0 and ni == nn
        if nn == 0:
            col = Column(n, i, "empty", "VARCHAR", id_like=idl)
        elif hint == "other":
            col = Column(n, i, "other", "VARCHAR", id_like=idl, text_reason="binary values (shown as hex)")
        elif idl:
            col = Column(n, i, "integer" if all_int else "text", "VARCHAR", id_like=True,
                         text_reason="the name looks like an identifier or code")
        elif nz > 0:
            col = Column(n, i, "integer" if all_int else "text", "VARCHAR", id_like=True,
                         text_reason="some values have leading zeros")
        elif hint == "text":
            col = Column(n, i, "integer" if all_int else "text", "VARCHAR",
                         text_reason="declared as text in the database")
        elif all_int and li > MAX_INT_DIGITS:
            col = Column(n, i, "integer", "VARCHAR", id_like=True,
                         text_reason=f"integers longer than {MAX_INT_DIGITS} digits")
        elif all_int:
            col = Column(n, i, "integer", "BIGINT")
        elif nd == nn:
            col = Column(n, i, "decimal", "DOUBLE")
        elif nb == nn:
            col = Column(n, i, "boolean", "BOOLEAN")
        elif ndt == nn:
            col = Column(n, i, "date", "DATE")
        elif nts > 0 and nts + ndt == nn:
            col = Column(n, i, "timestamp", "TIMESTAMP")
        else:
            col = Column(n, i, "text", "VARCHAR")
        if col.db_type != "VARCHAR":
            v = f"trim({qi(n)})"
            col.read_expr = f"CAST({f'lower({v})' if col.db_type == 'BOOLEAN' else v} AS {col.db_type})"
        cols.append(col)
    if messy:
        from .messy import COUNTS, counts_sql, mostly_dates, read_as

        again = [(c, row[c.position * 8]) for c in cols if c.kind == "text"]
        for start in range(0, len(again), 40):  # wide tables: 40 columns a query
            part = again[start:start + 40]
            res = con.execute("SELECT " + ", ".join(
                counts_sql(qi(c.name), k, _surely_text(look[c.position], None, messy=True) and not mostly_dates(look[c.position]))
                for k, (c, _) in enumerate(part)) + " "
                              f"FROM {raw}").fetchall()[0]
            for k, (c, filled) in enumerate(part):
                read_as(c, qi(c.name), res[k * COUNTS:(k + 1) * COUNTS], filled)
    else:
        from .messy import mostly_dates, read_text_dates

        read_text_dates(con, raw, [c for c in cols if c.kind == "text" and not c.id_like and mostly_dates(look[c.position])],
                        **(text_dates or {"keep": set(), "mentioned": set()}))
    return cols


MESSY_FORMATS = ("csv", "excel", "json")  # text sources: nothing declares a type or a missing value


def typed_from_raw(con, raw: str, ident: str, name: str, source: str, fmt: str,
                    text_hint: dict[str, str] | None = None, declared: dict[str, str] | None = None,
                    text_dates: dict | None = None) -> Table:
    table = _typed_from(con, qi(raw), ident, name, source, fmt, text_hint, declared, text_dates)
    con.execute(f"DROP TABLE {qi(raw)}")
    return table


def _typed_from(con, from_sql: str, ident: str, name: str, source: str, fmt: str,
                text_hint: dict[str, str] | None = None, declared: dict[str, str] | None = None,
                text_dates: dict | None = None) -> Table:
    """All-text rows (from_sql: what follows FROM) into a table with a type per column."""
    names = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {from_sql}").fetchall()]
    cols = _infer_columns(con, from_sql, names, text_hint, messy=fmt in MESSY_FORMATS, text_dates=text_dates)
    for c in cols:
        if declared:
            c.declared_type = declared.get(c.name)
    select = ", ".join(f"{c.read_expr or qi(c.name)} AS {qi(c.name)}" for c in cols) if cols else "*"
    con.execute(f"CREATE TABLE {qi(ident)} AS SELECT {select} FROM {from_sql}")
    rows = con.execute(f"SELECT count(*) FROM {qi(ident)}").fetchone()[0]
    for c in cols:  # dates written with a time that is always midnight are dates
        if c.db_type == "TIMESTAMP" and not c.text_date and c.read_expr and "try_strptime" in c.read_expr:
            q = qi(c.name)
            if con.execute(f"SELECT count(*) FROM {qi(ident)} WHERE {q} <> date_trunc('day', {q})").fetchone()[0] == 0:
                con.execute(f"ALTER TABLE {qi(ident)} ALTER {q} TYPE DATE")
                c.kind, c.db_type, c.read_expr = "date", "DATE", f"CAST({c.read_expr} AS DATE)"
    return Table(name=name, ident=ident, source=source, format=fmt, columns=cols, row_count=rows)


def _parquet_kind(db_type: str) -> str:
    t = db_type.upper()
    if t in ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER",
             "UBIGINT", "UHUGEINT"):
        return "integer"
    if t.startswith("DECIMAL"):
        return "integer" if t.endswith(",0)") else "decimal"
    if t in ("FLOAT", "DOUBLE", "REAL"):
        return "decimal"
    if t in ("VARCHAR", "UUID"):
        return "text"
    if t == "DATE":
        return "date"
    if t.startswith("TIMESTAMP"):
        return "timestamp"
    if t == "BOOLEAN":
        return "boolean"
    return "other"


FLOAT_TYPES = ("FLOAT", "DOUBLE", "REAL")


def _typed_view(con, from_sql: str, ident: str, name: str, source: str, fmt: str, text_dates: dict | None = None) -> Table:
    """A view over a source that already has types (Parquet, a DataFrame, a DuckDB table, JSON...). Text columns that
    hold nothing but dates become dates (messy.read_text_dates).
    ID-like whole numbers become text so they match keys stored as text; so do ID-like decimals that are all whole
    numbers (pandas stores an integer column with gaps as float: 42.0 is customer 42)."""
    desc = con.execute(f"DESCRIBE SELECT * FROM {from_sql}").fetchall()
    float_ids = [c for c, t, *_ in desc if t.upper() in FLOAT_TYPES and id_like_name(c)]
    whole = set()
    if float_ids:
        parts = [f"count(*) FILTER (WHERE {qi(c)} IS NOT NULL AND (isnan({qi(c)}) OR isinf({qi(c)}) "
                 f"OR {qi(c)} <> trunc({qi(c)}) OR abs({qi(c)}) > 1e15)) AS f{i}" for i, c in enumerate(float_ids)]
        row = con.execute(f"SELECT {', '.join(parts)} FROM {from_sql}").fetchall()[0]
        whole = {c for c, bad in zip(float_ids, row) if bad == 0}
    exprs, cols = [], []
    for i, (cname, ctype, *_rest) in enumerate(desc):
        q = qi(cname)
        kind = _parquet_kind(ctype)
        idl = id_like_name(cname)
        col = Column(cname, i, kind, ctype, id_like=idl, declared_type=ctype)
        if cname in whole:
            exprs.append(f"CAST(CAST({q} AS BIGINT) AS VARCHAR) AS {q}")
            col.kind, col.db_type = "integer", "VARCHAR"
            col.text_reason = "the name looks like an identifier or code (whole numbers stored as decimals)"
        elif kind == "integer" and idl:
            exprs.append(f"CAST({q} AS VARCHAR) AS {q}")
            col.db_type = "VARCHAR"
            col.text_reason = "the name looks like an identifier or code"
        elif ctype.upper() == "UUID":
            exprs.append(f"CAST({q} AS VARCHAR) AS {q}")
            col.db_type = "VARCHAR"
        else:
            exprs.append(q)
        if exprs[-1] != q:
            col.read_expr = exprs[-1].rsplit(" AS ", 1)[0]
        cols.append(col)
    texts = [c for c in cols if c.kind == "text" and c.db_type == "VARCHAR" and not c.id_like and not c.read_expr]
    if texts:
        from .messy import mostly_dates, read_text_dates

        look = list(zip(*con.execute(f"SELECT {', '.join(qi(c.name) for c in texts)} FROM {from_sql} LIMIT 1000").fetchall()))
        read_text_dates(con, from_sql, [c for c, seen in zip(texts, look) if mostly_dates(seen)],
                        **(text_dates or {"keep": set(), "mentioned": set()}))
        for c in texts:
            if c.text_date:
                exprs[c.position] = f"{c.read_expr} AS {qi(c.name)}"
    con.execute(f"CREATE VIEW {qi(ident)} AS SELECT {', '.join(exprs)} FROM {from_sql}")
    # Text columns: integer-looking? empty? leading zeros? (one query)
    checks = []
    for i, c in enumerate(cols):
        q = qi(c.name)
        checks.append(f"count({q}) AS nn{i}")
        if c.db_type == "VARCHAR":
            checks.append(f"count(*) FILTER (WHERE regexp_full_match(trim({q}), '{INT_RE}')) AS ni{i}")
            checks.append(f"count(*) FILTER (WHERE regexp_full_match(trim({q}), '{LEADING_ZERO_RE}')) AS nz{i}")
    rows_q = ", ".join(["count(*) AS n_rows"] + checks)
    res = con.execute(f"SELECT {rows_q} FROM {qi(ident)}")
    vals = dict(zip([d[0] for d in res.description], res.fetchall()[0]))
    for i, c in enumerate(cols):
        nn = vals[f"nn{i}"]
        if nn == 0:
            c.kind = "empty"
        elif c.db_type == "VARCHAR" and c.kind == "text":
            if vals[f"ni{i}"] == nn:
                c.kind = "integer"
            if vals[f"nz{i}"] > 0:
                c.id_like = True
                c.text_reason = c.text_reason or "some values have leading zeros"
    return Table(name=name, ident=ident, source=source, format=fmt, columns=cols, row_count=vals["n_rows"])


# ---------------------------------------------------------------- DataFrames (Python API only)

def frame_label(obj) -> str | None:
    """What kind of in-memory table `obj` is, or None if it is none DuckDB can read."""
    mod = type(obj).__module__.split(".")[0]
    cls = type(obj).__name__
    if mod == "pandas" and cls == "DataFrame":
        return "pandas DataFrame"
    if mod == "polars" and cls in ("DataFrame", "LazyFrame"):
        return f"Polars {cls}"
    if mod == "pyarrow" and cls in ("Table", "RecordBatch", "RecordBatchReader"):
        return f"Arrow {cls}"
    if mod == "pyarrow" and cls.endswith("Dataset"):
        return "Arrow dataset"
    return None


def load_frames(frames: dict, mentioned: set | None = None) -> Database:
    """In-memory tables (pandas or Polars DataFrames, Arrow tables), by table name, into a fresh DuckDB.
    The values are copied once, so the caller's objects are only read."""
    if not frames:
        raise InputError("No DataFrames given: pass {'table_name': dataframe, ...}")
    con = connect()
    db = Database(con=con, path="(in memory)", kind="dataframe", read=ReadOptions(mentioned=mentioned or set()))
    seen: dict[str, str] = {}
    for name, obj in frames.items():
        if not isinstance(name, str) or not name.strip():
            con.close()
            raise InputError(f"Table names must be non-empty text, not {name!r}")
        label = frame_label(obj)
        if label is None:
            con.close()
            raise InputError(f"Table '{name}' is a {type(obj).__name__}, not a pandas or Polars DataFrame or an "
                             f"Arrow table")
        if name.lower() in seen:
            con.close()
            raise InputError(f"Two tables are named '{name}' (names are compared without case)")
        seen[name.lower()] = name
        if label == "pandas DataFrame" and any(n is not None for n in obj.index.names):
            obj = obj.reset_index()  # a named index is a column the user meant to keep
        if label == "Polars LazyFrame":
            obj = obj.collect()
        ident = f"t{len(db.tables)}"
        src = f"src_{ident}"
        reg = f"reg_{ident}"
        try:
            con.register(reg, obj)
            con.execute(f"CREATE TABLE {qi(src)} AS SELECT * FROM {qi(reg)}")
            con.unregister(reg)
            db.tables.append(_typed_view(con, qi(src), ident, name, label, "dataframe", db.text_dates(name)))
        except (duckdb.Error, ImportError, TypeError, ValueError) as exc:
            con.close()
            raise InputError(f"Table '{name}' ({label}) could not be read: {short_error(exc)}") from exc
    return db


# ---------------------------------------------------------------- SQLite

def affinity_hint(declared: str) -> str | None:
    """SQLite type affinity rules, reduced to what matters here."""
    d = (declared or "").upper()
    if "INT" in d:
        return None
    if "CHAR" in d or "CLOB" in d or "TEXT" in d:
        return "text"
    if "BLOB" in d:
        return "other"
    return None


def csv_cell(v, id_like: bool) -> str:
    if v is None:
        return ""
    if isinstance(v, bytes):
        s = v.hex()
    elif isinstance(v, float):
        s = str(int(v)) if (id_like and v.is_integer()) else repr(v)
    else:
        s = str(v)
    return '"' + s.replace('"', '""') + '"'


def _load_sqlite(db: Database, path: Path, tmp: Path) -> None:
    try:
        src = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise InputError(f"Cannot open SQLite file {path}: {exc}") from exc
    try:
        names = [r[0] for r in src.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()]
        views = [r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'view'").fetchall()]
        for v in views:
            db.skipped.append({"file": v, "reason": "a view, not a table (views are not profiled)"})
        for tname in names:
            for r in src.execute(f"PRAGMA foreign_key_list({qi(tname)})").fetchall():
                pk = [x[1] for x in src.execute(f"PRAGMA table_info({qi(r[2])})").fetchall() if x[5]]
                db.link_columns |= {(tname.lower(), r[3].lower())} | {(r[2].lower(), c.lower()) for c in ([r[4]] if r[4] else pk)}
        for tname in names:
            if _left_out(db, tname, tname):
                continue
            try:
                _load_sqlite_table(db, src, tname, tmp)
            except (sqlite3.Error, duckdb.Error) as exc:
                stop_if_full(exc, f"reading {tname}")
                db.skipped.append({"file": tname, "reason": f"could not be read: {short_error(exc)}"})
    except sqlite3.DatabaseError as exc:
        raise InputError(f"Cannot read SQLite file {path}: {exc}") from exc
    finally:
        src.close()


def plain_csv(path: Path, columns: list[str]) -> str:
    """The read_csv call for a file written by csv_cell: no header, everything quoted, empty means null."""
    spec = "{" + ", ".join(f"{ql(n)}: 'VARCHAR'" for n in columns) + "}"
    return (f"read_csv({ql(str(path))}, columns={spec}, header=false, delim=',', quote='\"', escape='\"', "
            f"allow_quoted_nulls=false, auto_detect=false, strict_mode=false)")


def _load_sqlite_table(db: Database, src: sqlite3.Connection, tname: str, tmp: Path) -> None:
    info = src.execute(f"PRAGMA table_info({qi(tname)})").fetchall()
    col_names = [r[1] for r in info]
    declared = {r[1]: (r[2] or "") for r in info}
    hints = {n: h for n, d in declared.items() if (h := affinity_hint(d))}
    pk = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
    ident = f"t{len(db.tables)}"
    csv_path = tmp / f"{ident}.csv"
    id_flags = [id_like_name(n) for n in col_names]
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        cur = src.execute(f"SELECT * FROM {qi(tname)}")
        while True:
            batch = cur.fetchmany(5000)
            if not batch:
                break
            f.write("".join(",".join(csv_cell(v, id_flags[j]) for j, v in enumerate(row)) + "\n" for row in batch))
    table = table_from_text(db, plain_csv(csv_path, col_names), ident, tname, tname, "sqlite", hints, declared,
                            csv_path.stat().st_size)
    if pk:
        table.declared_pk = pk  # more than one column: checked by composite.py
    for _, col, _, not_null, default, in_key in info:
        c = table.column(col)
        c.nullable, c.default = not (not_null or in_key), default
    db.tables.append(table)
    groups: dict[int, list] = {}
    for r in src.execute(f"PRAGMA foreign_key_list({qi(tname)})").fetchall():
        groups.setdefault(r[0], []).append(r)
    for _, rows in sorted(groups.items()):
        rows.sort(key=lambda r: r[1])
        db.declared_fks.append(DeclaredFK(
            child_table=tname,
            child_columns=[r[3] for r in rows],
            parent_table=rows[0][2],
            parent_columns=[r[4] for r in rows],  # None means "the parent's primary key"
        ))
