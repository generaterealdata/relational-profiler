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
