"""Rules found inside the data, with planted problems and planted traps (patterns that must not be
reported)."""

import random
import sqlite3

import jsonschema
import pytest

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


def test_what_a_slip_of_the_finger_is():
    from relational_profiler.rules import slip

    for a, b, how in (("germny", "germany", "missing"), ("shiped", "shipped", "missing"), ("sshipped", "shipped", "missing"), ("recieved", "received", "swapped"),
                      ("in trnasit", "in transit", "swapped"), ("adults", "adult", "missing"), ("skirts", "shirts", "changed"), ("iceland", "ireland", "changed")):
        assert slip(a, b) == slip(b, a) == how, (a, b)
    for a, b in (("35.000", "5.000"), ("+5.000", "5.000"), ("type b", "type a"), ("phase ii", "phase i"), ("stage xviii", "stage xvii"), ("2019-a", "2018-a"),
                 ("atypical", "typical"), ("incomplete", "complete"), ("unemployed", "employed"), ("import duty", "export duty"), ("north west", "north east"),
                 ("hypotension", "hypertension"), ("niger", "nigeria"), ("category a", "category"), ("size 38", "size 39")):
        assert slip(a, b) is slip(b, a) is None, (a, b)


def test_another_letter_can_make_another_word(folder):
    """Skirts are no misspelled shirts: listed for whoever looks, but no finding."""
    kinds = ["Shirts", "Trousers", "Jackets", "Shoes"] * 100
    kinds[11] = "Skirts"
    write_csv(folder, "articles", ["article_id", "category"], [[str(i + 1), k] for i, k in enumerate(kinds)])
    p = profile(folder)
    r = rules_by_id(p)["articles.category possible misspellings"]
    assert r["confidence"] == "medium" and "'Skirts' (1 row) may be a misspelling of 'Shirts'" in r["rule"]
    assert not [f for f in p.data["findings"] if f["kind"] == "rule"]
    kinds[25] = "Trouesrs"  # a sure one next to it: that is a finding, the other one stays possible
    write_csv(folder, "articles", ["article_id", "category"], [[str(i + 1), k] for i, k in enumerate(kinds)])
    r = rules_by_id(profile(folder))
    assert [(k, x["confidence"], [e["value"] for e in x["examples"]]) for k, x in r.items() if x["kind"] == "rare_value"] == [
        ("articles.category rare spellings", "high", ["Trouesrs"]), ("articles.category possible misspellings", "medium", ["Skirts"])]


def test_another_letter_that_another_column_settles(folder):
    """Every other order to that address goes to Germany, so Gertany is no other country. Nothing says so for Nurway: its address is seen once.
    And a brand makes shirts and skirts."""
    lands, goods = ["Germany", "France", "Norway", "Austria"], ["Shirts", "Trousers", "Jackets", "Shoes", "Shirts", "Shirts"]
    rows = [[str(i), f"{i % 40} Main Road", lands[i % 4], f"Brand {i % 7}", goods[i * 7 % 6]] for i in range(1, 801)]
    rows[79][2], rows[120][2], rows[161][1:3], rows[200][4] = "Gertany", "Fiance", ["9 Side Road", "Nurway"], "Skirts"
    write_csv(folder, "orders", ["order_id", "address", "country", "brand", "category"], rows)
    p = profile(folder)
    r = {k: x for k, x in rules_by_id(p).items() if x["kind"] == "rare_value"}
    assert {k: (x["confidence"], [e["value"] for e in x["examples"]]) for k, x in r.items()} == {
        "orders.country rare spellings": ("high", ["Fiance", "Gertany"]), "orders.country possible misspellings": ("medium", ["Nurway"]),
        "orders.category possible misspellings": ("medium", ["Skirts"])}
    assert "the other rows with the same address hold the common value" in r["orders.country rare spellings"]["evidence"][-1]
    assert [f["exceptions"] if "exceptions" in f else f["rows"] for f in p.data["findings"] if "country" in str(f)] == [2]


