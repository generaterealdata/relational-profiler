"""Oracle, against a real server, in thin mode (no Oracle client).

The admin URL comes from RP_TEST_ORACLE_URL (in GitHub Actions, a container) or dbservers/test-urls.json; the admin only
needs to create users and pass on the rights to log in and to create tables. Every test schema is new and read by a user
that may only SELECT.
"""

from __future__ import annotations

import datetime as dt
import secrets
import time
from contextlib import contextmanager

import jsonschema
import pytest

from relational_profiler import profile
from relational_profiler.dbsource import DbOptions, open_server, parse_url
from relational_profiler.loader import InputError
from relational_profiler.sqltext import RESERVED_MORE

import test_sampling
from test_databases import (PASSWORD, _check_shop, _reader_url, admin_url, check_documentation_and_charts, check_old_count,
                            check_lost_session, check_one_moment, check_password_never_shown, check_text_dates, moment_tables, no_server,
                            old_count_tables, text_date_tables)
from conftest import listed, table_statements
from test_compare_data import check_moved, moved_tables
from test_odd_sources import check_named, check_text_numbers, gap_checks, gap_table, known_words, named_checks, named_table, refused, text_number_checks, text_numbers
from test_odd_values import column
from test_parts import PART_READ, archive_shop
from test_result import schema
from test_rows_out import few_rows, read, with_files
from test_sql_rows import COUNTED, check_counts, mixed_date_tables
from test_sampling import (test_a_column_that_is_a_key_only_in_the_sample, test_blank_keys_below_a_sampled_parent,  # noqa: F401 - run here too
                           test_composite_orphans_found_when_the_parent_is_sampled,
                           test_orphans_found_when_the_parent_is_sampled, test_orphans_out_with_a_sampled_parent,
                           test_parent_key_without_an_index_is_not_scanned, test_random_sample,
                           test_report_names_the_sample_method)
from test_text_numbers import bad_number_tables, check_bad_number

# lower-case names, in quotes: the shop that every engine has
SHOP = """
CREATE TABLE "customers" ("customer_id" NUMBER(10) PRIMARY KEY, "name" VARCHAR2(50) NOT NULL, "zip" VARCHAR2(10),
                          "vip" NUMBER(1), "ref" RAW(16), "photo" BLOB);
CREATE TABLE "products" ("sku" VARCHAR2(10) PRIMARY KEY, "name" VARCHAR2(50));
CREATE TABLE "orders" ("order_id" NUMBER(10) PRIMARY KEY, "customer_id" NUMBER(10), "status" VARCHAR2(20),
                       "total" NUMBER(10,2), "created_at" TIMESTAMP WITH TIME ZONE, "meta" CLOB);
CREATE TABLE "order_items" ("item_id" NUMBER(10) PRIMARY KEY, "order_id" NUMBER(10), "sku" VARCHAR2(10),
                            "line_total" NUMBER(10,2), "qty" NUMBER DEFAULT 1);
CREATE TABLE "order_tags" ("order_id" NUMBER(10), "tag" VARCHAR2(10), PRIMARY KEY ("order_id", "tag"));
INSERT INTO "customers" SELECT LEVEL, 'Customer ' || LEVEL, LPAD(LEVEL * 37, 5, '0'), MOD(LEVEL, 2), SYS_GUID(),
       HEXTORAW('00FF') FROM DUAL CONNECT BY LEVEL <= 30;
INSERT INTO "products" SELECT LPAD(100 + LEVEL, 6, '0'), 'P' || LEVEL FROM DUAL CONNECT BY LEVEL <= 10;
INSERT INTO "orders" SELECT LEVEL, DECODE(LEVEL, 5, 77, MOD(LEVEL, 30) + 1), DECODE(MOD(LEVEL, 10), 0, 'cancelled', 'paid'),
       12.50, TIMESTAMP '2026-01-01 12:00:00 +02:00', '{"a": 1}' FROM DUAL CONNECT BY LEVEL <= 60;
INSERT INTO "order_items" SELECT LEVEL, DECODE(LEVEL, 7, 999, MOD(LEVEL, 60) + 1), LPAD(101 + MOD(LEVEL, 10), 6, '0'), 6.25, 1
       FROM DUAL CONNECT BY LEVEL <= 120;
INSERT INTO "order_tags" SELECT LEVEL, 'tag' || MOD(LEVEL, 3) FROM DUAL CONNECT BY LEVEL <= 20;
ALTER TABLE "orders" ADD CONSTRAINT orders_customer_fk FOREIGN KEY ("customer_id") REFERENCES "customers" ENABLE NOVALIDATE;
CREATE VIEW "big_orders" AS SELECT * FROM "orders" WHERE "total" > 100;
COMMENT ON TABLE "customers" IS 'Everyone who bought something';
COMMENT ON COLUMN "customers"."zip" IS 'Postal code'
"""

