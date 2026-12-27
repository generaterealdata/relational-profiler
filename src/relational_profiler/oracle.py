"""Oracle Database (12.1 and later), read through python-oracledb in thin mode: no Oracle client is needed.

The session runs in a READ ONLY transaction, in which Oracle refuses every INSERT, UPDATE and DELETE. A CREATE would end
that transaction instead of failing, so here too every statement goes through only_select(). In Oracle, readers never
hold up writers. All tables are seen as they were when the run began.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import re
import time

from .loader import InputError
from .servers import (BATCH, FIRST_ROWS, TOO_SMALL, TUPLE_BATCH, ColumnDef, Rel, Server, TimeUp, again, driver, only_select, with_names, within)

READ_ONLY = "SET TRANSACTION READ ONLY"
WHOLE = "/*+ FULL(t) */ "  # read the table, not an index: the count and the rows must come from the same blocks
# types the driver cannot read as they are (t: the table); other object types are only shown as present or empty
AS_TEXT = {"XMLTYPE": "t.{}.getClobVal()", "JSON": "JSON_SERIALIZE(t.{} RETURNING CLOB)",
           "VECTOR": "FROM_VECTOR(t.{} RETURNING CLOB)", "CHAR": "RTRIM(t.{})", "NCHAR": "RTRIM(t.{})",
           "INTERVAL YEAR": "TO_CHAR(t.{})"}


class Oracle(Server):
    kind = "oracle"
    alive = "SELECT 1 FROM DUAL"

    def __init__(self, u, opts):
        self.seconds, self.opts = opts.timeout, opts
        self.far: set[tuple[str, str]] = set()  # tables with days that Python does not know
        sid = u.options.get("sid")
        service = None if sid else u.options.get("service_name") or u.database
        if not (sid or service):
            raise InputError("An Oracle URL needs the service name: oracle://user@host:1521/service_name (or ?sid=NAME)")
        self._how = dict(user=u.user, password=u.password, host=u.host, port=u.port or 1521, service_name=service, sid=sid,
                         tcp_connect_timeout=15, program="relational-profiler",
                         protocol=u.options.get("protocol", "tcp"))
        self.oracledb = driver("oracledb", "Oracle", "oracle")
        self.errors = (self.oracledb.Error, TimeUp)
        self._connect()
        self.server = f"Oracle {self.con.version}"
        self.database, self.default_schema = self.one(
            "SELECT SYS_CONTEXT('USERENV', 'DB_NAME'), SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA') FROM DUAL")

    def _connect(self) -> None:
        self.con = self.oracledb.connect(**{k: v for k, v in self._how.items() if v is not None})
        self.con.call_timeout = max(1, int(self.seconds * 1000))  # milliseconds, for each answer from the server
        self.con.outputtypehandler = self._read_as
        self._begin()

    def _begin(self) -> None:
        with self.con.cursor() as cur:
            cur.execute(READ_ONLY)

    def _read_as(self, cursor, meta):
        """Numbers exactly as stored, and long texts as text instead of a handle to fetch them with."""
        db = self.oracledb
        to = {db.DB_TYPE_NUMBER: decimal.Decimal, db.DB_TYPE_CLOB: db.DB_TYPE_LONG, db.DB_TYPE_NCLOB: db.DB_TYPE_LONG_NVARCHAR,
              db.DB_TYPE_BLOB: db.DB_TYPE_LONG_RAW}.get(meta.type_code)
        return cursor.var(to, arraysize=cursor.arraysize) if to else None

    def _send(self, cur, sql: str, args=()) -> None:
        for left in (2, 1, 0):
            try:
                return cur.execute(only_select(sql), list(args))
            except self.oracledb.DatabaseError as exc:
                # the table was altered after this transaction began, so it cannot be shown as it was: look at it as it is
                if "ORA-01466" not in str(exc) or not left:
                    raise
                time.sleep(1)
                self.recover()

    def all(self, sql, args=None) -> list[tuple]:
        with self.con.cursor() as cur:
            self._send(cur, sql, args or ())
            return cur.fetchall()

    def _owners(self, schemas) -> list[str]:
        """The schemas to read: the ones named (as written, or in capitals), or every one that is not Oracle's own."""
        if not schemas:
            return [r[0] for r in self.all("SELECT username FROM all_users WHERE oracle_maintained = 'N' ORDER BY username")]
        known = {r[0] for r in self.all("SELECT username FROM all_users")}
        return [x if x in known else x.upper() for x in schemas]

    def _in(self, column: str, owners: list[str]) -> str:
        """column IN (...), in groups: Oracle takes at most 1,000 values in one list."""
        groups = [owners[i:i + 500] for i in range(0, len(owners), 500)] or [[""]]
        return "(" + " OR ".join(f"{column} IN ({', '.join(_text(o) for o in g)})" for g in groups) + ")"

    def relations(self, schemas):
        owners = self._owners(schemas)
        out = []
        for owner, name, rows, comment, view, kept in self.all(f"""
                SELECT o.owner, o.object_name, t.num_rows, c.comments, CASE WHEN o.object_type = 'VIEW' THEN 1 ELSE 0 END,
                       CASE WHEN m.mview_name IS NOT NULL THEN 1 ELSE 0 END
                FROM all_objects o
                LEFT JOIN all_tables t ON t.owner = o.owner AND t.table_name = o.object_name
                LEFT JOIN all_mviews m ON m.owner = o.owner AND m.mview_name = o.object_name
                LEFT JOIN all_tab_comments c ON c.owner = o.owner AND c.table_name = o.object_name
                WHERE o.object_type IN ('TABLE', 'VIEW') AND {self._in("o.owner", owners)} AND o.secondary = 'N'
                  AND o.temporary = 'N' AND COALESCE(t.nested, 'NO') = 'NO' AND o.object_name NOT LIKE 'BIN$%'
                  AND o.object_name NOT LIKE 'MLOG$%' AND o.object_name NOT LIKE 'RUPD$%'
                ORDER BY 1, 2"""):
            rel = Rel(owner, name, "view" if view or kept else "table", None if rows is None else int(rows), comment)
            out.append((rel, True))  # ALL_OBJECTS only shows what this user may see
        by = {(r.schema, r.name): r for r, _ in out}
        for owner, table, col, typ, length, precision, scale, nullable, default, comment, collation in self.all(f"""
                SELECT c.owner, c.table_name, c.column_name, c.data_type, c.char_length, c.data_precision, c.data_scale,
                       c.nullable, c.data_default, m.comments, c.data_length
                FROM all_tab_columns c
                LEFT JOIN all_col_comments m ON m.owner = c.owner AND m.table_name = c.table_name
                     AND m.column_name = c.column_name
                WHERE {self._in("c.owner", owners)} ORDER BY c.owner, c.table_name, c.column_id"""):
            if (owner, table) in by:
                by[(owner, table)].columns.append(ColumnDef(col, _type_text(typ, length, precision, scale, collation),
                                                            nullable == "Y", (default or "").strip() or None, comment))
        for rel, _ in out:
            if rel.kind == "table" and not rel.estimate and not self.opts.full:
                self._count(rel)
        return out

    def _count(self, rel: Rel) -> None:
        """No statistics, or from when the table was empty: count, but not further than the size that needs a decision."""
        most = self.opts.max_rows + 1
        try:
            rel.estimate = int(self.one(f"SELECT COUNT(*) FROM (SELECT 1 FROM {self.full_name(rel)} WHERE ROWNUM <= {most})")[0])
        except self.errors as exc:
            if "ORA-00942" not in str(exc) and "ORA-01031" not in str(exc) and "ORA-41900" not in str(exc):
                rel.estimate = most  # it took too long to count, so it is large
            self.recover()

    def keys(self, schemas):
        keys = self.all(f"""
                SELECT k.constraint_type, k.owner, k.table_name, k.constraint_name, k.r_owner, k.r_constraint_name, r.table_name
                FROM all_constraints k
                LEFT JOIN all_constraints r ON r.owner = k.r_owner AND r.constraint_name = k.r_constraint_name
                WHERE k.constraint_type IN ('P', 'R') AND {self._in("k.owner", self._owners(schemas))} ORDER BY 1, 2, 3, 4""")
        owners = sorted({k[1] for k in keys} | {k[4] for k in keys if k[4]})
        columns: dict[tuple, list[str]] = {}
        for owner, name, col in self.all(f"""
                SELECT owner, constraint_name, column_name FROM all_cons_columns
                WHERE position IS NOT NULL AND {self._in("owner", owners)} ORDER BY owner, constraint_name, position"""):
            columns.setdefault((owner, name), []).append(col)
        out = []
        for kind, owner, table, name, to_owner, to_name, to_table in keys:
            cols = columns.get((owner, name), [])
            if kind == "P":
                out.append(("p", owner, table, cols, None, None, []))
            elif to_table:
                out.append(("f", owner, table, cols, to_owner, to_table, columns.get((to_owner, to_name), [])))
        return out

    def days_as_text(self, rel: Rel) -> bool:
        new = (rel.schema, rel.name) not in self.far
        self.far.add((rel.schema, rel.name))
        return new

    def _columns(self, rel: Rel) -> str:
        parts, far = [], (rel.schema, rel.name) in self.far
        for c in rel.columns:
            q, base = self.ident(c.name), c.type.split("(")[0]
            if base in AS_TEXT:
                parts.append(f"{AS_TEXT[base].format(q)} AS {q}")
            elif far and base in ("DATE", "TIMESTAMP"):
                parts.append(f"{_day_as_text(f't.{q}', c.type)} AS {q}")
            elif "WITH" in c.type and "TIME ZONE" in c.type:  # the driver drops the zone, so ask for UTC
                parts.append(f"CAST(SYS_EXTRACT_UTC(t.{q}) AS TIMESTAMP(6)) AS {q}")
            elif not re.match(r"(N?VARCHAR2?|N?CLOB|BLOB|LONG|RAW|NUMBER|FLOAT|BINARY_|DATE|TIMESTAMP|INTERVAL|U?ROWID|BOOLEAN)",
                              base):
                parts.append(f"CASE WHEN t.{q} IS NULL THEN NULL ELSE {_text(f'({base.lower()})')} END AS {q}")
            else:
                parts.append(f"t.{q}")
        return ", ".join(parts)

    def _rows(self, sql: str, names: list | None = None):
        """The rows in batches. names: is filled with the names of the columns."""
        with self.con.cursor() as cur:
            cur.arraysize = cur.prefetchrows = BATCH
            self._send(cur, sql)
            if names is not None:
                names += [d[0] for d in cur.description]
            while rows := cur.fetchmany(BATCH):
                yield rows

    def query(self, sql: str, most: int):
        return with_names(self._rows, self._with_days_as_text(sql) if self.far else sql, self.seconds)

    def _with_days_as_text(self, sql: str) -> str:
        db, types = self.oracledb, {}
        try:
            with self.con.cursor() as cur:
                self._send(cur, f"SELECT * FROM ({sql}) WHERE 1 = 0")
                types = {d[0]: d[1] for d in cur.description}
        except db.DatabaseError:  # two of its columns have one name
            self.recover()
            return sql
        days = {db.DB_TYPE_DATE: "DATE", db.DB_TYPE_TIMESTAMP: "TIMESTAMP", db.DB_TYPE_TIMESTAMP_TZ: "TIMESTAMP WITH TIME ZONE",
                db.DB_TYPE_TIMESTAMP_LTZ: "TIMESTAMP WITH LOCAL TIME ZONE"}
        names = [(self.ident(name), days.get(typ)) for name, typ in types.items()]
        return f"SELECT {', '.join(f'{_day_as_text(q, typ)} AS {q}' if typ else q for q, typ in names)} FROM ({sql})"

    def stream(self, rel: Rel, limit: int | None, sample: str = ""):
        first = f" WHERE ROWNUM <= {int(limit)}" if limit else ""
        sql = f"SELECT {WHOLE if sample else ''}{self._columns(rel)} FROM {self.full_name(rel)} {sample} t{first}"
        return within(self._rows(sql), self.seconds)

    def random_sample(self, rel: Rel, n: int, pk: str | None):
        try:
            pages = self._paged_sample(rel, n, "SAMPLE BLOCK ({}, 1) SEED (42)", 0.000001, WHOLE)  # 1: single blocks, not runs
        except self.oracledb.DatabaseError as exc:
            if "DPY-4024" in str(exc) or "DPY-4011" in str(exc):  # out of time, not a table that cannot be sampled
                raise
            self.recover()
            return None, f"{FIRST_ROWS}: Oracle cannot pick random blocks of this table"
        if pages is None:
            return None, TOO_SMALL
        return self.stream(rel, n, pages[0]), f"SAMPLE BLOCK ({pages[1]:.3g}%): random blocks of the table"

    def index_columns(self, rel: Rel) -> list[list[str]]:
        groups: dict = {}
        for owner, name, col in self.all("""
                SELECT c.index_owner, c.index_name, c.column_name FROM all_ind_columns c
                JOIN all_indexes i ON i.owner = c.index_owner AND i.index_name = c.index_name
                WHERE c.table_owner = :1 AND c.table_name = :2 AND i.status IN ('VALID', 'N/A')
                ORDER BY 1, 2, c.column_position""", (rel.schema, rel.name)):
            groups.setdefault((owner, name), []).append(col)
        return list(groups.values())

    def find(self, rel: Rel, columns: list[str], tuples: list[tuple], twice: bool = False) -> set[tuple]:
        defs = [rel.column(c) for c in columns]
        asked: dict = {}  # as the server compares them (the number 5 for "5") -> the tuples as given
        for t in tuples:
            bound = tuple(_bind(v, d.type) for v, d in zip(t, defs))
            if None not in bound:
                asked.setdefault(bound, set()).add(t)
        clean = list(asked)
        names, hits = ", ".join(map(self.ident, columns)), []
        shown = ", ".join(f"RTRIM({self.ident(d.name)})" if d.type.startswith(("CHAR(", "NCHAR(")) else self.ident(d.name)
                          for d in defs)
        for start in range(0, len(clean), TUPLE_BATCH):
            part, n = clean[start:start + TUPLE_BATCH], 0
            rows = []
            for _ in part:
                rows.append("(" + ", ".join(f"CAST(:{n + i + 1} AS {d.type})" if d.type.startswith(("CHAR(", "NCHAR("))
                                            else f":{n + i + 1}" for i, d in enumerate(defs)) + ")")
                n += len(defs)
            left = f"({names})" if len(defs) > 1 else names
            hits += self.all(f"SELECT DISTINCT {shown} FROM {self.full_name(rel)} WHERE {left} IN ({', '.join(rows)}){again(names, twice)}",
                             [v for t in part for v in t])
        return {t for h in hits for t in asked.get(tuple(h), ())}


