"""Dates that a source with types keeps as text (SQLite TEXT, Parquet strings, DuckDB VARCHAR, SQL dumps, DataFrames): read as
dates by the rules for CSV files, said in the report, and the SQL that is offered runs on the source as it is."""

import datetime as dt
import json
import sqlite3
import sys

import duckdb
import jsonschema
import pytest

from relational_profiler import explore, messy, profile
from relational_profiler.loader import Column, load
from relational_profiler.messy import TextDate
from relational_profiler.sqltext import dialect, sql_dates, sql_filled

from conftest import write_csv
from test_result import schema

ORDER_COLUMNS = ["order_id", "customer_id", "ordered", "shipped"]


def rows(written=lambda d: d.strftime("%Y-%m-%d"), n=60):
    """Customers and orders; order 7 is shipped before it was ordered, order 9 is ordered before the customer signed up."""
    day = dt.datetime(2025, 3, 1, 9, 30)
    customers = [(i, written(day + dt.timedelta(days=i))) for i in range(1, 21)]
    orders = []
    for i in range(1, n + 1):
        ordered = day + dt.timedelta(days=60 + i, hours=i % 9)
        shipped = ordered + dt.timedelta(days=3)
        if i == 7:
            shipped = ordered - dt.timedelta(days=12)
        if i == 9:
            ordered = day - dt.timedelta(days=5)
        orders.append((i, i % 20 + 1, written(ordered), written(shipped)))
    return customers, orders


def sqlite_shop(tmp_path, customers, orders, declared="TEXT"):
    path = tmp_path / "shop.sqlite"
    con = sqlite3.connect(path)
    con.execute(f"CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, signup_date {declared})")
    con.execute(f"CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(customer_id), "
                f"ordered {declared}, shipped {declared})")
    con.executemany("INSERT INTO customers VALUES (?, ?)", customers)
    con.executemany("INSERT INTO orders VALUES (?, ?, ?, ?)", orders)
    con.commit()
    con.close()
    return path


def duck_tables(con, customers, orders):
    con.execute("CREATE TABLE customers (customer_id INTEGER, signup_date VARCHAR)")
    con.execute("CREATE TABLE orders (order_id INTEGER, customer_id INTEGER, ordered VARCHAR, shipped VARCHAR)")
    con.executemany("INSERT INTO customers VALUES (?, ?)", customers)
    con.executemany("INSERT INTO orders VALUES (?, ?, ?, ?)", orders)


def column(p, table, name):
    return next(c for t in p.data["tables"] if t["name"] == table for c in t["columns"] if c["name"] == name)


def broken(p):
    return {r["id"]: r for r in p.data["date_checks"] if r["violations"]}


def check_shop(p, run):
    """Both planted rows are found, the report says that the dates are text, and its SQL lists the same rows at the source."""
    jsonschema.validate(p.data, schema())
    found = broken(p)
    assert set(found) == {"orders.shipped >= orders.ordered", "orders.ordered >= customers.signup_date"}
    assert {str(r["worst"][0]["key"]) for r in found.values()} == {"7", "9"} and all(r["violations"] == 1 for r in found.values())
    assert [r[0] for r in run(found["orders.shipped >= orders.ordered"]["sql"])] == [7]
    assert [r[0] for r in run(found["orders.ordered >= customers.signup_date"]["sql"])] == [9]
    c = column(p, "orders", "ordered")
    assert c["type"] in ("date", "timestamp") and any("stored as text" in w for w in c["warnings"])
    assert c["read_as_text_reason"] is None and "stored as text" in p.html() and "stored as text" in p.data_dictionary()


