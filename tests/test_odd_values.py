"""Values that a type cannot hold, or that say something else than their type: days without an end (infinity, 9999-12-31), infinite numbers and NaN,
0000-00-00, days before the year 1 and after 9999, and 12 kg among numbers. What could not be read is not missing, and a day without an end is
no broken link. The tables of the first part are also used on the servers, in test_databases.py."""

import datetime as dt
import json
import math
import random
import sqlite3

import duckdb
import jsonschema
import pytest

from relational_profiler import explore, profile

from conftest import listed, saved, write_csv
from test_result import schema
from test_rows_out import read, with_files

DAY0 = dt.date(2024, 1, 1)


def column(p, table: str, name: str) -> dict:
    return next(c for t in p.data["tables"] if t["name"].split(".")[-1] == table for c in t["columns"] if c["name"] == name)


def said(p, *kinds) -> list[str]:
    return [f["message"] for f in p.data["findings"] if not kinds or f["kind"] in kinds]


# ------------------------------------------------------------------ days without an end

def open_prices() -> list[tuple]:
    """Four prices for each of 100 products, one after the other. The last one is valid until further notice, so valid_to is infinity, and it is
    part of the key. The first price of product 1 has no beginning."""
    out = []
    for i in range(400):
        product, n = i % 100 + 1, i // 100
        start = DAY0 + dt.timedelta(days=product % 7 + 90 * n)
        first = "-infinity" if i == 0 else start.isoformat()
        end = "infinity" if n == 3 else (start + dt.timedelta(days=89)).isoformat()
        changed = "infinity" if i in (5, 6) else f"{start} 10:{i % 60:02d}:00"
        out.append((product, first, end, round(1 + i % 7 * 1.25, 2), changed))
    return out


def open_price_tables(prefix: str = "", timestamp: str = "TIMESTAMP") -> list[str]:
    rows = ", ".join(f"({a}, '{b}', '{c}', {d}, '{e}')" for a, b, c, d, e in open_prices())
    return [f"CREATE TABLE {prefix}prices (product_no INTEGER, valid_from DATE, valid_to DATE, price DECIMAL(8, 2), changed_at {timestamp}, "
            f"PRIMARY KEY (product_no, valid_to))", f"INSERT INTO {prefix}prices VALUES {rows}"]


OPEN_CHECKS = {  # the check -> how many rows break it
    "never_empty: {t}prices.valid_to": 0,
    "never_empty: {t}prices.changed_at": 0,
    "compare: {t}prices.valid_from <= {t}prices.valid_to": 0,
    "between: {t}prices.valid_to\n    min: 2024-01-01": 0,
    "between: {t}prices.valid_to\n    max: 2030-12-31": 100,
    "between: {t}prices.valid_from\n    min: 2024-01-01": 1,
    "condition: {t}prices\n    sql: valid_to = 'infinity'\n    name: no end": 300,
    "condition: {t}prices\n    sql: isfinite(valid_to)\n    name: an end": 100,
    "condition: {t}prices\n    sql: valid_to IS NULL\n    name: no value": 400,
    "condition: {t}prices\n    sql: valid_to IS NOT NULL\n    name: a value": 0,
    "condition: {t}prices\n    sql: valid_to > valid_from AND valid_to < 'infinity'\n    name: later": 100,
}


def check_open_prices(p, run) -> None:
    t = next(x for x in p.data["tables"] if x["name"].endswith("prices"))
    key = t["composite_key"]
    assert (key["columns"], key["unique"], key["rows_with_empty"], key["repeated"]) == (["product_no", "valid_to"], True, 0, 0)
    to, start, at = (column(p, "prices", c) for c in ("valid_to", "valid_from", "changed_at"))
    assert (to["nulls"], to["max"], to["warnings"]) == (0, "9999-12-31", ["100 values are infinity (no end); read as 9999-12-31"])
    assert (start["nulls"], start["min"], start["warnings"]) == (0, "0001-01-01", ["1 value is -infinity (no beginning); read as 0001-01-01"])
    assert (at["nulls"], at["warnings"]) == (0, ["2 values are infinity (no end); read as 9999-12-31"])
    checks = p.data["checks"]
    assert [c["exceptions"] for c in checks] == list(OPEN_CHECKS.values()), [(c["id"], c["exceptions"]) for c in checks]
    assert [r["violations"] for r in p.data["date_checks"]] == [0] and p.data["date_checks"][0]["rows_compared"] == 400
    assert not said(p, "keys", "composite_key", "dates", "values"), said(p)
    assert [f["rows"] for f in p.data["findings"] if f["kind"] == "rule"] == [2], said(p)  # changed at the end of time, though the price has an end
    listed(p, run)


