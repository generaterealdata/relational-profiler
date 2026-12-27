"""Lines of a text file or a sheet that are no rows of data: a title above the column names, the column names again, empty
lines, a total or a note at the end, and broken lines (more or fewer values than there are columns).

DuckDB reads CSV files much faster than Python can, and reads most of them right. One broken line is enough, though, to
make it read a file as a single column, or not at all, and it leaves out lines at the top without a word. So the first lines
of every file are looked at here as well, and a file that DuckDB got wrong is read line by line (`read_carefully`).

What was left out is said in the report (Table.lines), never done in silence.
"""

from __future__ import annotations

import csv
import gzip
import re
from collections import Counter
from dataclasses import dataclass, field
from itertools import chain, islice
from pathlib import Path

from .util import joined

DELIMITERS = (",", ";", "\t", "|")
PREVIEW = 200  # lines looked at to find the separator and the column names
MAX_ABOVE = 20  # the column names are looked for in this many lines
NAMES_SHARE = 0.6  # a line with column names fills at least this share of the columns
LINE_NUMBERS = 5  # named in a message
FIELD_LIMIT = 500_000_000  # characters in one value
TAIL = 3  # lines at the end that may be a total or a note
MANY_SHORT = 0.05  # more lines than this without their last values: that is how the file is written, nothing is broken
VALUE_LINES = 100_000  # one value with more lines than this: its quote is not closed

NUMBER = re.compile(r"[+-]?[$€£]? ?([0-9]+([.,][0-9]+)*|[.,][0-9]+)([eE][+-]?[0-9]+)?%?")
DATE = re.compile(r"([0-9]{4}[-/.][0-9]{1,2}[-/.][0-9]{1,2}|[0-9]{1,2}[/.\-][0-9]{1,2}[/.\-][0-9]{2,4})([ T].*)?")
YEAR = re.compile(r"(19|20)[0-9]{2}")  # can be the name of a column
TOTAL = re.compile(
    r"((grand|sub|net|gross|overall|report|sum)[ -]?)?total(s|e|t)?( (general|général|amount|sum))?|sum|summe|(gesamt|zwischen|end)summe|"
    r"gesamt|insgesamt|somme|suma|summa|soma|razem|totaal|itogo|итого|всего|toplam|celkem|合計|总计|總計|총계", re.I)

SEVERITY = {"too_long": "problem", "cut_off": "problem", "too_short": "warning", "open_quote": "warning", "names_again": "warning",
            "names_row": "warning", "total": "warning", "no_names": "warning", "few_names": "warning", "above": "note", "note": "note",
            "empty": "note"}


@dataclass
class Line:
    """Lines of one kind that were left out or changed. at: their line numbers in the file, when they are known."""
    kind: str
    rows: int
    at: list[int] = field(default_factory=list)
    text: str | None = None  # what stands there; a value of the file, so it is not shown without values
    columns: tuple = ()  # few_names: how many names the file has, and how many values a row

    @property
    def severity(self) -> str:
        return SEVERITY[self.kind]

    def message(self, include_values: bool = True) -> str:
        one = self.rows == 1
        lines = "1 line" if one else f"{self.rows:,} lines"
        where = ""
        if self.at:
            where = (f" (line{'' if len(self.at) == 1 else 's'} {', '.join(f'{x:,}' for x in self.at[:LINE_NUMBERS])}"
                     f"{', ...' if self.rows > LINE_NUMBERS else ''})")
        text = f" ('{self.text}')" if self.text and include_values else ""
        last = "the last line" if one else f"the last {self.rows:,} lines"
        return {
            "too_long": f"{lines} {'has' if one else 'have'} more values than there are columns{where}, so nobody can say which "
                        f"value belongs where; left out",
            "too_short": f"{lines} {'has' if one else 'have'} fewer values than there are columns{where}; the missing ones were "
                         f"read as empty",
            "open_quote": f"{lines} {'has' if one else 'have'} a quote that is not closed{where}; it was read as a character, and "
                          f"the lines after it as rows of their own",
            "cut_off": f"the last line is cut off{where}: the file may be incomplete",
            "names_again": f"{lines} {'repeats' if one else 'repeat'} the column names; left out. The file was probably put "
                           f"together from several files",
            "names_row": f"{'1 row holds' if one else f'{self.rows:,} rows hold'} the column names: the first line of a file was "
                         f"probably imported as data; left out",
            "total": f"{last} {'is a total, not a row' if one else 'are totals, not rows'} of data{text}; left out",
            "note": f"{last} {'is a note, not a row' if one else 'are notes, not rows'} of data{text}; left out",
            "above": f"{lines} above the column names{text} {'was' if one else 'were'} left out",
            "empty": f"{lines} without any value {'was' if one else 'were'} left out",
            "no_names": "the file has no line with column names: its first line holds data. The columns are called column_1, "
                        "column_2 and so on; add their names, so that links can be found by name",
            "few_names": "the line with the column names has {} names, but the rows have {} values; the others are called "
                         "column_N".format(*self.columns or ("fewer", "more")),
        }[self.kind]

    def as_dict(self, include_values: bool = True) -> dict:
        return {"kind": self.kind, "rows": self.rows, "line_numbers": self.at[:LINE_NUMBERS], "severity": self.severity,
                "message": self.message(include_values)}


