"""How values are written in text files: words for "empty", numbers with thousands separators, dates in day/month or
month/day order, whole numbers written as 42.0. Used for CSV, Excel and JSON, where nothing declares a type; the dates
also for text columns of sources that do have types: SQLite, Parquet, DuckDB, SQL dumps, DataFrames and databases
(`read_text_dates`).

Everything here is decided on all values of a column and never by guessing: a date like 03/04/2025 is read only when
other values of the same column show which part is the day. What was changed is said in a note on the column.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from .util import n_of

# Words that mean "no value". NA and None are real values in places (NA is Namibia and North America), so they count
# as empty only in a column whose other values are all numbers or dates.
NULL_WORDS = ("", "n/a", "#n/a", "null", "(null)", "nan", "\\n", "-", "--")
MAYBE_NULL_WORDS = ("na", "none", "nil")

_TIME = r"[0-9]{1,2}:[0-9]{2}(:[0-9]{2})?"
US_NUMBER_RE = r"[+-]?[$€£]? ?([0-9]{1,3}(,[0-9]{3})+|[0-9]+)(\.[0-9]+)?"
EU_NUMBER_RE = r"[+-]?[$€£]? ?([0-9]{1,3}(\.[0-9]{3})+|[0-9]+)(,[0-9]+)?"
EU_SURE_RE = r".*,([0-9]{1,2}|[0-9]{4,})"  # 12,5 or 1.234,50: the comma cannot be a thousands separator
FLOAT_ID_RE = r"[0-9]+\.0+"
PARTS_RE = rf"[0-9]{{1,2}}([/.\-])[0-9]{{1,2}}([/.\-])[0-9]{{4}}([ T]{_TIME})?"  # 31/12/2025, 31.12.2025 14:05
YMD_RE = rf"[0-9]{{4}}[/.][0-9]{{1,2}}[/.][0-9]{{1,2}}([ T]{_TIME})?"  # 2025/12/31
ZONED_RE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?(Z|[+-][0-9]{2}(:?[0-9]{2})?)?"

DAY_FIRST = ["%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y"]
MONTH_FIRST = ["%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y"]
YEAR_FIRST = ["%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d"]


MOSTLY_DATES = 0.8  # a text column with at least this share of valid dates, but other values too, gets a note
FEW_DATES = 5
DATEISH = re.compile(r"\s*([0-9]{4}[-/.][0-9]{1,2}[-/.][0-9]{1,2}|[0-9]{1,2}[/.\-][0-9]{1,2}[/.\-][0-9]{4})([ T].*)?$")


@dataclass
class TextDate:
    """How the dates of a text column are written in the source: for the SQL that is shown (sqltext.py), and for the
    user's own conditions, which see the text."""
    order: str  # iso (2025-12-31), zoned (the same with a time zone), or what comes first: day, month, year
    layouts: tuple[str, ...]  # the values with every digit as 9: "99.99.9999", "9999-99-99 99:99"
    empties: tuple[str, ...] = ()  # words read as empty, in lower case: "", "n/a"
    trim: bool = False  # some values have spaces around them

    def formats(self) -> list[str] | None:
        """The strptime formats of the layouts, or None when one of them cannot be written as a format."""
        out = []
        for x in self.layouts:
            m = re.fullmatch(r"(9+)([/.\-])(9+)([/.\-])(9+)(?:([ T])9{1,2}:99(:99)?(\.9+)?(Z)?)?", x)
            if not m or len(m[8] or ".999") not in (4, 7):
                return None
            a, b, c = {"day": "dmY", "month": "mdY"}.get(self.order, "Ymd")
            f = f"%{a}{m[2]}%{b}{m[4]}%{c}"
            if m[6]:
                f += f"{m[6]}%H:%M" + (":%S" if m[7] else "") + ({4: ".%g", 7: ".%f"}[len(m[8])] if m[8] else "") + (m[9] or "")
            out.append(f)
        return list(dict.fromkeys(out))

    @property
    def padded(self) -> bool:
        """Days, months and hours always have two digits, so every part has a fixed place."""
        day = "99[/.-]99[/.-]9999" if self.order in ("day", "month") else "9999[/.-]99[/.-]99"
        return all(re.fullmatch(day + "([ T]99:99.*)?", x) for x in self.layouts)

    @property
    def has_time(self) -> bool:
        return any(":" in x for x in self.layouts)

    def text_again(self, q: str) -> str | None:
        """DuckDB: the stored text, made from the date it was read as. None when the values are written in more than one
        way: then nobody knows any more which row had which."""
        f = self.formats()
        return f"strftime({q}, '{f[0]}')" if f and len(self.layouts) == 1 and self.padded and not self.trim else None


