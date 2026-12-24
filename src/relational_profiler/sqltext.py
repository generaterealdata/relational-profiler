"""SQL that is shown to the user (never run by this tool), in the words of the engine the data came from.

Files are answered in the SQL that SQLite, DuckDB and PostgreSQL share; a MySQL, SQL Server or Oracle database gets its
own quoting, casts and functions, so the text can be pasted there and run as it is.
"""

from __future__ import annotations

import datetime as _dt
import re
from contextlib import contextmanager
from contextvars import ContextVar

_LOWER = re.compile(r"^[a-z_][a-z0-9_]*$")
_UPPER = re.compile(r"^[A-Z][A-Z0-9_]*$")
_ANY_CASE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# words that cannot be used as bare names in at least one of SQLite, DuckDB and PostgreSQL
RESERVED = {
    "all", "and", "any", "array", "as", "asc", "between", "both", "by", "case", "cast", "check", "collate", "column",
    "constraint", "create", "cross", "current_date", "current_time", "current_timestamp", "current_user", "default",
    "deferrable", "desc", "distinct", "do", "else", "end", "except", "exists", "false", "fetch", "for", "foreign",
    "from", "full", "grant", "group", "having", "in", "index", "initially", "inner", "intersect", "into", "is",
    "join", "key", "lateral", "leading", "left", "like", "limit", "natural", "not", "null", "offset", "on", "only",
    "or", "order", "outer", "primary", "references", "right", "select", "session_user", "some", "table", "then",
    "to", "trailing", "true", "union", "unique", "user", "using", "values", "when", "where", "window", "with",
}
# the same for MySQL, SQL Server and Oracle together, which reserve many more
RESERVED_MORE = RESERVED | {
    "access", "add", "all", "alter", "and", "any", "array", "as", "asc", "audit", "backup", "begin", "between", "both",
    "break", "browse", "bulk", "by", "case", "cast", "change", "char", "check", "checkpoint", "close", "cluster",
    "collate", "column", "comment", "commit", "compress", "condition", "connect", "constraint", "contains", "continue",
    "convert", "create", "cross", "cube", "current", "current_date", "current_time", "current_timestamp",
    "current_user", "cursor", "database", "date", "dec", "decimal", "declare", "default", "deferrable", "delete",
    "deny", "desc", "describe", "disk", "distinct", "distributed", "div", "do", "double", "drop", "dual", "dump",
    "each", "else", "end", "escape", "except", "exclusive", "exec", "execute", "exists", "exit", "explain",
    "external", "false", "fetch", "file", "fillfactor", "float", "for", "force", "foreign", "freetext", "from",
    "full", "function", "generated", "goto", "grant", "group", "groups", "having", "high_priority", "holdlock",
    "identified", "identity", "if", "ignore", "immediate", "in", "increment", "index", "initial", "initially",
    "inner", "inout", "insert", "int", "integer", "intersect", "interval", "into", "is", "join", "key", "keys",
    "kill", "lateral", "lead", "leading", "leave", "left", "level", "like", "limit", "lineno", "lines", "load",
    "localtime", "lock", "long", "loop", "maxextents", "match", "merge", "minus", "mlslabel", "mod", "mode",
    "modify", "national", "natural", "noaudit", "nocheck", "nocompress", "not", "nowait", "null", "number",
    "numeric", "of", "off", "offline", "offset", "offsets", "on", "online", "only", "open", "option", "optionally",
    "or", "order", "out", "outer", "over", "partition", "pctfree", "percent", "pivot", "plan", "precision",
    "primary", "print", "prior", "proc", "procedure", "public", "raiserror", "range", "rank", "raw", "read",
    "readtext", "real", "reconfigure", "references", "regexp", "release", "rename", "repeat", "replace",
    "replication", "resource", "restore", "restrict", "return", "revert", "revoke", "right", "rlike", "rollback",
    "row", "rowcount", "rowid", "rownum", "rows", "rule", "save", "schema", "select", "session", "session_user",
    "set", "setuser", "share", "show", "shutdown", "signal", "size", "smallint", "some", "spatial", "sql", "ssl",
    "start", "statistics", "successful", "synonym", "sysdate", "system", "system_user", "table", "tablesample",
    "then", "to", "top", "trailing", "tran", "transaction", "trigger", "true", "truncate", "uid", "undo", "union",
    "unique", "unlock", "unpivot", "unsigned", "update", "updatetext", "usage", "use", "user", "using", "validate",
    "values", "varchar", "varchar2", "varying", "view", "waitfor", "when", "whenever", "where", "while", "window",
    "with", "write", "writetext", "xor", "zerofill",
}