@dataclass
class Careful:
    """A file that was read line by line: a clean copy of its rows, without a line for the names. path: None when there is
    no need for one, because DuckDB read the file right."""
    path: Path | None
    names: list[str]
    longest: int  # bytes of the longest line in the copy
    lines: list[Line]


# ------------------------------------------------------------------ was the file read right?

def looks_wrong(con, table) -> bool:
    """What DuckDB made of a CSV file cannot be right: one column with a separator in its name, no names for most columns,
    or names that are values of their columns."""
    from .loader import qi

    names = [c.name for c in table.columns]
    if len(names) <= 2 and any(d in n for n in names for d in DELIMITERS):
        return True
    if len(names) >= 3 and 2 * sum(1 for i, n in enumerate(names) if n == f"column{i}") >= len(names):
        return True
    cols = [c for c in table.columns if c.kind != "empty"]
    kinds = ["number" if c.kind in ("integer", "decimal") else "date" if c.kind in ("date", "timestamp") else "text" for c in cols]
    cells = [_plain(c.name) for c in cols]
    return names_are_data(cells, kinds, lambda i: con.execute(
        f"SELECT count(*) FROM {table.sql} WHERE trim(CAST({qi(cols[i].name)} AS VARCHAR)) = ?", [cells[i]]).fetchall()[0][0] >= 2)


def _plain(name: str) -> str:
    """The name in the file: DuckDB calls a second column "id" id_1."""
    return re.sub(r"_[0-9]+$", "", name.strip())


def names_are_data(cells: list[str], kinds: list[str], repeated) -> bool:
    """The first line holds data, not column names: numbers stand over numbers, dates over dates. Numbers in rising order
    (2023, 2024 or 0, 1, 2) can be names all the same. repeated(i): the text of column i is a value below it as well."""
    over = [(x, k) for x, k in zip(cells, kinds) if k != "text"]
    if len(cells) < 2 or not over or any(not (NUMBER if k == "number" else DATE).fullmatch(x) for x, k in over):
        return False
    if len(over) >= 2:
        if any(k == "date" for _, k in over):
            return True
        plain = [x.replace(",", ".") for x, _ in over]
        if any(not re.fullmatch(r"[0-9]+(\.[0-9]+)?", x) for x in plain):
            return True
        if any(float(a) >= float(b) for a, b in zip(plain, plain[1:])):
            return True
    return any(repeated(i) for i, k in enumerate(kinds[:30]) if k == "text")


# ------------------------------------------------------------------ where the column names are

def _is_value(x: str) -> bool:
    return bool(NUMBER.fullmatch(x) or DATE.fullmatch(x))


def _texts(row) -> list[str]:
    return [str(x).strip() for x in row if x is not None and str(x).strip()]


def find_names(rows: list) -> int:
    """The index of the row that holds the column names: the first one, unless a title stands above them (a line that
    fills few columns, over one that fills most of them with different words)."""
    widths = Counter(n for n in (len(_texts(r)) for r in rows) if n > 1)
    if not widths:
        return 0
    width = max(widths, key=lambda w: (widths[w], w))
    for i, r in enumerate(rows[:MAX_ABOVE]):
        cells = _texts(r)
        if len(cells) >= max(2, NAMES_SHARE * width):
            words = not any(_is_value(x) for x in cells) and len({x.lower() for x in cells}) == len(cells)
            return i if words else 0
    return 0


