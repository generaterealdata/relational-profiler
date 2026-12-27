"""Totals of more than one column, counts and averages that a parent row keeps, and the reasons for gaps that need the child rows."""

import random
import sqlite3

import duckdb
import pytest

from relational_profiler import profile
from relational_profiler.loader import InputError
from relational_profiler.totals import parse_total_spec

from conftest import saved, write_csv

WRONG = {17: 5.0, 40: -2.5, 88: 20.0}  # order number -> how far its total is off


def write_rows(folder, **tables):
    for name, rows in tables.items():
        write_csv(folder, name, list(rows[0]), [list(r.values()) for r in rows])
    return folder


def shop(make, orders=120, seed=1, wrong=WRONG):
    """Orders with 1 to 4 lines each. make(rng, i, lines) adds columns to the lines and gives the columns of the order; its total is
    then moved for the orders in wrong."""
    rng, head, items = random.Random(seed), [], []
    for i in range(1, orders + 1):
        lines = [{"item_id": f"{i}-{j}", "order_id": i} for j in range(rng.randint(1, 4))]
        order = make(rng, i, lines)
        order["total"] = f"{round(order['total'] + 1e-9, 2) + wrong.get(i, 0):.2f}"
        head.append({"order_id": i, **order})
        items += lines
    return {"orders": head, "order_items": items}


def money(rng, low=3, high=90):
    return round(rng.uniform(low, high), 2)


def priced(rng, lines, **more):
    """quantity and unit_price for each line, and what is given; the sum of quantity x unit_price."""
    for line in lines:
        line |= {"quantity": rng.randint(1, 5), "unit_price": money(rng), **{k: f(rng) for k, f in more.items()}}
    return sum(x["quantity"] * x["unit_price"] for x in lines)


def rows_of(db_file, sql):
    con = sqlite3.connect(db_file)
    try:
        return [r[0] for r in con.execute(sql).fetchall()]
    finally:
        con.close()


def run_in_duckdb(folder, sql):
    with duckdb.connect() as con:
        for f in folder.glob("*.csv"):
            con.execute(f"CREATE TABLE {f.stem} AS SELECT * FROM read_csv('{f.as_posix()}')")
        return [r[0] for r in con.execute(sql).fetchall()]


def plain(rng, i, lines):
    return {"total": priced(rng, lines)}


def line_discount(rng, i, lines):
    priced(rng, lines, discount=lambda r: r.choice([0, 0, 0.1, 0.25]))
    return {"total": sum(x["quantity"] * x["unit_price"] * (1 - x["discount"]) for x in lines)}


def shipping_and_tax(rng, i, lines):
    s, shipping, tax = priced(rng, lines), rng.choice([0, 4.99, 9.99, 14.5]), money(rng, 1, 9)
    return {"shipping": shipping, "tax": tax, "total": s + shipping + tax}


def voucher(rng, i, lines):
    for line in lines:
        line["line_total"] = money(rng)
    off = rng.choice([0, 0, 2.5, 5, 7.5])
    return {"voucher_amount": off, "total": sum(x["line_total"] for x in lines) - off}


def rare_voucher(rng, i, lines):
    """Only four orders have one: a few hundred rows taken at random need not show it."""
    for line in lines:
        line["line_total"] = money(rng)
    off = {5: 2.5, 60: 4.75, 61: 10, 110: 3.2}.get(i, 0)
    return {"voucher_amount": off, "total": sum(x["line_total"] for x in lines) - off}


def negative_discount(rng, i, lines):
    s, off = priced(rng, lines), -rng.choice([0, 1.5, 2.25, 3])
    return {"discount": off, "total": s + off}


def tax_rate(rng, i, lines):
    s, rate = priced(rng, lines), rng.choice([0.07, 0.19])
    return {"tax_rate": rate, "total": s * (1 + rate)}


def percent_off(rng, i, lines):
    s, off, shipping = priced(rng, lines), rng.choice([0, 5, 10, 15]), rng.choice([0, 6.5])
    return {"discount_percent": off, "shipping_fee": shipping, "total": s * (1 - off / 100) + shipping}


def empty_shipping(rng, i, lines):
    """No shipping: the cell is empty, not 0."""
    s, shipping = priced(rng, lines), rng.choice([None, 4.99, 7.5])
    return {"shipping": shipping, "total": s + (shipping or 0)}


