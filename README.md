# relational-profiler

Check a whole database for broken links, wrong totals and duplicates. Free data profiler for CSV, Excel, SQLite, PostgreSQL,
MySQL, SQL Server and Oracle.

It shows you what looks wrong in the tables and between them: orders without a customer, totals that do not add up, dates in the
wrong order, people entered twice, values that cannot be right. You get a report that opens in your browser. It runs on your
computer, and never changes or uploads your data.

[![The report for the demo shop](https://raw.githubusercontent.com/generaterealdata/relational-profiler/main/docs/report-screenshot.png)](https://www.generaterealdata.com/relational-profiler/demo/)

[See the full example report](https://www.generaterealdata.com/relational-profiler/demo/) in your browser, without installing anything.

## Try it in one minute

You need [Python](https://www.python.org/downloads/) 3.10 or newer. Open a terminal (on Windows: PowerShell) and type:

```
pip install relational-profiler
relational-profiler demo --open
```

Your browser opens the page in the picture above: the report of a small example shop, with mistakes put in on purpose.

If the terminal does not know `pip` or `relational-profiler`, write it like this:

```
python -m pip install relational-profiler
python -m relational_profiler demo --open
```

[Getting started] explains every step more slowly, and helps when the install fails.

## Use it on your own data

### A folder of files

Put one file per table into a folder. The first line of each file holds the column names.

```
my_data/
    customers.csv
    orders.csv
    products.csv
```

Then type:

```
relational-profiler profile my_data/ --open
```

This writes `report.html` and opens it. The tool itself looks for the links between the tables, such as a customer number that
stands in both files.

If a table comes in several files, for example one for each month, put these into a folder of their own, such as `my_data/orders/`.
They are then read as one table. [More][folders in folders]

### One file

For example a SQLite database:

```
relational-profiler profile shop.sqlite --open
```

Excel needs an extra part. Each sheet is read as one table:

```
pip install "relational-profiler[excel]"
relational-profiler profile shop.xlsx --open
```

Parquet, JSON, zip and DuckDB files work too, and databases saved as an `.sql` file: see [all file types][inputs].

### A database

Install the extra part for your database, here PostgreSQL:

```
pip install "relational-profiler[postgres]"
```

Put the address of the database into a variable called `DATABASE_URL`. In Windows PowerShell:

```
$env:DATABASE_URL = 'postgresql://user:password@localhost:5432/shop'
```

On Mac and Linux:

```
export DATABASE_URL='postgresql://user:password@localhost:5432/shop'
```

Then:

```
relational-profiler profile --url-env DATABASE_URL --open
```

| Database | Install | Example address |
|---|---|---|
| PostgreSQL | `pip install "relational-profiler[postgres]"` | `postgresql://user:password@localhost:5432/shop` |
| MySQL, MariaDB | `pip install "relational-profiler[mysql]"` | `mysql://user:password@localhost:3306/shop` |
| SQL Server | `pip install "relational-profiler[sqlserver]"` | `sqlserver://user:password@localhost:1433/shop` |
| Oracle | `pip install "relational-profiler[oracle]"` | `oracle://user:password@localhost:1521/service` |

The tool only reads. To be safe, use a database user that may only read. If your password contains `@`, `/` or `#`, see
[Databases].

### Python and notebooks

```python
from relational_profiler import profile

report = profile("my_data/")
report.write_html("report.html")
```

In a Jupyter notebook, `report.show()` shows the report below the cell. Tables from pandas or Polars work too:

```python
import pandas as pd
from relational_profiler import profile

customers = pd.read_csv("my_data/customers.csv")
orders = pd.read_csv("my_data/orders.csv")

report = profile({"customers": customers, "orders": orders})
report.write_html("report.html")
```

More: [Python and notebooks][Python], and an [example notebook].

## How to read the report

Start with the list "What needs attention". Each line begins with one of three words:

- **Problem**: something is broken.
- **Check**: something is probably wrong. Take a look.
- **Note**: good to know.

One line of the demo report says:

> order_items.order_id: 5 rows (1% of those with a value) have no match in orders.order_id; rows: order_items.item_id 501,
> 502, 503, 504, 505

In plain words: five order lines, numbers 501 to 505, belong to orders that do not exist.

What to do next:

1. Click "rows and SQL" at the end of the line to see the rows, and a database query that finds them. To get the wrong rows as
   files for Excel, add `--rows-out wrong_rows` to the command.
2. Find out why. Was the order deleted? Is one file older than the others?
3. Correct the data where it comes from, and run the command again. The line should be gone.

More about each kind of finding: [rows without a match][links], [totals], [dates], [rules], [duplicates], [values] and
[personal data].

## What else it can do

**Everything in one go.** The report, the charts and the description of your database (both below), linked with each other. Run it
again next month, and it also says what has changed. [More][all]

```
relational-profiler all my_data/ --open
```

**See your data as charts.** For every column, and across tables, such as sales by product category. [More][explore]

```
relational-profiler explore my_data/ --open
```

![Charts across the linked tables of the demo shop](https://raw.githubusercontent.com/generaterealdata/relational-profiler/main/docs/explore-screenshot.png)

**Describe your database.** One page per table, with a search, a diagram, and room for your own descriptions. [More][docs]

```
relational-profiler docs my_data/ --open
```

![The documentation of the demo shop](https://raw.githubusercontent.com/generaterealdata/relational-profiler/main/docs/docs-screenshot.png)

**See what changed** between two folders, files or databases: rows that were added, removed or changed, and problems that are new
or fixed. [More][compare]

```
relational-profiler compare last_month/ this_month/ --open
```

**Check newer data the same way.** The first line writes down what holds in your data today, the second checks other data against
it. [More][checks from the data]

```
relational-profiler profile my_data/ --save-checks checks.yml
relational-profiler profile newer_data/ --config checks.yml --open
```

## Common questions

**Is my data sent anywhere?** No. The tool connects only to a database that you name, and it does not track how you use it. The
reports open without internet.

**How do I hide personal data before I share a report?** Add `--mask-pii` to hide the values in columns that look like names,
e-mails, phone numbers and the like, or `--no-values` to hide every value. Look through the report before you send it.
[More][personal data]

**My file is big.** A few million rows are fine. For a first look, add `--quick`: it reads at most 100,000 rows of each table
and does fewer checks. [More][large files]

**It reports something that is fine, or a link between two tables is missing.** Say so once, in a small text file named
`relational-profiler.yml` in the same folder as your data:

```yaml
links:
  accept:   # these two belong together
    - orders.sales_rep_id -> employees
  reject:   # these two do not
    - order_items.quantity -> products.product_id
```

For a database, add `--config relational-profiler.yml` to the command. The same file can switch off other findings, and hold
[your own checks]. [More][links file]

## Check your data automatically

These run the checks for you, for example each time a file in a project changes, so that broken data is noticed early.

**GitHub Actions**: with these steps, the run fails when rows have no match (`orphans`) or dates are in the wrong order (`dates`).

```yaml
- uses: actions/checkout@v4
- uses: generaterealdata/relational-profiler@v0.2.0
  with:
    path: my_data/
    fail-on: orphans,dates
```

**pytest**: this test fails when rows have no match.

```python
from relational_profiler import profile

def test_my_data():
    profile("my_data/").assert_clean()
```

**pre-commit** checks the files before each commit. Setup, and how to begin with data that already has problems:
[Automatic checks][CI].

## How accurate is it?

We put mistakes into known places in real public datasets and counted what the tool found. These are the results on datasets
that we kept aside while improving it:

| Check | Reported and correct | Found, of all there were |
|---|---:|---:|
| Links between tables | 100% | 95.6% |
| Rows without a match | 100% | 100% |
| Totals | 100% | 100% |
| Dates in the wrong order | 100% | 100% |
| Rules in the data | 100% | 67.5% |
| Possible duplicates | 100% | 83.3% |
| Personal data | 100% | 100% |

Some numbers rest on few cases, for example only 30 dates in the wrong order. The tool can miss things or be wrong, so look at
the rows before you change anything. [How we measured, and the weak spots][Accuracy]

## More

[All documentation] · [All options] · [Limits] · [Changelog] · [Contributing]

This tool describes data. It does not create data, and it does not make copies of your data with the personal values replaced.

## Who makes it

[GenerateRealData](https://www.generaterealdata.com/?ref=rp-readme), who make synthetic (artificial) data. Reports carry a small
credit line and sometimes a tip with a link to that site; `--no-tips` removes the tips. If your data passes, you can show
[a badge] in your own project.

License: Apache-2.0. See [LICENSE] and [NOTICE].

[Getting started]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/getting-started.md
[inputs]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/inputs.md
[folders in folders]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/inputs.md#folders-in-folders
[Databases]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/databases.md
[Python]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/python.md
[example notebook]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/example.ipynb
[links]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/links.md
[totals]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/totals.md
[dates]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/dates.md
[rules]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/rules.md
[duplicates]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/duplicates.md
[values]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/values.md
[personal data]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/personal-data.md
[all]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/documentation.md#all-pages-in-one-folder
[explore]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/explore.md
[docs]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/documentation.md
[compare]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/compare.md
[large files]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/large-files.md
[links file]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/links-file.md
[your own checks]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/checks.md
[checks from the data]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/checks.md#checks-from-the-data
[CI]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/ci.md
[a badge]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/ci.md#a-badge
[Accuracy]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/accuracy.md
[All documentation]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/README.md
[All options]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/options.md
[Limits]: https://github.com/generaterealdata/relational-profiler/blob/main/docs/limits.md
[Changelog]: https://github.com/generaterealdata/relational-profiler/blob/main/CHANGELOG.md
[Contributing]: https://github.com/generaterealdata/relational-profiler/blob/main/CONTRIBUTING.md
[LICENSE]: https://github.com/generaterealdata/relational-profiler/blob/main/LICENSE
[NOTICE]: https://github.com/generaterealdata/relational-profiler/blob/main/NOTICE
