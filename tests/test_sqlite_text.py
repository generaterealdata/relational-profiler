"""SQLite files that were filled from text files, where '' stands for nothing and a number can be text (sqlitetext.py), blank keys in every source,
and what the conditions of the user say about blanks. Such a file gives the same findings as the text files themselves, and the SQL that is shown
lists the counted rows in the file as it is."""

import datetime as dt
import json
import random
import sqlite3

import duckdb
import pytest

from relational_profiler import compare, explore, loader, profile, write_all
from relational_profiler.loader import InputError
from relational_profiler.conditions import sql_condition
from relational_profiler.sqltext import dialect

from conftest import listed, saved, write_csv
from test_odd_values import column, said
from test_rows_out import read, with_files

DAY0 = dt.date(2025, 1, 1)


def shop() -> dict[str, tuple[str, list[list]]]:
    """table -> (its columns, its rows as a text file has them), with an open field here and there, and one mistake of each kind."""
    r = random.Random(4)
    customers = [[i, f"{r.choice(['Anna', 'Ben', 'Clara'])} {r.choice(['Adler', 'Bauer', 'Costa', 'Dietz'])}{i}", f"{r.randrange(1000, 99999):05d}", r.choice(["Oslo", "Bergen"]),
                  "" if i % 3 else r.randrange(100, 9000), "true" if i % 4 else "false"] for i in range(1, 121)]
    products = [[f"P-{i:03d}", f"Thing {i}", f"{r.uniform(2, 90):.2f}", "" if i % 4 == 0 else f"{r.uniform(1, 20):.1f}"] for i in range(1, 41)]
    orders, items = [], []
    for i in range(1, 401):
        day, total = DAY0 + dt.timedelta(days=r.randrange(300)), 0
        for _ in range(r.randrange(1, 5)):
            p, q = r.choice(products), r.randrange(1, 9)
            items.append([len(items) + 1, i, p[0], q, p[2], f"{q * float(p[2]):.2f}"])
            total += round(q * float(p[2]), 2)
        orders.append([i, r.choice(customers)[0] if i % 25 else "", day, "" if i % 7 == 0 else day + dt.timedelta(days=r.randrange(1, 9)), f"{total:.2f}"])
    orders[10][4], orders[20][1], orders[30][3], items[40][5], items[50][3] = "999.99", 777, "2024-06-01", "1.11", -4
    return {"customers": ("customer_id INTEGER, full_name TEXT, zip TEXT, city TEXT, credit_limit REAL, newsletter BOOLEAN", customers),
            "products": ("sku TEXT, title TEXT, price REAL, weight REAL", products),
            "orders": ("order_id INTEGER, customer_id INTEGER, order_date DATE, shipped_date DATE, total REAL", orders),
            "order_items": ("item_id INTEGER, order_id INTEGER, sku TEXT, quantity INTEGER, unit_price REAL, line_total REAL", items)}


def filled(path, tables: dict, kind: str | None):
    """A SQLite file with these tables. kind: the type of every column, as programs that import a text file declare it; None: the types of the table."""
    con = sqlite3.connect(path)
    for name, (columns, rows) in tables.items():
        cols = columns.split(", ") if kind is None else [f"{c.rsplit(' ', 1)[0]} {kind}" for c in columns.split(", ")]
        con.execute(f"CREATE TABLE {name} ({', '.join(cols)})")
        con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(cols))})", [[str(v) for v in r] for r in rows])
    con.commit()
    con.close()
    return path


def as_files(folder, tables: dict):
    for name, (columns, rows) in tables.items():
        write_csv(folder, name, [c.rsplit(" ", 1)[0] for c in columns.split(", ")], rows)
    return folder


@pytest.mark.parametrize("kind", ["TEXT", "ANY", "", None], ids=["text", "any", "no type", "types"])
def test_a_file_that_was_filled_from_text_files_says_the_same(folder, kind):
    tables = shop()
    want = [f["message"] for f in profile(as_files(folder / "files", tables)).data["findings"]]
    p = with_files(folder / "rows", filled(folder / "shop.db", tables, kind))
    assert [x for x in said(p) if "declares no foreign keys" not in x] == want and len(want) == 5  # four mistakes, and names of people
    con = sqlite3.connect(folder / "shop.db")
    listed(p, lambda sql: con.execute(sql).fetchall())
    assert [(t["mismatches"], len(con.execute(t["sql"].rstrip(";")).fetchall())) for t in p.data["totals"] if t["mismatches"]] == [(2, 2)]
    con.close()
    kinds = {c["name"]: c["kind"] for t in p.data["tables"] for c in t["columns"]}
    assert (kinds["credit_limit"], kinds["shipped_date"], kinds["newsletter"], kinds["quantity"], kinds["zip"]) == ("integer" if kind is not None else "decimal", "date", "boolean", "integer", "integer")
    assert column(p, "orders", "customer_id")["nulls"] == 16 and column(p, "products", "weight")["nulls"] == 10