@pytest.mark.parametrize("make, expected", [
    (plain, "sum(order_items.quantity x unit_price)"),
    (line_discount, "sum(order_items.quantity x unit_price x (1 - discount))"),
    (shipping_and_tax, "sum(order_items.quantity x unit_price) + shipping + tax"),
    (voucher, "sum(order_items.line_total) - voucher_amount"),
    (rare_voucher, "sum(order_items.line_total) - voucher_amount"),
    (negative_discount, "sum(order_items.quantity x unit_price) + discount"),
    (tax_rate, "sum(order_items.quantity x unit_price) x (1 + tax_rate)"),
    (percent_off, "sum(order_items.quantity x unit_price) x (1 - discount_percent / 100) + shipping_fee"),
    (empty_shipping, "sum(order_items.quantity x unit_price) + shipping"),
])
def test_a_total_of_several_columns(folder, make, expected):
    data = shop(make)
    write_rows(folder, **data)
    [r] = profile(folder).data["totals"]
    assert r["id"] == f"orders.total = {expected}" and r["origin"] == "auto" and r["how"] == "sum"
    assert (r["parents_compared"], r["mismatches"]) == (120, 3)
    assert {int(w["key"]): w["gap"] for w in r["worst"]} == pytest.approx(WRONG, abs=0.011)
    assert r["parent"]["columns"][0] == "total" and set(r["child"]["columns"]) <= set(data["order_items"][0])
    # the SQL lists the same rows, the largest gap first
    assert [int(x) for x in run_in_duckdb(folder, r["sql"])] == [88, 17, 40]
    # and what the report shows can be given back to it
    [again] = profile(folder, totals=[r["id"]], auto_totals=False).data["totals"]
    assert again["id"] == r["id"] and again["origin"] == "user" and again["mismatches"] == 3


def test_the_sql_runs_in_sqlite(tmp_path):
    data, file = shop(percent_off), tmp_path / "shop.db"
    con = sqlite3.connect(file)
    con.execute("CREATE TABLE orders (order_id INTEGER PRIMARY KEY, discount_percent INTEGER, shipping_fee REAL, total REAL)")
    con.execute("CREATE TABLE order_items (item_id TEXT PRIMARY KEY, order_id INTEGER REFERENCES orders, quantity INTEGER, unit_price REAL)")
    con.executemany("INSERT INTO orders VALUES (?,?,?,?)", [tuple(r.values()) for r in data["orders"]])
    con.executemany("INSERT INTO order_items VALUES (?,?,?,?)", [tuple(r.values()) for r in data["order_items"]])
    con.commit()
    con.close()
    [r] = profile(file).data["totals"]
    assert "discount_percent / 100" in r["id"] and r["mismatches"] == 3
    assert "/ 100.0" in r["sql"]  # a whole number divided by a whole number would be cut off
    assert rows_of(file, r["sql"]) == [88, 17, 40]


def totals_shop() -> dict:
    """A total of several columns, a count and an average that a parent row keeps, each with a few wrong ones, for test_sql_rows.py."""
    data, posts = shop(percent_off), blog()
    for x in data["orders"]:
        x["total"] = float(x["total"])
    for x in [x for x in posts["posts"] if x["avg_rating"]][4:6]:
        x["avg_rating"] = 1.0 if x["avg_rating"] > 3 else 5.0
    return {**data, **posts}


WRONG_TOTALS = {"orders.total = sum(order_items.quantity x unit_price) x (1 - discount_percent / 100) + shipping_fee": 3,
                "posts.comment_count = count(comments)": 3, "posts.avg_rating = average(comments.rating)": 2}


def check_totals(p, run) -> None:
    found = {r["id"].lower(): r for r in p.data["totals"]}
    assert {k: r["mismatches"] for k, r in found.items()} == WRONG_TOTALS
    for k, r in found.items():
        listed = [str(x[0]).removesuffix(".0") for x in run(r["sql"].rstrip(";"))]
        assert sorted(listed) == sorted(str(w["key"]) for w in r["worst"]), (k, r["sql"])


def test_a_subtotal_in_the_row_is_enough(folder):
    """subtotal = the lines, total = subtotal + tax + shipping: the second is a rule inside the row, and said there."""
    def make(rng, i, lines):
        s, shipping, tax = round(priced(rng, lines), 2), rng.choice([0, 4.99, 9.99]), money(rng, 1, 9)
        return {"subtotal": s, "shipping": shipping, "tax": tax, "total": s + shipping + tax}

    d = profile(write_rows(folder, **shop(make))).data
    assert [(r["id"], r["mismatches"]) for r in d["totals"]] == [("orders.subtotal = sum(order_items.quantity x unit_price)", 0)]
    [rule] = [r for r in d["rules"] if r["columns"][0] == "total" and r["kind"] == "derived"]
    assert rule["exceptions"] == 3


