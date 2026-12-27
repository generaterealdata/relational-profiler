"""Values that look wrong: one kind of mistake at a time is planted in a table that is clean without it, so a test fails when the
mistake is missed, when it is counted wrong, and when anything else is reported with it. odd_tables() holds many of them at once, for
test_sql_rows.py."""

import datetime as dt
import random

import jsonschema
import pytest

from relational_profiler import profile
from relational_profiler.rules import slip
from relational_profiler.values import _digits_ok, made_up, repaired, spelled

from conftest import write_csv
from test_result import schema

FIRST = "Anna Ben Clara David Emma Finn Greta Hugo Ida Jonas Klara Leon Mia Noah Olga Paul Rosa Simon Tina Victor".split()
LAST = "Adler Bauer Costa Dietz Evans Fischer Garcia Hansen Ivanov Jansen Keller Larsen Moreau Novak Olsen Petrov Quinn Rossi".split()
CITIES = ["Berlin", "Hamburg", "Munich", "Vienna", "Zurich", "Paris"]
WORDS = "solid light steel wood painted for home use with screws and manual easy to clean made in small shops of the north".split()
START = dt.date.today() - dt.timedelta(days=330)  # the rows are of the last months, so a day that is still to come is not far from them
SOON = dt.date.today() + dt.timedelta(days=200)


def ean(i: int) -> str:
    x = f"40{i * 7919 % 10 ** 10:010d}"
    return x + str(-sum(int(ch) * (3 if j % 2 else 1) for j, ch in enumerate(x)) % 10)


def clean(rows: int = 300) -> list[dict]:
    r = random.Random(3)
    people = [f"{a} {b}" for a in FIRST for b in LAST]
    r.shuffle(people)
    out = []
    for i in range(1, rows + 1):
        out.append({"customer_id": i, "name": people[i], "email": f"{people[i].replace(' ', '.').lower()}@mail{i % 5}.org",
                    "phone": f"+49 30 {r.randint(1000000, 9999999)}", "city": r.choice(CITIES), "code": f"AB-{r.randint(1000, 9999)}-{i % 7}",
                    "tracking": str(r.randint(10 ** 11, 10 ** 12 - 1)), "ean": ean(i), "status": r.choice(["open", "paid", "closed"]),
                    "weight": round(r.uniform(1, 40), 1), "amount": round(r.uniform(5, 900), 2), "latitude": round(r.uniform(47, 54), 4),
                    "longitude": round(r.uniform(5, 15), 4), "birth_date": dt.date(1950, 1, 1) + dt.timedelta(days=r.randint(0, 18000)),
                    "created_at": START + dt.timedelta(days=i), "about": " ".join(r.choice(WORDS) for _ in range(r.randint(4, 12)))})
    return out


def write(folder, rows, name="customers"):
    write_csv(folder, name, list(rows[0]), [list(r.values()) for r in rows])
    return folder


def odd(p, sure=True):
    return {r["id"]: r for r in p.data["value_checks"] if (r["confidence"] == "high") == sure}


def test_a_clean_table_gives_nothing(folder):
    p = profile(write(folder, clean()))
    jsonschema.validate(p.data, schema())
    assert p.data["value_checks"] == [] and p.data["settings"]["auto_values"] is True


