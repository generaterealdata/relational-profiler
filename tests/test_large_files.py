"""Large files: samples whose links are still checked against every key of the file, and clear messages when memory
runs out."""

import json
import sqlite3
import zipfile

import duckdb
import jsonschema
import pytest

from relational_profiler import profile
from relational_profiler.cli import main
from relational_profiler.loader import InputError, stop_if_full

from conftest import write_csv
from test_result import schema

PARENTS, CHILDREN = 5000, 3000


@pytest.fixture
def shop(folder):
    write_csv(folder, "customers", ["customer_id", "name"], [[str(i), f"c{i}"] for i in range(1, PARENTS + 1)])
    write_csv(folder, "orders", ["order_id", "customer_id", "amount"],
              [[str(i), str(PARENTS + 9 if i in (7, 20) else PARENTS - i), str(i % 13)] for i in range(1, CHILDREN + 1)])
    return folder


def test_orphans_are_checked_against_the_whole_file(shop, tmp_path):
    p = profile(shop, sample=500, orphans_out=tmp_path / "out")
    jsonschema.validate(p.data, schema())
    # the customers these orders point at are all outside the 500 customers that were read
    [o] = p.orphans
    assert (o["link"], o["rows"], o["keys"]) == ("orders.customer_id -> customers.customer_id", 2, ["7", "20"])
    link = next(l for l in p.accepted_links)
    assert link["health"]["orphans"]["checked_in_full_file"] and link["health"]["orphans"]["estimated_rows"] == 12
    assert "looked up in the whole file" in p.data["findings"][0]["message"]
    t = {t["name"]: t for t in p.data["tables"]}
    assert t["customers"]["rows"] == 500 and t["customers"]["sample"] == {
        "rows_read": 500, "estimated_rows": PARENTS, "method": "first", "note": None}
    assert len(p.orphan_files[0].read_text().splitlines()) == 3
    assert "every row of its file" in p.html()


def test_random_sample_is_repeatable(shop):
    a, b = (profile(shop, sample=400, sample_method="random", generated_at="x") for _ in range(2))
    assert a.data == b.data
    c = next(c for t in a.data["tables"] if t["name"] == "customers" for c in t["columns"] if c["name"] == "customer_id")
    assert int(c["max"]) > 1000  # not the first 400
    assert "a random sample of 400 rows of 5,000" in " ".join(f["message"] for f in a.data["findings"])


def test_composite_key_of_a_sampled_file(folder):
    write_csv(folder, "stock", ["product_code", "site_code", "level"],
              [[f"P{i:04d}", f"S{j}", "1"] for i in range(1500) for j in range(2)])
    write_csv(folder, "moves", ["move_id", "product_code", "site_code"],
              [[str(i), f"P{1499 - i:04d}", "S1" if i != 4 else "S7"] for i in range(900)])
    p = profile(folder, sample=300)
    o = next(l["health"]["orphans"] for l in p.accepted_links if len(l["child"]["columns"]) == 2)
    assert o["rows"] == 1 and o["checked_in_full_file"]


@pytest.mark.parametrize("kind", ["parquet", "sqlite", "duckdb", "zip"])
def test_other_formats(shop, tmp_path, kind):
    con = duckdb.connect()
    if kind == "parquet":
        path = tmp_path / "pq"
        path.mkdir()
        for t in ("customers", "orders"):
            con.execute(f"COPY (FROM read_csv('{(shop / (t + '.csv')).as_posix()}')) TO '{(path / t).as_posix()}.parquet'")
    elif kind == "duckdb":
        path = tmp_path / "shop.duckdb"
        with duckdb.connect(str(path)) as out:
            for t in ("customers", "orders"):
                out.execute(f"CREATE TABLE {t} AS FROM read_csv('{(shop / (t + '.csv')).as_posix()}')")
    elif kind == "zip":
        path = tmp_path / "shop.zip"
        with zipfile.ZipFile(path, "w") as z:
            for t in ("customers", "orders"):
                z.write(shop / f"{t}.csv", f"{t}.csv")
    else:
        path = tmp_path / "shop.db"
        out = sqlite3.connect(path)
        for t in ("customers", "orders"):
            rows = con.execute(f"FROM read_csv('{(shop / (t + '.csv')).as_posix()}')")
            names = [d[0] for d in rows.description]
            out.execute(f"CREATE TABLE {t} ({', '.join(names)})")
            out.executemany(f"INSERT INTO {t} VALUES ({', '.join('?' * len(names))})", rows.fetchall())
        out.commit()
        out.close()
    con.close()
    p = profile(path, sample=500)
    assert [(o["link"], o["rows"]) for o in p.orphans] == [("orders.customer_id -> customers.customer_id", 2)]


