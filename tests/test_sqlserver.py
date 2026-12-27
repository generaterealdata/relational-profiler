"""SQL Server, against a real server: what every engine must do, and what is special here - no read-only sessions, and
readers that could hold up writers.

The admin URL comes from RP_TEST_SQLSERVER_URL (in GitHub Actions, a container) or dbservers/test-urls.json. Every test
database is new and read by a user that may only SELECT.
"""

from __future__ import annotations

import datetime as dt
import secrets
import threading
import time
from contextlib import contextmanager

import jsonschema
import pytest

from relational_profiler import profile
from relational_profiler.dbsource import DbOptions, open_server, parse_url
from relational_profiler.loader import InputError
from relational_profiler.sqltext import RESERVED_MORE

import test_sampling
from test_databases import (PASSWORD, _check_shop, _reader_url, admin_url, check_documentation_and_charts, check_lost_session,
                            check_password_never_shown, check_text_dates, no_server, text_date_tables)
from conftest import table_statements
from test_compare_data import check_moved, moved_tables
from test_odd_sources import check_named, check_text_numbers, known_words, named_checks, named_table, refused, text_number_checks, text_numbers
from test_parts import PART_READ, archive_shop
from test_result import schema
from test_rows_out import few_rows, with_files
from test_sql_rows import COUNTED, check_counts, mixed_date_tables
from test_sampling import (test_a_column_that_is_a_key_only_in_the_sample, test_blank_keys_below_a_sampled_parent,  # noqa: F401 - run here too
                           test_composite_orphans_found_when_the_parent_is_sampled,
                           test_orphans_found_when_the_parent_is_sampled, test_orphans_out_with_a_sampled_parent,
                           test_parent_key_without_an_index_is_not_scanned, test_random_sample,
                           test_report_names_the_sample_method)
from test_text_numbers import bad_number_tables, check_bad_number

SHOP = ["CREATE SCHEMA shop", "CREATE SCHEMA archive", """
CREATE TABLE shop.customers (customer_id int CONSTRAINT pk_c PRIMARY KEY, name nvarchar(50) NOT NULL, zip varchar(10), vip bit,
                             ref uniqueidentifier, photo varbinary(max));
CREATE TABLE shop.products (sku varchar(10) PRIMARY KEY, name nvarchar(50));
CREATE TABLE shop.orders (order_id int PRIMARY KEY, customer_id int, status varchar(20), total decimal(10,2),
                          created_at datetimeoffset(3), meta xml);
CREATE TABLE shop.order_items (item_id int PRIMARY KEY, order_id int, sku varchar(10), line_total money, qty int DEFAULT 1);
CREATE TABLE shop.order_tags (order_id int, tag varchar(10), PRIMARY KEY (order_id, tag));
CREATE TABLE archive.old_orders (order_id int PRIMARY KEY, customer_id int);
WITH n AS (SELECT TOP (30) ROW_NUMBER() OVER (ORDER BY (SELECT 1)) i FROM sys.all_objects)
INSERT INTO shop.customers SELECT i, CONCAT('Customer ', i), RIGHT(CONCAT('00000', i * 37), 5), IIF(i % 3 = 0, 1, 0), NEWID(),
       0x00FF FROM n;
WITH n AS (SELECT TOP (10) ROW_NUMBER() OVER (ORDER BY (SELECT 1)) i FROM sys.all_objects)
INSERT INTO shop.products SELECT RIGHT(CONCAT('000000', 100 + i), 6), CONCAT('P', i) FROM n;
WITH n AS (SELECT TOP (60) ROW_NUMBER() OVER (ORDER BY (SELECT 1)) i FROM sys.all_objects)
INSERT INTO shop.orders SELECT i, IIF(i = 5, 77, i % 30 + 1), IIF(i % 10 = 0, 'cancelled', 'paid'), 12.50,
       '2026-01-01T12:00:00+02:00', '<a>1</a>' FROM n;
WITH n AS (SELECT TOP (120) ROW_NUMBER() OVER (ORDER BY (SELECT 1)) i FROM sys.all_objects)
INSERT INTO shop.order_items SELECT i, IIF(i = 7, 999, i % 60 + 1), RIGHT(CONCAT('000000', 100 + i % 10 + 1), 6), 6.25, 1 FROM n;
WITH n AS (SELECT TOP (20) ROW_NUMBER() OVER (ORDER BY (SELECT 1)) i FROM sys.all_objects)
INSERT INTO shop.order_tags SELECT i, CONCAT('tag', i % 3) FROM n;
WITH n AS (SELECT TOP (5) ROW_NUMBER() OVER (ORDER BY (SELECT 1)) i FROM sys.all_objects)
INSERT INTO archive.old_orders SELECT i, i % 30 + 1 FROM n;
ALTER TABLE shop.orders WITH NOCHECK ADD CONSTRAINT orders_customer_fk FOREIGN KEY (customer_id)
      REFERENCES shop.customers (customer_id);
EXEC sp_addextendedproperty 'MS_Description', N'Everyone who bought something', 'SCHEMA', 'shop', 'TABLE', 'customers';
EXEC sp_addextendedproperty 'MS_Description', N'Postal code', 'SCHEMA', 'shop', 'TABLE', 'customers', 'COLUMN', 'zip';
""", "CREATE VIEW shop.big_orders AS SELECT * FROM shop.orders WHERE total > 100"]

