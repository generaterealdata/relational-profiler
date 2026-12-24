# Possible duplicates

The same person or company entered more than once: "Jon Smith" and "John Smith" with the same e-mail address.

**Which tables.** Only tables that hold a name (a person's, or a company's) and at least one column that can confirm it:
an e-mail address, a phone number, a national ID, a date of birth or a street address. A table of names alone is not
searched: two people may share a name, and nothing could settle it.

**Tables about something else.** In a table of sales or appointments the same person belongs in many rows. The profiler sees that
in the data: the rows that name the same person differ in a column that belongs to the event, such as a date, an amount or the link
to a course. When at least half of the matching pairs differ in one, the table is left out, and the report says so with the
columns. Columns about the person or the record (`created_at`, `last_order_date`, `owner_id`) do not count. In a table named after
people or companies, such as `customers`, every match is reported.

**When two rows count as the same.** All of these must hold:

- the names are nearly the same. Case, accents, punctuation, spacing and word order do not count ("Smith, John" is
  "John Smith"), but every number must be equal ("Branch 1" is not "Branch 2");
- a confirming column agrees;
- no e-mail, phone, national ID or date of birth that both rows hold differs. The exception: a new e-mail or phone is
  accepted when the name is exactly the same and at least two other confirming columns agree.

A name with an initial ("J. Smith") matches the full name only when an e-mail, phone, national ID or date of birth
agrees.

**Confidence.** High when an e-mail, phone, national ID or date of birth agrees; medium when only the address does (a
family at one address looks the same). High-confidence groups appear under "What needs attention" and count for
`--fail-on duplicates`; medium ones are only listed in the "Possible duplicates" section.

**What is shown.** The rows' own keys, how they matched, and the values that were compared (name, e-mail, ...), so that you can
judge each pair. With `--mask-pii` only the keys are shown: see [Personal data](personal-data.md).

Large tables are fine: rows are sorted by each column in turn and compared with their next few neighbours only, not
with every other row. The price is that a pair which sorts far apart in every column is missed. Tables read as a sample
are searched within the rows read.

`--no-duplicates` turns the search off; `duplicates: ignore: [table]` in the [links file](links-file.md) leaves single
tables out.
