"""The database servers: one class per engine, all with the same methods, so the rest of the code does not care which
one it talks to. PostgreSQL and MySQL / MariaDB are here, SQL Server and Oracle in modules of their own.

Every class opens one session that only reads, gives every statement a time limit, and never leaves anything behind on
the server.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import json
import re
import time
from contextlib import closing
from dataclasses import dataclass, field
from typing import NamedTuple

from .loader import InputError

BATCH = 10_000  # rows fetched at a time
LOOKUP_BATCH = 1_000  # values per lookup query on the server
TUPLE_BATCH = 500  # combinations per lookup query
PG_SYSTEM_SCHEMAS = ("pg_catalog", "information_schema")
CHAR = 18  # the number of PostgreSQL's type "char": one byte, in its own tables
MYSQL_SYSTEM_SCHEMAS = ("mysql", "sys", "information_schema", "performance_schema")
FIRST_ROWS = "first rows"  # how the note starts when a random sample was asked for, and the first rows had to be taken
TOO_SMALL = f"{FIRST_ROWS}: the table is too small to pick random pages from"
INT_TYPES = ("int", "serial", "integer", "smallint", "bigint", "tinyint", "mediumint")
IDLE_LIMIT = 600_000  # milliseconds after which PostgreSQL ends a session that asks nothing: this computer may be asleep


class ColumnDef(NamedTuple):
    """A column as the database declares it."""
    name: str
    type: str
    nullable: bool = True
    default: str | None = None
    comment: str | None = None
    loose: bool = False  # the server compares its text without regard to case and trailing spaces


@dataclass
class Rel:
    schema: str
    name: str
    kind: str  # table or view
    estimate: int | None  # rows, by the server's own statistics
    comment: str | None = None
    columns: list[ColumnDef] = field(default_factory=list)

    def column(self, name: str) -> ColumnDef:
        return next(c for c in self.columns if c.name == name)


class TimeUp(Exception):
    """A statement took longer than --timeout while its rows were being read."""


# ---------------------------------------------------------------- values

def cell(v) -> str:
    """A value as a CSV cell; None stays an unquoted empty cell (NULL), everything else is quoted text."""
    if v is None:
        return ""
    if isinstance(v, bool):
        s = "true" if v else "false"
    elif isinstance(v, (bytes, bytearray, memoryview)):
        s = bytes(v).hex()
    elif isinstance(v, _dt.datetime):
        if v.tzinfo is not None:
            v = v.astimezone(_dt.timezone.utc).replace(tzinfo=None)
        s = v.isoformat(sep=" ")
    elif isinstance(v, (_dt.date, _dt.time)):
        s = v.isoformat()
    elif isinstance(v, float):
        s = repr(v)
    elif isinstance(v, decimal.Decimal):
        s = format(v, "f")  # never 1E+2
    elif isinstance(v, _dt.timedelta):  # the TIME of MySQL, from -838:59:59 to 838:59:59; Python would write -1 day, 23:00:00
        minutes, seconds = divmod(abs(v), _dt.timedelta(minutes=1))
        s = f"{'-' * (v < _dt.timedelta(0))}{minutes // 60:02d}:{minutes % 60:02d}:{seconds.seconds:02d}" + (f".{seconds.microseconds:06d}" if seconds.microseconds else "")
    elif isinstance(v, (dict, list, tuple)):
        s = json.dumps(v, default=str, ensure_ascii=False)
    else:
        s = str(v)
    return '"' + s.replace('"', '""') + '"'


def plain(v) -> str:
    """A server value as the same text the loaded tables hold (the cell without its quotes)."""
    c = cell(v)
    return c[1:-1].replace('""', '"') if c.startswith('"') else c


def castable(values: list[str], col_type: str) -> list:
    """Only values that can be of the key's type: a text value is never in a whole-number key, and sending it would
    make the server's cast fail."""
    t = col_type.lower()
    if any(t.startswith(x) or x + " " in t or t == x for x in INT_TYPES) and "point" not in t:
        return [int(v) for v in values if re.fullmatch(r"[+-]?[0-9]{1,18}", v.strip())]
    if t.startswith("uuid"):
        return [v for v in values if re.fullmatch(r"[0-9a-fA-F-]{32,36}", v.strip())]
    if t == "date":
        return [v for v in values if _is_date(v)]
    return list(values)


