"""docs: the pages, the descriptions file, and that nothing in them changes on its own."""

import html
import json
import re
import unicodedata

import pytest
import yaml

import relational_profiler
from relational_profiler import profile, write_docs
from relational_profiler.cli import demo_path, main
from relational_profiler.dbdocs import file_names
from relational_profiler.descriptions import Descriptions
from relational_profiler.loader import InputError

SCHEMA = """
CREATE TABLE customers (
  id int NOT NULL AUTO_INCREMENT PRIMARY KEY,
  email varchar(120) NOT NULL COMMENT 'Used to sign in, DEFAULT for mails',
  country char(2) DEFAULT 'IN',
  note text DEFAULT 'not null'
) COMMENT='People & companies that buy';
CREATE TABLE orders (id int PRIMARY KEY, customer_id int NOT NULL, placed_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
  total decimal(10,2) DEFAULT 0.0, FOREIGN KEY (customer_id) REFERENCES customers (id));
CREATE TABLE order_lines (order_id int REFERENCES orders(id), line_no int, quantity int NOT NULL DEFAULT 1, PRIMARY KEY (order_id, line_no));
COMMENT ON TABLE order_lines IS 'One row per product';
COMMENT ON COLUMN public.order_lines.quantity IS 'It''s a count';
"""


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    return write_docs(demo_path(), tmp_path_factory.mktemp("demo") / "docs")


@pytest.fixture
def schema(tmp_path):
    (tmp_path / "shop.sql").write_text(SCHEMA, encoding="utf-8")
    return tmp_path / "shop.sql"


def read(docs, table=None):
    return (docs.folder / "tables" / f"{table}.html" if table else docs.index).read_text(encoding="utf-8")


def text(page):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"<(style|script).*?</\1>", "", page, flags=re.S))))


