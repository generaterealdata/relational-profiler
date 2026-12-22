"""Files as they really are: words for empty, thousands separators, day/month dates, IDs written as 42.0, files that are
not UTF-8. Every change is said on the column, and nothing is guessed."""

import codecs

from relational_profiler import profile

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
