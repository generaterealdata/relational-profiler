"""Command line: profile, explore, docs, compare and demo.

Exit codes: 0 done, 1 a --fail-on condition was met, 2 bad input or usage, 3 internal error.
"""

from __future__ import annotations

import argparse
import sys
import traceback
from importlib import resources
from pathlib import Path

from .util import group_keys, how_read, is_personal, n_of, not_run, orphans_clean, percent, personal_notice, problems_first
from . import __version__, compare, explore, write_all, write_docs
from .brand import BRAND, CLI_URL, tips
from .keys import DEFAULT_MIN_SCORE
from .loader import InputError
from .dbsource import EXAMPLE_URLS, forget_secrets, is_url, parse_url, redact, url_from_env
from .health import NO_ROWS
from .result import FAIL_ON_CHOICES, Profile, not_looked_for, parse_growth_limit, profile, refuse_quick
from .progress import make_bar
from .session import QUICK_ROWS
from .totals import DEFAULT_TOLERANCE

EXIT_OK, EXIT_FAIL, EXIT_INPUT, EXIT_INTERNAL = 0, 1, 2, 3


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="relational-profiler",
        description="Understand a whole database, not one table. profile finds problems, explore shows charts and "
                    "statistics, docs writes documentation, all makes these three in one go, compare shows what changed. "
                    "Describes data; never generates it. Nothing is sent anywhere.",
    )
    p.add_argument("--version", action="version", version=f"relational-profiler {__version__}")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")

    pr = sub.add_parser("profile", help="find problems: broken links, wrong totals, odd values",
                        usage="relational-profiler profile DATA [options]",
                        description="Use this when you want to know what is wrong with your data: it finds the keys and "
                                    "links between tables, then rows that point to nothing, totals that do not add up, "
                                    "values that look wrong, broken rules and personal data. " + INPUTS)
    _data(pr)
    pr.add_argument("--out", metavar="FILE.html", help="write the report (default report.html when no output is named)")
    pr.add_argument("--open", action="store_true", help=OPEN)
    pr.add_argument("--print-only", action="store_true", help="print the summary and write no file")
    pr.add_argument("--json", metavar="FILE.json", help="write every finding as JSON; compare and --baseline read this file")
    pr.add_argument("--markdown", metavar="FILE.md", help="write a short Markdown summary ('-' for stdout), e.g. for a "
                                                          "pull-request comment")
    pr.add_argument("--fail-on", action="append", default=[], metavar="WHAT",
                    help=f"exit with code 1 when these are found: {', '.join(FAIL_ON_CHOICES)} (comma-separated or repeated)")
    _values(pr)
    pr.add_argument("--quick", action="store_true",
                    help=f"a first look at large data, in a fraction of the time: at most {QUICK_ROWS:,} random rows of each "
                         f"table (--sample sets another number), and only columns, links, orphans and personal data. "
                         f"Never a full check: every output says so")
    _reading(pr)
    ad = _advanced(pr)
    ad.add_argument("--baseline", metavar="FILE.json",
                    help="the report.json of an earlier run: print what is new, fixed and unchanged since then, and "
                         "with --fail-on fail only on problems that are new")
    ad.add_argument("--fail-on-growth", nargs="?", const="", default=None, metavar="LIMIT",
                    help="with --baseline: also fail when a problem that was already there grew: by any amount, or "
                         "past a limit, rows:N (more than N extra rows) or pct:P (more than P%% more rows)")
    ad.add_argument("--orphans-out", metavar="FOLDER",
                    help="write one CSV file per link with orphans into FOLDER, holding the full offending rows, personal data "
                         "included (files of the same name are replaced; other files are left alone)")
    ad.add_argument("--rows-out", metavar="FOLDER",
                    help="write the rows behind each finding into FOLDER as CSV files, personal data included unless --mask-pii is given, "
                         "with a list of all findings (findings.csv)")
    ad.add_argument("--save-checks", metavar="FILE.yml",
                    help="write what holds in the data today (links, totals, date orders, keys, columns that are never empty, lists of "
                         "codes) as a links file, to check newer data with --config FILE.yml")
    ad.add_argument("--mmd", metavar="FILE.mmd", help="write the diagram of the tables as Mermaid text")
    ad.add_argument("--dbml", metavar="FILE.dbml", help="write the tables, keys and links as DBML (dbdiagram.io)")
    ad.add_argument("--dictionary", metavar="FILE.md", help="write a Markdown data dictionary (one section per table, one row "
                                                            "per column)")
    ad.add_argument("--min-score", type=float, default=None, metavar="S",
                    help=f"lowest score (0..1) for a link found in the data to count (default {DEFAULT_MIN_SCORE})")
    ad.add_argument("--total", action="append", default=[], metavar="PARENT.COL=CHILD.COL",
                    help="add a totals check, e.g. orders.total=order_items.line_total, \"orders.total = order_items.quantity x price\" "
                         "or \"customers.order_count = count(orders)\" (repeatable)")
    ad.add_argument("--where", action="append", default=[], metavar='"TABLE: CONDITION"',
                    help="row filter for the totals check, a DuckDB SQL condition, e.g. "
                         "\"orders: status <> 'cancelled'\" (repeatable, one per table)")
    ad.add_argument("--tolerance", type=float, default=None, metavar="X",
                    help=f"a total matches when the gap is at most X (default {DEFAULT_TOLERANCE})")
    ad.add_argument("--tolerance-pct", type=float, default=None, metavar="P",
                    help="...or at most P percent of the parent value, whichever is larger (default 0)")
    ad.add_argument("--no-auto-totals", action="store_true",
                    help="only run the totals checks given with --total")
    ad.add_argument("--no-duplicates", action="store_true",
                    help="do not look for the same person or company entered more than once")
    ad.add_argument("--no-rules", action="store_true",
                    help="do not look for rules inside the data (one column deciding another, computed columns, ...)")
    ad.add_argument("--no-value-checks", action="store_true",
                    help="do not look for values and rows that look wrong (placeholders, broken letters, two spellings, ...)")

    ex = sub.add_parser("explore", help="see the data: charts and statistics",
                        usage="relational-profiler explore DATA [options]",
                        description="Use this when you want to see what your data looks like: charts and statistics for every "
                                    "column, which columns go together, and figures across linked tables. " + INPUTS)
    _data(ex)
    ex.add_argument("--out", metavar="FILE.html", default="explore.html", help="the page to write (default explore.html)")
    ex.add_argument("--open", action="store_true", help=OPEN)
    _values(ex)
    _reading(ex)
    _advanced(ex)

    dc = sub.add_parser("docs", help="document the database: one page per table",
                        usage="relational-profiler docs DATA [options]",
                        description="Use this when you want documentation of a database that you can open offline and keep in "
                                    "git: an index with search and a diagram, and a page per table with its columns, keys, "
                                    "links and rules. A file with only CREATE TABLE statements is enough. " + INPUTS)
    _data(dc)
    dc.add_argument("--out-dir", metavar="FOLDER", default="database-docs",
                    help="the folder to write (default database-docs)")
    dc.add_argument("--format", choices=("html", "markdown", "both"), default="html",
                    help="html (default): pages that open offline; markdown: README.md and a file per table, which GitHub and "
                         "GitLab show as pages; or both")
    dc.add_argument("--open", action="store_true", help=OPEN)
    dc.add_argument("--descriptions", metavar="FILE.yml",
                    help="your own descriptions of tables and columns (default: descriptions.yml in the output folder). New "
                         "tables are added to it, your text is never changed")
    dc.add_argument("--with-values", action="store_true",
                    help="add example values to the columns (default: no data values at all)")
    dc.add_argument("--mask-pii", action="store_true", help="with --with-values: no example values for personal data")
    _reading(dc)
    _advanced(dc)

    al = sub.add_parser("all", help="all three in one go, as pages that are linked with each other",
                        usage="relational-profiler all DATA [options]",
                        description="Use this when you want everything: it reads the data once and writes the problems "
                                    "(report.html), the charts (explore.html) and the documentation (docs/index.html) into one "
                                    "folder. Run it again later, and one more page (changes.html) says what changed since the "
                                    "last time. " + INPUTS)
    _data(al)
    al.add_argument("--out-dir", metavar="FOLDER", default="relational-profiler-pages",
                    help="the folder to write (default relational-profiler-pages)")
    al.add_argument("--open", action="store_true", help=OPEN)
    _values(al)
    _reading(al)
    _advanced(al)

    cp = sub.add_parser("compare", help="see what changed between two copies of the data, or two runs",
                        usage="relational-profiler compare OLD NEW [options]",
                        description="Use this when you want to know what changed: rows that are new, gone or changed; problems that are "
                                    "new, fixed or have grown; tables, columns, keys and links. OLD and NEW are two states of the "
                                    "data (each a folder, a file, a database URL, or env:NAME for a URL in an environment variable), "
                                    "or JSON files written with profile --json, which hold no rows. Writes a page (changes.html by default).")
    cp.add_argument("before", metavar="OLD", help="the older data (a folder, a file, a database URL or env:NAME), or the JSON file of an earlier run")
    cp.add_argument("after", metavar="NEW", help="the newer data, or the JSON file of a later run")
    cp.add_argument("--out", metavar="FILE.html", help="write the page (default changes.html when no output is named)")
    cp.add_argument("--open", action="store_true", help=OPEN)
    cp.add_argument("--json", metavar="FILE.json", help="write the changes as JSON")
    cp.add_argument("--markdown", metavar="FILE.md", help="write a Markdown summary ('-' for stdout)")
    cp.add_argument("--fail-on", action="append", default=[], metavar="WHAT",
                    help=f"exit with code 1 when there are new problems of these kinds: {', '.join(FAIL_ON_CHOICES)}; or rows: when any row is "
                         f"new, gone or changed")
    _values(cp)
    cp.add_argument("-q", "--quiet", action="store_true", help="print only failures and errors")
    _links_file(cp.add_argument_group("advanced"))
    _databases(cp, "tables estimated above N rows need --full (default 5,000,000)")

    dm = sub.add_parser("demo", help="try all of it on a small demo dataset",
                        description="Use this to see every output before you try your own data: it runs profile, explore and docs "
                                    "on a small demo dataset that ships with the package. The data has planted problems: orphan "
                                    "rows, totals that are off, codes with leading zeros, values with stray spaces, dates out of "
                                    "order, a customer entered twice.")
    dm.add_argument("--out-dir", default="relational-profiler-demo", metavar="DIR",
                    help="where to write the pages and every other output "
                         "(default ./relational-profiler-demo)")
    dm.add_argument("--open", action="store_true", help=OPEN)
    dm.add_argument("-q", "--quiet", action="store_true", help="print only errors")
    return p


