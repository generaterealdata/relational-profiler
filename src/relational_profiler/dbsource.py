"""Read a database on a server, without writing to it, into the same in-memory DuckDB tables as files. The engines
themselves are in servers.py, sqlserver.py and oracle.py.

Rules that matter (people run this against staging and production):
- The session is read-only (SQL Server has no such sessions: only SELECT statements are sent) and every statement has
  a time limit. Nothing is created or written on the server: no temporary tables, no cursors that outlive a statement,
  no SET outside the session.
- Sizes come from the database's own statistics before anything is read. Tables above `max_rows` are not read
  unless the user asks for `--full` or `--sample N`.
- Rows are streamed in batches into a local temporary file, then into DuckDB; the whole table is never held in
  Python memory.
- The password never appears in any output: URLs are shown with `***`, and every message that leaves this module
  goes through `redact()`.
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .util import n_of
from .loader import Database, DeclaredFK, InputError, ReadOptions, typed_from_raw, connect, qi, ql
from .names import id_like_name
from .servers import INT_TYPES, MySQL, Postgres, Rel, Server, cell

SCHEMES = {"postgresql": "postgresql", "postgres": "postgresql", "postgresql+psycopg": "postgresql",
           "mysql": "mysql", "mysql+pymysql": "mysql", "mariadb": "mysql", "mariadb+pymysql": "mysql",
           "sqlserver": "sqlserver", "mssql": "sqlserver", "mssql+pymssql": "sqlserver",
           "oracle": "oracle", "oracle+oracledb": "oracle"}
EXAMPLE_URLS = ("postgresql://user@host/dbname, mysql://user@host/dbname, sqlserver://user@host/dbname or "
                "oracle://user@host/service")
DEFAULT_TIMEOUT = 60  # seconds, per statement
DEFAULT_MAX_ROWS = 5_000_000  # estimated rows above which a table needs --full or --sample
PAUSE = 10  # seconds without a question, after which the session is looked at before it is used again

# Secrets seen in this process; redact() takes them out of any text.
_SECRETS: set[str] = set()


def is_url(text) -> bool:
    return isinstance(text, str) and bool(re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", text))


SHORT_SECRET = 6  # a shorter password is only replaced where it stands alone, so "p" does not eat every "p"


def forget_secrets() -> None:
    """Start a new run: forget the passwords of earlier runs in this process."""
    _SECRETS.clear()


def redact(text: str) -> str:
    """Take every known password out of a text (also in URL-encoded form)."""
    if not isinstance(text, str):
        text = str(text)
    for s in sorted(_SECRETS, key=len, reverse=True):
        if not s:
            continue
        if len(s) >= SHORT_SECRET:
            text = text.replace(s, "***")
        else:
            text = re.sub(r"(?<![A-Za-z0-9])" + re.escape(s) + r"(?![A-Za-z0-9])", "***", text)
    # a URL with a password we were never told about
    return re.sub(r"(://[^:/@\s]*:)[^@\s]+@", r"\1***@", text)


@dataclass
class DbUrl:
    engine: str  # postgresql, mysql, sqlserver or oracle
    user: str | None
    password: str | None = field(repr=False)
    host: str
    port: int | None
    database: str | None
    options: dict

    def safe(self) -> str:
        """The URL with the password replaced by ***."""
        auth = ""
        if self.user:
            auth = self.user + (":***" if self.password else "") + "@"
        port = f":{self.port}" if self.port else ""
        db = f"/{self.database}" if self.database else ""
        return f"{self.engine}://{auth}{self.host}{port}{db}"


def parse_url(url: str) -> DbUrl:
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*)://", url)
    scheme = m.group(1).lower() if m else ""
    if scheme not in SCHEMES:
        raise InputError(f"Not a database URL this tool reads: {redact(url.split('://')[0])}://... "
                         f"Use {EXAMPLE_URLS}")
    parts = urlsplit(url)
    password = unquote(parts.password) if parts.password else None
    if password:
        _SECRETS.add(password)
        _SECRETS.add(parts.password)  # as written, maybe %-encoded
    try:
        port = parts.port
    except ValueError:
        raise InputError(f"The port in {redact(url)} is not a number") from None
    return DbUrl(
        engine=SCHEMES[scheme],
        user=unquote(parts.username) if parts.username else None,
        password=password,
        host=parts.hostname or "localhost",
        port=port,
        database=unquote(parts.path.lstrip("/")) or None,
        options={k: v[-1] for k, v in parse_qs(parts.query).items()},
    )


def url_from_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise InputError(f"--url-env {name}: the environment variable {name} is not set")
    return value


@dataclass
class DbOptions:
    schemas: list[str] | None = None  # None: every schema of the user's own (not system schemas)
    sample: int | None = None  # read at most this many rows per table
    full: bool = False  # read tables above max_rows in full
    max_rows: int = DEFAULT_MAX_ROWS
    timeout: int = DEFAULT_TIMEOUT  # seconds per statement
    sample_method: str = "first"  # first: the first N rows; random: TABLESAMPLE SYSTEM / random key ranges
    progress: object = None  # progress.Steps
    ignore: object = None  # callable(table name) -> True: not read at all (ignore.tables of the links file)
    mentioned: set = field(default_factory=set)  # the words in the user's own conditions, in lower case


def _text_hint(declared: str) -> str | None:
    d = declared.lower()
    if d in ("raw(16)", "binary(16)"):  # how GUIDs are stored where there is no type for them
        return "text"
    if d in ("bit", "bit(1)", "binary_double", "binary_float"):  # true or false; Oracle's numbers
        return None
    if d.startswith("set(") or any(k in d for k in ("char", "text", "uuid", "json", "enum", "citext", "inet", "cidr", "macaddr", "clob",
                            "uniqueidentifier", "xml", "geography", "geometry", "hierarchyid", "rowid")):
        return "text"
    if any(k in d for k in ("bytea", "blob", "binary", "bit", "raw", "image", "rowversion", "bfile")):
        return "other"
    return None


# ---------------------------------------------------------------- loading

def open_server(url: str, opts: DbOptions):
    u = parse_url(url)
    try:
        if u.engine == "sqlserver":
            from .sqlserver import SQLServer as engine
        elif u.engine == "oracle":
            from .oracle import Oracle as engine
        else:
            engine = Postgres if u.engine == "postgresql" else MySQL
        return u, engine(u, opts)
    except InputError:
        raise
    except Exception as exc:  # noqa: BLE001 - every driver error becomes a plain, redacted message
        raise InputError(f"Cannot connect to {u.safe()}: {_driver_message(exc)}") from None


def _driver_message(exc: Exception) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    if getattr(exc, "args", None) and isinstance(exc.args, tuple) and len(exc.args) == 2 and \
            isinstance(exc.args[0], int):
        said = exc.args[1]  # PyMySQL and pymssql: (code, message)
        said = said.decode("utf-8", "replace") if isinstance(said, bytes) else str(said)
        text = f"{said.split('DB-Lib error message')[0].strip()} (error {exc.args[0]})"
    text = re.sub(r"\s*Help: https?://\S+", "", text)
    return redact(" ".join(text.split()))[:400]


def load_database(url: str, opts: DbOptions | None = None) -> Database:
    """Read the user's tables of a database on a server into a fresh in-memory DuckDB."""
    opts = opts or DbOptions()
    if opts.sample is not None and opts.sample < 1:
        raise InputError("--sample must be 1 or more")
    u, server = open_server(url, opts)
    con = connect()
    db = Database(con=con, path=u.safe(), kind=u.engine, read=ReadOptions(mentioned=opts.mentioned))
    db.server = server.server
    db.database = server.database or u.database
    db.notes += server.notes
    try:
        rels = server.relations(opts.schemas)
        if opts.schemas:
            found = {r.schema.lower() for r, _ in rels}
            missing = [s for s in opts.schemas if s.lower() not in found]
            if missing:
                raise InputError(f"--schema: no tables in {', '.join(missing)}")
        tables = []
        for rel, can_read in rels:
            label = f"{rel.schema}.{rel.name}"
            if rel.kind == "view":
                db.skipped.append({"file": label, "reason": "a view, not a table (views are not profiled)"})
            elif rel.kind == "history":
                db.skipped.append({"file": label, "reason": "the history of a temporal table"})
            elif not can_read:
                db.skipped.append({"file": label, "reason": "no permission to read it"})
            else:
                tables.append(rel)
        one_schema = len({r.schema for r in tables}) <= 1
        names = {(r.schema, r.name): (r.name if one_schema else f"{r.schema}.{r.name}") for r in tables}
        db.server_names = {names[(r.schema, r.name)]: (r.schema, r.name) for r in tables
                           if r.schema != server.default_schema}
        if opts.ignore:
            kept = []
            for r in tables:
                if opts.ignore(names[(r.schema, r.name)]) or opts.ignore(f"{r.schema}.{r.name}"):
                    db.skipped.append({"file": names[(r.schema, r.name)], "reason": "ignored in relational-profiler.yml"})
                else:
                    kept.append(r)
            tables = kept
        big = [r for r in tables if r.estimate and r.estimate > opts.max_rows]
        if big and not opts.full and opts.sample is None:
            listing = ", ".join(f"{names[(r.schema, r.name)]} (about {n_of(r.estimate, 'row')})" for r in big[:10])
            raise InputError(
                f"{len(big)} table{'s are' if len(big) != 1 else ' is'} larger than {n_of(opts.max_rows, 'row')}, by the "
                f"database's own statistics: {listing}. Reading {'them' if len(big) != 1 else 'it'} in full can take "
                f"a long time and load the server. Add --sample N to read the first N rows of each table, or --full "
                f"to read everything.")
        keys = server.keys(opts.schemas)
        for kind, ks, kt, cols, rs, rt, rcols in keys:
            if kind != "p":
                for table, columns in ((names.get((ks, kt)), cols), (names.get((rs, rt)), rcols)):
                    db.link_columns |= {(table.lower(), c.lower()) for c in columns or [] if table and c}
        int_pk = _int_primary_keys(keys, tables)
        if opts.sample_method not in ("first", "random"):
            raise InputError("--sample-method must be first or random")
        with tempfile.TemporaryDirectory(prefix="relational-profiler-") as tmp:
            sizes = [min(r.estimate or 1, opts.sample or r.estimate or 1) * len(r.columns) for r in tables]
            for i, rel in enumerate(tables):
                name = names[(rel.schema, rel.name)]
                if opts.progress:
                    about = f"about {n_of(rel.estimate, 'row')}" if rel.estimate else "size unknown"
                    how = (f", {'first' if opts.sample_method == 'first' else 'a random'} {n_of(opts.sample, 'row')}"
                           if opts.sample and (not rel.estimate or rel.estimate > opts.sample) else "")
                    opts.progress.part(sum(sizes[:i]), sum(sizes), name, sizes[i])
                    opts.progress.say(f"Reading {name} ({about}{how})")
                try:
                    _read_table(db, server, rel, name, Path(tmp), opts, int_pk.get((rel.schema, rel.name)))
                except (*server.errors, ValueError, OverflowError) as exc:  # the last two: a driver that has no Python value for one of the server
                    db.unread(name, f"could not be read: {_driver_message(exc)}")
                    _recover(server)
        _add_keys(db, keys, names)
    except InputError:
        con.close()
        server.close()
        raise
    except Exception as exc:
        con.close()
        server.close()
        if isinstance(exc, server.errors):
            raise InputError(f"Reading {u.safe()} failed: {_driver_message(exc)}") from None
        raise
    if not db.tables:
        con.close()
        server.close()
        detail = "; ".join(f"{s['file']}: {s['reason']}" for s in db.skipped[:10])
        raise InputError(f"No tables could be read from {u.safe()}" + (f" ({detail})" if detail else "") + ".")
    # The read-only session stays open for lookups of sampled tables; profile() closes it.
    db.remote = Remote(server, {names[(r.schema, r.name)]: r for r in tables})
    return db