# names that need quoting, and one column of every type that needs care
ODD = ["CREATE SCHEMA [my schema]", """
CREATE TABLE [my schema].[Order] ([Order Id] int PRIMARY KEY, [select] nvarchar(30), [a]]b] int);
CREATE TABLE [my schema].[Order Details] ([Line] int PRIMARY KEY, [Order Id] int REFERENCES [my schema].[Order], [100%] int);
INSERT INTO [my schema].[Order] VALUES (1, N'Åse "Ø"', 1), (2, N'O''Hara, [x]', 2), (3, N'北京', NULL);
INSERT INTO [my schema].[Order Details] VALUES (1, 1, 1), (2, 2, 2), (3, 3, 3), (4, 3, 4);
CREATE TABLE types (type_id int IDENTITY PRIMARY KEY, b bit, m money, f float, r real, d date, dt datetime, dt2 datetime2(7),
  o datetimeoffset, t time(3), g uniqueidentifier, x xml, v sql_variant, h hierarchyid, geo geography, bin varbinary(8),
  img image, txt ntext, rv rowversion, c char(8), big decimal(38,0), twice AS (type_id * 2), alias sysname);
INSERT INTO types (b, m, f, r, d, dt, dt2, o, t, g, x, v, h, geo, bin, img, txt, c, big, alias) VALUES
 (1, 1234567.8901, 1e20, 0.1, '2024-02-29', '2024-02-29T23:59:59.997', '2024-02-29T23:59:59.1234567', '2024-03-01T01:30:00+02:00',
  '13:14:15.678', '6F9619FF-8B86-D011-B42D-00C04FC964FF', '<a b="1">x</a>', CAST(5 AS int), '/1/2/', geography::Point(59.9, 10.7, 4326),
  0xDEADBEEF, 0x01, N'long text', 'ab', 12345678901234567890123456789012345678, 'x'),
 (0, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'cd', NULL, 'y');
CREATE TABLE codes (code varchar(10) COLLATE Latin1_General_CI_AS PRIMARY KEY, label varchar(20));
CREATE TABLE uses_code (use_id int PRIMARY KEY, code varchar(10) COLLATE Latin1_General_CI_AS REFERENCES codes);
INSERT INTO codes VALUES ('ABC', 'one'), ('DEF', 'two');
INSERT INTO uses_code VALUES (1, 'abc'), (2, 'ABC '), (3, 'Def'), (4, 'DEF');
CREATE TABLE price (price_id int PRIMARY KEY, amount int, a datetime2 GENERATED ALWAYS AS ROW START HIDDEN,
  z datetime2 GENERATED ALWAYS AS ROW END HIDDEN, PERIOD FOR SYSTEM_TIME (a, z))
  WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.price_history));
INSERT INTO price (price_id, amount) VALUES (1, 5), (2, 6);
UPDATE price SET amount = 7 WHERE price_id = 1;
"""]


