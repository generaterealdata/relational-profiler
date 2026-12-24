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
import uuid
from dataclasses import dataclass, field
from typing import NamedTuple

from .loader import InputError

BATCH = 10_000  # rows fetched at a time
LOOKUP_BATCH = 1_000  # values per lookup query on the server
TUPLE_BATCH = 500  # combinations per lookup query
PG_SYSTEM_SCHEMAS = ("pg_catalog", "information_schema")
MYSQL_SYSTEM_SCHEMAS = ("mysql", "sys", "information_schema", "performance_schema")
FIRST_ROWS = "first rows"  # how a random sample's note starts when the first rows had to be taken after all
INT_TYPES = ("int", "serial", "integer", "smallint", "bigint", "tinyint", "mediumint")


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
    elif isinstance(v, (uuid.UUID, _dt.timedelta)):
        s = str(v)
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
    """The statement, if it is one SELECT and nothing else; every statement for a server without read-only sessions
    goes through here."""
    bare = _QUOTED.sub(" ", sql)
    if not re.match(r"\s*SELECT\b", bare, re.I) or _NOT_READING.search(bare):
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
        """(batches, note): about n random rows, without reading the whole table. pk: a whole-number primary key."""
        raise NotImplementedError

    def index_columns(self, rel: Rel) -> list[list[str]]:
        """The columns of each index, in order."""
        raise NotImplementedError

    def find(self, rel: Rel, columns: list[str], tuples: list[tuple]) -> set[tuple]:
        """The tuples (of text) that are in rel(columns), looked up through an index."""
        raise NotImplementedError

    def index_suggestion(self, rel: Rel, columns: list[str]) -> str:
        """The CREATE INDEX statement that would let the server answer a lookup. A suggestion for the user: this tool
        never runs it."""
        name = re.sub(r"[^A-Za-z0-9_]", "_", f"idx_{rel.name}_{'_'.join(columns)}")[:64]
        return f"CREATE INDEX {self.ident(name)} ON {self.full_name(rel)} ({', '.join(map(self.ident, columns))});"

    def recover(self) -> None:
        """After a failed statement, make the session usable again."""
        self.con.rollback()

    def close(self) -> None:
        try:
            self.con.rollback()
        finally:
            self.con.close()

    def _paged_sample(self, rel: Rel, n: int, clause: str, lowest: float = 0.0, hint: str = ""):
        """The clause (with {}: a percentage) that picks random pages, so only those pages are read. The percentage is
        sized with a count over the same pages, and raised when too few rows come back."""
        pct = max(lowest, min(100.0, 100.0 * n / max(rel.estimate or 0, n) * 1.5))
        for _ in range(5):
            if pct >= 100:
                return "", 100.0
            asked = f"SELECT {hint}COUNT(*) FROM {self.full_name(rel)} {clause.format(repr(pct))}{' t' if hint else ''}"
            got = int(self.one(asked)[0])  # Oracle gives a Decimal
            if got >= n:
                break
            pct = min(100.0, pct * max(2.0, 1.3 * n / max(got, 1)))
        return clause.format(repr(pct)), pct