def test_every_page_of_such_a_file(folder):
    path = filled(folder / "shop.db", shop(), "TEXT")
    write_all(path, folder / "pages")
    assert column(explore(path), "products", "weight")["type"] == "decimal"
    con = sqlite3.connect(filled(folder / "shop2.db", shop(), "TEXT"))
    con.execute("UPDATE products SET weight = '99.5' WHERE sku = 'P-001'")
    con.execute("UPDATE products SET weight = '' WHERE sku = 'P-002'")
    con.commit()
    con.close()
    changed = {r["table"]: r["changed"] for r in compare(path, folder / "shop2.db").data["rows"]}
    assert changed == {"customers": 0, "products": 2, "orders": 0, "order_items": 0}


NUMBERS = {  # how a column is written -> (what the column is, its smallest and largest value, how many values are empty)
    "us": (lambda i: f"{i * 100.5:,.2f}", "decimal", 100.5, 20100.0, 0), "eu": (lambda i: f"{i * 100.5:,.2f}".replace(",", "x").replace(".", ",").replace("x", "."), "decimal", 100.5, 20100.0, 0),
    "dollar": (lambda i: f"$ {i}.50" if i % 2 else f"${i}", "decimal", 1.5, 200, 0), "zeros": (lambda i: f"{i:05d}", "integer", "00001", "00200", 0),
    "plain": (lambda i: "N/A" if i % 20 == 0 else i, "integer", 1, 199, 10), "ref_id": (lambda i: f"{i}.0", "integer", "1", "200", 0),
    "flag": (lambda i: "" if i % 50 == 0 else ["true", "false"][i % 2], "boolean", False, True, 4), "unused": (lambda i: "", "empty", None, None, 200),
    "share": (lambda i: "" if i % 8 == 0 else "n/a" if i % 9 == 0 else i / 8, "decimal", 0.125, 24.875, 25 + 20), "word": (lambda i: ["a", "b", ""][i % 3], "text", "a", "b", 67)}


@pytest.mark.parametrize("kind", ["TEXT", "ANY", ""], ids=["text", "any", "no type"])
def test_how_the_values_are_read(folder, kind):
    """The same as in a text file, whatever a value looks like, and the conditions of the user can use what was read."""
    names = ["row_id", *NUMBERS]
    rows = [[i, *(how(i) for how, *_ in NUMBERS.values())] for i in range(1, 201)]
    tables = {"m": (", ".join(f"{n} X" for n in names), rows)}
    texts = profile(as_files(folder / "files", tables))
    own = {"us < 5000": 151, "eu < 5000": 151, "dollar <= 100": 100, "zeros <> '00007'": 1, "plain < 100": 95, "plain IS NOT NULL": 10, "ref_id < 50": 151, "flag": 100, "share > 1": 7,
           "word = 'a'": 67, "word <> ''": 67, "plain <> ''": 0, "plain <> 'N/A'": 10, "share NOT IN ('', 'n/a')": 45, "unused IS NULL": 0, "m.us > 0 AND \"m\".\"eu\" > 1000": 9}
    p = with_files(folder / "rows", filled(folder / "m.db", tables, kind), config=saved(folder, "checks:\n" + "".join(f"  - condition: m\n    sql: {json.dumps(x)}\n" for x in own)))

    def notes(c) -> list[str]:  # an open field is '' here and nothing in a text file, so these two are counted together
        return [x for x in c["warnings"] if x != "stored as text; read as numbers" and "read as empty" not in x]

    for name, (_, what, low, high, empty) in NUMBERS.items():
        c, number = column(p, "m", name), kind == "ANY" and name in ("zeros", "ref_id")  # SQLite makes numbers of 00007 and 7.0 there
        low, high = (1, 200) if number and name == "zeros" else (low, high)
        assert (c["kind"], c["min"], c["max"], c["nulls"]) == (what, low, high, empty), c
        assert notes(c) == ([] if number else notes(column(texts, "m", name))), c
    assert {c["id"].split(": ", 1)[1]: c["exceptions"] for c in p.data["checks"]} == own
    con = sqlite3.connect(folder / "m.db")
    listed(p, lambda sql: con.execute(sql).fetchall())
    con.close()