def mostly_dates(values) -> bool:
    """A first look at some values: at least half of them are written like dates (or all are empty, which says nothing)."""
    seen = [x for x in values if x is not None and x.strip().lower() not in NULL_WORDS + MAYBE_NULL_WORDS]
    return 2 * sum(1 for x in seen if DATEISH.match(x)) >= len(seen)


def _list(words) -> str:
    return ", ".join("'" + w.replace("'", "''") + "'" for w in words)


def _slashes(v: str) -> str:
    return f"replace(replace(replace({v}, '.', '/'), '-', '/'), 'T', ' ')"


def with_seconds(v: str) -> str:
    """2025-12-31T10:00+02:00 -> 2025-12-31T10:00:00+02:00: DuckDB 1.x reads no time zone after a time without seconds."""
    return f"regexp_replace({v}, '^(.{{13}}:[0-9]{{2}})(Z|[+-])', '\\1:00\\2')"


def _parse(v: str, formats: list[str]) -> str:
    return f"try_strptime({_slashes(v)}, [{_list(formats)}])"


def _number(v: str, european: bool) -> str:
    body = f"regexp_replace({v}, '[$€£ ]', '', 'g')"
    if european:
        return f"replace(replace({body}, '.', ''), ',', '.')"
    return f"replace({body}, ',', '')"


COUNTS = 19


def _numbers(v: str) -> tuple[str, str]:
    """The first and the second number of 03/04/2025."""
    return (f"TRY_CAST(regexp_extract({v}, '^([0-9]+)', 1) AS INTEGER)",
            f"TRY_CAST(regexp_extract({v}, '^[0-9]+[^0-9]([0-9]+)', 1) AS INTEGER)")


def counts_sql(q: str, i: int, text: bool = False) -> str:
    """One set of counts for a text column; `read_as` turns them into a decision. text: the column certainly holds
    text (or codes), so only the words for empty are counted."""
    from .loader import DATE_RE, DEC_RE, INT_RE, LEADING_ZERO_RE, TS_RE

    v = f"trim({q})"
    real = f"lower({v}) NOT IN ({_list(NULL_WORDS + MAYBE_NULL_WORDS)})"

    def like(rx: str, more: str = "") -> str:
        return f"count(*) FILTER (WHERE {real} AND regexp_full_match({v}, '{rx}'){more})"

    first, second = _numbers(v)
    parts = [
        f"count({q}) FILTER (WHERE lower({v}) IN ({_list(NULL_WORDS)}))",
        f"count({q}) FILTER (WHERE lower({v}) IN ({_list(MAYBE_NULL_WORDS)}))",
        like(INT_RE), like(LEADING_ZERO_RE), like(DEC_RE), like(FLOAT_ID_RE), like(US_NUMBER_RE), like(EU_NUMBER_RE),
        like(EU_SURE_RE),
        like(DATE_RE, f" AND TRY_CAST({v} AS DATE) IS NOT NULL"),
        like(TS_RE, f" AND TRY_CAST({v} AS TIMESTAMP) IS NOT NULL"),
        like(ZONED_RE, f" AND TRY_CAST({with_seconds(v)} AS TIMESTAMPTZ) IS NOT NULL"),
        f"count(*) FILTER (WHERE {real} AND lower({v}) IN ('true', 'false'))",
        like(PARTS_RE), like(PARTS_RE, f" AND {first} > 12"), like(PARTS_RE, f" AND {second} > 12"),
        like(YMD_RE, f" AND {_parse(v, YEAR_FIRST)} IS NOT NULL"),
        like(PARTS_RE, f" AND {_parse(v, DAY_FIRST)} IS NOT NULL"), like(PARTS_RE, f" AND {_parse(v, MONTH_FIRST)} IS NOT NULL"),
    ]
    assert len(parts) == COUNTS
    if text:
        parts[2:] = ["0"] * (COUNTS - 2)
    return ", ".join(f"{p} AS m{i}_{k}" for k, p in enumerate(parts))