_speaking: ContextVar[tuple[str, dict]] = ContextVar("relational_profiler_dialect", default=("duckdb", {}))


@contextmanager
def dialect(kind: str, tables: dict[str, tuple] | None = None):
    """While this is open, SQL text is written for one kind of source. tables: table name in the report -> its schema
    and name on the server."""
    token = _speaking.set((kind, tables or {}))
    try:
        yield
    finally:
        _speaking.reset(token)


def engine() -> str:
    return _speaking.get()[0]


def sql_name(name: str) -> str:
    """A table or column name: bare when that means the same thing, otherwise quoted the engine's way."""
    kind = engine()
    plain = name.lower() not in (RESERVED_MORE if kind in ("mysql", "sqlserver", "oracle") else RESERVED)
    if kind == "mysql":
        return name if plain and _ANY_CASE.match(name) else "`" + name.replace("`", "``") + "`"
    if kind == "sqlserver":
        return name if plain and _ANY_CASE.match(name) else "[" + name.replace("]", "]]") + "]"
    if kind == "oracle":  # bare names are folded to upper case
        return name if plain and _UPPER.match(name) else '"' + name.replace('"', '""') + '"'
    return name if plain and _LOWER.match(name) else '"' + name.replace('"', '""') + '"'


def sql_table(name: str) -> str:
    """A table of the report as the server knows it, with its schema when it has one."""
    return ".".join(sql_name(p) for p in _speaking.get()[1].get(name) or (name,))


