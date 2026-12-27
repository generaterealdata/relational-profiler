"""Read a folder of data files, a single file, or a SQLite file into DuckDB tables (more formats: formats.py).

Rules that matter:
- Nothing is downloaded at run time: DuckDB extension auto-install and auto-load are switched off, and SQLite is
  read with Python's own `sqlite3` module.
- ID-like columns are read as text, so `00123` stays `00123`.
- CSV types are decided on all values with strict patterns, never by rounding casts. Words for empty (N/A, NULL),
  thousands separators and day/month dates are understood (messy.py), and a note says so.
- Lines of a file that are no rows (the column names again, a total at the end) are left out, and broken lines do not
  spoil the rest of the file; the report says so (filelines.py).
- Large input (LARGE_BYTES and up) is worked on in a temporary database file, not in memory, with a memory limit
  taken from what the PC has free. When that is still not enough, the run stops with advice, never a crash.
- With a sample, only some rows of a large table are loaded; the whole file stays readable for key lookups
  (filesource.py).
"""

from __future__ import annotations

import codecs
import gzip
import hashlib
import os
import re
import shutil
import sqlite3
import tempfile
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

import duckdb

from . import filelines
from .names import id_like_name, kept_as_text, normalize, without_beginning
from .sqltext import ZONED_TYPE
from .util import n_of

CSV_EXTS = (".csv", ".tsv", ".csv.gz", ".tsv.gz", ".txt.gz")
PARQUET_EXTS = (".parquet", ".pq")
SQLITE_EXTS = (".sqlite", ".sqlite3", ".db", ".db3", ".sqlitedb")
SQLITE_MAGIC = b"SQLite format 3\x00"
SUPPORTED_EXTS = CSV_EXTS + PARQUET_EXTS + SQLITE_EXTS + (".json", ".jsonl", ".ndjson", ".xlsx", ".zip", ".sql",
                                                         ".duckdb", ".ddb")
# sub-folders never read as tables: tool and output folders
SKIP_FOLDERS = {"node_modules", "venv", "env", "relational-profiler-demo", "relational-profiler-pages", "database-docs", "orphans", "site-packages"}

INT_RE = r"[+-]?[0-9]+"
LEADING_ZERO_RE = r"[+-]?0[0-9]+"
PLAIN_NUMBER_RE = "-?(0|[1-9][0-9]{0,17})"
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


def paired(c: Column, other: Column):
    """as_text for a join along a link: also without regard to case and trailing spaces, where the database compares the two like that."""
    text, loose = as_text(c, other), c.is_text and (c.loose_text or other.loose_text)
    return lambda ref: f"lower(rtrim({text(ref)}))" if loose else text(ref)


FIRST_DAY, LAST_DAY = "0001-01-01", "9999-12-31"  # what is read for -infinity and infinity, and the usual way to write "no end"
LAST_MOMENT = f"{LAST_DAY} 23:59:59.999999"
ASIDE = "\x01"  # stands behind the name of a column in the name of the one that keeps what reading changed; no name in a source ends like this
RAW = "\x02"  # ...and of the one that has the text of a column for the conditions of the user: Column.raw


def set_aside(c: Column, ref: str = "") -> str:
    """The column of Table.every that has the values of c as they are in the source, in the rows where reading changed them (NaN, infinity,
    12 kg among numbers), and NULL in all others."""
    return ref + qi(c.name + ASIDE)


def has_value(c: Column, ref: str = "") -> str:
    """The condition "this column has a value", for the rows of Table.every: what could not be read (12 kg) is there, too. NaN says nothing, and
    0000-00-00 is MySQL's way to say that there is no date."""
    if not c.aside:
        return f"{ref}{qi(c.name)} IS NOT NULL"
    kept = f"CAST({set_aside(c, ref)} AS VARCHAR)"
    nothing = "'^[0-9]{4}-(00-[0-9]{2}|[0-9]{2}-00)'" if c.kind in ("date", "timestamp") else "'^-?nan$', 'i'"
    return f"({ref}{qi(c.name)} IS NOT NULL OR {kept} IS NOT NULL AND NOT regexp_matches({kept}, {nothing}))"


def in_source(c: Column, ref: str = "") -> str:
    """What the source has, as text, for the rows of Table.every."""
    return f"coalesce(CAST({set_aside(c, ref)} AS VARCHAR), CAST({ref}{qi(c.name)} AS VARCHAR))" if c.aside else f"CAST({ref}{qi(c.name)} AS VARCHAR)"


def ql(value: str) -> str:
    """Quote a string literal for DuckDB SQL."""
    return "'" + value.replace("'", "''") + "'"


WIDE = 10  # columns that are looked at in one query: planning one with many columns takes longer than running a few
FEW = 5  # count(DISTINCT ...) or histogram(...) in one query: DuckDB 2 needs 60 ms to plan ten of them, and 3 ms to plan five


def natural(*exprs: str) -> str:
    """ORDER BY for examples: numbers by their size, also when they are stored as text. With it, two runs show the same rows."""
    return ", ".join(f"TRY_CAST(CAST({x} AS VARCHAR) AS DOUBLE) NULLS LAST, CAST({x} AS VARCHAR)" for x in exprs)


def some_rows(t: Table, most: int) -> str:
    """The table for a FROM, or of a much larger one about so many rows, spread over all of it and the same ones in every run: those whose values in
    the columns that differ most have a certain hash. With few different values, such a part could be none or all of the rows."""
    every, by = t.row_count // most, sorted(t.columns, key=lambda c: -c.distinct)[:3]
    if every < 2 or by[0].distinct < 100 * every:
        return t.sql
    return f"(SELECT * FROM {t.sql} WHERE hash({', '.join(qi(c.name) for c in by)}) % {every} = 0)"