INPUTS = ("Reads a folder (one table per file) or a single file: CSV, Parquet, JSON, Excel, zip, SQLite, DuckDB or an SQL dump; "
          "or a PostgreSQL, MySQL, MariaDB, SQL Server or Oracle database, which is only read. For a database, prefer "
          "--url-env: a URL typed on the command line stays in your shell history.")
OPEN = "open the page in your browser when it is written"


def _data(pr) -> None:
    pr.add_argument("path", nargs="?", metavar="DATA", help="folder, a file, or a database URL "
                                                            "(postgresql://user:password@host:5432/dbname, mysql://..., "
                                                            "sqlserver://..., oracle://...)")


def _values(pr) -> None:
    pr.add_argument("--mask-pii", action="store_true",
                    help="hide the values of columns that look like personal data; what is found stays the same. Passwords and "
                         "keys are always hidden")
    pr.add_argument("--no-values", action="store_true",
                    help="stricter: leave every data value out (common values, samples, smallest and largest text)")


def _reading(pr) -> None:
    """The common options on reading, the last ones before the advanced ones."""
    pr.add_argument("--sample", type=int, metavar="N",
                    help="read at most N rows of each table; links are still checked against every key of the whole "
                         "table or file")
    pr.add_argument("--url-env", metavar="NAME",
                    help="read the database URL from this environment variable, e.g. DATABASE_URL")
    pr.add_argument("-q", "--quiet", action="store_true", help="print only failures and errors")