@pytest.mark.parametrize("make", [
    lambda rng, i, lines: {"total": priced(rng, lines) * 0 + money(rng, 10, 400)},  # has nothing to do with the lines
    lambda rng, i, lines: {"shipping": 4.99, "total": priced(rng, lines) + (rng.uniform(1, 9) if i % 4 == 0 else 0)},  # agrees in 75% only
])
def test_a_total_that_does_not_clearly_agree_is_silent(folder, make):
    d = profile(write_rows(folder, **shop(make, wrong={}))).data
    assert d["totals"] == []


def test_one_line_each_proves_nothing(folder):
    """With one line per order there is no sum: the total is a copy of the price of that line."""
    def make(rng, i, lines):
        del lines[1:]
        return {"total": priced(rng, lines)}

    assert profile(write_rows(folder, **shop(make))).data["totals"] == []


def test_a_pair_that_the_user_named_gets_a_tip(folder):
    write_rows(folder, **shop(shipping_and_tax))
    r = profile(folder, totals=["orders.total=order_items.unit_price"]).data["totals"][0]
    assert r["id"] == "orders.total = sum(order_items.unit_price)" and r["mismatches"] > 100
    tip = r["explanations"][0]
    assert tip["pattern"] == "columns" and tip["suggestion"] == '--total "orders.total = sum(order_items.quantity x unit_price) + shipping + tax"'
    assert tip["message"].startswith(f"{r['mismatches'] - 3:,} of {r['mismatches']:,} gaps go away with orders.total = sum(")


# ------------------------------------------------------------------ counts and averages

def blog(posts=100, seed=3, drift=(7, 30, 55), names=("comment_count", "avg_rating"), digits=1):
    rng, head, comments = random.Random(seed), [], []
    for i in range(1, posts + 1):
        mine = [{"comment_id": f"c{i}-{j}", "post_id": i, "rating": rng.randint(1, 5)} for j in range(rng.choice([0, 1, 2, 3, 5, 8]))]
        comments += mine
        rating = round(sum(x["rating"] for x in mine) / len(mine), digits) if mine else None
        head.append({"post_id": i, "title": f"Post {i}", names[0]: len(mine) + (2 if i in drift else 0), names[1]: rating})
    return {"posts": head, "comments": comments}


@pytest.mark.parametrize("name", ["comment_count", "comments_count", "num_comments", "number_of_comments", "total_comments", "CommentCount"])
def test_a_count_that_is_kept_in_the_parent_row(folder, name):
    d = profile(write_rows(folder, **blog(names=(name, "avg_rating")))).data
    r = next(r for r in d["totals"] if r["how"] == "count")
    assert r["id"] == f"posts.{name} = count(comments)" and r["child"]["column"] is None and r["child"]["columns"] == []
    assert sorted(int(w["key"]) for w in r["worst"]) == [7, 30, 55] and r["mismatches"] == 3
    assert "typical gap 2" in r["summary"] and all("fixed fee" not in x["message"] for x in r["explanations"])
    assert sorted(int(x) for x in run_in_duckdb(folder, r["sql"])) == [7, 30, 55]


@pytest.mark.parametrize("name, digits", [("avg_rating", 1), ("average_rating", 2), ("rating", 1), ("AvgRating", 0)])
def test_an_average_that_is_kept_in_the_parent_row(folder, name, digits):
    data = blog(names=("comment_count", name), digits=digits)
    posts = [p for p in data["posts"] if p[name] is not None]
    posts[4][name], posts[20][name] = 1.0 if posts[4][name] > 3 else 5.0, 1.0 if posts[20][name] > 3 else 5.0
    d = profile(write_rows(folder, **data)).data
    r = next(r for r in d["totals"] if r["how"] == "average")
    assert r["id"] == f"posts.{name} = average(comments.rating)"
    assert r["mismatches"] == 2 and sorted(int(w["key"]) for w in r["worst"]) == sorted([posts[4]["post_id"], posts[20]["post_id"]])
    assert r["tolerance"]["absolute"] == {0: 0.5, 1: 0.05, 2: 0.01}[digits]
    assert sorted(int(x) for x in run_in_duckdb(folder, r["sql"])) == sorted(int(w["key"]) for w in r["worst"])