STYLES = {
    "2025-03-14": lambda d: d.strftime("%Y-%m-%d"),
    "2025-03-14 09:30:00": lambda d: d.strftime("%Y-%m-%d %H:%M:%S"),
    "2025-03-14T09:30": lambda d: d.strftime("%Y-%m-%dT%H:%M"),
    "2025-03-14T09:30:00.250": lambda d: d.strftime("%Y-%m-%dT%H:%M:%S.250"),
    "with and without a fraction": lambda d: d.strftime("%Y-%m-%d %H:%M:%S") + (".500000" if d.hour % 2 else ""),
    "2025-03-14T09:30:00Z": lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ"),
    "2025-03-14T09:30:00+02:00": lambda d: d.strftime("%Y-%m-%dT%H:%M:%S+02:00"),
    "2025-03-14T09:30+02:00": lambda d: d.strftime("%Y-%m-%dT%H:%M+02:00"),
    "14.03.2025": lambda d: d.strftime("%d.%m.%Y"),
    "14/03/2025 09:30": lambda d: d.strftime("%d/%m/%Y %H:%M"),
    "03/14/2025": lambda d: d.strftime("%m/%d/%Y"),
    "2025/03/14": lambda d: d.strftime("%Y/%m/%d"),
    "some with spaces around them": lambda d: d.strftime("%Y-%m-%d") + (" " if d.day % 3 == 0 else ""),
}


@pytest.mark.parametrize("style", STYLES)
def test_sqlite_text_columns(tmp_path, style):
    customers, orders = rows(STYLES[style])
    orders += [(61, 1, None, None)]
    path = sqlite_shop(tmp_path, customers, orders)
    con = sqlite3.connect(path)
    try:
        check_shop(profile(path), lambda sql: con.execute(sql).fetchall())
    finally:
        con.close()


@pytest.mark.parametrize("style", STYLES)
def test_duckdb_and_parquet_text_columns(tmp_path, style):
    customers, orders = rows(STYLES[style])
    path, folder = tmp_path / "shop.duckdb", tmp_path / "parquet"
    folder.mkdir()
    con = duckdb.connect(str(path))
    try:
        duck_tables(con, customers, orders)
        for t in ("customers", "orders"):
            con.execute(f"COPY {t} TO '{(folder / t).as_posix()}.parquet' (FORMAT PARQUET)")
        con.close()
        found = [profile(path), profile(folder)]
        con = duckdb.connect(str(path), read_only=True)
        for p in found:
            check_shop(p, lambda sql: con.execute(sql).fetchall())
    finally:
        con.close()


@pytest.mark.parametrize("kind", ["pandas", "polars", "arrow"])
def test_dataframe_text_columns(kind):
    module = pytest.importorskip({"arrow": "pyarrow"}.get(kind, kind))
    customers, orders = rows(STYLES["14.03.2025"])
    data = {"customers": dict(zip(["customer_id", "signup_date"], map(list, zip(*customers)))),
            "orders": dict(zip(ORDER_COLUMNS, map(list, zip(*orders))))}
    frames = {t: module.table(d) if kind == "arrow" else module.DataFrame(d) for t, d in data.items()}
    con = duckdb.connect()
    duck_tables(con, customers, orders)
    check_shop(profile(frames), lambda sql: con.execute(sql).fetchall())
    con.close()


HEADS = {"sqlite": "PRAGMA foreign_keys=OFF;\nBEGIN TRANSACTION;\n", "postgresql": "-- PostgreSQL database dump\nSET client_encoding = 'UTF8';\n",
         "mysql": "/*!40101 SET NAMES utf8mb4 */;\n", None: ""}


def dump(tmp_path, engine, style):
    customers, orders = rows(STYLES[style])
    text = HEADS[engine] + "CREATE TABLE customers (customer_id int PRIMARY KEY, signup_date varchar(30));\n" \
        "CREATE TABLE orders (order_id int PRIMARY KEY, customer_id int REFERENCES customers(customer_id), ordered varchar(30), " \
        "shipped varchar(30));\n"
    for t, items in (("customers", customers), ("orders", orders)):
        text += f"INSERT INTO {t} VALUES " + ", ".join(str(r) for r in items) + ";\n"
    (tmp_path / "shop.sql").write_text(text, encoding="utf-8")
    return tmp_path / "shop.sql"


def test_sql_dump_of_sqlite_gets_sqlite_sql(tmp_path):
    for style in ("2025-03-14T09:30", "14.03.2025"):
        path = dump(tmp_path, "sqlite", style)
        con = sqlite3.connect(":memory:")
        con.executescript(path.read_text(encoding="utf-8").replace("BEGIN TRANSACTION;", ""))
        check_shop(profile(path), lambda sql: con.execute(sql).fetchall())
        con.close()