def files(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


# ------------------------------------------------------------------ the pages

def test_the_function_is_not_replaced_by_a_module():
    assert callable(relational_profiler.write_docs) and callable(relational_profiler.explore)


def test_one_page_per_table_and_an_index(demo):
    assert {p.name for p in demo.files} == {"index.html", "customers.html", "employees.html", "order_items.html", "orders.html",
                                            "payments.html", "products.html", "warehouses.html"}
    index = read(demo)
    assert index.count('<a class="tname" href="tables/') == 7
    assert "search tables, columns and descriptions" in index.lower()
    assert '<svg xmlns="http://www.w3.org/2000/svg" class="erd"' in index


def test_every_link_between_the_pages_leads_somewhere(demo):
    for page in demo.files:
        source = page.read_text(encoding="utf-8")
        for target in re.findall(r'href="([^"#:]+)(?:#[^"]*)?"', source):
            assert (page.parent / target).resolve().is_file(), (page.name, target)
        for anchor in re.findall(r'href="#([^"]+)"', source):
            assert f'id="{anchor}"' in source, (page.name, anchor)


def test_nothing_is_loaded_from_outside(demo):
    for page in demo.files:
        source = page.read_text(encoding="utf-8")
        assert not re.search(r'<(link|iframe)\b|<img(?! class="logo" src="data:)|<script src|@import|url\((?!#)', source)
        assert "default-src 'none'" in source


def test_declared_and_found_links_are_told_apart(demo):
    page = read(demo, "orders")
    assert "customer_id → customers . customer_id found in the data" in text(page)
    assert "→ employees . employee_id from the links file" in text(page)
    assert "declared by the source</span>" not in page
    index = text(read(demo))
    assert "Declared links 1" in index and "Links found 6" in index


def test_the_diagram_of_a_table_shows_its_neighbours_only(demo):
    page = read(demo, "products")
    drawing = re.search(r"<svg xmlns.*?</svg>", page, re.S).group(0)
    assert set(re.findall(r'class="tname"[^>]*>([^<]+)<', drawing)) == {"products", "warehouses", "order_items"}
    assert drawing.count('class="box here"') == 1
    assert "orphan" not in page


def test_rules_and_checks_are_sentences_without_counts(demo):
    page = text(read(demo, "orders"))
    assert "Your checks" in page and "orders.order_date is at least 2026-01-01" in page
    assert "orders.total is the sum of order_items.line_total (with exceptions)" in page
    assert "orders.order_date is not before employees.hired_on" in page
    assert "200" not in page


def test_personal_data_is_marked(demo):
    assert "Possible personal data: email address" in text(read(demo, "customers"))


def test_no_values_by_default(demo):
    data = profile(demo_path()).data
    pages = {t["name"]: text(read(demo, t["name"])) for t in data["tables"]}
    for t in data["tables"]:
        for c in t["columns"]:
            if t["name"] == "orders" and c["name"] in ("status", "order_date"):
                continue  # named in the checks that the links file holds
            for v in c["top_values"][:3]:
                if isinstance(v["value"], str) and len(v["value"]) > 3:
                    assert v["value"] not in pages[t["name"]], (t["name"], c["name"])
    assert "Examples" not in pages["products"]


def test_values_on_request(tmp_path):
    docs = write_docs(demo_path(), tmp_path / "d", include_values=True)
    page = text(read(docs, "orders"))
    assert "Examples" in page and "shipped" in page and "2026-11-22" in page
    people = text(read(docs, "customers"))
    assert "sam.ellis14@example.com" in people and "Shows personal data from 1 column. Use --mask-pii" in people
    assert "Shows personal data from 1 column" in read(docs) and "Shows personal data" not in read(docs, "orders")
    docs = write_docs(demo_path(), tmp_path / "d", include_values=True, mask_pii=True, format="both")
    for people in (read(docs, "customers"), (docs.folder / "tables" / "customers.md").read_text(encoding="utf-8")):
        assert "not shown: personal data" in people and "@" not in text(people) and "Shows personal data" not in people


def test_the_same_database_gives_the_same_files(tmp_path, demo):
    again = write_docs(demo_path(), tmp_path / "again")
    first = files(again.folder)
    assert first == files(demo.folder)
    third = write_docs(demo_path(), tmp_path / "again")
    assert files(third.folder) == first and not third.added and not third.removed
    assert not re.search(rb"generated \d{4}-|D:\\|C:\\|/home/", b"".join(first.values()))


# ------------------------------------------------------------------ a schema without rows

def test_a_schema_alone_is_enough(schema, tmp_path):
    docs = write_docs(schema, tmp_path / "d")
    customers, orders, lines = (text(read(docs, t)) for t in ("customers", "orders", "order_lines"))
    assert "People & companies that buy" in customers
    assert "email varchar(120) yes Used to sign in, DEFAULT for mails" in customers
    assert "country char(2) no 'IN'" in customers and "note text no 'not null'" in customers
    assert "placed_at timestamp yes CURRENT_TIMESTAMP" in orders and "total decimal(10,2) no 0.0" in orders
    assert "customer_id FK int yes → customers . id declared by the source" in orders
    assert "order_id PK FK" in lines and "line_no PK" in lines and "It's a count" in lines
    index = read(docs)
    assert "Made from the structure alone" in index and 'role="status"' not in index
    assert "Declared links 2" in text(index)


def test_comments_and_nullability_of_sqlite_and_duckdb(tmp_path):
    import sqlite3

    import duckdb

    con = sqlite3.connect(tmp_path / "a.sqlite")
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, a TEXT NOT NULL DEFAULT 'x', b TEXT)")
    con.commit()
    con.close()
    con = duckdb.connect(str(tmp_path / "b.duckdb"))
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, a TEXT NOT NULL DEFAULT 'x', b TEXT)")
    con.execute("COMMENT ON TABLE t IS 'about t'")
    con.execute("COMMENT ON COLUMN t.b IS 'about b'")
    con.close()
    for name, about in (("a.sqlite", (None, None)), ("b.duckdb", ("about t", "about b"))):
        t = profile(tmp_path / name).data["tables"][0]
        c = {c["name"]: c for c in t["columns"]}
        assert [c[x]["nullable"] for x in ("id", "a", "b")] == [False, False, True], name
        assert c["a"]["default"].startswith("'x'") and c["b"]["default"] is None
        assert (t["comment"], c["b"]["comment"]) == about


