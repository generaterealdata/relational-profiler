"""--quick: a first look that never looks like a full check."""

from __future__ import annotations

import json

import pytest

from conftest import write_csv
from relational_profiler import profile
from relational_profiler.cli import main
from relational_profiler.loader import InputError


@pytest.fixture
def shop(folder):
    """300 customers, 3,000 orders: order 2,500 has a customer that does not exist, order 7 a date before sign-up."""
    write_csv(folder, "customers", ["customer_id", "email", "signup_date"],
              [[i, f"p{i}@post{i % 7}.no", "2024-01-01"] for i in range(1, 301)])
    write_csv(folder, "orders", ["order_id", "customer_id", "order_date", "total"],
              [[i, 9999 if i == 2500 else i % 300 + 1, "2023-01-01" if i == 7 else "2024-05-01", 10]
               for i in range(1, 3001)])
    write_csv(folder, "order_items", ["item_id", "order_id", "line_total"], [[i, i, 9] for i in range(1, 3001)])
    return folder


def test_quick_reads_a_sample_and_checks_links_against_the_full_key(shop):
    p = profile(shop, quick=True, sample=200)
    d = p.data
    assert d["quick"] == {"rows_per_table": 200, "tables_sampled": 3,
                          "checks_not_run": ["totals", "dates", "rules", "duplicates", "values"]}
    assert all(t["sample"]["method"] == "random" and t["rows"] == 200 for t in d["tables"])
    ids = {l["id"] for l in p.accepted_links}
    assert ids == {"orders.customer_id -> customers.customer_id", "order_items.order_id -> orders.order_id"}
    for l in p.accepted_links:  # looked up in the whole parent file, not in the 200 rows
        assert l["health"]["orphans"]["checked_in_full_file"] is True
    assert "rules" not in d and "duplicates" not in d and d["totals"] == [] and d["date_checks"] == []
    assert any(c["personal_data"] for t in d["tables"] for c in t["columns"] if c["name"] == "email")


def test_quick_finds_an_orphan_that_is_in_the_sample(shop):
    p = profile(shop, quick=True, sample=2999)  # all rows but one
    assert p.failures() and "customer_id" in p.failures()[0]


def test_every_output_says_it_was_a_quick_look(shop, tmp_path, capsys):
    out = tmp_path / "o"
    assert main(["profile", str(shop), "--quick", "--sample", "200", "--out", str(out / "r.html"), "--json",
                 str(out / "r.json"), "--markdown", str(out / "r.md"), "--mmd", str(out / "r.mmd"), "--dbml",
                 str(out / "r.dbml"), "--dictionary", str(out / "d.md")]) == 0
    text = capsys.readouterr().out
    say = "Quick look: part of the data was read"
    assert say in text and "5 checks were not run (totals, dates, rules, duplicates, values)" in text
    for name in ("r.html", "r.json", "r.md", "r.mmd", "r.dbml", "d.md"):
        assert say in (out / name).read_text("utf-8"), name
    page = (out / "r.html").read_text("utf-8")
    assert page.count("not checked: quick look") == 5 and 'id="totals"' not in page and 'id="rules"' not in page
    assert "every link resolves" not in page and "none in the rows that were read" in page
    assert "Orphans: none in the rows that were read" in text and "all links resolve" not in (out / "r.md").read_text("utf-8")
    assert json.loads((out / "r.json").read_text("utf-8"))["notices"][0].startswith("Quick look")


def test_quick_never_passes_for_a_full_check(shop, tmp_path, capsys):
    for what in ("totals", "dates", "rules", "duplicates"):
        assert main(["profile", str(shop), "--quick", "--fail-on", what, "-q"]) == 2
        assert "not run in a quick look" in capsys.readouterr().err
    assert main(["profile", str(shop), "--quick", "--fail-on", "not-checked", "-q", "--out", str(tmp_path / "r.html")]) == 1
    p = profile(shop, quick=True)
    with pytest.raises(InputError, match="quick look"):
        p.assert_clean(fail_on=("orphans", "rules"))
    with pytest.raises(InputError, match="does not run totals"):
        profile(shop, quick=True, totals=["orders.total=order_items.line_total"])


def test_quick_is_not_compared_with_other_runs(shop, tmp_path, capsys):
    full, quick = tmp_path / "f.json", tmp_path / "q.json"
    profile(shop).write_json(full)
    profile(shop, quick=True).write_json(quick)
    assert main(["compare", str(full), str(quick), "--out", str(tmp_path / "c.html")]) == 2
    assert main(["profile", str(shop), "--baseline", str(quick), "-q"]) == 2
    assert main(["profile", str(shop), "--quick", "--baseline", str(full), "-q"]) == 2
    assert capsys.readouterr().err.count("quick") >= 2


def test_quick_on_small_tables_and_dataframes(shop):
    d = profile(shop, quick=True).data  # fewer than 100,000 rows: everything was read
    assert d["quick"]["tables_sampled"] == 0 and "every row was read, 5 checks were not run" in d["notices"][0]
    pd = pytest.importorskip("pandas")
    d = profile({"a": pd.DataFrame({"a_id": [1, 2, 3]})}, quick=True).data
    assert d["quick"]["rows_per_table"] is None and "every row was read" in d["notices"][0]
