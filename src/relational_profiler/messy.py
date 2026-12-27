"""How values are written in text files: words for "empty", numbers with thousands separators, dates in day/month or
month/day order, whole numbers written as 42.0. Used for CSV, Excel and JSON, where nothing declares a type; the dates
also for text columns of sources that do have types: SQLite, Parquet, DuckDB, SQL dumps, DataFrames and databases
(`read_text_dates`).

Everything here is decided on all values of a column and never by guessing: a date like 03/04/2025 is read only when
other values of the same column show which part is the day. What was changed is said in a note on the column.

A few values that cannot be numbers in a column of numbers (#REF!, 12 kg), or no days in a column of dates (0000-00-00),
do not make it a text column: they are set aside, and the report names them (`read_strays`, values.py).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from .names import id_like_name, normalize
from .util import n_of

# Words that mean "no value". None and nil are real values in places, so they count as empty only in a column whose other
# values are all numbers or dates. The same goes for unknown and its like, but not in a column of keys: there, unknown is a
# value that is missing in the other table. NA counts as empty in columns of text, too, but not among short codes, where it is
# Namibia or North America, as NAN can be a driver (`kept_words`). And there are people called Null.
NULL_WORDS = ("", "n/a", "#n/a", "null", "(null)", "nan", "\\n", "-", "--")
MAYBE_NULL_WORDS = ("na", "none", "nil")
UNKNOWN_WORDS = ("unknown", "n.a.", "n.a", "n/d", "tbd", "tba", "tbc", "?", "??", "???", ".", "missing", "undefined", "not available",
                 "not applicable", "not known", "no data", "unbekannt", "k.a.", "keine angabe", "inconnu", "desconocido", "sconosciuto")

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


MOSTLY_NUMBERS = 0.95  # so many values must be numbers (or dates) before the others are taken for strays...
MOST_NUMBERS = 0.9  # ...or so many when the others are formula errors
FEW_NUMBERS = 10
MAX_STRAYS = 20  # different ones
SHEET_ERROR = re.compile(r"#(REF!|VALUE!|DIV/0!|NAME\?|NUM!|NULL!|SPILL!|CALC!)|#{3,}", re.I)  # a broken formula, or a column too narrow to show
INFINITE = re.compile(r"[+-]?(inf(inity)?|nan(\(ind\))?|1\.#(inf|ind|qnan)0*)", re.I)  # what programs write for the result of a division by zero
_UNITS = (r"kg|mg|lbs?|oz|km|cm|mm|mi|ft|ml|cl|%|€|\$|£|eur|euros?|usd|gbp|chf|pcs?|pieces?|stk|hrs?|hours?|mins?|minutes?|secs?|"
          r"days?|yrs?|years?|m2|m²|kwh|kw|mb|gb|°c|°f")
WITH_UNIT = re.compile(rf"[+-]?[0-9]+([.,][0-9]+)*( ?({_UNITS})| (g|t|m|l|h|s|x|in|w|v|c|f))\.?", re.I)
OTHER_COMMA = re.compile(r"[+-]?[0-9]+,[0-9]+")  # 3,5 among 3.5
DAYLIKE = re.compile(r"[0-9]{1,4}[-/. ][0-9]{1,2}[-/. ][0-9]{1,4}([ T].*)?|0{4,8}")
ZERO_DAY = "0000-00-00"  # how MySQL writes "no date", also in what is exported from it
NO_END = ("infinity", "-infinity")  # how PostgreSQL writes a day without an end, and one without a beginning
# what holds numbers, whatever else stands in it
MEASURES = {"amount", "amt", "total", "subtotal", "sum", "price", "cost", "fee", "tax", "vat", "discount", "net", "gross", "balance", "salary",
            "wage", "budget", "revenue", "sales", "profit", "margin", "qty", "quantity", "units", "count", "stock", "weight", "height", "width",
            "depth", "distance", "area", "volume", "duration", "hours", "minutes", "seconds", "age", "rate", "percent", "percentage", "pct",
            "latitude", "longitude", "lat", "lon", "lng", "temperature", "speed"}
# what can hold a day as a name, with other names beside it: version 2024-05-01 and version beta
LABELS = {"name", "title", "label", "tag", "version", "release", "edition", "build", "batch", "run", "job", "folder", "file", "filename", "path", "partition",
          "note", "notes", "comment", "comments", "remark", "remarks", "description", "text", "message", "subject", "value", "key", "code", "id"}


@dataclass
class TextDate:
    """How the dates of a text column are written in the source: for the SQL that is shown (sqltext.py), and for the
    user's own conditions, which see the text."""
    order: str  # iso (2025-12-31), zoned (the same with a time zone), or what comes first: day, month, year
    layouts: tuple[str, ...]  # the values with every digit as 9: "99.99.9999", "9999-99-99 99:99"
    empties: tuple[str, ...] = ()  # words read as empty, in lower case: "", "n/a"
    trim: bool = False  # some values have spaces around them
    several: bool = False  # more than one way to say that there is no date: '' and NULL, or '' and N/A
    ends: bool = False  # zoned: some are on the last or the first day of the calendar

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
    seen = _said(values)
    return 2 * sum(1 for x in seen if DATEISH.match(x)) >= len(seen)


