"""The bundled demo dataset: the profiler must find every planted problem (see demo_data/README.txt)."""

import pytest

from relational_profiler import profile
from relational_profiler.cli import demo_path


@pytest.fixture(scope="module")
def demo():
    """The demo as shipped: its relational-profiler.yml accepts sales_rep_id and filters cancelled orders."""
    return profile(demo_path()).data


@pytest.fixture(scope="module")
def bare():
    """The same data without the links file."""
    return profile(demo_path(), config=False).data


def links(d):
    return {l["id"]: l for l in d["links"]}


def test_expected_links_are_found(demo, bare):
    acc = {l["id"] for l in bare["links"] if l["status"] in ("declared", "inferred")}
    assert acc == {
        "orders.customer_id -> customers.customer_id",
        "order_items.order_id -> orders.order_id",
        "order_items.sku -> products.sku",
        "payments.order_id -> orders.order_id",
        "products.warehouse_id -> warehouses.warehouse_id",
        "employees.manager_id -> employees.employee_id",
    }


def test_planted_orphans(demo):
    l = links(demo)
    orphans = {k: v["health"]["orphans"] for k, v in l.items() if v["health"]}
    assert orphans["orders.customer_id -> customers.customer_id"]["rows"] == 3
    assert orphans["order_items.order_id -> orders.order_id"]["rows"] == 5
    sku = orphans["order_items.sku -> products.sku"]
    assert sku["rows"] == 2 and sku["fixed_by_trim_and_case"] == 1 and sku["fixed_by_leading_zeros"] == 2
    assert orphans["employees.manager_id -> employees.employee_id"]["rows"] == 1
    assert orphans["payments.order_id -> orders.order_id"]["rows"] == 0
    assert demo["summary"]["orphan_rows"] == 11


def test_planted_totals(demo):
    t = {r["id"]: r for r in demo["totals"]}
    r = t["orders.total = sum(order_items.line_total)"]
    assert r["mismatches"] == 3
    assert {w["key"] for w in r["worst"]} == {"18", "58", "133"}
    assert r["filters"]["parent"] == "status <> 'cancelled'"


def test_planted_rule(demo):
    r = {x["id"]: x for x in demo["rules"]}["customers.zip decides customers.city"]
    assert r["confidence"] == "high" and r["exceptions"] == 1
    assert r["examples"] == [{"value": "98101", "usual": "Seattle", "usual_rows": 5, "other": "Tacoma",
                              "other_rows": 1}]
    rules_findings = [f for f in demo["findings"] if f["kind"] == "rule"]
    assert [f["rule"] for f in rules_findings] == ["customers.zip decides customers.city"]


def test_planted_duplicate(demo):
    r = next(x for x in demo["duplicates"] if x["table"] == "customers")
    assert [g["keys"] for g in r["groups"]] == [["14", "58"]]
    assert r["groups"][0]["confidence"] == "high" and "same email" in r["groups"][0]["matched"]
    assert [f["table"] for f in demo["findings"] if f["kind"] == "duplicates"] == ["customers"]


def test_planted_values(demo):
    found = {x["id"]: x for x in demo["value_checks"]}
    assert set(found) == {"customers.signup_date placeholder dates", "products.category spellings", "products.name broken letters"}
    assert all(x["confidence"] == "high" and x["exceptions"] == 1 for x in found.values())
    assert found["customers.signup_date placeholder dates"]["examples"] == [{"key": "47", "signup_date": "1900-01-01"}]
    assert "'D\u00e9cor brush 27'" in found["products.name broken letters"]["summary"]
    assert sum(1 for f in demo["findings"] if f["kind"] == "values") == 3 and demo["summary"]["value_checks"] == 3


def test_leading_zeros_stay_text(demo):
    cols = {(t["name"], c["name"]): c for t in demo["tables"] for c in t["columns"]}
    assert cols[("products", "sku")]["storage"] == "VARCHAR"
    assert cols[("customers", "zip")]["storage"] == "VARCHAR"
    assert str(cols[("customers", "zip")]["min"]).startswith("0")


def test_links_file_fixes_sales_rep_id(demo, bare):
    rep = links(demo)["orders.sales_rep_id -> employees.employee_id"]
    assert rep["status"] == "configured" and rep["health"]["orphans"]["rows"] == 0
    assert rep["evidence"][0] == "accepted in relational-profiler.yml (orders.sales_rep_id -> employees)"
    assert demo["config"]["path"].endswith("relational-profiler.yml")
    assert demo["summary"]["links"]["configured"] == 1
    assert links(bare)["orders.sales_rep_id -> employees.employee_id"]["status"] == "rejected"
    assert bare["config"] is None
    # without the file the cancelled orders are not filtered, and the report says how to filter them
    t = bare["totals"][0]
    assert t["filters"]["parent"] is None and t["mismatches"] == 23
    assert t["explanations"][0]["suggestion"] == "--where \"orders: status <> 'cancelled'\""
    assert not [s for s in demo["skipped"] if "relational-profiler" in s["file"]]  # the file is not a table


def test_trap_is_rejected(demo):
    rej = [l for l in demo["links"] if l["status"] == "rejected"]
    assert any(l["child"]["column"] == "quantity" for l in rej)
    assert all(l["score"] <= 0.3 for l in rej)


def test_demo_data_is_current():
    """The bundled CSVs are exactly what scripts/make_demo_data.py writes (skipped outside the repository)."""
    import importlib.util
    import shutil
    import tempfile
    from pathlib import Path

    script = Path(__file__).resolve().parent.parent / "scripts" / "make_demo_data.py"
    if not script.exists():
        pytest.skip("not running from the repository")
    spec = importlib.util.spec_from_file_location("make_demo_data", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with tempfile.TemporaryDirectory() as tmp:
        mod.OUT = Path(tmp)
        mod.main()
        for f in Path(tmp).glob("*.csv"):
            bundled = demo_path() / f.name
            assert bundled.read_bytes() == f.read_bytes(), f"{f.name} is out of date: run scripts/make_demo_data.py"
        shutil.rmtree(tmp, ignore_errors=True)
