from relational_profiler import profile
from relational_profiler.columns import profile_columns
from relational_profiler.loader import load

from conftest import write_csv


def _profiled(folder, include_values=True):
    db = load(folder)
    profile_columns(db, include_values=include_values)
    return db


def test_basic_profile(folder):
    write_csv(folder, "t", ["id", "qty", "price", "name", "day"], [
        ["1", "2", "1.5", "Ann", "2024-01-01"],
        ["2", "2", "2.5", "Bob ", "2024-01-03"],
        ["3", "5", "", "bob", "2024-02-01"],
        ["4", "", "4.0", "Cy", "2024-03-01"],
    ])
    db = _profiled(folder)
    cols = {c.name: c.profile for c in db.table("t").columns}
    assert cols["id"]["unique"] and cols["id"]["nulls"] == 0 and cols["id"]["distinct"] == 4
    assert cols["qty"]["nulls"] == 1 and cols["qty"]["null_share"] == 0.25
    assert cols["qty"]["min"] == 2 and cols["qty"]["max"] == 5
    assert cols["qty"]["top_values"][0] == {"value": 2, "count": 2}
    assert cols["price"]["mean"] == 8.0 / 3 or abs(cols["price"]["mean"] - 2.666667) < 1e-5
    assert cols["name"]["length"] == {"min": 2, "max": 4, "avg": 3.0}
    assert any("spaces" in w for w in cols["name"]["warnings"])
    assert any("upper/lower case" in w for w in cols["name"]["warnings"])
    assert cols["day"]["min"] == "2024-01-01" and cols["day"]["max"] == "2024-03-01"
    h = cols["price"]["histogram"]
    assert sum(b["count"] for b in h["bins"]) == 3
    assert cols["day"]["histogram"] and sum(b["count"] for b in cols["day"]["histogram"]["bins"]) == 4
    # small integer ranges get one bin per value
    q = cols["qty"]["histogram"]
    assert q["per_value"] and [b["from"] for b in q["bins"]] == [2, 3, 4, 5]
    assert [b["count"] for b in q["bins"]] == [2, 0, 0, 1]
    assert cols["id"]["top_values"] == []  # all distinct: no top values


def test_include_values_off(folder):
    write_csv(folder, "t", ["name", "n"], [["Ann", "1"], ["Ann", "2"]])
    db = _profiled(folder, include_values=False)
    p = {c.name: c.profile for c in db.table("t").columns}
    assert p["name"]["top_values"] == [] and p["name"]["min"] is None
    assert p["n"]["min"] == 1  # numbers are kept


def test_empty_and_constant(folder):
    (folder / "e.csv").write_text("a,b\n", encoding="utf-8")
    write_csv(folder, "c", ["k", "v"], [["x", ""], ["x", ""]])
    db = _profiled(folder)
    e = db.table("e").columns[0].profile
    assert e["rows"] == 0 and e["null_share"] is None and e["histogram"] is None
    c = {col.name: col.profile for col in db.table("c").columns}
    assert any("constant" in w for w in c["k"]["warnings"])
    assert any("every value is empty" in w for w in c["v"]["warnings"])


def test_column_names_that_are_also_names_inside_our_queries(folder):
    """One-letter columns: a query must not take a column of the data for one of its own names."""
    names = list("bcdefgiknoprstuvxyz") + ["rn", "tot", "top", "key_id", "n_rows", "nn0", "v0"]
    write_csv(folder, "a", ["a_id", *names], [[i, *[(i * (j + 3)) % (7 + j) + j / 2 for j in range(len(names))]]
                                              for i in range(1, 61)])
    write_csv(folder, "w", ["w_id", "a_id", *names], [[i, i % 60 + 1, *[f"{n}{i % 4}" for n in names]] for i in range(1, 121)])
    d = profile(folder).data
    assert {t["name"]: len(t["columns"]) for t in d["tables"]} == {"a": len(names) + 1, "w": len(names) + 2}
    assert next(c for c in d["tables"][0]["columns"] if c["name"] == "b")["histogram"]


def test_a_large_table_is_described_like_a_small_one(folder, monkeypatch):
    """Its columns are counted one after the other, and a second time only when a value has capitals or spaces."""
    towns = ["Oslo", "oslo ", "Bergen", "bergen", "Voss", None]
    write_csv(folder, "visits", ["visit_id", "code", "town", "day", "amount", "nothing"], [
        [str(i), f"k-{i % 9}", towns[i % 6], f"2025-01-{i % 28 + 1:02d}", f"{i / 4}", None] for i in range(1, 61)])
    tables = profile(folder).data["tables"]
    [town] = [c for c in tables[0]["columns"] if c["name"] == "town"]
    assert (town["distinct"], town["distinct_after_trim_and_case"], town["nulls"]) == (5, 3, 10)
    monkeypatch.setattr("relational_profiler.columns.LARGE", 1)
    assert profile(folder).data["tables"] == tables