def open_checks(folder, prefix: str = ""):
    return saved(folder, "checks:\n" + "".join(f"  - {c.format(t=prefix)}\n" for c in OPEN_CHECKS))


def test_a_day_without_an_end_is_a_value(tmp_path):
    path = tmp_path / "prices.duckdb"
    con = duckdb.connect(str(path))
    for x in open_price_tables():
        con.execute(x)
    con.close()
    p = profile(path, config=open_checks(tmp_path))
    jsonschema.validate(p.data, schema())
    json.dumps(p.data, allow_nan=False)
    con = duckdb.connect(str(path), read_only=True)
    check_open_prices(p, lambda sql: con.execute(sql).fetchall())
    con.close()
    x = explore(path)
    assert "2024" in str(x.data)


@pytest.mark.parametrize("sql, broken", [
    ("changed_at - valid_from < INTERVAL 1 YEAR", 3),  # no engine subtracts infinite times: the last day is used for them
    ("date_diff('day', valid_from, valid_to) >= 89", 0), ("CAST(changed_at AS TIME) >= TIME '00:00:00'", 0)])
def test_a_condition_that_calculates_with_days(tmp_path, sql, broken):
    path = tmp_path / "prices.duckdb"
    con = duckdb.connect(str(path))
    for x in open_price_tables():
        con.execute(x)
    con.close()
    c = profile(path, config=saved(tmp_path, f"checks:\n  - condition: prices\n    sql: {json.dumps(sql)}\n    name: own\n")).data["checks"][0]
    assert c["exceptions"] == broken


@pytest.mark.parametrize("end", ["infinity", "9999-12-31"])
def test_the_newest_day_is_not_the_one_without_an_end(tmp_path, end):
    path = tmp_path / "prices.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE prices AS SELECT i AS price_id, CASE WHEN i % 4 = 0 THEN ?::DATE ELSE DATE '2024-01-01' + i::INTEGER END AS valid_to, i AS price FROM range(1, 200) t(i)", [end])
    con.close()
    p = profile(path, config=saved(tmp_path, "checks:\n  - newest: prices.valid_to\n    max_age_days: 30\n"))
    c = p.data["checks"][0]
    assert "2024-07-18" in c["summary"] and c["status"] == "fail"
    con = duckdb.connect(str(path), read_only=True)
    assert con.execute(c["sql"].rstrip(";")).fetchall()[0][0] == dt.date(2024, 7, 18)
    con.close()


@pytest.mark.parametrize("typ, odd, note", [
    *((t, odd, note) for t in ("TIMESTAMP", "TIMESTAMP_S", "TIMESTAMP_MS", "TIMESTAMPTZ") for odd, note in [
        ("infinity", "infinity (no end); read as 9999-12-31"), ("9999-12-31 10:00:00", ""), ("0044-03-15 (BC) 10:00:00", "before the year 1; read as empty"),
        ("12024-01-01 10:00:00", "after the year 9999; read as empty")]),
    *((t, "infinity", "infinity (no end); read as 9999-12-31") for t in ("TIMESTAMP_NS", "TIMESTAMPTZ_NS"))])  # nanoseconds end in the year 2262
