"""Which table a column refers to when its name leaves a doubt: whole small databases, and the links that must and must not be made."""

import random

import pytest

from relational_profiler import explore, profile

from conftest import write_csv

R = random.Random(5)


def one_to(n, start=1):
    return list(range(start, start + n))


def some(keys, n, empty=0.0):
    return [None if R.random() < empty else R.choice(keys) for _ in range(n)]


def texts(n):
    return [f"text {R.randint(1, 10**6)}" for _ in range(n)]


def links(folder, tables, status="inferred"):
    """{link: score} of the links that were made, and what the report says."""
    for name, columns in tables.items():
        write_csv(folder, name, list(columns), [["" if v is None else str(v) for v in row] for row in zip(*columns.values())])
    p = profile(folder, config=False, progress=False)
    return {x["id"]: x["score"] for x in p.data["links"] if x["status"] == status}, p


def warnings(p):
    return [f["message"] for f in p.data["findings"] if f["severity"] != "note"]


@pytest.mark.parametrize("parent, key, child, column", [
    ("customers", "customerid", "orders", "customerid"), ("kunden", "kundennummer", "bestellungen", "kundennummer"), ("clientes", "codigo", "pedidos", "cod_cliente"),
    ("klienci", "id", "zamowienia", "id_klienta"), ("клиенты", "код", "заказы", "код_клиента"), ("顧客", "ID", "注文", "顧客ID")])
def test_names_in_one_word_and_in_other_languages(folder, parent, key, child, column):
    made, p = links(folder, {parent: {key: one_to(60), "about": texts(60)}, child: {"id": one_to(300), column: some(one_to(60), 300), "total": some(one_to(900), 300)}})
    assert list(made) == [f"{child}.{column} -> {parent}.{key}"] and warnings(p) == []


