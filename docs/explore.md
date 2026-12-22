# Charts and statistics

```
relational-profiler explore DATA --out explore.html
```

writes one page that shows what your data looks like. It opens offline, in light or dark, and is written for people who do
not work with statistics every day. `DATA` is anything `profile` reads: see [Inputs](inputs.md) and
[Databases](databases.md). In Python: `explore("data/").write_html("explore.html")`, see [Python](python.md).

![Figures across linked tables of the demo shop](explore-screenshot.png)

**For every column**: type, empty values, how many different values, and

- numbers: a chart of how they are spread, average, middle value, the range that holds the middle half, spread, skew, and
  how many lie far from the rest;
- dates: rows per day, week, month or year, and periods without any row;
- text: the most common values, lengths, and the shape of the values (`AA-9999`).

Short remarks name what stands out, such as "Always the same value" or "Every value is different".

**For every table**: which columns are empty together, and which columns go together. The measure is named each time:
Spearman's rank correlation for two numbers, Cramér's V for two categories, the correlation ratio for a number and a
category (the last two corrected for small groups). You do not need to know them: 0 means no connection, 1 (or -1)
a perfect one. Going together does not mean that one causes the other.

**Across tables**: how many rows belong to one (orders per customer, with the customers that have none), and an amount by a
category of a linked table (sales by product category). This uses only links that are declared, named in the
[links file](links-file.md) or clearly found in the data, and only towards a key without repeated values, so no row is
counted twice. Rows without a match have a line of their own.

## Good to know

- The page shows the values of columns that look like [personal data](personal-data.md), and says so at the top. `--mask-pii`
  leaves their values and charts out. Passwords and keys are always left out. `--open` opens the page in your browser.
- `--no-values` leaves out all text values and the names of categories. Charts of numbers and dates stay.
- "Show charts as tables" gives the numbers behind every chart.
- With `--sample`, each table that was read in part says so, and is left out of the figures across tables.
- "Far from the rest" means more than 1.5 times the middle range below or above it. It is a hint to look, not an error.

The options for reading the data are the same as for `profile`: see [Options](options.md).
