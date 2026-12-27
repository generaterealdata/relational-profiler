"""Personal data: shown by default, with a notice; left out of every output with mask_pii. Passwords and keys: never shown."""

import csv
import datetime as dt
import sqlite3

import jsonschema
import pytest

from relational_profiler import explore, profile, write_docs
from relational_profiler.cli import main
from relational_profiler.pii import is_secret

from conftest import write_csv
from test_result import schema

FIRST = ["Alice", "Bruno", "Chen", "Dalia", "Emeka", "Freya", "Goran", "Hana", "Ivan", "Julia"]
LAST = ["Moreau", "Okafor", "Lindqvist", "Tanaka", "Silva", "Novak", "Haddad", "Kowalski", "Rossi", "Byrne"]
# test card numbers that pass the Luhn check
CARDS = ["4111111111111111", "5500005555555559", "4012888888881881", "378282246310005", "6011111111111117"]


def people(folder, domain="mailbox.org"):
    rows = []
    for i in range(1, 21):
        rows.append([str(i), f"{FIRST[i % 10]} {LAST[(i * 3) % 10]}", f"{FIRST[i % 10].lower()}{i}@{domain}",
                     f"+44 20 7946 {i:04d}", f"{100 + i:03d}-{10 + i:02d}-{1000 + i:04d}", CARDS[i % 5],
                     f"10.0.{i}.{i * 2}", f"19{70 + i % 30}-0{1 + i % 9}-1{i % 10}", f"{i} Baker Street",
                     f"***-**-{1000 + i}", f"{9000000000000000 + i * 7}", f"{48000 + i}"])
    write_csv(folder, "users", ["user_id", "full_name", "email", "phone", "ssn", "card_number", "ip_address",
                                "date_of_birth", "address", "tax_id", "order_ref", "account_no"], rows)
    write_csv(folder, "products", ["product_id", "name"], [[str(i), f"Garden Hose {i}"] for i in range(1, 11)])
    # sessions: its only unique column is the IP address, so that is its key; user 99 does not exist
    write_csv(folder, "sessions", ["ip", "user_id"],
              [[f"192.168.1.{i}", str(99 if i == 3 else i % 20 + 1)] for i in range(1, 31)])
    return folder


def flags(p):
    return {(t["name"], c["name"]): c["personal_data"] for t in p.data["tables"] for c in t["columns"]
            if c["personal_data"]}


def test_kinds_and_confidence(folder):
    p = profile(people(folder))
    jsonschema.validate(p.data, schema())
    f = flags(p)
    got = {k: (v["kind"], v["confidence"]) for k, v in f.items()}
    assert got[("users", "full_name")] == ("person_name", "high")
    assert got[("users", "email")] == ("email", "high")
    assert got[("users", "phone")] == ("phone", "high")
    assert got[("users", "ssn")] == ("national_id", "high")
    assert got[("users", "card_number")] == ("card_number", "high")
    assert got[("users", "ip_address")] == ("ip_address", "high")
    assert got[("users", "date_of_birth")] == ("date_of_birth", "high")
    assert got[("users", "address")] == ("address", "high")
    assert got[("users", "tax_id")] == ("national_id", "low")  # masked: the name says so, the values do not
    assert got[("sessions", "ip")] == ("ip_address", "high")
    # not personal: plain numbers are not phones, 16 digits that fail Luhn are not cards, product names are not
    # people's names
    for col in (("users", "order_ref"), ("users", "account_no"), ("users", "user_id"), ("products", "name")):
        assert col not in f, col
    assert p.data["summary"]["personal_data_columns"] == 10 and p.data["summary"]["personal_data_real"] == 9
    kinds = {(x["table"], x["kind"]) for x in p.data["findings"] if x["kind"].startswith("pii")}
    assert ("users", "pii") in kinds and ("users", "pii_possible") in kinds


def digits(n, length=4):
    return f"{n:0{length}d}"


NOT_PHONES = {  # name -> one value for each row
    "order_number": lambda i: f"2025-{48213 + i * 7}",
    "isbn": lambda i: f"978-3-161-{14841 + i}-{i % 10}",
    "zip4": lambda i: f"{12345 + i * 31}-{6789 - i * 13}",
    "part_no": lambda i: f"{123 + i}-{4567 + i * 17}",
    "period": lambda i: f"{1990 + i % 30}-{1995 + i % 30}",
    "time_slot": lambda i: f"{8 + i % 9:02d}.00-{10 + i % 9:02d}.30",
    "invoice": lambda i: f"2025 {123456 + i}",
    "clock": lambda i: f"{i % 24:02d}:{i % 60:02d}:00",  # not an IP address either
    "network_card": lambda i: f"00:1b:44:11:3a:{i:02x}",
    "ledger_code": lambda i: f"0012-{100000 + i * 3}",  # a leading 0, but one fixed layout
    "account_ref": lambda i: f"{10 + i}-{1000 + i}-{100000 + i * 3}",
    "version": lambda i: f"{i % 4}.{i % 10}.{i}",
}


def phone_table(folder, columns, n=60):
    write_csv(folder, "things", ["thing_id", *columns], [[str(i), *(f(i) for f in columns.values())] for i in range(1, n + 1)])


def test_numbers_and_codes_are_not_phones(folder):
    phone_table(folder, NOT_PHONES)
    assert flags(profile(folder)) == {}