def _advanced(pr):
    """The options that few people need: the same for profile, explore and docs. Returns the group, for more of them."""
    ad = pr.add_argument_group("advanced")
    ad.add_argument("--name", metavar="TEXT",
                    help="the title (default: the folder or file name; for a folder named csv, data, "
                         "export, output, ... the name of the folder above it)")
    _links_file(ad)
    ad.add_argument("--no-tips", action="store_true",
                    help="leave the tips out of the pages and the terminal (the credit line stays)")
    ad.add_argument("--sample-method", choices=("first", "random"), default="first",
                    help="with --sample: first (default) reads the first N rows, usually the oldest; random reads "
                         "random rows (files), random pages (PostgreSQL, SQL Server, Oracle) or random ranges of a "
                         "whole-number primary key (MySQL, MariaDB)")
    _databases(pr, "tables estimated above N rows need --sample or --full (default 5,000,000)")
    return ad


def _links_file(ad) -> None:
    cf = ad.add_mutually_exclusive_group()
    cf.add_argument("--config", metavar="FILE.yml",
                    help="the links file (links that you know are right or wrong, totals checks, filters, what to ignore); by "
                         "default relational-profiler.yml beside the data is used when there is one")
    cf.add_argument("--no-config", action="store_true", help="do not use a links file, even if one is there")


def _databases(pr, max_rows: str) -> None:
    db = pr.add_argument_group("advanced, for databases (they are only read, never written to)")
    db.add_argument("--schema", action="append", default=[], metavar="NAME",
                    help="the schema (on MySQL: the database) to read; repeatable or comma-separated "
                         "(default: every schema of your own, no system schemas)")
    db.add_argument("--full", action="store_true",
                    help="read every table in full, also the ones above --max-rows")
    db.add_argument("--max-rows", type=int, metavar="N", help=max_rows)
    db.add_argument("--timeout", type=float, metavar="SECONDS",
                    help="time limit for each statement on the server (default 60)")


def _fail_on(values: list[str], choices=FAIL_ON_CHOICES) -> list[str]:
    out = []
    for v in values:
        for part in v.split(","):
            part = part.strip().lower()
            if part and part not in out:
                if part not in choices:
                    raise InputError(f"--fail-on: unknown condition '{part}'. Choose from: "
                                     f"{', '.join(choices)}")
                out.append(part)
    return out


def _say(quiet: bool, *lines: str) -> None:
    if not quiet:
        for line in lines:
            print(redact(line))


def _verdict(s: dict) -> str:
    """The first line: `5 problems, 5 things to check`."""
    problems = n_of(s["problems"], "problem") if s["problems"] else "No problems found"
    return f"{problems}, {n_of(s['warnings'], 'thing') if s['warnings'] else 'nothing'} to check"


def _more(items: list, shown: int) -> list[str]:
    """The last line of a list that is cut off."""
    return [f"  ... and {len(items) - shown:,} more"] * (len(items) > shown)