# ordinary upper-case names, names that need quoting, and every type that needs care
ODD = """
CREATE TABLE departments (department_id NUMBER PRIMARY KEY, name VARCHAR2(20));
CREATE TABLE employees (employee_id NUMBER PRIMARY KEY, department_id NUMBER REFERENCES departments, hired DATE, seen DATE);
INSERT INTO departments SELECT LEVEL * 10, 'D' || LEVEL FROM DUAL CONNECT BY LEVEL <= 4;
INSERT INTO employees SELECT LEVEL, MOD(LEVEL, 4) * 10 + 10, DATE '2024-01-01' + LEVEL, DATE '2024-01-01' + LEVEL / 7
       FROM DUAL CONNECT BY LEVEL <= 40;
CREATE TABLE "Order Details" ("Line" NUMBER PRIMARY KEY, "select" NVARCHAR2(30), "100%" NUMBER);
INSERT INTO "Order Details" VALUES (1, UNISTR('\\00C5se'), 1);
INSERT INTO "Order Details" VALUES (2, 'O''Hara, [x]', NULL);
CREATE TYPE point_t AS OBJECT (x NUMBER, y NUMBER);
CREATE TABLE types (type_id NUMBER PRIMARY KEY, n NUMBER, n5 NUMBER(5), n92 NUMBER(9,2), f FLOAT, bd BINARY_DOUBLE, c CHAR(8),
  nc NCHAR(4), d DATE, ts TIMESTAMP(9), tz TIMESTAMP WITH TIME ZONE, ltz TIMESTAMP WITH LOCAL TIME ZONE,
  iv INTERVAL DAY TO SECOND, ym INTERVAL YEAR TO MONTH, cl CLOB, ncl NCLOB, bl BLOB, r RAW(4), x XMLTYPE, lg LONG,
  rid ROWID, p point_t);
INSERT INTO types VALUES (1, 12345678901234567890123456789012345678, 7, 1234567.89, 0.1, 1.5E10, 'ab', 'x',
  TO_DATE('2024-02-29 23:59:59', 'YYYY-MM-DD HH24:MI:SS'), TIMESTAMP '2024-02-29 23:59:59.123456789',
  TIMESTAMP '2024-03-01 01:30:00 +02:00', TIMESTAMP '2024-03-01 01:30:00 +02:00', INTERVAL '1 02:03:04' DAY TO SECOND,
  INTERVAL '1-6' YEAR TO MONTH, 'long text', 'more', HEXTORAW('DEADBEEF'), HEXTORAW('DEADBEEF'), XMLTYPE('<a>1</a>'), 'old', NULL,
  point_t(1, 2));
INSERT INTO types (type_id, c) VALUES (2, 'cd');
CREATE TABLE codes (code CHAR(5) PRIMARY KEY, label VARCHAR2(10));
CREATE TABLE uses_code (use_id NUMBER PRIMARY KEY, code CHAR(5) REFERENCES codes);
INSERT INTO codes SELECT 'C' || LEVEL, 'x' FROM DUAL CONNECT BY LEVEL <= 30;
INSERT INTO uses_code SELECT LEVEL, 'C' || (MOD(LEVEL, 30) + 1) FROM DUAL CONNECT BY LEVEL <= 30;
CREATE GLOBAL TEMPORARY TABLE scratch (a NUMBER)
"""


