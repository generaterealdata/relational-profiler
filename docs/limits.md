# Limits of this version

**Guesses are guesses.** Link discovery, the rules search and the duplicates search are scored guesses. Check the
evidence before you rely on them; [Accuracy](accuracy.md) shows how often they were right in tests.

**Links**
- A real link whose name gives no hint and whose values are whole numbers is held back. The report lists it with the
  tables it fits, and one line in the [links file](links-file.md) accepts it.
- Links of more than one column are found from the data only by name (the child holds every column of the parent's key, under the
  same names); declared ones are always checked. A key that is not declared is looked for in up to four columns.
- A column whose name speaks of something else than its table (`parent_issue_id` in `tickets`) is a possible link at most, also when it does refer
  to rows of the same table.
- A summary with one row for each store and day can be taken for a parent table when its key is declared and its name does not say what it
  is (`store_figures`, not `daily_store_sales` or `store_stats`). Rows of days that are not filled in yet then count as broken. Reject such
  a link in the [links file](links-file.md).

**Checks**
- A rule with two or more deciding columns is not searched for.
- Tables with fewer than 30 rows, and tables read as a sample, are not searched for rules. Most rules between two tables need at
  least 50 rows.
- [Values that look wrong](values.md) are found by comparison with the rest of the column. When most of a column is wrong, nothing is said.
- Words are compared letter by letter. A wrong but regular value, such as a real city that is not the customer's, is only found
  when another column of the table gives it away.
- Duplicates are compared with their neighbours in several sort orders, not with every other row.

**Inputs**
- Views are listed but not profiled, and `docs` has no pages for them.
- CSV files need a line with the column names. When the first line holds data instead, the report says so, and the columns are called
  `column_1`, `column_2` and so on.
- JSON, Excel and SQL dump files are read in Python: fine for files of tens of megabytes, slow for gigabytes. Excel
  formulas are read as their last computed values.
- Dates stored as text on a database server are read as dates only when the whole table is read, not from a sample. In a
  column of a declared link, only dates written like `2025-12-31` are. For a few ways of writing a date the report offers no SQL.
- Numbers stored as text on a database server stay text. A few values among them that are no numbers are reported, but the column is not part of the
  totals and the checks of numbers.
- On MySQL, MariaDB and SQL Server, text in keys and links is compared the way the server does it: usually ignoring case,
  and often trailing spaces.
- A random sample on PostgreSQL, SQL Server and Oracle takes whole pages, so rows that sit together on disk come together;
  on MySQL and MariaDB it needs a whole-number primary key.
- SQL Server has no read-only session, and a database that keeps no row versions is read without locks: see
  [Databases](databases.md#sql-server).

**Outputs**
- `--rows-out` and `--orphans-out` write the rows of files as the profiler read them: numbers are written as numbers (`46.20` becomes
  `46.2`) and dates as `2025-12-31`; IDs and codes are text and stay exactly as they were. `--rows-out` writes at most 100,000 rows into
  one file, and for an SQL dump only the possible duplicates and the rows that break your own checks.
- The figures across tables in `explore` leave out tables that were read as a sample.
- `docs` describes tables, columns, keys and links. It does not list indexes, triggers, procedures or CHECK constraints.
- `show()` in a notebook was checked in JupyterLab only.

**Size**
- Very large inputs need time, memory and temporary disk space: see [Large files](large-files.md).
- `docs` writes HTML and Markdown. There is no Word or PDF output.

## Scope: this tool describes data; it will not generate data

relational-profiler reads data and reports on it. It does not generate rows, and it does not make masked copies or subsets of
your data; it can hide values in its own reports ([personal data](personal-data.md)). Ideas for better checks and clearer
reports are very welcome; for making data, other tools are the better place.

It sends nothing anywhere: no telemetry, no network calls except to the database you name. The report loads nothing
from outside; its only outside links are the credit, the tips and the "What is this?" links to the maker's website.
