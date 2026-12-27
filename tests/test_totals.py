import random

import pytest

from relational_profiler import profile
from relational_profiler.columns import profile_columns
from relational_profiler.health import check_links
from relational_profiler.keys import find_links, find_primary_keys
from relational_profiler.loader import InputError, load
from relational_profiler.totals import parse_total_spec, parse_where, run_totals

from conftest import write_csv


def shop(folder):
    # 10 orders; order 3 is off by +5, order 7 by -2.5; order 9 is cancelled (total 0, lines remain)
    orders, items = [], []
    for i in range(1, 11):
        lines = [10.0, 2.5] if i % 2 else [4.0]
        total = sum(lines)
        status = "paid"
        if i == 3:
            total += 5
        if i == 7:
            total -= 2.5
        if i == 9:
            total, status = 0, "cancelled"
        orders.append([str(i), status, f"{total:.2f}", "1.00"])
        for j, v in enumerate(lines):
            items.append([f"{i}-{j}", str(i), f"{v:.2f}", "1"])
    orders.append(["11", "paid", "8.00", "1.00"])  # no lines at all
    write_csv(folder, "orders", ["order_id", "status", "total", "tax_amount"], orders)
    write_csv(folder, "order_items", ["item_id", "order_id", "line_total", "qty"], items)
    db = load(folder)
    profile_columns(db)
    links = find_links(db, find_primary_keys(db))
    check_links(db, links)
    return db, links


def test_auto_totals_check(folder):
    db, links = shop(folder)
    res = run_totals(db, links)
    assert [r["id"] for r in res] == ["orders.total = sum(order_items.line_total)"]
    r = res[0]
    assert r["origin"] == "auto"
    assert r["parents_compared"] == 11
    assert r["matches"] == 7  # 3, 7, 9 and 11 differ
    assert r["parents_without_children"] == 1
    assert r["parent_higher"] == 2 and r["parent_lower"] == 2
    assert r["worst"][0]["key"] == "9" and r["worst"][0]["gap"] == -12.5
    assert r["summary"].startswith("matches in 63.6% of 11 orders rows; typical gap")


def test_row_filter_and_tolerance(folder):
    db, links = shop(folder)
    r = run_totals(db, links, where={"orders": "status <> 'cancelled'"}, auto=True)[0]
    assert r["parents_compared"] == 10 and r["matches"] == 7
    assert r["filters"]["parent"] == "status <> 'cancelled'"
    r = run_totals(db, links, where={"orders": "status <> 'cancelled'"}, tolerance=3)[0]
    assert r["matches"] == 8  # the -2.5 gap is now within tolerance
    r = run_totals(db, links, tolerance=0, tolerance_pct=50)[0]
    assert r["matches"] == 9  # +5 on 17.5 and -2.5 on 12.5 are within 50%


def test_user_spec_and_errors(folder):
    db, links = shop(folder)
    spec = parse_total_spec("orders.tax_amount=order_items.qty")
    res = run_totals(db, links, specs=[spec], auto=False)
    assert res[0]["origin"] == "user" and res[0]["id"] == "orders.tax_amount = sum(order_items.qty)"
    with pytest.raises(InputError):
        run_totals(db, links, specs=[parse_total_spec("orders.status=order_items.qty")])
    with pytest.raises(InputError):
        run_totals(db, links, specs=[parse_total_spec("order_items.qty=orders.total")])  # wrong direction
    with pytest.raises(InputError):
        run_totals(db, links, where={"orders": "no_such_column = 1"})
    with pytest.raises(InputError):
        run_totals(db, links, where={"nope": "1=1"})


def gaps(folder, make, n=20):
    """n orders with lines (10 + i), 7.25 and 2.50; make(i, child_sum) -> (total, status)."""
    orders, items = [], []
    for i in range(1, n + 1):
        lines = [10.0 + i, 7.25, 2.5]
        total, status = make(i, sum(lines))
        orders.append([str(i), status, f"{total:.2f}"])
        items += [[f"{i}-{j}", str(i), f"{v:.2f}"] for j, v in enumerate(lines)]
    write_csv(folder, "orders", ["order_id", "status", "total"], orders)
    write_csv(folder, "order_items", ["item_id", "order_id", "line_total"], items)
    db = load(folder)
    profile_columns(db)
    links = find_links(db, find_primary_keys(db))
    check_links(db, links)
    return db, links


