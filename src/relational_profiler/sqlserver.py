"""Microsoft SQL Server (and Azure SQL), read through pymssql.

SQL Server has no read-only session or transaction. What stands in for it:
- every statement goes through only_select(): one SELECT, nothing else. The only other statements are the SET ones
  below, which change this session and nothing on the server;
- the connection says ApplicationIntent=ReadOnly, so an availability group can send it to a readable copy;
- the documentation asks for a user that may only SELECT.

Reading must not hold up people who write. By default SQL Server lets a SELECT take shared locks, and a writer waits for
them. So the session reads row versions where the database keeps them (SNAPSHOT, or READ COMMITTED with
READ_COMMITTED_SNAPSHOT on), and otherwise without locks (READ UNCOMMITTED), which can show a row while somebody is
changing it: the report says so. Each statement is a transaction of its own, so nothing is held between them.
"""

from __future__ import annotations

import math

from .servers import (BATCH, FIRST_ROWS, TOO_SMALL, TUPLE_BATCH, ColumnDef, Rel, Server, TimeUp, driver, only_select, plain, with_names, within)

SETUP = ("SET LOCK_TIMEOUT 10000",  # a table being altered: give up after 10 seconds instead of queueing
         "SET DEADLOCK_PRIORITY LOW")  # in a deadlock, this session is the one that is stopped
VERSIONS = {10: "2008", 11: "2012", 12: "2014", 13: "2016", 14: "2017", 15: "2019", 16: "2022", 17: "2025"}
NO_LOCKS = ("This database keeps no row versions, so it was read without locks (READ UNCOMMITTED): writers were never held "
            "up, but rows that were being changed at that moment may be missing or not final")
# types the driver cannot read as they are: how to turn them into text on the way
AS_TEXT = {"geography": "{}.ToString()", "geometry": "{}.ToString()", "hierarchyid": "{}.ToString()",
           "xml": "CAST({} AS NVARCHAR(MAX))", "sql_variant": "CAST({} AS NVARCHAR(4000))",
           "json": "CAST({} AS NVARCHAR(MAX))", "vector": "CAST({} AS NVARCHAR(MAX))",
           "datetimeoffset": "CAST(SWITCHOFFSET({}, '+00:00') AS DATETIME2(6))",
           "char": "RTRIM({})", "nchar": "RTRIM({})"}  # the padding is not part of the value


