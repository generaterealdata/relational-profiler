# Contributing

Thank you for helping. Bug reports with a small example are the most useful thing you can send: a few CSV files with made-up rows,
or the JSON report written with `--no-values`. Please never attach real data. Security problems: see [SECURITY.md](SECURITY.md).

Before you start on a feature, please read the scope in the README: relational-profiler describes data. It does not generate
data or make masked copies of it, sends nothing anywhere and downloads nothing while it runs. We would like to keep it that
way; if you are not sure whether an idea fits, open an issue first and ask.

## Set up

Python 3.10 or newer.

```
python -m venv .venv
.venv/bin/python -m pip install -e ".[test,postgres,mysql,excel]"      # Windows: .venv\Scripts\python.exe
```

`[test]` brings pytest, jsonschema, and pandas, Polars, pyarrow and openpyxl (only to test DataFrames and Excel
input; the package never needs them).

## Run the tests

```
python -m pytest
```

The tests without a database server take about 15 minutes on a laptop. While you work, run only the file that belongs to your change
(`python -m pytest tests/test_totals.py`). Tests that need a running PostgreSQL, MySQL or MariaDB server
(`tests/test_databases.py`, `tests/test_sampling.py`), SQL Server (`tests/test_sqlserver.py`) or Oracle
(`tests/test_oracle.py`) are skipped with a message when no server is available. CI
runs them against service containers and sets `RP_TEST_REQUIRE_SERVERS=1`, so a missing server fails instead.

Most people install the package without a database driver, and an environment that has the drivers hides mistakes that only
they would see. So before you send a change, run the whole suite once more in a second environment that has only `[test]`,
like the CI job `test`:

```
python -m venv venv/plain
venv/plain/bin/python -m pip install -e ".[test]"      # Windows: venv\plain\Scripts\python.exe
venv/plain/bin/python -m pytest
```

The rules for tests:

- every finding the profiler can report has a planted case that it must find, and a trap (a pattern that looks
  similar but is fine) that it must not report;
- a new rule must give no wrong finding on the three public sample databases (see below);
- the password of a database URL must never appear in any output, error message or traceback
  (`tests/test_databases.py` checks this for every output).

### Database servers for the tests

The tests read the admin URLs from environment variables, and make and remove databases and users of their own. With Docker:

```
docker run -d -p 55432:5432 -e POSTGRES_PASSWORD=test postgres:17
docker run -d -p 53306:3306 -e MYSQL_ROOT_PASSWORD=test mysql:8.4
docker run -d -p 53307:3306 -e MARIADB_ROOT_PASSWORD=test mariadb:11.4
docker run -d -p 51433:1433 -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD=Test-1234 mcr.microsoft.com/mssql/server:2022-latest
docker run -d -p 51521:1521 -e ORACLE_PASSWORD=test gvenzl/oracle-free:23-slim-faststart
export RP_TEST_POSTGRES_URL=postgresql://postgres:test@127.0.0.1:55432/postgres
export RP_TEST_MYSQL_URL=mysql://root:test@127.0.0.1:53306/
export RP_TEST_MARIADB_URL=mysql://root:test@127.0.0.1:53307/
export RP_TEST_SQLSERVER_URL=sqlserver://sa:Test-1234@127.0.0.1:51433/master
export RP_TEST_ORACLE_URL=oracle://system:test@127.0.0.1:51521/FREEPDB1
```

On Windows without Docker, `scripts/test_servers.py` runs portable servers from the official Windows ZIP archives
(PostgreSQL 17 from the EnterpriseDB binaries that postgresql.org links to, MySQL 8.4 from dev.mysql.com,
MariaDB 11.4 from archive.mariadb.org; check each archive against its published checksum before unpacking).
Unpack them under `dbservers/postgresql/`, `dbservers/mysql/` and `dbservers/mariadb/` (the folder is
git-ignored), then:

```
python scripts/test_servers.py start      # set up on first use, start on 127.0.0.1, write dbservers/test-urls.json
python scripts/test_servers.py stop
```

Nothing is installed and no Windows service is created; deleting `dbservers/` removes everything.

### Other Python versions

CI runs Python 3.10 to 3.14 on Linux, and 3.10 and 3.14 on Windows and macOS. To try another version locally
without installing it system-wide on Windows, the official Python packages on nuget.org (`python.3.10.11.nupkg`,
`python.3.12.10.nupkg`) are plain zip files: unpack one into a git-ignored folder such as `pythons/`, check its
SHA-512 against nuget.org's published hash, and make a venv from its `tools/python.exe`.

Note: on Python 3.10 pip installs DuckDB 1.5, which is older than the DuckDB 2.x of newer Pythons; both must pass.

The lowest versions in `pyproject.toml` are tested too: the CI job `lowest` installs exactly those, and the jobs `sqlserver`
and `oracle` have one entry each for the lowest version of their driver. To do the same here, in a new environment with
Python 3.10 (numpy 1 is what pandas 1.5 needs):

```
python -m pip install uv
uv pip install --resolution lowest-direct -e ".[test,postgres,mysql,sqlserver,oracle,excel]" "numpy==1.26.4"
```

## The real-data check

```
python scripts/real_data_check.py          # as SQLite files, with their declared keys
python scripts/real_data_check.py --csv    # exported to CSV: every link must be found from the data
```

It needs Chinook, Northwind and Sakila in `realdata/` (git-ignored; the script's docstring says where to download
them and under which licences). It prints every finding and every link. A new rule or check must add no wrong
finding there.

## The accuracy bench

```
python scripts/test_bench.py                                  # development datasets
python scripts/test_bench.py --held-out                       # datasets kept aside: totals only
python scripts/test_bench.py chinook --level messy --seeds 1 --details
python scripts/test_bench.py --table                          # the saved results as Markdown, for docs/accuracy.md
```

