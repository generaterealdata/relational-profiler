"""PostgreSQL, MySQL and MariaDB, against real servers.

Admin URLs come from RP_TEST_POSTGRES_URL, RP_TEST_MYSQL_URL and RP_TEST_MARIADB_URL (set in GitHub Actions, where
the servers are service containers) or from dbservers/test-urls.json (written by scripts/test_servers.py for the
portable servers on this PC). A server that is not configured is skipped, and the skip says why.

Every test database is new, and the profiler reads it as a reader that may only SELECT: no CREATE, no TEMP, no
writes. A run that tried to write anything on the server would fail.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
import secrets
import socket
import sys
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import jsonschema
import pytest

from relational_profiler import explore, profile, write_docs
from relational_profiler.cli import main
from relational_profiler.dbsource import DbOptions, open_server, parse_url, redact
from relational_profiler.loader import InputError
from relational_profiler.sqltext import RESERVED, RESERVED_MORE

from conftest import listed, saved, table_statements
from test_compare_data import check_moved, moved_tables
from test_odd_sources import (check_named, check_text_numbers, gap_checks, gap_table, known_words, named_checks, named_table, refused, text_number_checks,
                              text_numbers)
from test_odd_values import check_open_prices, column, open_checks, open_price_tables
from test_parts import PART_READ, archive_shop
from test_result import schema
from test_rows_out import few_rows, with_files
from test_sql_rows import COUNTED, check_counts, mixed_date_tables
from test_text_numbers import bad_number_tables, check_bad_number

ROOT = Path(__file__).resolve().parents[1]
ENV = {"postgresql": "RP_TEST_POSTGRES_URL", "mysql": "RP_TEST_MYSQL_URL", "mariadb": "RP_TEST_MARIADB_URL",
       "sqlserver": "RP_TEST_SQLSERVER_URL", "oracle": "RP_TEST_ORACLE_URL"}
# A password made of characters that need care in a URL; it must never be shown anywhere.
PASSWORD = "Rp:t3st/p@ss%w0rd!" + secrets.token_hex(3)


def no_server(message: str):
    """Skip, unless RP_TEST_REQUIRE_SERVERS is set (as in CI): then a missing server is a failure."""
    if os.environ.get("RP_TEST_REQUIRE_SERVERS"):
        pytest.fail(message)
    pytest.skip(message)


def listening(url: str) -> bool:
    u = parse_url(url)
    try:
        socket.create_connection((u.host, u.port), timeout=2).close()
        return True
    except OSError:
        return False


def admin_url(engine: str) -> str | None:
    """The admin URL of a test server; None when there is none. A server that is known but switched off is skipped."""
    url = os.environ.get(ENV[engine])
    f = ROOT / "dbservers" / "test-urls.json"
    if not url and f.exists():
        url = json.loads(f.read_text("utf-8")).get(engine)
    if url and not listening(url):
        no_server(f"the {engine} test server is not running")
    return url


def _reader_url(admin: str, scheme: str, user: str, db: str) -> str:
    u = parse_url(admin)
    return f"{scheme}://{user}:{quote(PASSWORD, safe='')}@{u.host}:{u.port}/{db}"


# ---------------------------------------------------------------- PostgreSQL fixture

PG_SETUP = """
CREATE SCHEMA shop; CREATE SCHEMA archive;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE TABLE shop.customers (customer_id integer PRIMARY KEY, name text NOT NULL, zip varchar(10), vip boolean,
                             ref uuid, photo bytea);
CREATE TABLE shop.products (sku varchar(10) PRIMARY KEY, name text);
CREATE TABLE shop.orders (order_id integer PRIMARY KEY, customer_id integer, status text, total numeric(10,2),
                          created_at timestamptz, meta jsonb);
CREATE TABLE shop.order_items (item_id integer PRIMARY KEY, order_id integer, sku varchar(10),
                               line_total numeric(10,2), qty integer DEFAULT 1);
CREATE TABLE shop.order_tags (order_id integer, tag text, PRIMARY KEY (order_id, tag));
CREATE VIEW shop.big_orders AS SELECT * FROM shop.orders WHERE total > 100;
CREATE TABLE archive.old_orders (order_id integer PRIMARY KEY, customer_id integer);
INSERT INTO shop.customers SELECT i, 'Customer ' || i, lpad((i * 37)::text, 5, '0'), i % 3 = 0,
       md5(i::text)::uuid, decode('00ff', 'hex') FROM generate_series(1, 30) i;
INSERT INTO shop.products SELECT lpad((100 + i)::text, 6, '0'), 'P' || i FROM generate_series(1, 10) i;
INSERT INTO shop.orders SELECT i, CASE WHEN i = 5 THEN 77 ELSE i % 30 + 1 END,
       CASE WHEN i % 10 = 0 THEN 'cancelled' ELSE 'paid' END, 12.50, '2026-01-01 10:00:00+00', '{"a": 1}'
       FROM generate_series(1, 60) i;
INSERT INTO shop.order_items SELECT i, CASE WHEN i = 7 THEN 999 ELSE i % 60 + 1 END,
       lpad((100 + i % 10 + 1)::text, 6, '0'), 6.25, 1 FROM generate_series(1, 120) i;
INSERT INTO shop.order_tags SELECT i, 'tag' || (i % 3) FROM generate_series(1, 20) i;
INSERT INTO archive.old_orders SELECT i, i % 30 + 1 FROM generate_series(1, 5) i;
ALTER TABLE shop.orders ADD CONSTRAINT orders_customer_fk FOREIGN KEY (customer_id)
      REFERENCES shop.customers (customer_id) NOT VALID;
