"""PostgreSQL, MySQL and MariaDB, against real servers.

Admin URLs come from RP_TEST_POSTGRES_URL, RP_TEST_MYSQL_URL and RP_TEST_MARIADB_URL (set in GitHub Actions, where
the servers are service containers) or from dbservers/test-urls.json (written by scripts/test_servers.py for the
portable servers on this PC). A server that is not configured is skipped, and the skip says why.

Every test database is new, and the profiler reads it as a reader that may only SELECT: no CREATE, no TEMP, no
writes. A run that tried to write anything on the server would fail.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import secrets
import socket
import sys
from pathlib import Path
from urllib.parse import quote

import jsonschema
import pytest

from relational_profiler import explore, profile, write_docs
from relational_profiler.cli import main
from relational_profiler.dbsource import DbOptions, open_server, parse_url, redact
from relational_profiler.loader import InputError

from test_result import schema
from test_sql_rows import check_counts, mixed_date_tables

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
    import psycopg

    with psycopg.connect(pg["admin"], autocommit=True) as con:
        user = parse_url(pg["url"]).user
        con.execute("CREATE SCHEMA textual")
        try:
            con.execute("SET TIME ZONE 'America/New_York'")
            for s in text_date_tables(prefix="textual.", zone="TIMESTAMPTZ"):
                con.execute(s)
            con.execute(f"GRANT USAGE ON SCHEMA textual TO {user}")
            con.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA textual TO {user}")
            check_text_dates(pg["url"], lambda sql: con.execute(sql).fetchall(), "textual")
        finally:
            con.execute("DROP SCHEMA textual CASCADE")


def test_mysql_text_dates(my):
    import pymysql

    u = parse_url(admin_url(my["engine"]))
    db = my["db"].replace("rp_test", "rp_text")
    con = pymysql.connect(host=u.host, port=u.port, user=u.user, password=u.password or "", autocommit=True)

    def run(sql):
        with con.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()

    try:
        run(f"CREATE DATABASE {db}")
        statements = text_date_tables(prefix=f"{db}.")
        for s in statements:
            if s.startswith("CREATE"):
                run(s)
        con.begin()  # one transaction: a commit for each row takes minutes on a slow disk
        for s in statements:
            if s.startswith("INSERT"):
                run(s)
        con.commit()
        run(f"GRANT SELECT ON {db}.* TO '{my['user']}'@'%'")
        check_text_dates(my["url"], run, db)
    finally:
        run(f"DROP DATABASE IF EXISTS {db}")
        con.close()


@pytest.mark.parametrize("time", ["TIMESTAMP", "TIMESTAMPTZ"])
def test_postgres_sql_lists_the_counted_rows(pg, date_config, time):
    import psycopg

    with psycopg.connect(pg["admin"], autocommit=True) as con:
        user = parse_url(pg["url"]).user
        con.execute("CREATE SCHEMA counted")
        try:
            con.execute("SET TIME ZONE 'UTC'")
            for s in mixed_date_tables(time, prefix="counted."):
                con.execute(s)
            con.execute(f"GRANT USAGE ON SCHEMA counted TO {user}")
            con.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA counted TO {user}")
            con.execute("SET TIME ZONE 'America/New_York'")
            check_counts(profile(pg["url"], schema="counted", config=date_config), lambda sql: con.execute(sql).fetchall())
        finally:
            con.execute("DROP SCHEMA counted CASCADE")


def test_mysql_sql_lists_the_counted_rows(my, date_config):
    import pymysql

    u = parse_url(admin_url(my["engine"]))
    db = my["db"].replace("rp_test", "rp_count")
    con = pymysql.connect(host=u.host, port=u.port, user=u.user, password=u.password or "", autocommit=True)

    def run(sql):
        with con.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()

    try:
        run(f"CREATE DATABASE {db}")
        for s in mixed_date_tables("DATETIME(6)", prefix=f"{db}."):
            run(s)
        run(f"GRANT SELECT ON {db}.* TO '{my['user']}'@'%'")
        check_counts(profile(my["url"], schema=db, config=date_config), run)
    finally:
        run(f"DROP DATABASE IF EXISTS {db}")
        con.close()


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