def _console_summary(p: Profile) -> list[str]:
    d = p.data
    s = d["summary"]
    lk = s["links"]
    lines = [f"relational-profiler {__version__}: {d['source']['name']} ({d['source']['kind']}): "
             f"{n_of(s['tables'], 'table')}, {n_of(s['columns'], 'column')}, {n_of(s['rows'], 'row')}"]
    lines += [f"{x}." for x in d.get("notices") or []]
    skipped = not_run(d)
    lines += [f"Links: {lk['declared']} declared, "
             + (f"{lk['configured']} from the links file, " if lk.get("configured") else "")
             + f"{lk['inferred']} found in the data, "
             f"{lk['possible']} possible (check by hand), {lk['rejected']} not taken as links"]
    if d.get("config"):
        lines.insert(len(lines) - 1, f"Links file: {d['config']['path']}")
    if d["source"].get("server"):
        lines.insert(1, f"Server: {d['source']['server']}, {how_read(d['source']['kind'])}")
    v = d.get("declared_vs_found")
    if v and s["rows"]:
        lines.append(f"Declared vs found: {len(v['declared'])} declared ({len(v['declared_broken'])} broken by the "
                     f"data), {len(v['found_only_in_data'])} found only in the data")
    bad = [l for l in p.accepted_links if l["health"] and l["health"]["orphans"]["rows"]]
    no_rows = [l for l in p.accepted_links if l["health"]
               and l["health"]["orphans"].get("not_checked_reason") == NO_ROWS]
    if bad:
        lines.append(f"Orphans: {s['orphan_rows']:,} {'row' if s['orphan_rows'] == 1 else 'rows'} in {len(bad)} "
                     f"link{'s' if len(bad) != 1 else ''}")
        for l in bad[:15]:
            o = l["health"]["orphans"]
            share = percent(o["share"])
            line = f"  {l['id']}: {o['rows']:,} {'row' if o['rows'] == 1 else 'rows'} ({share})"
            if o.get("rows_by_key"):
                keys = ", ".join(str(r["key"]) for r in o["rows_by_key"][:5])
                line += f"; {l['child']['table']}.{o['child_key']} {keys}{', ...' if o['rows'] > 5 else ''}"
            lines.append(line)
        lines += _more(bad, 15)
    else:
        nothing = no_rows and len(no_rows) == len(p.accepted_links)
        state = orphans_clean(d, bool(no_rows or s.get("links_not_checked")))
        lines.append(f"Orphans: {'not checked: no rows' if nothing else state}")
    if no_rows and len(no_rows) < len(p.accepted_links):
        ids = ", ".join(l["id"] for l in no_rows[:5]) + (", ..." if len(no_rows) > 5 else "")
        lines.append(f"Not checked, no rows: {n_of(len(no_rows), 'link')} ({ids})")
    unchecked = [l for l in p.accepted_links if l["health"] and l["health"]["orphans"].get("checked") is False
                 and l not in no_rows]
    if unchecked:
        lines.append(f"Not checked: {n_of(len(unchecked), 'link')}")
        for l in unchecked[:15]:
            o = l["health"]["orphans"]
            lines.append(f"  {l['id']}: not checked ({o['not_checked_reason']})")
            if o.get("suggested_index"):
                lines.append(f"    suggested index (never run by this tool): {o['suggested_index']}")
        lines += _more(unchecked, 15)
    own = d.get("checks") or []
    if own:
        n = s["checks"]
        lines.append(f"Your checks: {n['pass']} passed, {n['fail']} failed, {n['warn']} to look at"
                     + (f", {n['not_checked']} not checked" if n["not_checked"] else ""))
        others = [r for r in own if r["status"] != "pass"]
        lines += [f"  {r['status'].replace('_', ' ')}: {r['id']}: {r['summary']}" for r in others[:15]] + _more(others, 15)
    if d["totals"] and "totals" not in skipped:
        lines.append(f"Totals: {n_of(len(d['totals']), 'check')}, "
                     f"{s['totals_with_mismatches']} with gaps")
        shown, more = problems_first(d["totals"], "mismatches", 10)
        for r in shown:
            lines.append(f"  {r['id']}: {r['summary']}")
            for x in r.get("explanations") or []:
                lines.append(f"    - {x['message']}" + (f" (try {x['suggestion']})" if x["suggestion"] else ""))
        lines += [f"  ... and {more:,} more"] * bool(more)
    dates = d.get("date_checks") or []
    if dates and "dates" not in skipped:
        bad_dates = [r for r in dates if r["violations"] and not r.get("likely_meaning_differs")]
        meaning = sum(1 for r in dates if r.get("likely_meaning_differs"))
        lines.append(f"Dates: {n_of(len(dates), 'check')}, {len(bad_dates):,} out of order"
                     + (f"; in {n_of(meaning, 'more pair')} one of the dates probably means something else" if meaning else ""))
        lines += [f"  {r['id']}: {r['summary']}" for r in bad_dates[:10]] + _more(bad_dates, 10)
    broken = [r for r in d.get("rules") or [] if r["exceptions"] and r["kind"] not in ("copied_column", "code_list")]
    if d.get("rules") is not None and "rules" not in skipped:
        lines.append(f"Rules in the data: {s.get('rules', 0)} found, {len(broken)} with exceptions")
        lines += [f"  {r['id']} ({r['confidence']}): {r['summary']}" for r in broken[:10]] + _more(broken, 10)
    odd = [f for f in d["findings"] if f["kind"] in ("values", "repeated_key")]
    if odd or "values" not in skipped and d["settings"].get("auto_values"):
        lines.append(f"Values: {n_of(len(odd), 'finding')}" if odd else "Values: none that look wrong")
        lines += [f"  {f['message']}" for f in odd[:15]] + _more(odd, 15)
    dups = [r for r in d.get("duplicates") or [] if r["confidence"] == "high"]
    if dups:
        lines.append(f"Possible duplicates: {n_of(sum(r['duplicate_rows'] for r in dups), 'extra row')} in "
                     f"{n_of(len(dups), 'table')}")
        for r in dups[:10]:
            keys = "; ".join(group_keys(g) for g in r["groups"][:5] if g["keys"])
            lines.append(f"  {r['table']}: {r['summary']}" + (f": keys {keys}" if keys else ""))
            for g in [g for g in r["groups"] if g["values"]][:5]:
                lines.append("    " + "; ".join(", ".join(str(v) for v in row.values() if v is not None) for row in g["values"]))
        lines += _more(dups, 10)
    personal = [(t["name"], c) for t in d["tables"] for c in t["columns"] if is_personal(c)]
    if personal:
        lines.append(f"Personal data: {n_of(len(personal), 'column')}"
                     + ("" if s["personal_data_shown"] else " (values not shown)"))
        for table, c in personal[:15]:
            f = c["personal_data"]
            lines.append(f"  {table}.{c['name']}: {f['label']} ({f['confidence']}"
                         + (", test data)" if f["test_data"] else ")"))
        lines += _more(personal, 15)
    secrets = [f"{t['name']}.{c['name']}" for t in d["tables"] for c in t["columns"] if c["values_hidden"] == "secret"]
    if secrets:
        lines.append(f"Passwords or keys: {', '.join(secrets[:15])}{', ...' if len(secrets) > 15 else ''} (values never shown)")
    if d["cycles"]:
        lines.append(f"Cycles: {len(d['cycles'])}")
    if d["skipped"]:
        lines.append(f"Skipped: {', '.join(x['file'] for x in d['skipped'][:10])}" + (f" and {len(d['skipped']) - 10:,} more" if len(d["skipped"]) > 10 else ""))
    if d.get("baseline"):
        lines += _baseline_lines(d["baseline"])
    return [_verdict(s), "", *lines]


