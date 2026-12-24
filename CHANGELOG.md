# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/).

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
