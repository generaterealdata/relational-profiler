relational-profiler demo dataset
================================

A small online shop: customers, orders, order_items, products, payments, employees, warehouses.
Made by this project's own script (scripts/make_demo_data.py in the repository), Apache-2.0 like the rest of
the package. The names and e-mail addresses are made up (e-mails use example.com).

Problems planted on purpose, so the report has something to find:

1. Orphan rows
   - orders.customer_id: 3 orders point at customers 61 and 62, which do not exist.
   - order_items.order_id: 5 items belong to orders 201, 202 and 203, which do not exist.
   - order_items.sku: 2 items do not match a product: one SKU has a trailing space ("000136 "), one has lost
     its leading zeros ("433" for "000433"). The report says these would match after clean-up.
   - employees.manager_id: employee 12 reports to employee 99, who has left (a self-reference with an orphan).

2. Totals that are off (orders.total against the sum of order_items.line_total)
   - order 18: shipping (4.99) added to the total;
   - order 58: a 10% discount;
   - order 133: a typing error (+90);
   - cancelled orders show a total of 0 while their items remain. Run with
     --where "orders: status <> 'cancelled'" to leave them out (the demo command does).

3. Columns with leading zeros: products.sku ("000137") and customers.zip ("02139") stay text.

4. Small numbers that match by chance: order_items.quantity (1..4) fits inside warehouses.warehouse_id (1..4),
   employees.employee_id and customers.customer_id, but it is not a link. The report lists it under "Not taken
   as links" with every key it fits into. orders.sales_rep_id is a real link to employees, but its name does not
   say so, so it is held back too: a known limit of finding links from the data alone. The links file beside
   the data, relational-profiler.yml, fixes it with one line (orders.sales_rep_id -> employees).

5. The links file also leaves cancelled orders out of the totals check. Run with --no-config to see the report
   without it: sales_rep_id is not taken as a link (employees.employee_id is listed first among the keys it fits),
   and the totals advice says the gaps sit in status = 'cancelled' and suggests the --where that leaves them out.

6. Dates out of order: order 77 is dated 2025-04-20, 5 days before its customer (42) signed up, and the payment
   for order 120 is dated 2 days before the order.

7. A rule with an exception: zip 98101 is Seattle for every customer but one, customer 33, whose city reads
   Tacoma. The report's "Rules in the data" section shows the rule (each zip has one city) and the row that
   breaks it.

8. A customer entered twice: customer 58 ("Sam Ellsi") is customer 14 ("Sam Ellis") again, with two letters
   swapped in the name and the same e-mail address. The report's "Possible duplicates" section shows the pair with
   the values that match. With --mask-pii it shows only their keys.

9. Values that look wrong: customer 47 signed up on 1900-01-01, which stands for "not known"; product 000284 is in
   the category "paint" while the others say "Paint"; and the name of product 001099 has a broken letter, because it
   was saved in one encoding and read in another. The report's "Values and rows that look wrong" section shows them.

descriptions.yml holds what someone wrote about the tables, for the documentation. The demo command copies it beside the pages
it writes, so you can change the copy and run the demo again.