def test_sql_dumps_speak_the_language_of_what_wrote_them(tmp_path):
    def sql(engine, style):
        return broken(profile(dump(tmp_path, engine, style)))["orders.shipped >= orders.ordered"]["sql"]

    assert "WHERE STR_TO_DATE(c.shipped, '%d.%m.%Y') < STR_TO_DATE(c.ordered, '%d.%m.%Y')" in sql("mysql", "14.03.2025")
    assert "WHERE TO_DATE(c.shipped, 'DD.MM.YYYY') < TO_DATE(c.ordered, 'DD.MM.YYYY')" in sql("postgresql", "14.03.2025")
    assert "WHERE CAST(c.shipped AS DATE) < CAST(c.ordered AS DATE)" in sql(None, "2025-03-14")
    assert sql(None, "14.03.2025") is None  # no way to write it that every database understands: no SQL rather than wrong SQL


def test_blank_and_missing_words_are_empty(tmp_path):
    customers, orders = rows()
    orders = [(i, c, o, "" if i == 20 else "N/A" if i == 21 else s) for i, c, o, s in orders]
    path = sqlite_shop(tmp_path, customers, orders)
    con = sqlite3.connect(path)
    p = profile(path, checks=[{"never_empty": "orders.shipped"}])
    check_shop(p, lambda sql: con.execute(sql).fetchall())
    c = column(p, "orders", "shipped")
    assert c["nulls"] == 2 and "2 values are words for empty (N/A, NULL, -); read as empty" in c["warnings"]
    [r] = p.data["checks"]
    assert r["exceptions"] == 2 and [x[0] for x in con.execute(r["sql"]).fetchall()] == [20, 21]
    con.close()


def test_what_stays_text(tmp_path):
    path = tmp_path / "t.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t (t_id INTEGER PRIMARY KEY, batch_no TEXT, compact TEXT, some_bad TEXT, unknown_day TEXT, "
                "ambiguous TEXT, both_ways TEXT, half TEXT, real_day TEXT)")
    for i in range(1, 101):
        iso = f"2025-{i % 12 + 1:02d}-{i % 28 + 1:02d}"
        con.execute("INSERT INTO t VALUES (?,?,?,?,?,?,?,?,?)", (
            i, iso, iso.replace("-", ""), "2025-02-30" if i in (5, 50) else iso, "unknown" if i == 1 else iso,
            f"{i % 12 + 1:02d}/{i % 11 + 1:02d}/2025", f"{i % 28 + 1:02d}/{(i % 28 + 1) % 12 + 1:02d}/2025" if i % 2 else f"02/{i % 28 + 1:02d}/2025",
            iso if i % 2 else "soon", iso))
    con.commit()
    con.close()
    p = profile(path)
    got = {c["name"]: c for c in p.data["tables"][0]["columns"]}
    assert {n for n, c in got.items() if c["type"] == "date"} == {"real_day"}
    assert "98 of 100 values are dates and 2 values are not, so it was kept as text and left out of the date checks" in got["some_bad"]["warnings"]
    assert "99 of 100 values are dates and 1 value is not, so it was kept as text and left out of the date checks" in got["unknown_day"]["warnings"]
    assert any("whether the day or the month comes first" in w for w in got["ambiguous"]["warnings"])
    assert any("some values put the day first" in w for w in got["both_ways"]["warnings"])
    assert not any("date" in w for w in got["half"]["warnings"] + got["compact"]["warnings"] + got["batch_no"]["warnings"])
    assert not p.data["date_checks"] and not [f for f in p.data["findings"] if f["severity"] == "problem"]


def test_a_day_that_does_not_exist_is_not_dropped_from_csv(folder):
    """31/02/2025 has the layout of a date. It used to be read as empty without a word."""
    write_csv(folder, "t", ["t_id", "paid"], [[str(i), "31/02/2025" if i == 4 else f"{i % 28 + 1:02d}/03/2025"] for i in range(1, 41)])
    c = column(profile(folder), "t", "paid")
    assert c["type"] == "text" and c["nulls"] == 0
    assert c["warnings"] == ["39 of 40 values are dates and 1 value is not, so it was kept as text and left out of the date checks"]