def test_a_misspelled_name_of_somebody_who_comes_again(folder):
    """The salespeople of many orders. Nobody is named in the sentence; first names alone are left out: Christan can be somebody else."""
    staff = ["Amanda Freitag", "Boris Lund", "Carla Moen", "Diego Ruiz", "Elena Vik", "Christina Berg", "Greta Holm", "Hanna Dahl", "Ivan Falk", "Julia Lind"]
    rows = [[str(i), staff[i % 10], staff[i % 10].split()[0]] for i in range(1, 401)]
    rows[37][1], rows[44][2] = "Amanda Frietag", "Christna"
    write_csv(folder, "orders", ["order_id", "salesperson", "first_name"], rows)
    p = profile(folder)
    assert [k for k in rules_by_id(p) if "rare" in k] == ["orders.salesperson rare spellings"]
    r = rules_by_id(p)["orders.salesperson rare spellings"]
    assert (r["confidence"], r["exceptions"], r["rule"]) == ("high", 1, "1 rare value one letter away from a common value")
    assert r["examples"] == [{"value": "Amanda Frietag", "rows": 1, "common": "Amanda Freitag", "common_rows": 40}] and "Amanda Frietag" in r["sql"]
    [f] = [f for f in p.data["findings"] if f["kind"] == "rule"]
    assert "Amanda" not in f["message"]
    q = profile(folder, mask_pii=True)
    assert rules_by_id(q)["orders.salesperson rare spellings"]["summary"] == r["summary"] and "Frietag" not in q.to_json() + q.html()


def test_what_many_keys_do_not_decide_is_seen_in_a_part_of_them(folder, monkeypatch):
    """3,000 customers decide their town and nothing else about 12,000 orders. Only the town is compared in all rows, and the rules are the same."""
    from relational_profiler import rules

    r = random.Random(5)
    towns = [f"Town {a}{b}" for a in "abcdefghij" for b in "klmnopqrst"]
    rows = [[str(i), str(c), towns[c % 100] if i != 700 else "Town xy", str(r.randint(1, 60)), str(r.randint(1, 400)), r.choice("ABCDEFGH")]
            for i, c in enumerate((k * 7 % 3000 + 1 for k in range(12000)), 1)]
    write_csv(folder, "orders", ["order_id", "buyer_no", "ship_town", "shelf_no", "weight", "lane"], rows)
    whole = profile(folder).data["rules"]
    asked, real = [], rules._one_value

    def noted(db, t, keys, some, where=""):
        asked.append((keys, [c.name for c in some], bool(where)))
        return real(db, t, keys, some, where)
    monkeypatch.setattr(rules, "_one_value", noted)
    monkeypatch.setattr(rules, "MANY_KEYS", 1000)
    monkeypatch.setattr(rules, "PART", 5)
    assert profile(folder).data["rules"] == whole
    [town] = [x for x in whole if x["id"] == "orders.buyer_no decides orders.ship_town"]
    assert town["exceptions"] == 1
    of_buyers = [(columns, part) for keys, columns, part in asked if "buyer_no" in keys[-1]]
    assert of_buyers == [(["ship_town", "shelf_no", "weight", "lane"], True), (["ship_town"], False)]


def test_the_same_data_gives_the_same_examples(folder):
    """More rows break a rule by the same amount than are shown: the ones with the smallest keys are, whatever their place in the file."""
    rng = random.Random(4)
    rows = []
    for i in range(1, 2001):
        q, p = rng.randint(1, 9), rng.randint(100, 9900) / 100
        rows.append([i, q, f"{p:.2f}", f"{q * p + (1 if i % 200 == 7 else 0):.2f}"])
    rng.shuffle(rows)
    write_csv(folder, "order_items", ["item_id", "quantity", "unit_price", "line_total"], rows)
    r = next(r for r in profile(folder).data["rules"] if r["kind"] == "derived")
    assert r["exceptions"] == 10 and [str(x["key"]) for x in r["examples"]] == ["7", "207", "407", "607", "807"]


def test_the_same_data_gives_the_same_rule_text(folder):
    """Misspellings seen equally often are listed by value, not in the order DuckDB happens to return them."""
    kinds = ["delivered", "in transit", "collected", "returned"] * 100
    kinds[11], kinds[150], kinds[277] = "returnde", "collectd", "delivred"
    write_csv(folder, "parcels", ["parcel_id", "state"], [[str(i + 1), k] for i, k in enumerate(kinds)])
    rule = rules_by_id(profile(folder))["parcels.state rare spellings"]
    assert [e["value"] for e in rule["examples"]] == ["collectd", "delivred", "returnde"]
    assert "IN ('collectd', 'delivred', 'returnde')" in rule["sql"]


