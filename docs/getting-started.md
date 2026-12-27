# Getting started

From nothing to your first fixed problem. You need a computer with Python 3.10 or newer, and some data in files.

## 1. Install it

In a terminal (on Windows: PowerShell):

```
pip install relational-profiler
relational-profiler demo --open
```

The second line checks a small example shop and opens the report in your browser. If the terminal does not know `pip`, write
`python -m pip` instead; if it does not know `relational-profiler`, write `python -m relational_profiler`. On Mac and Linux the
word may be `python3` instead of `python`.

If `pip` stops with "externally managed environment" (some Mac and Linux systems), give the tool a folder of its own, and
type the second line again in each new terminal:

```
python3 -m venv profiler-env
source profiler-env/bin/activate
pip install relational-profiler
```

## 2. Run it on your own folder

Put your files into one folder, one file per table: `customers.csv`, `orders.csv` and so on. The first line of each file holds
the column names. Then:

```
relational-profiler profile path/to/folder --open
```

writes `report.html` into the current folder and opens it. Excel files (`pip install "relational-profiler[excel]"`), JSON,
Parquet, SQLite and SQL dumps work the same way: see [Inputs](inputs.md). For a database see [Databases](databases.md). Your
files and databases are only read, never changed.

## 3. Read the report

![The report for the demo shop](report-screenshot.png)

The boxes at the top count what was found, and the table under them says in which tables. Click a number in it to see only those lines of
the list. The sections, from top to bottom (one without results is left out):

| Section | What it tells you |
|---|---|
| **What needs attention** | the list to work through. *Problem*: broken data. *Check*: probably wrong, take a look. *Note*: good to know |
| **Your checks** | rules you wrote yourself, and whether they hold ([how to write one](checks.md)) |
| **Diagram** | your tables and how they are linked. A dashed line is a link that was found in the data, not declared anywhere |
| **Links** | which column points at which table, how sure that is (0 to 1), and the rows that point to nothing |
| **Totals checks** | whether an amount, such as an order total, is the sum of its lines ([more](totals.md)) |
| **Date order checks** | dates that cannot be right, such as an order before its customer signed up ([more](dates.md)) |
| **Rules in the data** | what is true for nearly every row, and the few rows where it is not ([more](rules.md)) |
| **Possible duplicates** | the same person or company entered twice ([more](duplicates.md)) |
| **Values and rows that look wrong** | stand-ins such as `1900-01-01`, broken letters, one word in two spellings, copies of rows ([more](values.md)) |
| **Personal data** | columns with names, e-mails, phone numbers and the like ([more](personal-data.md)) |
| **Tables** | every column: its type, how many values are empty or different, the range and the most common values |

"What is this?" beside a line opens a page that explains it.

## 4. Fix the first problem

Start with the first line that says *Problem*. In the demo shop, one of them reads:

> order_items.order_id: 5 rows (1% of those with a value) have no match in orders.order_id; rows: order_items.item_id 501,
> 502, 503, 504, 505

In plain words: five order lines belong to orders that do not exist.

1. **Look at the rows.** Click "rows and SQL" at the end of the line. You see the rows, and an SQL query that lists all of
   them, with a button to copy it. To get the rows of every finding as files for Excel, add `--rows-out wrong_rows` to the command.
2. **Find out why.** Usually it is one of these: the parent row was deleted, a file is incomplete or older than the others, or
   the value is written differently (`433` instead of `000433`). The report says when removing spaces or leading zeros would
   fix it.
3. **Fix it where the data comes from**, not in the report: restore the missing rows, export the file again, or correct the
   value.
4. **Run the same command again.** The line should be gone.

If the report is wrong about your data, tell it so once, in a small file beside the data: see
[the links file](links-file.md).

## Common questions

**Is my data sent anywhere?** No. Everything runs on your computer, and the pages open without internet. The only connection it
makes is to a database that you name.

**How do I hide personal data?** Add `--mask-pii`: names, e-mails, phone numbers and the like are then hidden in every output,
and what is found stays the same. `--no-values` hides every data value. Passwords and keys are always hidden. Do this before
you share a report: [Personal data](personal-data.md).

**My file is big.** Up to a few million rows, just run it. For a first look, add `--quick`: it reads at most 100,000 rows of
each table. For more, see [Large files](large-files.md).

**A link is missing.** Look under "Not taken as links" in the report. A link whose name gives no hint (`sales_rep_id` that
points at `employees`) is not trusted on matching numbers alone. One line in the [links file](links-file.md) adds it:

```yaml
links:
  accept:
    - orders.sales_rep_id -> employees
```

**It reports something that is fine.** The same file can turn off a link, a rule or a table: see `reject` and `ignore` there.

**Where next?** `relational-profiler all FOLDER --open` makes this report, [charts](explore.md) and [documentation](documentation.md) of your
tables in one folder, `relational-profiler compare OLD NEW --open` shows [what changed](compare.md) between two versions of the data, and
[all options](options.md) are on one page.
