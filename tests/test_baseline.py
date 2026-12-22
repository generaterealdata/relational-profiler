"""--baseline: fail only on problems that are new compared with an earlier run."""

import json

import jsonschema

from relational_profiler import profile
from relational_profiler.cli import main
from relational_profiler.result import Profile

from conftest import write_csv
from test_result import schema


def data(folder, customer_orphans=1, item_orphans=True, payment_orphans=False):
    write_csv(folder, "customers", ["customer_id"], [[str(i)] for i in range(1, 21)])
    write_csv(folder, "orders", ["order_id", "customer_id"],
              [[str(i), "99" if i <= customer_orphans else str(i % 20 + 1)] for i in range(1, 41)])
    write_csv(folder, "order_items", ["item_id", "order_id"],
              [[str(i), "555" if item_orphans and i == 1 else str(i % 40 + 1)] for i in range(1, 61)])
    write_csv(folder, "payments", ["payment_id", "order_id"],
              [[str(i), "777" if payment_orphans and i == 2 else str(i % 40 + 1)] for i in range(1, 31)])
    return folder


def test_compare_new_fixed_unchanged_worse(tmp_path):
    before = profile(data(tmp_path / "a"))
    after = profile(data(tmp_path / "b", customer_orphans=3, item_orphans=False, payment_orphans=True))
    cmp = after.compare(before, fail_on=["orphans"])
    assert [x["issue"] for x in cmp["new"]] == ["orphans: payments.order_id -> orders.order_id"]
    assert [x["issue"] for x in cmp["fixed"]] == ["orphans: order_items.order_id -> orders.order_id"]
    assert [x["issue"] for x in cmp["unchanged"]] == ["orphans: orders.customer_id -> customers.customer_id"]
    assert cmp["worse"] == [{"issue": "orphans: orders.customer_id -> customers.customer_id", "before": 1, "now": 3,
                             "message": cmp["worse"][0]["message"]}]
    after.apply_baseline(before, ["orphans"])
    jsonschema.validate(after.data, schema())
    assert "Compared with the baseline: 1 new, 1 fixed, 1 unchanged." in after.markdown()
    assert "Compared with the baseline" in after.html()


def test_cli_fails_only_on_new_problems(tmp_path, capsys):
    base = tmp_path / "baseline.json"
    assert main(["profile", str(data(tmp_path / "a")), "--json", str(base), "-q"]) == 0
    # same messy data: orphans exist, but none are new
    assert main(["profile", str(tmp_path / "a"), "--json", str(tmp_path / "same.json"), "--baseline", str(base),
                 "--fail-on", "orphans"]) == 0
    out = capsys.readouterr().out
    assert "Compared with the baseline" in out and "0 new, 0 fixed, 2 unchanged" in out
    # a new broken link fails the run, and only it is listed
    code = main(["profile", str(data(tmp_path / "b", payment_orphans=True)), "--json", str(tmp_path / "b.json"),
                 "--baseline", str(base), "--fail-on", "orphans"])
    assert code == 1
    cap = capsys.readouterr()
    assert "new since the baseline" in cap.err
    assert "payments.order_id: 1 row" in cap.err and "orders.customer_id" not in cap.err
    assert "new: payments.order_id" in cap.out
    saved = json.loads((tmp_path / "b.json").read_text("utf-8"))
    assert [x["issue"] for x in saved["baseline"]["new"]] == ["orphans: payments.order_id -> orders.order_id"]


def test_baseline_without_fail_on_only_reports(tmp_path, capsys):
    base = tmp_path / "baseline.json"
    profile(data(tmp_path / "a", item_orphans=False)).write_json(base)
    assert main(["profile", str(data(tmp_path / "b")), "--json", str(tmp_path / "r.json"),
                 "--baseline", str(base)]) == 0
    assert "1 new, 0 fixed, 1 unchanged" in capsys.readouterr().out


