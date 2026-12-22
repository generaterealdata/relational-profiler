"""Using the result in pytest and scripts: problems, orphans, assert_clean()."""

import pytest

from relational_profiler import profile

from conftest import write_csv


def seed(folder, orphan=True):
    write_csv(folder, "customers", ["customer_id", "name"], [[str(i), f"N{i}"] for i in range(1, 11)])
    write_csv(folder, "orders", ["order_id", "customer_id", "total"],
              [[str(i), "42" if orphan and i == 3 else str(i % 10 + 1), "5.00"] for i in range(1, 21)])
    write_csv(folder, "order_items", ["item_id", "order_id", "line_total"],
              [[str(i), str(i % 20 + 1), "5.00" if i != 7 else "4.00"] for i in range(1, 21)])
    return folder


def test_problems_and_orphans_are_plain_data(folder):
    p = profile(seed(folder))
    assert [x["kind"] for x in p.problems] == ["orphans"]
    assert p.problems[0]["message"].startswith("orders.customer_id: 1 row (5% of those with a value) has no match")
    [o] = p.orphans
    assert o == {
        "link": "orders.customer_id -> customers.customer_id",
        "child_table": "orders", "child_column": "customer_id",
        "parent_table": "customers", "parent_column": "customer_id",
        "rows": 1, "share": 0.05, "values": ["42"], "child_key": "order_id", "keys": ["3"],
        "sql": o["sql"],
    }
    assert o["sql"].startswith("SELECT c.*\nFROM orders c")


def test_assert_clean_raises_with_the_plain_sentences(folder):
    p = profile(seed(folder))
    with pytest.raises(AssertionError) as exc:
        p.assert_clean()
    text = str(exc.value)
    assert text.splitlines()[0] == f"relational-profiler found 1 problem in {p.data['source']['name']}:"
    assert text.splitlines()[1].startswith("- orders.customer_id: 1 row")
    assert "rows: orders.order_id 3" in text


def test_assert_clean_totals_only_when_asked(folder):
    p = profile(seed(folder, orphan=False))
    p.assert_clean()  # no orphans; the totals gap does not count by default
    with pytest.raises(AssertionError, match="orders.total = sum"):
        p.assert_clean(fail_on=("orphans", "totals"))
    p.assert_clean(fail_on=())


def test_readme_pytest_example(folder):
    """The three-line test from the README, on a clean seed folder."""
    seed(folder, orphan=False)

    def test_seed_data_is_consistent():
        profile(folder).assert_clean()

    test_seed_data_is_consistent()
