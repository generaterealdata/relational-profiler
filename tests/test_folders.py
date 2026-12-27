"""Folders with sub-folders: the parts of one table, tables that lie beside each other, partition folders, and what is left out."""

import re
import zipfile

import duckdb
import pytest

from relational_profiler import profile
from relational_profiler.cli import main

from conftest import write_csv

CUSTOMERS, ORDERS = ["customer_id", "name", "city"], ["order_id", "customer_id", "order_date", "total"]


def customers(n=40):
    return [[i, f"Person {i}", ("Oslo", "Moss")[i % 2]] for i in range(1, n + 1)]


def orders(n=60, start=1, year=2025):
    return [[i, i % 40 + 1, f"{year}-{i % 12 + 1:02d}-{i % 28 + 1:02d}", i * 1.5] for i in range(start, start + n)]


def tables(path, **more):
    p = profile(path, **more)
    return p, {t["name"]: t for t in p.data["tables"]}


def test_different_tables_in_one_sub_folder(folder):
    """data/raw/customers.csv and data/raw/orders.csv are two tables, and linked."""
    write_csv(folder, "cities", ["city", "country"], [["Oslo", "NO"], ["Moss", "NO"]])
    write_csv(folder / "raw", "customers", CUSTOMERS, customers())
    write_csv(folder / "raw", "orders", ORDERS, orders() + [[61, 999, "2025-01-01", 5]])
    p, t = tables(folder)
    assert list(t) == ["cities", "customers", "orders"] and t["orders"]["source"] == "raw/orders.csv"
    links = {l["id"]: l["health"]["orphans"]["rows"] for l in p.data["links"] if l["health"]}
    assert links["orders.customer_id -> customers.customer_id"] == 1
    assert not p.data["skipped"]


def test_the_same_tables_for_each_year(folder):
    """Two tables of one name are called after their folders, too; the orders of 2024 belong to the customers of 2024."""
    for year, start in ((2024, 1), (2025, 61)):
        write_csv(folder / str(year), "customers", CUSTOMERS, customers(40 if year == 2024 else 50))
        write_csv(folder / str(year), "orders", ORDERS, orders(60, start, year))
    p, t = tables(folder)
    assert set(t) == {"2024_customers", "2024_orders", "2025_customers", "2025_orders"}
    assert {l["id"] for l in p.data["links"] if l["health"]} == {f"{y}_orders.customer_id -> {y}_customers.customer_id" for y in (2024, 2025)}
    assert not [f for f in p.data["findings"] if f["severity"] != "note"]


def test_a_file_at_the_top_keeps_its_name(folder):
    write_csv(folder, "customers", CUSTOMERS, customers())
    write_csv(folder / "archive", "customers", CUSTOMERS, customers(30))
    write_csv(folder / "archive", "orders", ORDERS, orders())
    assert set(tables(folder)[1]) == {"customers", "archive_customers", "orders"}


def test_parts_of_one_table_and_something_else_beside_them(folder):
    """The parts are one table, also when a column was added later; one other file beside them is a table of its own."""
    for m in range(1, 7):
        more = m > 3
        write_csv(folder / "orders", f"orders_2025-{m:02d}", ORDERS + ["channel"] * more, [r + ["web"] * more for r in orders(20, 1 + 20 * m)])
    p, t = tables(folder)
    assert list(t) == ["orders"] and t["orders"]["rows"] == 120 and t["orders"]["source"] == "orders/ (6 csv files)"
    assert [c["name"] for c in t["orders"]["columns"]] == ORDERS + ["channel"]
    write_csv(folder / "orders", "summary", ["month", "orders", "comment"], [[f"2025-{m:02d}", 20, "ok"] for m in range(1, 7)])
    p, t = tables(folder)
    assert {n: x["rows"] for n, x in t.items()} == {"orders": 120, "summary": 6}


