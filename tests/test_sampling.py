"""Sampled tables on real servers: --sample-method random, and orphan checks when the parent was read as a sample.

The child's values are looked up in the parent key on the server, through its index, so the orphans planted below are
found although almost none of the parent rows were read. Servers as in test_databases.py.
"""

from __future__ import annotations

import secrets

import jsonschema
import pytest

from relational_profiler import profile

from test_databases import PASSWORD, _reader_url, admin_url, no_server, parse_url
from test_result import schema

ACCOUNTS, EVENTS, REFS, USES, NOTES = 50_000, 20_000, 30_000, 5_000, 3_000
SAMPLE = 2_000
ORPHAN_IDS = (900_001, 900_002)  # planted on events 1, 2 and 3: in the first rows read


def rows():
    """The same data for every engine."""
    accounts = [(i, f"Account {i}") for i in range(1, ACCOUNTS + 1)]
    events = []
    for i in range(1, EVENTS + 1):
        acc = ORPHAN_IDS[0] if i in (1, 3) else ORPHAN_IDS[1] if i == 2 else (i * 7919) % ACCOUNTS + 1
        events.append((i, acc, f"{i % 100}.50"))
    refs = [(i * 3, f"R{i}") for i in range(1, REFS + 1)]  # unique codes, but no key and no index
    uses = [(i, (i * 13) % REFS * 3 + 3) for i in range(1, USES + 1)]
    notes = [(f"N-{i:05d}", f"text {i}") for i in range(1, NOTES + 1)]  # a text primary key
    return accounts, events, refs, uses, notes


LINES = [(o, n, 1) for o in range(1, 10_001) for n in (1, 2, 3)]  # key (order_no, line_no), 30,000 rows
# 1,500 rows: read in full (under the sample size), so the orphan (99999, 1) is always among the rows read. ("The
# first N rows" of a big table are not always the oldest: MySQL may return them in the order of an index.)
LINE_EVENTS = [(1, 99_999, 1)] + [(i, (i * 37) % 10_000 + 1, i % 3 + 1) for i in range(2, 1_501)]
# a balance for each branch, month after month: in the first rows, each branch is there once. Key (month_no, branch_no), and an index on branch_no
BALANCES = [(m, b, b * 3 % 97 + m) for m in range(1, 13) for b in range(1, 2_501)]
BRANCH_VISITS = [(i, i * 31 % 2_500 + 1) for i in range(1, 1_501)]
NOTE_USES = [(i, "" if i % 50 == 0 else "N-99999" if i == 7 else f"N-{i * 11 % NOTES + 1:05d}") for i in range(1, 1_501)]
MORE = {"lines": LINES, "line_events": LINE_EVENTS, "balances": BALANCES, "branch_visits": BRANCH_VISITS, "note_uses": NOTE_USES}


# ---------------------------------------------------------------- fixtures

def make_pg():
    admin = admin_url("postgresql")
    if not admin:
        no_server("no PostgreSQL test server: run `python scripts/test_servers.py start` or set RP_TEST_POSTGRES_URL")
    import psycopg

    tag = secrets.token_hex(4)
    db, user = f"rp_big_{tag}", f"rp_bigreader_{tag}"
    with psycopg.connect(admin, autocommit=True) as con:
        con.execute(f"CREATE ROLE {user} LOGIN PASSWORD '{PASSWORD.replace(chr(39), chr(39) * 2)}'")
        con.execute(f"CREATE DATABASE {db}")
    accounts, events, refs, uses, notes = rows()
    with psycopg.connect(admin.rsplit("/", 1)[0] + f"/{db}", autocommit=True) as con:
        con.execute("CREATE TABLE accounts (account_id integer PRIMARY KEY, name text)")
        con.execute("CREATE TABLE events (event_id integer PRIMARY KEY, account_id integer, amount numeric(10,2))")
        con.execute("CREATE TABLE refs (ref_code integer, label text)")  # no key, no index
        con.execute("CREATE TABLE uses (use_id integer PRIMARY KEY, ref_code integer)")
        con.execute("CREATE TABLE notes (note_code text PRIMARY KEY, body text)")
        con.execute("CREATE TABLE lines (order_no integer, line_no integer, qty integer, PRIMARY KEY (order_no, line_no))")
        con.execute("CREATE TABLE line_events (event_id integer PRIMARY KEY, order_no integer, line_no integer)")
        con.execute("CREATE TABLE balances (month_no integer, branch_no integer, amount integer, PRIMARY KEY (month_no, branch_no))")
        con.execute("CREATE INDEX ON balances (branch_no)")
        con.execute("CREATE TABLE branch_visits (visit_id integer PRIMARY KEY, branch_no integer)")
        con.execute("CREATE TABLE note_uses (use_id integer PRIMARY KEY, note_code text)")
        with con.cursor() as cur:
            for table, data in (("accounts", accounts), ("events", events), ("refs", refs), ("uses", uses), ("notes", notes), *MORE.items()):
                with cur.copy(f"COPY {table} FROM STDIN") as cp:
                    for r in data:
                        cp.write_row(r)
        con.execute("ALTER TABLE line_events ADD FOREIGN KEY (order_no, line_no) REFERENCES lines (order_no, line_no) "
                    "NOT VALID")
        con.execute("ANALYZE")
        con.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {user}")

    def cleanup():
        with psycopg.connect(admin, autocommit=True) as con:
            con.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
            con.execute(f"DROP ROLE IF EXISTS {user}")

    return _reader_url(admin, "postgresql", user, db), cleanup


