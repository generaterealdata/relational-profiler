"""Rules found inside the data, with planted problems and planted traps (patterns that must not be
reported)."""

import random

import jsonschema

from relational_profiler import profile
from relational_profiler.cli import main

from conftest import write_csv
from test_result import schema

ZIPS = {"02116": "Boston", "60601": "Chicago", "73301": "Austin", "98101": "Seattle", "10001": "New York",
        "94105": "San Francisco"}


def rules_by_id(p):
    return {r["id"]: r for r in p.data["rules"]}


def shop(folder, rng=None):
    rng = rng or random.Random(7)
    zips = list(ZIPS)
    customers = []
    for i in range(1, 241):
        z = zips[i % len(zips)]
        customers.append([str(i), f"Person {i}", z, ZIPS[z], rng.choice(["retail", "trade"])])
    customers[41][3] = "Bostn"  # a planted misspelling, also breaks zip -> city
    write_csv(folder, "customers", ["customer_id", "name", "zip", "city", "segment"], customers)
    orders, items = [], []
    item_id = 0
    for o in range(1, 301):
        status = ["pending", "shipped", "delivered", "cancelled"][o % 4]
        shipped_at = f"2025-03-{o % 27 + 1:02d}" if status in ("shipped", "delivered") else ""
        if o == 9:
            shipped_at = ""  # planted: shipped but no shipped_at (order 9 is "shipped": 9 % 4 == 1)
        subtotal = 0.0
        for _ in range(rng.randint(1, 3)):
            item_id += 1
            qty, price = rng.randint(1, 5), rng.choice([2.5, 4.0, 9.99, 12.0, 30.0])
            line = round(qty * price, 2)
            if item_id == 17:
                line += 5  # planted: does not add up
            items.append([str(item_id), str(o), str(qty), f"{price:.2f}", f"{line:.2f}"])
            subtotal += line
        tax, ship = round(subtotal * 0.08, 2), rng.choice([0.0, 4.95, 9.95])
        total = round(subtotal + tax + ship, 2)
        c = (o % 120) + 1
        cname = f"Person {c}" if o not in (5, 6) else "Someone Else"  # planted: 2 stale copies
        orders.append([str(o), str(c), cname, status, shipped_at, f"{subtotal:.2f}", f"{tax:.2f}", f"{ship:.2f}",
                       f"{total:.2f}", f"2025-02-{o % 27 + 1:02d}"])
    write_csv(folder, "orders", ["order_id", "customer_id", "customer_name", "status", "shipped_at", "subtotal",
                                 "tax", "shipping", "total", "ordered_on"], orders)
    write_csv(folder, "order_items", ["item_id", "order_id", "quantity", "unit_price", "line_total"], items)
    return folder


def test_planted_problems_are_found(folder):
    p = profile(shop(folder))
    jsonschema.validate(p.data, schema())
    r = rules_by_id(p)
    zc = r["customers.zip decides customers.city"]
    assert zc["confidence"] == "high" and zc["exceptions"] == 1
    assert zc["examples"][0]["value"] == "02116" and zc["examples"][0]["other"] == "Bostn"
    assert "WITH counts AS" in zc["sql"]

    cond = r["orders.status decides whether orders.shipped_at is filled"]
    assert cond["confidence"] == "high" and cond["exceptions"] == 1
    assert "'shipped'" in cond["rule"] and "'pending'" in cond["rule"]
    assert cond["examples"][0]["key"] == "9"

    line = r["order_items.line_total = quantity x unit_price"]
    assert line["confidence"] == "high" and line["exceptions"] == 1
    assert line["examples"][0]["key"] == "17" and abs(line["examples"][0]["difference"] - 5) < 1e-6

    tot = next(x for x in p.data["rules"] if x["id"].startswith("orders.total = "))
    assert set(tot["columns"]) == {"total", "subtotal", "tax", "shipping"} and tot["exceptions"] == 0

    rare = r["customers.city rare spellings"]
    assert rare["exceptions"] == 1 and rare["examples"][0]["value"] == "Bostn"
    assert rare["examples"][0]["common"] == "Boston"

    copy = r["orders.customer_name copies customers.name"]
    assert copy["kind"] == "copied_column" and copy["exceptions"] == 2

    assert "orders.status code list" in r

    kinds = {(f["kind"], f.get("rule")) for f in p.data["findings"]}
    assert ("rule", "customers.zip decides customers.city") in kinds
    assert ("design", "orders.customer_name copies customers.name") in kinds
    assert p.data["summary"]["rules_with_exceptions"] >= 4


