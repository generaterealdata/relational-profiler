# In CI

## GitHub Action

This repository is also an action. It installs the tool, profiles your data, adds the summary to the run page and fails
the job on what you name:

```yaml
jobs:
  data-check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: generaterealdata/relational-profiler@v0.1.1
        with:
          path: data/
          fail-on: orphans,dates
      - uses: actions/upload-artifact@v4       # keep the full report as a download
        if: always()
        with:
          name: relational-profiler-report
          path: relational-profiler-report/
```

| Input | Meaning |
|---|---|
| `path` | the folder or file to profile, relative to the repository root |
| `url-env` | the name of an environment variable holding a database URL; set it from a secret |
| `fail-on` | what fails the job (default `orphans`); see [the list](options.md#failing-a-run) |
| `baseline` | an earlier `report.json`: only problems that are new since then fail the job |
| `mask-pii` | hide the values of personal-data columns (default `true`, because the job summary can be public); `false` shows them |
| `args` | more options, separated by spaces |
| `out-dir` | where the report goes (default `relational-profiler-report`) |
| `extras` | extra drivers to install: `postgres`, `mysql`, `sqlserver`, `oracle`, `excel` |
| `python-version` | the Python to run with (default 3.12) |

The outputs `report` and `json` hold the paths of the two reports.

## Without the action

```yaml
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install relational-profiler
      - name: Profile the data
        run: >
          relational-profiler profile data/
          --out report.html --json report.json --markdown summary.md
          --fail-on orphans --mask-pii
      - name: Summary on the run page
        if: always()
        run: cat summary.md >> "$GITHUB_STEP_SUMMARY"
```

GitHub renders the Mermaid diagram inside the summary. `--mask-pii` keeps [personal values](personal-data.md) out of the
log, the summary and the report. Outside the action it is not on by itself.

## pre-commit

To check seed data before each commit, add to `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/generaterealdata/relational-profiler
    rev: v0.1.1
    hooks:
      - id: relational-profiler
        args: [tests/seed, --fail-on, orphans]
```

It runs when a data file (or `relational-profiler.yml`) changes, writes no files, and prints the summary when something
fails.

## Data with known problems

Failing on every orphan row of an existing database would turn the check red on day one. Save today's state once and
commit it:

```
relational-profiler profile data/ --mask-pii --json relational-profiler-baseline.json
```

(`--mask-pii` because the file goes into the repository). Then add `--baseline relational-profiler-baseline.json` to the CI command (or `baseline:` to the action). The run fails
only on problems that are new since the baseline (a link that was clean and now has orphan rows), and prints and
summarises what is new, fixed and unchanged.

A problem is matched by its link, not by its row count. A link whose orphan count grew is listed as "more rows", but
does not fail the run unless you add `--fail-on-growth` (any growth), `--fail-on-growth rows:10` (more than 10 extra
rows) or `--fail-on-growth pct:5` (more than 5% more rows). Refresh the baseline when you fix things.

Without `--fail-on`, `--baseline` only reports.

## A badge

If your data passes, you can say so in the README of your own project:

```markdown
[![Data checked with relational-profiler](https://img.shields.io/badge/data%20checked%20with-relational--profiler-0e6c8a)](https://www.generaterealdata.com/relational-profiler/?ref=rp-badge)
```