def test_text_dates_are_not_phones(tmp_path):
    """Dates that stay text: next to values that are not dates, or because a declared link compares the text."""
    con = sqlite3.connect(tmp_path / "t.sqlite")
    con.executescript("CREATE TABLE days (day TEXT PRIMARY KEY, german TEXT, seen TEXT);"
                      "CREATE TABLE sales (sale_id INTEGER PRIMARY KEY, german TEXT REFERENCES days(german));")
    for i in range(1, 29):
        con.execute("INSERT INTO days VALUES (?, ?, ?)", (f"2025-03-{i:02d}", f"{i:02d}.03.2025", "soon" if i == 5 else f"{i:02d}.03.2025"))
    con.execute("INSERT INTO days VALUES ('closed', NULL, NULL)")
    con.commit()
    con.close()
    p = profile(tmp_path / "t.sqlite")
    types = {(t["name"], c["name"]): c["type"] for t in p.data["tables"] for c in t["columns"]}
    assert types[("days", "day")] == types[("days", "seen")] == types[("days", "german")] == "text", types
    assert flags(p) == {}


def test_phones_without_a_phone_name(folder):
    """A plus sign, an area code in brackets, or a layout only phone numbers have."""
    phone_table(folder, {
        "reach_1": lambda i: f"+44 20 7946 {digits(i)}",
        "reach_2": lambda i: f"(212) 555-{digits(i)}",
        "reach_3": lambda i: f"212-555-{digits(i)}",
        "reach_4": lambda i: f"020 7946 {digits(i)}" if i % 2 else f"0161 496 {digits(i)}",
        "reach_5": lambda i: f"01 23 45 67 {i:02d}"})
    assert {c: (v["kind"], v["confidence"]) for (_, c), v in flags(profile(folder)).items()} == \
        {f"reach_{n}": ("phone", "medium") for n in range(1, 6)}


def test_columns_named_phone_work_as_before(folder):
    """The name says it, so any way of writing the number will do."""
    local = {"phone": lambda i: f"555-{1000 + i}", "mobile": lambda i: f"212-55{i:02d}", "tel": lambda i: f"{40000 + i} {200 + i}",
             "fax_number": lambda i: f"030.{100000 + i}", "home_phone": lambda i: f"2025-{48213 + i}"}
    phone_table(folder, local)
    assert {c: (v["kind"], v["confidence"]) for (_, c), v in flags(profile(folder)).items()} == {c: ("phone", "high") for c in local}


def test_false_phones_are_not_masked(folder):
    phone_table(folder, {**NOT_PHONES, "mobile": lambda i: f"+44 20 7946 {digits(i)}"})
    p = profile(folder, mask_pii=True)
    cols = {c["name"]: c for c in p.data["tables"][0]["columns"]}
    assert [n for n, c in cols.items() if c["values_hidden"]] == ["mobile"]
    assert "2025-48220" in p.to_json() and "+44 20 7946" not in p.to_json()


# ---------------------------------------------------------------- people's names

def full(i):
    return f"{FIRST[i % 10]} {LAST[(i * 3) % 10]}"


@pytest.mark.parametrize("word", ["doctor", "patient", "student", "teacher", "author", "driver", "member", "guest", "customer",
                                  "employee", "physician", "nurse", "instructor", "manager", "agent", "tenant", "player",
                                  "participant", "recipient", "sender"])
def test_person_word_name_in_any_table(folder, word):
    write_csv(folder, "records", ["record_id", f"{word}_name", f"{word.title()}Name"],
              [[str(i), full(i), ("Dr. " if i % 3 else "") + full(i + 1)] for i in range(1, 41)])
    f = flags(profile(folder))
    assert {c: v["kind"] for (_, c), v in f.items()} == {f"{word}_name": "person_name", f"{word.title()}Name": "person_name"}
    assert all(v["confidence"] in ("high", "medium") for v in f.values())


def test_a_word_for_a_person_and_names_as_values(folder):
    """patient, attending_doctor: without _name behind it, nearly all of many different values must be written like full names."""
    def name(i):
        return f"{FIRST[i % 10]} {LAST[i // 10 % 10]}"

    towns, teams = ["Boston", "Denver", "Toronto", "Oslo"], ["Red Sox", "Blue Jays", "Lions"]
    names = {"patient": name, "attending_doctor": lambda i: f"Dr. {name(i + 7)}", "Customer": name, "teacher2": name}
    others = {"student": lambda i: ["Full Time", "Part Time", "On Leave"][i % 3], "visitor": lambda i: f"{towns[i % 4]} {teams[i % 3]}",
              "member": lambda i: ["Norway", "Costa Rica", "Chile", "Peru", "Ghana", "Kenya", "Nepal", "Qatar", "Malta", "Fiji", "Mali"][i % 11],
              "last_customer": lambda i: f"C-{i}", "employee": lambda i: f"{LAST[i % 10]} {['Ltd', 'Group'][i % 2]} {i}"}
    phone_table(folder, {**names, **others})
    p = profile(folder)
    assert {c: (f["kind"], f["confidence"]) for (_, c), f in flags(p).items()} == dict.fromkeys(names, ("person_name", "high"))
    hidden = {c["name"] for c in profile(folder, mask_pii=True).data["tables"][0]["columns"] if c["values_hidden"]}
    assert hidden == set(names)


PERSONS = [f"{a} {b}" for b in LAST for a in ("Anna", "Ben", "Carlos", "Dmitri", "Elena", "Fatima", "Giovanni", "Hiroshi", "Ingrid", "Jo\u00e3o", "Lars", "Vendela")]