ROW = 50  # the first of the rows that a mistake is put in
ONE = {  # id of the result -> (its kind, the values that are put in the column, a piece of the sentence)
    "birth_date placeholder dates": ("placeholder", ["1900-01-01"] * 4, "4 rows hold 1900-01-01, a stand-in for 'not known'"),
    "created_at placeholder dates": ("placeholder", ["9999-12-31"] * 3, "9999-12-31"),
    "created_at far from the others": ("far_value", ["0024-05-01", "1024-05-02"], f"0024-05-01, 1024-05-02; the others are from {START + dt.timedelta(days=1)}"),
    "created_at in the future": ("range", [SOON], "1 date is in the future"),
    "birth_date in the future": ("range", ["2068-01-11", "2071-01-11"], "2 dates are in the future"),
    "weight placeholder -1": ("placeholder", [-1] * 5, "5 rows hold -1, probably a stand-in for 'not known'"),
    "weight placeholder 9999": ("placeholder", [9999] * 3, "3 rows hold 9999"),
    "amount placeholder 2147483647": ("placeholder", [2147483647], "32 bits"),
    "weight far from the others": ("far_value", [12500, 31000], "31,000, 12,500; the next is"),
    "weight negative": ("range", [-12.5], "1 value is negative"),
    "latitude out of range": ("range", [520.5, -91], "2 values are not between -90 and 90"),
    "city words for not known": ("placeholder", ["unknown", "TBD", "unknown"], "3 rows hold 'unknown' and 'TBD' instead of nothing"),
    "city test values": ("placeholder", ["asdf"], "asdf"),
    "city numbers": ("other_column", ["4711", "4712"], "2 values are numbers ('4711' and '4712'), which probably belong in another column"),
    "city e-mail addresses": ("other_column", ["mia.keller@mail1.org"], "1 value is an e-mail address, which probably belongs in another column"),
    "city spellings": ("spelling", ["BERLIN", "BERLIN", "zurich"], "'BERLIN' for 'Berlin' and 1 more"),
    "city extra spaces": ("spelling", ["Berlin ", " Paris"], "spaces before, behind or between"),
    "city invisible characters": ("characters", ["Berlin\u00a0", "Pa\u200bris"], "no-break space, zero-width space"),
    "status spellings": ("spelling", ["Paid"] * 9, "9 rows write a value in another way than other rows do: 'Paid' for 'paid'"),
    "name broken letters": ("encoding", ["JosÃ© GarcÃ\u00ada", "BjÃ¶rn Olsen"], "2 values have broken letters"),
    "name lost letters": ("encoding", ["Bj\ufffdrn Olsen", "Bjï¿½rn Olsen", "BjÃ¯Â¿Â½rn Olsen", "BjÔøΩrn Olsen"], "4 values have the sign \ufffd in place of a letter"),
    "name line breaks": ("characters", ["Anna\nBauer"], "1 value holds a line break"),
    "about HTML": ("characters", ["solid &amp; light", "made in<br>small shops", "easy &quot;to&quot; clean"], "3 values hold pieces of HTML"),
    "email not valid": ("not_valid", ["anna.bauer at mail1.org", "anna.bauer@", "bauer.mail1.org"], "3 of 300 values are not valid e-mail addresses"),
    "email one value again and again": ("placeholder", ["test@test.com"] * 4, "4 rows hold"),
    "code format": ("format", ["AB1234-5", "A-1234-5"], "2 values are not written like the others (AA-9999-9): 'A-1234-5' and 'AB1234-5'"),
    "code codes turned into dates": ("spreadsheet", ["01-Mar", "02-Sep"], "turned into dates by a spreadsheet ('01-Mar' and '02-Sep')"),
    "tracking shortened numbers": ("spreadsheet", ["1.23457E+11", "9.8E+11"], "2 long numbers were shortened by a spreadsheet"),
    "ean check digits": ("not_valid", ["4000000000017", "4000000000024"], "2 values have a wrong check digit"),
    "amount spreadsheet errors": ("spreadsheet", ["#REF!", "#DIV/0!"], "2 values of 300 are errors of a spreadsheet"),
    "amount no numbers": ("wrong_type", ["12 EUR", "n.b."], "2 of 300 values are not numbers"),
    "created_at no dates": ("wrong_type", ["2024-02-31", "0000-00-00"], "2 of 300 values are not dates"),
}


