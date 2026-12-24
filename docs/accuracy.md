# Accuracy

Every check here is a guess of some kind, so this page says how often the guesses were right, weak results included.
All numbers come from [scripts/test_bench.py](../scripts/test_bench.py) and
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
| nycflights13 | 100% / 60% | 100% / 100% | - | - | 100% / 26.2% | - | - |
| Oracle customer_orders | 100% / 100% | 100% / 100% | 100% / 100% | - | 100% / 68.4% | 100% / 80% | 100% / 100% |
| Oracle human_resources | 100% / 90% | 100% / 100% | - | 100% / 100% | - | 100% / 90% | 100% / 100% |
| **All** | **100% / 93.3%** | **100% / 100%** | **100% / 100%** | **100% / 100%** | **100% / 70.5%** | **100% / 83.3%** | **100% / 100%** |

**Development datasets**

| Dataset | links | orphans | totals | dates | rules | duplicates | personal data |
|---|---|---|---|---|---|---|---|
| Chinook | 100% / 90.9% | 100% / 100% | 100% / 100% | - | 100% / 100% | 100% / 100% | 100% / 100% |
| Northwind | 100% / 90.9% | 100% / 100% | 100% / 100% | 100% / 100% | 100% / 100% | 100% / 100% | 100% / 100% |
| OurAirports | 100% / 100% | 100% / 100% | - | - | 100% / 100% | - | - |
| F1DB | 100% / 81.4% | 100% / 100% | 100% / 84.7% | 100% / 20% | 100% / 55.6% | 100% / 100% | 100% / 100% |
| **All** | **100% / 85.1%** | **100% / 100%** | **100% / 85.7%** | **100% / 91.1%** | **100% / 88%** | **100% / 100%** | **100% / 100%** |

Tables show precision / recall. "-" means that there was nothing of that kind to find, and nothing was reported. Links and
personal data are counted per column, everything else per row. "All" adds up the counts, so datasets with many rows
weigh more.

**With mess on top.** The same runs were repeated on files with mess as found in real exports: stray spaces and case
changes, `N/A`, `NULL` and `-` for empty, IDs written as `42.0`, dates as day/month/year, money as `1,234.50`, headers in
another style, a file with semicolons, one in Windows-1252 and one with a byte-order mark. The results were the same,
except for the rules on Sakila (recall 97% instead of 100%).

### Development and held-out datasets

The **development** datasets were looked at in detail while the checks were improved, so their numbers flatter the tool.
The **held-out** datasets were kept aside: only their totals were seen, never which rows were right or wrong, and nothing
was changed because of a case in them. Trust those more. What you should know about them:

- Their totals were seen more than once, so they are not a perfectly clean test. For example, links between short codes
  (airline and airport codes) were added after a total had shown that all of them were missed in nycflights13.
- Sakila's original data was already known (see the next section); its planted and messy forms were not looked at.
- F1DB was kept aside at first. It showed a real weakness in the rules, so we opened it, fixed the cause (a column that says
  what *kind* of row it is was treated like a status), and count it as development data.
- The answer key was corrected where a run showed that the key itself was wrong. For example, Sakila's
  `customer.create_date` is the day the data was loaded, not the day a customer signed up, so nearly every rental is
  "before" it. The report says so in a note instead of listing 16,000 rows.
- One such correction was made inside a held-out dataset. In Oracle's human_resources, the check reported 4 rows that were
  not planted and counted as wrong (60% precision for dates). We then opened those rows to check the key: they are in Oracle's own file. Employee 101 was hired in September 2015 and has job history from
  2007 and 2011; employee 200 was hired in September 2013 and has job history from 2005 and 2012. The key now counts them as
  right. No check was changed because of them.

### Weak spots

- **Links whose name gives no hint** are held back on purpose (see [small numbers that match by chance](links.md#small-numbers-that-match-by-chance)). This is where
  most missed links come from: Chinook's `SupportRepId`, Northwind's `ShipVia`, F1DB's `year` columns that point at a table
  of seasons.
- **Rules** have the lowest recall. A misspelling is only reported when it is seen at most twice, is one letter off and
  sits next to a much more common value, and only in columns with few different values. A deciding column that repeats too
  rarely is not trusted either.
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

## Real databases as they are

Three well-known sample databases, unchanged, exported to plain CSV files so that no link is declared and every link has
to be found from the data. A new check must add no wrong finding here.

| Database | Tables | Rows | Links found / declared | Wrong links | Time |
|---|---:|---:|---:|---:|---:|
| Chinook | 11 | 15,607 | 10 / 11 | 0 | 6 s |
| Northwind (SQLite version) | 13 | 625,890 | 10 / 13 | 0 | 6 s |
| Sakila (SQLite version) | 16 | 46,273 | 21 / 22 | 0 | 5 s |

The misses: `Customer.SupportRepId` and `Orders.ShipVia` have names that give no hint (both are listed under "Not taken as
links", with the right table among the fits), one table is empty and one column is always empty. The rules and duplicates searches find
nothing wrong on any of the three. The keys of more than one column that are found this way are the ones the databases
declare (`PlaylistTrack (PlaylistId, TrackId)`, `Order Details (OrderID, ProductID)`, `film_actor (actor_id, film_id)`).
Sakila read from its own SQL scripts (`schema.sql` and `insert-data.sql`) gives the same result as the SQLite file.

One finding is real and in the original data: in this version of Northwind, 1,337 of 16,282 orders are dated before the
hire date of the employee who took them.

Timings on a Windows laptop with 8 GB of memory.

## The data

The datasets are the work of their authors, used here under their licences only to test the profiler. Their data is not
included in this repository, and their authors have no connection with this project.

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