def person(i):
    return PERSONS[i * 7 % len(PERSONS)]


def test_names_of_people_in_a_column_with_any_name(folder):
    """Nearly all values are written like full names, and many of them have a usual first name in them."""
    names = {"buyer": person, "created_by": person, "Kunde": lambda i: ", ".join(reversed(person(i).split())), "signed": lambda i: f"Dr. {person(i)}",
             "column_17": lambda i: person(i).upper()}
    things = {
        "capital": "San Salvador;Buenos Aires;Addis Ababa;Kuala Lumpur;Port Louis;Santo Domingo;New Delhi;Abu Dhabi;San Jose;Mexico City;Panama City;Phnom Penh",
        "car": "Aston Martin;Alfa Romeo;Land Rover;Rolls Royce;Mercedes Benz;Great Wall;General Motors;Lynk Co;Austin Healey;De Tomaso;Hispano Suiza",
        "stage": "In Transit;Not Started;On Hold;Ready To Ship;In Review;Sent Back;Under Way;Left Behind;Paid Out;Picked Up;Signed Off",
        "dish": "Caesar Salad;Peach Melba;Beef Wellington;Apple Pie;Green Curry;Pad Thai;Fish Soup;Lemon Tart;Rice Pudding;Onion Rings;Garlic Bread",
        "area": "Costa Rica;Sierra Leone;Sri Lanka;Saudi Arabia;South Africa;El Salvador;Puerto Rico;Cape Verde;New Zealand;Hong Kong;North Macedonia"}
    others = {c: (lambda i, some=v.split(";"): some[i % len(some)]) for c, v in things.items()}
    others |= {c: person for c in ("city", "Birthplace_City", "product", "team_name", "brand", "school", "song", "supplier", "ship")}  # called after a person
    phone_table(folder, {**names, **others}, 100)
    p = profile(folder)
    assert {c: (f["kind"], f["confidence"]) for (_, c), f in flags(p).items()} == dict.fromkeys(names, ("person_name", "medium"))
    assert flags(p)[("things", "buyer")]["reasons"] == ["100% of the values look like people's names", "many of them have a usual first name in them"]
    assert {c["name"] for c in profile(folder, mask_pii=True).data["tables"][0]["columns"] if c["values_hidden"]} == set(names)


def test_the_names_of_hotels_and_suppliers(folder):
    """Some hotels are called like people, and they have an e-mail address, too. But suppliers can be people."""
    first = "Victoria Florence Savoy Bristol Regent Plaza Majestic Royal Grand Park Central Imperial Continental Harbour Astoria".split()
    hotels = [f"{a} {b}" for b in "Palace Lodge Garden Manor Court Heights Terrace Residence".split() for a in first]
    people = [f"{a} {b}" for b in "Berg Dahl Eklund Falk Holm Lind Nilsson Strand".split() for a in "Anna Erik Fatima Hanna Ivan Julia Karl Lena Maria Omar Petra Ravi Sofia Tomas Vera".split()]
    for table, names in (("hotels", hotels), ("projects", hotels), ("export", hotels), ("suppliers", people), ("sheet1", people)):
        write_csv(folder, table, ["id", "name", "email"], [[str(i), n, f"info{i}@mailbox.net"] for i, n in enumerate(names, 1)])
    p = profile(folder)
    found = {t["name"]: c.get("personal_data") for t in p.data["tables"] for c in t["columns"] if c["name"] == "name"}
    assert {t for t, x in found.items() if x} == {"suppliers", "sheet1"}
    assert {(x["kind"], x["confidence"], x["reasons"][1]) for x in found.values() if x} == {("person_name", "medium", "many of them have a usual first name in them")}


def test_a_few_names_in_a_large_table(folder, monkeypatch):
    """Only a part of very many values is looked at, but never of a column that has only a few names in it."""
    import relational_profiler.pii as pii

    write_csv(folder, "sales", ["sale_id", "seller", "buyer", "remark"],
              [[str(i), PERSONS[i % 12], f"{person(i)} {LAST[i // 121]}", f"Word {chr(65 + i % 26)}x{chr(97 + i // 26 % 26)}"] for i in range(1, 1201)])
    for most in (200_000, 60):
        monkeypatch.setattr(pii, "VALUES_LOOKED_AT", most)
        assert set(flags(profile(folder))) == {("sales", "seller"), ("sales", "buyer")}


def test_names_in_other_letters(folder):
    """In a column called after people. The first names that are known are in Latin letters."""
    russian = [f"{a} {b}" for a in ("\u0418\u0432\u0430\u043d", "\u0410\u043d\u043d\u0430", "\u041f\u0435\u0442\u0440") for b in ("\u041f\u0435\u0442\u0440\u043e\u0432", "\u041e\u0440\u043b\u043e\u0432", "\u041a\u0438\u043c", "\u0411\u0435\u043b\u043e\u0432")]
    chinese = [a + b for a in "\u738b\u674e\u5f20\u5218\u9648" for b in "\u4f1f\u82b3\u5a1c\u654f"]
    write_csv(folder, "visits", ["visit_id", "patient", "teacher", "town"], [[str(i), russian[i % 12], chinese[i % 20], chinese[i % 19]] for i in range(1, 81)])
    assert {c: f["kind"] for (_, c), f in flags(profile(folder)).items()} == {"patient": "person_name", "teacher": "person_name"}


