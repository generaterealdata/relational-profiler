"""--save-checks: what holds in the data today, written as a links file that checks newer data."""

import sqlite3

import pytest
import yaml

from relational_profiler import profile
from relational_profiler.cli import main
from relational_profiler.config import load_config
from relational_profiler.loader import InputError

from conftest import write_csv

STATUS = ["new", "paid", "shipped", "cancelled"]


def shop(folder, n=400, *, spoil=None):
    """Customers, orders with a total, their lines, and a code for each product. spoil(tables) changes the rows before they are written."""
    products = [[f"AB-{i:04d}", f"Thing {i}", f"{i % 40 + 1}.50"] for i in range(1, 321)]
    customers = [[str(i), f"Name {i}", f"n{i}@shop.test" if i % 9 else ""] for i in range(1, 61)]
    lines = [[str(i), str((i - 1) // 2 + 1), products[i % 320][0], str(i % 3 + 1), f"{(i % 3 + 1) * float(products[i % 320][2]):.2f}"] for i in range(1, 2 * n + 1)]
    total = {}
    for r in lines:
        total[r[1]] = total.get(r[1], 0) + float(r[4])
    orders = [[str(i), str(i % 60 + 1), f"2024-{i % 12 + 1:02d}-10", f"2024-{i % 12 + 1:02d}-{12 + i % 9}", STATUS[(i + i // 4) % 4], f"{total[str(i)]:.2f}"]
              for i in range(1, n + 1)]
    tables = {"products": products, "customers": customers, "orders": orders, "order_items": lines}
    if spoil:
        spoil(tables)
    for name, header in (("products", ["product_code", "name", "price"]), ("customers", ["customer_id", "name", "email"]),
                         ("orders", ["order_id", "customer_id", "ordered_on", "shipped_on", "status", "total"]),
                         ("order_items", ["item_id", "order_id", "product_code", "quantity", "line_total"])):
        write_csv(folder, name, header, tables[name])
    return folder


def saved(tmp_path, source=None, **how):
    path = tmp_path / "checks.yml"
    p = profile(source or shop(tmp_path / "today"), save_checks=path, **how)
    return p, path, yaml.safe_load(path.read_text("utf-8"))


def of(doc, kind):
    """The columns that have a check of this kind."""
    return [y for x in doc["checks"] if kind in x for y in ([x[kind]] if isinstance(x[kind], str) else x[kind])]


def test_what_holds_is_written(tmp_path):
    p, path, doc = saved(tmp_path)
    assert set(doc["links"]["accept"]) == {"orders.customer_id -> customers.customer_id", "order_items.order_id -> orders.order_id",
                                           "order_items.product_code -> products.product_code"}
    assert doc["totals"] == ["orders.total = sum(order_items.line_total)"]
    assert "orders.shipped_on >= orders.ordered_on" in doc.get("dates", []) + of(doc, "compare")
    assert {"orders.order_id", "customers.customer_id", "products.product_code", "order_items.item_id"} == set(of(doc, "unique"))
    assert {"orders.status", "orders.customer_id", "order_items.quantity"} <= set(of(doc, "never_empty"))
    assert "customers.email" not in of(doc, "never_empty") and "customers.name" not in of(doc, "never_empty")  # 60 rows prove little
    status = next(x for x in doc["checks"] if "one_of" in x)
    assert sorted(status["values"]) == sorted(STATUS) and status["level"] == "warn"
    assert {"matches": "products.product_code", "pattern": "[A-Z]{2}-[0-9]{4}", "level": "warn"} in [{**x, "pattern": x["pattern"].replace("\\-", "-")}
                                                                                                    for x in doc["checks"] if "matches" in x]
    assert p.saved_checks["links"] == 3 and p.saved_checks["totals"] == 1 and p.saved_checks["checks"] == len(of(doc, "never_empty")) + len(of(doc, "between")) + sum(
        1 for x in doc["checks"] if "never_empty" not in x and "between" not in x)
    load_config(path)  # and it can be read


def test_the_file_passes_on_the_same_data(tmp_path):
    _, path, _ = saved(tmp_path)
    again = profile(tmp_path / "today", config=path)
    assert again.failures(["orphans", "totals", "dates", "checks"]) == []
    assert again.data["summary"]["checks"]["pass"] == len(again.data["checks"]) > 10


def spoil(tables):
    tables["orders"][7][0] = "7"  # a key twice: order 8 is gone
    tables["orders"][20][4] = "lost"  # a new status: only a warning
    tables["orders"][30][5] = "1.00"  # a total that is wrong
    tables["orders"][40][1] = ""  # a link that is empty
    tables["products"][3][0] = "AB-5"  # another form: only a warning


def test_newer_data_is_checked_with_it(tmp_path, capsys):
    _, path, _ = saved(tmp_path)
    newer = shop(tmp_path / "tomorrow", spoil=spoil)
    p = profile(newer, config=path)
    bad = {r["id"]: r["status"] for r in p.data["checks"] if r["status"] != "pass"}
    assert {"orders.order_id is unique": "fail", "orders.customer_id is never empty": "fail"}.items() <= bad.items()
    assert sorted(bad.values()) == ["fail", "fail", "warn", "warn"], bad
    assert any("orders.total" in x for x in p.failures("totals"))
    assert main(["profile", str(newer), "--config", str(path), "--out", str(tmp_path / "r.html"), "--fail-on", "checks", "-q"]) == 1
    assert "orders.order_id is unique" in capsys.readouterr().err


def test_links_that_got_much_worse_are_still_checked(tmp_path):
    """Too many orphans, and a link is not found in the data any more; a saved one is."""
    _, path, _ = saved(tmp_path)

    def worse(tables):
        for i, r in enumerate(tables["orders"]):
            r[1] = str(70000 + i) if i % 10 < 8 else r[1]

    newer = shop(tmp_path / "tomorrow", spoil=worse)
    link = "orders.customer_id -> customers.customer_id"
    assert not any(link in x for x in profile(newer).failures("orphans"))
    assert any("orders.customer_id: 320 rows" in x for x in profile(newer, config=path).failures("orphans"))


def test_a_links_file_in_use_is_taken_over(tmp_path):
    today = shop(tmp_path / "today")
    (today / "relational-profiler.yml").write_text(
        "# mine\nlinks:\n  reject:\n    - orders.total -> products.product_code\nignore:\n  columns: ['*.name']\n"
        "checks:\n  - unique: orders.order_id\n  - one_of: orders.status\n    values: [new, paid, shipped, cancelled]\n  - never_empty: orders.status\n", encoding="utf-8")
    _, path, doc = saved(tmp_path, today)
    assert doc["links"]["reject"] == ["orders.total -> products.product_code"] and doc["ignore"] == {"columns": ["*.name"]}
    assert of(doc, "unique").count("orders.order_id") == 1 and of(doc, "one_of") == ["orders.status"] and of(doc, "never_empty").count("orders.status") == 1
    assert profile(today, config=path).failures("checks") == []


def test_a_file_that_is_there_is_never_replaced(tmp_path, capsys):
    path = tmp_path / "checks.yml"
    path.write_text("checks: []\n", encoding="utf-8")
    with pytest.raises(InputError, match="is there already"):
        profile(shop(tmp_path / "today"), save_checks=path)
    assert path.read_text("utf-8") == "checks: []\n"
    assert main(["profile", str(tmp_path / "today"), "--save-checks", str(tmp_path / "x.yml"), "--print-only"]) == 2
    assert "--print-only writes no file" in capsys.readouterr().err
    assert main(["profile", str(tmp_path / "today"), "--save-checks", str(tmp_path / "x.yml"), "--quick", "--out", str(tmp_path / "r.html")]) == 2
    assert not (tmp_path / "x.yml").exists()


def test_what_is_broken_today_is_not_written(tmp_path):
    def broken(tables):
        tables["orders"][5][5] = "0.01"
        tables["orders"][9][3] = "2023-01-01"
        tables["orders"][11][4] = ""

    _, _, doc = saved(tmp_path, shop(tmp_path / "today", spoil=broken))
    assert "totals" not in doc and "orders.status" not in of(doc, "never_empty")
    assert "orders.shipped_on >= orders.ordered_on" not in doc.get("dates", []) + of(doc, "compare")


def test_a_key_of_two_columns_that_is_declared(tmp_path):
    """Each film has one category today. The declared key says that there may be more, so one column alone is not called unique."""
    con = sqlite3.connect(tmp_path / "films.db")
    con.executescript("CREATE TABLE film (film_id INTEGER PRIMARY KEY, title TEXT); CREATE TABLE category (category_id INTEGER PRIMARY KEY, name TEXT);"
                      "CREATE TABLE film_category (film_id INTEGER REFERENCES film, category_id INTEGER REFERENCES category, PRIMARY KEY (film_id, category_id));")
    con.executemany("INSERT INTO film VALUES (?, ?)", [(i, f"Film {i}") for i in range(1, 401)])
    con.executemany("INSERT INTO category VALUES (?, ?)", [(i, f"Sort {i}") for i in range(1, 9)])
    con.executemany("INSERT INTO film_category VALUES (?, ?)", [(i, i % 8 + 1) for i in range(1, 401)])
    con.commit()
    con.close()
    _, _, doc = saved(tmp_path, tmp_path / "films.db")
    assert "film_category.(film_id, category_id)" in of(doc, "unique") and "film_category.film_id" not in of(doc, "unique")


def test_values_stay_out_when_asked(tmp_path):
    _, path, doc = saved(tmp_path, include_values=False)
    assert not of(doc, "one_of") and "shipped" not in path.read_text("utf-8").replace("shipped_on", "")


def test_names_that_the_file_cannot_say_are_left_out(tmp_path):
    header = ["order.id", "a, b", "status: now", "Größe"]
    write_csv(tmp_path / "today", "my orders", header, [[str(i), str(i % 5), STATUS[i % 4], str(i % 7)] for i in range(1, 401)])
    p, path, doc = saved(tmp_path, tmp_path / "today")
    assert profile(tmp_path / "today", config=path).failures("checks") == [] if doc.get("checks") else True
    assert any("my orders.Größe" in x for x in of(doc, "never_empty"))


def test_the_command_says_what_was_saved(tmp_path, capsys):
    today = shop(tmp_path / "today")
    assert main(["profile", str(today), "--save-checks", str(tmp_path / "checks.yml"), "--out", str(tmp_path / "r.html")]) == 0
    out = capsys.readouterr().out
    assert "What holds today is saved in" in out and "3 links, 1 total" in out and "--config" in out
    text = (tmp_path / "checks.yml").read_text("utf-8")
    assert text.startswith("# What holds in today today (")
    assert b"\r\n" not in (tmp_path / "checks.yml").read_bytes()


def test_numbers_that_are_never_negative(tmp_path):
    """One that is negative one day is a warning, never an error. What has a negative value today, or can be negative by its name, gets no check."""
    def rows(tables):
        for i, r in enumerate(tables["products"]):
            r[1] = str(i % 90 - 40)

    today = shop(tmp_path / "today")
    write_csv(today, "stock", ["stock_id", "km_driven", "cost", "price_change", "shelf"],
              [[i, i * 37 % 900, -300 if i == 50 else i * 7 % 60, i % 9, f"{i % 40:03d}"] for i in range(1, 401)])
    _, path, doc = saved(tmp_path, today)
    checks = [x for x in doc["checks"] if "between" in x]
    assert {x["min"] for x in checks} == {0} and {x["level"] for x in checks} == {"warn"} and not any("max" in x for x in checks)
    assert set(of(doc, "between")) == {"stock.km_driven", "order_items.quantity", "order_items.line_total", "orders.total", "products.price"}
    write_csv(today, "stock", ["stock_id", "km_driven", "cost", "price_change", "shelf"],
              [[i, -5 if i == 9 else i * 37 % 900, 5, i % 9, f"{i % 40:03d}"] for i in range(1, 401)])
    p = profile(today, config=path)
    assert [(r["id"], r["exceptions"]) for r in p.data["checks"] if r["status"] == "warn"] == [("stock.km_driven is at least 0", 1)] and p.failures("checks") == []