TYPES = {int: "NUMBER(10)", float: "NUMBER(14, 4)", str: "VARCHAR2(200 CHAR)", dt.date: "DATE"}
TIMES = [("TIMESTAMP", "TIMESTAMP '{}'"), ("TIMESTAMP WITH TIME ZONE", "TIMESTAMP '{} +00:00'")]


def asking(con):
    """What runs a query and gives its rows."""
    def run(sql):
        with con.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall() if cur.description else []

    return run


class Admin:
    """The admin user of the test server: makes a schema and a reader for it, and drops them again."""

    def __init__(self):
        self.url = admin_url("oracle")
        if not self.url:
            no_server("no Oracle test server: set RP_TEST_ORACLE_URL")
        self.made: list[str] = []
        self.con = self.connect(self.url)

    def connect(self, url: str):
        import oracledb

        u = parse_url(url)
        return oracledb.connect(user=u.user, password=u.password, host=u.host, port=u.port, service_name=u.database)

    def run(self, con, script: str) -> None:
        with con.cursor() as cur:
            for s in script.split(";\n"):
                if s.strip():
                    cur.execute(s)
        con.commit()

    def schema(self, script: str, fill=None) -> dict:
        tag = secrets.token_hex(4).upper()
        owner, reader = f"RP_TEST_{tag}", f"RP_READER_{tag}"
        with self.con.cursor() as cur:
            for user in (owner, reader):
                cur.execute(f'CREATE USER {user} IDENTIFIED BY "{PASSWORD}" DEFAULT TABLESPACE users QUOTA UNLIMITED ON users')
                self.made.append(user)
            cur.execute(f"GRANT CREATE SESSION, CREATE TABLE, CREATE VIEW, CREATE TYPE TO {owner}")
            cur.execute(f"GRANT CREATE SESSION TO {reader}")
        owner_url = _reader_url(self.url, "oracle", owner, parse_url(self.url).database)
        con = self.connect(owner_url)
        self.run(con, script)
        with con.cursor() as cur:
            if fill:
                fill(cur)
                con.commit()
            cur.callproc("dbms_stats.gather_schema_stats", [owner])
            cur.execute("SELECT object_name FROM user_objects WHERE object_type IN ('TABLE', 'VIEW')")
            for (name,) in cur.fetchall():
                cur.execute(f'GRANT SELECT ON "{name}" TO {reader}')
        con.close()
        return {"url": owner_url.replace(owner, reader), "owner_url": owner_url, "owner": owner, "reader": reader}

    @contextmanager
    def tables(self, statements):
        """A schema with these tables: its address for the reader, and what runs SQL in it, in a session with another time zone."""
        db = self.schema(";\n".join(statements))
        con = self.connect(db["owner_url"])
        try:
            run = asking(con)
            run("ALTER SESSION SET TIME_ZONE = 'America/New_York'")
            yield db["url"], run
        finally:
            con.close()


@pytest.fixture(scope="module")
def admin():
    a = Admin()
    yield a
    import oracledb

    failed = []
    for user in a.made:
        for _ in range(10):  # a session that just ended can still count as connected
            try:
                with a.con.cursor() as cur:
                    cur.execute(f"DROP USER {user} CASCADE")
                break
            except oracledb.Error as exc:
                last = exc
                time.sleep(1)
        else:
            failed.append(f"{user}: {last}")
    a.con.close()
    assert not failed, failed


@pytest.fixture(scope="module")
def ora(admin):
    return admin.schema(SHOP)