def _int_primary_keys(keys, tables) -> dict:
    """(schema, table) -> the primary key column, for single-column whole-number primary keys."""
    by = {(r.schema, r.name): r for r in tables}
    out = {}
    for kind, s, t, cols, *_ in keys:
        if kind == "p" and len(cols) == 1 and (s, t) in by:
            if by[(s, t)].column(cols[0]).type.lower().startswith(INT_TYPES):
                out[(s, t)] = cols[0]
    return out


class Remote:
    """Lookups on the server, in the same session and with the same time limit, for tables that were read as a sample:
    is a value in the parent key? Each lookup goes through an index; without one, nothing is asked."""

    where = "on the server"

    def __init__(self, server: Server, rels: dict[str, Rel]):
        self.server, self.rels = server, rels
        self._index: dict[str, list[list[str]]] = {}
        self._asked = time.monotonic()

    def _awake(self) -> Server:
        """The server, for a question that may come long after the last one."""
        last, self._asked = self._asked, time.monotonic()
        if self._asked - last > PAUSE:
            self.server.awake()
        return self.server

    def _indexes(self, table: str) -> list[list[str]] | None:
        """None when the server cannot say: then the lookup that follows fails, too, and says why."""
        if table not in self._index:
            try:
                self._index[table] = self._awake().index_columns(self.rels[table])
            except self.server.errors:
                _recover(self.server)
                return None
        return self._index[table]

    def has_index(self, table: str, column: str) -> bool:
        return self.has_index_on(table, [column])

    def has_index_on(self, table: str, columns: list[str]) -> bool:
        """An index whose first columns are exactly these (in any order)."""
        indexes = self._indexes(table)
        return indexes is None or any(set(cols[:len(columns)]) == set(columns) for cols in indexes)

    def lookup(self, table: str, column: str, values: list[str]) -> set[str]:
        """The values that the server finds in table.column."""
        return {t[0] for t in self.lookup_tuples(table, [column], [(v,) for v in values])}

    def lookup_tuples(self, table: str, columns: list[str], tuples: list, twice: bool = False) -> set[tuple]:
        """The combinations of values that the server finds in table(columns); twice: in more than one row."""
        try:
            return self._awake().find(self.rels[table], columns, [tuple(t) for t in tuples], twice)
        except self.server.errors as exc:
            _recover(self.server)
            raise LookupFailed(_driver_message(exc)) from None

    def query(self, sql: str, most: int):
        """What a SELECT of the report gives: the names of its columns, then its rows. LookupFailed when the server cannot answer."""
        try:
            yield from self._awake().query(sql, most)
        except (*self.server.errors, ValueError, OverflowError) as exc:  # the last two: see load_database
            _recover(self.server)
            raise LookupFailed(_driver_message(exc)) from None

    def index_suggestion(self, table: str, columns: list[str]) -> str:
        return self.server.index_suggestion(self.rels[table], columns)

    def close(self) -> None:
        self.server.close()