def _is_date(v: str) -> bool:
    try:
        return bool(_dt.date.fromisoformat(v.strip()[:10]))
    except ValueError:
        return False


def again(names: str, twice: bool) -> str:
    """The end of a lookup (Server.find) for what is in more than one row."""
    return f" GROUP BY {names} HAVING COUNT(*) > 1" if twice else ""


def matched(tuples: list[tuple], hits: list[tuple], loose: list[bool]) -> set[tuple]:
    """The input tuples among the rows a server returned. In a loose column the server found a value even when it is
    written with other capitals or trailing spaces."""
    def norm(t):
        return tuple(v.rstrip(" ").casefold() if soft else v for v, soft in zip(t, loose))

    keys = {norm(tuple(plain(x) for x in h)) for h in hits}
    return {t for t in tuples if norm(t) in keys}


_QUOTED = re.compile(r"""\[(?:[^\]]|\]\])*\]|"(?:[^"]|"")*"|'(?:[^']|'')*'""")
_NOT_READING = re.compile(r"\b(INTO|INSERT|UPDATE|DELETE|MERGE|EXEC|EXECUTE|CALL|CREATE|ALTER|DROP|TRUNCATE|GRANT|REVOKE|"
                          r"DBCC|BACKUP|LOCK|BEGIN|DECLARE)\b|;", re.I)


def only_select(sql: str) -> str:
    """The statement, if it is one SELECT (WITH ... SELECT is one) and nothing else; every statement for a server without read-only
    sessions goes through here."""
    bare = _QUOTED.sub(" ", sql)
    if not re.match(r"\s*(SELECT|WITH\b.*\bSELECT)\b", bare, re.I | re.S) or _NOT_READING.search(bare):
        raise AssertionError(f"relational-profiler only sends SELECT statements, not: {bare[:80]}")
    return sql