def test_tables_that_are_read_together(folder, monkeypatch):
    """Small tables are read in one query: each column keeps its own shares, however the tables are put together."""
    import relational_profiler.pii as pii

    write_csv(folder, "a", ["a_id", "town", "email", "buyer"], [[str(i), f"Town {i % 9}", f"p{i}@mailbox.org", person(i)] for i in range(1, 41)])
    write_csv(folder, "b", ["b_id", "ip", "colour"], [[str(i), f"10.0.0.{i}", ["red", "blue"][i % 2]] for i in range(1, 61)])
    write_csv(folder, "c", ["c_id", "doctor_name", "street", "seller"], [[str(i), f"Dr. {person(i)}", f"{i} Baker Street", PERSONS[i % 12]] for i in range(1, 81)])
    want = {("a", "email"): "email", ("a", "buyer"): "person_name", ("b", "ip"): "ip_address", ("c", "doctor_name"): "person_name", ("c", "street"): "address",
            ("c", "seller"): "person_name"}
    found = []
    for most in (1_000_000, 300, 1):
        monkeypatch.setattr(pii, "READ_TOGETHER", most)
        found.append(flags(profile(folder)))
        assert {k: f["kind"] for k, f in found[-1].items()} == want, most
    assert found[0] == found[1] == found[2] and found[0][("a", "email")]["share"] == 1


def test_the_column_name_next_to_an_e_mail_address(folder):
    """A table that is not called after people: another column that only people have says what the names are."""
    write_csv(folder, "export", ["nr", "name", "email"], [[str(i), f"{FIRST[i % 10]} {LAST[i // 10 % 10]}", f"p{i}@mailbox.org"] for i in range(1, 61)])
    write_csv(folder, "sheet1", ["nr", "name", "email"], [[str(i), f"{LAST[i % 10]} {['Foods', 'Steel', 'Paper'][i % 3]} Ltd", f"c{i}@mailbox.org"] for i in range(1, 61)])
    write_csv(folder, "sheet2", ["nr", "name"], [[str(i), f"{LAST[i % 10]} {['Valley', 'Bridge', 'Point'][i % 3]}"] for i in range(1, 61)])
    assert {k: f["kind"] for k, f in flags(profile(folder)).items()} == {("export", "name"): "person_name", ("export", "email"): "email", ("sheet1", "email"): "email"}


def test_names_of_things_are_not_people(folder):
    """Two capitalised words are not enough: the column must be about a person."""
    kinds = {"product_name": lambda i: f"Garden {LAST[i % 10]}", "supplier_name": full, "company_name": full, "city_name": full,
             "team_name": full, "file_name": full, "project_name": full, "brand_name": full,
             "tenant_name": lambda i: f"{LAST[i % 10]} {['Ltd', 'Group', 'Foods'][i % 3]}",  # a person word, but companies
             "agent_name": lambda i: f"{['north', 'south'][i % 2]}-bot-{i}"}
    write_csv(folder, "records", ["record_id", *kinds], [[str(i), *(f(i) for f in kinds.values())] for i in range(1, 41)])
    assert flags(profile(folder)) == {}


def test_names_of_people_are_masked_everywhere(folder, tmp_path, capsys):
    write_csv(folder, "doctors", ["doctor_id", "doctor_name"], [[str(i), f"Dr. {full(i)}"] for i in range(1, 21)])
    write_csv(folder, "appointments", ["appointment_id", "doctor_id", "patient_name", "room"],
              [[str(i), str(i % 20 + 1), full(i * 7), f"Room {i % 5}"] for i in range(1, 101)])
    assert set(flags(profile(folder))) == {("doctors", "doctor_name"), ("appointments", "patient_name")}
    for name, text in everything(folder, tmp_path, capsys, "--mask-pii", mask_pii=True).items():
        for person in (*FIRST, *LAST):
            assert person not in text, (name, person)


PERSONAL = ["Alice", "Moreau", "@mailbox.org", "+44 20 7946", "101-11-1001", "4111111111111111", "10.0.1.2", "Baker Street",
            "192.168.1.3", "1971-0"]
NOTICE = "Use --mask-pii before you share it."


def everything(folder, out, capsys, *options, **settings):
    """What every command writes and prints for a folder: {output: text}."""
    p = profile(folder, **settings)
    texts = {"json": p.to_json(), "html": p.html(), "markdown": p.markdown(), "mermaid": p.mermaid(), "dbml": p.dbml(),
             "dictionary": p.data_dictionary(), "notebook": p._repr_html_(), "repr": repr(p)}
    x = explore(folder, **settings)
    texts["explore"], texts["explore data"], texts["explore notebook"] = x.html(), str(x.data), x._repr_html_()
    docs = write_docs(folder, out / "docs", format="both", **{"include_values": True, **settings})
    texts.update({f"docs {f.name}": f.read_text(encoding="utf-8") for f in docs.files})
    capsys.readouterr()
    assert main(["profile", str(folder), "--print-only", *options]) == 0
    assert main(["explore", str(folder), "--out", str(out / "x.html"), *options]) == 0
    texts["terminal"] = capsys.readouterr().out
    return texts


def test_values_are_shown_by_default_with_one_notice(folder, tmp_path, capsys):
    texts = everything(people(folder), tmp_path, capsys)
    for name in ("json", "html", "explore", "docs users.html", "docs users.md"):
        assert "4111111111111111" in texts[name], name
    assert "Shows personal data from 10 columns. " + NOTICE in texts["html"]
    for name in ("html", "markdown", "dictionary", "notebook", "explore", "explore notebook", "docs index.html", "docs README.md",
                 "docs users.html", "docs users.md"):
        assert texts[name].count(NOTICE) == 1, name
    for name in ("mermaid", "dbml", "docs products.html"):  # no personal value in them
        assert NOTICE not in texts[name], name
    assert main(["profile", str(folder), "--out", str(tmp_path / "r.html")]) == 0
    assert capsys.readouterr().out.count("Shows personal data from 10 columns. " + NOTICE) == 1