def stack(cols: list[str], from_sql: str) -> str:
    """The values of many columns (SQL expressions that give text) below each other: i is the number of the column, v the value.
    A pattern is then planned once and not once for each column, which is what takes the time in a wide table."""
    if len(cols) == 1:
        return f"(SELECT 0 AS i, {cols[0]} AS v FROM {from_sql})"
    return f"(SELECT unnest(range({len(cols)})) AS i, unnest([{', '.join(cols)}]) AS v FROM {from_sql})"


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
    full_names: bool = False  # filled by pii.detect: nearly all of it are names of people, first and last name
    notes: list[str] = field(default_factory=list)  # how the values were read (messy.py), shown with the column
    nullable: bool | None = None  # False: declared NOT NULL; None: the source declares nothing
    default: str | None = None  # the declared default, as SQL
    comment: str | None = None  # the comment in the database
    loose_text: bool = False  # the database compares it without regard to case and trailing spaces
    read_expr: str | None = None  # the SQL that reads the column from its source; None: as it is
    text_date: object = None  # messy.TextDate: the source stores these dates as text, written this way
    dateish: bool = False  # kept as text, but (nearly) every value is written like a date
    strays: dict | None = None  # values that are no numbers, or no dates, in a column that holds them (messy.read_strays)
    gaps: bool = False  # the source has days here that no calendar has (0000-00-00, 44 BC); they were read as empty
    zero_days: int = 0  # rows with 0000-00-00, whatever the source is
    endless: bool = False  # infinity and -infinity, which are days in the source, were read as LAST_DAY and FIRST_DAY
    moved: tuple = ()  # "last", "first": days that are the last or the first one in their time zone, and one later or earlier in UTC, were read as that day
    sorts: bool = True  # False: times in a SQLite file, where they are texts, that do not sort like these texts (2025-01-31T10:00, 2025-01-31)
    split: bool = False  # ...and some of them have parts of a second
    nan: bool = False  # the source has NaN here, which was read as empty
    aside: str | None = None  # the type of its column in Table.every that keeps what reading changed: set_aside()
    stored: object = None  # sqlitetext.Stored: a column of a source with types that was read like one of a text file
    raw: bool = False  # Table.every also has its text as it is stored: see _as_stored()
    low: object = None  # numbers and dates: the smallest and the largest value...
    high: object = None
    bins: list | None = None  # ...and how many rows each twelfth between them has; never shown (columns.py, values.py)
    always_filled: bool = False  # no row where it is NULL, blank or (a number) 0 (columns.py)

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
    lines: list = field(default_factory=list)  # filelines.Line: lines of the file that are no rows, or broken
    copies: dict | None = None  # rows that are exact copies of others: {"rows", "times"} (rowchecks.find_copies)
    same: list = field(default_factory=list)  # (number of the row, number of the group) of possible duplicates, for --rows-out
    several: object = None  # its key of more than one column (composite.CompositeKey)
    aside: str | None = None  # the table behind it, which has more columns, for what reading changed: see `every`
    numbers: set = field(default_factory=set)  # keys that are whole numbers, for the conditions of the user (check_condition)
    ways: dict = field(default_factory=dict)  # ...and what each of these conditions needs: see conditions._try_condition()
    imported: bool = False  # SQLite: nothing is declared but text, as when a text file was imported (sqlitetext.py)

    def column(self, name: str) -> Column:
        for c in self.columns:
            if c.name == name:
                return c
        raise KeyError(name)

    def find_column(self, name: str, place: str) -> Column:
        """The column that a user means: with its capitals or without, when only one fits. place: where it was written."""
        found = [c for c in self.columns if c.name == name] or [c for c in self.columns if c.name.lower() == name.lower()]
        if len(found) != 1:
            raise InputError(f"{place}: table {self.name} has no column '{name}'. Columns: {', '.join(c.name for c in self.columns)}")
        return found[0]

    @property
    def sql(self) -> str:
        return qi(self.ident)

    @property
    def every(self) -> str:
        """The table for a FROM that also needs what the source has where reading changed a value: set_aside(), has_value(), as_written()."""
        return qi(self.aside or self.ident)

    @cached_property
    def column_names(self) -> frozenset[str]:
        """The names of its columns, however they are written: OrderID is order_id."""
        return frozenset(normalize(c.name) for c in self.columns)

    @cached_property
    def said(self) -> dict[str, str]:
        """What the names of its columns say: without a short beginning that all of them have (c_custkey, c_name, c_phone)."""
        names = [c.name for c in self.columns]
        return dict(zip(names, without_beginning(names)))

    def shares(self, key: str) -> bool:
        """Some rows have the same value in this column, so a join with it can find more than one of them."""
        p = self.column(key).profile
        return bool(p and p["distinct"] and not p["unique"])


def one_per_key(t: Table, key: str, *cols: str) -> str:
    """What to join with, to find one row at most: the table, or, when some of its rows share a key, one row per key where
    these columns agree. Which of two different rows is meant, nobody can say."""
    if not t.shares(key):
        return t.sql
    k = qi(key)
    return (f"(SELECT {', '.join([k] + [f'min({qi(c)}) AS {qi(c)}' for c in cols])} FROM {t.sql} WHERE {k} IS NOT NULL GROUP BY {k} "
            f"HAVING {' AND '.join(f'count(DISTINCT {qi(c)}) <= 1' for c in cols)})")


@dataclass
class DeclaredFK:
    child_table: str
    child_columns: list[str]
    parent_table: str
    parent_columns: list[str]


@dataclass
class ReadOptions:
    """How files are read. sample: at most this many rows per table; ignore(table name): leave the table out; mentioned:
    the words in the user's own conditions, in lower case; as_text: the names in them that are not only used as numbers."""
    sample: int | None = None
    method: str = "first"  # first or random
    ignore: object = None
    progress: object = None  # progress.Steps
    mentioned: set = field(default_factory=set)
    as_text: set = field(default_factory=set)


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
    same_things: dict = field(default_factory=dict)  # for two parts of a table and their key: whether a key means the same in both (parts.py)
    steps: object = None  # progress.Steps: what the run is doing, for the progress bar
    tmp: object = None  # a TemporaryDirectory kept until close(): the working file, or the files behind a sample
    # for --rows-out, unless a server or SQLite is asked: SQL that is shown -> what gives the counted rows and no others, as DuckDB's SQL or as (table,
    # condition for the rows of Table.every, what to sort by)
    exactly: dict = field(default_factory=dict)

    def unread(self, file: str, reason: str) -> None:
        """Data that could not be read: a warning in every output, because nothing in it was checked."""
        self.skipped.append({"file": file, "reason": reason, "failed": True})

    def text_dates(self, table: str, whole: bool = True) -> dict:
        """What messy.read_text_dates and messy.read_text_numbers must know about a table: see there."""
        return {"keep": {c for t, c in self.link_columns if t == table.lower()}, "mentioned": self.read.mentioned, "whole": whole, "as_text": self.read.as_text}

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
            _add_zip(db, p, tmp)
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
                    hints: dict | None = None, declared: dict | None = None, size: int = 0, free: dict | None = None) -> Table:
    """A typed table from all-text rows. scan: SQL after FROM (a read_csv call); size: bytes, when known; free: see _infer_columns."""
    con, n = db.con, db.read.sample
    total = con.execute(f"SELECT count(*) FROM {scan}").fetchall()[0][0] if n is not None else None
    if total is None or total <= n:
        if size >= LARGE_BYTES / 4:  # read the file twice instead of keeping an all-text copy of it
            return _typed_from(con, scan, ident, name, source, fmt, hints, declared, db.text_dates(name), free=free)
        part = ""
    else:
        part = _sample_clause(db)
    raw = f"raw_{ident}"
    con.execute(f"CREATE TEMP TABLE {qi(raw)} AS SELECT * FROM {scan}{part}")
    table = typed_from_raw(con, raw, ident, name, source, fmt, text_hint=hints, declared=declared,
                           text_dates=db.text_dates(name), whole=not part, free=free)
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
    tmp.mkdir(parents=True, exist_ok=True)
    out, n = tmp / (path.name.rsplit(".gz", 1)[0] + ".utf8.csv"), 2
    while out.exists():  # 2024/orders.csv and 2025/orders.csv
        out, n = tmp / f"{path.name}.{n}.utf8.csv", n + 1
    with opener(path, "rt", encoding=enc, errors="replace", newline="") as src, \
            open(out, "w", encoding="utf-8", newline="") as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    return out, label


