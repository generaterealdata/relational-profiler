"""Branding: the credit, the footer, at most two tips (and --no-tips), "What is this?" links, the Markdown and
terminal credit lines. Links only: the report requests nothing from outside."""

import re
from pathlib import Path

from relational_profiler import profile
from relational_profiler.brand import BADGE_URL, README_URL, DOC_SLUGS, FINDING_DOCS, MAX_TIPS, tips
from relational_profiler.cli import main

from conftest import write_csv


def _people(folder, rows=40):
    write_csv(folder, "people", ["person_id", "full_name", "email", "phone"],
              [[str(i), f"Anna Berg{i}", f"anna{i}@mailbox.net", f"+47 912 34 {i:03d}"] for i in range(1, rows + 1)])
    write_csv(folder, "tiny", ["tiny_id"], [])
    return folder


def test_report_credit_footer_and_tips(folder):
    p = profile(_people(folder))
    page = p.html()
    assert 'relational-profiler \u00b7 by <a href="https://www.generaterealdata.com/?ref=rp-report"' in page
    assert page.count('Made by <a href="https://www.generaterealdata.com/?ref=rp-report" rel="noopener">GenerateRealData</a>.') == 1
    assert "Make a synthetic copy" not in page  # the tip on personal data says it already
    assert page.count('<img class="logo" src="data:image/png;base64,') == 1
    found = tips(p.data)
    assert [x["kind"] for x in found] == ["personal-data", "test-data"] and len(found) <= MAX_TIPS
    assert "?ref=rp-pii" in page and "?ref=rp-testdata" in page
    assert "relational-profiler/docs/personal-data/?ref=rp-docs" in page
    # links only: nothing is loaded from outside
    assert not re.search(r'<(script|img|link|iframe)[^>]+(src|href)="https?:', page)
    assert "https://www.generaterealdata.com/ml-training-data-generator/?ref=rp-pii" in page
    text = re.sub(r"<style>.*?</style>|<script>.*?</script>|<[^>]+>", " ", page, flags=re.S).lower()
    for word in ("best", "leading", "world-class", "revolutionary", "number one", "ultimate"):
        assert not re.search(rf"\b{word}\b", text), word