def _personal_printed(d: dict) -> int:
    """How many columns of personal data have a value in the terminal summary: row keys and possible duplicates."""
    keys = {(l["child"]["table"], (l["health"] or {}).get("orphans", {}).get("child_key")) for l in d["links"]
            if (l["health"] or {}).get("orphans", {}).get("rows_by_key")}
    for r in d.get("duplicates") or []:
        keys |= {(r["table"], c) for c in [r["key"], *(c for g in r["groups"] for row in g["values"] for c in row)] if r["confidence"] == "high"}
    return sum(1 for t in d["tables"] for c in t["columns"] if is_personal(c) and not c["values_hidden"] and (t["name"], c["name"]) in keys)


def _closing(d: dict | None = None, *, shown: int = 0, see: str = "") -> list[str]:
    """The last lines: whether personal data is shown, a tip only when real personal data was found (not with --no-tips),
    the credit, and what to open."""
    lines = [personal_notice(shown)] if shown else []
    tip = next((x for x in tips(d) if x["kind"] == "personal-data"), None) if d else None
    if tip:
        lines.append(f"Tip: a synthetic copy keeps the tables, keys and patterns without real people: {tip['url']}")
    lines.append(f"relational-profiler by {BRAND}: {CLI_URL}")
    return lines + ([see] if see else [])


def _open_page(path, wanted: bool) -> str:
    """The last line, naming the page; with --open the browser shows it, if there is one."""
    if not wanted:
        return f"Open {path} in your browser to see more."
    import webbrowser

    if webbrowser.open(Path(path).resolve().as_uri()):
        return f"Opened {path} in your browser."
    return f"No browser could be started here. Open {path} in your browser to see more."


def _baseline_lines(b: dict) -> list[str]:
    when = (b["baseline"].get("generated_at") or "?").replace("T", " ").replace("+00:00", " UTC")
    lines = [f"Compared with the baseline (run of {when}): {len(b['new'])} new, {len(b['fixed'])} fixed, "
             f"{len(b['unchanged'])} unchanged"]
    for label, items in (("new", b["new"]), ("fixed", b["fixed"])):
        for x in items[:20]:
            lines.append(f"  {label}: {x['message']}")
    for x in b["worse"][:20]:
        lines.append(f"  worse: {x['issue']}: {x['before']:,} -> {n_of(x['now'], 'row')}")
    return lines


def _write_outputs(p: Profile, out, json_path, mmd, markdown, dbml=None, dictionary=None) -> list[str]:
    written = []
    if out:
        written.append(str(p.write_html(out)))
    if json_path:
        written.append(str(p.write_json(json_path)))
    if mmd:
        written.append(str(p.write_mermaid(mmd)))
    if markdown == "-":
        sys.stdout.write(redact(p.markdown()))
    elif markdown:
        written.append(str(p.write_markdown(markdown)))
    if dbml:
        written.append(str(p.write_dbml(dbml)))
    if dictionary:
        written.append(str(p.write_data_dictionary(dictionary)))
    return written


def _personal_rows(a, folder, columns: list[str]) -> None:
    if columns and not a.quiet:
        print(f"relational-profiler: note: the files in {folder} hold full rows, with personal data in "
              f"{_listed(columns)}. Keep them out of shared places.", file=sys.stderr)


