"""Run the whole profile and assemble the result: one JSON-ready dict that every renderer reads.

The layout of the dict is the documented JSON schema (docs/json-schema.md, schema/report.schema.json).
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
from pathlib import Path

from . import __version__
from .checks import CHECK_STATUSES, names_text, parse_checks, run_checks
from .conditions import used_as_text
from .datechecks import parse_date_spec, run_date_checks
from .duplicates import NOT_SEARCHED, find_duplicates
from .health import NO_ROWS, columns_shown, find_cycles, graph_summary, orphan_rows_query
from .keys import ACCEPTED_STATUSES, DEFAULT_MIN_SCORE, STATUSES, Link
from .loader import Database, InputError, as_text, qi, ql
from .names import GENERIC_FOLDER_NAMES
from .notebook import Shown, counted
from .parts import notes as notes_on_parts
from .parts import rows_elsewhere, said_of
from .pii import counts as pii_counts
from .pii import is_secret, values_hidden
from .rowsout import refuse_folder, write_rows
from .rules import run_rules
from .session import LINK_TABLE_PREFIX, ReadHow, Session, config_for, open_data
from .rowchecks import find_copies
from .sqlitetext import convert_all
from .savechecks import refuse_existing
from .savechecks import save_checks as write_checks
from .totals import DEFAULT_TOLERANCE, TotalsSpec, parse_total_spec, parse_where, run_totals
from .util import DATABASES, n_of, percent, personal_notice
from .values import run_value_checks

SCHEMA_VERSION = "1.1"
TOOL_URL = "https://github.com/generaterealdata/relational-profiler"
FAIL_ON_CHOICES = ("orphans", "totals", "not-checked", "dates", "pii", "rules", "duplicates", "values", "keys", "checks")
# the finding kinds each --fail-on choice fails on
FAIL_ON_KINDS = {"orphans": ("orphans",), "totals": ("totals",), "not-checked": ("not_checked",),
                 "dates": ("dates",), "pii": ("pii",), "rules": ("rule",),
                 "duplicates": ("duplicates",), "values": ("values", "lines"), "keys": ("repeated_key", "declared_key_broken"),
                 "checks": ("check",)}
ROWS_IN_MESSAGE = 5
SAID_ONE_BY_ONE = 3  # what was skipped for one reason: more than this in one sentence (the report lists all of them)
QUICK_LEAVES_OUT = ("totals", "dates", "rules", "duplicates", "values", "checks")
STRUCTURE_ONLY = ("Only the structure could be read: no table has any rows. Orphans, totals, dates, rules, duplicates and values "
                  "were not checked: no rows. Types, keys and links are the declared ones")


def _listed(x) -> list:
    """What was given as a list, or one of them as it is."""
    return [x] if isinstance(x, (str, TotalsSpec)) else list(x or [])


def profile(
    path: str | os.PathLike,
    *,
    min_score: float | None = None,
    totals: str | TotalsSpec | list[str | TotalsSpec] | None = None,
    where: str | dict[str, str] | list[str] | None = None,
    tolerance: float | None = None,
    tolerance_pct: float | None = None,
    auto_totals: bool | None = None,
    dates: str | list[str] | None = None,
    auto_dates: bool | None = None,
    auto_rules: bool | None = None,
    auto_duplicates: bool | None = None,
    auto_values: bool | None = None,
    checks: dict | list[dict] | None = None,
    include_values: bool = True,
    mask_pii: bool = False,
    tips: bool = True,
    orphans_out: str | os.PathLike | None = None,
    rows_out: str | os.PathLike | None = None,
    save_checks: str | os.PathLike | None = None,
    name: str | None = None,
    config: str | os.PathLike | bool | None = None,
    schema: str | list[str] | None = None,
    sample: int | None = None,
    sample_method: str = "first",
    full: bool = False,
    quick: bool = False,
    max_rows: int | None = None,
    timeout: float | None = None,
    progress=None,
    generated_at: str | None = None,
    _also=None,  # for allpages.py and diff.py: (step, function), called with the Session while the data is open
) -> Profile:
    """Profile a folder of CSV/Parquet files, a single file, a SQLite file, or a PostgreSQL, MySQL,
    MariaDB, SQL Server or Oracle database given as a URL (postgresql://user:password@host/dbname, sqlserver://...).

    path can also be in-memory tables: {"orders": df, "customers": df2}, where each value is a pandas or Polars
    DataFrame or an Arrow table (one DataFrame alone is a table named "data"). A pandas index with a name becomes
    a column. The values are copied into DuckDB once; your objects are not changed. A links file is used only
    when named with config=.

    min_score: links found from the data need at least this score (0..1) to be taken as links (default 0.6).
    totals: extra totals checks, as "parent_table.column=child_table.column" strings or TotalsSpec objects. Here and in dates,
        where and checks, one can be given as it is, several as a list.
    where: row filters for the totals check, {"orders": "status <> 'cancelled'"} or ["orders: status <> ..."].
    tolerance / tolerance_pct: a total matches when |gap| <= max(tolerance, tolerance_pct% of the parent value)
        (defaults 0.01 and 0).
    auto_totals: also check pairs found by name (orders.total ~ order_items.line_total) (default True).
    dates: extra date order checks, "later_table.column >= earlier_table.column".
    auto_dates: also check date pairs found by name and type (an order before its customer signed up) (default True).
    auto_rules: look for rules inside the data (one column decides another, derived columns, ...) (default True).
    auto_duplicates: look for the same person or company entered more than once (default True).
    auto_values: look for values and rows that look wrong (stand-ins for "not known", broken letters, one word in two
        spellings, numbers far from all others, copies of rows, ...) (default True).
    checks: your own checks, written as in the links file and added to the ones there:
        [{"never_empty": "orders.customer_id"}, {"between": "orders.total", "min": 0, "allow": "1%"}].
    tips: False leaves the tips out of the report (at most two links to GenerateRealData that fit what was found:
        personal data, empty or tiny tables); the credit line stays.
    mask_pii: True leaves the values of personal-data columns out of the result (names, e-mails, phones, ...). The
        findings, links and rules are the same either way. Passwords and keys are never shown.
    include_values: False leaves every data value (top values, min/max of text, orphan samples and row keys,
        worst rows) out of the result, personal or not.
    orphans_out: a folder; one CSV file per link with orphans is written there, holding the full offending rows, personal
        data included (only passwords and keys are blanked).
    rows_out: a folder; the rows behind each finding are written there as CSV files, with a list of all findings (findings.csv).
        The files of an earlier run in that folder are replaced. Personal data is in them, unless mask_pii is set.
    save_checks: a new YAML file; what holds in the data today is written there (links, totals, date orders, keys, columns
        that are never empty, lists of codes), to check newer data with: profile(newer, config=that_file).
    name: the report title; by default the folder or file name (the parent folder's name for `csv`, `data`, ...).
    config: the links file. None (default): use `relational-profiler.yml` beside the data when there is one;
        a path: use that file; False: use none. Arguments given here win over the file's settings and filters.
        For a database URL there is no "beside the data": name the file.

    Databases (only read, never written to, and every statement has a time limit); sample and sample_method also work
    for files:
    schema: one schema (on MySQL: a database), or a list; default: every schema of the user's own.
    sample: read at most this many rows per table (files too: links are still checked against the full key).
    sample_method: "first" (default): the first rows the server returns, usually the oldest; "random": random
        pages (PostgreSQL, SQL Server, Oracle), random ranges of a whole-number primary key (MySQL, MariaDB), or
        random rows (files).
    quick: a first look, much faster on large data: at most 100,000 random rows of each table (sample sets another
        number), and only columns, keys, links, orphans and personal data. Links are still checked against every key.
        Totals, dates, rules, duplicates, values and your own checks are not run, and every output says so.
    full: read tables above max_rows in full. Without sample or full, a table whose estimated size is above
        max_rows (default 5,000,000) stops the run with an InputError that says so.
    timeout: seconds per statement (default 60).
    progress: True shows a progress bar (in a terminal or a notebook); a function is called with a line of text
        before each large table is read ("Reading orders (about 1,234 rows)").
    """
    cfg = config_for(path, config)
    cs = cfg.settings if cfg else {}

    def pick(arg, key, default):
        return arg if arg is not None else cs.get(key, default)

    min_score = pick(min_score, "min_score", DEFAULT_MIN_SCORE)
    tolerance = pick(tolerance, "tolerance", DEFAULT_TOLERANCE)
    tolerance_pct = pick(tolerance_pct, "tolerance_pct", 0.0)
    auto_totals = pick(auto_totals, "auto_totals", True)
    auto_dates = pick(auto_dates, "auto_dates", True)
    auto_rules = pick(auto_rules, "auto_rules", True)
    auto_duplicates = pick(auto_duplicates, "auto_duplicates", True)
    auto_values = pick(auto_values, "auto_values", True)
    if quick and (totals or dates or checks or save_checks is not None):
        raise InputError("--quick does not run totals, dates or your own checks: leave one of them out" if save_checks is None else
                         "--quick reads part of the data, which is not enough to say what holds: leave out --quick or --save-checks")
    if save_checks is not None:
        refuse_existing(save_checks)
    if rows_out is not None:
        if quick or sample is not None:
            raise InputError("--rows-out lists the rows behind each finding, so every row must be read: leave out "
                             f"{'--quick' if quick else '--sample'} or --rows-out")
        if not include_values:
            raise InputError("--no-values writes no value and --rows-out writes whole rows: leave one of them out")
        refuse_folder(rows_out, path)
    own = (cfg.checks if cfg else []) + parse_checks([checks] if isinstance(checks, dict) else checks)
    date_specs = []
    for text, tol in (cfg.dates if cfg else []):
        ds = parse_date_spec(text)
        ds.tolerance_days = tol
        date_specs.append(ds)
    date_specs += [parse_date_spec(x) for x in _listed(dates)]
    if not 0 <= min_score <= 1:
        raise InputError("min_score must be between 0 and 1")
    if tolerance < 0 or tolerance_pct < 0:
        raise InputError("tolerances cannot be negative")
    specs = []
    for r in (cfg.totals if cfg else []):
        s = parse_total_spec(r.text)
        s.origin, s.tolerance, s.tolerance_pct, s.where = "config", r.tolerance, r.tolerance_pct, r.where or None
        specs.append(s)
    specs += [parse_total_spec(s) if isinstance(s, str) else s for s in _listed(totals)]
    if where and not isinstance(where, dict):
        where = dict(parse_where(w) for w in _listed(where))
    where = {**(cfg.where if cfg else {}), **(where or {})}

    steps = ["read", "columns", "links", "orphans"]
    if not quick:
        steps += ["totals", "dates"] + ["rules"] * auto_rules + ["duplicates"] * auto_duplicates + ["values"] * auto_values + ["checks"] * bool(own)
    steps += ["files"] * (rows_out is not None) + ([_also[0]] if _also else [])
    said = [*where.values(), *names_text(own), *(x for s in specs for x in (s.where or {}).values())]
    mentioned = {w.strip('"').lower() for x in said for w in [x, *re.findall(r'"[^"]+"|\w+', x)]}
    how = ReadHow(schema, sample, sample_method, full, quick, max_rows, timeout, mentioned, used_as_text(said))
    with open_data(path, how, cfg, steps, progress=progress, name=name, min_score=min_score,
                   include_values=include_values, mask_pii=mask_pii) as s:
        db, links, chosen = s.db, s.links, s.chosen
        orphan_files = write_orphan_files(db, links, orphans_out) if orphans_out is not None else []
        personal_in_files = _personal_in(s) if orphan_files else []
        totals_res, date_res, rules_res, dup_res, own_res = [], [], None, None, None
        if not quick:
            s.steps.start("totals")
            find_copies(db)
            totals_res = run_totals(db, links, specs, where, tolerance, tolerance_pct, auto_totals, include_values)
            s.steps.start("dates")
            date_res = run_date_checks(db, links, date_specs, auto_dates, include_values, chosen, hidden=db.hidden)
            s.steps.start("rules")
            rules_res = run_rules(db, links, chosen, date_res, include_values, db.hidden, tolerance, tolerance_pct,
                                  ignore=cfg.rules_ignore if cfg else None, auto=auto_rules,
                                  periods=cfg.rules_periods if cfg else None,
                                  limits=cfg.rules_limits if cfg else None)
            if auto_duplicates:
                s.steps.start("duplicates")
                dup_res = find_duplicates(db, chosen, include_values, db.hidden,
                                          ignore=cfg.duplicates_ignore if cfg else None, mask_pii=mask_pii, links=links)
        if auto_values and not quick:
            s.steps.start("values")
        values_res = run_value_checks(db, s.keys, links, chosen, include_values, db.hidden, ignore=cfg.values_ignore if cfg else None,
                                      auto=auto_values and not quick, today=_day_of(generated_at))
        if own and not quick:
            s.steps.start("checks")
            own_res = run_checks(db, own, chosen, s.composite, include_values)
        settings = {
            "min_score": min_score,
            "tolerance": tolerance,
            "tolerance_percent": tolerance_pct,
            "where": {db.find_table(k).name: v for k, v in where.items()},
            "auto_totals": auto_totals,
            "auto_rules": auto_rules,
            "auto_duplicates": auto_duplicates,
            "auto_values": auto_values,
            "include_values": include_values,
            "mask_pii": mask_pii,
            "tips": tips,
        }
        data = _assemble(s, totals_res, settings, generated_at)
        _add_date_checks(data, date_res)
        if rules_res is not None:
            _add_rules(data, rules_res)
        _add_duplicates(data, dup_res)
        _add_values(data, values_res)
        _add_personal_data(data, s, names_fail=bool(cfg and cfg.pii_names_fail))
        _add_own_checks(data, own_res)
        _add_notices(data, s.sample, quick, bool(own))
        convert_all(data, db.tables, db.exactly)
        saved = write_checks(s, data, save_checks) if save_checks is not None else None
        rows = None
        if rows_out is not None:
            s.steps.start("files")
            rows = write_rows(s, data, rows_out)
        if _also:
            s.steps.start(_also[0])
            _also[1](s)
    p = Profile(data)
    p.orphan_files = orphan_files
    p.orphan_files_personal = personal_in_files
    p.saved_checks, p.saved_rows = saved, rows
    p.step_seconds = s.steps.seconds
    return p


def _add_notices(data: dict, rows_per_table: int | None, quick: bool, own_checks: bool) -> None:
    """What the reader must know before anything else (data["notices"], at the top of every output): only the
    structure could be read, or this was a quick look. Each is also a finding, so --fail-on not-checked fails."""
    notices = []
    if data["summary"]["structure_only"]:
        notices.append(STRUCTURE_ONLY)
        data["findings"] = [f for f in data["findings"] if f["kind"] != "empty_table"]  # said once is enough
    if quick:
        sampled = sum(1 for t in data["tables"] if t["sample"])
        read = (f"part of the data was read (at most {n_of(rows_per_table, 'row')} of each table; {sampled} of "
                f"{n_of(len(data['tables']), 'table')} {'is' if sampled == 1 else 'are'} larger)" if sampled
                else "every row was read")
        left_out = [c for c in QUICK_LEAVES_OUT if c != "checks" or own_checks]
        data["quick"] = {"rows_per_table": rows_per_table, "tables_sampled": sampled,
                         "checks_not_run": left_out}
        notices.append(f"Quick look: {read}, {len(left_out)} checks were not run "
                       f"({', '.join('your own checks' if c == 'checks' else c for c in left_out)}). "
                       f"This is not a full check: run without --quick for that")
    data["notices"] = notices
    found = [{"severity": "warning", "kind": "not_checked", "message": x} for x in notices]
    problems = sum(1 for f in data["findings"] if f["severity"] == "problem")
    data["findings"][problems:problems] = found  # after the problems, before every other warning
    data["summary"]["warnings"] += len(found)


def _add_findings(data: dict, found: list[dict]) -> None:
    """More findings: problems first, then warnings, then notes; within each, in the order they were added."""
    rank = {"problem": 0, "warning": 1, "note": 2}
    data["findings"] = sorted(data["findings"] + found, key=lambda x: rank[x["severity"]])
    s = data["summary"]
    s["problems"] = sum(1 for x in data["findings"] if x["severity"] == "problem")
    s["warnings"] = sum(1 for x in data["findings"] if x["severity"] == "warning")


def _add_own_checks(data: dict, results: list[dict] | None) -> None:
    """Your own checks (checks.py). One that fails is a problem (fails --fail-on checks); with level warn it is a
    warning that fails nothing. None: there are none."""
    if results is None:
        return
    data["checks"], found = results, []
    for r in results:
        f = {"table": r["table"], "check": r["id"], "message": f"{r['id']}: {r['summary']}"}
        if r["exceptions"]:
            f["rows"] = r["exceptions"]
        if r["status"] == "fail":
            found.append({"severity": "problem", "kind": "check", **f})
        elif r["status"] == "warn":
            found.append({"severity": "warning", "kind": "check_warning", **f})
        elif r["status"] == "not_checked" and r["rows_checked"] is None:  # not for want of rows: part was not read
            found.append({"severity": "warning", "kind": "not_checked", **f})
    _add_findings(data, found)
    data["summary"]["checks"] = {x: sum(1 for r in results if r["status"] == x) for x in CHECK_STATUSES}


def _add_rules(data: dict, rules: list[dict]) -> None:
    """Rules found in the data (rules.py). A rule with exceptions whose column names back it up (confidence high)
    is a finding of kind "rule" (a warning; fails --fail-on rules). Rules found from the values alone (medium) are
    listed in the rules section only: a pattern is not a promise (Chinook: one album mixes two media types). A
    copied column whose copies differ is a design note; other design hints are in the rules section only."""
    from .rules import DESIGN_KINDS

    data["rules"], found = rules, []
    for r in rules:
        if not r["exceptions"]:
            continue
        if r["kind"] in DESIGN_KINDS:
            f = {"severity": "note", "kind": "design"}
        elif r["confidence"] == "high":
            f = {"severity": "warning", "kind": "rule"}
        else:
            continue
        f.update({"table": r["table"], "rule": r["id"], "rows": r["exceptions"],
                  "message": f"{r['id']}: {r['summary']}"})
        found.append(f)
    _add_findings(data, found)
    s = data["summary"]
    s["rules"] = sum(1 for r in rules if r["kind"] not in DESIGN_KINDS)
    s["rules_with_exceptions"] = sum(1 for r in rules if r["kind"] not in DESIGN_KINDS and r["exceptions"])
    s["design_hints"] = sum(1 for r in rules if r["kind"] in DESIGN_KINDS)


def _add_duplicates(data: dict, dups: list[dict] | None) -> None:
    """Possible duplicates (duplicates.py). A table with high-confidence groups is a finding of kind "duplicates"
    (a warning; fails --fail-on duplicates); medium groups are listed in the section only. None: switched off."""
    if dups is None:
        return
    data["duplicates"], found = dups, []
    for r in dups:
        if r["confidence"] == "high" and r["duplicate_rows"]:
            found.append({"severity": "warning", "kind": "duplicates", "table": r["table"], "rule": r["id"],
                          "rows": r["duplicate_rows"], "message": f"{r['table']}: {r['summary']}"})
    _add_findings(data, found)
    s = data["summary"]
    s["duplicate_groups"] = sum(r.pop("high_groups") for r in dups)
    s["duplicate_rows"] = sum(r["duplicate_rows"] for r in dups)


def _day_of(generated_at: str | None) -> _dt.date | None:
    """The day of the report: what "in the future" means in it."""
    try:
        return _dt.date.fromisoformat((generated_at or "")[:10])
    except ValueError:
        return None


def _add_values(data: dict, found: list[dict]) -> None:
    """Values and rows that look wrong (values.py, rowchecks.py). The certain ones are findings of kind "values" (warnings; they
    fail --fail-on values), the others are listed in their section only. A key that rows share is a finding of its own kind
    (--fail-on keys), and a problem when a link points at it: nobody can say which of the rows is meant."""
    parents = {(l["parent"]["table"], c) for l in data["links"] if l["status"] in ACCEPTED_STATUSES for c in l["parent"]["columns"]}
    data["value_checks"], findings = found, []
    for r in found:
        if r["confidence"] != "high":
            continue
        key = r["kind"] == "repeated_key"
        where = f"{r['table']}.{r['columns'][0]}" if len(r["columns"]) == 1 or r["id"].startswith(f"{r['table']}.") else r["table"]
        findings.append({"severity": "problem" if key and (r["table"], r["columns"][0]) in parents else "warning", "kind": "repeated_key" if key else "values",
                         "table": r["table"], "rule": r["id"], "rows": r["exceptions"], "message": f"{where}: {r['summary']}"})
    _add_findings(data, findings)
    s = data["summary"]
    s["value_checks"] = sum(1 for r in found if r["confidence"] == "high")
    s["value_checks_possible"] = len(found) - s["value_checks"]


IDENTITY_KINDS = ("email", "phone", "address", "national_id", "card_number", "date_of_birth")


def personal_data_findings(flags: dict, names_fail: bool = False) -> list[dict]:
    """One finding per column that looks like personal data. Real-looking ones (high or medium confidence, not test
    data) are warnings and fail --fail-on pii; the rest are notes, and so are passwords and keys. What a finding says does
    not depend on whether the values are shown.

    People's names alone are a note: made-up names cannot be told from real ones. They fail only next to a real
    contact or identity column in the same table (an email not at an example domain, a phone, an address, a national
    ID, a card number, a date of birth), or when the links file says `pii: names: fail`."""
    def real(f: dict) -> bool:
        return f["confidence"] in ("high", "medium") and not f["test_data"]

    identity, found = {}, []
    for (table, col), f in flags.items():
        if real(f) and f["kind"] in IDENTITY_KINDS:
            identity.setdefault(table, []).append(col)
    for (table, col), f in sorted(flags.items()):
        if f["kind"] == "secret":
            found.append({"severity": "note", "kind": "secret", "table": table,
                          "message": f"{table}.{col} looks like a password or key; its values are never shown"})
            continue
        fails = real(f)
        what = f"{table}.{col} looks like personal data: {f['label']} ({f['confidence']} confidence"
        what += ", test data)" if f["test_data"] else ")"
        extra = ""
        if fails and f["kind"] == "person_name" and not names_fail:
            if table in identity:
                extra = f"; next to {', '.join(f'{table}.{c}' for c in identity[table])} in the same table"
            else:
                fails = False
                extra = "; only names and no contact details, so this is just a note"
        found.append({"severity": "warning" if fails else "note", "kind": "pii" if fails else "pii_possible",
                      "table": table, "message": f"{what}{extra}"})
    return found


def _add_personal_data(data: dict, session: Session, names_fail: bool = False) -> None:
    _add_findings(data, personal_data_findings(session.pii, names_fail))
    s = data["summary"]
    s.update(pii_counts(session.db, session.pii, session.include_values))
    s["personal_data_real"] = sum(1 for x in data["findings"] if x["kind"] == "pii")  # the ones that fail


def _add_date_checks(data: dict, date_res: list[dict]) -> None:
    """The date order checks, their findings (advisory, like totals) and their counts."""
    data["date_checks"], found = date_res, []
    for r in date_res:
        if r["violations"] and r["likely_meaning_differs"]:
            why = "Most rows break this order, so" if 2 * r["violations"] > r["rows_compared"] else "So many rows break this order that"
            found.append({
                "severity": "note", "kind": "dates_meaning", "table": r["later"]["table"], "check": r["id"],
                "rows": r["violations"], "message": f"{r['id']}: {r['summary']}. {why} one of the two dates probably means something else "
                                                    f"(such as the day the row was imported)"})
        elif r["violations"]:
            found.append({"severity": "warning", "kind": "dates", "message": f"{r['id']}: {r['summary']}",
                                     "table": r["later"]["table"], "check": r["id"], "rows": r["violations"]})
    _add_findings(data, found)
    s = data["summary"]
    s["date_checks"] = len(date_res)
    s["date_checks_with_violations"] = sum(1 for r in date_res if r["violations"])


def _file_part(name: str) -> str:
    return re.sub(r"[^\w.-]+", "_", name).strip("._") or "x"


def _personal_in(s: Session) -> list[str]:
    """table.column of the personal data in the files that --orphans-out writes."""
    tables = {l.child_table for l in s.links if l.accepted and l.health and l.health["orphans"]["rows"]}
    return [f"{t}.{c}" for (t, c), f in sorted(s.pii.items()) if t in tables and f["kind"] != "secret"]


def _blank_secrets(db: Database, table: str) -> str:
    """The select list for a table's full rows: every column, with "(hidden)" in place of a password or key."""
    cols = [c for c in db.table(table).columns if values_hidden(c, table, db) == "secret"]
    return "*" if not cols else "* REPLACE (" + ", ".join(
        f"CASE WHEN {qi(c.name)} IS NOT NULL THEN '(hidden)' END AS {qi(c.name)}" for c in cols) + ")"


def write_orphan_files(db: Database, links: list[Link], folder) -> list[Path]:
    """One CSV per accepted link with orphans: the full child rows whose value has no parent."""
    from .filesource import fill

    out_dir = Path(folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for l in links:
        if not l.accepted or not l.health or not l.health["orphans"]["rows"]:
            continue
        name = (f"{_file_part(l.child_table)}.{_file_part(l.child_column)}__"
                f"{_file_part(l.parent_table)}.{_file_part(l.parent_column)}")
        target, n = out_dir / f"{name}.csv", 1
        while target in written:  # "a b" and "a-b"
            n += 1
            target = out_dir / f"{name}_{n}.csv"
        order = l.health["orphans"].get("child_key") or (l.child_columns[0] if l.composite else l.child_column)
        k = f"t.{qi(order)}"
        if l.composite:
            from .composite import missing_rows_query

            query = missing_rows_query(db, l)
        else:
            query = orphan_rows_query(db, l)
        if l.missing is not None and not l.composite:  # the parent was sampled, or has other parts: the values that are nowhere
            fill(db.con, "__rp_out", l.missing)
            ct = db.table(l.child_table)
            value = as_text(ct.column(l.child_column), db.table(l.parent_table).column(l.parent_column))("t.")
            query = f"SELECT t.* FROM {ct.sql} t WHERE {value} IN (SELECT v FROM __rp_out)"
        db.con.execute(
            f"COPY (SELECT {_blank_secrets(db, l.child_table)} FROM ({query} ORDER BY TRY_CAST(CAST({k} AS VARCHAR) AS DOUBLE) NULLS LAST, "
            f"CAST({k} AS VARCHAR))) TO {ql(str(target))} (FORMAT CSV, HEADER)"
        )
        written.append(target)
    return written


def _column_dict(c, key_columns: set[str], table: str, db: Database) -> dict:
    p = dict(c.profile or {})
    p.pop("rows", None)
    d = {
        "name": c.name,
        "position": c.position,
        "type": c.type,
        "kind": c.kind,
        "storage": c.db_type,
        "id_like": c.id_like,
        "read_as_text_reason": c.text_reason,
        "personal_data": c.personal_data,
        "values_hidden": values_hidden(c, table, db),
        "declared_type": c.declared_type,
        "nullable": c.nullable,
        "default": None if is_secret(c.name) else c.default,  # a default password is a password
        "comment": c.comment,
        "key_candidate": c.name in key_columns,
    }
    d.update(p)
    d.setdefault("distinct_after_trim_and_case", None)
    return d


def _link_dict(l: Link) -> dict:
    return {
        "id": l.id,
        "child": {"table": l.child_table, "column": l.child_column, "columns": l.child_columns or [l.child_column]},
        "parent": {"table": l.parent_table, "column": l.parent_column,
                   "columns": l.parent_columns or [l.parent_column]},
        "status": l.status,
        "declared": l.declared,
        "score": l.score,
        "score_parts": l.parts,
        "match": l.match,
        "evidence": l.evidence,
        "guard": l.guard,
        "reason": l.reason,
        "fits_into": l.fits,
        "note": l.note,
        "health": l.health,
    }



def _findings(db: Database, tables: list[dict], links: list[Link], cycles, totals_res, chosen: dict) -> list[dict]:
    out = []
    for l in links:
        if not l.accepted or not l.health:
            continue
        o = l.health["orphans"]
        if o.get("not_checked_reason") == NO_ROWS:
            continue  # the note "x has no rows" says it (or, with no rows anywhere, the first finding)
        if o.get("checked") is False:
            # never looks clean: a CHECK in "What needs attention", and --fail-on not-checked fails on it
            msg = f"{l.id}: not checked for orphans: {o['not_checked_reason']}"
            if o.get("suggested_index"):
                msg += (f". An index would make the check possible (a suggestion; relational-profiler never runs "
                        f"it): {o['suggested_index']}")
            out.append({"severity": "warning", "kind": "not_checked", "link": l.id, "table": l.child_table,
                        "message": msg})
            continue
        if o["rows"]:
            one = o["rows"] == 1
            msg = (f"{l.child_table}.{l.child_column}: {o['rows']:,} {'row' if one else 'rows'} "
                   f"({percent(o['share'])} of those with a value) {'has' if one else 'have'} no match in "
                   f"{l.parent_table}.{l.parent_column}" + (f", nor in {said_of(o['in_other_parts']['tables'])}" if o.get("in_other_parts") else ""))
            cs = db.table(l.child_table).sampled
            if cs:
                how = "a random" if cs.get("method") == "random" else "the first"
                msg += f", in {how} {n_of(cs['rows_read'], 'row')} read of {l.child_table}"
                if o.get("estimated_rows") is not None and o["estimated_rows"] != o["rows"]:
                    msg += f" (about {o['estimated_rows']:,} in the whole table, estimated)"
            if o.get("checked_on_server"):
                msg += f"; {l.parent_table} was read as a sample, so the values were looked up on the server"
            if o.get("checked_in_full_file"):
                msg += f"; {l.parent_table} was read as a sample, so the values were looked up in the whole file"
            extra = []
            if o["fixed_by_trim_and_case"]:
                extra.append(f"{o['fixed_by_trim_and_case']:,} would match after trimming spaces and ignoring case")
            if o["fixed_by_leading_zeros"] > o["fixed_by_trim_and_case"]:
                extra.append(f"{o['fixed_by_leading_zeros']:,} would match if leading zeros were ignored")
            if extra:
                msg += " (" + "; ".join(extra) + ")"
            # row keys, unless personal data is among them: a finding reads the same whatever is masked
            if o.get("rows_by_key") and not columns_shown(l, o["child_key"]) & db.personal:
                keys = ", ".join(str(r["key"]) for r in o["rows_by_key"][:ROWS_IN_MESSAGE])
                more = ", ..." if o["rows"] > min(ROWS_IN_MESSAGE, len(o["rows_by_key"])) else ""
                msg += f"; rows: {l.child_table}.{o['child_key']} {keys}{more}"
            out.append({"severity": "problem", "kind": "orphans", "message": msg, "link": l.id,
                        "table": l.child_table, "rows": o["rows"]})
        sp = l.health.get("self_pointing_rows")
        if sp:
            out.append({"severity": "warning", "kind": "self_pointing", "link": l.id, "table": l.child_table,
                        "message": f"{sp:,} {'row' if sp == 1 else 'rows'} of {l.child_table} "
                                   f"{'points at itself' if sp == 1 else 'point at themselves'} "
                                   f"through {l.child_column}"})
    out += rows_elsewhere(links)
    for t in tables:
        for x in t["lines"]:
            out.append({"severity": x["severity"], "kind": "lines", "table": t["name"], "rule": f"{t['name']} {x['kind']}", "rows": x["rows"],
                        "message": f"{t['name']}: {x['message']}"})
        for w in t["warnings"]:
            sev = "problem" if w.startswith("Declared primary key") and "not unique" in w else "warning"
            kind = "declared_key_broken" if sev == "problem" else "no_key" if "has no key" in w else "table"
            msg = f"{t['name']}: {w}"
            if w.startswith(LINK_TABLE_PREFIX):  # "film_actor looks like a link table ...": information only
                sev, kind, msg = "note", "link_table", f"{t['name']} {w[0].lower()}{w[1:]}"
            if w.startswith(NOT_SEARCHED):
                sev = "note"
            out.append({"severity": sev, "kind": kind, "message": msg, "table": t["name"]})
        if t["rows"] == 0:
            out.append({"severity": "note", "kind": "empty_table", "table": t["name"],
                        "message": f"{t['name']} has no rows"})
        if t.get("sample"):
            smp = t["sample"]
            est = smp["estimated_rows"]
            how = "a random sample of" if smp.get("method") == "random" else "the first"
            msg = (f"{t['name']}: read {how} {n_of(smp['rows_read'], 'row')}" + (f" of {'' if db.kind_of_remote == 'file' else 'about '}{est:,}" if est else "")
                   + (f" ({smp['note']})" if smp.get("note") else "") + "; its profile is based on those rows")
            out.append({"severity": "note", "kind": "sampled", "table": t["name"], "message": msg})
    for r in totals_res:
        if r["mismatches"]:
            msg = f"{r['id']}: {r['summary']}"
            for x in r.get("explanations") or []:
                msg += f". {x['message'][0].upper()}{x['message'][1:]}"
                if x["suggestion"]:
                    msg += f" (try {x['suggestion']})"
            out.append({"severity": "warning", "kind": "totals", "message": msg,
                        "table": r["parent"]["table"], "check": r["id"], "rows": r["mismatches"]})
    for c in cycles:
        path = " -> ".join(c["tables"] + [c["tables"][0]])
        out.append({"severity": "note", "kind": "cycle", "message": f"tables reference each other in a cycle: {path}"})
    out += notes_on_parts(db, chosen)
    poss = [l for l in links if l.status == "possible"]
    if poss:
        out.append({"severity": "note", "kind": "possible_links",
                    "message": f"{n_of(len(poss), 'possible link')}: some values fit, but not enough speaks for a link, or "
                               f"another table fits better; check by hand"})
    if db.kind in DATABASES and not db.declared_fks:
        found = sum(1 for l in links if l.status == "inferred")
        out.append({"severity": "note", "kind": "no_declared_links",
                    "message": f"The database declares no foreign keys; {'all ' if found > 1 else ''}{found} "
                               f"link{'s were' if found != 1 else ' was'} found from the data alone"})
    unread: dict[str, list[str]] = {}
    left: dict[str, list[str]] = {}
    for s in db.skipped:
        (unread.setdefault(s["file"], []).append(s["reason"]) if s.get("failed") else left.setdefault(s["reason"], []).append(s["file"]))
    for why, files in left.items():
        said = [f"skipped {f}: {why}" for f in files] if len(files) <= SAID_ONE_BY_ONE else [
            f"skipped {len(files)}: {', '.join(files[:SAID_ONE_BY_ONE])}, ... Each is {why}" if why.startswith("a ") else
            f"skipped {len(files)}: {', '.join(files[:SAID_ONE_BY_ONE])}, ... ({why})"]
        out += [{"severity": "note", "kind": "skipped", "message": x} for x in said]
    for file, why in unread.items():  # never looks clean, like a link that was not checked
        out.append({"severity": "warning", "kind": "not_checked", "message": f"{file}: {why[0]}" + (
            f" (and {len(why) - 1} more like this)" if len(why) > 1 else "") + ". What could not be read was not checked"})
    for w in db.notes:
        out.append({"severity": "note", "kind": "input", "message": w})
    for w in db.warnings:
        out.append({"severity": "warning", "kind": "input", "message": w})
    rank = {"problem": 0, "warning": 1, "note": 2}
    out.sort(key=lambda f: rank[f["severity"]])
    return out


def _declared_vs_found(db: Database, links: list[Link]) -> dict | None:
    """For a database: what it declares, what the data breaks, and what only the data shows. Most real databases
    declare few foreign keys, so the links found only in the data matter most."""
    if db.kind not in DATABASES:
        return None

    def rows(l):
        o = (l.health or {}).get("orphans") or {}
        return o.get("rows") or 0

    declared = [l for l in links if l.status == "declared"]
    return {
        "declared": [l.id for l in declared],
        "declared_broken": [{"link": l.id, "orphan_rows": rows(l)} for l in declared if rows(l)],
        "declared_not_checked": [l.id for l in declared if ((l.health or {}).get("orphans") or {}).get("checked")
                                 is False],
        "found_only_in_data": [{"link": l.id, "score": l.score, "orphan_rows": rows(l)}
                               for l in links if l.status == "inferred"],
        "configured": [l.id for l in links if l.status == "configured"],
    }


def source_info(s: Session) -> dict:
    """What was read. Without values, the outputs are meant to be shared: only the folder, file or database name then,
    because a full path can hold a person's user name, and a database URL a login."""
    db = s.db
    if s.include_values:
        name, path = db.database or source_name(s.path), s.path
    else:
        name = path = db.database or (db.kind if db.server else Path(s.path).resolve().name or s.path)
    return {"name": s.name or name, "path": path, "kind": db.kind, "server": db.server}


def _is_home(folder: Path) -> bool:
    try:
        return folder.samefile(Path.home())  # also through a link, or written in other capitals
    except (OSError, RuntimeError):
        return False


def source_name(path) -> str:
    """The name the report is titled with: the folder or file name, or the parent folder's name when the folder
    name says nothing (`sakila/csv` -> `sakila`), but never the name of the user's home folder."""
    p = Path(path)
    try:
        p = p.resolve()
    except OSError:
        pass
    name = p.name or str(p)
    if p.is_dir() and name.lower() in GENERIC_FOLDER_NAMES and p.parent.name and not _is_home(p.parent):
        return p.parent.name
    return name


def _assemble(s: Session, totals_res: list[dict], settings: dict, generated_at: str | None) -> dict:
    """The result document, before the checks add their parts."""
    db, keys, links = s.db, s.keys, s.links
    cycles, graph = find_cycles(links), graph_summary(db, links)
    tables = []
    for t in db.tables:
        cands = keys.get(t.name, [])
        chosen = next((k for k in cands if k.chosen), None)
        key_cols = {k.column for k in cands}
        tables.append({
            "name": t.name,
            "comment": t.comment,
            "source": t.source,
            "format": t.format,
            "rows": t.row_count,
            "column_count": len(t.columns),
            "primary_key": None if chosen is None else {
                "column": chosen.column, "origin": "declared" if chosen.declared else "inferred",
                "score": chosen.score,
            },
            "declared_primary_key": list(t.declared_pk),
            "composite_key": s.composite[t.name].as_dict() if t.name in s.composite else None,
            "key_candidates": [{"column": k.column, "score": k.score, "declared": k.declared, "reasons": k.reasons}
                               for k in cands],
            "columns": [_column_dict(c, key_cols, t.name, db) for c in t.columns],
            "warnings": list(t.warnings),
            "estimated_rows": t.estimated_rows,
            "sample": t.sampled,
            "lines": [x.as_dict(s.include_values) for x in t.lines],
        })
    link_dicts = [_link_dict(l) for l in links]
    acc = [l for l in links if l.accepted]
    declared_vs_found = _declared_vs_found(db, links)
    count = {s: sum(1 for l in links if l.status == s) for s in STATUSES}
    findings = _findings(db, tables, links, cycles, totals_res, s.chosen)
    summary = {
        "tables": len(tables),
        "columns": sum(t["column_count"] for t in tables),
        "rows": sum(t["rows"] for t in tables),
        "links": count,
        "links_with_orphans": sum(1 for l in acc if l.health and l.health["orphans"]["rows"]),
        "orphan_rows": sum(l.health["orphans"]["rows"] or 0 for l in acc if l.health),
        "links_not_checked": sum(1 for l in acc if l.health and l.health["orphans"].get("checked") is False
                                 and l.health["orphans"].get("not_checked_reason") != NO_ROWS),
        "links_without_rows": sum(1 for l in acc if l.health
                                  and l.health["orphans"].get("not_checked_reason") == NO_ROWS),
        "structure_only": bool(tables) and not any(t["rows"] for t in tables),
        "self_references": sum(1 for l in acc if l.child_table == l.parent_table),
        "cycles": len(cycles),
        "totals_checks": len(totals_res),
        "totals_with_mismatches": sum(1 for r in totals_res if r["mismatches"]),
        "tables_without_key": sum(1 for t in tables if t["primary_key"] is None and t["composite_key"] is None
                                  and t["rows"] > 0 and not any(w.startswith(LINK_TABLE_PREFIX) for w in t["warnings"])),
        "problems": sum(1 for f in findings if f["severity"] == "problem"),
        "warnings": sum(1 for f in findings if f["severity"] == "warning"),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": {"name": "relational-profiler", "version": __version__, "url": TOOL_URL},
        "generated_at": generated_at or _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat(),
        "source": source_info(s),
        "settings": settings,
        "summary": summary,
        "findings": findings,
        "tables": tables,
        "links": link_dicts,
        "cycles": cycles,
        "graph": graph,
        "declared_vs_found": declared_vs_found,
        "totals": totals_res,
        "skipped": list(db.skipped),
        "warnings": list(db.warnings),
        "config": s.cfg.summary(full_path=s.include_values) if s.cfg else None,
    }


def _check_fail_on(fail_on) -> list[str]:
    if isinstance(fail_on, str):
        fail_on = [fail_on]
    out = []
    for cond in fail_on:
        if cond not in FAIL_ON_CHOICES:
            raise InputError(f"--fail-on: unknown condition '{cond}'. Choose from: {', '.join(FAIL_ON_CHOICES)}")
        if cond not in out:
            out.append(cond)
    return out


def refuse_quick(fail_on: list[str], quick) -> None:
    """A quick look must never look like a pass of a check it did not run."""
    missing = [c for c in fail_on if quick and c in QUICK_LEAVES_OUT]
    if missing:
        raise InputError(f"--fail-on {','.join(missing)}: not run in a quick look. Leave out --quick, or fail only on "
                         f"{', '.join(c for c in FAIL_ON_CHOICES if c not in QUICK_LEAVES_OUT)}")


def not_looked_for(d: dict) -> list[str]:
    """The --fail-on choices that a run says nothing about: they were switched off, or the version that ran did not know them."""
    settings = d.get("settings") or {}
    return [choice for choice, part, setting in (("rules", "rules", "auto_rules"), ("duplicates", "duplicates", "auto_duplicates"),
                                                 ("values", "value_checks", "auto_values"), ("keys", "value_checks", None))
            if part not in d or settings.get(setting) is False]


def _issue_key(f: dict) -> str:
    """What identifies a problem from one run to the next: the link or the totals check, not the counts."""
    return f"{f['kind']}: {f.get('link') or f.get('check') or f.get('rule') or f['message']}"


class Profile(Shown):
    """The result of a profile run. `data` is the JSON document.

    For tests: `problems`, `orphans` and `assert_clean()`. For CI: `failures()` and `compare()`. In a notebook, the last
    line of a cell shows a summary, and `show()` the whole report.
    """

    def __init__(self, data: dict):
        self.data = data
        self.orphan_files: list[Path] = []
        self.orphan_files_personal: list[str] = []  # table.column of the personal data in those files
        self.saved_rows: dict | None = None  # with rows_out: the folder, its files, and the personal data in them
        self.saved_checks: dict | None = None  # with save_checks: the file, and how many links, totals, dates, rules and checks it holds
        self.step_seconds: dict[str, float] = {}  # how long each step of the run took

    @classmethod
    def from_json(cls, path: str | os.PathLike) -> Profile:
        with open(path, encoding="utf-8") as f:
            return cls(json.load(f))

    def __repr__(self) -> str:
        s, levels = self.data["summary"], [f["severity"] for f in self.data["findings"]]
        links = sum(s["links"].get(k, 0) for k in ACCEPTED_STATUSES)
        return (f"<Profile of {self.data['source']['name']}: {counted((s['tables'], 'table'), (s['rows'], 'row'), (links, 'link'))}; "
                f"{n_of(levels.count('problem'), 'problem')}, {levels.count('warning')} to check>")

    def _summary(self) -> dict:
        from .html_report import SEVERITY, tiles
        from .page import meta_line

        d = self.data
        notices = d.get("notices") or []
        shown = personal_notice(d["summary"].get("personal_data_shown", 0))
        items = [("Note", x + ".") for x in notices] + ([("Note", shown)] if shown else [])
        items += [(SEVERITY[f["severity"]], f["message"]) for f in d["findings"] if f["message"] not in notices]
        return {"title": d["source"]["name"], "meta": meta_line(d), "tiles": tiles(d), "items": items,
                "hint": "<code>.show()</code> for the whole report, <code>.write_html('report.html')</code> to keep it"}

    def _page(self) -> str:
        return self.html()

    # --- plain facts, for tests and scripts
    @property
    def accepted_links(self) -> list[dict]:
        return [l for l in self.data["links"] if l["status"] in ACCEPTED_STATUSES]

    @property
    def problems(self) -> list[dict]:
        """Every finding of severity "problem" (orphans, broken declared keys): dicts with `kind`, `message`
        (a plain sentence), `table` and, for orphans, `link` and `rows`."""
        return [dict(f) for f in self.data["findings"] if f["severity"] == "problem"]

    @property
    def orphans(self) -> list[dict]:
        """One dict per link with orphan rows: link, child_table, child_column, parent_table, parent_column,
        rows, share, values (sample values), child_key, keys (the child rows by their key) and sql."""
        out = []
        for l in self.accepted_links:
            o = (l["health"] or {}).get("orphans") or {}
            if not o.get("rows"):
                continue
            out.append({
                "link": l["id"],
                "child_table": l["child"]["table"], "child_column": l["child"]["column"],
                "parent_table": l["parent"]["table"], "parent_column": l["parent"]["column"],
                "rows": o["rows"], "share": o["share"],
                "values": [s["value"] for s in o.get("samples") or []],
                "child_key": o.get("child_key"),
                "keys": [r["key"] for r in o.get("rows_by_key") or []],
                "sql": o.get("sql"),
            })
        return out

    def failures(self, fail_on=("orphans",)) -> list[str]:
        """The plain sentences of every finding that fails a run under `fail_on` ("orphans", "totals")."""
        kinds = _check_fail_on(fail_on)
        refuse_quick(kinds, self.data.get("quick"))
        if "checks" in kinds and not self.data.get("checks"):  # nothing to fail must not look like a pass
            raise InputError("--fail-on checks: there are no checks of your own. Write them under checks: in "
                             "relational-profiler.yml (see docs/checks.md)")
        return [f["message"] for f in self._failing(kinds)]

    def _failing(self, choices: list[str]) -> list[dict]:
        kinds = {k for c in choices for k in FAIL_ON_KINDS[c]}
        return [f for f in self.data["findings"] if f["kind"] in kinds]

    def assert_clean(self, fail_on=("orphans",)) -> None:
        """Raise AssertionError, listing the problems in plain sentences, when anything named in fail_on is found.

        Use in a test: `profile("tests/seed").assert_clean()`.
        """
        found = self.failures(fail_on)
        if found:
            src = self.data["source"]["name"]
            lines = [f"relational-profiler found {n_of(len(found), 'problem')} in {src}:"]
            lines += [f"- {m}" for m in found]
            raise AssertionError("\n".join(lines))

    # --- comparison with an earlier run
    def compare(self, baseline: Profile, fail_on=("orphans", "totals")) -> dict:
        """New, fixed and unchanged problems against an earlier run (its report.json), for the kinds in fail_on.

        A problem is matched by what it is about (the link, or the totals check), not by its counts: a link whose
        orphan count grew is "unchanged" and listed under `worse` as well.
        """
        kinds = _check_fail_on(fail_on)
        for d in (self.data, baseline.data):
            if d.get("quick"):
                raise InputError("A quick look reads part of the data and leaves checks out, so problems would look new "
                                 "or fixed that are not. Compare two full runs (without --quick)")
        now = {_issue_key(f): f for f in self._failing(kinds)}
        kind_set = {k for c in kinds for k in FAIL_ON_KINDS[c]}
        before = {_issue_key(f): f for f in baseline.data.get("findings", []) if f["kind"] in kind_set}
        new = [now[k] for k in now if k not in before]
        fixed = [before[k] for k in before if k not in now]
        same = [now[k] for k in now if k in before]
        worse = []
        for k in now:
            if k in before:
                b, n = baseline._rows(before[k]), self._rows(now[k])
                if b is not None and n is not None and n > b:
                    worse.append({"issue": k, "before": b, "now": n, "message": now[k]["message"]})
        b = baseline.data
        return {
            "baseline": {"source": (b.get("source") or {}).get("name"), "generated_at": b.get("generated_at"),
                         "tool_version": (b.get("tool") or {}).get("version")},
            "checked": kinds,
            "new": [{"issue": _issue_key(f), "message": f["message"]} for f in new],
            "fixed": [{"issue": _issue_key(f), "message": f["message"]} for f in fixed],
            "unchanged": [{"issue": _issue_key(f), "message": f["message"]} for f in same],
            "worse": worse,
        }

    def _rows(self, f: dict) -> int | None:
        """Rows behind a finding: its own count, else that of the link or totals check it is about."""
        if f.get("rows") is not None:
            return f["rows"]
        if f.get("link"):
            for l in self.data.get("links", []):
                if l["id"] == f["link"] and l.get("health"):
                    return l["health"]["orphans"]["rows"]
        if f.get("check"):
            for r in self.data.get("totals", []):
                if r["id"] == f["check"]:
                    return r["mismatches"]
        return None

    def apply_baseline(self, baseline: Profile, fail_on=("orphans", "totals"), growth: str | None = None) -> dict:
        """compare(), and keep the result in the report (data["baseline"]) so every output shows it.

        growth: a --fail-on-growth limit ("rows:10", "pct:5", or "" for any growth); the problems that grew past
        it are listed in data["baseline"]["grown"].
        """
        from .diff import diff_reports

        cmp = self.compare(baseline, fail_on)
        if growth is not None:
            cmp["growth_limit"] = growth or "rows:0"
            cmp["grown"] = grown_past(cmp, growth)
        self.data["changes"] = diff_reports(baseline.data, self.data)  # the "What changed" section
        self.data["baseline"] = cmp
        return cmp


    # --- renderers
    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.data, indent=indent, ensure_ascii=False)

    def mermaid(self) -> str:
        from .erd import mermaid

        return mermaid(self.data)

    def html(self) -> str:
        from .html_report import render

        return render(self.data)

    def markdown(self) -> str:
        from .markdown import render

        return render(self.data)

    def dbml(self) -> str:
        """Tables, keys and links as DBML (dbdiagram.io and other DBML tools)."""
        from .exports import dbml

        return dbml(self.data)

    def data_dictionary(self) -> str:
        """A Markdown data dictionary: one section per table, one row per column."""
        from .exports import data_dictionary

        return data_dictionary(self.data)

    def write_dbml(self, path) -> Path:
        return write_text(path, self.dbml())

    def write_data_dictionary(self, path) -> Path:
        return write_text(path, self.data_dictionary())

    def write_json(self, path) -> Path:
        return write_text(path, self.to_json() + "\n")

    def write_mermaid(self, path) -> Path:
        return write_text(path, self.mermaid())

    def write_html(self, path) -> Path:
        return write_text(path, self.html())

    def write_markdown(self, path) -> Path:
        return write_text(path, self.markdown())


def parse_growth_limit(text: str | None) -> tuple[str, float]:
    """`--fail-on-growth` limits: "" or None (any growth), "rows:10" (more than 10 extra rows), "pct:5" (more than 5%
    more rows than before)."""
    if not text:
        return "rows", 0.0
    kind, _, num = text.partition(":")
    kind = kind.strip().lower()
    try:
        value = float(num)
    except ValueError:
        value = -1.0
    if kind not in ("rows", "pct") or value < 0:
        raise InputError(f"--fail-on-growth: '{text}' is not a limit. Use rows:N (more than N extra rows) or pct:P "
                         f"(more than P% more rows), or leave it out to fail on any growth.")
    return kind, value


def grown_past(cmp: dict, limit: str | None) -> list[dict]:
    """The `worse` entries of a comparison that grew by more than the limit."""
    kind, value = parse_growth_limit(limit)
    out = []
    for w in cmp["worse"]:
        extra = w["now"] - w["before"]
        pct = extra / w["before"] * 100 if w["before"] else float("inf")
        if (kind == "rows" and extra > value) or (kind == "pct" and pct > value):
            out.append(dict(w, extra=extra, percent=None if w["before"] == 0 else round(pct, 1)))
    return out


def write_text(path, text: str) -> Path:
    p = Path(path)
    if p.parent and not p.parent.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")
    return p
