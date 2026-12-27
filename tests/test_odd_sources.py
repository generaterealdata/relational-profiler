"""What a database may hold that is no plain name and no plain value: names that need quotes, blank keys, and blanks among dates that are stored as
text. The same tables and checks are used for DuckDB and SQLite here, and for the servers in test_databases.py, test_sqlserver.py and test_oracle.py."""

import datetime as dt
import json
import random
import sqlite3
from collections import Counter

import duckdb
import pytest

from relational_profiler import loader, profile
from relational_profiler.conditions import sql_condition
from relational_profiler.sqltext import RESERVED, RESERVED_MORE, dialect, sql_empty, sql_filled, sql_grouped

from conftest import listed, saved, table_statements

DAY0 = dt.date(2024, 1, 1)


# ------------------------------------------------------------------ words that are no names

def refused(run, words, quoted=lambda w: f'"{w}"', source: str = "") -> set[str]:
    """The words that the engine does not take as the bare name of a table and of a column, in the ways the SQL of a report has them."""
    out = set()
    for w in sorted(words):
        table = f"WITH {quoted(w)} AS (SELECT 5 AS {quoted(w)}, 1 AS rp_x{source})"
        try:
            run(f"{table} SELECT c.{w}, SUM(c.{w}) AS rp_sum FROM {w} c WHERE NOT (c.{w} < 0) GROUP BY c.{w}")
            run(f"{table} SELECT {w}, rp_x FROM {w} WHERE {w} > 1 AND {w} IS NOT NULL ORDER BY {w} DESC")
        except Exception:
            out.add(w)
    return out


def known_words() -> set[str]:
    con = duckdb.connect()
    words = {w for w, in con.execute("SELECT keyword_name FROM duckdb_keywords()").fetchall()}
    con.close()
    return words | RESERVED | RESERVED_MORE


@pytest.mark.parametrize("engine", ["duckdb", "sqlite"])
def test_every_word_that_needs_quotes_is_known(engine):
    con = duckdb.connect() if engine == "duckdb" else sqlite3.connect(":memory:")
    found = refused(lambda sql: con.execute(sql).fetchall(), known_words() | {"abort", "conflict", "indexed", "pragma", "reindex", "savepoint", "vacuum"})
    con.close()
    assert {"order", "group", "select"} <= found <= RESERVED, sorted(found - RESERVED)


# ------------------------------------------------------------------ names in the conditions of the user

NAMED = {"orderId": "K", "createdAt": "T", "Order Date": "D", "rank": "K", "Status": "S", "day": "K", "date": "D", "total": "N", "shippedOn": "S", "isActive": "B"}


def days(o: dict, first: str, second: str = "") -> int:
    return dt.date.fromisoformat(o[first]).toordinal() - (dt.date.fromisoformat(o[second]).toordinal() if second else 0)


OWN = [  # a condition of the user, as DuckDB takes it, and which orders break it. Where the value is missing, it holds
    ('createdAt >= "Order Date"', lambda o: o["createdAt"][:10] < o["Order Date"]),
    ('"createdat" IS NOT NULL AND orderid > 5', lambda o: o["orderId"] <= 5),
    ("\"Order Date\" < DATE '2024-01-20'", lambda o: o["Order Date"] >= "2024-01-20"),
    ('rank <> 3 AND "rank" < 6', lambda o: o["rank"] in (3, 6)),
    ("Status = 'new'", lambda o: o["Status"] != "new"),
    ("Status LIKE 'n%' OR rank == 2", lambda o: o["Status"][0] != "n" and o["rank"] != 2),
    ("Status <> 'old'", lambda o: o["Status"] == "old"),
    ("length(Status) = 3 AND len(Status) < 4", lambda o: False),
    ("rank / 2 <= 2", lambda o: o["rank"] > 4),  # 5 / 2 is 2.5
    ("100 / orderId > 2", lambda o: orderly(100 / o["orderId"]) <= 2),
    ("total / rank < 20 OR rank = 0", lambda o: o["rank"] and o["total"] / o["rank"] >= 20),
    ('date - "Order Date" <= 30', lambda o: days(o, "date", "Order Date") > 30),
    ('"Order Date" + 31 >= date', lambda o: days(o, "Order Date") + 31 < days(o, "date")),
    ('date - 31 <> "Order Date"', lambda o: days(o, "date", "Order Date") == 31),
    ('createdAt < "Order Date" + INTERVAL 24 HOUR', lambda o: o["createdAt"][:10] > o["Order Date"]),
    ("createdAt + INTERVAL '2 weeks' >= date", lambda o: days(o, "date") - days({"x": o["createdAt"][:10]}, "x") > 14),
    ("isActive OR rank > 4", lambda o: not o["isActive"] and o["rank"] <= 4),
    ("NOT isActive OR rank < 5", lambda o: o["isActive"] and o["rank"] >= 5),
    ("isActive = true OR orderId > 100", lambda o: not o["isActive"] and o["orderId"] <= 100),
    ("isActive == false OR day BETWEEN 1 AND rank", lambda o: o["isActive"] and not 1 <= o["day"] <= o["rank"]),
    ("day < 30 AND date > DATE '2024-02-10'", lambda o: o["day"] == 30 or o["date"] <= "2024-02-10"),
    ('"date" IS NOT NULL AND Total > 0', lambda o: o["total"] <= 0),
    ("shippedOn >= '2024-01-05'", lambda o: (o["shippedOn"] or "9") < "2024-01-05"),
    ("shippedOn <> ''", lambda o: o["shippedOn"] == ""),
    ("shippedon IS NOT NULL", lambda o: not o["shippedOn"]),
    ("\"shippedOn\" LIKE '2024-01-1%' OR rank = 1", lambda o: (o["shippedOn"] or "2024-01-1")[8] != "1" and o["rank"] != 1),
    ("createdAt < TIMESTAMP '2024-01-20 00:00:00'", lambda o: o["createdAt"] >= "2024-01-20"),
    ('orders.rank < 6 AND orders."Order Date" IS NOT NULL', lambda o: o["rank"] == 6)]


