"""Overlapping periods and per-row limits: planted problems, and look-alikes that must stay quiet."""

import datetime as dt
import random
import sqlite3

import jsonschema
import pytest

from relational_profiler import profile
from relational_profiler.loader import InputError

from conftest import write_csv
from test_result import schema


def day(n):
    return (dt.date(2020, 1, 1) + dt.timedelta(days=n)).isoformat()


def employees(folder, n=40):
    write_csv(folder, "employees", ["employee_id", "badge"], [[str(i), f"B{i}"] for i in range(1, n + 1)])


def contracts(folder, bad=True):
    """40 employees with 5 contracts each, one after the other; the last one is still running."""
    employees(folder)
    rng, rows, cid = random.Random(2), [], 0
    for e in range(1, 41):
        at = rng.randint(0, 200)
        for k in range(5):
            cid += 1
            length = rng.randint(100, 400)
            rows.append([str(cid), str(e), day(at), "" if k == 4 else day(at + length)])
            at += length + rng.choice([0, 0, 1, 30])
    if bad:
        rows[11][3] = ""  # contract 12 was never closed, and 13 began
        rows[50][3] = day(3000)  # contract 51 ends long after 52 began
    write_csv(folder, "contracts", ["contract_id", "employee_id", "start_date", "end_date"], rows)
    return rows


def rule(p, kind):
    return [r for r in p.data["rules"] if r["kind"] == kind]


def test_overlapping_contracts(folder, tmp_path):
    rows = contracts(folder)
    p = profile(folder)
    jsonschema.validate(p.data, schema())
    [r] = rule(p, "overlap")
    assert r["id"] == "contracts.employee_id has one start_date..end_date period at a time"
    assert (r["confidence"], r["exceptions"]) == ("high", 2)
    assert {str(x["key"]) for x in r["examples"]} == {"13", "52"}
    assert [f["kind"] for f in p.data["findings"] if f.get("rule") == r["id"]] == ["rule"]
    # the SQL runs as it is in SQLite and lists the same rows
    con = sqlite3.connect(tmp_path / "x.db")
    con.execute("CREATE TABLE contracts (contract_id, employee_id, start_date, end_date)")
    con.executemany("INSERT INTO contracts VALUES (?, ?, ?, ?)", [[v or None for v in r_] for r_ in rows])
    assert {r_[0] for r_ in con.execute(r["sql"]).fetchall()} == {"13", "52"}
    con.close()


def test_clean_contracts_have_no_exceptions(folder):
    contracts(folder, bad=False)
    p = profile(folder)
    assert [r["exceptions"] for r in rule(p, "overlap")] == [0]
    assert not [f for f in p.data["findings"] if f["kind"] == "rule"]


def test_prices_per_product_and_currency(folder):
    write_csv(folder, "products", ["product_id", "label"], [[str(i), f"L{i}"] for i in range(1, 31)])
    rows, pid = [], 0
    for prod in range(1, 31):
        for cur in ("EUR", "USD"):
            at = 0 if cur == "EUR" else 5
            for k in range(4):
                pid += 1
                rows.append([str(pid), str(prod), cur, day(at), day(at + 90) if k < 3 else "", "9.5"])
                at += 90
    rows[1][4] = day(200)  # price 2 runs into price 3
    write_csv(folder, "prices", ["price_id", "product_id", "currency", "valid_from", "valid_to", "price"], rows)
    [r] = rule(profile(folder), "overlap")
    assert r["columns"][:2] == ["product_id", "currency"] and r["exceptions"] == 1
    assert r["confidence"] == "high"


def test_periods_that_may_overlap_are_left_alone(folder):
    """Projects of one employee overlap freely, and short stays of a guest rarely meet by chance."""
    employees(folder)
    rng = random.Random(4)
    rows, stays = [], []
    for i in range(1, 401):
        a = rng.randint(0, 900)
        rows.append([str(i), str(rng.randint(1, 40)), day(a), day(a + rng.randint(30, 300))])
        b = rng.randint(0, 3000)
        stays.append([str(i), str(rng.randint(1, 40)), day(b), day(b + 2)])
    write_csv(folder, "assignments", ["assignment_id", "employee_id", "start_date", "end_date"], rows)
    write_csv(folder, "stays", ["stay_id", "employee_id", "start_date", "end_date"], stays)
    assert rule(profile(folder), "overlap") == []