def _load_folder(db: Database, folder: Path, tmp: Path) -> None:
    from . import folders
    from . import formats as fm

    dumps: list[Path] = []
    entries = sorted(folder.iterdir(), key=lambda e: e.name.lower())
    sizes = [_input_bytes(e) for e in entries]
    inside = {e.name: folders.tables_in(db, e) for e in entries if e.is_dir() and not folders.passed_over(e) and not _left_out(db, e.name, e.name + "/")}
    named = Counter(found[0].lower() for e in entries if e.is_file() and (found := strip_ext(e.name) or fm.extension_kind(e.name)))
    named += Counter(t.name.lower() for found in inside.values() for t in found)
    for i, entry in enumerate(entries):
        if entry.name.startswith("."):  # hidden, such as the ._orders.csv that macOS keeps beside a file on a USB drive
            continue
        if db.read.progress:
            db.read.progress.part(sum(sizes[:i]), sum(sizes), entry.name, sizes[i])
        if entry.is_dir():
            _add_tables(db, inside.get(entry.name, []), named, tmp)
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
                    _add_zip(db, entry, tmp)
                elif fmt == "sql":
                    dumps.append(entry)  # all .sql files of a folder are one dump (schema.sql + data.sql)
                elif fmt == "duckdb":
                    db.skipped.append({"file": entry.name,
                                       "reason": "DuckDB files are profiled on their own; pass the file path"})
            except fm.NothingInIt as exc:
                db.skipped.append({"file": entry.name, "reason": str(exc)})
            except (InputError, duckdb.Error) as exc:
                stop_if_full(exc, f"reading {entry.name}")
                db.unread(entry.name, short_error(exc))
            continue
        found = strip_ext(entry.name)
        if not found:
            if not _is_doc_file(entry.name):
                if _is_sqlite(entry):
                    reason = "SQLite files are profiled on their own; pass the file path"
                elif fm.is_duckdb_file(entry):
                    reason = "DuckDB files are profiled on their own; pass the file path"
                else:
                    reason = "not a file relational-profiler reads"
                db.skipped.append({"file": entry.name, "reason": reason})
            continue
        _add_file(db, entry, fm.unique_table_name(db, found[0], entry.name), found[1], entry.name, tmp)
    if dumps:
        try:
            fm.add_dump(db, dumps, tmp)
        except (InputError, duckdb.Error) as exc:
            stop_if_full(exc, "reading the SQL dump")
            db.unread(", ".join(d.name for d in dumps), short_error(exc))


def _add_zip(db: Database, path: Path, tmp: Path) -> None:
    from .folders import tables_in_zip

    tables, before = tables_in_zip(db, path, tmp), len(db.tables)
    _add_tables(db, tables, Counter(t.name.lower() for t in tables), tmp)
    for t in db.tables[before:]:
        if t.format == "parquet":  # a view over a temporary file: keep the rows instead
            db.con.execute(f"CREATE TABLE {qi(t.ident + '_copy')} AS SELECT * FROM {t.every}")
            db.con.execute(f"DROP VIEW {t.every}")
            db.con.execute(f"ALTER TABLE {qi(t.ident + '_copy')} RENAME TO {t.every}")


def _add_tables(db: Database, tables: list, named: Counter, tmp: Path) -> None:
    """The tables that folders.py found. named: how many tables have a name; of two, each gets the name of its folder as well:
    2024/orders.csv and 2025/orders.csv are 2024_orders and 2025_orders."""
    from .formats import unique_table_name

    for t in tables:
        name = unique_table_name(db, t.name if named[t.name.lower()] == 1 else "_".join(t.place), t.source)
        if t.folder is None:
            _add_file(db, t.files[0], name, t.fmt, t.source, tmp)
        else:
            _add_parts(db, t, name, tmp)


def _add_parts(db: Database, found, name: str, tmp: Path) -> None:
    """All the files of a folder (folders.Found) as one table, with the columns of all of them (missing ones empty). Folder names like
    year=2025 (Hive-style partitions) become columns."""
    if _left_out(db, name, found.source):
        return
    ident, files, converted = f"t{len(db.tables)}", found.files, []
    hive = any("=" in part for p in files for part in p.relative_to(found.folder).parts[:-1])
    opts = f"union_by_name=true, hive_partitioning={'true' if hive else 'false'}"
    while True:
        listing = "[" + ", ".join(ql(str(p)) for p in files) + "]"
        try:
            if found.fmt == "csv":
                table = table_from_text(db, f"read_csv({listing}, all_varchar=true, header=true, {opts}, "
                                            f"hive_types_autocast=false)", ident, name, found.source, "csv",
                                        size=sum(p.stat().st_size for p in files))
            else:
                table = table_from_typed(db, f"read_parquet({listing}, {opts})", ident, name, found.source, "parquet")
            break
        except duckdb.Error as exc:
            stop_if_full(exc, f"reading {found.source}")
            db.con.execute(f"DROP TABLE IF EXISTS {qi('raw_' + ident)}")
            if found.fmt == "csv" and not converted:  # some may be in another encoding, as a file at the top can be
                converted = [_to_utf8(p, tmp / ident / p.parent.relative_to(found.folder)) for p in files]
                if any(converted):
                    files = [c[0] if c else p for c, p in zip(converted, files)]
                    continue
            db.unread(found.source, f"could not be read: {short_error(exc)}")
            return
    if labels := sorted({c[1] for c in converted if c}):
        n = sum(1 for c in converted if c)
        db.warnings.append(f"{found.source}: {n} {'file is' if n == 1 else 'files are'} not in UTF-8 and {'was' if n == 1 else 'were'} read as "
                           f"{' and '.join(labels)}; if accented letters look wrong, save {'it' if n == 1 else 'them'} as UTF-8")
    db.tables.append(table)


def _left_out(db: Database, name: str, source: str) -> bool:
    """A table named in ignore.tables is not read at all, so a large one costs nothing."""
    if db.read.ignore is None or not db.read.ignore(name):
        return False
    db.skipped.append({"file": source, "reason": "ignored in relational-profiler.yml"})
    return True


FIRST_BYTES = ((b"%PDF", "a PDF document"), (b"PK\x03\x04", "an Excel or ZIP file"), (b"\xd0\xcf\x11\xe0", "an old Excel or Word file"),
               (b"\x89PNG", "a picture"), (b"\xff\xd8\xff", "a picture"), (b"PAR1", "a Parquet file"), (SQLITE_MAGIC, "a SQLite file"))


def _something_else(path: Path) -> str | None:
    """What a file that is named like a CSV file really is, when its first bytes tell."""
    with open(path, "rb") as f:
        head = f.read(1000)
    if re.match(rb"(\xef\xbb\xbf)?\s*<(!doctype html|html)", head, re.I):
        return "a web page (what a failed download often leaves)"
    return next((what for first, what in FIRST_BYTES if head.startswith(first)), None)


def _add_file(db: Database, path: Path, name: str, fmt: str, source: str, tmp: Path | None = None) -> None:
    if _left_out(db, name, source):
        return
    if fmt == "csv" and (what := _something_else(path)):
        db.unread(source, f"it is {what}, not a CSV file")
        return
    ident = f"t{len(db.tables)}"
    size = path.stat().st_size * UNPACKED.get(path.suffix.lower(), 1)
    if db.read.progress and size >= LARGE_BYTES / 4:
        db.read.progress.say(f"Reading {source} ({size / 1e9:.1f} GB)")
    try:
        if fmt == "csv":
            table = _read_csv(db, path, ident, name, source, size, tmp)
        else:
            table = table_from_typed(db, f"read_parquet({ql(str(path))})", ident, name, source, "parquet")
    except duckdb.Error as exc:
        stop_if_full(exc, f"reading {source}")
        db.unread(source, f"could not be read: {short_error(exc)}")
        return
    db.tables.append(table)