COMMENT ON TABLE shop.customers IS 'Everyone who bought something';
COMMENT ON COLUMN shop.customers.zip IS 'Postal code';
ANALYZE;
"""


@pytest.fixture(scope="module")
def pg():
    admin = admin_url("postgresql")
    if not admin:
        no_server("no PostgreSQL test server: run `python scripts/test_servers.py start` or set RP_TEST_POSTGRES_URL")
    import psycopg

    tag = secrets.token_hex(4)
    db, user = f"rp_test_{tag}", f"rp_reader_{tag}"
    with psycopg.connect(admin, autocommit=True) as con:
        con.execute(f"CREATE ROLE {user} LOGIN PASSWORD %s".replace("%s", "'" + PASSWORD.replace("'", "''") + "'"))
        con.execute(f"CREATE DATABASE {db}")
    admin_db = admin.rsplit("/", 1)[0] + f"/{db}"
    with psycopg.connect(admin_db, autocommit=True) as con:
        con.execute(PG_SETUP)
        con.execute(f"REVOKE ALL ON DATABASE {db} FROM PUBLIC")
        con.execute(f"GRANT CONNECT ON DATABASE {db} TO {user}")  # no TEMP: temporary tables are not allowed
        con.execute(f"GRANT USAGE ON SCHEMA shop, archive TO {user}")
        con.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA shop, archive TO {user}")
    yield {"url": _reader_url(admin, "postgresql", user, db), "admin": admin_db, "db": db}
    with psycopg.connect(admin, autocommit=True) as con:
        con.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        con.execute(f"DROP ROLE IF EXISTS {user}")


# ---------------------------------------------------------------- MySQL / MariaDB fixture

def _my_setup(cur, db: str, archive: str) -> None:
    cur.execute(f"CREATE DATABASE {db}")
    cur.execute(f"CREATE DATABASE {archive}")
    cur.execute(f"USE {db}")
    cur.execute("SET FOREIGN_KEY_CHECKS = 0")
    cur.execute("CREATE TABLE customers (customer_id INT PRIMARY KEY, name VARCHAR(50) NOT NULL, "
                "zip VARCHAR(10) COMMENT 'Postal code', vip BOOLEAN, photo VARBINARY(10)) COMMENT='Everyone who bought something'")
    cur.execute("CREATE TABLE products (sku VARCHAR(10) PRIMARY KEY, name VARCHAR(50))")
    cur.execute("CREATE TABLE orders (order_id INT PRIMARY KEY, customer_id INT, status VARCHAR(20), "
                "total DECIMAL(10,2), created_at DATETIME, meta JSON, "
                "CONSTRAINT orders_customer_fk FOREIGN KEY (customer_id) REFERENCES customers (customer_id))")
    cur.execute("CREATE TABLE order_items (item_id INT PRIMARY KEY, order_id INT, sku VARCHAR(10), "
                "line_total DECIMAL(10,2), qty INT DEFAULT 1)")
    cur.execute("CREATE TABLE order_tags (order_id INT, tag VARCHAR(10), PRIMARY KEY (order_id, tag))")
    cur.execute("CREATE VIEW big_orders AS SELECT * FROM orders WHERE total > 100")
    cur.executemany("INSERT INTO customers VALUES (%s, %s, %s, %s, %s)",
                    [(i, f"Customer {i}", f"{i * 37:05d}", i % 3 == 0, b"\x00\xff") for i in range(1, 31)])
    cur.executemany("INSERT INTO products VALUES (%s, %s)", [(f"{100 + i:06d}", f"P{i}") for i in range(1, 11)])
    cur.executemany("INSERT INTO orders VALUES (%s, %s, %s, %s, %s, %s)",
                    [(i, 77 if i == 5 else i % 30 + 1, "cancelled" if i % 10 == 0 else "paid", "12.50",
                      "2026-01-01 10:00:00", '{"a": 1}') for i in range(1, 61)])
    cur.executemany("INSERT INTO order_items VALUES (%s, %s, %s, %s, %s)",
                    [(i, 999 if i == 7 else i % 60 + 1, f"{100 + i % 10 + 1:06d}", "6.25", 1) for i in range(1, 121)])
    cur.executemany("INSERT INTO order_tags VALUES (%s, %s)", [(i, f"tag{i % 3}") for i in range(1, 21)])
    cur.execute(f"CREATE TABLE {archive}.old_orders (order_id INT PRIMARY KEY, customer_id INT)")
    cur.executemany(f"INSERT INTO {archive}.old_orders VALUES (%s, %s)", [(i, i % 30 + 1) for i in range(1, 6)])
    cur.execute("SET FOREIGN_KEY_CHECKS = 1")
    cur.execute(f"ANALYZE TABLE {db}.customers, {db}.products, {db}.orders, {db}.order_items, {db}.order_tags")
    cur.fetchall()


def _my_fixture(engine: str):
    admin = admin_url(engine)
    if not admin:
        no_server(f"no {engine} test server: run `python scripts/test_servers.py start` or set {ENV[engine]}")
    import pymysql

    u = parse_url(admin)
    tag = secrets.token_hex(4)
    db, archive, user = f"rp_test_{tag}", f"rp_archive_{tag}", f"rp_reader_{tag}"
    con = pymysql.connect(host=u.host, port=u.port, user=u.user, password=u.password or "", autocommit=True)
    with con.cursor() as cur:
        _my_setup(cur, db, archive)
        cur.execute(f"CREATE USER '{user}'@'%%' IDENTIFIED BY %s", (PASSWORD,))  # %% : a literal % in PyMySQL
        cur.execute(f"GRANT SELECT ON {db}.* TO '{user}'@'%'")
        cur.execute(f"GRANT SELECT ON {archive}.* TO '{user}'@'%'")
    return con, {"url": _reader_url(admin, "mysql", user, db), "db": db, "archive": archive, "user": user}


@pytest.fixture(scope="module", params=["mysql", "mariadb"])
def my(request):
    con, info = _my_fixture(request.param)
    info["engine"] = request.param
    yield info
    with con.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS {info['db']}")
        cur.execute(f"DROP DATABASE IF EXISTS {info['archive']}")
        cur.execute(f"DROP USER IF EXISTS '{info['user']}'@'%'")
    con.close()


PG_TYPES = {int: "INTEGER", float: "NUMERIC(14, 4)", str: "VARCHAR(200)", dt.date: "DATE"}
MY_TYPES = {int: "INT", float: "DECIMAL(14, 4)", str: "VARCHAR(200)", dt.date: "DATE"}


@contextmanager
def pg_schema(pg, name: str, statements=()):
    """A new schema with these tables, which the reader may read; gives the function that runs SQL as their owner. Days come back as texts: psycopg has
    none for infinity and 44 BC."""
    import psycopg
    from psycopg.types.string import TextLoader

    with psycopg.connect(pg["admin"], autocommit=True) as con:
        user = parse_url(pg["url"]).user
        for t in ("date", "timestamp", "timestamptz"):
            con.adapters.register_loader(t, TextLoader)

        def run(sql):
            cur = con.execute(sql)
            return cur.fetchall() if cur.description else []

        run(f"CREATE SCHEMA {name}")
        try:
            for s in (f"SET search_path TO {name}", "SET TIME ZONE 'UTC'", f"GRANT USAGE ON SCHEMA {name} TO {user}",
                      f"ALTER DEFAULT PRIVILEGES IN SCHEMA {name} GRANT SELECT ON TABLES TO {user}", *statements):
                run(s)
            yield run
        finally:
            run(f"DROP SCHEMA {name} CASCADE")


@contextmanager
def my_database(my, name: str, statements=()):
    """The same in a database of its own: its name, and the function that runs SQL. The rows are one transaction: a commit for each statement takes
    minutes on a slow disk."""
    import pymysql

    u, db = parse_url(admin_url(my["engine"])), my["db"].replace("rp_test", f"rp_{name}")
    con = pymysql.connect(host=u.host, port=u.port, user=u.user, password=u.password or "", autocommit=True, charset="utf8mb4")

    def run(sql):
        with con.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()

    try:
        for s in (f"CREATE DATABASE {db} CHARACTER SET utf8mb4", f"USE {db}", f"GRANT SELECT ON {db}.* TO '{my['user']}'@'%'",
                  *(s for s in statements if s.startswith("CREATE")), "START TRANSACTION", *(s for s in statements if not s.startswith("CREATE")), "COMMIT"):
            run(s)
        yield db, run
    finally:
        run(f"DROP DATABASE IF EXISTS {db}")
        con.close()


# ---------------------------------------------------------------- what every engine must do

def _check_shop(p, expect_server: str):
    """The shop that every engine's fixture builds: one broken declared link, one broken link found in the data."""
    d = p.data
    jsonschema.validate(d, schema())
    assert d["source"]["server"].startswith(expect_server)
    assert {t["name"] for t in d["tables"]} == {"customers", "products", "orders", "order_items", "order_tags"}
    assert any(s["file"].endswith("big_orders") and "a view" in s["reason"] for s in d["skipped"])
    links = {l["id"]: l for l in d["links"]}
    declared = links["orders.customer_id -> customers.customer_id"]
    assert declared["status"] == "declared" and declared["health"]["orphans"]["rows"] == 1
    found = links["order_items.order_id -> orders.order_id"]
    assert found["status"] == "inferred" and found["health"]["orphans"]["rows"] == 1
    assert links["order_items.sku -> products.sku"]["status"] == "inferred"
    dvf = d["declared_vs_found"]
    assert dvf["declared"] == ["orders.customer_id -> customers.customer_id"]
    assert dvf["declared_broken"] == [{"link": "orders.customer_id -> customers.customer_id", "orphan_rows": 1}]
    assert {x["link"] for x in dvf["found_only_in_data"]} >= {"order_items.order_id -> orders.order_id",
                                                              "order_items.sku -> products.sku"}
    tables = {t["name"]: t for t in d["tables"]}
    assert tables["order_tags"]["declared_primary_key"] == ["order_id", "tag"]
    cols = {c["name"]: c for c in tables["customers"]["columns"]}
    assert cols["zip"]["storage"] == "VARCHAR" and str(cols["zip"]["min"]).startswith("0")
    assert tables["orders"]["estimated_rows"] is not None
    page = p.html()
    assert "Declared vs found in the data" in page
    return d


def check_documentation_and_charts(url: str, tmp_path: Path, schema=None) -> None:
    """docs and explore on a server: what it declares is shown, and no value and no password is."""
    docs = write_docs(url, tmp_path / "docs", schema=schema)
    tables = {t["name"]: t for t in docs.data["tables"]}
    customers = {c["name"]: c for c in tables["customers"]["columns"]}
    assert tables["customers"]["comment"] == "Everyone who bought something" and customers["zip"]["comment"] == "Postal code"
    assert customers["name"]["nullable"] is False and customers["zip"]["nullable"] is True
    assert customers["zip"]["default"] is None and customers["name"]["comment"] is None and tables["orders"]["comment"] is None
    assert {c["name"]: c["default"] for c in tables["order_items"]["columns"]}["qty"] == "1"
    pages = {f.name: f.read_text(encoding="utf-8") for f in docs.files}
    assert "Everyone who bought something" in pages["index.html"] and "Postal code" in pages["customers.html"]
    assert "declared by the source" in pages["orders.html"] and "found in the data" in pages["order_items.html"]
    write_docs(url, tmp_path / "docs", schema=schema)
    assert pages == {f.name: f.read_text(encoding="utf-8") for f in docs.files}
    charts = explore(url, schema=schema)
    assert any(x["child"] == "order_items" for x in charts.data["across"]["children"])
    for text in (*pages.values(), docs.descriptions.path.read_text(encoding="utf-8"), charts.html(), repr(docs), docs._repr_html_()):
        assert PASSWORD not in text and quote(PASSWORD, safe="") not in text and "Customer 7" not in text


def test_postgres_documentation_and_charts(pg, tmp_path):
    check_documentation_and_charts(pg["url"], tmp_path, "shop")


