# Values and rows that look wrong

The report looks at every column and every row for things that nobody meant to be there. There is nothing to set up.

| What | Example |
|---|---|
| a stand-in for "not known" | `1900-01-01`, `999`, `N/A` or `test@test.com` in a few rows |
| one word written in two ways | `paint` next to `Paint`, `New-York` next to `New York` |
| broken letters | `CafÃ©` where `Café` is meant, or `Cafï¿½` where the letter is lost |
| characters that cannot be seen | a line break inside a name, a no-break space, `&amp;` or `<br>` left over from a web page |
| what a spreadsheet has changed | `#REF!`, `1.23E+11` instead of a long number, `2-Mar` instead of a code |
| text cut off at a limit | many values that all end at exactly 50 characters |
| a number that cannot be | a latitude of 910, a birth date in the future, a number at the limit of its type (`2147483647`) |
| a number far from all others | one price of 1,999,000 in a column that ends at 2,500 |
| a value that is no number, or no date | `12 kg`, `inf`, `next week`, `31/02/2025` or the year 12024 in a column of numbers or dates |
| a code not written like the others | `AB1234` among `AB-1234`; an e-mail address without `@`; an ISBN, IBAN or barcode whose check digit is wrong |
| a value in the wrong column | an e-mail address in the column of cities |
| a number that two rows share | an invoice number used twice; a key that is not unique; a second row for the same country and year |
| rows that are copies | the same row twice, or a file, or a part of it, that was loaded twice, also when the copies have new numbers |
| rows with next to nothing in them | only the key is filled, in a table where every other row is complete |
| a link that a few rows leave empty | 3 of 5,000 orders without a customer |
| a column that stops | always filled until June, and empty in every row since |
| days without rows | two weeks missing in a table that has rows nearly every day |
| a table that ends where a sheet ends | exactly 1,048,575 rows: the rest did not fit into Excel |

Each line says how many rows it is about and shows some of them, and nearly every line has SQL that lists all of them. To get the rows
as files, add [`--rows-out FOLDER`](options.md#outputs-of-profile).

## When it speaks up

A column is judged by itself: something is reported only when nearly all of its values are regular and a few are not. When many
values are "wrong", that is how the column is, and nothing is said. Columns where anything can stand, such as comments, are left
out of most checks.

**Confidence.** What the values themselves show to be wrong is listed under "What needs attention", as a *Check*. What may well
be right, such as one negative amount among thousands (a refund, a correction, or a slip), two weeks without rows, or a second row for the same country and year, is
listed in the section "Values and rows that look wrong" and marked there as possible. Only the first kind counts for `--fail-on values`.

**A wrong value is not a missing one.** `12 kg` in a column of weights is left out of averages and charts, but it does not count as empty. A total
that it belongs to is not checked, because nobody knows what the number should be.

**A word among numbers** can be meant, such as `XL` among sizes. It is reported where the name of the column or the database says that there are
amounts in it (`weight`, `quantity`). Elsewhere the column stays text, with a note that says why.

**Numbers stored as text** are treated in the same way in every source: `35 EUR` among the payments is reported, and the other payments are added up,
whether they come from a CSV file, a DataFrame, SQLite, DuckDB, Parquet or an SQL dump. In a database on a server the column stays text, because its SQL
would stop at such a value. The report names the value there as well, and says that the column was left out of the totals.

**Equal rows** can be right: many people give the same answers in a survey, and a member visits more than once. They are reported when
there are more of them than chance explains, and when a part of the data comes again: all of these rows are there twice and none three
times, or they follow each other in the same order as before. The report then says which rows they are ("rows 5,001 to 6,000 are the
same as 2,001 to 3,000").

**A key that is not unique** is a kind of its own, with `--fail-on keys`. It is a *Problem* when another table points at that key,
because nobody can say which of the rows is meant. The links to that table are still checked.

## Broken lines in a CSV file

A line with too few fields is kept as a row, and its missing fields are read as empty. A line with too many fields is left out, because
nobody can say which value belongs where; it is kept when the extra fields are empty. The report names both by their line number in the
file. When more than one line in twenty is too short, that is taken for the way the file is written, and is not reported.

A total written below the last row and a second line with column names are left out too, and the report says so. A quote that is opened
and never closed is reported as well; the lines after it are read as rows of their own. All of this counts for `--fail-on values`.

## When something is fine

Name it in the [links file](links-file.md), by table, by column, or by its name in the report:

```yaml
values:
  ignore:
    - audit_log                              # the whole table
    - products.weight                        # one column
    - customers.signup_date placeholder dates
```

`--no-value-checks` leaves the whole search out. Keys that are not unique are reported all the same, because every link to that
table depends on them.

Large tables are fine. Values of [personal data](personal-data.md) are never quoted in a sentence; `--mask-pii` also hides them in the
examples.