def _read_csv(db: Database, path: Path, ident: str, name: str, source: str, size: int, tmp: Path | None) -> Table:
    """A CSV file as a table. What DuckDB cannot read, or reads wrong because of a few broken lines, is read line by line."""
    table = failed = None
    file, encoding = path, None

    def attempt() -> None:
        nonlocal table, failed
        try:
            table = table_from_text(db, f"read_csv({ql(str(file))}, all_varchar=true, header=true)", ident, name, source, "csv",
                                    size=size)
        except duckdb.Error as exc:
            stop_if_full(exc, f"reading {source}")
            failed = exc
            db.con.execute(f"DROP TABLE IF EXISTS {qi('raw_' + ident)}")

    def skipped() -> int:
        """Lines at the top of the file that DuckDB left out."""
        return db.con.execute(f"SELECT SkipRows FROM sniff_csv({ql(str(file))}, all_varchar=true, header=true)").fetchall()[0][0]

    attempt()
    if table is None and tmp is not None and (converted := _to_utf8(path, tmp)):
        file, encoding = converted
        attempt()
    if tmp is not None:
        wrong = table is None or filelines.looks_wrong(db.con, table)
        careful = filelines.read_carefully(file, tmp / f"{ident}.lines.csv", None if wrong else [c.name for c in table.columns], skipped)
        if careful is not None:
            if careful.path is not None:
                if table is not None:
                    if table.aside:
                        db.con.execute(f"DROP VIEW {table.sql}")
                    db.con.execute(f"DROP TABLE {table.every}")
                table = table_from_text(db, plain_csv(careful.path, careful.names, careful.longest), ident, name, source, "csv",
                                        size=careful.path.stat().st_size)
            table.lines = careful.lines + table.lines
    if table is None:
        raise failed
    if encoding:
        db.warnings.append(f"{source} is not in UTF-8 and was read as {encoding}; if accented letters look wrong, save the "
                           f"file as UTF-8")
    return table


_QUOTED_PATH = re.compile(r"""(["'])(?:[A-Za-z]:|[\\/]).*[\\/]([^\\/]+?)\1""")


def short_error(exc: Exception) -> str:
    """The first line of an error, for the outputs. DuckDB repeats the full path of a file it cannot read; only the file
    name is kept, because the folders can hold a person's user name."""
    msg = str(exc).strip().splitlines()
    return _QUOTED_PATH.sub(r"\1\2\1", msg[0])[:300] if msg else exc.__class__.__name__


_PLAIN_CHARS = re.compile(r"[0-9+\-.,/: eETZ$€£]+$")


def _surely_text(values, hint: str | None, messy: bool = False) -> bool:
    """True when a value seen is no number, date or true/false, so the column cannot be read as one."""
    from .messy import MAYBE_NULL_WORDS, NULL_WORDS, UNKNOWN_WORDS

    if hint == "other":
        return False
    for x in values:
        v = x.strip().lower() if x is not None else ""
        if not v or v in ("true", "false") or (messy and v in NULL_WORDS + MAYBE_NULL_WORDS + UNKNOWN_WORDS):
            continue
        if not _PLAIN_CHARS.match(x.strip()):
            return True
    return False


_DAY, _TIME = re.compile(DATE_RE).fullmatch, re.compile(TS_RE).fullmatch
_FITS = {("int",): re.compile(INT_RE).fullmatch, ("dec",): re.compile(DEC_RE).fullmatch, ("bool",): lambda v: v.lower() in ("true", "false"),
         ("date", "ts"): lambda v: _DAY(v) or _TIME(v)}


def _possible(values) -> set[str]:
    """The types that every value seen fits. A type counts only when all values of a column fit it, so one value that
    does not fit saves testing the whole column. Dates go with timestamps: a column may mix the two."""
    can = dict(_FITS)
    for x in values:
        if x is None:
            continue
        v = x.strip()
        for kinds in [k for k, fits in can.items() if not fits(v)]:
            del can[kinds]
        if not can:
            break
    return {k for kinds in can for k in kinds}


COUNTS = 10  # numbers that _infer_columns asks for each column


def _infer_columns(con, raw: str, names: list[str], text_hint: dict[str, str] | None = None,
                   messy: bool = False, text_dates: dict | None = None, odd: dict | None = None,
                   free: dict[str, bool] | None = None, wide: int = WIDE, numbers: bool = False) -> list[Column] | None:
    """Decide the type of every column of an all-text table (raw: SQL after FROM), with one aggregate query, and a
    second one over the columns left as text: all of them when the source is a text file, otherwise the ones that may
    hold dates (messy.py). text_dates: see messy.read_text_dates. odd: kinds of lines that are no rows, as conditions
    (filelines.py); when there are some, their numbers replace the conditions, and there is no result. free: columns of a SQLite
    file that are read like those of a text file, and whether each is declared as numbers. wide: columns to look at in one query. numbers: the
    other text columns are read as numbers when nearly all of their values are (messy.read_text_numbers)."""
    text_hint = text_hint or {}
    if not names:
        return []
    # The type tests only matter when every value passes, so a first look at some rows rules most of them out.
    look = list(zip(*con.execute(f"SELECT * FROM {raw} LIMIT 1000").fetchall()))
    if not look:  # no rows, as in the script of a schema with hundreds of tables: nothing to ask
        (odd or {}).update(dict.fromkeys(odd or {}, 0))
        return [Column(n, i, "empty", "VARCHAR", id_like=kept_as_text(n)) for i, n in enumerate(names)]
    parts, lite = [], free is not None and not messy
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
            + all_like("ts", TS_RE, f" AND try_cast({v} AS TIMESTAMP) IS NOT NULL") + f" AS nts{i}, "
            + (f"count(*) FILTER (WHERE {v} LIKE '____-__-__ __:__:__%'), count(*) FILTER (WHERE contains({v}, '.'))" if lite and "ts" in can else "0, 0"))
    trimmed = [f"trim({qi(n)}) AS v{i}" for i, n in enumerate(names)]
    lines = [f"count(*) FILTER (WHERE {x}) AS {k}" for k, x in (odd or {}).items()]
    if len(names) <= wide:
        parts += lines
    row: tuple = ()
    for start in range(0, len(names), wide):
        some = parts if len(names) <= wide else parts[start:start + wide]
        row += con.execute(f"SELECT {', '.join(some)} FROM (SELECT {', '.join(trimmed[start:start + wide])} FROM {raw})").fetchone()
    if odd:
        if len(names) > wide:
            row += con.execute(f"SELECT {', '.join(lines)} FROM (SELECT {', '.join(trimmed)} FROM {raw})").fetchone()
        odd.update(zip(list(odd), row[len(names) * COUNTS:]))
        if any(odd.values()):
            return None
    cols = []
    for i, n in enumerate(names):
        nn, ni, nz, li, nd, nb, ndt, nts, plain, split = row[i * COUNTS:(i + 1) * COUNTS]
        idl = kept_as_text(n)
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
        elif ndt == nn and hint != "imported":
            col = Column(n, i, "date", "DATE")
        elif nts > 0 and nts + ndt == nn and hint != "imported":
            col = Column(n, i, "timestamp", "TIMESTAMP", sorts=not lite or plain == nn, split=split > 0)
        else:
            col = Column(n, i, "text", "VARCHAR")
        if col.db_type != "VARCHAR":
            v = f"trim({qi(n)})"
            col.read_expr = f"CAST({f'lower({v})' if col.db_type == 'BOOLEAN' else v} AS {col.db_type})"
        cols.append(col)
    from .messy import LONGEST, kept_words, mostly_dates, mostly_numbers, read_as, read_strays, read_text_dates, read_text_numbers, read_whole, shortened, text_counts, without_dates

    def surely(c: Column) -> bool:
        seen = look[c.position]
        return _surely_text(seen, None, messy=True) and not mostly_dates(seen) and not mostly_numbers(seen)

    if not messy:
        read_text_dates(con, raw, [c for c in cols if c.kind == "text" and not c.id_like and mostly_dates(look[c.position])],
                        **(text_dates or {"keep": set(), "mentioned": set()}))
    if numbers:
        texts = [c for c in cols if c.is_text and c.kind in ("text", "integer") and not c.id_like and not c.dateish and c.name not in (free or {})
                 and text_hint.get(c.name) != "other"]
        read_text_numbers(con, raw, [(c, look[c.position]) for c in texts], **(text_dates or {"keep": set()}))
    free, ways = dict.fromkeys(names, False) if messy else free or {}, {}
    again = [c for c in cols if c.kind == "text" and c.name in free]
    repeated = {c.name for c in again if 2 * len(set(look[c.position])) <= len(look[c.position])}
    counts = text_counts(con, raw, again, {c.name for c in again if surely(c)}, repeated)
    for c in again:
        filled, counted, q = row[c.position * COUNTS], counts[c.name], qi(c.name)
        if not messy:
            without_dates(counted, numbers=free[c.name])
        ways[c.name] = read_as(c, q, counted, filled, kept_words(con, raw, q, c.name, counted), dates=messy)
        if c.kind == "text" and not c.id_like:
            ways[c.name] = read_strays(con, raw, c, q, counted, filled, declared=free[c.name])
    for c in cols:
        if c.kind == "decimal" and not free.get(c.name, True):
            if shortened(con, raw, c, qi(c.name), look[c.position], row[c.position * COUNTS + 3]):
                c.kind, c.db_type, c.id_like, c.read_expr = "text", "VARCHAR", True, None
                c.text_reason = "long whole numbers, some of them shortened (1.23457E+11)"
            elif id_like_name(c.name):
                read_whole(con, raw, c, qi(c.name))
    if free and not messy:
        from .sqlitetext import Stored, keep_reading

        for c in cols:
            if c.name in free and c.kind not in ("date", "timestamp"):
                counted, strict = counts.get(c.name), row[c.position * COUNTS:]
                zeros, digits = (counted[3], counted[LONGEST]) if counted else strict[2:4]
                c.stored = Stored(whole=c.kind == "integer" and not zeros and digits <= MAX_INT_DIGITS)
        keep_reading(con, raw, [c for c in again if c.stored and (sum(counts[c.name][:2]) or ways[c.name])], ways)
    return cols


