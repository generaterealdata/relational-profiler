"""The report leads to every finding: the list, the table that says where they are, the filter, and the cards of each section."""

import html
import json
import re

import pytest

from relational_profiler import compare, profile
from relational_profiler.cli import demo_path, main
from relational_profiler.html_report import FEW, FIRST_FINDINGS, FIRST_TABLES, LINKS_SHOWN, MANY_FINDINGS, _folded, _problems_first
from relational_profiler.loader import InputError
from relational_profiler.result import Profile

from conftest import write_csv, write_sqlite


def attributes(tag: str) -> dict:
    return {k: html.unescape(v) for k, v in re.findall(r'([\w-]+)="([^"]*)"', tag)}


def the_list(page: str) -> list[dict]:
    """The findings as the page lists them: severity, topic, table, text and the place that the arrow leads to."""
    [inside] = re.findall(r'<ul class="findings" id="findings">(.*?)</ul>', page, re.S)
    out = []
    for tag, body in re.findall(r"<li ([^>]*)>(.*?)</li>", inside, re.S):
        go = re.search(r'<a class="go" href="#([^"]+)">', body)
        out.append({**attributes(tag), "to": go and go[1], "text": html.unescape(re.sub(r"<[^>]+>", "", body))})
    return out


@pytest.fixture(scope="module")
def demo():
    p = profile(demo_path())
    return p, p.html()


def test_every_finding_is_listed_and_leads_to_its_place(demo):
    p, page = demo
    listed, ids = the_list(page), re.findall(r'\bid="([^"]+)"', page)
    assert len(ids) == len(set(ids)), "an id is there twice"
    assert [x["class"] for x in listed] == [f["severity"] for f in p.data["findings"]]
    for x, f in zip(listed, p.data["findings"]):
        assert f["message"] in x["text"] and x["data-table"] == (f.get("table") or "")
        assert x["to"] in ids or f["kind"] in ("lines", "skipped", "not_checked", "pii", "pii_possible", "secret", "pii_note", "reading"), f
    for to in re.findall(r'href="#([^"]+)"', page):
        assert to in ids, to


def test_the_table_that_says_where_the_findings_are_adds_up(demo):
    p, page = demo
    listed = the_list(page)
    assert len(listed) > MANY_FINDINGS
    [where] = re.findall(r'<table class="grid small where">.*?</table>', page, re.S)
    cells = [(attributes(t)["data-topic"], attributes(t)["data-table"], attributes(t)["class"], int(n))
             for t, n in re.findall(r"<button ([^>]*)>(\d+)</button>", where)]
    assert sum(n for *_, n in cells) == sum(1 for x in listed if x["data-table"])
    for topic, table, worst, n in cells:
        those = [x["class"] for x in listed if (x["data-topic"], x["data-table"]) == (topic, table)]
        assert len(those) == n and worst == min(those, key=["problem", "warning", "note"].index)
    first = re.findall(r"<tr><td><a [^>]*>([^<]+)</a>", where)[0]
    problems = {t: sum(1 for x in listed if x["data-table"] == t and x["class"] == "problem") for t in {x["data-table"] for x in listed}}
    assert problems[first] == max(problems.values())  # the table to begin with
    # the filter: as many as it says, for each kind and in all
    chips = {attributes(t)["data-topic"]: int(n) for t, n in re.findall(r'<button ([^>]*class="topic[^>]*)>[^<]*<span>(\d+)</span></button>', page)}
    assert chips.pop("") == len(listed) and chips == {t: sum(1 for x in listed if x["data-topic"] == t) for t in {x["data-topic"] for x in listed}}
    [choice] = re.findall(r'<select id="findtable".*?</select>', page, re.S)
    assert set(re.findall(r'<option value="([^"]+)"', choice)) == {x["data-table"] for x in listed} - {""}


