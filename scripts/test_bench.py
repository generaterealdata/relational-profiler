"""Dev-only: measure how many real problems relational-profiler finds, and how many it reports wrongly.

Takes real sample databases (realdata/, see real_data_check.py), plants errors in known places, writes them as CSV
files (which declare no keys), profiles them, and compares the report with what was planted. The right answers are
worked out here with pandas, from the values before any mess was added; none of the package's own checks are used.
Not part of the package: relational-profiler describes data and never generates it.

Two levels:
  planted  the original data plus planted errors
  messy    the same, plus mess as found in real exports: spaces and case changes, N/A, NULL and - for empty, IDs
           written as 42.0, day/month/year dates, money as "1,234.50", headers in another style, one file with
           semicolons, one in Windows-1252, one with a byte-order mark

Both levels also hold columns of numbers and codes that are easy to take for phone numbers (order numbers, ISBNs, ZIP+4
codes, part numbers, periods, time slots, dates written as text). Nothing should be reported for them.

Each check gets precision (of what was reported, the share that is right) and recall (of what is there, the share
that was reported). Links and personal data are counted per column, everything else per row.

  python scripts/test_bench.py                    development datasets
  python scripts/test_bench.py --held-out         datasets kept aside: numbers only, never details
  python scripts/test_bench.py chinook --seeds 1 --details
  python scripts/test_bench.py --table            the saved results of earlier runs, as Markdown

Datasets can run at the same time, each in its own process.
"""

from __future__ import annotations

import argparse
import io
import json
import random
import re
import shutil
import sqlite3
import sys
import tarfile
import time
import unicodedata
import zipfile
from collections import defaultdict
from pathlib import Path

import pandas as pd

from relational_profiler import profile
from relational_profiler.loader import load, qi

ROOT = Path(__file__).resolve().parents[1] / "realdata"
OUT = ROOT / "bench"
CHECKS = ("links", "orphans", "totals", "dates", "rules", "duplicates", "personal data")
NULL_TOKENS = ("N/A", "NULL", "-", "n/a")


# ------------------------------------------------------------------ datasets

class Data:
    """Tables of text values ("" is empty) and the truth about them."""

    def __init__(self, name: str):
        self.name = name
        self.tables: dict[str, pd.DataFrame] = {}
        self.pk: dict[str, list[str]] = {}
        self.links: list[tuple] = []  # (child, column, parent, column)
        self.pii: dict[tuple, str] = {}  # (table, column) -> kind
        self.totals: list[tuple] = []  # (parent, column, child, column)
        self.dates: list[tuple] = []  # (later table, column, earlier table, column)
        self.orphan_links: list[tuple] = []
        self.fd: list[tuple] = []  # (table, deciding column, decided column): a wrong value is planted
        self.typos: list[tuple] = []
        self.derived: list[tuple] = []  # (table, column worked out from others in the row)
        self.conditional: list[tuple] = []  # (table, status column, value, column that must be filled then)
        self.periods: list[tuple] = []  # (table, column, start, end): one period at a time for each value
        self.people: list[dict] = []  # tables that get re-entered rows
        self.planted: dict[str, dict] = defaultdict(dict)  # check -> {(table, key): what}
        self.duplicates: dict[tuple, str] = {}  # (table, key, key) -> how it was varied
        self.touched: set = set()  # (table, column, key) changed by mess
        self.lookalikes: set = set()  # (table, column) of numbers and codes that are not personal data

    def key(self, table: str) -> pd.Series:
        df, (first, *rest) = self.tables[table], self.pk[table]
        out = df[first]
        for c in rest:
            out = out + "|" + df[c]
        return out


def from_sqlite(name: str, path: Path) -> Data:
    d = Data(name)
    con = sqlite3.connect(path)
    names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE "
                                       "'sqlite_%'")]
    for t in names:
        info = con.execute(f'PRAGMA table_info("{t}")').fetchall()
        blobs = {r[1] for r in info if "BLOB" in (r[2] or "").upper()}
        cur = con.execute(f'SELECT * FROM "{t}"')
        cols = [c[0] for c in cur.description]
        rows = [["" if v is None else "" if isinstance(v, bytes) else str(v) for v in r] for r in cur]
        d.tables[t] = pd.DataFrame(rows, columns=cols, dtype=str).drop(columns=list(blobs))
        d.pk[t] = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])] or [cols[0]]
    for t in names:
        for r in con.execute(f'PRAGMA foreign_key_list("{t}")'):
            parent = next(x for x in names if x.lower() == r[2].lower())
            pcol = r[4] or d.pk[parent][0]
            pcol = next(c for c in d.tables[parent].columns if c.lower() == pcol.lower())
            col = next(c for c in d.tables[t].columns if c.lower() == r[3].lower())
            d.links.append((t, col, parent, pcol))
    con.close()
    return d


def num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def money(s: pd.Series) -> pd.Series:
    return s.map(lambda x: "" if pd.isna(x) else f"{x:.2f}")


def add_sum(d: Data, parent, pkey, column, child, ckey, ccol) -> None:
    sums = num(d.tables[child][ccol]).groupby(d.tables[child][ckey]).sum()
    d.tables[parent][column] = money(d.tables[parent][pkey].map(sums).fillna(0.0).astype(float))


def pii(d: Data, table: str, **cols) -> None:
    for c, kind in cols.items():
        d.pii[(table, c)] = kind


