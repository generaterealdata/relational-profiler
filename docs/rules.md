# Rules in the data

Some rules are never declared, but the rows follow them almost always, and the few rows that do not are usually
mistakes. The report looks for:

| Rule | Example |
|---|---|
| one column decides another | each `zip` has one `city` (checked within each country when the table has a country column); each `product_id` has one `unit_price` |
| a status decides whether a column is filled | `shipped_at` is filled when `status` is `shipped` or `delivered`, and empty when it is `pending` (an amount can also be 0) |
| a column computed from others | `line_total = quantity × unit_price`, `total = subtotal + tax + shipping`, within the tolerance |
| dates in order inside a table | `reported` is never before `measured` (pairs not already checked under [dates](dates.md)) |
| a rare misspelling: a letter is missing, doubled or swapped | `Bostn` (1 row) next to `Boston` (39 rows) |
| a rare misspelling with another letter in it, when a second column settles it | `Gertany`, where all other orders to that address have `Germany`; without such a column it is listed as possible |
| one period at a time | an employee's contracts do not overlap |
| a limit inside a row | a discount is not more than the price |

and, for tables that belong together:

| Rule | Example |
|---|---|
| nearly every row has rows in the other table | all orders have order lines, but three have none |
| nearly every row has exactly one | an order has one invoice; two orders have two, each with the whole amount |
| a status decides whether there are any | `shipped` orders have a shipment, `cancelled` ones have none |
| a date kept in two places | `customers.last_order_date` is the date of the customer's newest order |
| a chain that comes to an end | an employee whose manager is, two steps further, the employee again |

Each rule comes with how many rows were checked, the rows that break it, examples and a SQL query that lists them.

**Confidence.** High when the column names back up what the values show (a postal code and a city, a quantity and a
price, `shipped` and `shipped_at`), medium when only the values do. Only high-confidence rules with exceptions appear
under "What needs attention" and count for `--fail-on rules`; the others are listed in the "Rules in the data"
section.

Words for "not known" (`unknown`, `n/a`, `tbd`) are left out: no postal code decides them. When they stand in a column of cities, they
are listed under [values that look wrong](values.md).

Tables with fewer than 30 rows are not searched, and neither are tables read as a sample. `--no-rules` turns the search off.

## Overlapping periods

A table with a start and an end date (contracts, prices, assignments, room bookings) usually holds one period at a time
for each employee, product or room. Rows that start before the period before them has ended are listed. An empty end
date means "still running"; a period that starts on the day the last one ended does not overlap.

Which column the periods belong to is found from the values, by comparison with chance: the same periods are dealt out
at random, and the real data must overlap at least five times less often. Customers and suppliers may well have two
bookings or contracts at once, so for them the confidence is never high.

## Limits inside a row

An amount that cannot be more than another amount of the same row: a discount above the price, a refund above what was
paid, more pieces returned than ordered, a minimum above its maximum. Pairs are found by name, and reported only when
nearly all rows keep to the limit. A discount is compared with the largest price or amount of its row, including
quantity × price; a discount stored as a share (0.15) is not compared with money.

## Naming your own

Periods and limits the data cannot show can be named in the [links file](links-file.md), and always count as high
confidence:

```yaml
rules:
  periods:
    - "contracts.employee_id: start_date to end_date"
  limits:
    - "order_items.discount <= order_items.unit_price"
  ignore:                      # a rule that is fine as it is, by its id in the report
    - customers.zip decides customers.city
```

## Design hints

The same section has design hints, never problems:

- a column that repeats its parent row's value along a link (`orders.customer_name` and `customers.name`), and how many
  copies differ. A price at the time of an order is meant to differ;
- short lists of codes kept only as text (`orders.status`), which a lookup table or a `CHECK` constraint would keep in
  line.