def test_the_sql_says_how_a_table_is_read(folder):
    """A WITH in front, only for the tables and the columns that need it. A table that was designed holds what it says, and needs none."""
    rows = [[i, "" if i % 9 == 0 else i % 40, "-3" if i == 4 else "" if i % 5 == 0 else f"{i % 7}.5", "x"] for i in range(1, 201)]
    p = profile(filled(folder / "a.db", {"parcels": ("parcel_id X, route X, weight X, note X", rows)}, "TEXT"))
    assert [x["sql"] for x in p.data["value_checks"]] == [
        "WITH parcels AS (\n  SELECT parcel_id, route, CAST(NULLIF(weight, '') AS REAL) AS weight, note\n  FROM main.parcels\n)\n"
        "SELECT *\nFROM parcels\nWHERE weight < 0;"], p.data["value_checks"]
    con = sqlite3.connect(folder / "b.db")
    con.execute("CREATE TABLE parcels (parcel_id INTEGER PRIMARY KEY, route TEXT NOT NULL, weight REAL, note TEXT)")
    con.executemany("INSERT INTO parcels VALUES (?, ?, ?, ?)", [(a, b, c or None, d) for a, b, c, d in rows])
    con.commit()
    con.close()
    p = profile(folder / "b.db")
    assert [x["sql"] for x in p.data["value_checks"]] == ["SELECT *\nFROM parcels\nWHERE weight < 0;"]
    assert (column(p, "parcels", "route")["type"], column(p, "parcels", "route")["nulls"]) == ("text", 0)


ODD_NAMES = {"spaces": ("Customer List", "Order List", "Customer ID", "Order ID", "Order Date", "Ship Date", "Weight kg"), "words": ("group", "order", "group_id", "order_id", "from", "to", "values"),
             "commands": ("set", "transaction", "set_id", "transaction_id", "begin", "commit", "update"),
             "quotes": ('cust"omers', "ord'ers", 'cust"id', "ord'id", "date [a]", "date `b`", "w%eight"), "letters": ("straßen", "aufträge", "straße_id", "auftrag_id", "Tag", "Versandtag", "Gewicht")}


@pytest.mark.parametrize("names", ODD_NAMES)
def test_odd_names_in_such_a_file(folder, names):
    r, (customers, orders, customer, order, day, later, weight) = random.Random(4), [f'"{x.replace(chr(34), chr(34) * 2)}"' for x in ODD_NAMES[names]]
    rows = []
    for i in range(1, 601):
        first = DAY0 + dt.timedelta(days=r.randrange(300))
        rows.append([1000 + i, "" if i % 50 == 0 else 9999 if i in (33, 34) else r.randrange(1, 101), first, "" if i % 9 == 0 else first + dt.timedelta(days=-2 if i == 77 else 3),
                     "" if i % 40 == 0 else "12 kg" if i == 333 else -5 if i == 301 else r.randrange(10, 900) / 10])
    path = filled(folder / "odd.db", {customers: (f"{customer} X, city X", [[i, r.choice(["Bern", "Wien", ""])] for i in range(1, 101)]),
                                      orders: (f"{order} X, {customer} X, {day} X, {later} X, {weight} X", rows)}, "TEXT")
    checks = {f"{weight} > 0": 1, f"{later} >= {day}": 1, f"{weight} <> ''": 15, f"{order} > 1005": 5}
    config = "checks:\n" + "".join(f"  - condition: {json.dumps(ODD_NAMES[names][1])}\n    sql: {json.dumps(x)}\n" for x in checks)
    p = with_files(folder / "rows", path, config=saved(folder, config))
    assert [c["exceptions"] for c in p.data["checks"]] == list(checks.values())
    assert [(x["health"]["orphans"]["rows"], x["health"]["child_nulls"]) for x in p.accepted_links] == [(2, 12)]
    con = sqlite3.connect(path)
    listed(p, lambda sql: con.execute(sql).fetchall())
    con.close()


# ------------------------------------------------------------------ dates that are text, some of them blank

