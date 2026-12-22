"""Possible duplicates, the same person or company entered more than once. Planted duplicates must be
found; look-alikes that are different people or companies must not be."""

import itertools

import jsonschema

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