def _dates(col, v: str, real: int, counts) -> tuple | None:
    """(kind, storage type, reading expression, note, order) when every value is a valid date or time. Otherwise None, with
    a note when nearly all of them are."""
    noted = len(col.notes)
    how = _decide(col, v, real, counts)
    col.dateish = how is not None or len(col.notes) > noted
    return how


def _decide(col, v: str, real: int, counts) -> tuple | None:
    dates, stamps, zoned, parts, day1, day2, ymd, day_ok, month_ok = counts
    if dates == real:
        return "date", "DATE", f"TRY_CAST({v} AS DATE)", None, "iso"
    if dates + stamps == real:
        return "timestamp", "TIMESTAMP", f"TRY_CAST({v} AS TIMESTAMP)", None, "iso"
    if zoned + dates == real:
        return "timestamp", "TIMESTAMP", _utc(with_seconds(v)), "holds times with a time zone; compared in UTC", "zoned"
    if ymd == real:
        return "timestamp", "TIMESTAMP", _parse(v, YEAR_FIRST), None, "year"
    if parts == real and not (day1 and day2):
        if not day1 and not day2:
            col.notes.append("looks like dates, but no value shows whether the day or the month comes first; kept as text")
            return None
        if (day_ok if day1 else month_ok) == real:
            return ("timestamp", "TIMESTAMP", _parse(v, DAY_FIRST if day1 else MONTH_FIRST),
                    f"written {'day/month' if day1 else 'month/day'}/year; read as dates", "day" if day1 else "month")
    good = max(dates + zoned, ymd, day_ok, month_ok)
    if good < real and good >= max(FEW_DATES, MOSTLY_DATES * real):
        if parts == real and day_ok + month_ok > real and min(day1, day2) > 1:
            col.notes.append("looks like dates, but some values put the day first and others the month; kept as text")
        else:
            col.notes.append(f"{good:,} of {n_of(real, 'value')} are dates and {n_of(real - good, 'value')} "
                             f"{'is' if real - good == 1 else 'are'} not, so it was kept as text and left out of the date checks")
    elif parts == real:
        col.notes.append("looks like dates, but some values put the day first and others the month; kept as text")
    return None


def _utc(v: str) -> str:
    return f"CAST(TRY_CAST({v} AS TIMESTAMPTZ) AT TIME ZONE 'UTC' AS TIMESTAMP)"


NO_SECONDS = re.compile(r"9999-99-99[ T]99:99(Z|[+-]).*")
MAX_LAYOUT = 60  # characters: no date is longer
VALID = "\x01"  # a character that no text file holds


def _way(layout: str) -> str | None:
    """The way of writing dates that a layout belongs to."""
    from .loader import DATE_RE, TS_RE

    ways = {"date": DATE_RE, "stamp": TS_RE, "zoned": ZONED_RE, "year": YMD_RE, "parts": PARTS_RE}
    return next((k for k, rx in ways.items() if re.fullmatch(rx, layout)), None)