def _said(values) -> list[str]:
    return [x for x in values if x is not None and x.strip().lower() not in NULL_WORDS + MAYBE_NULL_WORDS + UNKNOWN_WORDS]


_NUMBER = re.compile(r"[+-]?[$€£]? ?([0-9][0-9.,]*|[.,][0-9]+)([eE][+-]?[0-9]+)?")


def mostly_numbers(values) -> bool:
    """A first look at some values: at least nine of ten are numbers."""
    seen = _said(values)
    return 10 * sum(1 for x in seen if _NUMBER.fullmatch(x.strip())) >= 9 * len(seen) > 0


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


CAN_BE_MEANT = ("NA", "NAN", "Null")  # written exactly so
COUNTS = 27
# digits of the longest whole number; how often each of CAN_BE_MEANT is there; 0000-00-00; '' and spaces; each of NO_END
LONGEST, MEANT, ZERO_DAYS, BLANKS, ENDLESS = 19, 20, 23, 24, 25
LONG = 400  # characters: no number and no date is longer
ZEROS, WHOLE, NO_DAY = "\x02", "\x03", "\x04"  # characters that no text file holds
PLAIN_RE = r"[0-9+\-.,/: eETZ$€£]*"  # what numbers and dates are written with


def _numbers(v: str) -> tuple[str, str]:
    """The first and the second number of 03/04/2025."""
    return (f"TRY_CAST(regexp_extract({v}, '^([0-9]+)', 1) AS INTEGER)",
            f"TRY_CAST(regexp_extract({v}, '^[0-9]+[^0-9]([0-9]+)', 1) AS INTEGER)")


def _maybe(id_like: bool) -> tuple[str, ...]:
    return MAYBE_NULL_WORDS if id_like else MAYBE_NULL_WORDS + UNKNOWN_WORDS


def _nines(v: str) -> str:
    """SQL for the layout of a value: every digit as 9."""
    return f"regexp_replace({v}, '[0-8]', '9', 'g')"


def text_counts(con, from_sql: str, cols: list, surely=frozenset(), repeated=frozenset()) -> dict[str, list[int]]:
    """What the values of text columns are written like: the counts that `read_as` and `read_strays` decide on, by column. The
    values are counted by their layout, in one query for many columns, and every layout is then looked at once. surely: names of
    columns that certainly hold text (or codes), where only the words for empty count. repeated: columns whose values repeat, so
    that it pays to count equal values first."""
    from .loader import qi, stack

    if not cols:
        return {}
    seen: dict[str, Counter] = {c.name: Counter() for c in cols}
    sure, often = (", ".join(str(i) for i, c in enumerate(cols) if c.name in names) or "-1" for names in (surely, repeated))
    values = f"{stack([f'trim({qi(c.name)})' for c in cols], from_sql)} WHERE v IS NOT NULL"
    first = f"SELECT i, CASE WHEN i IN ({often}) THEN v ELSE {_layout_or_word('v', sure)} END AS v, count(*) AS n FROM {values} GROUP BY ALL"
    for i, x, n in con.execute(f"SELECT i, CASE WHEN i IN ({often}) THEN {_layout_or_word('v', sure)} ELSE v END, sum(n) FROM ({first}) "
                               f"GROUP BY ALL").fetchall():
        seen[cols[i].name][x] += int(n)
    out, dated = {}, {}
    for c in cols:
        counts, rows, real = _counts(seen[c.name], c.id_like)
        out[c.name], q = counts, f"trim({qi(c.name)})"
        x = _Layouts(q, _nines(q), rows)
        if rows and sum(map(_total, x.ways.values())) >= MOSTLY_DATES * (real - sum(counts[ENDLESS:])):
            dated[c.name] = x
    for start in range(0, len(dated), 40):
        part = dict(list(dated.items())[start:start + 40])
        tests = {(name, k): sql for name, x in part.items() for k, sql in x.tests().items()}
        found = dict(zip(tests, con.execute(f"SELECT {', '.join(tests.values())} FROM {from_sql}").fetchall()[0]))
        for name, x in part.items():
            dates, stamps, zoned, *rest = x.counts(con, from_sql, {k: n for (who, k), n in found.items() if who == name})
            out[name][9:12], out[name][13:19] = (dates, stamps, zoned), rest
    return out


