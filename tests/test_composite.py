"""Keys and links of more than one column."""

import csv
import random
import sqlite3

import jsonschema
import pytest

from relational_profiler import profile

from conftest import write_csv, write_sqlite
from test_result import schema

LINK = "line_notes.(order_id, line_no) -> lines.(order_id, line_no)"


def shop_sqlite(tmp_path):
    # SQLite does not enforce foreign keys unless asked, and lets a composite primary key hold NULLs: both kinds of
    # broken data can be written, as in a real legacy file
    return write_sqlite(tmp_path / "shop.sqlite", """
        CREATE TABLE orders (order_id INTEGER PRIMARY KEY, total REAL);
        CREATE TABLE lines (order_id INTEGER REFERENCES orders(order_id), line_no INTEGER, qty INTEGER,
                            PRIMARY KEY (order_id, line_no));
        CREATE TABLE line_notes (note_id INTEGER PRIMARY KEY, order_id INTEGER, line_no INTEGER, note TEXT,
                                 FOREIGN KEY (order_id, line_no) REFERENCES lines (order_id, line_no));
        CREATE TABLE tags (item TEXT, tag TEXT, PRIMARY KEY (item, tag));
        INSERT INTO orders VALUES (1, 10), (2, 20), (3, 30);
        INSERT INTO lines VALUES (1, 1, 2), (1, 2, 1), (2, 1, 5), (3, 1, 1), (3, 2, 4);
        INSERT INTO line_notes VALUES (10, 1, 1, 'a'), (11, 1, 2, 'b'), (12, 2, 9, 'no such line'),
                                      (13, 3, NULL, 'line not known'), (14, 3, 2, 'c');
        INSERT INTO tags VALUES ('a', 'x'), ('a', NULL), ('b', 'y');
    """)


def test_declared_composite_key_is_checked(tmp_path):
    p = profile(shop_sqlite(tmp_path))
    jsonschema.validate(p.data, schema())
    t = {x["name"]: x for x in p.data["tables"]}
    assert t["lines"]["composite_key"] == {
        "columns": ["order_id", "line_no"], "origin": "declared", "unique": True, "rows_with_empty": 0,
        "repeated": 0, "reasons": ["declared primary key", "unique and never empty in the data"]}
    tags = t["tags"]["composite_key"]
    assert tags["unique"] is False and tags["rows_with_empty"] == 1
    problem = next(f for f in p.data["findings"] if f.get("table") == "tags")
    assert problem["severity"] == "problem" and problem["kind"] == "declared_key_broken"
    assert "Declared primary key (item, tag) is not unique and never empty" in problem["message"]