def make_my(engine: str):
    admin = admin_url(engine)
    if not admin:
        no_server(f"no {engine} test server: run `python scripts/test_servers.py start`")
    import pymysql

    u = parse_url(admin)
    tag = secrets.token_hex(4)
    db, user = f"rp_big_{tag}", f"rp_bigreader_{tag}"
    con = pymysql.connect(host=u.host, port=u.port, user=u.user, password=u.password or "", autocommit=True)
    accounts, events, refs, uses, notes = rows()
    with con.cursor() as cur:
        cur.execute(f"CREATE DATABASE {db}")
        cur.execute(f"USE {db}")
        cur.execute("CREATE TABLE accounts (account_id INT PRIMARY KEY, name VARCHAR(40))")
        cur.execute("CREATE TABLE events (event_id INT PRIMARY KEY, account_id INT, amount DECIMAL(10,2))")
        cur.execute("CREATE TABLE refs (ref_code INT, label VARCHAR(20))")
        cur.execute("CREATE TABLE uses (use_id INT PRIMARY KEY, ref_code INT)")
        cur.execute("CREATE TABLE notes (note_code VARCHAR(10) PRIMARY KEY, body VARCHAR(40))")
        cur.execute("CREATE TABLE `lines` (order_no INT, line_no INT, qty INT, PRIMARY KEY (order_no, line_no))")
        cur.execute("CREATE TABLE line_events (event_id INT PRIMARY KEY, order_no INT, line_no INT)")
        cur.execute("CREATE TABLE balances (month_no INT, branch_no INT, amount INT, PRIMARY KEY (month_no, branch_no), INDEX (branch_no))")
        cur.execute("CREATE TABLE branch_visits (visit_id INT PRIMARY KEY, branch_no INT)")
        cur.execute("CREATE TABLE note_uses (use_id INT PRIMARY KEY, note_code VARCHAR(10))")
        for table, data in (("accounts", accounts), ("events", events), ("refs", refs), ("uses", uses), ("notes", notes), *MORE.items()):
            for i in range(0, len(data), 5000):
                cur.executemany(f"INSERT INTO `{table}` VALUES ({', '.join(['%s'] * len(data[0]))})", data[i:i + 5000])
        cur.execute("SET FOREIGN_KEY_CHECKS = 0")
        cur.execute("ALTER TABLE line_events ADD FOREIGN KEY (order_no, line_no) REFERENCES `lines` (order_no, line_no)")
        cur.execute("SET FOREIGN_KEY_CHECKS = 1")
        cur.execute("ANALYZE TABLE accounts, events, refs, uses, notes, `lines`, line_events, balances, branch_visits, note_uses")
        cur.fetchall()
        cur.execute(f"CREATE USER '{user}'@'%%' IDENTIFIED BY %s", (PASSWORD,))
        cur.execute(f"GRANT SELECT ON {db}.* TO '{user}'@'%'")

    def cleanup():
        with con.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {db}")
            cur.execute(f"DROP USER IF EXISTS '{user}'@'%'")
        con.close()

    return _reader_url(admin, "mysql", user, db), cleanup


@pytest.fixture(scope="module")
def made():
    """The big databases made so far in this module, one per engine; dropped at the end."""
    created: dict = {}
    yield created
    for _url, cleanup in created.values():
        cleanup()


@pytest.fixture(params=["postgresql", "mysql", "mariadb"])
def big(request, made):
    engine = request.param
    if engine not in made:
        made[engine] = make_pg() if engine == "postgresql" else make_my(engine)
    return made[engine][0]


# ---------------------------------------------------------------- orphans when the parent is sampled

