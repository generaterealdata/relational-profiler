"""Files as they really are: words for empty, thousands separators, day/month dates, IDs written as 42.0, files that are
not UTF-8. Every change is said on the column, and nothing is guessed."""

import codecs

import sqlite3

import pytest

from relational_profiler import profile
from relational_profiler.loader import load

from conftest import write_csv


def cols(p, table):
    return {c["name"]: c for t in p.data["tables"] if t["name"] == table for c in t["columns"]}


def test_words_for_empty(folder):
    write_csv(folder, "readings", ["reading_id", "level", "note", "region", "nothing"],
              [[str(i), "N/A" if i % 10 == 0 else "NA" if i % 10 == 1 else str(i), "NULL" if i == 3 else f"n{i}",
                "NA" if i % 2 else "EU", "-"] for i in range(1, 41)])
    c = cols(profile(folder), "readings")
    assert c["level"]["type"] == "integer" and c["level"]["nulls"] == 8
    assert any("words for empty" in w for w in c["level"]["warnings"])
    assert c["note"]["nulls"] == 1
    # NA is a region here: it counts as empty only next to numbers and dates
    assert c["region"]["nulls"] == 0 and c["region"]["distinct"] == 2
    assert c["nothing"]["type"] == "empty"


SHORT, LONG = ["DE", "FR", "NZ", "US", "ZA"], ["Large blue box with a lid", "Small green lamp", "Garden chair of oak wood"]
PEOPLE = ["Anna", "Boris", "Chloe", "Dieter", "Emma", "Farid", "Grace", "Hugo"]


@pytest.mark.parametrize("name, others, word, empty", [
    ("quantity", [str(i % 97) for i in range(100)], "NA", True), ("quantity", [str(i % 97) for i in range(100)], "None", True),
    ("sold_on", [f"2024-01-{i % 28 + 1:02d}" for i in range(100)], "nil", True),
    ("country", SHORT, "NA", False), ("country", SHORT, "N/A", True), ("country", SHORT, "None", False),  # Namibia, and a code of its own
    ("article_no", [f"AB-{1000 + i}" for i in range(100)], "NA", True), ("product", LONG, "NA", True), ("product", LONG, "None", False),
    ("first_name", PEOPLE, "NA", True), ("first_name", PEOPLE, "nil", False),
    ("last_name", PEOPLE, "Null", False), ("last_name", PEOPLE, "NULL", True), ("city", ["Oslo", "Bonn"], "Null", True),  # people are called Null
])
def test_a_word_for_empty_can_be_a_value(folder, name, others, word, empty):
    values = [others[i % len(others)] for i in range(100)] + [word] * 4
    write_csv(folder, "things", ["thing_id", name], [[i, v] for i, v in enumerate(values, 1)])
    c = cols(profile(folder), "things")[name]
    assert c["nulls"] == (4 if empty else 0), c


def test_numbers_with_separators(folder):
    write_csv(folder, "sales", ["sale_id", "us", "eu", "money", "unsure"],
              [["1", "1,234.50", "1.234,50", "$1,000.00", "1.234"], ["2", "12.00", "7,5", "$ 5", "2.500"],
               ["3", "1,000,000", "0,25", "$12.50", "3.750"]])
    c = cols(profile(folder), "sales")
    assert (c["us"]["min"], c["us"]["max"]) == (12.0, 1000000.0)
    assert (c["eu"]["min"], c["eu"]["max"]) == (0.25, 1234.5)
    assert c["money"]["max"] == 1000.0
    assert c["unsure"]["max"] == 3.75  # a plain decimal stays what it says
    assert any("decimal comma" in w for w in c["eu"]["warnings"])


def test_dates_are_read_only_when_the_order_is_proven(folder):
    write_csv(folder, "visits", ["visit_id", "dmy", "mdy", "unproven", "mixed", "ymd", "zoned"],
              [["1", "31/12/2024", "12/31/2024", "01/02/2024", "31/12/2024", "2024/12/31", "2024-06-01T10:00:00+02:00"],
               ["2", "01/02/2025", "02/01/2025", "03/04/2024", "12/31/2024", "2025/01/02", "2024-06-01T09:00:00Z"]])
    c = cols(profile(folder), "visits")
    assert c["dmy"]["min"].startswith("2024-12-31") and c["dmy"]["max"].startswith("2025-02-01")
    assert c["mdy"]["max"].startswith("2025-02-01")
    assert c["unproven"]["type"] == "text" and any("no value shows" in w for w in c["unproven"]["warnings"])
    assert c["mixed"]["type"] == "text" and any("others the month" in w for w in c["mixed"]["warnings"])
    assert c["ymd"]["type"] == "date"
    assert c["zoned"]["min"] == "2024-06-01T08:00:00"  # in UTC


def test_ids_written_as_decimals_still_link(folder):
    write_csv(folder, "customers", ["customer_id", "name"], [[str(i), f"c{i}"] for i in range(1, 31)])
    write_csv(folder, "orders", ["order_id", "customer_id"],
              [[str(i), "" if i % 7 == 0 else f"{i % 30 + 1}.0" if i != 5 else "99.0"] for i in range(1, 61)])
    p = profile(folder)
    assert [(o["link"], o["rows"], o["values"]) for o in p.orphans] == [
        ("orders.customer_id -> customers.customer_id", 1, ["99"])]


