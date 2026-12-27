"""Rules between the rows of two linked tables: planted exceptions, and data that only looks like it breaks a rule. relation_shop() holds
all of them at once, for test_sql_rows.py."""

import datetime as dt
import random

import jsonschema

from relational_profiler import profile
from relational_profiler.relations import _by_chance

from conftest import write_csv
from test_result import schema

DAY = dt.date(2024, 1, 1)
KINDS = ("state_rows", "no_rows", "two_rows", "kept_date", "loop")


def shop(orders=500, seed=4) -> dict:
    """Orders with lines, a payment when they are paid or shipped, a shipment when they are shipped; employees with managers."""
    r = random.Random(seed)
    customers = [{"customer_id": i, "name": f"Customer {i}", "last_order_date": None} for i in range(1, 81)]
    employees = [{"employee_id": i, "name": f"Employee {i}", "manager_id": None if i == 1 else i // 2} for i in range(1, 41)]
    head, items, payments, shipments = [], [], [], []
    for i in range(1, orders + 1):
        day, status = DAY + dt.timedelta(days=i // 2), r.choices(["shipped", "paid", "cancelled"], [6, 3, 1])[0]
        c, total = r.randint(1, 80), 0.0
        for _ in range(r.randint(1, 3)):
            price = round(r.uniform(3, 90), 2)
            total += price
            items.append({"item_id": len(items) + 1, "order_id": i, "price": price})
        head.append({"order_id": i, "customer_id": c, "order_date": day, "status": status, "total": round(total, 2)})
        customers[c - 1]["last_order_date"] = day
        if status != "cancelled":
            payments.append({"payment_id": len(payments) + 1, "order_id": i, "amount": round(total, 2)})
        if status == "shipped":
            shipments.append({"shipment_id": len(shipments) + 1, "order_id": i, "carrier": r.choice(["DHL", "UPS"])})
    return {"customers": customers, "employees": employees, "orders": head, "order_items": items, "payments": payments, "shipments": shipments}


def write(folder, tables):
    for name, rows in tables.items():
        write_csv(folder, name, list(rows[0]), [list(x.values()) for x in rows])
    return folder


def relations(p):
    return {r["id"]: r for r in p.data["rules"] if r["kind"] in KINDS}


def broken(p):
    return {k: r["exceptions"] for k, r in relations(p).items() if r["exceptions"]}


def of(tables, status):
    return [o["order_id"] for o in tables["orders"] if o["status"] == status]


def test_a_clean_shop_keeps_all_rules(folder):
    p = profile(write(folder, shop()))
    jsonschema.validate(p.data, schema())
    rules = relations(p)
    assert {"orders.status decides whether payments has rows", "orders.status decides whether shipments has rows",
            "customers.last_order_date is the newest orders.order_date"} <= set(rules)
    assert broken(p) == {}


def test_states_and_their_rows(folder):
    t = shop()
    without, cancelled = of(t, "shipped")[5], of(t, "cancelled")[2]
    t["shipments"] = [x for x in t["shipments"] if x["order_id"] != without]
    t["payments"].append({"payment_id": len(t["payments"]) + 1, "order_id": cancelled, "amount": 10.0})
    p = profile(write(folder, t))
    assert broken(p) == {"orders.status decides whether payments has rows": 1, "orders.status decides whether shipments has rows": 1}
    rules = relations(p)
    ship, pay = rules["orders.status decides whether shipments has rows"], rules["orders.status decides whether payments has rows"]
    assert ship["confidence"] == pay["confidence"] == "high"
    assert ship["examples"][0]["key"] == str(without) and ship["summary"] == "1 row with 'shipped' has no row in shipments (500 rows checked)"
    assert pay["examples"][0]["key"] == str(cancelled) and pay["summary"].startswith("1 row with 'cancelled' has rows in payments (")


def test_an_order_without_lines(folder):
    t = shop()
    t["order_items"] = [x for x in t["order_items"] if x["order_id"] != 77]
    p = profile(write(folder, t))
    r = relations(p)["orders without order_items"]
    assert r["exceptions"] == 1 and r["confidence"] == "high" and r["examples"] == [{"key": "77"}]
    assert [f["rule"] for f in p.data["findings"] if f["kind"] == "rule"] == ["orders without order_items"]


def test_the_newest_orders_may_wait_for_their_lines(folder):
    t = shop()
    t["order_items"] = [x for x in t["order_items"] if x["order_id"] < 498]
    assert broken(profile(write(folder, t))) == {}


def test_a_list_of_countries_is_not_missing_anything(folder):
    """Rows of a list that nobody refers to are normal."""
    r = random.Random(1)
    write_csv(folder, "countries", ["country_id", "name"], [[i, f"Country {i}"] for i in range(1, 121)])
    write_csv(folder, "customers", ["customer_id", "country_id"], [[i, r.randint(1, 119) if i > 119 else i] for i in range(1, 900)])
    assert broken(profile(folder)) == {}


def test_one_payment_too_many(folder):
    t = shop()
    first = next(x for x in t["payments"] if x["order_id"] == of(t, "paid")[4])
    t["payments"].append(dict(first, payment_id=len(t["payments"]) + 1))
    r = relations(profile(write(folder, t)))["orders with more than one row in payments"]
    assert r["exceptions"] == 2 and r["confidence"] == "high" and "probably entered twice" in " ".join(r["evidence"])
    # two halves are one payment in two parts
    t["payments"][-1]["amount"] = first["amount"] = round(first["amount"] / 2, 2)
    r = relations(profile(write(folder, t)))["orders with more than one row in payments"]
    assert r["confidence"] == "medium"


def test_a_date_that_is_kept_in_another_table(folder):
    t = shop()
    t["customers"][11]["last_order_date"] -= dt.timedelta(days=40)
    t["customers"][30]["last_order_date"] = None
    p = profile(write(folder, t))
    r = relations(p)["customers.last_order_date is the newest orders.order_date"]
    assert r["exceptions"] == 2 and r["confidence"] == "high" and r["rule"] == "last_order_date is the newest order_date of the orders rows"
    assert [x["key"] for x in r["examples"]] == ["12", "31"] and r["examples"][1]["last_order_date"] is None
    assert not [x for x in p.data["totals"] if "last_order_date" in x["id"]]


def test_managers_in_a_circle(folder):
    t = shop()
    t["employees"][6]["manager_id"], t["employees"][7]["manager_id"] = 8, 7
    r = relations(profile(write(folder, t)))["employees.manager_id goes in a circle"]
    assert r["exceptions"] == 2 and [x["key"] for x in r["examples"]] == ["7", "8"]
    # somebody at the top can be their own manager, and "next" can go round
    t = shop()
    t["employees"][0]["manager_id"] = 1
    write_csv(folder, "stations", ["station_id", "next_station_id"], [[i, i % 60 + 1] for i in range(1, 61)])
    assert "goes in a circle" not in str(broken(profile(write(folder, t))))


# ------------------------------------------------------------------ the SQL

BROKEN = {"orders.status decides whether payments has rows": 1, "orders.status decides whether shipments has rows": 2, "orders without order_items": 1,
          "orders with more than one row in payments": 2, "customers.last_order_date is the newest orders.order_date": 2, "employees.manager_id goes in a circle": 2}


def relation_shop() -> dict:
    t = shop()
    shipped, cancelled = of(t, "shipped"), of(t, "cancelled")
    t["shipments"] = [x for x in t["shipments"] if x["order_id"] not in shipped[5:7]]
    t["payments"].append({"payment_id": 9001, "order_id": cancelled[2], "amount": 10.0})
    t["order_items"] = [x for x in t["order_items"] if x["order_id"] != 77]
    t["payments"].append(dict(next(x for x in t["payments"] if x["order_id"] == shipped[20]), payment_id=9002))
    t["customers"][11]["last_order_date"] -= dt.timedelta(days=40)
    t["customers"][30]["last_order_date"] = None
    t["employees"][6]["manager_id"], t["employees"][7]["manager_id"] = 8, 7
    return t


def check_relations(p, run) -> None:
    found = {k.lower(): r for k, r in relations(p).items() if r["exceptions"]}
    assert {k: r["exceptions"] for k, r in found.items()} == {k.lower(): n for k, n in BROKEN.items()}
    wrong = {k: f"{r['exceptions']} counted, {got} listed by: {r['sql']}" for k, r in found.items() if (got := len(run(r["sql"].rstrip(";")))) != r["exceptions"]}
    assert not wrong, "\n\n".join(f"{k}: {v}" for k, v in wrong.items())


def visits(folder, rows: int, r) -> list:
    """Tests that belong to one of 400 visits, at random."""
    write_csv(folder, "visits", ["visit_id", "visit_date"], [[i, DAY + dt.timedelta(days=i // 3)] for i in range(1, 401)])
    tests = [[i, r.randint(1, 400), f"T{i % 7}"] for i in range(1, rows + 1)]
    write_csv(folder, "lab_tests", ["test_id", "visit_id", "code"], tests)
    return tests


def test_chance_is_no_rule(folder):
    """With six tests for a visit on average, chance alone leaves about one of 400 visits without any."""
    seen = set()
    for seed in range(8):
        tests = visits(folder, 2400, random.Random(seed))
        seen.add(400 - len({x[1] for x in tests}))
        assert broken(profile(folder)) == {}, seed
    assert len(seen) > 1 and max(seen) >= 1  # some visits had none


def test_far_fewer_than_by_chance_is_a_rule(folder):
    r = random.Random(2)
    write_csv(folder, "visits", ["visit_id", "visit_date"], [[i, DAY + dt.timedelta(days=i // 3)] for i in range(1, 401)])
    tests = [[v, f"T{r.randint(1, 7)}"] for v in range(1, 401) if v != 123 for _ in range(r.randint(1, 3))]
    write_csv(folder, "lab_tests", ["test_id", "visit_id", "code"], [[i, *x] for i, x in enumerate(tests, 1)])
    assert broken(profile(folder)) == {"visits without lab_tests": 1}


def test_what_chance_leaves_out():
    assert _by_chance(120, 600, 1) and _by_chance(120, 600, 0) and _by_chance(1000, 4000, 20)
    assert not _by_chance(830, 2155, 3)  # about 62 by chance
    assert not _by_chance(1000, 20_000, 1)  # none by chance: a row that is not like the others
    assert not _by_chance(1000, 2_000_000, 1) and not _by_chance(2_000_000, 100, 10)  # no number is too small or too big
