# Accuracy

Every check here is a guess of some kind, so this page says how often the guesses were right, weak results included.
The numbers come from [scripts/test_bench.py](../scripts/test_bench.py),
[scripts/planted_errors.py](../scripts/planted_errors.py) and
[scripts/real_data_check.py](../scripts/real_data_check.py), which you can run yourself.

- **Precision**: of what was reported, the share that is right. 100% means no false alarms.
- **Recall**: of what is there, the share that was reported.

## Planted errors in real data

Real sample databases and open data, written as plain CSV files (which declare no keys), with errors planted in known
places: links that point nowhere, changed totals, dates in the wrong order, wrong cities for a postal code, typos,
empty dates on shipped orders, overlapping rentals, customers entered twice in eight different ways. The right answers are
worked out separately, without using any of the package's own checks. Every dataset also gets nine columns that are easy to
take for phone numbers and are not: order and invoice numbers, ISBNs, ZIP+4 codes, part numbers, periods, time slots and dates
kept as text. Each number is the sum of three runs with
different random errors.

**Datasets kept aside** while the checks were improved ("held-out")

| Dataset | links | orphans | totals | dates | rules | duplicates | personal data |
|---|---|---|---|---|---|---|---|
| Sakila | 100% / 100% | 100% / 100% | 100% / 100% | 100% / 100% | 100% / 100% | 100% / 80% | 100% / 100% |
| nycflights13 | 100% / 60% | 100% / 100% | - | - | 100% / 21.4% | - | - |
| Oracle customer_orders | 100% / 100% | 100% / 100% | 100% / 100% | - | 100% / 63.2% | 100% / 80% | 100% / 100% |
| Oracle human_resources | 100% / 100% | 100% / 100% | - | 100% / 100% | - | 100% / 90% | 100% / 100% |
| **All** | **100% / 95.6%** | **100% / 100%** | **100% / 100%** | **100% / 100%** | **100% / 67.5%** | **100% / 83.3%** | **100% / 100%** |

**Development datasets**

| Dataset | links | orphans | totals | dates | rules | duplicates | personal data |
|---|---|---|---|---|---|---|---|
| Chinook | 100% / 90.9% | 100% / 100% | 100% / 100% | - | 100% / 100% | 100% / 100% | 100% / 100% |
| Northwind | 100% / 90.9% | 100% / 100% | 100% / 100% | 100% / 100% | 100% / 100% | 100% / 100% | 100% / 100% |
| OurAirports | 100% / 100% | 100% / 100% | - | - | 100% / 91.7% | - | - |
| F1DB | 100% / 81.4% | 100% / 100% | 100% / 84.7% | 100% / 20% | 100% / 55.6% | 100% / 100% | 100% / 100% |
| **All** | **100% / 85.1%** | **100% / 100%** | **100% / 85.7%** | **100% / 91.1%** | **100% / 86.3%** | **100% / 100%** | **100% / 100%** |

Tables show precision / recall. "-" means that there was nothing of that kind to find, and nothing was reported. Links and
personal data are counted per column, everything else per row. "All" adds up the counts, so datasets with many rows
weigh more.

**With mess on top.** The same runs were repeated on files with mess as found in real exports: stray spaces and case
changes, `N/A`, `NULL` and `-` for empty, IDs written as `42.0`, dates as day/month/year, money as `1,234.50`, headers in
another style, a file with semicolons, one in Windows-1252 and one with a byte-order mark. The results were the same,
except for the rules on Sakila (recall 97% instead of 100%).

### Development and held-out datasets

The **development** datasets were looked at in detail while the checks were improved, so their numbers flatter the tool.
The **held-out** datasets were kept aside, and nothing was changed because of a case in them. Trust those more. What you should
know about them:

- Their totals were seen more than once, so they are not a perfectly clean test. For example, links between short codes
  (airline and airport codes) were added after a total had shown that all of them were missed in nycflights13.
- Until version 0.1.1 only their totals were seen, never which rows were right or wrong. For version 0.2.0 every change was tried on all
  data, these datasets included, and each difference in the findings was looked at. So single cases in them were seen, for example that
  the link from `departments.manager_id` to the employees is found now. No check was made or changed because of them.