class LookupFailed(Exception):
    """A question to the server failed (time limit, permissions); the message is already redacted."""


def _recover(server: Server) -> None:
    """Make the session usable again after a failed statement, so the next table can be read."""
    try:
        server.recover()
    except Exception:  # noqa: BLE001
        pass


def _fetch(server: Server, rel: Rel, path: Path, most: int | None, at_random: bool, pk: str | None) -> tuple[int, str | None, str | None]:
    """Write the rows of a table to a file, at most so many of them. Returns how many, and when the table has more: how they were picked
    ("first" or "random"), with a note. The server's own count of the rows can be old, or a guess, so it never says that these were all:
    the first rows are asked for with one row more than wanted, and then it is certain."""
    def save(batches) -> int:
        n = 0
        with open(path, "w", encoding="utf-8", newline="") as f:
            for batch in batches:
                f.write("".join(",".join(cell(v) for v in row) + "\n" for row in (batch[:max(0, most - n)] if most else batch)))
                n += len(batch)
        return n

    note = None
    if at_random and (rel.estimate or 0) > most:
        rows, note = server.random_sample(rel, most, pk)
        if rows is not None:
            return save(rows), "random", note
    n = save(server.stream(rel, most and most + 1))
    if not most or n <= most:
        return n, None, None
    if (rel.estimate or 0) <= most:
        rel.estimate = None  # wrong, so nobody knows the size
        if at_random:
            rows, note = server.random_sample(rel, most, pk)
            if rows is not None:
                return save(rows), "random", note
    return most, "first", note


