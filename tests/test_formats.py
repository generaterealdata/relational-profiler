"""JSON / JSON Lines, Excel, zip, sub-folders and Hive partitions, DuckDB files and SQL dumps."""

import csv
import gzip
import json
import unicodedata
import zipfile

import duckdb
import jsonschema
import pytest

from relational_profiler import profile
from relational_profiler.loader import InputError, load

from conftest import write_csv
from test_result import schema


def _links(p):
    return {l["id"]: l for l in p.data["links"] if l["status"] in ("declared", "configured", "inferred")}


def _orphans(p, link_id):
    return _links(p)[link_id]["health"]["orphans"]["rows"]


# ------------------------------------------------------------------ JSON

def test_json_nested_objects_and_arrays(tmp_path):
    orders = [{"id": i, "customer": {"id": i % 5 + 1, "address": {"city": "Oslo"}}, "status": "paid",
               "tags": ["a", "b"], "items": [{"sku": f"S{i}{k}", "qty": k + 1} for k in range(2)]}
              for i in range(1, 41)]
    path = tmp_path / "orders.json"
    path.write_text(json.dumps(orders), encoding="utf-8")
    p = profile(path)
    jsonschema.validate(p.data, schema())
    assert p.data["source"]["kind"] == "json"
    t = {x["name"]: x for x in p.data["tables"]}
    assert set(t) == {"orders", "orders_items"}
    cols = [c["name"] for c in t["orders"]["columns"]]
    assert cols == ["id", "customer.id", "customer.address.city", "status", "tags"]
    assert [c["name"] for c in t["orders_items"]["columns"]] == ["order_id", "sku", "qty"]
    assert t["orders_items"]["rows"] == 80
    link = _links(p)["orders_items.order_id -> orders.id"]
    assert link["status"] == "declared" and link["health"]["orphans"]["rows"] == 0
    tags = next(c for c in t["orders"]["columns"] if c["name"] == "tags")
    assert tags["type"] == "text"  # a list of plain values stays JSON text


def test_json_object_of_tables_and_jsonl(tmp_path):
    doc = {"customers": [{"customer_id": i, "name": f"c{i}"} for i in range(1, 21)],
           "orders": [{"order_id": i, "customer_id": i % 20 + 1 if i != 7 else 99} for i in range(1, 41)]}
    (tmp_path / "shop.json").write_text(json.dumps(doc), encoding="utf-8")
    p = profile(tmp_path / "shop.json")
    assert {x["name"] for x in p.data["tables"]} == {"customers", "orders"}
    assert _orphans(p, "orders.customer_id -> customers.customer_id") == 1

    folder = tmp_path / "lines"
    folder.mkdir()
    with gzip.open(folder / "events.jsonl.gz", "wt", encoding="utf-8") as f:
        for i in range(1, 31):
            f.write(json.dumps({"event_id": i, "ok": i % 2 == 0, "at": f"2025-01-{i % 28 + 1:02d}"}) + "\n")
    (folder / "broken.jsonl").write_text('{"a": 1}\n{not json\n', encoding="utf-8")
    p2 = profile(folder)
    t = p2.data["tables"][0]
    assert t["name"] == "events" and t["rows"] == 30
    assert {c["name"]: c["kind"] for c in t["columns"]} == {"event_id": "integer", "ok": "boolean", "at": "date"}
    assert any(s["file"] == "broken.jsonl" and "line 2" in s["reason"] for s in p2.data["skipped"])


def test_json_without_ids_gets_row_numbers(tmp_path):
    doc = [{"name": f"n{i}", "parts": [{"p": 1}, {"p": 2}]} for i in range(3)]
    (tmp_path / "things.json").write_text(json.dumps(doc), encoding="utf-8")
    db = load(tmp_path / "things.json")
    assert [c.name for c in db.table("things").columns] == ["name", "_row"]
    assert [c.name for c in db.table("things_parts").columns] == ["thing_row", "p"]
    assert db.declared_fks[0].parent_columns == ["_row"]


# ------------------------------------------------------------------ Excel

