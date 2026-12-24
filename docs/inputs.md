# Inputs

```
relational-profiler profile path/to/folder --out report.html --json report.json
relational-profiler profile shop.sqlite --out report.html --mmd erd.mmd
```

With no output named, `report.html` is written to the current folder.

| Input | How it is read |
|---|---|
| a **folder** | each file is one table, named after the file; each sub-folder is one table holding every CSV (or Parquet) file under it, and partition folders such as `year=2025/month=01` become columns |
| **CSV** (`.csv`, `.tsv`, also `.gz`) | needs a header row; the separator (comma, semicolon, tab, pipe) is detected; see "Text files" below for encodings and values |
| **Parquet** | types as stored |
| **JSON** (`.json`), **JSON Lines** (`.jsonl`, `.ndjson`), also `.gz` | an array of objects is a table; an object of arrays is one table per key; nested objects become columns (`customer.address.city`); arrays of objects become child tables linked to their parent row |
| **Excel** (`.xlsx`) | one table per sheet, the first row holds the column names; formulas are read as their last computed values; needs `pip install "relational-profiler[excel]"` |
| **zip** | every CSV or Parquet file inside is a table |
| **SQLite** | read with Python's own `sqlite3` module; declared primary and foreign keys are shown as declared and checked |
| **DuckDB** (`.duckdb`) | opened read-only; declared keys are read |
| **SQL dump** (`.sql`, `.sql.gz`) | `CREATE TABLE` and `INSERT` statements (MySQL, PostgreSQL `pg_dump` including `COPY`, SQLite); declared keys are read from the `CREATE TABLE` and `ALTER TABLE` statements. Nothing in the file is run. In a folder, all `.sql` files together are one dump |
| **PostgreSQL, MySQL, MariaDB, SQL Server, Oracle** | a URL: see [Databases](databases.md) |
| **DataFrames** | from Python: pandas or Polars DataFrames, Arrow tables: see [Python](python.md) |

Files that cannot be read are listed in the report with the reason; they do not stop the run. In a folder, files
and folders whose names start with `.` or `_`, tool folders such as `node_modules` and `venv`, and README,
LICENSE and Markdown files are passed over. Views are listed but not profiled.

## A schema without data

A SQL file with only `CREATE TABLE` statements, or a database whose tables are all empty, still gives a report: tables,
columns, declared types, keys, links and the diagram. The report says at the top that only the structure could be read, and
every check says "not checked: no rows", never "none found". `--fail-on not-checked` fails such a run.

A single empty table in a database with data is a note; links from it say "not checked: no rows" too.

## IDs stay text

ID-like columns are read as text: `id`, `*_id`, `code`, `sku`, `zip`, `postcode` and the like, and any column
whose values have leading zeros. So `00123` stays `00123`. Reading them as numbers creates false links and misses
real ones.

IDs written like `42.0` (pandas and Excel do this when a column of whole numbers has gaps) are read as `42`.

## Text files: how values are read

CSV, Excel and JSON do not say what type a column has, so it is worked out from **all** values of the column, never
from the first few and never by guessing. Whenever something is read in another way than it is written, the column
carries a note in the report that says so.

| Written | Read as |
|---|---|
| nothing, `N/A`, `#N/A`, `NULL`, `NaN`, `\N`, `-`, `--` | empty |
| `NA`, `None`, `nil` | empty, but only in a column whose other values are all numbers or dates (`NA` is also Namibia) |
| `1,234.50`, `$1,234.50` | a number |
| `1.234,50` | a number, when at least one value shows that the comma is the decimal sign |
| `31/12/2025`, `12/31/2025`, `31.12.2025` | a date, when at least one value of the column shows which part is the day. A column where no value shows it, or where values contradict each other, stays text, with a note |
| `2025/12/31` | a date |
| `2025-12-31T10:00:00+02:00` | a timestamp, compared in UTC; next to such values, a time without a zone counts as UTC too |

**Dates kept as text** in SQLite, DuckDB, Parquet, SQL dumps, DataFrames and database servers are read by the same rules when
every value is a valid date. The report then says "stored as text", and its SQL converts the text, so it runs on your data as
it is.

**Encodings.** UTF-8 with or without a byte-order mark, UTF-16 with one, and Windows-1252 (what Excel on Windows
writes as "CSV") are read; the report notes when a file was not UTF-8.

## Report title

The report is titled after the folder or file. For a folder called `csv`, `data`, `export`, `output` and the like,
the folder above it is used. `--name TEXT` sets another title.