def cmd_profile(a) -> int:
    fail_on = _fail_on(a.fail_on)
    out = a.out
    if a.print_only:
        wanted = [o for o, v in (("--out", a.out), ("--json", a.json), ("--markdown", a.markdown), ("--mmd", a.mmd), ("--dbml", a.dbml),
                                 ("--dictionary", a.dictionary), ("--orphans-out", a.orphans_out), ("--rows-out", a.rows_out), ("--save-checks", a.save_checks),
                                 ("--open", a.open)) if v]
        if wanted:
            raise InputError(f"--print-only writes no file, so it cannot be used with {', '.join(wanted)}. Leave one of them out")
    elif a.open or not (a.out or a.json or a.mmd or a.markdown or a.dbml or a.dictionary):
        out = a.out or "report.html"
    quiet = a.quiet or a.markdown == "-"
    if a.fail_on_growth is not None:
        if not a.baseline:
            raise InputError("--fail-on-growth needs --baseline: growth is measured against an earlier run")
        parse_growth_limit(a.fail_on_growth)  # a bad limit is an input error before any work
    if a.quick:
        refuse_quick(fail_on, True)
        if a.baseline:
            raise InputError("--quick reads part of the data, so it cannot be compared with a baseline")
    baseline = _read_report(a.baseline, "--baseline needs a JSON file written with profile --json") if a.baseline else None
    source, how = _input(a)
    p = profile(source, min_score=a.min_score, totals=a.total, where=a.where, tolerance=a.tolerance,
                tolerance_pct=a.tolerance_pct, auto_totals=False if a.no_auto_totals else None,
                auto_rules=False if a.no_rules else None, quick=a.quick,
                auto_duplicates=False if a.no_duplicates else None, auto_values=False if a.no_value_checks else None,
                include_values=not a.no_values, mask_pii=a.mask_pii, orphans_out=a.orphans_out, rows_out=a.rows_out,
                save_checks=a.save_checks, **how)
    cmp = p.apply_baseline(baseline, fail_on or [c for c in FAIL_ON_CHOICES if c not in not_looked_for(baseline.data)],
                           a.fail_on_growth) if baseline else None
    written = _write_outputs(p, out, a.json, a.mmd, a.markdown, a.dbml, a.dictionary)
    _say(quiet, *_console_summary(p))
    if a.orphans_out:
        _say(quiet, f"Orphan rows: {n_of(len(p.orphan_files), 'file')} in "
                    f"{a.orphans_out}" + (" (no orphans, nothing written)" if not p.orphan_files else ""))
        _personal_rows(a, a.orphans_out, p.orphan_files_personal)
    if r := p.saved_rows:
        _say(quiet, f"Rows: {n_of(len(r['files']), 'file')} in {r['path']}, one per finding; findings.csv there lists all "
                    f"{n_of(len(p.data['findings']), 'finding')}" + (f" ({r['failed']} could not be listed: it says why)" if r["failed"] else ""))
        _personal_rows(a, a.rows_out, r["personal"])
    if p.saved_checks:
        c = p.saved_checks
        held = [n_of(c[k], noun) for k, noun in (("links", "link"), ("totals", "total"), ("dates", "date order"), ("rules", "rule"), ("checks", "check")) if c[k]]
        _say(quiet, f"What holds today is saved in {c['path']}: {', '.join(held) or 'nothing that is sure'}",
             f"  To check newer data with it: --config {c['path']} --fail-on orphans,totals,dates,checks")
    if written:
        _say(quiet, "Wrote " + ", ".join(written))
    if a.print_only:
        shown, see = _personal_printed(p.data), "No file was written. Leave out --print-only to get the whole report as a page."
    else:
        shown, see = p.data["summary"]["personal_data_shown"], _open_page(out, a.open) if out else ""
    _say(quiet, *_closing(p.data, shown=shown, see=see))
    if cmp is not None:
        failures = [x["message"] for x in cmp["new"]] if fail_on else []
        reasons = [f"--fail-on {','.join(fail_on)}, new since the baseline"] if fail_on else []
        grown = cmp.get("grown") or []
        if grown:
            failures += [f"grew from {g['before']:,} to {n_of(g['now'], 'row')}: {g['message']}" for g in grown]
            reasons.append(f"--fail-on-growth {cmp['growth_limit']}")
        label = "; ".join(reasons)
    else:
        failures = p.failures(fail_on) if fail_on else []
        label = f"--fail-on {','.join(fail_on)}"
    if failures:
        print(f"FAILED ({label}):", file=sys.stderr)
        for f in failures[:50]:
            print(redact(f"  {f}"), file=sys.stderr)
        if len(failures) > 50:
            print(f"  ... and {len(failures) - 50} more", file=sys.stderr)
        return EXIT_FAIL
    return EXIT_OK


def cmd_explore(a) -> int:
    source, how = _input(a)
    x = explore(source, include_values=not a.no_values, mask_pii=a.mask_pii, **how)
    s = x.data["summary"]
    path = x.write_html(a.out)
    _say(a.quiet, f"relational-profiler {__version__}: {x.data['source']['name']}: {n_of(s['tables'], 'table')}, "
                  f"{n_of(s['columns'], 'column')}, {n_of(s['rows'], 'row')}, {n_of(s['links'], 'link')} between tables",
         *([f"{n_of(s['sampled_tables'], 'table')} read as a sample"] if s["sampled_tables"] else []),
         *([f"Personal data: {n_of(s['personal_data_columns'], 'column')}" + ("" if s["personal_data_shown"] else " without values and charts")]
           if s["personal_data_columns"] else []),
         f"Wrote {path}", *_closing(x.data, shown=s["personal_data_shown"], see=_open_page(path, a.open)))
    return EXIT_OK