# ------------------------------------------------------------------ the descriptions file

def test_descriptions_are_shown_and_win_over_the_comment(schema, tmp_path):
    out = tmp_path / "d"
    write_docs(schema, out)
    file = out / "descriptions.yml"
    file.write_text(file.read_text(encoding="utf-8").replace('about: ""', 'about: "The <shop>"')
                    .replace('  customers:\n    description: ""', '  customers:\n    description: "Who buys </script>"'), encoding="utf-8")
    docs = write_docs(schema, out)
    index = read(docs)
    assert "The &lt;shop&gt;" in index and "Who buys &lt;/script&gt;" in index
    assert index.count("</script>") == 1  # the search data cannot end the script
    assert "Who buys" in read(docs, "customers") and "People &amp; companies" not in read(docs, "customers")
    embedded = json.loads(re.search(r"var DATA=(.*?\]);", index, re.S).group(1))
    assert embedded[0][:3] == ["customers", "tables/customers.html", "Who buys </script>"]


HANDMADE = """\
# our words, do not touch
tables:   # by the team

  Customers:
    description: >
      Everyone who
      buys something
    columns: {id: "the number"}   # short form
  orders:
    # the order of things is ours
    columns:
        id: 'x'      # odd indent


        total: |
          in rupees

  order_lines: "just a text"
  old_table:
    description: gone
about: 'A shop'
owner: anyone
"""


def test_new_entries_are_added_and_nothing_else_changes(tmp_path):
    file = tmp_path / "d.yml"
    old = HANDMADE.replace('    columns: {id: "the number"}   # short form\n', '    columns:\n      id: "the number"   # short form\n')
    file.write_bytes(old.replace("\n", "\r\n").encode())
    d = Descriptions(file)
    d.save({"customers": ["id", "email"], "orders": ["id", "total", "a: b", "yes"], "order_lines": ["id"], "new": ["x"]})
    assert d.problem is None
    assert d.added == ["new", "Customers.email", "orders.a: b", "orders.yes"]
    assert d.unknown == ["old_table"]
    raw = file.read_bytes().decode()
    assert "\n" not in raw.replace("\r\n", "")
    data = yaml.safe_load(raw)
    assert data["tables"]["orders"]["columns"] == {"id": "x", "total": "in rupees\n", "a: b": "", "yes": ""}
    assert data["tables"]["new"] == {"description": "", "columns": {"x": ""}}
    assert data["about"] == "A shop" and data["owner"] == "anyone"
    after = iter(raw.split("\r\n"))
    assert all(any(x == y for y in after) for x in old.split("\n"))  # every old line is still there, in the same order
    again = Descriptions(file)
    again.save({"customers": ["id", "email"], "orders": ["id", "total", "a: b", "yes"], "order_lines": ["id"], "new": ["x"]})
    assert not again.added and file.read_bytes().decode() == raw


def test_a_file_that_cannot_take_entries_is_left_alone(tmp_path):
    file = tmp_path / "d.yml"
    file.write_text(HANDMADE, encoding="utf-8")
    d = Descriptions(file)
    d.save({"customers": ["id", "email"], "orders": ["id", "total"]})
    assert "Customers.email" in d.problem and not d.added
    assert file.read_text(encoding="utf-8") == HANDMADE
    assert d.column("customers", "ID") == "the number" and d.table("order_lines") == "just a text"


@pytest.mark.parametrize("bad", ["tables: [1, 2]", "a: b: c", "just words", "tables:\n\t- x"])
def test_a_broken_file_stops_before_anything_is_written(schema, tmp_path, bad):
    (tmp_path / "d.yml").write_text(bad, encoding="utf-8")
    with pytest.raises(InputError, match="d.yml"):
        write_docs(schema, tmp_path / "out", descriptions=tmp_path / "d.yml")
    assert not (tmp_path / "out").exists() and (tmp_path / "d.yml").read_text(encoding="utf-8") == bad


