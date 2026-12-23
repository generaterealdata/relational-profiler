import json
from importlib import resources

import jsonschema
import pytest

from relational_profiler import profile
from relational_profiler.loader import InputError

from conftest import write_csv, write_sqlite


def schema():
    return json.loads(resources.files("relational_profiler").joinpath("schema/report.schema.json").read_text("utf-8"))


def shop(folder):
    write_csv(folder, "customers", ["customer_id", "name", "zip"],
              [[str(i), f"Secret Name {i}", f"{i:05d}"] for i in range(1, 21)])
    write_csv(folder, "orders", ["order_id", "customer_id", "total", "status"],
              [[str(i), str(i % 20 + 1) if i != 5 else "77", "12.50", "paid"] for i in range(1, 31)])
    write_csv(folder, "order_items", ["item_id", "order_id", "line_total"],
              [[str(i), str(i % 30 + 1), "6.25"] for i in range(1, 61)])
    write_csv(folder, "employees", ["employee_id", "manager_id"], [["1", ""], ["2", "1"], ["3", "2"]])
    (folder / "empty.csv").write_text("a,b\n", encoding="utf-8")
    return folder


def test_json_matches_schema(folder):
    p = profile(shop(folder), generated_at="2026-12-21T00:00:00+00:00")
    jsonschema.validate(p.data, schema())
    s = p.data["summary"]
    assert s["tables"] == 5 and s["links"]["inferred"] == 3
    assert s["orphan_rows"] == 1 and s["links_with_orphans"] == 1
    assert s["self_references"] == 1
    assert s["totals_checks"] == 1 and s["totals_with_mismatches"] == 0
    kinds = [f["kind"] for f in p.data["findings"]]
    assert kinds[0] == "orphans" and "empty_table" in kinds
    assert p.data["findings"][0]["severity"] == "problem"


def test_deterministic(folder):
    a = profile(shop(folder), generated_at="x").to_json()
    b = profile(folder, generated_at="x").to_json()
    assert a == b


def test_sqlite_json_matches_schema(tmp_path):
    path = write_sqlite(tmp_path / "s.sqlite", """
        CREATE TABLE a (a_id INTEGER PRIMARY KEY, label TEXT, blob_col BLOB, n INTEGER);
        CREATE TABLE b (b_id INTEGER PRIMARY KEY, a_id INTEGER REFERENCES a(a_id), amount REAL);
        CREATE TABLE c (x INTEGER, y INTEGER, PRIMARY KEY (x, y));
        INSERT INTO a VALUES (1, 'one', x'00ff', 1), (2, 'two', NULL, 'text in an integer column'),
                             (3, 'x', NULL, 2.5);
        INSERT INTO b VALUES (1, 1, 2.5), (2, 3, 1.0);
        INSERT INTO c VALUES (1, 1), (1, 2);
    """)
    p = profile(path)
    jsonschema.validate(p.data, schema())
    assert p.data["source"]["kind"] == "sqlite"
    assert p.data["summary"]["links"]["declared"] == 1


def test_no_values_leaves_values_out(folder):
    p = profile(shop(folder), include_values=False)
    text = p.to_json()
    assert "Secret Name" not in text
    assert '"77"' not in text  # the orphan value
    jsonschema.validate(p.data, schema())


def test_failures(folder):
    p = profile(shop(folder))
    assert p.failures(["orphans"]) == [
        "orders.customer_id: 1 row (3.3% of those with a value) has no match in customers.customer_id; "
        "rows: orders.order_id 5"]
    assert p.failures(["totals"]) == []
    assert p.failures([]) == []
    with pytest.raises(InputError):
        p.failures(["nonsense"])


def test_bad_options(folder):
    with pytest.raises(InputError):
        profile(shop(folder), min_score=2)
    with pytest.raises(InputError):
        profile(folder, where=["orders: nope = 1"])


def test_round_trip(folder, tmp_path):
    from relational_profiler.result import Profile

    p = profile(shop(folder))
    out = p.write_json(tmp_path / "out" / "r.json")
    assert Profile.from_json(out).data == json.loads(p.to_json())


def test_link_table_gets_its_key_of_two_columns(folder):
    """Sakila film_actor: a table that only links two others has its key in the pair of columns. The
    pair is checked in the data and becomes the table's key: no note, no warning."""
    write_csv(folder, "actor", ["actor_id"], [[str(i)] for i in range(1, 11)])
    write_csv(folder, "film", ["film_id"], [[str(i)] for i in range(1, 21)])
    write_csv(folder, "film_actor", ["actor_id", "film_id"],
              [[str(a), str(f)] for a in range(1, 11) for f in range(1, 21) if (a + f) % 3 == 0])
    p = profile(folder)
    assert not [f for f in p.data["findings"] if f.get("table") == "film_actor"]
    t = {x["name"]: x for x in p.data["tables"]}["film_actor"]
    assert t["primary_key"] is None and t["warnings"] == []
    ck = t["composite_key"]
    assert ck["columns"] == ["actor_id", "film_id"] and ck["origin"] == "inferred" and ck["unique"]
    assert "every column of it links to another table: a link table" in ck["reasons"]
    assert p.data["summary"]["tables_without_key"] == 0 and p.data["summary"]["problems"] == 0
    assert "key <code>(actor_id, film_id)</code>" in p.html()
    assert "film_actor {" in p.mermaid() and "text actor_id PK,FK" in p.mermaid()


def test_no_key_of_one_or_two_columns(folder):
    """A table where no combination of key-like columns is unique keeps the plain "no key" warning."""
    write_csv(folder, "log", ["user_id", "event_code", "note"],
              [["1", "a", "x"], ["1", "a", "x"], ["2", "b", "z"]])
    p = profile(folder)
    t = p.data["tables"][0]
    assert t["composite_key"] is None and t["primary_key"] is None
    assert any("has no key" in w for w in t["warnings"])


def test_report_name_is_never_the_home_folder(tmp_path, monkeypatch):
    from relational_profiler.result import source_name

    d = tmp_path / "jane.doe" / "data"
    write_csv(d, "t", ["t_id"], [["1"]])
    assert source_name(d) == "jane.doe"  # any other folder
    monkeypatch.setattr("pathlib.Path.home", lambda: d.parent)
    assert source_name(d) == "data"
    monkeypatch.setattr("pathlib.Path.home", lambda: d / ".." / "data" / "..")  # the same folder, written in another way
    assert source_name(d) == "data"


def test_report_name(tmp_path):
    from relational_profiler.result import source_name

    for generic in ("csv", "data", "export", "output", "files", "tables", "CSV"):
        d = tmp_path / "sakila" / generic
        write_csv(d, "t", ["t_id"], [["1"]])
        assert source_name(d) == "sakila"
    d = tmp_path / "shop_2026"
    write_csv(d, "t", ["t_id"], [["1"]])
    assert source_name(d) == "shop_2026"
    assert source_name(d / "t.csv") == "t.csv"  # a file keeps its own name
    assert profile(tmp_path / "sakila" / "csv").data["source"]["name"] == "sakila"
    assert profile(d, name="Shop export, 21 Dec").data["source"]["name"] == "Shop export, 21 Dec"
