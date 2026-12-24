# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/).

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