def test_a_date_that_all_rows_share_is_no_rule(folder):
    """exported_on is after every other date, and says nothing about any row."""
    rows = [[str(i), f"2024-{i % 12 + 1:02d}-{i % 28 + 1:02d}", f"2024-{i % 12 + 1:02d}-{min(28, i % 28 + 3):02d}", "2025-06-30"] for i in range(1, 121)]
    write_csv(folder, "orders", ["order_id", "ordered_on", "shipped_on", "exported_on"], rows)
    ids = {r["id"] for r in profile(folder).data["rules"] if r["kind"] == "date_order"}
    assert not [x for x in ids if "exported_on" in x]


@pytest.mark.parametrize("columns", [("city", "zip"), ("zip", "city")])
def test_other_mistakes_do_not_hide_a_wrong_postal_code(tmp_path, columns):
    """Eight cities with many customers each. Every postal code has a few rows where the city is not known, is written in another way or is
    an e-mail address, so no postal code has one city only."""
    cities = [("Berlin", "10115"), ("Hamburg", "20095"), ("Munich", "80331"), ("Vienna", "1010"), ("Graz", "8010"), ("Zurich", "8001"), ("Paris", "75001"), ("Lyon", "69001")]
    rows = [[i, *cities[i % 8]] for i in range(800)]
    for i in range(32):
        rows[100 + i][1] = ["unknown", "Unknown", "n/a", "TBD"][i // 8]
    for i in range(16):
        rows[200 + i][1] = rows[200 + i][1].upper()
    wrong = {301: "20095", 402: "8010", 503: "75001"}
    for i, code in wrong.items():
        rows[i][2] = code
    for i in range(600, 612):
        rows[i][1] = f"someone{i}@mail.example"
    con = sqlite3.connect(tmp_path / "x.db")
    con.execute(f"CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, {columns[0]} TEXT, {columns[1]} TEXT)")
    con.executemany("INSERT INTO customers (customer_id, city, zip) VALUES (?, ?, ?)", rows)
    con.commit()
    p = profile(tmp_path / "x.db")
    rule = f"customers.{columns[0]} decides customers.{columns[1]}"
    r = rules_by_id(p)[rule]
    odd = sorted(wrong) if columns[0] == "city" else sorted([*wrong, *range(600, 612)])  # each e-mail address is there once, so it decides nothing
    assert r["confidence"] == "high" and r["exceptions"] == len(odd) and r["rows_checked"] == 800 - 32 - 12 * (columns[0] == "city")
    assert "rows with a word for 'not known' (n/a, tbd, unknown) are left out" in r["evidence"]
    assert sorted(x[0] for x in con.execute(r["sql"]).fetchall()) == odd
    con.close()
    assert rule in [f.get("rule") for f in p.data["findings"]]
    assert {x["value" if columns[0] == "city" else "usual"] for x in r["examples"]} <= {c for c, _ in cities}  # not in small letters


def test_a_status_behind_many_flags(folder):
    status = ["pending", "shipped", "delivered", "cancelled"]
    rows = [[str(i), *(["true", "false"][i * k % 7 % 2] for k in range(1, 15)), status[i % 4], f"2025-03-{i % 27 + 1:02d}" if i % 4 in (1, 2) and i != 9 else "", str(i % 50 + 1)]
            for i in range(1, 301)]
    write_csv(folder, "orders", ["order_id", *(f"flag_{k}" for k in range(1, 15)), "status", "shipped_at", "amount"], rows)
    r = rules_by_id(profile(folder))["orders.status decides whether orders.shipped_at is filled"]
    assert (r["confidence"], r["exceptions"], r["rows_checked"]) == ("high", 1, 300) and r["examples"][0]["key"] == "9"


@pytest.mark.parametrize("written, left_out, wrong", [([], 0, 0), (["Oslo"], 0, 1), (["unknown"] * 3, 3, 0)])
def test_the_rows_that_a_column_rule_counts(folder, written, left_out, wrong):
    rows = [[f"{1000 + 7 * z}", f"Town {z}"] for z in range(6) for _ in range(10)]
    rows[0][1] = rows[1][1] = ""
    for row, city in zip(rows[40:], written):
        row[1] = city
    rows += [["9001", "Alone"], ["9002", "Half"], ["9002", ""], ["", "Nowhere"], ["", "Nowhere"]]
    write_csv(folder, "places", ["place_id", "zip", "city"], [[str(i), *r] for i, r in enumerate(rows, 1)])
    r = rules_by_id(profile(folder))["places.zip decides places.city"]
    # ten rows for each of six postal codes, without the two that have no city; "unknown" is no city either
    assert (r["rows_checked"], r["exceptions"]) == (58 - left_out, wrong)
    assert r["evidence"][0].startswith(f"6 zip values repeat in {58 - left_out} rows")