def test_orphans_found_when_the_parent_is_sampled(big):
    d = profile(big, sample=SAMPLE).data
    jsonschema.validate(d, schema())
    t = {x["name"]: x for x in d["tables"]}
    assert t["accounts"]["sample"]["rows_read"] == SAMPLE and t["events"]["sample"]["rows_read"] == SAMPLE
    assert t["accounts"]["sample"]["method"] == "first"
    links = {l["id"]: l for l in d["links"]}
    l = links["events.account_id -> accounts.account_id"]
    # found although the 2,000 accounts read hold only about 4% of the events' values: confirmed on the server
    assert l["status"] == "inferred"
    assert any(e.startswith("checked on the server:") for e in l["evidence"])
    o = l["health"]["orphans"]
    assert o["checked"] is True and o["checked_on_server"] is True  # the old code: "not checked"
    assert o["rows"] == 3 and o["distinct_values"] == 2
    assert [r["key"] for r in o["rows_by_key"]] == ["1", "2", "3"]
    # for the whole events table, from the server's own row estimate (exact on PostgreSQL after ANALYZE, close on
    # MySQL / MariaDB, whose InnoDB estimate is approximate)
    est = t["events"]["estimated_rows"]
    assert abs(est - EVENTS) <= EVENTS * 0.2
    assert o["estimated_rows"] == round(3 / SAMPLE * est)
    msg = next(f["message"] for f in d["findings"] if f.get("link") == l["id"])
    assert f"in the first 2,000 rows read of events (about {o['estimated_rows']:,} in the whole table, estimated)" in msg
    assert "accounts was read as a sample, so the values were looked up on the server" in msg
    assert l["health"]["join_coverage"]["parents_with_children"] is None  # both sides sampled: unknown


def test_parent_key_without_an_index_is_not_scanned(big, tmp_path):
    # link discovery: the candidate uses.ref_code -> refs.ref_code cannot be confirmed; the run says so
    d = profile(big, sample=SAMPLE).data
    assert any(w.startswith("uses.ref_code -> refs.ref_code: could not be checked on the server") and "--full" in w
               for w in d["warnings"])
    cfg = tmp_path / "links.yml"
    cfg.write_text("links:\n  accept:\n    - uses.ref_code -> refs.ref_code\n", encoding="utf-8")
    p = profile(big, sample=SAMPLE, config=cfg)
    d = p.data
    jsonschema.validate(d, schema())
    l = {x["id"]: x for x in d["links"]}["uses.ref_code -> refs.ref_code"]
    o = l["health"]["orphans"]
    assert o["checked"] is False and "has no index" in o["not_checked_reason"] and "--full" in o["not_checked_reason"]
    # never looks clean: no count (not 0), a CHECK in "What needs attention", counted in the summary
    assert o["rows"] is None
    engine = d["source"]["kind"]
    want = {"postgresql": 'CREATE INDEX ON "public"."refs" ("ref_code");',
            "mysql": f"CREATE INDEX `idx_refs_ref_code` ON `{big.rsplit('/', 1)[1]}`.`refs` (`ref_code`);",
            "sqlserver": "CREATE INDEX [idx_refs_ref_code] ON [dbo].[refs] ([ref_code]);",
            "oracle": f'CREATE INDEX "idx_refs_ref_code" ON "{parse_url(big).user.replace("READER", "TEST")}"."refs" ("ref_code");'
            }[engine]
    assert o["suggested_index"] == want
    f = next(x for x in d["findings"] if x.get("link") == l["id"])
    assert f["severity"] == "warning" and f["kind"] == "not_checked"
    assert f["message"].endswith(f"(a suggestion; relational-profiler never runs it): {want}")
    assert d["summary"]["links_not_checked"] == 1
    assert ">not checked<" in p.html()
    md = p.markdown()
    assert "; 1 link not checked.**" in md and "| not checked |" in md and want in md
    # strict users: --fail-on not-checked
    assert p.failures(["not-checked"]) == [f["message"]]
    from relational_profiler.cli import main

    import os
    os.environ["RP_NC_URL"] = big
    try:
        code = main(["profile", "--url-env", "RP_NC_URL", "--sample", str(SAMPLE), "--config", str(cfg),
                     "--json", str(tmp_path / "r.json"), "--fail-on", "orphans,not-checked"])
    finally:
        del os.environ["RP_NC_URL"]
    assert code == 1
    # with --full nothing is sampled and the link is checked as usual
    d = profile(big, full=True, config=cfg).data
    o = {x["id"]: x for x in d["links"]}["uses.ref_code -> refs.ref_code"]["health"]["orphans"]
    assert o.get("checked", True) is True and o["rows"] == 0