def named_orders() -> list[dict]:
    days = [f"{i % 28 + 1:02d}" for i in range(202)]
    return [{"orderId": i, "createdAt": f"2024-01-{days[i]} 10:00:00", "Order Date": f"2024-01-{days[i + (i % 10 == 0)]}", "rank": i % 7, "Status": ["OLD", "new", "New", "new", "old"][i % 5], "isActive": i % 3 > 0,
             "day": i % 31, "date": f"2024-02-{days[i]}", "total": i * 1.5 - 3 * (i == 2), "shippedOn": "" if i % 8 == 0 else None if i % 9 == 0 else f"2024-01-{days[i]}"}
            for i in range(1, 201)]


def orderly(x: float) -> float:
    return round(x, 9)


def named_table(types: dict[str, str], quoted=lambda x: f'"{x}"', prefix: str = "", day: str = "'{}'", time: str = "'{}'", rows_at_once: int = 100) -> list[str]:
    """The statements that make the table of these orders. types: K a whole number, N an amount, D a day, T a time, S a text and B yes or no."""
    how = {"D": day, "T": time, "S": "'{}'", "K": "{}", "N": "{}", "B": "{}" if types["B"] == "BOOLEAN" else "{:d}"}
    rows = [f"({', '.join('NULL' if o[c] is None else how[k].format(o[c]) for c, k in NAMED.items())})" for o in named_orders()]
    out = [f"CREATE TABLE {prefix}{quoted('orders')} ({', '.join(f'{quoted(c)} {types[k]}' for c, k in NAMED.items())}, PRIMARY KEY ({quoted('orderId')}))"]
    return out + [f"INSERT INTO {prefix}{quoted('orders')} VALUES {', '.join(rows[i:i + rows_at_once])}" for i in range(0, len(rows), rows_at_once)]


def named_checks(folder):
    return saved(folder, "checks:\n" + "".join(f"  - condition: orders\n    sql: {json.dumps(sql)}\n" for sql, _ in OWN) + """
  - never_empty: orders.shippedOn
    where: rank = 2 AND "Status" = 'new'
  - unique: orders.rank
    where: orderId < 20
  - row_count: orders
    min: 1000
    where: '"rank" = 1'
  - one_of: orders.Status
    values: [new, old]
  - matches: orders.Status
    pattern: "[a-z]+"
  - unique: orders.(Status, rank)
    where: orderId <= 40
""")