TYPES = {int: "int", float: "decimal(14, 4)", str: "nvarchar(200)", dt.date: "date"}


def asking(con):
    """What runs a query and gives its rows."""
    def run(sql):
        with con.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()

    return run


class Admin:
    """The admin login of the test server: makes databases with a reader each, and drops them again."""

    def __init__(self):
        self.url = admin_url("sqlserver")
        if not self.url:
            no_server("no SQL Server test server: set RP_TEST_SQLSERVER_URL")
        self.made: list[tuple[str, str]] = []
        self.con = self.connect("master")

    def connect(self, database: str, **more):
        import pymssql

        u = parse_url(self.url)
        return pymssql.connect(server=u.host, port=str(u.port), user=u.user, password=u.password, database=database,
                               autocommit=True, **more)

    def run(self, con, *statements):
        with con.cursor() as cur:
            for s in statements:
                cur.execute(s)

    def database(self, statements, options: str = "") -> dict:
        tag = secrets.token_hex(4)
        db, user = f"rp_test_{tag}", f"rp_reader_{tag}"
        self.made.append((db, user))
        quoted = PASSWORD.replace("'", "''")
        self.run(self.con, f"CREATE DATABASE {db}", *([f"ALTER DATABASE {db} SET {options}"] if options else []),
                 f"CREATE LOGIN {user} WITH PASSWORD = '{quoted}', CHECK_POLICY = OFF")
        con = self.connect(db)
        self.run(con, *statements, f"CREATE USER {user} FOR LOGIN {user}", f"GRANT SELECT TO {user}",
                 f"GRANT VIEW DEFINITION TO {user}")
        con.close()
        return {"url": _reader_url(self.url, "sqlserver", user, db), "db": db, "user": user}

    @contextmanager
    def tables(self, statements):
        """A database with these tables: its address for the reader, and what runs SQL in it."""
        db = self.database(statements)
        con = self.connect(db["db"])
        try:
            yield db["url"], asking(con)
        finally:
            con.close()

    def drop(self, db: str, user: str) -> None:
        self.run(self.con, f"ALTER DATABASE {db} SET SINGLE_USER WITH ROLLBACK IMMEDIATE", f"DROP DATABASE {db}",
                 f"DROP LOGIN {user}")


@pytest.fixture(scope="module")
def admin():
    a = Admin()
    yield a
    import pymssql

    failed = []
    for db, user in a.made:
        try:
            a.drop(db, user)
        except pymssql.Error as exc:
            failed.append(f"{db}: {exc}")
    a.con.close()
    assert not failed, failed


@pytest.fixture(scope="module")
def ms(admin):
    return admin.database(SHOP)


@pytest.fixture(scope="module")
def odd(admin):
    return admin.database(ODD)


@pytest.fixture(scope="module")
def big_database(admin):
    accounts, events, refs, uses, notes = test_sampling.rows()

    def values(table, rows):
        def lit(v):
            return str(v) if isinstance(v, int) else "'" + v.replace("'", "''") + "'"

        return [f"INSERT INTO {table} VALUES " + ", ".join("(" + ", ".join(map(lit, r)) + ")" for r in rows[i:i + 1000])
                for i in range(0, len(rows), 1000)]

    return admin.database(["""
        CREATE TABLE accounts (account_id int PRIMARY KEY, name varchar(40));
        CREATE TABLE events (event_id int PRIMARY KEY, account_id int, amount decimal(10,2));
        CREATE TABLE refs (ref_code int, label varchar(20));
        CREATE TABLE uses (use_id int PRIMARY KEY, ref_code int);
        CREATE TABLE notes (note_code varchar(10) PRIMARY KEY, body varchar(40));
        CREATE TABLE lines (order_no int, line_no int, qty int, PRIMARY KEY (order_no, line_no));
        CREATE TABLE line_events (event_id int PRIMARY KEY, order_no int, line_no int);
        CREATE TABLE balances (month_no int, branch_no int, amount int, PRIMARY KEY (month_no, branch_no), INDEX by_branch (branch_no));
        CREATE TABLE branch_visits (visit_id int PRIMARY KEY, branch_no int);
        CREATE TABLE note_uses (use_id int PRIMARY KEY, note_code varchar(10))""",
                           *values("accounts", accounts), *values("events", events), *values("refs", refs),
                           *values("uses", uses), *values("notes", notes), *values("lines", test_sampling.LINES),
                           *values("line_events", test_sampling.LINE_EVENTS), *values("balances", test_sampling.BALANCES),
                           *values("branch_visits", test_sampling.BRANCH_VISITS), *values("note_uses", test_sampling.NOTE_USES),
                           "ALTER TABLE line_events WITH NOCHECK ADD FOREIGN KEY (order_no, line_no) REFERENCES lines"])