def _strptime(v: str, order: str, layouts) -> str:
    """The dates of these layouts by their exact formats: many times faster than trying every known one."""
    return f"try_strptime({v}, [{_list(TextDate(order, tuple(layouts)).formats())}])"


def _read_way(v: str, way: str, layouts) -> str:
    """The value read in one of the ways that need no choice between day and month."""
    if way == "zoned":
        return f"TRY_CAST({with_seconds(v) if any(map(NO_SECONDS.fullmatch, layouts)) else v} AS TIMESTAMPTZ)"
    return _strptime(v, "year", layouts) if way == "year" else f"TRY_CAST({v} AS {'DATE' if way == 'date' else 'TIMESTAMP'})"


def _layout_sql(q: str, seen) -> str:
    """SQL for the layout of a value: every digit as 9. The layout of the first rows (seen) is tested first, by reading
    the value as what it seems to be. That is much cheaper, and the layout then has VALID in front."""
    sql = f"left(translate({q}, '012345678', '999999999'), {MAX_LAYOUT})"
    common = Counter(re.sub("[0-9]", "9", x) for x in seen if x).most_common(1)
    guess = common[0][0] if common else ""
    way = _way(guess)
    if way is None:
        return sql
    read = (f"coalesce({_strptime(q, 'day', [guess])}, {_strptime(q, 'month', [guess])})" if way == "parts" else
            _read_way(q, way, [guess]))
    return f"CASE WHEN {q} LIKE '{guess.replace('9', '_')}' AND {read} IS NOT NULL THEN '{VALID}{guess}' ELSE {sql} END"


class _Layouts:
    """What one look at every row says about a text column: its layouts and how many rows have them."""

    def __init__(self, q: str, sql: str, rows: dict):
        self.q, self.sql = q, sql
        self.empty, self.words, self.trim = 0, set(), False
        self.real = 0  # rows that are not empty
        self.ways: dict[str, Counter] = {}  # way -> layout -> rows
        self.valid: Counter = Counter()  # way -> rows known to be valid dates
        self.unsure: dict[str, list] = {}  # way -> the layouts whose rows must still be read
        for label, n in rows.items():
            proven, raw = label[:1] == VALID, label.lstrip(VALID)
            layout = raw.strip(" ")
            self.trim = self.trim or layout != raw
            if layout.lower() in NULL_WORDS + MAYBE_NULL_WORDS:
                self.empty += n
                self.words.add(layout.lower())
                continue
            self.real += n
            if way := _way(layout):
                self.ways.setdefault(way, Counter())[layout] += n
                if proven and way != "parts":
                    self.valid[way] += n
                else:
                    self.unsure.setdefault(way, []).append(label)

    @property
    def v(self) -> str:
        return f"trim({self.q})" if self.trim else self.q

    def tests(self) -> dict[str, str]:
        """name -> the SQL that counts valid dates among the rows that are not known to be."""
        out = {}
        for way, labels in self.unsure.items():
            where = f"count(*) FILTER (WHERE {self.sql} IN ({_list(labels)}) AND "
            layouts = list(self.ways[way])
            if way == "parts":
                out |= {o: f"{where}{_strptime(self.v, o, layouts)} IS NOT NULL)" for o in ("day", "month")}
            else:
                out[way] = f"{where}{_read_way(self.v, way, layouts)} IS NOT NULL)"
        return out

    def counts(self, con, from_sql: str, tested: dict) -> list[int]:
        """What _dates decides on."""
        ok = {w: self.valid[w] + tested.get(w, 0) for w in ("date", "stamp", "zoned", "year")}
        parts, day_ok, month_ok = sum(self.ways.get("parts", {}).values()), tested.get("day", 0), tested.get("month", 0)
        if parts and max(day_ok, month_ok) == parts:  # one order fits everywhere: what the other cannot read is over 12
            day1, day2 = parts - month_ok, parts - day_ok
        elif parts:
            day1, day2 = con.execute(f"SELECT {counts_of_parts(self.q)} FROM {from_sql}").fetchall()[0]
        else:
            day1 = day2 = 0
        return [ok["date"], ok["stamp"], ok["zoned"] + ok["stamp"], parts, day1, day2, ok["year"], day_ok, month_ok]