@pytest.fixture(scope="module")
def odd(admin):
    return admin.schema(ODD)


@pytest.fixture(scope="module")
def big_schema(admin):
    accounts, events, refs, uses, notes = test_sampling.rows()

    def fill(cur):
        for table, rows in (("accounts", accounts), ("events", events), ("refs", refs), ("uses", uses), ("notes", notes),
                            ("lines", test_sampling.LINES), ("line_events", test_sampling.LINE_EVENTS), ("balances", test_sampling.BALANCES),
                            ("branch_visits", test_sampling.BRANCH_VISITS), ("note_uses", test_sampling.NOTE_USES)):
            marks = ", ".join(f":{i + 1}" for i in range(len(rows[0])))
            cur.executemany(f'INSERT INTO "{table}" VALUES ({marks})', rows)
        cur.execute('ALTER TABLE "line_events" ADD FOREIGN KEY ("order_no", "line_no") REFERENCES "lines" ENABLE NOVALIDATE')
        cur.execute('CREATE INDEX "by_branch" ON "balances" ("branch_no")')

    return admin.schema("""
        CREATE TABLE "accounts" ("account_id" NUMBER(10) PRIMARY KEY, "name" VARCHAR2(40));
        CREATE TABLE "events" ("event_id" NUMBER(10) PRIMARY KEY, "account_id" NUMBER(10), "amount" NUMBER(10,2));
        CREATE TABLE "refs" ("ref_code" NUMBER(10), "label" VARCHAR2(20));
        CREATE TABLE "uses" ("use_id" NUMBER(10) PRIMARY KEY, "ref_code" NUMBER(10));
        CREATE TABLE "notes" ("note_code" VARCHAR2(10) PRIMARY KEY, "body" VARCHAR2(40));
        CREATE TABLE "lines" ("order_no" NUMBER(10), "line_no" NUMBER(10), "qty" NUMBER(10), PRIMARY KEY ("order_no", "line_no"));
        CREATE TABLE "line_events" ("event_id" NUMBER(10) PRIMARY KEY, "order_no" NUMBER(10), "line_no" NUMBER(10));
        CREATE TABLE "balances" ("month_no" NUMBER(10), "branch_no" NUMBER(10), "amount" NUMBER(10), PRIMARY KEY ("month_no", "branch_no"));
        CREATE TABLE "branch_visits" ("visit_id" NUMBER(10) PRIMARY KEY, "branch_no" NUMBER(10));
        CREATE TABLE "note_uses" ("use_id" NUMBER(10) PRIMARY KEY, "note_code" VARCHAR2(10))""", fill)


@pytest.fixture
def big(big_schema):
    return big_schema["url"]


# ---------------------------------------------------------------- what every engine must do

def test_profile(ora):
    p = profile(ora["url"])
    d = _check_shop(p, "Oracle")
    assert d["source"]["kind"] == "oracle"
    cols = {(t["name"], c["name"]): c for t in d["tables"] for c in t["columns"]}
    assert cols["customers", "name"]["declared_type"] == "VARCHAR2(50)"
    assert cols["orders", "total"]["declared_type"] == "NUMBER(10,2)" and cols["orders", "total"]["type"] == "decimal"
    assert cols["orders", "created_at"]["type"] == "timestamp" and "10:00:00" in cols["orders", "created_at"]["min"]  # UTC
    assert cols["customers", "ref"]["distinct"] == 30 and cols["customers", "ref"]["type"] == "text"  # a GUID in RAW(16)


def test_documentation_and_charts(ora, tmp_path):
    check_documentation_and_charts(ora["url"], tmp_path)


def test_schemas(ora, odd):
    assert len(profile(ora["owner_url"], schema=ora["owner"].lower()).data["tables"]) == 5  # in capitals or not
    with pytest.raises(InputError, match="no tables in nope"):
        profile(ora["url"], schema="nope")
    names = [t["name"] for t in profile(ora["url"]).data["tables"]]
    assert "orders" in names and not [n for n in names if "SYS" in n]  # only what is not Oracle's own