@pytest.mark.parametrize("option, setting", [("--mask-pii", {"mask_pii": True}), ("--no-values", {"include_values": False})])
def test_masked_in_every_output(folder, tmp_path, capsys, option, setting):
    texts = everything(people(folder), tmp_path, capsys, option, **setting)
    for name, text in texts.items():
        for s in (*PERSONAL, NOTICE):
            assert s not in text, (name, s)


def test_masked_columns_say_so(folder):
    p = profile(people(folder), mask_pii=True)
    cols = {(t["name"], c["name"]): c for t in p.data["tables"] for c in t["columns"]}
    email = cols[("users", "email")]
    assert email["top_values"] == [] and email["min"] is None and email["max"] is None
    # the broken link sessions.user_id -> users.user_id is named by its key, the IP address: no row keys shown
    link = {l["id"]: l for l in p.data["links"]}["sessions.user_id -> users.user_id"]
    o = link["health"]["orphans"]
    assert o["rows"] == 1 and o["rows_by_key"] == [] and o["samples"] == []
    assert "Their values are not shown in this report" in p.html()
    assert email["values_hidden"] == "personal data" and p.data["summary"]["personal_data_shown"] == 0
    assert p.data["summary"]["personal_data_columns"] == 10


def test_nothing_that_is_found_depends_on_masking(folder):
    """Findings, links, rules, scores and checks are the same; only the values shown differ."""
    people(folder)
    write_csv(folder, "visits", ["visit_id", "email", "seen_on"],
              [[str(i), "nobody@mailbox.org" if i == 4 else f"{FIRST[i % 10].lower()}{i}@mailbox.org", "1930-01-01"] for i in range(1, 21)])
    write_csv(folder, "contacts", ["contact_id", "full_name", "email", "city", "postcode"],
              [[str(i), f"{FIRST[i % 10]} {LAST[(i * 7) % 10]}", f"c{i if i != 30 else 20}@mailbox.org", "Oslo" if i % 5 else "Moss", f"0{i % 5}50"]
               for i in range(1, 31)])
    checks = [{"unique": "contacts.email"}, {"matches": "users.phone", "pattern": "^\\+47"}, {"newest": "users.date_of_birth", "max_age_days": 9},
              {"one_of": "contacts.full_name", "values": ["Ann Lee"]}]
    shown, masked = (profile(folder, checks=checks, mask_pii=m, generated_at="x") for m in (False, True))
    assert "nobody@mailbox.org" in shown.to_json() and "nobody@mailbox.org" not in masked.to_json()
    a, b = shown.data, masked.data
    assert a["findings"] == b["findings"] and a["warnings"] == b["warnings"] and a["graph"] == b["graph"]
    ours = ("id", "status", "score", "score_parts", "match", "evidence", "guard", "reason", "fits_into", "note")
    assert [{k: l[k] for k in ours} for l in a["links"]] == [{k: l[k] for k in ours} for l in b["links"]]
    values = {"examples", "sql", "worst", "samples", "rows_by_key", "groups", "keys", "values", "key"}
    for part in ("rules", "duplicates", "checks", "date_checks", "totals"):
        assert [{k: v for k, v in r.items() if k not in values} for r in a[part]] == \
            [{k: v for k, v in r.items() if k not in values} for r in b[part]], part
    same = {k: v for k, v in a["summary"].items() if k != "personal_data_shown"}
    assert same == {k: v for k, v in b["summary"].items() if k != "personal_data_shown"}
    for t, u in zip(a["tables"], b["tables"]):
        assert (t["primary_key"], t["key_candidates"], t["warnings"]) == (u["primary_key"], u["key_candidates"], u["warnings"])


# ---------------------------------------------------------------- dates of birth, phone numbers and names, however written

def born(i):
    return dt.date(1950 + i * 7 % 50, i % 12 + 1, i % 28 + 1)


BIRTHS = {  # column -> how the date of row i is written there
    "birth_date": lambda i: "not known" if i == 7 else born(i).isoformat(),
    "date_of_birth": lambda i: "0000-00-00" if i == 7 else born(i).isoformat(),
    "patient_dob": lambda i: f"{i % 12 + 1:02d}/{i % 11 + 1:02d}/{1950 + i % 50}",  # nobody can say which is the month
    "birthdate": lambda i: born(i).strftime("%d.%m.%Y" if i % 2 else "%Y-%m-%d"),
    "dob": lambda i: born(i).strftime("%d-%b-%Y"),
    "dob_2": lambda i: born(i).strftime("%B %d, %Y"),
    "birthday": lambda i: born(i).strftime("%Y%m%d"),  # a whole number in CSV files
    "spouse_dob": lambda i: born(i).strftime("%d/%m/%y"),
}


