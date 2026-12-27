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

## Checks from the data

You do not have to write them all yourself. This writes a file with what holds in the data today:

```
relational-profiler profile data/ --save-checks checks.yml
```

It lists the links, the totals that add up, the dates that are in order, the columns that are never empty and never twice, the
numbers that are never negative, and the short lists of codes. Every line was tried on the data and holds. Read it through, delete what is only true by chance, and check newer
data with it:

```
relational-profiler profile newer_data/ --config checks.yml --fail-on orphans,totals,dates,checks
```

Columns of numbers without a negative value get `between` with `min: 0`. These lines and the lists of codes have `level: warn`, because a new
code is often just new, and a negative amount can be a refund. A file that is there already is never replaced. A links
file that you use already is taken over into the new one.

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

**Empty values pass every check except `never_empty`**, as in an SQL `CHECK`. Use both when a value is required. In a database, a blank date or
number kept as text is empty as well, and so is MySQL's `0000-00-00`. A condition that asks for such a value finds it: `status <> ''`,
`sent <> '0000-00-00'`.

A value that could not be read, such as `12 kg` among numbers, is not empty. The report names it as a [value that looks wrong](values.md), and
no other check judges it.

Numbers that a database keeps as text are compared as numbers by `between` and `compare`: 9 is less than 10.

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
from another database. A key made of whole numbers can be compared with a number (`order_id > 1000`) or with text
(`order_id LIKE '10%'`). A code with letters or with zeros in front is text: `zip = '01234'`.

The report shows a condition as SQL for your database: with its quotes and its way to write a day, and so that it lists the rows that were
counted. `5 / 2` is 2.5, capitals count, and times are in UTC. Functions stay as you wrote them, so use those that your database has too, and
so does a day that is added to a date in SQLite, which cannot do that.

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
