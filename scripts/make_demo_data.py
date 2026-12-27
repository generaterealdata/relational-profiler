"""Write the bundled demo dataset: a small online shop with problems planted on purpose.

This is a development script for this repository only. It is not part of the installed package, and the package
itself never generates data. Run it from the repository root:

    python scripts/make_demo_data.py

It is deterministic: the same files come out every time. The planted problems are listed in
src/relational_profiler/demo_data/README.txt, and tests/test_demo.py checks that the profiler finds each one.
"""

from __future__ import annotations

import csv
import datetime as dt
import random
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "src" / "relational_profiler" / "demo_data"

FIRST = ["Ava", "Ben", "Chloe", "Dan", "Ella", "Finn", "Grace", "Hugo", "Isla", "Jack", "Kara", "Leo", "Maya",
         "Noah", "Olive", "Paul", "Quinn", "Rosa", "Sam", "Tara"]
LAST = ["Abbott", "Barker", "Coleman", "Dalton", "Ellis", "Fowler", "Garner", "Hayes", "Irving", "Jensen",
        "Keller", "Lowry", "Marsh", "Nolan", "Osborne"]
CITIES = [("Boston", "02139"), ("Boston", "02116"), ("Hoboken", "07030"), ("New York", "10001"),
          ("Newark", "07102"), ("Portland", "04101"), ("Chicago", "60601"), ("Austin", "78701"),
          ("Denver", "80202"), ("Seattle", "98101")]
CATEGORIES = ["Fasteners", "Tools", "Paint", "Garden", "Lighting"]
ITEMS = ["Bolt", "Nut", "Washer", "Hammer", "Wrench", "Drill bit", "Primer", "Brush", "Roller", "Trowel",
         "Hose", "Rake", "Bulb", "Lamp", "Switch", "Screw", "Clamp", "Saw", "Tape", "Glue"]
STATUSES = ["shipped"] * 12 + ["paid"] * 5 + ["refunded"] * 1 + ["cancelled"] * 2