@pytest.mark.parametrize("name", list(ONE))
def test_one_mistake_is_found_and_nothing_else(folder, name):
    column, (kind, values, said) = name.split(" ")[0], ONE[name]
    rows = clean()
    for i, v in enumerate(values):
        rows[ROW + 7 * i][column] = v
    p = profile(write(folder, rows))
    jsonschema.validate(p.data, schema())
    possible = name.endswith(" negative")  # refunds and corrections are negative as well
    found = odd(p, sure=not possible)
    assert list(found) == [f"customers.{name}"], [r["summary"] for r in found.values()]
    r = found[f"customers.{name}"]
    assert (r["kind"], r["exceptions"], r["columns"]) == (kind, len(values), [column]) and said in r["summary"], r["summary"]
    assert not odd(p, sure=possible)
    assert [f["message"] for f in p.data["findings"] if f["kind"] == "values"] == ([] if possible else [f"customers.{column}: {r['summary']}"])
    assert bool(p.failures(["values"])) is not possible


def test_texts_that_were_cut_off(folder):
    rows = clean()
    for r in rows:
        r["about"] = (r["about"] + " and more of it")[:60]
    r = odd(profile(write(folder, rows)))["customers.about cut off"]
    assert r["exceptions"] == sum(len(x["about"]) == 60 for x in rows) and "exactly 60 characters" in r["summary"]


def test_a_place_in_the_sea(folder):
    rows = clean()
    for r in rows[40:46]:
        r["latitude"] = r["longitude"] = 0
    r = odd(profile(write(folder, rows)))["customers.latitude 0 and 0"]
    assert r["exceptions"] == 6 and r["columns"] == ["latitude", "longitude"]


def silent(folder, change, **options):
    rows = clean()
    change(rows)
    p = profile(write(folder, rows), **options)
    return [r["summary"] for r in p.data["value_checks"]]


def test_what_only_looks_like_a_mistake(folder):
    """Each of these is regular data, so nothing may be said about it."""
    def change(rows):
        r = random.Random(4)
        for i, x in enumerate(rows):
            x["name"] = ["Zoë Müller", "SÃO PAULO", "Ângela Nuñez", "Null", "CAFÉ «BLÅ»"][i] if i < 5 else x["name"]
            x["direction"] = r.choice([-1, 0, 1])  # -1 is one of its values
            x["population"] = int(10 ** r.uniform(2, 7.5))  # sizes differ a lot for real
            x["balance"] = round(r.uniform(-500, 500), 2)
            x["grade"] = r.choice(["A", "a", "B", "b"])  # short codes, where a capital can mean something
            x["track"] = "13 July" if i == 9 else " ".join(r.choice(WORDS) for _ in range(r.randint(1, 4))) + r.choice(["", "", " 2"])  # a song can be called that
            x["note"] = r.choice(["n/a", "see mail", "<b>new</b>", "ok ", "OK"])  # anything goes in a note
            x["function"] = r.choice(["View", "view", "read_csv", "readLines", "as.numeric", "geom_point", "is.na", "str_sub", "readRDS", "sys.time", "dir.create"])
            x["rating"] = "Not rated" if i == 3 else r.choice(["good", "bad"])
            x["valid_until"] = "9999-12-31" if i % 2 else START + dt.timedelta(days=i)  # an open end
    assert silent(folder, change) == [s for s in silent(folder, change) if "no end" in s]


def test_test_addresses_in_test_data_are_no_stand_ins(folder):
    def change(rows):
        for i, x in enumerate(rows):
            x["email"] = f"user{i}@example.com"
        rows[7]["email"] = rows[8]["email"]  # one address twice, among addresses that all look made up
    assert silent(folder, change) == []


def test_an_accent_can_make_another_word(folder):
    def change(rows):
        for i, x in enumerate(rows):
            x["district"] = ["Hà", "Hạ", "Hả", "Thanh Hà", "Thanh Hạ"][i % 5] + " Nam"
    assert silent(folder, change) == []


