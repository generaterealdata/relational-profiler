"""compare: what changed between two runs."""

import json

import jsonschema

from relational_profiler import profile
from relational_profiler.cli import main

from conftest import write_csv
from test_result import schema


def before(folder):
    write_csv(folder, "customers", ["customer_id", "name", "zip"], [[str(i), f"N{i}", "02139"] for i in range(1, 21)])
    write_csv(folder, "orders", ["order_id", "customer_id", "total"],
              [[str(i), "99" if i == 3 else str(i % 20 + 1), "5.00"] for i in range(1, 41)])  # one orphan
    write_csv(folder, "legacy", ["legacy_id", "note"], [["1", "a"], ["2", "b"]])
    return folder


def after(folder):
    # customers: zip removed, segment added; orders: the orphan fixed, total now text; legacy gone, payments new
    # with an orphan; 30 customers instead of 20
    write_csv(folder, "customers", ["customer_id", "name", "segment"], [[str(i), f"N{i}", "retail"] for i in range(1, 31)])
    write_csv(folder, "orders", ["order_id", "customer_id", "total"],
              [[str(i), str(i % 20 + 1), "abc" if i % 5 == 0 else "5.00"] for i in range(1, 41)])
    write_csv(folder, "payments", ["payment_id", "order_id"], [[str(i), "777" if i == 2 else str(i)] for i in range(1, 11)])
    return folder


def runs(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    profile(before(tmp_path / "v1")).write_json(a)
    profile(after(tmp_path / "v2")).write_json(b)
    return a, b


def test_compare_command(tmp_path, capsys):
    a, b = runs(tmp_path)
    assert main(["compare", str(a), str(b), "--out", str(tmp_path / "c.html"), "--json", str(tmp_path / "c.json"),
                 "--markdown", str(tmp_path / "c.md")]) == 0
    c = json.loads((tmp_path / "c.json").read_text("utf-8"))
    assert [x["issue"] for x in c["problems"]["new"]] == ["orphans: payments.order_id -> orders.order_id"]
    assert [x["issue"] for x in c["problems"]["fixed"]] == ["orphans: orders.customer_id -> customers.customer_id"]
    assert c["tables_added"] == ["payments"] and c["tables_removed"] == ["legacy"]
    assert {"table": "customers", "before": 20, "now": 30} in c["row_counts"]
    changes = {(x["table"], x["column"], x["change"]) for x in c["columns"]}
    assert {("customers", "segment", "added"), ("customers", "zip", "removed"), ("orders", "total", "type")} <= changes
    assert [x["link"] for x in c["links_added"]] == ["payments.order_id -> orders.order_id"]
    changed = {x["link"]: x for x in c["links_changed"]}
    assert changed["orders.customer_id -> customers.customer_id"]["orphans_before"] == 1
    assert changed["orders.customer_id -> customers.customer_id"]["orphans_now"] == 0
    page = (tmp_path / "c.html").read_text("utf-8")
    assert "What changed" in page and "New problems" in page and "Tables removed" in page
    assert "default-src 'none'" in page  # offline, like the report
    assert "1 new problem, 1 fixed" in (tmp_path / "c.md").read_text("utf-8")
    out = capsys.readouterr().out
    assert "What changed: 1 new problem, 1 fixed, 0 grown; 1 table added, 1 removed" in out


def test_compare_fail_on_new_problems(tmp_path, capsys):
    a, b = runs(tmp_path)
    assert main(["compare", str(a), str(b), "--out", str(tmp_path / "c.html"), "--fail-on", "orphans", "-q"]) == 1
    assert "payments.order_id: 1 row" in capsys.readouterr().err
    assert main(["compare", str(b), str(b), "--out", str(tmp_path / "c.html"), "--fail-on", "orphans", "-q"]) == 0


def test_same_run_nothing_changed(tmp_path):
    from relational_profiler.diff import diff_reports, nothing_changed, page

    a, _ = runs(tmp_path)
    d = json.loads(a.read_text("utf-8"))
    c = diff_reports(d, d)
    assert nothing_changed(c) and "Nothing changed" in page(c)


def test_baseline_run_has_a_what_changed_section(tmp_path):
    a, _ = runs(tmp_path)
    assert main(["profile", str(tmp_path / "v2"), "--baseline", str(a), "--out", str(tmp_path / "r.html"),
                 "--json", str(tmp_path / "r.json"), "-q"]) == 0
    page = (tmp_path / "r.html").read_text("utf-8")
    assert '<a href="#changes">What changed</a>' in page and '<section id="changes">' in page
    d = json.loads((tmp_path / "r.json").read_text("utf-8"))
    jsonschema.validate(d, schema())
    assert d["changes"]["tables_removed"] == ["legacy"]


def test_what_compare_needs(tmp_path, capsys):
    a, _ = runs(tmp_path)
    (tmp_path / "x.json").write_text("[]", encoding="utf-8")
    for bad, why in ((tmp_path / "none.json", "There is no file"), (tmp_path / "x.json", "is not a report written with profile --json")):
        assert main(["compare", str(a), str(bad), "--out", str(tmp_path / "c.html")]) == 2
        assert why in capsys.readouterr().err
    assert main(["compare", str(a), str(tmp_path / "v1"), "--out", str(tmp_path / "c.html"), "-q"]) == 0  # a report and the data
