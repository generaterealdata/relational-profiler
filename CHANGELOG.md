# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/).

## [0.2.0] - 2026-12-27

### Added

- **Values and rows that look wrong**, in every column and without any setup: stand-ins such as `1900-01-01` or `999`, one word in two
  spellings, broken letters (`CafÃ©`), characters that cannot be seen, what a spreadsheet has changed (`#REF!`, `1.23E+11`, `2-Mar`), text cut
  off at a limit, impossible numbers and dates, numbers far from all others, codes not written like the others, wrong check digits,
  values in the wrong column, copies of rows, a part of the data that was loaded again (also under new numbers), nearly empty rows, links
  that a few rows leave empty, columns that are not filled any more, and days without rows. New words for `--fail-on`: `values` and
  `keys`. See
  [Values](https://github.com/generaterealdata/relational-profiler/blob/main/docs/values.md).
- **Rules between tables**: orders without order lines, two invoices for one order, a cancelled order with a shipment, a "last order
  date" that is not the date of the last order, and chains of managers that go in a circle.
- **Totals** made of several columns (`quantity × unit_price`, with discount, tax and shipping), counts (`comment_count`) and averages
  (`avg_rating`) are found on their own, and can be named with `--total`. Two more reasons for differences: child rows that are there
  twice, and child rows with a status that does not count. Totals now come with SQL that lists the rows that differ.
- **What one row stands for** in a table without an ID: a country and a year, a station and an hour. Findings then name the row
  ("France, 1998"), and `compare` matches the rows by it.
- **`all`**: the report, the charts and the documentation in one folder, linked with each other, from one reading of the data. `demo`
  writes the same pages for the example shop. From the second run on, `all` also says what has changed since the last one.
- **`compare` reads data**: two folders, files or databases, in any mix. It says which rows were added, removed and changed, which
  columns changed, with the values before and after, and where a column is emptier or holds new values. `--fail-on rows` fails on any
  difference. Two report files are still compared as before.
- **`--rows-out FOLDER`** writes the rows behind each finding as CSV files, with a list of all findings. Possible duplicates come group by
  group, with a number for each, so that you can work through all of them.
- **`--save-checks FILE.yml`** writes what holds in the data today as checks for newer data. Numbers that are never negative get `min: 0`, as a warning.
- **Broken lines in CSV files** are reported, with their line number. A line with too many fields is left out; one with too few is kept as a
  row, and its missing fields are read as empty. A second line of column names and a total below the data are left out and reported, too,
  and a quote that is never closed does not take the lines after it along.
- The report starts with an overview: findings by kind and by table, which filter the list. Totals and dates that hold are folded, and
  so are long lists; a list that is cut off says how many more there are.
- `values: ignore` in the links file leaves out a table, a column or a single finding.
- A key that a few rows share is recognised as the key all the same. The report says which rows share it, and still checks the links.
- Links to other rows of the same table through codes (`courses.prerequisite_code`).
- **A link and a running number** are recognised as a table's key: `(order_id, payment_sequential)`.
- **Lookups by name** (`products.category_name` and a table with one row for each `category_name`) are listed as possible links, with the values that
  are missing there.
- **More links are found by their names**: in one word (`customerid`, `deptno`), with the word for a key in front (`id_customer`), short
  (`txn_id`, `home_dept_id`), with letters that all columns of a table begin with (`c_custkey`), and in 27 languages (`kundennummer`,
  `cod_cliente`, `код_клиента`). Columns that say who (`author_id`, `created_by`, `assigned_to`, `manager_id`) are linked to the table of users
  or employees. See [How names are read](https://github.com/generaterealdata/relational-profiler/blob/main/docs/links.md#how-names-are-read).
- **Names in one word**, as PostgreSQL makes them of `OrderDate`, are understood by every check: `orderdate`, `unitprice` and `companyname`
  are read like `order_date`, `unit_price` and `company_name`, so totals, dates, rules and duplicates are found there, too.
- Links by numbers that cannot match by chance, whatever the column is called: customer numbers of eight digits, numbers with leading zeros,
  and days written as numbers (`20250314`) in a calendar.
- **A file for each month or year** (`orders_2025-01.csv`, `customers_2024.csv`): such parts and versions of one table are recognised. They
  are not linked with each other, order lines of February go with the orders of February, and a payment for an order of the month before
  is not called broken. The report says how to have them read as one table, or compared. See
  [Keys and links](https://github.com/generaterealdata/relational-profiler/blob/main/docs/links.md#files-that-are-parts-or-versions-of-one-table).

### Changed

- **Faster**: a folder with 60 tables takes about half the time. A file with 300 columns and 5,000 rows, which ran out of memory before,
  takes about ten seconds on a laptop, and an export with 118 columns and 300,000 rows about 35 seconds. The search for duplicates among a
  million people takes about ten seconds, before ten minutes, and the documentation of a schema with 300 empty tables a third of the time.
- **Larger tables**: 30 million rows are read in full in about four minutes, before in nine, and ten million from a Parquet file in 40 seconds,
  before in two and a half minutes. 100 million rows took half an hour on a laptop with 2.1 GB of free memory. Before, that ended with a message
  that the memory is not enough. See
  [Large files](https://github.com/generaterealdata/relational-profiler/blob/main/docs/large-files.md).
- Files in a sub-folder that have different columns are tables of their own (`raw/customers.csv`, `raw/orders.csv`). Before, they were read
  as one table with the columns of all of them. Files with the same columns are still one table. Zip files are read by the same rules.
- `NA` is read as empty in text columns too, except among short codes, where it can be Namibia.
- A column of numbers or dates with a few other values (`12 kg`, `next week`, `31/02/2025`) is read as numbers or dates, and the others are
  reported, in files, DataFrames, SQLite, DuckDB, Parquet and SQL dumps alike. Before, it became text. On a database server the column stays text,
  and the report says so. A wrong value does not count as missing: `never_empty` passes, your own conditions do not judge it, and a
  total that it belongs to is not checked. Where words among numbers may be meant (`XL` among sizes), the column stays text and says why.
- **Values that no calendar has**: `infinity` is read as `9999-12-31`, and NaN and MySQL's `0000-00-00` as empty, each with a note. Years after
  9999 and infinite numbers are reported, and left out of averages and charts. An open end date is no broken link to a calendar.
- **SQLite files that were filled from a text file**, with text in every column and nothing but `''` in an empty cell, are read like that file:
  such cells are empty, and numbers are numbers.
- A blank text in a key column is a row without a value. Before, it was a broken link. Where the database declares the link, it still is one.
- **A table that is not part of the data** leads to no false links any more. The `customer_id` of `customer_addresses`, different in every row, was
  taken for the list of all customers, and the customers without an address for broken links.
- `--fail-on not-checked` also fails when a file or table could not be read.
- Conditions (`--where`, and `where` and `sql` in your own checks) can compare a key with a number: `order_id > 1000`. That was an error
  before, because keys are kept as text. They can also name their table: `orders.total > 0`.
- **The SQL that is shown for your own conditions** is written for your database: with its quotes, its way to write a day, and so that it lists
  exactly the rows that were counted. Before, it was the condition as you wrote it, which could fail there or list other rows.
- A rare misspelling counts as sure when a letter is missing, doubled or swapped. Another letter can make another word (`Shirts` and
  `Skirts`), so it is listed as possible, unless a second column settles it: all other orders to that address have `Germany`, this one
  has `Gertany`.
- Fewer false links: columns that can mean something else (`orders.items` for how many, `seat_number`, `lead_time`, `head_count`) are
  no longer linked by their numbers alone, nor are columns that only count the rows (`sr_no`). Words that look alike (`contact_id` and
  `contracts`) are possible links at most, and so is one to a summary with a row for each store and day (`daily_store_sales`), where the last
  days are often still missing. Links of two or more columns that fit by chance are gone, and at most five possible links are listed for one
  column.
- When several tables have the values of a column, the one that is called so is the parent (`items` for `item_id`). Before, a larger
  one such as `order_items` could be taken, which hid the broken links.
- A date in the name of a file (`customers_2025.csv`) no longer hides what the table is about.
- Names of people are recognised as personal data by the values, whatever the column is called (`buyer`, `created_by`, `Kunde`), and
  `--mask-pii` hides them. Before, the column had to be called something like `patient_name`. Columns called after something else, such as
  `city` or `product`, are left alone.
- Possible duplicates are found in a file with any name (`export.csv` with a name and an e-mail address), and in tables of suppliers, shops,
  hotels or schools whose name column is just called `name`. The shops of a chain, with one phone number for all of them, are not reported.
- Names are compared better: "Acme Ltd" and "ACME Limited" are the same, "Anna Berg" and "Anna Maria Berg" are when an e-mail address or a
  phone number agrees, and names can be written in any alphabet. When a row names several people, the one whose e-mail address or phone
  number is in the row is compared; of a company and its owner or contact person, the company.
- Words for "not known" (`unknown`, `n/a`, `tbd`) are left out when the tool looks for rules such as "a postal code decides the city". They
  could hide the wrong postal codes next to them.
- An order of dates that more than a quarter of the rows break is only a note, and one date or one amount in all rows is no longer
  taken for an order or a total.
- A folder with the outputs of this tool is not read as data.
- JSON schema 1.1: new fields only, see
  [JSON output](https://github.com/generaterealdata/relational-profiler/blob/main/docs/json-schema.md). A report of 0.1.x still works as a baseline.

### Fixed

- Files with more than 1,000 columns could not be read.
- A key called `customerid` whose numbers are written like `42.0`, as pandas does it, was not linked. `customer_id` was.
- A CSV or Excel file with a column called `rowid` stopped the run.
- Where the key of every table is called `id`, the links of tables such as `user_roles` to `roles` were missed.
- A column such as `departments.manager_id` or `tickets.previous_status_id` could be linked to its own table, with warnings about rows that go
  in a circle. So could a column that is called like its own table.
- Times without an end (`infinity`, `9999-12-31 23:59:59`), years after 9999 and days before the year 1 could stop the run or leave out the
  table, in files as well as in databases. NaN among numbers stopped `explore`.
- Columns called like a word of SQL (`transaction`, `set`) had no quotes in the SQL of the report, so it failed.
- The smallest and the largest of whole numbers with 16 digits or more could be wrong.
- On numbers that a database keeps as text, `compare` compared letters, `between` refused decimals, and its SQL listed no rows for whole numbers.
- On PostgreSQL, the SQL for a link between a key that is a number and one that is text failed.
- On MySQL, MariaDB and SQL Server, the SQL for `one_of`, `matches`, `unique` and `compare` left out rows that differ only in capitals.
- With `--sample`, a column that is different in the rows that were read, but not in the whole table, was taken for its key.
- A SQLite table with a million rows and a blank date could not be read with DuckDB 2.
- Not read, or read wrongly: PostgreSQL databases without an encoding, its `CHAR(n)` (the spaces at the end hid links) and the time `24:00`; MySQL's
  `BIT(1)` and `TIME` of more than a day; ENUM columns in DuckDB files; generated columns in SQLite; categories, periods and intervals in pandas.
- `--orphans-out` wrote the rows of several tables into one file when their names are in another alphabet than the Latin one.
- Text in a SQLite file that is not UTF-8 stopped the run. It is read as Windows-1252 now, with a warning.
- A CSV file whose last line has too many values was read as an empty table.
- One CSV file in a sub-folder that is not UTF-8 made the whole sub-folder unreadable.
- In a DuckDB file with several schemas, the SQL of the report left out the schema.
- On servers that compare text without regard to case, totals and dates along such a link missed rows whose key was written differently.
- With `--sample` or `--quick`, a table on a server that had more rows than the server's own statistics said was read in part, but treated
  as if it had been read in full. That could show broken links that are none.
- Rows that were added to a PostgreSQL database during a run could look broken, because each table was read at its own moment. All
  tables are now read as they were at the start of the run.
- When the analysis of a PostgreSQL database took longer than two minutes, the server ended the session, and the run stopped at the end
  without a report. A session that a server or a firewall has ended is now opened again.
- A foreign table in PostgreSQL could not be read with `--sample-method random` or `--quick`.
- Columns with names that the tool uses in its own SQL (`n`, `key`, `v`, `k0`, `s_`) could give wrong examples or counts, or stop the run.
- When one side of a comparison did not run a check (`--quick`, `--no-rules`), its problems were listed as fixed. They are left out now.
- "P. Moss" and "Peter Moss" at the same address were listed as possible duplicates, "J. Smith" and "John Smith" were not. An initial
  now always needs more than the address.
- The houses of one owner, the books of one author, the comments of one reader, the people in a log, or a player in several seasons could be
  reported as the same person entered more than once, and so could two people with the same first name, short surnames and one phone number.
- With many thousands of possible duplicates the run took minutes or hours. `summary.duplicate_groups` in the JSON counted at most 20 for each
  table, and the SQL of a finding listed possible ones among the certain ones.
- Example rows with the same place in the order could differ from run to run.
- A share just above 0% or just below 100% was shown as 0% or 100%.
- Whole numbers in a pandas DataFrame column with gaps were shown as decimals.
- In a large table, one value that comes very often, such as `none`, could keep a column with names of people from being recognised.

## [0.1.1] - 2026-12-25

### Added

- **Dates kept as text** are read as dates in SQLite, DuckDB, Parquet, SQL dumps, DataFrames and database servers, by the
  same rules as in CSV files, so that the date checks cover them. The report says that the column is stored as text, and its
  SQL runs on the original data. Your own conditions still see the text.
- **Names of people** in columns such as `doctor_name`, `patient_name` or `driver_name` are recognised in any table, and
  hidden by `--mask-pii`.
- **Totals**: common pairs such as `total` and `amount`, `total` and `price`, or `grand_total` and `subtotal` are found on their
  own when the numbers clearly agree.
- A column that is mostly dates, with a few values that are not, gets a note that says how many.
- **Dates as keys**: a calendar or a table with one row per day gets its date as key. Other dates are linked to calendars only; a
  daily summary such as `daily_sales` is listed as a possible link at most.
- **Birth dates** are recognised by the column name however they are written (`03/04/1980`, `12-Mar-1980`, `19800312`, `0000-00-00`), and
  phone numbers in columns such as `phone1`, `phoneno`, `whatsapp` or `contact_no`, also as plain digits.

### Fixed

- Order numbers, ISBNs, ZIP+4 codes, part numbers, periods, time slots and dates kept as text are no longer taken for phone
  numbers, also not when duplicates are searched. Columns named `phone`, `mobile` and the like work as before.
- Clock times such as `10:30:00` and network card addresses are no longer taken for IP addresses.
- A day that does not exist, such as `31/02/2025`, in a CSV column of dates was read as empty without a word. The column now stays
  text, with a note.
- Times with a time zone and without seconds (`2025-12-31T10:00+02:00`) are read as times with every supported DuckDB version.
- The same customer or patient in many rows of a sales or appointments table is no longer reported as a possible duplicate. This is
  decided from the dates, amounts and links that differ between those rows, and the report says when a table was left out and why.
- Times with a time zone give the same report on every computer, compared in UTC. In a text column that mixes times with and
  without a zone, those without one are read as UTC.
- The SQL in the report lists exactly the rows that are counted, also when a date is compared with a time, and when a date check
  allows some days of difference.
- A declared primary key of dates was called "not unique and non-empty" although it was both.

A comparison of a 0.1.0 report with a 0.1.1 report lists columns with dates kept as text as retyped, once.

## [0.1.0] - 2026-12-23

First version. What it can do:

- **Find problems** (`profile`): keys and links between tables, found from the data and scored; rows that point to nothing;
  totals that do not add up; dates out of order; rules in the data and the rows that break them; possible duplicates;
  personal data; and your own checks. Each problem comes with the rows to fix and SQL that lists them.
- **See the data** (`explore`): charts and statistics for every column and across linked tables.
- **Document it** (`docs`): a page per table with search, diagrams and your own descriptions, as HTML or Markdown.
- **Compare two runs** (`compare`): new, fixed and grown problems, and changed tables, columns and links.
- **Inputs**: CSV, Parquet, JSON, Excel, zip, SQLite, DuckDB and SQL dumps; PostgreSQL, MySQL, MariaDB, SQL Server and
  Oracle, only read; pandas, Polars and Arrow tables.
- **Outputs**: HTML pages that open offline; for `profile` also JSON with a documented schema (1.0), Markdown, Mermaid, DBML, a
  data dictionary, and CSV files of the broken rows.
- **Large data**: samples whose links are still checked against every key, a `--quick` first look, and a memory limit.
- **Privacy**: nothing is sent anywhere. `--mask-pii` hides personal data and `--no-values` every value; passwords and keys are
  always hidden.
- **Links file** (`relational-profiler.yml`): confirm or reject links, name totals, dates and rules, and write checks.
- **For teams**: `--fail-on` with exit codes, a baseline for known problems, a GitHub Action, a pre-commit hook,
  `assert_clean()` for pytest, and results that show themselves in Jupyter.
- Python 3.10 to 3.14, DuckDB 1.5 or newer. Measured accuracy per check: `docs/accuracy.md`.