@pytest.mark.parametrize("how", ["option", "file", "saved"])
def test_counts_and_averages_that_the_user_names(folder, tmp_path, how):
    from test_rows_out import with_files  # which uses the tables of this file

    named = ["posts.comment_count = count(comments)", "posts.avg_rating = average(comments.rating)"]
    write_rows(folder, **blog())
    if how == "option":
        given = {"totals": named}
    elif how == "file":
        given = {"config": saved(tmp_path, "totals:\n" + "".join(f"  - {x}\n" for x in named))}
    else:  # what --save-checks wrote, when all of them were right
        profile(write_rows(tmp_path / "before", **blog(drift=())), save_checks=tmp_path / "links.yml")
        assert all(x in (tmp_path / "links.yml").read_text("utf-8") for x in named)
        given = {"config": tmp_path / "links.yml"}
    p = with_files(tmp_path / "rows", folder, auto_totals=False, **given)
    assert {t["id"]: t["mismatches"] for t in p.data["totals"]} == dict(zip(named, (3, 0)))
    assert [f["rows"] for f in p.data["findings"] if f["kind"] == "totals"] == [3]


def test_a_count_that_means_something_else_is_silent(folder):
    data = blog()
    rng = random.Random(5)
    for p in data["posts"]:
        p["comment_count"], p["avg_rating"] = rng.randint(0, 40), round(rng.uniform(1, 5), 1)
    assert profile(write_rows(folder, **data)).data["totals"] == []


def test_points_and_other_things_that_add_up(folder):
    """No money word is needed when the two names say the same thing."""
    rng = random.Random(8)
    teams = [{"team_id": i, "total_points": 0} for i in range(1, 41)]
    results = [{"result_id": f"r{n}", "team_id": n % 40 + 1, "points": rng.randint(0, 25)} for n in range(400)]
    for x in results:
        teams[x["team_id"] - 1]["total_points"] += x["points"]
    teams[11]["total_points"] += 1
    [r] = profile(write_rows(folder, teams=teams, results=results)).data["totals"]
    assert r["id"] == "teams.total_points = sum(results.points)" and [w["key"] for w in r["worst"]] in (["12"], [12])


# ------------------------------------------------------------------ reasons that need the child rows

def test_lines_that_were_loaded_twice(folder):
    def make(rng, i, lines):
        for line in lines:
            del line["item_id"]
            line |= {"sku": f"SKU-{rng.randint(1000, 9999)}", "line_total": money(rng)}
        return {"total": sum(x["line_total"] for x in lines)}

    data = shop(make, wrong={3: 5.0})
    twice = [x for x in data["order_items"] if x["order_id"] in range(50, 60)]
    data["order_items"] += [dict(x) for x in twice]
    [r] = profile(write_rows(folder, **data)).data["totals"]
    assert r["mismatches"] == 11
    [x] = r["explanations"]
    assert x["pattern"] == "copies" and x["rows"] == 10
    assert x["message"] == ("10 of 11 gaps go away when order_items rows that are exact copies of each other are counted once: they were probably "
                            "loaded or entered twice")


def test_everything_loaded_twice_is_no_discount(folder):
    def make(rng, i, lines):
        for line in lines:
            del line["item_id"]
            line |= {"sku": f"SKU-{rng.randint(1000, 9999)}", "line_total": money(rng)}
        return {"total": sum(x["line_total"] for x in lines)}

    data = shop(make, wrong={})
    data["order_items"] *= 2
    [r] = profile(write_rows(folder, **data)).data["totals"]
    assert r["mismatches"] == 120 and [x["pattern"] for x in r["explanations"]] == ["copies"]


@pytest.mark.parametrize("empty_status", [False, True])
def test_lines_that_do_not_count(folder, empty_status):
    """Returned lines stay in the table, and the total leaves them out."""
    def make(rng, i, lines):
        for j, line in enumerate(lines):
            line |= {"line_status": "returned" if i % 10 == 0 and j == 0 else None if empty_status and i % 7 == 0 else "ok", "line_total": money(rng)}
        return {"total": sum(x["line_total"] for x in lines if x["line_status"] != "returned")}

    write_rows(folder, **shop(make, wrong={5: 3.0}))
    [r] = profile(folder).data["totals"]
    assert r["mismatches"] == 13
    [x] = r["explanations"]
    assert x["pattern"] == "left_out" and x["rows"] == 12
    assert x["message"] == "12 of 13 gaps go away without the order_items rows with line_status = 'returned': they probably do not count"
    says = "IS DISTINCT FROM" if empty_status else "<>"
    assert x["suggestion"] == f"--where \"order_items: line_status {says} 'returned'\""
    [r] = profile(folder, where={"order_items": f"line_status {says} 'returned'"}).data["totals"]
    assert [w["key"] for w in r["worst"]] in (["5"], [5]) and r["mismatches"] == 1
    assert [int(x) for x in run_in_duckdb(folder, r["sql"])] == [5]
    r = profile(folder, include_values=False).data["totals"][0]
    assert r["explanations"][0]["suggestion"] is None and "returned" not in r["explanations"][0]["message"]


