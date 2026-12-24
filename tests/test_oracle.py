"""Oracle, against a real server, in thin mode (no Oracle client).

The admin URL comes from RP_TEST_ORACLE_URL (in GitHub Actions, a container) or dbservers/test-urls.json; the admin only
needs to create users and pass on the rights to log in and to create tables. Every test schema is new and read by a user
that may only SELECT.
"""

from __future__ import annotations

import re
import secrets
import time

import jsonschema
import pytest

from relational_profiler import profile
from relational_profiler.dbsource import DbOptions, open_server, parse_url
from relational_profiler.loader import InputError

import test_sampling
from test_databases import (PASSWORD, _check_shop, _reader_url, admin_url, check_documentation_and_charts,
                            check_password_never_shown, check_text_dates, no_server, text_date_tables)
from test_result import schema
from test_sql_rows import check_counts, mixed_date_tables
from test_sampling import (test_composite_orphans_found_when_the_parent_is_sampled,  # noqa: F401 - run here too
                           test_orphans_found_when_the_parent_is_sampled, test_orphans_out_with_a_sampled_parent,
                           test_parent_key_without_an_index_is_not_scanned, test_random_sample,
                           test_report_names_the_sample_method)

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
                            ("lines", test_sampling.LINES), ("line_events", test_sampling.LINE_EVENTS)):
            marks = ", ".join(f":{i + 1}" for i in range(len(rows[0])))
            cur.executemany(f'INSERT INTO "{table}" VALUES ({marks})', rows)
        cur.execute('ALTER TABLE "line_events" ADD FOREIGN KEY ("order_no", "line_no") REFERENCES "lines" ENABLE NOVALIDATE')

    return admin.schema("""
        CREATE TABLE "accounts" ("account_id" NUMBER(10) PRIMARY KEY, "name" VARCHAR2(40));
        CREATE TABLE "events" ("event_id" NUMBER(10) PRIMARY KEY, "account_id" NUMBER(10), "amount" NUMBER(10,2));
        CREATE TABLE "refs" ("ref_code" NUMBER(10), "label" VARCHAR2(20));
        CREATE TABLE "uses" ("use_id" NUMBER(10) PRIMARY KEY, "ref_code" NUMBER(10));
        CREATE TABLE "notes" ("note_code" VARCHAR2(10) PRIMARY KEY, "body" VARCHAR2(40));
        CREATE TABLE "lines" ("order_no" NUMBER(10), "line_no" NUMBER(10), "qty" NUMBER(10), PRIMARY KEY ("order_no", "line_no"));
        CREATE TABLE "line_events" ("event_id" NUMBER(10) PRIMARY KEY, "order_no" NUMBER(10), "line_no" NUMBER(10))""", fill)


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
    db = admin.schema(";\n".join(text_date_tables("VARCHAR2(40)", date="DATE '{}'", stamp="TIMESTAMP '{}'",
                                                      zone="TIMESTAMP WITH TIME ZONE")))
    con = admin.connect(db["url"])
    with con.cursor() as cur:
        cur.execute("ALTER SESSION SET TIME_ZONE = 'America/New_York'")

    def run(sql):
        with con.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()

    try:
        check_text_dates(db["url"], run)
    finally:
        con.close()


@pytest.mark.parametrize("time, time_as", [("TIMESTAMP", "TIMESTAMP '{}'"), ("TIMESTAMP WITH TIME ZONE", "TIMESTAMP '{} +00:00'")])
def test_the_sql_lists_the_counted_rows(admin, date_config, time, time_as):
    names = re.sub(r"\b(orders|customers)\.\w+", lambda m: m[0].upper(), date_config.read_text(encoding="utf-8"))
    date_config.write_text(names, encoding="utf-8")
    db = admin.schema(";\n".join(mixed_date_tables(time, day_as="DATE '{}'", time_as=time_as, rows_at_once=1)))
    con = admin.connect(db["owner_url"])

    def run(sql):
        with con.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()

    try:
        with con.cursor() as cur:
            cur.execute("ALTER SESSION SET TIME_ZONE = 'America/New_York'")
        check_counts(profile(db["url"], config=date_config), run)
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
    assert t["rows"] == 50 and t["estimated_rows"] == 500 and t["sample"]["method"] == "random"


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