@pytest.fixture
def big(big_database):
    return big_database["url"]


# ---------------------------------------------------------------- what every engine must do

def test_profile(ms):
    p = profile(ms["url"], schema="shop")
    d = _check_shop(p, "SQL Server")
    assert d["source"]["kind"] == "sqlserver" and d["source"]["name"] == ms["db"]
    cols = {(t["name"], c["name"]): c for t in d["tables"] for c in t["columns"]}
    assert cols["customers", "vip"]["type"] == "boolean" and cols["customers", "ref"]["storage"] == "VARCHAR"
    assert cols["customers", "name"]["declared_type"] == "nvarchar(50)"
    assert cols["orders", "total"]["declared_type"] == "decimal(10,2)"
    assert cols["orders", "created_at"]["type"] == "timestamp" and "10:00:00" in cols["orders", "created_at"]["min"]  # UTC


def test_documentation_and_charts(ms, tmp_path):
    check_documentation_and_charts(ms["url"], tmp_path, "shop")


def test_schemas(ms):
    names = {t["name"] for t in profile(ms["url"]).data["tables"]}
    assert "shop.orders" in names and "archive.old_orders" in names and not [n for n in names if n.startswith("sys")]
    assert [t["name"] for t in profile(ms["url"], schema="ARCHIVE").data["tables"]] == ["old_orders"]
    with pytest.raises(InputError, match="no tables in nope"):
        profile(ms["url"], schema="nope")


def test_every_sql_in_the_report_runs_on_the_server(ms, admin):
    checks = [{"unique": "orders.status"}, {"length": "orders.status", "max": 2}, {"never_empty": "orders.meta", "allow": 0},
              {"between": "orders.created_at", "max": "2020-01-01"}, {"one_of": "customers.vip", "values": [True]},
              {"unique": "orders.(customer_id, status)"}, {"matches": "orders.status", "pattern": "x+"},
              {"compare": "order_items.qty > order_items.line_total"}, {"newest": "orders.created_at", "max_age_days": 1}]
    d = profile(ms["url"], schema="shop", checks=checks).data
    con = admin.connect(ms["db"])
    try:
        ran = 0
        for sql, rows in [(c["sql"], None if c["kind"] == "unique" else c["exceptions"]) for c in d["checks"]] + \
                [(l["health"]["orphans"]["sql"], l["health"]["orphans"]["rows"]) for l in d["links"] if l["health"]] + \
                [(r["sql"], None) for r in d["rules"]]:
            if sql:
                with con.cursor() as cur:
                    cur.execute(sql)
                    got = len(cur.fetchall())
                assert rows is None or got == rows, sql
                ran += 1
        assert ran >= 9
    finally:
        con.close()
    assert next(c for c in d["checks"] if c["kind"] == "matches")["sql"] is None  # it has no regular expressions


def test_text_dates(admin):
    with admin.tables(text_date_tables(zone="DATETIMEOFFSET", time="DATETIME2")) as (url, run):
        check_text_dates(url, run)


@pytest.mark.parametrize("time, time_as", [("DATETIME2", "'{}'"), ("DATETIMEOFFSET", "'{} +00:00'")])
def test_the_sql_lists_the_counted_rows(admin, tmp_path, date_config, time, time_as):
    with admin.tables(mixed_date_tables(time, time_as=time_as)) as (url, run):
        check_counts(with_files(tmp_path / "rows", url, config=date_config), run)


