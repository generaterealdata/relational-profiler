# relational-profiler documentation

**[Getting started](getting-started.md)**: install it, run it on your own files, read the report, fix the first problem.

What the tool does in one page: the [README](../README.md).

**Using it**

- [Inputs](inputs.md): folders, CSV, Parquet, JSON, Excel, zip, SQLite, DuckDB, SQL dumps; how types, dates and
  words for "empty" are read
- [Databases](databases.md): PostgreSQL, MySQL, MariaDB, SQL Server and Oracle, only read; sampling
- [Large files](large-files.md): sampling, memory, measured times
- [Options](options.md): every command, option and exit code
- [Python and notebooks](python.md): `profile()`, `explore()`, `write_docs()`, DataFrames, Jupyter, pytest
- [Charts and statistics](explore.md): the `explore` command
- [Documentation of a database](documentation.md): the `docs` command, as HTML pages or Markdown, and `all` for every page at once
- [The links file](links-file.md): `relational-profiler.yml`, for what the data alone cannot tell
- [Your own checks](checks.md): what must always be true of your data, written by you or taken from the data
- [CI](ci.md): GitHub Action, plain steps, pre-commit, baselines for data with known problems
- [What changed](compare.md): two versions of the data, row by row, or two reports

**What it checks**

- [Keys and links](links.md), and how to fix orphan rows
- [Totals](totals.md)
- [Dates out of order](dates.md)
- [Rules in the data](rules.md), inside a table and between tables
- [Values and rows that look wrong](values.md)
- [Possible duplicates](duplicates.md)
- [Personal data](personal-data.md), and how to hide it before you share a report

**How far to trust it**

- [Accuracy](accuracy.md): measured precision and recall per check, weak spots included
- [Limits of this version](limits.md)

**Reference**

- [JSON output](json-schema.md)
