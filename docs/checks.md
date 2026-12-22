# Your own checks

Most checks need no setup. For what only you know about your data, write checks in the
[links file](links-file.md), `relational-profiler.yml`, under `checks:`

```yaml
checks:
  - never_empty: orders.customer_id
  - unique: customers.email
  - one_of: orders.status
    values: [new, paid, shipped, cancelled]
  - between: order_items.quantity
    min: 1
    max: 100
  - condition: orders
    sql: total > 0 OR status = 'cancelled'
```

and fail a run on them with `--fail-on checks`:

```
relational-profiler profile data/ --fail-on orphans,checks
```

## The kinds

| Check | What must be true |
|---|---|
| `never_empty: table.column` | every row has a value; in a text column, spaces alone count as empty |
| `unique: table.column` | no value occurs twice. Several columns together: `unique: order_items.(order_id, line_no)` |
| `one_of: table.column`, `values: [...]` | the value is in the list, upper and lower case as written |
| `between: table.column`, `min:`, `max:` | a number or a date in this range, both ends included; one of the two is enough. `today` stands for the current day: `max: today` |
| `matches: table.column`, `pattern: "..."` | the whole value fits the regular expression, e.g. `"[A-Z]{3}-[0-9]{4}"` |
| `length: table.column`, `min:`, `max:` | the text has this many characters |
| `row_count: table`, `min:`, `max:` | the table has this many rows |
| `newest: table.column`, `max_age_days: 7` | the newest date is at most this old |
| `compare: table.a <= table.b` | holds between two columns of one row; also `<`, `>`, `>=`, `=`, `<>`. Between two linked tables: [dates](dates.md), [totals](totals.md) |
| `condition: table`, `sql: "..."` | your own SQL condition is true for every row |

`never_empty`, `unique` and the other column checks also take a list of columns: `never_empty: [orders.customer_id,
orders.order_date]`.

**Empty values pass every check except `never_empty`**, as in an SQL `CHECK`. Use both when a value is required.

## Options for every check

```yaml
  - matches: products.sku
    pattern: "[A-Z]{3}-[0-9]{4}"
    where: discontinued = false       # only these rows are checked
    allow: 1%                         # up to 1% of the checked rows may break it; or a number of rows: allow: 5
    level: warn                       # a warning, which never fails a run (the default is fail)
    name: product codes look right    # shown instead of the rule in words
```

`where` and `sql` are conditions in [DuckDB SQL](https://duckdb.org/docs/stable/sql/introduction), also when the data comes
from another database. Identifiers and codes are kept as text, so compare them with text: `order_id = '10'`.

Put `"yes"`, `"no"`, `"on"` and `"off"` in quotes: YAML reads the bare words as true and false (`values: [SE, "NO"]`).

## What you get

The report has a section "Your checks": which passed, and for the others how many rows break the rule, the first ten of
them by their key, and a SQL query that lists them all. The same is in the JSON (`checks`) and the Markdown summary.

- **A table or column that does not exist is an error** (exit code 2), and so is a condition that does not run, so a typo
  cannot pass silently. `--fail-on checks` without any check is an error too.
- **Personal data**: with `--mask-pii`, columns that look like [personal data](personal-data.md) are left out of the listed rows.
  The rule itself is always shown as you wrote it, so do not put a person's details into it.
- **Not checked** is said when nothing could be judged: a table without rows, a filter that no row passes. With `--sample`,
  "unique" and "newest" can only be refuted, not confirmed, on part of a table, so they say "not checked" unless the rows
  that were read already settle it. These fail `--fail-on not-checked`.
- `--quick` does not run your checks, and says so.
