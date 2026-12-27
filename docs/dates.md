# Dates out of order

Two kinds of pairs are checked:

- **along every link**, a child's own date against its parent's creation date: an order before its customer signed up,
  a payment before its order, a timesheet before the employee was hired;
- **inside a table**, known sequences: ordered, shipped, delivered; created before updated; start before end; opened
  before closed.

Pairs are found by column names and types. Birth dates, due dates and the like are left alone. Others can be named in
the [links file](links-file.md):

```yaml
dates:
  - orders.order_date >= customers.signup_date
  - check: orders.shipped_date >= orders.order_date
    tolerance_days: 1
```

Like the totals check this is advice: "1 of 197 orders rows (0.5%) has order_date before the signup_date of its customers row; up to 5
days early", with the rows most out of order and a SQL query that lists all of them. When one side is a date and the other a timestamp
they are compared as dates.

When more than a quarter of the rows of a pair are "out of order", one of the two dates probably means something else (for
example, the day the row was loaded into the database), or the dates were made up for a test. That is a note, not a list of errors.

`--fail-on dates` makes dates out of order a failure. `settings: auto_dates: false` in the links file checks only the
pairs you name.
