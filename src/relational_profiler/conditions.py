"""The conditions that users write in DuckDB's SQL (where and sql in a links file, --where): what they mean for the rows as they were read, and how the engine that
the data came from says the same, so that the SQL in a report lists the rows that were counted."""

from __future__ import annotations

import re
import unicodedata
from itertools import combinations

import duckdb

from .loader import FIRST_DAY, MESSY_FORMATS, PLAIN_NUMBER_RE, RAW, Column, InputError, Table, has_value, qi, ql, set_aside, short_error, stop_if_full
from .sqltext import TEXT_TYPE, a_day, engine, has_zone, in_utc, or_null, sql_exact, sql_name, sql_own_name, sqlite_when

WORDS = re.compile(r"""'(?:[^']|'')*'|--[^\n]*|(?:(?:"[^"]+"|[A-Za-z_]\w*)\s*\.\s*)?("(?:[^"]|"")+"|[A-Za-z_]\w*)""")
_IS_NULL = re.compile(r"\s*is\s+(not\s+)?null\b", re.I)
_COMPARED = r"[\s)]*(==?|<>|!=|[<>]=?|(not\s+)?in\s*\((\s*'([^']|'')*'\s*,)*)\s*"  # what stands between a column and a text: x <> '', TRIM(x) IN ('-', '')


def said_name(m) -> str:
    """The name in a match of WORDS, in lower case."""
    return (m[1][1:-1].replace('""', '"') if m[1][0] == '"' else m[1]).lower() if m[1] else ""


def is_column(m, sql: str) -> bool:
    """A name in a condition is no function, nor the type in DATE '2025-01-01', CAST(x AS date) and x::date, nor the unit in INTERVAL 1 day."""
    before, after = sql[:m.start()].rstrip().lower(), sql[m.end():].lstrip()
    return after[:1] != "(" and (m[1][0] == '"' or after[:1] != "'" and not re.search(r"(\bas|::|\binterval\s+('[^']*'|[0-9]+))$", before))


_AS_NUMBER = re.compile(r"[\s)]*(==?|<>|!=|[<>]=?|(not\s+)?in\s*\()\s*[+-]?\.?\d|[\s)]*[*/%+-]|\s*(not\s+)?between\s+[+-]?\.?\d", re.I)
_BESIDE_NUMBER = re.compile(r"\d\s*(==?|<>|!=|[<>]=?)\s*$|[*/%+-]\s*$")
_OF_A_TEXT = re.compile(r"\b(length|len|char_length|character_length|trim|ltrim|rtrim|upper|lower|substr|substring|left|right|replace|concat|instr|strpos|position"
                        r"|regexp\w*|contains|starts_with|ends_with|split_part|ascii|hex|typeof)\s*\([^()]*$", re.I)


def used_as_text(conditions) -> set[str]:
    """The names in these conditions that are not only used as numbers (amount > 0, quantity * price, amount IS NULL): amount LIKE '%EUR' needs the text."""
    out = set()
    for sql in conditions:
        out.add(sql.strip('"').lower())  # some are a name and nothing else
        out |= {said_name(m) for m in WORDS.finditer(sql) if m[1] and is_column(m, sql)
                and (_OF_A_TEXT.search(sql[:m.start()]) or not (_AS_NUMBER.match(after := sql[m.end():]) or _IS_NULL.match(after) or _BESIDE_NUMBER.search(sql[:m.start()])))}
    return out


def asks_for_empty(c: Column, after: str) -> bool:
    """A condition compares the column with a text that was read as empty (shipped <> '', seen = 'N/A'), so it means this text. after: what
    stands behind the column."""
    empties = ("", *c.stored.empties) if c.stored else c.text_date.empties if c.text_date else ()
    return bool(empties) and re.match(f"{_COMPARED}({'|'.join(re.escape(ql(x)) for x in empties)})(?!')", after, re.I) is not None


# ------------------------------------------------------------------ for the rows that were read

NO_DATE = f"'{FIRST_DAY}'"  # what '0000-00-00' is in a condition: a day before all others, as in MySQL
_INFINITE = {"inf", "-inf"}  # how 9e999 of SQLite is kept beside its column