def check_named(p, run, blank: bool = True) -> None:
    """blank: this database keeps '' and NULL apart, as all do but Oracle."""
    orders = [o if blank else {**o, "shippedOn": o["shippedOn"] or None} for o in named_orders()]
    *own, never, unique, count, one_of, matches, both = p.data["checks"]
    found = {sql: c["exceptions"] for (sql, _), c in zip(OWN, own)}
    assert found == {sql: sum(map(broken, orders)) for sql, broken in OWN}
    assert never["exceptions"] == sum(o["rank"] == 2 and o["Status"] == "new" and not o["shippedOn"] for o in orders) > 0
    assert unique["exceptions"] and run(count["sql"].rstrip(";"))[0][0] == sum(o["rank"] == 1 for o in orders)
    assert one_of["exceptions"] == matches["exceptions"] == sum(o["Status"] in ("New", "OLD") for o in orders)
    pairs = Counter((o["Status"], o["rank"]) for o in orders[:40])
    assert both["exceptions"] == 40 - len(pairs) and len(run(both["sql"].rstrip(";"))) == sum(n for n in pairs.values() if n > 1) < 40
    listed(p, run)


@pytest.mark.parametrize("engine, time", [("duckdb", "TIMESTAMP"), ("duckdb", "TIMESTAMPTZ"), ("sqlite", "TIMESTAMP")])
def test_names_in_the_conditions_of_the_user(tmp_path, engine, time):
    path = tmp_path / f"shop.{engine}"
    con = duckdb.connect(str(path)) if engine == "duckdb" else sqlite3.connect(path)
    for s in named_table({"K": "INTEGER", "N": "DECIMAL(10, 2)", "D": "DATE", "T": time, "S": "VARCHAR(20)", "B": "BOOLEAN" if engine == "duckdb" else "BOOLEAN "},
                         time="'{}'" if time == "TIMESTAMP" else "'{}+00'"):
        con.execute(s)
    con.commit()
    con.close()
    p = profile(path, config=named_checks(tmp_path))
    con = duckdb.connect(str(path), read_only=True) if engine == "duckdb" else sqlite3.connect(path)
    if time == "TIMESTAMPTZ":
        con.execute("SET TimeZone = 'America/New_York'")
    check_named(p, lambda sql: con.execute(sql).fetchall())
    con.close()


# ------------------------------------------------------------------ numbers that are kept as text

TEXT_CHECKS = {  # a check on order_lines, and which lines break it. As texts, 9 is more than 10
    "between: order_lines.weight\n    min: 5": lambda x: float(x["weight"]) < 5, "between: order_lines.asked\n    min: 3\n    max: 11": lambda x: not 3 <= int(x["asked"]) <= 11,
    "compare: order_lines.weight < order_lines.gross_weight": lambda x: float(x["weight"]) >= float(x["gross_weight"]), "compare: order_lines.sent <= order_lines.asked": lambda x: int(x["sent"]) > int(x["asked"]),
    "one_of: order_lines.asked\n    values: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]": lambda x: int(x["asked"]) > 12, "between: order_lines.order_id\n    min: 10": lambda x: int(x["order_id"]) < 10,
    "length: order_lines.asked\n    max: 1": lambda x: len(x["asked"]) > 1}


def text_numbers() -> dict[str, list[dict]]:
    """As in databases that grew: the key of a customer is a number in one table and a text in the other. Three orders have a customer that does not exist, and
    two one that is no number at all; two totals and two counts are wrong."""
    r = random.Random(3)
    customers = [{"customer_id": i, "name": f"Shop {i}", "order_count": 0} for i in range(1, 81)]
    orders, lines = [], []
    for i in range(1, 301):
        mine = [round(r.uniform(1, 99), 2) for _ in range(r.randint(1, 4))]
        for amount in mine:
            n = len(lines) + 1
            weight, asked = n * 1.5 % 40, n % 14 + 1
            lines.append({"line_id": n, "order_id": str(i), "amount": amount, "weight": f"{weight:g}", "gross_weight": f"{weight + 1.5 if n % 25 else weight - 1:g}",
                          "asked": str(asked), "sent": str(asked - (n % 30 == 0) + (n % 17 == 0))})
        customer = {4: 904, 50: 950, 77: 977, 121: "C-7", 122: "C-7"}.get(i) or r.randint(1, 80)
        orders.append({"order_id": i, "customer_id": str(customer), "total": round(sum(mine) + {11: 7, 201: -3}.get(i, 0), 2)})
    counts = Counter(o["customer_id"] for o in orders)
    for c in customers:
        c["order_count"] = counts[str(c["customer_id"])] + 2 * (c["customer_id"] in (9, 33))
    return {"customers": customers, "orders": orders, "order_lines": lines}


def text_number_checks(folder):
    return saved(folder, "checks:\n" + "".join(f"  - {x}\n" for x in TEXT_CHECKS))