@pytest.mark.parametrize("sub, names, expected", [
    ("orders", ["2025-01", "2025-02"], ["orders"]),  # the folder says what they are
    ("raw", ["orders_2025-01", "orders_2025-02"], ["orders"]),  # the folder says nothing, but the files do
    ("raw", ["part-0000", "part-0001"], ["raw"]),  # neither does
    ("2025", ["orders"], ["orders"]),
    ("customers", ["data"], ["customers"]),
    ("export", ["Orders jan", "Orders feb"], ["Orders"]),
])
def test_what_the_table_of_a_folder_is_called(folder, sub, names, expected):
    for i, name in enumerate(names):
        write_csv(folder / sub, name, ORDERS, orders(20, 1 + 20 * i))
    assert list(tables(folder)[1]) == expected


def test_small_lists_with_the_same_columns_are_different_tables(folder):
    """colors.csv and sizes.csv have an id and a name, and nothing says that they are one table; regions with the same columns are one."""
    write_csv(folder / "lists", "colors", ["id", "name"], [[i, f"color {i}"] for i in range(1, 9)])
    write_csv(folder / "lists", "sizes", ["id", "name"], [[i, f"size {i}"] for i in range(1, 6)])
    write_csv(folder / "sales", "north", ORDERS, orders(20))
    write_csv(folder / "sales", "south", ORDERS, orders(20, 21))
    assert {n: x["rows"] for n, x in tables(folder)[1].items()} == {"colors": 8, "sizes": 5, "sales": 40}


def test_folders_in_folders_and_partitions(folder):
    write_csv(folder / "raw", "customers", CUSTOMERS, customers())
    for m in (1, 2):
        write_csv(folder / "raw" / "orders" / "year=2025" / f"month={m:02d}", "part-0", ORDERS, orders(30, 1 + 30 * m))
        write_csv(folder / "raw" / "visits" / f"2025-{m:02d}", "visits", ["visit_id", "customer_id", "pages"], [[i, i % 40 + 1, i % 7] for i in range(30 * m, 30 * m + 30)])
    p, t = tables(folder)
    assert {n: x["source"] for n, x in t.items()} == {"customers": "raw/customers.csv", "orders": "raw/orders/ (2 csv files, partitioned by year, month)",
                                                      "visits": "raw/visits/ (2 csv files)"}
    assert {c["name"] for c in t["orders"]["columns"]} == {*ORDERS, "year", "month"}
    assert {l["id"] for l in p.data["links"] if l["health"]} == {"orders.customer_id -> customers.customer_id", "visits.customer_id -> customers.customer_id"}


def zipped(folder, path, top=""):
    with zipfile.ZipFile(path, "w") as z:
        for f in sorted(folder.rglob("*")):
            if f.is_file():
                z.write(f, top + f.relative_to(folder).as_posix())
    return path


@pytest.mark.parametrize("top", ["", "export/"])
@pytest.mark.parametrize("sample", [None, 25])
def test_a_zip_is_read_like_the_folder_that_it_was_made_from(folder, tmp_path, top, sample):
    write_csv(folder, "customers", CUSTOMERS, customers())
    for m in (1, 2, 3):
        write_csv(folder / "orders", f"2025-{m:02d}", ORDERS, orders(30, 1 + 30 * m))
    for year in (2024, 2025):
        write_csv(folder / str(year), "visits", ["visit_id", "customer_id", "pages"], [[i, i % 40 + 1, i % 7] for i in range(year, year + 30)])
    (folder / "events").mkdir()
    con = duckdb.connect()
    for i in range(2):
        con.execute(f"COPY (SELECT range + {i * 10} AS event_id, range % 40 + 1 AS customer_id FROM range(10)) TO '{(folder / 'events' / f'{i}.parquet').as_posix()}' (FORMAT parquet)")
    con.close()
    (folder / "orders" / "notes.txt").write_text("nothing", encoding="utf-8")
    (folder / "__MACOSX").mkdir()
    write_csv(folder / "__MACOSX", "._customers", ["x"], [[1]])
    p, t = tables(zipped(folder, tmp_path / "shop.zip", top), sample=sample)
    from_folder = tables(folder, sample=sample)[1]
    assert {n: (x["rows"], x["format"]) for n, x in t.items()} == {(top.replace("/", "_") if n[0] == "2" else "") + n: (x["rows"], x["format"]) for n, x in from_folder.items()}
    assert t["orders"]["source"] == f"shop.zip/{top}orders/ (3 csv files)" and t["customers"]["source"] == f"shop.zip/{top}customers.csv" and t["events"]["rows"] == 20
    assert {l["id"] for l in p.data["links"] if l["health"]} >= {"orders.customer_id -> customers.customer_id", "events.customer_id -> customers.customer_id"}
    assert [(s["file"], s["reason"]) for s in p.data["skipped"]] == [(f"shop.zip/{top}orders/notes.txt", "not a CSV or Parquet file")]
    # and in a folder with other files
    more = tmp_path / "more"
    write_csv(more, "cities", ["city", "country"], [["Oslo", "NO"], ["Moss", "NO"]])
    (tmp_path / "shop.zip").rename(more / "shop.zip")
    assert set(tables(more)[1]) == {"cities", *t}