def test_mysql_documentation_and_charts(my, tmp_path):
    check_documentation_and_charts(my["url"], tmp_path)


def test_postgres_profile(pg):
    p = profile(pg["url"], schema="shop")
    d = _check_shop(p, "PostgreSQL")
    assert d["source"]["name"] == pg["db"]
    cols = {c["name"]: c for t in d["tables"] if t["name"] == "customers" for c in t["columns"]}
    assert cols["vip"]["type"] == "boolean" and cols["ref"]["storage"] == "VARCHAR"


def test_mysql_profile(my):
    p = profile(my["url"])
    _check_shop(p, "MariaDB" if my["engine"] == "mariadb" else "MySQL")


def test_postgres_default_schemas_and_schema_option(pg):
    d = profile(pg["url"]).data
    names = {t["name"] for t in d["tables"]}
    assert "shop.orders" in names and "archive.old_orders" in names  # more than one schema: schema.table
    assert not [n for n in names if n.startswith(("pg_catalog", "information_schema"))]
    d = profile(pg["url"], schema="archive").data
    assert [t["name"] for t in d["tables"]] == ["old_orders"]
    with pytest.raises(InputError, match="no tables in nope"):
        profile(pg["url"], schema="nope")


def test_mysql_schema_option(my):
    d = profile(my["url"], schema=my["archive"]).data
    assert [t["name"] for t in d["tables"]] == ["old_orders"]
    d = profile(my["url"], schema=[my["db"], my["archive"]]).data
    assert f"{my['archive']}.old_orders" in {t["name"] for t in d["tables"]}


# ---------------------------------------------------------------- read-only, time limit

def test_postgres_session_is_read_only_with_a_time_limit(pg):
    _, srv = open_server(pg["url"], DbOptions(timeout=1.5))
    try:
        assert srv.one("SHOW transaction_read_only")[0] == "on"
        assert srv.one("SHOW default_transaction_read_only")[0] == "on"
        assert srv.one("SHOW statement_timeout")[0] == "1500ms"
        with pytest.raises(Exception, match="read-only transaction"):
            srv.one("CREATE TEMP TABLE x (a int)")
        srv.con.rollback()
        with pytest.raises(Exception, match="statement timeout"):
            srv.one("SELECT pg_sleep(3)")
    finally:
        srv.close()


def test_mysql_session_is_read_only_with_a_time_limit(my):
    _, srv = open_server(my["url"], DbOptions(timeout=1.5))
    try:
        assert srv.one("SELECT @@session.transaction_read_only")[0] == 1
        if srv.mariadb:
            assert float(srv.one("SELECT @@session.max_statement_time")[0]) == 1.5
        else:
            assert srv.one("SELECT @@session.max_execution_time")[0] == 1500
        with pytest.raises(Exception, match="(?i)read.only|denied"):
            srv.one("CREATE TEMPORARY TABLE x (a INT)")
    finally:
        srv.close()


def test_mysql_time_limit_stops_a_slow_select(my):
    _, srv = open_server(my["url"], DbOptions(timeout=1))
    try:
        with pytest.raises(Exception, match="(?i)interrupt|timeout|exceeded|max_statement_time"):
            r = srv.one("SELECT SLEEP(3) FROM DUAL")
            if r and r[0] == 1:  # MySQL returns 1 from an interrupted SLEEP() instead of failing
                raise RuntimeError("interrupted")
    finally:
        srv.close()


def test_reader_without_any_write_right_can_profile(pg, my):
    """The fixtures' readers may only SELECT (PostgreSQL: no TEMP either). The full profile ran in the tests above;
    here the reader's lack of rights is shown, so those runs prove nothing was written or created."""
    import psycopg
    import pymysql

    with psycopg.connect(**_pg_kw(pg["url"]), autocommit=True) as con:
        with pytest.raises(psycopg.Error, match="permission denied"):
            con.execute("CREATE TEMP TABLE x (a int)")
        with pytest.raises(psycopg.Error, match="permission denied"):
            con.execute("CREATE TABLE shop.x (a int)")
    u = parse_url(my["url"])
    con = pymysql.connect(host=u.host, port=u.port, user=u.user, password=u.password, database=u.database)
    try:
        with con.cursor() as cur:
            with pytest.raises(pymysql.Error, match="(?i)denied"):
                cur.execute("CREATE TABLE x (a INT)")
            with pytest.raises(pymysql.Error, match="(?i)denied"):
                cur.execute("INSERT INTO products VALUES ('x', 'y')")
    finally:
        con.close()


# ---------------------------------------------------------------- dates kept in text columns, on every engine

TEXT_DATES = {"1": "%Y-%m-%d", "2": "%Y-%m-%d %H:%M:%S", "3": "%Y-%m-%dT%H:%M", "4": "%d.%m.%Y", "5": "%m/%d/%Y", "6": "%d/%m/%Y %H:%M",
              "7": "%Y-%m-%dT%H:%M+02:00", "8": "%Y-%m-%d %H:%M:%SZ"}


def text_date_tables(varchar: str = "VARCHAR(40)", prefix: str = "", date: str = "'{}'", zone: str = "", time: str = "TIMESTAMP",
                     stamp: str = "'{}'") -> list[str]:
    """Statements for customers1 and orders1 (dates as 2025-03-14), customers2 and orders2 (with a time) and so on. In each,
    order 7 is shipped before it was ordered, and order 9 is ordered before its customer signed up. date, stamp: how this
    database writes a DATE and a time. zone, time: its types for a time with and without a time zone."""
    out, day = [], dt.datetime(2025, 3, 1, 9, 30)
    for n, style in TEXT_DATES.items():
        out.append(f"CREATE TABLE {prefix}customers{n} (customer_id INT PRIMARY KEY, signup_date {varchar})")
        out.append(f"CREATE TABLE {prefix}orders{n} (order_id INT PRIMARY KEY, customer_id INT, ordered {varchar}, shipped {varchar}, "
                   f"FOREIGN KEY (customer_id) REFERENCES {prefix}customers{n} (customer_id))")
        for i in range(1, 11):
            out.append(f"INSERT INTO {prefix}customers{n} VALUES ({i}, '{(day + dt.timedelta(days=2 * i)).strftime(style)}')")
        for i in range(1, 31):
            ordered = day + dt.timedelta(days=-5 if i == 9 else 60 + i)
            shipped = ordered + dt.timedelta(days=-12 if i == 7 else 3)
            shipped = {20: "''", 21: "NULL"}.get(i, f"'{shipped.strftime(style)}'")
            out.append(f"INSERT INTO {prefix}orders{n} VALUES ({i}, {i % 10 + 1}, '{ordered.strftime(style)}', {shipped})")
    # a declared link on such a column, whose other side holds a value that is no date
    varchar = varchar.replace("40", "10")
    out += [f"CREATE TABLE {prefix}days (day_text {varchar} PRIMARY KEY)", f"INSERT INTO {prefix}days VALUES ('closed')",
            f"CREATE TABLE {prefix}shifts (shift_id INT PRIMARY KEY, day_text {varchar}, "
            f"FOREIGN KEY (day_text) REFERENCES {prefix}days (day_text))"]
    for i in range(1, 29):
        out += [f"INSERT INTO {prefix}days VALUES ('2025-03-{i:02d}')", f"INSERT INTO {prefix}shifts VALUES ({i}, '2025-03-{i:02d}')"]
    # two calendars, one of real dates and one of German text for the year before; one booking is on a day that they do not have
    for name, kind, year, write in (("", "DATE", 2025, lambda d: date.format(d)), ("_text", varchar, 2024, lambda d: f"'{d:%d.%m.%Y}'")):
        out += [f"CREATE TABLE {prefix}calendar{name} (cal_day {kind} PRIMARY KEY, note VARCHAR(10))",
                f"CREATE TABLE {prefix}bookings{name} (booking_id INT PRIMARY KEY, booked_for {kind})"]
        for i in range(1, 41):
            d = dt.date(year, 3, 1) + dt.timedelta(days=i)
            out += [f"INSERT INTO {prefix}calendar{name} VALUES ({write(d)}, 'n{i}')",
                    f"INSERT INTO {prefix}bookings{name} VALUES ({i}, {write(d if i != 7 else d + dt.timedelta(days=200))})"]
    out.append(f"CREATE TABLE {prefix}patients (patient_id INT PRIMARY KEY, birth_date VARCHAR(20))")
    out += [f"INSERT INTO {prefix}patients VALUES ({i}, '{1940 + i}-04-1{i % 10}')" for i in range(1, 41)]
    if zone:  # real times with a time zone next to a time without one, and next to a day
        out += [f"CREATE TABLE {prefix}trips_tz (trip_id INT PRIMARY KEY, ordered_at {zone}, shipped_at {time})",
                f"CREATE TABLE {prefix}drops_tz (drop_id INT PRIMARY KEY, ordered_at {zone}, delivered_on DATE)"]
        for i in range(1, 31):
            at = dt.datetime(2027, 3, 1, 20) + dt.timedelta(hours=5 * i)
            here = stamp.format(f"{at + dt.timedelta(hours=5, minutes=30)} +05:30")
            shipped = at + dt.timedelta(hours=1, days=-12 if i == 7 else 0)
            out += [f"INSERT INTO {prefix}trips_tz VALUES ({i}, {here}, {stamp.format(shipped)})",
                    f"INSERT INTO {prefix}drops_tz VALUES ({i}, {here}, {date.format(at.date() - dt.timedelta(days=12 if i == 9 else 0))})"]
    return sorted(out, key=lambda s: s.startswith("INSERT"))  # the tables first, so that the rows can be one transaction


