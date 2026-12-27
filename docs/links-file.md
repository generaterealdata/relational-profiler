# The links file: what the data alone cannot tell

Put a `relational-profiler.yml` beside your data (in the folder, or beside the file) and it is used on every run; or
name one with `--config FILE`, or turn it off with `--no-config`. With a database URL or with DataFrames it is used
only when named (`--config`, or `config=` in Python).

```yaml
version: 1

links:
  accept:                                   # use these links, even when the report does not take them as links
    - orders.sales_rep_id -> employees      # the parent table is enough: its key is used
    - invoices.buyer -> clients.client_ref
  reject:                                   # never treat these as links (in either direction)
    - order_items.quantity -> warehouses.warehouse_id
    - orders.legacy_ref -> *                # this column is never a link

totals:
  - orders.total = sum(order_items.line_total)
  - check: invoices.amount = sum(invoice_lines.amount)
    tolerance: 0.05                         # per check
    tolerance_pct: 1
    where:
      invoices: status = 'final'

where:                                      # row filters for every totals check
  orders: status <> 'cancelled'

dates:
  - orders.order_date >= customers.signup_date
  - check: orders.shipped_date >= orders.order_date
    tolerance_days: 1

rules:
  periods:                                  # one period at a time for each employee
    - "contracts.employee_id: start_date to end_date"
  limits:                                   # an amount that cannot be more than another of the same row
    - "order_items.discount <= order_items.unit_price"
  ignore:                                   # rules found in the data that are fine as they are (ids as reported)
    - customers.zip decides customers.city

duplicates:
  ignore: [test_accounts]                   # tables not searched for possible duplicates

values:
  ignore:                                   # values that look wrong and are right: a table, a column, or a name from the report
    - products.weight
    - orders.order_date days without rows

pii:
  names: note                               # or fail: columns of people's names fail --fail-on pii

checks:                                     # your own checks, see checks.md
  - never_empty: orders.customer_id
  - one_of: orders.status
    values: [new, paid, shipped, cancelled]

ignore:
  tables: [audit_log, "tmp_*"]              # not read at all
  columns: ["*.updated_by"]                 # profiled, but never part of a link

settings:
  min_score: 0.6
  tolerance: 0.01
  tolerance_pct: 0
  auto_totals: true                         # false: only the checks named in this file
  auto_dates: true
  auto_rules: true
  auto_duplicates: true
  auto_values: true
```

Every section is optional.

- **Accepted links** are shown as "links file", drawn as solid lines and checked for orphans like declared ones.
- **Rules you name** under `periods` and `limits` always count as high confidence, so their exceptions appear in
  "What needs attention" and count for `--fail-on rules`. They are checked even with `--no-rules`.
- **Options on the command line win** over the file.
- **A name that does not exist in the data is an error** (exit code 2), so a typo cannot pass silently.
- **Your own checks** have a page: [checks](checks.md).
- **You need not start from nothing**: `--save-checks FILE.yml` writes such a file from the data, see
  [checks from the data](checks.md#checks-from-the-data).

The demo ships with a links file: it accepts `orders.sales_rep_id -> employees`, leaves cancelled orders out of the
totals check and has three checks of its own, one of which fails.
