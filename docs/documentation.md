# Documentation of a database

```
relational-profiler docs DATA --out-dir database-docs
```

writes a folder of pages: `index.html` with a search box, the diagram and all links, and one page per table with its columns,
types, keys, links in both directions, a small diagram of its neighbours, and the checks and rules that apply to it. Open
`index.html`; no server and no internet connection are needed. In Python: `write_docs("data/", "database-docs")`.

![Index page of the demo shop](docs-screenshot.png)

`DATA` is anything `profile` reads. A schema alone is enough:

```
relational-profiler docs schema.sql
```

documents a file of `CREATE TABLE` statements from its declared types, keys, defaults and comments, without any rows.

**Declared or found?** Each link says where it comes from: *declared by the source*, *from the links file*, or *found in the
data*. The last kind is drawn with a dashed line. Check one before you rely on it.

## HTML or Markdown

| Option | What it writes |
|---|---|
| `--format html` (default) | `index.html` and a page per table, for the browser. To get a PDF, print a page from the browser |
| `--format markdown` | `README.md` with the diagram and all links, and `tables/NAME.md` per table. GitHub and GitLab show them as pages with working links |
| `--format both` | both, side by side |

`--open` opens the index page in your browser. A `README.md` in the folder that this command did not write is never replaced:
the run stops and says so.

## Your own descriptions

The first run writes `descriptions.yml` into the folder, with an empty text for every table and column:

```yaml
about: "What the whole database is for"
tables:
  orders:
    description: "One row per order, cancelled ones included"
    columns:
      status: "paid, shipped, refunded or cancelled"
```

Write between the quotes and run the command again. The file is yours:

- what you wrote is never changed, and neither are your comments and layout;
- new tables and columns are added with empty texts, and the run lists them;
- entries for tables and columns that are gone stay in the file, and are listed in the terminal and on the index page;
- `--descriptions FILE.yml` keeps the file somewhere else.

A description that is empty shows the comment stored in the database, if there is one (PostgreSQL, MySQL, MariaDB, SQL Server,
Oracle, DuckDB, and `COMMENT` in SQL files).

## All pages in one folder

```
relational-profiler all DATA --open
```

reads the data once and writes the report (`report.html`), the [charts](explore.md) (`explore.html`) and this documentation into the
folder `relational-profiler-pages`. Every page has tabs to the others, and each table and each finding a link to its place on
them. Run it again later, and a fourth page, `changes.html`, says what changed since the last time. The documentation shows
example values here, as the other pages do; `--mask-pii` or `--no-values` hides them everywhere.

## Keeping it in git

The same data and the same version of relational-profiler give exactly the same files. There are no dates and row counts in
them, so a change in git is a change in the database. What was *found in the data* can change when the data does. Pages of
tables that are gone are removed; other files in the folder are left alone.

## Data values

There are none by default, except the ones you wrote yourself in a check or a filter of the [links file](links-file.md) and
the defaults a schema declares. `--with-values` adds a few examples to each column, those of
[personal data](personal-data.md) included; `--mask-pii` leaves these out, and passwords and keys are never shown.

The options for reading the data are the same as for `profile`: see [Options](options.md).