def test_a_declared_link_still_compares_the_text(tmp_path):
    path = tmp_path / "t.sqlite"
    con = sqlite3.connect(path)
    con.executescript("CREATE TABLE days (day TEXT PRIMARY KEY, note TEXT);"
                      "CREATE TABLE sales (sale_id INTEGER PRIMARY KEY, day TEXT REFERENCES days(day));")
    con.executemany("INSERT INTO days VALUES (?, ?)", [(f"{i:02d}.03.2025", f"n{i}") for i in range(1, 31)] + [("closed", "x")])
    con.executemany("INSERT INTO sales VALUES (?, ?)", [(i, f"{i % 30 + 1:02d}.03.2025" if i != 5 else "5.03.2025") for i in range(1, 101)])
    con.commit()
    p = profile(path)
    [link] = p.accepted_links
    assert link["health"]["orphans"]["rows"] == 1  # 5.03.2025 is not the text 05.03.2025
    assert [r[0] for r in con.execute(link["health"]["orphans"]["sql"]).fetchall()] == [5]
    con.close()


def test_a_declared_link_with_a_value_that_is_no_date(tmp_path):
    """One side is read as dates and the other stays text; at the source both are text, and the SQL compares them as they are."""
    path = tmp_path / "t.sqlite"
    con = sqlite3.connect(path)
    con.executescript("CREATE TABLE days (day TEXT PRIMARY KEY);"
                      "CREATE TABLE sales (sale_id INTEGER PRIMARY KEY, day TEXT REFERENCES days(day));")
    con.executemany("INSERT INTO days VALUES (?)", [(f"2025-03-{i:02d}",) for i in range(1, 29)] + [("closed",)])
    con.executemany("INSERT INTO sales VALUES (?, ?)", [(i, f"2025-03-{i:02d}" if i != 9 else "2025-04-09") for i in range(1, 29)])
    con.commit()
    p = profile(path)
    assert (column(p, "sales", "day")["type"], column(p, "days", "day")["type"]) == ("date", "text")
    [link] = p.accepted_links
    assert link["health"]["orphans"]["rows"] == 1 and "WHERE p.day = c.day)" in link["health"]["orphans"]["sql"]
    assert [r[0] for r in con.execute(link["health"]["orphans"]["sql"]).fetchall()] == [9]
    con.close()


def test_your_own_conditions_see_the_text(tmp_path):
    """Conditions and checks were written for the text in the database: they give what the same SQL gives there."""
    customers, orders = rows(STYLES["14.03.2025"])
    path = sqlite_shop(tmp_path, customers, orders)
    con = sqlite3.connect(path)
    where = "ordered LIKE '%.05.2025' AND length(ordered) = 10"
    p = profile(path, checks=[
        {"matches": "orders.ordered", "pattern": r"[0-3][0-9]\.[01][0-9]\.2025"},
        {"length": "orders.shipped", "min": 10, "max": 10},
        {"condition": "orders", "sql": "ordered <> '01.05.2025'", "name": "plain"},
        {"between": "orders.ordered", "min": "2025-03-01", "where": where, "name": "in may"},
        {"between": "orders.ordered", "min": "2025-03-01"},
        {"compare": "orders.shipped >= orders.ordered"},
        {"newest": "orders.ordered", "max_age_days": 100000},
        {"unique": "customers.signup_date"},
        {"one_of": "customers.signup_date", "values": [c[1] for c in customers[1:]]}])
    got = {r["id"]: r for r in p.data["checks"]}
    assert got["in may"]["rows_checked"] == con.execute(f"SELECT count(*) FROM orders WHERE {where}").fetchone()[0] > 5
    assert got["plain"]["exceptions"] == con.execute("SELECT count(*) FROM orders WHERE ordered = '01.05.2025'").fetchone()[0]
    broken_rows = {r["id"].split(" ")[0] + " " + r["kind"]: [x[0] for x in con.execute(r["sql"]).fetchall()] for r in p.data["checks"] if r["exceptions"]}
    assert broken_rows == {"plain condition": [1], "orders.ordered between": [9], "orders.shipped compare": [7],
                           "customers.signup_date one_of": [1]}
    assert con.execute(got["the newest orders.ordered is at most 100000 days old"]["sql"]).fetchone()[0] == "2025-06-29"
    con.close()


