"""The links file, relational-profiler.yml."""

import json

import jsonschema
import pytest

from relational_profiler import profile
from relational_profiler.cli import main
from relational_profiler.config import find_config, load_config
from relational_profiler.loader import InputError

from conftest import write_csv, write_sqlite
from test_result import schema


def shop(folder):
    write_csv(folder, "employees", ["employee_id", "name"], [[str(i), f"E{i}"] for i in range(1, 13)])
    write_csv(folder, "customers", ["customer_id", "name"], [[str(i), f"C{i}"] for i in range(1, 61)])
    write_csv(folder, "warehouses", ["warehouse_id", "city"], [[str(i), f"W{i}"] for i in range(1, 5)])
    write_csv(folder, "orders", ["order_id", "customer_id", "sales_rep_id", "status", "total", "updated_by"],
              [[str(i), str(i % 60 + 1), str(i % 9 + 4), "cancelled" if i % 10 == 0 else "paid",
                "0" if i % 10 == 0 else "12.50", str(i % 12 + 1)] for i in range(1, 101)])
    write_csv(folder, "order_items", ["item_id", "order_id", "quantity", "line_total"],
              [[str(i), str(i % 100 + 1), str(i % 4 + 1), "6.25"] for i in range(1, 201)])
    write_csv(folder, "audit_log", ["audit_id", "order_id"], [[str(i), str(i + 500)] for i in range(1, 11)])
    return folder


def write_cfg(folder, text):
    (folder / "relational-profiler.yml").write_text(text, encoding="utf-8")
    return folder / "relational-profiler.yml"


def by_id(p):
    return {l["id"]: l for l in p.data["links"]}


def test_without_a_file_the_guard_holds_sales_rep_id_back(folder):
    p = profile(shop(folder))
    assert by_id(p)["orders.sales_rep_id -> employees.employee_id"]["status"] == "rejected"
    assert p.data["config"] is None


def test_accept_names_a_parent_for_a_held_back_column(folder):
    write_cfg(shop(folder), "links:\n  accept:\n    - orders.sales_rep_id -> employees\n")
    p = profile(folder)
    l = by_id(p)["orders.sales_rep_id -> employees.employee_id"]
    assert l["status"] == "configured" and l["health"]["orphans"]["rows"] == 0
    assert l["evidence"][0] == "accepted in relational-profiler.yml (orders.sales_rep_id -> employees)"
    assert "it would have been held back; the links file says it is a link" in l["evidence"]
    assert p.data["summary"]["links"]["configured"] == 1
    assert p.data["config"]["accepted"] == ["orders.sales_rep_id -> employees"]
    # it is a real link now: in the diagram, solid, and in the Markdown
    assert "employees ||--o{ orders" in p.mermaid()
    assert ">links file<" in p.html()
    jsonschema.validate(p.data, schema())


def test_accept_with_a_column_and_with_orphans(folder):
    shop(folder)
    write_csv(folder, "orders_extra", ["order_id", "rep"], [["1", "4"], ["2", "99"]])
    write_cfg(folder, "links:\n  accept:\n    - orders_extra.rep -> employees.employee_id\n")
    l = by_id(profile(folder))["orders_extra.rep -> employees.employee_id"]
    assert l["status"] == "configured" and l["health"]["orphans"]["rows"] == 1


def test_reject_a_link_and_a_whole_column(folder):
    shop(folder)
    p = profile(folder)
    assert by_id(p)["order_items.order_id -> orders.order_id"]["status"] == "inferred"
    write_cfg(folder, "links:\n  reject:\n    - order_items.order_id -> orders.order_id\n"
                      "    - orders.customer_id -> *\n")
    p = profile(folder)
    links = by_id(p)
    assert links["order_items.order_id -> orders.order_id"]["status"] == "rejected"
    assert links["order_items.order_id -> orders.order_id"]["reason"] == "rejected in relational-profiler.yml"
    assert not [l for l in p.data["links"] if l["child"]["column"] == "customer_id" and l["status"] != "rejected"]
    assert "rejected in relational-profiler.yml (orders.customer_id -> *)" in \
        links["orders.customer_id -> customers.customer_id"]["note"]
    assert p.data["summary"]["totals_checks"] == 0  # the totals check needs the link that was rejected


def test_reject_a_declared_link(tmp_path):
    path = write_sqlite(tmp_path / "s.sqlite", """
        CREATE TABLE a (a_id INTEGER PRIMARY KEY);
        CREATE TABLE b (b_id INTEGER PRIMARY KEY, a_id INTEGER REFERENCES a(a_id));
        INSERT INTO a VALUES (1), (2); INSERT INTO b VALUES (1, 1), (2, 7);
    """)
    write_cfg(tmp_path, "links:\n  reject:\n    - b.a_id -> a\n")  # beside the SQLite file
    p = profile(path)
    l = by_id(p)["b.a_id -> a.a_id"]
    assert l["status"] == "rejected" and "declared in the database, but rejected" in l["note"]
    assert p.data["summary"]["orphan_rows"] == 0