VISITS = [(i, None if i % 50 == 0 else "" if i % 10 == 0 else str(DAY0 + dt.timedelta(days=i)), "" if i % 40 == 0 else (DAY0 + dt.timedelta(days=i % 90)).strftime("%d/%m/%Y"),
           None if i % 30 == 0 else "0000-00-00" if i % 9 == 0 else "" if i % 11 == 0 else str(DAY0 + dt.timedelta(days=i % 90)),
           "N/A" if i % 60 == 0 else "" if i % 45 == 0 else f"{DAY0 + dt.timedelta(days=i % 90)} 10:00:00") for i in range(1, 301)]
OWN = {  # a condition -> how many rows break it: an empty value passes every condition, but not one that asks for it
    "shipped <> ''": 24, "TRIM(shipped) <> ''": 24, "shipped > ''": 24, "shipped IS NOT NULL": 30, "shipped >= '2025-02-01'": 27, "shipped LIKE '2025-%'": 0, "LENGTH(shipped) = 10": 0,
    "COALESCE(shipped, '') <> ''": 30, "shipped = '' OR shipped < '2025-02-01'": 243, "paid <> ''": 7, "paid LIKE '%/2025'": 0, "paid IS NOT NULL": 7, "closed <> '0000-00-00'": 30,
    "closed IS NOT NULL": 64, "closed <> ''": 24, "closed >= '2025-01-10'": 30, "seen <> 'N/A'": 5, "seen NOT IN ('', 'N/A')": 10, "seen < '2025-03-01'": 91, "visits.shipped <> ''": 24}


@pytest.mark.parametrize("source", ["sqlite", "sqlite dates", "duckdb", "parquet"])
def test_blank_dates_in_the_conditions_of_the_user(tmp_path, source):
    columns, sqlite = ["visit_id", "shipped", "paid", "closed", "seen"], source.startswith("sqlite")
    path, day = tmp_path / ("visits.db" if sqlite else "visits.duckdb"), "DATE" if source == "sqlite dates" else "TEXT" if sqlite else "VARCHAR"
    con = (sqlite3 if sqlite else duckdb).connect(str(path))
    con.execute(f"CREATE TABLE visits (visit_id INTEGER PRIMARY KEY, {', '.join(f'{c} {day}' for c in columns[1:])})")
    con.executemany("INSERT INTO visits VALUES (?, ?, ?, ?, ?)", VISITS)
    if source == "parquet":
        path = tmp_path / "visits.parquet"
        con.execute(f"COPY visits TO '{path.as_posix()}' (FORMAT PARQUET)")
    con.commit()
    con.close()
    more = {"never_empty: visits.shipped": 30, "between: visits.shipped\n    min: 2025-02-01": 27, "never_empty: visits.visit_id\n    where: shipped IS NULL": 0, "length: visits.paid\n    max: 9": 293}
    config = "checks:\n" + "".join(f"  - condition: visits\n    sql: {json.dumps(x)}\n" for x in OWN) + "".join(f"  - {x}\n" for x in more)
    p = with_files(tmp_path / "rows", path, config=saved(tmp_path, config))
    assert {c["kind"] for t in p.data["tables"] for c in t["columns"][1:]} == {"date", "timestamp"}
    found = [c["exceptions"] or 0 for c in p.data["checks"]]
    assert found == [*OWN.values(), *more.values()], [(x, a, b) for x, a, b in zip([*OWN, *more], found, [*OWN.values(), *more.values()]) if a != b]
    con = sqlite3.connect(path) if sqlite else duckdb.connect(str(tmp_path / "visits.duckdb"), read_only=True)
    listed(p, lambda sql: con.execute(sql).fetchall())
    con.close()


def test_a_date_of_sqlite_in_a_condition(folder):
    """It is always text there: LIKE works, and a column with blanks can be compared with one that has none. So does what DuckDB can do with a date."""
    rows = [(i, str(DAY0 + dt.timedelta(days=i)), "" if i % 5 == 0 else str(DAY0 + dt.timedelta(days=i - (i == 12) * 3)), f"{DAY0 + dt.timedelta(days=i)}T08:00") for i in range(1, 101)]
    con = sqlite3.connect(folder / "trips.db")
    con.execute("CREATE TABLE trips (trip_no INTEGER PRIMARY KEY, first_day DATE, last_day DATE, booked_at DATETIME)")
    con.executemany("INSERT INTO trips VALUES (?, ?, ?, ?)", rows)
    con.commit()
    own = {"first_day LIKE '2025-01-%'": 70, "last_day >= first_day": 1, "first_day < '2025-02-01'": 70, "booked_at LIKE '%T08:00'": 0, "first_day <> ''": 0, "last_day <> ''": 20,
           "year(first_day) = 2025": 0, "first_day + 1 > DATE '2025-01-10'": 8}
    p = profile(folder / "trips.db", config=saved(folder, "checks:\n" + "".join(f"  - condition: trips\n    sql: {json.dumps(x)}\n" for x in own)))
    assert {c["id"].split(": ", 1)[1]: c["exceptions"] for c in p.data["checks"]} == own
    p.data["checks"] = p.data["checks"][:-2]  # the last two are not SQLite's own SQL
    listed(p, lambda sql: con.execute(sql).fetchall())
    con.close()


