# Possible duplicates

The same person or company entered more than once: "Jon Smith" and "John Smith" with the same e-mail address.

**Which tables.** Only tables that hold a name (a person's, or a company's) and at least one column that can confirm it:
an e-mail address, a phone number, a national ID, a date of birth or a street address. A table of names alone is not
searched: two people may share a name, and nothing could settle it. In a table of suppliers, shops, hotels or schools, a column that is
just called `name` is the name of the supplier or the shop.

When a row names several people, such as a customer and the salesperson, the one whose e-mail address or phone number is in the row is
compared; of a company and its owner or contact person, the company.

**Chains.** The shops of a chain often share a name and a phone number. A shop, hotel or school in another town, or at another address,
is another one. So are "Harbour School North" and "Harbour School South", or "Fund I" and "Fund II".

**Tables about something else.** In a table of sales, appointments or books the same person belongs in many rows. The profiler sees
that in the data: the rows that name the same person differ in something else, such as a date, a year, an amount, the link to a
course, the title of a book or what somebody wrote. When at least half of the matching pairs differ in such a column (nearly all of them,
for a text that many rows share), the table is left out, and the report says so with the columns. In a large table a part of the rows
decides this. Columns about the person or the record (`created_at`, `last_order_date`, `owner_id`) do not count. A remark, a web address, or a
message that many rows share, counts only when the same people come five times or more, on average, as in a log. In a table named after
people or companies, such as `customers`, every match is reported, unless nearly all of them differ in a year or a season: the players
of each season.

**When two rows count as the same.** All of these must hold:

- the names are nearly the same: a letter or two may be other ones or swapped, in a long name a fifth of them ("Carla Dahl" is not
  "Carla Falk"). Case, accents, punctuation, spacing and word order do not count ("Smith, John" is "John Smith"), and neither does the
  legal form of a company ("Acme Ltd" is "ACME Limited"), but every number must be equal ("Branch 1" is not "Branch 2"). Names can be
  written in any alphabet;
- a confirming column agrees;
- no e-mail, phone, national ID or date of birth that both rows hold differs. The exception: a new e-mail or phone is
  accepted when the name is exactly the same and at least two other confirming columns agree.

A name with an initial ("J. Smith") or without a middle or second last name ("Anna Berg", "Anna Maria Berg") matches the full name only
when an e-mail, phone, national ID or date of birth agrees. The address alone is not enough, because a whole family can have it.

**Confidence.** High when an e-mail, phone, national ID or date of birth agrees; medium when only the address does (a
family at one address looks the same). High-confidence groups appear under "What needs attention" and count for
`--fail-on duplicates`; medium ones are only listed in the "Possible duplicates" section.

**What is shown.** The rows' own keys, how they matched, and the values that were compared (name, e-mail, ...), so that you can
judge each pair. With `--mask-pii` only the keys are shown: see [Personal data](personal-data.md).

The report shows the first 20 groups and says how many there are. To work through all of them, add `--rows-out FOLDER`: one of the files
holds every group, the rows of one person next to each other, with the number of the group in the first column (`group_no`).

Large tables are fine, a million rows take about ten seconds: rows are sorted by each column in turn and compared with their next few
neighbours only, not with every other row. The price is that a pair which sorts far apart in every column is missed. Tables read as a
sample are searched within the rows read.

`--no-duplicates` turns the search off; `duplicates: ignore: [table]` in the [links file](links-file.md) leaves single
tables out.