def chinook() -> Data:
    d = from_sqlite("chinook", ROOT / "chinook" / "Chinook_Sqlite.sqlite")
    il = d.tables["InvoiceLine"]
    il["LineTotal"] = money(num(il.UnitPrice) * num(il.Quantity))
    d.totals = [("Invoice", "Total", "InvoiceLine", "LineTotal")]
    d.derived = [("InvoiceLine", "LineTotal")]
    d.dates = [("Employee", "HireDate", "Employee", "BirthDate")]
    d.orphan_links = [("Track", "GenreId", "Genre", "GenreId"), ("Invoice", "CustomerId", "Customer", "CustomerId"),
                      ("InvoiceLine", "TrackId", "Track", "TrackId"), ("Album", "ArtistId", "Artist", "ArtistId")]
    d.fd = [("Invoice", "BillingPostalCode", "BillingCity"), ("InvoiceLine", "TrackId", "UnitPrice")]
    d.typos = [("Invoice", "BillingCountry")]
    d.people = [dict(table="Customer", first="FirstName", last="LastName", email="Email", phone="Phone",
                     address="Address")]
    pii(d, "Customer", FirstName="person_name", LastName="person_name", Address="address", Phone="phone", Fax="phone",
        Email="email")
    pii(d, "Employee", FirstName="person_name", LastName="person_name", Address="address", Phone="phone", Fax="phone",
        Email="email", BirthDate="date_of_birth")
    pii(d, "Invoice", BillingAddress="address")
    return d


def northwind() -> Data:
    d = from_sqlite("northwind", ROOT / "northwind" / "northwind.db")
    rng = random.Random(1)
    orders = d.tables["Orders"]
    keep = sorted(rng.sample(range(len(orders)), 3000))  # a subset: the whole file has 609,283 order lines
    d.tables["Orders"] = orders = orders.iloc[keep].reset_index(drop=True)
    od = d.tables["Order Details"]
    d.tables["Order Details"] = od = od[od.OrderID.isin(set(orders.OrderID))].reset_index(drop=True)
    od["LineTotal"] = money(num(od.UnitPrice) * num(od.Quantity) * (1 - num(od.Discount)))
    add_sum(d, "Orders", "OrderID", "OrderTotal", "Order Details", "OrderID", "LineTotal")
    orders["Status"] = orders.ShippedDate.map(lambda x: "shipped" if x else "open")
    d.totals = [("Orders", "OrderTotal", "Order Details", "LineTotal")]
    d.derived = [("Order Details", "LineTotal")]
    d.dates = [("Orders", "ShippedDate", "Orders", "OrderDate"), ("Orders", "RequiredDate", "Orders", "OrderDate"),
               ("Orders", "OrderDate", "Employees", "HireDate"), ("Employees", "HireDate", "Employees", "BirthDate")]
    d.orphan_links = [("Orders", "CustomerID", "Customers", "CustomerID"),
                      ("Order Details", "ProductID", "Products", "ProductID"),
                      ("Orders", "EmployeeID", "Employees", "EmployeeID"),
                      ("Products", "CategoryID", "Categories", "CategoryID")]
    d.fd = [("Orders", "ShipPostalCode", "ShipCity")]
    d.typos = [("Orders", "ShipCountry"), ("Orders", "ShipRegion")]
    d.conditional = [("Orders", "Status", "shipped", "ShippedDate")]
    d.people = [dict(table="Customers", company="CompanyName", first="ContactName", last=None, email=None,
                     phone="Phone", address="Address")]
    for t in ("Customers", "Suppliers"):
        pii(d, t, ContactName="person_name", Address="address", Phone="phone", Fax="phone")
    pii(d, "Employees", FirstName="person_name", LastName="person_name", Address="address", HomePhone="phone",
        BirthDate="date_of_birth")
    pii(d, "Shippers", Phone="phone")
    pii(d, "Orders", ShipAddress="address")
    return d


def sakila() -> Data:
    d = from_sqlite("sakila", ROOT / "sakila" / "sakila.sqlite")
    add_sum(d, "customer", "customer_id", "total_amount", "payment", "customer_id", "amount")
    r = d.tables["rental"]
    r["rental_status"] = r.return_date.map(lambda x: "returned" if x else "out")
    d.totals = [("customer", "total_amount", "payment", "amount")]
    d.dates = [("rental", "return_date", "rental", "rental_date"), ("payment", "payment_date", "rental", "rental_date"),
               ("rental", "rental_date", "customer", "create_date")]
    d.orphan_links = [("rental", "customer_id", "customer", "customer_id"), ("inventory", "film_id", "film", "film_id"),
                      ("payment", "rental_id", "rental", "rental_id"), ("city", "country_id", "country", "country_id")]
    d.conditional = [("rental", "rental_status", "returned", "return_date")]
    d.periods = [("rental", "inventory_id", "rental_date", "return_date")]  # a DVD is with one customer at a time
    d.people = [dict(table="customer", first="first_name", last="last_name", email="email", phone=None, address=None)]
    pii(d, "customer", first_name="person_name", last_name="person_name", email="email")
    pii(d, "staff", first_name="person_name", last_name="person_name", email="email")
    pii(d, "actor", first_name="person_name", last_name="person_name")
    pii(d, "address", address="address", phone="phone")
    return d


def ourairports() -> Data:
    """OurAirports.com open data (public domain): real, hand-edited data with its own broken links."""
    d = Data("ourairports")
    for f in sorted((ROOT / "ourairports").glob("*.csv")):
        d.tables[f.stem] = pd.read_csv(f, dtype=str, keep_default_na=False, encoding="utf-8")
        d.pk[f.stem] = ["id"]
    for t in ("runways", "airport-frequencies"):
        d.links += [(t, "airport_ref", "airports", "id"), (t, "airport_ident", "airports", "ident")]
    d.links += [("navaids", "associated_airport", "airports", "ident"), ("airports", "iso_region", "regions", "code")]
    d.links += [(t, "iso_country", "countries", "code") for t in ("airports", "navaids", "regions")]
    d.orphan_links = [("runways", "airport_ref", "airports", "id"), ("airports", "iso_country", "countries", "code")]
    d.fd = [("airports", "iso_region", "iso_country"), ("runways", "airport_ref", "airport_ident")]
    d.typos = [("airports", "type"), ("navaids", "usageType")]
    return d