def test_names_of_people_that_come_again(folder):
    """The salespeople of many customers are groups like any others, but nobody is named in a sentence. First names and surnames are left alone: Rene
    and Ren\u00e9 are two people."""
    staff = [f"{a} {b}" for a, b in zip(FIRST, LAST[:12])]
    rows = clean()
    for i, x in enumerate(rows):
        x["salesperson"] = staff[i % 12]
        x["first_name"] = ["Jose", "Rene", "Ren\u00e9", "Jos\u00e9", "Zoe", "Zo\u00eb"][i % 6]
    for i, v in ((40, "ANNA ADLER"), (41, "Ben  Bauer"), (42, "Clara Costa "), (43, "unknown"), (44, "unknown")):
        rows[i]["salesperson"] = v
    write(folder, rows)
    p = profile(folder)
    found = odd(p)
    assert {k.split(".")[1]: r["exceptions"] for k, r in found.items()} == {"salesperson spellings": 1, "salesperson extra spaces": 2, "salesperson words for not known": 2}
    assert not odd(p, sure=False)
    assert "'unknown' instead of nothing" in found["customers.salesperson words for not known"]["summary"]
    said = "".join(r["summary"] + r["rule"] for r in found.values()) + "".join(f["message"] for f in p.data["findings"])
    assert "Anna" not in said and "ANNA" not in said and "Bauer" not in said
    assert found["customers.salesperson spellings"]["examples"][0]["usually"] == "Anna Adler"
    hidden = profile(folder, mask_pii=True)
    assert {k: (r["summary"], r["exceptions"]) for k, r in odd(hidden).items()} == {k: (r["summary"], r["exceptions"]) for k, r in found.items()}
    assert "ANNA ADLER" not in hidden.to_json() + hidden.html()


def test_ignored_and_switched_off(folder, tmp_path):
    rows = clean()
    rows[50]["city"], rows[60]["weight"] = "BERLIN", -12.5
    write(folder, rows)
    (tmp_path / "links.yml").write_text('values:\n  ignore:\n    - customers.city spellings\n', encoding="utf-8")
    p = profile(folder, config=tmp_path / "links.yml")
    assert odd(p) == {} and list(odd(p, sure=False)) == ["customers.weight negative"]
    p = profile(folder, auto_values=False)
    assert p.data["value_checks"] == [] and p.data["settings"]["auto_values"] is False and p.failures(["values"]) == []


@pytest.mark.parametrize("fine, left", [
    ("customers", set()),  # everything about a table
    ("CUSTOMERS.city", {"name"}), ("customers.*", set()),  # about a column
    ("customers.city spellings", {"name"}), ("*spellings", {"name"}), ("customers.na?e*", {"city"}),  # by its name in the report
    ("city", {"city", "name"}), ("custom", {"city", "name"}), ("other.city", {"city", "name"}),  # what is not there changes nothing
])
def test_what_the_links_file_calls_fine(folder, tmp_path, fine, left):
    rows = clean()
    rows[7]["city"], rows[9]["name"] = rows[7]["city"].upper(), "Ren\u00c3\u00a9e"
    write(folder, rows)
    (tmp_path / "links.yml").write_text(f'values:\n  ignore: ["{fine}"]\n', encoding="utf-8")
    assert {r["columns"][0] for r in profile(folder).data["value_checks"]} == {"city", "name"}
    assert {r["columns"][0] for r in profile(folder, config=tmp_path / "links.yml").data["value_checks"]} == left


def test_hidden_values_stay_hidden(folder):
    rows = clean()
    rows[50]["city"], rows[60]["name"], rows[70]["email"] = "Bèrlinn", "JosÃ© GarcÃ\u00ada", "anna.bauer at mail1.org"
    for x in rows[80:84]:
        x["city"] = "unknown"
    write(folder, rows)
    for options in ({"include_values": False}, {"mask_pii": True}):
        p = profile(folder, **options)
        said = str(p.data["value_checks"]) + "".join(f["message"] for f in p.data["findings"])
        assert "GarcÃ" not in said and "anna.bauer" not in said, options
        assert {"customers.name broken letters", "customers.email not valid"} <= set(odd(p))
    assert "unknown" not in str(profile(folder, include_values=False).data["value_checks"])


