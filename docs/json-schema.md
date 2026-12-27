# JSON output, schema version 1.1

`relational-profiler profile DATA --json report.json` writes one JSON document with every finding. The HTML
report, the Markdown summary and the Mermaid diagram are all drawn from this same document.

A machine-readable JSON Schema (draft 2020-12) ships inside the package:
`relational_profiler/schema/report.schema.json`.

```python
from importlib import resources
schema = resources.files("relational_profiler").joinpath("schema/report.schema.json").read_text("utf-8")
```

**Stability.** `schema_version` is `"1.1"`. Within 1.x, fields are only added, never removed or given a new meaning, so any
1.x file is a valid `--baseline`. A removal or a change of meaning raises the major version. Readers should ignore fields
and kinds they do not know. Version 1.1 (relational-profiler 0.2) added `value_checks`, `tables[].lines`, `totals[].sql` and `how`, more kinds of
findings and rules, and up to 20 `top_values`.

**Values.** Data values (top values, min/max, orphan samples, keys of orphan rows and of the worst totals rows) are written as JSON
strings, numbers or booleans; dates and timestamps as ISO 8601 text; text longer than 120 characters is cut and
ends with `…`. With `--no-values`, every data value is left out (empty lists, `null` min/max for text), and with
`--mask-pii` those of [personal data](personal-data.md). Passwords and keys are never in the file. In both cases
counts, shares and number/date ranges stay.

**Shares** are numbers from 0 to 1, rounded to 4 decimals. `null` means "cannot be computed" (for example, the
share of nulls in a table with no rows).