def test_a_short_list_has_no_filter_and_many_tables_are_folded(folder):
    write_csv(folder, "customers", ["customer_id", "city"], [[i, ("Oslo", "Bonn")[i % 2]] for i in range(1, 30)])
    write_csv(folder, "orders", ["order_id", "customer_id"], [[i, 77 if i == 3 else i % 29 + 1] for i in range(1, 90)])
    page = profile(folder).html()
    assert len(the_list(page)) <= MANY_FINDINGS and 'id="findtable"' not in page and 'class="grid small where"' not in page
    for i in range(FIRST_TABLES + 3):
        write_csv(folder, f"orders_of_{i}", ["order_id", "customer_id"], [[j, 78 + i if j == 3 else j % 29 + 1] for j in range(1, 90)])
    p = profile(folder)
    page = p.html()
    n = len({f["table"] for f in p.data["findings"] if f.get("table")})
    assert n > FIRST_TABLES and f">All {n} tables with findings</button>" in page
    [folded] = re.findall(r'<tbody id="moretables" hidden>(.*?)</tbody>', page, re.S)
    assert folded.count("<tr>") == n - FIRST_TABLES


def test_findings_about_values_are_cards_and_the_unsure_ones_are_closed(demo):
    p, page = demo
    [section] = re.findall(r'<section id="values">(.*?)</section>', page, re.S)
    found = p.data["value_checks"]
    assert found and {r["confidence"] for r in found} >= {"high"}
    cards = {int(i): (tag, html.unescape(text)) for tag, i, text in
             re.findall(r'<(div|details) class="[^"]*" id="value-(\d+)">(.*?)(?=<(?:div|details) class="[^"]*" id="value-|$)', section, re.S)}
    for i, r in enumerate(found):
        tag, text = cards[i]
        assert tag == ("div" if r["confidence"] == "high" else "details") and r["id"] in text and r["summary"] in text and r["rule"] in text
        assert ("SELECT" in text) == bool(r["sql"])


def test_checks_without_a_problem_are_closed_when_there_are_many():
    def checks(*bad):
        return [{"id": str(i), "mismatches": n} for i, n in enumerate(bad)]

    shown, closed = _problems_first(checks(0, 2, 0), "mismatches")
    assert [i for i, _ in shown] == [1, 0, 2] and closed == []  # few: all of them, the one with a problem first
    shown, closed = _problems_first(checks(*[0] * (FEW + 1), 5), "mismatches")
    assert [i for i, _ in shown] == [FEW + 1] and [i for i, _ in closed] == list(range(FEW + 1))


def test_many_declared_links_are_closed_and_the_broken_ones_come_first(tmp_path):
    n = LINKS_SHOWN + 4
    script = "CREATE TABLE people (person_id INTEGER PRIMARY KEY, city TEXT);" + "".join(f"INSERT INTO people VALUES ({i}, 'c{i % 3}');" for i in range(1, 9))
    for i in range(n):
        script += (f"CREATE TABLE visits_{i:02d} (visit_id INTEGER PRIMARY KEY, person_id INTEGER REFERENCES people (person_id));"
                   + "".join(f"INSERT INTO visits_{i:02d} VALUES ({j}, {99 if i == n - 1 and j == 2 else j % 8 + 1});" for j in range(1, 12)))
    page = profile(write_sqlite(tmp_path / "clinic.db", script)).html()
    [card] = re.findall(r'<div class="card dvf">(.*?)Found only in the data', page, re.S)
    open_ones, closed = card.split("<details>")
    assert f"and {n - LINKS_SHOWN} more links" in closed
    items = re.findall(r"<li>(.*?)</li>", open_ones, re.S)
    assert len(items) == LINKS_SHOWN and f"visits_{n - 1:02d}" in items[0] and "1 orphan row" in items[0]
    assert len(re.findall(r"<li>", closed)) == n - LINKS_SHOWN


def test_what_was_skipped_for_one_reason_is_one_note(folder):
    write_csv(folder, "customers", ["customer_id", "city"], [[i, "Oslo"] for i in range(1, 30)])
    for i in range(6):
        (folder / f"picture_{i}.png").write_bytes(b"\x89PNG")
    (folder / "slides.pptx").write_bytes(b"PK")
    p = profile(folder)
    said = [f["message"] for f in p.data["findings"] if f["kind"] == "skipped"]
    assert len(p.data["skipped"]) == 7
    assert len(said) == 1 and said[0].startswith("skipped 7: ") and said[0].count(".png") == 3, said


def test_a_report_can_be_shown_again_from_its_json(demo, tmp_path):
    p, page = demo
    p.write_json(tmp_path / "r.json")
    assert Profile.from_json(tmp_path / "r.json").html() == page