def test_repairing_letters():
    assert repaired("CafÃ©")[0] == "Café"
    assert repaired("Ã…rhus")[0] == "Århus"
    assert repaired("itâ€™s")[0] == "it’s"
    assert repaired("MÃƒÂ¼ller")[0] == "Müller"  # saved in the wrong way twice
    assert repaired("Malmï¿½ GÃ¶teborg") == ("Malm\ufffd Göteborg", {"ï¿½", "Ã¶"})
    for right in ("Café", "SÃO PAULO", "Âge", "CAFÉ®", "Ça va", "Müller–Lüdenscheidt", "50 €", "naïve"):
        assert repaired(right) is None, right


def test_broken_and_lost_letters_in_one_column(folder):
    rows = clean()
    rows[ROW]["name"], rows[ROW + 5]["name"], rows[ROW + 9]["name"] = "JosÃ© GarcÃ\u00ada", "Bjï¿½rn Olsen", "JosÃ© Bj\ufffdrn"
    assert {k: r["exceptions"] for k, r in odd(profile(write(folder, rows))).items()} == {"customers.name broken letters": 2, "customers.name lost letters": 2}


def test_how_values_are_compared():
    assert spelled("D.H.L.") == spelled("DHL") == "dhl"
    assert spelled("New-York") == spelled("new york")
    assert spelled("10-20") != spelled("1020") and spelled("BBB-") != spelled("BBB") and spelled("C++") != spelled("C")
    assert made_up("test@test.com") and made_up("000000000") and made_up("+49 123 4567890") is False
    assert made_up("123456789") and not made_up("anna.bauer@mail1.org") and not made_up("030 7654321")
    assert _digits_ok("IBAN", "DE89 3704 0044 0532 0130 00") and not _digits_ok("IBAN", "DE89 3704 0044 0532 0130 01")
    assert _digits_ok("ISBN", "0-306-40615-2") and _digits_ok("card number", "4111 1111 1111 1111") and not _digits_ok("EAN or UPC", "4006381333932")
    assert slip("Berlin", "Berlni") == "swapped" and slip("35.000", "5.000") is None


# ------------------------------------------------------------------ the SQL lists the rows that were counted

def odd_tables() -> dict:
    """Many mistakes, each in a column of its own."""
    r = random.Random(8)
    rows, states = clean(260), ["open", "paid", "closed"]
    for i, x in enumerate(rows):
        x |= {"town": x["city"], "region": x["city"], "place": x["city"], "label": f"{r.choice(WORDS)} {r.choice(WORDS)} {i}", "state": states[i % 3],
              "price": x["amount"], "volume": x["weight"], "paid_on": x["created_at"], "closed_on": x["created_at"], "website": f"https://www.shop{i}.org/start"}
    for i, column, *values in ((10, "town", "PARIS", "PARIS", "berlin"), (30, "region", "Berlin ", " Paris"), (50, "place", "Berlin\u00a0", "Pa\u200bris"),
                               (70, "city", "unknown", "TBD", "unknown"), (90, "name", "JosÃ© GarcÃ\u00ada", "BjÃ¶rn Ol'sen"), (110, "label", "solid &amp; light", "made in<br>100% wood"),
                               (130, "email", "anna.bauer at mail1.org", "anna.bauer@"), (150, "code", "AB1234-5", "A-1234-5"), (170, "ean", "4000000000017"),
                               (190, "tracking", "1.23457E+11"), (20, "weight", -1, -1, -1), (40, "volume", 12500, 31000), (60, "amount", 2147483647), (80, "price", -12.5),
                               (100, "latitude", 520.5, -91), (120, "birth_date", dt.date(1900, 1, 1), dt.date(1900, 1, 1)), (140, "created_at", dt.date(1024, 5, 1)),
                               (160, "paid_on", SOON), (180, "closed_on", *[dt.date(9999, 12, 31)] * 3), (200, "website", "www.shop.org", "none yet"),
                               (220, "state", "Paid", "PAID", "Open")):
        for j, v in enumerate(values):
            rows[i + 3 * j][column] = v
    # a few rows that are there twice, and a few that have nothing in them
    visits = [{"visitor": r.randint(1, 60), "seen_on": dt.date(2024, 1, 1) + dt.timedelta(days=i % 90), "page": f"page {r.randint(1, 40)}",
               "seconds": round(r.uniform(1, 90), 1)} for i in range(400)]
    tasks = [{"task_id": i, "title": f"task {i}", "planned_on": dt.date(2024, 3, 1) + dt.timedelta(days=i % 50), "points": r.randint(1, 9),
              "priority": r.choice(["low", "high"])} for i in range(1, 201)]
    for i in (30, 60, 90):
        tasks[i] |= dict.fromkeys(("title", "planned_on", "points", "priority"))
    return {"customers": rows, "visits": visits + [dict(x) for x in visits[17:22]], "tasks": tasks}


