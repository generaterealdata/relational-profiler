# Large files

Files of a few million rows need nothing special. For more, there are two ways: read everything and wait, or read part
of each table.

## Reading part of each table

```
relational-profiler profile exports/ --sample 1000000
relational-profiler profile exports/ --sample 1000000 --sample-method random
```

At most N rows of each table are read. `first` (the default) takes the first N rows, usually the oldest; `random` takes
random rows from the whole file, which means reading through it once.

**Links are still checked against every key.** A value that is missing from a part of the parent table proves nothing, so
the parent file's key column is read in full and the child's values are looked up there. An orphan found this way is
certain.

What a sample cannot tell:

- orphan rows and dates are counted in the rows that were read. With `first`, a problem near the end of the file is not
  seen; the report says for every table how much of it was read and how;
- totals are not checked when only part of the child rows was read, because every sum would be too small;
- rules inside the data are not searched for in tables of which only a part was read.

Databases have the same two options, with lookups on the server: see [Databases](databases.md#sampling).

## A quick look

`--quick` answers "what is this data?" in a fraction of the time:

```
relational-profiler profile data/ --quick
```

It reads at most 100,000 random rows of each table (`--sample N` for another number) and works out the columns, keys, links,
orphans and personal data. Links are still checked against every key of the whole parent table. Totals, dates, rules,
duplicates and your own checks are not run.

A quick look is not a check. Every output says so at the top, an orphan outside the rows read is not seen, and `--fail-on`
refuses the checks that were not run. It cannot be compared with another run. Leave out `--quick` for the full check.

| Orders | Format | In full | `--quick` |
|---:|---|---:|---:|
| 1 million | CSV, 58 MB | 9 s | 4 s |
| 1 million | Parquet, 14 MB | 7 s | 3 s |
| 10 million | CSV, 598 MB | 1 min 40 s | 11 s |
| 10 million | Parquet, 149 MB | 2 min 30 s | 5 s |

100,000 rows was chosen by measuring: 30,000 rows took as long on the CSV files (they are read from start to end either
way), and 300,000 rows took 1.5 times as long on CSV and twice as long on Parquet.

## Memory

Up to about 200 MB of input is worked on in memory. Larger input is worked on in a temporary database file, with a memory
limit of three quarters of what is free when the run starts. The temporary file is deleted at the end; it can be as large
as the input, or larger.

When memory or disk space still runs out, the run stops with exit code 2 and a message that says what to do: read a
sample, leave out the largest tables (`ignore: tables:` in the [links file](links-file.md)), or close other programs.

`RELATIONAL_PROFILER_MEMORY=4GB` (an environment variable) sets the memory limit yourself. The temporary folder is the
system's; point `TEMP` (Windows) or `TMPDIR` at another drive when it is too small.

JSON, Excel and SQL dump files are read in Python: fine for tens of megabytes, slow for gigabytes. Convert them to CSV or
Parquet first.

## Measured

Orders with N rows and 9 columns, N / 20 customers and 5,000 products, on a Windows laptop with 8 cores and 8 GB of memory,
of which about 2 GB were free. Seven orphan rows were planted near the end of the orders, and five wrong line totals.

| Orders | Format | Read | Time | Peak memory | Found |
|---:|---|---|---:|---:|---|
| 1 million | CSV, 58 MB | in full | 9 s | 0.5 GB | all 7 orphans, all 5 wrong totals |
| 10 million | CSV, 598 MB | in full | 1 min 40 s | 2.0 GB | all 7 orphans, all 5 wrong totals |
| 10 million | Parquet, 149 MB | in full | 2 min 30 s | 1.6 GB | all 7 orphans, all 5 wrong totals |
| 30 million | CSV, 1.8 GB | in full | 9 min 20 s | 2.4 GB | all 7 orphans, all 5 wrong totals |
| 100 million | Parquet, 1.5 GB | in full | stopped after 30 min | - | out of memory: the message above, no crash |
| 10 million | CSV, 598 MB | first 1 million rows | 13 s | 0.4 GB | both links; the errors are not in these rows |
| 10 million | Parquet, 149 MB | first 1 million rows | 8 s | 0.3 GB | both links; the errors are not in these rows |
| 100 million | CSV, 6.2 GB | first 1 million rows | 2 min | 0.9 GB | both links; the errors are not in these rows |
| 100 million | Parquet, 1.5 GB | first 1 million rows | 26 s | 0.7 GB | both links; the errors are not in these rows |

Nothing wrong was reported in any of these runs. In the sampled runs of 100 million orders, the customer numbers were looked
up among all 5 million customers in the file. As a rule of thumb for this laptop: read up to about 30 million rows in full,
and use `--sample` above that. Repeat them with
[scripts/scale_bench.py](../scripts/scale_bench.py).