def items(folder, discounts):
    write_csv(folder, "order_items", ["item_id", "quantity", "unit_price", "discount", "returned_qty", "min_qty", "max_qty"],
              [[str(i), str(i % 5 + 1), f"{20 + i % 30}.00", str(discounts(i)), str(i % 2 if i != 9 else 50),
                str(i % 7), str(i % 7 + 3 if i != 30 else 1)] for i in range(1, 301)])


def test_row_limits(folder):
    items(folder, lambda i: 900 if i == 33 else (i % 4) * 3)
    p = profile(folder)
    jsonschema.validate(p.data, schema())
    got = {r["id"]: (r["confidence"], r["exceptions"], [str(x["key"]) for x in r["examples"]]) for r in rule(p, "row_limit")}
    assert got == {
        "order_items.discount <= unit_price or quantity x unit_price": ("high", 1, ["33"]),
        "order_items.returned_qty <= quantity": ("high", 1, ["9"]),
        "order_items.min_qty <= max_qty": ("high", 1, ["30"])}


def test_a_line_discount_above_one_unit_price_is_fine(folder):
    items(folder, lambda i: (i % 5 + 1) * 15)  # up to 75 on a line of 5 pieces: more than one piece costs, still fine
    r = next(r for r in rule(profile(folder), "row_limit") if r["columns"][0] == "discount")
    assert r["exceptions"] == 0


def test_a_discount_that_is_a_share_has_no_limit_rule(folder):
    items(folder, lambda i: 0.15 if i % 3 else 0)
    assert not [r for r in rule(profile(folder), "row_limit") if r["columns"][0] == "discount"]


def test_named_in_the_links_file(folder):
    items(folder, lambda i: 90 if i % 3 == 0 else 1)  # too many to be found from the data
    contracts(folder)
    (folder / "relational-profiler.yml").write_text(
        "rules:\n  limits: [\"order_items.discount <= order_items.unit_price\"]\n"
        "  periods:\n    - contracts.employee_id: start_date to end_date\n", encoding="utf-8")
    p = profile(folder)
    jsonschema.validate(p.data, schema())
    [named] = [r for r in rule(p, "row_limit") if r["id"] == "order_items.discount <= unit_price"]
    assert named["exceptions"] == 100 and named["confidence"] == "high"
    assert len(rule(p, "overlap")) == 1 and rule(p, "overlap")[0]["evidence"] == ["named in the links file"]
    # with the search switched off, the named rules still run
    p = profile(folder, auto_rules=False)
    assert {r["kind"] for r in p.data["rules"]} == {"overlap", "row_limit"} and len(p.data["rules"]) == 2


@pytest.mark.parametrize("text, message", [
    ("rules:\n  limits: [order_items.discount < 5]", "must compare two columns of one table"),
    ("rules:\n  limits: [order_items.discount <= nothing.price]", "must compare two columns of one table"),
    ("rules:\n  limits: [order_items.wrong <= order_items.discount]", "has no column 'wrong'"),
    ("rules:\n  periods: [contracts from a to b]", "must read table.column: start_column to end_column"),
    ("rules:\n  periods: ['order_items.item_id: discount to quantity']", "does not hold dates"),
    ("rules:\n  other: []", "takes three lists"),
])
def test_bad_rules_in_the_links_file(folder, text, message):
    items(folder, lambda i: 1)
    (folder / "relational-profiler.yml").write_text(text, encoding="utf-8")
    with pytest.raises(InputError, match=message):
        profile(folder)


def test_no_values(folder):
    contracts(folder)
    items(folder, lambda i: 900 if i == 33 else 2)
    p = profile(folder, include_values=False)
    assert all(r["examples"] == [] for r in p.data["rules"]) and rule(p, "overlap")[0]["exceptions"] == 2