def test_an_empty_file_is_filled(tmp_path):
    (tmp_path / "d.yml").write_text("# mine\n", encoding="utf-8")
    d = Descriptions(tmp_path / "d.yml")
    d.save({"t": ["a"]})
    text = (tmp_path / "d.yml").read_text(encoding="utf-8")
    assert text.startswith("# mine\n") and yaml.safe_load(text)["tables"] == {"t": {"description": "", "columns": {"a": ""}}}


def test_new_and_removed_tables(schema, tmp_path):
    out = tmp_path / "d"
    write_docs(schema, out)
    (out / "tables" / "mine.html").write_text("<p>my own page</p>", encoding="utf-8")
    schema.write_text(SCHEMA.replace("CREATE TABLE order_lines", "CREATE TABLE order_rows").replace(" order_lines IS", " order_rows IS")
                      .replace("order_lines.quantity", "order_rows.quantity").replace("line_no int,", "line_no int, extra int,"), encoding="utf-8")
    docs = write_docs(schema, out)
    assert docs.added == ["order_rows"] and docs.unknown == ["order_lines"] and docs.removed == ["order_lines"]
    assert "no longer in the database: order_lines" in text(read(docs))
    assert (out / "tables" / "mine.html").exists() and not (out / "tables" / "order_lines.html").exists()


# ------------------------------------------------------------------ Markdown

def test_markdown_pages_link_to_each_other(tmp_path):
    docs = write_docs(demo_path(), tmp_path / "d", format="markdown")
    assert docs.index.name == "README.md" and len(docs.files) == 8 and not (tmp_path / "d" / "index.html").exists()
    for page in docs.files:
        source = page.read_text(encoding="utf-8")
        for target in re.findall(r"\]\(([^)#:]+)\)", source):
            assert (page.parent / target).resolve().is_file(), (page.name, target)
        for block in re.findall(r"(?:^\|.*\n)+", source, re.M):
            assert len({len(re.split(r"(?<!\\)\|", row)) for row in block.splitlines()}) == 1, block
    index = docs.index.read_text(encoding="utf-8")
    assert "```mermaid\nerDiagram\n" in index and "orphan" not in index
    assert index.rstrip().endswith("GenerateRealData](https://www.generaterealdata.com/?ref=rp-md)</sub>")
    orders = (docs.folder / "tables" / "orders.md").read_text(encoding="utf-8")
    assert "\u2192 [customers](customers.md).`customer_id` (found in the data)" in orders and "generaterealdata" not in orders
    assert "- orders.total is the sum of order\\_items.line\\_total" in orders or \
        "- orders.total is the sum of order_items.line_total (with exceptions)" in orders
    assert "## Checks and rules" in orders and "Examples" not in orders


def test_the_same_input_gives_the_same_markdown(tmp_path):
    a, b = (files(write_docs(demo_path(), tmp_path / x, format="both").folder) for x in "ab")
    assert a == b and len(a) == 17
    assert not re.search(r"\d{4}-\d\d-\d\dT|D:\\|C:\\|0\.1\.0", "".join(v.decode() for k, v in a.items() if k.endswith(".md")))


def test_nothing_in_a_name_or_text_becomes_markdown(tmp_path):
    (tmp_path / "s.sql").write_text('CREATE TABLE "a|b `c` [d](e)" (id int PRIMARY KEY, "x|y" text DEFAULT \'a|b\');\n'
                                    'CREATE TABLE t (id int PRIMARY KEY, note text);', encoding="utf-8")
    (tmp_path / "d.yml").write_text("about: |\n  # not a heading\n  1. not a list\n  <b>*plain*</b>\n"
                                    "tables:\n  t:\n    description: |\n      one | two\n      _three_\n", encoding="utf-8")
    docs = write_docs(tmp_path / "s.sql", tmp_path / "d", descriptions=tmp_path / "d.yml", format="markdown")
    index = docs.index.read_text(encoding="utf-8")
    assert "\n\\# not a heading\n" in index and "\n1&#8203;. not a list\n" in index and "&lt;b&gt;\\*plain\\*&lt;/b&gt;" in index
    assert "[a\\|b \\`c\\` \\[d\\](e)](tables/a_b__c___d__e_.md)" in index
    assert "one \\| two<br>\\_three\\_" in index
    page = (docs.folder / "tables" / "a_b__c___d__e_.md").read_text(encoding="utf-8")
    assert "| `x\\|y` |" in page and "`'a\\|b'`" in page