def counts_of_parts(q: str) -> str:
    """How often the first and the second number of 03/04/2025 are over 12."""
    v = f"trim({q})"
    return ", ".join(f"count(*) FILTER (WHERE regexp_full_match({v}, '{PARTS_RE}') AND {n} > 12)" for n in _numbers(v))


def read_text_dates(con, from_sql: str, cols: list, keep: set[str], mentioned: set[str], whole: bool = True) -> None:
    """Read text columns of a source that has types as dates, by the rules for text files, when every value that is not
    empty is a valid one. keep: columns of declared links, compared as the text that they are. mentioned: names in the
    user's own conditions (lower case). whole: False when a database table was read in part: other rows may hold
    something else, and the SQL that is offered would stop at it."""
    for start in range(0, len(cols), 40):
        part = cols[start:start + 40]
        look = con.execute(f"SELECT {', '.join(map(_q, part))} FROM {from_sql} LIMIT 1000").fetchall()
        layouts = [_layout_sql(_q(c), seen) for c, seen in zip(part, zip(*look) if look else [()] * len(part))]
        rows = con.execute(f"SELECT {', '.join(f'histogram({x})' for x in layouts)} FROM {from_sql}").fetchall()[0]
        seen = [_Layouts(_q(c), sql, found or {}) for c, sql, found in zip(part, layouts, rows)]
        tests = {(i, name): sql for i, x in enumerate(seen) for name, sql in x.tests().items()}
        tested = dict(zip(tests, con.execute(f"SELECT {', '.join(tests.values())} FROM {from_sql}").fetchall()[0])) if tests else {}
        for i, (c, x) in enumerate(zip(part, seen)):
            _read_column(con, from_sql, c, x, x.counts(con, from_sql, {n: k for (j, n), k in tested.items() if j == i}),
                         keep, mentioned, whole)


def _read_column(con, from_sql: str, c, x: _Layouts, counts: list[int], keep: set[str], mentioned: set[str], whole: bool) -> None:
    how = _dates(c, x.v, x.real, counts) if x.real else None
    if how is None:
        return
    kind, db_type, expr, note, order = how
    if not whole:
        c.notes.append("holds dates stored as text; only part of the table was read, so it was kept as text and left "
                       "out of the date checks")
        return
    rows = sum(x.ways.values(), Counter())
    stored = TextDate(order, tuple(sorted(rows)), tuple(sorted(x.words)), x.trim)
    if c.name.lower() in keep and stored.layouts != ("9999-99-99",):
        c.notes.append("holds dates stored as text; kept as text, because a declared link compares the text")
        return
    if c.name.lower() in mentioned and stored.text_again("x") is None:
        c.notes.append("holds dates stored as text in more than one way; kept as text, because your own conditions use it")
        return
    if order == "zoned":
        expr = _utc(with_seconds(x.v) if any(map(NO_SECONDS.fullmatch, rows)) else x.v)
    elif order != "iso":
        expr = _strptime(x.v, order, [k for k, _ in rows.most_common()])  # the most common layout is tried first
        if not stored.has_time or not con.execute(
                f"SELECT 1 FROM {from_sql} WHERE {expr} <> date_trunc('day', {expr}) LIMIT 1").fetchall():
            kind, db_type, expr = "date", "DATE", f"CAST({expr} AS DATE)"
    # what is read as empty (a blank, N/A) is no date, so the expression gives NULL for it
    c.kind, c.db_type, c.text_reason, c.text_date, c.read_expr = kind, db_type, None, stored, expr
    what = "dates" if kind == "date" else "dates and times"
    c.notes.append(f"stored as text; read as {what}" if note is None or order == "zoned" else
                   f"stored as text, {note.split(';')[0]}; read as {what}")
    if order == "zoned":
        c.notes.append(note)
    if gone := x.empty:
        c.notes.append(f"{gone:,} {'value is' if gone == 1 else 'values are'} "
                       f"{'blank' if x.words == {''} else 'a word for empty (N/A, NULL, -)' if gone == 1 else 'words for empty (N/A, NULL, -)'}"
                       f"; read as empty")


