"""Date order checks, across a link and inside a table."""

import sqlite3

import jsonschema
import pytest

from relational_profiler import profile
from relational_profiler.cli import demo_path, main
from relational_profiler.loader import InputError

from conftest import write_csv, write_sqlite
from test_result import schema


def shop(folder):
    write_csv(folder, "customers", ["customer_id", "name", "signup_date", "birth_date"],
              [[str(i), f"C{i}", f"2025-03-{i:02d}", "1990-01-01"] for i in range(1, 21)])
    orders = []
    for i in range(1, 41):
        cust = i % 20 + 1
        ordered = f"2025-05-{i % 28 + 1:02d} 10:00:00"
        shipped = f"2025-06-{i % 28 + 1:02d} 09:00:00"
        if i == 7:
            ordered = "2025-02-20 10:00:00"  # before customer 8 signed up (2025-03-08)
        if i == 9:
            shipped = "2025-05-01 08:00:00"  # shipped before it was ordered (2025-05-10)
        if i == 12:
            ordered = f"2025-03-{cust:02d} 18:30:00"  # the day of signup, later that day: in order
        orders.append([str(i), str(cust), ordered, shipped])
    write_csv(folder, "orders", ["order_id", "customer_id", "ordered_at", "shipped_at"], orders)
    payments = [[str(i), str(i % 40 + 1), f"2025-07-{i % 28 + 1:02d}"] for i in range(1, 31)]
    payments[4][2] = "2025-01-15"  # payment 5 for order 6, before the order
    write_csv(folder, "payments", ["payment_id", "order_id", "paid_on"], payments)
    return folder


def checks(p):
    return {r["id"]: r for r in p.data["date_checks"]}


def test_date_pairs_found_by_name_and_type(folder):
    p = profile(shop(folder))
    jsonschema.validate(p.data, schema())
    c = checks(p)
    assert set(c) == {"orders.ordered_at >= customers.signup_date", "payments.paid_on >= orders.ordered_at",
                      "orders.shipped_at >= orders.ordered_at"}  # never the birth date
    signup = c["orders.ordered_at >= customers.signup_date"]
    assert signup["kind"] == "across_link" and signup["link"] == "orders.customer_id -> customers.customer_id"
    assert signup["compared_as"] == "date"  # a date on one side: the day of signup counts as in order (order 12)
    assert signup["violations"] == 1 and signup["worst"][0]["key"] == "7" and signup["max_days_early"] == 16
    assert signup["summary"] == ("1 of 40 orders rows (2.5%) has ordered_at before the signup_date of its customers "
                                 "row; up to 16 days early")
    shipped = c["orders.shipped_at >= orders.ordered_at"]
    assert shipped["kind"] == "same_table" and shipped["compared_as"] == "timestamp"
    assert shipped["violations"] == 1 and shipped["worst"][0]["key"] == "9"
    paid = c["payments.paid_on >= orders.ordered_at"]
    assert paid["violations"] == 1 and paid["worst"][0]["key"] == "5"
    kinds = [f for f in p.data["findings"] if f["kind"] == "dates"]
    assert len(kinds) == 3 and all(f["severity"] == "warning" for f in kinds)
    assert p.data["summary"]["date_checks"] == 3 and p.data["summary"]["date_checks_with_violations"] == 3
    page = p.html()
    assert 'id="dates"' in page and "The rows that are most out of order" in page
    assert "Date order checks (they fail a run only with" in p.markdown()


def test_no_values_hides_the_rows(folder):
    p = profile(shop(folder), include_values=False)
    assert all(r["worst"] == [] for r in p.data["date_checks"])
    assert all(r["violations"] == 1 for r in p.data["date_checks"])


def test_date_sql_runs_in_sqlite(tmp_path):
    path = write_sqlite(tmp_path / "d.sqlite", """
        CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, signup_date DATE);
        CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(customer_id),
                             order_date DATE, shipped_date DATE);
        INSERT INTO customers VALUES (1, '2025-03-01'), (2, '2025-03-05'), (3, '2025-03-09');
        INSERT INTO orders VALUES (1, 1, '2025-03-02', '2025-03-04'), (2, 2, '2025-03-01', '2025-03-06'),
                                  (3, 3, '2025-03-10', '2025-03-08'), (4, 1, '2025-04-01', '2025-04-02');
    """)
    c = checks(profile(path))
    con = sqlite3.connect(path)
    across = c["orders.order_date >= customers.signup_date"]
    assert [r[0] for r in con.execute(across["sql"]).fetchall()] == [2]
    same = c["orders.shipped_date >= orders.order_date"]
    assert [r[0] for r in con.execute(same["sql"]).fetchall()] == [3]
    con.close()


def test_dates_in_the_links_file(folder):
    shop(folder)
    (folder / "relational-profiler.yml").write_text(
        "dates:\n  - check: orders.ordered_at >= customers.signup_date\n    tolerance_days: 20\n"
        "  - orders.ordered_at <= payments.paid_on\n"
        "settings:\n  auto_dates: false\n", encoding="utf-8")
    p = profile(folder)
    c = checks(p)
    # only the two checks of the file (auto_dates: false); the second was written the other way round
    assert set(c) == {"orders.ordered_at >= customers.signup_date", "payments.paid_on >= orders.ordered_at"}
    signup = c["orders.ordered_at >= customers.signup_date"]
    assert signup["origin"] == "config" and signup["tolerance_days"] == 20 and signup["violations"] == 0
    assert c["payments.paid_on >= orders.ordered_at"]["violations"] == 1
    assert p.data["config"]["dates"] == ["orders.ordered_at >= customers.signup_date",
                                         "orders.ordered_at <= payments.paid_on"]


