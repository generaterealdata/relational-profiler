# What changed between two versions of the data

```
relational-profiler compare last_month/ this_month/ --open
```

reads both and writes `changes.html`: what is new, what is gone, and what is different. Each side can be a folder, a file or a
database, in any mix: a copy from last week and the database itself, or a CSV export and the table it was loaded into.

```
relational-profiler compare backup.sqlite env:DATABASE_URL --open
```

`env:NAME` stands for the database address in the variable `NAME`, so that a password never has to be typed into the command. See
[Databases](databases.md).

## What it shows

- **Problems**: new, fixed and grown ones.
- **Rows**: how many were added, removed and changed in each table, which columns changed, and examples with the value before and
  after. Rows are matched by the key of the table. A table without a key is compared by whole rows: added and removed ones only.
- **Values**: a column that is suddenly emptier, categories that are new or gone, an average that moved more than chance explains.
- **Tables and columns** added, removed or retyped, and row counts that moved.
- **Keys and links** added, removed or changed.

Tables belong together by name. Capitals do not count, and neither does a date in the name: `sales_2025_01.csv` is compared with
`sales_2025_02.csv`. When each side has one table only, these two are compared.

`12.50` and `12.5` are the same number, and a date is the same date whether it is stored as a date or as text. `007` and `7` are
different, because they are different codes.

## Fail when something changed

```
relational-profiler compare expected/ result/ --fail-on rows
```

exits with code 1 when any row was added, removed or changed: a simple test for a program that writes tables, or for a move from one
database to another. `--fail-on` also takes everything it takes in `profile`, such as `orphans`: then the run fails when the newer
data has broken links that the older data did not have.

`--json` and `--markdown` write the result for other programs. `--mask-pii` hides [personal data](personal-data.md), `--no-values` every value.

## Two reports instead of the data

When the old data is gone, compare the reports. `compare` also takes the files that `profile --json` writes:

```
relational-profiler profile my_data/ --json january.json
relational-profiler profile my_data/ --json february.json
relational-profiler compare january.json february.json --open
```

A report holds no rows, so everything is compared but the rows. The command [`all`](documentation.md#all-pages-in-one-folder) does this by itself:
from the second run on, it says what changed since the last one.

To see in every report what is new since a fixed day, use `--baseline`: see [CI](ci.md#data-with-known-problems).

## Good to know

- Both sides are read in full. For the time of the run, a copy of the older tables lies in a temporary folder on your computer (of
  columns with passwords only a fingerprint, no value). It is deleted at the end.
- Tables above 5,000,000 rows in a database need `--full`, as in `profile`.
- A column that is different in nearly every row, such as the time of the export, is a change like any other. The report then also says how many
  rows changed without it.
- When nearly every row has another number than before, for example because each export counts its rows anew, the rows cannot be matched
  by it. The table is then compared by whole rows, without that number, and the page says so.

In Python: `compare("last_month/", "this_month/")`, see [Python](python.md#compare).