def test_times_of_every_type(tmp_path, typ, odd, note):
    path = tmp_path / "shop.duckdb"
    con = duckdb.connect(str(path))
    con.execute("SET TimeZone = 'UTC'")
    try:
        con.execute(f"CREATE TABLE visits (visit_id INTEGER PRIMARY KEY, seen {typ}, qty INTEGER)")
    except duckdb.CatalogException:
        pytest.skip("this DuckDB does not have the type yet")
    con.executemany("INSERT INTO visits VALUES (?, ?, ?)", [(i, odd if i % 9 == 0 else f"2024-01-{i % 28 + 1:02d} 10:00:00", i % 7) for i in range(1, 201)])
    con.close()
    p = profile(path)
    jsonschema.validate(p.data, schema())
    c, empty = column(p, "visits", "seen"), "read as empty" in note
    assert (c["kind"], c["nulls"], c["min"][:19], c["max"][:10]) == ("timestamp", 22 * empty, "2024-01-01T10:00:00", "2024-01-28" if empty else "9999-12-31")
    assert c["warnings"] == [f"22 values are {note}"] * bool(note)
    assert explore(path).data["skipped"] == []


@pytest.mark.parametrize("unit", ["s", "ms", "us"])
def test_times_of_a_data_frame_without_an_end(unit):
    """pandas keeps the precision of a column, and DuckDB has a type for each."""
    pd = pytest.importorskip("pandas", minversion="2.0")
    days = ["9999-12-31T10:00:00" if i % 9 == 0 else f"2024-01-{i % 28 + 1:02d}T10:00:00" for i in range(1, 201)]
    data = {"visits": pd.DataFrame({"visit_id": range(1, 201), "seen": pd.Series(days).astype(f"datetime64[{unit}]")})}
    c = column(profile(data), "visits", "seen")
    assert (c["kind"], c["nulls"], c["min"], c["max"]) == ("timestamp", 0, "2024-01-01T10:00:00", "9999-12-31T10:00:00")
    assert explore(data).data["skipped"] == []


WRITTEN = {"iso": ("%Y-%m-%d", "infinity"), "words": ("%Y-%m-%d", "Infinity"), "day": ("%d.%m.%Y", "infinity"), "month": ("%m/%d/%Y", "infinity"),
           "times": ("%Y-%m-%d 10:30:00", "infinity"), "zoned": ("%Y-%m-%d 10:30:00+00", "infinity"), "short": ("%Y-%m-%dT10:30Z", "infinity")}


@pytest.mark.parametrize("style", WRITTEN)
@pytest.mark.parametrize("kind, one_wrong", [("csv", False), ("csv", True), ("json", True), ("sqlite", False)])
def test_infinity_in_text_dates(folder, style, kind, one_wrong):
    """A table that a PostgreSQL database wrote as text."""
    layout, end = WRITTEN[style]
    rows = [[f"P{i}", (DAY0 + dt.timedelta(days=i % 90)).strftime(layout), end if i % 3 == 0 else (DAY0 + dt.timedelta(days=100 + i % 200)).strftime(layout), i % 17]
            for i in range(1, 301)]
    wrong = "2023-02-30" if layout.startswith("%Y") else "30.02.2023" if style == "day" else "02/30/2023"
    rows[9][2] = wrong if one_wrong else rows[9][2]
    names = ["price_no", "valid_from", "valid_to", "price"]
    path = folder
    if kind == "csv":
        write_csv(folder, "prices", names, rows)
    elif kind == "json":
        (folder / "prices.json").write_text(json.dumps([dict(zip(names, r)) for r in rows]), encoding="utf-8")
    else:
        path = folder / "prices.db"
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE prices (price_no TEXT, valid_from DATE, valid_to DATE, price INTEGER)")
        con.executemany("INSERT INTO prices VALUES (?, ?, ?, ?)", rows)
        con.commit()
        con.close()
    p = profile(path)
    c = column(p, "prices", "valid_to")
    if kind == "sqlite":
        assert c["kind"] == "text"  # SQLite has no infinity: such a column is a text for it
        return
    assert c["kind"] == ("date" if style in ("iso", "words", "day", "month") else "timestamp"), c
    assert c["max"][:10] == "9999-12-31" and "100 values are infinity (no end); read as 9999-12-31" in c["warnings"]
    assert [(r["violations"], r["rows_compared"]) for r in p.data["date_checks"]] == [(0, 300 - one_wrong)]
    assert not said(p, "dates", "rule", "keys")
    assert said(p, "values") == [f"prices.valid_to: 1 of 300 values is not a date: '{wrong}'"] * one_wrong