def check_text_dates(url: str, run, schema_name=None) -> None:
    """Both rows are found in every style, and the SQL in the report lists them on the server, whose columns are text."""
    p = profile(url, schema=schema_name)
    jsonschema.validate(p.data, schema())
    checks = {r["id"].lower(): r for r in p.data["date_checks"] if r["violations"]}
    zoned = {i: checks.pop(i) for i in list(checks) if "_tz." in i}
    if any(t["name"].lower() == "trips_tz" for t in p.data["tables"]):  # compared in UTC, by the SQL too, whatever the session says
        assert {i: r["violations"] for i, r in zoned.items()} == {"trips_tz.shipped_at >= trips_tz.ordered_at": 1,
                                                                  "drops_tz.delivered_on >= drops_tz.ordered_at": 1}
        for i, r in zoned.items():
            assert [x[0] for x in run(r["sql"].rstrip(";"))] == [9 if "drops" in i else 7], r["sql"]
    assert set(checks) == {x for n in TEXT_DATES for x in (f"orders{n}.shipped >= orders{n}.ordered",
                                                           f"orders{n}.ordered >= customers{n}.signup_date")}
    for name, r in checks.items():
        assert r["violations"] == 1
        if r["sql"] is None:  # MySQL and Oracle: no safe way to write a time with a time zone
            assert any(n in name for n in "78") and p.data["source"]["kind"] in ("mysql", "mariadb", "oracle"), name
            continue
        rows = run(r["sql"].rstrip(";"))
        assert [x[0] for x in rows] == [7 if "shipped" in name else 9], r["sql"]
    [link] = [l for l in p.accepted_links if l["child"]["table"].lower().endswith("shifts")]
    assert link["status"] == "declared" and link["health"]["orphans"]["rows"] == 0
    check_calendars(p, run)
    for t in p.data["tables"]:
        for c in t["columns"][-1:] if t["name"].lower()[-1].isdigit() else ():
            assert c["type"] in ("date", "timestamp") and any("stored as text" in w for w in c["warnings"]), (t["name"], c)
    # part of a table cannot show that every value is a date, so there the column stays text, with a note
    p = profile(url, schema=schema_name, sample=20, mask_pii=True)
    check_calendars(p, run, sampled=True)
    [born] = [c for t in p.data["tables"] for c in t["columns"] if c["name"].lower() == "birth_date"]
    assert born["personal_data"]["kind"] == "date_of_birth" and born["type"] == "text"
    assert not re.search(r"19[4-8][0-9]-04-1[0-9]", p.to_json() + p.html() + p.markdown())
    ordered = [c for t in p.data["tables"] for c in t["columns"] if c["name"].lower() == "ordered"]
    assert len(ordered) == len(TEXT_DATES) and all(c["type"] == "text" for c in ordered)
    assert all(any("only part of the table was read" in w for w in c["warnings"]) for c in ordered)
    assert not [r for r in p.data["date_checks"] if "_tz." not in r["id"].lower()
                and ("ordered" in r["id"].lower() or "shipped" in r["id"].lower())]


def check_calendars(p, run, sampled=False) -> None:
    """The bookings refer to the calendar of their year, and the SQL lists the one booking on another day. Of a sampled
    calendar, the days are looked up on the server. The sign-up days without a time are all in the calendar of 2025."""
    for t in p.data["tables"]:
        assert not [w for w in t["warnings"] if "key" in w], t["warnings"]
    found = {l["id"].lower(): l for l in p.accepted_links if "calendar" in l["parent"]["table"].lower()}
    signups = {i: found.pop(i) for i in list(found) if ".signup_date -> " in i}
    assert set(signups) <= {f"customers{n}.signup_date -> calendar.cal_day" for n, style in TEXT_DATES.items() if "%H" not in style}
    assert all(l["health"]["orphans"]["rows"] == 0 for l in signups.values())
    assert set(found) == {f"bookings{x}.booked_for -> calendar{x}.cal_day" for x in ("", "_text")}
    for name, link in found.items():
        o = link["health"]["orphans"]
        assert o["rows"] in ((0, 1) if sampled else (1,)) and bool(o.get("checked_on_server")) is sampled, (name, o)
        if o["rows"]:
            assert [int(x[0]) for x in run(o["sql"].rstrip(";"))] == [7], o["sql"]


def test_postgres_text_dates(pg):
    with pg_schema(pg, "textual", text_date_tables(zone="TIMESTAMPTZ")) as run:
        run("SET TIME ZONE 'America/New_York'")
        check_text_dates(pg["url"], run, "textual")


def test_mysql_text_dates(my):
    with my_database(my, "text", text_date_tables()) as (db, run):
        check_text_dates(my["url"], run, db)


@pytest.mark.parametrize("time", ["TIMESTAMP", "TIMESTAMPTZ"])
def test_postgres_sql_lists_the_counted_rows(pg, tmp_path, date_config, time):
    with pg_schema(pg, "counted", mixed_date_tables(time)) as run:
        run("SET TIME ZONE 'America/New_York'")
        check_counts(with_files(tmp_path / "rows", pg["url"], schema="counted", config=date_config), run)


@pytest.mark.parametrize("what", list(COUNTED))
def test_postgres_sql_of_every_check_lists_the_counted_rows(pg, tmp_path, monkeypatch, what):
    tables, keys, check = COUNTED[what]
    with pg_schema(pg, "counted", table_statements(tables(), PG_TYPES, keys=keys)) as run:
        check(with_files(tmp_path, pg["url"], schema="counted"), run)
        if what == "values":
            few_rows(tmp_path / "few", pg["url"], monkeypatch, schema="counted")
        if what == "parts":  # the orders are looked up on the server
            check(profile(pg["url"], schema="counted", sample=PART_READ), run)


def test_postgres_data_moved_from_files(pg, tmp_path):
    with pg_schema(pg, "moved", table_statements(moved_tables(), PG_TYPES)) as run:
        check_moved(tmp_path, pg["url"], run, schema="moved")


def test_mysql_data_moved_from_files(my, tmp_path):
    with my_database(my, "moved", table_statements(moved_tables(), MY_TYPES)) as (db, run):
        check_moved(tmp_path, my["url"], run, schema=db)


@pytest.mark.parametrize("what", list(COUNTED))
def test_mysql_sql_of_every_check_lists_the_counted_rows(my, tmp_path, monkeypatch, what):
    tables, keys, check = COUNTED[what]
    with my_database(my, "count", table_statements(tables(), MY_TYPES, keys=keys)) as (db, run):
        check(with_files(tmp_path, my["url"], schema=db), run)
        if what == "values":
            few_rows(tmp_path / "few", my["url"], monkeypatch, schema=db)
        if what == "parts":
            check(profile(my["url"], schema=db, sample=PART_READ), run)


def test_mysql_sql_lists_the_counted_rows(my, tmp_path, date_config):
    with my_database(my, "count", mixed_date_tables("DATETIME(6)")) as (db, run):
        check_counts(with_files(tmp_path / "rows", my["url"], schema=db, config=date_config), run)


# ---------------------------------------------------------------- names, words and values that need care

NAMED_TYPES = {"K": "INTEGER", "N": "DECIMAL(10, 2)", "D": "DATE", "T": "TIMESTAMP", "S": "VARCHAR(20)", "B": "BOOLEAN"}


def test_postgres_words_that_need_quotes(pg):
    with pg_schema(pg, "words") as run:
        assert {"user", "table"} <= refused(run, known_words() | {w for w, in run("SELECT word FROM pg_get_keywords()")}) <= RESERVED


def test_mysql_words_that_need_quotes(my):
    with my_database(my, "words") as (_, run):
        said = {w.lower() for w, *_ in run("SELECT * FROM information_schema.KEYWORDS")}
        words = known_words() | {w for w in said if re.fullmatch("[a-z_][a-z0-9_]*", w)}
        assert {"condition", "interval"} <= refused(run, words, lambda w: f"`{w}`") <= RESERVED_MORE