def test_a_blank_date_does_not_stop_the_reading_of_a_large_table(folder, monkeypatch):
    """The text of a large table is read from a file, where DuckDB 2.0 takes a TRY_CAST for a strict one."""
    monkeypatch.setattr(loader, "LARGE_BYTES", 4)
    for kind in ("DATE", "TEXT", ""):
        path = folder / f"visits{kind}.db"
        con = sqlite3.connect(path)
        con.execute(f"CREATE TABLE visits (visit_id INTEGER PRIMARY KEY, seen {kind}, code TEXT)")
        con.executemany("INSERT INTO visits VALUES (?, ?, ?)", [(i, "" if i % 9 == 0 else str(DAY0 + dt.timedelta(days=i % 90)), f"c{i % 5}") for i in range(1, 501)])
        con.commit()
        con.close()
        for more, empty in (({}, 55), ({"sample": 300}, 33)):
            p = profile(path, **more)
            assert not p.data["skipped"] and (column(p, "visits", "seen")["kind"], column(p, "visits", "seen")["nulls"]) == ("date", empty)


NAMED = {  # the engine -> what is shown for createdAt >= "Order Date" AND rank < 6 AND orders.shipped > '2025-01-01' AND date > DATE '2025-01-01' AND "shipped" <> ''
    "sqlite": "createdAt >= datetime(\"Order Date\") AND rank < 6 AND NULLIF(orders.shipped, '') > '2025-01-01' AND date > '2025-01-01' AND \"shipped\" <> ''",
    "postgresql": "\"createdAt\" >= \"Order Date\" AND rank < 6 AND NULLIF(orders.shipped, '') > '2025-01-01' AND date > DATE '2025-01-01' AND shipped <> ''",
    "mysql": "createdAt >= `Order Date` AND `rank` < 6 AND NULLIF(orders.shipped, '') > '2025-01-01' AND `date` > DATE '2025-01-01' AND shipped <> ''",
    "sqlserver": "createdAt >= [Order Date] AND [rank] < 6 AND NULLIF(orders.shipped, '') > '2025-01-01' AND [date] > '2025-01-01' AND shipped <> ''",
    "oracle": "\"createdAt\" >= \"Order Date\" AND \"rank\" < 6 AND NULLIF(\"orders\".\"shipped\", '') > '2025-01-01' AND \"date\" > DATE '2025-01-01' AND \"shipped\" <> ''"}


@pytest.mark.parametrize("engine", NAMED)
def test_the_names_in_a_condition_are_written_for_the_engine(tmp_path, engine):
    con = duckdb.connect(str(tmp_path / "x.duckdb"))
    con.execute("CREATE TABLE orders AS SELECT i AS order_id, TIMESTAMP '2025-01-01 10:00:00' + INTERVAL 1 DAY * i AS \"createdAt\", DATE '2025-01-01' AS \"Order Date\", i % 5 AS rank, "
                "DATE '2025-01-02' AS date, CASE WHEN i % 7 > 0 THEN '2025-02-03' ELSE '' END AS shipped FROM range(1, 100) t(i)")
    con.close()
    db = loader.load(tmp_path / "x.duckdb")
    with dialect(engine):
        said_by_user = "createdAt >= \"Order Date\" AND rank < 6 AND orders.shipped > '2025-01-01' AND date > DATE '2025-01-01' AND \"shipped\" <> ''"
        assert sql_condition(db.table("orders"), said_by_user) == NAMED[engine]
        assert sql_condition(db.table("orders"), "CAST(shipped AS date) > '2025-01-01' AND year(\"Order Date\") = 2025").startswith("CAST(NULLIF(")
    db.con.close()


# ------------------------------------------------------------------ blank keys

def visits_and_people() -> tuple[list, list]:
    r = random.Random(3)
    people = [(f"C{i:03d}", f"Person {i}") for i in range(1, 61)]
    return people, [(i, "" if i % 20 == 0 else "  " if i == 33 else "C999" if i == 7 else r.choice(people)[0], r.randrange(1, 90)) for i in range(1, 401)]