MESSY_FORMATS = ("csv", "excel", "json")  # text sources: nothing declares a type or a missing value


def typed_from_raw(con, raw: str, ident: str, name: str, source: str, fmt: str,
                    text_hint: dict[str, str] | None = None, declared: dict[str, str] | None = None,
                    text_dates: dict | None = None, whole: bool = True, free: dict | None = None) -> Table:
    """whole: every row of the source is in the raw table, in its order."""
    table = _typed_from(con, qi(raw), ident, name, source, fmt, text_hint, declared, text_dates, own=True, whole=whole, free=free)
    con.execute(f"DROP TABLE {qi(raw)}")
    return table


def _typed_from(con, from_sql: str, ident: str, name: str, source: str, fmt: str,
                text_hint: dict[str, str] | None = None, declared: dict[str, str] | None = None,
                text_dates: dict | None = None, own: bool = False, whole: bool = False, free: dict | None = None) -> Table:
    """All-text rows (from_sql: what follows FROM) into a table with a type per column. own: from_sql is a table of ours,
    so rows can be taken out of it; whole: it holds every row of the source, in its order; free: see _infer_columns."""
    names = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {from_sql}").fetchall()]
    how = {"text_hint": text_hint, "messy": fmt in MESSY_FORMATS, "text_dates": text_dates, "free": free,
           "wide": WIDE if own else 3 * WIDE,  # a file that is read again for each query: a few more
           "numbers": fmt in ("sqlite", "sql")}
    odd_ones = {}
    if fmt in ("postgresql", "mysql", "oracle", "sql"):
        ways = {n: _read_text(qi(n), d) for n, d in (declared or {}).items() if (DAYS.match(d) or NUMBERS.match(d)) and "[" not in d}
        odd_ones = _not_finite(con, from_sql, {n: test for n, (test, _) in ways.items()})
        if odd_ones:
            read = ", ".join(f"{ways[n][1]} AS {qi(n)}" for n in odd_ones)
            kept = ", ".join(f"CASE WHEN {ways[n][0]} THEN {qi(n)} END AS {qi(n + ASIDE)}" for n in odd_ones)
            from_sql = f"(SELECT * REPLACE ({read}), {kept} FROM {from_sql})"
    odd = _odd_lines(names, fmt, [f"v{i}" for i in range(len(names))])
    cols, lines = _infer_columns(con, from_sql, names, odd=odd, **how), []
    if cols is None:  # leave them out, and look again
        out = " OR ".join(_odd_lines(names, fmt, [f"trim({qi(n)})" for n in names]).values())
        if own:
            con.execute(f"DELETE FROM {from_sql} WHERE {out}")
        else:
            from_sql = f"(SELECT * FROM {from_sql} WHERE NOT ({out}))"
        lines = [filelines.Line(k, n) for k, n in odd.items() if n]
    if own and whole and fmt in ("csv", "excel"):
        rows = con.execute(f"SELECT count(*) FROM {from_sql}").fetchall()[0][0]
        if found := filelines.take_end_lines(con, from_sql, names, rows):
            cols, lines = None, lines + found
    cols = _infer_columns(con, from_sql, names, **how) if cols is None else cols
    if fmt in ("csv", "excel"):  # a column with neither a name nor a value: a separator at the end of each line, an empty column A
        some = [c for c in cols if c.kind != "empty" or c.name not in (f"column{c.position}", f"column_{c.position + 1}")]
        cols = some or cols
        for i, c in enumerate(cols):
            c.position = i
    for c in cols:
        if declared:
            c.declared_type = declared.get(c.name)
            if c.text_date and DAYS.match(c.declared_type or "") and fmt != "sqlite":  # an SQL dump: it is text in this file only
                c.notes = [x for x in c.notes if not x.startswith("stored as text; ")]
        if c.name in odd_ones:
            _set_aside(c, *odd_ones[c.name], days=bool(DAYS.match(c.declared_type)), zoned=bool(ZONED_TYPE.search(c.declared_type)))
    select = ", ".join(f"{c.read_expr or qi(c.name)} AS {qi(c.name)}" for c in cols) if cols else "*"
    more = "".join(f", {x}" for x in [f"{set_aside(c) if c.name in odd_ones else _unread(c)} AS {set_aside(c)}" for c in cols if _kept(c)] + _as_stored(cols, fmt, text_dates))
    behind = ident + "_all" if more else ident
    con.execute(f"CREATE TABLE {qi(behind)} AS SELECT {select}{more} FROM {from_sql}")
    rows = con.execute(f"SELECT count(*) FROM {qi(behind)}").fetchone()[0]
    for c in cols:  # dates written with a time that is always midnight are dates
        if c.db_type == "TIMESTAMP" and not c.text_date and c.read_expr and "try_strptime" in c.read_expr:
            q = qi(c.name)
            if con.execute(f"SELECT count(*) FROM {qi(behind)} WHERE {q} <> date_trunc('day', {q})").fetchone()[0] == 0:
                con.execute(f"ALTER TABLE {qi(behind)} ALTER {q} TYPE DATE")
                c.kind, c.db_type, c.read_expr = "date", "DATE", f"CAST({c.read_expr} AS DATE)"
    if more:
        con.execute(f"CREATE VIEW {qi(ident)} AS SELECT {', '.join(qi(c.name) for c in cols)} FROM {qi(behind)}")
    return Table(name=name, ident=ident, source=source, format=fmt, columns=cols, row_count=rows, lines=lines, aside=behind if more else None)


# ---------------------------------------------------------------- NaN, infinity, days that no calendar has