def write(name: str, header: list[str], rows: list[list]) -> None:
    with open(OUT / f"{name}.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def money(x: float) -> str:
    return f"{x:.2f}"


def main() -> None:
    rnd = random.Random(20261221)
    OUT.mkdir(parents=True, exist_ok=True)

    # warehouses: ids 1..4. order_items.quantity is also 1..4 and must not become a link.
    warehouses = [[1, "Boston"], [2, "Newark"], [3, "Chicago"], [4, "Denver"]]
    write("warehouses", ["warehouse_id", "city"], warehouses)

    # employees, with a self-reference; employee 12's manager (99) has left: one orphan
    employees = []
    for i in range(1, 13):
        manager = "" if i == 1 else (1 if i <= 3 else rnd.choice([2, 3]))
        if i == 12:
            manager = 99
        employees.append([i, f"{FIRST[(i * 7) % len(FIRST)]} {LAST[(i * 3) % len(LAST)]}", manager,
                          "2025-0{}-1{}".format(1 + i % 9, i % 10)])
    write("employees", ["employee_id", "name", "manager_id", "hired_on"], employees)

    # customers 1..60, zip codes with leading zeros
    customers = []
    for i in range(1, 61):
        first, last = FIRST[(i * 7) % len(FIRST)], LAST[(i * 11) % len(LAST)]
        city, zipc = CITIES[(i * 3) % len(CITIES)]
        if i == 33:
            city = "Tacoma"  # planted: zip 98101 is Seattle everywhere else
        signup = dt.date(2025, 1, 1) + dt.timedelta(days=(i * 37) % 360)
        if i == 47:
            signup = dt.date(1900, 1, 1)  # planted: a date that stands for "not known"
        customers.append([i, f"{first} {last}", f"{first.lower()}.{last.lower()}{i}@example.com", city, zipc,
                          signup.isoformat(), rnd.choice(["retail", "retail", "trade"])])
    # planted: customer 58 is customer 14 entered again, with a typo in the name and the same e-mail address
    dup = customers[13]
    first, last = dup[1].split(" ")
    customers[57][1] = f"{first} {last[:-2] + last[-1] + last[-2]}"
    customers[57][2] = dup[2]
    customers[57][3], customers[57][4] = dup[3], dup[4]
    write("customers", ["customer_id", "name", "email", "city", "zip", "signup_date", "segment"], customers)

    # products: SKUs with leading zeros
    products = []
    for i in range(1, 41):
        sku = f"{(i * 37) % 1000 + 100:06d}"
        price = round(rnd.uniform(1.5, 80), 2)
        name, category = f"{ITEMS[i % len(ITEMS)]} {i}", CATEGORIES[i % len(CATEGORIES)]
        if i == 27:
            name = "D\u00c3\u00a9cor brush 27"  # planted: D\u00e9cor, saved in one encoding and read in another
        if i == 32:
            category = "paint"  # planted: Paint everywhere else
        products.append([sku, name, category, money(price), 1 + i % 4])
    write("products", ["sku", "name", "category", "unit_price", "warehouse_id"], products)
    prices = {p[0]: float(p[3]) for p in products}
    skus = list(prices)

    # orders 1..200 and their items
    orders, items, payments = [], [], []
    item_id = 1
    pay_id = 1
    for o in range(1, 201):
        cust = 1 + (o * 13) % 60
        if o in (45, 46, 150):  # planted: these customers were deleted
            cust = 61 if o != 150 else 62
        day = dt.date(2026, 1, 1) + dt.timedelta(days=(o * 5) % 330)
        if o == 77:
            day = dt.date(2025, 4, 20)  # planted: 5 days before customer 42 signed up (2025-04-25)
        status = STATUSES[(o * 7) % len(STATUSES)]
        rep = 4 + o % 9
        lines = []
        for _ in range(1 + (o * 3) % 4):
            sku = skus[(o * 7 + len(lines) * 11) % len(skus)]
            qty = 1 + (o + len(lines)) % 4
            lines.append((sku, qty, prices[sku], round(qty * prices[sku], 2)))
        total = round(sum(l[3] for l in lines), 2)
        if status == "cancelled":
            total = 0.0  # cancelled orders keep their lines but show 0: the --where filter leaves them out
        if o == 18:
            total = round(total + 4.99, 2)  # planted: shipping added to the total
        if o == 58:
            total = round(total * 0.9, 2)  # planted: a 10% discount
        if o == 133:
            total = round(total + 90, 2)  # planted: a typing error
        orders.append([o, cust, day.isoformat(), status, rep, money(total)])
        for j, (sku, qty, price, line_total) in enumerate(lines):
            if o == 21 and j == 0:
                sku = sku + " "  # planted: a trailing space
            if o == 64 and j == 0:
                sku = sku.lstrip("0")  # planted: leading zeros lost by a spreadsheet
            items.append([item_id, o, sku, qty, money(price), money(line_total)])
            item_id += 1
        if status in ("paid", "shipped", "refunded"):
            paid = day + dt.timedelta(days=1)
            if o == 120:
                paid = day - dt.timedelta(days=2)  # planted: paid 2 days before the order
            payments.append([pay_id, o, money(total), paid.isoformat(), ["card", "card", "bank"][o % 3]])
            pay_id += 1
            if status == "refunded":
                payments.append([pay_id, o, money(-total), (day + dt.timedelta(days=9)).isoformat(), "card"])
                pay_id += 1
    # planted: items of orders that no longer exist
    for o in (201, 201, 202, 203, 203):
        sku = skus[o % len(skus)]
        items.append([item_id, o, sku, 1, money(prices[sku]), money(prices[sku])])
        item_id += 1
    write("orders", ["order_id", "customer_id", "order_date", "status", "sales_rep_id", "total"], orders)
    write("order_items", ["item_id", "order_id", "sku", "quantity", "unit_price", "line_total"], items)
    write("payments", ["payment_id", "order_id", "amount", "paid_on", "method"], payments)
    print(f"wrote {len(orders)} orders, {len(items)} items, {len(payments)} payments to {OUT}")


if __name__ == "__main__":
    main()