def check_text_numbers(p, run) -> None:
    lines = text_numbers()["order_lines"]
    assert [c["exceptions"] for c in p.data["checks"]] == [sum(map(breaks, lines)) for breaks in TEXT_CHECKS.values()]
    assert {x["id"].lower(): x["health"]["orphans"]["rows"] for x in p.accepted_links} == {"orders.customer_id -> customers.customer_id": 5, "order_lines.order_id -> orders.order_id": 0}
    totals = {t["id"].lower(): t for t in p.data["totals"]}
    assert {k: t["mismatches"] for k, t in totals.items()} == {"orders.total = sum(order_lines.amount)": 2, "customers.order_count = count(orders)": 2}
    assert [len(run(t["sql"].rstrip(";"))) for t in totals.values()] == [2, 2]
    listed(p, run)


@pytest.mark.parametrize("engine", ["duckdb", "sqlite"])
def test_numbers_that_are_kept_as_text(tmp_path, engine):
    from test_rows_out import with_files  # which uses the tables of this file

    path = tmp_path / f"shop.{engine}"
    con = duckdb.connect(str(path)) if engine == "duckdb" else sqlite3.connect(path)
    for s in table_statements(text_numbers(), {int: "INTEGER", float: "DECIMAL(14, 4)", str: "VARCHAR(200)"}):
        con.execute(s)
    con.commit()
    con.close()
    p = with_files(tmp_path / "rows", path, config=text_number_checks(tmp_path))
    con = duckdb.connect(str(path), read_only=True) if engine == "duckdb" else sqlite3.connect(path)
    check_text_numbers(p, lambda sql: con.execute(sql).fetchall())
    con.close()


# ------------------------------------------------------------------ days that no calendar has

GAPS = ["shipped IS NOT NULL", "shipped >= '2024-06-01'", "shipped IS NULL OR shipped > ordered", "NOT (shipped < ordered)", "shipped - ordered < 20", "ordered + 15 > shipped",
        "seen >= '2024-06-01'", "seen < shipped", "seen BETWEEN '2024-03-01' AND '2024-09-01'", "coalesce(shipped, ordered) >= ordered", "CAST(seen AS DATE) >= ordered"]


def gap_table(time: str, days: list[str], times: list[str], rows_at_once: int = 300) -> list[str]:
    """300 orders; 33 were shipped on one of these days and 27 seen at one of these times. 21 were not shipped, and 16 not seen."""
    rows = []
    for i in range(1, 301):
        a = DAY0 + dt.timedelta(days=i % 200)
        b = f"'{days[i % len(days)]}'" if i % 9 == 0 else "NULL" if i % 13 == 0 else f"'{a + dt.timedelta(days=i % 40 - 2)}'"
        c = f"'{times[i % len(times)]}'" if i % 11 == 0 else "NULL" if i % 17 == 0 else f"'{a + dt.timedelta(days=i % 5)} {i % 24:02d}:30:00'"
        rows.append(f"({i}, '{a}', {b}, {c})")
    return [f"CREATE TABLE orders (order_id INTEGER PRIMARY KEY, ordered DATE, shipped DATE, seen {time})",
            *(f"INSERT INTO orders VALUES {', '.join(rows[i:i + rows_at_once])}" for i in range(0, 300, rows_at_once))]


def gap_checks(folder, *more: str):
    return saved(folder, "checks:\n" + "".join(f"  - condition: orders\n    sql: {json.dumps(x)}\n" for x in (*GAPS, *more)))


@pytest.mark.parametrize("time", ["TIMESTAMP", "TIMESTAMPTZ"])
def test_conditions_on_days_that_no_calendar_has(tmp_path, time):
    path = tmp_path / "shop.duckdb"
    con = duckdb.connect(str(path))
    con.execute("SET TimeZone = 'UTC'")
    for s in gap_table(time, ["0044-03-15 (BC)", "12024-01-01"], ["0044-03-15 (BC) 10:00:00", "infinity"]):
        con.execute(s)
    con.close()
    p = profile(path, config=gap_checks(tmp_path))
    con = duckdb.connect(str(path), read_only=True)
    con.execute("SET TimeZone = 'America/New_York'")
    listed(p, lambda sql: con.execute(f"SELECT count(*) FROM ({sql})").fetchall()[0][0] * [()])  # Python has no day for them
    con.close()
    assert [c["exceptions"] for c in p.data["checks"]][:2] == [21, 209]


# ------------------------------------------------------------------ blanks

