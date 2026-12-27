"""Tables that are parts or versions of one table: a file for each month, the customers of two years, the same tables for each region.
They have the same columns, so each of them looks like the parent of all the others."""

import datetime as dt
import random

import duckdb
import jsonschema
import pytest

from relational_profiler import compare, explore, profile
from relational_profiler.cli import main
from relational_profiler.names import in_common, plain
from relational_profiler.parts import _age, likeness

from conftest import write_csv, write_sqlite
from test_result import schema

ORDERS, PAYMENTS, CUSTOMERS = ["order_id", "customer_id", "order_date", "total"], ["payment_id", "order_id", "paid_on", "amount"], ["customer_id", "name", "city"]
MONTHS = ("2025-01", "2025-02", "2025-03", "2025-04")


def person(r):
    return f"{r.choice(['Ada', 'Ben', 'Cleo', 'Dan', 'Eva', 'Finn', 'Greta', 'Hugo'])} {r.choice(['Berg', 'Holm', 'Klein', 'Lund', 'Moser', 'Novak', 'Olsen', 'Petit'])}"


def customers(r, n):
    return [[i, person(r), r.choice(["Oslo", "Moss", "Hamar"])] for i in range(1, n + 1)]


def order(r, i, day, customers=50):
    return [i, r.randint(1, customers), day.isoformat(), round(r.uniform(5, 300), 2)]


def links(p):
    return {l["id"] for l in p.accepted_links}


def found(p, *kinds):
    """The findings of these kinds, but for the advice on personal data."""
    return [f for f in p.data["findings"] if (f["kind"] in kinds if kinds else not f["kind"].startswith("pii"))]


def check_sql(folder, p):
    """The SQL of a link gives the rows that are counted, over the files as they are."""
    con = duckdb.connect()
    for t in p.data["tables"]:
        con.execute(f"""CREATE VIEW "{t['name']}" AS FROM read_csv('{(folder / t['source']).as_posix()}')""")
    for l in p.accepted_links:
        o = l["health"]["orphans"]
        assert len(con.execute(o["sql"]).fetchall() if o["sql"] else []) == o["rows"], l["id"]
    con.close()


def monthly(folder, r, pay_late=True):
    """Four months of orders with running numbers, and their payments up to 40 days later. Payment 6 of March is for no order at all."""
    pays, i = {m: [] for m in range(1, 7)}, 0
    for m, name in enumerate(MONTHS, 1):
        rows = []
        for _ in range(90):
            i += 1
            day = dt.date(2025, m, r.randint(1, 28))
            rows.append(order(r, i, day))
            paid = day + dt.timedelta(days=r.randint(0, 40) if pay_late else 0)
            pays[paid.month].append([i, i, paid.isoformat(), rows[-1][3]])
        write_csv(folder, f"orders_{name}", ORDERS, rows)
    pays[3][5][1] = 99999
    for m, name in enumerate(MONTHS, 1):
        write_csv(folder, f"payments_{name}", PAYMENTS, pays[m])
    write_csv(folder, "customers", CUSTOMERS, customers(r, 50))
    return pays


OWN_MONTH = {f"payments_{m}.order_id -> orders_{m}.order_id" for m in MONTHS} | {f"orders_{m}.customer_id -> customers.customer_id" for m in MONTHS}