def test_bad_baseline_is_an_input_error(tmp_path, capsys):
    folder = data(tmp_path / "a")
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"),
                 "--baseline", str(tmp_path / "missing.json")]) == 2
    assert "There is no file" in capsys.readouterr().err
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "--baseline", str(tmp_path)]) == 2
    assert "--baseline needs a JSON file written with profile --json" in (err := capsys.readouterr().err) and "is a folder" in err
    junk = tmp_path / "junk.json"
    junk.write_text("not json", encoding="utf-8")
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "--baseline", str(junk)]) == 2
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"hello": 1}), encoding="utf-8")
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "--baseline", str(other)]) == 2
    assert capsys.readouterr().err.count("is not one") == 2


def test_problems_are_matched_by_link_not_by_their_words(tmp_path):
    before = profile(data(tmp_path / "a"))
    old = json.loads(before.to_json())
    for f in old["findings"]:
        f.pop("rows", None)
        f["message"] = "older wording"
    cmp = profile(tmp_path / "a").compare(Profile(old), ["orphans"])
    assert len(cmp["unchanged"]) == 2 and not cmp["new"] and not cmp["worse"]


def test_fail_on_growth(tmp_path, capsys):
    """Growth of a known problem is reported, and fails only when asked, past an optional limit."""
    base = tmp_path / "baseline.json"
    assert main(["profile", str(data(tmp_path / "a", customer_orphans=4)), "--json", str(base), "-q"]) == 0
    grown = data(tmp_path / "b", customer_orphans=5)  # 4 -> 5 orphan rows: +1 row, +25%
    args = ["profile", str(grown), "--json", str(tmp_path / "r.json"), "--baseline", str(base), "--fail-on", "orphans"]
    assert main(args) == 0  # default: growth is reported, not a failure
    assert "worse: orphans: orders.customer_id -> customers.customer_id: 4 -> 5 rows" in capsys.readouterr().out
    assert main(args + ["--fail-on-growth"]) == 1
    err = capsys.readouterr().err
    assert "--fail-on-growth rows:0" in err and "grew from 4 to 5 rows: orders.customer_id" in err
    assert main(args + ["--fail-on-growth", "rows:1"]) == 0  # +1 is not more than 1
    assert main(args + ["--fail-on-growth", "rows:0"]) == 1
    assert main(args + ["--fail-on-growth", "pct:30"]) == 0  # +25%
    assert main(args + ["--fail-on-growth", "pct:20"]) == 1
    saved = json.loads((tmp_path / "r.json").read_text("utf-8"))
    jsonschema.validate(saved, schema())
    assert saved["baseline"]["growth_limit"] == "pct:20"
    assert saved["baseline"]["grown"][0]["extra"] == 1 and saved["baseline"]["grown"][0]["percent"] == 25.0


def test_fail_on_growth_without_fail_on_and_bad_limits(tmp_path, capsys):
    base = tmp_path / "baseline.json"
    main(["profile", str(data(tmp_path / "a", customer_orphans=2)), "--json", str(base), "-q"])
    grown = str(data(tmp_path / "b", customer_orphans=6))
    out = ["--json", str(tmp_path / "r.json")]
    assert main(["profile", grown, *out, "--baseline", str(base), "--fail-on-growth", "rows:3"]) == 1
    assert "--fail-on-growth rows:3" in capsys.readouterr().err
    assert main(["profile", grown, *out, "--fail-on-growth"]) == 2  # needs --baseline
    assert "needs --baseline" in capsys.readouterr().err
    for bad in ("rows", "pct:x", "lines:3", "rows:-1"):
        assert main(["profile", grown, *out, "--baseline", str(base), "--fail-on-growth", bad]) == 2


def test_growth_limits():
    from relational_profiler.result import grown_past, parse_growth_limit

    assert parse_growth_limit(None) == ("rows", 0) and parse_growth_limit("pct:2.5") == ("pct", 2.5)
    cmp = {"worse": [{"issue": "a", "before": 100, "now": 104, "message": "m"},
                     {"issue": "b", "before": 0, "now": 1, "message": "m"}]}
    assert [g["issue"] for g in grown_past(cmp, "pct:5")] == ["b"]  # from 0 is always past a percent limit
    assert [g["issue"] for g in grown_past(cmp, "rows:3")] == ["a"]