NUMBERS = re.compile(r"(real|double|float|numeric|decimal|binary_(float|double))\b", re.I)
DAYS = re.compile(r"(date|(small)?datetime(2|offset)?|timestamp(tz)?)\b", re.I)
USUAL_TIMES = {"TIMESTAMP_S": "TIMESTAMP", "TIMESTAMP_MS": "TIMESTAMP", "TIMESTAMP_NS": "TIMESTAMP", "TIMESTAMPTZ_NS": "TIMESTAMP WITH TIME ZONE"}
NOT_FINITE = "NOT isfinite({0})"
NO_DAY = f"NOT ({{0}} >= CAST('{FIRST_DAY}' AS {{1}}) AND {{0}} < CAST('10000-01-01' AS {{1}}))"  # Python knows no other years; true for infinity
NO_END = "{0} IN (CAST('infinity' AS {1}), CAST('-infinity' AS {1}))"  # for nanoseconds, which end in the year 2262
TEXT_NOT_FINITE = "lower({0}) IN ('nan', '-nan', 'inf', '-inf', 'infinity', '-infinity')"
# how servers write what they take for a date and others do not: infinity, 0000-00-00, 2024-02-00, 20224-01-15, 0044-03-15 BC
TEXT_NO_DAY = ("CASE WHEN {0} IS NULL OR year(try_cast(left({0}, 10) AS DATE)) BETWEEN 1 AND 9999 AND NOT ends_with({0}, 'BC') THEN FALSE "
               "ELSE lower({0}) IN ('infinity', '-infinity') OR regexp_full_match({0}, '([0-9]{{4,7}}-[0-9]{{2}}-[0-9]{{2}}.* BC|[0-9]{{5,7}}-[0-9]{{2}}-[0-9]{{2}}([ T].*)?)') "
               "OR regexp_full_match({0}, '[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}([ T].*)?') END")
AFTER_LAST, BEFORE_FIRST = "10000-01-01", "0001-12-31"  # what 9999-12-31 23:59 in New York and 0001-01-01 00:00 in Berlin are in UTC; the second one before Christ
SHOWN = 10_000  # different values that are looked at


def _read_text(q: str, declared: str) -> tuple[str, str]:
    """For a column of numbers or days that comes as text: the condition for NaN, infinity and days that no calendar has, and what is read."""
    if not DAYS.match(declared):
        test = TEXT_NOT_FINITE.format(q)
        return test, f"CASE WHEN {test} THEN NULL ELSE {q} END"
    test, time = TEXT_NO_DAY.format(q), "" if declared.lower() == "date" else " 00:00:00"
    ends = f"WHEN lower({q}) = 'infinity' THEN '{LAST_DAY}{time}' WHEN lower({q}) = '-infinity' THEN '{FIRST_DAY}{time}'"
    if ZONED_TYPE.search(declared):
        ends += f" WHEN starts_with({q}, '{AFTER_LAST}') THEN '{LAST_MOMENT}' WHEN {q} LIKE '{BEFORE_FIRST}%BC' THEN '{FIRST_DAY}{time}'"
    return test, f"CASE WHEN {test} THEN CASE {ends} END ELSE {q} END"


def _read_typed(q: str, typ: str) -> tuple[str, str]:
    """The same for a column that has a type."""
    if typ.upper() in FLOAT_TYPES:
        test = NOT_FINITE.format(q)
        return test, f"CASE WHEN {test} THEN NULL ELSE {q} END"
    short = typ.upper().endswith("_NS")
    test, to = (NO_END if short else NO_DAY).format(q, typ), USUAL_TIMES.get(typ.upper(), typ)
    ends = [(f"= CAST('{x}' AS {typ})", day) for x, day in (("infinity", LAST_DAY), ("-infinity", FIRST_DAY))]
    if ZONED_TYPE.search(typ) and not short:
        ends += [(f"BETWEEN CAST('{a}' AS {typ}) AND CAST('{b}' AS {typ})", day) for a, b, day in ((AFTER_LAST, "10000-01-02", LAST_MOMENT), (f"{BEFORE_FIRST} (BC)", FIRST_DAY, FIRST_DAY))]
    ends = " ".join(f"WHEN {q} {when} THEN CAST('{day}' AS {to})" for when, day in ends)
    return test, f"CASE WHEN {test} THEN CASE {ends} END ELSE CAST({q} AS {to}) END"


def _kept(c: Column) -> bool:
    """Reading changed some of its values, which are kept beside it."""
    if (c.strays or c.endless) and not c.aside:
        c.aside = "VARCHAR"
    return bool(c.aside)


def _as_stored(cols: list[Column], fmt: str, text_dates: dict | None) -> list[str]:
    """The columns of Table.every with the text that the source has, for the conditions of the user: where a blank was read as empty in dates that
    are text there, and in a SQLite file, where a number can be compared with '' and a date is always text. And the text of numbers that a source with
    types stores as text, for the SQL that is shown, which reads it (sqlitetext.py)."""
    said = (text_dates or {}).get("mentioned", ())
    for c in cols:
        c.raw = c.name.lower() in said and bool(c.text_date.empties if c.text_date else c.stored or fmt == "sqlite" and c.kind in ("date", "timestamp")) \
            or fmt != "sqlite" and c.stored is not None
    return [f"{qi(c.name)} AS {qi(c.name + RAW)}" for c in cols if c.raw]


def _unread(c: Column) -> str:
    """The values of a text column that messy.py set aside, and infinity among days."""
    v, texts = f"trim({qi(c.name)})", [x for x, _ in c.strays["values"]] if c.strays else []
    tests = [f"{v} IN ({', '.join(map(ql, texts))})"] * bool(texts) + [f"lower({v}) IN ('infinity', '-infinity')"] * c.endless
    return f"CASE WHEN {' OR '.join(tests)} THEN {qi(c.name)} END"


def _not_finite(con, from_sql: str, tests: dict[str, str]) -> dict[str, tuple[list[tuple[str, int]], int]]:
    """tests: for columns of numbers or days, the condition for NaN, infinity or a day that no calendar has. Returns those that hold some: these
    values with their number of rows, and how many other values there are."""
    out, columns = {}, list(tests)
    for start in range(0, len(columns), 100):
        part = columns[start:start + 100]
        row = con.execute(f"SELECT {', '.join(f'count({qi(c)}), count(*) FILTER (WHERE {tests[c]})' for c in part)} FROM {from_sql}").fetchall()[0]
        for c, filled, n in zip(part, row[::2], row[1::2]):
            if n:
                found = con.execute(f"SELECT CAST({qi(c)} AS VARCHAR), count(*) FROM {from_sql} WHERE {tests[c]} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT {SHOWN}").fetchall()
                out[c] = found, filled - n
    return out