def test_words_that_need_quotes(admin):
    assert {"user", "percent"} <= refused(asking(admin.con), known_words(), lambda w: f"[{w}]") <= RESERVED_MORE


@pytest.mark.parametrize("time, time_as", [("datetime2", "'{}'"), ("datetimeoffset", "'{} +00:00'")])
def test_the_conditions_of_the_user(admin, tmp_path, time, time_as):
    types = {"K": "int", "N": "decimal(10, 2)", "D": "date", "T": time, "S": "varchar(20)", "B": "bit"}
    with admin.tables(named_table(types, lambda x: f"[{x}]", time=time_as)) as (url, run):
        check_named(profile(url, config=named_checks(tmp_path)), run)


def test_a_number_that_is_none(admin):
    with admin.tables(table_statements(bad_number_tables(), TYPES)) as (url, run):
        check_bad_number(profile(url, config=False), run)


def test_numbers_that_are_kept_as_text(admin, tmp_path):
    with admin.tables(table_statements(text_numbers(), TYPES)) as (url, run):
        check_text_numbers(with_files(tmp_path / "rows", url, config=text_number_checks(tmp_path)), run)


@pytest.mark.parametrize("what", list(COUNTED))
def test_the_sql_of_every_check_lists_the_counted_rows(admin, tmp_path, monkeypatch, what):
    tables, keys, check = COUNTED[what]
    with admin.tables(table_statements(tables(), TYPES, keys=keys, text="N'{}'")) as (url, run):
        check(with_files(tmp_path, url), run)
        if what == "values":
            few_rows(tmp_path / "few", url, monkeypatch)
        if what == "parts":  # the orders are looked up on the server
            check(profile(url, sample=PART_READ), run)


def test_session_that_is_gone(admin, monkeypatch, tmp_path):
    db = admin.database(table_statements(archive_shop(), TYPES, keys=True, text="N'{}'"))
    check_lost_session(db["url"], monkeypatch, tmp_path)


def test_data_moved_from_files(admin, tmp_path):
    db = admin.database(table_statements(moved_tables(), TYPES, text="N'{}'"))
    con = admin.connect(db["db"])
    try:
        check_moved(tmp_path, db["url"], lambda sql: admin.run(con, sql))
    finally:
        con.close()


def test_password_never_shown(ms, tmp_path, capsys, monkeypatch):
    check_password_never_shown(ms["url"], "shop", tmp_path, capsys, monkeypatch)


def test_big_tables_need_sample_or_full(ms):
    with pytest.raises(InputError, match=r"larger than 50 rows.*order_items \(about 120 rows\).*--sample N.*--full"):
        profile(ms["url"], schema="shop", max_rows=50)
    d = profile(ms["url"], schema="shop", sample=40).data
    jsonschema.validate(d, schema())
    t = {t["name"]: t for t in d["tables"]}
    assert t["order_items"]["rows"] == 40 and t["products"]["sample"] is None


# ---------------------------------------------------------------- names and types

def test_odd_names_and_types(odd):
    d = profile(odd["url"]).data
    jsonschema.validate(d, schema())
    tables = {t["name"]: t for t in d["tables"]}
    assert {"my schema.Order", "my schema.Order Details", "dbo.types", "dbo.price"} <= set(tables)
    assert "dbo.price_history" not in tables
    assert any("history of a temporal table" in s["reason"] for s in d["skipped"])
    link = next(l for l in d["links"] if l["id"] == "my schema.Order Details.Order Id -> my schema.Order.Order Id")
    assert link["status"] == "declared" and link["health"]["orphans"]["rows"] == 0
    cols = {c["name"]: c for c in tables["my schema.Order"]["columns"]}
    assert set(cols) == {"Order Id", "select", "a]b"} and cols["select"]["distinct"] == 3
    c = {c["name"]: c for c in tables["dbo.types"]["columns"]}
    assert c["d"]["min"] == "2024-02-29" and c["o"]["min"].startswith("2024-02-29T23:30:00")
    assert c["dt2"]["min"].startswith("2024-02-29T23:59:59.123456") and c["m"]["max"] == 1234567.8901
    assert c["x"]["type"] == "text" and c["rv"]["declared_type"] == "rowversion" and c["bin"]["type"] == "other"
    assert c["alias"]["declared_type"] == "nvarchar(128)" and c["twice"]["max"] == 4
    assert [x["name"] for x in tables["dbo.price"]["columns"]] == ["price_id", "amount"]  # hidden period columns stay out
    assert {n: str(c[n]["min"]) for n in ("g", "h", "geo", "v", "c")} == {
        "g": "6f9619ff-8b86-d011-b42d-00c04fc964ff", "h": "/1/2/", "geo": "POINT (10.7 59.9)", "v": "5", "c": "ab"}
    assert str(c["big"]["max"]) == "12345678901234567890123456789012345678"