def test_an_older_report_can_be_shown_and_compared(demo, tmp_path):
    """One of 0.1: no value_checks and no lines, and schema version 1.0. What only the newer run looked for is not called new."""
    p, _ = demo
    old = json.loads(p.to_json())
    old["schema_version"], old["tool"]["version"] = "1.0", "0.1.0"
    del old["value_checks"]
    old["settings"].pop("auto_values")
    for t in old["tables"]:
        t.pop("lines", None)
    old["findings"] = [f for f in old["findings"] if f["kind"] not in ("values", "repeated_key", "lines")]
    (tmp_path / "old.json").write_text(json.dumps(old), "utf-8")
    then = Profile.from_json(tmp_path / "old.json")
    assert 'id="values"' not in then.html()
    c = compare(tmp_path / "old.json", p)
    assert set(c.data["not_compared"]) == {"values", "keys"} and not c.data["problems"]["new"] and not c.data["problems"]["fixed"]
    page = c.html()
    assert "Not compared: " in page and "relational-profiler 0.1.0 and " in page
    with pytest.raises(InputError, match="did not look for them"):  # what somebody asked for never passes for want of the older run
        c.failures(["values"])


def many(folder, orders: int):
    """Tables with one orphan row and one gap in their dates each."""
    write_csv(folder, "customers", ["customer_id", "created_at"], [[i, "2025-01-10"] for i in range(1, 31)])
    for t in range(orders):
        w = chr(97 + t // 26) + chr(97 + t % 26)
        write_csv(folder, f"{w}_orders", [f"{w}_number", "customer_id", "order_date"],
                  [[f"{w}{j}", 99 if j == 3 else j % 29 + 1, "2024-12-31" if j == 5 else f"2025-02-{j % 28 + 1:02d}"] for j in range(1, 90)])
    return profile(folder)


def test_long_lists_fold_but_never_lose_anything(folder):
    n = FIRST_FINDINGS["warning"] + 4
    p = many(folder, n)
    page, dates = p.html(), [f for f in p.data["findings"] if f["kind"] == "dates"]
    assert len(dates) == n and len(p.problems) == n
    listed = the_list(page)
    folds = [x for x in listed if x["class"] == "fold"]
    assert [x["class"] for x in listed if x["class"] != "fold"] == [f["severity"] for f in p.data["findings"]]
    assert all("data-rest" not in x for x in listed if x["class"] == "problem")  # those are always all there
    [fold] = [x for x in folds if listed[listed.index(x) - 1]["data-topic"] == "Dates"]
    away = [x for x in listed if x.get("data-rest") == fold["data-rest"] and x is not fold]
    assert fold["text"] == "4 more like these" and [x["text"].split(":")[0] for x in away] == ["Check" + f["message"].split(":")[0] for f in dates[-4:]]
    assert re.search(r'<li class="fold" data-rest="\d+" hidden>', page)  # without a script the whole list is there, and no button that does nothing


def test_what_is_folded():
    def found(*kinds):
        return [{"severity": s, "kind": k} for s, k, n in kinds for _ in range(n)]

    most = FIRST_FINDINGS["warning"]
    assert _folded(found(("problem", "orphans", 200))) == ({}, {})
    assert _folded(found(("warning", "dates", most + 2))) == ({}, {})  # two more are no reason for a button
    rest, folds = _folded(found(("problem", "orphans", 2), ("warning", "dates", most + 3), ("note", "secret", 7)))
    assert rest == {**{2 + most + i: 1 for i in range(3)}, **{2 + most + 3 + 3 + i: 2 for i in range(4)}}
    assert folds == {2 + most + 2: (1, 3), 2 + most + 3 + 6: (2, 4)}
    assert _folded(found(("note", "secret", MANY_FINDINGS))) == ({}, {})  # a short list


def test_lists_that_are_cut_off_say_so(folder, capsys):
    p = many(folder, 40)
    main(["profile", str(folder), "--print-only"])
    out, text = capsys.readouterr().out, p.markdown()
    dates = out[out.index("Dates: 40 checks, 40 out of order"):].splitlines()
    assert len([x for x in dates[1:11] if "_orders.order_date >= customers.created_at: 1 of " in x]) == 10 and dates[11] == "  ... and 30 more"
    assert "  ... and 25 more" in out[:out.index("Dates: ")]  # the links with orphan rows
    assert "- ... 15 more" in text.replace("\r", "")