def test_every_sql_in_the_report_runs_on_the_server(ora, admin):
    checks = [{"unique": "orders.status"}, {"length": "orders.status", "max": 2}, {"never_empty": "orders.meta"},
              {"between": "orders.created_at", "max": "2020-01-01"}, {"one_of": "customers.vip", "values": [1]},
              {"unique": "orders.(customer_id, status)"}, {"matches": "orders.status", "pattern": "x+"},
              {"compare": "order_items.qty > order_items.line_total"}, {"newest": "orders.created_at", "max_age_days": 1}]
    d = profile(ora["url"], checks=checks).data
    con = admin.connect(ora["url"])
    try:
        ran = 0
        for sql, rows in [(c["sql"], None if c["kind"] == "unique" else c["exceptions"]) for c in d["checks"]] + \
                [(l["health"]["orphans"]["sql"], l["health"]["orphans"]["rows"]) for l in d["links"] if l["health"]] + \
                [(r["sql"], None) for r in d["rules"]]:
            if sql:
                assert ora["owner"] in sql  # not the reader's own schema, so the name of the schema is needed
                with con.cursor() as cur:
                    cur.execute(sql.rstrip(";"))
                    got = len(cur.fetchall())
                assert rows is None or got == rows, sql
                ran += 1
        assert ran >= 9
    finally:
        con.close()


def test_text_dates(admin):
    with admin.tables(text_date_tables("VARCHAR2(40)", date="DATE '{}'", stamp="TIMESTAMP '{}'", zone="TIMESTAMP WITH TIME ZONE")) as (url, run):
        check_text_dates(url, run)


def test_words_that_need_quotes(admin):
    found = refused(asking(admin.con), known_words(), lambda w: f'"{w.upper()}"', source=" FROM dual")
    assert {"date", "number"} <= found <= RESERVED_MORE


@pytest.mark.parametrize("time, time_as", TIMES)
def test_the_conditions_of_the_user(admin, tmp_path, time, time_as):
    """'' is NULL in Oracle."""
    types = {"K": "NUMBER(10)", "N": "NUMBER(10, 2)", "D": "DATE", "T": time, "S": "VARCHAR2(20)", "B": "NUMBER(1)"}
    with admin.tables(named_table(types, day="DATE '{}'", time=time_as, rows_at_once=1)) as (url, run):
        check_named(profile(url, config=named_checks(tmp_path)), run, blank=False)


def test_a_number_that_is_none(admin):
    with admin.tables(table_statements(bad_number_tables(), TYPES, rows_at_once=1)) as (url, run):
        check_bad_number(profile(url, config=False), run)


def test_numbers_that_are_kept_as_text(admin, tmp_path):
    with admin.tables(table_statements(text_numbers(), TYPES, rows_at_once=1)) as (url, run):
        check_text_numbers(with_files(tmp_path / "rows", url, config=text_number_checks(tmp_path)), run)