@pytest.mark.parametrize("sample", [None, 1])
def test_a_link_the_server_accepts_is_never_broken(odd, sample):
    """'abc' and 'ABC ' are the same value for this column, so its declared foreign key holds."""
    d = profile(odd["url"], schema="dbo", sample=sample).data
    o = next(l for l in d["links"] if l["id"] == "uses_code.code -> codes.code")["health"]["orphans"]
    assert o["rows"] == 0 and o.get("checked", True)


# ---------------------------------------------------------------- nothing is written, and a time limit

def _fingerprint(con, tables) -> list:
    """Every row, every object, and how often the server has seen its tables written to."""
    with con.cursor() as cur:
        out = []
        for t in tables:
            cur.execute(f"SELECT COUNT_BIG(*), CHECKSUM_AGG(BINARY_CHECKSUM(*)) FROM {t}")
            out.append(cur.fetchall())
        cur.execute("SELECT name, modify_date FROM sys.objects ORDER BY object_id")
        out.append(cur.fetchall())
        cur.execute("SELECT object_id, index_id, user_updates, last_user_update FROM sys.dm_db_index_usage_stats "
                    "WHERE database_id = DB_ID() AND object_id > 100 AND user_updates > 0 ORDER BY 1, 2")
        out.append(cur.fetchall())
        return out


def test_nothing_is_written_and_only_select_is_sent(ms, admin, monkeypatch):
    import pymssql

    sent = []

    class Listening:
        """A connection or cursor that writes down every statement."""

        def __init__(self, real):
            self._real = real

        def __getattr__(self, name):
            return getattr(self._real, name)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._real.close()

        def cursor(self):
            return Listening(self._real.cursor())

        def execute(self, sql, *args):
            sent.append(sql)
            return self._real.execute(sql, *args)

    tables = ["shop.customers", "shop.products", "shop.order_items", "shop.order_tags", "archive.old_orders"]
    con = admin.connect(ms["db"])
    try:
        before = _fingerprint(con, tables)
        connect = pymssql.connect
        monkeypatch.setattr(pymssql, "connect", lambda **how: Listening(connect(**how)))
        profile(ms["url"], checks=[{"unique": "shop.orders.order_id"}])
        profile(ms["url"], sample=20, sample_method="random")
        monkeypatch.undo()
        assert _fingerprint(con, tables) == before
    finally:
        con.close()
    assert len(sent) > 20
    for sql in sent:
        assert sql.strip().startswith(("SELECT", "SET LOCK_TIMEOUT", "SET DEADLOCK_PRIORITY", "SET TRANSACTION ISOLATION")), sql


def test_a_reader_without_any_write_right_can_profile(ms):
    """The runs above used this login; here it is shown that it may not write."""
    import pymssql

    u = parse_url(ms["url"])
    con = pymssql.connect(server=u.host, port=str(u.port), user=u.user, password=u.password, database=u.database)
    try:
        for sql in ("CREATE TABLE x (a int)", "INSERT INTO shop.products VALUES ('x', 'y')", "DELETE FROM shop.orders"):
            with con.cursor() as cur, pytest.raises(pymssql.Error, match="(?i)permission.*denied"):
                cur.execute(sql)
    finally:
        con.close()


