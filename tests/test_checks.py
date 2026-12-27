"""Your own checks: every kind, their options, and what may not be shown."""

from __future__ import annotations

import csv
import datetime as dt
import json
import sqlite3

import duckdb
import pytest

from conftest import write_csv, write_sqlite
from relational_profiler import profile
from relational_profiler.cli import main
from relational_profiler.loader import InputError


@pytest.fixture
def shop(folder):
    """100 orders: 3, 50 and 51 without a customer (51 only a space), 7 with an unknown status, 9 shipped before it was
    ordered, 10 with quantity 0. Codes: 2 and 4 are not three letters and a digit. customers 5 and 6 share an e-mail."""
    write_csv(folder, "customers", ["customer_id", "email", "country_code"],
              [[i, "p5@post5.no" if i == 6 else f"p{i}@post{i % 7}.no", "NO" if i % 2 else "SE"]
               for i in range(1, 31)])
    write_csv(folder, "orders",
              ["order_id", "customer_id", "status", "order_date", "shipped_date", "quantity", "code", "note"],
              [[i, None if i in (3, 50) else i % 30 + 1, "lost" if i == 7 else "paid" if i % 2 else "new",
                "2025-03-10", "2025-03-01" if i == 9 else None if i % 5 == 0 else "2025-03-12", 0 if i == 10 else i % 4 + 1,
                "ab-1" if i in (2, 4) else f"ABC{i % 10}", " " if i == 51 else "x"] for i in range(1, 101)])
    write_csv(folder, "lines", ["order_id", "line_no", "amount"],
              [[i, n, 5] for i in range(1, 21) for n in (1, 2)] + [[1, 2, 5]])
    return folder


def run(shop, *checks, **more):
    return profile(shop, checks=list(checks), config=False, **more).data["checks"]


def broken_rows(folder, r):
    """The rows its SQL finds, run by DuckDB on the same files."""
    con = duckdb.connect()
    for t in ("customers", "orders", "lines"):
        con.execute(f"CREATE TABLE {t} AS SELECT * FROM read_csv('{folder.as_posix()}/{t}.csv')")
    return con.execute(r["sql"]).fetchall()


@pytest.mark.parametrize("check, exceptions, keys", [
    ({"never_empty": "orders.customer_id"}, 2, ["3", "50"]),
    ({"never_empty": "orders.note"}, 1, ["51"]),  # spaces alone count as empty
    ({"one_of": "orders.status", "values": ["new", "paid"]}, 1, ["7"]),
    ({"between": "orders.quantity", "min": 1, "max": 4}, 1, ["10"]),
    ({"between": "orders.shipped_date", "min": "2025-03-05", "max": "today"}, 1, ["9"]),
    ({"matches": "orders.code", "pattern": "[A-Z]{3}[0-9]"}, 2, ["2", "4"]),
    ({"length": "orders.code", "min": 4, "max": 4}, 0, []),
    ({"length": "orders.status", "max": 3}, 50, None),  # paid and lost
    ({"compare": "orders.shipped_date >= orders.order_date"}, 1, ["9"]),
    ({"condition": "orders", "sql": "quantity > 0 -- a comment"}, 1, ["10"]),
])
def test_each_kind_finds_exactly_the_bad_rows(shop, check, exceptions, keys):
    r, = run(shop, check)
    assert r["exceptions"] == exceptions and r["status"] == ("fail" if exceptions else "pass"), r["summary"]
    if keys is not None:
        assert [x["order_id"] for x in r["examples"]] == keys
    if exceptions and "comment" not in str(check):
        assert len(broken_rows(shop, r)) == exceptions


def test_unique_counts_the_rows_after_the_first(shop):
    one, two = run(shop, {"unique": ["lines.order_id"]}, {"unique": "lines.(order_id, line_no)"})
    assert (one["exceptions"], two["exceptions"]) == (21, 1)
    assert len(broken_rows(shop, two)) == 2  # the query lists both rows, to choose from
    assert two["id"] == "lines.(order_id, line_no) is unique" and "repeats a value" in two["summary"]


def test_the_table_as_a_whole(shop):
    few, many, old, fresh = run(shop, {"row_count": "orders", "min": 1000}, {"row_count": "orders", "min": 5, "max": 100},
                                {"newest": "orders.order_date", "max_age_days": 3},
                                {"newest": "orders.order_date", "max_age_days": 100_000})
    assert [x["status"] for x in (few, many, old, fresh)] == ["fail", "pass", "fail", "pass"]
    age = (dt.date.today() - dt.date(2025, 3, 10)).days
    assert old["summary"] == f"the newest is 2025-03-10 ({age:,} days ago)" and few["exceptions"] is None