@pytest.mark.parametrize("time", ["TIMESTAMP", "TIMESTAMP WITH TIME ZONE"])
def test_days_that_no_calendar_has(admin, tmp_path, time):
    """44 BC is a day for Oracle, and the last second of the year 9999 in New York is one of the year 10000 in UTC. The driver has neither, so such a table
    is read as text, and so are the rows for the files."""
    written = [f"ALTER SESSION SET NLS_{x}_FORMAT = 'SYYYY-MM-DD{more}'" for x, more in (("DATE", ""), ("TIMESTAMP", " HH24:MI:SS"), ("TIMESTAMP_TZ", " HH24:MI:SS"))]
    zone = "'-05:00'" if "ZONE" in time else "'UTC'"
    with admin.tables([*written, f"ALTER SESSION SET TIME_ZONE = {zone}", *gap_table(time, ["-0044-03-15"], ["-0044-03-15 10:00:00", "9999-12-31 23:59:59"], rows_at_once=1)]) as (url, run):
        p = with_files(tmp_path / "rows", url, config=gap_checks(tmp_path))
        assert column(p, "ORDERS", "SHIPPED")["warnings"] == ["33 values are before the year 1; read as empty"]
        seen = column(p, "ORDERS", "SEEN")
        assert seen["max"].startswith("9999-12-31") and "13 values are before the year 1; read as empty" in seen["warnings"], seen
        moved = "14 values are 9999-12-31 in another time zone, and a day later in UTC; read as 9999-12-31"
        assert (moved in seen["warnings"]) == ("ZONE" in time), seen
        listed(p, lambda sql: [()] * run(f"SELECT COUNT(*) FROM ({sql})")[0][0])  # Python has no day for them
        assert p.data["checks"][0]["exceptions"] == 21
        late = next(f for f in p.saved_rows["files"] if "shipped_2024_06_01" in f.name)
        assert "0044-03-15 BC" in {x["SHIPPED"][:13] for x in read(late)} | {x["SHIPPED"][:10] + x["SHIPPED"][-3:] for x in read(late)}, read(late)[:3]


@pytest.mark.parametrize("what", list(COUNTED))
def test_the_sql_of_every_check_lists_the_counted_rows(admin, tmp_path, monkeypatch, what):
    tables, keys, check = COUNTED[what]
    with admin.tables(table_statements(tables(), TYPES, keys=keys, day="DATE '{}'", rows_at_once=1)) as (url, run):
        check(with_files(tmp_path, url), run)
        if what == "values":
            few_rows(tmp_path / "few", url, monkeypatch)
        if what == "parts":  # the orders are looked up on the server
            check(profile(url, sample=PART_READ), run)


@pytest.mark.parametrize("time, time_as", TIMES)
def test_the_sql_lists_the_counted_rows(admin, tmp_path, date_config, time, time_as):
    with admin.tables(mixed_date_tables(time, day_as="DATE '{}'", time_as=time_as, rows_at_once=1)) as (url, run):
        check_counts(with_files(tmp_path / "rows", url, config=date_config), run)


def test_data_moved_from_files(admin, tmp_path):
    """The names of the tables and columns are in capitals now."""
    db = admin.schema(";\n".join(table_statements(moved_tables(), TYPES, day="DATE '{}'", rows_at_once=1)))
    con = admin.connect(db["owner_url"])
    try:
        check_moved(tmp_path, db["url"], lambda sql: admin.run(con, sql))
    finally:
        con.close()


def test_password_never_shown(ora, tmp_path, capsys, monkeypatch):
    check_password_never_shown(ora["url"], None, tmp_path, capsys, monkeypatch)


def test_big_tables_need_sample_or_full(ora):
    with pytest.raises(InputError, match=r"larger than 50 rows.*order_items \(about 120 rows\).*--sample N.*--full"):
        profile(ora["url"], max_rows=50)
    d = profile(ora["url"], sample=40).data
    jsonschema.validate(d, schema())
    t = {t["name"]: t for t in d["tables"]}
    assert t["order_items"]["rows"] == 40 and t["products"]["sample"] is None


def test_size_of_a_table_without_statistics(admin):
    """Oracle's own numbers can be missing: then the rows are counted, but no further than the limit."""
    import oracledb

    s = admin.schema("CREATE TABLE fresh (fresh_id NUMBER PRIMARY KEY)")
    con = admin.connect(s["owner_url"])
    with con.cursor() as cur:
        cur.execute("INSERT INTO fresh SELECT LEVEL FROM DUAL CONNECT BY LEVEL <= 500")
        con.commit()
        cur.callproc("dbms_stats.delete_table_stats", [s["owner"], "FRESH"])
    con.close()
    assert oracledb.is_thin_mode()
    with pytest.raises(InputError, match=r"FRESH \(about 101 rows\)"):
        profile(s["url"], max_rows=100)
    t, = profile(s["url"], sample=50, sample_method="random").data["tables"]
    assert t["rows"] == 50 and t["estimated_rows"] == 500 and t["sample"]["method"] == "random" or "too small" in t["sample"]["note"]


