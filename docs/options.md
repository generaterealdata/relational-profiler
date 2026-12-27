# Commands and options

```
relational-profiler profile DATA [options]        find problems
relational-profiler explore DATA [options]        see the data: charts and statistics (see explore.md)
relational-profiler docs DATA [options]           document the tables (see documentation.md)
relational-profiler all DATA [options]            these three in one folder, linked with each other
relational-profiler compare OLD NEW [options]     see what changed (see compare.md)
relational-profiler demo [--out-dir DIR] [--open] try all of it on a small demo dataset
```

`DATA` is a folder, a file or a database URL. Each command has `--help`, and `relational-profiler --version` prints the version.
`profile`, `explore`, `docs` and `all` read the data in the same way and share these options: `--sample`, `--sample-method`, everything
under "Databases only", `--config`, `--no-config`, `--name`, `--no-tips` and `-q`.

## Outputs of `explore`, `docs` and `all`

| Option | What it does |
|---|---|
| `all --out-dir FOLDER` | the folder for [all pages](documentation.md#all-pages-in-one-folder) (default `relational-profiler-pages`) |
| `explore --out FILE.html` | the page to write (default `explore.html`) |
| `explore --no-values` | leave out text values and the names of categories |
| `explore --mask-pii` | leave out the values and charts of [personal data](personal-data.md) |
| `docs --out-dir FOLDER` | the folder to write (default `database-docs`) |
| `docs --format html\|markdown\|both` | [HTML pages](documentation.md#html-or-markdown) (default), Markdown files for GitHub and GitLab, or both |
| `docs --descriptions FILE.yml` | your own descriptions (default: `descriptions.yml` in that folder) |
| `docs --with-values` | add example values; with `--mask-pii` none for personal data |
| `--open` | open the page in your browser when it is written; `compare` has it too |

## Outputs of `profile`

| Option | What it writes |
|---|---|
| `--out FILE.html` | the HTML report: one self-contained file that opens offline |
| `--open` | open the report in your browser when it is written |
| `--print-only` | print the summary and write no file |
| `--json FILE.json` | every finding as JSON ([schema](json-schema.md)) |
| `--mmd FILE.mmd` | the ER diagram as Mermaid text |
| `--dbml FILE.dbml` | tables, keys and links as DBML, for dbdiagram.io and other DBML tools; links found in the data are marked as such, possible ones are commented out |
| `--dictionary FILE.md` | a Markdown data dictionary: one section per table, one row per column (type, empty share, number of different values, range or common values, key and links) |
| `--markdown FILE.md` | a short summary for a pull-request comment (`-` prints it) |
| `--rows-out FOLDER` | the rows behind each finding as CSV files, and `findings.csv`, a list of all findings that says which file belongs to which. For Excel, or for the person who corrects the data. Of possible duplicates every group is there, with its number in the first column. Personal data is in the files, unless you add `--mask-pii`. A later run in the same folder replaces the files of the first. The folder may lie among your data: it is not read as tables |
| `--orphans-out FOLDER` | only the rows of broken links, one CSV file per link, personal data included; files of the same name are replaced, others are left alone |
| `--save-checks FILE.yml` | what holds in the data today, as a [links file](checks.md#checks-from-the-data) to check newer data with |
| `--name TEXT` | the report title; by default the folder name, or the folder above it when the folder is called `csv`, `data`, `export`, `output`, ... |
| `--mask-pii` | hide the values of columns that look like [personal data](personal-data.md); what is found stays the same. Passwords and keys are always hidden |
| `--no-values` | stricter: leave every data value out of the outputs (top values, samples, examples), for reports you will share; the JSON file then holds the name of the data, not its full path |
| `--no-tips` | leave the tips out of the report and the terminal (the credit line stays) |
| `-q`, `--quiet` | print only failures and errors |

While a run is going, one line on the terminal shows the step, a bar and the time so far. A run that is likely to take more
than 30 seconds also shows a rough range ("about 2-3 minutes left"): it is a guess from the steps done so far. The line is
not shown with `-q`, in CI, or when the output goes to a file.

With no output named, `report.html` is written to the current folder.

## Failing a run

| Option | What it does |
|---|---|
| `--fail-on WHAT` | exit code 1 when these are found; comma-separated or repeated |
| `--baseline OLD.json` | compare with the `--json` output of an earlier run: print what is new, fixed and unchanged, and with `--fail-on` fail only on new problems |
| `--fail-on-growth [LIMIT]` | with `--baseline`: also fail when a known problem grew; `rows:10` allows up to 10 extra rows, `pct:5` up to 5% more |

What `--fail-on` takes:

| Name | Fails on |
|---|---|
| `orphans` | a declared or found link with orphan rows |
| `not-checked` | a link that could not be checked ([sampled databases](databases.md#links-that-cannot-be-checked)), a file or table that could not be read, a quick look, or data without any rows |
| `totals` | totals that differ from the sum of their child rows |
| `dates` | dates out of order |
| `rules` | rules in the data with exceptions, high confidence only |
| `duplicates` | the same person or company entered more than once, high confidence only |
| `values` | [values and rows that look wrong](values.md), high confidence only, and broken lines in CSV files |
| `keys` | a key that is not unique, declared or not |
| `pii` | real-looking personal data |
| `checks` | [your own checks](checks.md) that fail (not the ones with `level: warn`); an error when there are none |

Exit codes: 0 done, 1 a `--fail-on` condition was met, 2 bad input, 3 internal error. More in [CI](ci.md).

## Large files and databases

| Option | What it does |
|---|---|
| `--quick` | a [first look](large-files.md#a-quick-look): at most 100,000 random rows of each table, and only columns, links, orphans and personal data |
| `--sample N` | read at most N rows of each table; links are still checked against every key of the whole table or file |
| `--sample-method first\|random` | with `--sample`: the first N rows (default; usually the oldest) or random ones |

See [Large files](large-files.md) and [Databases](databases.md#sampling).

## Databases only

| Option | What it does |
|---|---|
| `--url-env NAME` | read the database URL from an environment variable |
| `--schema NAME` | the schema(s) to read (default: all of your own) |
| `--full` | read every table in full, also those above `--max-rows` |
| `--max-rows N` | tables estimated above N rows (default 5,000,000) need `--sample` or `--full` |
| `--timeout SECONDS` | the time limit for each statement (default 60) |

## What is checked

| Option | What it does |
|---|---|
| `--config FILE.yml`, `--no-config` | use this [links file](links-file.md), or none; by default `relational-profiler.yml` beside the data is used |
| `--min-score 0.6` | the lowest score for a link found in the data to count |
| `--total orders.total=order_items.line_total` | add a totals check (repeatable), also `"orders.total = sum(order_items.quantity x price) + shipping"` or `"customers.order_count = count(orders)"`: see [Totals](totals.md) |
| `--where "orders: status <> 'cancelled'"` | leave rows out of the totals check (a DuckDB SQL condition; one per table) |
| `--tolerance 0.01`, `--tolerance-pct 0` | a total (or a computed column) matches when the gap is at most the larger of the two |
| `--no-auto-totals` | only the totals checks you name |
| `--no-rules` | do not look for rules in the data (rules you name in the links file are still checked) |
| `--no-duplicates` | do not look for the same person or company entered more than once |
| `--no-value-checks` | do not look for [values and rows that look wrong](values.md) |

## Comparing

`compare OLD NEW` takes a folder, a file, a database URL or `env:NAME` on each side, or two files written with `profile --json`. It has
`--out`, `--open`, `--json`, `--markdown`, `--mask-pii`, `--no-values`, `--config` and the database options, and `--fail-on` takes one more word:

| Name | Fails on |
|---|---|
| `rows` | any row that was added, removed or changed |