def _layout_or_word(v: str, surely: str) -> str:
    """SQL for what matters about a value: the layout of a number or a date, with ZEROS in front when it starts with zeros (007), WHOLE
    when nothing but zeros follow the point (42.0) and NO_DAY for 0000-00-00; a word for empty; or 'text' for everything else."""
    from .loader import LEADING_ZERO_RE

    words = _list(NULL_WORDS + MAYBE_NULL_WORDS + UNKNOWN_WORDS + NO_END + ("true", "false"))
    mark = (f"CASE WHEN regexp_full_match({v}, '{LEADING_ZERO_RE}') THEN '{ZEROS}' WHEN regexp_full_match({v}, '{FLOAT_ID_RE}') THEN '{WHOLE}' "
            f"WHEN starts_with({v}, '{ZERO_DAY}') THEN '{NO_DAY}' ELSE '' END")
    return (f"CASE WHEN i NOT IN ({surely}) AND length({v}) <= {LONG} AND regexp_full_match({v}, '{PLAIN_RE}') THEN {mark} || {_nines(v)} "
            f"WHEN {v} IN ({_list(CAN_BE_MEANT)}) THEN {v} WHEN lower({v}) IN ({words}) THEN lower({v}) ELSE 'text' END")


def _total(rows: Counter) -> int:
    return sum(rows.values())


def _counts(seen: Counter, id_like: bool) -> tuple[list[int], dict[str, int], int]:
    """(the counts of a column but for its dates, the layouts that a date can have and their rows, rows that are not empty)"""
    from .loader import DEC_RE, INT_RE

    out, dates, real = [0] * COUNTS, {}, 0
    for label, n in seen.items():
        x = label.lstrip(ZEROS + WHOLE + NO_DAY)
        if x in CAN_BE_MEANT:
            out[MEANT + CAN_BE_MEANT.index(x)] += n
        if x.lower() in NULL_WORDS:
            out[0] += n
            out[BLANKS] += 0 if x else n
        elif x.lower() in _maybe(id_like):
            out[1] += n
        else:
            real += n
            out[ZERO_DAYS] += n if label[:1] == NO_DAY else 0
            if x.lower() in NO_END:
                out[ENDLESS + NO_END.index(x.lower())] += n
            if re.fullmatch(INT_RE, x):
                out[2] += n
                out[3] += n if label[:1] == ZEROS else 0
                out[LONGEST] = max(out[LONGEST], len(x))
            for k, fits in ((4, re.fullmatch(DEC_RE, x)), (5, label[:1] == WHOLE), (6, re.fullmatch(US_NUMBER_RE, x)),
                            (7, re.fullmatch(EU_NUMBER_RE, x)), (8, re.fullmatch(EU_SURE_RE, x)), (12, x.lower() in ("true", "false"))):
                out[k] += n if fits else 0
            if _way(x):
                dates[x] = dates.get(x, 0) + n
    return out, dates, real


def without_dates(row: list[int], numbers: bool) -> None:
    """Take the dates out of these counts, for a column in which read_text_dates has looked for them. numbers: it is declared to hold numbers, so
    1,234.50 is none there, but a text."""
    row[9:12], row[13:19], row[ZERO_DAYS], row[ENDLESS:] = [0] * 3, [0] * 6, 0, [0] * 2
    if numbers:
        row[6:9] = [0] * 3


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
        return "timestamp", "TIMESTAMP", _utc(with_seconds(v)), ZONED, "zoned"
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
            col.notes.append(f"{_kept_as_text(good, real, 'dates')} and left out of the date checks")
    elif parts == real:
        col.notes.append("looks like dates, but some values put the day first and others the month; kept as text")
    return None