def test_filter_allowance_level_and_name(shop):
    a, b, c, d = run(shop, {"never_empty": "orders.customer_id", "allow": "2%"},
                     {"never_empty": "orders.customer_id", "allow": 1, "level": "warn", "name": "nearly all"},
                     {"never_empty": "orders.customer_id", "where": "status = 'paid'", "name": "paid"},
                     {"never_empty": "orders.customer_id", "allow": "1.9%", "name": "too many"})
    assert (a["status"], a["allowed"]) == ("pass", "2%") and "2 of 100 rows" in a["summary"]
    assert (b["status"], b["id"], b["allowed"]) == ("warn", "nearly all", "1 row")
    assert (c["exceptions"], c["rows_checked"]) == (1, 49) and "status = 'paid'" in c["sql"]
    assert d["status"] == "fail"


def test_empty_values_pass_everything_but_never_empty(shop):
    checks = run(shop, {"between": "orders.customer_id", "min": 1}, {"unique": "orders.customer_id", "allow": "100%"},
                 {"condition": "orders", "sql": "shipped_date IS NULL OR shipped_date < DATE '2030-01-01'"},
                 {"compare": "orders.shipped_date <> orders.order_date"})
    assert all(c["status"] == "pass" for c in checks) and checks[0]["rows_checked"] == 98
    assert checks[3]["rows_checked"] == 80


def test_personal_data_and_no_values(shop):
    both = {"unique": "customers.email"}, {"one_of": "customers.email", "values": ["me@home.no"]}
    twice, listed = run(shop, *both, mask_pii=True)
    assert twice["examples"] == [{"customer_id": "5"}, {"customer_id": "6"}] and twice["exceptions"] == 1
    assert "@" not in json.dumps([twice, listed])
    shown = run(shop, *both)
    assert shown[0]["examples"][0] == {"customer_id": "5", "email": "p5@post5.no"}
    assert [(c["id"], c["summary"]) for c in shown] == [(c["id"], c["summary"]) for c in (twice, listed)]
    hidden = run(shop, {"never_empty": "orders.customer_id"}, {"newest": "orders.order_date", "max_age_days": 1},
                 include_values=False)
    assert hidden[0]["examples"] == [] and hidden[0]["exceptions"] == 2
    assert hidden[1]["summary"] == "the newest is older"


@pytest.mark.parametrize("check, say", [
    ({"never_empty": "orders.customer"}, "table orders has no column 'customer'"),
    ({"never_empty": "order.customer_id"}, "no table named 'order'"),
    ({"never_empty": "customer_id"}, "must be table.column"),
    ({"never_emty": "orders.customer_id"}, "write one check per entry"),
    ({"never_empty": "orders.customer_id", "min": 3}, "does not take min"),
    ({"one_of": "orders.status"}, "needs values"),
    ({"one_of": "customers.country_code", "values": ["SE", False]}, "put it in quotes"),
    ({"one_of": "orders.quantity", "values": ["one"]}, "must be numbers"),
    ({"between": "orders.quantity"}, "needs min, max or both"),
    ({"between": "orders.quantity", "min": 5, "max": 1}, "is above"),
    ({"between": "orders.quantity", "min": "2025-01-01"}, "must be numbers"),
    ({"between": "orders.order_date", "min": 5}, "must be dates"),
    ({"between": "orders.status", "min": 5}, "neither numbers nor dates"),
    ({"matches": "orders.code", "pattern": "["}, "the pattern is not valid"),
    ({"row_count": "orders", "min": 1, "allow": 3}, "takes no allow"),
    ({"newest": "orders.quantity", "max_age_days": 3}, "does not hold dates"),
    ({"compare": "orders.order_date > customers.customer_id"}, "two columns of one table"),
    ({"compare": "orders.order_date > orders.quantity"}, "cannot be compared"),
    ({"condition": "orders", "sql": "quantity >"}, "not a valid condition"),
    ({"condition": "orders", "sql": "missing > 1"}, "not a valid condition"),
    ({"condition": "orders", "sql": "code > 1"}, "a code that is not a plain number is text"),
    ({"never_empty": "orders.customer_id", "allow": "a few"}, "allow must be"),
    ({"never_empty": "orders.customer_id", "level": "error"}, "level must be"),
])
def test_mistakes_are_errors(shop, check, say):
    with pytest.raises(InputError, match="(?s)" + say.replace("[", r"\[")):
        run(shop, check)