@pytest.mark.parametrize("zone", ["-05:00", "+02:00", "-05", "Z"])
@pytest.mark.parametrize("source", ["csv", "sqlite", "duckdb"])
def test_no_end_in_the_time_of_another_place(folder, source, zone):
    """The last second of the year 9999 in New York is one of the year 10000 in UTC, and the first one of the year 1 in Berlin is before it. Both stay in the calendar."""
    rows = [(i, f"0001-01-01 00:00:00{zone}" if i % 40 == 0 else f"2024-0{i % 9 + 1}-{i % 28 + 1:02d} 10:{i % 60:02d}:00{zone}",
             f"9999-12-31 23:59:59{zone}" if i % 3 == 0 else f"2025-0{i % 9 + 1}-{i % 28 + 1:02d} 10:00:00{zone}") for i in range(1, 201)]
    path = folder
    if source == "csv":
        write_csv(folder, "prices", ["price_no", "valid_from", "valid_to"], rows)
    else:
        path = folder / f"prices.{source}"
        con = duckdb.connect(str(path)) if source == "duckdb" else sqlite3.connect(path)
        con.execute(f"CREATE TABLE prices (price_no INTEGER, valid_from {(typ := 'TIMESTAMPTZ' if source == 'duckdb' else 'TEXT')}, valid_to {typ})")
        con.executemany("INSERT INTO prices VALUES (?, ?, ?)", [(a, *(x.replace("Z", "+00") if source == "duckdb" else x for x in r)) for a, *r in rows])
        con.commit()
        con.close()
    p = profile(path)
    first, last = column(p, "prices", "valid_from"), column(p, "prices", "valid_to")
    assert [(c["kind"], c["nulls"]) for c in (first, last)] == [("timestamp", 0)] * 2 and first["min"][:10] == "0001-01-01" and last["max"][:10] == "9999-12-31"
    assert [r["violations"] for r in p.data["date_checks"]] == [0]
    assert not [x for x in said(p) if "is not a date" in x or "are not dates" in x] and explore(path).data["skipped"] == []


# ------------------------------------------------------------------ links to a calendar

def calendar(first: dt.date = DAY0, days: int = 731) -> list[tuple]:
    return [(d, d.month, d.weekday() > 4, int(d.strftime("%Y%m%d"))) for d in (first + dt.timedelta(days=i) for i in range(days))]


def valid(end: str | None, wrong: int = 0) -> list[tuple]:
    """Prices from one day to another, both in the calendar. Every third one has no end, and some have a day that the calendar lacks."""
    r, out = random.Random(5), []
    for i in range(1, 301):
        a = DAY0 + dt.timedelta(days=r.randrange(500))
        b = a + dt.timedelta(days=r.randrange(10, 200))
        out.append((i, f"P{i % 40}", a, "2031-05-06" if i <= wrong else end if i % 3 == 0 else str(b), round(r.uniform(2, 90), 2)))
    return out


@pytest.mark.parametrize("end", ["9999-12-31", "infinity", "2999-12-31"])
@pytest.mark.parametrize("wrong", [0, 2])
def test_a_price_without_an_end_breaks_no_link_to_a_calendar(tmp_path, end, wrong):
    path = tmp_path / "shop.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE calendar (day DATE PRIMARY KEY, month INTEGER, is_weekend BOOLEAN)")
    con.executemany("INSERT INTO calendar VALUES (?, ?, ?)", [x[:3] for x in calendar()])
    con.execute("CREATE TABLE prices (price_id INTEGER PRIMARY KEY, product VARCHAR, valid_from DATE, valid_to DATE, price DECIMAL(8, 2))")
    con.executemany("INSERT INTO prices VALUES (?, ?, ?, ?, ?)", valid(end, wrong))
    con.close()
    p = with_files(tmp_path / "rows", path)
    link = next(x for x in p.accepted_links if x["id"] == "prices.valid_to -> calendar.day")
    o = link["health"]["orphans"]
    assert (o["rows"], len(o["rows_by_key"])) == (wrong, wrong) and "100 rows have a day that says 'no end'" in " ".join(link["evidence"])
    assert len(said(p, "orphans")) == bool(wrong) and not said(p, "values", "dates")
    con = duckdb.connect(str(path), read_only=True)
    listed(p, lambda sql: con.execute(sql).fetchall())
    con.close()
    kept = profile(path, orphans_out=tmp_path / "orphans")
    assert [len(read(x)) for x in kept.orphan_files] == [wrong] * bool(wrong)