def within(batches, seconds: float):
    """Pass batches of rows on until the time is up (for drivers whose own limit only covers waiting for the server)."""
    end = time.monotonic() + seconds
    for batch in batches:
        yield batch
        if time.monotonic() > end:
            raise TimeUp(f"reading took longer than the time limit of {seconds:g} seconds (--timeout)")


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
                          f"-c lock_timeout={min(ms, 10000)} -c TimeZone=UTC -c idle_in_transaction_session_timeout={ms * 2}")
        if "sslmode" in u.options:
            kw["sslmode"] = u.options["sslmode"]
        psycopg = driver("psycopg", "PostgreSQL", "postgres")
        self.errors = (psycopg.Error,)
        self.con = psycopg.connect(**{k: v for k, v in kw.items() if v is not None}, autocommit=False)
        self.con.read_only = True  # BEGIN READ ONLY
        self.server = "PostgreSQL " + self.one("SHOW server_version")[0]
        self.database, self.default_schema = self.one("SELECT current_database(), current_schema()")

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
            for row in cur.stream(q):  # rows arrive one by one; nothing is held on the server
                batch.append(row)
                if len(batch) >= BATCH:
                    yield batch
                    batch = []
            if batch:
                yield batch

    def random_sample(self, rel: Rel, n: int, pk: str | None):
        clause, pct = self._paged_sample(rel, n, "TABLESAMPLE SYSTEM ({}) REPEATABLE (42)")
        q = f"SELECT * FROM {self.full_name(rel)} {clause} LIMIT {int(n)}"
        return self.stream(rel, n, q), f"TABLESAMPLE SYSTEM ({pct:.3g}%): random pages of the table"

    def index_columns(self, rel: Rel) -> list[list[str]]:
        rows = self.all("SELECT i.indkey::int2[] FROM pg_index i WHERE i.indrelid = to_regclass(%s)",
                        (self.full_name(rel),))
        names = dict(self.all("SELECT attnum, attname FROM pg_attribute WHERE attrelid = to_regclass(%s) "
                              "AND attnum > 0", (self.full_name(rel),)))
        return [[names.get(n) for n in r[0]] for r in rows]

    def find(self, rel: Rel, columns: list[str], tuples: list[tuple]) -> set[tuple]:
        defs = [rel.column(c) for c in columns]
        names, hits = ", ".join(map(self.ident, columns)), []
        if len(columns) == 1:
            values = castable([t[0] for t in tuples], defs[0].type)
            q = (f"SELECT DISTINCT {names} FROM {self.full_name(rel)} "
                 f"WHERE {names} = ANY(CAST(%s AS {defs[0].type}[]))")
            for i in range(0, len(values), LOOKUP_BATCH):
                hits += self.all(q, (values[i:i + LOOKUP_BATCH],))
        else:
            hits = _find_in(self, rel, names, defs, tuples)
        return matched(tuples, hits, [d.loose for d in defs])

    def index_suggestion(self, rel: Rel, columns: list[str]) -> str:
        return f"CREATE INDEX ON {self.full_name(rel)} ({', '.join(map(self.ident, columns))});"


def _find_in(server: Server, rel: Rel, names: str, defs: list[ColumnDef], tuples: list[tuple]) -> list[tuple]:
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
                           f"({', '.join([one] * len(part))})", [v for t in part for v in t])
    return hits


class MySQL(Server):
    kind = "mysql"

    def __init__(self, u, opts):
        kw = dict(host=u.host, port=u.port or 3306, user=u.user, password=u.password or "", database=u.database,
                  connect_timeout=15, read_timeout=opts.timeout + 30, charset="utf8mb4", autocommit=True,
                  program_name="relational-profiler")
        if u.options.get("ssl") in ("true", "1", "required"):
            kw["ssl"] = {}
        pymysql = driver("pymysql", "MySQL / MariaDB", "mysql")
        from pymysql.cursors import SSCursor

        self.errors = (pymysql.Error,)
        self.con = pymysql.connect(**{k: v for k, v in kw.items() if v is not None})
        self.SS = SSCursor
        version = self.one("SELECT VERSION()")[0]
        self.mariadb = "mariadb" in version.lower()
        self.server = ("MariaDB " if self.mariadb else "MySQL ") + version.split("-")[0]
        if self.mariadb:
            self.exec(f"SET SESSION max_statement_time = {float(opts.timeout)}")
        else:
            self.exec(f"SET SESSION max_execution_time = {int(opts.timeout * 1000)}")
        self.exec("SET SESSION TRANSACTION READ ONLY")
        self.con.autocommit(False)
        self.exec("START TRANSACTION READ ONLY")
        self.database = self.default_schema = u.database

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

    def random_sample(self, rel: Rel, n: int, pk: str | None):
        """Random ranges of a whole-number primary key, each found through the key's index. Without such a key: the
        first n rows, and the note says so."""
        if pk is None:
            return self.stream(rel, n), f"{FIRST_ROWS}: the table has no whole-number primary key to pick random ranges from"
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

    def find(self, rel: Rel, columns: list[str], tuples: list[tuple]) -> set[tuple]:
        defs = [rel.column(c) for c in columns]
        names = ", ".join(map(self.ident, columns))
        if len(columns) == 1:
            values, hits = castable([t[0] for t in tuples], defs[0].type), []
            for i in range(0, len(values), LOOKUP_BATCH):
                part = values[i:i + LOOKUP_BATCH]
                hits += self.all(f"SELECT DISTINCT {names} FROM {self.full_name(rel)} WHERE {names} IN "
                                 f"({', '.join(['%s'] * len(part))})", part)
        else:
            hits = _find_in(self, rel, names, defs, tuples)
        return matched(tuples, hits, [d.loose for d in defs])

    def recover(self) -> None:
        self.con.rollback()
        self.exec("START TRANSACTION READ ONLY")