# ------------------------------------------------------------------ reading line by line

def _parse(lines, delimiter: str, quote: str | None, spaces: bool = False, strict: bool = False):
    how = {"quoting": csv.QUOTE_NONE} if quote is None else {"quotechar": quote, "doublequote": True}
    return csv.reader(lines, delimiter=delimiter, skipinitialspace=spaces, strict=strict, **how)


class _NotClosed(Exception):
    pass


class _Kept:
    """Hands the lines of a file on, and keeps those of the row that is being read, so that they can be read again."""

    def __init__(self, lines):
        self.lines, self.row = iter(lines), []

    def __iter__(self):
        return self

    def __next__(self) -> str:
        if len(self.row) >= VALUE_LINES:
            raise _NotClosed
        self.row.append(next(self.lines))
        return self.row[-1]


def _closed(lines: list[str], delimiter: str, quote: str, spaces: bool) -> bool:
    """Every quote in these lines of one row is closed, and nothing but a space stands between it and the next value."""
    end = re.compile(rf"{quote} +(?={re.escape(delimiter)}|\s*$)")
    try:
        return len(list(_parse([end.sub(quote, x) for x in lines], delimiter, quote, spaces, strict=True))) == 1
    except csv.Error:
        return False


def _numbered(lines, above: int, delimiter: str, quote: str | None, spaces: bool):
    """(values, line number, whether a quote in it is not closed) for each row. above: how many lines stand above the first.

    A quote that is opened and never closed would take all the lines up to the next quote into one value. It is read as a
    character then, and the lines after it are read again."""
    kept, at = _Kept(lines), above + 1
    rows = _parse(kept, delimiter, quote, spaces)
    while True:
        try:
            row = next(rows, None)
        except _NotClosed:
            row, rows = [], _parse(kept, delimiter, quote, spaces)
        if row is None:
            return
        own, kept.row = kept.row, []
        to_the_end = bool(row) and row[-1].endswith(("\n", "\r"))  # the last line of the file
        if (len(own) > 1 or to_the_end) and not _closed(own, delimiter, quote, spaces):
            kept.lines = chain(own[1:], kept.lines)
            own = own[:1]
            yield next(_parse(own, delimiter, None, spaces), []), at, True
        else:
            yield row, at, False
        at += len(own)


def _separator(sample: list[str]) -> tuple[str, str | None, bool]:
    """The separator, the quote and whether spaces follow the separator: what gives the most lines the same number of
    values as the first one."""
    best = None
    for quote in ('"', "'", None):
        for delimiter in DELIMITERS:
            spaces = quote is not None and any(re.search(re.escape(delimiter) + " +" + quote, x) for x in sample)
            rows = [r for r, _, _ in _numbered(sample, 0, delimiter, quote, spaces) if any(x.strip() for x in r)]
            widths = Counter(len(r) for r in rows if len(r) > 1)
            if not widths:
                continue
            width, n = max(widths.items(), key=lambda kv: (kv[1], kv[0]))
            share = n / len(rows)
            rank = (share >= 0.8 and len(rows[0]) == width, round(share, 1), width)
            if best is None or rank > best[0]:
                best = rank, (delimiter, quote, spaces)
    return best[1] if best else (",", '"', False)


class _Lines:
    """The lines of a text file without NUL characters; knows how many there were, and whether the last line was ended."""

    def __init__(self, f):
        self.f, self.ended, self.nuls = f, True, 0

    def __iter__(self):
        for line in self.f:
            self.ended = line.endswith(("\n", "\r"))
            if "\0" in line:
                self.nuls += line.count("\0")
                line = line.replace("\0", "")
            yield line


