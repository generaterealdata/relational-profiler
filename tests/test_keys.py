"""FK discovery on small hand-made datasets with known answers, and on traps that must not become links."""

from relational_profiler.columns import profile_columns
from relational_profiler.keys import find_links, find_primary_keys
from relational_profiler.loader import load

from conftest import write_csv, write_sqlite


def discover(path, min_score=0.6):
    db = load(path)
    profile_columns(db)
    keys = find_primary_keys(db)
    links = find_links(db, keys, min_score=min_score)
    return db, keys, links


def by_id(links):
    return {l.id: l for l in links}


def accepted(links):
    return {l.id for l in links if l.accepted}


def test_primary_key_choice(folder):
    write_csv(folder, "customers", ["email", "customer_id", "name"], [
        [f"c{i}@x.org", str(i), f"N{i}"] for i in range(1, 11)
    ])
    _, keys, _ = discover(folder)
    ks = keys["customers"]
    assert ks[0].column == "customer_id" and ks[0].chosen
    assert {k.column for k in ks} == {"email", "customer_id", "name"}


def test_1_to_n_trap(folder):
    """Integer ids 1..N overlap by chance. Only the name-supported link is real."""
    write_csv(folder, "customers", ["id", "name"], [[str(i), f"C{i}"] for i in range(1, 81)])
    write_csv(folder, "orders", ["id", "customer_id", "amount"],
              [[str(i), str((i * 7) % 80 + 1), f"{i}.5"] for i in range(1, 51)])
    write_csv(folder, "warehouses", ["id", "city"], [[str(i), f"City{i}"] for i in range(1, 6)])
    write_csv(folder, "order_items", ["item_id", "order_id", "quantity"],
              [[str(i), str(i % 50 + 1), str(i % 5 + 1)] for i in range(1, 201)])
    _, _, links = discover(folder)
    acc = accepted(links)
    assert acc == {"orders.customer_id -> customers.id", "order_items.order_id -> orders.id"}
    l = by_id(links)
    # quantity 1..5 fits inside warehouses.id 1..5, orders.id 1..50 and customers.id 1..80: the guard rejects
    # it; one row per column is listed, with every key it fits into, the tightest first
    rej = [x for x in links if (x.child_table, x.child_column) == ("order_items", "quantity")]
    assert len(rej) == 1 and rej[0].status == "rejected"
    assert rej[0].score <= 0.30 and rej[0].parts["overlap"] == 1.0
    assert "which often match by chance" in rej[0].guard
    assert rej[0].reason == "whole numbers 1\u20135, names don't match"
    assert [(f["table"], f["column"]) for f in rej[0].fits] == [("warehouses", "id"), ("orders", "id"),
                                                                 ("customers", "id")]
    assert rej[0].parent_table == "warehouses"  # the row is about the tightest fit
    # orders.id also fits inside customers.id, but it is the orders table's own key: not listed as rejected
    assert not [x for x in links if (x.child_table, x.child_column) == ("orders", "id")]
    real = l["orders.customer_id -> customers.id"]
    assert real.score >= 0.9 and real.parts["name"] == 1.0


def test_leading_zeros_kept_and_linked(folder):
    write_csv(folder, "products", ["sku", "name"], [["00042", "Bolt"], ["00043", "Nut"], ["00100", "Gear"]])
    write_csv(folder, "order_items", ["line", "sku", "qty"],
              [["1", "00042", "1"], ["2", "00043", "2"], ["3", "00042", "1"], ["4", "00100", "3"]])
    _, _, links = discover(folder)
    l = by_id(links)["order_items.sku -> products.sku"]
    assert l.status == "inferred" and l.match["containment"] == 1.0


def test_lost_leading_zeros_are_explained(folder):
    """The child file lost its zeros (exported as numbers): no exact match, but the evidence says why."""
    write_csv(folder, "products", ["product_code", "name"], [[f"{i:05d}", f"P{i}"] for i in range(1, 21)])
    write_csv(folder, "sales", ["sale_id", "product_code"], [[str(i), str(i % 20 + 1)] for i in range(1, 41)])
    _, _, links = discover(folder)
    l = by_id(links)["sales.product_code -> products.product_code"]
    assert l.match["containment"] == 0.0
    assert l.match["after_leading_zeros"] == 1.0
    assert any("leading zeros" in e for e in l.evidence)
    assert l.status == "inferred"


