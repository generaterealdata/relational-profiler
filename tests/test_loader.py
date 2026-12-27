import sqlite3

import pytest

from relational_profiler.loader import InputError, load
from relational_profiler.names import id_like_name, name_support, normalize, singular, table_stems

from conftest import write_csv, write_sqlite


def test_normalize_and_singular():
    assert normalize("CustomerID") == "customer_id"
    assert normalize("Customer Id") == "customer_id"
    assert normalize("order-items") == "order_items"
    assert singular("customers") == "customer"
    assert singular("categories") == "category"
    assert singular("addresses") == "address"
    assert singular("status") == "status"
    assert singular("people") == "person"
    assert {"order_item", "item"} <= table_stems("order_items")
    assert "customer" in table_stems("tbl_Customers")


@pytest.mark.parametrize("name", ["id", "customer_id", "CustomerId", "code", "sku", "zip", "postcode",
                                  "postal_code", "order_number", "id_customer", "uuid"])
def test_id_like_names(name):
    assert id_like_name(name)


@pytest.mark.parametrize("name", ["quantity", "amount", "paid", "valid", "total", "price", "zipper_size"])
def test_not_id_like_names(name):
    assert not id_like_name(name)


def test_name_support_cases():
    assert name_support("orders", "customer_id", "customers", "id")[0] == 1.0
    assert name_support("orders", "customer_id", "customers", "customer_id")[0] == 1.0
    assert name_support("orders", "id", "customers", "id")[0] == 0.0
    assert name_support("orders", "billing_customer_id", "customers", "id")[0] >= 0.9
    assert name_support("employees", "manager_id", "employees", "employee_id")[0] >= 0.8
    assert name_support("order_items", "quantity", "warehouses", "id")[0] == 0.0
    assert name_support("orders", "cust_id", "customers", "id")[0] >= 0.7
    assert name_support("order_items", "sku", "products", "sku")[0] == 0.8


def test_csv_types_and_id_text(folder):
    write_csv(folder, "products", ["sku", "name", "price", "stock", "launched", "active", "updated", "zip", "serial"], [
        ["00042", "Bolt", "1.50", "10", "2024-01-05", "true", "2024-01-05 10:00:00", "02139", "0123"],
        ["00043", " Nut ", "2", "-3", "2024-02-01", "false", "2024-01-06 11:30:00", "10001", "77"],
        ["00100", "Gear", "3.25", "0", "", "true", "", "94105", "88"],
    ])
    db = load(folder)
    t = db.table("products")
    assert t.row_count == 3
    cols = {c.name: c for c in t.columns}
    assert cols["sku"].db_type == "VARCHAR" and cols["sku"].kind == "integer"
    assert cols["price"].kind == "decimal"
    assert cols["stock"].db_type == "BIGINT"
    assert cols["launched"].kind == "date"
    assert cols["active"].kind == "boolean"
    assert cols["updated"].kind == "timestamp"
    assert cols["zip"].db_type == "VARCHAR"
    assert cols["serial"].db_type == "VARCHAR" and "leading zeros" in cols["serial"].text_reason
    vals = db.con.execute(f'SELECT sku, name FROM {t.sql} ORDER BY sku').fetchall()
    assert vals[0] == ("00042", "Bolt")
    assert vals[1][1] == " Nut "  # spaces are kept in text values


def test_rounding_values_do_not_become_integers(folder):
    write_csv(folder, "m", ["qty"], [["1.5"], ["2"]])
    db = load(folder)
    assert db.table("m").columns[0].kind == "decimal"


def test_long_integers_stay_text(folder):
    write_csv(folder, "x", ["big"], [["12345678901234567890"], ["1"]])
    c = load(folder).table("x").columns[0]
    assert c.db_type == "VARCHAR" and c.kind == "integer"


def test_empty_table_and_skipped_files(folder):
    (folder / "empty.csv").write_text("a,b\n", encoding="utf-8")
    (folder / "notes.md").write_text("hello", encoding="utf-8")
    (folder / "README.txt").write_text("hello", encoding="utf-8")
    (folder / "data.json").write_text("{}", encoding="utf-8")
    db = load(folder)
    t = db.table("empty")
    assert t.row_count == 0
    assert [c.kind for c in t.columns] == ["empty", "empty"]
    assert [s["file"] for s in db.skipped] == ["data.json"]  # docs files are skipped without a note


def test_broken_csv_is_skipped_not_fatal(folder):
    write_csv(folder, "good", ["id"], [["1"]])
    (folder / "ragged.csv").write_bytes(b"a,b\n1,2,3,4\n\"unclosed\n")  # DuckDB's sniffer copes with this one
    (folder / "binary.csv").write_bytes(b"a,b\n\xff\xfe\x00,1\n")  # not UTF-8 text: cannot be read
    db = load(folder)
    names = [t.name for t in db.tables]
    assert "good" in names
    assert "binary" not in names
    assert any(s["file"] == "binary.csv" and "could not be read" in s["reason"] for s in db.skipped)


@pytest.mark.parametrize("start, what", [
    (b"<!DOCTYPE html>\n<html><body>Not found, sorry</body></html>", "a web page"), (b"\xef\xbb\xbf  <HTML><head>", "a web page"),
    (b"%PDF-1.7\n1 0 obj", "a PDF document"), (b"PK\x03\x04 and so on", "an Excel or ZIP file"), (b"\xd0\xcf\x11\xe0", "an old Excel or Word file"),
    (b"\x89PNG\r\n", "a picture"), (b"PAR1....", "a Parquet file"), (b"SQLite format 3\x00", "a SQLite file"),
])
def test_a_file_that_is_no_csv_file(folder, start, what):
    """What a failed download leaves, or a file with a wrong ending: the reason is said, and the other files are read."""
    write_csv(folder, "good", ["id"], [["1"]])
    (folder / "orders.csv").write_bytes(start + b"\nmore,of,it\n1,2,3\n")
    db = load(folder)
    assert [t.name for t in db.tables] == ["good"]
    [s] = db.skipped
    assert s["file"] == "orders.csv" and s["reason"].startswith(f"it is {what}") and s["reason"].endswith(", not a CSV file") and s["failed"]