def test_dates_written_in_two_ways_stay_text_when_your_condition_uses_them(tmp_path):
    customers, orders = rows(STYLES["with and without a fraction"])
    path = sqlite_shop(tmp_path, customers, orders)
    p = profile(path, where={"orders": "ordered >= '2025'"})
    c = column(p, "orders", "ordered")
    assert c["type"] == "text" and any("your own conditions use it" in w for w in c["warnings"])
    assert column(p, "orders", "shipped")["type"] == "timestamp"


def test_a_sampled_parquet_file(tmp_path):
    con = duckdb.connect()
    duck_tables(con, *rows(STYLES["14.03.2025"], n=400))
    for t in ("customers", "orders"):
        con.execute(f"COPY {t} TO '{(tmp_path / t).as_posix()}.parquet' (FORMAT PARQUET)")
    p = profile(tmp_path, sample=100)
    assert column(p, "orders", "ordered")["type"] == "date"
    check_shop(p, lambda sql: con.execute(sql).fetchall())
    con.close()


def test_text_that_only_starts_empty(tmp_path):
    """The first rows are looked at first; when they are all empty, that says nothing about the others."""
    con = duckdb.connect()
    con.execute(f"COPY (SELECT i AS event_id, CASE WHEN i > 3000 THEN strftime(DATE '2020-01-01' + CAST(i % 900 AS INTEGER), '%d/%m/%Y') END AS "
                f"happened FROM range(1, 5001) r(i)) TO '{(tmp_path / 'events.parquet').as_posix()}' (FORMAT PARQUET)")
    con.close()
    db = load(tmp_path / "events.parquet")
    c = db.tables[0].column("happened")
    assert (c.kind, c.text_date.layouts, c.text_date.order) == ("date", ("99/99/9999",), "day")
    db.close()


# ------------------------------------------------------------------ the SQL for each database

def two(order, layouts, empties=(), kind="date"):
    how = TextDate(order, tuple(layouts), tuple(empties))
    return [Column(n, i, kind, kind.upper(), text_date=how) for i, n in enumerate(("a", "b"))]


@pytest.mark.parametrize("engine, order, layouts, kind, expected", [
    ("postgresql", "iso", ["9999-99-99"], "date", "CAST(a AS DATE)"),
    ("postgresql", "iso", ["9999-99-99 99:99"], "timestamp", "CAST(a AS TIMESTAMP)"),
    ("postgresql", "month", ["99/99/9999"], "date", "TO_DATE(a, 'MM/DD/YYYY')"),
    ("postgresql", "day", ["99.99.9999 99:99"], "timestamp", "CAST(TO_TIMESTAMP(a, 'DD.MM.YYYY HH24:MI:SS') AS TIMESTAMP)"),
    ("mysql", "iso", ["9999-99-99T99:99:99"], "timestamp", "CAST(a AS DATETIME(6))"),
    ("mysql", "day", ["99.99.9999 99:99:99"], "timestamp", "STR_TO_DATE(a, '%d.%m.%Y %H:%i:%s')"),
    ("sqlserver", "iso", ["9999-99-99"], "date", "TRY_CAST(a AS DATE)"),
    ("sqlserver", "day", ["99.99.9999"], "date", "TRY_CONVERT(DATE, a, 104)"),
    ("sqlserver", "iso", ["9999-99-99T99:99:99"], "timestamp", "TRY_CAST(a AS DATETIME2)"),
    ("sqlserver", "iso", ["9999-99-99T99:99"], "timestamp", "TRY_CAST(REPLACE(a, 'T', ' ') AS DATETIME2)"),
    ("sqlserver", "zoned", ["9999-99-99T99:99+9999"], "timestamp", None),
    ("oracle", "iso", ["9999-99-99T99:99:99"], "timestamp", "TO_TIMESTAMP(a, 'YYYY-MM-DD\"T\"HH24:MI:SS')"),
    ("oracle", "year", ["9999/99/99"], "date", "TO_DATE(a, 'YYYY/MM/DD')"),
    ("sqlite", "day", ["9.9.9999", "99.9.9999"], "date", None),  # SQLite cannot take such a text apart
    ("mysql", "zoned", ["9999-99-99T99:99:99Z"], "timestamp", None),
    ("sqlserver", "month", ["99.99.9999"], "date", None),
])
def test_conversions(engine, order, layouts, kind, expected):
    with dialect(engine):
        a, b = two(order, layouts, kind=kind)
        a.name, b.name = ("a", "b") if engine != "oracle" else ("A", "B")
        both = sql_dates(a, b)
    assert both == (expected and (expected.replace("(a", "(A") if engine == "oracle" else expected,
                                  (expected.replace("(a", "(B") if engine == "oracle" else expected.replace("(a", "(b").replace(" a,", " b,"))))