It plants errors in copies of real datasets and measures precision and recall per check. Fix general causes only: never
add a rule for one dataset, and never open the held-out datasets to see what went wrong. Run it after any change to a
check. The datasets go into `realdata/`; where they come from is listed in `docs/accuracy.md`.

## Planted mistakes, one at a time

```
python scripts/planted_errors.py                   # about 4 minutes; 1/3, 2/3 and 3/3 can run at the same time
python scripts/planted_errors.py negative_price    # one of them, with everything the report says
```

It plants 60 kinds of mistakes into a small made-up shop and looks for the line in the report that names each one. The shop without a mistake
must give no finding. After a change, the kinds listed as found in `docs/accuracy.md` must still be found.

## Large files

```
python scripts/scale_bench.py 10                     # 10 million rows as CSV: time, peak memory, and whether the answers are right
python scripts/scale_bench.py 100 --parquet --sample 1000000
python scripts/scale_bench.py 100 --parquet --clean  # delete the files
```

## The demo data

`src/relational_profiler/demo_data/` is written by `scripts/make_demo_data.py` (deterministic). After changing
the script, run it and update `demo_data/README.txt`, which lists every planted problem; `tests/test_demo.py`
checks that the profiler finds each one and that the files are up to date.

## The example notebook

`python scripts/make_example_notebook.py` writes and runs `docs/example.ipynb` (needs nbclient, ipykernel and pandas).

## How the code is laid out

| File | What it does |
|---|---|
| `loader.py` | reads folders, CSV / Parquet, SQLite and DataFrames into an in-memory DuckDB; decides column types |
| `messy.py` | how values are written in text files: words for empty, separators, day/month dates |
| `filelines.py` | lines of a file that are no rows: titles, repeated names, totals, broken lines |
| `filesource.py`, `whole.py` | key lookups in the whole file, for tables read as a sample; questions to the whole table, such as whether a column is its key |
| `sqlitetext.py` | SQLite tables that were filled from a text file |
| `formats.py` | JSON, JSON Lines, Excel, SQL dumps and DuckDB files |
| `folders.py` | which tables a sub-folder or a zip file holds |
| `dbsource.py`, `servers.py` | databases: read-only sessions, sizes, sampling, server-side lookups, password redaction |
| `sqlserver.py`, `oracle.py` | what is different for SQL Server and Oracle |
| `columns.py` | per-column profiles (empty values, different values, ranges, top values) |
| `firstnames.py` | usual first names, to recognise a column with the names of people |
| `pii.py` | finds personal data, and passwords and keys; which values are not shown (`--mask-pii`, `--no-values`) |
| `keys.py`, `names.py` | finding keys and links, with scores, and what holds a link back; words in names |
| `datekeys.py` | dates as keys: calendars and tables with one row per day |
| `numberkeys.py` | numbers that cannot match by chance: far apart, with leading zeros, or days of a calendar |
| `roles.py` | columns that say who, or name a role: `author_id`, `created_by`, `manager_id`, `parent_post_id` |
| `composite.py` | keys and links of more than one column |
| `parts.py` | tables that are parts or versions of one table, such as a file for each month |
| `health.py` | orphan rows, one or many, coverage, cycles, the SQL that lists bad rows |
| `totals.py`, `totalforms.py`, `totalwhy.py` | the totals check; totals of several columns, counts and averages; why a total is off |
| `datechecks.py` | date order checks |
| `rules.py`, `limits.py`, `relations.py` | rules in the data; overlapping periods and limits inside a row; rules between two tables |
| `values.py`, `rowchecks.py` | values that look wrong; whole rows that do, such as copies |
| `duplicates.py` | the same person or company entered more than once |
| `session.py` | opens the data and finds keys and links: the part that `profile`, `explore` and `docs` share |
| `progress.py` | the progress line |
| `checks.py`, `conditions.py`, `sqltext.py` | your own checks; the conditions in them; SQL written in the words of the source database |
| `result.py` | runs everything and builds the result dict (the JSON report); `Profile` |
| `statistics.py`, `statistics_html.py`, `charts.py` | `explore`: the figures, the page, the SVG charts |
| `dbdocs.py`, `dbdocs_html.py`, `dbdocs_md.py`, `descriptions.py` | `docs`: the folder, the HTML pages, the Markdown files, the descriptions file |
| `notebook.py` | how results look in Jupyter |
| `page.py` | the frame and styles that every HTML page shares |
| `html_report.py`, `markdown.py`, `erd.py`, `exports.py` | the outputs: HTML, Markdown, diagrams, DBML and data dictionary |
| `diff.py`, `rowdiff.py` | what changed between two results, and between the rows of two copies of the data |
| `rowsout.py`, `savechecks.py`, `allpages.py` | `--rows-out`, `--save-checks` and `all` |
| `brand.py` | every link to the maker's website, in one place |
| `util.py` | small helpers that the modules share |
| `config.py` | the links file |
| `cli.py` | the command line |
| `schema/report.schema.json` | the JSON schema (documented in `docs/json-schema.md`) |

Every renderer reads the one result dict, so a new finding is added to `result.py` and the schema first, then
shown by the renderers. Within a 1.x schema version fields are only added; describe a new one in
`docs/json-schema.md`.

## Style

- Plain words in every message and report: say what was found and what to do, without hype.
- No new run-time dependency without a very good reason; optional libraries go into an extra, with their licence
  in `NOTICE`.
- Nothing may be downloaded at run time (DuckDB extension auto-install and auto-load stay off).
- No data value appears in an output with `--no-values`, no personal value with `--mask-pii`, and no password or key ever.
  What is found must be the same with and without `--mask-pii`.