def test_other_encodings(folder):
    (folder / "win.csv").write_bytes("id,city\n1,M\xfcnchen\n2,K\xf6ln\n".encode("cp1252"))
    (folder / "wide.csv").write_bytes(codecs.BOM_UTF16_LE + "id,city\n1,M\xfcnchen\n".encode("utf-16-le"))
    (folder / "binary.csv").write_bytes(b"\x00\xff\x00\x9f" * 50)
    p = profile(folder)
    assert cols(p, "win")["city"]["max"] == "M\xfcnchen" and cols(p, "wide")["city"]["max"] == "M\xfcnchen"
    assert [s["file"] for s in p.data["skipped"]] == ["binary.csv"]
    said = " ".join(w for t in p.data["tables"] for w in t["warnings"]) + " ".join(p.data["warnings"])
    assert "Windows-1252" in said and "UTF-16" in said


def _with(good, bad, n=200):
    """200 values, one in twenty of them another one."""
    return [bad[i // 20] if i % 20 == 7 and i // 20 < len(bad) else good(i) for i in range(n)]


@pytest.mark.parametrize("name, good, bad, kind, gone", [
    ("total", lambda i: f"{i}.5", ["#REF!", "#VALUE!", "#DIV/0!"], "decimal", 3),
    ("total", lambda i: f"{i}.5" if i % 13 else "#REF!", [], "decimal", 16),  # many, but all of them broken formulas
    ("x1", lambda i: f"{i}.25", ["12 kg", "3,5kg"], "decimal", 2),
    ("quantity", lambda i: str(i % 9), ["ten", "abc"], "integer", 2),  # the name says that it holds numbers
    ("weight", lambda i: str(1 + i % 90), ["unknown", "TBD"], "integer", 0),  # words for empty, no strays
    ("amount", lambda i: f"{1000 + i * 7:,}.50", ["#REF!"], "decimal", 1),
    ("amount", lambda i: f"{i},5", ["12.5 kg"], "decimal", 1),
    ("shipped", lambda i: f"2024-{i % 12 + 1:02d}-{i % 28 + 1:02d}", ["0000-00-00", "2024-02-30"], "date", 2),
    ("shipped", lambda i: f"{i % 28 + 1:02d}/{i % 12 + 1:02d}/2024", ["00/00/0000", "31/02/2024"], "date", 2),
    ("shipped", lambda i: f"2024-{i % 12 + 1:02d}-{i % 28 + 1:02d}", ["next week", "soon"], "date", 2),  # a word is no day
    # the others may well be meant: the column stays text
    ("size", lambda i: str(36 + i % 9), ["M", "XL"], "text", 0),
    ("house", lambda i: str(1 + i % 90), ["12a", "14b"], "text", 0),
    ("customer_id", lambda i: str(1 + i % 90), ["unknown", "TBD"], "text", 0),
    ("version", lambda i: f"2024-{i % 12 + 1:02d}-{i % 28 + 1:02d}", ["beta"], "text", 0),  # a day can be a name
    ("batch_name", lambda i: f"2024-{i % 12 + 1:02d}-{i % 28 + 1:02d}", ["spring sale"], "text", 0),
    ("tracking", lambda i: str(10 ** 20 + i), ["12 kg"], "text", 0),
])
def test_a_few_values_that_are_no_numbers_or_dates(folder, name, good, bad, kind, gone):
    """One #REF! used to make the whole column text, and switched its totals and date checks off."""
    write_csv(folder, "t", ["row", name], [[str(i), v] for i, v in enumerate(_with(good, bad))])
    db = load(folder)
    c = db.tables[0].column(name)
    assert (c.kind, c.strays["rows"] if c.strays else 0) == (kind, gone)
    nulls = db.con.execute(f'SELECT count(*) - count("{name}") FROM {db.tables[0].sql}').fetchone()[0]
    assert nulls == (gone or (2 if name == "weight" else 0))
    db.close()


def test_a_column_that_stayed_text_says_why(folder):
    """A size can be a word. No finding, but whoever looks for the average reads why there is none. A few words among many numbers are not worth a note
    where most values are words."""
    write_csv(folder, "t", ["row", "size", "mostly_words"], [[str(i), "XL" if i in (7, 90) else str(36 + i % 9), str(i) if i % 3 else "none given"] for i in range(200)])
    p = profile(folder)
    c = cols(p, "t")
    assert (c["size"]["type"], c["size"]["warnings"]) == ("text", ["198 of 200 values are numbers and 2 values are not, so it was kept as text"])
    assert not [w for w in c["mostly_words"]["warnings"] if "are numbers and" in w]
    assert not [f for f in p.data["findings"] if "size" in f["message"]]


def test_long_numbers_that_a_spreadsheet_shortened(folder):
    """1.23457E+11 is what is left of a parcel number; the others are no amounts either."""
    write_csv(folder, "t", ["row", "tracking", "distance", "code"],
              [[str(i), "1.23457E+11" if i == 5 else str(123456700000 + i), "1.5E+3" if i == 5 else str(1000 + i),
                "123456789012345678901" if i else "n/a"] for i in range(60)])
    c = cols(profile(folder), "t")
    assert (c["tracking"]["type"], c["tracking"]["read_as_text_reason"]) == ("text", "long whole numbers, some of them shortened (1.23457E+11)")
    assert c["distance"]["type"] == "decimal"  # a number written in another way
    assert (c["code"]["type"], c["code"]["nulls"]) == ("text", 1)  # too long for a number; it used to be read as empty


def test_a_number_column_of_sqlite_can_hold_text(tmp_path):
    con = sqlite3.connect(tmp_path / "x.sqlite")
    con.execute("CREATE TABLE p (id INTEGER PRIMARY KEY, weight REAL, code VARCHAR(9))")
    con.executemany("INSERT INTO p VALUES (?, ?, ?)", [(i, "twelve" if i == 5 else i * 1.5, "x" if i == 5 else str(i)) for i in range(200)])
    con.commit()
    con.close()
    c = cols(profile(tmp_path / "x.sqlite"), "p")
    assert (c["weight"]["type"], c["weight"]["nulls"], c["code"]["type"]) == ("decimal", 1, "text")
