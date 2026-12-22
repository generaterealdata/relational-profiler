"""Help to fix orphans: the bad rows by their own key, SQL that lists them, --orphans-out files."""

import csv
import sqlite3

import duckdb

from relational_profiler import profile
from relational_profiler.cli import main
from relational_profiler.sqltext import sql_name

from conftest import write_csv, write_sqlite


def shop(folder):
    write_csv(folder, "customers", ["customer_id", "name"], [[str(i), f"N{i}"] for i in range(1, 21)])
    write_csv(folder, "orders", ["order_id", "customer_id", "total"],
              [[str(i), "77" if i in (5, 17) else str(i % 20 + 1), "12.50"] for i in range(1, 31)])
    return folder


def orphans_of(p, link_id):
    return next(l for l in p.data["links"] if l["id"] == link_id)["health"]["orphans"]


def test_orphan_rows_are_named_by_their_own_key(folder):
    p = profile(shop(folder))
    o = orphans_of(p, "orders.customer_id -> customers.customer_id")
    assert o["child_key"] == "order_id"
    assert o["rows_by_key"] == [{"key": "5", "value": "77"}, {"key": "17", "value": "77"}]
    msg = next(f["message"] for f in p.data["findings"] if f["kind"] == "orphans")
    assert msg.endswith("rows: orders.order_id 5, 17")


def test_row_keys_are_sorted_as_numbers_and_capped(folder):
    write_csv(folder, "customers", ["customer_id"], [[str(i)] for i in range(1, 6)])
    write_csv(folder, "orders", ["order_id", "customer_id"],
              [[str(i), "9" if i > 80 else str(i % 5 + 1)] for i in range(1, 101)])
    o = orphans_of(profile(folder), "orders.customer_id -> customers.customer_id")
    assert o["rows"] == 20
    assert [r["key"] for r in o["rows_by_key"]] == [str(i) for i in range(81, 91)]  # 81..90, not "100" first
    msg = profile(folder).problems[0]["message"]
    assert msg.endswith("rows: orders.order_id 81, 82, 83, 84, 85, ...")


def test_no_values_keeps_sql_but_not_row_keys(folder):
    p = profile(shop(folder), include_values=False)
    o = orphans_of(p, "orders.customer_id -> customers.customer_id")
    assert o["rows_by_key"] == [] and o["child_key"] == "order_id"
    assert o["sql"] and "77" not in o["sql"]
    assert "rows:" not in p.problems[0]["message"]


def test_sql_lists_the_bad_rows_in_sqlite_and_duckdb(tmp_path):
    """Awkward names (capitals, a reserved word, a space) must be quoted so the SQL runs as given."""
    path = write_sqlite(tmp_path / "s.sqlite", """
        CREATE TABLE "Customer" ("CustomerId" INTEGER PRIMARY KEY, "Name" TEXT);
        CREATE TABLE "order" (id INTEGER PRIMARY KEY, "CustomerId" INTEGER REFERENCES "Customer"("CustomerId"),
                              "line note" TEXT);
        INSERT INTO "Customer" VALUES (1, 'a'), (2, 'b'), (3, 'c');
        INSERT INTO "order" VALUES (10, 1, 'x'), (11, 2, 'y'), (12, 9, 'z'), (13, NULL, 'w'), (14, 8, 'v');
    """)
    p = profile(path)
    o = orphans_of(p, "order.CustomerId -> Customer.CustomerId")
    assert o["rows"] == 2 and [r["key"] for r in o["rows_by_key"]] == ["12", "14"]  # id-like: read as text
    sql = o["sql"]
    assert 'FROM "order" c' in sql and 'c."CustomerId"' in sql and 'FROM "Customer" p' in sql

    con = sqlite3.connect(path)
    assert [r[0] for r in con.execute(sql).fetchall()] == [12, 14]
    con.close()

    duck = duckdb.connect()
    duck.execute('CREATE TABLE "Customer" ("CustomerId" INTEGER, "Name" VARCHAR)')
    duck.execute('CREATE TABLE "order" (id INTEGER, "CustomerId" INTEGER, "line note" VARCHAR)')
    duck.execute("INSERT INTO \"Customer\" VALUES (1, 'a'), (2, 'b'), (3, 'c')")
    duck.execute("INSERT INTO \"order\" VALUES (10, 1, 'x'), (11, 2, 'y'), (12, 9, 'z'), (13, NULL, 'w'), "
                 "(14, 8, 'v')")
    assert [r[0] for r in duck.execute(sql).fetchall()] == [12, 14]


def test_sql_names():
    assert sql_name("orders") == "orders"
    assert sql_name("Orders") == '"Orders"'  # PostgreSQL would fold a bare name to lower case
    assert sql_name("order") == '"order"' and sql_name("user") == '"user"'
    assert sql_name("line note") == '"line note"' and sql_name('a"b') == '"a""b"'


def test_sql_compares_as_text_when_the_types_differ(folder):
    write_csv(folder, "products", ["sku", "name"], [["00042", "a"], ["00043", "b"], ["00044", "c"]])
    write_csv(folder, "order_items", ["item_id", "sku"], [["1", "00042"], ["2", "00043"], ["3", "00099"]])
    o = orphans_of(profile(folder), "order_items.sku -> products.sku")
    assert "p.sku = c.sku" in o["sql"]  # both text: compared as they are


def test_orphans_out_writes_one_csv_per_broken_link(folder, tmp_path):
    out = tmp_path / "orphans"
    p = profile(shop(folder), orphans_out=out)
    files = sorted(f.name for f in out.iterdir())
    assert files == ["orders.customer_id__customers.customer_id.csv"]
    assert p.orphan_files == [out / files[0]]
    with open(out / files[0], newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["order_id", "customer_id", "total"]
    assert [r[0] for r in rows[1:]] == ["5", "17"] and {r[1] for r in rows[1:]} == {"77"}


def test_orphans_out_from_the_cli(folder, tmp_path, capsys):
    out = tmp_path / "o"
    code = main(["profile", str(shop(folder)), "--json", str(tmp_path / "r.json"), "--orphans-out", str(out)])
    assert code == 0 and len(list(out.iterdir())) == 1
    assert "Orphan rows: 1 file in" in capsys.readouterr().out