@pytest.mark.parametrize("time, style", [("TIMESTAMP", "'{}'"), ("TIMESTAMPTZ", "'{}+00'")])
def test_postgres_conditions_of_the_user(pg, tmp_path, time, style):
    with pg_schema(pg, "named", named_table({**NAMED_TYPES, "T": time}, time=style)) as run:
        run("SET TIME ZONE 'America/New_York'")
        check_named(profile(pg["url"], schema="named", config=named_checks(tmp_path)), run)


def test_mysql_conditions_of_the_user(my, tmp_path):
    with my_database(my, "named", named_table({**NAMED_TYPES, "T": "DATETIME"}, lambda x: f"`{x}`")) as (db, run):
        check_named(profile(my["url"], schema=db, config=named_checks(tmp_path)), run)


def test_postgres_a_number_that_is_none(pg):
    with pg_schema(pg, "bad", table_statements(bad_number_tables(), PG_TYPES)) as run:
        check_bad_number(profile(pg["url"], schema="bad", config=False), run)


def test_mysql_a_number_that_is_none(my):
    with my_database(my, "bad", table_statements(bad_number_tables(), MY_TYPES)) as (db, run):
        check_bad_number(profile(my["url"], schema=db, config=False), run)


def test_postgres_numbers_that_are_kept_as_text(pg, tmp_path):
    """It compares no whole number with a text: "operator does not exist"."""
    with pg_schema(pg, "texts", table_statements(text_numbers(), PG_TYPES)) as run:
        check_text_numbers(with_files(tmp_path / "rows", pg["url"], schema="texts", config=text_number_checks(tmp_path)), run)
        check_text_numbers(profile(pg["url"], schema="texts", config=text_number_checks(tmp_path), full=True), run)


def test_mysql_numbers_that_are_kept_as_text(my, tmp_path):
    with my_database(my, "texts", table_statements(text_numbers(), MY_TYPES)) as (db, run):
        check_text_numbers(with_files(tmp_path / "rows", my["url"], schema=db, config=text_number_checks(tmp_path)), run)


@pytest.mark.parametrize("time", ["TIMESTAMP", "TIMESTAMPTZ"])
def test_postgres_days_without_an_end(pg, tmp_path, time):
    with pg_schema(pg, "prices", open_price_tables(timestamp=time)) as run:
        run("SET TIME ZONE 'America/New_York'")
        check_open_prices(profile(pg["url"], schema="prices", config=open_checks(tmp_path)), run)


@pytest.mark.parametrize("time", ["TIMESTAMP", "TIMESTAMPTZ"])
def test_postgres_days_that_no_calendar_has(pg, tmp_path, time):
    """44 BC and the year 12024 are real days for PostgreSQL, so the conditions of the user use them as they are."""
    with pg_schema(pg, "gaps", gap_table(time, ["0044-03-15 BC", "12024-01-01"], ["0044-03-15 10:00:00 BC"])) as run:
        run("SET TIME ZONE 'America/New_York'")
        p = profile(pg["url"], schema="gaps", config=gap_checks(tmp_path))
        assert column(p, "orders", "shipped")["warnings"] == ["16 values are before the year 1; read as empty", "17 values are after the year 9999; read as empty"]
        assert column(p, "orders", "seen")["warnings"] == ["27 values are before the year 1; read as empty"]
        listed(p, run)
        assert [c["exceptions"] for c in p.data["checks"]][:2] == [21, 209]


def test_mysql_days_that_no_calendar_has(my, tmp_path):
    """0000-00-00 is MySQL's way to say that there is no date, and 2024-02-00 says no more."""
    statements = gap_table("DATETIME", ["0000-00-00", "2024-02-00"], ["0000-00-00 00:00:00"])
    with my_database(my, "gaps", [statements[0], "SET SESSION sql_mode = ''", *statements[1:], "SET SESSION sql_mode = DEFAULT"]) as (db, run):
        p = profile(my["url"], schema=db, config=gap_checks(tmp_path))
        assert column(p, "orders", "shipped")["nulls"] == 54 and "33 values are no date (2024-02-00, 0000-00-00); read as empty" in column(p, "orders", "shipped")["warnings"]
        listed(p, run)
        assert [c["exceptions"] for c in p.data["checks"]][:2] == [54, 193]
        with pytest.raises(InputError, match="shipped has empty values as well as 0000-00-00, and both are read as empty. never_empty: .*orders.shipped finds both"):
            profile(my["url"], schema=db, config=gap_checks(tmp_path, "shipped = '0000-00-00'"))


def test_mysql_conditions_that_ask_for_no_date(my, tmp_path):
    """A column in which 0000-00-00 alone says that there is no date."""
    rows = ", ".join(f"({i}, '{'0000-00-00' if i % 9 == 0 else f'2024-01-{i % 28 + 1:02d}'}')" for i in range(1, 201))
    with my_database(my, "sent", ["CREATE TABLE parcels (parcel_id INTEGER PRIMARY KEY, sent DATE NOT NULL)", "SET SESSION sql_mode = ''",
                                  f"INSERT INTO parcels VALUES {rows}"]) as (db, run):  # the reader needs this mode, too, to compare with 0000-00-00
        p = profile(my["url"], schema=db, config=saved(tmp_path, "checks:\n" + "".join(f"  - condition: parcels\n    sql: {json.dumps(x)}\n" for x in (
            "sent <> '0000-00-00'", "sent = '0000-00-00' OR sent >= '2024-01-15'", "sent > '2024-01-02'"))))
        listed(p, run)
        early = [sum(1 for i in range(1, 201) if i % 9 and i % 28 + 1 < n) for n in (15, 3)]
        assert [c["exceptions"] for c in p.data["checks"]] == [22, *early]


def described(p, table: str) -> dict:
    return {c["name"]: (c["type"], c["nulls"], c["min"], c["max"]) for t in p.data["tables"] if t["name"] == table for c in t["columns"]}


def test_postgres_types_that_need_care(pg, tmp_path):
    """Days without an end and before the year 1, 24:00, NaN, ranges, lists, an enum and the spaces that char(5) adds, for a reader whose days are written 31.12.2024."""
    user = parse_url(pg["url"]).user
    with pg_schema(pg, "odd", ["CREATE TYPE mood AS ENUM ('sad', 'ok')", """CREATE TABLE things (thing_id integer PRIMARY KEY, day date, seen timestamptz, hour time, price numeric, part float8,
            valid daterange, list int[], feels mood, code char(5), took interval, letter "char", flags bit(4))""",
            """INSERT INTO things SELECT i, CASE i WHEN 1 THEN 'infinity' WHEN 2 THEN '0044-03-15 BC' ELSE date '2024-01-01' + i END,
               CASE i WHEN 1 THEN '-infinity' ELSE timestamptz '2024-01-01 10:00+00' + i * interval '1 hour' END,
               CASE i WHEN 1 THEN time '24:00' ELSE time '10:00' + i * interval '1 minute' END, CASE i WHEN 1 THEN 'NaN' ELSE i / 8.0 END, CASE i WHEN 1 THEN 'Infinity' ELSE i / 8.0 END,
               daterange(date '2024-01-01' + i, NULL), ARRAY[i, NULL], (ARRAY['sad', 'ok'])[1 + i % 2]::mood, 'ab', i * interval '1 minute', 'x', (i % 16)::bit(4)
               FROM generate_series(1, 200) AS t(i)"""]) as run:
        run(f"ALTER ROLE {user} SET datestyle = 'German'")
        try:
            p = profile(pg["url"], schema="odd")
            explore(pg["url"], schema="odd").write_html(tmp_path / "x.html")
        finally:
            run(f"ALTER ROLE {user} RESET datestyle")
    assert described(p, "things") == {
        "thing_id": ("text", 0, "1", "200"), "day": ("date", 1, "2024-01-04", "9999-12-31"), "seen": ("timestamp", 0, "0001-01-01T00:00:00", "2024-01-09T18:00:00"),
        "hour": ("text", 0, "10:02:00", "24:00:00"), "price": ("decimal", 1, 0.25, 25.0), "part": ("decimal", 1, 0.25, 25.0),
        "valid": ("text", 0, "[2024-01-02,)", "[2024-07-19,)"), "list": ("text", 0, "[1, null]", "[99, null]"), "feels": ("text", 0, "ok", "sad"),
        "code": ("text", 0, "ab", "ab"), "took": ("text", 0, "00:01:00", "03:20:00"), "letter": ("text", 0, "x", "x"), "flags": ("other", 0, None, None)}