def test_conversions_leave_out_what_was_read_as_empty():
    with dialect("mysql"):  # CAST(NULLIF(...) AS DATE) is always NULL in MySQL 8.4
        a, _ = two("iso", ["9999-99-99"], [""])
        assert sql_dates(a, a)[0] == "CAST(CASE WHEN TRIM(a) <> '' THEN TRIM(a) END AS DATE)"
    with dialect("sqlserver"):  # there, '' becomes 1900-01-01
        a, _ = two("iso", ["9999-99-99"], [""])
        assert sql_dates(a, a)[0] == "TRY_CAST(NULLIF(TRIM(a), '') AS DATE)" and sql_filled(a) == "(a IS NOT NULL AND TRIM(a) <> '')"
    with dialect("postgresql"):
        a, _ = two("iso", ["9999-99-99"], ["", "n/a"])
        assert sql_dates(a, a)[0] == "CASE WHEN LOWER(TRIM(a)) IN ('', 'n/a') THEN NULL ELSE CAST(a AS DATE) END"
        assert sql_filled(a) == "(a IS NOT NULL AND LOWER(TRIM(a)) NOT IN ('', 'n/a'))"


@pytest.mark.parametrize("form,kind", [("%Y-%m-%d %H:%M:%S", "timestamp"), ("%d.%m.%Y", "date")])
def test_large_columns_of_text_dates_are_read_in_one_pass(tmp_path, monkeypatch, form, kind):
    """Every text column is read once, together with the others, and never with the long list of counts that CSV columns need."""
    path = tmp_path / "events.parquet"
    duckdb.execute(f"COPY (SELECT i AS id, strftime(TIMESTAMP '2025-01-01' + i * INTERVAL 1 MINUTE, '{form}') AS made, "
                   f"strftime(TIMESTAMP '2025-02-01' + i * INTERVAL 1 MINUTE, '{form}') AS sent FROM range(20000) r(i)) "
                   f"TO '{path.as_posix()}' (FORMAT parquet)")
    asked = []

    class Watched:
        def __init__(self, con):
            self.con = con

        def execute(self, sql, *args):
            asked.append(sql)
            return self.con.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self.con, name)

    def never(*args, **kwargs):
        raise AssertionError("the counts for CSV columns were asked")

    real = messy.read_text_dates
    monkeypatch.setattr(messy, "counts_sql", never)
    for module in list(sys.modules.values()):
        if getattr(module, "read_text_dates", None) is real:
            monkeypatch.setattr(module, "read_text_dates", lambda con, *a, **k: real(Watched(con), *a, **k))
    p = profile(path, config=False)
    assert [column(p, "events", c)["type"] for c in ("made", "sent")] == [kind, kind]
    assert all("stored as text" in " ".join(column(p, "events", c)["warnings"]) for c in ("made", "sent"))
    assert 1 <= len(asked) <= 3 and not any("regexp_replace" in q for q in asked)


ZONES = ["UTC", "Asia/Kolkata", "America/New_York"]