def _as_given(t: Table, c: Column, q: str, ref: str) -> str:
    """The value that the source has, for a condition: infinity and not the last day, NaN and not nothing. 12 kg among numbers is no value."""
    kept = set_aside(c, ref)
    if c.kind not in ("date", "timestamp"):
        if t.format == "sqlite" and not (c.stored and c.stored.text) and _INFINITE & {v for v, _ in c.strays["values"]}:
            return f"CASE {kept} WHEN 'inf' THEN CAST('infinity' AS DOUBLE) WHEN '-inf' THEN CAST('-infinity' AS DOUBLE) ELSE {q} END"
        return q if t.format in (*MESSY_FORMATS, "sqlite") or c.stored else f"coalesce(TRY_CAST({kept} AS DOUBLE), {q})"
    kept = f"regexp_replace({kept}, '( .*)? BC$', ' (BC)\\1')" if c.aside == "VARCHAR" else kept  # 0044-03-15 10:00:00 BC
    return f"coalesce(TRY_CAST({kept} AS {c.db_type}), {q})"


def as_written(t: Table, sql: str) -> str:
    """A condition that the user wrote, for the rows of Table.every. Where the source stores dates as text, the condition was
    written for that text (created LIKE '2025-%'), so the column is turned back into it. A key made of whole numbers is kept
    as text, and is a number here (order_id > 1000), unless the condition needs the text: see check_condition(). '0000-00-00' is MySQL's way
    to say that there is no date: these rows are empty here. Those with a value that could not be read (12 kg) are not. What was read as empty in
    a database (a blank) is empty here, too, unless the condition asks for it (shipped <> ''). sql_condition says the same to the source."""
    cols, how = {c.name.lower(): c for c in t.columns}, t.ways.get(sql, ())
    again = {name: c.text_date.text_again for name, c in cols.items() if c.text_date and c.text_date.text_again("x")}
    days = set()
    if "'0000-00-00" in sql:
        days = {name for name, c in cols.items() if (c.zero_days or c.kind in ("date", "timestamp")) and not (c.raw and c.text_date)}
        for name in [x for x in days if cols[x].zero_days]:
            again[name] = lambda q, text=again.get(name, str): f"coalesce({text(q)}, {NO_DATE})"
    if "keys" not in how:
        again |= {name: "CAST({} AS BIGINT)".format for name in t.numbers}
    own = {t.name.lower(), t.name.lower().rsplit(".", 1)[-1]}  # orders.total: the tables have other names here
    if not (again or days or any(c.aside or c.raw for c in t.columns) or any(x in sql.lower() for x in own)):
        return sql
    last = None  # the column before the one that is looked at

    def one(m) -> str:
        nonlocal last
        if m[0].startswith("'0000-00-00"):
            return NO_DATE if (last in days if last else days) else m[0]
        name = said_name(m)
        if (c := cols.get(name)) is None:
            return m[0]
        x, ref, last, after = m[0], m[0][:len(m[0]) - len(m[1])], name, sql[m.end():]
        if ref.strip(' \t\r\n."').lower() in own:
            x, ref = m[1], ""
        if not is_column(m, sql):
            return x
        if c.raw and (asks_for_empty(c, after) or "days" in how and not (c.text_date or c.stored)):
            return ref + qi(c.name + RAW)
        if c.aside:
            if name not in again and _IS_NULL.match(after):
                return f"CASE WHEN {has_value(c, ref)} THEN 1 END"
            if not c.is_text and not c.text_date and "read" not in how:
                x = _as_given(t, c, x, ref)
        return again[name](x) if name in again else x

    return WORDS.sub(one, sql)


def why_text(*cols: Column) -> str:
    """For the message that a check cannot use a column: it stayed text because of a few values. They are not quoted: they may be personal data."""
    return "".join(f". {c.name}: {x}" for c in cols for x in c.notes if "so it was kept as text" in x)


def check_condition(con, t: Table, sql: str, what: str) -> None:
    """An InputError when sql is not a condition on this table. A value that cannot be converted is not quoted in the message: it may be
    personal data."""
    said = {said_name(m) for m in WORDS.finditer(sql)}
    if "'0000-00-00" in sql:
        for c in t.columns:
            if c.zero_days and not c.raw and c.name.lower() in said \
                    and con.execute(f"SELECT count(*) FILTER (WHERE NOT ({has_value(c)})) FROM {t.every}").fetchall()[0][0] > c.zero_days:
                raise InputError(f"{what} cannot be checked for {t.name}: {c.name} has empty values as well as 0000-00-00, and both are read as empty. "
                                 f"never_empty: {t.name}.{c.name} finds both")
    try:
        _try_condition(con, t, sql)
        if _reads_loosely(con, t, sql):
            t.ways[sql] += ("case",)
    except duckdb.Error as exc:
        stop_if_full(exc, "checking a condition")
        if isinstance(exc, (duckdb.ConversionException, duckdb.InvalidInputException, duckdb.OutOfRangeException)):
            text = "a value in the data cannot be converted to the type the condition needs (TRY_CAST helps)"
        else:
            text = short_error(exc)
            if "VARCHAR" in text and "ompar" in text:
                text += " (a code that is not a plain number is text: write zip = '01234', or CAST(zip AS BIGINT) > 1234)"
        raise InputError(f"{what} is not a valid condition for {t.name}: {text}{why_text(*(c for c in t.columns if c.name.lower() in said))}") from None


