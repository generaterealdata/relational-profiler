# relational-profiler

Understand a whole database, not one table at a time.

| Command | Use it to |
|---|---|
| `relational-profiler profile DATA` | **find problems**: rows that point to nothing, totals that do not add up, broken rules, personal data |
| `relational-profiler explore DATA` | **see the data**: charts and statistics, also across linked tables |
| `relational-profiler docs DATA` | **document it**: a page per table, with search, diagrams and your own descriptions |
| `relational-profiler compare OLD.json NEW.json` | **see what changed** between two runs |

**What goes in:** a folder of CSV, Parquet, JSON or Excel files, a zip file, SQLite, DuckDB or an SQL dump ([inputs]);
PostgreSQL, MySQL, MariaDB, SQL Server or Oracle ([databases]); pandas, Polars or Arrow tables ([Python]).

**What comes out:** HTML pages that open offline; for `profile` also JSON, Markdown, Mermaid, DBML and a data dictionary.

**Where it runs:** in a terminal, in Python, in a Jupyter notebook and in CI, always on your own machine. Nothing is sent
anywhere, and nothing is downloaded while it runs. A database is only read, never written to.

## Install and try it

```
pip install relational-profiler
relational-profiler demo --open
```

The demo writes the report, the charts and the documentation of a small shop, with problems planted on purpose, to
`./relational-profiler-demo`. **New to this? [Getting started]** goes from the install to your first fixed problem, step by
step. Python 3.10 or newer; it depends on [DuckDB](https://duckdb.org) and
[PyYAML](https://pyyaml.org). Extras: `[postgres]`, `[mysql]`, `[sqlserver]`, `[oracle]`, `[excel]`.

## Find problems

```
relational-profiler profile path/to/folder --open           # writes report.html and opens it
relational-profiler profile --url-env DATABASE_URL          # the variable holds postgresql://user:password@host/dbname
relational-profiler profile big.parquet --sample 1000000    # links are still checked against every key
```

![The report for the demo shop](https://raw.githubusercontent.com/generaterealdata/relational-profiler/main/docs/report-screenshot.png)

The [keys and links] between tables are found from the data itself, not only taken from what a database declares, each with
a score and the evidence. Then it looks for:

- **broken links**: rows whose value points at no parent row, listed by their own key, with a ready SQL query;
- **[totals]** that do not match the sum of their child rows, with the likely reason in plain words;
- **[dates]** out of order: an order before its customer signed up;
- **[rules]** inside the data and the rows that break them: a postal code that decides the city, contracts that overlap;
- **[duplicates]**: the same person or company entered more than once;
- **[personal data]**: columns that look like emails, phones, names or ID numbers. `--mask-pii` hides their values before you share
  a report; passwords and keys are always hidden;
- **[your own checks]**, written in a small [links file] beside the data, together with links that the data cannot tell.

## See the data

```
relational-profiler explore path/to/folder --open
```

![Figures across the linked tables of the demo shop](https://raw.githubusercontent.com/generaterealdata/relational-profiler/main/docs/explore-screenshot.png)

[Charts and statistics] for every column, which columns go together, how many orders a customer has, sales by product
category. No row is counted twice.

## Document it

```
relational-profiler docs --url-env DATABASE_URL --out-dir database-docs
relational-profiler docs schema.sql                         # CREATE TABLE statements are enough
relational-profiler docs DATA --format markdown             # pages for GitHub and GitLab, with a diagram
```

![The documentation of the demo shop](https://raw.githubusercontent.com/generaterealdata/relational-profiler/main/docs/docs-screenshot.png)

[Documentation] you can keep in git: the same database gives the same files, as HTML or Markdown. Declared links and links
found in the data are always told apart. Your descriptions live in a YAML file that is only ever added to.

## In Python and in a notebook

```python
from relational_profiler import explore, profile, write_docs

p = profile("data/")              # or profile({"customers": customers_df, "orders": orders_df})
p                                 # in a notebook: a summary; p.show() for the whole report
p.assert_clean()                  # in a test: fails with every broken link in plain sentences
explore("data/").write_html("explore.html")
write_docs("data/", "database-docs")
```

There is an [example notebook], and more under [Python].

## In CI

```yaml
- uses: actions/checkout@v4
- uses: generaterealdata/relational-profiler@v0.1.0
  with:
    path: data/
    fail-on: orphans,dates
```

or `relational-profiler profile data/ --fail-on orphans`, which ends with exit code 1 when something is found. `--baseline`
fails only on new problems. The action hides personal values, because the summary of a job can be public. There is a
pre-commit hook too: see [CI].

## How accurate is it?

Errors were planted in known places in real public datasets, written as CSV files so that no key is declared.

**On datasets kept aside while we improved the checks**

| Check | Right, of what is reported | Found, of what is there |
|---|---:|---:|
| Links between tables | 100% | 93.3% |
| Orphan rows | 100% | 100% |
| Totals | 100% | 100% |
| Dates out of order | 100% | 100% |
| Rules in the data | 100% | 70.5% |
| Possible duplicates | 100% | 83.3% |
| Personal data | 100% | 100% |

These numbers rest on few cases in places: only 30 dates out of order, for example. The results for every dataset, weak spots,
method and data sources: [Accuracy].

## Scope

This tool describes data; it does not generate data, and it does not make masked copies of your data. It can hide values in its
own reports. Ideas for better checks and clearer reports are very welcome.

There is no telemetry. Reports hold some values from your data (samples, keys of bad rows, personal data), and the JSON file
holds its path. Before you share one, use `--mask-pii` to hide [personal data], or `--no-values` to hide every value.

More: [all documentation], [options], [large files], [limits], [JSON output], [changelog], [contributing].

## Who makes it

relational-profiler is made by [GenerateRealData](https://www.generaterealdata.com/?ref=rp-readme), who make synthetic
data of every kind (SQL, NoSQL, graphs, documents and AI/ML training data). Pages carry a small credit line and, where they
fit, one or two tips with a link to that site (`--no-tips` removes the tips). If your data passes, you can say so in your own
README:

```markdown
[![Data checked with relational-profiler](https://img.shields.io/badge/data%20checked%20with-relational--profiler-0e6c8a)](https://www.generaterealdata.com/relational-profiler/?ref=rp-badge)
```

Licence: Apache-2.0. See [LICENSE](https://github.com/generaterealdata/relational-profiler/blob/main/LICENSE) and [NOTICE](https://github.com/generaterealdata/relational-profiler/blob/main/NOTICE).

[Getting started]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/getting-started.md
[inputs]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/inputs.md
[databases]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/databases.md
[Python]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/python.md
[keys and links]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/links.md
[totals]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/totals.md
[dates]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/dates.md
[rules]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/rules.md
[duplicates]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/duplicates.md
[personal data]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/personal-data.md
[your own checks]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/checks.md
[links file]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/links-file.md
[Charts and statistics]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/explore.md
[Documentation]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/documentation.md
[example notebook]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/example.ipynb
[CI]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/ci.md
[Accuracy]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/accuracy.md
[all documentation]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/README.md
[options]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/options.md
[large files]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/large-files.md
[limits]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/limits.md
[JSON output]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/json-schema.md
[changelog]: https://github.com/generaterealdata/relational-profiler/blob/main/CHANGELOG.md
[contributing]: https://github.com/generaterealdata/relational-profiler/blob/main/CONTRIBUTING.md
