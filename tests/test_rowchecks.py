"""Whole rows that look wrong: copies, keys that rows share, rows without anything in them, links left empty, a column that is not filled
any more, days without rows, a table that ends where a spreadsheet ends. And tables that only look like that."""

import datetime as dt
import random
import sqlite3

import jsonschema
import pytest

from relational_profiler import profile

from conftest import write_csv
from test_result import schema
from test_rows_out import with_files

DAY = dt.date(2024, 1, 1)


def write(folder, **tables):
    for name, rows in tables.items():
        write_csv(folder, name, list(rows[0]), [list(r.values()) for r in rows])
    return folder


def shop(orders=600, seed=5):
    r = random.Random(seed)
    customers = [{"customer_id": i, "name": f"Customer {i}", "city": r.choice(["Berlin", "Paris", "Rome"]), "since": DAY - dt.timedelta(days=r.randint(1, 900)),
                  "points": r.randint(1, 5000)} for i in range(1, 121)]
    rows = [{"order_id": i, "customer_id": r.randint(1, 120), "order_date": DAY + dt.timedelta(days=i // 3), "invoice_no": f"INV-{i:05d}",
             "source": r.choice(["shop", "phone", "web"]), "total": round(r.uniform(5, 500), 2)} for i in range(1, orders + 1)]
    return {"customers": customers, "orders": rows}


def results(p, sure=True):
    return {r["id"]: r for r in p.data["value_checks"] if (r["confidence"] == "high") == sure}


def test_a_clean_shop_gives_nothing(folder):
    p = profile(write(folder, **shop()))
    jsonschema.validate(p.data, schema())
    assert p.data["value_checks"] == []


# ------------------------------------------------------------------ keys and numbers

def test_a_key_that_two_rows_share_is_still_the_key(folder):
    t = shop()
    t["customers"][40]["customer_id"] = 17
    p = profile(write(folder, **t))
    jsonschema.validate(p.data, schema())
    table = next(x for x in p.data["tables"] if x["name"] == "customers")
    assert table["primary_key"]["column"] == "customer_id"
    r = results(p)["customers.customer_id is not unique"]
    assert r["exceptions"] == 2 and "1 value is used by more than one row (2 rows): 17" in r["summary"] and r["examples"] == [{"customer_id": "17", "rows": 2}]
    link = next(l for l in p.accepted_links if l["id"] == "orders.customer_id -> customers.customer_id")
    lost = sum(o["customer_id"] == 41 for o in t["orders"])  # their customer has another number now
    assert link["health"]["orphans"]["rows"] == lost > 0
    assert p.failures(["keys"]) and not [m for m in p.failures(["values"]) if "customer_id" in m]


def test_checks_along_a_key_that_two_rows_share(folder, tmp_path):
    """Two customers have the number 40, with other dates and another tier. An order of customer 40 is compared with neither of them, and
    no order is counted twice."""
    r = random.Random(8)
    customers = [{"customer_id": i, "tier": r.choice(["gold", "silver", "basic"]), "signup_date": DAY + dt.timedelta(days=i % 50)} for i in range(1, 101)]
    tier = {c["customer_id"]: c["tier"] for c in customers}
    customers.append({"customer_id": 40, "tier": "other", "signup_date": DAY + dt.timedelta(days=3000)})
    orders = [{"order_id": i, "customer_id": i % 100 + 1, "order_date": DAY + dt.timedelta(days=60 + i // 4), "tier": tier[i % 100 + 1]} for i in range(1, 401)]
    orders[6]["order_date"], orders[8]["tier"] = DAY - dt.timedelta(days=30), "wrong"
    p = with_files(tmp_path / "rows", write(folder, customers=customers, orders=orders))  # and the SQL lists the counted rows
    assert "customers.customer_id is not unique" in results(p)
    dates = next(x for x in p.data["date_checks"] if {x["later"]["column"], x["earlier"]["column"]} == {"order_date", "signup_date"})
    assert (dates["violations"], dates["rows_compared"]) == (1, 396) and [str(x["key"]) for x in dates["worst"]] == ["7"]
    copied = next(x for x in p.data["rules"] if x["kind"] == "copied_column" and x["table"] == "orders")
    assert (copied["exceptions"], copied["rows_checked"]) == (1, 396) and [str(x["key"]) for x in copied["examples"]] == ["9"]


def test_totals_of_a_parent_that_two_rows_share(folder, tmp_path):
    """The lines of order 9 can belong to either of the two orders 9: both are left out, and the others are compared once."""
    r = random.Random(9)
    items = [{"item_id": i, "order_id": i % 200 + 1, "amount": r.randint(100, 9900) / 100} for i in range(1, 801)]
    orders = [{"order_id": i, "city": r.choice(["Oslo", "Bonn", "Rome"]), "total": round(sum(x["amount"] for x in items if x["order_id"] == i), 2)} for i in range(1, 201)]
    orders[4]["total"] += 10
    orders.append({"order_id": 9, "city": "Oslo", "total": 12345.67})
    p = with_files(tmp_path / "rows", write(folder, orders=orders, order_items=items))
    t = next(x for x in p.data["totals"] if x["parent"]["column"] == "total")
    assert t["mismatches"] == 1 and t["parents_compared"] == 199 and [str(x["key"]) for x in t["worst"]] == ["5"]


def test_a_key_that_is_empty_in_some_rows(folder):
    t = shop()
    t["customers"][40]["customer_id"] = None
    r = results(profile(write(folder, **t)))["customers.customer_id is empty in some rows"]
    assert r["exceptions"] == 1 and "1 row has none" in r["summary"]


def test_an_invoice_number_that_is_used_twice(folder):
    t = shop()
    t["orders"][70]["invoice_no"] = t["orders"][30]["invoice_no"]
    r = results(profile(write(folder, **t)), sure=False)["orders.invoice_no is not unique"]  # one invoice may be for two orders
    assert r["exceptions"] == 2 and "INV-00031" in r["summary"]
    t["products"] = [{"product_id": i, "sku": f"P{1000 + i}", "price": i / 2} for i in range(1, 121)]
    t["products"][9]["sku"] = t["products"][8]["sku"]
    assert results(profile(write(folder, **t)))["products.sku is not unique"]["exceptions"] == 2


# ------------------------------------------------------------------ copies

def test_rows_that_are_there_twice(folder):
    t = shop()
    t["orders"] += [dict(x) for x in t["orders"][100:104]]
    found = results(profile(write(folder, **t)))
    assert list(found) == ["orders copies of rows"]  # and not also: the key is not unique
    assert found["orders copies of rows"]["exceptions"] == 4 and "4 rows are exact copies of other rows" in found["orders copies of rows"]["summary"]


def test_everything_loaded_twice(folder):
    t = shop()
    t["orders"] += [dict(x) for x in t["orders"]]
    p = profile(write(folder, **t))
    assert results(p)["orders copies of rows"]["summary"] == "every row is there 2 times: the data was probably loaded more than once"
    assert [l["id"] for l in p.accepted_links] == ["orders.customer_id -> customers.customer_id"]


def test_a_table_without_a_key(folder):
    r = random.Random(2)
    visits = [{"visitor": r.randint(1, 80), "page": r.choice(["home", "cart", "help"]), "at": dt.datetime(2024, 1, 1) + dt.timedelta(minutes=37 * i)} for i in range(500)]
    visits += [dict(x) for x in visits[200:206]]
    assert results(profile(write(folder, visits=visits)))["visits copies of rows"]["exceptions"] == 6


@pytest.mark.parametrize("rows", [
    pytest.param(lambda r: {"class": r.randint(1, 3), "sex": r.choice("mf"), "age": r.randint(1, 70), "survived": r.randint(0, 1)}, id="passengers"),
    pytest.param(lambda r: {"question": r.randint(1, 5), "answer": r.randint(1, 5)}, id="survey"),
    pytest.param(lambda r: {"product": r.choice(["pen", "book", "cup"]), "quantity": r.randint(1, 4), "price": r.choice([1.5, 9.9, 4.0])}, id="till"),
])
def test_rows_that_are_the_same_by_chance(folder, rows):
    r = random.Random(9)
    p = profile(write(folder, answers=[rows(r) for _ in range(900)]))
    assert not [x for x in p.data["value_checks"] if x["kind"] == "copied_rows"]


def test_the_same_but_for_the_key(folder):
    t = shop()
    t["orders"].append(dict(t["orders"][300], order_id=601))
    r = results(profile(write(folder, **t)), sure=False)["orders.order_id copies but for the key"]
    assert r["exceptions"] == 1 and "in every column but this one" in r["summary"]


def log(r, rows):
    return [{"logged_at": dt.datetime(2024, 1, 1) + dt.timedelta(minutes=7 * i), "sensor": r.randint(1, 9), "temp": round(r.gauss(20, 5), 1)} for i in range(rows)]


def test_a_part_of_a_file_that_was_loaded_twice(folder):
    """The time decides the rest of the row, so many equal rows could be how the table is. But they are all there twice, and none three times."""
    r = random.Random(4)
    rows = log(r, 1200)
    again = [dict(x) for x in rows[300:600]]
    p = profile(write(folder, at_the_end=rows + again, sorted=sorted(rows + again, key=lambda x: x["logged_at"]), three_times=rows + again + again))
    found = {x["table"]: x for x in results(p).values()}
    assert {t: (x["exceptions"], x["summary"].split(": ")[1]) for t, x in found.items()} == {
        "at_the_end": (300, "a part of the data was probably loaded twice"), "sorted": (300, "a part of the data was probably loaded twice"),
        "three_times": (600, "a part of the data was probably loaded 3 times")}
    assert "rows 1,201 to 1,500 are the same as 301 to 600, in the same order" in found["at_the_end"]["evidence"]
    assert "300 rows are there twice and all others once" in found["sorted"]["evidence"]


def test_a_second_load_with_new_numbers(tmp_path):
    r = random.Random(6)
    rows = [{"lead_id": i, "source": r.choice(["web", "fair"]), "town": r.choice(["Oslo", "Bonn", "Rome"]), "budget": r.randint(1, 10 ** 6),
             "note": None if i % 3 else "call", "created_at": f"2024-05-{1 + i // 40:02d} 10:00:00"} for i in range(1, 801)]
    rows += [dict(x, lead_id=2000 + i, created_at="2024-06-20 09:30:00") for i, x in enumerate(rows[100:400])]
    con = sqlite3.connect(tmp_path / "crm.sqlite")
    con.execute("CREATE TABLE leads (lead_id INTEGER, source TEXT, town TEXT, budget INTEGER, note TEXT, created_at TEXT)")
    con.executemany("INSERT INTO leads VALUES (?, ?, ?, ?, ?, ?)", [list(x.values()) for x in rows])
    con.commit()
    found = results(profile(tmp_path / "crm.sqlite"))["leads.lead_id copies but for the key"]
    assert found["summary"] == ("300 rows are the same as another row in every column but this one and created_at: a part of the data was probably "
                                "loaded twice, with new numbers")
    assert found["evidence"] == ["lead_id 2000 to 2299 are the same as 101 to 400, in the same order"]
    listed = con.execute(found["sql"]).fetchall()
    assert len(listed) == found["exceptions"] == 300 and listed[0][-3:] == (2, 101, 2000)
    con.close()


@pytest.mark.parametrize("rows", [
    pytest.param(lambda r: [{"seat_id": i, "hall": i // 400, "line": i // 20 % 20, "kind": "wood" if i % 400 < 200 else "plush", "price": 9 + i // 20 % 20}
                            for i in range(1200)], id="twenty seats in every row"),
    pytest.param(lambda r: [{"id": 2 * i + k, "town": x[0], "held_on": x[1], "visitors": x[2]} for i, x in enumerate(
        (r.choice(["Oslo", "Bonn"]), DAY + dt.timedelta(days=r.randint(0, 900)), r.randint(100, 9999)) for _ in range(600)) for k in (0, 1)], id="two rows for each match"),
    pytest.param(lambda r: [{"id": i, "sensor": i % 60, "place": f"P{i % 60}", "model": i % 60 * 7, "unit": "CF"[i % 60 < 9],
                             "created_at": dt.datetime(2024, 1, 1) + dt.timedelta(minutes=3 * i)} for i in range(420)], id="every sensor in turn"),
    pytest.param(lambda r: [dict(zip(("member", "level", "town", "born"), (n, "gs"[n % 2], ["Rome", "Oslo", "Bonn"][n % 3], 1950 + n % 50)))
                            for n in (r.randint(1, 700) for _ in range(1000))], id="members and their visits"),
])
def test_what_is_there_more_than_once_for_a_reason(folder, rows):
    p = profile(write(folder, things=rows(random.Random(3))))
    assert not [x for x in p.data["value_checks"] if x["kind"] == "copied_rows"]


# ------------------------------------------------------------------ what is missing

def test_rows_with_next_to_nothing_in_them(folder):
    t = shop()
    for i in (20, 50):
        t["customers"][i] |= dict.fromkeys(("name", "city", "since", "points"))
    r = results(profile(write(folder, **t)))["customers nearly empty rows"]
    assert r["exceptions"] == 2 and [x["key"] for x in r["examples"]] == ["21", "51"]


def test_a_link_that_a_few_rows_leave_empty(folder):
    t = shop()
    t["orders"][80]["customer_id"] = t["orders"][90]["customer_id"] = None
    r = results(profile(write(folder, **t)))["orders.customer_id is missing"]
    assert r["exceptions"] == 2 and "though all the other 598 rows do" in r["summary"] and [x["key"] for x in r["examples"]] == ["81", "91"]
    for x in t["orders"][100:140]:
        x["customer_id"] = None  # many: guests can order, too
    assert results(profile(write(folder, **t))) == {}


# ------------------------------------------------------------------ over time

def test_a_column_that_is_not_filled_any_more(folder):
    t = shop()
    for x in t["orders"][401:]:  # from one day to the next
        x["source"] = None
    r = results(profile(write(folder, **t)))["orders.source is not filled any more"]
    end = t["orders"][400]["order_date"]
    later = sum(x["order_date"] > end for x in t["orders"])
    assert r["exceptions"] == later and f"empty in all {later} rows after {end} (order_date), but filled in 100% of the rows before" in r["summary"]
    for x in t["orders"][:400:3]:
        x["source"] = None  # often empty before, too
    assert results(profile(write(folder, **t))) == {}


def test_days_without_rows(folder):
    t = shop()
    t["orders"] = [x for x in t["orders"] if not DAY + dt.timedelta(days=90) <= x["order_date"] < DAY + dt.timedelta(days=104)]
    r = results(profile(write(folder, **t)), sure=False)["orders.order_date days without rows"]
    assert "no rows from 2024-03-30 to 2024-04-14 (14 days in between)" in r["summary"] and r["sql"] is None
    t["orders"] = [x for x in t["orders"] if x["order_date"].month % 3]  # whole months are missing again and again: that is how it is
    assert not results(profile(write(folder, **t)), sure=False)


# ------------------------------------------------------------------ the end of a sheet

@pytest.mark.parametrize("rows, said", [(65_535, "older Excel files"), (65_536, "older Excel files"), (65_000, None)])
def test_a_file_that_ends_where_a_sheet_ends(folder, rows, said):
    (folder / "readings.csv").write_text("reading_id,value\n" + "\n".join(f"{i},{i * 7 % 1000}" for i in range(1, rows + 1)), encoding="utf-8")
    found = results(profile(folder))
    assert bool(found) == bool(said)
    if said:
        assert said in found["readings ends where a sheet ends"]["summary"] and found["readings ends where a sheet ends"]["exceptions"] == rows


# ------------------------------------------------------------------ the SQL

def test_the_sql_lists_the_counted_rows(tmp_path):
    t = shop()
    t["customers"][40]["customer_id"], t["customers"][60]["customer_id"] = 17, None
    t["products"] = [{"product_id": i, "sku": f"P{1000 + i}", "price": i / 2} for i in range(1, 121)]
    t["products"][9]["sku"] = t["products"][8]["sku"]
    t["orders"][80]["customer_id"] = None
    for x in t["orders"][400:]:
        x["source"] = None
    path = tmp_path / "shop.sqlite"
    con = sqlite3.connect(path)
    for name, rows in t.items():
        kinds = {c: "INTEGER" if isinstance(v, int) else "REAL" if isinstance(v, float) else "DATE" if isinstance(v, dt.date) else "TEXT" for c, v in rows[0].items()}
        con.execute(f"CREATE TABLE {name} ({', '.join(f'{c} {k}' for c, k in kinds.items())})")
        con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(kinds))})",
                        [[v.isoformat() if isinstance(v, dt.date) else v for v in r.values()] for r in rows])
    con.commit()
    found = results(profile(path))
    assert set(found) == {"customers.customer_id is not unique", "products.sku is not unique", "orders.customer_id is missing", "orders.source is not filled any more"}
    for name, r in found.items():
        assert len(con.execute(r["sql"]).fetchall()) == r["exceptions"], name
    con.close()


def test_empty_rows_next_to_columns_with_one_value(folder):
    """The currency and the source are there in the empty rows, too: they are the same for all."""
    rows = [{"visit_id": i, "guest": f"Guest {i}", "room": 100 + i % 40, "nights": i % 6 + 1, "price": 50 + i % 90, "currency": "EUR", "source": "import", "batch": 7}
            for i in range(1, 121)]
    for i in (40, 90):
        rows[i].update(guest=None, room=None, nights=None, price=None)
    r = results(profile(write(folder, visits=rows)))["visits nearly empty rows"]
    assert r["exceptions"] == 2 and [x["key"] for x in r["examples"]] == ["41", "91"]