def f1db() -> Data:
    """F1DB (CC BY 4.0): Formula 1 results. Races from 2010 on; every other table whole."""
    d = from_sqlite("f1db", ROOT / "f1db" / "f1db.db")
    race = d.tables["race"]
    recent = set(race.id[num(race.year) >= 2010])
    for t in ("race_data", "race_driver_standing", "race_constructor_standing"):
        d.tables[t] = d.tables[t][d.tables[t].race_id.isin(recent)].reset_index(drop=True)
    for parent, child in (("driver", "season_driver"), ("constructor", "season_constructor"),
                          ("engine_manufacturer", "season_engine_manufacturer"),
                          ("tyre_manufacturer", "season_tyre_manufacturer")):
        d.totals += [(parent, c, child, c) for c in d.tables[parent].columns
                     if c.startswith("total_") and c in d.tables[child].columns]
    d.dates = [("driver", "date_of_death", "driver", "date_of_birth"), ("race", "date", "race", "qualifying_date"),
               ("race", "date", "race", "free_practice_1_date")]
    d.orphan_links = [("race_data", "driver_id", "driver", "id"), ("race", "circuit_id", "circuit", "id"),
                      ("season_entrant_driver", "constructor_id", "constructor", "id")]
    d.fd = [("race", "circuit_layout_id", "circuit_id"), ("season_entrant_engine", "engine_id", "engine_manufacturer_id"),
            ("season_entrant_chassis", "chassis_id", "constructor_id")]
    d.typos = [("race_data", "race_reason_retired")]
    d.people = [dict(table="driver", first="first_name", last="last_name", email=None, phone=None, address=None)]
    pii(d, "driver", name="person_name", first_name="person_name", last_name="person_name", full_name="person_name",
        date_of_birth="date_of_birth")
    return d


def nycflights() -> Data:
    """nycflights13 (CC0): flights from New York in 2013; 25,000 of the 336,776 flights."""
    d = Data("nycflights")
    with tarfile.open(ROOT / "nycflights13" / "nycflights13-0.0.3.tar.gz") as tar:
        for m in tar.getmembers():
            if "/data/" not in m.name:
                continue
            raw, name = tar.extractfile(m).read(), Path(m.name).name.split(".")[0]
            if m.name.endswith(".zip"):
                with zipfile.ZipFile(io.BytesIO(raw)) as z:
                    raw = z.read("flights.csv")
            d.tables[name] = pd.read_csv(io.BytesIO(raw), dtype=str, keep_default_na=False)
            d.tables[name] = d.tables[name].replace("NA", "")  # how R writes an empty value
    f = d.tables["flights"].sample(25000, random_state=1).sort_index().reset_index(drop=True)
    f["gain"] = (num(f.dep_delay) - num(f.arr_delay)).map(lambda x: "" if pd.isna(x) else f"{x:.0f}")
    d.tables["flights"] = f
    d.pk = {"flights": ["year", "month", "day", "hour", "carrier", "flight", "origin"],
            "weather": ["origin", "year", "month", "day", "hour"],
            "airlines": ["carrier"], "airports": ["faa"], "planes": ["tailnum"]}
    d.links = [("flights", "carrier", "airlines", "carrier"), ("flights", "origin", "airports", "faa"),
               ("flights", "dest", "airports", "faa"), ("flights", "tailnum", "planes", "tailnum"),
               ("weather", "origin", "airports", "faa")]
    d.derived = [("flights", "gain")]
    d.typos = [("planes", "manufacturer"), ("planes", "type")]
    return d


def oracle_tables(d: Data, folder: str, script: str, columns: dict) -> None:
    """The rows of the INSERT statements in one of Oracle's sample schema scripts (MIT)."""
    with zipfile.ZipFile(ROOT / "oracle" / "db-sample-schemas.zip") as z:
        text = z.read(f"db-sample-schemas-main/{folder}/{script}").decode("utf-8")
    rows = defaultdict(list)
    token = re.compile(r"'(?:[^']|'')*'|[(),;]|[^'(),;]+")
    for m in re.finditer(r"INSERT INTO (\w+)\s*(?:\(([^)]*)\))?\s*VALUES\s*\(", text):
        names = [c.strip() for c in m[2].split(",")] if m[2] else columns[m[1]]
        depth, cell, cells = 1, "", []
        for tok in token.finditer(text, m.end()):
            x = tok[0]
            depth += (x == "(") - (x == ")")
            if depth == 0 or (x == "," and depth == 1):
                cells.append(cell.strip())
                cell = ""
                if depth == 0:
                    break
            else:
                cell += x
        rows[m[1]].append({c: oracle_value(v) for c, v in zip(names, cells) if c in columns[m[1]]})
    for t, cols in columns.items():
        d.tables[t] = pd.DataFrame(rows[t], columns=cols, dtype=str).fillna("")


def oracle_value(v: str) -> str:
    if v.startswith("TO_DATE("):
        return pd.to_datetime(re.search(r"'([^']*)'", v)[1], format="%d-%m-%Y").strftime("%Y-%m-%d")
    if v.startswith("TO_TIMESTAMP("):
        return pd.to_datetime(re.search(r"'([^']*)'", v)[1][:20], format="%d-%b-%Y %H.%M.%S").strftime("%Y-%m-%d %H:%M:%S")
    if v.startswith("'"):
        return re.sub(r"\s+", " ", v[1:-1].replace("''", "'"))
    return "" if v.upper() == "NULL" else v


