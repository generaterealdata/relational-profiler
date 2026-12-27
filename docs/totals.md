# Totals

For a parent number and a child number along a link (`orders.total` and the sum of `order_items.line_total`), the
report says "matches in X% of rows, typical gap Y", which way the gaps go, and which rows differ most.

Real totals often differ because of tax, discounts, shipping, refunds, cancelled or deleted rows and rounding, so this
is information, never a failure, unless you ask for one with `--fail-on totals`.

## What is found on its own

- Pairs with matching names, and common pairs such as `total` and `amount`, or `grand_total` and `subtotal`.
- **Totals made of several columns**: `orders.total` as the sum of `quantity × unit_price` of its lines, with discount, tax or
  shipping added or taken off where there are such columns.
- **Counts**: `posts.comment_count` is how many comments a post has.
- **Averages**: `products.avg_rating` is the average of `reviews.rating`, or of `reviews.stars` or `reviews.score`.

Except for matching names, a pair is only reported when at least 90% of the rows agree. The names say which columns can take part; the
rows decide.

## Your own

Name others with `--total` or in the [links file](links-file.md), as the report writes them:

```
relational-profiler profile data/ --total orders.total=order_items.line_total --where "orders: status <> 'cancelled'"
relational-profiler profile data/ --total "orders.total = sum(order_items.quantity x unit_price) + shipping"
relational-profiler profile data/ --total "customers.order_count = count(orders)" --total "products.stars = average(reviews.rating)"
```

`--tolerance` (default 0.01) and `--tolerance-pct` (default 0) say how large a gap may be; the larger of the two
counts. `--no-auto-totals` checks only the pairs you name.

## Why totals differ

When the gaps follow a pattern, the report says which one, in plain words:

| Pattern | What the report says |
|---|---|
| the gaps sit in one value of a status-like column | "20 of 23 gaps are rows with status = 'cancelled' (every such row differs, and orders.total is 0 in all of them)", with the exact `--where "orders: status <> 'cancelled'"` to try |
| child rows with one status are not counted | "12 of 14 gaps go away without the order_items rows with status = 'returned'", with the `--where` to try |
| child rows that are there twice | "8 of 9 gaps go away when order_items rows that are exact copies of each other are counted once" |
| other columns fit better | the total that does add up, with the `--total` to try |
| the parent is 0 while child rows exist | "perhaps rows that do not count, such as cancelled ones" |
| a constant ratio | "orders.total = 1.18 × the child sum in 95% of gaps: looks like tax or a surcharge of 18%" |
| a constant difference | "orders.total = the child sum + 4.99 in 80% of gaps: looks like a fixed fee such as shipping" |
| rounding-sized gaps | "at most 0.03: probably rounding of each child row", with the `--tolerance` to try |
| parents with no child rows | "deleted child rows, or a parent made without lines" |

Totals are not checked when only part of the child table was read (`--sample`): the missing rows would make every sum
too small.