@pytest.mark.parametrize("engine", ["csv", "sqlite", "parquet"])
@pytest.mark.parametrize("key", ["order_id", "OrderID", "orderid"])
def test_conditions_on_keys(tmp_path, engine, key):
    """A key made of whole numbers can be compared with a number, and with text where the condition needs it. A code with zeros in front is text."""
    names, rows = [key, "box_code", "amount"], [(i, f"{i % 50:03d}", i * 2) for i in range(1, 201)]
    data = tmp_path / ("shop.sqlite" if engine == "sqlite" else "data")
    if engine == "sqlite":
        con = sqlite3.connect(data)
        con.execute(f"CREATE TABLE orders ({key} INTEGER, box_code TEXT, amount INTEGER)")
        con.executemany("INSERT INTO orders VALUES (?, ?, ?)", rows)
        con.commit()
        con.close()
    else:
        data.mkdir()
        write_csv(data, "orders", names, rows)
    if engine == "parquet":
        duckdb.sql(f"COPY (SELECT {key}, printf('%03d', CAST(box_code AS INTEGER)) AS box_code, amount FROM read_csv('{(data / 'orders.csv').as_posix()}')) "
                   f"TO '{(data / 'orders.parquet').as_posix()}' (FORMAT parquet)")
        (data / "orders.csv").unlink()
    broken = {f"{key} > 60": 60, f"{key} BETWEEN 11 AND 200": 10, f"{key} % 2 = 0": 100, f"{key} >= '101'": 100, f"{key} = '7'": 199, f"{key} IN (1, 2, 3)": 197,
              f"{key} * 2 = amount": 0, "box_code = '007'": 196, f"{key} > 100 AND box_code < '010'": 180}
    if engine != "sqlite" or key != "orderid":
        broken |= {f"{key} LIKE '1%'": 89, f"length({key}) < 3": 101, f"{key} <> 'none'": 0}  # these need the text of it
    if key == "orderid":  # stored as a number
        broken = {sql: n for sql, n in broken.items() if "LIKE" not in sql and "length" not in sql and "none" not in sql}
    got = run(data, *({"condition": "orders", "sql": sql} for sql in broken), rows_out=tmp_path / "rows")
    assert {c["id"].removeprefix("orders: "): c["exceptions"] for c in got} == broken
    with open(tmp_path / "rows" / "findings.csv", encoding="utf-8-sig", newline="") as f:
        listed = [int(r["rows_in_file"] or 0) for r in csv.DictReader(f) if r["kind"] == "check"]
    assert sorted(listed) == sorted(n for n in broken.values() if n)

def test_a_total_for_some_orders(folder):
    """--where on a key: 0.1 wanted it in quotes."""
    write_csv(folder, "orders", ["order_id", "total"], [(i, i * 3 + (i < 10)) for i in range(1, 101)])
    write_csv(folder, "order_items", ["item_id", "order_id", "amount"], [(3 * i + k, i, i) for i in range(1, 101) for k in range(3)])
    totals = "orders.total=sum(order_items.amount)"  # one of them needs no list
    assert [profile(folder, totals=totals, where=w).data["totals"][0][x] for w in (None, "orders: order_id >= 10", "order_items: order_id < 50")
            for x in ("parents_compared", "mismatches")] == [100, 9, 91, 0, 100, 60]
    with pytest.raises(InputError, match="--where is not a valid condition for orders: .*nothing"):
        profile(folder, totals=totals, where="orders: order_id > 5 AND nothing = 1")


def test_a_failed_conversion_does_not_show_the_value(shop):
    with pytest.raises(InputError) as err:
        run(shop, {"condition": "customers", "sql": "CAST(email AS INTEGER) > 1"})
    assert "@" not in str(err.value) and "TRY_CAST" in str(err.value)


def test_one_check_needs_no_list(shop):
    p = profile(shop, checks={"never_empty": "orders.customer_id"}, dates="orders.shipped_date >= orders.order_date", config=False)
    assert len(p.data["checks"]) == 1 and [d["origin"] for d in p.data["date_checks"] if d["later"]["column"] == "shipped_date"] == ["config"]
    with pytest.raises(InputError, match="must be a list"):
        profile(shop, checks="never_empty", config=False)


def test_the_same_check_twice_needs_a_name(shop):
    same = {"never_empty": "orders.customer_id"}
    with pytest.raises(InputError, match="there twice"):
        run(shop, same, same)
    assert len(run(shop, same, {**same, "name": "again"})) == 2