@pytest.fixture
def computer(monkeypatch):
    """computer(zone): DuckDB as it starts on a computer in that time zone."""
    connect = duckdb.connect

    def at(zone):
        def there(*args, **kwargs):
            con = connect(*args, **kwargs)
            con.execute(f"SET TimeZone = '{zone}'")
            return con

        monkeypatch.setattr(duckdb, "connect", there)
        return there()

    return at


def zoned(path, text):
    """Orders at any hour in UTC, as real times with a time zone, or as texts of which some have a zone. Order 7 is shipped too
    early, order 9 is delivered on a day before it."""
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    at = "TIMESTAMP '2025-03-01 20:00:00' + i * INTERVAL 5 HOUR"
    real = f"({at}) AT TIME ZONE 'UTC'"
    mixed = (f"CASE i % 3 WHEN 0 THEN strftime({at}, '%Y-%m-%dT%H:%M:%SZ') WHEN 1 THEN strftime({at}, '%Y-%m-%dT%H:%M:%S') "
             f"ELSE strftime({at}, '%Y-%m-%d %H:%M+00:00') END")
    ordered = mixed if text else real
    con.execute(f"CREATE TABLE orders AS SELECT i AS order_id, {ordered} AS ordered_at, "
                f"{at} + INTERVAL 1 HOUR - CASE i WHEN 7 THEN INTERVAL 12 DAY ELSE INTERVAL 0 DAY END AS shipped_at FROM range(1, 201) r(i)")
    con.execute(f"CREATE TABLE deliveries AS SELECT i AS delivery_id, {ordered} AS ordered_at, "
                f"CAST({at} AS DATE) - CASE i WHEN 9 THEN 12 ELSE 0 END AS delivered_on FROM range(1, 201) r(i)")
    con.execute(f"ATTACH '{path.as_posix()}' AS d; CREATE TABLE d.orders AS FROM orders; CREATE TABLE d.deliveries AS FROM deliveries; DETACH d")
    con.close()
    return path


@pytest.mark.parametrize("text", [True, False])
def test_the_time_zone_of_the_computer_changes_nothing(tmp_path, computer, text):
    """The same report everywhere, and its SQL lists the same rows in a session of any time zone."""
    path = zoned(tmp_path / "z.duckdb", text)
    checks = [{"compare": "orders.shipped_at >= orders.ordered_at"}, {"compare": "deliveries.delivered_on >= deliveries.ordered_at"}]
    (tmp_path / "c.yml").write_text(json.dumps({"checks": checks}), encoding="utf-8")
    reports = []
    for zone in ZONES:
        computer(zone).close()
        p = profile(path, config=tmp_path / "c.yml", generated_at="2025-12-24T00:00:00+00:00")
        found = {(r["id"], r["violations"]): r["sql"] for r in p.data["date_checks"]}
        assert set(found) == {("orders.shipped_at >= orders.ordered_at", 1), ("deliveries.delivered_on >= deliveries.ordered_at", 1)}
        own = [c for c in p.data["checks"] if c["exceptions"] == 1]
        assert len(own) == 2
        con = duckdb.connect(str(path), read_only=True)
        for sql in [*found.values(), *(c["sql"] for c in own)]:
            assert [r[0] for r in con.execute(sql).fetchall()] == [9 if "deliveries" in sql else 7], (zone, sql)
        con.close()
        statistics = explore(path, config=False, generated_at="2025-12-24T00:00:00+00:00").data
        reports.append(json.dumps([p.data, statistics], default=str, sort_keys=True))
    assert reports[0] == reports[1] == reports[2]


def test_times_without_a_zone_are_utc_next_to_times_with_one(folder, computer):
    write_csv(folder, "events", ["event_id", "happened"], [[i, f"2025-03-01T{i % 24:02d}:00:00{'Z' if i % 2 else ''}"] for i in range(1, 60)])
    for zone in ZONES:
        computer(zone).close()
        c = column(profile(folder), "events", "happened")
        assert (c["min"], c["max"]) == ("2025-03-01T00:00:00", "2025-03-01T23:00:00"), zone