def _try_condition(con, t: Table, sql: str) -> None:
    """Finds out which keys in it are whole numbers, without zeros in front, and what the condition needs, for as_written(). read: the last day where
    the source has infinity, which cannot be subtracted; days: the text of dates in a SQLite file (created LIKE '2025-%'); keys: that of keys."""
    said = {said_name(m) for m in WORDS.finditer(sql)}
    keys = [c for c in t.columns if c.kind == "integer" and c.is_text and c.name.lower() in said - t.numbers
            and (t.imported or not TEXT_TYPE.search(c.declared_type or ""))]
    if keys and t.row_count:
        plain = con.execute(f"SELECT {', '.join(f'bool_and(regexp_full_match({qi(c.name)}, {ql(PLAIN_NUMBER_RE)}))' for c in keys)} FROM {t.sql}").fetchall()[0]
        t.numbers |= {c.name.lower() for c, ok in zip(keys, plain) if ok}
    there = [c for c in t.columns if c.name.lower() in said]
    can = ["read"] * any(c.aside for c in there) + ["days"] * any(c.raw and not (c.text_date or c.stored) for c in there) + ["keys"] * bool(said & t.numbers)
    failed = []
    for how in (some for n in range(len(can) + 1) for some in combinations(can, n)):
        t.ways[sql] = how
        try:
            con.execute(f"SELECT count(*) FILTER (WHERE ({as_written(t, sql)}\n)) FROM {t.every}").fetchall()
            return
        except duckdb.Error as exc:
            failed.append(exc)
    del t.ways[sql]
    raise failed[-1] if "keys" in can and not re.search("VARCHAR|STRING_LITERAL", str(failed[-1])) else failed[0]


def _reads_loosely(con, t: Table, sql: str) -> bool:
    """The engine would find other rows for a condition on texts, as capitals and accents do not count there, or not after LIKE (SQLite)."""
    said = {said_name(m) for m in WORDS.finditer(sql)}
    texts = [c for c in t.columns if c.name.lower() in said and c.is_text and c.kind == "text" and (c.loose_text or t.format == "sqlite" and re.search(r"\blike\b", sql, re.I))]
    if not texts:
        return False
    loosely = ", ".join(f"lower(strip_accents({qi(c.name)})) AS {qi(c.name)}" for c in texts)
    words = WORDS.sub(lambda m: _plain(m[0]) if m[0][0] == "'" else m[0], as_written(t, sql))
    try:
        exact, loose = (con.execute(f"SELECT count(*) FILTER (WHERE ({x}\n)) FROM {source}").fetchall()[0][0]
                        for x, source in ((as_written(t, sql), t.every), (words, f"(SELECT * REPLACE ({loosely}) FROM {t.every})")))
    except duckdb.Error as exc:
        stop_if_full(exc, "checking a condition")
        return True  # a text that is no plain word, such as a pattern for a date
    return exact != loose


def _plain(text: str) -> str:
    return "".join(x for x in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(x))


# ------------------------------------------------------------------ for the reader, in the SQL of the source