def test_orphans_out_with_a_sampled_parent(big, tmp_path):
    out = tmp_path / "orphans"
    p = profile(big, sample=SAMPLE, orphans_out=out)
    files = {f.name: f.read_text("utf-8").splitlines() for f in out.iterdir()}
    lines = files["events.account_id__accounts.account_id.csv"]
    assert len(lines) == 1 + 3  # header + the three planted rows, not every event whose account was not sampled
    assert p.data["summary"]["orphan_rows"] == 3 + 1 + 1  # and the (99999, 1) of line_events, and the N-99999 of note_uses


def test_a_column_that_is_a_key_only_in_the_sample(big):
    """The first 2,000 balances are of one month. A visit belongs to a branch, but not to a balance."""
    d = profile(big, sample=SAMPLE).data
    t = {x["name"]: x for x in d["tables"]}
    branch = next(c for c in t["balances"]["columns"] if c["name"] == "branch_no")
    assert t["balances"]["sample"]["rows_read"] == branch["distinct"] == SAMPLE and t["branch_visits"]["sample"] is None
    assert t["balances"]["primary_key"] is None and t["balances"]["composite_key"]["columns"] == ["month_no", "branch_no"]
    assert not [l["id"] for l in d["links"] if l["parent"]["table"] == "balances"]


def test_blank_keys_below_a_sampled_parent(big):
    """'' says that there is no note, here as in a table that is read in full."""
    d = profile(big, sample=SAMPLE).data
    assert next(x for x in d["tables"] if x["name"] == "notes")["sample"]["rows_read"] == SAMPLE
    l = {x["id"]: x for x in d["links"]}["note_uses.note_code -> notes.note_code"]
    assert (l["health"]["orphans"]["checked_on_server"], l["health"]["orphans"]["rows"], l["health"]["child_nulls"]) == (True, 1, 30)


# ---------------------------------------------------------------- random sampling

def test_random_sample(big):
    d = profile(big, sample=SAMPLE, sample_method="random").data
    jsonschema.validate(d, schema())
    t = {x["name"]: x for x in d["tables"]}
    acc = t["accounts"]
    assert acc["sample"]["method"] == "random" and acc["rows"] == SAMPLE
    cols = {c["name"]: c for c in acc["columns"]}
    assert int(cols["account_id"]["max"]) > 2 * SAMPLE  # not the first 2,000 ids (five blocks or so: chance decides how far they reach)
    assert int(cols["account_id"]["min"]) < ACCOUNTS / 2
    engine = d["source"]["kind"]
    if engine != "mysql":  # random pages
        assert acc["sample"]["note"].startswith(("TABLESAMPLE SYSTEM", "SAMPLE BLOCK"))
        assert t["notes"]["sample"]["method"] == "random"
    else:
        assert acc["sample"]["note"] == "random ranges of account_id"
        # no whole-number primary key: the first rows, and the report says so
        assert t["notes"]["sample"]["method"] == "first"
        assert "no whole-number primary key" in t["notes"]["sample"]["note"]
        assert any(f["kind"] == "sampled" and f["table"] == "notes" and "no whole-number primary key" in f["message"]
                   for f in d["findings"])
    l = {x["id"]: x for x in d["links"]}["events.account_id -> accounts.account_id"]
    assert l["status"] == "inferred" and l["health"]["orphans"]["checked"] is True
    # the same sample on every run
    again = profile(big, sample=SAMPLE, sample_method="random").data
    assert {x["name"]: x["rows"] for x in again["tables"]} == {x["name"]: x["rows"] for x in d["tables"]}
    assert [c for c in again["tables"] if c["name"] == "accounts"][0]["columns"][0]["max"] == cols["account_id"]["max"]


def test_report_names_the_sample_method(big):
    p = profile(big, sample=SAMPLE, sample_method="random")
    page = p.html()
    assert "(a random sample of about" in page
    assert "looked up in accounts.account_id on the server" in page


def test_composite_orphans_found_when_the_parent_is_sampled(big):
    """A declared foreign key of two columns into a sampled table: the combinations are looked up on the server
    through the parent's two-column primary key, and the orphan planted in the first row is found."""
    d = profile(big, sample=SAMPLE).data
    jsonschema.validate(d, schema())
    t = {x["name"]: x for x in d["tables"]}
    assert t["lines"]["sample"] is not None and t["line_events"]["sample"] is None
    assert t["lines"]["composite_key"]["columns"] == ["order_no", "line_no"]
    l = {x["id"]: x for x in d["links"]}["line_events.(order_no, line_no) -> lines.(order_no, line_no)"]
    assert l["status"] == "declared"
    o = l["health"]["orphans"]
    assert o["checked"] is not False and o["checked_on_server"] is True
    assert o["rows"] == 1 and o["rows_by_key"] == [{"key": "1", "value": "(99999, 1)"}]