def test_tables_are_read_as_of_one_moment(admin, monkeypatch):
    s = admin.schema(";\n".join(moment_tables("NUMBER(10)")))
    con = admin.connect(s["owner_url"])
    try:
        check_one_moment(s["url"], lambda sql: admin.run(con, sql), monkeypatch)
    finally:
        con.close()


def test_session_that_is_gone(admin, monkeypatch, tmp_path):
    types = {int: "NUMBER(10)", float: "NUMBER(14, 4)", str: "VARCHAR2(200 CHAR)", dt.date: "DATE"}
    s = admin.schema(";\n".join(table_statements(archive_shop(), types, keys=True, day="DATE '{}'", rows_at_once=1)))
    check_lost_session(s["url"], monkeypatch, tmp_path)


def test_count_that_is_old(admin):
    """The statistics are gathered when the schema is made."""
    first, then = old_count_tables("NUMBER(10)", day="DATE '{}'")
    s = admin.schema(";\n".join(first))
    con = admin.connect(s["owner_url"])
    with con.cursor() as cur:
        for sql in then:
            cur.execute(sql)
        con.commit()
    con.close()
    check_old_count(s["url"])


# ---------------------------------------------------------------- names and types

def test_ordinary_and_odd_names_and_types(odd):
    d = profile(odd["url"]).data
    jsonschema.validate(d, schema())
    tables = {t["name"]: t for t in d["tables"]}
    assert set(tables) == {"DEPARTMENTS", "EMPLOYEES", "Order Details", "TYPES", "CODES", "USES_CODE"}, d["skipped"]
    link = next(l for l in d["links"] if l["child"]["table"] == "EMPLOYEES")
    assert link["id"] == "EMPLOYEES.DEPARTMENT_ID -> DEPARTMENTS.DEPARTMENT_ID" and link["status"] == "declared"
    emp = {c["name"]: c for c in tables["EMPLOYEES"]["columns"]}
    assert emp["HIRED"]["type"] == "date" and emp["SEEN"]["type"] == "timestamp"  # Oracle's DATE holds a time too
    assert [c["name"] for c in tables["Order Details"]["columns"]] == ["Line", "select", "100%"]
    c = {c["name"]: c for c in tables["TYPES"]["columns"]}
    want = {"N": "12345678901234567890123456789012345678", "N5": "7", "N92": "1234567.89", "F": "0.1", "BD": "15000000000",
            "C": "ab", "NC": "x", "D": "2024-02-29T23:59:59", "TS": "2024-02-29T23:59:59.123456", "TZ": "2024-02-29T23:30:00",
            "LTZ": "2024-02-29T23:30:00", "YM": "+01-06", "CL": "long text", "NCL": "more", "X": "<a>1</a>", "LG": "old", "P": "(point_t)"}
    assert {n: str(c[n]["min"]).strip().removesuffix(".0") for n in want} == want
    assert c["N"]["declared_type"] == "NUMBER" and c["C"]["declared_type"] == "CHAR(8)"
    assert c["R"]["type"] == "other" and c["BL"]["type"] == "other"


@pytest.mark.parametrize("sample", [None, 10])
def test_padded_codes_are_found(odd, sample):
    """CHAR(5) keys are stored with spaces at the end: they match, also when they are looked up on the server."""
    o = next(l for l in profile(odd["url"], sample=sample).data["links"] if l["id"] == "USES_CODE.CODE -> CODES.CODE")
    assert o["health"]["orphans"]["rows"] == 0 and o["health"]["orphans"].get("checked", True)