def explain(db, links, **kw):
    r = run_totals(db, links, **kw)[0]
    return r, {x["pattern"]: x for x in r["explanations"]}


def test_explains_cancelled_rows_and_suggests_the_where(folder):
    db, links = gaps(folder, lambda i, s: (0, "cancelled") if i % 4 == 0 else (s, "paid"))
    r, x = explain(db, links)
    assert r["mismatches"] == 5 and list(x) == ["status_value"]  # the zero totals are said once, with the status
    assert x["status_value"]["message"] == (
        "5 of 5 gaps are rows with status = 'cancelled' (every such row differs, and orders.total is 0 in all of "
        "them): probably rows to leave out of the check")
    assert x["status_value"]["suggestion"] == "--where \"orders: status <> 'cancelled'\""
    assert "-100" not in r["summary"] and "as large as the child sum" in r["summary"]
    # the suggestion works
    r2 = run_totals(db, links, where={"orders": "status <> 'cancelled'"})[0]
    assert r2["mismatches"] == 0 and r2["explanations"] == []


def test_explains_zero_totals_without_a_status(folder):
    db, links = gaps(folder, lambda i, s: (0 if i % 4 == 0 else s, "paid"))
    _, x = explain(db, links)
    assert list(x) == ["zero_parent"]
    assert x["zero_parent"]["message"].startswith("5 of 5 gaps have orders.total = 0 while child rows add up")


def test_explains_a_constant_ratio(folder):
    db, links = gaps(folder, lambda i, s: (round(s * 1.18, 2) if i != 20 else s + 3, "paid"))
    r, x = explain(db, links)
    assert r["mismatches"] == 20
    assert x["ratio"]["message"] == ("orders.total = 1.18 \u00d7 the child sum in 95% of gaps (19 of 20): looks "
                                     "like tax or a surcharge of 18%")
    db, links = gaps(folder / "d", lambda i, s: (round(s * 0.9, 2), "paid"))
    _, x = explain(db, links)
    assert x["ratio"]["message"].endswith("looks like a discount of 10%")


def test_explains_a_constant_difference(folder):
    db, links = gaps(folder, lambda i, s: (s + 4.99 if i <= 15 else s, "paid"))
    _, x = explain(db, links)
    assert list(x) == ["difference"]
    assert x["difference"]["message"] == ("orders.total = the child sum + 4.99 in 100% of gaps (15 of 15): looks "
                                          "like a fixed fee such as shipping")


def test_explains_rounding_sized_gaps(folder):
    db, links = gaps(folder, lambda i, s: (s + (0.02 if i % 2 else -0.03), "paid"))
    r, x = explain(db, links)
    assert r["mismatches"] == 20 and "rounding" in x
    assert x["rounding"]["suggestion"] == "--tolerance 0.03"
    assert run_totals(db, links, tolerance=0.03)[0]["mismatches"] == 0


def test_no_pattern_no_explanation(folder):
    odd = {3: 5.0, 8: -1.25, 14: 40.0}
    db, links = gaps(folder, lambda i, s: (s + odd.get(i, 0), "paid"))
    r, x = explain(db, links)
    assert r["mismatches"] == 3 and x == {}


def test_parsers():
    s = parse_total_spec("orders.total = sum(order_items.line_total)")
    assert (s.parent_table, s.parent_column, s.child_table, s.child_column) == \
        ("orders", "total", "order_items", "line_total")
    assert parse_where("orders: status::varchar <> 'x'") == ("orders", "status::varchar <> 'x'")
    with pytest.raises(InputError):
        parse_where("no colon")
    with pytest.raises(InputError):
        parse_total_spec("orders.total")


# ---------------------------------------------------------------- pairs whose names share no word