def customer_orders() -> Data:
    d = Data("customer_orders")
    oracle_tables(d, "customer_orders", "co_populate.sql", {
        "customers": ["customer_id", "email_address", "full_name"], "products": ["product_id", "product_name", "unit_price"],
        "stores": ["store_id", "store_name", "web_address", "physical_address", "latitude", "longitude"],
        "orders": ["order_id", "order_tms", "customer_id", "store_id", "order_status"],
        "shipments": ["shipment_id", "store_id", "customer_id", "delivery_address", "shipment_status"],
        "order_items": ["order_id", "line_item_id", "product_id", "unit_price", "quantity", "shipment_id"],
        "inventory": ["product_id", "store_id", "product_inventory"]})
    d.pk = {t: [df.columns[0]] for t, df in d.tables.items()}
    d.pk.update(order_items=["order_id", "line_item_id"], inventory=["product_id", "store_id"])
    d.links = [("orders", "customer_id", "customers", "customer_id"), ("orders", "store_id", "stores", "store_id"),
               ("shipments", "store_id", "stores", "store_id"), ("shipments", "customer_id", "customers", "customer_id"),
               ("order_items", "order_id", "orders", "order_id"), ("order_items", "product_id", "products", "product_id"),
               ("order_items", "shipment_id", "shipments", "shipment_id"),
               ("inventory", "store_id", "stores", "store_id"), ("inventory", "product_id", "products", "product_id")]
    oi = d.tables["order_items"]
    oi["line_total"] = money(num(oi.unit_price) * num(oi.quantity))
    add_sum(d, "orders", "order_id", "order_total", "order_items", "order_id", "line_total")
    d.totals = [("orders", "order_total", "order_items", "line_total")]
    d.derived = [("order_items", "line_total")]
    d.fd = [("order_items", "product_id", "unit_price"), ("shipments", "customer_id", "delivery_address")]
    d.typos = [("orders", "order_status"), ("shipments", "shipment_status")]
    d.orphan_links = [("orders", "customer_id", "customers", "customer_id"),
                      ("order_items", "product_id", "products", "product_id"),
                      ("order_items", "shipment_id", "shipments", "shipment_id")]
    d.people = [dict(table="customers", first="full_name", last=None, email="email_address", phone=None, address=None)]
    pii(d, "customers", full_name="person_name", email_address="email")
    pii(d, "shipments", delivery_address="address")
    pii(d, "stores", physical_address="address")
    return d


def human_resources() -> Data:
    d = Data("human_resources")
    oracle_tables(d, "human_resources", "hr_populate.sql", {
        "regions": ["region_id", "region_name"], "countries": ["country_id", "country_name", "region_id"],
        "locations": ["location_id", "street_address", "postal_code", "city", "state_province", "country_id"],
        "departments": ["department_id", "department_name", "manager_id", "location_id"],
        "jobs": ["job_id", "job_title", "min_salary", "max_salary"],
        "employees": ["employee_id", "first_name", "last_name", "email", "phone_number", "hire_date", "job_id", "salary",
                      "commission_pct", "manager_id", "department_id"],
        "job_history": ["employee_id", "start_date", "end_date", "job_id", "department_id"]})
    d.pk = {t: [df.columns[0]] for t, df in d.tables.items()}
    d.pk["job_history"] = ["employee_id", "start_date"]
    d.links = [("countries", "region_id", "regions", "region_id"), ("locations", "country_id", "countries", "country_id"),
               ("departments", "location_id", "locations", "location_id"),
               ("departments", "manager_id", "employees", "employee_id"), ("employees", "job_id", "jobs", "job_id"),
               ("employees", "department_id", "departments", "department_id"),
               ("employees", "manager_id", "employees", "employee_id"),
               ("job_history", "employee_id", "employees", "employee_id"), ("job_history", "job_id", "jobs", "job_id"),
               ("job_history", "department_id", "departments", "department_id")]
    # employees 101 and 200 have job history from before their hire date in Oracle's own file (4 rows).
    d.dates = [("job_history", "end_date", "job_history", "start_date"),
               ("job_history", "start_date", "employees", "hire_date")]
    d.orphan_links = [("employees", "department_id", "departments", "department_id"),
                      ("employees", "manager_id", "employees", "employee_id")]
    d.people = [dict(table="employees", first="first_name", last="last_name", email="email", phone="phone_number",
                     address=None)]
    pii(d, "employees", first_name="person_name", last_name="person_name", phone_number="phone")
    pii(d, "locations", street_address="address")
    return d


DATASETS = {"chinook": chinook, "northwind": northwind, "ourairports": ourairports, "sakila": sakila, "f1db": f1db,
            "nycflights": nycflights, "customer_orders": customer_orders, "human_resources": human_resources}
# Kept aside: numbers only, --details is refused, and nothing is changed because of a case seen here. The labels were
# written from the published schemas. More about both groups: docs/accuracy.md.
HELD_OUT = {"sakila", "nycflights", "customer_orders", "human_resources"}


# ------------------------------------------------------------------ planting errors

LETTERS = "aeiourstln"


def typo(rng: random.Random, s: str) -> str:
    """One realistic slip: two letters swapped, one dropped, doubled or replaced (never the first)."""
    for _ in range(20):
        i = rng.randrange(1, max(2, len(s) - 1))
        kind = rng.choice(("swap", "drop", "double", "replace"))
        if kind == "swap" and i + 1 < len(s):
            out = s[:i] + s[i + 1] + s[i] + s[i + 2:]
        elif kind == "drop":
            out = s[:i] + s[i + 1:]
        elif kind == "double":
            out = s[:i] + s[i] + s[i:]
        else:
            out = s[:i] + rng.choice(LETTERS) + s[i + 1:]
        if out != s:
            return out
    return s + "e"