def test_no_tips_keeps_the_credit(folder, tmp_path, capsys):
    _people(folder)
    p = profile(folder, tips=False)
    page = p.html()
    assert tips(p.data) == [] and "?ref=rp-pii" not in page and "?ref=rp-testdata" not in page
    assert "?ref=rp-report" in page
    out = tmp_path / "r.html"
    assert main(["profile", str(folder), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "Tip: a synthetic copy" in text and "?ref=rp-pii" in text
    assert text.rstrip().splitlines()[-2].startswith("relational-profiler by GenerateRealData")
    assert text.rstrip().splitlines()[-1] == f"Open {out} in your browser to see more."
    assert main(["profile", str(folder), "--out", str(out), "--no-tips"]) == 0
    text = capsys.readouterr().out
    assert "Tip:" not in text and "relational-profiler by GenerateRealData" in text
    assert main(["profile", str(folder), "--out", str(out), "-q"]) == 0
    assert capsys.readouterr().out == ""


def test_the_copy_link_is_on_the_report_only(folder, tmp_path):
    """It comes when no tip on personal data is there, and never on explore, docs or compare."""
    from relational_profiler import explore, write_docs
    from relational_profiler.diff import diff_reports
    from relational_profiler.diff import page as changes

    write_csv(folder, "stock", ["stock_id", "colour"], [[str(i), "red"] for i in range(1, 201)])
    p = profile(folder)
    link = '<a class="cta" href="https://www.generaterealdata.com/ml-training-data-generator/?ref=rp-report" rel="noopener">' \
           "Need test data without real people in it? Make a synthetic copy"
    assert p.html().count(link) == 1 and p.html().count("Made by ") == 1
    others = [profile(folder, tips=False).html(), explore(folder).html(), changes(diff_reports(p.data, p.data))]
    others += [f.read_text(encoding="utf-8") for f in write_docs(folder, tmp_path / "d", format="both").files]
    assert all("ml-training-data-generator" not in x for x in others)
    assert all(x.count("Made by ") == 1 and x.count('class="logo"') == 1 for x in others[:-2])  # the last two are Markdown


def test_markdown_last_line_and_stdout(folder, capsys):
    _people(folder)
    md = profile(folder).markdown()
    assert md.rstrip().splitlines()[-1] == \
        "<sub>[relational-profiler by GenerateRealData](https://www.generaterealdata.com/?ref=rp-md)</sub>"
    assert main(["profile", str(folder), "--markdown", "-"]) == 0
    out = capsys.readouterr().out
    assert "?ref=rp-cli" not in out  # stdout holds only the Markdown, ready to post


def test_the_readme_uses_the_links_from_brand():
    root = Path(__file__).resolve().parents[1]
    assert README_URL in (root / "README.md").read_text(encoding="utf-8")
    assert BADGE_URL in (root / "docs" / "ci.md").read_text(encoding="utf-8")


def test_doc_slugs_in_one_place():
    assert set(FINDING_DOCS.values()) <= set(DOC_SLUGS)
    assert set(DOC_SLUGS) == {"orphans", "totals", "dates", "personal-data", "not-checked", "link-table", "rules",
                              "duplicates", "checks", "values", "keys", "explore", "docs"}


def test_test_data_tip_only_for_empty_tables_or_a_tiny_dataset(folder):
    write_csv(folder, "warehouses", ["warehouse_id", "city"], [["1", "Oslo"], ["2", "Bergen"], ["3", "Moss"], ["4", "Bodo"]])
    assert [x["text"][:38] for x in tips(profile(folder).data)] == ["The whole dataset holds 4 rows. Genera"]
    write_csv(folder, "stock", ["stock_id", "warehouse_id"], [[str(i), str(i % 4 + 1)] for i in range(1, 201)])
    assert tips(profile(folder).data) == []  # a small lookup table is normal
    write_csv(folder, "returns", ["return_id", "stock_id"], [])
    assert [x["text"][:32] for x in tips(profile(folder).data)] == ["1 table is empty (returns). Gene"]


def test_what_is_this_once_per_kind_and_shortcuts(folder):
    """In "What needs attention" the help link comes once per kind of finding; every kind that has rows links to its
    card, which exists in the page."""
    from test_rules import shop

    shop(folder)
    write_csv(folder, "visits", ["visit_id", "customer_id", "start_date", "end_date"],
              [[str(i), str(i if i != 3 else 999), "2025-01-05", "2025-01-09" if i != 9 else "2025-01-01"]
               for i in range(1, 61)])
    write_csv(folder, "notes", ["note_id", "customer_id"], [[str(i), str(i if i != 3 else 998)] for i in range(1, 61)])
    page = profile(folder).html()
    part = page[page.index("What needs attention"):page.index("</ul>", page.index("What needs attention"))]
    for slug in ("orphans", "rules", "dates"):
        assert part.count(f"docs/{slug}/") == 1, slug
    targets = re.findall(r'<a class="go" href="#([\w-]+)">([\w ]+) ', part)
    assert {t.split("-")[0] for t, _ in targets} >= {"link", "date", "rule", "hint"}
    assert all(f'id="{t}"' in page for t, _ in targets)
    assert {what for t, what in targets if t.startswith(("link", "date", "rule"))} == {"rows and SQL"}


def test_summary_tiles_count_every_check(folder):
    from test_rules import shop

    page = profile(shop(folder)).html()
    tiles = re.findall(r'<div class="tlabel">([^<]+)</div><div class="tvalue">([^<]*)</div>', page)
    names = [n for n, _ in tiles]
    assert names == ["Tables", "Links", "Orphan rows", "Totals off", "Dates out of order", "Rule exceptions", "Duplicates", "Odd values"]
    assert dict(tiles)["Rule exceptions"] == "4" and dict(tiles)["Odd values"] == "0"
