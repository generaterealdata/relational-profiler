from relational_profiler.columns import profile_columns
from relational_profiler.health import check_links, find_cycles, graph_summary
from relational_profiler.keys import find_links, find_primary_keys
from relational_profiler.loader import load

from conftest import write_csv, write_sqlite


def run(path, include_values=True):
    db = load(path)
    profile_columns(db)
    links = find_links(db, find_primary_keys(db))
    check_links(db, links, include_values=include_values)
    return db, {l.id: l for l in links}, links


def test_orphans_counts_and_samples(folder):
    write_csv(folder, "orders", ["order_id", "total"], [[str(i), "10"] for i in range(1, 21)])
    rows = [[str(i), str(i % 20 + 1)] for i in range(1, 41)]
    rows += [["41", "99"], ["42", "99"], ["43", "98"], ["44", ""]]
    write_csv(folder, "order_items", ["item_id", "order_id"], rows)
    _, l, _ = run(folder)
    h = l["order_items.order_id -> orders.order_id"].health
    assert h["child_rows"] == 44 and h["child_nulls"] == 1 and h["optional"]
    o = h["orphans"]
    assert o["rows"] == 3 and o["distinct_values"] == 2
    assert o["share"] == round(3 / 43, 4)
    assert o["samples"] == [{"value": "99", "count": 2}, {"value": "98", "count": 1}]
    assert h["cardinality"] == "1:N"
    assert h["children_per_parent"] == {"min": 2, "avg": 2.0, "max": 2}
    assert h["join_coverage"] == {"parent_keys": 20, "parents_with_children": 20, "share": 1.0}


def test_no_values_mode_hides_samples(folder):
    write_csv(folder, "orders", ["order_id"], [[str(i)] for i in range(1, 11)])
    write_csv(folder, "order_items", ["item_id", "order_id"], [[str(i), str(i)] for i in range(1, 12)])
    _, l, _ = run(folder, include_values=False)
    o = l["order_items.order_id -> orders.order_id"].health["orphans"]
    assert o["rows"] == 1 and o["samples"] == []


def test_one_to_one_and_coverage(folder):
    write_csv(folder, "customers", ["customer_id", "name"], [[str(i), f"N{i}"] for i in range(1, 11)])
    write_csv(folder, "customer_profiles", ["profile_id", "customer_id"], [[str(i), str(i)] for i in range(1, 6)])
    _, l, _ = run(folder)
    h = l["customer_profiles.customer_id -> customers.customer_id"].health
    assert h["cardinality"] == "1:1"
    assert h["join_coverage"]["share"] == 0.5
    assert h["orphans"]["rows"] == 0


def test_orphans_fixed_by_cleanup(folder):
    write_csv(folder, "regions", ["region_code", "name"], [["ab-1", "A"], ["cd-2", "C"], ["00e7", "E"]])
    write_csv(folder, "stores", ["store_id", "region_code"],
              [["1", "ab-1"], ["2", " ab-1"], ["3", "AB-1"], ["4", "cd-2"], ["5", "e7"], ["6", "ab-1"], ["7", "zz"]])
    _, l, _ = run(folder)
    o = l["stores.region_code -> regions.region_code"].health["orphans"]
    assert o["rows"] == 4
    assert o["fixed_by_trim_and_case"] == 2
    assert o["fixed_by_leading_zeros"] == 3


def test_self_reference_and_self_pointing(folder):
    write_csv(folder, "employees", ["employee_id", "name", "manager_id"], [
        ["1", "Ann", ""], ["2", "Bob", "1"], ["3", "Cy", "1"], ["4", "Di", "2"], ["5", "Ed", "9"], ["6", "Fay", "6"],
    ])
    _, l, _ = run(folder)
    h = l["employees.manager_id -> employees.employee_id"].health
    assert h["self_reference"] and h["self_pointing_rows"] == 1
    assert h["orphans"]["rows"] == 1


def test_cycle_detection(folder):
    write_csv(folder, "a", ["a_id", "b_id"], [[str(i), str(i % 4 + 1)] for i in range(1, 5)])
    write_csv(folder, "b", ["b_id", "c_id"], [[str(i), str(i % 4 + 1)] for i in range(1, 5)])
    write_csv(folder, "c", ["c_id", "a_id"], [[str(i), str(i % 4 + 1)] for i in range(1, 5)])
    write_csv(folder, "d", ["d_id", "a_id"], [[str(i), str(i % 4 + 1)] for i in range(1, 5)])
    db, _, links = run(folder)
    cycles = find_cycles(links)
    assert len(cycles) == 1
    assert cycles[0]["tables"] == ["a", "b", "c"]
    assert cycles[0]["links"] == ["a.b_id -> b.b_id", "b.c_id -> c.c_id", "c.a_id -> a.a_id"]
    g = graph_summary(db, links)
    assert g["leaf_tables"] == ["d"] and g["unlinked_tables"] == []


def test_no_cycle_for_self_reference_or_tree(folder):
    write_csv(folder, "employees", ["employee_id", "manager_id"], [["1", ""], ["2", "1"], ["3", "2"]])
    write_csv(folder, "teams", ["team_id", "lead_employee_id"], [["1", "1"], ["2", "3"]])
    _, _, links = run(folder)
    assert find_cycles(links) == []


def test_declared_link_to_empty_table_is_all_orphans(tmp_path):
    path = write_sqlite(tmp_path / "d.sqlite", """
        CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(customer_id));
        INSERT INTO orders VALUES (1, 7), (2, 8), (3, NULL);
    """)
    _, l, _ = run(path)
    h = l["orders.customer_id -> customers.customer_id"].health
    assert h["orphans"]["rows"] == 2 and h["orphans"]["share"] == 1.0
    assert h["cardinality"] is None and h["join_coverage"]["share"] is None