def test_mixed_case_and_spaces(folder):
    write_csv(folder, "regions", ["region_code", "name"], [["ab-1", "A"], ["cd-2", "C"], ["ef-3", "E"]])
    write_csv(folder, "stores", ["store_id", "region_code"],
              [["1", "ab-1"], ["2", " ab-1"], ["3", "AB-1"], ["4", "cd-2"], ["5", "ef-3 "], ["6", "ef-3"]])
    _, _, links = discover(folder)
    l = by_id(links)["stores.region_code -> regions.region_code"]
    assert l.status == "inferred"
    assert l.match["containment"] == 0.5  # ab-1, cd-2, ef-3 of 6 distinct raw values
    assert l.match["after_trim_and_case"] == 1.0
    assert any("trimming spaces" in e for e in l.evidence)


def test_empty_tables(folder):
    (folder / "customers.csv").write_text("customer_id,name\n", encoding="utf-8")
    (folder / "orders.csv").write_text("order_id,customer_id\n", encoding="utf-8")
    write_csv(folder, "items", ["item_id", "order_id"], [["1", "5"]])
    db, keys, links = discover(folder)
    assert keys["customers"] == [] and keys["orders"] == []
    assert [l for l in links if l.accepted] == []


def test_declared_fk_to_empty_table(tmp_path):
    path = write_sqlite(tmp_path / "d.sqlite", """
        CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(customer_id));
        INSERT INTO orders VALUES (1, 7), (2, 8);
    """)
    _, _, links = discover(path)
    l = by_id(links)["orders.customer_id -> customers.customer_id"]
    assert l.status == "declared" and l.declared


def test_self_reference(folder):
    write_csv(folder, "employees", ["employee_id", "name", "manager_id"], [
        ["1", "Ann", ""], ["2", "Bob", "1"], ["3", "Cy", "1"], ["4", "Di", "2"], ["5", "Ed", "2"], ["6", "Fay", "6"],
    ])
    _, _, links = discover(folder)
    l = by_id(links)["employees.manager_id -> employees.employee_id"]
    assert l.status == "inferred"


def test_cycle_links_found(folder):
    write_csv(folder, "a", ["a_id", "b_id"], [[str(i), str(i % 4 + 1)] for i in range(1, 5)])
    write_csv(folder, "b", ["b_id", "c_id"], [[str(i), str(i % 4 + 1)] for i in range(1, 5)])
    write_csv(folder, "c", ["c_id", "a_id"], [[str(i), str(i % 4 + 1)] for i in range(1, 5)])
    _, _, links = discover(folder)
    acc = accepted(links)
    assert {"a.b_id -> b.b_id", "b.c_id -> c.c_id", "c.a_id -> a.a_id"} <= acc
    # the unique b_id column in a must not be read as a parent of b.b_id as well
    assert "b.b_id -> a.b_id" not in acc


def test_mutual_one_to_one_keeps_one_direction(folder):
    write_csv(folder, "customers", ["customer_id", "name"], [[str(i), f"N{i}"] for i in range(1, 11)])
    write_csv(folder, "customer_profiles", ["customer_id", "bio"], [[str(i), f"bio{i}"] for i in range(1, 9)])
    _, _, links = discover(folder)
    acc = accepted(links)
    assert "customer_profiles.customer_id -> customers.customer_id" in acc
    assert "customers.customer_id -> customer_profiles.customer_id" not in acc


def test_distinctive_text_without_name_support(folder):
    write_csv(folder, "clients", ["client_ref", "name"], [[f"CUST-{i:04d}", f"N{i}"] for i in range(1, 21)])
    write_csv(folder, "invoices", ["invoice_id", "buyer"], [[str(i), f"CUST-{i % 20 + 1:04d}"] for i in range(1, 31)])
    _, _, links = discover(folder)
    l = by_id(links)["invoices.buyer -> clients.client_ref"]
    assert l.status == "inferred"
    assert l.score <= 0.75
    assert any("values only" in e for e in l.evidence)


def test_shared_person_names_are_not_a_link(folder):
    names = ["Ada Lane", "Ben Ortiz", "Cora Wu", "Dev Rao", "Eli Stone", "Fay Kim", "Gus Hart", "Hana Ito"]
    write_csv(folder, "customers", ["customer_id", "full_name"], [[str(i + 1), n] for i, n in enumerate(names)])
    write_csv(folder, "employees", ["employee_id", "full_name"], [[str(i + 1), n] for i, n in enumerate(names[:5])])
    _, _, links = discover(folder)
    l = by_id(links).get("employees.full_name -> customers.full_name")
    assert l is None or not l.accepted
    if l is not None:
        assert l.score <= 0.5 and "neither column is named like a key" in l.guard