## Top level

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | string | `"1.1"` |
| `tool` | object | `name`, `version`, `url` of the tool that wrote the file |
| `generated_at` | string | UTC time of the run, ISO 8601 |
| `source` | object | `name` (file or folder name, or the database name), `path` (as given: a full path can include a person's user name; for a database the URL with the password replaced by `***`; with `--no-values` only the folder, file or database name), `kind`: `folder`, `csv`, `parquet`, `sqlite`, `postgresql` or `mysql` (MariaDB too), `dataframe`, `json`, `excel`, `zip`, `duckdb`, `sqldump`, `sqlserver` or `oracle`, `server` (e.g. `PostgreSQL 17.12`, else `null`) |
| `settings` | object | the options used: `min_score`, `tolerance`, `tolerance_percent`, `where` (table -> SQL condition), `auto_totals`, `auto_rules`, `auto_duplicates` and `auto_values`, `include_values`, `mask_pii`, `tips` (`false` with `--no-tips`) |
| `notices` | array of strings | what to know before anything else, one sentence each: only the structure could be read, or this was a quick look. Empty for an ordinary run |
| `quick` | object | only with `--quick`: `{rows_per_table, tables_sampled, checks_not_run[]}`. `rules` and `duplicates` are then missing, `totals` and `date_checks` empty |
| `summary` | object | counts, see below |
| `findings` | array | the "what needs attention" list, most serious first |
| `tables` | array | one entry per table, with its columns |
| `links` | array | declared and discovered links between columns, with scores, evidence and health |
| `cycles` | array | cycles of links between tables |
| `graph` | object | `unlinked_tables`, `root_tables` (only referenced), `leaf_tables` (only reference others) |
| `totals` | array | totals checks (advisory) |
| `skipped` | array | `{file, reason}` for inputs that were not read, with `failed: true` when they hold data that could not be read (these are findings of kind `not_checked`) |
| `warnings` | array of strings | input-level warnings |
| `date_checks` | array | date order checks: `{id, kind (across_link or same_table), later, earlier ({table, column}), link, origin (auto or config), compared_as (date or timestamp), tolerance_days, rows_compared, violations, share, max_days_early, child_key, likely_meaning_differs (found by name, but more than a quarter of the rows break it, or more than half when fewer than 10 do, so one of the dates probably means something else: a note), worst[] ({key, later, earlier, days}), sql, summary}` |
| `rules` | array | rules found inside the data and design hints, see below |
| `duplicates` | array | possible duplicates, one entry per table that has any, see below |
| `value_checks` | array | [values and rows that look wrong](values.md), see below |
| `checks` | array | only with [checks of your own](checks.md), see below |
| `changes` | object | only with `--baseline`: what changed since the earlier run, the same object `relational-profiler compare --json` writes, see the end of this page |
| `declared_vs_found` | object or `null` | SQLite and databases: `declared` (link ids), `declared_broken` (`{link, orphan_rows}`), `declared_not_checked`, `found_only_in_data` (`{link, score, orphan_rows}`), `configured` |
| `config` | object or `null` | the links file used: `{path (with `--no-values` only the file name), accepted[], rejected[], totals[], dates[], ignored_tables[], ignored_columns[], ignored_rules[], periods[], limits[], ignored_duplicates[], ignored_values[], checks (how many)}` (as written) |
| `baseline` | object | only with `--baseline`: see the end of this page |

## `summary`

`tables`, `columns`, `rows`; `links` (counts by status: `declared`, `configured`, `inferred`, `possible`, `rejected`);
`links_with_orphans` and `orphan_rows` (over declared links and links found in the data); `links_not_checked`; `links_without_rows` (the child table is empty, so there was nothing to check); `structure_only` (`true` when no table has any rows); `date_checks`, `date_checks_with_violations`, `personal_data_columns`, `personal_data_real` (not marked as test data, and not names alone), `personal_data_shown` (those whose values are in this file), `secret_columns` (passwords and keys); `rules`, `rules_with_exceptions`, `design_hints`; `duplicate_groups` and `duplicate_rows` (high-confidence groups, and the rows beyond the first of each); `value_checks` and `value_checks_possible` (high and medium confidence); `self_references`; `cycles`;
`totals_checks`; `totals_with_mismatches`; `tables_without_key` (non-empty tables with no single-column key, not counting link tables);
`problems` and `warnings` (counts of findings by severity).

## `findings[]`

| Field | Meaning |
|---|---|
| `severity` | `problem` (broken data: orphans, a declared key that is not unique), `warning` (worth a look: totals that differ, rows pointing at themselves, tables with no key), `note` (information) |
| `kind` | `orphans`, `self_pointing`, `declared_key_broken`, `no_key`, `not_checked` (orphans not counted because the parent was sampled; also once, when no table has any rows), `sampled`, `no_declared_links`, `link_table` (a note: a table that only links others, whose key is probably the pair), `other_part` (rows whose value is not in the parent, but in [another part or version of it](links.md#files-that-are-parts-or-versions-of-one-table), a note), `parts` (files that look like parts or versions of one table, a note), `dates`, `pii` (real-looking personal data, a warning) and `pii_possible` (low confidence, test data, or people's names alone, a note), `secret` (a column of passwords or keys, a note), `rule` (a rule in the data with exceptions, confidence high, a warning), `design` (a copied column whose copies differ, a note), `duplicates` (possible duplicates, confidence high, a warning), `dates_meaning` (most rows break a date order found by name, a note), `check` and `check_warning` (a check of your own), `values` (a value or row that looks wrong, confidence high, a warning), `repeated_key` (a key that rows share: a problem when a link points at it, else a warning), `lines` (broken lines of a CSV file, or lines that are no rows), `table`, `empty_table`, `totals`, `cycle`, `possible_links`, `skipped`, `input` |
| `message` | one plain sentence |
| `table`, `link`, `check`, `rule` | optional: the table name, link `id`, check `id` (totals, dates, your own) or rule `id` (rules, duplicates, value checks) it is about |
| `rows` | optional: orphan rows (kind `orphans`), rows whose value is in another part (kind `other_part`), mismatched parent rows (kind `totals`), rows that break a rule (kinds `rule` and `design`), rows beyond the first of each group (kind `duplicates`), rows with such a value (kind `values`), rows that share a key (kind `repeated_key`), lines (kind `lines`) |

## `tables[]`

| Field | Meaning |
|---|---|
| `name` | table name (file name without extension, or the SQLite table name) |
| `source`, `format` | where the table came from (file, SQLite or database table, sub-folder, sheet, zip member, DataFrame) and `csv`, `parquet`, `sqlite`, `postgresql`, `mysql`, or `dataframe`, `json`, `excel`, `duckdb`, `sql` |
| `rows`, `column_count` | sizes |
| `primary_key` | `{column, origin, score}` or `null`. `origin` is `declared` (SQLite) or `inferred` (found in the data, the best of `key_candidates`) |
| `declared_primary_key` | the declared key columns (SQLite), possibly more than one |
| `key_candidates[]` | `{column, score, declared, reasons[]}`: single columns that are unique and never empty, best first. A column that is clearly meant as the key and has a few repeated or empty values is one too; `reasons` says so, and a finding of kind `repeated_key` has the rows |
| `columns[]` | column profiles, below |
| `warnings[]` | table-level warnings |
| `lines[]` | CSV files: lines that are no rows, or broken: `{kind, rows, line_numbers[], severity, message}`. `kind`: `too_long`, `too_short`, `open_quote`, `cut_off`, `names_again`, `names_row`, `total`, `note`, `above`, `empty`, `no_names`, `few_names` |
| `estimated_rows` | databases: the row count from the server's statistics, before reading |
| `comment` | the comment stored with the table in the database or SQL file, or `null` |
| `composite_key` | a key of more than one column, or `null`: `{columns, origin, unique, rows_with_empty, repeated, reasons}`. `origin` is `declared` (checked in the data; when `unique` is false a `declared_key_broken` problem says so) or `inferred` (the smallest combination of key-like columns that is unique and never empty, for a table with no single-column key; or, in a table without IDs, the fewest columns that tell all rows apart, such as a country and a year: when `unique` is false there, a `repeated_key` entry of `value_checks` has the rows that share one) |
| `sample` | `{rows_read, estimated_rows}` when only part of the table was read (`--sample`; files too), else `null`. also `method` (`first` or `random`) and `note` (how the random sample was taken, e.g. `TABLESAMPLE SYSTEM (2.5%)` or `random ranges of account_id`, or why it fell back to the first rows) |

### `tables[].columns[]`

| Field | Meaning |
|---|---|
| `name`, `position` | column name and 0-based position |
| `type` | what the report shows: `integer`, `decimal`, `text`, `date`, `timestamp`, `boolean`, `empty` (no values: the reports then show `declared_type`), `other` |
| `kind` | what the values look like; `integer` with `storage` `VARCHAR` means whole numbers kept as text (an ID-like column) |
| `storage` | the DuckDB type the values were held in |
| `id_like` | the column holds identifiers or codes (by its name, or because values have leading zeros) |
| `read_as_text_reason` | why the values were kept as text, or `null` |
| `personal_data` | `{kind, label, confidence, reasons, share, test_data}` when the column looks like personal data (`email`, `phone`, `person_name`, `address`, `national_id`, `card_number`, `ip_address`, `date_of_birth`) or like a password or key (`secret`), else `null`. The confidence is `high`, `medium` or `low` |
| `values_hidden` | why no value of this column is in the file: `personal data` (with `--mask-pii`) or `secret` (always). Its `top_values`, `min`, `max` and `histogram` are then empty. `null` when its values are treated like any others |
| `declared_type` | the type the database, SQL file or Parquet file declares, or `null` |
| `nullable`, `default`, `comment` | what the source declares: `false` for NOT NULL (`null` when it declares nothing, as in a CSV file), the default as it is written there, and the comment stored with the column |
| `key_candidate` | unique and never empty (and short enough to be a key) |
| `nulls`, `null_share` | empty values |
| `distinct`, `distinct_share` | how many different values; that number as a share of the rows with a value |
| `distinct_after_trim_and_case` | text only: how many different values are left after trimming spaces and lower-casing |
| `unique` | every non-null value is different |
| `min`, `max`, `mean` | ranges; `mean` for numbers only |
| `length` | text only: `{min, max, avg}` length in characters |
| `top_values[]` | `{value, count}`, only when some value repeats: every value when there are at most 20 different ones, else the 5 most common |
| `histogram` | numbers and dates: `{per_value, bins: [{from, to, count}]}`, up to 12 bins; `per_value` true when each bin is one value. For dates also `below` and `above`: rows with a day before the year 1000 or after 2199, which are in no bin |
| `warnings[]` | for example "12 values start or end with spaces" |

## `links[]`

A link says: every value of `child.column` should be a value of `parent.column`.

| Field | Meaning |
|---|---|
| `id` | `"child_table.child_column -> parent_table.parent_column"` |
| `child`, `parent` | `{table, column}`. also `columns`, the column list; for a link of more than one column it has several, and `column` holds the display form `(order_id, line_no)` (so `id` is `line_notes.(order_id, line_no) -> lines.(order_id, line_no)`) |
| `status` | `declared` (declared in the database, and checked like the others), `configured` (accepted in relational-profiler.yml, and checked like the others), `inferred` (found from the data with a score at or above `min_score`, the best parent for that column), `possible` (under the threshold, or a second-best parent; see `note`), `rejected` (not taken as a link although the values fit: see `guard` and `reason`) |
| `declared` | true for declared links |
| `score` | 0..1, or `null` for a declared link whose values were not compared |
| `score_parts` | `{overlap, name, type, distinct_ratio}`, each 0..1. score = 0.5 overlap + 0.3 name + 0.1 type + 0.1 distinct_ratio, and then limited as `guard` says |
| `match` | `{child_distinct, parent_distinct, matched_distinct, containment, after_trim_and_case, after_leading_zeros}`: how many of the child's different values are found in the parent, exactly and after clean-up |
| `evidence[]` | plain sentences: the values found, the names, the types, and what held the score back |
| `guard` | why the score was limited, in one sentence ([small numbers match by chance](links.md#small-numbers-that-match-by-chance)), else `null` |
| `reason` | the same in a few words ("whole numbers 1–60, names don't match"), else `null` |
| `fits_into` | status `rejected` only: up to 3 `{table, column, share, parent_keys}`, every key the column's values fit inside, the best fit (fewest keys) first. The link itself is about the first one |
| `note` | why a link is `possible` or `rejected`, else `null` |
| `health` | links that count (`declared`, `configured`, `inferred`), else `null`; below |

### `links[].health`

| Field | Meaning |
|---|---|
| `child_rows`, `child_nulls` | rows in the child table; rows with no value in the link column (a blank text is one, unless the link is declared) |
| `orphans` | `{rows, share, distinct_values, samples[], fixed_by_trim_and_case, fixed_by_leading_zeros}`. `rows`: child rows with a value that is not in the parent. `share`: of the rows that have a value. `samples`: up to 5 `{value, count}`. The two `fixed_by` counts say how many orphan rows would match after trimming spaces and ignoring case, and after also removing leading zeros. `child_key` (the child table's key column, or `null`), `rows_by_key` (up to 10 `{key, value}`: the orphan rows by their own key, sorted; empty with `--no-values`), `sql` (plain SQL that lists every orphan row; runs in SQLite, DuckDB and PostgreSQL). `in_other_parts` `{rows, tables[]}`, only when there are any: rows whose value is not in the parent, but in [another part or version of it](links.md#files-that-are-parts-or-versions-of-one-table); they are not in `rows` |
| `cardinality` | `1:1` (no parent has more than one child) or `1:N`; `null` when no child row matches |
| `optional` | some child rows have no value (the link is optional) |
| `children_per_parent` | `{min, avg, max}` over parents that have children |
| `join_coverage` | `{parent_keys, parents_with_children, share}`: how many parent rows are used |
| `self_reference` | the link stays inside one table |
| `self_pointing_rows` | self-references only: rows whose value points at the row itself |
| `sampled` | `{child, parent}`, which side was read as a sample. when the parent was, the child's values are looked up in the parent key on the server: `orphans.checked_on_server` is `true`, and for a sampled child `orphans.estimated_rows` estimates the orphan rows in the whole table. for files, the parent file's key column is read in full instead, and `orphans.checked_in_full_file` is `true`. When that is not possible (no index on the parent key, or the lookup failed), `orphans.checked` is `false`, `orphans.rows` is `null` ("not checked", never 0), `orphans.not_checked_reason` says why, and `suggested_index` holds the `CREATE INDEX` statement that would make the check possible, a suggestion that is never run. When the child table is empty, `orphans.checked` is `false`, `orphans.rows` is `null` and `not_checked_reason` is `"no rows"`. With both sides sampled, `join_coverage.parents_with_children` and `share` are `null` (unknown) |

## `cycles[]`

`{tables: [a, b, c], links: [ids]}`: `a` references `b`, `b` references `c`, `c` references `a`. Self-references
are not cycles here; they are flagged on the link.

## `totals[]` (advisory)

Compares a parent number with what the child rows along a link add up to, one row per parent.

| Field | Meaning |
|---|---|
| `id` | `"orders.total = sum(order_items.line_total)"`, or longer: `"orders.total = sum(order_items.quantity x unit_price) + shipping"` |
| `how` | `sum`, `count` or `average` |
| `parent`, `child` | `{table, column, key, columns[]}`: the compared column and the link column; `columns` has every column that takes part. The child's `column` is `null` when the rows are counted |
| `link` | the link `id` used |
| `origin` | `auto` (found by name), `user` (`--total`) or `config` (relational-profiler.yml) |
| `filters` | `{parent, child}`: the `--where` conditions applied, or `null` |
| `tolerance` | `{absolute, percent}`: a row matches when the gap is at most the larger of the two |
| `parents_compared`, `parent_nulls` | parent rows compared; parent rows skipped because the value is empty |
| `matches`, `mismatches`, `match_share` | counts and share of compared rows |
| `parents_without_children` | compared parents with no child rows (their child sum is 0) |
| `typical_gap` | median absolute gap over mismatched rows |
| `typical_gap_share` | median of gap / child sum over mismatched rows (0.08 = the parent is 8% above) |
| `parent_higher`, `parent_lower` | direction of the mismatches |
| `total_gap` | sum of absolute gaps over mismatched rows |
| `worst[]` | up to 5 `{key, parent_value, child_sum, gap}` with the largest gaps |
| `sql` | SQL that lists the parent rows that differ, with what the total should be, or `null` |
| `summary` | one sentence, e.g. "matches in 94% of 1,000 orders rows; typical gap 3.20 (8% of the child sum)" |
| `explanations[]` | common reasons for the gaps, most rows first: `{pattern, rows, share, message, suggestion}`. `pattern`: `columns` (it adds up with other columns), `copies` (child rows that are there twice), `left_out` (child rows with one status are not counted), `status_value` (the gaps sit in one value of a status-like column of the parent table), `zero_parent`, `no_children`, `ratio` (parent = r x child sum: tax, discount), `difference` (parent = child sum + d: a fee), `rounding`. `suggestion`: an option to try (`--where "orders: status <> 'cancelled'"`, `--tolerance 0.03`) or `null` |

## `rules[]` (advisory)

Rules the rows (almost) always follow, found from the values, and design hints. Missing with `--no-rules`.

| Field | Meaning |
|---|---|
| `id` | stable from run to run, e.g. `customers.zip decides customers.city`; `rules: ignore:` in the links file takes it |
| `kind` | `column_rule` (one column decides another), `conditional` (a status decides whether a column is filled), `derived` (a column computed from others), `date_order` (two dates of a table in order), `overlap` (one period at a time for each employee, product, room...), `row_limit` (an amount that cannot be more than another of the same row), `rare_value` (a rare misspelling of a common value); between two linked tables: `no_rows` (rows without any row in the other table), `two_rows` (more than one where there is always one), `state_rows` (a status decides whether there are any), `kept_date` (a date that repeats the newest or oldest date of the other table), `loop` (a chain that goes in a circle); design hints: `copied_column` (a column that repeats its parent row's value along a link), `code_list` (a short list of codes kept only as text) |
| `table`, `columns` | where |
| `rule` | the rule in plain words |
| `confidence` | `high` when the column names back up what the values show, else `medium`. Only `high` rules with exceptions are findings (kind `rule`) and count for `--fail-on rules` |
| `evidence` | plain sentences |
| `rows_checked`, `exceptions`, `share` | rows the rule was checked on, rows that break it, and their share |
| `examples` | a few breaking rows or groups (fields depend on the kind; empty with `--no-values`, and without personal values with `--mask-pii`) |
| `sql` | SQL that lists the rows that break the rule, or `null` |
| `summary` | one plain sentence |

## `value_checks[]` (advisory)

[Values and rows that look wrong](values.md). With `--no-value-checks` or `--quick` it holds only keys that are not unique.

| Field | Meaning |
|---|---|
| `id` | stable from run to run, e.g. `products.category spellings`; `values: ignore:` in the links file takes it |
| `kind` | about rows: `repeated_key`, `repeated_value`, `copied_rows`, `empty_rows`, `missing` (a link that a few rows leave empty), `stops`, `gap`, `row_count`. About values: `placeholder`, `spelling`, `encoding`, `characters`, `spreadsheet`, `cut_off`, `range`, `far_value`, `wrong_type`, `not_valid`, `format`, `other_column` |
| `table`, `columns` | where; no columns when it is about whole rows |
| `rule` | how it should be, in plain words |
| `confidence` | `high`: the values themselves show it; a finding (kind `values` or `repeated_key`). `medium`: there may be a good reason; listed only |
| `evidence` | plain sentences |
| `rows_checked`, `exceptions`, `share` | rows of the table, the rows it is about, and their share |
| `examples` | a few of them (empty with `--no-values`, without personal values with `--mask-pii`) |
| `sql` | SQL that lists the rows, or `null` |
| `summary` | one plain sentence |

## `checks[]`

Your own checks, in the order written. `summary.checks` counts them by `status`.

| Field | Meaning |
|---|---|
| `id` | the name you gave the check, or the rule in words |
| `kind` | `never_empty`, `unique`, `one_of`, `between`, `matches`, `length`, `row_count`, `newest`, `compare`, `condition` |
| `table`, `columns` | what it is about |
| `rule`, `where`, `allowed`, `level` | the check as understood: in words, its filter, the exceptions allowed (`1%`, `5 rows`), `fail` or `warn` |
| `status` | `pass`, `fail`, `warn` (broken, with level `warn`), `not_checked` |
| `rows_checked`, `exceptions`, `share` | rows looked at and rows that break it; `null` for `row_count` and `newest`, which look at the table as a whole |
| `examples` | up to 10 bad rows: their key and the values the check is about (no personal values with `--mask-pii`) |
| `sql` | lists the rows that break it, or `null` |
| `summary` | one plain sentence |

A failed check is a finding of kind `check` (severity `problem`), one with level `warn` a finding of kind
`check_warning`.

## `duplicates[]` (advisory)

The same person or company entered more than once. Missing with `--no-duplicates`. The compared values are
included, so that a person can judge each pair.

| Field | Meaning |
|---|---|
| `id` | e.g. `customers duplicates` |
| `table`, `columns` | where, and the identity columns that were compared |
| `key` | the key column the group keys are from (`null` with `--no-values`) |
| `rows_compared` | rows with a name to compare |
| `groups[]` | up to 20 `{rows, keys, matched, confidence, values}`: how many rows, their keys (at most 1,000), which columns matched, and the compared values of up to 10 of the rows (empty with `--mask-pii` or `--no-values`) |
| `group_count`, `duplicate_rows` | how many groups; rows beyond the first of each high-confidence group |
| `confidence` | `high` when an e-mail, phone, national ID or date of birth agrees, `medium` when only the address does. Only `high` is a finding (kind `duplicates`) and counts for `--fail-on duplicates` |
| `evidence`, `summary` | plain sentences |
| `sql` | SQL that lists the rows of these groups, one group after the other, or `null` |

## `baseline` (only with `--baseline`)

Problems compared with an earlier run, for the kinds named in `--fail-on` (or orphans and totals). A problem is matched by what it is about (`issue`: `"orphans: <link id>"`, `"totals: <check id>"` or `"rule: <rule id>"`), not by its counts.

| Field | Meaning |
|---|---|
| `baseline` | `{source, generated_at, tool_version}` of the earlier run |
| `checked` | the kinds compared |
| `new`, `fixed`, `unchanged` | `{issue, message}` lists. With `--fail-on`, the run fails only when `new` is not empty |
| `worse` | `{issue, before, now, message}`: unchanged problems with more rows than before |
| `growth_limit`, `grown` | only with `--fail-on-growth`: the limit (`rows:N` or `pct:P`), and the `worse` entries that grew past it, with `extra` rows and `percent` (`null` when there were 0 before); they fail the run |

## `changes`, and the output of `compare --json`

What changed from one state of the data to the next. With `--baseline` it is part of the report, without `rows`.

| Field | Meaning |
|---|---|
| `before`, `now` | `{source, path, generated_at, tool_version, schema_version}` of the two sides |
| `problems` | `new`, `fixed`, `unchanged` and `worse`, as in `baseline` |
| `not_compared` | the `--fail-on` words that only one of the two runs looked for; they are left out, because they would look new or fixed |
| `rows` | one entry per table: `{table, key, before, now, added, removed, changed, same, columns[], added_keys[], removed_keys[], note}`. `columns`: `{column, rows, examples[]}` with `{key, before, now}`. Missing or `null` when two report files were compared, which hold no rows |
| `values` | what the columns hold: `{table, column, change, before, now, value}`. `change`: `empty values` (shares), `new value` and `value gone` (rows with this `value`), or `average`. Only what is more than chance |
| `renamed` | tables that were matched although their names differ: name now -> name before |
| `tables_added`, `tables_removed`, `row_counts` | tables; row counts that moved by more than 10% |
| `columns`, `keys` | columns added, removed, retyped or newly with empty values; keys that changed |
| `links_added`, `links_removed`, `links_changed` | links |
| `personal_data_shown` | how many columns with personal data have values in this file |