def _kept_as_text(good: int, real: int, what: str) -> str:
    return f"{good:,} of {n_of(real, 'value')} are {what} and {n_of(real - good, 'value')} {'is' if real - good == 1 else 'are'} not, so it was kept as text"


ZONED = "holds times with a time zone; compared in UTC"


def _on_an_end(v: str) -> str:
    from .loader import FIRST_DAY, LAST_DAY

    return f"left({v}, 10) IN ('{FIRST_DAY}', '{LAST_DAY}')"


def _utc(v: str) -> str:
    """A time with a zone in UTC. The last and the first day of the calendar stay what they are: 9999-12-31 23:59:59-05:00, which says "no end", would be in
    the year 10000."""
    return (f"CASE WHEN {_on_an_end(v)} THEN TRY_CAST(left({v}, 19) AS TIMESTAMP) "
            f"ELSE CAST(TRY_CAST({v} AS TIMESTAMPTZ) AT TIME ZONE 'UTC' AS TIMESTAMP) END")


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
    sql = f"left(CASE WHEN contains({q}, '{ZERO_DAY}') THEN {q} ELSE {_nines(q)} END, {MAX_LAYOUT})"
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
        self.gone: set[str | None] = set()  # what stands for no date, as it is written
        self.zero: Counter = Counter()  # 0000-00-00, with a time or without -> rows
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
                self.gone.add(raw)
                continue
            if layout.startswith(ZERO_DAY):
                self.zero[layout] += n
                self.gone.add(raw)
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
        """The value to read. Always trimmed: when a query has nothing but TRY_CAST(x AS DATE) for a column of a CSV file, DuckDB 2.0 reads the
        file with that type, and stops at a blank. A large SQLite table is read from such a file."""
        return f"trim({self.q})"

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


def read_text_dates(con, from_sql: str, cols: list, keep: set[str], mentioned: set[str], whole: bool = True, as_text: set[str] = frozenset()) -> None:
    """Read text columns of a source that has types as dates, by the rules for text files, when every value that is not
    empty is a valid one. keep: columns of declared links, compared as the text that they are. mentioned: names in the
    user's own conditions (lower case). whole: False when a database table was read in part: other rows may hold
    something else, and the SQL that is offered would stop at it."""
    from .loader import FEW

    for start in range(0, len(cols), FEW):
        part = cols[start:start + FEW]
        look = con.execute(f"SELECT {', '.join(map(_q, part))} FROM {from_sql} LIMIT 1000").fetchall()
        layouts = [_layout_sql(_q(c), seen) for c, seen in zip(part, zip(*look) if look else [()] * len(part))]
        n, *rows = con.execute(f"SELECT count(*), {', '.join(f'histogram({x})' for x in layouts)} FROM {from_sql}").fetchall()[0]
        seen = [_Layouts(_q(c), sql, found or {}) for c, sql, found in zip(part, layouts, rows)]
        for x, found in zip(seen, rows):
            x.gone |= {None} if sum((found or {}).values()) < n else set()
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
    stored = TextDate(order, tuple(sorted(rows)), tuple(sorted(x.words | {day.lower() for day in x.zero})), x.trim, len(x.gone) > 1)
    if c.name.lower() in keep and stored.layouts != ("9999-99-99",):
        c.notes.append("holds dates stored as text; kept as text, because a declared link compares the text")
        return
    if c.name.lower() in mentioned and stored.text_again("x") is None:
        c.notes.append("holds dates stored as text in more than one way; kept as text, because your own conditions use it")
        return
    if order == "zoned":
        expr = _utc(with_seconds(x.v) if any(map(NO_SECONDS.fullmatch, rows)) else x.v)
        stored.ends = bool(con.execute(f"SELECT 1 FROM {from_sql} WHERE {_on_an_end(x.v)} LIMIT 1").fetchall())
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
    if x.zero:
        c.zero_days = n = sum(x.zero.values())
        c.notes.append(no_dates(n, ZERO_DAY))
        if x.real >= max(FEW_NUMBERS, MOSTLY_NUMBERS * (x.real + n)):
            c.strays = {"what": "dates", "rows": n, "of": x.real + n, "values": x.zero.most_common()}


def no_dates(n: int, such: str) -> str:
    return f"{n_of(n, 'value')} {'is' if n == 1 else 'are'} no date ({such}); read as empty"