def test_a_csv_file_that_starts_with_a_sign(folder):
    (folder / "tags.csv").write_text("<tag>,uses\n<b>,3\n<i>,5\n", encoding="utf-8")
    db = load(folder)
    assert [(t.name, t.row_count) for t in db.tables] == [("tags", 2)] and not db.skipped


def test_sqlite_text_in_another_encoding(tmp_path):
    """An old program wrote Windows-1252 into a SQLite file. The letters are read right, and the report says so."""
    con = sqlite3.connect(tmp_path / "old.db")
    con.execute("CREATE TABLE cities (city_id INTEGER PRIMARY KEY, name TEXT, code TEXT)")
    con.executemany("INSERT INTO cities VALUES (?, CAST(? AS TEXT), ?)", [(1, "Köln".encode("cp1252"), "K"), (2, "München".encode("utf-8"), "M"), (3, b"Bonn", "B")])
    con.commit()
    con.close()
    db = load(tmp_path / "old.db")
    assert [x for x, in db.con.execute(f"SELECT name FROM {db.table('cities').sql} ORDER BY city_id").fetchall()] == ["Köln", "München", "Bonn"]
    assert any("Windows-1252" in w for w in [*db.warnings, *db.table("cities").warnings, *db.table("cities").column("name").notes])


def test_parquet(folder):
    from relational_profiler.loader import connect

    con = connect()
    path = folder / "items.parquet"
    con.execute(f"COPY (SELECT range AS item_id, range * 1.5 AS price, lpad(range::varchar, 5, '0') AS code "
                f"FROM range(1, 6)) TO '{path}' (FORMAT parquet)")
    db = load(folder)
    t = db.table("items")
    cols = {c.name: c for c in t.columns}
    assert cols["item_id"].db_type == "VARCHAR"  # id-like integer columns become text
    assert cols["price"].kind == "decimal"
    assert cols["code"].db_type == "VARCHAR" and cols["code"].kind == "integer"
    assert t.row_count == 5


def test_sqlite_declared_keys_and_types(tmp_path):
    path = write_sqlite(tmp_path / "shop.sqlite", """
        CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, name TEXT, zip TEXT);
        CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(customer_id),
                             total REAL, note TEXT, code TEXT);
        CREATE TABLE lines (order_id INTEGER, line_no INTEGER, qty INTEGER, PRIMARY KEY (order_id, line_no),
                            FOREIGN KEY (order_id) REFERENCES orders);
        INSERT INTO customers VALUES (1, 'Ann', '02139'), (2, 'Bob "B"', '10001');
        INSERT INTO orders VALUES (10, 1, 9.5, '', '007'), (11, 2, 3, NULL, '8'), (12, 3, 1.25, 'x,y', '9');
        INSERT INTO lines VALUES (10, 1, 2), (10, 2, 1);
        CREATE VIEW v AS SELECT * FROM orders;
    """)
    db = load(path)
    assert db.kind == "sqlite"
    assert sorted(t.name for t in db.tables) == ["customers", "lines", "orders"]
    assert db.table("customers").declared_pk == ["customer_id"]
    assert db.table("lines").declared_pk == ["order_id", "line_no"]
    assert db.table("lines").warnings == []  # a key of two columns is checked (composite.py), not just noted
    fks = {(f.child_table, tuple(f.child_columns), f.parent_table) for f in db.declared_fks}
    assert ("orders", ("customer_id",), "customers") in fks
    assert ("lines", ("order_id",), "orders") in fks
    o = db.table("orders")
    rows = db.con.execute(f"SELECT note, code FROM {o.sql} ORDER BY order_id").fetchall()
    assert rows == [("", "007"), (None, "8"), ("x,y", "9")]  # NULL and empty text stay different
    assert o.column("total").kind == "decimal"
    assert db.con.execute(f"SELECT name FROM {db.table('customers').sql} WHERE customer_id = '2'").fetchone()[0] == 'Bob "B"'
    assert any(s["file"] == "v" for s in db.skipped)


def test_missing_path(tmp_path):
    with pytest.raises(InputError):
        load(tmp_path / "nope")


def test_no_tables_is_an_error(folder, tmp_path):
    """A wrong path must not pass a CI check silently."""
    (folder / "report.json").write_text("{}", encoding="utf-8")
    with pytest.raises(InputError, match="No tables"):
        load(folder)
    path = write_sqlite(tmp_path / "empty.sqlite", "CREATE VIEW v AS SELECT 1 AS x;")
    with pytest.raises(InputError, match="No tables"):
        load(path)


def test_no_extension_is_loaded(folder):
    write_csv(folder, "a", ["id"], [["1"]])
    db = load(folder)
    loaded = {r[0] for r in db.con.execute("SELECT extension_name FROM duckdb_extensions() WHERE loaded").fetchall()}
    statically = {r[0] for r in db.con.execute(
        "SELECT extension_name FROM duckdb_extensions() WHERE install_mode = 'STATICALLY_LINKED'").fetchall()}
    assert loaded <= statically