def test_birth_dates_in_any_form_are_masked_everywhere(folder, tmp_path, capsys):
    write_csv(folder, "patients", ["patient_id", *BIRTHS], [[str(i), *(f(i) for f in BIRTHS.values())] for i in range(1, 61)])
    found = {c: f["kind"] for (_, c), f in flags(profile(folder)).items()}
    assert found == dict.fromkeys(BIRTHS, "date_of_birth")
    values = {f(i) for f in BIRTHS.values() for i in range(1, 61)} - {"not known", "0000-00-00"}
    values |= {f"{int(v):,}" for v in values if v.isdigit()}
    shown = everything(folder, tmp_path, capsys)
    assert any(v in shown["html"] for v in values)
    for name, text in everything(folder, tmp_path, capsys, "--mask-pii", mask_pii=True).items():
        assert not [v for v in values if v in text], name


def typed(tmp_path, columns, n=60):
    """The same rows in SQLite, where a column has a type: whole numbers stay whole numbers and text stays text."""
    con = sqlite3.connect(tmp_path / "typed.sqlite")
    con.execute(f"CREATE TABLE things (thing_id INTEGER PRIMARY KEY, {', '.join(columns)})")
    con.executemany(f"INSERT INTO things VALUES (?{', ?' * len(columns)})", [[i, *(f(i) for f in columns.values())] for i in range(1, n + 1)])
    con.commit()
    con.close()
    return tmp_path / "typed.sqlite"


def test_birth_dates_stored_as_numbers_or_mostly_missing(tmp_path):
    p = profile(typed(tmp_path, {"birth_date INTEGER": lambda i: int(born(i).strftime("%Y%m%d")),
                                 "dob REAL": lambda i: None if i % 5 == 0 else float(born(i).strftime("%Y%m%d")),
                                 "date_of_birth TEXT": lambda i: born(i).isoformat() if i % 4 == 0 else "unknown",
                                 "birth_year INTEGER": lambda i: 1950 + i % 50, "birth_place TEXT": lambda i: LAST[i % 10],
                                 "born TEXT": lambda i: str(1950 + i % 50)}), mask_pii=True)
    assert {c: (f["kind"], f["confidence"]) for (_, c), f in flags(p).items()} == {
        "birth_date": ("date_of_birth", "high"), "dob": ("date_of_birth", "high"), "date_of_birth": ("date_of_birth", "medium")}
    c = next(c for c in p.data["tables"][0]["columns"] if c["name"] == "birth_date")
    assert (c["min"], c["max"], c["mean"], c["histogram"], c["top_values"]) == (None, None, None, None, [])


PHONES = {"phone1": lambda i: f"98765 4{i:04d}", "phone2": lambda i: f"0412 345 {i:03d}", "mobile1": lambda i: f"0412 345 {i:03d}",
          "telephone2": lambda i: f"98765 4{i:04d}", "phoneno": lambda i: f"98765 4{i:04d}", "contact_number": lambda i: f"0412 345 {i:03d}",
          "contact_no": lambda i: f"98765 4{i:04d}", "whatsapp": lambda i: f"98765 4{i:04d}", "home_phone_2": lambda i: f"0412 345 {i:03d}"}


def test_columns_about_a_phone_or_an_email_are_not_personal(folder):
    """phone_type and email_status tell something about the phone and the e-mail, and do not hold them."""
    kinds = {"phone_type": ["mobile", "home", "work"], "email_status": ["sent", "bounced"], "email_verified": ["yes", "no"], "address_type": ["bill", "ship"],
             "phone_country": ["DE", "FR"], "email_domain": ["mail.org", "post.net"], "passport_state": ["valid", "expired"]}
    write_csv(folder, "contacts", ["contact_id", *kinds], [[i, *(v[i % len(v)] for v in kinds.values())] for i in range(1, 80)])
    p = profile(folder)
    assert flags(p) == {}
    assert not [f for f in p.data["findings"] if f["kind"].startswith("pii")]


def test_short_and_numbered_phone_names(folder):
    phone_table(folder, PHONES)
    assert {c: (f["kind"], f["confidence"]) for (_, c), f in flags(profile(folder)).items()} == dict.fromkeys(PHONES, ("phone", "high"))


@pytest.mark.parametrize("kind", ["TEXT", "INTEGER", "REAL"])
def test_plain_digits_in_phone_columns(tmp_path, folder, kind):
    plain = {c: lambda i: 9876500000 + i * 7919 for c in PHONES}
    phone_table(folder, plain)
    p = profile(typed(tmp_path, {f"{c} {kind}": f for c, f in plain.items()}), mask_pii=True)
    assert set(flags(p)) == {("things", c) for c in PHONES} == set(flags(profile(folder)))
    assert "98765" not in p.to_json() + p.html()


def test_numbers_under_a_phone_like_name(folder):
    """The values must still look like phone numbers."""
    phone_table(folder, {"contact_no": lambda i: 10000000 + i, "contact_number": lambda i: f"2025-{48213 + i}", "ph": lambda i: 6.5 + i / 50,
                         "contact_count": lambda i: i, "mobile_users": lambda i: 10000000 + i * 997, "contact": lambda i: f"desk {i}"})
    assert flags(profile(folder)) == {}


def test_a_number_at_the_end_of_other_names(folder):
    phone_table(folder, {"email2": lambda i: f"a{i}@mailbox.org", "address1": lambda i: f"{i} Baker Street", "address_3": lambda i: f"{i} Mill Road",
                         "first_name2": lambda i: FIRST[i % 10], "patient_name_2": full, "ip2": lambda i: f"10.0.0.{i}"})
    assert {c: f["kind"] for (_, c), f in flags(profile(folder)).items()} == {
        "email2": "email", "address1": "address", "address_3": "address", "first_name2": "person_name", "patient_name_2": "person_name",
        "ip2": "ip_address"}