def _set_aside(c: Column, found: list[tuple[str, int]], others: int, days: bool, typ: str = "VARCHAR", zoned: bool = False) -> None:
    """NaN, infinite numbers and days that no calendar has are read as empty, and infinity as the last day; the column says so. A few of them
    among many others are a mistake, which values.py reports; but not a day without an end, nor one before the year 1."""
    from .messy import FEW_NUMBERS, MAX_STRAYS, MOSTLY_NUMBERS, ZERO_DAY, no_dates, no_end

    def rows(values) -> int:
        return sum(n for _, n in values)

    def of_them(some) -> str:
        return f"{n_of(rows(some), 'value')} {'is' if rows(some) == 1 else 'are'}"

    def few(some) -> bool:
        return others >= max(FEW_NUMBERS, MOSTLY_NUMBERS * (others + rows(some))) and len(some) <= MAX_STRAYS

    c.aside = typ
    if not days:
        nan = [x for x in found if x[0].lower().endswith("nan")]
        endless = [x for x in found if x not in nan]
        if nan:
            c.nan = True
            c.notes.append(f"{of_them(nan)} NaN (not a number); read as empty")
        if endless:
            c.notes.append(f"{rows(endless):,} of {n_of(others + rows(endless), 'value')} {'is' if rows(endless) == 1 else 'are'} infinite; read as empty")
            if few(endless):
                c.strays = {"what": "numbers", "rows": rows(endless), "of": others + rows(endless), "values": endless, "infinite": True}
        return
    ends = [rows(x for x in found if x[0].lower() == day) for day in ("infinity", "-infinity")]
    c.endless = any(ends)
    c.notes += no_end(*ends)
    moved = {"last": [x for x in found if zoned and x[0].startswith(AFTER_LAST)], "first": [x for x in found if zoned and x[0].startswith(BEFORE_FIRST) and "BC" in x[0]]}
    c.moved = tuple(k for k, some in moved.items() if some)
    for k, some in moved.items():
        if some:
            day, other = (LAST_DAY, "a day later") if k == "last" else (FIRST_DAY, "a day earlier")
            c.notes.append(f"{of_them(some)} {day} in another time zone, and {other} in UTC; read as {day}")
        found = [x for x in found if x not in some]
    c.gaps = sum(ends) < rows(found)
    c.zero_days = rows(x for x in found if x[0].startswith(ZERO_DAY))
    early = [x for x in found if "BC" in x[0]]
    late = [x for x in found if re.match("[0-9]{5}", x[0]) and x not in early]
    none = [x for x in found if x not in early + late and not x[0].lower().endswith("infinity")]
    if early:
        c.notes.append(f"{of_them(early)} before the year 1; read as empty")
    if late:
        c.notes.append(f"{of_them(late)} after the year 9999; read as empty")
    if none:
        c.notes.append(no_dates(rows(none), ", ".join(v for v, _ in none[:2])))
    if (wrong := late + none) and few(wrong):
        c.strays = {"what": "dates", "rows": rows(wrong), "of": others + rows(found) + sum(map(rows, moved.values())), "values": wrong, "late": not none}


def _odd_lines(names: list[str], fmt: str, values: list[str]) -> dict[str, str]:
    """The conditions for lines that are no rows, by kind. values: the trimmed value of each column, as SQL."""
    again = {"csv": "names_again", "excel": "names_again", "sqlite": "names_row"}.get(fmt)  # one imported into a database
    out = {again: filelines.names_again(names, values)} if again else {}
    if fmt in ("csv", "excel"):
        out["empty"] = filelines.empty_line(values)
    return {k: x for k, x in out.items() if x}


def _parquet_kind(db_type: str) -> str:
    t = db_type.upper()
    if t in ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER",
             "UBIGINT", "UHUGEINT"):
        return "integer"
    if t.startswith("DECIMAL"):
        return "integer" if t.endswith(",0)") else "decimal"
    if t in ("FLOAT", "DOUBLE", "REAL"):
        return "decimal"
    if t in ("VARCHAR", "UUID") or t.startswith("ENUM"):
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
    numbers (pandas stores an integer column with gaps as float: 42.0 is customer 42). Other decimals of pandas that
    are all whole, in a column with gaps, are read as the whole numbers they were. NaN, infinite numbers and days that are not in
    a calendar are read as empty, and infinity as the last day. Times that have only seconds or milliseconds become the usual ones."""
    desc = con.execute(f"DESCRIBE SELECT * FROM {from_sql}").fetchall()
    days = {c for c, t, *_ in desc if t.upper().startswith(("DATE", "TIMESTAMP"))}
    ways = {c: _read_typed(qi(c), t) for c, t, *_ in desc if c in days or t.upper() in FLOAT_TYPES}
    odd_ones = _not_finite(con, from_sql, {c: test for c, (test, _) in ways.items()})
    floats = [c for c, t, *_ in desc if t.upper() in FLOAT_TYPES and (id_like_name(c) or source == "pandas DataFrame")]
    whole = set()
    if floats:
        parts = [f"count(*) FILTER (WHERE isfinite({qi(c)}) AND ({qi(c)} <> trunc({qi(c)}) OR abs({qi(c)}) > 1e15)), count(*) FILTER (WHERE isfinite({qi(c)}))"
                 for c in floats]
        n, *row = con.execute(f"SELECT count(*), {', '.join(parts)} FROM {from_sql}").fetchall()[0]
        whole = {c for c, bad, filled in zip(floats, row[::2], row[1::2]) if bad == 0 and (id_like_name(c) or 0 < filled < n)}
    exprs, cols = [], []
    for i, (cname, ctype, *_rest) in enumerate(desc):
        q = qi(cname)
        x = ways[cname][1] if cname in odd_ones else q
        kind = _parquet_kind(ctype)
        idl = kept_as_text(cname)
        col = Column(cname, i, kind, ctype, id_like=idl, declared_type=ctype if len(ctype) <= 100 else ctype[:97] + "...")
        if cname in odd_ones:
            _set_aside(col, *odd_ones[cname], days=cname in days, typ=ctype, zoned=bool(ZONED_TYPE.search(ctype)))
            col.db_type = USUAL_TIMES.get(ctype.upper(), ctype)
        if cname in whole and not idl:
            exprs.append(f"CAST({x} AS BIGINT) AS {q}")
            col.kind, col.db_type = "integer", "BIGINT"
        elif cname in whole:
            exprs.append(f"CAST(CAST({x} AS BIGINT) AS VARCHAR) AS {q}")
            col.kind, col.db_type = "integer", "VARCHAR"
            col.text_reason = "the name looks like an identifier or code (whole numbers stored as decimals)"
        elif kind == "integer" and idl:
            exprs.append(f"CAST({q} AS VARCHAR) AS {q}")
            col.db_type = "VARCHAR"
            col.text_reason = "the name looks like an identifier or code"
        elif ctype.upper() == "UUID" or ctype.upper().startswith("ENUM"):
            exprs.append(f"CAST({q} AS VARCHAR) AS {q}")
            col.db_type = "VARCHAR"
        elif ctype.upper() in ("TIMESTAMP_S", "TIMESTAMP_MS") and x == q:
            exprs.append(f"CAST({q} AS TIMESTAMP) AS {q}")
            col.db_type = "TIMESTAMP"
        else:
            exprs.append(q if x == q else f"{x} AS {q}")
        if exprs[-1] != q:
            col.read_expr = exprs[-1].rsplit(" AS ", 1)[0]
        cols.append(col)
    texts = [c for c in cols if c.kind == "text" and c.db_type == "VARCHAR" and not c.id_like and not c.read_expr]
    if texts:
        from .messy import mostly_dates, read_text_dates, read_text_numbers

        look = list(zip(*con.execute(f"SELECT {', '.join(qi(c.name) for c in texts)} FROM {from_sql} LIMIT 1000").fetchall()))
        read_text_dates(con, from_sql, [c for c, seen in zip(texts, look) if mostly_dates(seen)],
                        **(text_dates or {"keep": set(), "mentioned": set()}))
        read_text_numbers(con, from_sql, [(c, seen) for c, seen in zip(texts, look or [()] * len(texts)) if not c.dateish], **(text_dates or {"keep": set()}))
        for c in texts:
            if c.text_date or c.stored:
                exprs[c.position] = f"{c.read_expr} AS {qi(c.name)}"
    more = [f"{f'CASE WHEN {ways[c.name][0]} THEN {qi(c.name)} END' if c.name in odd_ones else _unread(c)} AS {set_aside(c)}" for c in cols if _kept(c)] + _as_stored(cols, fmt, text_dates)
    behind = ident + "_all" if more else ident
    con.execute(f"CREATE VIEW {qi(behind)} AS SELECT {', '.join(exprs + more)} FROM {from_sql}")
    if more:
        con.execute(f"CREATE VIEW {qi(ident)} AS SELECT {', '.join(qi(c.name) for c in cols)} FROM {qi(behind)}")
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
    return Table(name=name, ident=ident, source=source, format=fmt, columns=cols, row_count=vals["n_rows"], aside=behind if more else None)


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


def _readable(con, frame):
    """A pandas DataFrame with the columns that DuckDB cannot read (periods, intervals, complex numbers, broken characters) as what pandas writes for
    them."""
    out = []
    for i in range(frame.shape[1]):
        s = frame.iloc[:, i].reset_index(drop=True)
        for change in (lambda s: s, lambda s: s.astype(object), lambda s: [None if gone else str(v).encode("utf-8", "replace").decode() for v, gone in zip(s, s.isna())]):
            one = type(frame)({"x": change(s)})
            try:
                con.register("reg_one", one)
                con.execute("SELECT count(x) FROM reg_one").fetchall()
                break
            except duckdb.Error:
                continue
        out.append(one["x"])
    con.unregister("reg_one")
    result = type(frame)(dict(enumerate(out)))
    result.columns = frame.columns
    return result


def load_frames(frames: dict, mentioned: set | None = None, as_text: set | None = None) -> Database:
    """In-memory tables (pandas or Polars DataFrames, Arrow tables), by table name, into a fresh DuckDB.
    The values are copied once, so the caller's objects are only read."""
    if not frames:
        raise InputError("No DataFrames given: pass {'table_name': dataframe, ...}")
    con = connect()
    db = Database(con=con, path="(in memory)", kind="dataframe", read=ReadOptions(mentioned=mentioned or set(), as_text=as_text or set()))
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
        if label == "pandas DataFrame" and any(n is not None for n in obj.index.names):  # a named index is a column the user meant to keep
            new = [i for i, n in enumerate(obj.index.names) if n not in obj.columns]
            obj = obj.reset_index(level=new) if new else obj
        if label == "Polars LazyFrame":
            obj = obj.collect()
        ident = f"t{len(db.tables)}"
        src = f"src_{ident}"
        reg = f"reg_{ident}"
        try:
            try:
                con.register(reg, obj)
                con.execute(f"CREATE TABLE {qi(src)} AS SELECT * FROM {qi(reg)}")
            except duckdb.Error:
                if label != "pandas DataFrame" or not obj.shape[1]:
                    raise
                con.register(reg, _readable(con, obj))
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
    if isinstance(v, bytes):  # a picture or a document: enough to tell it from others
        s = v.hex() if len(v) <= 1000 else f"{v[:32].hex()}...{hashlib.sha1(v).hexdigest()}"
    elif isinstance(v, float):
        s = str(int(v)) if (id_like and v.is_integer()) else repr(v)
    else:
        s = str(v)
    return '"' + s.replace('"', '""') + '"'