def test_names_in_a_zip(tmp_path):
    """Orders.csv and orders.csv are two tables, also on a disk that takes them for one file. A file that was added twice counts once."""
    path = tmp_path / "shop.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Orders.csv", "a,b\n1,2\n")
        z.writestr("orders.csv", "x,y,z\n1,2,3\n4,5,6\n")
        z.writestr("twice.csv", "t\n1\n")
        z.writestr("node_modules/tool/x.csv", "t\n1\n")
        with pytest.warns(UserWarning, match="Duplicate name"):
            z.writestr("twice.csv", "t\n1\n2\n3\n")
    t = tables(path)[1]
    assert {n: (x["rows"], x["column_count"], x["source"]) for n, x in t.items()} == {
        "Orders": (1, 2, "shop.zip/Orders.csv"), "orders_2": (2, 3, "shop.zip/orders.csv"), "twice": (3, 1, "shop.zip/twice.csv")}


def test_a_zip_that_cannot_be_unpacked(tmp_path, capsys):
    path = tmp_path / "secret.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.csv", "x,y\n1,2\n" * 50)
        z.writestr("../b.csv", "x,z\n1,2\n" * 50)
    good = path.read_bytes()
    assert set(tables(path)[1]) == {"a", "b"} and not (tmp_path.parent / "b.csv").exists()
    locked = bytearray(good)
    for sign, at in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):  # the mark of a file with a password
        i = -1
        while (i := good.find(sign, i + 1)) >= 0:
            locked[i + at] |= 1
    for data, reason in ((bytes(locked), "it has a password"), (good[:40] + b"\xff" * 8 + good[48:], "cannot be unpacked|not a readable"), (b"PK\x03\x04 nothing", "not a readable zip file")):
        path.write_bytes(data)
        assert main(["profile", str(path), "--print-only"]) == 2
        said = capsys.readouterr().err
        assert "secret.zip" in said and re.search(reason, said) and "Traceback" not in said, said


def test_a_name_that_is_taken(folder):
    """archive/customers.csv becomes archive_customers, because there is a customers.csv. A file of that name comes after it."""
    write_csv(folder, "customers", CUSTOMERS, customers())
    write_csv(folder, "archive_customers", CUSTOMERS, customers(20))
    write_csv(folder / "archive", "customers", CUSTOMERS, customers(30))
    p, t = tables(folder)
    assert {n: x["rows"] for n, x in t.items()} == {"archive_customers": 30, "archive_customers_2": 20, "customers": 40}
    assert any("Two tables are named 'archive_customers'; the one from archive_customers.csv is shown as 'archive_customers_2'" in f["message"] for f in p.data["findings"])