def read_carefully(path: Path, target: Path, names: list[str] | None = None, skipped=lambda: 0) -> Careful | None:
    """Read a CSV file (UTF-8) line by line and write its rows to target. None: it holds no table that could be read.
    names: the column names that DuckDB found; when the first lines agree with them, nothing more is read. skipped(): how many
    lines at the top DuckDB left out."""
    opener = gzip.open if path.name.lower().endswith(".gz") else open
    limit = csv.field_size_limit(FIELD_LIMIT)
    try:
        with opener(path, "rt", encoding="utf-8-sig", errors="replace", newline="") as f:
            lines = _Lines(f)
            source = iter(lines)
            sample = list(islice(source, PREVIEW))
            text = "".join(sample[:50])[:1_000_000]
            other = lines.nuls + sum(1 for ch in text if ch < " " and ch not in "\t\r\n")
            if not text.strip() or other > 0.05 * len(text) or lines.nuls and "\ufffd" in text:
                return None  # no text at all
            said = re.fullmatch(r"sep=(.)\s*", sample[0])  # a line that Excel understands
            delimiter, quote, spaces = (said[1], '"', False) if said else _separator(sample)
            top = 1 if said else 0
            return _copy(_numbered(chain(sample[top:], source), top, delimiter, quote, spaces), lines, target, names, skipped)
    except (csv.Error, UnicodeError, EOFError, gzip.BadGzipFile):
        return None
    finally:
        csv.field_size_limit(limit)


def _theirs_is_wrong(theirs: list[str], mine: list[str], first: list, top: int, width: int) -> bool:
    """DuckDB took a row of data for the names, or read the lines of a table as texts with separators in them."""
    data = [r for r, _ in first[top + 1:]]
    if data and theirs == [_plain(x).lower() for x in data[0]][:len(theirs)]:
        return True
    return (len(theirs) == 1 and len(mine) == width >= 3 and sum(1 for r in data if len(r) == width) >= 0.9 * len(data) >= 2
            and not any(sum(1 for r in data if len(r) > i and r[i].strip() == x) >= 2 for i, x in enumerate(mine)))


def _left_rows_out(first: list, top: int, names: int, width: int, skip: int) -> bool:
    """DuckDB took a later line, one with more values, for the column names, and left out the rows above it. A few lines over a
    line of words are what often stands above a table (Account | 123)."""
    above = [[x.strip() for x in r] for r, n in first[top + 1:] if n <= skip and len(r) == width]
    if names != width or len(above) < 2:
        return False
    theirs = [x.strip() for x in next((r for r, n in first if n > skip), [])]
    return (len(above) > MAX_ABOVE or any(_is_value(x) and not YEAR.fullmatch(x) for x in theirs)
            or any(x and any(r[i] == x for r in above) for i, x in enumerate(theirs[:width])))