def test_excel_sheets(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    import datetime as dt

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "customers"
    ws.append(["customer_id", "name", "joined"])
    for i in range(1, 21):
        ws.append([i, f"c{i}", dt.datetime(2025, 1, i % 28 + 1)])
    ws2 = wb.create_sheet("orders")
    ws2.append(["order_id", "customer_id", None, "amount"])  # an empty header cell
    for i in range(1, 31):
        ws2.append([i, i % 20 + 1 if i != 3 else 77, "x", 9.5])
    wb.create_sheet("notes")  # empty
    path = tmp_path / "book.xlsx"
    wb.save(path)
    p = profile(path)
    t = {x["name"]: x for x in p.data["tables"]}
    assert set(t) == {"customers", "orders"}
    assert [c["name"] for c in t["orders"]["columns"]] == ["order_id", "customer_id", "column_3", "amount"]
    assert {c["name"]: c["type"] for c in t["customers"]["columns"]}["joined"] == "date"
    assert _orphans(p, "orders.customer_id -> customers.customer_id") == 1
    assert any("[notes]" in s["file"] for s in p.data["skipped"])


# ------------------------------------------------------------------ files that come from a Mac

def test_files_from_a_mac(folder):
    """An accent stored as a character of its own (as macOS may do) still matches the links file, and the ._ files that
    macOS leaves on network and USB drives are not tables."""
    name = "k\u00f6pfe"
    write_csv(folder, unicodedata.normalize("NFD", name), ["kopf_id"], [[str(i)] for i in range(1, 11)])
    write_csv(folder, "orders", ["order_id", "x"], [[str(i), str(i % 10 + 1)] for i in range(1, 30)] + [["30", "55"]])
    (folder / "._orders.csv").write_bytes(b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        ")
    (folder / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    (folder / "relational-profiler.yml").write_text(f"links:\n  accept:\n    - orders.x -> {name}.kopf_id\n", encoding="utf-8")
    p = profile(folder)
    assert sorted(t["name"] for t in p.data["tables"]) == [name, "orders"] and not p.data["skipped"]
    assert _orphans(p, f"orders.x -> {name}.kopf_id") == 1


# ------------------------------------------------------------------ zip, sub-folders, partitions

def test_zip_of_csv_files(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    write_csv(src, "customers", ["customer_id"], [[str(i)] for i in range(1, 11)])
    write_csv(src, "orders", ["order_id", "customer_id"], [[str(i), str(i % 10 + 1)] for i in range(1, 30)]
              + [["30", "55"]])
    z = tmp_path / "export.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.write(src / "customers.csv", "data/customers.csv")
        zf.write(src / "orders.csv", "data/orders.csv")
        zf.writestr("data/readme.pdf", b"%PDF")
    p = profile(z)
    assert p.data["source"]["kind"] == "zip"
    assert _orphans(p, "orders.customer_id -> customers.customer_id") == 1
    assert p.data["tables"][0]["source"] == "export.zip/data/customers.csv"


def test_subfolders_and_hive_partitions(folder):
    write_csv(folder, "customers", ["customer_id"], [[str(i)] for i in range(1, 11)])
    n = 0
    for month in ("01", "02"):
        part = folder / "orders" / "year=2025" / f"month={month}"
        part.mkdir(parents=True)
        rows = []
        for _ in range(15):
            n += 1
            rows.append([str(n), str(n % 10 + 1)])
        if month == "02":
            rows.append(["99", "42"])  # an orphan in the second partition
        with open(part / "part-0.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["order_id", "customer_id"] + (["note"] if month == "02" else []))
            w.writerows([r + (["x"] if month == "02" else []) for r in rows])
    (folder / "orders" / "_SUCCESS").write_text("", encoding="utf-8")
    (folder / ".git").mkdir()
    p = profile(folder)
    t = {x["name"]: x for x in p.data["tables"]}
    assert set(t) == {"customers", "orders"}
    o = t["orders"]
    assert o["rows"] == 31
    names = [c["name"] for c in o["columns"]]
    assert names[:3] == ["order_id", "customer_id", "note"] and sorted(names[3:]) == ["month", "year"]
    assert o["source"] == "orders/ (2 csv files, partitioned by year, month)"
    assert _orphans(p, "orders.customer_id -> customers.customer_id") == 1
    assert not [f for f in p.data["findings"] if f["kind"] == "table" and f.get("table") == "orders"
                and "partition" in f["message"]]


def test_subfolder_of_parquet(folder):
    (folder / "events").mkdir()
    con = duckdb.connect()
    for i in range(2):
        con.execute(f"COPY (SELECT range + {i * 10} AS event_id FROM range(10)) TO "
                    f"'{(folder / 'events' / f'p{i}.parquet').as_posix()}' (FORMAT parquet)")
    con.close()
    t = profile(folder).data["tables"][0]
    assert t["name"] == "events" and t["rows"] == 20 and t["format"] == "parquet"


# ------------------------------------------------------------------ DuckDB files

def test_duckdb_file_with_declared_keys(tmp_path):
    path = tmp_path / "shop.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, name VARCHAR)")
    con.execute("CREATE TABLE orders (order_id INTEGER PRIMARY KEY, buyer INTEGER REFERENCES customers(customer_id))")
    con.execute("CREATE TABLE notes (order_ref INTEGER, txt VARCHAR)")  # no declared key: found from the data
    con.execute("INSERT INTO customers SELECT range, 'n' || range FROM range(1, 21)")
    con.execute("INSERT INTO orders SELECT range, range % 20 + 1 FROM range(1, 41)")
    con.execute("INSERT INTO notes SELECT range, 'x' FROM range(1, 30)")
    con.execute("CREATE VIEW v AS SELECT 1")
    con.close()
    p = profile(path)
    jsonschema.validate(p.data, schema())
    assert p.data["source"]["kind"] == "duckdb"
    l = _links(p)["orders.buyer -> customers.customer_id"]
    assert l["status"] == "declared" and l["health"]["orphans"]["rows"] == 0
    assert {x["name"]: x["primary_key"]["origin"] for x in p.data["tables"] if x["primary_key"]}["orders"] == "declared"
    assert any(s["file"] == "v" for s in p.data["skipped"])
    # a .db file that is a DuckDB database is read as one
    db_path = tmp_path / "shop.db"
    path.rename(db_path)
    assert profile(db_path).data["source"]["kind"] == "duckdb"


# ------------------------------------------------------------------ SQL dumps

MYSQL_DUMP = r"""-- MySQL dump 10.13
/*!40101 SET NAMES utf8mb4 */;
DROP TABLE IF EXISTS `customers`;
CREATE TABLE `customers` (
  `customer_id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(45) NOT NULL,
  `zip` varchar(10) DEFAULT NULL,
  PRIMARY KEY (`customer_id`),
  KEY `idx_name` (`name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE `orders` (
  `order_id` int NOT NULL,
  `customer_id` int NOT NULL,
  `note` text,
  PRIMARY KEY (`order_id`),
  CONSTRAINT `fk_c` FOREIGN KEY (`customer_id`) REFERENCES `customers` (`customer_id`) ON DELETE CASCADE
) ENGINE=InnoDB;
LOCK TABLES `customers` WRITE;
INSERT INTO `customers` VALUES (1,'O\'Brien','02116'),(2,'Semi;colon','10001'),(3,'Back\\slash',NULL);
UNLOCK TABLES;
INSERT INTO `orders` VALUES (10,1,'a'),(11,2,NULL),(12,3,'it''s'),(13,9,'orphan');
DELIMITER ;;
CREATE TRIGGER t_ai AFTER INSERT ON orders FOR EACH ROW BEGIN INSERT INTO audit VALUES (NEW.order_id); END ;;
DELIMITER ;
"""

PG_DUMP = """--
-- PostgreSQL database dump
--
SET statement_timeout = 0;
CREATE TABLE public.customers (
    customer_id integer NOT NULL,
    name character varying(40)
);
CREATE TABLE public.orders (
    order_id integer NOT NULL,
    customer_id integer
);
CREATE FUNCTION public.f() RETURNS trigger AS $$ BEGIN INSERT INTO x VALUES (1); RETURN NEW; END; $$ LANGUAGE plpgsql;
COPY public.customers (customer_id, name) FROM stdin;
1\tAnn
2\tBo\\tTab
3\t\\N
\\.
COPY public.orders (order_id, customer_id) FROM stdin;
10\t1
11\t3
12\t8
\\.
ALTER TABLE ONLY public.customers
    ADD CONSTRAINT customers_pkey PRIMARY KEY (customer_id);
ALTER TABLE ONLY public.orders
    ADD CONSTRAINT orders_customer_id_fkey FOREIGN KEY (customer_id) REFERENCES public.customers(customer_id);
"""


def test_mysql_dump(tmp_path):
    path = tmp_path / "shop.sql"
    path.write_text(MYSQL_DUMP, encoding="utf-8")
    db = load(path)
    assert db.kind == "sqldump"
    c = db.table("customers")
    assert c.declared_pk == ["customer_id"] and c.row_count == 3
    names = [r[0] for r in db.con.execute(f"SELECT name FROM {c.sql} ORDER BY customer_id").fetchall()]
    assert names == ["O'Brien", "Semi;colon", "Back\\slash"]
    assert db.table("orders").row_count == 4
    assert [(f.child_table, f.child_columns, f.parent_table) for f in db.declared_fks] == \
        [("orders", ["customer_id"], "customers")]
    assert c.column("zip").declared_type == "varchar(10)"
    assert "audit" not in [t.name for t in db.tables]  # the trigger body is not data
    p = profile(path)
    assert _orphans(p, "orders.customer_id -> customers.customer_id") == 1


def test_postgres_dump(tmp_path):
    path = tmp_path / "pg.sql"
    path.write_text(PG_DUMP, encoding="utf-8")
    db = load(path)
    assert sorted(t.name for t in db.tables) == ["customers", "orders"]
    rows = db.con.execute(f"SELECT name FROM {db.table('customers').sql} ORDER BY customer_id").fetchall()
    assert rows == [("Ann",), ("Bo\tTab",), (None,)]
    assert db.table("customers").declared_pk == ["customer_id"]
    assert [(f.child_table, f.parent_table, f.parent_columns) for f in db.declared_fks] == \
        [("orders", "customers", ["customer_id"])]
    assert "x" not in [t.name for t in db.tables]


def test_dump_statement_that_is_not_data_is_skipped(tmp_path):
    path = tmp_path / "d.sql"
    path.write_text("CREATE TABLE t (a int, b text);\nINSERT INTO t VALUES (1, 'x');\n"
                    "INSERT INTO t VALUES (2, lower('Y'));\n", encoding="utf-8")
    db = load(path)
    assert db.table("t").row_count == 1
    assert any("lower('Y')" in s["reason"] for s in db.skipped)


def test_unknown_file_is_an_input_error(tmp_path):
    path = tmp_path / "x.pdf"
    path.write_bytes(b"%PDF")
    with pytest.raises(InputError, match="Supported"):
        load(path)