def test_what_is_left_out_is_said(folder):
    write_csv(folder / "raw", "customers", CUSTOMERS, customers())
    write_csv(folder / "raw", "orders", ORDERS, orders())
    con = duckdb.connect()
    con.execute(f"COPY (SELECT * FROM read_csv('{(folder / 'raw' / 'orders.csv').as_posix()}')) TO '{(folder / 'raw' / 'orders.parquet').as_posix()}' (FORMAT parquet)")
    con.execute(f"COPY (SELECT range AS event_id FROM range(10)) TO '{(folder / 'raw' / 'events.parquet').as_posix()}' (FORMAT parquet)")
    con.close()
    (folder / "raw" / "empty.csv").write_bytes(b"")
    (folder / "raw" / "settings.json").write_text("{}", encoding="utf-8")
    (folder / "raw" / "notes.txt").write_text("nothing", encoding="utf-8")
    write_csv(folder / "raw" / "node_modules" / "x", "tool", ["a"], [[1]])
    write_csv(folder / "raw" / ".hidden", "old", ["a"], [[1]])
    write_csv(folder / "raw", ".old", ["a"], [[1]])
    write_csv(folder, ".old", ["a"], [[1]])
    write_csv(folder / "_old", "old", ["a"], [[1]])
    write_csv(folder, "_top", ["top_id"], [[1], [2]])  # not hidden, so it is read
    write_csv(folder / "raw", "_inside", ["inside_id"], [[1], [2]])
    (folder / "pictures").mkdir()
    (folder / "pictures" / "a.png").write_bytes(b"\x89PNG")
    p, t = tables(folder)
    assert {n: x["format"] for n, x in t.items()} == {"_top": "csv", "_inside": "csv", "customers": "csv", "orders": "csv", "events": "parquet"}
    said = {(s["file"], s["reason"]) for s in p.data["skipped"]}
    assert said == {("raw/empty.csv", "an empty file"), ("raw/", "1 file left out: the same names are there as csv files"),
                    ("raw/", "1 file in it is not CSV or Parquet, and in a sub-folder only those are read"), ("pictures/", "a folder with no CSV or Parquet files")}


def test_ignore_a_folder_or_one_of_its_tables(folder):
    write_csv(folder, "cities", ["city", "country"], [["Oslo", "NO"], ["Moss", "NO"]])
    write_csv(folder / "raw", "customers", CUSTOMERS, customers())
    write_csv(folder / "raw", "orders", ORDERS, orders())
    for ignored, left in (("raw", ["cities"]), ("orders", ["cities", "customers"])):
        (folder / "relational-profiler.yml").write_text(f"version: 1\nignore:\n  tables: [{ignored}]\n", encoding="utf-8")
        assert list(tables(folder)[1]) == left


@pytest.mark.parametrize("sample", [None, 30])
def test_files_in_another_encoding(folder, sample):
    """Excel on Windows writes "CSV" in Windows-1252. That works in a sub-folder as at the top, for files of one name, too."""
    def write(path, header, rows):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes("\n".join(",".join(map(str, r)) for r in [header] + rows).encode("cp1252"))

    for i, year in enumerate((2024, 2025)):
        write(folder / str(year) / "customers.csv", CUSTOMERS, [[j + 100 * i, f"Zoë {j}", "Malmö"] for j in range(1, 60)])
        write(folder / str(year) / "orders.csv", ORDERS, [[j + 100 * i, j % 59 + 1 + 100 * i, "2025-01-01", 3] for j in range(1, 60)])
        write(folder / "visits" / f"visits_{year}.csv", ["visit_id", "place"], [[j + 100 * i, "Malmö" if i else "Oslo"] for j in range(1, 60)])
    p, t = tables(folder, sample=sample)
    assert set(t) == {"2024_customers", "2024_orders", "2025_customers", "2025_orders", "visits"}
    city = next(c for c in t["2025_customers"]["columns"] if c["name"] == "city")
    assert city["top_values"][0]["value"] == "Malmö"
    assert {l["id"]: l["health"]["orphans"]["rows"] for l in p.data["links"] if l["health"]} == {f"{y}_orders.customer_id -> {y}_customers.customer_id": 0 for y in (2024, 2025)}
    assert any("visits/ (2 csv files): 1 file is not in UTF-8 and was read as Windows-1252" in f["message"] for f in p.data["findings"])


def test_a_broken_file_does_not_take_the_others_along(folder):
    write_csv(folder / "raw", "customers", CUSTOMERS, customers())
    (folder / "raw" / "orders.csv").write_bytes(b"%PDF-1.4 not a table")
    p, t = tables(folder)
    assert list(t) == ["customers"]
    assert any(s["file"] == "raw/orders.csv" and "PDF" in s["reason"] for s in p.data["skipped"])