def no_end(last: int, first: int) -> list[str]:
    from .loader import FIRST_DAY, LAST_DAY

    return [f"{n_of(n, 'value')} {'is' if n == 1 else 'are'} {day} ({means}); read as {read}"
            for n, day, means, read in ((last, NO_END[0], "no end", LAST_DAY), (first, NO_END[1], "no beginning", FIRST_DAY)) if n]


def _with_ends(v: str, read: str, db_type: str, row) -> str:
    """The expression that reads the days of a column, with infinity as the last day and -infinity as the first one."""
    from .loader import FIRST_DAY, LAST_DAY

    ends = " ".join(f"WHEN '{x}' THEN CAST('{day}' AS {db_type})" for x, day in zip(NO_END, (LAST_DAY, FIRST_DAY)))
    return f"CASE lower({v}) {ends} ELSE {read} END" if any(row[ENDLESS:]) else read


def _many_zero_days(row, real: int) -> int:
    """How often 0000-00-00 is there, when that is the usual way of a column to say that there is no date. A few are strays."""
    n = row[ZERO_DAYS]
    return 0 if real - n >= max(FEW_NUMBERS, MOSTLY_NUMBERS * real) else n


def _q(c) -> str:
    return '"' + c.name.replace('"', '""') + '"'


def among_codes(con, from_sql: str, q: str, word: str = "NA") -> bool:
    """NA stands among other short codes (DE, NZ, EMEA), so it can be one of them. Among many codes that all have three letters
    it cannot."""
    rows = con.execute(f"SELECT length(v), count(*), count(*) FILTER (WHERE regexp_full_match(v, '[A-Z][A-Z0-9-]{{0,5}}')) FROM (SELECT DISTINCT trim({q}) AS v "
                       f"FROM {from_sql}) WHERE v NOT IN ('', 'NA', 'NAN') GROUP BY 1 ORDER BY 2 DESC").fetchall()
    every, short = sum(n for _, n, _ in rows), sum(k for *_, k in rows)
    return bool(rows) and 2 * short >= every and not (every >= 10 and rows[0][0] != len(word) and rows[0][1] >= 0.95 * every)


NAMES = {"name", "surname", "lastname", "family"}


def kept_words(con, from_sql: str, q: str, name: str, row) -> dict[str, int]:
    """The words for empty that are values in this column of text (NA, NAN, Null), and how often each is there."""
    there = {w: row[MEANT + i] for i, w in enumerate(CAN_BE_MEANT) if row[MEANT + i]}
    return {w: n for w, n in there.items() if (set(normalize(name).split("_")) & NAMES if w == "Null" else among_codes(con, from_sql, q, w))}