class Server:
    """What every engine offers. A subclass sets errors (its driver's exceptions), server (name and version),
    database and default_schema, and fills in the queries. It reads the URL before it loads its driver, so a mistake in
    the URL is reported without anything to install."""

    kind = ""
    errors: tuple = ()
    server = ""
    database: str | None = None
    default_schema: str | None = None
    notes: tuple = ()  # what the report should say about how the data was read
    alive = "SELECT 1"

    def ident(self, name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    def full_name(self, rel: Rel) -> str:
        return f"{self.ident(rel.schema)}.{self.ident(rel.name)}"

    def all(self, sql, args=None) -> list[tuple]:
        with self.con.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall()

    def one(self, sql, args=None):
        rows = self.all(sql, args)
        return rows[0] if rows else None

    def relations(self, schemas) -> list[tuple[Rel, bool]]:
        """Every table and view that is not the system's, and whether it may be read."""
        raise NotImplementedError

    def keys(self, schemas) -> list[tuple]:
        """[(kind 'p'|'f', schema, table, [cols], ref_schema, ref_table, [ref_cols])]"""
        raise NotImplementedError

    def stream(self, rel: Rel, limit: int | None):
        """The rows in batches: all, or the first `limit`."""
        raise NotImplementedError

    def random_sample(self, rel: Rel, n: int, pk: str | None):
        """(batches, note): about n random rows, without reading the whole table; batches is None when it has to be the first rows, and
        the note says why. pk: a whole-number primary key. Without rel.estimate nobody knows how large the table is."""
        raise NotImplementedError

    def days_as_text(self, rel: Rel) -> bool:
        """The driver has no Python value for one of the days in a table: from now on they come as text. False when there is no such way, or it was
        tried already."""
        return False

    def query(self, sql: str, most: int):
        """A SELECT of the report: the names of its columns, then its rows one by one; more than `most` need not come."""
        raise NotImplementedError

    def index_columns(self, rel: Rel) -> list[list[str]]:
        """The columns of each index, in order."""
        raise NotImplementedError

    def find(self, rel: Rel, columns: list[str], tuples: list[tuple], twice: bool = False) -> set[tuple]:
        """The tuples (of text) that are in rel(columns), or in it more than once, looked up through an index."""
        raise NotImplementedError

    def index_suggestion(self, rel: Rel, columns: list[str]) -> str:
        """The CREATE INDEX statement that would let the server answer a lookup. A suggestion for the user: this tool
        never runs it."""
        name = re.sub(r"[^A-Za-z0-9_]", "_", f"idx_{rel.name}_{'_'.join(columns)}")[:64]
        return f"CREATE INDEX {self.ident(name)} ON {self.full_name(rel)} ({', '.join(map(self.ident, columns))});"

    def _connect(self) -> None:
        """Open self.con, a session that only reads and gives every statement a time limit."""
        raise NotImplementedError

    def _begin(self) -> None:
        """Start the read-only transaction, where the driver does not do it."""

    def recover(self) -> None:
        """After a failed statement: make the session usable again, or open a new one when the server has ended it."""
        try:
            self.con.rollback()
            self._begin()
        except self.errors:
            self._connect()

    def awake(self) -> None:
        """Before a question after a pause: the server, or something on the way to it, may have ended a session that was idle while the data was
        looked at."""
        try:
            self.one(self.alive)
        except self.errors:
            self._connect()

    def close(self) -> None:
        """Never fails: the session may be gone already."""
        for end in (self.con.rollback, self.con.close):
            try:
                end()
            except self.errors:
                pass

    def _paged_sample(self, rel: Rel, n: int, clause: str, lowest: float = 0.0, hint: str = "") -> tuple[str, float] | None:
        """The clause (with {}: a percentage) that picks random pages, so only those pages are read, and the percentage. It is sized with
        a count over the same pages: raised when too few rows come back, and lowered when there are far more, because only the first of
        them would be read. None: the table has too few pages, or hardly more rows than the sample."""
        share = n / rel.estimate if (rel.estimate or 0) > n else None
        pct = max(lowest, min(150 * share, 50 + 50 * share)) if share else 1.0
        enough = None
        for _ in range(6):
            if pct >= 100:
                break
            asked = f"SELECT {hint}COUNT(*) FROM {self.full_name(rel)} {clause.format(repr(pct))}{' t' if hint else ''}"
            got = int(self.one(asked)[0])  # Oracle gives a Decimal
            if got >= n:
                enough = pct
                if got <= 4 * n:
                    break
                pct = max(lowest, pct * 1.5 * n / got)
            elif enough:
                break
            else:
                higher = pct * (max(2.0, 1.3 * n / got) if got else 4.0)
                pct = 95.0 if pct < 90 and higher > 95 else higher
        pct = enough or pct
        return None if pct >= 100 else (clause.format(repr(pct)), pct)


def within(batches, seconds: float):
    """Pass batches of rows on until the time is up (for drivers whose own limit only covers waiting for the server)."""
    end = time.monotonic() + seconds
    for batch in batches:
        yield batch
        if time.monotonic() > end:
            raise TimeUp(f"reading took longer than the time limit of {seconds:g} seconds (--timeout)")


def with_names(ask, sql: str, seconds: float):
    """Server.query for a driver whose rows come in batches. ask: gives the batches, and fills in the names of the columns."""
    names: list[str] = []
    for i, batch in enumerate(within(ask(sql, names), seconds)):
        if not i:
            yield names
        yield from batch


def driver(module: str, what: str, extra: str):
    try:
        return __import__(module)
    except ImportError:
        raise InputError(f"Reading {what} needs a database driver that is not installed. Install it with:\n"
                         f'  pip install "relational-profiler[{extra}]"') from None


class Postgres(Server):
    kind = "postgresql"

    def __init__(self, u, opts):
        ms = int(opts.timeout * 1000)
        kw = dict(host=u.host, port=u.port or 5432, user=u.user, password=u.password, dbname=u.database,
                  connect_timeout=15, application_name="relational-profiler",
                  options=f"-c default_transaction_read_only=on -c statement_timeout={ms} "
                          f"-c lock_timeout={min(ms, 10000)} -c TimeZone=UTC -c DateStyle=ISO "
                          f"-c idle_in_transaction_session_timeout={max(ms * 2, IDLE_LIMIT)}")
        if "sslmode" in u.options:
            kw["sslmode"] = u.options["sslmode"]
        self._how = {k: v for k, v in kw.items() if v is not None}
        self.psycopg = driver("psycopg", "PostgreSQL", "postgres")
        self.errors = (self.psycopg.Error,)
        self._connect()
        self.server = "PostgreSQL " + self.one("SHOW server_version")[0]
        self.database, self.default_schema = self.one("SELECT current_database(), current_schema()")

    def _connect(self) -> None:
        self.con = self.psycopg.connect(**self._how, autocommit=False)
        self.con.read_only = True  # BEGIN READ ONLY
        self._read_as_text()
        if not self._standby():
            self.con.isolation_level = self.psycopg.IsolationLevel.REPEATABLE_READ

    def _read_as_text(self) -> None:
        """Days, times and ranges as the server writes them: it knows more of them than Python (infinity, 44 BC, 24:00). And CHAR(n) without the
        blanks that fill it up."""
        kinds = self.con.adapters
        self.no_encoding = self.con.info.encoding == "ascii"  # SQL_ASCII: the database does not know it, and psycopg would give bytes
        codec = "utf-8" if self.no_encoding else self.con.info.encoding

        class AsWritten(self.psycopg.adapt.Loader):
            def load(self, data):
                return bytes(data).decode(codec, "rp-1252")  # loader.py: a letter that is not in this encoding is read as Windows-1252

        class InUtc(AsWritten):
            def load(self, data):
                return super().load(data).removesuffix("+00")

        class Filled(AsWritten):
            def load(self, data):
                return super().load(data).rstrip(" ")

        ranges = [f"{kind}{form}" for kind in ("int4", "int8", "num", "date", "ts", "tstz") for form in ("range", "multirange")]
        texts = ["text", "varchar", "name", CHAR, "json", "jsonb", 0] if self.no_encoding else []  # 0: every type that psycopg does not know
        for name in ["date", "time", "timetz", "timestamp", "interval", *ranges, *texts]:
            kinds.register_loader(name, AsWritten)
        kinds.register_loader("timestamptz", InUtc)
        kinds.register_loader("bpchar", Filled)

    def _said(self, sql: str) -> str | bytes:
        return sql.encode() if self.no_encoding else sql

    def all(self, sql, args=None) -> list[tuple]:
        return super().all(self._said(sql), args)

    def _standby(self) -> bool:
        """Every table is read as it was at the start of the run, so an order that arrives meanwhile is not an order without a customer. Not on a
        standby: it could not follow its primary for so long, or would stop us."""
        try:
            return bool(self.one("SELECT pg_is_in_recovery()")[0])
        except self.errors:  # a database that only talks like PostgreSQL
            return True
        finally:
            self.con.rollback()

    def relations(self, schemas):
        rows = self.all("""
            SELECT n.nspname, c.relname, c.relkind, c.reltuples::bigint, pg_relation_size(c.oid),
                   has_table_privilege(c.oid, 'SELECT'),
                   obj_description(c.oid, 'pg_class')
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND NOT c.relispartition
              AND n.nspname <> ALL(%s) AND n.nspname NOT LIKE 'pg\\_toast%%' AND n.nspname NOT LIKE 'pg\\_temp%%'
            ORDER BY 1, 2""", (list(PG_SYSTEM_SCHEMAS),))
        out = []
        for ns, name, kind, tuples, size, can_read, comment in rows:
            if schemas and ns not in schemas:
                continue
            est = int(tuples) if tuples is not None and tuples >= 0 else (size // 100 if size else 0)
            rk = "view" if kind in ("v", "m") else "table"
            out.append((Rel(ns, name, rk, est, comment), can_read))
        cols = self.all("""
            SELECT n.nspname, c.relname, a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
                   pg_get_expr(d.adbin, d.adrelid), col_description(c.oid, a.attnum)
            FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE a.attnum > 0 AND NOT a.attisdropped AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
              AND n.nspname <> ALL(%s)
            ORDER BY n.nspname, c.relname, a.attnum""", (list(PG_SYSTEM_SCHEMAS),))
        by = {(r.schema, r.name): r for r, _ in out}
        for ns, rel, col, typ, nullable, default, comment in cols:
            if (ns, rel) in by:
                by[(ns, rel)].columns.append(ColumnDef(col, typ, nullable, default, comment, typ == "citext"))
        return out

    def keys(self, schemas):
        rows = self.all("""
            SELECT con.contype, ns.nspname, cl.relname,
                   ARRAY(SELECT a.attname FROM unnest(con.conkey) WITH ORDINALITY k(n, o)
                         JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.n ORDER BY k.o),
                   fns.nspname, fcl.relname,
                   ARRAY(SELECT a.attname FROM unnest(con.confkey) WITH ORDINALITY k(n, o)
                         JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.n ORDER BY k.o)
            FROM pg_constraint con
            JOIN pg_class cl ON cl.oid = con.conrelid JOIN pg_namespace ns ON ns.oid = cl.relnamespace
            LEFT JOIN pg_class fcl ON fcl.oid = con.confrelid LEFT JOIN pg_namespace fns ON fns.oid = fcl.relnamespace
            WHERE con.contype IN ('p', 'f') AND ns.nspname <> ALL(%s)
            ORDER BY con.contype DESC, ns.nspname, cl.relname, con.conname""", (list(PG_SYSTEM_SCHEMAS),))
        return [r for r in rows if not schemas or r[1] in schemas]

    def stream(self, rel: Rel, limit: int | None, query: str | None = None):
        q = query or f"SELECT * FROM {self.full_name(rel)}" + (f" LIMIT {int(limit)}" if limit else "")
        with self.con.cursor() as cur:
            batch = []
            for row in cur.stream(self._said(q)):  # rows arrive one by one; nothing is held on the server
                batch.append(row)
                if len(batch) >= BATCH:
                    yield batch
                    batch = []
            if batch:
                yield batch

    def query(self, sql: str, most: int):
        if self.con.info.transaction_status == self.psycopg.pq.TransactionStatus.ACTIVE:
            self.con.close()  # psycopg 3.1 stays busy with an answer that was not read to its end
            self._connect()
        with self.con.cursor() as cur, closing(cur.stream(self._said(sql))) as rows:
            for n, row in enumerate(rows):
                if not n:
                    yield [d.name for d in cur.description]
                yield row

    def random_sample(self, rel: Rel, n: int, pk: str | None):
        try:
            pages = self._paged_sample(rel, n, "TABLESAMPLE SYSTEM ({}) REPEATABLE (42)")
        except self.errors as exc:
            if exc.sqlstate == "57014":  # out of time, not a table that cannot be sampled
                raise
            self.recover()
            return None, f"{FIRST_ROWS}: PostgreSQL cannot pick random pages of this table"
        if pages is None:
            return None, TOO_SMALL
        q = f"SELECT * FROM {self.full_name(rel)} {pages[0]} LIMIT {int(n)}"
        return self.stream(rel, n, q), f"TABLESAMPLE SYSTEM ({pages[1]:.3g}%): random pages of the table"

    def index_columns(self, rel: Rel) -> list[list[str]]:
        rows = self.all("SELECT i.indkey::int2[] FROM pg_index i WHERE i.indrelid = to_regclass(%s)",
                        (self.full_name(rel),))
        names = dict(self.all("SELECT attnum, attname FROM pg_attribute WHERE attrelid = to_regclass(%s) "
                              "AND attnum > 0", (self.full_name(rel),)))
        return [[names.get(n) for n in r[0]] for r in rows]

    def find(self, rel: Rel, columns: list[str], tuples: list[tuple], twice: bool = False) -> set[tuple]:
        defs = [rel.column(c) for c in columns]
        names, hits = ", ".join(map(self.ident, columns)), []
        if len(columns) == 1:
            values = castable([t[0] for t in tuples], defs[0].type)
            q = (f"SELECT DISTINCT {names} FROM {self.full_name(rel)} "
                 f"WHERE {names} = ANY(CAST(%s AS {defs[0].type}[])){again(names, twice)}")
            for i in range(0, len(values), LOOKUP_BATCH):
                hits += self.all(q, (values[i:i + LOOKUP_BATCH],))
        else:
            hits = _find_in(self, rel, names, defs, tuples, twice)
        return matched(tuples, hits, [d.loose for d in defs])

    def index_suggestion(self, rel: Rel, columns: list[str]) -> str:
        return f"CREATE INDEX ON {self.full_name(rel)} ({', '.join(map(self.ident, columns))});"


def _find_in(server: Server, rel: Rel, names: str, defs: list[ColumnDef], tuples: list[tuple], twice: bool) -> list[tuple]:
    """The rows whose (names) are among the tuples, with a list of row values; 500 at a time."""
    clean = []
    for t in tuples:
        cast = [castable([v], d.type) for v, d in zip(t, defs)]
        if all(cast):
            clean.append([c[0] for c in cast])
    one = "(" + ", ".join(["%s"] * len(defs)) + ")"
    hits = []
    for i in range(0, len(clean), TUPLE_BATCH):
        part = clean[i:i + TUPLE_BATCH]
        hits += server.all(f"SELECT DISTINCT {names} FROM {server.full_name(rel)} WHERE ({names}) IN "
                           f"({', '.join([one] * len(part))}){again(names, twice)}", [v for t in part for v in t])
    return hits


class MySQL(Server):
    kind = "mysql"

    def __init__(self, u, opts):
        kw = dict(host=u.host, port=u.port or 3306, user=u.user, password=u.password or "", database=u.database,
                  connect_timeout=15, read_timeout=opts.timeout + 30, charset="utf8mb4", autocommit=True,
                  program_name="relational-profiler")
        if u.options.get("ssl") in ("true", "1", "required"):
            kw["ssl"] = {}
        self._how, self.seconds = {k: v for k, v in kw.items() if v is not None}, opts.timeout
        self.database = self.default_schema = u.database
        self.pymysql = driver("pymysql", "MySQL / MariaDB", "mysql")
        from pymysql.cursors import SSCursor

        self.errors, self.SS = (self.pymysql.Error,), SSCursor
        self._connect()

    def _connect(self) -> None:
        self.con = self.pymysql.connect(**self._how)
        version = self.one("SELECT VERSION()")[0]
        self.mariadb = "mariadb" in version.lower()
        self.server = ("MariaDB " if self.mariadb else "MySQL ") + version.split("-")[0]
        if self.mariadb:
            self.exec(f"SET SESSION max_statement_time = {float(self.seconds)}")
        else:
            self.exec(f"SET SESSION max_execution_time = {int(self.seconds * 1000)}")
        # so that a condition with '0000-00-00' runs, too
        self.exec("SET SESSION sql_mode = REPLACE(REPLACE(@@SESSION.sql_mode, 'NO_ZERO_IN_DATE', ''), 'NO_ZERO_DATE', '')")
        self.exec("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")  # every table as of one moment
        self.con.autocommit(False)
        self._begin()

    def _begin(self) -> None:
        self.exec("START TRANSACTION READ ONLY")

    def exec(self, sql, args=None):
        with self.con.cursor() as cur:
            cur.execute(sql, args)

    def ident(self, name: str) -> str:
        return "`" + name.replace("`", "``") + "`"

    def _schemas(self, schemas):
        if schemas:
            return list(schemas)
        if self.database:
            return [self.database]
        return [r[0] for r in self.all("SELECT SCHEMA_NAME FROM information_schema.SCHEMATA")
                if r[0].lower() not in MYSQL_SYSTEM_SCHEMAS]

    def relations(self, schemas):
        names = self._schemas(schemas)
        if not names:
            return []
        marks = ", ".join(["%s"] * len(names))
        rows = self.all(f"""SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE, TABLE_ROWS, TABLE_COMMENT
                            FROM information_schema.TABLES
                            WHERE TABLE_SCHEMA IN ({marks}) ORDER BY 1, 2""", names)
        out = [(Rel(s, n, "view" if "VIEW" in (t or "").upper() else "table", int(r) if r is not None else 0, c or None),
                True) for s, n, t, r, c in rows]
        by = {(r.schema, r.name): r for r, _ in out}
        for s, t, c, typ, nullable, default, comment, collation in self.all(f"""
                                         SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE,
                                                COLUMN_DEFAULT, COLUMN_COMMENT, COLLATION_NAME
                                         FROM information_schema.COLUMNS WHERE TABLE_SCHEMA IN ({marks})
                                         ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION""", names):
            if (s, t) in by:
                default = None if self.mariadb and default == "NULL" else default  # MariaDB's way to say: none
                by[(s, t)].columns.append(ColumnDef(c, typ, nullable == "YES", default, comment or None,
                                                     (collation or "").endswith("_ci")))
        return out

    def keys(self, schemas):
        names = self._schemas(schemas)
        if not names:
            return []
        marks = ", ".join(["%s"] * len(names))
        rows = self.all(f"""SELECT CONSTRAINT_NAME, TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_SCHEMA,
                                   REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
                            FROM information_schema.KEY_COLUMN_USAGE
                            WHERE TABLE_SCHEMA IN ({marks})
                              AND (CONSTRAINT_NAME = 'PRIMARY' OR REFERENCED_TABLE_NAME IS NOT NULL)
                            ORDER BY TABLE_SCHEMA, TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION""", names)
        groups: dict[tuple, list] = {}
        for name, s, t, c, rs, rt, rc in rows:
            groups.setdefault((name, s, t), []).append((c, rs, rt, rc))
        out = []
        for (name, s, t), items in groups.items():
            if name == "PRIMARY":
                out.append(("p", s, t, [i[0] for i in items], None, None, []))
            else:
                out.append(("f", s, t, [i[0] for i in items], items[0][1], items[0][2], [i[3] for i in items]))
        return out

    def stream(self, rel: Rel, limit: int | None, query: str | None = None, args=None):
        q = query or f"SELECT * FROM {self.full_name(rel)}" + (f" LIMIT {int(limit)}" if limit else "")
        cur = self.con.cursor(self.SS)  # unbuffered: rows come over the wire in batches
        try:
            cur.execute(q, args)
            while True:
                rows = cur.fetchmany(BATCH)
                if not rows:
                    break
                yield rows
        finally:
            cur.close()

    def query(self, sql: str, most: int):
        self.exec(f"SET SESSION sql_select_limit = {int(most)}")  # closing a cursor early would read everything that is left
        try:
            with self.con.cursor(self.SS) as cur:
                cur.execute(sql)
                yield [d[0] for d in cur.description]
                yield from cur
        finally:
            self.exec("SET SESSION sql_select_limit = DEFAULT")

    def random_sample(self, rel: Rel, n: int, pk: str | None):
        """Random ranges of a whole-number primary key, each found through the key's index. Without such a key: the
        first n rows, and the note says so."""
        if pk is None:
            return None, f"{FIRST_ROWS}: the table has no whole-number primary key to pick random ranges from"
        return self._ranges(rel, n, pk), f"random ranges of {pk}"

    def _ranges(self, rel: Rel, n: int, pk: str):
        import random

        name, k = self.full_name(rel), self.ident(pk)
        lo, hi = self.one(f"SELECT MIN({k}), MAX({k}) FROM {name}")
        if lo is None:
            return
        rng = random.Random(f"{rel.schema}.{rel.name}")  # the same sample on every run
        ranges = max(10, min(100, n // 500))
        per = max(1, -(-n // ranges))
        cols = [c.name for c in rel.columns]
        at = cols.index(pk)
        seen: set = set()
        for _round in range(4):
            starts = sorted(rng.randint(int(lo), int(hi)) for _ in range(ranges))
            for s in starts:
                if len(seen) >= n:
                    return
                rows = [r for r in self.all(f"SELECT * FROM {name} WHERE {k} >= %s ORDER BY {k} LIMIT {per}", (s,))
                        if r[at] not in seen]
                rows = rows[: n - len(seen)]
                seen.update(r[at] for r in rows)
                if rows:
                    yield rows

    def index_columns(self, rel: Rel) -> list[list[str]]:
        groups: dict = {}
        for name, col in self.all("""SELECT INDEX_NAME, COLUMN_NAME FROM information_schema.STATISTICS
                                     WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s ORDER BY INDEX_NAME, SEQ_IN_INDEX""",
                                  (rel.schema, rel.name)):
            groups.setdefault(name, []).append(col)
        return list(groups.values())

    def find(self, rel: Rel, columns: list[str], tuples: list[tuple], twice: bool = False) -> set[tuple]:
        defs = [rel.column(c) for c in columns]
        names = ", ".join(map(self.ident, columns))
        if len(columns) == 1:
            values, hits = castable([t[0] for t in tuples], defs[0].type), []
            for i in range(0, len(values), LOOKUP_BATCH):
                part = values[i:i + LOOKUP_BATCH]
                hits += self.all(f"SELECT DISTINCT {names} FROM {self.full_name(rel)} WHERE {names} IN "
                                 f"({', '.join(['%s'] * len(part))}){again(names, twice)}", part)
        else:
            hits = _find_in(self, rel, names, defs, tuples, twice)
        return matched(tuples, hits, [d.loose for d in defs])