STRICT = ("postgresql", "sqldump", "mysql", "sqlserver", "oracle")  # a condition names a column with other capitals than here, or in quotes of another kind
WHOLE = ("sqlite", "postgresql", "sqldump", "sqlserver")  # 5 / 2 is 2
UNITS = ("second", "minute", "hour", "day", "week", "month", "year")
_OPERATOR = r"\s*(?:==?|<>|!=|[<>]=?)\s*"
_ONE = r"(?:true|false|(?:(?:date|timestamp)\s*)?'[^']*')\s*"
# what stands between a column and a value that it is compared with
_BESIDE = re.compile(rf"{_OPERATOR}|\s*(?:not\s+)?between\b\s*(?:{_ONE}and\b\s*)?|\s*(?:not\s+)?in\s*\(\s*(?:{_ONE},\s*)*", re.I)
_DAY = re.compile(r"'\s*(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d\d)(?::(\d\d)(\.\d+)?)?)?\s*'")
_LATER = re.compile(r"\s*([+-])\s*(?:(\d+)\b(?!\s*[.*/%])|interval\s+(?:'(\d+)\s*([a-z]+)'|'(\d+)'\s*([a-z]+)\b|(\d+)\s+([a-z]+)\b))", re.I)  # shipped <= ordered + INTERVAL 30 DAY


def sql_condition(t: Table, sql: str) -> str:
    """A condition of the user for the reader: with the names as this engine needs them (createdAt has quotes in PostgreSQL), NULL for what was read as
    empty, days as the engine compares them, and its way to say what it would take for something else, without a word: 5 / 2, shipped - ordered, status = 'new'
    where capitals do not count, and LENGTH, which counts bytes in MySQL. All other functions stay as they are."""
    return _Shown(t, sql).text()