def test_a_file_for_each_month(folder, tmp_path):
    pays = monthly(folder, random.Random(1))
    p = profile(folder, orphans_out=tmp_path / "orphans", rows_out=tmp_path / "rows")
    jsonschema.validate(p.data, schema())
    assert links(p) == OWN_MONTH and not [l for l in p.data["links"] if l["status"] == "possible"]
    # the payments of last month's orders are in order, and one payment is not
    [bad] = [f for f in found(p) if f["severity"] != "note"]
    assert bad["message"].startswith("payments_2025-03.order_id: 1 row (") and "has no match in orders_2025-03.order_id, nor in orders_2025-02" in bad["message"]
    late = {m: sum(x[1] <= 90 * (m - 1) for x in pays[m]) for m in (2, 3, 4)}
    elsewhere = {l["child"]["table"]: l["health"]["orphans"]["in_other_parts"]["rows"] for l in p.accepted_links if "in_other_parts" in l["health"]["orphans"]}
    assert elsewhere == {f"payments_2025-{m:02d}": n for m, n in late.items()} and min(late.values()) > 5
    [note] = found(p, "other_part")  # one for all months
    assert note["rows"] == sum(late.values()) and "link" not in note and note["message"].startswith(
        f"payments_2025-02.order_id and the same column of 2 more tables: {sum(late.values())} rows have no match in the table that they are linked to, but in another part")
    march = next(l["health"]["orphans"] for l in p.accepted_links if l["child"]["table"] == "payments_2025-03")
    assert march["rows"] == 1 and march["in_other_parts"]["tables"][0] == "orders_2025-02" and march["samples"] == [{"value": "99999", "count": 1}]
    check_sql(folder, p)
    [file] = p.orphan_files
    assert file.read_text(encoding="utf-8").count("99999") == 1 == len(file.read_text(encoding="utf-8").splitlines()) - 1
    assert not p.saved_rows["failed"]
    page = p.html()
    assert "but in orders_2025-02 and orders_2025-01: other parts or versions of the same table" in page
    assert "but in orders_2025-01: another part or version of the same table" in page and "NOT EXISTS (SELECT 1 FROM &quot;orders_2025-02&quot; p" in page
    # why this one, and not one of the others
    assert any("orders_2025-01" in x for l in p.accepted_links if l["child"]["table"] == "payments_2025-02" for x in l["evidence"])


def test_the_note_says_how_to_have_them_checked_as_one(folder):
    monthly(folder, random.Random(2))
    notes = [f["message"] for f in found(profile(folder), "parts")]
    assert len(notes) == 2 and notes[0].startswith("orders_2025-01, orders_2025-02 and 2 more look like the parts of one table: they have the same columns, and no order_id is in two")
    assert notes[0].endswith("put the files into a folder of their own (orders/)") and notes[1].endswith("(payments/)")
    for name in ("orders", "payments"):
        (folder / name).mkdir()
        for m in MONTHS:
            (folder / f"{name}_{m}.csv").rename(folder / name / f"{name}_{m}.csv")
    p = profile(folder)
    assert {t["name"]: t["rows"] for t in p.data["tables"]}["orders"] == 360 and not found(p, "parts", "other_part")
    assert links(p) == {"payments.order_id -> orders.order_id", "orders.customer_id -> customers.customer_id"}
    [o] = p.orphans
    assert o["rows"] == 1 and "(2 csv files)" not in p.html() and "FROM &#x27;orders/ (4" not in p.html()


@pytest.mark.parametrize("code", ["{}", "T-{:03d}"])
def test_numbers_that_begin_again_each_month(folder, code):
    """Order 199 is not in March. That February has an order 199, too, does not help. The same with codes such as T-199."""
    r = random.Random(3)
    for m, (word, n) in enumerate({"jan": 220, "feb": 240, "mar": 150, "apr": 260}.items(), 1):
        write_csv(folder, f"orders_{word}", ["order_id", "customer", "order_date", "total"],
                  [[code.format(i), person(r), dt.date(2025, m, r.randint(1, 28)).isoformat(), round(r.uniform(5, 300), 2)] for i in range(1, n + 1)])
        lines = [[i, code.format(r.randint(1, n)), f"P{r.randint(1, 40)}", round(r.uniform(2, 90), 2)] for i in range(1, 2 * n)]
        if word == "mar":
            lines[4][1] = code.format(199)
        write_csv(folder, f"order_lines_{word}", ["line_id", "order_id", "product", "amount"], lines)
    p = profile(folder)
    assert links(p) == {f"order_lines_{w}.order_id -> orders_{w}.order_id" for w in ("jan", "feb", "mar", "apr")}
    [bad] = found(p)
    assert bad["severity"] == "problem" and "order_lines_mar.order_id: 1 row" in bad["message"] and "nor in" not in bad["message"]
    check_sql(folder, p)