def read_as(col, q: str, row, filled: int, kept: dict | None = None, dates: bool = True) -> str | None:
    """Set the kind, storage type, reading expression and notes of a column that a strict look left as text. kept: see `kept_words`. dates: False when
    it was looked at for dates before. Returns how its numbers are written: us (1,234.50), eu (1.234,50) or None (1234.50)."""
    from .loader import MAX_INT_DIGITS

    nulls, maybe, ints, zeros, decs, float_ids, us, eu, eu_sure, _, _, _, bools = row[:13]
    v = f"trim({q})"
    real, kept = filled - nulls - maybe, kept or {}
    missing = 0 if "NA" in kept else row[MEANT]
    if filled and real + maybe == missing:
        col.kind, col.read_expr = "empty", "CAST(NULL AS VARCHAR)"
        col.notes.append("every value is a word for empty (N/A, NULL, -); read as empty" if row[BLANKS] < filled else "every value is blank; read as empty")
        return None
    kind = expr = None
    note = written = None
    if col.id_like:
        if real and ints + float_ids == real and float_ids:
            kind, expr = "integer", f"regexp_replace({v}, '\\.0+$', '')"
            col.db_type = "VARCHAR"
            col.text_reason = "the name looks like an identifier or code (whole numbers written like 42.0)"
            note = _left_out(float_ids)
        elif real and ints == real:
            kind, expr = "integer", q
    elif real:
        if decs == real:
            if zeros:
                kind, expr = ("integer" if ints == real else "text"), q
                col.id_like, col.text_reason = True, "some values have leading zeros"
            elif ints == real and row[LONGEST] > MAX_INT_DIGITS:
                kind, expr, col.id_like, col.text_reason = "integer", q, True, f"integers longer than {MAX_INT_DIGITS} digits"
            elif ints == real:
                kind, expr, col.db_type = "integer", f"TRY_CAST({v} AS BIGINT)", "BIGINT"
            elif ints + float_ids == real and row[LONGEST] <= MAX_INT_DIGITS and id_like_name(col.name):  # customerid: see read_whole()
                kind, expr, col.db_type, note = "integer", f"TRY_CAST(split_part({v}, '.', 1) AS BIGINT)", "BIGINT", _left_out(float_ids)
            else:
                kind, expr, col.db_type = "decimal", f"TRY_CAST({v} AS DOUBLE)", "DOUBLE"
        elif us == real and not zeros:
            kind, expr, col.db_type, written = "decimal", f"TRY_CAST({_number(v, False)} AS DOUBLE)", "DOUBLE", "us"
            note = "written with thousands separators or a currency sign (1,234.50); read as numbers"
        elif eu == real and eu_sure and not zeros:
            kind, expr, col.db_type, written = "decimal", f"TRY_CAST({_number(v, True)} AS DOUBLE)", "DOUBLE", "eu"
            note = "written with a decimal comma (1.234,50); read as numbers"
        elif bools == real:
            kind, expr, col.db_type = "boolean", f"TRY_CAST(lower({v}) AS BOOLEAN)", "BOOLEAN"
        elif (none := _many_zero_days(row, days := real - sum(row[ENDLESS:]))) == real:
            col.kind, col.read_expr = "empty", "CAST(NULL AS VARCHAR)"
            col.notes.append(no_dates(real, ZERO_DAY))
            col.zero_days = real
            return None
        elif dates and days and (how := _dates(col, v, days - none, [row[k] for k in (9, 10, 11, 13, 14, 15, 16, 17, 18)])):
            kind, col.db_type, expr, note, _ = how
            col.notes += [no_dates(none, ZERO_DAY)] * bool(none) + no_end(*row[ENDLESS:])
            expr, col.zero_days, col.endless = _with_ends(v, expr, col.db_type, row), none, any(row[ENDLESS:])
    if kind in (None, "text"):
        if "NA" in kept:
            col.notes.append(f"NA is there {n_of(kept.pop('NA'), 'time')}; kept as a value, because it can be one of the short codes")
        gone = nulls - sum(kept.values()) + missing
        if gone:
            but, also = f" AND {v} NOT IN ({_list(kept)})" if kept else "", f" OR {v} = 'NA'" if missing else ""
            expr = f"CASE WHEN lower({v}) IN ({_list(NULL_WORDS)}){but}{also} THEN NULL ELSE {q} END"
    else:
        col.kind = kind
        gone = nulls + maybe
        if gone:
            expr = f"CASE WHEN lower({v}) IN ({_list(NULL_WORDS + _maybe(col.id_like))}) THEN NULL ELSE {expr} END"
    if expr:
        col.read_expr = expr
    if note:
        col.notes.append(note)
    if gone:
        col.notes.append(_gone(gone, row[BLANKS]))
    return written


def _gone(n: int, blank: int) -> str:
    what = "blank" if n == blank else f"{'a word' if n == 1 else 'words'} for empty (N/A, unknown, -)"
    return f"{n_of(n, 'value')} {'is' if n == 1 else 'are'} {what}; read as empty"


_GONE = re.compile(r"[0-9,]+ values? (is|are) (blank|a word for empty|words for empty)")