@pytest.mark.parametrize("source", ["pandas", "polars", "parquet", "duckdb", "sqlite", "sqlite without types"])
def test_a_blank_key_is_no_broken_link(tmp_path, source):
    """'' in a column that refers to another table says that there is nothing to refer to. One row has a customer that does not exist."""
    people, visits = visits_and_people()
    con = duckdb.connect()
    con.execute("CREATE TABLE people (customer_no VARCHAR, full_name VARCHAR); CREATE TABLE visits (visit_id INTEGER, customer_no VARCHAR, qty INTEGER)")
    con.executemany("INSERT INTO people VALUES (?, ?)", people)
    con.executemany("INSERT INTO visits VALUES (?, ?, ?)", visits)
    if source in ("pandas", "polars"):
        frames = pytest.importorskip(source)
        data = {"people": frames.DataFrame({"customer_no": [x[0] for x in people], "full_name": [x[1] for x in people]}),
                "visits": frames.DataFrame({c: [x[i] for x in visits] for i, c in enumerate(["visit_id", "customer_no", "qty"])})}
    elif source == "parquet":
        data = tmp_path / "files"
        data.mkdir()
        for t in ("people", "visits"):
            con.execute(f"COPY {t} TO '{(data / t).as_posix()}.parquet' (FORMAT PARQUET)")
    elif source == "duckdb":
        data = tmp_path / "x.duckdb"
        con.execute(f"ATTACH '{data.as_posix()}' AS x; CREATE TABLE x.people AS FROM people; CREATE TABLE x.visits AS FROM visits; DETACH x")
    else:
        data = tmp_path / "x.db"
        con.close()
        con = sqlite3.connect(data)
        con.execute("CREATE TABLE people (customer_no, full_name)" if "without" in source else "CREATE TABLE people (customer_no TEXT PRIMARY KEY, full_name TEXT)")
        con.execute("CREATE TABLE visits (visit_id, customer_no, qty)" if "without" in source else "CREATE TABLE visits (visit_id INTEGER PRIMARY KEY, customer_no TEXT, qty INTEGER)")
        con.executemany("INSERT INTO people VALUES (?, ?)", people)
        con.executemany("INSERT INTO visits VALUES (?, ?, ?)", visits)
        con.commit()
    p = with_files(tmp_path / "rows", data, orphans_out=tmp_path / "orphans")
    link, = p.accepted_links
    h = link["health"]
    assert (link["id"], h["orphans"]["rows"], h["child_nulls"], h["orphans"]["share"]) == ("visits.customer_no -> people.customer_no", 1, 21, 0.0026)
    assert "without types" in source or link["evidence"][-1] == "21 rows have a blank customer_no ('' and not NULL), which counts as no value"
    assert len(con.execute(h["orphans"]["sql"].rstrip(";")).fetchall()) == 1
    assert [[x["customer_no"] for x in read(f)] for f in p.orphan_files] == [["C999"]]
    con.close()


def test_a_blank_key_and_what_the_database_says(folder):
    """A reference that is declared is checked as the database does it, which takes '' for a value. And a blank key can be a key."""
    people, visits = visits_and_people()
    con = sqlite3.connect(folder / "x.db")
    con.execute("CREATE TABLE people (customer_no TEXT PRIMARY KEY, full_name TEXT)")
    con.execute("CREATE TABLE visits (visit_id INTEGER PRIMARY KEY, customer_no TEXT REFERENCES people(customer_no), qty INTEGER)")
    con.executemany("INSERT INTO people VALUES (?, ?)", people)
    con.executemany("INSERT INTO visits VALUES (?, ?, ?)", visits)
    con.commit()
    o = profile(folder / "x.db").accepted_links[0]["health"]["orphans"]
    assert o["rows"] == len(con.execute("PRAGMA foreign_key_check").fetchall()) == len(con.execute(o["sql"].rstrip(";")).fetchall()) == 22
    con.execute("INSERT INTO people VALUES ('', 'nobody'), ('  ', 'nobody, too')")
    con.commit()
    h = profile(folder / "x.db").accepted_links[0]["health"]
    assert (h["orphans"]["rows"], h["child_nulls"]) == (1, 0)
    con.close()


