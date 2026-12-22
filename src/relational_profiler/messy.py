"""How values are written in text files: words for "empty", numbers with thousands separators, dates in day/month or
month/day order, whole numbers written as 42.0. Used for CSV, Excel and JSON, where nothing declares a type.

Everything here is decided on all values of a column and never by guessing: a date like 03/04/2025 is read only when
other values of the same column show which part is the day. What was changed is said in a note on the column.
"""

from __future__ import annotations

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


def _list(words) -> str:
    return ", ".join("'" + w.replace("'", "''") + "'" for w in words)


def _slashes(v: str) -> str:
    return f"replace(replace(replace({v}, '.', '/'), '-', '/'), 'T', ' ')"


def _parse(v: str, formats: list[str]) -> str:
    return f"try_strptime({_slashes(v)}, [{_list(formats)}])"


def _number(v: str, european: bool) -> str:
    body = f"regexp_replace({v}, '[$€£ ]', '', 'g')"
    if european:
        return f"replace(replace({body}, '.', ''), ',', '.')"
    return f"replace({body}, ',', '')"


COUNTS = 17


def counts_sql(q: str, i: int, text: bool = False) -> str:
    """One set of counts for a text column; `read_as` turns them into a decision. text: the column certainly holds
    text (or codes), so only the words for empty are counted."""
    from .loader import DATE_RE, DEC_RE, INT_RE, LEADING_ZERO_RE, TS_RE

    v = f"trim({q})"
    real = f"lower({v}) NOT IN ({_list(NULL_WORDS + MAYBE_NULL_WORDS)})"

    def like(rx: str, more: str = "") -> str:
        return f"count(*) FILTER (WHERE {real} AND regexp_full_match({v}, '{rx}'){more})"

    first = f"TRY_CAST(regexp_extract({v}, '^([0-9]+)', 1) AS INTEGER)"
    second = f"TRY_CAST(regexp_extract({v}, '^[0-9]+[^0-9]([0-9]+)', 1) AS INTEGER)"
    parts = [
        f"count({q}) FILTER (WHERE lower({v}) IN ({_list(NULL_WORDS)}))",
        f"count({q}) FILTER (WHERE lower({v}) IN ({_list(MAYBE_NULL_WORDS)}))",
        like(INT_RE), like(LEADING_ZERO_RE), like(DEC_RE), like(FLOAT_ID_RE), like(US_NUMBER_RE), like(EU_NUMBER_RE),
        like(EU_SURE_RE),
        like(DATE_RE, f" AND TRY_CAST({v} AS DATE) IS NOT NULL"),
        like(TS_RE, f" AND TRY_CAST({v} AS TIMESTAMP) IS NOT NULL"),
        like(ZONED_RE, f" AND TRY_CAST({v} AS TIMESTAMPTZ) IS NOT NULL"),
        f"count(*) FILTER (WHERE {real} AND lower({v}) IN ('true', 'false'))",
        like(PARTS_RE), like(PARTS_RE, f" AND {first} > 12"), like(PARTS_RE, f" AND {second} > 12"),
        like(YMD_RE, f" AND {_parse(v, YEAR_FIRST)} IS NOT NULL"),
    ]
    assert len(parts) == COUNTS
    if text:
        parts[2:] = ["0"] * (COUNTS - 2)
    return ", ".join(f"{p} AS m{i}_{k}" for k, p in enumerate(parts))


def read_as(col, q: str, row, filled: int) -> None:
    """Set the kind, storage type, reading expression and notes of a column that a strict look left as text."""
    (nulls, maybe, ints, zeros, decs, float_ids, us, eu, eu_sure, dates, stamps, zoned, bools, parts, day1, day2,
     ymd) = row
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
        elif dates == real:
            kind, expr, col.db_type = "date", f"TRY_CAST({v} AS DATE)", "DATE"
        elif dates + stamps == real:
            kind, expr, col.db_type = "timestamp", f"TRY_CAST({v} AS TIMESTAMP)", "TIMESTAMP"
        elif zoned + dates == real:
            kind, col.db_type = "timestamp", "TIMESTAMP"
            expr = f"CAST(TRY_CAST({v} AS TIMESTAMPTZ) AT TIME ZONE 'UTC' AS TIMESTAMP)"
            note = "holds times with a time zone; compared in UTC"
        elif parts == real or ymd == real:
            formats = YEAR_FIRST if ymd == real else None
            if parts == real:
                if day1 and not day2:
                    formats, note = DAY_FIRST, "written day/month/year; read as dates"
                elif day2 and not day1:
                    formats, note = MONTH_FIRST, "written month/day/year; read as dates"
                elif not day1 and not day2:
                    col.notes.append("looks like dates, but no value shows whether the day or the month comes first; "
                                     "kept as text")
                else:
                    col.notes.append("looks like dates, but some values put the day first and others the month; kept "
                                     "as text")
            if formats:
                kind, col.db_type = "timestamp", "TIMESTAMP"
                expr = _parse(v, formats)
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