def test_a_database_with_names_in_one_word(folder):
    """PostgreSQL makes orderdate of OrderDate. Every check reads it like order_date; whole numbers stay numbers, so conditions can use them."""
    price, count = [R.randint(200, 9000) / 100 for _ in range(600)], some(one_to(9), 600)
    lines = {"orderid": [i // 3 + 1 for i in range(600)], "lineno": [i % 3 + 1 for i in range(600)], "unitprice": price, "quantity": count,
             "linetotal": [round(p * n, 2) for p, n in zip(price, count)]}
    totals = [round(sum(lines["linetotal"][3 * i:3 * i + 3]), 2) for i in range(200)]
    days = [f"2024-0{R.randint(1, 9)}-{R.randint(10, 20)}" for _ in range(200)]
    totals[6], sent = totals[6] + 5, [d[:-2] + str(int(d[-2:]) + R.randint(0, 6)) for d in days]
    sent[8], lines["linetotal"][30] = "2023-12-30", lines["linetotal"][30] + 1
    tables = {"customers": {"customerid": one_to(60), "companyname": texts(60), "customersince": ["2023-01-01"] * 60}, "orderlines": lines,
              "orders": {"orderid": one_to(200), "customerid": some(one_to(60), 200), "orderdate": days, "shippeddate": sent, "ordertotal": totals}}
    made, p = links(folder, tables)
    assert set(made) == {"orders.customerid -> customers.customerid", "orderlines.orderid -> orders.orderid"}
    assert [(t["parent"]["column"], t["mismatches"]) for t in p.data["totals"]] == [("ordertotal", 2)]
    assert [(d["later"]["column"], d["violations"]) for d in p.data["date_checks"] if d["kind"] == "same_table"] == [("shippeddate", 1)]
    assert [r["exceptions"] for r in p.data["rules"] if r["kind"] == "derived" and r["table"] == "orderlines"] == [1]
    assert next(c for t in p.data["tables"] if t["name"] == "orders" for c in t["columns"] if c["name"] == "orderid")["type"] == "integer"
    assert profile(folder, config=False, where="orders: orderid > 7").data["totals"][0]["mismatches"] == 1


@pytest.mark.parametrize("key", ["customerid", "customer_id"])
@pytest.mark.parametrize("empty", ["", "N/A"])
def test_keys_that_pandas_wrote_with_a_point(folder, key, empty):
    """A column of whole numbers with gaps comes out of pandas as 42.0."""
    write_csv(folder, "customers", [key, "town"], [(i, "Bern") for i in range(1, 61)])
    write_csv(folder, "orders", ["orderid", key, "total"], [(i, f"{i % 60 + 1}.0" if i % 9 else empty, i * 1.5) for i in range(1, 201)])
    p = profile(folder, config=False)
    assert [x["id"] for x in p.accepted_links] == [f"orders.{key} -> customers.{key}"]
    column = next(c for t in p.data["tables"] if t["name"] == "orders" for c in t["columns"] if c["name"] == key)
    assert column["kind"] == "integer" and column["nulls"] == 22 and "178 whole numbers are written like 42.0; the .0 was left out" in column["warnings"]


def test_names_that_all_begin_alike(folder):
    """c_ says that a column is one of customer, and nothing else."""
    made, _ = links(folder, {"customer": {"c_custkey": one_to(60), "c_name": texts(60), "c_city": some(["Bern", "Graz"], 60)}, "part": {"p_partkey": one_to(80), "p_name": texts(80), "p_size": some(one_to(50), 80)},
                             "orders": {"o_orderkey": one_to(300), "o_custkey": some(one_to(60), 300), "o_partkey": some(one_to(80), 300), "o_total": some(one_to(900), 300)}})
    assert set(made) == {"orders.o_custkey -> customer.c_custkey", "orders.o_partkey -> part.p_partkey"}


def test_a_link_table_that_has_a_key_of_its_own(folder):
    """Every table's key is called id, as in most web applications: role_id is no key of user_roles, although it is called after its last word."""
    made, _ = links(folder, {"users": {"id": one_to(90), "nick": texts(90)}, "roles": {"id": one_to(12), "title": texts(12)},
                             "user_roles": {"id": one_to(200), "user_id": some(one_to(90), 200), "role_id": some(one_to(12), 200)}})
    assert set(made) == {"user_roles.user_id -> users.id", "user_roles.role_id -> roles.id"}


def test_the_table_that_is_called_so_is_the_parent(folder):
    """order_items has every number of the column, and items lacks a few: these rows are broken links, and no sign that order_items is meant."""
    made, p = links(folder, {"items": {"id": one_to(120), "label": texts(120)}, "orders": {"id": one_to(300), "day": some(["2024-01-05", "2024-02-06"], 300)},
                             "order_items": {"id": one_to(700), "order_id": some(one_to(300), 700), "item_id": some(one_to(120), 700)},
                             "stock": {"id": one_to(200), "item_id": some(one_to(120), 197) + [300, 301, 302]}})
    assert "stock.item_id -> items.id" in made and "order_items.item_id -> items.id" in made
    assert [m for m in warnings(p) if "stock" in m and "3 rows" in m]


def test_a_short_form_that_fits_two_tables(folder):
    tables = {"invoices": {"id": one_to(90), "day": some(["2024-01-05", "2024-02-06"], 90)}, "inventory": {"id": one_to(80), "place": texts(80)},
              "payments": {"id": one_to(200), "inv_id": some(one_to(70), 200)}}
    made, p = links(folder, tables)
    assert made == {}
    assert {x["id"] for x in p.data["links"] if x["status"] == "possible" and "can mean" in x["note"]} == {"payments.inv_id -> invoices.id", "payments.inv_id -> inventory.id"}


def test_running_numbers_are_no_links(folder):
    made, p = links(folder, {"visits": {"sr_no": one_to(80), "town": texts(80)}, "complaints": {"sr_no": one_to(200), "about": texts(200)}, "tests": {"sr_no": one_to(80), "result": texts(80)}})
    assert made == {} and not [x for x in p.data["links"] if x["status"] == "possible"] and warnings(p) == []


def test_a_table_and_the_data_about_it(folder):
    made, _ = links(folder, {"race": {"race_id": one_to(60), "town": texts(60)}, "race_data": {"race_id": some(one_to(60), 400), "lap": some(one_to(50), 400), "seconds": some(one_to(90), 400)}})
    assert list(made) == ["race_data.race_id -> race.race_id"]


def test_a_column_that_is_called_like_its_own_table(folder):
    """Every row of it has the number of its key: it does not point at itself."""
    made, p = links(folder, {"time": {"time_sk": one_to(300, 0), "time": one_to(300, 0), "hour": [i // 60 for i in range(300)]}, "visits": {"id": one_to(500), "time_sk": some(one_to(300, 0), 500)}})
    assert list(made) == ["visits.time_sk -> time.time_sk"] and warnings(p) == []


# ---------------------------------------------------------------- columns that say who

def test_who_did_it(folder):
    who = one_to(50)
    made, _ = links(folder, {"users": {"id": who, "nick": texts(50)}, "posts": {"id": one_to(300), "author_id": some(who, 300), "created_by": some([1, 2, 5], 300), "about": texts(300)},
                             "comments": {"id": one_to(800), "post_id": some(one_to(300), 800), "sender": some(who, 800), "last_edited_by": some(who, 800, .5)}})
    assert set(made) == {"posts.author_id -> users.id", "posts.created_by -> users.id", "comments.post_id -> posts.id", "comments.sender -> users.id", "comments.last_edited_by -> users.id"}


@pytest.mark.parametrize("people", ["employees", "staff"])
def test_the_manager_of_a_department_is_no_department(folder, people):
    """There are more departments than employees, so every number of a manager is one of a department as well."""
    made, p = links(folder, {"departments": {"id": one_to(60), "title": texts(60), "manager_id": some(one_to(45), 60)}, people: {"id": one_to(45), "department_id": some(one_to(60), 45)}})
    assert set(made) == {f"departments.manager_id -> {people}.id", f"{people}.department_id -> departments.id"}
    assert not [m for m in warnings(p) if "circle" in m or "itself" in m or "themselves" in m]


def test_a_manager_without_a_table_of_people(folder):
    made, p = links(folder, {"teams": {"id": one_to(60), "title": texts(60), "manager_id": some(one_to(40), 60)}, "matches": {"id": one_to(90), "team_id": some(one_to(60), 90)}})
    assert list(made) == ["matches.team_id -> teams.id"] and warnings(p) == []


def test_a_manager_among_people(folder):
    boss = [None if i < 6 else R.randint(1, 5) if i < 30 else R.randint(6, 29) for i in one_to(80)]
    made, _ = links(folder, {"agents": {"agent_id": one_to(80), "last_name": some(["Berg", "Klein", "Novak", "Rossi", "Silva", "Meyer"], 80), "supervisor_id": boss}})
    assert list(made) == ["agents.supervisor_id -> agents.agent_id"]


def test_who_can_be_a_row_of_two_tables(folder):
    """The owner of a car can be a customer or a user, and what a user or an employee has created looks the same: both are only possible."""
    n = one_to(50)
    made, p = links(folder, {"customers": {"id": n, "town": texts(50)}, "users": {"id": one_to(60), "nick": texts(60)}, "employees": {"id": n, "grade": texts(50)},
                             "cars": {"id": one_to(80), "owner_id": some(n, 80), "created_by": some(n, 80)}})
    assert made == {}
    assert {"cars.owner_id -> users.id", "cars.created_by -> users.id", "cars.created_by -> employees.id"} <= {x["id"] for x in p.data["links"] if x["status"] == "possible"}


def test_people_who_are_not_all_known(folder):
    made, p = links(folder, {"users": {"id": one_to(30), "nick": texts(30)}, "files": {"id": one_to(300), "created_by": one_to(45) * 6 + some(one_to(45), 30)}})
    assert made == {} and [x["note"] for x in p.data["links"] if x["id"] == "files.created_by -> users.id" and x["status"] == "possible"]


def test_a_table_that_is_called_so_comes_before_people(folder):
    made, p = links(folder, {"authors": {"id": one_to(40), "about": texts(40)}, "users": {"id": one_to(90), "nick": texts(90)},
                             "books": {"id": one_to(200), "author_id": one_to(40) * 4 + some(one_to(40), 20) + one_to(20, 61)}})
    assert "books.author_id -> users.id" not in made


# ---------------------------------------------------------------- tables that are not part of the data

def possible(p, link):
    """What is said about a link that is only possible."""
    return next((x["note"] for x in p.data["links"] if x["id"] == link and x["status"] == "possible"), None)


def who_has_one(share, name="customer_id"):
    """A table with one row for some of 200 customers, a table with rows about all of them, and no table of the customers."""
    some_of_them = R.sample(one_to(200), round(200 * share))
    return {"customer_addresses": {"id": one_to(len(some_of_them)), name: some_of_them, "town": texts(len(some_of_them))},
            "orders": {"id": one_to(900, 1000), name: one_to(200) * 4 + some(one_to(200), 100), "total": some(one_to(900), 900)}}


@pytest.mark.parametrize("share", [0.6, 0.85])
def test_a_table_with_a_row_for_some_is_no_list_of_all(folder, share):
    """The customers without an address are no broken links."""
    made, p = links(folder, who_has_one(share))
    assert made == {} and warnings(p) == []
    note = possible(p, "orders.customer_id -> customer_addresses.customer_id")
    assert note.startswith("the key of customer_addresses is id, and not customer_id: both columns may refer to a table that is not here; if this is a link, accept it")


def test_a_table_with_a_row_for_nearly_all(folder):
    made, p = links(folder, who_has_one(0.95))
    assert list(made) == ["orders.customer_id -> customer_addresses.customer_id"] and len(warnings(p)) == 1


def test_a_second_key_of_the_table_itself(folder):
    """sku speaks of nothing that has a table of its own, so the ones that are missing are broken links."""
    code = [f"AB-{i:04}" for i in R.sample(range(9999), 200)]
    made, p = links(folder, {"products": {"id": one_to(150), "sku": code[:150], "title": texts(150)}, "stock": {"id": one_to(400, 300), "sku": code * 2, "pieces": some(one_to(90), 400)}})
    assert list(made) == ["stock.sku -> products.sku"] and len(warnings(p)) == 1


def test_values_that_are_found_under_another_name(folder):
    """Races and tracks are both called after countries, and there is no table of the countries: a country without a race is no broken link."""
    land = [f"land-{'abcdefghij'[i % 10]}{i}" for i in range(60)]
    made, p = links(folder, {"races": {"id": land[:52], "laps": some(one_to(90), 52)}, "tracks": {"id": one_to(120), "country_id": land * 2, "metres": some(one_to(9000), 120)}})
    assert made == {} and warnings(p) == []
    assert possible(p, "tracks.country_id -> races.id").startswith("'country_id' is not called after races, so it may refer to a table that is not here")


def test_a_score_that_is_nearly_enough(folder):
    land = [f"land-{'abcdefghij'[i % 10]}{i}" for i in range(60)]
    made, p = links(folder, {"races": {"id": land[:50], "laps": some(one_to(90), 50)}, "tracks": {"id": one_to(120), "country_id": land * 2, "metres": some(one_to(9000), 120)}})
    assert made == {} and possible(p, "tracks.country_id -> races.id").startswith("the score 0.597 is under 0.60")


def test_the_links_file_decides_when_a_table_is_missing(folder):
    tables = who_has_one(0.6) | {"tickets": {"id": one_to(100), "parent_issue_id": [None] * 9 + [R.randint(1, i) for i in range(9, 100)]}}
    links(folder, tables)
    (folder / "relational-profiler.yml").write_text(
        "links:\n  accept:\n    - orders.customer_id -> customer_addresses.customer_id\n    - tickets.parent_issue_id -> tickets.id\n", encoding="utf-8")
    p = profile(folder, progress=False)
    assert {x["id"]: x["health"]["orphans"]["rows"] > 0 for x in p.accepted_links} == {
        "orders.customer_id -> customer_addresses.customer_id": True, "tickets.parent_issue_id -> tickets.id": False}


@pytest.mark.parametrize("table, column", [
    ("tickets", "previous_status_id"), ("leads", "lead_source_id"), ("comments", "parent_post_id"), ("accounts", "parent_company_id"), ("returns", "original_order_id"),
    ("stores", "manager_staff_id"), ("branches", "manager_id"), ("wards", "head_nurse_id"), ("projects", "lead_user_id"), ("teams", "leader_id"),
    ("events", "sponsor_id"), ("customers", "manager_id"), ("patients", "referred_by"), ("students", "parent_id")])
@pytest.mark.parametrize("largest", [7, 60, 110, 135])
def test_a_role_that_a_row_of_the_table_does_not_have(folder, table, column, largest):
    """The numbers of statuses, employees and sponsors are numbers of tickets, stores and events as well. As links of a table to itself they would
    give rows that do not exist and rows that go in a circle."""
    made, p = links(folder, {table: {"id": one_to(120), column: some(one_to(largest), 120, 0.2), "about": texts(120)}})
    assert made == {} and warnings(p) == []


@pytest.mark.parametrize("table, key, column", [
    ("customers", "customer_id", "parent_id"), ("customers", "id", "referred_by"), ("emp", "empno", "mgr"), ("crew", "id", "supervisor_id"), ("people", "id", "supervisor_user_id"),
    ("dim_employee", "employee_key", "manager_employee_key"), ("hr_list", "emp_id", "manager_emp_id"), ("mitarbeiter", "id", "manager_id"), ("contacts", "id", "reports_to_id"),
    ("tasks", "id", "next_task_id"), ("documents", "id", "previous_version_id"), ("tree", "id", "parent_node_id"), ("departments", "id", "parent_dept_id"), ("notes", "id", "root_id")])
def test_a_role_that_a_row_of_the_table_has(folder, table, key, column):
    """...and what is broken in it is found."""
    others = [None] * 4 + [i + 1 if column.startswith("next") else R.randint(1, i - 1) for i in range(5, 120)] + [7000]
    made, p = links(folder, {table: {key: one_to(120), column: others, "about": texts(120)}})
    assert list(made) == [f"{table}.{column} -> {table}.{key}"]
    assert [m for m in warnings(p) if "1 row" in m]


def test_codes_prove_what_the_name_leaves_open(folder):
    codes = [f"KX-{i:05}" for i in R.sample(range(99999), 150)]
    made, _ = links(folder, {"stock": {"code": codes, "parent_component_code": [None] * 10 + [codes[R.randrange(i)] for i in range(10, 150)], "pieces": some(one_to(90), 150)}})
    assert list(made) == ["stock.parent_component_code -> stock.code"]


@pytest.mark.parametrize("people", ["employees", "staff"])
def test_a_role_and_the_table_that_it_speaks_of(folder, people):
    """manager_staff_id: with a table of employees or of the staff there is no doubt, and nothing is said about the stores."""
    made, p = links(folder, {"stores": {"id": one_to(90), "manager_staff_id": some(one_to(70), 90), "town": texts(90)}, people: {"id": one_to(70), "store_id": some(one_to(90), 70)}})
    assert set(made) == {f"stores.manager_staff_id -> {people}.id", f"{people}.store_id -> stores.id"}
    assert possible(p, "stores.manager_staff_id -> stores.id") is None


# ---------------------------------------------------------------- numbers that do not match by chance

def far_apart(n):
    return R.sample(range(10**7, 10**8), n)


@pytest.mark.parametrize("written", ["{}", "{:010}"])
def test_numbers_that_are_far_apart(folder, written):
    keys = [written.format(k) for k in far_apart(200)]
    made, p = links(folder, {"customers": {"customer_no": keys, "town": texts(200)}, "orders": {"order_no": one_to(600), "client": some(keys, 600)}})
    assert list(made) == ["orders.client -> customers.customer_no"]
    assert "far apart" in " ".join(next(x for x in p.data["links"] if x["status"] == "inferred")["evidence"])


def test_numbers_that_follow_a_pattern(folder):
    """Every tenth number, prices that end with 99, numbers from 1 up: these match amounts by chance."""
    made, _ = links(folder, {"machines": {"machine_no": [i * 10 for i in one_to(300)], "town": texts(300)}, "plans": {"plan_code": [i * 100 - 1 for i in one_to(200)], "title": texts(200)},
                             "sales": {"id": one_to(500), "weight": [R.randint(1, 300) * 10 for _ in range(500)], "cents": [R.randint(1, 200) * 100 - 1 for _ in range(500)]}})
    assert made == {}


def test_numbers_with_leading_zeros_under_one_name(folder):
    papers = [f"{i:010}" for i in one_to(300, 4969)]
    made, _ = links(folder, {"VBAK": {"VBELN": papers, "AUART": some(["TA", "SO"], 300)}, "VBAP": {"VBELN": sorted(some(papers, 900)), "KWMENG": some(one_to(90), 900)}})
    assert list(made) == ["VBAP.VBELN -> VBAK.VBELN"]


def days(n):
    import datetime

    return [int((datetime.date(2023, 1, 1) + datetime.timedelta(days=i)).strftime("%Y%m%d")) for i in range(n)]


def test_days_written_as_numbers(folder):
    """They are linked to a calendar, whatever the column is called, and to no other table with one row per day."""
    d = days(400)
    sales = {"id": one_to(900), "shipped": some(d, 900), "date_key": some(d, 900)}
    made, _ = links(folder, {"calendar": {"date_key": d, "year": [x // 10000 for x in d], "month": [x // 100 % 100 for x in d]}, "sales": sales})
    assert set(made) == {"sales.shipped -> calendar.date_key", "sales.date_key -> calendar.date_key"}


def test_days_written_as_numbers_in_a_table_that_is_no_calendar(folder):
    d = days(400)
    made, _ = links(folder, {"rates": {"date_key": d, "usd": texts(400)}, "sales": {"id": one_to(900), "shipped": some(d, 900), "date_key": some(d, 900)}})
    assert made == {}


# ---------------------------------------------------------------- what follows from it

def test_no_average_for_a_key_in_one_word(folder):
    _, p = links(folder, {"customers": {"customerid": one_to(60), "points": some(one_to(500), 60)}, "orders": {"id": one_to(200), "customerid": some(one_to(60), 200)}})
    key, points = p.data["tables"][0]["columns"]
    assert (key["mean"], key["histogram"], key["min"], key["max"]) == (None, None, 1, 60) and points["mean"] and points["histogram"]
    shown = {(t["name"], c["name"]): c for t in explore(folder).data["tables"] for c in t["columns"]}
    assert shown["orders", "customerid"]["number"] is None and shown["orders", "customerid"]["chart"] is None and shown["customers", "points"]["number"]


def test_files_with_the_rows_of_tables_in_other_alphabets(folder, tmp_path):
    """One file for each link, also when only the names of the tables tell them apart."""
    tables = {"клиенты": {"id": one_to(40), "город": texts(40)}, "заказы": {"id": one_to(90), "клиент_id": one_to(45) * 2}, "счета": {"id": one_to(94), "клиент_id": one_to(47) * 2}}
    links(folder, tables)
    out = tmp_path / "rows"
    profile(folder, config=False, progress=False, orphans_out=out)
    assert {f.name: len(f.read_text("utf-8-sig").splitlines()) - 1 for f in out.iterdir()} == {"заказы.клиент_id__клиенты.id.csv": 10, "счета.клиент_id__клиенты.id.csv": 14}


def products_by_name(missing=2, names=71):
    """Products with the name of their category, and a table with one row for each of these names: some have none there."""
    there = [f"{a}_{b}" for a in ("garden", "baby", "home", "office", "sport", "pet", "kitchen", "music") for b in ("tools", "care", "decor", "books", "toys", "lights", "bags", "sets", "art")][:names]
    away = ["pc_gamer", "portable_food", "old_things", "spare_parts", "gift_cards", "seasonal_goods", "remnants", "samples", "mixed_lots", "returns_only", "outlet_only"][:missing]
    used = there + away + [R.choice(there + away) for _ in range(900)]
    return {"products": {"product_id": one_to(len(used)), "category_name": used, "weight": some(one_to(500), len(used))},
            "translations": {"category_name": there, "category_in_french": [f"fr {x}" for x in there]}}, away


BY_NAME = "products.category_name -> translations.category_name"


def test_a_lookup_by_name_is_possible_and_says_what_is_missing(folder):
    tables, away = products_by_name()
    found, p = links(folder, tables, "possible")
    assert list(found) == [BY_NAME] and links(folder, tables)[0] == {} and warnings(p) == []
    note = possible(p, BY_NAME)
    assert "2 of 73 different values are not there: " in note and all(f"'{x}'" in note for x in away) and "both columns are called 'category_name'" in note


def test_the_missing_names_are_not_quoted_when_values_are_hidden(folder):
    tables, away = products_by_name()
    links(folder, tables)
    p = profile(folder, config=False, include_values=False)
    assert "2 of 73 different values are not there" in possible(p, BY_NAME) and not any(x in str(p.data) for x in away)


def test_names_that_are_mostly_elsewhere_are_no_link(folder):
    assert BY_NAME not in links(folder, products_by_name(missing=11)[0], "possible")[0]
