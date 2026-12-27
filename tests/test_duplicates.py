"""Possible duplicates, the same person or company entered more than once. Planted duplicates must be
found; look-alikes that are different people or companies must not be."""

import csv
import itertools
import re
import random
import sqlite3

import jsonschema
import pytest

from relational_profiler import profile
from relational_profiler.cli import main

from conftest import write_csv
from test_result import schema

FIRST = ["Anna", "Bjorn", "Carla", "David", "Erik", "Fatima", "Gustav", "Hanna", "Ivan", "Julia", "Karl", "Lena"]
LAST = ["Berg", "Dahl", "Eklund", "Falk", "Holm", "Lind", "Nilsson", "Strand", "Viklund", "Wall"]
PEOPLE = list(itertools.product(FIRST, LAST))[:100]


def _person(i):
    f, l = PEOPLE[i - 1]
    return f, l


def customers(folder, extra):
    rows = []
    for i in range(1, 101):
        f, l = _person(i)
        rows.append([str(i), f"{f} {l}", f"{f.lower()}.{l.lower()}{i}@mailbox.net", f"+47 912 34 {i:03d}",
                     f"{i} Main Street"])
    rows += extra
    write_csv(folder, "customers", ["customer_id", "full_name", "email", "phone", "address"], rows)
    return folder


def _dups(p, table="customers"):
    return next((r for r in p.data.get("duplicates") or [] if r["table"] == table), None)


def test_planted_duplicates_are_found(folder):
    f5, l5 = _person(5)
    f7, l7 = _person(7)
    f11, l11 = _person(11)
    p = profile(customers(folder, [
        ["101", f"{f5[:-1]} {l5}", f"{f5.lower()}.{l5.lower()}5@mailbox.net", "", ""],  # typo, same e-mail
        ["102", f"{l7.upper()}, {f7}", "", "(+47) 912-34-007", ""],  # other word order and case, same phone
        ["103", f"{f11} {l11}s", "", "", "11 Main St."],  # only the address confirms it: medium
    ]))
    jsonschema.validate(p.data, schema())
    r = _dups(p)
    groups = {tuple(g["keys"]): g for g in r["groups"]}
    assert groups[("5", "101")]["confidence"] == "high" and "same email" in groups[("5", "101")]["matched"]
    assert groups[("7", "102")]["confidence"] == "high" and "same phone" in groups[("7", "102")]["matched"]
    assert groups[("11", "103")]["confidence"] == "medium"
    assert r["duplicate_rows"] == 2 and r["confidence"] == "high"
    finding = next(f for f in p.data["findings"] if f["kind"] == "duplicates")
    assert finding["severity"] == "warning" and finding["rows"] == 2
    assert "customer_id IN ('5', '101', '7', '102'" in r["sql"]
    page = p.html()
    # the values are there, so that a person can judge the pair
    a, b = groups[("5", "101")]["values"]
    assert (a["full_name"], b["full_name"], a["email"]) == (f"{f5} {l5}", f"{f5[:-1]} {l5}", b["email"])
    assert 'id="duplicates"' in page and f"{f5[:-1]} {l5}" in page and f"{f5[:-1]} {l5}" in p.markdown()
    q = profile(folder, mask_pii=True)
    page = q.html()
    assert "5, 101" in page and all(g["values"] == [] for g in _dups(q)["groups"])
    assert f"{f5[:-1]} {l5}" not in q.to_json() + page + q.markdown()
    assert [dict(g, values=[]) for g in r["groups"]] == _dups(q)["groups"] and _dups(q)["summary"] == r["summary"]


def test_look_alikes_are_not_duplicates(folder):
    f9, l9 = _person(9)
    rows = [
        ["101", f"{f9} {l9}", "someone.else@mailbox.net", "", "9 Main Street"],  # same name, another e-mail
        ["102", f"Erik {_person(1)[1]}", "", "+47 912 34 001", "1 Main Street"],  # family: same phone and address
    ]
    customers(folder, rows)
    # companies: numbered branches share one switchboard number
    write_csv(folder, "suppliers", ["supplier_id", "company_name", "phone"],
              [[str(i), f"Nordic Tools Branch {i}", "+47 22 00 00 00"] for i in range(1, 15)])
    # names only: two people may share a name, nothing can confirm it
    write_csv(folder, "actors", ["actor_id", "first_name", "last_name"],
              [[str(i), f, l] for i, (f, l) in enumerate(PEOPLE[:40], 1)] + [["41", "Anna", "Berg"]])
    p = profile(folder)
    assert _dups(p) is None
    assert _dups(p, "suppliers") is None
    assert _dups(p, "actors") is None
    assert not [f for f in p.data["findings"] if f["kind"] == "duplicates"]


