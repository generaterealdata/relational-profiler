# Totals

For a parent number and a child number along a link (`orders.total` and the sum of `order_items.line_total`), the
report says "matches in X% of rows, typical gap Y", which way the gaps go, and which rows differ most.

Real totals often differ because of tax, discounts, shipping, refunds, cancelled or deleted rows and rounding, so this
is information, never a failure, unless you ask for one with `--fail-on totals`.

Pairs with matching names are found on their own. So are common pairs such as `total` and `amount`, or `grand_total` and
`subtotal`, but only when at least 90% of the rows add up. Name others with `--total` or in the [links file](links-file.md):

```
relational-profiler profile data/ --total orders.total=order_items.line_total --where "orders: status <> 'cancelled'"
```

`--tolerance` (default 0.01) and `--tolerance-pct` (default 0) say how large a gap may be; the larger of the two
counts. `--no-auto-totals` checks only the pairs you name.

## Why totals differ

When the gaps follow a pattern, the report says which one, in plain words:

| Pattern | What the report says |
|---|---|
| the gaps sit in one value of a status-like column | "20 of 23 gaps are rows with status = 'cancelled' (every such row differs, and orders.total is 0 in all of them)", with the exact `--where "orders: status <> 'cancelled'"` to try |
| the parent is 0 while child rows exist | "probably cancelled or void rows" |
| a constant ratio | "orders.total = 1.18 × the child sum in 95% of gaps: looks like tax or a surcharge of 18%" |
| a constant difference | "orders.total = the child sum + 4.99 in 80% of gaps: looks like a fixed fee such as shipping" |
| rounding-sized gaps | "at most 0.03: probably rounding of each child row", with the `--tolerance` to try |
| parents with no child rows | "deleted child rows, or a parent made without lines" |

Totals are not checked when only part of the child table was read (`--sample`): the missing rows would make every sum
too small.

The explanations look at the parent table's columns only; a status on the child rows is not used yet.