class SQLServer(Server):
    kind = "sqlserver"

    def __init__(self, u, opts):
        self.seconds = opts.timeout
        host = u.host + (f"\\{u.options['instance']}" if u.options.get("instance") else "")
        self._how = dict(server=host, port=str(u.port or 1433), user=u.user, password=u.password or "",
                         database=u.database or "", timeout=max(1, math.ceil(opts.timeout)), login_timeout=15,
                         appname="relational-profiler", read_only=True, autocommit=True,
                         encryption={"true": "require", "yes": "require", "false": "off", "no": "off"}.get(
                             u.options.get("encrypt", "request"), u.options.get("encrypt", "request")))
        if u.options.get("instance") and not u.port:
            del self._how["port"]  # the server's browser service knows it
        self.pymssql = driver("pymssql", "SQL Server", "sqlserver")
        self.errors = (self.pymssql.Error, TimeUp)
        self.isolation = "READ UNCOMMITTED"
        self._connect()
        snapshot, versions = self.one("SELECT snapshot_isolation_state, is_read_committed_snapshot_on FROM sys.databases "
                                      "WHERE database_id = DB_ID()")
        self.isolation = "SNAPSHOT" if snapshot == 1 else "READ COMMITTED" if versions else "READ UNCOMMITTED"
        self._isolate()
        if self.isolation == "READ UNCOMMITTED":
            self.notes = (NO_LOCKS,)
        self.database, self.default_schema, version, edition, engine = self.one(
            "SELECT DB_NAME(), SCHEMA_NAME(), CAST(SERVERPROPERTY('ProductVersion') AS NVARCHAR(60)), "
            "CAST(SERVERPROPERTY('Edition') AS NVARCHAR(100)), CAST(SERVERPROPERTY('EngineEdition') AS INT)")
        year = VERSIONS.get(int(version.split(".")[0]), "")
        self.server = f"Azure SQL {version}" if engine in (5, 8) else \
            f"SQL Server {year} {version}".replace("  ", " ") + f" ({edition})"

    def _connect(self) -> None:
        self.con = self.pymssql.connect(**self._how)
        for text in SETUP:
            self._set(text)
        self._isolate()

    def _isolate(self) -> None:
        self._set(f"SET TRANSACTION ISOLATION LEVEL {self.isolation}")

    def _set(self, text: str) -> None:
        with self.con.cursor() as cur:
            cur.execute(text)

    def ident(self, name: str) -> str:
        return "[" + name.replace("]", "]]") + "]"

    def all(self, sql, args=None) -> list[tuple]:
        return super().all(only_select(sql), tuple(args) if args else None)

    def relations(self, schemas):
        rows = self.all("""
            SELECT s.name, o.name, o.type,
                   (SELECT SUM(p.rows) FROM sys.partitions p WHERE p.object_id = o.object_id AND p.index_id IN (0, 1)),
                   HAS_PERMS_BY_NAME(QUOTENAME(s.name) + '.' + QUOTENAME(o.name), 'OBJECT', 'SELECT'),
                   CAST(e.value AS NVARCHAR(4000)), OBJECTPROPERTY(o.object_id, 'TableTemporalType')
            FROM sys.objects o JOIN sys.schemas s ON s.schema_id = o.schema_id
            LEFT JOIN sys.extended_properties e ON e.class = 1 AND e.major_id = o.object_id AND e.minor_id = 0
                 AND e.name = 'MS_Description'
            WHERE o.type IN ('U', 'V') AND o.is_ms_shipped = 0 AND NOT EXISTS (
                SELECT 1 FROM sys.extended_properties m WHERE m.class = 1 AND m.major_id = o.object_id AND m.minor_id = 0
                AND m.name = 'microsoft_database_tools_support')
            ORDER BY 1, 2""")
        out = []
        for schema, name, kind, n, can_read, comment, temporal in rows:
            if not schemas or schema.lower() in {x.lower() for x in schemas}:
                view = kind.strip() == "V"
                out.append((Rel(schema, name, "view" if view else "history" if temporal == 1 else "table",
                                None if view else int(n or 0), comment), bool(can_read)))
        by = {(r.schema, r.name): r for r, _ in out}
        for schema, table, col, base, user_type, assembly, length, precision, scale, nullable, default, comment, coll in \
                self.all("""
            SELECT s.name, o.name, c.name, TYPE_NAME(c.system_type_id), t.name, t.is_assembly_type, c.max_length,
                   c.precision, c.scale, c.is_nullable, d.definition, CAST(e.value AS NVARCHAR(4000)), c.collation_name
            FROM sys.columns c JOIN sys.objects o ON o.object_id = c.object_id
            JOIN sys.schemas s ON s.schema_id = o.schema_id JOIN sys.types t ON t.user_type_id = c.user_type_id
            LEFT JOIN sys.default_constraints d ON d.object_id = c.default_object_id
            LEFT JOIN sys.extended_properties e ON e.class = 1 AND e.major_id = c.object_id AND e.minor_id = c.column_id
                 AND e.name = 'MS_Description'
            WHERE o.type IN ('U', 'V') AND o.is_ms_shipped = 0
              AND COALESCE(COLUMNPROPERTY(c.object_id, c.name, 'IsHidden'), 0) = 0
            ORDER BY s.name, o.name, c.column_id"""):
            if (schema, table) in by:
                typ = _type_text(user_type if assembly else base or user_type, length, precision, scale)
                by[(schema, table)].columns.append(
                    ColumnDef(col, typ, bool(nullable), _bare(default), comment, "_CI_" in (coll or "")))
        return out

    def keys(self, schemas):
        out: dict[tuple, tuple] = {}
        for schema, table, name, col in self.all("""
                SELECT s.name, o.name, k.name, c.name
                FROM sys.key_constraints k JOIN sys.objects o ON o.object_id = k.parent_object_id
                JOIN sys.schemas s ON s.schema_id = o.schema_id
                JOIN sys.index_columns i ON i.object_id = o.object_id AND i.index_id = k.unique_index_id
                JOIN sys.columns c ON c.object_id = o.object_id AND c.column_id = i.column_id
                WHERE k.type = 'PK' AND i.key_ordinal > 0 ORDER BY 1, 2, 3, i.key_ordinal"""):
            out.setdefault(("p", schema, table, name), ([], None, None, []))[0].append(col)
        for schema, table, name, col, to_schema, to_table, to_col in self.all("""
                SELECT s.name, o.name, f.name, c.name, rs.name, ro.name, rc.name
                FROM sys.foreign_keys f JOIN sys.foreign_key_columns k ON k.constraint_object_id = f.object_id
                JOIN sys.objects o ON o.object_id = f.parent_object_id JOIN sys.schemas s ON s.schema_id = o.schema_id
                JOIN sys.objects ro ON ro.object_id = f.referenced_object_id
                JOIN sys.schemas rs ON rs.schema_id = ro.schema_id
                JOIN sys.columns c ON c.object_id = o.object_id AND c.column_id = k.parent_column_id
                JOIN sys.columns rc ON rc.object_id = ro.object_id AND rc.column_id = k.referenced_column_id
                ORDER BY 1, 2, 3, k.constraint_column_id"""):
            cols, _, _, to_cols = out.setdefault(("f", schema, table, name), ([], to_schema, to_table, []))
            cols.append(col)
            to_cols.append(to_col)
        wanted = {x.lower() for x in schemas or ()}
        return [(kind, schema, table, *rest) for (kind, schema, table, _), rest in out.items()
                if not wanted or schema.lower() in wanted]

    def _columns(self, rel: Rel) -> str:
        parts = []
        for c in rel.columns:
            q = self.ident(c.name)
            how = AS_TEXT.get(c.type.split("(")[0])
            parts.append(f"{how.format(q)} AS {q}" if how else q)
        return ", ".join(parts)

    def _rows(self, sql: str, names: list | None = None):
        """The rows in batches. names: is filled with the names of the columns."""
        cur = self.con.cursor()
        try:
            cur.execute(only_select(sql))
            if names is not None:
                names += [d[0] for d in cur.description]
            while rows := cur.fetchmany(BATCH):  # rows are taken from the network as they are asked for
                yield rows
        finally:
            cur.close()

    def query(self, sql: str, most: int):
        return with_names(self._rows, sql, self.seconds)

    def stream(self, rel: Rel, limit: int | None, sample: str = ""):
        top = f"TOP ({int(limit)}) " if limit else ""
        return within(self._rows(f"SELECT {top}{self._columns(rel)} FROM {self.full_name(rel)} {sample}"), self.seconds)

    def random_sample(self, rel: Rel, n: int, pk: str | None):
        try:
            pages = self._paged_sample(rel, n, "TABLESAMPLE SYSTEM ({} PERCENT) REPEATABLE (42)")
        except self.pymssql.Error as exc:
            if exc.args and exc.args[0] == 20003:  # out of time, not a table that cannot be sampled
                raise
            self.recover()
            return None, f"{FIRST_ROWS}: SQL Server cannot pick random pages of this table"
        if pages is None:
            return None, TOO_SMALL
        return self.stream(rel, n, pages[0]), f"TABLESAMPLE SYSTEM ({pages[1]:.3g}%): random pages of the table"

    def index_columns(self, rel: Rel) -> list[list[str]]:
        groups: dict = {}
        for index, col in self.all("""
                SELECT i.index_id, c.name FROM sys.indexes i
                JOIN sys.index_columns k ON k.object_id = i.object_id AND k.index_id = i.index_id AND k.key_ordinal > 0
                JOIN sys.columns c ON c.object_id = i.object_id AND c.column_id = k.column_id
                WHERE i.object_id = OBJECT_ID(%s) AND i.is_disabled = 0 AND i.has_filter = 0 AND i.type IN (1, 2)
                ORDER BY i.index_id, k.key_ordinal""", (self.full_name(rel),)):
            groups.setdefault(index, []).append(col)
        return list(groups.values())

    def find(self, rel: Rel, columns: list[str], tuples: list[tuple], twice: bool = False) -> set[tuple]:
        """The server compares, by the rules of the column, and answers with the numbers of the tuples it has."""
        same = " AND ".join(f"t.{self.ident(c)} = {_as_key(f'x.c{i}', rel.column(c).type)}" for i, c in enumerate(columns))
        row = "(%s" + ", %s" * len(columns) + ")"
        names = ", ".join(["i"] + [f"c{i}" for i in range(len(columns))])
        found: set = set()
        for start in range(0, len(tuples), TUPLE_BATCH):
            part = tuples[start:start + TUPLE_BATCH]
            hits = self.all(f"SELECT x.i FROM (VALUES {', '.join([row] * len(part))}) x({names}) "
                            f"WHERE EXISTS (SELECT 1 FROM {self.full_name(rel)} t WHERE {same}{' HAVING COUNT(*) > 1' if twice else ''})",
                            [v for i, t in enumerate(part) for v in (i, *t)])
            found |= {part[int(plain(h[0]))] for h in hits}
        return found

    def recover(self) -> None:
        """A statement stopped by the time limit takes the connection with it; there is no transaction to end."""
        self.awake()

    def close(self) -> None:
        try:
            self.con.close()
        except self.errors:
            pass


