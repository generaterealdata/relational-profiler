# Personal data

Columns are checked for personal data by their name and their values: email addresses, phone numbers, people's names,
street addresses, national ID numbers (such as US SSN or UK NI numbers), payment card numbers (with the Luhn check), IP
addresses and dates of birth. The report lists them, with a confidence:

- **high**: the values match, and the name says so or the pattern is personal on its own;
- **medium**: one of the two is weaker;
- **low**: only the name says so.

Of a table with many millions of rows, about a million are looked at, spread over the whole table and the same ones in every run.

**Phone numbers.** Without a name such as `phone` or `mobile`, numbers count as phone numbers only when they are written like them:
with a leading `+`, an area code in brackets, or a layout that only phone numbers have. Short and numbered names count as well:
`phoneno`, `whatsapp`, `phone1`, `email2`, `first_name_2`. In columns such as `contact_no`, which can hold other numbers too, the values
must look like phone numbers.

**Names of people** are recognised in a column with any name, such as `buyer`, `created_by` or `Kunde`. It needs at least ten different
values, nearly all of them written like a first and a last name, and many with a first name that is usual somewhere in the world (the
package holds a list of about 1,200). A column called after people, such as `doctor_name` or `patient`, needs less. A column called after
something else, such as `city`, `product` or `team`, is never taken for names of people because of its values, and the names of hotels,
projects or suppliers only when at least half of them have such a first name. First names or surnames alone are recognised by the name of
the column only (`first_name`, `surname`).

Names that come again in many rows, such as the salespeople of all orders, are still searched for one name in two spellings, like any
other column. No sentence of the report names anybody; the names are only in the examples.

A column named like a date of birth (`birth_date`, `dob`) is recognised when its values are written like dates in any form:
`03/04/1980`, `12-Mar-1980`, `19800312` or `0000-00-00`, also next to words such as "not known". A column that holds only the year is not.

Emails that all use reserved example domains (`example.com`, `.test`, ...) are marked as test data.

## Shown by default, hidden with `--mask-pii`

The values of these columns are shown like any others, because you often need them to judge a problem: are these two
customers the same person? The page and the terminal then say so once:

> Shows personal data from 3 columns. Use --mask-pii before you share it.

| | Personal values | Other values | Passwords and keys |
|---|---|---|---|
| default | shown | shown | hidden |
| `--mask-pii` | hidden in every output | shown | hidden |
| `--no-values` | hidden | hidden too | hidden |

`profile`, `explore`, `docs`, `all` and `compare` take `--mask-pii`; in Python it is `mask_pii=True`. It changes only what is shown. The
problems, links, rules and scores are the same with and without it. `docs` writes no example values unless you ask for them
with `--with-values`. The [GitHub Action](ci.md) masks by default, because the summary of a job can be public.

## Passwords and keys

Text columns named like `password`, `passwd`, `pwd`, `secret`, `api_key`, `access_key`, `private_key`, `access_token` or
`password_hash` are reported as a note, and their values are **always hidden**, with or without an option. Names that only look
similar, such as `token_count` or `secret_santa`, are not affected.

This goes by the name of the column. A password in a column called `notes` is not recognised.

## Fail a run on it: `--fail-on pii`

Fails a run on real-looking personal data (high or medium confidence, not test data). Use it for repositories whose test
data must not hold real people's data.

A column of people's names is only a note when nothing else in the table points to real people, because made-up names cannot
be told from real ones. It fails the run when the same table also has an email not at an example domain, a phone, an address,
a national ID, a card number or a date of birth. To let names always fail the run, write this in the
[links file](links-file.md):

```yaml
pii:
  names: fail
```

## Before you share an output

- `--mask-pii` hides the columns that were recognised. The check can miss one, so look at the list in the report first.
- `--no-values` is safer: no data values at all, only counts and shares, and ranges of numbers and dates.
- `--rows-out` and `--orphans-out` write full rows on purpose, personal data included, and say so when they do. With `--mask-pii`,
  `--rows-out` hides it in the files too. Passwords and keys are always replaced by `(hidden)`. Keep those files out of shared places.
- The JSON file also holds the path of the data and of the links file as you gave it. A full path can include a person's user
  name (`C:\Users\jane.doe\...`), and for a database the URL without its password. With `--no-values` it holds only the name
  of the folder, file or database.