ODD = {"customers.town spellings": 3, "customers.region extra spaces": 2, "customers.place invisible characters": 2, "customers.city words for not known": 3,
       "customers.name broken letters": 2, "customers.label HTML": 2, "customers.email not valid": 2, "customers.code format": 2,
       "customers.ean check digits": 1, "customers.tracking shortened numbers": 1, "customers.weight placeholder -1": 3, "customers.volume far from the others": 2,
       "customers.amount placeholder 2147483647": 1, "customers.price negative": 1, "customers.latitude out of range": 2,
       "customers.birth_date placeholder dates": 2, "customers.created_at far from the others": 1, "customers.paid_on in the future": 1,
       "customers.closed_on placeholder dates": 3, "customers.website not valid": 2, "customers.state spellings": 3,
       "visits copies of rows": 5, "tasks nearly empty rows": 3}


def check_odd_values(p, run, no_sql=()) -> None:
    """Every mistake is found, with its number of rows, and its SQL lists that many. A query about copies has one row for each copy."""
    found = {r["id"].lower(): r for r in p.data["value_checks"] if r["confidence"] == "high" or r["id"].endswith(" negative")}
    assert {k: r["exceptions"] for k, r in found.items()} == {k.lower(): n for k, n in ODD.items()}
    wrong = {}
    for k, r in found.items():
        if not r["sql"]:
            assert any(x in k for x in no_sql), f"no SQL for {k}"
        elif (got := len(run(r["sql"].rstrip(";")))) != r["exceptions"]:
            wrong[k] = f"{r['exceptions']} counted, {got} listed by: {r['sql']}"
    assert not wrong, "\n\n".join(f"{k}: {v}" for k, v in wrong.items())


def test_a_negative_quantity_may_be_a_return(folder):
    """It is listed, and it is no finding. A change of the stock can be negative at any time."""
    r = random.Random(2)
    rows = [{"line_id": i, "quantity": r.choice([1, 1, 2, 3, 5]), "stock_change": r.randint(1, 9), "unit_price": 5.0} for i in range(1, 401)]
    rows[50]["quantity"], rows[90]["quantity"], rows[70]["stock_change"] = -1, -5, -3
    p = profile(write(folder, rows, "lines"))
    assert odd(p) == {} and [f for f in p.data["findings"] if f["kind"] == "values"] == []
    (name, x), = odd(p, sure=False).items()
    assert name == "lines.quantity negative" and x["exceptions"] == 2 and "refunds and corrections may be written this way" in x["evidence"]


@pytest.mark.parametrize("name, values, listed", [
    ("km_driven", [-300], True), ("points", [-1, -2], True), ("km_driven", [-r for r in range(1, 40)], False),  # negative values are normal there
    ("temperature", [-3], False), ("balance", [-300], False), ("price_change", [-5], False), ("longitude", [-3.5], False)])
def test_a_few_negative_values_are_possible_and_no_warning(folder, name, values, listed):
    r = random.Random(4)
    rows = [{"trip_id": i, name: r.randint(0, 90)} for i in range(1, 2551)]
    for i, v in enumerate(values):
        rows[100 + 9 * i][name] = v
    p = profile(write(folder, rows, "trips"), config=False)
    assert odd(p) == {} and not [f for f in p.data["findings"] if f["severity"] != "note"]
    found = {k: x["exceptions"] for k, x in odd(p, sure=False).items()}
    assert found == ({f"trips.{name} negative": len(values)} if listed else {})