def test_a_very_large_schema_still_has_a_diagram_that_can_be_drawn(tmp_path):
    from relational_profiler.dbdocs_md import MAX_DIAGRAM_CHARS

    def index(tables, columns):
        (tmp_path / "big.sql").write_text("\n".join(
            f"CREATE TABLE table_number_{i} (id int PRIMARY KEY, up int REFERENCES table_number_{i // 2} (id), "
            + ", ".join(f"some_column_{c} text" for c in range(columns)) + ");" for i in range(tables)), encoding="utf-8")
        return write_docs(tmp_path / "big.sql", tmp_path / f"d{tables}", format="markdown").index.read_text(encoding="utf-8")

    page = index(300, 8)
    assert "```mermaid" in page and "The columns are left out here" in page
    assert len(re.search(r"```mermaid\n(.*?)```", page, re.S).group(1)) <= MAX_DIAGRAM_CHARS
    page = index(500, 1)
    assert "```mermaid" not in page and "Too many tables to draw here" in page


def test_only_our_own_markdown_is_replaced_or_removed(schema, tmp_path):
    out = tmp_path / "d"
    (out / "tables").mkdir(parents=True)
    (out / "README.md").write_text("# Mine\n", encoding="utf-8")
    write_docs(schema, out)  # HTML pages do not touch it
    for name in ("README.md", "tables/orders.md"):
        with pytest.raises(InputError, match="was not written by relational-profiler"):
            (out / name).write_text("# Mine\n", encoding="utf-8")
            write_docs(schema, out, format="both")
        assert (out / name).read_text(encoding="utf-8") == "# Mine\n"
        (out / name).unlink()
    write_docs(schema, out, format="both")
    (out / "tables" / "mine.md").write_text("# Mine\n", encoding="utf-8")
    schema.write_text(SCHEMA.split("CREATE TABLE order_lines")[0], encoding="utf-8")
    docs = write_docs(schema, out, format="both")
    assert docs.removed == ["order_lines"]
    assert {p.name for p in (out / "tables").iterdir()} == {"customers.html", "customers.md", "orders.html", "orders.md", "mine.md"}
    with pytest.raises(InputError, match="format must be one of"):
        write_docs(schema, out, format="pdf")


# ------------------------------------------------------------------ files and the command line

def test_file_names_work_everywhere():
    names = file_names(["Orders", "orders", "CON", "a/b", "a b", "..", "Köln", "x" * 300, "sales.orders"])
    assert len({n.casefold() for n in names.values()}) == len(names)
    assert names["CON"] == "_CON" and names["Köln"] == "Köln" and names["sales.orders"] == "sales.orders"
    assert names[".."] == "table" and all(len(n) < 120 and not re.search(r'[<>:"/\\|?*]', n) for n in names.values())


def test_accents_stored_in_two_ways_are_one_file(tmp_path):
    """macOS can give a file name back with the accent as a character of its own: the page is still the page."""
    one, two = unicodedata.normalize("NFC", "K\u00f6ln"), unicodedata.normalize("NFD", "K\u00f6ln")
    assert one != two and len({unicodedata.normalize("NFC", n) for n in file_names([one, two]).values()}) == 2
    (tmp_path / "s.sql").write_text(f'CREATE TABLE "{one}" (id int PRIMARY KEY);\nCREATE TABLE b (b_id int);', encoding="utf-8")
    out = tmp_path / "docs"
    write_docs(tmp_path / "s.sql", out)
    (out / "tables" / f"{one}.html").rename(out / "tables" / f"{two}.html")
    x = write_docs(tmp_path / "s.sql", out)
    assert x.removed == [] and {unicodedata.normalize("NFC", p.name) for p in (out / "tables").iterdir()} == {f"{one}.html", "b.html"}