def blank_shop() -> dict[str, list[dict]]:
    """Visits of people, some of them without a person: '' and not NULL. One has a person that does not exist, one a quantity below zero. And parcels with
    the day they were shipped as text, where '', spaces, n/a and NULL all say that they were not: six were entered twice, two left before they were ordered,
    and one has broken letters."""
    r = random.Random(3)
    people = [{"person_no": f"C{i:03d}", "full_name": f"Person {i}"} for i in range(1, 61)]
    visits = [{"visit_id": i, "person_no": "" if i % 20 == 0 else "  " if i == 33 else "C999" if i == 7 else r.choice(people)["person_no"], "qty": -3 if i == 61 else r.randrange(1, 90)} for i in range(1, 401)]
    parcels = []
    for i in range(1, 301):
        day = DAY0 + dt.timedelta(days=r.randrange(300))
        shipped = ["", "  ", "n/a", None][i // 10 % 4] if i % 10 == 0 else (day + dt.timedelta(days=-2 if i in (15, 26) else r.randrange(1, 40))).isoformat()
        parcels.append({"parcel_id": i, "person_no": r.choice(people)["person_no"], "amount": round(r.uniform(5, 900), 2),
                        "contents": "Cr\u00c3\u00aapes 12" if i == 47 else f"{r.choice(['Pens', 'Food', 'Books'])} {r.randrange(1000)}", "ordered_on": day.isoformat(), "shipped_on": shipped})
    for i in range(6):  # entered again, and the open day is written in another way
        parcels.append({**parcels[10 * i + 9], "parcel_id": 301 + i, "shipped_on": ["n/a", None, "", "  "][i % 4]})
    return {"people": people, "visits": visits, "parcels": parcels}


def check_blanks(p, run) -> None:
    link = next(x for x in p.accepted_links if x["child"]["table"].lower() == "visits")
    assert (link["health"]["orphans"]["rows"], link["health"]["child_nulls"]) == (1, 21)
    found = {r["id"].lower(): r["exceptions"] for r in p.data["value_checks"]}
    assert found == {"parcels.parcel_id copies but for the key": 6, "visits.qty negative": 1, "parcels.contents broken letters": 1}, found
    assert [(r["id"].lower(), r["violations"]) for r in p.data["date_checks"]] == [("parcels.shipped_on >= parcels.ordered_on", 2)]
    listed(p, run)


def test_blanks_in_the_sql_of_each_engine(tmp_path):
    """In Oracle, '' is NULL, and nothing is NOT IN a list with a NULL in it."""
    con = duckdb.connect(str(tmp_path / "x.duckdb"))
    con.execute("CREATE TABLE bills AS SELECT i AS bill_id, CASE i % 9 WHEN 1 THEN '' WHEN 2 THEN '  ' WHEN 3 THEN 'n/a' WHEN 4 THEN NULL ELSE '2024-05-0' || (i % 9 + 1) END AS paid_on, "
                "CASE i % 9 WHEN 1 THEN '' ELSE '2024-05-01' END AS due_on FROM range(1, 100) t(i)")
    con.close()
    db = loader.load(tmp_path / "x.duckdb")
    paid, due = db.table("bills").column("paid_on"), db.table("bills").column("due_on")
    for engine, filled, kept, all_said in (
            ("postgresql", "(paid_on IS NOT NULL AND LOWER(TRIM(paid_on)) NOT IN ('', 'n/a'))", "(due_on IS NOT NULL AND TRIM(due_on) <> '')", "NULLIF(due_on, '') > '2024'"),
            ("oracle", "(\"paid_on\" IS NOT NULL AND TRIM(\"paid_on\") IS NOT NULL AND LOWER(TRIM(\"paid_on\")) NOT IN ('n/a'))", "TRIM(\"due_on\") IS NOT NULL",
             "NULLIF(\"due_on\", '') > '2024'")):
        with dialect(engine):
            assert (sql_filled(paid), sql_filled(due)) == (filled, kept)
            assert sql_empty(paid) == f"NOT {filled}" and sql_empty(due) == (f"NOT {kept}" if " AND " in kept else "TRIM(\"due_on\") IS NULL")
            assert sql_condition(db.table("bills"), "due_on > '2024'") == all_said
            listed_as, by = sql_grouped([paid, due])  # due_on is blank in one way only, so it can stay as it is
            assert by.startswith("CASE WHEN ") and by.endswith(due_on := ('"due_on"' if engine == "oracle" else "due_on")) and listed_as.endswith(f", {due_on}")
    db.con.close()