def test_postgres_without_an_encoding(pg, tmp_path):
    """A database that takes every byte as it is (SQL_ASCII): names and values in UTF-8, and values that are none."""
    import psycopg

    name, user = pg["db"] + "_ascii", parse_url(pg["url"]).user
    with psycopg.connect(pg["admin"], autocommit=True) as con:
        con.execute(f"CREATE DATABASE {name} ENCODING 'SQL_ASCII' LOCALE 'C' TEMPLATE template0")
        try:
            with psycopg.connect(**{**_pg_kw(pg["admin"]), "dbname": name}, autocommit=True, client_encoding="SQL_ASCII") as made:
                for sql in ("CREATE TABLE people (person_id integer PRIMARY KEY, city varchar(20), \"größe\" integer)", "CREATE TABLE \"straße\" (house_id integer PRIMARY KEY, person_id integer, city text)",
                            "INSERT INTO people SELECT i, 'Malmö', 150 + i % 50 FROM generate_series(1, 200) AS t(i)",
                            "INSERT INTO \"straße\" SELECT i, CASE i WHEN 7 THEN 999 ELSE 1 + i % 200 END, 'Malm\udcf6' FROM generate_series(1, 300) AS t(i)", f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {user}"):
                    made.execute(sql.encode("utf-8", "surrogateescape"))
            url = pg["url"].rsplit("/", 1)[0] + "/" + name
            p = profile(url, rows_out=tmp_path / "rows")
            small = profile(url, sample=50)
        finally:
            con.execute(f"DROP DATABASE {name} WITH (FORCE)")
    assert described(p, "people") == {"person_id": ("text", 0, "1", "200"), "city": ("text", 0, "Malmö", "Malmö"), "größe": ("integer", 0, 150, 199)}
    assert described(p, "straße")["city"][2] == "Malm\ufffd" or described(p, "straße")["city"][2] == "Malmö"
    for x in (p, small):
        assert {link["id"]: link["health"]["orphans"]["rows"] for link in x.accepted_links} == {"straße.person_id -> people.person_id": 1}


def test_mysql_types_that_need_care(my, tmp_path):
    """Bits, times of more than a day, an enum with nothing in it, numbers over 2 ** 63, and a key of a shop and a day that is not known."""
    rows = ", ".join(f"({i}, b'{i % 2}', {i % 32}, '{'838:59:59' if i == 1 else '-01:00:00' if i == 2 else f'10:{i % 60:02d}:00'}', {0 if i == 1 else 1990 + i % 30}, '{'' if i == 1 else 'a'}', 'x,y', {2 ** 64 - i}, "
                     f"'ab', '{'9999-12-31 23:59:59.999999' if i % 3 == 0 else '2024-01-05 10:00:00.5'}')" for i in range(1, 121))
    days = ", ".join(f"({shop}, '{day}', {shop * 7 + n})" for shop in range(1, 21) for n, day in enumerate(["0000-00-00", "2024-01-01", "2024-01-02", "2024-01-03"]))
    with my_database(my, "odd", ["CREATE TABLE things (thing_id INT PRIMARY KEY, yes BIT(1), flags BIT(5), took TIME, made YEAR, size ENUM('a', 'b', ''), parts SET('x', 'y', 'z'), big BIGINT UNSIGNED, "
                                 "code CHAR(5), until DATETIME(6))", "CREATE TABLE takings (shop INT, day DATE, amount INT, PRIMARY KEY (shop, day))",
                                 "SET SESSION sql_mode = ''", f"INSERT INTO things VALUES {rows}", f"INSERT INTO takings VALUES {days}"]) as (db, _):
        p = profile(my["url"], schema=db)
        explore(my["url"], schema=db).write_html(tmp_path / "x.html")
    assert described(p, "things") == {
        "thing_id": ("text", 0, "1", "120"), "yes": ("boolean", 0, False, True), "flags": ("other", 0, None, None), "took": ("text", 0, "-01:00:00", "838:59:59"),
        "made": ("integer", 0, 0, 2019), "size": ("text", 0, "", "a"), "parts": ("text", 0, "x,y", "x,y"), "big": ("text", 0, str(2 ** 64 - 120), str(2 ** 64 - 1)),
        "code": ("text", 0, "ab", "ab"), "until": ("timestamp", 0, "2024-01-05T10:00:00.500000", "9999-12-31T23:59:59.999999")}
    takings = next(t for t in p.data["tables"] if t["name"] == "takings")
    assert takings["declared_primary_key"] == ["shop", "day"] and not takings["warnings"]
    assert not [f["message"] for f in p.data["findings"] if f["severity"] == "problem"]


def _pg_kw(url):
    u = parse_url(url)
    return dict(host=u.host, port=u.port, user=u.user, password=u.password, dbname=u.database)


# ---------------------------------------------------------------- big tables, sample

def test_big_tables_need_sample_or_full(pg, capsys, tmp_path, monkeypatch):
    with pytest.raises(InputError, match=r"larger than 50 rows.*order_items \(about 120 rows\).*--sample N.*--full"):
        profile(pg["url"], schema="shop", max_rows=50)
    d = profile(pg["url"], schema="shop", max_rows=50, full=True).data
    assert {t["name"]: t["rows"] for t in d["tables"]}["order_items"] == 120
    d = profile(pg["url"], schema="shop", sample=40).data
    t = {t["name"]: t for t in d["tables"]}
    assert t["order_items"]["rows"] == 40 and t["order_items"]["sample"]["rows_read"] == 40
    assert t["products"]["sample"] is None  # 10 rows: read in full
    jsonschema.validate(d, schema())
    links = {l["id"]: l for l in d["links"]}
    into_orders = links["order_items.order_id -> orders.order_id"]
    # orders was sampled (40 of 60 rows): the child's values were looked up on the server instead
    assert into_orders["health"]["orphans"]["checked_on_server"] is True
    assert into_orders["health"]["orphans"]["checked"] is True
    assert any(f["kind"] == "sampled" and f["table"] == "order_items" for f in d["findings"])
    # the CLI shows each table's estimated size before reading it
    monkeypatch.setenv("RP_T_URL", pg["url"])
    code = main(["profile", "--url-env", "RP_T_URL", "--schema", "shop", "--sample", "40", "--json",
                 str(tmp_path / "r.json")])
    assert code == 0
    err = capsys.readouterr().err
    assert "Reading order_items (about 120 rows, first 40 rows)" in err


OLD_SAMPLE = 500


def old_count_tables(number: str = "INTEGER", text: str = "VARCHAR(60)", day: str = "'{}'", options: str = "") -> tuple[list[str], list[str]]:
    """What to run before the server counts its rows, and what after: 20 customers became 3,000. Two visits are of customers nobody knows."""
    def rows(first, last):
        return [f"INSERT INTO customers VALUES ({i}, 'Customer number {i} of the shop')" for i in range(first, last + 1)]

    visits = [f"INSERT INTO visits VALUES ({i}, {9000 + i if i in (7, 8) else i * 7919 % 3000 + 1}, {day.format(dt.date(2025, 1, 1) + dt.timedelta(days=i))})"
              for i in range(1, 301)]
    return ([f"CREATE TABLE customers (customer_id {number} PRIMARY KEY, name {text}){options}",
             f"CREATE TABLE visits (visit_id {number} PRIMARY KEY, customer_id {number}, visited DATE){options}", *rows(1, 20)], rows(21, 3000) + visits)


def check_old_count(url: str, **how) -> None:
    """The server says that there are 20 customers. That these are not all is seen when they are read: the report says so, and the customers
    that were not read are looked up on the server."""
    for method in ("first", "random"):
        p = profile(url, sample=OLD_SAMPLE, sample_method=method, **how)
        jsonschema.validate(p.data, schema())
        t = {t["name"].lower(): t for t in p.data["tables"]}
        s = t["customers"]["sample"]
        assert t["customers"]["rows"] == s["rows_read"] == OLD_SAMPLE and s["method"] == method and (s["estimated_rows"] or 3000) > OLD_SAMPLE, s
        assert t["visits"]["rows"] == 300 and t["visits"]["sample"] is None
        [l] = p.accepted_links
        o, used = l["health"]["orphans"], l["health"]["join_coverage"]
        assert (o["rows"], o["checked_on_server"], used["parents_with_children"]) == (2, True, 298), l["id"]
        assert used["share"] is None if s["estimated_rows"] is None else 0 < used["share"] < 1
        assert "298 parent rows have children" in p.html() or s["estimated_rows"]


def test_postgres_count_that_is_old(pg):
    first, then = old_count_tables(options=" WITH (autovacuum_enabled = false)")
    with pg_schema(pg, "old_count", [*first, "ANALYZE customers", "ANALYZE visits", "BEGIN", *then, "COMMIT"]) as run:
        check_old_count(pg["url"], schema="old_count")
        assert run("SELECT reltuples FROM pg_class WHERE oid = 'customers'::regclass") == [(20,)]


def test_mysql_count_that_is_old(my):
    first, then = old_count_tables(options=" STATS_PERSISTENT=1 STATS_AUTO_RECALC=0")
    with my_database(my, "old", first) as (db, run):
        for s in ("ANALYZE TABLE customers, visits", "START TRANSACTION", *then, "COMMIT"):
            run(s)
        check_old_count(my["url"], schema=db)


def moment_tables(number: str = "INTEGER", options: str = "") -> list[str]:
    return [f"CREATE TABLE customers (customer_id {number} PRIMARY KEY, name VARCHAR(40)){options}",
            f"CREATE TABLE orders (order_id {number} PRIMARY KEY, customer_id {number}){options}",
            *(f"INSERT INTO customers VALUES ({i}, 'Customer {i}')" for i in range(1, 41)),
            *(f"INSERT INTO orders VALUES ({i}, {i % 40 + 1})" for i in range(1, 121))]


def check_one_moment(url: str, run, monkeypatch, **how) -> None:
    """After the customers are read, a new one arrives and orders something, and before the orders are read another one leaves."""
    from relational_profiler import dbsource

    real, read = dbsource._read_table, []

    def reading(db, server, rel, name, *rest):
        real(db, server, rel, name, *rest)
        read.append(name.lower())
        if read == ["customers"]:
            for sql in ("INSERT INTO customers VALUES (900, 'New')", "INSERT INTO orders VALUES (901, 900)", "INSERT INTO orders VALUES (902, 900)",
                        "DELETE FROM orders WHERE customer_id = 5", "DELETE FROM customers WHERE customer_id = 5"):
                run(sql)

    monkeypatch.setattr(dbsource, "_read_table", reading)
    p = profile(url, **how)
    assert read == ["customers", "orders"] and {t["name"].lower(): t["rows"] for t in p.data["tables"]} == {"customers": 40, "orders": 120}
    [l] = p.accepted_links
    assert l["health"]["orphans"]["rows"] == 0 and not [f for f in p.data["findings"] if f["severity"] == "problem"]


def test_postgres_tables_are_read_as_of_one_moment(pg, monkeypatch):
    with pg_schema(pg, "moment", moment_tables()) as run:
        check_one_moment(pg["url"], run, monkeypatch, schema="moment")


def test_mysql_tables_are_read_as_of_one_moment(my, monkeypatch):
    with my_database(my, "moment", moment_tables()) as (db, run):
        check_one_moment(my["url"], run, monkeypatch, schema=db)


def check_lost_session(url: str, monkeypatch, tmp_path, lose=lambda db: db.remote.server.con.close(), **how) -> None:
    """The session ends while the data is looked at, as a server or a firewall ends one that asks nothing for a while. (The tables are
    those of test_parts.archive_shop.)"""
    from relational_profiler import dbsource, session

    real, lost = session.find_links, []

    def looking(db, *a, **k):
        lose(db)
        lost.append(db)
        return real(db, *a, **k)

    monkeypatch.setattr(session, "find_links", looking)
    for noticed in (True, False):
        monkeypatch.setattr(dbsource, "PAUSE", 0 if noticed else 60)
        plain = profile(url, **how)
        out = tmp_path / f"rows{noticed}"
        listed = profile(url, rows_out=out, **how)
        assert [f["message"] for f in plain.data["findings"]] == [f["message"] for f in listed.data["findings"]]
        assert sum(l["health"]["orphans"]["rows"] for l in listed.accepted_links) == 4
        with open(out / "findings.csv", encoding="utf-8-sig", newline="") as f:
            rows = [r for r in csv.DictReader(f) if r["kind"] == "orphans"]
        assert [r["rows_in_file"] == r["rows"] for r in rows] == [noticed, True, True], rows  # the first question fails, then there is a new session
        assert noticed or rows[0]["note"].startswith("could not be listed: "), rows
        said = [(l["health"]["orphans"]["rows"], l["health"]["orphans"].get("not_checked_reason")) for l in profile(url, sample=PART_READ, **how).accepted_links]
        assert sorted(said, key=str) == [(1, None), (1, None), (2, None)], said  # what is asked first is asked again
    assert len(lost) == 6


def test_postgres_session_that_the_server_ends(pg, monkeypatch, tmp_path):
    with pg_schema(pg, "lost", table_statements(archive_shop(), PG_TYPES)) as run:
        user = parse_url(pg["url"]).user
        check_lost_session(pg["url"], monkeypatch, tmp_path,
                           lambda db: run(f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = '{user}'")[0], schema="lost")


def test_mysql_session_that_the_server_ends(my, monkeypatch, tmp_path):
    with my_database(my, "lost", table_statements(archive_shop(), MY_TYPES)) as (db, run):
        def end(_db):
            [(session,)] = run(f"SELECT id FROM information_schema.processlist WHERE user = '{my['user']}'")
            run(f"KILL {session}")

        check_lost_session(my["url"], monkeypatch, tmp_path, end, schema=db)


def test_postgres_foreign_table_is_read_from_its_start(pg):
    """The server cannot pick random pages of a table that is not its own. Here: the lines of its settings file."""
    import psycopg

    with psycopg.connect(pg["admin"], autocommit=True) as con:
        user = parse_url(pg["url"]).user
        con.execute("CREATE SCHEMA far")
        con.execute("CREATE EXTENSION file_fdw SCHEMA far")
        try:
            con.execute("CREATE SERVER files FOREIGN DATA WRAPPER file_fdw")
            con.execute("CREATE FOREIGN TABLE far.settings (line text) SERVER files OPTIONS (filename 'postgresql.conf', format 'text', delimiter E'\\x01')")
            con.execute(f"GRANT USAGE ON SCHEMA far TO {user}")
            con.execute(f"GRANT SELECT ON far.settings TO {user}")
            [t] = profile(pg["url"], schema="far", sample=50, sample_method="random").data["tables"]
            assert t["rows"] == 50 and t["sample"]["method"] == "first" and "cannot pick random pages" in t["sample"]["note"]
            [t] = profile(pg["url"], schema="far", quick=True).data["tables"]
            assert t["rows"] > 50 and t["sample"] is None
        finally:
            con.execute("DROP EXTENSION file_fdw CASCADE")
            con.execute("DROP SCHEMA far CASCADE")


# ---------------------------------------------------------------- the password is never shown

def _all_outputs(tmp_path: Path) -> str:
    text = ""
    for f in tmp_path.glob("out.*"):
        text += f.read_text("utf-8")
    return text


@pytest.mark.parametrize("engine", ["postgresql", "mysql"])
def test_password_never_shown(engine, pg, my, tmp_path, capsys, monkeypatch):
    if engine == "postgresql":
        check_password_never_shown(pg["url"], "shop", tmp_path, capsys, monkeypatch)
    else:
        check_password_never_shown(my["url"], None, tmp_path, capsys, monkeypatch)


def check_password_never_shown(url, schema_name, tmp_path, capsys, monkeypatch):
    secrets_ = [PASSWORD, quote(PASSWORD, safe="")]
    outs = ["--out", str(tmp_path / "out.html"), "--json", str(tmp_path / "out.json"), "--markdown",
            str(tmp_path / "out.md"), "--mmd", str(tmp_path / "out.mmd")]
    monkeypatch.setenv("RP_DB_URL", url)
    args = ["--schema", schema_name] if schema_name else []
    # 1. a good run from --url-env, with every output
    assert main(["profile", "--url-env", "RP_DB_URL", *args, *outs]) == 0
    # 2. the URL on the command line (and the note about shell history)
    assert main(["profile", url, *args, "--json", str(tmp_path / "out.2.json")]) == 0
    # 3. failures: wrong password, no such database, nothing listening, --fail-on with orphans
    u = parse_url(url)
    scheme = u.engine
    bad = [
        url.replace(quote(PASSWORD, safe=""), quote(PASSWORD + "x", safe="")),
        f"{scheme}://{u.user}:{quote(PASSWORD, safe='')}@{u.host}:{u.port}/no_such_db_{secrets.token_hex(2)}",
        f"{scheme}://{u.user}:{quote(PASSWORD, safe='')}@127.0.0.1:1/{u.database}",
    ]
    for b in bad:
        monkeypatch.setenv("RP_DB_URL", b)
        assert main(["profile", "--url-env", "RP_DB_URL", "--json", str(tmp_path / "out.3.json")]) == 2
    monkeypatch.setenv("RP_DB_URL", url)
    assert main(["profile", "--url-env", "RP_DB_URL", *args, "--json", str(tmp_path / "out.4.json"),
                 "--fail-on", "orphans"]) == 1
    cap = capsys.readouterr()
    shown = cap.out + cap.err + _all_outputs(tmp_path)
    for s in secrets_ + [PASSWORD + "x", quote(PASSWORD + "x", safe="")]:
        assert s not in shown
    assert "***" in shown  # the URLs are shown, with the password replaced
    assert "Cannot connect to" in cap.err and "stays in your shell history" in cap.err
    # the Python API: the result holds the URL without the password
    d = profile(url, schema=schema_name).data
    assert PASSWORD not in json.dumps(d) and quote(PASSWORD, safe="") not in json.dumps(d)
    assert d["source"]["path"].startswith(f"{scheme}://{u.user}:***@")
    # without values: only the name of the database, not the login or the host
    d = profile(url, schema=schema_name, include_values=False).data
    assert d["source"]["path"] == d["source"]["name"] == u.database


# ---------------------------------------------------------------- no server needed

def test_url_parsing_and_redaction():
    u = parse_url("postgresql://ann:s%40cr%3At@db.example.org:6543/shop?sslmode=require")
    assert (u.engine, u.user, u.password, u.host, u.port, u.database) == \
        ("postgresql", "ann", "s@cr:t", "db.example.org", 6543, "shop")
    assert u.options == {"sslmode": "require"}
    assert u.safe() == "postgresql://ann:***@db.example.org:6543/shop"
    assert redact("failed for s@cr:t and s%40cr%3At") == "failed for *** and ***"
    assert redact("see mysql://bob:other-secret@h/db") == "see mysql://bob:***@h/db"
    assert parse_url("mariadb://u@h/db").engine == "mysql" and parse_url("postgres://h").database is None
    with pytest.raises(InputError, match="Not a database URL"):
        parse_url("snowflake://u:p@h/db")


def test_short_passwords_do_not_mangle_output():
    """A run that parsed postgresql://u:p@... must not turn every "p" of the output into ***."""
    from relational_profiler.dbsource import forget_secrets

    forget_secrets()
    parse_url("postgresql://u:pw1@h/db")
    assert redact("relational-profiler: password pw1 was wrong; pw12 is not pw1") == \
        "relational-profiler: password *** was wrong; pw12 is not ***"
    forget_secrets()
    assert redact("password pw1") == "password pw1"


def test_missing_driver_says_how_to_install(monkeypatch):
    import builtins

    real = builtins.__import__

    def fake(name, *a, **kw):
        if name in ("psycopg", "pymysql", "pymssql", "oracledb"):
            raise ImportError(name)
        return real(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(InputError, match=r'pip install "relational-profiler\[postgres\]"'):
        open_server("postgresql://u:p@127.0.0.1:1/db", DbOptions())
    with pytest.raises(InputError, match=r'pip install "relational-profiler\[mysql\]"'):
        open_server("mysql://u:p@127.0.0.1:1/db", DbOptions())
    with pytest.raises(InputError, match=r'pip install "relational-profiler\[sqlserver\]"'):
        open_server("mssql://u:p@127.0.0.1:1/db", DbOptions())
    with pytest.raises(InputError, match=r'pip install "relational-profiler\[oracle\]"'):
        open_server("oracle://u:p@127.0.0.1:1/db", DbOptions())


@pytest.mark.parametrize("url, said", [
    ("postgresql://u:p@h:55x/db", "port"), ("mysql://u:p@h:55x/db", "port"), ("sqlserver://u:p@h:55x/db", "port"),
    ("oracle://u:p@h:55x/db", "port"), ("oracle://u:p@h:1521", "needs the service name")])
def test_a_wrong_url_is_reported_without_a_driver(url, said, monkeypatch, capsys):
    for module in ("psycopg", "pymysql", "pymssql", "oracledb"):
        monkeypatch.setitem(sys.modules, module, None)  # as if it was not installed
    with pytest.raises(InputError, match=said):
        open_server(url, DbOptions())
    assert main(["profile", url]) == 2
    err = capsys.readouterr().err
    assert said in err and "pip install" not in err


@pytest.mark.parametrize("url", ["postgresql://u@h/db", "mysql://u@h/db", "sqlserver://u@h/db", "oracle://u@h/db"])
def test_the_url_is_read_before_the_driver_is_loaded(url, monkeypatch):
    """Whatever an engine checks in the URL, it checks first."""
    from relational_profiler import oracle, servers, sqlserver

    class Loaded(Exception):
        pass

    def loading(*a):
        raise Loaded

    read = set()

    class Watched:
        def __init__(self, u):
            self.u = u

        def __getattr__(self, name):
            read.add(name)
            return getattr(self.u, name)

    for module in (servers, sqlserver, oracle):
        monkeypatch.setattr(module, "driver", loading)
    u = parse_url(url)
    engine = {"postgresql": servers.Postgres, "mysql": servers.MySQL, "sqlserver": sqlserver.SQLServer,
              "oracle": oracle.Oracle}[u.engine]
    with pytest.raises(Loaded):
        engine(Watched(u), DbOptions())
    assert {"host", "port", "user", "password", "database", "options"} <= read


def test_the_random_share_is_raised_until_enough_rows_come_back():
    from decimal import Decimal

    from relational_profiler.servers import Rel, Server

    asked = []

    class Fake(Server):
        def __init__(self):
            pass

        def full_name(self, rel):
            return rel.name

        def one(self, sql):
            asked.append(sql)
            return (Decimal(len(asked) * 40),)  # as Oracle's driver gives counts

    clause, share = Fake()._paged_sample(Rel("s", "t", "table", 10_000, None), 100, "SAMPLE ({})")
    assert len(asked) == 3 and 1.5 < share < 100 and clause == f"SAMPLE ({share!r})"


@pytest.mark.parametrize("says, has", [(None, 1_000_000), (0, 5_000), (10_000, 10_000), (2_000, 900_000), (50_000, 3_000), (1_200, 1_200), (1_010, 1_010),
                                       (None, 900), (None, 10 ** 10), (4_000, 600)])
def test_the_share_of_random_pages_fits_the_table(says, has):
    """Also when the server's own count of the rows is missing, too low or too high."""
    from relational_profiler.servers import Rel, Server

    asked = []

    class Fake(Server):
        def one(self, sql):
            asked.append(float(sql.split("SAMPLE (")[1][:-1]))
            return (int(has * asked[-1] / 100),)

    found = Fake()._paged_sample(Rel("s", "t", "table", says), 1_000, "SAMPLE ({})")
    if has <= 1_000:
        assert found is None  # so the first rows are read, and all of them come
    else:
        assert found[0] == f"SAMPLE ({found[1]!r})" and 1_000 <= has * found[1] / 100 <= 4_000
    assert len(asked) <= 5


@pytest.mark.parametrize("at_random", [False, True])
@pytest.mark.parametrize("has", [0, 9, 10, 11, 400])
@pytest.mark.parametrize("says", [None, 0, 3, 10, 11, 5_000])
def test_the_count_of_the_server_does_not_say_that_all_rows_were_read(tmp_path, says, has, at_random):
    from relational_profiler.dbsource import _fetch
    from relational_profiler.servers import Rel, Server

    class Fake(Server):
        def stream(self, rel, limit):
            rows = [(i, None) for i in range(has if limit is None else min(has, limit))]
            return (rows[i:i + 4] for i in range(0, len(rows), 4))

        def random_sample(self, rel, n, pk):
            return self.stream(rel, n), "picked"

    rel, path = Rel("s", "t", "table", says), tmp_path / "t.csv"
    n, picked, note = _fetch(Fake(), rel, path, 10, at_random, None)
    assert n == min(has, 10) == len(path.read_text("utf-8").splitlines())
    if at_random and (says or 0) > 10:  # the pages were picked at random, so nobody knows whether these are all
        assert (picked, note) == ("random", "picked")
    else:
        assert picked == (None if has <= 10 else "random" if at_random else "first")
    assert rel.estimate is None if has > 10 >= (says or 0) else rel.estimate == says
    assert _fetch(Fake(), rel, path, None, False, None) == (has, None, None)


def test_only_select_statements_pass():
    """SQL Server has no read-only session, so this is the gate every statement to it goes through."""
    from relational_profiler.servers import only_select

    for good in ("SELECT 1", "  select [insert into] FROM [drop;table]", "SELECT 'DELETE; x' AS \"update\" FROM t"):
        assert only_select(good) == good
    for bad in ("DELETE FROM t", "SELECT * INTO copy FROM t", "SELECT 1; DROP TABLE t", "EXEC p", "WITH x AS (SELECT 1) "
                "UPDATE t SET a = 1", "SELECT 1 FROM t WHERE 1 = 1 delete from t", ""):
        with pytest.raises(AssertionError):
            only_select(bad)


def test_database_options_need_a_url(folder, capsys):
    from conftest import write_csv

    write_csv(folder, "t", ["t_id"], [["1"]])
    assert main(["profile", str(folder), "--schema", "x", "--json", str(folder / "r.json")]) == 2
    assert "are for databases" in capsys.readouterr().err
    assert main(["profile", "--json", str(folder / "r.json")]) == 2
    assert main(["profile", "--url-env", "RP_SURELY_NOT_SET_42", "--json", str(folder / "r.json")]) == 2
    assert "is not set" in capsys.readouterr().err