def test_declared_composite_foreign_key_finds_orphans(tmp_path):
    path = shop_sqlite(tmp_path)
    out = tmp_path / "orphans"
    p = profile(path, orphans_out=out)
    links = {l["id"]: l for l in p.data["links"]}
    l = links[LINK]
    assert l["status"] == "declared"
    assert l["child"]["columns"] == ["order_id", "line_no"] and l["parent"]["columns"] == ["order_id", "line_no"]
    o = l["health"]["orphans"]
    assert o["rows"] == 1 and o["distinct_values"] == 1  # (2, 9); (3, NULL) is not checked, as in a database
    assert o["rows_by_key"] == [{"key": "12", "value": "(2, 9)"}]
    assert l["health"]["child_nulls"] == 1 and l["health"]["optional"] is True
    # the SQL lists the same row in SQLite itself
    con = sqlite3.connect(path)
    assert [r[0] for r in con.execute(o["sql"]).fetchall()] == [12]
    con.close()
    # --orphans-out writes the row
    with open(out / "line_notes.order_id_line_no__lines.order_id_line_no.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert [r[0] for r in rows[1:]] == ["12"]
    # it shows in every output, and in the comparison of declared and found links
    assert p.data["declared_vs_found"]["declared_broken"] == [{"link": LINK, "orphan_rows": 1}]
    assert any(f["message"].startswith("line_notes.(order_id, line_no): 1 row") for f in p.problems)
    assert "line_notes.(order_id, line_no)" in p.html() and LINK in p.markdown()
    # optional (one note has no line_no): |o; one note per line at most: o|; declared: a solid line
    assert 'lines |o--o| line_notes : "(order_id, line_no) (1 orphan)"' in p.mermaid()
    # the single-column link inside it is still checked on its own
    assert links["lines.order_id -> orders.order_id"]["status"] == "declared"


def test_composite_link_found_by_name(folder):
    write_csv(folder, "order_lines", ["order_id", "line_no", "qty"],
              [[str(o), str(n), "1"] for o in range(1, 41) for n in (1, 2, 3)])
    write_csv(folder, "shipments", ["shipment_id", "order_id", "line_no"],
              [[str(i), str(i % 40 + 1), str(i % 3 + 1)] for i in range(1, 60)] + [["60", "7", "8"]])
    p = profile(folder)
    jsonschema.validate(p.data, schema())
    ck = {t["name"]: t for t in p.data["tables"]}["order_lines"]["composite_key"]
    assert ck["columns"] == ["order_id", "line_no"] and ck["origin"] == "inferred"
    l = {x["id"]: x for x in p.data["links"]}["shipments.(order_id, line_no) -> order_lines.(order_id, line_no)"]
    assert l["status"] == "inferred" and l["score"] >= 0.9
    assert l["evidence"][0] == "59 of 60 different combinations (98.3%) are found in order_lines(order_id, line_no)"
    assert l["health"]["orphans"]["rows"] == 1
    assert l["health"]["orphans"]["rows_by_key"] == [{"key": "60", "value": "(7, 8)"}]


def of_two_tables(folder) -> dict:
    """The only link between the last two tables, by several columns."""
    return next(l for l in profile(folder).data["links"] if l["id"].count("(") == 2)


def test_two_tables_with_the_same_columns_are_no_link_by_chance(folder):
    """Both number their rows 1, 2, 3 within each order: the values agree, and it means nothing."""
    write_csv(folder, "order_lines", ["order_id", "line_no", "qty"], [[o, n, o % 7] for o in range(1, 61) for n in range(1, 6)])
    write_csv(folder, "payments", ["order_id", "line_no", "amount"], [[o, n, f"{o * n}.5"] for o in range(1, 61) for n in range(1, 2 + o % 3)])
    l = of_two_tables(folder)
    assert l["id"].startswith("payments.") and l["status"] == "possible"
    assert "line_no counts 1, 2, 3 in both tables, so its numbers can match by chance" in l["note"]


def test_two_tables_about_the_same_pairs_of_things(folder):
    """Most of the films that somebody tagged were rated by the same person, too. A tag belongs to no rating."""
    write_csv(folder, "ratings", ["user_id", "film_id", "stars"], [[u, f, (u + f) % 5 + 1] for u in range(1, 41) for f in range(1, 31) if (u + f) % 7])
    write_csv(folder, "tags", ["user_id", "film_id", "tag"], [[u, f, f"t{f % 4}"] for u in range(1, 41) for f in range(1, 31) if (u * 3 + f) % 5 == 1])
    l = of_two_tables(folder)
    assert l["status"] == "possible" and "two tables with the same columns can be about different things" in l["note"]


def test_the_rows_of_a_table_of_details_are_a_link(folder):
    """The same columns again, and this time the numbers are those of the other table."""
    write_csv(folder, "order_lines", ["order_id", "line_no", "qty"], [[o, n, 1] for o in range(1, 61) for n in range(1, 2 + o % 5)])
    write_csv(folder, "order_line_notes", ["order_id", "line_no", "note"], [[o, n, f"note {o}-{n}"] for o in range(1, 61) for n in range(1, 2 + o % 5) if o % 2])
    l = of_two_tables(folder)
    assert l["status"] == "inferred" and l["id"].startswith("order_line_notes.")


def test_totals_do_not_use_composite_links(folder):
    write_csv(folder, "order_lines", ["order_id", "line_no", "amount"],
              [[str(o), str(n), "5"] for o in range(1, 21) for n in (1, 2)])
    write_csv(folder, "line_parts", ["part_id", "order_id", "line_no", "amount"],
              [[str(i), str(i % 20 + 1), str(i % 2 + 1), "2.5"] for i in range(1, 81)])
    p = profile(folder)
    assert any(l["id"].startswith("line_parts.(order_id, line_no)") for l in p.accepted_links)
    assert not [r for r in p.data["totals"] if "(" in r["link"]]  # no totals check along a composite link


def payments(folder, number, column="payment_sequential", extra=()):
    """An order is paid in one payment, or in several. number: (order, place among its payments) -> what stands in the column."""
    r = random.Random(8)
    write_csv(folder, "orders", ["order_id", "city"], [[f"ord{o:05d}x", r.choice("abcdef")] for o in range(400)])
    rows = [[f"ord{o:05d}x", number(o, i), r.choice(["card", "cash"]), r.randint(1, 40)] for o in range(400) for i in range(1, r.choice([1, 1, 1, 2, 4]) + 1)]
    write_csv(folder, "order_payments", ["order_id", column, "kind", "installments"], rows + list(extra))
    p = profile(folder, config=False)
    return next(t for t in p.data["tables"] if t["name"] == "order_payments")["composite_key"], p


@pytest.mark.parametrize("column, start", [("payment_sequential", 1), ("line", 0)])
def test_a_link_and_a_running_number_are_the_key(folder, column, start):
    key, p = payments(folder, lambda o, i: i - 1 + start, column)
    assert key["columns"] == ["order_id", column] and key["origin"] == "inferred" and key["unique"]
    assert key["reasons"][-1] == f"{column} counts {start}, {start + 1}, {start + 2} within each order_id"
    assert not [f for f in p.data["findings"] if f["kind"] == "no_key"]


def test_a_number_that_does_not_count_the_rows_is_no_key(folder):
    r = random.Random(3)
    assert payments(folder, lambda o, i: 10 * i + r.randint(0, 9))[0] is None  # unique with the order by chance


def test_a_running_number_that_is_there_twice_is_no_key(folder):
    key, p = payments(folder, lambda o, i: i, extra=[["ord00005x", 1, "card", 77], ["ord00006x", 1, "cash", 78]])
    assert key is None and [f["table"] for f in p.data["findings"] if f["kind"] == "no_key"] == ["order_payments"]