def test_fail_on_rules(folder, tmp_path, capsys):
    shop(folder)
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "-q"]) == 0
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "--fail-on", "rules", "-q"]) == 1
    err = capsys.readouterr().err
    assert "order_items.line_total = quantity x unit_price" in err
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "--fail-on", "rules", "--no-rules",
                 "-q"]) == 0


def test_links_file_ignores_a_rule(folder):
    shop(folder)
    (folder / "relational-profiler.yml").write_text(
        "rules:\n  ignore:\n    - customers.zip decides customers.city\nsettings:\n  auto_rules: true\n",
        encoding="utf-8")
    r = rules_by_id(profile(folder))
    assert "customers.zip decides customers.city" not in r
    assert "customers.city rare spellings" in r


def test_no_values_keeps_values_out(folder):
    p = profile(shop(folder), include_values=False)
    for r in p.data["rules"]:
        assert r["examples"] == [], r["id"]
        assert "Bostn" not in r["rule"] and "'shipped'" not in r["rule"]
    assert "Bostn" not in p.to_json()


def test_traps_are_not_rules(folder):
    rng = random.Random(3)
    rows = []
    for i in range(1, 401):
        country = ["Venezuela", "Mexico"][i % 2]
        city = {"Venezuela": ["San Cristobal", "Caracas"], "Mexico": ["Mexico DF", "Puebla"]}[country][i % 4 // 2]
        zipc = {"San Cristobal": "5022", "Caracas": "1010", "Mexico DF": "5022", "Puebla": "72000"}[city]
        rows.append([str(i), zipc, city, country,
                     rng.choice(["a", "b", "c", "d", "e", "f"]),  # noise: decides nothing
                     "Y" if rng.random() < 0.97 else "N",  # skewed: "decided" by anything
                     f"{rng.uniform(1, 100):.2f}", f"{rng.uniform(1, 100):.2f}", f"{rng.uniform(1, 200):.2f}",
                     "2025-01-01 10:00:00" if i % 50 else "2025-01-01 10:00:01"])
    write_csv(folder, "sites", ["site_id", "zip", "city", "country", "grp", "active", "price", "tax", "total",
                                "last_update"], rows)
    p = profile(folder)
    r = rules_by_id(p)
    # the same postal code in two countries is not an exception: checked within each country
    zc = r.get("sites.zip decides sites.city")
    assert zc is None or zc["exceptions"] == 0
    assert "sites.zip decides sites.country" not in r or r["sites.zip decides sites.country"]["confidence"] == "medium"
    assert not any("grp" in x["columns"] or "active" in x["columns"] for x in p.data["rules"]
                   if x["kind"] == "column_rule")
    assert not any(x["kind"] == "derived" for x in p.data["rules"])  # random numbers never add up
    assert not any("last_update" in x["columns"] for x in p.data["rules"] if x["kind"] == "column_rule")
    assert not [f for f in p.data["findings"] if f["kind"] == "rule"]


def test_date_order_from_values(folder):
    rows = []
    for i in range(1, 301):
        d1 = f"2025-01-{i % 28 + 1:02d}"
        d2 = f"2025-02-{i % 28 + 1:02d}" if i != 50 else "2024-12-01"
        rows.append([str(i), d1, d2])
    write_csv(folder, "readings", ["reading_id", "measured", "reported"], rows)
    r = rules_by_id(profile(folder))
    d = r["readings.reported >= readings.measured"]
    assert d["kind"] == "date_order" and d["exceptions"] == 1 and d["confidence"] == "high"
    assert d["examples"][0]["key"] == "50"


def test_medium_rules_are_not_findings(folder):
    rng = random.Random(5)
    rows = []
    for i in range(1, 301):
        g = str(i % 30)
        rows.append([str(i), g, f"v{int(g) % 7}" if i != 77 else "v99"])
    write_csv(folder, "things", ["thing_id", "batch", "colour"], rows)
    p = profile(folder)
    r = rules_by_id(p)
    rule = r.get("things.batch decides things.colour")
    assert rule is not None and rule["confidence"] == "medium" and rule["exceptions"] == 1
    assert not [f for f in p.data["findings"] if f.get("rule") == rule["id"]]
    del rng


def test_a_price_that_changed_is_not_an_error(folder):
    """Half of the products got a new price: the old and the new one are both right."""
    write_csv(folder, "products", ["product_id", "label"], [[str(i), f"L{i}"] for i in range(1, 41)])
    write_csv(folder, "order_items", ["item_id", "product_id", "unit_price"],
              [[str(i), str(i % 40 + 1), f"{10 + i % 40 + (3 if i > 1170 and i % 2 else 0)}.00"] for i in range(1, 1201)])
    p = profile(folder)
    r = rules_by_id(p).get("order_items.product_id decides order_items.unit_price")
    assert r is None or r["confidence"] == "medium"
    assert not [f for f in p.data["findings"] if f["kind"] == "rule"]


def test_a_type_says_what_applies_not_that_it_is_filled(folder):
    """A lap time is empty in a few qualifying rows because no time was set; a shipped order must have its date."""
    rows = [[str(i), ["QUALIFYING", "RACE"][i % 2], "" if i % 2 or i in (40, 80) else str(60 + i % 9),
             ["shipped", "open"][i % 2], "" if i % 2 or i == 50 else f"2025-01-{i % 28 + 1:02d}"]
            for i in range(1, 1001)]
    write_csv(folder, "entries", ["entry_id", "type", "qualifying_time", "status", "shipped_on"], rows)
    r = rules_by_id(profile(folder))
    assert r["entries.type decides whether entries.qualifying_time is filled"]["confidence"] == "medium"
    s = r["entries.status decides whether entries.shipped_on is filled"]
    assert s["confidence"] == "high" and s["exceptions"] == 1


def test_a_discount_in_the_formula(folder):
    rng = random.Random(8)
    rows = []
    for i in range(1, 401):
        q, p, d = rng.randint(1, 9), rng.choice([4.5, 9.9, 20.0]), 0.25 if i % 20 == 0 else 0
        rows.append([str(i), str(q), str(p), str(d), f"{q * p * (1 - d) + (7 if i == 41 else 0):.2f}"])
    write_csv(folder, "lines", ["line_id", "quantity", "unit_price", "discount", "line_total"], rows)
    r = rules_by_id(profile(folder))["lines.line_total = quantity x unit_price x (1 - discount)"]
    assert r["exceptions"] == 1 and r["examples"][0]["key"] == "41"


def test_a_zero_is_not_called_empty(folder):
    """A cancelled order has the total 0 and no refund: "empty or 0" for the first, "empty" for the second."""
    rows = []
    for i in range(1, 121):
        done = i % 4 != 0
        rows.append([str(i), "completed" if done else "cancelled", f"{20 + i * 1.37:.2f}" if done else "0",
                     f"{5 + i * 0.71:.2f}" if done else ""])
    write_csv(folder, "orders", ["order_id", "status", "total", "completed_amount"], rows)
    r = rules_by_id(profile(folder))
    zero, empty = (r[f"orders.status decides whether orders.{c} is filled"] for c in ("total", "completed_amount"))
    assert zero["rule"] == "when status is 'completed', total is filled and not 0; when status is 'cancelled', it is empty or 0"
    assert any("total empty or 0 in 100%" in e for e in zero["evidence"])
    assert empty["rule"].endswith("when status is 'cancelled', it is empty")
    r = rules_by_id(profile(folder, include_values=False))
    assert r["orders.status decides whether orders.total is filled"]["rule"].endswith("empty or 0 for 1 other")


def test_the_same_data_gives_the_same_rule_text(folder):
    """Misspellings seen equally often are listed by value, not in the order DuckDB happens to return them."""
    kinds = ["delivered", "in transit", "collected", "returned"] * 100
    kinds[11], kinds[150], kinds[277] = "returnde", "collectd", "delivred"
    write_csv(folder, "parcels", ["parcel_id", "state"], [[str(i + 1), k] for i, k in enumerate(kinds)])
    rule = rules_by_id(profile(folder))["parcels.state rare spellings"]
    assert [e["value"] for e in rule["examples"]] == ["collectd", "delivred", "returnde"]
    assert "IN ('collectd', 'delivred', 'returnde')" in rule["sql"]