def test_options_and_no_values(folder, tmp_path, capsys):
    f5, l5 = _person(5)
    customers(folder, [["101", f"{f5[:-1]} {l5}", f"{f5.lower()}.{l5.lower()}5@mailbox.net", "", ""]])
    out = tmp_path / "r.json"
    assert main(["profile", str(folder), "--json", str(out), "-q"]) == 0
    assert main(["profile", str(folder), "--json", str(out), "--fail-on", "duplicates", "-q"]) == 1
    assert "customers: 1 group of rows looks like the same person" in capsys.readouterr().err
    assert main(["profile", str(folder), "--json", str(out), "--fail-on", "duplicates", "--no-duplicates",
                 "-q"]) == 0
    p = profile(folder, include_values=False)
    r = _dups(p)
    assert r["groups"][0]["keys"] == [] and r["key"] is None and r["sql"] is None
    (folder / "relational-profiler.yml").write_text("duplicates:\n  ignore: [customers]\n", encoding="utf-8")
    assert _dups(profile(folder)) is None


def test_terminal_and_markdown(folder, capsys):
    f5, l5 = _person(5)
    customers(folder, [["101", f"{f5[:-1]} {l5}", f"{f5.lower()}.{l5.lower()}5@mailbox.net", "", ""]])
    assert main(["profile", str(folder), "--markdown", "-"]) == 0
    md = capsys.readouterr().out
    assert "Possible duplicates" in md and "(keys 5, 101)" in md


def test_initials_and_changed_contacts(folder):
    people = [[str(i), f"{a} {b}", f"{a}.{b}{i}@mailbox.net".lower(), f"+47 911 {i:05d}", f"{i} {b} street"]
              for i, (a, b) in enumerate([(a, b) for a in ("Anna", "Boris", "Carla", "David", "Elsa", "Finn")
                                          for b in ("Berg", "Dahl", "Holm", "Lund", "Moen", "Vik")], 1)]
    people.append(["101", "A. Berg", people[0][2], "", ""])  # an initial, the same e-mail
    people.append(["102", people[1][1], "new@mailbox.net", people[1][3], people[1][4]])  # a new e-mail, all else equal
    people.append(["103", people[2][1], "other@mailbox.net", "+47 922 99999", ""])  # a namesake
    people.append(["104", "F. Dahl", "", "", people[31][4]])  # an initial and the address of Finn Dahl: it can be his sister
    people += [["105", "Elsa M. Quist", "", "", "88 Mill Road"], ["106", "Elsa Maria Quist", "", "", "88 Mill Road"]]  # two names agree
    write_csv(folder, "people", ["person_id", "full_name", "email", "phone", "address"], people)
    [r] = profile(folder).data["duplicates"]
    assert sorted(sorted(map(str, g["keys"])) for g in r["groups"] if g["confidence"] == "high") == [
        ["1", "101"], ["102", "2"]]
    assert people[31][1] == "Finn Dahl" and [sorted(map(str, g["keys"])) for g in r["groups"] if g["confidence"] == "medium"] == [["105", "106"]]


def test_names_without_a_number_can_be_compared():
    """An empty list joined to text can be NULL in DuckDB: pairs of names without a number must still be compared."""
    import duckdb

    from relational_profiler.duplicates import _digits

    numbers = duckdb.connect().execute(f"SELECT {_digits('v')} FROM (VALUES ('john smith'), ('bolt 10 x 5'), (NULL)) t(v)")
    assert [r[0] for r in numbers.fetchall()] == ["", "10 5", ""]


def test_order_numbers_and_dates_are_not_phones_here(folder):
    """Two people with the same name are not joined by an order number, a period or a ZIP+4 that both happen to share,
    and different ones do not speak against a pair."""
    rows = []
    for i in range(1, 101):
        f, l = _person(i)
        rows.append([str(i), f"{f} {l}", f"{f.lower()}.{l.lower()}{i}@mailbox.net", f"2025-{48213 + i}", "2019-2024", f"{12345 + i}-6789"])
    f5, l5 = _person(5)
    f7, l7 = _person(7)
    rows.append(["101", f"{f5} {l5}", "someone.else@mailbox.net", rows[4][3], "2019-2024", rows[4][5]])  # a namesake
    rows.append(["102", f"{f7} {l7[:-1]}", rows[6][2], "2025-99999", "2019-2024", "99999-1111"])  # a typo, the same e-mail
    write_csv(folder, "customers", ["customer_id", "full_name", "email", "order_number", "period", "zip4"], rows)
    r = _dups(profile(folder))
    assert [sorted(map(str, g["keys"])) for g in r["groups"] if g["confidence"] == "high"] == [["102", "7"]]
    assert "phone" not in str([g["matched"] for g in r["groups"]])


