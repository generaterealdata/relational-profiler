# Databases

PostgreSQL, MySQL, MariaDB, SQL Server and Oracle. The driver is an optional extra; nothing else has to be installed.

| Database | Install | URL |
|---|---|---|
| PostgreSQL | `pip install "relational-profiler[postgres]"` | `postgresql://reader:secret@db.example.org:5432/shop` |
| MySQL, MariaDB | `pip install "relational-profiler[mysql]"` | `mysql://reader:secret@db.example.org:3306/shop` |
| SQL Server, Azure SQL | `pip install "relational-profiler[sqlserver]"` | `sqlserver://reader:secret@db.example.org:1433/shop` |
| Oracle (12.1 and later) | `pip install "relational-profiler[oracle]"` | `oracle://reader:secret@db.example.org:1521/service_name` |

```
export DATABASE_URL="postgresql://reader:secret@db.example.org:5432/shop"     # PowerShell: $env:DATABASE_URL = "..."
relational-profiler profile --url-env DATABASE_URL --out report.html
```

A character such as `@`, `/` or `#` in the password has to be written as `%40`, `%2F`, `%23`.

Built to be safe on staging and production:

- **It only reads.** Nothing is created on the server, not even a temporary table. A user that may only `SELECT` is
  enough, and is what we recommend. How strongly the server itself guards this differs:

  | Database | What stops a write |
  |---|---|
  | PostgreSQL | a read-only session and transaction: the server refuses writes |
  | MySQL, MariaDB | a read-only transaction: the server refuses writes |
  | Oracle | a read-only transaction: the server refuses `INSERT`, `UPDATE` and `DELETE`. It would not refuse a `CREATE`, so the tool also checks that every statement is a single `SELECT` |
  | SQL Server | **the server has no read-only session.** The tool checks that every statement is a single `SELECT`, and sends nothing else but `SET` options for its own session. Use a user that may only `SELECT`: then the server refuses writes too |
- **A time limit on every statement**: 60 seconds by default, `--timeout SECONDS` to change it.
- **Big tables are not read by surprise.** Before reading, each table's size is taken from the database's own
  statistics and shown. If a table is estimated above 5,000,000 rows (`--max-rows N`), the run stops and asks for
  `--sample N` (read at most N rows of each table) or `--full`. Rows are read in batches, never all at once.
- **The password never appears** in the terminal, the report, the JSON or the Markdown: URLs are shown as
  `postgresql://reader:***@db.example.org:5432/shop`. Give the URL with `--url-env NAME` so it does not end up
  in your shell history.
- **Schemas**: by default every schema of your own, or on MySQL the database in the URL; system schemas and tables
  (`pg_catalog`, `information_schema`, `mysql`, `sys`, Oracle's own users, ...) are never read. `--schema NAME` picks one
  or more.
- **Declared vs found.** The report shows the links the database declares, the declared links the data breaks
  (orphan rows), and the links found only in the data. Many real databases declare few or no foreign keys, so
  the last group is often the largest.

A [links file](links-file.md) is used with a database URL only when named with `--config`.

## Sampling

`--sample N` reads at most N rows of each table. Two ways to pick them:

- `--sample-method first` (default): the first N rows the server returns. Fast and light on the server, but it
  usually means the **oldest** rows, so recent problems may not be in the sample.
- `--sample-method random`: still cheap, never a full read. PostgreSQL, SQL Server and Oracle pick random pages
  of the table (`TABLESAMPLE` or `SAMPLE BLOCK`, sized to about N rows, then cut to N), so rows that sit together on disk
  come together. On MySQL and
  MariaDB, random ranges of a whole-number primary key are read through its index; a table without such a key falls
  back to the first N rows, and the report says so. The same tables give the same sample on every run.

The report says, for every table, whether it was read in full or as a sample, and how.

`--quick` is a [first look](large-files.md#a-quick-look) with at most 100,000 random rows of each table and fewer checks.

### Orphans in sampled tables are still checked

When a parent table was read as a sample, most of its keys were never loaded, so "not in the rows read" proves
nothing. Instead, the child's different values are looked up in the parent key on the server, in batches of 1,000,
through the key's index, in the same session and with the same time limit. An orphan found this way is certain. When the
child table was sampled too, the count is for the rows read ("3 rows in the first 2,000 rows read of events"), with
an estimate for the whole table. The same lookup confirms possible links, so sampling does not hide links.

### Links that cannot be checked

If the parent key has no index, the lookup would scan the whole table, so it is not done. The link is then shown as
**not checked** everywhere, never as 0 orphans:

- a CHECK in "What needs attention", and "N links not checked" in the summary;
- the exact `CREATE INDEX` statement that would make the check possible, as a suggestion only (the
  tool never creates anything);
- `--fail-on not-checked` for strict CI runs. `--full` reads the whole table and needs no index.

The lookup on the server compares text the way the server does: on MySQL, MariaDB and SQL Server usually ignoring case,
and often trailing spaces.

## SQL Server

- **People who write are not held up.** By default a `SELECT` on SQL Server takes shared locks, and a writer has to wait
  for them. So the session reads row versions where the database keeps them: `SNAPSHOT` isolation when it is allowed, or
  `READ COMMITTED` when `READ_COMMITTED_SNAPSHOT` is on (the default on Azure SQL). Otherwise it reads without locks
  (`READ UNCOMMITTED`). Rows that are being changed at that moment may then be missing or not final, and the report says so.
- **It does not queue either**: a table that is being altered is given up after 10 seconds (`LOCK_TIMEOUT`), and in a
  deadlock the profiler's session is the one that stops (`DEADLOCK_PRIORITY LOW`).
- Every statement is a transaction of its own, so nothing is held open between them, and tables read one after the other
  are not from exactly the same moment.
- The connection asks for `ApplicationIntent=ReadOnly`, so an availability group can send it to a readable copy.
- `?encrypt=require` or `?encrypt=off` sets encryption; without it, what the server asks for is used. The driver encrypts
  but does not check the server's certificate. On a network you do not trust, use a VPN or a tunnel.
- `?instance=NAME` for a named instance. Windows logins (integrated security) are not supported: use a SQL login.
- The server may create its own column statistics when it runs a query, as it does for any `SELECT`.
- The history of temporal tables is left out. `geography`, `hierarchyid`, `xml` and `sql_variant` are read as text.

## Oracle

- Works without an Oracle client. The name after the slash is the service name; `?sid=NAME` for an old-style SID,
  `?protocol=tcps` for an encrypted connection.
- All tables are read as they were at the start of the run, and readers never hold up writers in Oracle. On a busy
  database a very long read can end with "snapshot too old"; that table is then listed as skipped.
- When a table has no statistics, its rows are counted first, but no further than `--max-rows`.
- Names are shown as Oracle stores them, so usually in capitals. The time limit applies to each answer of the server and
  to each table as a whole.
- Object types are only shown as filled or empty. Times with a time zone are read in UTC.

## What was tested

Against real servers: PostgreSQL 17, MySQL 8.4, MariaDB 11.4, SQL Server 2022 (Express) and Oracle Free. Not tested:
Azure SQL, named instances, encrypted connections to Oracle, availability groups, and older versions of each.