def _text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _day_as_text(x: str, typ: str) -> str:
    """2025-01-31 10:00:00, 0044-03-15 00:00:00 BC; a time with a time zone in UTC, where the last day of the calendar can be the one after it."""
    zoned = "TIME ZONE" in typ
    here = f"SYS_EXTRACT_UTC({x})" if zoned else x
    text = f"TO_CHAR({here}, 'YYYY-MM-DD HH24:MI:SS')" if typ == "DATE" else f"RTRIM(RTRIM(TO_CHAR({here}, 'YYYY-MM-DD HH24:MI:SS.FF6'), '0'), '.')"
    text += f" || CASE WHEN EXTRACT(YEAR FROM {here}) < 1 THEN ' BC' END"
    return f"CASE WHEN {x} > TIMESTAMP '9999-12-31 23:59:59.999999 +00:00' THEN '10000-01-01 00:00:00' ELSE {text} END" if zoned else text


def _type_text(typ: str, chars, precision, scale, size) -> str:
    """VARCHAR2(20), NUMBER(10,2), RAW(16), ... as in CREATE TABLE."""
    if typ in ("CHAR", "NCHAR", "VARCHAR2", "NVARCHAR2"):
        return f"{typ}({int(chars)})"
    if typ == "RAW":
        return f"RAW({int(size)})"
    if typ == "NUMBER" and (precision is not None or scale is not None):
        p = "38" if precision is None else str(int(precision))
        return f"NUMBER({p},{int(scale)})" if scale else f"NUMBER({p})"
    return typ


def _bind(value: str, column_type: str):
    """A looked-up text as a value of the key's type; None when it cannot be one, so it cannot be in the key."""
    base = column_type.split("(")[0]
    try:
        if base in ("NUMBER", "FLOAT") or base.startswith("BINARY_"):
            return decimal.Decimal(value) if re.fullmatch(r"[+-]?[0-9]+(\.[0-9]+)?", value.strip()) else None
        if base == "RAW":
            return bytes.fromhex(value)
        if base == "DATE" or base.startswith("TIMESTAMP"):
            return _dt.datetime.fromisoformat(value)
    except (ValueError, decimal.InvalidOperation):
        return None
    return value
