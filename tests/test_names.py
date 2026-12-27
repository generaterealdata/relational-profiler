"""What the names of tables and columns say about links: in several alphabets and languages, joined, short, and words that only look alike."""

import pytest

from relational_profiler.names import counts_rows, id_like_name, kept_as_text, like_a_key, name_support, names_key, normalize, role_of, split_for, \
    table_stems, whole_names, without_beginning


def support(child, parent):
    return name_support(*child.split("."), *parent.split("."))[0]


@pytest.mark.parametrize("name, plain", [
    ("CustomerID", "customer_id"), ("customer-id", "customer_id"), ("customerID2", "customer_id2"), ("HTTPServerId", "http_server_id"),
    ("CódigoCliente", "codigo_cliente"), ("Straße", "strasse"), ("naïve Größe", "naive_grosse"), ("Łódź_id", "lodz_id"),
    ("КодКлиента", "код_клиента"), ("ID клиента", "id_клиента"), ("Κωδικός Πελάτη", "κωδικος_πελατη"),
    ("顧客ID", "顧客_id"), ("ＩＤ", "id"), ("고객번호", "고객번호"), ("ग्राहक_आईडी", "ग्राहक_आईडी"), ("رقم العميل", "رقم_العميل")])
def test_names_in_every_alphabet_are_written_one_way(name, plain):
    assert normalize(name) == plain
    assert normalize(plain) == plain  # once is enough


@pytest.mark.parametrize("child, parent", [
    # joined to one word, and with the word for a key before it
    ("orders.customerid", "customers.customerid"), ("orders.customerid", "customers.id"), ("orders.custid", "customers.id"), ("emp.deptno", "dept.deptno"),
    ("employees.deptno", "departments.deptno"), ("orders.id_customer", "customers.id"), ("orders.idcustomer", "customers.idcustomer"),
    ("payments.acct_no", "accounts.acct_no"), ("sales.txn_id", "transactions.id"),
    # tables with the usual beginnings and ends of a warehouse
    ("fact_sales.customer_key", "dim_customer.customer_key"), ("sales.customer_id", "customer_master.id"), ("orders.customer_id", "tblCustomers.CustomerID"),
    # other languages
    ("bestellungen.kundennummer", "kunden.kundennummer"), ("bestellungen.kunden_nr", "kunden.nr"), ("pedidos.cod_cliente", "clientes.codigo"),
    ("ordini.codice_prodotto", "prodotti.codice"), ("commandes.numero_de_client", "clients.numero_de_client"), ("zamowienia.id_klienta", "klienci.id"),
    ("zakazky.cislo_klienta", "klienti.cislo"), ("заказы.код_клиента", "клиенты.код"), ("заказы.клиент_id", "клиенты.id"),
    ("παραγγελιες.κωδικος_πελατη", "πελατες.κωδικος"), ("订单.客户编号", "客户.客户编号"), ("注文.顧客ID", "顧客.ID")])
def test_a_column_that_is_called_after_a_table(child, parent):
    assert support(child, parent) >= 0.7


@pytest.mark.parametrize("child, parent", [
    # another word that begins alike or is written nearly the same
    ("offers.car_id", "carriers.id"), ("orders.book_id", "bookings.id"), ("trips.ship_id", "shippers.id"), ("mails.contact_id", "contracts.id"),
    ("cities.county_id", "countries.id"), ("tests.form_id", "formulas.id"), ("flats.house_id", "households.id"), ("log.user_id", "usages.id"),
    # how many there are of something
    ("orders.num_items", "items.id"), ("orders.no_items", "items.id"),
    # a column that is called like its own table
    ("time_dim.t_time", "time_dim.t_time_sk"), ("orders.order_id", "sales_orders.id"), ("race_data.race_data_id", "race.race_id")])
def test_words_that_only_look_alike(child, parent):
    assert support(child, parent) < 0.5


@pytest.mark.parametrize("name, words", [
    ("orderdate", "order_date"), ("UNITPRICE", "unit_price"), ("shippostalcode", "ship_postal_code"), ("createdat", "created_at"), ("lastupdatedby", "last_updated_by"),
    ("membershipid", "membership_id"), ("weekdayname", "weekday_name"), ("reportsto", "reports_to"), ("invoicelines", "invoice_lines"), ("total_orderamount", "total_order_amount")])
