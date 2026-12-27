"""Dev-only: which kinds of mistakes does a report name?

Makes a small shop without any mistakes (8 tables, about 11,000 rows), then plants one kind of mistake at a time, profiles the
files, and looks for the line that must be in the list "What needs attention": it has to name the right table and column, and
where the line says how many rows, the right number. This is the list behind "Values and rows that look wrong" in
docs/accuracy.md. Not part of the package: relational-profiler describes data and never generates it.

  python scripts/planted_errors.py                   all of them, about 4 minutes
  python scripts/planted_errors.py 1/3               every third one, to run three parts at the same time
  python scripts/planted_errors.py negative_price    one of them, with everything the report says that it did not say before

found     the line is in the list
possible  the report lists it in one of the sections below, as something that may well be right
missed    neither
"""

from __future__ import annotations

import copy
import csv
import datetime as dt
import random
import sys
import tempfile
from collections import Counter
from pathlib import Path

from relational_profiler import profile

FIRST = ("Anna Ben Clara David Emma Finn Greta Hugo Ida Jonas Klara Leon Mia Noah Olga Paul Rosa Simon Tina Victor Wanda Yusuf Zoe Amir "
         "Bruno Carla").split()
LAST = ("Adler Bauer Costa Dietz Evans Fischer Garcia Hansen Ivanov Jansen Keller Larsen Moreau Novak Olsen Petrov Quinn Rossi Schmidt "
        "Tanaka Urban Vogel Weber Xu Young Zimmer").split()
CITIES = [("Berlin", "10115", "DE", 52.53, 13.38), ("Hamburg", "20095", "DE", 53.55, 10.0), ("Munich", "80331", "DE", 48.14, 11.57),
          ("Vienna", "1010", "AT", 48.21, 16.37), ("Graz", "8010", "AT", 47.07, 15.44), ("Zurich", "8001", "CH", 47.37, 8.54),
          ("Paris", "75001", "FR", 48.86, 2.34), ("Lyon", "69001", "FR", 45.77, 4.83)]
KINDS = ["Tools", "Garden", "Paint", "Lighting", "Fasteners"]
WORDS = "solid light steel wood painted for home use with screws and manual easy to clean".split()
START = dt.date(2024, 1, 1)