def test_cli(shop, tmp_path, capsys):
    out = tmp_path / "r.json"
    assert main(["profile", str(shop), "--sample", "500", "--json", str(out), "--fail-on", "orphans"]) == 1
    assert json.loads(out.read_text(encoding="utf-8"))["summary"]["orphan_rows"] == 2
    assert main(["profile", str(shop), "--sample", "0", "--json", str(out)]) == 2
    assert "at least 1 row" in capsys.readouterr().err


def test_sample_larger_than_the_file_reads_it_all(shop):
    p = profile(shop, sample=1_000_000)
    assert all(t["sample"] is None for t in p.data["tables"]) and p.data["summary"]["orphan_rows"] == 2


def test_out_of_memory_is_a_clear_message(folder, tmp_path, monkeypatch, capsys):
    write_csv(folder, "big", ["big_id"] + [f"c{i}" for i in range(12)],
              [[str(i)] + [f"some longer text {i * k}" for k in range(12)] for i in range(30_000)])
    monkeypatch.setenv("RELATIONAL_PROFILER_MEMORY", "12MB")
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json")]) == 2
    err = capsys.readouterr().err
    assert "Not enough memory" in err and "--sample 1000000" in err and "Traceback" not in err
    monkeypatch.setenv("RELATIONAL_PROFILER_MEMORY", "lots")
    assert main(["profile", str(folder)]) == 2
    assert "must be a size" in capsys.readouterr().err


def test_full_disk_is_a_clear_message():
    with pytest.raises(InputError, match="Not enough disk space while reading x"):
        stop_if_full(OSError(28, "No space left on device"), "reading x")
    stop_if_full(OSError(2, "something else"))  # left to the caller


def test_a_large_file_works_in_a_temporary_file(shop, monkeypatch):
    from relational_profiler import loader

    monkeypatch.setattr(loader, "LARGE_BYTES", 1000)
    p = profile(shop)
    assert p.data["summary"]["orphan_rows"] == 2 and p.data["summary"]["rows"] == PARENTS + CHILDREN


def test_totals_are_not_checked_over_part_of_the_child_rows(tmp_path):
    items = [(i, 1 + i % 50, i % 9 + 1) for i in range(1, 1001)]
    sums = {}
    for _, order, amount in items:
        sums[order] = sums.get(order, 0) + amount
    (tmp_path / "orders.csv").write_text("order_id,total\n" + "".join(f"{o},{s}\n" for o, s in sums.items()), "utf-8")
    (tmp_path / "order_items.csv").write_text("item_id,order_id,line_total\n"
                                              + "".join(f"{a},{b},{c}\n" for a, b, c in items), "utf-8")
    assert profile(tmp_path).data["totals"][0]["mismatches"] == 0
    # 990 of 1,000 rows read: ten orders would look wrong
    p = profile(tmp_path, sample=990)
    assert p.data["totals"] == [] and not [f for f in p.data["findings"] if f["kind"] == "totals"]
    # a check that was asked for says that it was not done
    p = profile(tmp_path, sample=990, totals=["orders.total=order_items.line_total"])
    assert p.data["totals"] == []
    assert "was not done: only part of order_items was read" in p.to_json()


def test_a_wide_file_read_from_disk_is_read_like_a_small_one(folder, monkeypatch):
    from relational_profiler import loader

    kinds = [lambda i, k: str(i * k % 97), lambda i, k: f"{i * k % 50}.5", lambda i, k: f"2025-0{1 + i % 9}-1{k % 10}", lambda i, k: ["true", "false"][i * k % 2],
             lambda i, k: ["red", "green", "n/a"][i * k % 3], lambda i, k: f"0{i * k % 1000:04d}", lambda i, k: "" if i % 3 else f"{k} kg"]
    write_csv(folder, "export", ["row_id"] + [f"c{k}" for k in range(74)], [[str(i)] + [kinds[k % 7](i, k + 1) for k in range(74)] for i in range(1, 121)])
    small = profile(folder).data
    monkeypatch.setattr(loader, "LARGE_BYTES", 1000)
    large = profile(folder).data
    assert small["tables"][0]["column_count"] == 75 and small["tables"][0]["columns"] == large["tables"][0]["columns"]
    assert [f["message"] for f in small["findings"]] == [f["message"] for f in large["findings"]]
    assert {c["type"] for c in large["tables"][0]["columns"]} == {"integer", "decimal", "date", "boolean", "text"}