def test_names_in_one_word_are_taken_apart(name, words):
    assert normalize(name) == words == normalize(words)


@pytest.mark.parametrize("word", ["update", "estimate", "candidate", "climate", "template", "corporate", "username", "postcode", "barcode", "headline", "workshop", "website",
                                  "weekday", "membership", "company", "percentage", "Wimbledon", "Macedon", "Broccoli", "inventory", "mileage", "landscape", "nickname"])
def test_words_that_only_look_like_two(word):
    assert normalize(word) == word.lower()


def test_a_key_in_one_word_is_a_key_and_stays_a_number():
    assert id_like_name("customerid") and id_like_name("customer_id") and id_like_name("CustomerID")
    assert not kept_as_text("customerid") and kept_as_text("customer_id") and kept_as_text("CustomerID") and kept_as_text("phoneno")


def test_a_link_table_with_a_key_of_its_own():
    """The last word of user_roles is role, but role_id is no name for its key: the values decide (keys.py)."""
    assert support("user_roles.role_id", "roles.id") == 1.0
    assert support("race_data.race_id", "race.race_id") == 1.0
    assert support("order_items.item_id", "items.id") == 1.0


@pytest.mark.parametrize("column, table, says", [
    ("parent_post_id", "comments", ("parent", "post")), ("PreviousStatusId", "tickets", ("previous", "status")), ("manager_id", "stores", ("manager", "")),
    ("reports_to", "staff", ("reports_to", "")), ("referred_by_user_id", "orders", ("referred_by", "user")),
    # these speak of the table itself
    ("parent_order_id", "sales_orders", ("", "")), ("manager_emp_id", "employees", ("", "")), ("parent_dept", "departments", ("", "")),
    # no word for a role, or another word that begins like one
    ("customer_id", "orders", ("", "")), ("header_id", "orders", ("", "")), ("nextcloud_id", "users", ("", ""))])
def test_what_a_word_for_a_role_speaks_of(column, table, says):
    assert role_of(column, table) == says


def test_short_forms_say_less_than_whole_names():
    assert support("orders.customer_id", "customers.id") > support("orders.cust_id", "customers.id") > support("orders.bill_cust_id", "customers.id") >= 0.6
    assert support("orders.bill_cust_id", "customers.colour_code") < 0.5


def test_names_of_a_table():
    assert whole_names("tbl_order_items") == {"order_items", "order_item", "orderitem"}
    assert {"customer", "customer_master"} <= table_stems("customer_master") and "customer" not in whole_names("customer_master")
    assert names_key("customers", "customerid") and names_key("Kunden", "KundenNr") and not names_key("customers", "customer_name")
    assert split_for("kundennummer", "kunden") == ("kunden", "nummer") and split_for("paid", "payments") == ("paid", "")


@pytest.mark.parametrize("name, yes", [("sr_no", True), ("Sl. No.", True), ("row_number", True), ("line_no", True), ("serial_no", True), ("index", True), ("lfd_nr", True),
                                      ("order_no", False), ("serial", False), ("line_id_text", False), ("customer_id", False)])
def test_columns_that_count_the_rows(name, yes):
    assert counts_rows(name) is yes


def test_a_beginning_that_all_columns_have_says_nothing():
    assert without_beginning(["c_custkey", "c_name", "c_phone"]) == ["cust_key", "name", "phone"]
    assert without_beginning(["id_a", "id_b", "id_c"]) == ["id_a", "id_b", "id_c"]  # a word for a key
    assert without_beginning(["user_id", "user_name", "user_city"]) == ["user_id", "user_name", "user_city"]  # a word
    assert without_beginning(["a_x", "b_y", "a_z"]) == ["a_x", "b_y", "a_z"]


@pytest.mark.parametrize("name, yes", [("rechnungsnummer", True), ("cislo_faktury", True), ("salesrepid", True), ("paid", False), ("num_seats", False), ("keyboard", False)])
def test_named_like_a_key_without_a_table_to_compare(name, yes):
    assert like_a_key(name) is yes