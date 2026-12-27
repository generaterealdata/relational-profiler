# Inputs

```
relational-profiler profile path/to/folder --out report.html --json report.json
relational-profiler profile shop.sqlite --out report.html --mmd erd.mmd
```

With no output named, `report.html` is written to the current folder.

| Input | How it is read |
|---|---|
| a **folder** | each file is one table, named after the file. Files in a sub-folder with the same columns are one table: see [below](#folders-in-folders) |
| **CSV** (`.csv`, `.tsv`, also `.gz`) | needs a header row; the separator (comma, semicolon, tab, pipe) is detected; see "Text files" below for encodings and values |
| **Parquet** | types as stored |
| **JSON** (`.json`), **JSON Lines** (`.jsonl`, `.ndjson`), also `.gz` | an array of objects is a table; an object of arrays is one table per key; nested objects become columns (`customer.address.city`); arrays of objects become child tables linked to their parent row |
| **Excel** (`.xlsx`) | one table per sheet, the first row holds the column names; formulas are read as their last computed values; needs `pip install "relational-profiler[excel]"` |
| **zip** | the CSV and Parquet files inside are read like the folder that they come from |
| **SQLite** | read with Python's own `sqlite3` module; declared primary and foreign keys are shown as declared and checked |
| **DuckDB** (`.duckdb`) | opened read-only; declared keys are read |
| **SQL dump** (`.sql`, `.sql.gz`) | `CREATE TABLE` and `INSERT` statements (MySQL, PostgreSQL `pg_dump` including `COPY`, SQLite); declared keys are read from the `CREATE TABLE` and `ALTER TABLE` statements. Nothing in the file is run. In a folder, all `.sql` files together are one dump |
| **PostgreSQL, MySQL, MariaDB, SQL Server, Oracle** | a URL: see [Databases](databases.md) |
| **DataFrames** | from Python: pandas or Polars DataFrames, Arrow tables: see [Python](python.md) |

Files that cannot be read are listed in the report with the reason; they do not stop the run. In a folder, hidden files
and folders (their names start with `.`), folders whose names start with `_`, tool folders such as `node_modules` and
`venv`, and README, LICENSE and Markdown files are passed over. Views are listed but not profiled.

## Folders in folders

Sub-folders are read too, at any depth:

- **Files with the same columns are one table**, named after their folder: `orders/2025-01.csv` and `orders/2025-02.csv` are the table
  `orders`. A column that only the newer files have is empty for the others. Partition folders such as `year=2025/month=01` become columns.
- **Files with different columns are tables of their own**: `raw/customers.csv` and `raw/orders.csv` are `customers` and `orders`. When two
  folders have a file of the same name, the folder comes first: `2024_orders` and `2025_orders`.
- A folder name that says nothing about its files (`raw`, `data`, `2025`) is not used for a table when the files have a better one:
  `raw/orders_01.csv` and `raw/orders_02.csv` are `orders`.

Only CSV and Parquet files are read there. The report lists what was left out: files of other formats, empty files, and files that are
there twice, as CSV and as Parquet.

Files directly in the folder are never put together. A file for each month there is a table for each month: see
[parts and versions of one table](links.md#files-that-are-parts-or-versions-of-one-table).

## A schema without data

A SQL file with only `CREATE TABLE` statements, or a database whose tables are all empty, still gives a report: tables,
columns, declared types, keys, links and the diagram. The report says at the top that only the structure could be read, and
every check says "not checked: no rows", never "none found". `--fail-on not-checked` fails such a run.

A single empty table in a database with data is a note; links from it say "not checked: no rows" too.

## IDs stay text

ID-like columns are read as text: `id`, `*_id`, `code`, `sku`, `zip`, `postcode` and the like, and any column
whose values have leading zeros. So `00123` stays `00123`. Reading them as numbers creates false links and misses
real ones. Your own conditions can still treat an ID as the number that it is: `order_id > 1000`.

IDs written like `42.0` (pandas and Excel do this when a column of whole numbers has gaps) are read as `42`.

## Text files: how values are read

CSV, Excel and JSON do not say what type a column has, so it is worked out from **all** values of the column, never
from the first few and never by guessing. Whenever something is read in another way than it is written, the column
carries a note in the report that says so.

| Written | Read as |
|---|---|
| nothing, `N/A`, `#N/A`, `NULL`, `NaN`, `\N`, `-`, `--` | empty |
| `NA` | empty, except among short codes such as countries or regions, where `NA` is Namibia or North America |
| `None`, `nil` | empty in a column whose other values are all numbers or dates; a word like any other in a column of text |
| `1,234.50`, `$1,234.50` | a number |
| `1.234,50` | a number, when at least one value shows that the comma is the decimal sign |
| `31/12/2025`, `12/31/2025`, `31.12.2025` | a date, when at least one value of the column shows which part is the day. A column where no value shows it, or where values contradict each other, stays text, with a note |
| `2025/12/31` | a date |
| `2025-12-31T10:00:00+02:00` | a timestamp, compared in UTC; next to such values, a time without a zone counts as UTC too |
| `infinity` in a column of dates | "no end", read as `9999-12-31`; `-infinity` is `0001-01-01` |
| `0000-00-00` in a column of dates | no date, so empty |

**Dates kept as text** in SQLite, DuckDB, Parquet, SQL dumps, DataFrames and database servers are read by the same rules when
every value is a valid date. The report then says "stored as text", and its SQL converts the text, so it runs on your data as
it is.

**Numbers kept as text** in SQLite, DuckDB, Parquet, SQL dumps and DataFrames are read as numbers in two cases: when a few of the values are none
(`35 EUR` among 2,551 amounts), and when the name of the column says that it holds amounts (`amount`, `price`, `quantity`). IDs, codes, sizes and
versions stay text. So does a column whose text your own conditions ask for (`amount LIKE '%EUR'`), and the report says so when it has such values.

**SQLite files that were filled from a text file** hold text in every column, with `''` where a cell was empty. Such tables are read like the text
file: blank cells are empty, and columns of numbers and dates are read as such. The SQL in the report is written for the text that is there.

**Broken lines.** A line with too few fields is kept as a row, and its missing fields are read as empty. A line with too many fields is left
out, and so are a second line with column names and a line such as `Total;;1234` below the data. A quote that is opened and never closed
does not take the lines after it along. The report says what was left out or filled up, and the rest of the file is read. See
[Broken lines in a CSV file](values.md#broken-lines-in-a-csv-file).

**A few wrong values** in a column of numbers or dates, such as `12 kg`, `next week` or `31/02/2025`, do not turn the whole column into text.
They are reported as [values that look wrong](values.md), and the others are read as numbers or dates. Words that may be meant, such as `XL`
among sizes, do: such a column stays text, with a note that says how many of its values are numbers.

**Encodings.** UTF-8 with or without a byte-order mark, UTF-16 with one, and Windows-1252 (what Excel on Windows
writes as "CSV") are read, also next to each other in one folder; the report notes when a file was not UTF-8.

## Report title

The report is titled after the folder or file. For a folder called `csv`, `data`, `export`, `output` and the like,
the folder above it is used. `--name TEXT` sets another title.