def _read_table(db: Database, server: Server, rel: Rel, name: str, tmp: Path, opts: DbOptions, pk: str | None = None) -> None:
    declared = {c.name: c.type for c in rel.columns}
    hints = {c.name: h for c in rel.columns if (h := _text_hint(c.type))}
    ident = f"t{len(db.tables)}"
    csv_path = tmp / f"{ident}.csv"
    how = opts.sample, bool(opts.sample) and opts.sample_method == "random", pk
    try:
        n, picked, note = _fetch(server, rel, csv_path, *how)
    except (ValueError, OverflowError):
        if not server.days_as_text(rel):
            raise
        _recover(server)
        n, picked, note = _fetch(server, rel, csv_path, *how)
    raw = f"raw_{ident}"
    columns = "{" + ", ".join(f"{ql(c)}: 'VARCHAR'" for c in declared) + "}"
    db.con.execute(
        f"CREATE TEMP TABLE {qi(raw)} AS SELECT * FROM read_csv({ql(str(csv_path))}, columns={columns}, "
        f"header=false, delim=',', quote='\"', escape='\"', allow_quoted_nulls=false, auto_detect=false, "
        f"strict_mode=false)"
    )
    csv_path.unlink()
    if db.kind == "oracle":  # its DATE also holds a time; when that is midnight in every row, the column holds dates
        for c in (qi(c.name) for c in rel.columns if c.type == "DATE"):
            if db.con.execute(f"SELECT bool_and({c} LIKE '% 00:00:00' OR {c} LIKE '% 00:00:00 BC') FROM {qi(raw)}").fetchone()[0]:
                db.con.execute(f"UPDATE {qi(raw)} SET {c} = replace({c}, ' 00:00:00', '')")
    if db.kind == "mysql":  # what most programs use its BIT(1) for
        for c in (qi(c.name) for c in rel.columns if c.type.lower() == "bit(1)"):
            db.con.execute(f"UPDATE {qi(raw)} SET {c} = CASE {c} WHEN '01' THEN 'true' WHEN '00' THEN 'false' ELSE {c} END")
    fmt = db.kind
    table = typed_from_raw(db.con, raw, ident, name, f"{rel.schema}.{rel.name}", fmt, text_hint=hints,
                            declared=declared, text_dates=db.text_dates(name, whole=picked is None))
    for c in table.columns:  # the database's types say more than the values about what is an identifier
        if not c.id_like and id_like_name(c.name):
            c.id_like = True
        d = rel.column(c.name)
        c.nullable, c.default, c.comment, c.loose_text = d.nullable, d.default, d.comment, d.loose
    table.comment = rel.comment
    table.estimated_rows = rel.estimate
    if picked:
        table.sampled = {"rows_read": n, "estimated_rows": rel.estimate, "method": picked, "note": note}
    db.tables.append(table)


def _add_keys(db: Database, keys, names: dict) -> None:
    read = {t.name for t in db.tables}
    for kind, s, t, cols, rs, rt, rcols in keys:
        name = names.get((s, t))
        if name not in read:
            continue
        table = db.table(name)
        if kind == "p":
            table.declared_pk = list(cols)  # more than one column: checked by composite.py
            continue
        parent = names.get((rs, rt))
        if parent not in read:
            db.warnings.append(f"Declared foreign key {name}({', '.join(cols)}) points to {rs}.{rt}, which was not "
                               f"read (another schema, or skipped); not checked.")
            continue
        db.declared_fks.append(DeclaredFK(child_table=name, child_columns=list(cols), parent_table=parent,
                                          parent_columns=list(rcols)))