def _q(c) -> str:
    return '"' + c.name.replace('"', '""') + '"'


def read_as(col, q: str, row, filled: int) -> None:
    """Set the kind, storage type, reading expression and notes of a column that a strict look left as text."""
    nulls, maybe, ints, zeros, decs, float_ids, us, eu, eu_sure, _, _, _, bools = row[:13]
    v = f"trim({q})"
    real = filled - nulls - maybe
    if filled and real + maybe == 0:
        col.kind, col.read_expr = "empty", "CAST(NULL AS VARCHAR)"
        col.notes.append("every value is a word for empty (N/A, NULL, -); read as empty")
        return
    kind = expr = None
    note = None
    if col.id_like:
        if real and ints + float_ids == real and float_ids:
            kind, expr = "integer", f"regexp_replace({v}, '\\.0+$', '')"
            col.db_type = "VARCHAR"
            col.text_reason = "the name looks like an identifier or code (whole numbers written like 42.0)"
            note = f"{n_of(float_ids, 'whole number')} {'is' if float_ids == 1 else 'are'} written like 42.0; the .0 was left out"
        elif real and ints == real:
            kind, expr = "integer", q
    elif real:
        if decs == real:
            if zeros:
                kind, expr = ("integer" if ints == real else "text"), q
                col.id_like, col.text_reason = True, "some values have leading zeros"
            elif ints == real:
                kind, expr, col.db_type = "integer", f"TRY_CAST({v} AS BIGINT)", "BIGINT"
            else:
                kind, expr, col.db_type = "decimal", f"TRY_CAST({v} AS DOUBLE)", "DOUBLE"
        elif us == real and not zeros:
            kind, expr, col.db_type = "decimal", f"TRY_CAST({_number(v, False)} AS DOUBLE)", "DOUBLE"
            note = "written with thousands separators or a currency sign (1,234.50); read as numbers"
        elif eu == real and eu_sure and not zeros:
            kind, expr, col.db_type = "decimal", f"TRY_CAST({_number(v, True)} AS DOUBLE)", "DOUBLE"
            note = "written with a decimal comma (1.234,50); read as numbers"
        elif bools == real:
            kind, expr, col.db_type = "boolean", f"TRY_CAST(lower({v}) AS BOOLEAN)", "BOOLEAN"
        elif how := _dates(col, v, real, [row[k] for k in (9, 10, 11, 13, 14, 15, 16, 17, 18)]):
            kind, col.db_type, expr, note, _ = how
    if kind in (None, "text"):
        words = NULL_WORDS if maybe or not kind else NULL_WORDS + MAYBE_NULL_WORDS
        gone = nulls
        if nulls:
            expr = f"CASE WHEN lower({v}) IN ({_list(words)}) THEN NULL ELSE {q} END"
    else:
        col.kind = kind
        gone = nulls + maybe
        if gone:
            expr = f"CASE WHEN lower({v}) IN ({_list(NULL_WORDS + MAYBE_NULL_WORDS)}) THEN NULL ELSE {expr} END"
    if expr:
        col.read_expr = expr
    if note:
        col.notes.append(note)
    if gone:
        col.notes.append(f"{gone:,} {'value is a word' if gone == 1 else 'values are words'} for empty "
                         f"(N/A, NULL, -); read as empty")