@pytest.mark.parametrize("names", [("customers_2023", "customers_2024", "customers_2025"), ("customers_old", "customers", "customers_new")])
def test_versions_of_one_list(folder, names):
    """One table of orders, and the customers at the end of each year. Those who have left are no mistake; 7777 never was a customer."""
    r = random.Random(4)
    now, rows = {c[0]: c for c in customers(r, 200)}, []
    for i, name in enumerate(names):
        write_csv(folder, name, CUSTOMERS, list(now.values()))
        for _ in range(300):
            rows.append([len(rows) + 1, r.choice(list(now)), dt.date(2023 + i, r.randint(1, 12), 5).isoformat(), round(r.uniform(5, 300), 2)])
        for gone in r.sample(list(now), 6):
            del now[gone]
        now |= {k: [k, person(r), "Oslo"] for k in range(max(now) + 1, max(now) + 15)}
    rows[70][1] = 7777
    write_csv(folder, "orders", ORDERS, rows)
    p = profile(folder)
    [link] = p.accepted_links
    assert link["child"]["table"] == "orders" and link["parent"]["table"] in names[1:]
    assert link["health"]["orphans"]["rows"] == 1 and link["health"]["orphans"]["samples"][0]["value"] == "7777"
    check_sql(folder, p)
    [note] = [f["message"] for f in found(p, "parts")]
    assert "look like versions of one table" in note and f"relational-profiler compare {names[1]}.csv {names[2]}.csv shows what changed" in note
    c = compare(folder / f"{names[1]}.csv", folder / f"{names[2]}.csv")
    assert "14 new" in c.markdown() and "6 gone" in c.markdown()


def test_the_same_tables_for_each_region(folder):
    r = random.Random(5)
    for region, n in (("north", 150), ("south", 210), ("east", 180)):
        write_csv(folder, f"customers_{region}", CUSTOMERS, customers(r, n))
        write_csv(folder, f"orders_{region}", ORDERS, [order(r, i, dt.date(2025, i % 12 + 1, 3), n) for i in range(1, 400)])
    write_csv(folder, "customer_contacts", ["contact_id", "name", "phone"], [[i, person(r), 20000000 + 37 * i] for i in range(1, 90)])
    write_csv(folder, "supplier_contacts", ["contact_id", "name", "phone"], [[i, person(r), 40000000 + 53 * i] for i in range(1, 60)])
    p = profile(folder)
    assert links(p) == {f"orders_{g}.customer_id -> customers_{g}.customer_id" for g in ("north", "south", "east")} and not found(p)
    # which region the calls are about cannot be told from the names, so the others are listed for a look
    write_csv(folder, "calls", ["call_id", "customer_id", "minutes"], [[i, r.randint(1, 140), i % 9] for i in range(1, 300)])
    calls = [(l["parent"]["table"], l["status"]) for l in profile(folder).data["links"] if l["child"]["table"] == "calls" and l["child"]["column"] == "customer_id"]
    assert sorted(t for t, _ in calls) == ["customers_east", "customers_north", "customers_south"] and [s for _, s in calls] == ["inferred", "possible", "possible"]


def test_tables_that_only_look_like_parts_are_linked(folder):
    """The rows of one are a choice from the other, or say more about it: a missing key is a mistake."""
    r = random.Random(6)
    people, staff, items = customers(r, 200), [[i, person(r), r.choice(["Sales", "IT"])] for i in range(1, 121)], [[i, f"Item {i}", r.randint(2, 90)] for i in range(1, 81)]
    write_csv(folder, "customers", CUSTOMERS, people)
    write_csv(folder, "vip_customers", CUSTOMERS, r.sample(people, 30) + [[888, "Nobody Here", "Oslo"]])
    write_csv(folder, "employees", ["employee_id", "name", "team"], staff)
    write_csv(folder, "managers", ["employee_id", "name", "team"], r.sample(staff, 20))
    write_csv(folder, "products", ["product_id", "label", "price"], items)
    old = [[p[0], p[1], p[2] + v, f"202{v}-01-01"] for p in items for v in range(r.randint(1, 4))]
    old[3][0] = 9000
    write_csv(folder, "product_history", ["product_id", "label", "price", "valid_from"], old)
    p = profile(folder)
    assert links(p) == {"vip_customers.customer_id -> customers.customer_id", "managers.employee_id -> employees.employee_id", "product_history.product_id -> products.product_id"}
    assert sorted((o["child_table"] if "child_table" in o else o["link"].split(".")[0], o["rows"]) for o in p.orphans) == [("product_history", 1), ("vip_customers", 1)]