def _copy(numbered, source: _Lines, target: Path, theirs: list[str] | None, left_out) -> Careful | None:
    from .formats import unique_names
    from .loader import csv_cell

    quotes = Line("open_quote", 0)

    def all_rows():
        for row, n, not_closed in numbered:
            if not_closed:
                quotes.rows += 1
                quotes.at.append(n)
            if any(x.strip() for x in row):  # DuckDB skips empty lines as well
                yield row, n

    rows = all_rows()
    first = list(islice(rows, PREVIEW))  # (row, line number)
    if not first:
        return None
    top = find_names([r for r, _ in first])
    names, data, said = [x.strip() for x in first[top][0]], first[top + 1:], []
    if top == 0 and first_is_data([r for r, _ in first]):
        names, data = [], first
        said.append(Line("no_names", 1))
    elif top:
        said.append(above([r for r, _ in first[:top]]))
    width = usual_width([r for r, _ in data])
    while names and not names[-1]:
        names.pop()
    if theirs is not None:
        theirs = [_plain(x).lower() for x in theirs]
        same = {_plain(x).lower() for x in names if x} <= set(theirs)
        skip = 0 if same and len(theirs) <= max(len(names), width) else left_out()
        if not _left_rows_out(first, top, len(names), width, skip):
            if same:
                return Careful(None, names, 0, said if top else [])
            if not _theirs_is_wrong(theirs, names, first, top, width):
                out = above([r for r, n in first if n <= skip])
                out.rows = out.rows if skip < first[-1][1] else skip
                return Careful(None, names, 0, [out] if out.rows else [])
    if names and len(names) < width:
        said.append(Line("few_names", 1, columns=(len(names), width)))
    width = max(width, len(names))
    if width < 2:
        return None  # one column either way: nothing is won
    names = unique_names(names + [None] * (width - len(names)))
    long, short, waiting, total, longest = Line("too_long", 0), Line("too_short", 0), [], 0, 0

    def keep(row, out) -> None:
        nonlocal longest
        text = ",".join(csv_cell(x or None, False) for x in row[:width] + [None] * (width - len(row))) + "\n"
        longest = max(longest, len(text.encode("utf-8")) if len(text) > 400_000 else len(text))
        out.write(text)

    def flush(out) -> None:
        for row, n in waiting:
            keep(row, out)
            short.rows += 1
            short.at.append(n)
        waiting.clear()

    with open(target, "w", encoding="utf-8", newline="") as out:
        for row, n in chain(data, rows):
            total += 1
            if len(row) < width:
                waiting.append((row, n))
                continue
            flush(out)
            if any(x.strip() for x in row[width:]):
                long.rows += 1
                long.at.append(n)
                continue
            keep(row, out)
        notes = []
        while waiting and _is_note(waiting[-1][0]):  # (40 rows affected)
            notes.insert(0, waiting.pop()[0])
        cut = waiting.pop() if waiting and not notes and not source.ended else None
        flush(out)
        if cut:
            keep(cut[0], out)
    if short.rows > max(2, MANY_SHORT * total):  # the program that wrote the file leaves empty values at the end out
        short.rows, cut = 0, None
    said += [x for x in (long, short, quotes) if x.rows] + ([Line("cut_off", 1, [cut[1]])] if cut else [])
    if notes:
        said.append(Line("note", len(notes), text=_shown(notes)))
    return Careful(target, names, longest, said) if total > long.rows else None


def _shown(rows: list) -> str:
    return " / ".join(" ".join(_texts(r)) for r in rows)[:100]


def above(rows: list) -> Line:
    """What stands above the column names."""
    return Line("above", len(rows), text=_shown(rows))


def usual_width(rows: list) -> int:
    """How many columns most rows fill, up to their last value."""
    widths = Counter(max((i + 1 for i, x in enumerate(r) if x.strip()), default=0) for r in rows)
    return max(widths, key=lambda w: (widths[w], w)) if widths else 0


def first_is_data(rows: list) -> bool:
    """The first line of a file or a sheet holds data, not column names: see names_are_data."""
    cells, below, kinds = [x.strip() for x in rows[0]], [], []
    for i in range(len(cells)):
        values = [r[i].strip() for r in rows[1:] if len(r) > i and r[i].strip()]
        below.append(values)
        kinds.append("text" if len(values) < 3 else next((k for k, rx in (("number", NUMBER), ("date", DATE))
                                                          if sum(1 for x in values if rx.fullmatch(x)) >= 0.95 * len(values)), "text"))
    return names_are_data(cells, kinds, lambda i: bool(cells[i]) and below[i].count(cells[i]) >= 2)


def _is_note(row) -> bool:
    """One text of more than one word, or in brackets."""
    cells = _texts(row)
    return len(cells) == 1 and bool(re.search(r"\w\W+\w|^[(\[].*[)\]]$", cells[0])) and not _is_value(cells[0])


# ------------------------------------------------------------------ lines that DuckDB reads as rows

def names_again(names: list[str], values: list[str]) -> str | None:
    """The condition for a line that holds the column names again. values: the trimmed value of each column, as SQL."""
    from .loader import ql

    same, own = [], []
    for n, v in zip(names, values):
        listed = ", ".join(ql(x) for x in sorted({n.strip().lower(), _plain(n).lower()} - {""}))
        if listed:
            same.append(f"coalesce(lower({v}), '') IN ('', {listed})")
            own.append(f"CAST(coalesce(lower({v}), '') IN ({listed}) AS INTEGER)")
    if len(own) < 2:
        return None
    return f"({' AND '.join(same)} AND {joined(own)} >= {max(2, (len(names) + 1) // 2)})"


def empty_line(values: list[str]) -> str | None:
    """The condition for a line without any value."""
    return "(" + " AND ".join(f"coalesce({v}, '') = ''" for v in values) + ")" if len(values) >= 2 else None