# ------------------------------------------------------------------ what the user writes

@pytest.mark.parametrize("text, expected", [
    ("orders.total=order_items.line_total", "orders.total = sum(order_items.line_total)"),
    ("sum(order_items.line_total) = orders.total", "orders.total = sum(order_items.line_total)"),
    ("orders.total = SUM(order_items.quantity * order_items.unit_price)", "orders.total = sum(order_items.quantity x order_items.unit_price)"),
    ("orders.total = sum(order_items.quantity x unit_price x (1 - discount)) + shipping - voucher",
     "orders.total = sum(order_items.quantity x unit_price x (1 - discount)) + shipping - voucher"),
    ("orders.total = sum(order_items.quantity*unit_price*(1 - discount/100))*(1+tax_rate)", "orders.total = sum(order_items.quantity x unit_price x (1 - discount / 100)) x (1 + tax_rate)"),
    ("orders.total = sum(order_items.line_total)+shipping", "orders.total = sum(order_items.line_total) + shipping"),
    ("posts.comment_count = count(comments)", "posts.comment_count = count(comments)"),
    ("posts.comment_count = COUNT(comments.*)", "posts.comment_count = count(comments)"),
    ("products.rating = avg(reviews.stars)", "products.rating = average(reviews.stars)"),
])
def test_what_can_be_written(text, expected):
    assert parse_total_spec(text).id == expected


def test_names_in_any_case_and_with_signs_in_them(folder):
    data = shop(plain)
    for x in data["order_items"]:
        x["Price - EUR"] = x.pop("unit_price")
        x["Amount - EUR"] = round(x["quantity"] * x["Price - EUR"], 2)
    write_rows(folder, **data)
    [r] = profile(folder, totals=["ORDERS.Total = sum(Order_Items.amount - eur)"], auto_totals=False).data["totals"]
    assert r["id"] == "orders.total = sum(order_items.Amount - EUR)" and r["mismatches"] == 3
    with pytest.raises(InputError, match="--total: table order_items has no column 'price'. Columns: item_id, order_id, quantity"):
        profile(folder, totals=["orders.total = sum(order_items.quantity x price)"])


@pytest.mark.parametrize("theirs, found", [("stars", True), ("score", True), ("critic_rating", False), ("age", False)])
def test_an_average_under_another_word(folder, theirs, found):
    """A rating is given in stars, or as a score. What the critics gave is something else."""
    data = blog()
    for x in data["comments"]:
        x[theirs] = x.pop("rating")
    posts = [p for p in data["posts"] if p["avg_rating"] is not None]
    posts[4]["avg_rating"] = 1.0 if posts[4]["avg_rating"] > 3 else 5.0
    d = profile(write_rows(folder, **data)).data
    assert [(r["id"], r["mismatches"]) for r in d["totals"] if r["how"] == "average"] == [(f"posts.avg_rating = average(comments.{theirs})", 1)] * found


def test_one_amount_in_all_rows_of_both_tables_is_no_total(folder):
    """Orders and invoices both have a column amount with 1 in every row. That most orders have one invoice does not make it a total."""
    write_csv(folder, "orders", ["order_id", "amount"], [(i, 1) for i in range(1, 201)])
    write_csv(folder, "invoices", ["invoice_id", "order_id", "amount"], [(i, i, 1) for i in range(1, 181)])
    assert profile(folder, config=False).data["totals"] == []
    # one amount for all orders, from lines that differ: a total
    write_csv(folder, "invoices", ["invoice_id", "order_id", "amount"],
              [(2 * i + k, i, round([.1 + i % 9 / 10, .9 - i % 9 / 10][k], 1)) for i in range(1, 196) for k in (0, 1)])
    (total,) = profile(folder, config=False).data["totals"]
    assert total["id"] == "orders.amount = sum(invoices.amount)" and total["mismatches"] == 5