class _Shown:
    def __init__(self, t: Table, sql: str):
        cols = {c.name.lower(): c for c in t.columns}
        self.sql, self.engine, self.ways, self.table = sql, engine(), t.ways.get(sql, ()), sql_own_name(t.name)
        self.found = list(WORDS.finditer(sql))
        self.named = [c if m[1] and (c := cols.get(said_name(m))) is not None and is_column(m, sql) else None for m in self.found]
        # dates that the engine knows as dates; not where the condition was written for their text (created LIKE '2025-%')
        self.dates = {i for i, c in enumerate(self.named) if c is not None and c.kind in ("date", "timestamp") and c.text_date is None and "days" not in self.ways}
        # DuckDB makes dates of the texts beside them. In SQLite both are texts, of which 2025-01-31 00:00:00 is later than 2025-01-31: so they are written
        # as the column has them, and a column that has them in several ways is converted
        self.beside: dict[int, int] = {}  # the word that is a day -> the one that is the column
        if self.engine in ("sqlite", "sqlserver", "oracle"):
            self.beside = {i: k for i, m in enumerate(self.found) if _DAY.fullmatch(m[0]) and (k := self._column(i)) in self.dates}
        times = [self.named[i] for i in self.dates if self.named[i].kind == "timestamp"]
        self.timed = bool(times) or any(self._type(i) == "timestamp" for i in self.beside) or any("interval" in (_LATER.match(self._after(i)) or " ")[0].lower() for i in self.dates)
        self.exact = not all(c.sorts for c in times) and any(c.split for c in times)

    def text(self) -> str:
        out, done = [], 0
        for i, m in enumerate(self.found):
            if m.start() >= done:  # not written already, together with the one before it
                x, end = self._word(i)
                out += [self._between(done, m.start()), x]
                done = end
        return "".join(out) + self._between(done, len(self.sql))

    # -------------------------------------------------------------- where a word stands
    def _after(self, i: int) -> str:
        return self.sql[self.found[i].end():]

    def _gap(self, i: int, j: int) -> str:
        return self.sql[self.found[i].end():self.found[j].start()]

    def _type(self, i: int) -> str:
        """The word before a day: date, timestamp or nothing."""
        word = self.found[i - 1][0].lower() if i and not self._gap(i - 1, i).strip() else ""
        return word if word in ("date", "timestamp") else ""

    def _column(self, i: int) -> int | None:
        """The column that a value is compared with."""
        start = self.found[i - 1 if self._type(i) else i].start()
        before = next((k for k in range(i - 1, -1, -1) if self.named[k] is not None), None)
        if before is not None and _BESIDE.fullmatch(self.sql[self.found[before].end():start]):
            return before
        after = i + 1 < len(self.found) and self.named[i + 1] is not None
        return i + 1 if after and re.fullmatch(_OPERATOR, self._gap(i, i + 1)) else None

    def _alone(self, i: int) -> bool:
        """The word is a condition by itself: NOT active, (active OR total > 5). Not in: qty BETWEEN 1 AND most."""
        before = self.sql[:self.found[i].start()]
        if not re.match(r"[\s)]*($|(and|or|then)\b)", self._after(i), re.I) or not re.search(r"(^|\b(and|or|not|when))[\s(]*$", before, re.I):
            return False
        range_of = re.split(r"\bbetween\b", before, flags=re.I)
        return len(range_of) == 1 or len(re.findall(r"\band\b", range_of[-1], re.I)) != 1

    # -------------------------------------------------------------- what is written for it
    def _between(self, start: int, end: int) -> str:
        """The operators between two words."""
        text = self.sql[start:end]
        if self.engine in STRICT:
            text = text.replace("==", "=")
        if self.engine in WHOLE:
            text = re.sub(r"\s*(?<![/*])/(?![/*])", lambda m: m[0] if self._decimal(start + m.start(), start + m.end()) else " * 1.0 /", text)
        return text

    def _decimal(self, start: int, end: int) -> bool:
        """The number before or after a / has decimals already. SQLite keeps 10.00 as 10."""
        before, after = self.sql[:start], self.sql[end:]
        if re.search(r"\d*\.\d*$", before) or re.match(r"\s*\d*\.\d", after):
            return True
        return self.engine != "sqlite" and any(c is not None and c.kind == "decimal" and (m.end() == start or m.start() == end + len(after) - len(after.lstrip()))
                                               for m, c in zip(self.found, self.named))

    def _word(self, i: int) -> tuple[str, int]:
        """What to write for a word, and where the text ends that this stands for."""
        m, c = self.found[i], self.named[i]
        if c is not None:
            return self._value(i, c)
        if i in self.beside:
            return self._day(i), m.end()
        if i + 1 in self.beside and self._type(i + 1):  # DATE '2025-01-31'
            return self._day(i + 1), self.found[i + 1].end()
        word, end = m[0].lower(), m.end()
        if word in ("true", "false"):
            k = self._column(i)
            if self.engine == "sqlserver" or self.engine in ("postgresql", "oracle") and k is not None and self.named[k].kind in ("integer", "decimal"):
                return str(int(word == "true")), end
        elif word in ("length", "len") and self._after(i).lstrip()[:1] == "(":
            return {"mysql": "CHAR_LENGTH", "sqlserver": "LEN"}.get(self.engine, "LENGTH" if self.engine in ("sqlite", "postgresql", "oracle") else m[0]), end
        elif word == "ilike" and self.engine in ("sqlite", "mysql", "sqlserver"):
            return "LIKE", end  # capitals do not count in it
        elif word == "like" and self.engine == "sqlite" and "case" in self.ways and i + 1 < len(self.found) and self.found[i + 1][0][0] == "'" \
                and not re.match(r"\s*escape\b", self._after(i + 1), re.I):
            pattern = re.sub(r"[\[*?%_]", lambda x: {"%": "*", "_": "?"}.get(x[0], f"[{x[0]}]"), self.found[i + 1][0])
            return f"GLOB {pattern}", self.found[i + 1].end()  # LIKE without regard to capitals is the only one it has
        return m[0], end

    def _name(self, i: int) -> str:
        """A column as this engine needs it, behind the name of the table where the user wrote one."""
        m, name = self.found[i], sql_name(self.named[i].name)
        if self.engine not in STRICT:
            return m[0]
        return f"{self.table}." * (len(m[0]) > len(m[1])) + (name if m[1][0] == '"' or name[0] in '"`[' else m[1])

    def _value(self, i: int, c: Column) -> tuple[str, int]:
        x, after, end = self._name(i), self._after(i), self.found[i].end()
        if asks_for_empty(c, after):
            return x, end
        if c.text_date is not None:
            return or_null(c.text_date, x), end
        if self.engine == "sqlite" and c.strays and not c.is_text and not _IS_NULL.match(after) and {v for v, _ in c.strays["values"]} - _INFINITE:
            return f"CASE WHEN TYPEOF({x}) <> 'text' THEN {x} END", end  # it would calculate with 12 kg as 12, and compare it as a text
        if i in self.dates:
            return self._days_apart(i) or self._later(i) or (self._in_sqlite(i, x) if self.engine == "sqlite" else self._as_read(c, x, after), end)
        if self._alone(i) and (c.kind == "boolean" and self.engine == "sqlserver" or self.engine in ("sqlserver", "postgresql", "oracle") and c.kind in ("integer", "decimal")
                               and not c.is_text):
            return f"{x} {'= 1' if c.kind == 'boolean' else '<> 0'}", end
        if "case" in self.ways and not _IS_NULL.match(after) and not re.match(r"\s*(not\s+)?ilike\b", after, re.I):
            return sql_exact(c, x), end
        return x, end

    def _as_read(self, c: Column, x: str, after: str = "") -> str:
        """0000-00-00 was read as empty, unless the condition asks for it, and times with a time zone were read in UTC."""
        if c.gaps and self.engine == "mysql" and "'0000-00-00" not in self.sql:
            return f"CASE WHEN {a_day(c, x)} THEN {x} END"
        return in_utc(x) if has_zone(c) and not _IS_NULL.match(after) else x

    def _days_apart(self, i: int) -> tuple[str, int] | None:
        """shipped - ordered: the days between two days."""
        if not (i + 1 in self.dates and self.named[i].kind == self.named[i + 1].kind == "date" and self._gap(i, i + 1).strip() == "-"):
            return None
        a, b = (self._as_read(self.named[k], self._name(k)) for k in (i, i + 1))
        text = {"sqlite": f"(julianday({a}) - julianday({b}))", "mysql": f"DATEDIFF({a}, {b})", "sqlserver": f"DATEDIFF(DAY, {b}, {a})"}.get(self.engine)
        return (text, self.found[i + 1].end()) if text else None

    def _later(self, i: int) -> tuple[str, int] | None:
        """ordered + 30, ordered + INTERVAL 2 HOUR, ordered - INTERVAL '2 weeks'."""
        m = _LATER.match(self._after(i))
        if m is None or self.engine not in ("sqlite", "postgresql", "mysql", "sqlserver", "oracle"):
            return None
        (n, unit), c = next((m[k], m[k + 1] or "") for k in (3, 5, 7) if m[k]) if not m[2] else (m[2], "day"), self.named[i]
        unit, x = unit.lower().removesuffix("s"), self._as_read(c, self._name(i))
        if unit not in UNITS or self.engine in ("sqlite", "oracle") and unit in ("month", "year"):  # their February has other days
            return None
        if self.engine in ("sqlite", "oracle") and unit == "week":
            n, unit = str(int(n) * 7), "day"
        if self.engine == "sqlite":
            how = "strftime('%Y-%m-%d %H:%M:%f'," if self.exact else "datetime(" if self.timed else "date("
            text = f"{how}{' ' * self.exact}{x}, '{m[1]}{n} {unit}s')"
        elif self.engine == "sqlserver":
            text = f"DATEADD({unit.upper()}, {m[1].strip('+')}{n}, {f'CAST({x} AS DATETIME2)' if c.kind == 'date' and unit in UNITS[:3] else x})"
        elif m[2] and self.engine != "mysql":  # it adds days itself
            return None
        else:
            text = f"{x} {m[1]} " + (f"INTERVAL {n} {unit.upper()}" if self.engine == "mysql" else f"NUMTODSINTERVAL({n}, '{unit.upper()}')" if self.engine == "oracle" else f"INTERVAL '{n} {unit}'")
        return text, self.found[i].end() + m.end()

    def _whole_day(self, k: int) -> bool:
        """A column of days that is compared with days only."""
        return self.named[k].kind == "date" and not any(self._type(i) == "timestamp" for i, of in self.beside.items() if of == k)

    def _day(self, i: int) -> str:
        """A day beside a column of dates."""
        y, m, d, hour, minute, second, part = _DAY.fullmatch(self.found[i][0]).groups()
        day, k = f"{y}-{int(m):02d}-{int(d):02d}", self.beside[i]
        time = f"{int(hour or 0):02d}:{minute or '00'}:{second or '00'}"
        if self.engine == "oracle":
            if self._type(i):
                return self.sql[self.found[i - 1].start():self.found[i].end()]
            return f"DATE '{day}'" if hour is None or self._whole_day(k) else f"TIMESTAMP '{day} {time}{part or ''}'"
        if self.engine == "sqlserver":
            return self.found[i][0]
        if self._whole_day(k):
            return f"'{day}'"
        return f"'{day} {time}{f'{float(part or 0):.3f}'[1:] if self.exact else part or ''}'"

    def _in_sqlite(self, i: int, x: str) -> str:
        c = self.named[i]
        if _IS_NULL.match(self._after(i)):
            return x
        plain = c.sorts if c.kind == "timestamp" else not self.timed or self._whole_day(i) and i in self.beside.values()
        return x if plain and not (self.exact and (c.kind == "timestamp" or not self._whole_day(i))) else sqlite_when(x, False, self.exact)