- Sakila's original data was already known (see the next section); its planted and messy forms were not looked at.
- F1DB was kept aside at first. It showed a real weakness in the rules, so we opened it, fixed the cause (a column that says
  what *kind* of row it is was treated like a status), and count it as development data.
- The answer key was corrected where a run showed that the key itself was wrong. For example, Sakila's
  `customer.create_date` is the day the data was loaded, not the day a customer signed up, so nearly every rental is
  "before" it. The report says so in a note instead of listing 16,000 rows.
- Two single tables of nycflights13 (its planes and its weather) are among the 475 public tables that were read while the search for
  [values that look wrong](#values-and-rows-that-look-wrong) was built.
- One such correction was made inside a held-out dataset. In Oracle's human_resources, the check reported 4 rows that were
  not planted and counted as wrong (60% precision for dates). We then opened those rows to check the key: they are in Oracle's own file. Employee 101 was hired in September 2015 and has job history from
  2007 and 2011; employee 200 was hired in September 2013 and has job history from 2005 and 2012. The key now counts them as
  right. No check was changed because of them.

### Weak spots

- **Links whose name gives no hint** are held back on purpose (see [small numbers that match by chance](links.md#small-numbers-that-match-by-chance)). This is where
  most missed links come from: Chinook's `SupportRepId`, Northwind's `ShipVia`, F1DB's `year` columns that point at a table
  of seasons.
- **Rules** have the lowest recall. A misspelling is only reported when it is seen at most twice, has one letter missing, doubled or
  swapped, and sits next to a much more common value, and only in columns with few different values. With another letter in it, it is
  listed as possible only, unless a second column settles it, because another letter can make another word (`Shirts` and `Skirts`).
  Version 0.1.1 reported those as sure, too, so its recall was up to 3 points higher here. A deciding column that repeats too rarely is not trusted either.
- **Dates**: pairs are found by column names. In F1DB, a race date before its own qualifying day is missed, because no
  rule knows those names; one line in the [links file](links-file.md) adds the pair.
- **Totals**: F1DB's tyre makers have totals that the check does not connect to the right child table.
- **Duplicates**: someone entered again with a new e-mail address, or without one, is missed when the table has no second
  column that can confirm it, because it cannot be told from two people with the same name.

### Not measured here

- **Overlapping periods** are measured on one dataset only (Sakila's rentals), and **limits inside a row** (a discount above
  the price) on none: no dataset here has such columns. Both are covered by the package's own tests.
- Personal data of the rarer kinds (card numbers, national IDs, IP addresses) is not in these datasets.
- Dates kept as text in a database: these runs read CSV files. The package's own tests cover SQLite, DuckDB, Parquet, SQL
  dumps, DataFrames and the five database servers.
- Links that a sampled run finds: see [Large files](large-files.md).
- [Values and rows that look wrong](values.md), and most rules between tables: see the next section.

## Values and rows that look wrong

No public dataset comes with a list of its wrong values, so the [values and rows that look wrong](values.md) and the
[rules between tables](rules.md) were checked in two other ways. All of this data was used while the checks were built. Read the numbers
as a description, not as a test on data that the tool had never seen.

**One mistake at a time.** [scripts/planted_errors.py](../scripts/planted_errors.py) makes a small shop without any mistake, and then plants
60 kinds of them, one after the other: stand-ins, other spellings, broken letters, what spreadsheets do to numbers and codes, copies of
rows, rows that are missing in another table, wrong totals, counts and averages.

| Result | Kinds of mistakes |
|---|---:|
| named under "What needs attention", with the right column and the right number of rows | 57 |
| listed as possible only: negative quantities and negative prices, which can be returned goods or corrections | 2 |
| missed: one table writes `ORD-12` where the other has `12` | 1 |

About the shop without a mistake the report says nothing, except that it holds personal data.

**Real files.** 475 public tables from four collections of example data were profiled: [Rdatasets](https://vincentarelbundock.github.io/Rdatasets/),
[TidyTuesday](https://github.com/rfordatascience/tidytuesday), [vega-datasets](https://github.com/vega/vega-datasets) and
[seaborn-data](https://github.com/mwaskom/seaborn-data). The report names 221 things under "What needs attention" and lists 52 more as
possible. We read them one by one, and each one is really in the file: a rocket that starts in the year 2918, a wind of 1,048 miles an hour,
`Children?s Day`, 146 rows that are there twice. Whether it matters is another question: `Nigeria` next to `NIGERIA` may do no harm. How many
mistakes in these files were missed, nobody can say.

## Real databases as they are

Three well-known sample databases, unchanged, exported to plain CSV files so that no link is declared and every link has
to be found from the data. A new check must add no wrong finding here.

| Database | Tables | Rows | Links found / declared | Wrong links | Time |
|---|---:|---:|---:|---:|---:|
| Chinook | 11 | 15,607 | 10 / 11 | 0 | 3 s |
| Northwind (SQLite version) | 13 | 625,890 | 10 / 13 | 0 | 5 s |
| Sakila (SQLite version) | 16 | 46,273 | 21 / 22 | 0 | 3 s |

The misses: `Customer.SupportRepId` and `Orders.ShipVia` have names that give no hint (both are listed under "Not taken as
links", with the right table among the fits), one table is empty and one column is always empty. The searches for broken rules and for
duplicates put nothing under "What needs attention" on any of the three. The keys of more than one column that are found this way are the ones the databases
declare (`PlaylistTrack (PlaylistId, TrackId)`, `Order Details (OrderID, ProductID)`, `film_actor (actor_id, film_id)`).
Sakila read from its own SQL scripts (`schema.sql` and `insert-data.sql`) gives the same result as the SQLite file.

Some findings are real and in the original data. In this version of Northwind, 1,337 of 16,282 orders are dated before the hire date of the
employee who took them, 570 addresses hold a space that cannot be seen, and one supplier is in `Sweden` with a space behind it. In Sakila, five
payments belong to no rental, and in Chinook one composer's name is written with two spaces.

The three other held-out datasets were read as they are, too, once, at the end of the work on version 0.2.0. What needs attention there is
really in the data: the four rows of human_resources that are described above, 563 of 25,000 flights in nycflights13 that go to airports and
3,594 with planes that its lists do not have, and a wind of 1,048 miles an hour. One note with low confidence is wrong: it takes the web
addresses of the stores in customer_orders for street addresses.

Timings on a Windows laptop with 8 GB of memory.

## The data

The datasets are the work of their authors, used here under their licences only to test the profiler. Their data is not
included in this repository, and their authors have no connection with this project. The four collections named
[above](#values-and-rows-that-look-wrong) hold datasets of many authors and licences; the table lists the others.

| Dataset | Source used | Licence |
|---|---|---|
| Chinook, by Luis Rocha | [lerocha/chinook-database](https://github.com/lerocha/chinook-database) | [MIT-style licence](https://github.com/lerocha/chinook-database/blob/master/LICENSE.md) |
| Northwind for SQLite, by JP White (a version of Microsoft's Northwind sample) | [jpwhite3/northwind-SQLite3](https://github.com/jpwhite3/northwind-SQLite3) | [MIT](https://github.com/jpwhite3/northwind-SQLite3/blob/main/LICENSE) |
| Sakila, by Mike Hillyer (MySQL); SQLite version by jOOQ | [jOOQ/sakila](https://github.com/jOOQ/sakila), from the [MySQL Sakila sample](https://dev.mysql.com/doc/sakila/en/) | [BSD-2-Clause](https://github.com/jOOQ/sakila/blob/main/LICENSE) (SQLite version); [New BSD](https://dev.mysql.com/doc/sakila/en/sakila-license.html) (original schema and data) |
| OurAirports | [ourairports.com/data](https://ourairports.com/data/) | public domain |
| F1DB | [f1db/f1db](https://github.com/f1db/f1db) | [CC BY 4.0](https://github.com/f1db/f1db/blob/main/LICENSE) |
| nycflights13, by Hadley Wickham and others | [Python package nycflights13](https://pypi.org/project/nycflights13/) | CC0 |
| Oracle sample schemas (human_resources, customer_orders) | [oracle-samples/db-sample-schemas](https://github.com/oracle-samples/db-sample-schemas) | MIT |

Changes made for the planted runs: only races from 2010 on are used from F1DB, a random 3,000 orders from Northwind and
25,000 flights from nycflights13; a few total and status columns are added, worked out from the original values, where a
dataset has none to test.