def _type_text(base: str, length: int, precision: int, scale: int) -> str:
    """varchar(20), nvarchar(max), decimal(10,2), ... as in CREATE TABLE."""
    if base == "timestamp":  # a row's version number, not a time
        return "rowversion"
    if base in ("char", "varchar", "binary", "varbinary"):
        return f"{base}({'max' if length == -1 else length})"
    if base in ("nchar", "nvarchar"):
        return f"{base}({'max' if length == -1 else length // 2})"
    if base in ("decimal", "numeric"):
        return f"{base}({precision},{scale})"
    if base in ("datetime2", "datetimeoffset", "time"):
        return f"{base}({scale})"
    return base


def _bare(default: str | None) -> str | None:
    """((0)) as SQL Server stores a default, without the brackets it adds."""
    while default and default.startswith("(") and default.endswith(")"):
        depth = 0
        for i, ch in enumerate(default):
            depth += (ch == "(") - (ch == ")")
            if depth == 0 and i < len(default) - 1:
                return default  # (a) + (b)
        default = default[1:-1]
    return default


def _as_key(expr: str, column_type: str) -> str:
    """The looked-up text in the type of the key, so that the key's index can be used; NULL when it does not fit."""
    base = column_type.split("(")[0]
    if base in ("binary", "varbinary"):
        return f"TRY_CONVERT(VARBINARY(8000), {expr}, 2)"
    wide = {"char": "VARCHAR(8000)", "varchar": "VARCHAR(8000)", "nchar": "NVARCHAR(4000)", "nvarchar": "NVARCHAR(4000)",
            "datetime": "DATETIME2", "smalldatetime": "DATETIME2"}  # these two read a date by the session's language
    return f"TRY_CAST({expr} AS {wide.get(base, column_type)})"