@pytest.mark.parametrize("sample", [None, 150])
def test_keys_of_two_columns_for_each_month(folder, tmp_path, sample):
    """Two notes of February are about order lines of January, and one is about a line that is nowhere."""
    r, want, first = random.Random(7), set(), None
    for m in ("01", "02", "03"):
        heads = [[1000 * int(m) + i, person(r), f"2025-{m}-{i % 28 + 1:02d}"] for i in range(1, 101)]
        lines = [[h[0], k, f"P{r.randint(1, 30)}", r.randint(1, 9)] for h in heads for k in range(1, r.randint(2, 5))]
        write_csv(folder, f"orders_{m}", ["order_no", "customer", "order_date"], heads)
        write_csv(folder, f"order_lines_{m}", ["order_no", "line_no", "product", "qty"], lines)
        about = r.choices(lines, k=60)
        first = first or about
        if m == "02":
            about[4:7] = [first[8], first[9], [2005, 77]]
        write_csv(folder, f"line_notes_{m}", ["note_id", "order_no", "line_no", "note"], [[i, *x[:2], r.choice(["late", "gift", "call"])] for i, x in enumerate(about, 1)])
        want |= {f"order_lines_{m}.order_no -> orders_{m}.order_no", f"line_notes_{m}.order_no -> orders_{m}.order_no",
                 f"line_notes_{m}.(order_no, line_no) -> order_lines_{m}.(order_no, line_no)"}
    p = profile(folder, sample=sample, orphans_out=tmp_path / "orphans")
    jsonschema.validate(p.data, schema())
    assert links(p) == want
    broken = {l["id"]: (l["health"]["orphans"]["rows"], l["health"]["orphans"].get("in_other_parts")) for l in p.accepted_links if l["child"]["table"] == "line_notes_02"}
    assert broken == {"line_notes_02.order_no -> orders_02.order_no": (0, {"rows": 2, "tables": ["orders_01"]}),
                      "line_notes_02.(order_no, line_no) -> order_lines_02.(order_no, line_no)": (1, {"rows": 2, "tables": ["order_lines_01"]})}
    assert [f["link"][:13] for f in found(p) if f["severity"] == "problem"] == ["line_notes_02"]
    check_sql(folder, p)
    [file] = p.orphan_files
    assert "2005,77" in file.read_text(encoding="utf-8") and len(file.read_text(encoding="utf-8").splitlines()) == 2


def test_the_columns_that_change_from_list_to_list_do_not_matter(folder):
    """Two lists of the same customers, in which most columns are different each time. The name still tells that customer 17 is customer 17."""
    r = random.Random(11)
    names = {i: f"{person(r)} {i}" for i in range(1, 160)}
    for name, ids in (("customers_2024", range(1, 151)), ("customers_2025", range(11, 160))):
        write_csv(folder, name, ["customer_id", "name", "points", "orders", "last_visit", "rank"],
                  [[i, names[i], r.randint(0, 5000), r.randint(0, 90), f"{name[-4:]}-{r.randint(1, 12):02d}-{r.randint(1, 28):02d}", r.randint(1, 900)] for i in ids])
    write_csv(folder, "orders", ORDERS, [[i, 4 if i in (7, 9) else 5000 if i == 20 else r.randint(11, 159), "2025-06-01", i % 90 + 1] for i in range(1, 301)])
    p = profile(folder)
    [o] = [l["health"]["orphans"] for l in p.accepted_links]
    assert links(p) == {"orders.customer_id -> customers_2025.customer_id"} and o["rows"] == 1 and o["in_other_parts"] == {"rows": 2, "tables": ["customers_2024"]}


PART_READ = 350