def test_time_limit(big):
    _, srv = open_server(big, DbOptions(timeout=1))
    try:
        slow = "SELECT COUNT_BIG(*) FROM accounts a CROSS JOIN accounts b CROSS JOIN accounts c WHERE a.name <> b.name"
        start = time.monotonic()
        with pytest.raises(srv.errors):
            srv.one(slow)
        assert time.monotonic() - start < 10
        srv.recover()
        assert srv.one("SELECT 1")[0] == 1  # and the next table can be read
    finally:
        srv.close()


# ---------------------------------------------------------------- writers are never held up

MODES = {"SNAPSHOT": "ALLOW_SNAPSHOT_ISOLATION ON", "READ COMMITTED": "READ_COMMITTED_SNAPSHOT ON", "READ UNCOMMITTED": ""}
WIDE = ["CREATE TABLE wide (wide_id int PRIMARY KEY, amount int, filler varchar(4000))", """
WITH n AS (SELECT TOP (14000) ROW_NUMBER() OVER (ORDER BY (SELECT 1)) i FROM sys.all_objects a CROSS JOIN sys.all_objects b)
INSERT INTO wide SELECT i, 1, REPLICATE('x', 4000) FROM n"""]


def _update_everything(admin, db) -> str:
    """Another session changes every row, and waits at most 3 seconds for a lock."""
    import pymssql

    con = admin.connect(db)
    try:
        with con.cursor() as cur:
            cur.execute("SET LOCK_TIMEOUT 3000")
            cur.execute("UPDATE wide SET amount = amount + 1")
        return "written"
    except pymssql.Error as exc:
        return f"held up: {exc.args[0]}"
    finally:
        con.close()


@pytest.mark.parametrize("isolation", list(MODES))
def test_reading_does_not_hold_up_a_writer(admin, isolation):
    db = admin.database(WIDE, MODES[isolation])
    _, srv = open_server(db["url"], DbOptions())
    try:
        assert srv.isolation == isolation and bool(srv.notes) == (isolation == "READ UNCOMMITTED")
        rel = next(r for r, _ in srv.relations(None) if r.name == "wide")
        rows = srv.stream(rel, None)
        next(rows)  # most of a 56 MB table is read, and the statement is still open
        assert _update_everything(admin, db["db"]) == "written"
        for _ in rows:
            pass
        # the reader is not held up either, while a change is waiting to be committed
        writer = admin.connect(db["db"])
        admin.run(writer, "BEGIN TRANSACTION", "UPDATE wide SET amount = 0")
        start = time.monotonic()
        d = profile(db["url"], sample=500).data
        assert d["tables"][0]["rows"] == 500 and time.monotonic() - start < 20
        assert any("without locks" in f["message"] for f in d["findings"]) == (isolation == "READ UNCOMMITTED")
        admin.run(writer, "ROLLBACK")
        writer.close()
    finally:
        srv.close()


def test_the_default_isolation_would_hold_up_a_writer(admin):
    """The same reading at SQL Server's default level does hold the writer up, so the test above proves something.
    Locks are held only on the page being sent, so a single attempt can miss it: one that is held up is enough."""
    db = admin.database(WIDE)
    seen = []
    while len(seen) < 6 and "held up: 1222" not in seen:
        _, srv = open_server(db["url"], DbOptions())
        try:
            srv._set("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            rel = next(r for r, _ in srv.relations(None) if r.name == "wide")
            rows = srv.stream(rel, None)
            next(rows)
            seen.append(_update_everything(admin, db["db"]))
            rows.close()
        finally:
            srv.close()
    assert "held up: 1222" in seen, seen


def test_a_whole_run_next_to_a_busy_writer(admin):
    db = admin.database(WIDE)
    stop, waits = threading.Event(), []

    def write():
        con = admin.connect(db["db"])
        with con.cursor() as cur:
            cur.execute("SET LOCK_TIMEOUT 5000")
            i = 0
            while not stop.is_set():
                i = i % 14000 + 1
                start = time.monotonic()
                cur.execute(f"UPDATE wide SET amount = {i} WHERE wide_id = {i}")
                waits.append(time.monotonic() - start)
        con.close()

    t = threading.Thread(target=write)
    t.start()
    try:
        profile(db["url"])
    finally:
        stop.set()
        t.join()
    assert len(waits) > 50 and max(waits) < 3, (len(waits), max(waits))
