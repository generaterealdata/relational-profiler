# What changed between two runs

```
relational-profiler compare before.json after.json --out changes.html
```

takes the files that two runs of `profile --json` wrote, not the data itself. `--open` opens the page in your browser. It shows:

- the new, fixed and grown problems;
- tables added and removed, and row counts that moved;
- columns added, removed or retyped, and keys that changed;
- links added, removed or changed.

`--json`, `--markdown` and `--fail-on` work as for `profile`: `--fail-on orphans` exits with code 1 when the later run
has new broken links.

A `profile` run with `--baseline OLD.json` gets the same "What changed" section in its report. See
[CI](ci.md#data-with-known-problems) for how to use that on data that already has problems.
