"""DBML and Markdown data-dictionary exports."""

import re

from relational_profiler import profile
from relational_profiler.cli import main

from conftest import write_csv, write_sqlite


def _shop(tmp_path):
    return write_sqlite(tmp_path / "shop.sqlite", """
        CREATE TABLE orders (order_id INTEGER PRIMARY KEY, "order note" VARCHAR(40), total NUMERIC(10,2));
        CREATE TABLE lines (order_id INTEGER REFERENCES orders(order_id), line_no INTEGER, qty INTEGER,
                            PRIMARY KEY (order_id, line_no));
        CREATE TABLE line_notes (note_id INTEGER PRIMARY KEY, order_id INTEGER, line_no INTEGER, note TEXT,
                                 FOREIGN KEY (order_id, line_no) REFERENCES lines (order_id, line_no));
        INSERT INTO orders VALUES (1, 'a|b', 10), (2, 'a|b', 20), (3, NULL, 30);
        INSERT INTO lines VALUES (1, 1, 2), (1, 2, 1), (2, 1, 5), (3, 1, 1), (3, 2, 4);
        INSERT INTO line_notes VALUES (10, 1, 1, 'x'), (11, 1, 2, 'y'), (12, 2, 9, 'no such line');
    """)


def test_dbml(tmp_path):
    p = profile(_shop(tmp_path))
    text = p.dbml()
    assert "Table orders [note: '3 rows (from orders)'] {" in text
    assert '  "order note" "VARCHAR(40)"' not in text  # a plain type is not quoted
    assert '  "order note" VARCHAR(40)' in text
    assert "  order_id INTEGER [pk, not null" in text
    assert "  indexes {\n    (order_id, line_no) [pk]\n  }" in text
    assert "Ref: lines.order_id > orders.order_id" in text
    assert "Ref: line_notes.(order_id, line_no) - lines.(order_id, line_no)" in text  # one note per line: 1:1
    assert "// declared; 1 orphan row\nRef: line_notes.(order_id, line_no)" in text
    # braces balance and every Table block is closed
    assert text.count("{") == text.count("}")
    assert len(re.findall(r"^Table ", text, re.M)) == 3


def test_dbml_marks_found_and_possible_links(folder):
    write_csv(folder, "customers", ["customer_id", "name"], [[str(i), f"n{i}"] for i in range(1, 31)])
    write_csv(folder, "orders", ["order_id", "customer_id"], [[str(i), str(i % 30 + 1)] for i in range(1, 80)])
    p = profile(folder)
    text = p.dbml()
    assert re.search(r"// found in the data \(score [0-9.]+\)\nRef: orders.customer_id > customers.customer_id", text)
    for l in p.data["links"]:
        if l["status"] == "possible":
            assert f"// Ref: {l['child']['table']}." in text
        if l["status"] == "rejected":
            assert f"{l['child']['table']}.{l['child']['column']} >" not in text


def test_dictionary(tmp_path):
    p = profile(_shop(tmp_path))
    text = p.data_dictionary()
    assert text.startswith("# Data dictionary: shop.sqlite\n")
    assert "| [orders](#orders) | 3 | order_id | 3 |" in text
    assert "| [lines](#lines) | 5 | order_id, line_no | 3 |" in text
    assert "Referenced by: line_notes.order_id, lines.order_id." in text
    assert "links to lines.order_id, line_no (declared)" in text
    assert "`a\\|b`" in text  # a pipe in a value does not break the table
    # every table row has the same number of cells as its header
    for block in text.split("\n\n"):
        rows = [r for r in block.splitlines() if r.startswith("|")]
        if rows:
            cells = {len(re.split(r"(?<!\\)\|", r)) for r in rows}
            assert len(cells) == 1, block


def test_dictionary_hides_personal_data(folder):
    write_csv(folder, "people", ["person_id", "email"],
              [[str(i), f"person{i}@mail-provider.net"] for i in range(1, 30)])
    assert "Shows personal data from 1 column" in profile(folder).data_dictionary()
    text = profile(folder, mask_pii=True).data_dictionary()
    assert "mail-provider" not in text and "Shows personal data" not in text
    assert "(not shown: personal data) | personal data: email address" in text


def test_cli_writes_both(folder, tmp_path, capsys):
    write_csv(folder, "customers", ["customer_id"], [[str(i)] for i in range(1, 5)])
    out_dbml, out_md = tmp_path / "erd.dbml", tmp_path / "dict.md"
    assert main(["profile", str(folder), "--dbml", str(out_dbml), "--dictionary", str(out_md), "-q"]) == 0
    assert out_dbml.read_text(encoding="utf-8").count("Table customers") == 1
    assert out_md.read_text(encoding="utf-8").startswith("# Data dictionary")
    assert not (tmp_path / "report.html").exists()