def sql_literal(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return ("1" if v else "0") if engine() in ("sqlserver", "oracle") else "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, _dt.date):
        return f"'{v.isoformat()}'" if engine() in ("sqlite", "sqlserver") else f"DATE '{v.isoformat()}'"
    return "'" + str(v).replace("'", "''") + "'"


def sql_as_text(expr: str) -> str:
    kinds = {"mysql": "CHAR", "sqlserver": "NVARCHAR(4000)", "oracle": "VARCHAR2(4000)"}
    return f"CAST({expr} AS {kinds.get(engine(), 'VARCHAR')})"


def sql_as_date(expr: str) -> str:
    """The day of a date or a timestamp."""
    return f"date({expr})" if engine() == "sqlite" else f"TRUNC({expr})" if engine() == "oracle" else f"CAST({expr} AS DATE)"


_ZONED_TYPE = re.compile(r"with (local )?time zone|timestamptz|datetimeoffset", re.I)


def _has_zone(c) -> bool:
    """A real column of times with a time zone. The report compares them in UTC; the SQL must not depend on the time zone of
    the session that runs it."""
    return c.kind == "timestamp" and c.text_date is None and engine() not in ("sqlite", "mysql", "sqldump") \
        and bool(_ZONED_TYPE.search(c.declared_type or c.db_type))


def _in_utc(name: str) -> str:
    return (f"CAST(SWITCHOFFSET({name}, '+00:00') AS DATETIME2)" if engine() == "sqlserver" else
            f"SYS_EXTRACT_UTC({name})" if engine() == "oracle" else f"({name} AT TIME ZONE 'UTC')")


def sql_when(c, as_date: bool = False, ref: str = "", exact: bool = False, midnight: bool = False) -> str | None:
    """A date column as a date (or a timestamp) that can be compared. Dates that the source stores as text are converted,
    from the way they are written there; None when this engine has no safe way to do that. exact: keep parts of a second
    (SQLite). midnight: a day as its first moment (SQLite)."""
    name = ref + sql_name(c.name)
    as_date = as_date or c.kind == "date" and not midnight
    if c.text_date is not None:
        return _text_as_date(name, c.text_date, as_date, exact)
    if engine() == "sqlite":  # it has no date type: a date is text there, whatever the column declares
        return _sqlite_when(name, as_date, exact)
    if _has_zone(c):
        name = _in_utc(name)
    return sql_as_date(name) if as_date and c.kind == "timestamp" else name


def sql_dates(a, b, ref_a: str = "", ref_b: str = "", by_day: bool = True) -> tuple[str, str] | None:
    """Two date columns, ready to be compared the way the report compares them: as they are when both hold real dates or both
    real times, otherwise converted. by_day: a day and a time are compared as days; False: the day counts as its midnight."""
    if a.text_date is None and b.text_date is None and a.kind == b.kind and _has_zone(a) == _has_zone(b):
        return ref_a + sql_name(a.name), ref_b + sql_name(b.name)
    exact = any(c.text_date and any("." in x[10:] for x in c.text_date.layouts) for c in (a, b))
    mixed = a.kind != b.kind
    as_date = by_day and mixed or a.kind == b.kind == "date"
    midnight = mixed and not by_day and engine() == "sqlite"  # it compares text: a day needs a time next to one
    x, y = sql_when(a, as_date, ref_a, exact, midnight), sql_when(b, as_date, ref_b, exact, midnight)
    return (x, y) if x and y else None


def sql_dates_apart(a, b, seconds: int, ref_a: str = "", ref_b: str = "") -> tuple[str, str] | None:
    """sql_dates, with the second one moved back by a number of seconds."""
    both = sql_dates(a, b, ref_a, ref_b)
    if both is None or not seconds:
        return both
    x, y = both
    n, unit = (seconds // 86400, "DAY") if seconds % 86400 == 0 else (seconds, "SECOND")
    kind = engine()
    if kind == "sqlite":
        if unit == "DAY" and "date" in (a.kind, b.kind):
            return x, f"date({y}, '-{n} days')"
        return f"datetime({x})", f"datetime({y}, '-{seconds} seconds')"
    if kind == "sqlserver":
        return x, f"DATEADD({unit}, -{n}, {y if unit == 'DAY' else f'CAST({y} AS DATETIME2)'})"
    if kind == "oracle":
        return x, f"{y} - NUMTODSINTERVAL({n}, '{unit}')"
    return x, f"{y} - INTERVAL {n if kind == 'mysql' else sql_literal(str(n))} {unit}"


def sql_join(c, p) -> str | None:
    """The condition that pairs the rows of a link: column c of the child (alias c) and p of the parent (alias p). None when
    this engine cannot compare the two."""
    left, right = f"p.{sql_name(p.name)}", f"c.{sql_name(c.name)}"
    dates = [x.kind in ("date", "timestamp") for x in (c, p)]
    written = [x.text_date for x in (c, p)]
    if all(dates) and (any(written) or c.kind != p.kind):
        if all(written) and written[0].order == written[1].order and written[0].layouts == written[1].layouts \
                and len(written[0].layouts) == 1 and not (written[0].trim or written[1].trim):
            return f"{left} = {right}"  # written the same way: equal days are equal texts
        both = sql_dates(p, c, "p.", "c.") if any(written) else (sql_when(p, True, "p."), sql_when(c, True, "c."))
        return f"{both[0]} = {both[1]}" if both else None
    if ("text" if written[0] else c.kind) == ("text" if written[1] else p.kind):
        return f"{left} = {right}"
    if any(dates) and engine() == "oracle":  # it writes a date by the settings of the session
        return None
    return f"{sql_as_text(left)} = {sql_as_text(right)}"  # whole numbers on one side, text on the other


def sql_filled(c, ref: str = "") -> str:
    """The condition "this column has a value", with the blanks and words that were read as empty in a text date."""
    name = ref + sql_name(c.name)
    empties = c.text_date.empties if c.text_date is not None else ()
    if not empties:
        return f"{name} IS NOT NULL"
    if empties == ("",):
        return f"{name} IS NOT NULL" if engine() == "oracle" else f"({name} IS NOT NULL AND TRIM({name}) <> '')"
    return f"({name} IS NOT NULL AND LOWER(TRIM({name})) NOT IN ({', '.join(sql_literal(x) for x in empties)}))"


def _sqlite_when(expr: str, as_date: bool, exact: bool) -> str:
    return f"date({expr})" if as_date else f"strftime('%Y-%m-%d %H:%M:%f', {expr})" if exact else f"datetime({expr})"


_NAMED = ("sqlite", "postgresql", "mysql", "sqlserver", "oracle", "sqldump")
_SQLITE_ISO = re.compile(r"9999-99-99([ T]99:99(:99(\.9+)?)?(Z|[+-]99:99)?)?")
_PARTS = {"day": ("DD", "MM", "YYYY"), "month": ("MM", "DD", "YYYY")}
_STYLES = {("day", "/"): 103, ("day", "."): 104, ("day", "-"): 105, ("month", "/"): 101, ("month", "-"): 110,
           ("year", "/"): 111, ("year", "."): 102}  # SQL Server


_NO_SECONDS = re.compile(r"T99:99(?!:)")
_ZONE = re.compile(r"(Z|[+-]99(:?99)?)$")
_NO_ZONE = "'[ T][0-9:.]+$'"  # the values of a column of mixed times that have no zone
_SHORT_ZONE = re.compile(r"[+-]99(99)?$")


def _text_as_date(name: str, how, as_date: bool, exact: bool) -> str | None:
    kind = engine()
    iso, layouts = how.order in ("iso", "zoned"), how.layouts
    x = f"TRIM({name})" if how.trim else name
    formats = how.formats()
    seps = {s for y in layouts for s in y[:10] if s in "/.-"}
    sep = seps.pop() if len(seps) == 1 else None
    typ = "DATE" if as_date else "TIMESTAMP"
    mixed = how.order == "zoned" and not all(_ZONE.search(y) for y in layouts)  # without a zone means UTC, in every session
    if kind not in _NAMED:  # files, DuckDB and DataFrames: DuckDB's own functions, which give NULL for what is no date
        if how.order == "zoned":
            from .messy import with_seconds

            x = f"({x} || CASE WHEN regexp_matches({x}, {_NO_ZONE}) THEN 'Z' ELSE '' END)" if mixed else x
            x = with_seconds(x) if any(re.search(r"[ T]99:99(Z|[+-]|$)", y) for y in layouts) else x
            return f"CAST(TRY_CAST({x} AS TIMESTAMPTZ) AT TIME ZONE 'UTC' AS {typ})"
        if iso:
            return f"TRY_CAST({x} AS {typ})"
        if not formats:
            return None
        one = sql_literal(formats[0]) if len(formats) == 1 else "[" + ", ".join(map(sql_literal, formats)) + "]"
        return f"CAST(try_strptime({x}, {one}) AS DATE)" if as_date else f"try_strptime({x}, {one})"
    if kind == "sqlite":  # its functions give NULL for what is no date
        if iso:
            return _sqlite_when(x, as_date, exact) if all(_SQLITE_ISO.fullmatch(y) for y in layouts) else None
        if not how.padded:
            return None
        y, m, d = {"day": ("7, 4", "4, 2", "1, 2"), "month": ("7, 4", "1, 2", "4, 2")}.get(how.order, ("1, 4", "6, 2", "9, 2"))
        parts = f"substr({x}, {y}) || '-' || substr({x}, {m}) || '-' || substr({x}, {d})"
        return _sqlite_when(parts if as_date or not how.has_time else f"{parts} || substr({x}, 11)", as_date, exact)
    out, blank = None, how.empties == ("",) and kind != "oracle"  # Oracle: '' is NULL already
    if blank:
        x = f"NULLIF(TRIM({name}), '')"
        if kind not in ("postgresql", "sqlserver"):  # in MySQL 8.4, CAST(NULLIF(...) AS DATE) is always NULL
            x = f"CASE WHEN TRIM({name}) <> '' THEN TRIM({name}) END"
    if kind == "sqlserver":
        typ = "DATE" if as_date else "DATETIME2"
        if iso and any(_NO_SECONDS.search(y) for y in layouts):  # 2025-12-31T10:00 is NULL there, with a space it is not
            x = f"REPLACE({x}, 'T', ' ')"
        if how.order == "zoned" and any(_SHORT_ZONE.search(y) for y in layouts):
            out = None  # +0200 and +02 are NULL there
        elif how.order == "zoned":
            out = f"CAST(TRY_CAST({x} AS DATETIMEOFFSET) AT TIME ZONE 'UTC' AS {typ})"
        elif iso:
            out = f"TRY_CAST({x} AS {typ})"
        elif (how.order, sep) in _STYLES:
            out = f"TRY_CONVERT({typ}, {x}, {_STYLES[(how.order, sep)]})"
    elif kind == "mysql":
        if how.order == "iso":
            out = f"CAST({x} AS {'DATE' if as_date else 'DATETIME(6)'})"
        elif not iso and formats and len(formats) == 1:
            out = f"STR_TO_DATE({x}, {sql_literal(formats[0].replace('%M', '%i').replace('%S', '%s'))})"
            out = f"DATE({out})" if as_date and how.has_time else out
    elif kind == "oracle":
        if how.order == "iso" and as_date:
            out = f"TO_DATE(SUBSTR({x}, 1, 10), 'YYYY-MM-DD')"
        elif how.order == "iso" and len(layouts) == 1 and formats:
            more = layouts[0][10:]
            out = f"TO_TIMESTAMP({x}, 'YYYY-MM-DD" + ('"T"' if more[:1] == "T" else more[:1]) + "HH24:MI" \
                + (":SS" if more.count(":") == 2 else "") + (".FF" if "." in more else "") + "')"
        elif not iso and sep and formats and len(formats) == 1:
            f = _days(how.order, sep) + ((" HH24:MI" + (":SS" if "%S" in formats[0] else "")) if how.has_time else "")
            out = f"TRUNC(TO_DATE({x}, '{f}'))" if as_date and how.has_time else f"TO_DATE({x}, '{f}')"
    elif kind == "postgresql" or iso:  # an SQL dump that does not show what wrote it: the standard CAST only
        if how.order == "zoned":
            x = f"({x} || CASE WHEN {x} ~ {_NO_ZONE} THEN 'Z' ELSE '' END)" if mixed else x
            out = f"CAST(CAST({x} AS TIMESTAMP WITH TIME ZONE) AT TIME ZONE 'UTC' AS {typ})" if kind == "postgresql" else None
        elif iso:
            out = f"CAST({x} AS {typ})"
        elif sep and formats and as_date:
            out = f"TO_DATE({x}, '{_days(how.order, sep)}')"
        elif sep and formats:
            out = f"CAST(TO_TIMESTAMP({x}, '{_days(how.order, sep)} HH24:MI:SS') AS TIMESTAMP)"
    if out is None or how.empties in ((), ("",)):
        return out
    return f"CASE WHEN LOWER(TRIM({name})) IN ({', '.join(sql_literal(e) for e in how.empties)}) THEN NULL ELSE {out} END"


def _days(order: str, sep: str) -> str:
    return sep.join(_PARTS.get(order, ("YYYY", "MM", "DD")))


def sql_length(expr: str) -> str:
    return {"sqlserver": "LEN", "mysql": "CHAR_LENGTH"}.get(engine(), "LENGTH") + f"({expr})"


def sql_no_match(expr: str, pattern: str) -> str | None:
    """The condition "expr as a whole does not match the pattern"; None where the engine has no such test."""
    whole = sql_literal(f"^(?:{pattern})$" if engine() == "postgresql" else f"^({pattern})$")
    if engine() == "postgresql":
        return f"{expr} !~ {whole}"
    if engine() == "mysql":
        return f"{expr} NOT REGEXP {whole.replace(chr(92), chr(92) * 2)}"
    if engine() == "oracle":
        return f"NOT REGEXP_LIKE({expr}, {whole})"
    if engine() in ("sqlserver", "sqlite"):
        return None
    return f"NOT regexp_full_match({expr}, {sql_literal(pattern)})"