# ---------------------------------------------------------------- nothing is written, a time limit, no waiting

def _fingerprint(con) -> list:
    with con.cursor() as cur:
        cur.execute("SELECT object_name, last_ddl_time FROM user_objects ORDER BY 1")
        out = [cur.fetchall()]
        for t in ("customers", "products", "orders", "order_items", "order_tags"):
            cur.execute(f'SELECT COUNT(*), MAX(ORA_ROWSCN) FROM "{t}"')  # the change number of the last write
            out.append(cur.fetchall())
        return out


def test_nothing_is_written_and_only_select_is_sent(ora, admin, monkeypatch):
    import oracledb

    sent = []
    real = oracledb.Cursor.execute
    con = admin.connect(ora["owner_url"])
    before = _fingerprint(con)
    monkeypatch.setattr(oracledb.Cursor, "execute",
                        lambda self, sql, *a, **k: (sent.append(sql), real(self, sql, *a, **k))[1])
    profile(ora["url"], checks=[{"unique": "orders.order_id"}])
    profile(ora["url"], sample=20, sample_method="random")
    monkeypatch.undo()
    assert _fingerprint(con) == before
    con.close()
    assert len(sent) > 20
    assert all(sql.strip().startswith("SELECT") or sql == "SET TRANSACTION READ ONLY" for sql in sent)


def test_the_session_and_the_reader_cannot_write(ora):
    """The owner may write, but not in the profiler's transaction; the reader of the runs above may not write at all."""
    _, srv = open_server(ora["owner_url"], DbOptions())
    try:
        with srv.con.cursor() as cur, pytest.raises(srv.errors, match="ORA-01456"):  # may not perform insert ... READ ONLY
            cur.execute("INSERT INTO \"products\" VALUES ('x', 'y')")
    finally:
        srv.close()
    _, srv = open_server(ora["url"], DbOptions())
    try:
        for sql in (f'DELETE FROM "{ora["owner"]}"."products"', "CREATE TABLE x (a NUMBER)"):
            with srv.con.cursor() as cur, pytest.raises(srv.errors, match="ORA-01031|ORA-41900|ORA-01456"):
                cur.execute(sql)
    finally:
        srv.close()


def test_time_limit(big, big_schema):
    _, srv = open_server(big, DbOptions(timeout=1))
    try:
        a = f'"{big_schema["owner"]}"."accounts"'
        start = time.monotonic()
        with pytest.raises(srv.errors, match="DPY-4024|timeout"):
            srv.one(f'SELECT COUNT(*) FROM {a} a CROSS JOIN {a} b CROSS JOIN {a} c WHERE a."name" <> b."name"')
        assert time.monotonic() - start < 10
        srv.recover()
        assert srv.one("SELECT 1 FROM DUAL")[0] == 1  # and the next table can be read
    finally:
        srv.close()


def test_reader_and_writer_do_not_wait_for_each_other(big_schema, admin):
    _, srv = open_server(big_schema["url"], DbOptions())
    writer = admin.connect(big_schema["owner_url"])
    try:
        rel = next(r for r, _ in srv.relations(None) if r.name == "accounts")
        rows = srv.stream(rel, None)
        got = len(next(rows))
        writer.call_timeout = 5000
        with writer.cursor() as cur:
            cur.execute("UPDATE \"accounts\" SET \"name\" = 'changed'")  # not committed yet: the reader sees the old rows
            assert cur.rowcount == test_sampling.ACCOUNTS
            for batch in rows:
                got += len(batch)
                assert not any(r[1] == "changed" for r in batch)
        assert got == test_sampling.ACCOUNTS
    finally:
        writer.rollback()
        writer.close()
        srv.close()


def test_url_needs_a_service():
    with pytest.raises(InputError, match="needs the service name"):
        open_server("oracle://u:p@127.0.0.1:1", DbOptions())