def read_strays(con, from_sql: str, col, q: str, row, filled: int, declared: bool = False) -> str | None:
    """A column that stayed text although nearly all of its values are numbers, or dates: read it as what it is when the
    others cannot be meant (a formula error, a unit, a day that does not exist), and keep them in col.strays. declared: the
    source says that it holds numbers, so any text in it is wrong. Returns how its numbers are written, as read_as does."""
    from .loader import DATE_RE, DEC_RE, MAX_INT_DIGITS, TS_RE

    nulls, maybe, ints, zeros, decs, _, us, eu, eu_sure, dates, stamps, zoned, _, parts, day1, day2, ymd, day_ok, month_ok, longest = row[:LONGEST + 1]
    v, words = f"trim({q})", _list(NULL_WORDS + _maybe(col.id_like))
    real, none, but, ends, in_utc, written = filled - nulls - maybe, 0, "", 0, [], None
    numbers = max(decs, us, eu if eu_sure else 0)
    if numbers >= max(dates + stamps, dates + zoned, parts, ymd):
        good, what = numbers, "numbers"
        if zeros or longest > MAX_INT_DIGITS:
            return None  # codes
        rx = DEC_RE if decs == good else US_NUMBER_RE if us == good else EU_NUMBER_RE
        written = {US_NUMBER_RE: "us", EU_NUMBER_RE: "eu"}.get(rx)
        whole = ints == good
        read = f"TRY_CAST({v if rx == DEC_RE else _number(v, rx == EU_NUMBER_RE)} AS {'BIGINT' if whole else 'DOUBLE'})"
        fits, kind, db_type = f"regexp_full_match({v}, '{rx}')", "integer" if whole else "decimal", "BIGINT" if whole else "DOUBLE"
    else:
        what, ends = "dates", sum(row[ENDLESS:])
        real -= ends
        if none := _many_zero_days(row, real):
            real, but = real - none, f" AND NOT starts_with(v, '{ZERO_DAY}')"
        if zoned > stamps and dates + zoned >= max(ymd, parts):  # some have a time zone (zoned counts those without one, too)
            good, kind, in_utc = dates + zoned, "timestamp", [ZONED]
            read = f"CASE WHEN regexp_full_match({v}, '{ZONED_RE}|{TS_RE}|{DATE_RE}') THEN {_utc(with_seconds(v))} END"
        elif dates + stamps >= max(ymd, parts):
            good, kind = dates + stamps, "timestamp" if stamps else "date"
            read = f"CASE WHEN regexp_full_match({v}, '{TS_RE if stamps else DATE_RE}|{DATE_RE}') THEN TRY_CAST({v} AS {kind.upper()}) END"
        elif ymd >= parts:
            good, kind, read = ymd, "timestamp", _parse(v, YEAR_FIRST)
        elif day1 > day2 and day_ok > month_ok or day2 > day1 and month_ok > day_ok:
            good, kind, read = max(day_ok, month_ok), "timestamp", _parse(v, DAY_FIRST if day1 > day2 else MONTH_FIRST)
        else:
            return None  # nobody can say whether the day comes first
        read = _with_ends(v, read, kind.upper(), row)
        fits, db_type = f"({read}) IS NOT NULL", kind.upper()
    if not max(FEW_NUMBERS, MOST_NUMBERS * real) <= good < real:
        return None
    left = con.execute(f"SELECT v, count(*) FROM (SELECT {v} AS v, {fits} AS fits FROM {from_sql} WHERE {q} IS NOT NULL) WHERE NOT coalesce(fits, false) "
                       f"AND lower(v) NOT IN ({words}){but} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT {MAX_STRAYS + 1}").fetchall()
    words = set(normalize(col.name).split("_"))
    named = declared or bool(words & MEASURES) if what == "numbers" else not words & LABELS
    errors = all(SHEET_ERROR.fullmatch(x) for x, _ in left)
    if len(left) > MAX_STRAYS or not (errors or good >= MOSTLY_NUMBERS * real and all(named or _is_stray(x, what) for x, _ in left)):
        if what == "numbers":
            col.notes.append(_kept_as_text(good, real, what))
        return None
    col.notes = [x for x in col.notes if " are dates and " not in x and not _GONE.match(x)]
    col.kind, col.db_type, col.text_reason = kind, db_type, None
    col.read_expr = f"CASE WHEN {fits} THEN {read} END" if what == "numbers" else read
    col.strays = {"what": what, "rows": real - good, "of": real + ends, "values": left}
    if what == "dates":
        col.zero_days, col.endless = row[ZERO_DAYS], any(row[ENDLESS:])
    if nulls + maybe:
        col.notes.append(_gone(nulls + maybe, row[BLANKS]))
    col.notes += in_utc + [no_dates(none, ZERO_DAY)] * bool(none) + (no_end(*row[ENDLESS:]) if col.endless else [])
    one = real - good == 1
    col.notes.append(f"{real - good:,} of {n_of(real + ends, 'value')} {f'is not a {what[:-1]}' if one else f'are not {what}'}; read as empty")
    return written