def take_end_lines(con, raw: str, names: list[str], rows: int) -> list[Line]:
    """Takes the last lines that are a total or a note out of an all-text table of ours, and returns what they were."""
    from .loader import qi

    own, other = next((n for n in names if n.lower() == "rowid"), None), "rowid_"
    while other.lower() in {n.lower() for n in names}:
        other += "_"
    if own:  # it would be taken for DuckDB's number of the row
        con.execute(f"ALTER TABLE {raw} RENAME COLUMN {qi(own)} TO {qi(other)}")
    found, first = end_lines(con, raw, [other if n == own else n for n in names], rows)
    if found:
        con.execute(f"DELETE FROM {raw} WHERE rowid >= {first}")
    if own:
        con.execute(f"ALTER TABLE {raw} RENAME COLUMN {qi(other)} TO {qi(own)}")
    return found


def end_lines(con, raw: str, names: list[str], rows: int) -> tuple[list[Line], int]:
    """The last lines of an all-text table that are a total or a note: (what they are, the rowid of the first of them).

    A total says so (Total, Summe) in a column that holds only numbers or dates otherwise, or next to a number that is the
    sum of all the rows above. A note fills one column of a table whose other columns are filled everywhere."""
    from .loader import qi

    if rows < 4 or len(names) < 2:
        return [], 0
    q = [f"trim({qi(n)})" for n in names]
    last = con.execute(f"SELECT max(rowid) FROM {raw}").fetchall()[0][0]
    tail = con.execute(f"SELECT rowid, {', '.join(q)} FROM {raw} WHERE rowid > {last - 100} ORDER BY rowid DESC LIMIT {TAIL}").fetchall()
    found, first = [], 0
    for at, *row in tail:
        filled = [i for i, x in enumerate(row) if x]
        said = next((i for i in filled if TOTAL.fullmatch(row[i].rstrip(" :."))), None)
        above = f"FROM {raw} WHERE rowid < {at}"
        if said is not None and _is_total(con, above, q, row, said, filled):
            found.append(("total", row[said]))
        elif len(filled) == 1 and len(names) >= 3 and _is_note(row) and _stands_out(con, above, q, row, filled[0]):
            found.append(("note", row[filled[0]]))
        else:
            break
        first = at
    out = []
    for kind in ("total", "note"):
        texts = [x for k, x in reversed(found) if k == kind]
        if texts:
            out.append(Line(kind, len(texts), text=" / ".join(texts)[:100]))
    return out, first


def _is_total(con, above: str, q: list[str], row, said: int, filled: list[int]) -> bool:
    from .loader import DEC_RE

    v = q[said]
    n, plain = con.execute(
        f"SELECT count(*) FILTER (WHERE {v} <> ''), count(*) FILTER (WHERE regexp_full_match({v}, '{DEC_RE}') OR "
        f"regexp_matches({v}, '^[0-9]{{1,4}}[-/.][0-9]{{1,2}}[-/.][0-9]{{1,4}}')) {above}").fetchall()[0]
    if n >= 3 and plain == n:
        return True
    for i in filled:
        if i != said and re.fullmatch(DEC_RE, row[i]):
            x = f"TRY_CAST({q[i]} AS DOUBLE)"
            added, some = con.execute(f"SELECT sum({x}), count(*) FILTER (WHERE {x} <> 0) {above}").fetchall()[0]
            if some >= 2 and added and abs(added - float(row[i])) <= max(0.011, 1e-6 * abs(added)):
                return True
    return False


def _stands_out(con, above: str, q: list[str], row, where: int) -> bool:
    """The other columns are filled everywhere, and no other value of this column looks like this text."""
    parts = ["count(*)"] + [f"count(*) FILTER (WHERE coalesce({v}, '') <> '')" for v in q]
    parts.append(f"count(*) FILTER (WHERE length({q[where]}) >= {max(8, int(0.7 * len(row[where])))} AND contains({q[where]}, ' '))")
    n, *each, alike = con.execute(f"SELECT {', '.join(parts)} {above}").fetchall()[0]
    return alike == 0 and sum(1 for i, x in enumerate(each) if i != where and x >= 0.99 * n) >= 2