def test_ignore_tables_and_columns(folder):
    shop(folder)
    p = profile(folder)
    assert "audit_log" in {t["name"] for t in p.data["tables"]}
    assert by_id(p)["orders.updated_by -> employees.employee_id"]["status"] == "rejected"
    write_cfg(folder, "ignore:\n  tables: [audit_*]\n  columns: ['*.updated_by']\n")
    p = profile(folder)
    assert "audit_log" not in {t["name"] for t in p.data["tables"]}
    assert {"file": "audit_log.csv", "reason": "ignored in relational-profiler.yml"} in p.data["skipped"]
    assert not [l for l in p.data["links"] if l["child"]["column"] == "updated_by"]
    assert "updated_by" in {c["name"] for t in p.data["tables"] for c in t["columns"]}  # still profiled


def test_totals_and_where_and_settings(folder):
    write_cfg(shop(folder), """
totals:
  - check: orders.total = sum(order_items.line_total)
    tolerance: 0.5
    where:
      orders: status = 'paid'
where:
  orders: status <> 'cancelled'
settings:
  auto_totals: false
  min_score: 0.7
""")
    p = profile(folder)
    [t] = p.data["totals"]
    assert t["origin"] == "config" and t["tolerance"]["absolute"] == 0.5
    assert t["filters"]["parent"] == "status = 'paid'"  # the check's own filter wins
    assert t["mismatches"] == 0
    assert p.data["settings"]["min_score"] == 0.7 and p.data["settings"]["auto_totals"] is False
    assert p.data["settings"]["where"] == {"orders": "status <> 'cancelled'"}
    # arguments win over the file
    p = profile(folder, min_score=0.5, where={"orders": "1 = 1"})
    assert p.data["settings"]["min_score"] == 0.5 and p.data["settings"]["where"] == {"orders": "1 = 1"}


def test_config_option_and_no_config(folder, tmp_path, capsys):
    shop(folder)
    other = tmp_path / "elsewhere.yml"
    other.write_text("links:\n  accept:\n    - orders.sales_rep_id -> employees\n", encoding="utf-8")
    out = ["--json", str(tmp_path / "r.json")]
    assert main(["profile", str(folder), *out, "--config", str(other)]) == 0
    text = capsys.readouterr().out
    assert f"Links file: {other}" in text and "1 from the links file" in text
    assert json.loads((tmp_path / "r.json").read_text("utf-8"))["config"]["path"] == str(other)
    write_cfg(folder, "links:\n  accept:\n    - orders.sales_rep_id -> employees\n")
    assert main(["profile", str(folder), *out, "--no-config", "-q"]) == 0
    assert json.loads((tmp_path / "r.json").read_text("utf-8"))["config"] is None
    with pytest.raises(SystemExit) as exc:  # a usage error, from argparse
        main(["profile", str(folder), *out, "--config", str(other), "--no-config"])
    assert exc.value.code == 2


def test_find_config(tmp_path):
    assert find_config(tmp_path) is None
    (tmp_path / "relational-profiler.yaml").write_text("{}", encoding="utf-8")
    assert find_config(tmp_path).name == "relational-profiler.yaml"
    assert find_config(tmp_path / "shop.sqlite").name == "relational-profiler.yaml"  # beside a single file


@pytest.mark.parametrize("text, message", [
    ("linkz: []\n", "unknown section linkz"),
    ("links:\n  accept:\n    - orders.sales_rep_id employees\n", "is not a link"),
    ("links:\n  accept:\n    - orders -> employees\n", "must be table.column"),
    ("links:\n  accept:\n    - orders.sales_rep_id -> *\n", "needs a parent table"),
    ("links:\n  keep: []\n", "takes two lists: accept and reject"),
    ("links:\n  accept: [\n", "is not valid YAML (line"),
    ("settings:\n  min_score: high\n", "must be a number"),
    ("settings:\n  speed: 1\n", "settings takes"),
    ("ignore:\n  columns: [updated_by]\n", "must be table.column"),
    ("where:\n  orders: [1, 2]\n", "must map table names to SQL conditions"),
    ("totals:\n  - check: a.b = sum(c.d)\n    tol: 1\n", "write a check as"),
    ("version: 2\n", "version 2 is not supported"),
    ("- a\n- b\n", "must be a mapping"),
])
def test_bad_files_are_input_errors(tmp_path, text, message):
    path = tmp_path / "relational-profiler.yml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(InputError, match=message.replace("(", r"\(").replace("[", r"\[")):
        load_config(path)


@pytest.mark.parametrize("rule, message", [
    ("orders.sales_rep_id -> staff", "no table named 'staff'"),
    ("orders.rep -> employees", "table orders has no column 'rep'"),
    ("orders.sales_rep_id -> employees.emp", "table employees has no column 'emp'"),
])
def test_unknown_names_in_accept(folder, capsys, rule, message):
    write_cfg(shop(folder), f"links:\n  accept:\n    - {rule}\n")
    with pytest.raises(InputError, match=message):
        profile(folder)
    assert main(["profile", str(folder), "--json", str(folder.parent / "r.json")]) == 2


def test_parent_without_a_key_needs_a_column(folder):
    shop(folder)
    write_csv(folder, "notes", ["text"], [["a"], ["a"]])
    write_cfg(folder, "links:\n  accept:\n    - orders.status -> notes\n")
    with pytest.raises(InputError, match="notes has no single-column key, so name the column"):
        profile(folder)


def test_names_are_matched_without_case(folder):
    write_cfg(shop(folder), "links:\n  accept:\n    - ORDERS.Sales_Rep_ID -> Employees\n")
    assert by_id(profile(folder))["orders.sales_rep_id -> employees.employee_id"]["status"] == "configured"