def test_name_match_with_many_orphans_is_possible_not_inferred(folder):
    write_csv(folder, "orders", ["order_id", "x"], [[str(i), "a"] for i in range(1, 11)])
    write_csv(folder, "order_items", ["item_id", "order_id"], [[str(i), str(i + 100)] for i in range(1, 11)])
    _, _, links = discover(folder)
    l = by_id(links)["order_items.order_id -> orders.order_id"]
    assert l.status == "possible"


def test_own_key_does_not_point_at_a_longer_table_name(folder):
    """orders.order_id is no link to order_items.item_id, although "order" looks like "order_item"."""
    write_csv(folder, "orders", ["order_id", "x"], [[str(i), "a"] for i in range(1, 31)])
    write_csv(folder, "order_items", ["item_id", "order_id"], [[str(i), str(i % 30 + 1)] for i in range(1, 61)])
    _, _, links = discover(folder)
    assert accepted(links) == {"order_items.order_id -> orders.order_id"}


def test_unrelated_measures_make_no_links(folder):
    write_csv(folder, "a", ["a_id", "score", "year"], [[str(i), str(i % 10), str(2000 + i % 5)] for i in range(1, 31)])
    write_csv(folder, "b", ["b_id", "level", "rank"], [[str(i), str(i), str(i)] for i in range(1, 11)])
    _, _, links = discover(folder)
    assert accepted(links) == set()
    assert all(l.status != "possible" for l in links)


def test_scores_in_range_and_deterministic(folder):
    write_csv(folder, "customers", ["id", "name"], [[str(i), f"C{i}"] for i in range(1, 21)])
    write_csv(folder, "orders", ["id", "customer_id"], [[str(i), str(i % 20 + 1)] for i in range(1, 31)])
    _, _, l1 = discover(folder)
    _, _, l2 = discover(folder)
    assert [(l.id, l.status, l.score) for l in l1] == [(l.id, l.status, l.score) for l in l2]
    for l in l1:
        assert 0 <= l.score <= 1
        assert all(0 <= v <= 1 for v in l.parts.values())


def test_declared_sqlite_links_merge_with_data(tmp_path):
    path = write_sqlite(tmp_path / "shop.db", """
        CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE orders (order_id INTEGER PRIMARY KEY,
                             customer_id INTEGER REFERENCES customers(customer_id));
        CREATE TABLE notes (note_id INTEGER PRIMARY KEY, order_ref INTEGER REFERENCES orders);
        INSERT INTO customers VALUES (1,'a'),(2,'b'),(3,'c');
        INSERT INTO orders VALUES (10,1),(11,2),(12,3),(13,9);
        INSERT INTO notes VALUES (1,10),(2,11);
    """)
    _, _, links = discover(path)
    l = by_id(links)
    d = l["orders.customer_id -> customers.customer_id"]
    assert d.status == "declared" and d.score is not None and d.match["containment"] == 0.75
    n = l["notes.order_ref -> orders.order_id"]  # parent column resolved from the declared primary key
    assert n.status == "declared"
    assert not any(x.status == "inferred" and x.child_column == "customer_id" and x.child_table == "orders"
                   for x in links)


# ---- cases from public sample databases (Chinook, Northwind, Sakila)

def test_same_phone_numbers_are_not_a_link(folder):
    """Northwind: Shippers.Phone -> Suppliers.Phone was inferred (and reported orphans)."""
    write_csv(folder, "suppliers", ["supplier_id", "phone"], [[str(i), f"(503) 555-{i:04d}"] for i in range(1, 30)])
    write_csv(folder, "shippers", ["shipper_id", "phone"],
              [["1", "(503) 555-0001"], ["2", "(503) 555-9831"], ["3", "(503) 555-3199"]])
    _, _, links = discover(folder)
    assert not [l for l in links if "phone" in l.id and l.status in ("inferred", "possible")]


def test_address_text_is_not_a_link(folder):
    """Chinook: Invoice.BillingAddress -> Customer.Address was inferred ('ends with the parent column name')."""
    addr = [f"{i} Main Street" for i in range(1, 21)]
    write_csv(folder, "customer", ["customer_id", "address"], [[str(i + 1), a] for i, a in enumerate(addr)])
    write_csv(folder, "invoice", ["invoice_id", "customer_id", "billing_address"],
              [[str(i), str(i % 20 + 1), addr[i % 20]] for i in range(1, 41)])
    _, _, links = discover(folder)
    acc = accepted(links)
    assert acc == {"invoice.customer_id -> customer.customer_id"}