def test_a_blank_part_of_a_key_of_two_columns(tmp_path):
    pd = pytest.importorskip("pandas")
    r = random.Random(3)
    branches = pd.DataFrame([(c, str(b), ["Mitte", "Nord", "Ost"][b % 3]) for c in ("DE", "FR", "IT") for b in range(1, 9)], columns=["country_code", "branch_no", "district"])
    visits = pd.DataFrame([(i, r.choice(["DE", "FR", "IT"]), "" if i % 25 == 0 else "99" if i == 11 else str(r.randrange(1, 9))) for i in range(1, 301)], columns=["visit_id", "country_code", "branch_no"])
    p = with_files(tmp_path / "rows", {"branches": branches, "branch_visits": visits})
    link = next(x for x in p.accepted_links if x["child"]["columns"] == ["country_code", "branch_no"])
    assert (link["health"]["orphans"]["rows"], link["health"]["child_nulls"]) == (1, 12)
    assert link["evidence"][-1] == "12 rows have a blank part in (country_code, branch_no) ('' and not NULL), which counts as no value"
    con = duckdb.connect()
    con.register("branches", branches)
    con.register("branch_visits", visits)
    assert len(con.execute(link["health"]["orphans"]["sql"].rstrip(";")).fetchall()) == 1
    assert not profile({"branches": branches, "branch_visits": visits[visits["branch_no"] == ""].reset_index(drop=True)}).accepted_links


def test_a_wrong_number_in_a_column_of_numbers(folder):
    """SQLite keeps 12 kg in a REAL column, and says that it is larger than every number. It is there, it is wrong, it is in no sum, and no condition judges it."""
    con = sqlite3.connect(folder / "x.db")
    con.execute("CREATE TABLE parcels (parcel_id INTEGER PRIMARY KEY, weight REAL, price REAL)")
    con.executemany("INSERT INTO parcels VALUES (?, ?, ?)", [(i, "12 kg" if i == 5 else None if i == 9 else i % 17 + 0.5, i) for i in range(1, 301)])
    con.commit()
    own = {"weight < 9": 138, "weight > 9": 160, "weight IS NOT NULL": 1, "weight <> ''": 0, "weight <= 100": 0}
    config = "checks:\n  - never_empty: parcels.weight\n  - between: parcels.weight\n    min: 1\n" + "".join(f"  - condition: parcels\n    sql: {json.dumps(x)}\n" for x in own)
    p = with_files(folder / "rows", folder / "x.db", config=saved(folder, config))
    assert said(p, "values") == ["parcels.weight: 1 of 299 values is not a number: '12 kg'"]
    assert [c["exceptions"] for c in p.data["checks"]] == [1, 17, *own.values()]
    listed(p, lambda sql: con.execute(sql).fetchall())
    assert [x["weight"] for f in p.saved_rows["files"] if "no_numbers" in f.name for x in read(f)] == ["12 kg"]
    con.close()


STRAY = {  # a condition, and which parcels break it: what could not be read as a number or a day is not judged, and coalesce takes it for a missing one
    "weight > 9": lambda w, p, a, b: w is not None and w <= 9, "NOT (weight > 9)": lambda w, p, a, b: w is not None and w > 9,
    "weight * 2 < 20 AND pieces > 3": lambda w, p, a, b: w is not None and w >= 10 or p is not None and p <= 3, "coalesce(weight, 0) > 3": lambda w, p, a, b: (w or 0) <= 3,
    "weight BETWEEN 1 AND 12": lambda w, p, a, b: w is not None and not 1 <= w <= 12, "pieces NOT IN (7, 8)": lambda w, p, a, b: p in (7, 8), "pieces % 2 = 0": lambda w, p, a, b: p is not None and p % 2,
    "weight IS NOT NULL": lambda w, p, a, b: False}