# the tables that a virtual table keeps its data in, named like it with one of these behind
INNER = {"fts5": ("data", "idx", "content", "docsize", "config"), "fts4": ("content", "segments", "segdir", "docsize", "stat"),
         "fts3": ("content", "segments", "segdir"), "rtree": ("node", "parent", "rowid")}


def _inner_tables(tables: list[tuple[str, str]]) -> dict[str, list[str]]:
    """The virtual tables of a SQLite file (name, SQL) that keep their data in tables of their own, and which these are."""
    names, out = {n.lower(): n for n, _ in tables}, {}
    for name, sql in tables:
        m = re.match(r"\s*CREATE\s+VIRTUAL\s+TABLE\b.*?\bUSING\s+(\w+)", sql or "", re.I | re.S)
        if m and (found := [names[x] for end in INNER.get(m[1].lower(), ()) if (x := f"{name}_{end}".lower()) in names]):
            out[name] = found
    return out


def _load_sqlite(db: Database, path: Path, tmp: Path) -> None:
    try:
        src = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise InputError(f"Cannot open SQLite file {path}: {exc}") from exc
    try:
        tables = src.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
        inner = _inner_tables(tables)
        for name, its in inner.items():
            db.skipped.append({"file": ", ".join(its), "reason": f"the inner tables of {name}, which is read itself"})
        names = [n for n, _ in tables if not any(n in its for its in inner.values())]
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
                db.unread(tname, f"could not be read: {short_error(exc)}")
    except sqlite3.DatabaseError as exc:
        raise InputError(f"Cannot read SQLite file {path}: {exc}") from exc
    finally:
        src.close()


def plain_csv(path: Path, columns: list[str], longest: int = 0) -> str:
    """The read_csv call for a file written by csv_cell: no header, everything quoted, empty means null. longest: the
    longest line in bytes, when it is known."""
    spec = "{" + ", ".join(f"{ql(n)}: 'VARCHAR'" for n in columns) + "}"
    size = f", max_line_size={longest + 100}, buffer_size={4 * longest + 1000}" if longest >= 1_900_000 else ""  # 2 MB is the default
    return (f"read_csv({ql(str(path))}, columns={spec}, header=false, delim=',', quote='\"', escape='\"', "
            f"allow_quoted_nulls=false, auto_detect=false, strict_mode=false{size})")


codecs.register_error("rp-1252", lambda e: (e.object[e.start:e.end].decode("cp1252", "replace"), e.end))


def _write_rows(src: sqlite3.Connection, tname: str, csv_path: Path, id_flags: list[bool]) -> int:
    """All rows of a SQLite table as text, for plain_csv. Returns the length of the longest line."""
    longest = 0
    with open(csv_path, "w", encoding="utf-8", errors="replace", newline="") as f:
        cur = src.execute(f"SELECT * FROM {qi(tname)}")
        while batch := cur.fetchmany(5000):
            lines = [",".join(csv_cell(v, id_flags[j]) for j, v in enumerate(row)) + "\n" for row in batch]
            longest = max(longest, *map(len, lines))
            f.write("".join(lines))
    return longest


def _load_sqlite_table(db: Database, src: sqlite3.Connection, tname: str, tmp: Path) -> None:
    from .sqlitetext import free_columns, like_a_text_file, look_at_numbers

    # generated columns are only in table_xinfo, which also names those that SELECT * leaves out (1), and is not in SQLite before 3.26
    info = [r[:6] for r in src.execute(f"PRAGMA table_xinfo({qi(tname)})").fetchall() if r[6] != 1] \
        or src.execute(f"PRAGMA table_info({qi(tname)})").fetchall()
    col_names = [r[1] for r in info]
    declared = {r[1]: (r[2] or "") for r in info}
    linked = db.text_dates(tname)["keep"]
    imported = like_a_text_file(info, bool(linked))
    hints = {n: "imported" if imported else h for n, d in declared.items() if (h := affinity_hint(d))}
    pk = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
    ident = f"t{len(db.tables)}"
    csv_path = tmp / f"{ident}.csv"
    id_flags = [id_like_name(n) for n in col_names]
    try:
        longest = _write_rows(src, tname, csv_path, id_flags)
    except sqlite3.OperationalError as exc:
        if "decode" not in str(exc).lower():
            raise
        src.text_factory = lambda b: b.decode("utf-8", "rp-1252")  # a program wrote the bytes of another encoding
        try:
            longest = _write_rows(src, tname, csv_path, id_flags)
        finally:
            src.text_factory = str
        db.warnings.append(f"{tname} holds text that is not in UTF-8 and was read as Windows-1252; if accented letters look wrong, the program "
                           f"that wrote it used another encoding")
    table = table_from_text(db, plain_csv(csv_path, col_names, 4 * longest), ident, tname, tname, "sqlite", hints, declared,
                            csv_path.stat().st_size, free_columns(declared, imported, linked))
    table.imported = imported
    look_at_numbers(src, table, tname)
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
