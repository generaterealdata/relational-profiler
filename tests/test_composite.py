"""Keys and links of more than one column."""

import csv
import sqlite3

import jsonschema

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


def test_totals_do_not_use_composite_links(folder):
    write_csv(folder, "order_lines", ["order_id", "line_no", "amount"],
              [[str(o), str(n), "5"] for o in range(1, 21) for n in (1, 2)])
    write_csv(folder, "line_parts", ["part_id", "order_id", "line_no", "amount"],
              [[str(i), str(i % 20 + 1), str(i % 2 + 1), "2.5"] for i in range(1, 81)])
    p = profile(folder)
    assert any(l["id"].startswith("line_parts.(order_id, line_no)") for l in p.accepted_links)
    assert not [r for r in p.data["totals"] if "(" in r["link"]]  # no totals check along a composite link