def test_names_of_people_in_lower_case(folder):
    """Only for words that name nobody but people; a member or a tenant can be a thing."""
    phone_table(folder, {"patient_name": lambda i: full(i).lower(), "student_name": lambda i: full(i).upper(),
                         "guest_name": lambda i: full(i).lower() if i % 2 else full(i), "tenant_name": lambda i: full(i).lower(),
                         "author_name": lambda i: f"{LAST[i % 10].lower()} software", "teacher_name": lambda i: f"room {i}"})
    assert {c: f["kind"] for (_, c), f in flags(profile(folder)).items()} == dict.fromkeys(
        ("patient_name", "student_name", "guest_name"), "person_name")


# ---------------------------------------------------------------- passwords and keys

def test_names_of_secrets():
    for name in ("password", "passwd", "pwd", "secret", "api_key", "apiKey", "ACCESS_KEY", "private_key", "access_token", "password_hash",
                 "user_password", "client_secret"):
        assert is_secret(name), name
    for name in ("token_count", "secret_santa", "password_changed_at", "secretary", "api_key_id", "max_tokens", "key", "public_key",
                 "is_secret", "passwords_reset"):
        assert not is_secret(name), name


@pytest.mark.parametrize("option, setting", [((), {}), (("--mask-pii",), {"mask_pii": True}), (("--no-values",), {"include_values": False})])
def test_secrets_are_hidden_in_every_output(folder, tmp_path, capsys, option, setting):
    write_csv(folder, "accounts", ["account_id", "login", "password", "api_key", "token_count"],
              [[str(i), f"login{i}", f"hunter{i % 7}", f"sk-live-{i:05d}", str(i % 3)] for i in range(1, 31)])
    write_csv(folder, "sessions", ["session_id", "account_id", "password"],
              [[str(i), str(i if i != 9 else 77), f"hunter{i % 7}"] for i in range(1, 31)])
    texts = everything(folder, tmp_path, capsys, *option, **setting)
    for name, text in texts.items():
        assert "hunter" not in text and "sk-live" not in text, name
    p = profile(folder, orphans_out=tmp_path / "orphans", **setting)
    jsonschema.validate(p.data, schema())
    assert {k: f["kind"] for k, f in flags(p).items()} == {("accounts", "password"): "secret", ("accounts", "api_key"): "secret",
                                                           ("sessions", "password"): "secret"}
    notes = [f for f in p.data["findings"] if f["kind"] == "secret"]
    assert len(notes) == 3 and {f["severity"] for f in notes} == {"note"}
    assert notes[0]["message"] == "accounts.api_key looks like a password or key; its values are never shown"
    s = p.data["summary"]
    assert (s["secret_columns"], s["personal_data_columns"], s["personal_data_shown"]) == (3, 0, 0)
    assert "never shown" in texts["terminal"] and "accounts.password" in texts["terminal"]
    with open(p.orphan_files[0], encoding="utf-8", newline="") as f:
        assert list(csv.DictReader(f)) == [{"session_id": "9", "account_id": "77", "password": "(hidden)"}]


def test_a_default_password_is_a_password_too(tmp_path):
    (tmp_path / "s.sql").write_text("CREATE TABLE users (id int PRIMARY KEY, password varchar(40) DEFAULT 'changeme', city text DEFAULT 'Oslo');",
                                    encoding="utf-8")
    docs = write_docs(tmp_path / "s.sql", tmp_path / "d", format="both")
    for f in docs.files:
        assert "changeme" not in f.read_text(encoding="utf-8")
    assert "Oslo" in (tmp_path / "d" / "tables" / "users.html").read_text(encoding="utf-8")


def test_orphan_files_say_when_personal_data_is_inside(folder, tmp_path, capsys):
    people(folder)
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "--mask-pii", "--orphans-out", str(tmp_path / "o")]) == 0
    err = capsys.readouterr().err
    assert "hold full rows, with personal data in sessions.ip. Keep them out of shared places." in err
    assert "192.168.1.3" in (tmp_path / "o" / "sessions.user_id__users.user_id.csv").read_text(encoding="utf-8")


def test_names_alone_are_a_note(folder, tmp_path):
    """Made-up names cannot be told from real ones: alone they are a note and do not fail --fail-on pii. Next to a
    real contact or identity column in the same table they fail; `pii: names: fail` makes them fail anyway."""
    write_csv(folder, "members", ["member_id", "full_name"],
              [[str(i), f"{FIRST[i % 10]} {LAST[i % 10]}"] for i in range(1, 11)])
    p = profile(folder)
    [f] = [x for x in p.data["findings"] if x.get("table") == "members"]
    assert f["kind"] == "pii_possible" and "only names and no contact details, so this is just a note" in f["message"]
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "--fail-on", "pii", "-q"]) == 0
    (folder / "relational-profiler.yml").write_text("pii:\n  names: fail\n", encoding="utf-8")
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "--fail-on", "pii", "-q"]) == 1
    # next to a real phone number in the same table: fails without the setting
    other = tmp_path / "with_phone"
    write_csv(other, "members", ["member_id", "full_name", "phone"],
              [[str(i), f"{FIRST[i % 10]} {LAST[i % 10]}", f"+44 20 7946 {i:04d}"] for i in range(1, 11)])
    p = profile(other)
    name = next(x for x in p.data["findings"] if x.get("table") == "members" and "full_name" in x["message"])
    assert name["kind"] == "pii" and "next to members.phone in the same table" in name["message"]