def test_own_key_does_not_point_at_a_junction_table(folder):
    """Sakila: category.category_id -> film_category.film_id was inferred with score 1.0."""
    write_csv(folder, "film", ["film_id", "title"], [[str(i), f"F{i}"] for i in range(1, 41)])
    write_csv(folder, "category", ["category_id", "name"], [[str(i), f"C{i}"] for i in range(1, 17)])
    write_csv(folder, "film_category", ["film_id", "category_id"], [[str(i), str(i % 16 + 1)] for i in range(1, 41)])
    _, _, links = discover(folder)
    acc = accepted(links)
    assert "category.category_id -> film_category.film_id" not in acc
    assert {"film_category.film_id -> film.film_id", "film_category.category_id -> category.category_id"} <= acc


def test_parent_column_that_names_another_table_is_not_a_key(folder):
    """Sakila: customer.store_id -> store.address_id was a possible link with score 1.0 (2 stores, so
    store.address_id is unique by chance)."""
    write_csv(folder, "address", ["address_id", "street"], [[str(i), f"S{i}"] for i in range(1, 11)])
    write_csv(folder, "store", ["store_id", "address_id"], [["1", "1"], ["2", "2"]])
    write_csv(folder, "customer", ["customer_id", "store_id", "address_id"],
              [[str(i), str(i % 2 + 1), str(i % 8 + 3)] for i in range(1, 21)])
    _, _, links = discover(folder)
    l = by_id(links)
    assert l["customer.store_id -> store.store_id"].status == "inferred"
    assert "customer.store_id -> store.address_id" not in l
    assert not [x for x in links if x.status == "possible"]


def test_a_count_named_after_a_table_is_not_a_link(folder):
    """Northwind: Products.UnitsOnOrder -> Orders.OrderID was a possible link (role-prefix rule)."""
    write_csv(folder, "orders", ["order_id", "x"], [[str(i), "a"] for i in range(1, 51)])
    write_csv(folder, "products", ["product_id", "units_on_order"], [[str(i), str(i % 9 + 1)] for i in range(1, 31)])
    _, _, links = discover(folder)
    assert not [l for l in links if l.child_column == "units_on_order" and l.status != "rejected"]


def test_empty_table_has_no_broken_declared_key(tmp_path):
    """Sakila film_text / Northwind CustomerDemographics: 'not unique and non-empty (0 empty, 0 repeated)'."""
    path = write_sqlite(tmp_path / "e.sqlite", "CREATE TABLE t (t_id INTEGER PRIMARY KEY, v TEXT);")
    db, keys, _ = discover(path)
    assert keys["t"][0].declared and keys["t"][0].chosen
    assert db.table("t").warnings == []


def test_no_alternatives_listed_for_declared_links(tmp_path):
    """Sakila listed 25 possible links, mostly alternatives for columns with a declared foreign key and the
    reverse of declared links."""
    path = write_sqlite(tmp_path / "d.sqlite", """
        CREATE TABLE country (country_id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE city (city_id INTEGER PRIMARY KEY, country_id INTEGER REFERENCES country(country_id));
        CREATE TABLE capital (country_id INTEGER PRIMARY KEY REFERENCES country(country_id), city TEXT);
        INSERT INTO country VALUES (1, 'a'), (2, 'b'), (3, 'c');
        INSERT INTO city VALUES (1, 1), (2, 2), (3, 3), (4, 1);
        INSERT INTO capital VALUES (1, 'x'), (2, 'y'), (3, 'z');
    """)
    _, _, links = discover(path)
    assert {l.id for l in links if l.status == "declared"} == {"city.country_id -> country.country_id",
                                                               "capital.country_id -> country.country_id"}
    assert not [l for l in links if l.status in ("possible", "inferred")]


def test_codes_link_to_a_table_of_codes(folder):
    """airports.iso_country holds the codes in countries.code, which is not the key column called id."""
    codes = ["NO", "SE", "DK", "FI", "DE", "FR", "ES", "PT", "IT", "PL"]
    write_csv(folder, "countries", ["id", "code", "name"], [[str(i + 100), c, f"Land {c}"] for i, c in enumerate(codes)])
    write_csv(folder, "airports", ["id", "ident", "iso_country"],
              [[str(i), f"A{i:03d}", codes[i % 10] if i != 7 else "XX"] for i in range(1, 121)])
    write_csv(folder, "runways", ["id", "airport_ident"], [[str(i), f"A{i % 120 + 1:03d}"] for i in range(1, 201)])
    from relational_profiler import profile

    p = profile(folder)
    assert {l["id"] for l in p.accepted_links} == {
        "airports.iso_country -> countries.code", "runways.airport_ident -> airports.ident"}
    assert [(o["child_table"], o["values"]) for o in p.orphans] == [("airports", ["XX"])]