def cmd_docs(a) -> int:
    if a.open and a.format == "markdown":
        raise InputError("--open shows the HTML pages: use it with --format html or --format both")
    source, how = _input(a)
    x = write_docs(source, a.out_dir, format=a.format, descriptions=a.descriptions, include_values=a.with_values,
                   mask_pii=a.mask_pii, **how)
    see = f"Open {x.index} on GitHub or GitLab, or in an editor that shows Markdown." if a.format == "markdown" else \
        _open_page(x.index, a.open)
    _say(a.quiet, *_docs_summary(x), *_closing(x.data, shown=x.personal_shown, see=see))
    return EXIT_OK


def cmd_all(a) -> int:
    from .diff import in_short

    source, how = _input(a)
    x = write_all(source, a.out_dir, include_values=not a.no_values, mask_pii=a.mask_pii, **how)
    _say(a.quiet, *_console_summary(x.report), "", *_the_pages(x))
    if x.changes:
        _say(a.quiet, f"What changed since last time: {x.folder / 'changes.html'}", f"  {in_short(x.changes.data)}")
    _say(a.quiet, "", *_closing(x.report.data, shown=x.report.data["summary"]["personal_data_shown"], see=_open_page(x.files[0], a.open)))
    return EXIT_OK


def _the_pages(x) -> list[str]:
    return [f"What is wrong with the data:  {x.files[0]}",
            f"What the data looks like:     {x.files[1]}",
            f"Documentation of the tables:  {x.docs.index}"]


def _docs_summary(x) -> list[str]:
    s, links, texts = x.data["summary"], x.data["summary"]["links"], x.descriptions
    lines = [f"relational-profiler {__version__}: {x.data['source']['name']}: {n_of(s['tables'], 'table')}, "
             f"{n_of(s['columns'], 'column')}; links: {links['declared'] + links.get('configured', 0)} declared, "
             f"{links['inferred']} found in the data",
             "Wrote " + " and ".join(str(f) for f in x.files if f.parent == x.folder) + f", with a page for each of {n_of(s['tables'], 'table')}"]
    if not texts.exists:
        lines.append(f"Descriptions: write yours in {texts.path}, then run this again")
    elif x.added:
        lines.append(f"Added to {texts.path} without a description: {_listed(x.added)}")
    if x.unknown:
        lines.append(f"In {texts.path}, but no longer in the database: {_listed(x.unknown)}")
    if texts.problem:
        lines.append(texts.problem)
    if x.removed:
        lines.append(f"Pages removed: {_listed(x.removed)}")
    return lines


def _listed(names: list[str]) -> str:
    return ", ".join(names[:10]) + (f" and {len(names) - 10} more" if len(names) > 10 else "")


def _input(a) -> tuple[str, dict]:
    """What to read, and the options that profile(), explore() and write_docs() share."""
    source = _source(a)
    how = dict(sample=a.sample, sample_method=a.sample_method, config=False if a.no_config else a.config, name=a.name,
               tips=not a.no_tips, progress=_progress(a.quiet))
    if is_url(source):
        parse_url(source)  # learns the password, so nothing printed from here on can show it
        if a.path and _has_password(source):
            _in_the_history("--url-env NAME reads the URL from an environment variable instead")
        how.update(schema=a.schema or None, full=a.full, max_rows=a.max_rows, timeout=a.timeout)
    elif a.schema or a.full or a.max_rows is not None or a.timeout is not None:
        raise InputError("--schema, --full, --max-rows and --timeout are for databases (a URL)")
    return source, how


def _progress(quiet: bool):
    return None if quiet else make_bar() or (lambda line: print(redact(line), file=sys.stderr, flush=True))


def _in_the_history(instead: str) -> None:
    print(f"relational-profiler: note: the password is part of the command line, so it stays in your shell history; {instead}.",
          file=sys.stderr)


def _side(text: str) -> str:
    """OLD or NEW of compare: a path, a URL, or env:NAME for a URL in an environment variable."""
    if not text.lower().startswith("env:"):
        if is_url(text) and _has_password(text):
            _in_the_history("env:NAME in its place reads the URL from an environment variable")
        return text
    url = url_from_env(text[4:])
    if not is_url(url):
        raise InputError(f"{text}: the variable does not hold a database URL (such as {EXAMPLE_URLS})")
    parse_url(url)  # learns the password
    return url


def _source(a) -> str:
    if a.url_env and a.path:
        raise InputError("give either a path / URL or --url-env, not both")
    if a.url_env:
        url = url_from_env(a.url_env)
        if not is_url(url):
            raise InputError(f"--url-env {a.url_env}: the variable does not hold a database URL "
                             f"(such as {EXAMPLE_URLS})")
        return url
    if not a.path:
        raise InputError("name what to read: a folder, a file, a database URL, or --url-env NAME")
    return a.path


def _has_password(url: str) -> bool:
    try:
        return bool(parse_url(url).password)
    except InputError:
        return False


