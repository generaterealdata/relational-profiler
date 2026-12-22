import re

from relational_profiler import profile
from relational_profiler.erd import mermaid, svg

from conftest import WORDS, wide_schema, write_csv


def shop(folder):
    # a free-text column, not a person's name
    write_csv(folder, "customers", ["customer_id", "remark"],
              [[str(i), "<script>alert(1)</script>" if i == 1 else f"N{i}"] for i in range(1, 11)] +
              [["11", "<script>alert(1)</script>"]])
    write_csv(folder, "orders", ["order_id", "customer_id", "total"],
              [[str(i), str(i % 10 + 1) if i != 3 else "<b>99</b>", "5"] for i in range(1, 21)])
    write_csv(folder, "order items", ["item_id", "order_id", "line_total"],
              [[str(i), str(i % 20 + 1), "2.5"] for i in range(1, 41)])
    write_csv(folder, "employees", ["employee_id", "manager_id"], [["1", ""], ["2", "1"], ["3", "1"]])
    write_csv(folder, "lonely", ["note"], [["a"], ["b"]])
    return folder


def test_html_is_self_contained_and_escaped(folder):
    p = profile(shop(folder))
    page = p.html()
    assert page.startswith("<!DOCTYPE html>")
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<b>99</b>" not in page
    # nothing is loaded from elsewhere
    assert not re.search(r'<(script|img|link|iframe)[^>]+(src|href)="(?!data:image/png;base64,)', page)
    assert "@import" not in page
    assert re.findall(r"url\((?!#)", page) == []
    assert "default-src 'none'" in page
    # brand line in the footer, links only
    assert "Made by <a href=" in page
    assert "https://www.generaterealdata.com/?ref=rp-report" in page
    # the sections and the diagram
    for sid in ("overview", "diagram", "links", "totals", "tables"):
        assert f'id="{sid}"' in page
    assert "<svg" in page and 'class="erd"' in page
    assert "erDiagram" in page  # the Mermaid source is inside
    assert "orders.total = sum(order items.line_total)" in page


def test_html_size_does_not_grow_with_rows(folder, tmp_path):
    write_csv(folder, "big", ["big_id", "v"], [[str(i), str(i % 7)] for i in range(1, 20001)])
    small = tmp_path / "small"
    write_csv(small, "big", ["big_id", "v"], [[str(i), str(i % 7)] for i in range(1, 201)])
    a, b = len(profile(folder).html()), len(profile(small).html())
    assert abs(a - b) < 2000


def test_mermaid(folder):
    d = profile(shop(folder)).data
    mm = mermaid(d)
    assert mm.startswith("erDiagram\n")
    assert 'order_items["order items"] {' in mm
    assert re.search(r"customers \|\|\.\.o\{ orders : \"customer_id \(1 orphan\)\"", mm)
    assert "employees |o..o{ employees" in mm  # optional self-reference
    for line in mm.splitlines()[1:]:
        assert line.startswith("    ")
    assert "lonely {" in mm


def test_svg_has_a_box_per_linked_table(folder):
    d = profile(shop(folder)).data
    s = svg(d)
    assert s.count('class="box"') == 4  # lonely is not linked
    assert 'class="edge bad inferred"' in s  # orders.customer_id has an orphan
    assert "1 orphan<" in s


def _svg_size(s: str) -> tuple[int, int]:
    m = re.search(r'<svg[^>]*class="erd"[^>]*width="(\d+)" height="(\d+)"', s)
    return int(m.group(1)), int(m.group(2))


def test_wide_schema_diagram_and_problem_toggle(folder):
    """50 tables: every link is found and drawn, and the report offers "only tables with problems"."""
    p = profile(wide_schema(folder, 50))
    assert p.data["summary"]["links"]["inferred"] == 48 and p.data["summary"]["links_with_orphans"] == 3
    page = p.html()
    assert 'id="erd-only"' in page and "Show only tables with problems (6 of 50 tables)" in page
    full, bad = re.findall(r'<div class="erd-wrap" id="erd-(?:all|bad)"[^>]*>(.*?)</div>', page, re.S)
    assert full.count('class="box"') == 50 and bad.count('class="box"') == 6
    assert 'id="p-many-bad"' in bad and 'id="m-many-bad"' in full  # each drawing has its own markers
    w, h = _svg_size(full)
    assert w < 2600 and h < 2600


def test_small_schema_has_no_toggle_but_has_zoom(folder):
    page = profile(shop(folder)).html()
    assert 'id="erd-only"' not in page
    for z in ("fit", "out", "in", "1"):
        assert f'data-zoom="{z}"' in page
    assert ">Fit to width<" in page


def test_star_schema_is_wrapped_not_one_tall_column(folder):
    write_csv(folder, "customers", ["customer_id"], [[str(i)] for i in range(1, 31)])
    for k in range(40):
        write_csv(folder, f"{WORDS[k]}s", [f"{WORDS[k]}_id", "customer_id"],
                  [[str(i), str(i % 30 + 1)] for i in range(1, 41)])
    d = profile(folder).data
    assert d["summary"]["links"]["inferred"] == 40
    w, h = _svg_size(svg(d))
    assert h < 1800 and w < 2600  # 40 boxes of about 100 px would be 5,000 px in one column


def test_markdown_summary(folder):
    md = profile(shop(folder), name="Shop <test>").markdown()
    assert md.startswith("## relational-profiler: Shop <test>")
    assert "| `orders.customer_id -> customers.customer_id` | 1 |" in md
    assert "```mermaid" in md
    assert "Totals checks (they fail a run only with" in md


def test_report_with_no_links(folder):
    write_csv(folder, "a", ["x"], [["1"]])
    p = profile(folder)
    page = p.html()
    assert "nothing to draw" in page
    assert p.markdown()
    assert mermaid(p.data).startswith("erDiagram")