def loose(folder, parent_column, child_column, make, extra=()):
    """100 orders with 1 to 4 lines each. make(i) gives the total and the rows of the child columns."""
    orders, items = [], []
    for i in range(1, 101):
        total, lines = make(i)
        orders.append([str(i), f"{total:.2f}"])
        items += [[f"{i}-{j}", str(i), *map(str, x)] for j, x in enumerate(lines)]
    write_csv(folder, "orders", ["order_id", parent_column], orders)
    write_csv(folder, "order_items", ["item_id", "order_id", child_column, *extra], items)
    return profile(folder).data["totals"]


def prices(i, n=None):
    r = random.Random(i)
    return [round(r.uniform(3, 90), 2) for _ in range(n or i % 4 + 1)]


def quantities(i, share):
    r = random.Random(1000 + i)
    return [r.randint(2, 5) if r.random() < share else 1 for _ in range(i % 4 + 1)]


@pytest.mark.parametrize("parent, child", [
    ("total", "amount"), ("total", "line_amount"), ("total", "price"), ("grand_total", "subtotal"), ("invoice_total", "amount"),
    ("total_price", "price"), ("total_cost", "cost"), ("Total", "Amount"), ("GrandTotal", "SubTotal")])
def test_common_pairs_are_found_when_the_numbers_agree(folder, parent, child):
    wrong = {10: 5, 40: -2.5, 71: 20}
    [r] = loose(folder, parent, child, lambda i: (sum(prices(i)) + wrong.get(i, 0), [[x] for x in prices(i)]))
    assert r["id"] == f"orders.{parent} = sum(order_items.{child})" and r["origin"] == "auto"
    assert (r["parents_compared"], r["mismatches"]) == (100, 3)
    assert {w["key"] for w in r["worst"]} == {"10", "40", "71"}


@pytest.mark.parametrize("quantity", ["quantity", "qty", "weight"])
@pytest.mark.parametrize("share", [0.7, 0.1, 0.03, 0])
def test_a_unit_price_next_to_a_quantity_is_never_a_finding(folder, share, quantity):
    """total = sum(price x quantity). When most quantities are 1, the prices alone nearly add up, and still say nothing."""
    def make(i):
        lines = list(zip(prices(i), quantities(i, share)))
        return sum(p * q for p, q in lines), lines

    assert [r for r in loose(folder, "total", "price", make, [quantity]) if r["mismatches"]] == []


@pytest.mark.parametrize("case", ["tax", "unrelated", "one line each", "half of them"])
def test_numbers_that_do_not_clearly_agree_are_not_a_finding(folder, case):
    def make(i):
        lines = prices(i, 1 if case == "one line each" else None)
        total = {"tax": sum(lines) * 1.18, "unrelated": 500 / i, "one line each": sum(lines),
                 "half of them": sum(lines) + (i % 2) * 4}[case]
        return total, [[x] for x in lines]

    assert loose(folder, "total", "price", make) == []


def test_a_named_pair_needs_no_clear_match(folder):
    """Asked for, or with a word in common: checked as before, however badly it matches."""
    [r] = loose(folder, "line_total", "line_total", lambda i: (sum(prices(i)) + i % 3, [[x] for x in prices(i)]))
    assert r["mismatches"] == 67
    loose(folder, "total", "price", lambda i: (sum(prices(i)) * 1.18, [[x] for x in prices(i)]))
    [r] = profile(folder, totals=["orders.total = order_items.price"]).data["totals"]
    assert r["origin"] == "user" and r["mismatches"] == 100


def test_one_amount_for_all_rows_is_no_total(folder):
    """A fee that every order has is not the sum of its lines, however often that happens to be true."""
    write_csv(folder, "orders", ["order_id", "customer", "total"], [[str(i), f"C{i}", "20.00"] for i in range(1, 41)])
    write_csv(folder, "order_lines", ["line_id", "order_id", "amount"], [[str(i), str((i - 1) // 2 + 1), "10.00" if i % 9 else "4.00"] for i in range(1, 81)])
    assert profile(folder).data["totals"] == []