def _read_report(path: str, need: str) -> Profile:
    """The JSON file of an earlier run. need: what the option or command wants, for a clear error."""
    if Path(path).is_dir():
        raise InputError(f"{need}. {path} is a folder")
    try:
        b = Profile.from_json(path)
    except FileNotFoundError:
        raise InputError(f"{need}. There is no file {path}") from None
    except ValueError:  # not JSON, or not even text
        raise InputError(f"{need}. {path} is not one") from None
    if not isinstance(b.data, dict) or "findings" not in b.data or "schema_version" not in b.data:
        raise InputError(f"{need}. {path} is not one")
    if not str(b.data["schema_version"]).startswith("1."):
        raise InputError(f"{path} has schema version {b.data['schema_version']}; this version of relational-profiler reads 1.x")
    return b


def demo_path() -> Path:
    return Path(str(resources.files("relational_profiler").joinpath("demo_data")))


def cmd_compare(a) -> int:
    from .diff import about_the_runs, in_short, rows_in_words, value_in_words

    fail_on = _fail_on(a.fail_on, (*FAIL_ON_CHOICES, "rows"))
    before, after = _side(a.before), _side(a.after)
    quiet = a.quiet or a.markdown == "-"
    try:
        x = compare(before, after, include_values=not a.no_values, mask_pii=a.mask_pii, config=False if a.no_config else a.config, schema=a.schema or None,
                    full=a.full, max_rows=a.max_rows, timeout=a.timeout, progress=_progress(quiet), _always=fail_on)
    except InputError as exc:
        raise InputError(str(exc).replace("Add --sample N to read the first N rows of each table, or --full", "Add --full")) from None  # half of the rows cannot be compared
    failures = x.failures(fail_on) if fail_on else []  # a wrong choice is said before anything is written
    out = a.out if (a.out or a.json or a.markdown) and not (a.open and not a.out) else "changes.html"
    written = [str(x.write_html(out))] if out else []
    if a.json:
        written.append(str(x.write_json(a.json)))
    if a.markdown == "-":
        sys.stdout.write(redact(x.markdown()))
    elif a.markdown:
        written.append(str(x.write_markdown(a.markdown)))
    c = x.data
    _say(quiet, *(f"{line}." for line in about_the_runs(c)), f"What changed: {in_short(c)}")
    if c["rows"] is not None:
        _say(quiet, "Rows:", *(f"  {line}" for line in rows_in_words(c)))
    if c["values"]:
        _say(quiet, "What the columns hold:", *(f"  {v['table']}.{v['column']}: {value_in_words(v)}" for v in c["values"][:15]),
             *([f"  ... and {len(c['values']) - 15} more"] if len(c["values"]) > 15 else []))
    if written:
        _say(quiet, "Wrote " + ", ".join(written))
    _say(quiet, *_closing(shown=c["personal_data_shown"], see=_open_page(out, a.open) if out else ""))
    if failures:
        print(redact(f"FAILED (--fail-on {','.join(fail_on)}, compared with {a.before}):"), file=sys.stderr)
        for line in failures[:50]:
            print(redact(f"  {line}"), file=sys.stderr)
        if len(failures) > 50:
            print(f"  ... and {len(failures) - 50} more", file=sys.stderr)
        return EXIT_FAIL
    return EXIT_OK


def cmd_demo(a) -> int:
    data = demo_path()
    out_dir = Path(a.out_dir)
    texts = out_dir / "docs" / "descriptions.yml"
    if not texts.exists():  # the demo's own descriptions, unless someone tried out writing their own
        texts.parent.mkdir(parents=True, exist_ok=True)
        texts.write_bytes((data / "descriptions.yml").read_bytes())
    x = write_all(data, out_dir, compare=False)  # its relational-profiler.yml accepts sales_rep_id and filters cancelled orders
    p = x.report
    written = [str(x.files[0]), str(x.files[-1]), *_write_outputs(p, None, None, out_dir / "erd.mmd", out_dir / "summary.md", out_dir / "erd.dbml",
                                                                  out_dir / "dictionary.md")]
    _say(a.quiet, *_console_summary(p))
    _say(a.quiet, "Wrote " + ", ".join(written), "", *_the_pages(x), "",
         "The same as one command, and as three:",
         f'  relational-profiler all "{data}"',
         f'  relational-profiler profile "{data}" --out report.html --json report.json',
         f'  relational-profiler explore "{data}" --out explore.html',
         f'  relational-profiler docs "{data}" --out-dir database-docs --with-values',
         "(the links file beside the data, relational-profiler.yml, is used; add --no-config to see the report "
         "without it)")
    _say(a.quiet, *_closing(p.data, shown=p.data["summary"]["personal_data_shown"], see=_open_page(out_dir / "report.html", a.open)))
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    forget_secrets()  # each run knows only its own password
    parser = _parser()
    a = parser.parse_args(argv)
    if not a.command:
        parser.print_help()
        return EXIT_INPUT
    try:
        return {"profile": cmd_profile, "explore": cmd_explore, "docs": cmd_docs, "all": cmd_all, "compare": cmd_compare,
                "demo": cmd_demo}[a.command](a)
    except InputError as exc:
        print(redact(f"relational-profiler: error: {exc}"), file=sys.stderr)
        return EXIT_INPUT
    except OSError as exc:
        print(redact(f"relational-profiler: error: {exc}"), file=sys.stderr)
        return EXIT_INPUT
    except Exception:  # noqa: BLE001 - keep exit code 1 for --fail-on only
        print("relational-profiler: internal error, please report it with the text below:", file=sys.stderr)
        print(redact(traceback.format_exc()), file=sys.stderr)
        return EXIT_INTERNAL


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