def test_a_declared_link_to_a_calendar_is_checked_as_it_was_declared(folder):
    path = folder / "shop.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE calendar (day DATE PRIMARY KEY, month INTEGER)")
    con.executemany("INSERT INTO calendar VALUES (?, ?)", [(str(x[0]), x[1]) for x in calendar()])
    con.execute("CREATE TABLE prices (price_id INTEGER PRIMARY KEY, product TEXT, valid_from DATE, valid_to DATE REFERENCES calendar(day), price REAL)")
    con.executemany("INSERT INTO prices VALUES (?, ?, ?, ?, ?)", [(a, b, str(c), d, e) for a, b, c, d, e in valid("9999-12-31")])
    con.commit()
    con.close()
    p = profile(path)
    assert said(p, "orphans") == ["prices.valid_to: 100 rows (33.3% of those with a value) have no match in calendar.day; rows: prices.price_id 3, 6, 9, 12, 15, ..."]


def test_days_written_as_numbers_and_a_price_without_an_end(folder):
    """A data warehouse: dim_date.date_key is 20240131, and 99991231 stands for no end. The same number in a link to anything else is a mistake."""
    days = calendar()
    write_csv(folder, "dim_date", ["date_key", "day", "month"], [[x[3], x[0], x[1]] for x in days] + [[-1, "", ""]])
    rows = valid("9999-12-31", wrong=1)
    write_csv(folder, "fact_prices", ["price_no", "start_date_key", "end_date_key", "price"],
              [[a, str(c).replace("-", ""), d.replace("-", ""), e] for a, _, c, d, e in rows])
    p = profile(folder)
    link = next(x for x in p.accepted_links if x["id"] == "fact_prices.end_date_key -> dim_date.date_key")
    assert link["health"]["orphans"]["rows"] == 1 and "NOT (c.end_date_key IN ('99991231'))" in link["health"]["orphans"]["sql"].replace("99991231)", "'99991231')")
    write_csv(folder, "customers", ["customer_id", "name"], [[10_000_000 + i, f"Name {i}"] for i in range(200)])
    write_csv(folder, "calls", ["call_id", "customer_id"], [[i, 99991231 if i == 7 else 10_000_000 + i % 200] for i in range(300)])
    p = profile(folder)
    assert next(x for x in p.accepted_links if x["id"] == "calls.customer_id -> customers.customer_id")["health"]["orphans"]["rows"] == 1


# ------------------------------------------------------------------ numbers that are none

def test_long_numbers_digit_by_digit(tmp_path):
    """Kept as DOUBLE, 1234567890123456701 and 1234567890123456799 are the same number."""
    first, rows = 1_234_567_890_123_456_700, []
    for i in range(1, 151):
        n = first + i * 7 % 190
        rows.append((i, n, n - 1 if i in (8, 90) else n + i % 3))
    with sqlite3.connect(tmp_path / "chat.db") as con:
        con.execute("CREATE TABLE threads (thread_id INTEGER PRIMARY KEY, first_message_id INTEGER, last_message_id INTEGER)")
        con.executemany("INSERT INTO threads VALUES (?, ?, ?)", rows)
    p = profile(tmp_path / "chat.db", config=saved(tmp_path, "checks:\n  - compare: threads.first_message_id <= threads.last_message_id\n"))
    c = column(p, "threads", "first_message_id")
    assert (c["min"], c["max"], c["distinct"]) == (str(min(r[1] for r in rows)), str(max(r[1] for r in rows)), len({r[1] for r in rows}))
    assert p.data["checks"][0]["exceptions"] == 2
    listed(p, lambda sql: con.execute(sql).fetchall())
    con.close()