def read_text_numbers(con, from_sql: str, cols: list[tuple], keep: set[str], as_text: set[str] = frozenset(), **_) -> None:
    """Read text columns of a source that has types as numbers, by the rules for text files: when nearly all of their values are numbers and the others
    cannot be meant (`read_strays`). One that holds nothing but numbers can be text on purpose (a version, a size), so there the name must say that it
    is an amount. cols: each with its first values; keep, as_text: the columns of declared links, and those whose text the user's own conditions need."""
    from .sqlitetext import Stored, keep_reading

    some = [(c, seen) for c, seen in cols if c.name.lower() not in keep | as_text and (mostly_numbers(seen) or not _said(seen))]
    if not some:
        return
    counts = text_counts(con, from_sql, [c for c, _ in some], repeated={c.name for c, seen in some if 2 * len(set(seen)) <= len(seen)})
    filled = con.execute(f"SELECT {', '.join(f'count({_q(c)})' for c, _ in some)} FROM {from_sql}").fetchall()[0]
    done, ways = [], {}
    for (c, _), n in zip(some, filled):
        row, was, notes, named = counts[c.name], c.kind, list(c.notes), bool(set(normalize(c.name).split("_")) & MEASURES)
        without_dates(row, numbers=False)
        ints, zeros, decs, us, eu, eu_sure = (row[i] for i in (2, 3, 4, 6, 7, 8))
        real = n - row[0] - row[1]
        if real < FEW_NUMBERS or zeros or row[LONGEST] > 18:
            continue
        c.kind = "text"
        if real in (decs, us) or real == eu and eu_sure:
            if named:
                ways[c.name] = read_as(c, _q(c), row, n, dates=False)
        else:
            ways[c.name] = read_strays(con, from_sql, c, _q(c), row, n)
        if c.is_text:
            c.kind, c.notes = was, c.notes if named else notes  # text with some numbers in it is nothing to speak of where the source says that it is text
            continue
        c.text_reason, c.stored = None, Stored(text=True)
        c.notes.append("stored as text; read as numbers")
        done.append(c)
    keep_reading(con, from_sql, done, ways)


SHORTENED_RE = r"[1-9]([.,][0-9]+)?[eE][+][0-9]{2}"  # 1.23457E+11: a spreadsheet shows long numbers this way, and saves them so
LONG_NUMBER = 11  # digits from which it does


def read_whole(con, from_sql: str, col, q: str) -> None:
    """A key that is stored as a number, in a name in one word (customerid), with 42.0 for 42: read as whole numbers, as in customer_id."""
    v = f"trim({q})"
    if con.execute(f"SELECT bool_and(regexp_full_match({v}, '[0-9]{{1,18}}([.]0+)?')) FROM {from_sql} WHERE {v} <> ''").fetchall()[0][0]:
        n = con.execute(f"SELECT count(*) FROM {from_sql} WHERE contains({q}, '.')").fetchall()[0][0]
        col.kind, col.db_type, col.read_expr = "integer", "BIGINT", f"CAST(split_part({v}, '.', 1) AS BIGINT)"
        col.notes.append(_left_out(n))


def _left_out(n: int) -> str:
    return f"{n_of(n, 'whole number')} {'is' if n == 1 else 'are'} written like 42.0; the .0 was left out"


def shortened(con, from_sql: str, col, q: str, seen, longest: int) -> bool:
    """Long whole numbers, some of which a spreadsheet has shortened: these are numbers of parcels or articles, not amounts,
    and what is left of the short ones is not the number any more. So the column is kept as text."""
    if longest < LONG_NUMBER and not any(x and len(x.strip()) >= LONG_NUMBER and x.strip().isdigit() for x in seen):
        return False
    v = f"trim({q})"
    short, long, others = con.execute(
        f"SELECT count(*) FILTER (WHERE regexp_full_match({v}, '{SHORTENED_RE}')), count(*) FILTER (WHERE regexp_full_match({v}, '[0-9]{{{LONG_NUMBER},}}')), "
        f"count(*) FILTER (WHERE NOT regexp_full_match({v}, '[0-9]*|{SHORTENED_RE}') AND lower({v}) NOT IN ({_list(NULL_WORDS + _maybe(False))})) "
        f"FROM {from_sql}").fetchall()[0]
    return bool(short and long and not others)


def _is_stray(x: str, what: str) -> bool:
    """Whatever the column is called, this cannot be meant."""
    return bool(SHEET_ERROR.fullmatch(x) or (DAYLIKE.fullmatch(x) if what == "dates" else WITH_UNIT.fullmatch(x) or OTHER_COMMA.fullmatch(x) or INFINITE.fullmatch(x)))
