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

A code column with the same name as another table's key (`flights.carrier` and `airlines.carrier`) is linked too, when its values are found there.

Values that only match after trimming spaces, ignoring case or removing leading zeros are reported as such ("2 orphan
rows would match if leading zeros were ignored"), because that is usually how links break.

## Small numbers that match by chance

Columns numbered from 1 up fit inside each other all the time: order numbers 1 to 50 "fit inside" customer numbers 1 to 80,
and a `quantity` of 1 to 4 fits inside warehouse numbers 1 to 4. So when the values are whole numbers (or a few short codes)
and the names do not match, matching values alone are never enough.

The report lists these columns under "Not taken as links", with the reason ("whole numbers 1–4, names don't match") and every
key the values fit into, the best fit first. The cost: a real link whose name gives no hint (say `sales_rep_id` pointing
at `employees`) is held back too. It shows up there, with `employees.employee_id` listed first, and one line in the
[links file](links-file.md) fixes it.

## Dates as keys

A date can be a table's key, as in a calendar or a table of daily sales. Only a calendar is linked by itself, when nearly all days
of a column are found in it. A table is a calendar when its name says so (`calendar`, `dim_date`), or when it holds only facts about
the day, such as `year`, `month` and `weekday`.

Any other table with one row per day, such as `daily_sales`, is listed as "possible" at most, also when the names match: it is often
filled later, so a missing day there is no broken data. If it is a link for you, accept it in the [links file](links-file.md).
Links that the database declares are always checked. Birth dates and times of day are not linked.

## Keys of more than one column

A declared key of several columns (`PRIMARY KEY (order_id, line_no)`) is checked: unique and never empty as a combination; if
not, it is a problem in the report.

A table with no single-column key gets the smallest combination of key-like columns (two, then three) that is unique
and never empty in the data, so a link table such as `film_actor` gets its key `(actor_id, film_id)`.

Declared links of several columns are checked for orphan rows one combination at a time (a combination with an empty part is
not checked, as in a database), with the same row keys, SQL and `--orphans-out` as other links. A table that holds
every column of another table's key, under the same names, is linked to it when its combinations are found
there.

## The shape of each link

For each link the report also shows whether a parent row has one child or many, the usual number of children, how many
parent rows are used at all, and whether the link is optional. It names tables that link to themselves (and rows that point
at themselves) and tables that link to each other in a circle.

## Fixing broken links

For each link with orphan rows, the report shows:

- the bad rows by their own key, so you can find them: `order_items.item_id 501, 502, 503, 504, 505`;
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