def archive_shop() -> dict:
    """Old orders are moved to an archive, and products that are not sold any more to products_old. For test_sql_rows.COUNTED: on every engine.
    With PART_READ rows of each table, only the two tables of orders are not read in full."""
    r = random.Random(12)

    def orders(ids):
        return [{"order_id": i, "customer": person(r), "order_date": dt.date(2024, 1, 1) + dt.timedelta(days=i // 2), "total": r.randint(500, 90000) / 100} for i in ids]

    products = [{"product_code": f"P-{i:03d}", "label": f"Thing {i}", "price": 1.5 * i} for i in range(1, 61)]
    old = [dict(p) for p in products[:40]] + [{"product_code": f"X-{i:03d}", "label": f"Old thing {i}", "price": 2.5 * i} for i in range(1, 11)]
    paid = [r.randint(501, 900) for _ in range(260)] + [r.randint(1, 500) for _ in range(40)] + [5001, 5002]
    back = [r.randint(501, 900) for _ in range(110)] + [r.randint(1, 500) for _ in range(9)] + [7777]
    sold = [f"P-{r.randint(1, 60):03d}" for _ in range(300)] + [f"X-{i:03d}" for i in range(1, 9)] + ["Z-009"]
    return {"orders": orders(range(501, 901)), "orders_archive": orders(range(1, 501)), "products": products, "products_old": old,
            "payments": [{"payment_id": i, "order_id": o, "amount": i % 90 + 0.5} for i, o in enumerate(paid, 1)],
            "returns": [{"return_id": i, "order_id": o, "reason": ("broken", "late", "wrong size")[i % 3]} for i, o in enumerate(back, 1)],
            "sales": [{"sale_id": i, "product_code": c, "quantity": i % 7 + 1} for i, c in enumerate(sold, 1)]}


def check_parts(p, run) -> None:
    """What is in the archive is a note, what is nowhere is a problem, and the SQL lists only that."""
    found = {l["id"].lower(): l["health"]["orphans"] for l in p.accepted_links}
    assert {k: (o["rows"], o["in_other_parts"]["rows"], [t.lower() for t in o["in_other_parts"]["tables"]]) for k, o in found.items()} == {
        "payments.order_id -> orders.order_id": (2, 40, ["orders_archive"]), "returns.order_id -> orders.order_id": (1, 9, ["orders_archive"]),
        "sales.product_code -> products.product_code": (1, 8, ["products_old"])}
    for k, o in found.items():
        assert len(run(o["sql"].rstrip(";"))) == o["rows"], f"{k}: {o['sql']}"


def test_what_the_owner_says_stays(folder, tmp_path):
    """A link between two parts that is declared in the database, or named in the links file."""
    rows = "".join(f"INSERT INTO orders_2024 VALUES ({i}, 'c{i}', {i * 3}); INSERT INTO orders_2025 VALUES ({i + 5}, 'd{i}', {i * 7});" for i in range(1, 41))
    db = write_sqlite(tmp_path / "shop.db", "CREATE TABLE orders_2024 (order_id INTEGER PRIMARY KEY, customer TEXT, total INTEGER);"
                                            "CREATE TABLE orders_2025 (order_id INTEGER PRIMARY KEY REFERENCES orders_2024 (order_id), customer TEXT, total INTEGER);" + rows)
    p = profile(db)
    assert [(l["id"], l["status"], l["health"]["orphans"]["rows"]) for l in p.accepted_links] == [("orders_2025.order_id -> orders_2024.order_id", "declared", 5)]
    for name, start in (("orders_2024", 1), ("orders_2025", 6)):
        write_csv(folder, name, ["order_id", "customer", "total"], [[i, f"c{i}", i * start] for i in range(start, start + 40)])
    assert not links(profile(folder))
    (folder / "relational-profiler.yml").write_text("version: 1\nlinks:\n  accept:\n    - orders_2025.order_id -> orders_2024.order_id\n", encoding="utf-8")
    p = profile(folder)
    assert [(l["id"], l["status"], l["health"]["orphans"]["rows"]) for l in p.accepted_links] == [("orders_2025.order_id -> orders_2024.order_id", "configured", 5)]


def test_a_declared_link_is_strict(tmp_path):
    """The database says that a payment is for an order in this table, so an order in the archive is no excuse. Without the declaration it is."""
    rows = "".join(f"INSERT INTO orders VALUES ({i}, 'c{i}', {i * 3}); INSERT INTO orders_archive VALUES ({i + 500}, 'd{i}', {i * 7});" for i in range(1, 61))
    rows += "".join(f"INSERT INTO payments VALUES ({i}, {503 if i == 9 else i % 60 + 1}, {i * 2});" for i in range(1, 91))
    for refers, orphans, kinds in (("REFERENCES orders (order_id)", 1, ["orphans"]), ("", 0, ["other_part"])):
        db = write_sqlite(tmp_path / f"shop{orphans}.db", "CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer TEXT, total INTEGER);"
                                                          "CREATE TABLE orders_archive (order_id INTEGER PRIMARY KEY, customer TEXT, total INTEGER);"
                                                          f"CREATE TABLE payments (payment_id INTEGER PRIMARY KEY, order_id INTEGER {refers}, amount INTEGER);" + rows)
        p = profile(db)
        assert links(p) == {"payments.order_id -> orders.order_id"} and p.accepted_links[0]["health"]["orphans"]["rows"] == orphans
        assert [f["kind"] for f in found(p, "orphans", "other_part")] == kinds


def test_one_row_for_each_order_refers_to_the_order(folder):
    """payments.order_id is as unique as orders.order_id, and there are more payments of March than orders of February."""
    monthly(folder, random.Random(8), pay_late=False)
    p = profile(folder)
    assert links(p) == OWN_MONTH and not found(p, "other_part")


@pytest.mark.parametrize("sample", [200, 700])
def test_a_part_that_was_read_as_a_sample(folder, tmp_path, sample):
    """The values are looked up in the whole file of each part. 200: all tables are a sample; 700: only one of the two parents is."""
    r = random.Random(9)
    write_csv(folder, "orders_2024", ORDERS, [order(r, i, dt.date(2024, 5, 1)) for i in range(1, 501)])
    write_csv(folder, "orders_2025", ORDERS, [order(r, i, dt.date(2025, 5, 1)) for i in range(501, 1501)])
    write_csv(folder, "payments_2025", PAYMENTS, [[i, {3: 480, 4: 490, 5: 77777}.get(i, 1400 - i), "2025-06-01", i % 60 + 1] for i in range(1, 151)])
    p = profile(folder, sample=sample, orphans_out=tmp_path / "orphans")
    jsonschema.validate(p.data, schema())
    [link] = [l for l in p.accepted_links if l["child"]["table"] == "payments_2025"]
    o = link["health"]["orphans"]
    assert link["parent"]["table"] == "orders_2025" and o["checked_in_full_file"]
    assert o["rows"] == 1 and o["samples"] == [{"value": "77777", "count": 1}] and o["in_other_parts"] == {"rows": 2, "tables": ["orders_2024"]}
    assert "NOT EXISTS" in o["sql"].split("NOT EXISTS", 1)[1]
    [note] = found(p, "other_part")
    assert note["link"] == link["id"] and note["message"] == "payments_2025.order_id: 2 rows have no match in orders_2025, but in orders_2024, which looks like another part or version of it"
    check_sql(folder, p)
    [file] = p.orphan_files
    assert len(file.read_text(encoding="utf-8").splitlines()) == 2


def test_the_other_commands(folder, tmp_path, capsys):
    pays = monthly(folder, random.Random(10))
    assert main(["profile", str(folder), "--markdown", str(tmp_path / "r.md"), "--fail-on", "orphans"]) == 1
    assert "Orphans: 1 row in 1 link" in capsys.readouterr().out
    said = (tmp_path / "r.md").read_text(encoding="utf-8")
    assert "but in another part or version of it (orders_2025-01, orders_2025-02 and " in said and "look like the parts of one table" in said
    pays[3][5][1] = 200  # the one that is wrong: nothing is left to fail on
    write_csv(folder, "payments_2025-03", PAYMENTS, pays[3])
    assert main(["profile", str(folder), "--print-only", "--fail-on", "orphans"]) == 0
    assert len(explore(folder).data["tables"]) == 9


def test_words_that_tell_parts_apart():
    for name in ("orders_2025_01", "orders-2025-01", "Orders 2025", "orders2025", "orders_q1", "orders_feb", "orders_maerz", "orders_old", "orders_v2", "orders_backup_3", "orders_part_01", "order"):
        assert plain(name) == ("order",), name
    assert plain("order_lines_2025") == ("order", "line") and plain("2025") == () and plain("sales_north") == ("sale", "north")
    # not what a name has to say about its rows: the history of the products is another table than the products
    assert plain("product_history") == ("product", "history") and plain("raw_orders") == ("raw", "order") and plain("orders_audit") == ("order", "audit")
    assert in_common(["orders_2025_01", "orders_2025_02"]) == "orders" and in_common(["Order Lines jan", "Order Lines feb"]) == "Order_Lines" and in_common(["a", "b"]) == ""


def test_the_nearest_part_and_the_newest():
    assert max(("orders_2025_01", "orders_2025_02", "orders_2024_02"), key=lambda p: likeness("order_lines_2025_02", p)) == "orders_2025_02"
    assert max(("orders_jan", "orders_february"), key=lambda p: likeness("lines_feb", p)) == "orders_february"
    names = ["customers_old", "customers_2023", "customers_2024_09", "customers_2024_10", "customers", "customers_new"]
    assert sorted(reversed(names), key=_age) == names
    assert sorted(["sales_dec", "sales_feb", "sales_oct", "sales_jan"], key=_age) == ["sales_jan", "sales_feb", "sales_oct", "sales_dec"]