def ratios() -> list[float | None]:
    out = [round(i * 0.25 + i % 3, 3) for i in range(1, 201)]
    out[9], out[19], out[29], out[39], out[49] = float("inf"), float("inf"), float("-inf"), float("nan"), None
    return out


def ratio_source(folder, kind: str):
    """(what is read, how the shown SQL can be run in it)"""
    values = ratios()
    if kind in ("pandas", "polars", "categorical"):
        frames = pytest.importorskip("polars" if kind == "polars" else "pandas")
        data = {"m": frames.DataFrame({"m_id": list(range(1, 201)), "ratio": values})}
        con = duckdb.connect()
        con.register("m", data["m"])
        return data, con
    if kind in ("csv", "json"):
        words = ["" if v is None else str(v) for v in values]
        if kind == "csv":
            write_csv(folder, "m", ["m_id", "ratio"], [[i, v] for i, v in enumerate(words, 1)])
        else:
            (folder / "m.json").write_text(json.dumps([{"m_id": i, "ratio": v or None} for i, v in enumerate(words, 1)]), encoding="utf-8")
        con = duckdb.connect()
        con.execute("CREATE TABLE m (m_id INTEGER, ratio VARCHAR)")  # the SQL for a text file is for a table that was loaded as text
        con.executemany("INSERT INTO m VALUES (?, ?)", [(i, v or None) for i, v in enumerate(words, 1)])
        return folder, con
    if kind == "sqlite":
        con = sqlite3.connect(folder / "m.db")
        con.execute("CREATE TABLE m (m_id INTEGER PRIMARY KEY, ratio REAL)")
        con.executemany("INSERT INTO m VALUES (?, ?)", [(i, "nan" if v != v else v) for i, v in enumerate(values, 1)])
        con.commit()
        return folder / "m.db", con
    con = duckdb.connect(str(folder / "m.duckdb") if kind == "duckdb" else ":memory:")
    con.execute("CREATE TABLE m (m_id INTEGER PRIMARY KEY, ratio DOUBLE)")
    con.executemany("INSERT INTO m VALUES (?, ?)", list(enumerate(values, 1)))
    if kind == "parquet":
        con.execute(f"COPY m TO '{(folder / 'm.parquet').as_posix()}' (FORMAT PARQUET)")
        return folder / "m.parquet", con
    con.close()
    return folder / "m.duckdb", None


@pytest.mark.parametrize("kind", ["pandas", "polars", "csv", "json", "sqlite", "duckdb", "parquet"])
def test_infinite_numbers(folder, kind):
    """3 of 200 are infinite, one is NaN and one is empty. Everything is worked out from the other 195, in every source."""
    source, con = ratio_source(folder, kind)
    p = with_files(folder / "rows", source, config=saved(folder, "checks:\n  - never_empty: m.ratio\n  - between: m.ratio\n    min: 1\n    max: 40\n"
                                                         "  - condition: m\n    sql: ratio > 60\n    name: small\n"))
    jsonschema.validate(p.data, schema())
    json.dumps(p.data, allow_nan=False)
    c = column(p, "m", "ratio")
    assert (c["kind"], c["nulls"], c["max"], c["min"]) == ("decimal", 5, 52.0, 0.75)
    assert said(p, "values") == ["m.ratio: 3 of 198 values are not numbers: 'inf' and '-inf'"]
    never, between, small = p.data["checks"]
    assert (never["exceptions"], between["exceptions"]) == (2, sum(1 for v in ratios() if v is not None and math.isfinite(v) and not 1 <= v <= 40))
    assert small["exceptions"] == 195 + (kind not in ("csv", "json"))  # -inf, which is no number in a text file
    if con is None:
        con = duckdb.connect(str(source), read_only=True)
    if kind not in ("csv", "json"):
        listed(p, lambda sql: con.execute(sql).fetchall())
    else:
        assert len(con.execute(p.data["value_checks"][0]["sql"].rstrip(";")).fetchall()) == 3
    con.close()
    x = explore(source)
    json.dumps(x.data, allow_nan=False)