@pytest.mark.parametrize("types", ["INTEGER PRIMARY KEY, REAL, INTEGER, DATE, DATE", ", , , , ", "TEXT, TEXT, TEXT, TEXT, TEXT"], ids=["types", "no types", "text"])
def test_a_value_that_could_not_be_read_is_not_judged(folder, types):
    """12 kg is no weight and next week no day. Each is a finding of its own, and no condition takes it for a number or a day, neither here nor in the SQL."""
    rows = [[i, i % 17 + 0.5, i % 23 + 1, str(DAY0 + dt.timedelta(days=i % 200)), str(DAY0 + dt.timedelta(days=i % 200 + i % 5 - (i == 40)))] for i in range(1, 301)]
    good = [list(r) for r in rows]
    for i, c, v in ((5, 1, "12 kg"), (15, 1, "two"), (25, 2, "7 pcs"), (45, 3, "next week"), (55, 3, "2025-02-30"), (65, 4, "soon")):
        rows[i - 1][c], good[i - 1][c] = v, None
    con = sqlite3.connect(folder / "x.db")
    con.execute(f"CREATE TABLE parcels ({', '.join(f'{n} {t}' for n, t in zip(['parcel_id', 'weight', 'pieces', 'ordered', 'shipped'], types.split(', ')))})")
    con.executemany("INSERT INTO parcels VALUES (?, ?, ?, ?, ?)", [[str(v) for v in r] if types.startswith("TEXT") else r for r in rows])
    con.commit()
    own = {k: sum(map(bool, (breaks(*r[1:]) for r in good))) for k, breaks in STRAY.items()}
    p = with_files(folder / "rows", folder / "x.db", config=saved(folder, "checks:\n" + "".join(f"  - condition: parcels\n    sql: {json.dumps(x)}\n" for x in own)))
    assert {c["id"].split(": ", 1)[1]: c["exceptions"] for c in p.data["checks"]} == own
    listed(p, lambda sql: con.execute(sql).fetchall())
    con.close()
    found = " ".join(said(p, "values"))
    assert all(repr(x) in found for x in ("12 kg", "two", "7 pcs", "next week", "2025-02-30", "soon")), found

def test_a_condition_that_cannot_work_says_so(folder):
    write_csv(folder, "m", ["m_id", "n"], [[i, i] for i in range(1, 50)])
    for sql in ("n <> ''", "nothing > 1", "n >"):
        with pytest.raises(InputError, match="is not a valid condition for m"):
            profile(folder, config=saved(folder, f"checks:\n  - condition: m\n    sql: {json.dumps(sql)}\n"))


def test_a_check_that_cannot_use_a_column_says_what_is_wrong_with_it(folder):
    """One wrong value, and the column of a database file is the text that it always was. A check that ran yesterday must not only say that it cannot run."""
    con = sqlite3.connect(folder / "x.db")
    con.execute("CREATE TABLE trips (trip_no INTEGER PRIMARY KEY, first_day DATE, last_day DATE)")
    con.executemany("INSERT INTO trips VALUES (?, ?, ?)", [(i, "next week" if i == 5 else str(DAY0 + dt.timedelta(days=i)), str(DAY0 + dt.timedelta(days=i + 1))) for i in range(1, 101)])
    con.commit()
    con.close()
    for check in ("compare: trips.first_day <= trips.last_day", "between: trips.first_day\n    min: 2024-01-01", "condition: trips\n    sql: first_day + 1 > DATE '2025-01-10'"):
        with pytest.raises(InputError, match="first_day: 99 of 100 values are dates and 1 value is not, so it was kept as text") as said_so:
            profile(folder / "x.db", config=saved(folder, f"checks:\n  - {check}\n"))
        assert "next week" not in str(said_so.value)


def test_a_file_that_an_import_made(folder):
    """The .import of the SQLite shell since 3.38: columns of the type ANY, in which numbers are numbers."""
    rows = [[i, "" if i % 6 == 0 else i * 1.5, f"{i:04d}", "" if i % 10 == 0 else "yes"] for i in range(1, 121)]
    con = sqlite3.connect(folder / "x.db")
    con.execute('CREATE TABLE IF NOT EXISTS "m"("m_id" ANY, "amount" ANY, "code" ANY, "paid" ANY)')
    con.executemany("INSERT INTO m VALUES (?, ?, ?, ?)", [[float(v) if isinstance(v, float) else v for v in r] for r in rows])
    con.commit()
    con.close()
    p = profile(folder / "x.db", config=saved(folder, "checks:\n  - condition: m\n    sql: amount > 3\n  - never_empty: m.amount\n"))
    assert [(c["name"], c["kind"], c["nulls"]) for c in p.data["tables"][0]["columns"]] == [("m_id", "integer", 0), ("amount", "decimal", 20), ("code", "integer", 0), ("paid", "text", 12)]
    assert [c["exceptions"] for c in p.data["checks"]] == [2, 20] and "stored as text" not in str(p.data["tables"][0]["columns"][1]["warnings"])
    con = sqlite3.connect(folder / "x.db")
    listed(p, lambda sql: con.execute(sql).fetchall())
    con.close()
    assert compare(folder / "x.db", folder / "x.db").data["problems"]["new"] == []