def contact_list(folder, name, share, more=None, n=200):
    """n rows, of which this share is somebody who is there already, with other capitals."""
    again = int(n * share)
    rows = []
    for i in range(1, n + 1):
        j = i if i <= n - again else i - (n - again)
        f, l = FIRST[j % 12], LAST[j // 12 % 10]
        rows.append([str(i), f"{f} {l} {'jr' if j > 120 else ''}".strip().upper() if i != j else f"{f} {l} {'jr' if j > 120 else ''}".strip(),
                     f"p{j}@mailbox.net", *(f(i) for f in (more or {}).values())])
    write_csv(folder, name, ["id", "customer_name", "email", *(more or {})], rows)


CRM = {"created_at": lambda i: f"2025-01-{i % 28 + 1:02d}", "owner_id": lambda i: str(i % 5), "city": lambda i: ["Oslo", "Moss", "Bergen"][i % 3],
       "last_order_date": lambda i: f"2025-02-{i % 27 + 1:02d}", "lifetime_value": lambda i: str(i * 1.5), "external_id": lambda i: str(i * 17)}


@pytest.mark.parametrize("more", [None, CRM], ids=["plain", "crm"])
@pytest.mark.parametrize("share", [0.15, 0.3])
def test_many_duplicates_in_a_contact_list(folder, share, more):
    """The name of the table does not matter, and neither does how many there are."""
    names = ("customer_master", "mailing_list", "contacts_2025", "crm_export")
    for name in names:
        contact_list(folder, name, share, more)
    p = profile(folder)
    for name in names:
        r = _dups(p, name)
        assert (r["duplicate_rows"], r["confidence"]) == (200 * share, "high"), name


def test_people_named_in_a_table_about_something_else(folder, capsys):
    """The same patient in many appointments, the same customer in many sales: that is what those tables are for. They are
    left out because of a date, an amount or a link that belongs to the event, and the report says so."""
    names = [f"{f} {l}" for f, l in PEOPLE[:40]]
    more = {"appointments": ("starts", lambda i: f"2025-01-{i % 28 + 1:02d}"), "sales": ("amount", lambda i: str(i)),
            "enrolments": ("course_id", lambda i: str(i * 7 % 11 + 1)), "book7": ("paid_on", lambda i: f"2025-01-{i % 28 + 1:02d}")}
    for table, (column, value) in more.items():
        write_csv(folder, table, ["row_id", "customer_name", "customer_phone", "customer_email", column],
                  [[str(i), names[i % 40], f"+47 912 34 {i % 40:03d}", f"c{i % 40}@mailbox.net", value(i)] for i in range(1, 201)])
    p = profile(folder)
    jsonschema.validate(p.data, schema())
    assert not p.data["duplicates"]
    for t in p.data["tables"]:
        column = more[t["name"]][0]
        [note] = t["warnings"]
        assert note.startswith("Not searched for duplicates: of 400 pairs of rows with the same person, 400 differ in " + column)
        assert note in p.markdown()
        assert f"<code>{t['name']}</code>: n{note[1:]}" in p.html()
    assert {f["severity"] for f in p.data["findings"] if "Not searched" in f["message"]} == {"note"}


def twice(n=100, again=6):
    """(number, name, e-mail address, phone): n people, and a few of them once more with a letter missing in the name."""
    rows = [(i, " ".join(PEOPLE[i - 1]), f"p{i}@mailbox.net", f"+47 912 34 {i:03d}") for i in range(1, n + 1)]
    return rows + [(n + i, a[:-1], b, c) for i, (_, a, b, c) in enumerate(rows[10:10 + again], 1)]


def test_which_of_several_people_is_compared(folder):
    """A customer that two salespeople have entered: the e-mail address is the customer's."""
    staff = [f"{a} {b}" for a in ("Nora", "Omar", "Petra", "Ravi") for b in ("Quist", "Reyes", "Stone", "Toft")]
    rows = twice()
    tables = {"leads": ["lead_no", "salesperson", "customer", "email", "phone"], "customers": ["customer_id", "created_by", "name", "email", "phone"],
              "patients": ["patient_id", "doctor_name", "patient_name", "email", "phone"], "sheet1": ["nr", "seller", "buyer", "buyer_email", "phone"],
              "staff_2024": ["nr", "manager_name", "employee_name", "email", "phone"]}
    for name, head in tables.items():
        write_csv(folder, name, head, [[str(i), staff[i * 5 % 16], *rest] for i, *rest in rows])
    write_csv(folder, "members", ["member_no", "sponsor_first_name", "sponsor_last_name", "first_name", "last_name", "phone"],
              [[str(i), *staff[i * 5 % 16].split(), *a.split(), c] for i, a, _, c in rows])
    p = profile(folder)
    for name, head in [*tables.items(), ("members", ["", "", "", "first_name", "last_name", "phone"])]:
        r = _dups(p, name)
        assert (r["duplicate_rows"], r["confidence"]) == (6, "high") and r["columns"][0] == head[2 if name != "members" else 3], (name, r["columns"])
        assert [sorted(map(str, g["keys"])) for g in r["groups"]] == [[str(101 + k), str(11 + k)] for k in range(6)]


def test_a_large_table_about_something_else(folder):
    """What the rows are about is seen in a part of the pairs, and long texts are not compared letter by letter."""
    r = random.Random(3)
    people, words = twice(n=50, again=0), [f"{a}{b}" for a in FIRST for b in LAST]
    rows = [[str(i), *people[i % 50][1:], " ".join(r.choices(words, k=70))] for i in range(1, 8001)]
    write_csv(folder, "entries", ["nr", "author", "email", "phone", "content"], rows)
    p = profile(folder)
    assert p.data["duplicates"] == []
    [w] = [w for w in p.data["tables"][0]["warnings"] if "duplicates" in w]
    found, looked, differ = re.search(r"of ([0-9,]+) pairs of rows with the same person, ([0-9,]+) were looked at, and ([0-9,]+) differ in content[.]", w).groups()
    assert 35_000 < int(found.replace(",", "")) < 45_000 and 15_000 < int(looked.replace(",", "")) < 25_000 and looked == differ


@pytest.mark.parametrize("more", [["amount"], []], ids=["with amounts", "nothing else"])
def test_a_part_of_a_large_table_says_what_it_is_about(folder, monkeypatch, more):
    """The same customers in thousands of sales are seen in some of the rows. When these say nothing, all rows are compared."""
    monkeypatch.setattr("relational_profiler.duplicates.ROWS_LOOKED_AT", 1000)
    buyers = twice(n=100, again=0)
    write_csv(folder, "sales", ["sale_id", "customer", "email", "phone", "sold_on"], [
        [str(i), *buyers[i * 7 % 100][1:], f"2025-{i % 12 + 1:02d}-{i % 28 + 1:02d}"] for i in range(1, 8001)])
    many = [(f"{a} {b}{c}{d}", f"p{i}@mailbox.net", str(i % 900 + 1)) for i, (a, b, c, d) in enumerate(itertools.product(FIRST, LAST, "abcdefgh", "klmnopqr"))]
    rows = [*many, *((a.upper(), b, c) for a, b, c in many[50:62])]
    write_csv(folder, "export", ["nr", "name", "email", *more], [[str(i), *r[:2 + len(more)]] for i, r in enumerate(rows, 1)])
    p = profile(folder)
    [r] = p.data["duplicates"]
    assert (r["table"], r["rows_compared"], r["duplicate_rows"]) == ("export", len(many) + 12, 12) and len(many) == 7680
    [note] = [w for t in p.data["tables"] for w in t["warnings"]]
    pairs, differ = re.match(r"Not searched for duplicates: of ([0-9,]+) pairs of rows with the same person that were looked at, ([0-9,]+) differ in sold_on[.]", note).groups()
    assert 2000 < int(pairs.replace(",", "")) < 6000 and int(differ.replace(",", "")) > 1900


@pytest.mark.parametrize("rows, looked_at", [(800, 20_000), (8000, 1000)], ids=["all rows", "a part of the rows"])
def test_people_who_come_often_are_those_of_a_log(folder, monkeypatch, rows, looked_at):
    """40 customers write the same twenty sentences again and again. In a list where people come twice, another remark says nothing."""
    monkeypatch.setattr("relational_profiler.duplicates.ROWS_LOOKED_AT", looked_at)
    r = random.Random(8)
    buyers, said = twice(n=40, again=0), [f"My parcel {a} is {b}" for a in ("one", "two", "three", "four", "five") for b in ("late", "wet", "open", "lost")]
    write_csv(folder, "log", ["row_no", "customer_name", "email", "phone", "message"], [
        [str(i), *buyers[i * 7 % 40][1:], r.choice(said)] for i in range(1, rows + 1)])
    write_csv(folder, "export", ["nr", "name", "email", "phone", "remark"], [[*x, said[i % 20]] for i, x in enumerate(twice(n=60, again=12))])
    p = profile(folder)
    [found] = p.data["duplicates"]
    assert (found["table"], found["duplicate_rows"]) == ("export", 12)
    [note] = [w for t in p.data["tables"] if t["name"] == "log" for w in t["warnings"]]
    assert "differ in message. So the rows are about something a person can have several of" in note
    assert ("that were looked at" in note) == (rows == 8000)


def test_many_groups(folder, tmp_path):
    """The report lists the first ones and counts all of them; the file holds all rows, those of one person next to each other."""
    rows = [list(map(str, r)) for r in twice(n=100, again=26)]
    rows += [[str(i), rows[40][1].upper(), rows[40][2], ""] for i in range(127, 187)]  # one person sixty times more
    write_csv(folder, "customers", ["customer_id", "full_name", "email", "phone"], rows)
    p = profile(folder, rows_out=tmp_path / "rows")
    jsonschema.validate(p.data, schema())
    r = _dups(p)
    assert (r["group_count"], len(r["groups"]), r["duplicate_rows"], p.data["summary"]["duplicate_groups"]) == (27, 20, 86, 27)
    assert (r["groups"][0]["rows"], len(r["groups"][0]["keys"]), len(r["groups"][0]["values"])) == (61, 61, 10)
    assert r["sql"].startswith("-- the first 20 of 27 groups, at most 50 rows of a group\nSELECT CASE\n    WHEN customer_id IN ('41', '127', '128', ")
    assert "    WHEN customer_id IN ('11', '101') THEN 2\n" in r["sql"] and r["sql"].endswith("ORDER BY 1, customer_id;")
    assert "keys 41, 127, 128, 129, 130, 131, 132, 133, 134, 135 and 51 more rows; 11, 101; 12, 102" in p.markdown()
    file, = (tmp_path / "rows").glob("*duplicates*.csv")
    got = [(x["group_no"], x["customer_id"], x["email"]) for x in csv.DictReader(file.open(encoding="utf-8-sig"))]
    assert len(got) == 113 and got[0] == ("1", "41", rows[40][2]) and got[60:65] == [
        ("1", "186", rows[40][2]), ("2", "11", rows[10][2]), ("2", "101", rows[10][2]), ("3", "12", rows[11][2]), ("3", "102", rows[11][2])]


def test_people_who_write_more_than_once(folder):
    """In a table of what people said, the same person belongs in many rows. A remark here and there in a list of people is another thing."""
    buyers = twice(n=100, again=0)
    said = lambda i: f"{['My order', 'The chair', 'The parcel'][i % 3]} number {i * 37 % 1000} {['came late', 'is fine', 'is broken', 'was lost'][i % 4]}"
    write_csv(folder, "feedback", ["id", "name", "email", "stars", "comment", "created_at"], [
        [str(i), *buyers[i * i % 100][1:3], str(i % 5 + 1), said(i), f"2025-01-{i % 28 + 1:02d}"] for i in range(1, 301)])
    write_csv(folder, "sheet1", ["id", "name", "email", "comment"], [[str(i), a, b, said(i) if i % 5 == 0 else ""] for i, a, b, _ in twice()])
    p = profile(folder)
    assert [(r["table"], r["duplicate_rows"]) for r in p.data["duplicates"]] == [("sheet1", 6)]
    [note] = [w for t in p.data["tables"] for w in t["warnings"]]
    assert note.startswith("Not searched for duplicates: of ") and "differ in comment. So the rows are about something" in note


def test_an_address_written_in_another_way(folder):
    """A list with any name: the people in it twice have an address and a street that are written in other words, but they are the same."""
    ways = [("{n} Mill Road, Apt 4", "Mill Rd {n}"), ("Hauptstr. {n}", "Hauptstrasse {n}"), ("{n} High St", "{n}, High Street, 2nd floor")]
    rows = [[str(i), a, b, ways[i % 3][0].format(n=i + 200), f"Lindenstr. {i}"] for i, a, b, _ in twice(again=0)]
    rows += [[str(100 + i), a, b, ways[i % 3][1].format(n=i + 200), f"Lindenstrasse {i}"] for i, a, b, _ in twice(again=0)[10:20] for i in [int(b[1:-12])]]
    write_csv(folder, "sheet1", ["nr", "name", "email", "address", "Strasse"], rows)
    [r] = profile(folder).data["duplicates"]
    assert r["duplicate_rows"] == 10


def test_the_contact_person_of_a_company(folder):
    """The company is entered twice, with another person to ask for; and one person is the contact of several companies."""
    r = random.Random(8)
    words = "Nordlys Fjord Birch Copper Harbor Maple Quartz Raven Saffron Tundra Violet Willow".split()
    firms = [f"{a} {b} {c}" for a in words for b in words if a != b for c in ("Foods",)][:90]
    rows = [[str(i), f, " ".join(PEOPLE[i % 100]), f"+47 22 33 {i:04d}"] for i, f in enumerate(firms, 1)]
    rows += [[str(90 + k), rows[10 + k][1] + "s", " ".join(PEOPLE[60 + k]), rows[10 + k][3]] for k in range(1, 6)]
    rows += [[str(95 + k), f"{r.choice(words)} Steel {k}", rows[40][2], rows[40][3]] for k in range(1, 4)]  # one owner
    write_csv(folder, "suppliers", ["supplier_id", "company_name", "contact_name", "phone"], rows)
    write_csv(folder, "contacts", ["contact_id", "contact_name", "company", "phone"], [[a, c, b, d] for a, b, c, d in rows[:90]] + [
        [str(90 + k), rows[10 + k][2][:-1], rows[10 + k][1], rows[10 + k][3]] for k in range(1, 6)])
    p = profile(folder)
    r = _dups(p, "suppliers")
    assert r["duplicate_rows"] == 5 and r["columns"] == ["company_name", "phone"] and "the same company entered more than once" in r["summary"]
    r = _dups(p, "contacts")
    assert r["duplicate_rows"] == 5 and r["columns"] == ["contact_name", "phone"] and "the same person" in r["summary"]
    # three people of each company, who share its phone number: the rows are the people, and nobody is there twice
    several = [[str(i), firms[i // 3], " ".join(PEOPLE[i]), f"+47 22 33 {i // 3:04d}"] for i in range(90)]
    write_csv(folder, "suppliers", ["supplier_id", "company_name", "contact_name", "phone"], several)
    assert _dups(profile(folder), "suppliers") is None


def firms(n=60):
    words = "Nordlys Fjord Birch Copper Harbor Maple Quartz Raven Saffron Tundra Violet Willow".split()
    names = [f"{a} {b}" for a in words for b in words if a != b][:n]
    return [[f"{a} {['Trading', 'Kitchen', 'House'][i % 3]}", f"+47 22 33 {i:04d}", f"{i} Harbour Street", ["Oslo", "Bergen", "Molde"][i % 3]] for i, a in enumerate(names, 1)]


@pytest.mark.parametrize("table, thing", [("suppliers", "company"), ("accounts", "company"), ("tbl_vendor_master", "company"), ("publishers_2025", "company"),
                                          ("partner_hotels", "hotel"), ("Schools", "school"), ("stores", "store")])
def test_a_table_of_companies_or_places_with_a_column_that_is_just_called_name(folder, table, thing):
    rows = firms()
    rows += [[rows[10 + k][0] + "s", *rows[10 + k][1:]] for k in range(4)]
    write_csv(folder, table, ["id", "name", "phone", "address", "city"], [[str(i), *r] for i, r in enumerate(rows, 1)])
    r = _dups(profile(folder), table)
    assert r["duplicate_rows"] == 4 and r["confidence"] == "high" and f"the same {thing} entered more than once (4 extra rows)" in r["summary"]


def test_the_shops_of_a_chain_are_no_duplicates(folder):
    """One name and one phone number for all of them, in different towns or streets; Hall A and Hall B; and the same shop once more."""
    chains = [[r[0], r[1], f"{k} {street}", town] for r in firms(12) for k, (street, town) in enumerate(
        [("Main Street", "Oslo"), ("Main Street", "Bergen"), ("Mill Road", "Oslo"), ("High Street", "Molde")], 1)]
    head = ["name", "phone", "address", "city"]
    write_csv(folder, "shops", ["shop_id", *head], [[str(i), *r] for i, r in enumerate(chains, 1)])
    write_csv(folder, "stores", ["store_id", "name", "phone", "city"], [[str(i), r[0], r[1], f"{r[3]} {i}"] for i, r in enumerate(chains, 1)])
    write_csv(folder, "venues", ["venue_id", *head], [[str(i), f"{r[0]} Hall {'AB'[i % 2]}", *r[1:]] for i, r in enumerate([x for r in firms(30) for x in (r, r)], 1)])
    assert profile(folder).data["duplicates"] == []
    chains.append([chains[5][0].lower(), chains[5][1].replace(" ", ""), chains[5][2].replace("Street", "St."), chains[5][3]])
    write_csv(folder, "shops", ["shop_id", *head], [[str(i), *r] for i, r in enumerate(chains, 1)])
    [r] = profile(folder).data["duplicates"]
    assert (r["table"], r["duplicate_rows"], r["groups"][0]["keys"]) == ("shops", 1, ["6", "49"])


def test_the_legal_form_of_a_company_does_not_count(folder):
    """Ltd, Limited and nothing at all; but Fjord Steel and Fjord Foods with one phone number are two companies."""
    rows = [[f"{r[0]} Ltd", *r[1:]] for r in firms()]
    for k, form in enumerate(["Limited", "", "Inc.", "A/S", "GmbH & Co. KG"], 10):
        rows.append([f"{rows[k][0][:-4]} {form}".strip(), *rows[k][1:]])
    rows += [["Fjord Steel AS", "+47 99 88 7777", "1 Dock Road", "Oslo"], ["Fjord Foods AS", "+47 99 88 7777", "1 Dock Road", "Oslo"]]
    write_csv(folder, "suppliers", ["supplier_id", "supplier_name", "phone", "address", "city"], [[str(i), *r] for i, r in enumerate(rows, 1)])
    r = _dups(profile(folder), "suppliers")
    assert r["duplicate_rows"] == 5 and sorted(g["keys"] for g in r["groups"]) == [[str(11 + k), str(61 + k)] for k in range(5)]
    # customers can be companies or people: Maria Sa and Maria Co, who share a phone number, are two
    rows = rows[:62] + [["Maria Sa", "+47 99 88 1111", "2 Dock Road", "Oslo"], ["Maria Co", "+47 99 88 1111", "2 Dock Road", "Oslo"]]
    write_csv(folder, "customers", ["customer_id", "name", "phone", "address", "city"], [[str(i), *r] for i, r in enumerate(rows, 1)])
    r = _dups(profile(folder), "customers")
    assert sorted(g["keys"] for g in r["groups"]) == [["11", "61"], ["12", "62"]]


def test_a_middle_name_in_one_of_two_rows(folder):
    """With the same e-mail address or phone number. Not for a mother and a daughter (Maria Berg, Anna Maria Berg), and an address alone is not enough."""
    rows = [[str(i), " ".join(PEOPLE[i]), f"p{i}@mailbox.net", f"+47 912 34 {i:03d}", f"{i} Mill Road"] for i in range(1, 91)]
    more = [("Anna Maria Dahl", 1), ("Bjorn Dahl Hansen", 11), ("Carla Falk Moreno Garcia", 23), ("Berg Hanna Sofie", 70), ("Marie Anna Wall", 9), ("Erik Jonas Holm", 44)]
    assert [rows[k - 1][1] for _, k in more] == ["Anna Dahl", "Bjorn Dahl", "Carla Falk", "Hanna Berg", "Anna Wall", "Erik Holm"]
    for n, (name, k) in enumerate(more, 91):
        rows.append([str(n), name, rows[k - 1][2] if n % 2 else "", rows[k - 1][3] if not n % 2 else "", rows[k - 1][4]])
    rows[-1][2:4] = ["", ""]  # only the address
    write_csv(folder, "people", ["person_id", "full_name", "email", "phone", "address"], rows)
    r = _dups(profile(folder), "people")
    high = {tuple(g["keys"]): g["matched"][0] for g in r["groups"] if g["confidence"] == "high"}
    assert high == dict.fromkeys([("1", "91"), ("11", "92"), ("23", "93")], "names the same but for a name that only one of them has")


def test_names_in_other_alphabets(folder):
    """Another spelling, a middle name and an initial, with the same phone number; and different people who share one."""
    first = "\u0418\u0432\u0430\u043d \u041e\u043b\u0435\u0433 \u041d\u0438\u043d\u0430 \u041f\u0435\u0442\u0440 \u0410\u043d\u043d\u0430 \u042e\u0440\u0438\u0439".split()  # Ivan Oleg Nina Petr Anna Yuri
    last = "\u0412\u043e\u043b\u043a\u043e\u0432 \u041b\u0435\u0431\u0435\u0434\u0435\u0432 \u041c\u043e\u0440\u043e\u0437 \u0421\u043e\u0440\u043e\u043a\u0438\u043d".split()
    names = [f"{a} {b}" for a in first for b in last]
    rows = [[str(i), n, f"+7 912 345 {i:04d}"] for i, n in enumerate(names, 1)]
    rows += [["25", names[0][:-1], rows[0][2]], ["26", f"{first[1]} {first[0]} {last[0]}", rows[4][2]], ["27", f"{first[2][0]}. {last[3]}", rows[11][2]],
             ["28", f"{first[3]} {last[1]}", rows[12][2]], ["29", "\u738b\u660e", "+86 10 5555 0101"], ["30", "\u738b\u660e", "+86 (10) 5555 0101"],
             ["31", "\u674e\u660e", "+86 10 5555 0101"]]
    write_csv(folder, "patients", ["patient_id", "patient_name", "phone"], rows)
    r = _dups(profile(folder), "patients")
    assert sorted((g["keys"] for g in r["groups"]), key=lambda k: int(k[0])) == [["1", "25"], ["5", "26"], ["12", "27"], ["29", "30"]]


def test_two_swapped_letters_are_one_slip(folder):
    rows = [[str(i), " ".join(PEOPLE[i]), f"p{i}@mailbox.net"] for i in range(1, 91)]
    rows += [["91", "Anan Dahl", "p1@mailbox.net"], ["92", "Gsutav Hlom", "p64@mailbox.net"], ["93", "Carla Dahl", "p23@mailbox.net"]]
    assert (rows[63][1], rows[22][1]) == ("Gustav Holm", "Carla Falk")
    write_csv(folder, "people", ["person_id", "full_name", "email"], rows)
    assert sorted(g["keys"] for g in _dups(profile(folder), "people")["groups"]) == [["1", "91"], ["64", "92"]]


def test_parts_of_one_organisation_are_no_duplicates(folder):
    """One switchboard for all of them."""
    parts = [("North", "South"), ("I", "II"), ("Boys", "Girls"), ("A", "B"), ("Upper", "Lower")]
    rows = [[f"{r[0].split()[0]} {r[0].split()[1]} School {p}", r[1], r[3]] for i, r in enumerate(firms()) for p in parts[i % 5]]
    write_csv(folder, "schools", ["school_id", "name", "phone", "city"], [[str(i), *r] for i, r in enumerate(rows, 1)])
    assert profile(folder).data["duplicates"] == []


def test_the_owner_of_a_company_is_not_compared(folder):
    """Somebody who owns two companies has not been entered twice."""
    rows = [[str(i), r[0], " ".join(PEOPLE[i % 50]), f"+47 91 00 {i % 50:04d}"] for i, r in enumerate(firms(), 1)]
    write_csv(folder, "accounts", ["account_id", "account_name", "owner_name", "phone"], rows)
    assert profile(folder).data["duplicates"] == []


def test_books_awards_players_and_houses_are_no_duplicates(folder):
    """One person in many rows: what makes them differ is a title, a year, the season, the house or the doctor, and the note says so."""
    r = random.Random(5)
    words = "silver river stone garden winter light north wind paper house glass road night summer field letter".split()
    who = [(" ".join(PEOPLE[i]), f"p{i}@mailbox.net", f"19{50 + i % 50}-0{i % 9 + 1}-1{i % 10}") for i in range(40) for _ in range(i % 5 + 1)]
    r.shuffle(who)
    n = {}  # how often this person was there before
    turn = [n.update({a: n.get(a, -1) + 1}) or n[a] for a, *_ in who]
    differ = {
        "books": ("title", ["title", "author", "author_email"], [[" ".join(r.sample(words, 4)).title(), a, b] for a, b, _ in who]),
        "awards": ("year", ["year", "award", "name", "birth_date"], [[1920 + i, "Best actor", a, c] for i, (a, _, c) in enumerate(who)]),
        "players": ("season", ["player_name", "birth_date", "season", "goals"], [[a, c, 2015 + k, r.randint(0, 9)] for (a, _, c), k in zip(who, turn)]),
        "houses": ("address", ["address", "owner_name", "owner_email"], [[f"{r.randint(1, 99)} {r.choice(words)} street", a, b] for a, b, _ in who]),
        "treatments": ("doctor", ["patient", "doctor", "email"], [[a, " ".join(PEOPLE[50 + 7 * k]), b] for (a, b, _), k in zip(who, turn)])}
    for name, (_, head, rows) in differ.items():
        write_csv(folder, name, ["nr", *head], [[str(i), *row] for i, row in enumerate(rows, 1)])
    p = profile(folder)
    assert p.data["duplicates"] == []
    for t in p.data["tables"]:
        [note] = [w for w in t["warnings"] if w.startswith("Not searched for duplicates: of 160 pairs of rows with the same person, ")]
        assert f"differ in {differ[t['name']][0]}. So the rows are about something a person can have several of" in note, note


def test_a_birth_date_that_is_no_date_confirms_nothing(tmp_path):
    con = sqlite3.connect(tmp_path / "t.sqlite")
    con.execute("CREATE TABLE people (person_id INTEGER PRIMARY KEY, full_name TEXT, birth_date TEXT)")
    for i in range(1, 101):
        f, l = _person(i)
        con.execute("INSERT INTO people VALUES (?, ?, ?)", (i, f"{f} {l}", f"19{50 + i % 50}-{i % 12 + 1:02d}-{i % 28 + 1:02d}"))
    f3, l3 = _person(3)
    f4, l4 = _person(4)
    con.executemany("INSERT INTO people VALUES (?, ?, ?)", [
        (101, f"{f3} {l3}", "1953-04-04"), (102, "Nora Quist", "not known"), (103, "Nora Quist", "not known"),
        (104, "Omar Reyes", "0000-00-00"), (105, "Omar Reyes", "0000-00-00"), (106, f"{f4} {l4}", "1999-01-01")])
    con.commit()
    con.close()
    r = _dups(profile(tmp_path / "t.sqlite"), "people")
    assert [g["keys"] for g in r["groups"]] == [["3", "101"]] or [g["keys"] for g in r["groups"]] == [[3, 101]]
