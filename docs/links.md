# Keys and links

## How links are found

For every column that holds whole numbers or short text, the profiler looks for another table's key (a column that
is unique and never empty) that contains its values. Each pair that fits gets a score from 0 to 1:

| Part | Weight | Meaning |
|---|---|---|
| values found | 50% | how many of the column's different values are in the key |
| names alike | 30% | `customer_id` against `customers.id` or `customers.customer_id`, `manager_id` inside `employees`, ... |
| same type | 10% | both hold whole numbers, or both text |
| number of values | 10% | the column has no more different values than the key |

Links with a score of 0.6 or more (`--min-score`) are shown as found; the report lists the evidence for each one.
Weaker ones are listed as "possible", for you to check.

A code column with the same name as another table's key (`flights.carrier` and `airlines.carrier`) is linked too, when its values are
found there, and so is a column with the codes of other rows of its own table (`courses.prerequisite_code`). Numbers with leading zeros
(`0000004969`) are codes as well.

A column that is clearly meant to be the key, such as `orders.order_id`, is taken as the key also when a few rows share a value. The
report lists these rows, and says when links point at them: see [values](values.md#when-it-speaks-up).

Values that only match after trimming spaces, ignoring case or removing leading zeros are reported as such ("2 orphan
rows would match if leading zeros were ignored"), because that is usually how links break.

**A name that stands for something** can be a link, too: `products.category_name` and a table with one row for each `category_name`. When both columns
have the same name, each value is there once in the other table, and at least nine of ten different values are found, the link is listed as possible,
with the values that are not there. Accept it in the [links file](links-file.md), and the rows without a match are reported like those of other links.

## How names are read

`customer_id`, `CustomerID`, `customerid`, `cust_no`, `id_customer` and `billing_customer_id` all name the table `customers`. The same goes for
other languages and alphabets: `kundennummer` and `kunden`, `cod_cliente` and `clientes`, `код_клиента` and `клиенты`. What stands before the
names of tables in a warehouse (`tbl_`, `dim_`, `fact_`) is left out, and so are the letters that all columns of one table begin with (`c_custkey`,
`c_name`, `c_phone`). A word that only looks alike (`contact_id` for `contracts`) is listed as possible at most.

Names in one word, as PostgreSQL makes them of `OrderDate`, are taken apart where every part is a usual English word for a column: `orderdate`,
`unitprice` and `shippostalcode` are read like `order_date`, `unit_price` and `ship_postal_code`. All checks read them so, not only the search for
links.

**When several tables have the values**, the one that is called so is the parent. `item_id` belongs to `items`, also when `order_items` is larger
and has every one of the numbers, as long as nine of ten rows have a value in `items`. The rest are the broken links that you want to know
about. A short form that fits two tables (`inv_id` for `invoices` and `inventory`) is listed as possible for both.

**A column that says who** (`author_id`, `created_by`, `assigned_to`, `manager_id`) is linked to the table of users or employees, when there is one
and it has all of the values. If customers have the same numbers, the owner of a car can be one of them, so the link is only possible. The
manager of a department is never looked for among the departments, although the numbers would fit.

**A role can be that of another row of the same table, or not.** `parent_id`, `next_order_id` in `orders` and `manager_id` in `employees` refer to
rows of their own table. The `previous_status_id` of a ticket, the `manager_id` of a shop and the `sponsor_id` of an event do not, although
their numbers are numbers of tickets, shops and events as well. So these are possible links at most.

**When a table is not part of the data**, no other one takes its place. `customer_addresses` has one row for each customer with an address: its
`customer_id` is different in every row, but it is no list of all customers. Without a table of the customers, orders are linked to it only when
nearly all of their customers are found there. Otherwise the link is listed as possible, and the other customers are not called broken links.

## Small numbers that match by chance

Columns numbered from 1 up fit inside each other all the time: order numbers 1 to 50 "fit inside" customer numbers 1 to 80,
and a `quantity` of 1 to 4 fits inside warehouse numbers 1 to 4. So when the values are whole numbers (or a few short codes)
and the names do not match, matching values alone are never enough. A name that can mean something else as well does not count
either: `orders.items` can say how many items there are, `lead_time` a number of days, and a `seat_number` that only goes from 1 to 10
can be a place in a row. `item_id` leaves no doubt. A column that only counts the rows (`sr_no`, `line_no`) is not linked with one of the
same name in another table.

The report lists these columns under "Not taken as links", with the reason ("whole numbers 1–4, names don't match") and every
key the values fit into, the best fit first. The cost: a real link whose name gives no hint (say `sales_rep_id` pointing
at `employees`) is held back too. It shows up there, with `employees.employee_id` listed first, and one line in the
[links file](links-file.md) fixes it.

Other numbers do not match by chance. When a table's keys are far apart and follow no pattern, such as customer numbers of eight digits, a
column with at least five of them is linked, whatever it is called.

## Dates as keys

A date can be a table's key, as in a calendar or a table of daily sales. Only a calendar is linked by itself, when nearly all days
of a column are found in it. A table is a calendar when its name says so (`calendar`, `dim_date`), or when it holds only facts about
the day, such as `year`, `month` and `weekday`. Days that are written as numbers (`20250314`) are treated in the same way. An open end date
(`9999-12-31`) is not in any calendar, and does not count as a broken link.

Any other table with one row per day, such as `daily_sales`, is listed as "possible" at most, also when the names match: it is often
filled later, so a missing day there is no broken data. If it is a link for you, accept it in the [links file](links-file.md).
Links that the database declares are always checked. Birth dates and times of day are not linked.

## Keys of more than one column

A declared key of several columns (`PRIMARY KEY (order_id, line_no)`) is checked: unique and never empty as a combination; if
not, it is a problem in the report.

A table with no single-column key gets the smallest combination of key-like columns (two, then three) that is unique
and never empty in the data, so a link table such as `film_actor` gets its key `(actor_id, film_id)`. A link and a number that counts the
rows of each parent (1, 2, 3) are such a key as well: `(order_id, payment_sequential)` for the payments of an order.

A table without any IDs still has rows that stand for something, such as a country and a year. The fewest columns (up to four) that
tell all rows apart are shown as its key, when chance alone would have made at least ten pairs of rows the same. A column that only
numbers the rows (`rownames`, `index`) is not taken as the key then. Such a key names the rows in the findings ("France, 1998") and lets
[`compare`](compare.md) match them; no links are made from it. When a row or two have the same country and year as another one, they are
listed under "Values and rows that look wrong".

Declared links of several columns are checked for orphan rows one combination at a time (a combination with an empty part is
not checked, as in a database), with the same row keys, SQL and `--orphans-out` as other links. A table that holds
every column of another table's key, under the same names, is linked to it when its combinations are found
there.

## Files that are parts or versions of one table

`orders_2025-01.csv` and `orders_2025-02.csv` have the same columns, and so do `customers_2024.csv` and `customers_2025.csv`. Neither
is the parent of the other, so they are not linked with each other. They are recognised by their columns and by their names, which are the
same but for numbers, months and words such as `old`, `new` or `backup`. The same goes for tables in a database (`orders` and
`orders_archive`).

- A column that fits several of them is linked to the one with the most similar name: `order_lines_2025-02` to `orders_2025-02`. When the
  names do not tell, it is the one that has the most of the values, and of two that have all of them the newer one.
- A value that is missing there and is found in another part is no broken link: a payment in February for an order of January, or an order
  of a customer who has left since. A note says how many such rows there are. When the numbers begin at 1 again in each file, order 17 of
  January is another order than order 17 of February, and the row does count as broken.
- A link that the database declares is checked against the table that it names, and no other.

A note in the report says what to do with such files. Put into a folder of their own, the parts of a table are
[read as one](inputs.md#folders-in-folders), and two versions of a list can be [compared](compare.md).

## The shape of each link

For each link the report also shows whether a parent row has one child or many, the usual number of children, how many
parent rows are used at all, and whether the link is optional. It names tables that link to themselves (and rows that point
at themselves) and tables that link to each other in a circle.

## Fixing broken links

For each link with orphan rows, the report shows:

- the bad rows by their own key, so you can find them: `order_items.item_id 501, 502, 503, 504, 505`. A blank text is no value, so such a row
  counts among those without one, unless the database declares the link;
- whether a clean-up would fix them: "1 would match after trimming spaces; 2 would match if leading zeros were
  ignored";
- a plain SQL query, with a copy button, that lists every such row. It runs unchanged in SQLite, DuckDB and
  PostgreSQL:

```sql
SELECT c.*
FROM order_items c
WHERE c.sku IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM products p WHERE p.sku = c.sku)
ORDER BY c.item_id;
```

`--orphans-out FOLDER` writes the full rows to one CSV file per link (`order_items.sku__products.sku.csv`), for a
ticket or a fix-up script.

`--fail-on orphans` makes broken links a failure. How often links and orphans are found, and how often wrongly:
[Accuracy](accuracy.md).
