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
    "add", "all", "alter", "analyse", "analyze", "and", "anti", "any", "array", "as", "asc", "asof", "asymmetric", "at", "authorization", "autoincrement",
    "between", "binary", "both", "by", "case", "cast", "check", "collate", "collation", "column", "commit", "concurrently", "constraint", "create", "cross",
    "current_catalog", "current_date", "current_role", "current_schema", "current_time", "current_timestamp", "current_user", "default", "deferrable",
    "delete", "desc", "describe", "distinct", "do", "drop", "else", "end", "escape", "except", "exists", "false", "fetch", "for", "foreign", "freeze",
    "from", "full", "glob", "grant", "group", "having", "ilike", "in", "index", "initially", "inner", "insert", "intersect", "into", "is", "isnull", "join",
    "key", "lambda", "lateral", "leading", "left", "like", "limit", "localtime", "localtimestamp", "natural", "not", "nothing", "notnull", "null", "offset",
    "on", "only", "or", "order", "outer", "overlaps", "pivot", "pivot_longer", "pivot_wider", "placing", "positional", "primary", "qualify", "raise",
    "references", "returning", "right", "select", "semi", "session_user", "set", "show", "similar", "some", "summarize", "symmetric", "system_user",
    "table", "tablesample", "then", "to", "trailing", "transaction", "true", "union", "unique", "unpack", "unpivot", "update", "user", "using", "values",
    "variadic", "verbose", "when", "where", "window", "with",
}
# the same for MySQL, MariaDB, SQL Server and Oracle together, which reserve many more
RESERVED_MORE = RESERVED | {
    "access", "accessible", "asensitive", "audit", "backup", "before", "begin", "bigint", "blob", "break", "browse", "bulk", "call", "cascade", "change",
    "char", "character", "checkpoint", "close", "cluster", "clustered", "coalesce", "column_value", "comment", "compress", "compute", "condition",
    "connect", "contains", "containstable", "continue", "convert", "cube", "cume_dist", "current", "cursor", "database", "databases", "date", "day_hour",
    "day_microsecond", "day_minute", "day_second", "dbcc", "deallocate", "dec", "decimal", "declare", "delayed", "delete_domain_id", "dense_rank", "deny",
    "deterministic", "disk", "distinctrow", "distributed", "div", "do_domain_ids", "double", "dual", "dump", "each", "elseif", "empty", "enclosed",
    "errlvl", "escaped", "exclusive", "exec", "execute", "exit", "explain", "external", "file", "fillfactor", "first_value", "float", "float4", "float8",
    "force", "freetext", "freetexttable", "fulltext", "function", "generated", "get", "goto", "grouping", "groups", "high_priority", "holdlock",
    "hour_microsecond", "hour_minute", "hour_second", "identified", "identity", "identity_insert", "identitycol", "if", "ignore", "ignore_domain_ids",
    "immediate", "increment", "infile", "initial", "inout", "insensitive", "int", "int1", "int2", "int3", "int4", "int8", "integer", "interval",
    "io_after_gtids", "io_before_gtids", "iterate", "json_table", "keys", "kill", "lag", "last_value", "lead", "leave", "level", "linear", "lineno",
    "lines", "load", "lock", "long", "longblob", "longtext", "loop", "low_priority", "master_demote_to_replica", "master_demote_to_slave",
    "master_ssl_verify_server_cert", "match", "maxextents", "maxvalue", "mediumblob", "mediumint", "mediumtext", "merge", "middleint", "minus",
    "minute_microsecond", "minute_second", "mlslabel", "mod", "mode", "modifies", "modify", "national", "nested_table_id", "no_write_to_binlog", "noaudit",
    "nocheck", "nocompress", "nonclustered", "nowait", "nth_value", "ntile", "nullif", "number", "numeric", "of", "off", "offline", "offsets", "online",
    "open", "opendatasource", "openquery", "openrowset", "openxml", "optimize", "optimizer_costs", "option", "optionally", "out", "outfile", "over",
    "page_checksum", "parse_vcol_expr", "partition", "pctfree", "percent", "percent_rank", "plan", "portion", "precision", "print", "prior", "proc",
    "procedure", "public", "purge", "raiserror", "range", "rank", "raw", "read", "read_write", "reads", "readtext", "real", "reconfigure", "recursive",
    "ref_system_id", "regexp", "release", "rename", "repeat", "replace", "replication", "require", "resignal", "resource", "restore", "restrict", "return",
    "revert", "revoke", "rlike", "rollback", "rollup", "row", "row_number", "rowcount", "rowguidcol", "rowid", "rownum", "rows", "rule", "save", "schema", "schemas",
    "second_microsecond", "securityaudit", "semantickeyphrasetable", "semanticsimilaritydetailstable", "semanticsimilaritytable", "sensitive", "separator",
    "session", "setuser", "share", "shutdown", "signal", "size", "smallint", "spatial", "specific", "sql", "sql_after_gtids", "sql_before_gtids",
    "sql_big_result", "sql_buffer_result", "sql_cache", "sql_calc_found_rows", "sql_no_cache", "sql_small_result", "sqlexception", "sqlstate", "sqlwarning",
    "ssl", "start", "starting", "statistics", "stats_auto_recalc", "stats_persistent", "stats_sample_pages", "stored", "straight_join", "successful",
    "synonym", "sysdate", "system", "terminated", "textsize", "tinyblob", "tinyint", "tinytext", "top", "tran", "trigger", "truncate", "try_convert",
    "tsequal", "uid", "undo", "unlock", "unsigned", "updatetext", "usage", "use", "utc_date", "utc_time", "utc_timestamp", "validate", "varbinary",
    "varchar", "varchar2", "varcharacter", "varying", "view", "virtual", "waitfor", "whenever", "while", "within", "write", "writetext", "xor",
    "year_month", "zerofill",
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


def free_name(name: str, t) -> str:
    """A name for a column that a query adds to those of this table: with a number behind it when the table has one of that name."""
    taken, i, new = {c.name.lower() for c in t.columns}, 1, name
    while new.lower() in taken:
        i += 1
        new = f"{name}_{i}"
    return new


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


def sql_own_name(name: str) -> str:
    """The same without its schema, for what stands in front of a column."""
    return sql_name((_speaking.get()[1].get(name) or (name,))[-1])


def sql_one_per_key(t, key: str, *cols: str) -> str:
    """loader.one_per_key for the reader: the same rows, in every engine's SQL."""
    if not t.shares(key):
        return sql_table(t.name)
    k = sql_name(key)
    return (f"(SELECT {', '.join([k] + [f'MIN({sql_name(c)}) AS {sql_name(c)}' for c in cols])} FROM {sql_table(t.name)} "
            f"GROUP BY {k} HAVING {' AND '.join(f'COUNT(DISTINCT {sql_name(c)}) <= 1' for c in cols)})")


def sql_literal(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return ("1" if v else "0") if engine() in ("sqlserver", "oracle") else "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, _dt.date):
        return f"'{v.isoformat()}'" if engine() in ("sqlite", "sqlserver") else f"DATE '{v.isoformat()}'"
    s = "'" + str(v).replace("'", "''") + "'"
    if engine() == "mysql":
        return s.replace("\\", "\\\\")
    return "N" + s if engine() == "sqlserver" and not s.isascii() else s  # without N, letters that its code page lacks are lost


def sql_as_text(expr: str) -> str:
    kinds = {"mysql": "CHAR", "sqlserver": "NVARCHAR(4000)", "oracle": "VARCHAR2(4000)"}
    return f"CAST({expr} AS {kinds.get(engine(), 'VARCHAR')})"


def sql_as_number(expr: str, whole: bool) -> str:
    """A number that the source keeps as text, for a comparison: as texts, 9 is more than 10."""
    kinds = {"sqlite": "NUMERIC", "postgresql": "NUMERIC", "sqldump": "NUMERIC", "mysql": "DECIMAL(65, 10)", "sqlserver": "DECIMAL(38)" if whole else "FLOAT"}
    return f"TO_NUMBER({expr})" if engine() == "oracle" else f"{'TRY_' if engine() == 'sqlserver' else ''}CAST({expr} AS {kinds.get(engine(), 'HUGEINT' if whole else 'DOUBLE')})"


def sql_as_date(expr: str) -> str:
    """The day of a date or a timestamp."""
    return f"date({expr})" if engine() == "sqlite" else f"TRUNC({expr})" if engine() == "oracle" else f"CAST({expr} AS DATE)"


ZONED_TYPE = re.compile(r"with (local )?time zone|timestamptz|datetimeoffset", re.I)
TEXT_TYPE = re.compile("CHAR|TEXT|CLOB|STRING|ENUM", re.I)


def has_zone(c) -> bool:
    """A real column of times with a time zone. The report compares them in UTC; the SQL must not depend on the time zone of
    the session that runs it."""
    return c.kind == "timestamp" and c.text_date is None and engine() not in ("sqlite", "mysql", "sqldump") \
        and bool(ZONED_TYPE.search(c.declared_type or c.db_type))


def in_utc(name: str, moved: tuple = ()) -> str:
    """moved: Column.moved, the days that the report did not move out of the calendar."""
    if engine() == "sqlserver":  # which cannot keep a time that is in the year 10000 in UTC
        return f"CAST(SWITCHOFFSET({name}, '+00:00') AS DATETIME2)"
    oracle = engine() == "oracle"
    out = f"SYS_EXTRACT_UTC({name})" if oracle else f"({name} AT TIME ZONE 'UTC')"
    if not moved:
        return out
    say = "TIMESTAMP '{} +00:00'" if oracle else "TIMESTAMPTZ '{}+00'"
    if oracle:
        after, before = f"> {say.format('9999-12-31 23:59:59.999999')}", f"BETWEEN {say.format('-0001-12-31 00:00:00')} AND {say.format('0001-01-01 00:00:00')}"
    else:
        bc = "0001-12-31 00:00:00+00 BC" if engine() == "postgresql" else "0001-12-31 (BC) 00:00:00+00"
        after = f"BETWEEN {say.format('10000-01-01 00:00:00')} AND {say.format('10000-01-02 00:00:00')}"
        before = f"BETWEEN TIMESTAMPTZ '{bc}' AND {say.format('0001-01-01 00:00:00')}"
    ends = {"last": f" WHEN {name} {after} THEN TIMESTAMP '9999-12-31 23:59:59.999999'", "first": f" WHEN {name} {before} THEN TIMESTAMP '0001-01-01 00:00:00'"}
    return f"CASE{''.join(ends[x] for x in moved)} ELSE {out} END"


def a_day(c, name: str) -> str:
    """The condition that a column with gaps (0000-00-00, 44 BC) has a day that the report could read, or infinity."""
    if engine() == "mysql":
        return f"TO_DAYS({name}) IS NOT NULL"
    known = f"{name if c.kind == 'date' else sql_as_date(name)} BETWEEN DATE '0001-01-01' AND DATE '9999-12-31'"
    return f"({known} OR NOT isfinite({name}))" if c.endless else known


def sql_no_days(c, texts: list[str]) -> str | None:
    """The condition for these texts, which stand for dates in a column of dates."""
    name = sql_name(c.name)
    if engine() == "mysql":
        return f"{sql_as_text(name)} IN ({', '.join(map(sql_literal, texts))})"
    if engine() == "sqldump" or not all(_YEAR_10000.match(x) for x in texts):
        return None
    name = in_utc(name, c.moved) if has_zone(c) else name
    return f"{name if c.kind == 'date' else sql_as_date(name)} > DATE '9999-12-31' AND isfinite({name})"


_YEAR_10000 = re.compile("[0-9]{5}")


def sql_when(c, as_date: bool = False, ref: str = "", exact: bool = False, midnight: bool = False) -> str | None:
    """A date column as a date (or a timestamp) that can be compared. Dates that the source stores as text are converted,
    from the way they are written there; None when this engine has no safe way to do that. exact: keep parts of a second
    (SQLite). midnight: a day as its first moment (SQLite)."""
    name = ref + sql_name(c.name)
    as_date = as_date or c.kind == "date" and not midnight
    if c.text_date is not None:
        return _text_as_date(name, c.text_date, as_date, exact)
    if engine() == "sqlite":  # it has no date type: a date is text there, whatever the column declares
        return sqlite_when(name, as_date, exact)
    if has_zone(c):
        name = in_utc(name, c.moved)
    if c.gaps:
        name = f"CASE WHEN {a_day(c, name)} THEN {name} END"
    return sql_as_date(name) if as_date and c.kind == "timestamp" else name


def sql_dates(a, b, ref_a: str = "", ref_b: str = "", by_day: bool = True) -> tuple[str, str] | None:
    """Two date columns, ready to be compared the way the report compares them: as they are when both hold real dates or both
    real times, otherwise converted. by_day: a day and a time are compared as days; False: the day counts as its midnight."""
    if a.text_date is None and b.text_date is None and a.kind == b.kind and has_zone(a) == has_zone(b) and not (a.gaps or b.gaps or a.moved or b.moved) and a.sorts and b.sorts:
        return ref_a + sql_name(a.name), ref_b + sql_name(b.name)
    exact = any(c.split or c.text_date and any("." in x[10:] for x in c.text_date.layouts) for c in (a, b))
    if exact and engine() == "sqlite" and a.text_date and b.text_date and _sort_alike({*a.text_date.layouts, *b.text_date.layouts}, a.text_date.trim or b.text_date.trim):
        return or_null(a.text_date, ref_a + sql_name(a.name)), or_null(b.text_date, ref_b + sql_name(b.name))  # its functions know thousandths, no more
    mixed = a.kind != b.kind
    as_date = by_day and mixed or a.kind == b.kind == "date"
    midnight = mixed and not by_day and engine() == "sqlite"  # it compares text: a day needs a time next to one
    x, y = sql_when(a, as_date, ref_a, exact, midnight), sql_when(b, as_date, ref_b, exact, midnight)
    return (x, y) if x and y else None


def _sort_alike(layouts: set[str], trim: bool) -> bool:
    """Times that are written like this sort like the texts."""
    one = len(layouts) == 1 and re.fullmatch(r"9999-99-99[ T]99:99(:99(\.9+)?)?Z?", min(layouts))
    return not trim and bool(one or all(re.fullmatch(r"9999-99-99 99:99:99(\.9+)?", x) for x in layouts))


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
        if engine() == "postgresql" and not any(dates):  # which compares no whole number, nor a UUID, with a text
            text = [bool(TEXT_TYPE.search(x.declared_type or "")) for x in (p, c)]
            left, right = (sql_as_text(x) if any(text) and not is_text else x for x, is_text in zip((left, right), text))
        return f"{left} = {right}"
    if any(dates) and engine() == "oracle":  # it writes a date by the settings of the session
        return None
    return f"{sql_as_text(left)} = {sql_as_text(right)}"  # whole numbers on one side, text on the other


def sql_filled(c, ref: str = "", read: bool = False) -> str:
    """The condition "this column has a value": not a blank or a word that was read as empty in a text date, nor MySQL's 0000-00-00, nor NaN.
    read: a value that the report could read, too: not infinity among numbers, nor a day before the year 1."""
    name = ref + sql_name(c.name)
    if c.gaps and engine() == "mysql":
        return a_day(c, name)
    out = [a_day(c, name)] * (c.gaps and read) + [f"NOT {_is_nan(name)}"] * c.nan
    if read and c.aside and c.kind in ("integer", "decimal") and (odd := _no_number(c, name)):
        out.append(odd)
    if out:
        return f"({name} IS NOT NULL AND {' AND '.join(out)})"
    empties = c.text_date.empties if c.text_date is not None else ()
    if not empties:
        return f"{name} IS NOT NULL"
    said = _says_something(name, empties)
    return said if said.endswith(" IS NOT NULL") else f"({name} IS NOT NULL AND {said})"


def _says_something(name: str, empties: tuple[str, ...]) -> str:
    """The condition that a text is none of those that were read as empty. For Oracle, '' is NULL, and nothing is NOT IN a list that has a NULL."""
    if engine() == "oracle" and "" in empties:
        return " AND ".join([f"TRIM({name}) IS NOT NULL"] + [_says_something(name, empties[1:])] * (len(empties) > 1))
    return f"TRIM({name}) <> ''" if empties == ("",) else f"LOWER(TRIM({name})) NOT IN ({', '.join(map(sql_literal, empties))})"


def or_null(how, x: str) -> str:
    """A date that is stored as text, with NULL for the texts that were read as empty."""
    if not how.empties:
        return x
    return f"NULLIF({x}, '')" if how.empties == ("",) and not how.trim else f"CASE WHEN {_says_something(x, how.empties)} THEN {x} END"


def sql_grouped(columns) -> tuple[str, str]:
    """These columns for SELECT and for GROUP BY. Where '' and NULL both stand for no date, they are the same, as in the report."""
    names = [sql_name(c.name) for c in columns]
    by = [or_null(c.text_date, x) if c.text_date is not None and c.text_date.several else x for c, x in zip(columns, names)]
    return ", ".join(x if x == name else f"{x} AS {name}" for x, name in zip(by, names)), ", ".join(by)


def sql_exact(c, name: str | None = None) -> str:
    """A text for a comparison that minds capitals and accents, as the report does, where the database does not."""
    name = name or sql_name(c.name)
    kind = engine() if c.loose_text and c.is_text else ""
    return {"mysql": f"CONVERT({name} USING utf8mb4) COLLATE utf8mb4_bin", "sqlserver": f"{name} COLLATE Latin1_General_100_BIN2",
            "sqlite": f"{name} COLLATE BINARY"}.get(kind, name)


def sql_not_blank(c, ref: str = "") -> str:
    """The condition that a text is more than spaces. For Oracle, '' is NULL."""
    name = f"TRIM({ref}{sql_name(c.name)})"
    return f"{name} IS NOT NULL" if engine() == "oracle" else f"{name} <> ''"


def sql_empty(c, ref: str = "") -> str:
    """The condition "this column has no value": the opposite of sql_filled."""
    filled = sql_filled(c, ref)
    return f"NOT {filled}" if " AND " in filled else f"{filled.removesuffix(' IS NOT NULL')} IS NULL"


def sqlite_when(expr: str, as_date: bool, exact: bool) -> str:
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
    out = _any_text_as_date(name, how, as_date, exact)
    if out is None or not how.ends:
        return out
    x, kind = f"TRIM({name})" if how.trim else name, engine()  # the last day of the calendar is not moved to UTC, nor the first
    day, time = (f"LEFT({x}, {n})" if kind == "sqlserver" else f"SUBSTR({x}, 1, {n})" for n in (10, 19))
    here = (sqlite_when(time, as_date, exact) if kind == "sqlite" else
            f"TRY_CAST(REPLACE({time}, 'T', ' ') AS {'DATE' if as_date else 'DATETIME2'})" if kind == "sqlserver" else
            f"{'CAST' if kind in _NAMED else 'TRY_CAST'}({time} AS {'DATE' if as_date else 'TIMESTAMP'})")
    return f"CASE WHEN {day} IN ('0001-01-01', '9999-12-31') THEN {here} ELSE {out} END"


def _any_text_as_date(name: str, how, as_date: bool, exact: bool) -> str | None:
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
            return sqlite_when(x, as_date, exact) if all(_SQLITE_ISO.fullmatch(y) for y in layouts) else None
        if not how.padded:
            return None
        y, m, d = {"day": ("7, 4", "4, 2", "1, 2"), "month": ("7, 4", "1, 2", "4, 2")}.get(how.order, ("1, 4", "6, 2", "9, 2"))
        parts = f"substr({x}, {y}) || '-' || substr({x}, {m}) || '-' || substr({x}, {d})"
        return sqlite_when(parts if as_date or not how.has_time else f"{parts} || substr({x}, 11)", as_date, exact)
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


def sql_is_one_of(c, values, trim: bool = False, case: bool = False) -> str:
    """The condition "the column holds exactly one of these texts", also where the database compares it without regard to case
    or to spaces at the end. trim: the texts have no spaces around them; case: they differ from others by nothing else."""
    name, kind = f"TRIM({sql_name(c.name)})" if trim else sql_name(c.name), engine()
    end = "|" if kind in ("mysql", "sqlserver") and (c.loose_text or any(v != v.rstrip(" ") for v in values)) else ""
    if end:  # with something behind them, spaces at the end count
        name = (f"CONCAT(CONVERT({name} USING utf8mb4), '|') COLLATE utf8mb4_bin" if kind == "mysql" else
                f"CONCAT({name}, '|') COLLATE Latin1_General_100_BIN2")
    elif kind == "sqlite" and case:
        name += " COLLATE BINARY"
    return f"{name} IN ({', '.join(sql_literal(v + end) for v in values)})"


def sql_readable(*cols, ref: str = "") -> str:
    """What to add to a condition about numbers, where the report could not read all of them (NaN, infinity, 12 kg): AND ..."""
    return "".join(f" AND {sql_filled(c, ref, read=True)}" for c in cols if c.kind in ("integer", "decimal") and (c.aside or c.nan))


def sql_unreadable(c, ref: str = "") -> str | None:
    """The condition "there is a value that the report could not read as a number"; None for a text file, where such a column holds text."""
    name = ref + sql_name(c.name)
    odd = _no_number(c, name)
    parts = [f"NOT ({odd})"] * bool(odd) + [_is_nan(name)] * c.nan
    return f"{name} IS NOT NULL AND ({' OR '.join(parts)})" if parts else None


def _is_nan(name: str) -> str:
    return f"{name} = 'NaN'" if engine() == "postgresql" else f"{name} IS NAN" if engine() == "oracle" else f"isnan({name})"


def _no_number(c, name: str) -> str | None:
    """The condition that leaves out what was set aside in a column of numbers."""
    if engine() == "sqlite":
        return f"TYPEOF({name}) <> 'text' AND ABS({name}) < 9e999"
    if c.stored or c.aside == "VARCHAR" and engine() not in ("postgresql", "oracle"):
        return None  # a text file, where the column holds text in any case, or text that the query reads as numbers (sqlitetext.py)
    return f"NOT {sql_infinite(c, name)}"


def sql_infinite(c, name: str | None = None) -> str | None:
    """The condition "infinity, or minus infinity" for a column of numbers."""
    name = name or sql_name(c.name)
    return {"postgresql": f"{name} IN ('Infinity', '-Infinity')", "oracle": f"{name} IS INFINITE", "sqlite": f"{name} IN (9e999, -9e999)",
            "sqldump": None}.get(engine(), f"isinf({name})")


def _sql_part(part: str) -> str:
    """A piece of a text as SQL; one character that cannot be seen or typed by its number."""
    if len(part) > 1 or part.isprintable() and part != "\ufffd":
        return sql_literal(part)
    n = ord(part)
    return {"sqlite": f"char({n})", "mysql": f"CONVERT(0x{part.encode('utf-8').hex().upper()} USING utf8mb4)", "sqlserver": f"NCHAR({n})",
            "oracle": f"UNISTR('\\{n:04X}')"}.get(engine(), f"chr({n})")


def sql_contains(c, parts) -> str | None:
    """The condition "the column holds one of these pieces of text", written the same way: with its capitals and accents."""
    name, kind = sql_name(c.name), engine()
    if kind == "sqldump":
        return None  # nobody knows which functions the database has
    if kind == "mysql":
        name = f"CONVERT({name} USING utf8mb4) COLLATE utf8mb4_bin"
    find = {"sqlserver": lambda x: f"CHARINDEX({x}, {name} COLLATE Latin1_General_100_BIN2)", "sqlite": lambda x: f"instr({name}, {x})",
            "mysql": lambda x: f"INSTR({name}, {x})", "oracle": lambda x: f"INSTR({name}, {x})"}.get(kind, lambda x: f"strpos({name}, {x})")
    return " OR ".join(f"{find(_sql_part(p))} > 0" for p in parts)


def sql_length(expr: str) -> str:
    return {"sqlserver": "LEN", "mysql": "CHAR_LENGTH"}.get(engine(), "LENGTH") + f"({expr})"


def sql_no_match(expr: str, pattern: str) -> str | None:
    """The condition "expr as a whole does not match the pattern"; None where the engine has no such test."""
    whole = sql_literal(f"^(?:{pattern})$" if engine() == "postgresql" else f"^({pattern})$")
    if engine() == "postgresql":
        return f"{expr} !~ {whole}"
    if engine() == "mysql":
        return f"{expr} NOT REGEXP {whole}"
    if engine() == "oracle":
        return f"NOT REGEXP_LIKE({expr}, {whole})"
    if engine() in ("sqlserver", "sqlite"):
        return None
    return f"NOT regexp_full_match({expr}, {sql_literal(pattern)})"