def no_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def plant(d: Data, rng: random.Random) -> None:
    # 1. the same person or company entered again (first, so the later errors do not touch the copies)
    for who in d.people:
        t = who["table"]
        df, pk = d.tables[t], d.pk[t][0]
        ids = num(df[pk])
        kinds = ["exact", "typo", "case and spaces", "phone format", "word order", "missing contact", "new e-mail",
                 "initial", "typo", "exact"]
        rows, picks = [], rng.sample(range(len(df)), len(kinds))
        for n, (i, kind) in enumerate(zip(picks, kinds)):
            r = df.iloc[i].copy()
            old = r[pk]
            r[pk] = str(int(ids.max()) + 1 + n) if ids.notna().all() else f"Z{n:04d}"[:len(old)]
            first, last, email, phone = who["first"], who["last"], who["email"], who["phone"]
            names = [c for c in (first, last, who.get("company")) if c]
            if kind == "typo":
                c = last or first
                r[c] = typo(rng, r[c])
            elif kind == "case and spaces":
                for c in names:
                    r[c] = no_accents(r[c]).upper() + " "
            elif kind == "phone format" and phone:
                r[phone] = re.sub(r"[ ().-]+", rng.choice(["-", " ", ""]), r[phone]).strip("-")
            elif kind == "word order" and last:
                r[first], r[last] = r[last], r[first]
            elif kind == "word order":
                r[first] = ", ".join(reversed(r[first].split(" ", 1)))
            elif kind == "missing contact" and (phone or email):
                r[phone or email] = ""
            elif kind == "new e-mail" and email:
                r[email] = "new." + r[email]
            elif kind == "initial":
                r[first] = r[first][0] + "." + (r[first][r[first].find(" "):] if not last and " " in r[first] else "")
            d.duplicates[(t, old, r[pk])] = kind
            rows.append(r)
        d.tables[t] = pd.concat([df, pd.DataFrame(rows)], ignore_index=True)

    # 2. wrong values that break a rule
    def pick(t, mask, n):
        idx = [i for i in d.tables[t].index[mask]]
        return rng.sample(idx, min(n, len(idx)))

    for t, a, b in d.fd:
        df = d.tables[t]
        same = df.groupby(a)[a].transform("count") >= 4
        sizes = df.groupby([a, b]).size().reset_index(name="n").sort_values(["n", b], ascending=[False, True])
        usual = df[a].map(sizes.drop_duplicates(a).set_index(a)[b])
        odd = same & (df[a] != "") & (df[b] != "") & (df[b] != usual)
        if odd.sum() > 0.005 * same.sum():
            continue  # one does not decide the other in this data, so a changed value would not be an error
        for k in d.key(t)[odd]:  # already in the original data
            d.planted["rules"][(t, k)] = f"{b} not the usual one (original data)"
        values = sorted(set(df[b]) - {""})
        for i in pick(t, same & (df[a] != "") & (df[b] != ""), 6):
            old = df.at[i, b]
            df.at[i, b] = rng.choice([v for v in values if v != old])
            d.planted["rules"][(t, d.key(t)[i])] = f"wrong {b}"
    for t, c in d.typos:
        df = d.tables[t]
        counts = df[c].value_counts()
        common = [v for v in counts.index if len(v) >= 5 and counts[v] >= 40][:6]
        for v in rng.sample(common, min(3, len(common))):
            i = rng.choice([j for j in df.index[df[c] == v]])
            df.at[i, c] = typo(rng, v)
            d.planted["rules"][(t, d.key(t)[i])] = f"typo in {c}"
    for t, col, value, filled in d.conditional:
        df = d.tables[t]
        for i in pick(t, (df[col] == value) & (df[filled] != ""), 8):
            df.at[i, filled] = ""
            d.planted["rules"][(t, d.key(t)[i])] = f"{col} {value} without {filled}"
    for t, target in d.derived:
        df = d.tables[t]
        for i in pick(t, df[target] != "", 10):
            df.at[i, target] = f"{float(df.at[i, target]) + rng.choice([-1, 1]) * rng.uniform(1, 30):.2f}"
            d.planted["rules"][(t, d.key(t)[i])] = f"wrong {target}"

    for t, who, start, end in d.periods:  # the end moved past the start of the next period
        df = d.tables[t].sort_values([who, start])
        later = df[start].shift(-1).where(df[who] == df[who].shift(-1))
        for i in pick(t, (later.sort_index().notna() & (d.tables[t][end] != "")).to_numpy(), 8):
            d.tables[t].at[i, end] = (pd.Timestamp(later[i]) + pd.Timedelta(days=rng.randint(1, 9))).strftime(
                "%Y-%m-%d %H:%M:%S")

    # 3. totals changed, dates put in the wrong order, links broken
    for t, col, _ct, _cc in d.totals:
        df = d.tables[t]
        for i in pick(t, df[col] != "", 12):
            df.at[i, col] = f"{float(df.at[i, col]) + rng.choice([-1, 1]) * rng.uniform(1, 30):.2f}"
    for lt, lc, et, ec in d.dates:
        if lt != et or len(d.tables[lt]) < 50:
            continue
        df = d.tables[lt]
        for i in pick(lt, (df[lc] != "") & (df[ec] != ""), 6):
            e = pd.Timestamp(df.at[i, ec])
            stamp = e - pd.Timedelta(days=rng.randint(2, 60))
            df.at[i, lc] = stamp.strftime("%Y-%m-%d %H:%M:%S" if ":" in df.at[i, lc] else "%Y-%m-%d")
    for ct, cc, pt, pc in d.orphan_links:
        df = d.tables[ct]
        ids, keys = num(d.tables[pt][pc]), d.key(ct)
        for n, i in enumerate(pick(ct, df[cc] != "", 8)):
            df.at[i, cc] = str(int(ids.max()) + 1000 + n) if ids.notna().all() else f"X{n}{df.at[i, cc][2:]}"
            d.touched.add((ct, cc, keys[i]))  # it breaks rules on that column too: right, and counted as an orphan


def add_lookalikes(d: Data, rng: random.Random) -> None:
    """Columns that look a little like phone numbers and are not: some in the table with people, some in a large one."""
    def isbn(_i):
        n = f"978{rng.randrange(10 ** 9):09d}"
        check = -sum(int(x) * (3 if i % 2 else 1) for i, x in enumerate(n)) % 10
        return f"{n[:3]}-{n[3]}-{n[4:7]}-{n[7:12]}-{check}"

    def day():
        return pd.Timestamp("2024-01-01") + pd.Timedelta(days=rng.randrange(700))

    def period(_i):
        start = rng.randint(1990, 2022)
        return f"{start}-{start + rng.randint(1, 6)}"

    def slot(_i):
        start = rng.randint(7, 17)
        return f"{start:02d}.00-{start + rng.randint(1, 4):02d}.{rng.choice(('00', '30'))}"

    people = {"zip4": lambda i: f"{rng.randint(10000, 99999)}-{rng.randint(1000, 9999)}",
              "part_no": lambda i: f"{rng.randint(100, 999)}-{rng.randint(1000, 9999)}",
              "time_slot": slot,
              # a few values are not dates, so this one stays text in a CSV file too
              "printed_on": lambda i: "not known" if i % 40 == 7 else f"{day():%d.%m.%Y}"}
    large = {"order_number": lambda i: f"2025-{10000 + i}", "invoice_ref": lambda i: f"2025 {200000 + i * 3}",
             "isbn": isbn, "period": period, "checked_on": lambda i: f"{day():%Y-%m-%d}"}
    big = max((t for t in d.tables if len(d.tables[t]) <= 40000), key=lambda t: len(d.tables[t]))
    for table, columns in ((d.people[0]["table"] if d.people else big, people), (big, large)):
        for name, make in columns.items():
            d.tables[table][name] = [make(i) for i in range(len(d.tables[table]))]
            d.lookalikes.add((table, name))