def test_demo_passes_fail_on_pii(tmp_path):
    """The demo's names are made up and its e-mails use example.com: --fail-on pii passes."""
    from relational_profiler.cli import demo_path

    assert main(["profile", str(demo_path()), "--json", str(tmp_path / "r.json"), "--fail-on", "pii", "-q"]) == 0


def test_bad_pii_setting(folder):
    from relational_profiler.loader import InputError

    write_csv(folder, "t", ["t_id"], [["1"]])
    (folder / "relational-profiler.yml").write_text("pii:\n  names: maybe\n", encoding="utf-8")
    with pytest.raises(InputError, match="names: note"):
        profile(folder)


def test_fail_on_pii(folder, tmp_path):
    real = people(folder)
    assert main(["profile", str(real), "--json", str(tmp_path / "r.json"), "--fail-on", "pii", "-q"]) == 1
    # test data: only reserved example domains, no other personal columns
    test = tmp_path / "fixtures"
    write_csv(test, "users", ["user_id", "email"], [[str(i), f"user{i}@example.com"] for i in range(1, 11)])
    assert main(["profile", str(test), "--json", str(tmp_path / "t.json"), "--fail-on", "pii", "-q"]) == 0
    p = profile(test)
    assert flags(p)[("users", "email")]["test_data"] is True
    assert [x["kind"] for x in p.data["findings"] if x.get("table") == "users"] == ["pii_possible"]


def test_a_part_of_a_large_table_says_the_same(folder, monkeypatch):
    """In the test, 6,000 rows are large. One contact in twelve is "none": the part has as many of them."""
    names = [f"{a} {b}{c}" for a in ("Anna", "Boris", "Carla", "David", "Elena", "Frank") for b in ("Berg", "Dahl", "Holm", "Lund", "Moen") for c in ("", "son", "sen", "stad")]
    write_csv(folder, "export", ["nr", "contact", "reach_me_at", "who", "remark"], [
        [str(i), f"p{i}@mailbox.net" if i % 12 else "none", f"+47 912 {i // 100:02d} {i % 100:03d}", names[i * 7 % 120] if i % 20 else "Not known", f"note {i * 7 % 900}"]
        for i in range(1, 6001)])
    whole = {c["name"]: c["personal_data"] for c in profile(folder).data["tables"][0]["columns"]}
    assert {k: v and v["kind"] for k, v in whole.items()} == {"nr": None, "contact": "email", "reach_me_at": "phone", "who": "person_name", "remark": None}
    monkeypatch.setattr("relational_profiler.pii.ROWS_TESTED", 1000)
    monkeypatch.setattr("relational_profiler.pii.VALUES_LOOKED_AT", 500)
    part = {c["name"]: c["personal_data"] for c in profile(folder).data["tables"][0]["columns"]}
    assert {k: v and (v["kind"], v["confidence"]) for k, v in part.items()} == {k: v and (v["kind"], v["confidence"]) for k, v in whole.items()}
    assert round(whole["contact"]["share"], 3) == 0.917 and 0.88 < part["contact"]["share"] < 0.95 and part["contact"] != whole["contact"]


def test_a_large_table_with_few_different_rows(folder, monkeypatch):
    """The same few rows again and again: a part of them, chosen by their values, could be none. In the test, 100 rows are many."""
    monkeypatch.setattr("relational_profiler.pii.ROWS_TESTED", 100)
    write_csv(folder, "log", ["sent_to", "result"], [[f"{name}@mailbox.net", result] for name in ("anna", "boris") for result in ("sent", "failed", "late")] * 500)
    assert [c["personal_data"] and c["personal_data"]["kind"] for c in profile(folder).data["tables"][0]["columns"]] == ["email", None]


def test_the_patterns_that_are_left_out_would_change_nothing(folder, monkeypatch):
    """Names of people and free addresses are looked for only in columns that are named so. Looking for them everywhere finds the same."""
    from relational_profiler import pii

    words = {"people": ["Ada Lovelace", "Dr. Alan Turing", "Zoë Müller", "Ludwig van Beethoven", "李小龍"], "single": ["Ada", "Alan", "Zoë", "Björn", "Ludwig"],
             "streets": ["Av. Brigadeiro Faria Lima, 2170", "12 High Street", "Hauptstr. 5", "Rua Ägypten 7", "4 Mill Lane"],
             "things": ["Blue Kettle", "Acme Ltd", "Team Rocket", "Paris", "Red Lamp 5"], "mails": [f"p{i}@firm.org" for i in range(5)]}
    names = ["name", "full_name", "first_name", "doctor_name", "patient_name", "patient", "product_name", "contact", "address", "home_address2", "street", "city", "title",
             "owner", "customer_name", "e_mail", "phone_no", "comment", "surname", "geburtsdatum"]
    for t, (table, kind) in enumerate((a, b) for a in ("customers", "products", "doctors", "visits") for b in words):
        write_csv(folder, f"{table}_{t}", ["id", *names], [[i, *(words[kind][(i + j) % 5] for j in range(len(names)))] for i in range(1, 41)])
    now = profile(folder, quick=True).data
    monkeypatch.setattr(pii, "FOR_PEOPLE", set())
    all_of_them = profile(folder, quick=True).data
    flags = [[(t["name"], c["name"], c["personal_data"]) for t in d["tables"] for c in t["columns"]] for d in (now, all_of_them)]
    assert flags[0] == flags[1] and sum(1 for *_, f in flags[0] if f) > 100