def test_from_the_links_file_and_fail_on(shop, tmp_path, capsys):
    (shop / "relational-profiler.yml").write_text("""checks:
  - never_empty: [orders.customer_id, orders.status]
  - between: orders.order_date
    min: 2025-01-01
    max: today
  - matches: orders.code
    pattern: "[A-Z]{3}[0-9]"
    level: warn
""", encoding="utf-8")
    out = tmp_path / "o"
    args = ["profile", str(shop), "--out", str(out / "r.html"), "--json", str(out / "r.json"), "--markdown",
            str(out / "r.md")]
    assert main(args + ["--fail-on", "checks"]) == 1
    text = capsys.readouterr()
    assert "Your checks: 2 passed, 1 failed, 1 to look at" in text.out
    assert "orders.customer_id is never empty: 2 of 100 rows (2%) break it" in text.err and "matches" not in text.err
    page = (out / "r.html").read_text("utf-8")
    assert 'id="checks"' in page and "1 failed" in page and "relational-profiler/docs/checks/" in page
    assert "- fail: `orders.customer_id is never empty`" in (out / "r.md").read_text("utf-8")
    data = json.loads((out / "r.json").read_text("utf-8"))
    assert data["summary"]["checks"] == {"pass": 2, "fail": 1, "warn": 1, "not_checked": 0}
    assert data["config"]["checks"] == 4
    assert [f["severity"] for f in data["findings"] if f["kind"] == "check"] == ["problem"]
    # known problems can be left alone, with the earlier run as the baseline
    assert main(args[:2] + ["--markdown", str(out / "x.md"), "--fail-on", "checks", "--baseline", str(out / "r.json")]) == 0


def test_fail_on_checks_without_checks_or_in_a_quick_look(shop, capsys):
    assert main(["profile", str(shop), "--fail-on", "checks", "--markdown", "-"]) == 2
    assert "there are no checks of your own" in capsys.readouterr().err
    assert main(["profile", str(shop), "--fail-on", "checks", "--quick", "--markdown", "-"]) == 2
    (shop / "relational-profiler.yml").write_text("checks:\n  - row_count: orders\n    min: 1\n", encoding="utf-8")
    d = profile(shop, quick=True).data
    assert "6 checks were not run (totals, dates, rules, duplicates, values, your own checks)" in d["notices"][0]
    assert "checks" not in d


def test_only_what_the_read_rows_can_settle(shop):
    unique, repeated, newest, enough, unknown = run(
        shop, {"unique": "orders.order_id"}, {"unique": "orders.status"}, {"newest": "orders.order_date", "max_age_days": 1},
        {"row_count": "orders", "min": 100}, {"row_count": "orders", "max": 5, "where": "quantity = 0"}, sample=20)
    assert unique["status"] == "not_checked" and "only 20 rows" in unique["summary"]
    assert repeated["status"] == "fail" and newest["status"] == "not_checked" and unknown["status"] == "not_checked"
    assert enough["status"] == "pass"  # the whole file was counted
    p = profile(shop, checks=[{"unique": "orders.order_id"}], sample=20, config=False)
    assert any("orders.order_id is unique" in m for m in p.failures(["not-checked"]))


def test_a_table_without_rows(folder):
    write_csv(folder, "orders", ["order_id", "order_date"], [])
    write_csv(folder, "customers", ["customer_id"], [[1], [2]])
    empty, count, newest, no_match = run(folder, {"never_empty": "orders.order_id"}, {"row_count": "orders", "min": 1},
                                         {"newest": "orders.order_date", "max_age_days": 9},
                                         {"never_empty": "customers.customer_id", "where": "customer_id = '9'"})
    assert (empty["status"], empty["summary"]) == ("not_checked", "not checked: no rows")
    assert count["status"] == "fail" and newest["status"] == "fail" and no_match["status"] == "not_checked"


def test_odd_names_and_sql_that_runs_in_sqlite(tmp_path):
    path = write_sqlite(tmp_path / "odd.db", """CREATE TABLE "Order" ("Order Id" INTEGER PRIMARY KEY, "a.b" TEXT, "when" TIMESTAMP);
        INSERT INTO "Order" VALUES (1, 'x', '2025-01-01 10:00:00'), (2, NULL, '2025-02-01 23:30:00'), (3, 'zz', NULL);""")
    import sqlite3

    p = profile(path, checks=[{"condition": "Order", "sql": '"a.b" IS NOT NULL'}, {"unique": "Order.Order Id"},
                              {"between": "Order.when", "max": "2025-01-31"}])
    cond, unique, when = p.data["checks"]
    con = sqlite3.connect(path)
    try:
        assert con.execute(cond["sql"]).fetchall()[0][0] == 2 and con.execute(when["sql"]).fetchall()[0][0] == 2
    finally:
        con.close()
    assert unique["status"] == "pass" and when["exceptions"] == 1