# ------------------------------------------------------------------ mess

def snake(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)).lower()


def spaced(name: str) -> str:
    return snake(name).replace("_", " ").title()


def write(d: Data, folder: Path, messy: bool, rng: random.Random, style: int) -> dict:
    """CSV files, with mess when asked. Returns {(table, written column): original column}."""
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    d.names = {}
    linked = {(c, cc) for c, cc, _, _ in d.links} | {(p, pc) for _, _, p, pc in d.links}
    big = sorted(d.tables, key=lambda t: -len(d.tables[t]))
    semicolon, windows, bom = big[2], next((t for t in big if any(k[0] == t for k in d.pii)), big[0]), big[1]
    out = {t: df.copy() for t, df in d.tables.items()}
    if messy:
        usual, own = rng, random.Random(f"lookalikes-{d.name}-{style}")  # the other columns get the same mess as without them
        for t, df in out.items():
            if len(df) < 20:
                continue
            keys = d.key(t)
            for c in df.columns:
                rng = own if (t, c) in d.lookalikes else usual
                filled = df.index[df[c] != ""]
                if c in d.pk[t] or not len(filled):
                    continue
                sample = df.loc[filled[:50], c]
                numeric = num(sample).notna().all()
                dated = sample.str.match(r"\d{4}-\d\d-\d\d").all()
                if (t, c) in linked:
                    empties = len(filled) < len(df)
                    if numeric and empties:  # an integer column with gaps, exported by a tool that reads it as float
                        df.loc[filled, c] = df.loc[filled, c] + ".0"
                    continue
                n = max(1, len(filled) // 200)
                blanks = [i for i in df.index[df[c] == ""]]
                some = rng.sample(blanks, min(len(blanks), max(1, len(blanks) // 3)))
                if some:
                    df.loc[some, c] = rng.choices(NULL_TOKENS, k=len(some))  # an empty value written as a word
                if dated and (t, c) in {(x[0], x[1]) for x in d.dates} | {(x[2], x[3]) for x in d.dates} \
                        and t == d.dates[0][0]:
                    ts = pd.to_datetime(df.loc[filled, c], format="mixed")
                    has_time = sample.str.contains(":").any()
                    df.loc[filled, c] = ts.dt.strftime("%d/%m/%Y %H:%M:%S" if has_time else "%d/%m/%Y")
                elif not numeric and not dated:
                    some = rng.sample(list(filled), min(n, len(filled)))
                    df.loc[some, c] = [rng.choice([v + " ", " " + v, v.upper(), v.lower()]) for v in df.loc[some, c]]
                    d.touched.update((t, c, k) for k in keys[some])
                elif numeric and (t, c) in {(x[0], x[1]) for x in d.totals}:
                    df.loc[filled, c] = num(df.loc[filled, c]).map(lambda x: f"{x:,.2f}")
    for t, df in out.items():
        rename = {c: (c if not messy or style == 0 else snake(c) if style == 1 else spaced(c)) for c in df.columns}
        d.names.update({(t, w): c for c, w in rename.items()})
        opts = dict(index=False, encoding="utf-8")
        if messy and t == semicolon:
            opts["sep"] = ";"
        if messy and t == bom:
            opts["encoding"] = "utf-8-sig"
        if messy and t == windows:
            opts.update(encoding="cp1252", errors="replace")
        df.rename(columns=rename).to_csv(folder / f"{t}.csv", **opts)
    return d.names


# ------------------------------------------------------------------ the right answers

def true_orphans(d: Data) -> dict[tuple, set]:
    out = {}
    for ct, cc, pt, pc in d.links:
        parents = set(d.tables[pt][pc]) - {""}
        s = d.tables[ct][cc]
        if s.empty:
            continue
        out[(ct, cc, pt, pc)] = set(d.key(ct)[(s != "") & ~s.isin(parents)])
    return out


def true_totals(d: Data) -> dict[tuple, set]:
    out = {}
    for pt, pc, ct, cc in d.totals:
        link = next(l for l in d.links if l[0] == ct and l[2] == pt)
        c, p = d.tables[ct], d.tables[pt]
        sums = num(c[cc]).groupby(c[link[1]]).sum()
        gap = (num(p[pc]) - p[link[3]].map(sums).fillna(0.0)).abs()
        out[(pt, pc, ct, cc)] = set(p[link[3]][gap > 0.0101])
    return out


def true_periods(d: Data) -> dict[tuple, str]:
    """Rows that start before the row before them (same inventory item) has ended, planted or not."""
    out = {}
    for t, who, start, end in d.periods:
        df = d.tables[t].assign(k_=d.key(t))
        df["s_"] = pd.to_datetime(df[start].replace("", None), format="mixed")
        df["e_"] = pd.to_datetime(df[end].replace("", None), format="mixed").fillna(pd.Timestamp("2200-01-01"))
        df = df[(df[who] != "") & df.s_.notna() & (df.e_ >= df.s_)].sort_values([who, "s_", "e_"])
        before = df.groupby(who).e_.shift(1)
        out.update({(t, k): "overlaps the period before it" for k in df.k_[before > df.s_]})
    return out


def true_dates(d: Data) -> dict[tuple, set]:
    out = {}
    for lt, lc, et, ec in d.dates:
        later = pd.to_datetime(d.tables[lt][lc].replace("", None), format="mixed")
        if lt == et:
            earlier = pd.to_datetime(d.tables[et][ec].replace("", None), format="mixed")
        else:
            link = next(l for l in d.links if l[0] == lt and l[2] == et)
            p = pd.to_datetime(d.tables[et].set_index(link[3])[ec].replace("", None), format="mixed")
            earlier = d.tables[lt][link[1]].map(p)
        texts = pd.concat([d.tables[lt][lc], d.tables[et][ec]])
        if not texts[texts != ""].str.contains(":").all():
            later, earlier = later.dt.normalize(), earlier.dt.normalize()
        both = later.notna() & earlier.notna()
        if (later < earlier).sum() > 0.5 * both.sum():
            continue  # most rows of the original data break it: the two dates do not mean what the names suggest
        out[(lt, lc, et, ec)] = set(d.key(lt)[later < earlier])
    return out


# ------------------------------------------------------------------ comparing

class Score:
    def __init__(self):
        self.tp = self.fp = self.fn = 0
        self.wrong: list[str] = []
        self.missed: list[str] = []

    def rows(self, label: str, reported: set, truth: set) -> None:
        self.tp += len(reported & truth)
        self.fp += len(reported - truth)
        self.fn += len(truth - reported)
        if reported - truth:
            self.wrong.append(f"{label}: {len(reported - truth)} e.g. {sorted(map(str, reported - truth))[:3]}")
        if truth - reported:
            self.missed.append(f"{label}: {len(truth - reported)} e.g. {sorted(map(str, truth - reported))[:3]}")


def run_sql(con, d: Data, table: str, sql: str) -> set:
    """The keys of the rows a report's own SQL lists, run on the loaded tables."""
    rev = {c: w for (t, w), c in d.names.items() if t == table}
    cols = ", ".join(f"CAST({qi(rev[c])} AS VARCHAR)" for c in d.pk[table])
    rows = con.execute(f"SELECT {cols} FROM ({sql.rstrip().rstrip(';')})").fetchall()
    return {"|".join(str(x) for x in r) for r in rows}


def measure(d: Data, folder: Path) -> tuple[dict[str, Score], float]:
    orphan_dir = folder.parent / (folder.name + "-orphans")
    shutil.rmtree(orphan_dir, ignore_errors=True)
    t0 = time.perf_counter()
    p = profile(folder, orphans_out=orphan_dir, config=False)
    secs = time.perf_counter() - t0
    data = p.data
    s = {c: Score() for c in CHECKS}

    def orig(t, c):
        return d.names.get((t, c), c)

    # links
    got = {(l["child"]["table"], orig(l["child"]["table"], l["child"]["column"]), l["parent"]["table"],
            orig(l["parent"]["table"], l["parent"]["column"])) for l in p.accepted_links
           if len(l["child"]["columns"]) == 1}
    truth = {l for l in d.links if (d.tables[l[0]][l[1]] != "").any()}
    s["links"].rows("links", got, truth)

    # orphans: every row of every link, from --orphans-out
    want = true_orphans(d)
    files = {}
    for l in p.accepted_links:
        if len(l["child"]["columns"]) != 1:
            continue
        ct, cc = l["child"]["table"], orig(l["child"]["table"], l["child"]["column"])
        pt, pc = l["parent"]["table"], orig(l["parent"]["table"], l["parent"]["column"])
        rows = set()
        if (l["health"]["orphans"]["rows"] or 0) > 0:
            part = [re.sub(r"[^A-Za-z0-9_.-]+", "_", x).strip("._") for x in
                    (ct, l["child"]["column"], pt, l["parent"]["column"])]
            f = pd.read_csv(orphan_dir / f"{part[0]}.{part[1]}__{part[2]}.{part[3]}.csv", dtype=str,
                            keep_default_na=False)
            f.columns = [orig(ct, c) for c in f.columns]
            rows = set(f[d.pk[ct]].agg("|".join, axis=1))
        files[(ct, cc, pt, pc)] = rows
    for link in set(want) | set(files):
        s["orphans"].rows(f"{link[0]}.{link[1]}", files.get(link, set()), want.get(link, set()))

    db = load(folder)
    try:
        for t in db.tables:
            db.con.execute(f"CREATE VIEW {qi(t.name)} AS SELECT * FROM {t.sql}")

        # totals: the report holds the count and the worst rows, not every row
        want = true_totals(d)
        for r in data["totals"]:
            k = (r["parent"]["table"], orig(r["parent"]["table"], r["parent"]["column"]), r["child"]["table"],
                 orig(r["child"]["table"], r["child"]["column"]))
            real = want.pop(k, set())
            right = min(r["mismatches"], len(real)) if all(str(w["key"]) in real for w in r["worst"]) else 0
            s["totals"].tp += right
            s["totals"].fp += r["mismatches"] - right
            s["totals"].fn += len(real) - right
            if r["mismatches"] - right:
                s["totals"].wrong.append(f"{r['id']}: {r['mismatches']} reported, {len(real)} real")
        for k, real in want.items():
            s["totals"].rows(f"no check of {k}", set(), real)

        # dates, by the SQL in the report; rules may find a date order too
        want = true_dates(d)
        found = {}
        for r in data["date_checks"]:
            if r["likely_meaning_differs"]:
                continue  # listed as a note, not as wrong rows
            k = (r["later"]["table"], orig(r["later"]["table"], r["later"]["column"]), r["earlier"]["table"],
                 orig(r["earlier"]["table"], r["earlier"]["column"]))
            found[k] = run_sql(db.con, d, k[0], r["sql"]) if r["violations"] else set()
        rule_rows: dict[str, set] = defaultdict(set)
        for r in data["rules"]:
            if r["confidence"] != "high" or not r["exceptions"] or r["kind"] in ("copied_column", "code_list"):
                continue
            t, cols = r["table"], [orig(r["table"], c) for c in r["columns"]]
            rows = run_sql(db.con, d, t, r["sql"])
            if r["kind"] == "date_order":
                found[(t, cols[0], t, cols[1])] = rows
            else:  # a value changed only by mess is really different there; it counts neither way
                noise = {k for k in rows if any((t, c, k) in d.touched for c in cols)}
                rule_rows[t] |= rows - noise
        for k in set(want) | set(found):
            s["dates"].rows(f"{k[0]}.{k[1]} >= {k[2]}.{k[3]}", found.get(k, set()), want.get(k, set()))
        planted: dict[str, set] = defaultdict(set)
        d.planted["rules"].update(true_periods(d))
        for (t, key), _what in d.planted["rules"].items():
            planted[t].add(key)
        for t in set(planted) | set(rule_rows):
            s["rules"].rows(t, rule_rows[t], planted[t])
            for k in planted[t] - rule_rows[t]:
                s["rules"].missed.append(f"   {t} {k}: {d.planted['rules'][(t, k)]}")
    finally:
        db.con.close()

    # duplicates: pairs of rows
    pairs = set()
    for r in data.get("duplicates") or []:
        for g in r["groups"]:
            if g["confidence"] == "high":
                ks = [str(k) for k in g["keys"]]
                pairs |= {(r["table"], *sorted((a, b))) for i, a in enumerate(ks) for b in ks[i + 1:]}
    want = {(t, *sorted((a, b))): how for (t, a, b), how in d.duplicates.items()}
    s["duplicates"].rows("pairs", pairs, set(want))
    for k in set(want) - pairs:
        s["duplicates"].missed.append(f"   {k}: {want[k]}")

    # personal data: columns, with the right kind (a column of passwords is a note of its own, not personal data)
    flagged = {(t["name"], orig(t["name"], c["name"]), c["personal_data"]["kind"]) for t in data["tables"]
               for c in t["columns"] if c.get("personal_data") and c["personal_data"]["confidence"] != "low"
               and c["personal_data"]["kind"] != "secret"}
    s["personal data"].rows("columns", flagged, {(t, c, k) for (t, c), k in d.pii.items()
                                                 if (d.tables[t][c].str.strip() != "").any()})
    return s, secs


# ------------------------------------------------------------------ running

def pct(a: int, b: int) -> str:
    return "-" if not b else f"{100 * a / b:.1f}%"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*")
    ap.add_argument("--held-out", action="store_true")
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--level", choices=("planted", "messy"), action="append")
    ap.add_argument("--details", action="store_true")
    ap.add_argument("--table", action="store_true", help="print the saved results of earlier runs as Markdown")
    a = ap.parse_args()
    if a.table:
        return table()
    names = a.names or [n for n in DATASETS if (n in HELD_OUT) == a.held_out]
    if a.details and set(names) & HELD_OUT:
        sys.exit("--details is not available for held-out datasets")
    result = {}
    for level in a.level or ("planted", "messy"):
        for name in names:
            total = {c: Score() for c in CHECKS}
            secs = 0.0
            for seed in range(1, a.seeds + 1):
                rng = random.Random(f"{name}-{seed}")
                d = DATASETS[name]()
                plant(d, rng)
                add_lookalikes(d, random.Random(f"lookalikes-{name}-{seed}"))
                folder = OUT / f"{name}-{level}-{seed}"
                write(d, folder, level == "messy", rng, seed % 3)
                s, took = measure(d, folder)
                secs += took
                for c in CHECKS:
                    for f in ("tp", "fp", "fn"):
                        setattr(total[c], f, getattr(total[c], f) + getattr(s[c], f))
                    if a.details:
                        for x in s[c].wrong:
                            print(f"  [{level} {seed}] {c} WRONG  {x}")
                        for x in s[c].missed:
                            print(f"  [{level} {seed}] {c} missed {x}")
            print(f"{name} ({level}, {a.seeds} seeds, {secs / a.seeds:.1f} s a run)")
            for c in CHECKS:
                t = total[c]
                print(f"  {c:14} precision {pct(t.tp, t.tp + t.fp):>6}  recall {pct(t.tp, t.tp + t.fn):>6}  "
                      f"(right {t.tp:,}, wrong {t.fp:,}, missed {t.fn:,})", flush=True)
                result.setdefault(name, {}).setdefault(level, {})[c] = {"right": t.tp, "wrong": t.fp, "missed": t.fn}
    for name, levels in result.items():
        old = OUT / "results" / f"{name}.json"
        old.parent.mkdir(parents=True, exist_ok=True)
        have = json.loads(old.read_text(encoding="utf-8")) if old.exists() else {}
        old.write_text(json.dumps({**have, **{k: dict(v, seeds=a.seeds) for k, v in levels.items()}}, indent=2),
                       encoding="utf-8")
    return 0


def table() -> int:
    """The saved results as Markdown: precision / recall per check."""
    for group, held in (("Development", False), ("Held out", True)):
        for level in ("planted", "messy"):
            print(f"\n{group}, {level}\n\n| Dataset | " + " | ".join(CHECKS) + " |\n|---" * 1
                  + "|---" * len(CHECKS) + "|")
            total = {c: [0, 0, 0] for c in CHECKS}
            for name in [n for n in DATASETS if (n in HELD_OUT) == held]:
                f = OUT / "results" / f"{name}.json"
                r = json.loads(f.read_text(encoding="utf-8")).get(level) if f.exists() else None
                if not r:
                    continue
                cells = []
                for c in CHECKS:
                    right, wrong, missed = r[c]["right"], r[c]["wrong"], r[c]["missed"]
                    total[c] = [x + y for x, y in zip(total[c], (right, wrong, missed))]
                    cells.append(cell(right, wrong, missed))
                print(f"| {name} | " + " | ".join(cells) + " |")
            print("| all | " + " | ".join(cell(*total[c]) for c in CHECKS) + " |")
    return 0


def cell(right: int, wrong: int, missed: int) -> str:
    if not right + wrong + missed:
        return "-"
    return f"{pct(right, right + wrong)} / {pct(right, right + missed)}".replace(".0%", "%")


if __name__ == "__main__":
    sys.exit(main())
