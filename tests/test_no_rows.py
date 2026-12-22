"""A schema without data, or a table without rows: nothing was checked, and every output says so."""

from __future__ import annotations

import re

import pytest

from relational_profiler import profile
from relational_profiler.cli import main
from relational_profiler.erd import _mm_type

SCHEMA = """
CREATE TABLE customers (customer_id INT PRIMARY KEY, name VARCHAR(50) NOT NULL, signup DATE);
CREATE TABLE orders (order_id INT PRIMARY KEY, customer_id INT NOT NULL, total DECIMAL(10,2),
  FOREIGN KEY (customer_id) REFERENCES customers(customer_id));
CREATE TABLE order_items (order_id INT, line_no INT, sku CHAR(8), PRIMARY KEY (order_id, line_no),
  FOREIGN KEY (order_id) REFERENCES orders(order_id));
CREATE TABLE item_notes (order_id INT, line_no INT, note TEXT,
  FOREIGN KEY (order_id, line_no) REFERENCES order_items(order_id, line_no));
"""


@pytest.fixture
def schema(tmp_path):
    path = tmp_path / "schema.sql"
    path.write_text(SCHEMA, encoding="utf-8")
    return path


def test_structure_only_is_never_clean(schema):
    p = profile(schema)
    s = p.data["summary"]
    assert s["structure_only"] is True and s["rows"] == 0
    assert s["links"]["declared"] == 3 and s["links_without_rows"] == 3 and s["links_not_checked"] == 0
    for link in p.accepted_links:
        o = link["health"]["orphans"]
        assert (o["rows"], o["share"], o["checked"], o["not_checked_reason"]) == (None, None, False, "no rows")
    first = p.data["findings"][0]
    assert first["kind"] == "not_checked" and first["message"].startswith("Only the structure could be read")
    assert not any(f["kind"] == "empty_table" for f in p.data["findings"])  # said once, not once per table
    assert p.failures(["not-checked"]) and not p.failures(["orphans"])


def test_structure_only_in_every_output(schema, tmp_path, capsys):
    out = tmp_path / "o"
    assert main(["profile", str(schema), "--out", str(out / "r.html"), "--markdown", str(out / "r.md"), "--dbml",
                 str(out / "r.dbml"), "--mmd", str(out / "r.mmd"), "--dictionary", str(out / "d.md")]) == 0
    text = capsys.readouterr().out
    assert "Orphans: not checked: no rows" in text and "Only the structure could be read" in text
    assert "Orphans: none" not in text and "Rules in the data" not in text
    md = (out / "r.md").read_text("utf-8")
    assert "orphans not checked: no rows" in md and "resolve" not in md and md.count("| not checked: no rows |") == 3
    page = (out / "r.html").read_text("utf-8")
    assert "every link resolves" not in page and "none found" not in page and "no orphans" not in page
    assert page.count("not checked: no rows") >= 8  # five tiles and three links
    assert 'href="#totals"' not in page and 'id="totals"' not in page
    dbml = (out / "r.dbml").read_text("utf-8")
    assert "name VARCHAR(50)" in dbml and "orphans not checked: no rows" in dbml
    assert "| name | VARCHAR(50) | - | - |" in (out / "d.md").read_text("utf-8")
    assert "VARCHAR(50) name" in (out / "r.mmd").read_text("utf-8")
    for name in ("r.html", "r.mmd", "d.md", "r.dbml"):  # the type "empty" is shown nowhere
        assert not re.search(r"(<td>|^ {8}|\| )empty( |<|\|)", (out / name).read_text("utf-8"), re.M), name


def test_types_in_the_diagram(schema):
    page = profile(schema).html()
    svg = page[page.index('<svg xmlns'):page.index("</svg>", page.index('<svg xmlns'))]
    assert "DECIMAL(10,2)" in svg and "VARCHAR(50)" in svg and ">signup<" in svg


def test_one_empty_table_among_others(tmp_path, capsys):
    path = tmp_path / "s.sql"
    path.write_text(SCHEMA + "INSERT INTO customers VALUES (1,'A','2025-01-01'),(2,'B','2025-01-02');"
                             "INSERT INTO orders VALUES (1,1,5.0),(2,2,6.0);", encoding="utf-8")
    p = profile(path)
    s = p.data["summary"]
    assert s["structure_only"] is False and s["links_without_rows"] == 2
    assert not p.failures(["not-checked"])  # an empty table is a note, not a failure
    assert {f["table"] for f in p.data["findings"] if f["kind"] == "empty_table"} == {"order_items", "item_notes"}
    assert main(["profile", str(path), "--markdown", "-"]) == 0
    md = capsys.readouterr().out
    assert "2 links not checked: no rows" in md and "0 orphan rows: none in the links that were checked" in md
    assert main(["profile", str(path), "--out", str(tmp_path / "r.html")]) == 0
    text = capsys.readouterr().out
    assert "Orphans: none in the links that were checked" in text and "Not checked, no rows: 2 links" in text
    page = (tmp_path / "r.html").read_text("utf-8")
    assert "every link resolves" not in page and "2 links not checked: no rows" in page


def test_headers_only_csv_has_no_types_to_show(folder):
    (folder / "a.csv").write_text("a_id,name\n", encoding="utf-8")
    d = profile(folder).data
    assert d["summary"]["structure_only"] and [c["type"] for c in d["tables"][0]["columns"]] == ["empty", "empty"]


@pytest.mark.parametrize("typ, shown", [
    ("VARCHAR(50)", "VARCHAR(50)"), ("DECIMAL(10,2)", "DECIMAL"), ("character varying(20)", "character_varying(20)"),
    ("enum('a','b')", "enum"), ("integer", "integer"), ("timestamp(6) without time zone", "timestamp(6)_without_time_zone"),
    ("int[]", "int[]"), ("", "text"), ("2d", "type_2d")])
def test_mermaid_types(typ, shown):
    assert _mm_type(typ) == shown