def test_someone_elses_index_is_never_replaced(schema, tmp_path):
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "index.html").write_text("<h1>My site</h1>", encoding="utf-8")
    with pytest.raises(InputError, match="was not written by relational-profiler"):
        write_docs(schema, tmp_path / "site")
    assert [p.name for p in (tmp_path / "site").iterdir()] == ["index.html"]


def test_odd_names(tmp_path):
    (tmp_path / "s.sql").write_text('CREATE TABLE "a <b> & c" ("x ""y""" int PRIMARY KEY, "100%" text);\n'
                                    'CREATE TABLE "other/one" (id int, r int REFERENCES "a <b> & c" ("x ""y"""));', encoding="utf-8")
    docs = write_docs(tmp_path / "s.sql", tmp_path / "d")
    assert all("<b>" not in p.read_text(encoding="utf-8").replace("\\u003cb>", "") for p in docs.files)
    assert len(docs.files) == 3 and "a &lt;b&gt; &amp; c" in read(docs)


def test_command(schema, tmp_path, capsys):
    out = tmp_path / "d"
    assert main(["docs", str(schema), "--out-dir", str(out)]) == 0
    said = capsys.readouterr().out
    assert "with a page for each of 3 tables" in said and "write yours in" in said and "relational-profiler by GenerateRealData" in said
    (out / "descriptions.yml").write_text("tables:\n  gone:\n    description: x\n", encoding="utf-8")
    assert main(["docs", str(schema), "--out-dir", str(out), "--no-tips"]) == 0
    said = capsys.readouterr().out
    assert "without a description: customers, orders, order_lines" in said and "no longer in the database: gone" in said
    assert 'class="tip"' not in (out / "index.html").read_text(encoding="utf-8")
    assert main(["docs", str(schema), "--out-dir", str(out), "-q"]) == 0
    assert capsys.readouterr().out == ""
    assert main(["docs", str(schema), "--out-dir", str(schema)]) == 2


def test_the_demo_makes_all_three(tmp_path, capsys):
    out = tmp_path / "demo"
    assert main(["demo", "--out-dir", str(out)]) == 0
    assert {"report.html", "explore.html", "docs"} <= {p.name for p in out.iterdir()}
    index = (out / "docs" / "index.html").read_text(encoding="utf-8")
    assert "7 with a description" in index
    said = capsys.readouterr().out
    assert all(f"relational-profiler {x} " in said for x in ("profile", "explore", "docs"))
    texts = out / "docs" / "descriptions.yml"
    texts.write_text(texts.read_text(encoding="utf-8").replace("What the shop sells", "My own words"), encoding="utf-8")
    assert main(["demo", "--out-dir", str(out), "-q"]) == 0
    assert "My own words" in (out / "docs" / "index.html").read_text(encoding="utf-8")


def test_explore_command(tmp_path, capsys):
    out = tmp_path / "x.html"
    assert main(["explore", str(demo_path()), "--out", str(out), "--no-values", "--no-tips"]) == 0
    said = capsys.readouterr().out
    assert "7 tables, 35 columns, 1,011 rows" in said and "without values and charts" in said and str(out) in said
    page = out.read_text(encoding="utf-8")
    assert "shipped" not in text(page) and 'class="tip"' not in page


@pytest.mark.parametrize("command", ["profile", "explore", "docs", "compare", "demo"])
def test_help_starts_with_when_to_use_it(command, capsys):
    with pytest.raises(SystemExit):
        main([command, "--help"])
    said = capsys.readouterr().out
    assert said.split("\n\n")[1].startswith("Use this ")