@pytest.mark.parametrize("rule, message", [
    ("orders.ordered_at >= staff.start", "no table named 'staff'"),
    ("orders.nope >= customers.signup_date", "has no column 'nope'"),
    ("orders.customer_id >= customers.signup_date", "does not hold dates"),
    ("orders.ordered_at => customers.signup_date", "must read later_table.column >= earlier_table.column"),
])
def test_bad_date_rules(folder, rule, message):
    shop(folder)
    (folder / "relational-profiler.yml").write_text(f"dates:\n  - '{rule}'\n", encoding="utf-8")
    with pytest.raises(InputError, match=message):
        profile(folder)


def test_date_rule_needs_a_link(folder):
    shop(folder)
    write_csv(folder, "campaigns", ["campaign_id", "started_on"], [["1", "2025-01-01"], ["2", "2025-02-01"]])
    (folder / "relational-profiler.yml").write_text("dates:\n  - orders.ordered_at >= campaigns.started_on\n",
                                                    encoding="utf-8")
    with pytest.raises(InputError, match="no link was found between orders and campaigns"):
        profile(folder)


def test_fail_on_dates(folder, tmp_path, capsys):
    shop(folder)
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "--fail-on", "dates"]) == 1
    err = capsys.readouterr().err
    assert "orders.ordered_at >= customers.signup_date: 1 of 40 orders rows" in err
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json")]) == 0  # advisory by default


def test_demo_dates():
    c = checks(profile(demo_path()))
    assert c["orders.order_date >= customers.signup_date"]["worst"][0]["key"] == "77"
    assert c["payments.paid_on >= orders.order_date"]["violations"] == 1
    assert c["orders.order_date >= employees.hired_on"]["violations"] == 0


def test_an_order_that_most_rows_break_is_a_note(folder):
    """created_at of the customers is the day they were imported: not 90 errors."""
    write_csv(folder, "customers", ["customer_id", "created_at"], [[str(i), "2025-06-01"] for i in range(1, 31)])
    write_csv(folder, "orders", ["order_id", "customer_id", "order_date"],
              [[str(i), str(i % 30 + 1), "2024-03-01" if i <= 90 else "2025-07-01"] for i in range(1, 101)])
    p = profile(folder)
    [r] = p.data["date_checks"]
    assert r["violations"] == 90 and r["likely_meaning_differs"]
    assert [f["severity"] for f in p.data["findings"] if f["kind"] == "dates_meaning"] == ["note"]
    assert p.failures(["dates"]) == []


def pair(folder, n: int, early: int, **more):
    """n orders, of which `early` are older than their customer."""
    write_csv(folder, "customers", ["customer_id", "created_at"], [[str(i), "2025-06-01"] for i in range(1, 31)])
    write_csv(folder, "orders", ["order_id", "customer_id", "order_date"],
              [[str(i), str(i % 30 + 1), "2024-03-01" if i <= early else "2025-07-01"] for i in range(1, n + 1)])
    p = profile(folder, **more)
    [r] = p.data["date_checks"]
    assert r["violations"] == early
    return p, r


def test_an_order_that_many_rows_break_is_a_note_too(folder, capsys):
    """Dates made at random are out of order in about half of the rows."""
    for n, early, meaning in ((100, 45, True), (100, 26, True), (100, 25, False), (100, 3, False), (10, 4, False), (30, 9, False), (10, 6, True)):
        p, r = pair(folder, n, early)
        assert r["likely_meaning_differs"] == meaning, (n, early)
        assert {f["kind"] for f in p.data["findings"] if f.get("check") == r["id"]} == {"dates_meaning" if meaning else "dates"}
        assert bool(p.failures(["dates"])) != meaning
        [said] = [f["message"] for f in p.data["findings"] if f.get("check") == r["id"]]
        assert ("So many rows break this order that one of the two" in said) == (meaning and 2 * early <= n)
        assert ("Most rows break this order, so one of the two" in said) == (meaning and 2 * early > n)
    main(["profile", str(folder), "--print-only"])
    assert "Dates: 1 check, 0 out of order; in 1 more pair one of the dates probably means something else" in capsys.readouterr().out
    page, text = p.html(), p.markdown()
    assert "One of the two dates probably means something else" in page and "- out of order: `orders.order_date" not in text and "- note: orders.order_date" in text


def test_an_order_that_somebody_asked_for_is_never_a_note(folder, tmp_path):
    (tmp_path / "links.yml").write_text("version: 1\ndates:\n  - orders.order_date >= customers.created_at\n", "utf-8")
    p, r = pair(folder, 100, 80, config=str(tmp_path / "links.yml"))
    assert r["origin"] == "config" and not r["likely_meaning_differs"] and len(p.failures(["dates"])) == 1