def shop() -> dict[str, list[dict]]:
    """The tables without a mistake."""
    r = random.Random(7)
    customers, products, orders, items, payments, invoices, employees, shipments = [], [], [], [], [], [], [], []
    for i in range(1, 11):
        employees.append(dict(employee_id=i, name=f"{r.choice(FIRST)} {r.choice(LAST)}", manager_id=None if i == 1 else max(1, i // 3),
                              hired_on=dt.date(2015, 1, 1) + dt.timedelta(days=97 * i)))
    names = [(a, b) for a in FIRST for b in LAST]
    r.shuffle(names)
    for i in range(1, 401):
        a, b = names[i]
        city, postal, country, lat, lon = r.choice(CITIES)
        customers.append(dict(
            customer_id=i, name=f"{a} {b}", email=f"{a}.{b}{i}@mail{i % 7}.org".lower(), phone=f"+49 30 {r.randint(1000000, 9999999)}",
            city=city, zip=postal, country=country, birth_date=dt.date(1950, 1, 1) + dt.timedelta(days=r.randint(0, 18000)),
            created_at=START + dt.timedelta(days=r.randint(0, 200)), latitude=round(lat + r.uniform(-.1, .1), 5),
            longitude=round(lon + r.uniform(-.1, .1), 5), newsletter=r.choice(["yes", "no"])))
    for i in range(1, 121):
        kind = KINDS[i % 5]
        products.append(dict(
            sku=f"{kind[:2].upper()}-{1000 + i}", title=f"{kind} item {i} {r.choice(['small', 'large', 'medium'])}", category=kind,
            unit_price=round(r.uniform(2, 90), 2), weight_kg=round(r.uniform(.1, 20), 1),
            description=" ".join(r.choice(WORDS) for _ in range(r.randint(4, 22)))))
    price = {p["sku"]: p["unit_price"] for p in products}
    n = 0
    for i in range(1, 1501):
        c = customers[r.randrange(400)]
        day = max(c["created_at"], START) + dt.timedelta(days=r.randint(0, 400))
        status = r.choices(["shipped", "paid", "new", "cancelled"], [70, 15, 10, 5])[0]
        total = 0
        for _ in range(r.randint(1, 4)):
            n += 1
            sku, quantity = r.choice(products)["sku"], r.randint(1, 5)
            line = round(quantity * price[sku], 2)
            total += line
            items.append(dict(item_id=n, order_id=i, sku=sku, quantity=quantity, unit_price=price[sku], line_total=line))
        total = round(total, 2)
        orders.append(dict(
            order_id=i, customer_id=c["customer_id"], employee_id=r.randint(1, 10), order_date=day, status=status,
            shipped_at=day + dt.timedelta(days=r.randint(1, 6)) if status == "shipped" else None, total=total, currency="EUR",
            reference=f"R{r.randint(10, 99)}-{r.choice('ABCDEFGH')}{r.randint(100, 999)}"))
        if status in ("shipped", "paid"):
            payments.append(dict(payment_id=len(payments) + 1, order_id=i, paid_on=day + dt.timedelta(days=r.randint(0, 2)), amount=total,
                                 method=r.choice(["card", "transfer", "paypal"])))
            invoices.append(dict(invoice_id=len(invoices) + 1, order_id=i, invoice_no=f"INV-2024-{len(invoices) + 1:05d}", amount=total))
        if status == "shipped":
            shipments.append(dict(shipment_id=len(shipments) + 1, order_id=i, carrier=r.choice(["DHL", "UPS", "GLS"]),
                                  tracking=f"{r.randint(10 ** 11, 10 ** 12 - 1)}", boxes=r.randint(1, 3)))
    return dict(customers=customers, products=products, orders=orders, order_items=items, payments=payments, invoices=invoices,
                employees=employees, shipments=shipments)


def write(tables: dict[str, list[dict]], folder: Path, without_names: str | None = None) -> None:
    for f in folder.glob("*.csv"):
        f.unlink()
    for name, rows in tables.items():
        columns = list(dict.fromkeys(k for r in rows for k in r))
        with open(folder / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if name != without_names:
                w.writerow(columns)
            w.writerows(["" if r.get(c) is None else r[c] for c in columns] for r in rows)


# ------------------------------------------------------------------ the mistakes

MISTAKES: dict[str, tuple] = {}  # name -> (what to do with the tables, what is wrong, what the line must say)


def mistake(what: str, says: str):
    def add(f):
        MISTAKES[f.__name__] = (f, what, says)
        return f
    return add


def some(rows: list[dict], n: int, seed: int = 3) -> list[dict]:
    return random.Random(seed).sample(rows, n)


# --- something stands there instead of nothing, or nothing instead of something

@mistake("15 birth dates are 1900-01-01", "customers.birth_date: 15 rows hold 1900-01-01")
def placeholder_date(t):
    for r in some(t["customers"], 15):
        r["birth_date"] = "1900-01-01"


@mistake("20 shipping dates are 9999-12-31", "orders.shipped_at: 20 rows hold 9999-12-31")
def placeholder_far_date(t):
    for r in some([o for o in t["orders"] if o["shipped_at"]], 20):
        r["shipped_at"] = "9999-12-31"


@mistake("12 weights are -1", "products.weight_kg: 12 rows hold -1")
def placeholder_number(t):
    for r in some(t["products"], 12):
        r["weight_kg"] = -1


@mistake("10 weights are 9999", "products.weight_kg: 10 rows hold 9999")
def placeholder_nines(t):
    for r in some(t["products"], 10):
        r["weight_kg"] = 9999


@mistake("25 cities are 'unknown', 6 are 'TBD'", "customers.city: 31 rows hold 'unknown' and 'TBD'")
def placeholder_word(t):
    for i, r in enumerate(some(t["customers"], 31)):
        r["city"] = "unknown" if i < 25 else "TBD"


@mistake("8 e-mail addresses are test@test.com", "customers.email: 8 rows hold the same value")
def placeholder_email(t):
    for r in some(t["customers"], 8):
        r["email"] = "test@test.com"


@mistake("5 phone numbers are 0000000000", "customers.phone: 5 rows hold the same value")
def placeholder_phone(t):
    for r in some(t["customers"], 5, 4):
        r["phone"] = "0000000000"


@mistake("6 customers have nothing but a number", "customers: 6 rows are nearly empty")
def empty_rows(t):
    for r in some(t["customers"], 6):
        for k in list(r)[1:]:
            r[k] = None


@mistake("no phone numbers since 15 June 2024", "after 2024-06-15 (created_at)")
def filled_until(t):
    for r in t["customers"]:
        if r["created_at"] > dt.date(2024, 6, 15):
            r["phone"] = None


@mistake("4 orders have no customer", "orders.customer_id: 4 rows have no value")
def missing_required(t):
    for r in some(t["orders"], 4):
        r["customer_id"] = None


# --- values that cannot be right

@mistake("3 quantities and their line totals are negative", "order_items.quantity: 3 values are negative")
def negative_quantity(t):
    for r in some(t["order_items"], 3):
        r["quantity"], r["line_total"] = -r["quantity"], -r["line_total"]


@mistake("2 prices are negative", "products.unit_price: 2 values are negative")
def negative_price(t):
    for r in some(t["products"], 2):
        r["unit_price"] = -r["unit_price"]


@mistake("3 weights are in grams", "products.weight_kg: 3 values are far above all others")
def outlier(t):
    for r in some(t["products"], 3):
        r["weight_kg"] = r["weight_kg"] * 1000


@mistake("3 orders are from the years 2204 and 2042", "orders.order_date: 3 dates are years away from all others")
def future_date(t):
    for r, year in zip(some(t["orders"], 3), (2204, 2042, 2204)):
        r["order_date"] = r["order_date"].replace(year=year)
        r["shipped_at"] = r["order_date"] + dt.timedelta(days=2) if r["status"] == "shipped" else None


@mistake("2 orders are from the years 24 and 1024", "orders.order_date: 2 dates are years away from all others")
def ancient_date(t):
    for r, day in zip(some(t["orders"], 2), ("0024-05-01", "1024-05-02")):
        r["order_date"] = day


@mistake("3 birth dates are in 2068", "customers.birth_date: 3 dates are in the future")
def future_birth(t):
    for i, r in enumerate(some(t["customers"], 3)):
        r["birth_date"] = f"2068-0{i + 1}-11"


@mistake("2 latitudes are above 90", "customers.latitude: 2 values are not between -90 and 90")
def latitude(t):
    for r in some(t["customers"], 2):
        r["latitude"] = r["latitude"] * 10


@mistake("8 customers live at latitude 0, longitude 0", "latitude and longitude are both 0 in 8 rows")
def null_island(t):
    for r in some(t["customers"], 8):
        r["latitude"] = r["longitude"] = 0


# --- the same thing written in another way

@mistake("40 orders are 'Shipped', the others 'shipped'", "orders.status: 40 rows write a value in another way")
def capitals(t):
    for r in some([o for o in t["orders"] if o["status"] == "shipped"], 40):
        r["status"] = "Shipped"


@mistake("30 payments are by 'card ', with a space", "payments.method: 30 rows have spaces")
def spaces(t):
    for r in some([o for o in t["payments"] if o["method"] == "card"], 30):
        r["method"] = "card "


@mistake("25 shipments go by 'D.H.L.', the others by 'DHL'", "shipments.carrier: 25 rows write a value in another way")
def dots(t):
    for r in some([o for o in t["shipments"] if o["carrier"] == "DHL"], 25):
        r["carrier"] = "D.H.L."


@mistake("2 references are not written like the others (R12A345)", "orders.reference: 2 values are not written like the others")
def code_format(t):
    for r, code in zip(some(t["orders"], 2), ("R12A345", "12-A345")):
        r["reference"] = code


@mistake("2 invoice numbers have a short year (INV-24-00012)", "invoices.invoice_no: 2 values are not written like the others")
def code_format_year(t):
    for r in some(t["invoices"], 2):
        r["invoice_no"] = r["invoice_no"].replace("2024", "24")


@mistake("5 e-mail addresses without @ or without a domain", "customers.email: 5 of 400 values are not valid e-mail addresses")
def bad_email(t):
    for i, r in enumerate(some(t["customers"], 5)):
        r["email"] = [r["email"].replace("@", " at "), r["email"].split("@")[0] + "@", r["email"].replace("@", "")][i % 3]


# --- what files, web pages and spreadsheets do to a text

@mistake("6 names with broken letters (MÃ¼ller)", "customers.name: 6 values have broken letters")
def broken_letters(t):
    names = ("José García", "Anna Müller", "René Moreau", "Björn Olsen", "Zoë Quinn", "François Petit")
    for r, name in zip(some(t["customers"], 6), names):
        r["name"] = name.encode("utf-8").decode("cp1252")


@mistake("4 names with a sign in place of a letter", "customers.name: 4 values have the sign \ufffd")
def lost_letters(t):
    for r in some(t["customers"], 4):
        r["name"] = r["name"].replace("a", "\ufffd", 1)


@mistake("9 titles with &amp; or <br>", "products.title: 9 values hold pieces of HTML")
def html(t):
    for i, r in enumerate(some(t["products"], 9)):
        r["title"] += (" &amp; more", "<br>", " &quot;new&quot;")[i % 3]


@mistake("5 cities with a space that cannot be seen", "customers.city: 5 values hold characters that cannot be seen")
def invisible(t):
    for i, r in enumerate(some(t["customers"], 5)):
        r["city"] += "\u00a0\u200b"[i % 2]


@mistake("4 names with a line break", "customers.name: 4 values hold a line break")
def line_breaks(t):
    for r in some(t["customers"], 4):
        r["name"] = r["name"].replace(" ", "\n")


@mistake("12 tracking numbers became 1.23457E+11", "shipments.tracking: 12 long numbers were shortened")
def sheet_number(t):
    for r in some(t["shipments"], 12):
        r["tracking"] = f"{float(r['tracking']):.5E}"


@mistake("3 article numbers became dates (01-Mar)", "products.sku: 3 values were probably turned into dates")
def sheet_date(t):
    for r, day in zip(some(t["products"], 3), ("01-Mar", "02-Sep", "05-Oct")):
        r["sku"] = day


@mistake("7 totals are #REF!, #VALUE! or #DIV/0!", "orders.total: 7 values of 1,500 are errors of a spreadsheet")
def sheet_error(t):
    for i, r in enumerate(some(t["orders"], 7)):
        r["total"] = ("#REF!", "#VALUE!", "#DIV/0!")[i % 3]


@mistake("descriptions are cut off after 60 letters", "texts are exactly 60 characters long")
def cut_off(t):
    for r in t["products"]:
        r["description"] = r["description"][:60]


# --- the wrong kind of value

@mistake("4 cities are e-mail addresses", "customers.city: 4 values are e-mail addresses")
def wrong_column(t):
    for r in some(t["customers"], 4):
        r["city"] = r["email"]


@mistake("3 cities are numbers", "customers.city: 3 values are numbers")
def number_in_text(t):
    for i, r in enumerate(some(t["customers"], 3)):
        r["city"] = str(4711 + i)


@mistake("2 weights are '12 kg' and '3,5kg'", "products.weight_kg: 2 of 120 values are not numbers")
def text_in_number(t):
    for r, weight in zip(some(t["products"], 2), ("12 kg", "3,5kg")):
        r["weight_kg"] = weight


# --- rows, keys and lines of the file

@mistake("5 payments are there twice", "payments: 5 rows are exact copies of other rows")
def copies(t):
    t["payments"] += [dict(r) for r in some(t["payments"], 5)]


@mistake("5 rows are there twice, in a table without a number for each row", "visits: 5 rows are exact copies of other rows")
def copies_without_key(t):
    r = random.Random(1)
    t["visits"] = [dict(visitor=r.randint(1, 60), page=r.choice(["home", "cart", "search"]),
                        at=dt.datetime(2024, 1, 1) + dt.timedelta(minutes=37 * i)) for i in range(600)]
    t["visits"] += [dict(x) for x in some(t["visits"], 5)]


@mistake("the order lines were loaded twice", "order_items: every row is there 2 times")
def loaded_twice(t):
    t["order_items"] += [dict(r) for r in t["order_items"]]


@mistake("a part of the payments was loaded twice", "payments: 300 rows are exact copies of other rows")
def partly_loaded_twice(t):
    t["payments"] += [dict(x) for x in t["payments"][400:700]]


@mistake("2 customers have the number of another customer", "this is the key of customers, but 2 values are used by more than one row")
def key_twice(t):
    for i, r in enumerate(some(t["customers"], 2)):
        r["customer_id"] = 17 + i


@mistake("2 invoice numbers are there twice", "invoices.invoice_no: 2 values are used by more than one row")
def number_twice(t):
    a, b, c, d = some(t["invoices"], 4)
    a["invoice_no"], b["invoice_no"] = c["invoice_no"], d["invoice_no"]


@mistake("the line with the column names is there three times", "orders: 2 lines repeat the column names")
def names_again(t):
    for i in (300, 700):
        t["orders"].insert(i, {k: k for k in t["orders"][0]})


@mistake("the last line of a file is a total", "payments: the last line is a total")
def total_line(t):
    t["payments"].append(dict(payment_id="Total", amount=round(sum(p["amount"] for p in t["payments"]), 2)))


@mistake("a file has no line with column names", "shipments: the file has no line with column names")
def no_names(t):
    return "shipments"


# --- between tables

@mistake("3 order lines belong to orders that do not exist", "order_items.order_id: 3 rows")
def orphans(t):
    for i, r in enumerate(some(t["order_items"], 3)):
        r["order_id"] = 9000 + i


@mistake("3 orders have no lines", "orders without order_items: 3 rows of 1,500")
def order_without_lines(t):
    gone = {r["order_id"] for r in some(t["orders"], 3)}
    t["order_items"] = [r for r in t["order_items"] if r["order_id"] not in gone]


@mistake("3 orders have two invoices", "orders with more than one row in invoices: 3 rows")
def two_invoices(t):
    for r in some(t["invoices"], 3):
        n = len(t["invoices"]) + 1
        t["invoices"].append(dict(r, invoice_id=n, invoice_no=f"INV-2024-{n:05d}"))


@mistake("3 shipped orders have no shipment", "orders.status decides whether shipments has rows: 3 rows")
def shipped_without_shipment(t):
    gone = {r["order_id"] for r in some(t["shipments"], 3)}
    t["shipments"] = [r for r in t["shipments"] if r["order_id"] not in gone]


@mistake("2 cancelled orders have a payment", "orders.status decides whether payments has rows: 2 rows")
def cancelled_with_payment(t):
    for o in some([o for o in t["orders"] if o["status"] == "cancelled"], 2):
        t["payments"].append(dict(payment_id=len(t["payments"]) + 1, order_id=o["order_id"], paid_on=o["order_date"], amount=o["total"],
                                  method="card"))


@mistake("two employees are each other's manager", "employees.manager_id goes in a circle: 2 rows")
def circle(t):
    t["employees"][6]["manager_id"], t["employees"][7]["manager_id"] = 8, 7


@mistake("3 order lines have another price than their product", "order_items.sku decides order_items.unit_price: 3 rows")
def other_price(t):
    for r in some(t["order_items"], 3):
        r["unit_price"] = round(r["unit_price"] + 1.5, 2)
        r["line_total"] = round(r["quantity"] * r["unit_price"], 2)


@mistake("one table writes ORD-12 where the other has 12", "payments.order_id")
def other_writing(t):
    for r in t["payments"]:
        r["order_id"] = f"ORD-{r['order_id']}"


# --- numbers and dates that a row keeps about other rows

@mistake("3 order totals are wrong", "orders.total = sum(order_items.line_total): matches in 99.8% of 1,500")
def total_off(t):
    for r in some(t["orders"], 3):
        r["total"] = round(r["total"] + 10, 2)


@mistake("3 order totals are wrong; they hold tax and shipping", "orders.total = sum(order_items.line_total) + shipping + tax: matches in 99.8%")
def total_with_shipping(t):
    r = random.Random(5)
    for o in t["orders"]:
        o["shipping"], o["tax"] = r.choice([0, 0, 4.9, 9.9]), round(o["total"] * .19, 2)
        o["total"] = round(o["total"] + o["shipping"] + o["tax"], 2)
    for o in some(t["orders"], 3):
        o["total"] = round(o["total"] + 10, 2)
    del t["payments"], t["invoices"]


@mistake("3 order totals are wrong; the lines have only quantity and price", "orders.total = sum(order_items.quantity x unit_price): matches in 99.8%")
def total_of_products(t):
    for x in t["order_items"]:
        del x["line_total"]
    for o in some(t["orders"], 3):
        o["total"] = round(o["total"] - 7.5, 2)


@mistake("3 order totals are wrong; the lines have a discount", "orders.total = sum(order_items.quantity x unit_price x (1 - discount)): matches in 99.8%")
def total_with_discount(t):
    r, sums = random.Random(6), Counter()
    for x in t["order_items"]:
        del x["line_total"]
        x["discount"] = r.choice([0, 0, 0, .1, .2])
        sums[x["order_id"]] += x["quantity"] * x["unit_price"] * (1 - x["discount"])
    for o in t["orders"]:
        o["total"] = round(sums[o["order_id"]] + 1e-9, 2)
    del t["payments"], t["invoices"]
    for o in some(t["orders"], 3):
        o["total"] = round(o["total"] + 12, 2)


@mistake("4 customers have a wrong number of orders", "customers.order_count = count(orders): matches in 99% of 400")
def wrong_count(t):
    n = Counter(o["customer_id"] for o in t["orders"])
    for c in t["customers"]:
        c["order_count"] = n[c["customer_id"]]
    for c in some(t["customers"], 4):
        c["order_count"] += 1


@mistake("3 products have a wrong average rating", "products.avg_rating = average(reviews.rating): matches in 97.5% of 120")
def wrong_average(t):
    r, stars = random.Random(4), {}
    t["reviews"] = []
    for i in range(1, 901):
        sku, n = r.choice(t["products"])["sku"], r.randint(1, 5)
        t["reviews"].append(dict(review_id=i, sku=sku, rating=n))
        stars.setdefault(sku, []).append(n)
    for p in t["products"]:
        p["avg_rating"] = round(sum(stars[p["sku"]]) / len(stars[p["sku"]]), 1) if p["sku"] in stars else None
    for p in some([p for p in t["products"] if p["avg_rating"]], 3):
        p["avg_rating"] = round(p["avg_rating"] + (-1.5 if p["avg_rating"] > 3 else 1.5), 1)


@mistake("3 customers have a wrong date of the last order", "customers.last_order_date is the newest orders.order_date: 3 rows")
def wrong_last_date(t):
    last: dict = {}
    for o in t["orders"]:
        last[o["customer_id"]] = max(o["order_date"], last.get(o["customer_id"], o["order_date"]))
    for c in t["customers"]:
        c["last_order_date"] = last.get(c["customer_id"])
    for c in some([c for c in t["customers"] if c["last_order_date"]], 3):
        c["last_order_date"] -= dt.timedelta(days=30)


# ------------------------------------------------------------------ what the report says

def said(folder: Path) -> dict[str, set[str]]:
    data = profile(folder, config=False, tips=False).data
    listed = {f"{f['severity']}: {f['message']}" for f in data["findings"] if f["severity"] in ("problem", "warning")}
    below = {f"{f['severity']}: {f['message']}" for f in data["findings"] if f["severity"] not in ("problem", "warning")}
    below |= {f"possible: {r['id'].split(' ')[0]}: {r['summary']}" for r in data["value_checks"] + data["rules"]
              if r["exceptions"] and r["confidence"] != "high"}
    return {"found": listed, "possible": below}


def main() -> int:
    arg = sys.argv[1] if len(sys.argv) > 1 else "1/1"
    part, parts = map(int, arg.split("/")) if "/" in arg else (1, 1)
    if "/" not in arg and arg not in MISTAKES:
        sys.exit(f"no mistake is named {arg}; there are: {', '.join(MISTAKES)}")
    names = [n for i, n in enumerate(MISTAKES) if i % parts == part - 1] if "/" in arg else [arg]
    results: Counter = Counter()
    with tempfile.TemporaryDirectory() as tmp:
        folder, tables = Path(tmp), shop()
        write(tables, folder)
        before = said(folder)
        about_mistakes = [x for x in before["found"] if "looks like personal data" not in x]
        print(f"without a mistake: {len(about_mistakes)} findings", *about_mistakes, sep="\n    ", flush=True)
        for name in names:
            change, what, says = MISTAKES[name]
            wrong = copy.deepcopy(tables)
            write(wrong, folder, without_names=change(wrong))
            now = said(folder)
            new = {k: sorted(now[k] - before[k]) for k in now}
            hits = {k: [x for x in new[k] if says in x] for k in new}
            result = next((k for k in ("found", "possible") if hits[k]), "missed")
            results[result] += 1
            print(f"\n{result:9} {name}: {what}")
            for x in (hits.get(result) or [])[:1] if len(names) > 1 else [f"[{k}] {x}" for k in new for x in new[k]]:
                print(f"          {x}", flush=True)
    print(f"\n{', '.join(f'{n} {k}' for k, n in results.items())}, of {sum(results.values())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
