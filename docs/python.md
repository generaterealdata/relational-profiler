# From Python and in notebooks

```python
from relational_profiler import profile

p = profile("data/", where={"orders": "status <> 'cancelled'"})
p.write_html("report.html")
p.problems   # plain dicts: kind, message (a plain sentence), table, link, rows
p.orphans    # one dict per broken link: rows, sample values, the rows' own keys, and the SQL that lists them
p.data       # everything, as in report.json
p.dbml()     # also: p.data_dictionary(), p.markdown(), p.mermaid(), p.to_json()
```

`profile()` takes a path or a database URL and the same settings as the command line, with underscores:
`sample=100_000`, `min_score=0.7`, `config="links.yml"` (or `config=False` for none), `auto_rules=False`,
`auto_duplicates=False`, `auto_values=False`, `mask_pii=True` to hide [personal values](personal-data.md), `include_values=False` to hide
every value, `quick=True` for a [quick look](large-files.md#a-quick-look), `rows_out="wrong_rows"` for the rows as CSV files,
`save_checks="checks.yml"` for [checks from the data](checks.md#checks-from-the-data). What can be there more than once is a list
(`totals=[...]`, `dates=[...]`, `checks=[...]`); one alone needs none: `totals="orders.total=order_items.line_total"`.
`progress=True` shows a progress line in a terminal or a notebook.

```python
from relational_profiler import explore, write_docs

explore("data/").write_html("explore.html")        # charts and statistics, see explore.md
write_docs("data/", "database-docs")               # one page per table, see documentation.md
write_docs("data/", "database-docs", format="markdown")
```

Both take the same options for reading the data. All three at once, as pages that link to each other:

```python
from relational_profiler import write_all

pages = write_all("data/", "pages")                # pages.report is the same as profile("data/")
```

## Compare

```python
from relational_profiler import compare

c = compare("last_month/", "this_month/")          # folders, files, database URLs, DataFrames, or two report.json files
c.write_html("changes.html")
c.data["rows"]                                     # per table: added, removed, changed, and which columns
c.failures(fail_on=["rows"])                       # one plain sentence per difference; empty when the data is the same
```

See [Compare](compare.md).

## In a notebook

The last line of a cell shows a summary: the main counts and what needs attention. `show()` puts the whole page into the
notebook, with working links and charts.

```python
p = profile("data/")
p                      # the summary
p.show()               # the whole report; show(height=900) for a taller one
explore("data/").show()
```

[example.ipynb](example.ipynb) shows this on the demo data. The page sits in a frame of its own, so its styles do not touch the
notebook, and nothing has to be installed besides Jupyter itself. The page is stored in the notebook file: clear the output
before you share a notebook that shows your own data. Notebooks that Jupyter does not trust yet, such as a downloaded one,
show the frame after the cell has been run.

Checked in JupyterLab 4.7, in its light and dark theme. VS Code and Google Colab use the same kernel but were not checked.

## DataFrames

DataFrames are profiled the same way, by table name: pandas or Polars DataFrames, or Arrow tables. A pandas index
with a name becomes a column. Your objects are only read. Tested from pandas 1.5, Polars 0.20 and pyarrow 14 on.

```python
p = profile({"customers": customers_df, "orders": orders_df})
```

A [links file](links-file.md) is used with DataFrames only when named with `config=`.

## Your own checks

The same [checks](checks.md) as in the links file, as a list; they are added to the ones there:

```python
p = profile("data/", checks=[
    {"never_empty": "orders.customer_id"},
    {"between": "order_items.quantity", "min": 1, "allow": "1%"},
])
p.failures(fail_on=["checks"])   # one plain sentence per failed check
```

## In a test

For seed data or fixtures:

```python
from relational_profiler import profile

def test_seed_data_is_consistent():
    profile("tests/seed").assert_clean()
```

`assert_clean()` raises an `AssertionError` that lists every broken link in plain sentences, with the keys of the bad
rows. `assert_clean(fail_on=("orphans", "totals"))` also fails on totals that differ; it takes the same names as
[`--fail-on`](options.md#failing-a-run).
