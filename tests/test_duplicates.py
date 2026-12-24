"""Possible duplicates, the same person or company entered more than once. Planted duplicates must be
found; look-alikes that are different people or companies must not be."""

import itertools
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
    write_csv(folder, "people", ["person_id", "full_name", "email", "phone", "address"], people)
    [r] = profile(folder).data["duplicates"]
    assert sorted(sorted(map(str, g["keys"])) for g in r["groups"] if g["confidence"] == "high") == [
        ["1", "101"], ["102", "2"]]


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
