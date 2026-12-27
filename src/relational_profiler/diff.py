"""What changed from one state of the data to the next: problems, rows, tables, columns, what the columns hold, keys and links.

compare() takes the data itself (folders, files, databases) or reports of earlier runs; `relational-profiler compare OLD NEW` makes a page
of it, and `profile --baseline` a section in the report. Problems are matched by the link or check they are about, rows by the key of
their table (rowdiff.py).
"""

from __future__ import annotations

import html
import json
import os
import re
import tempfile
from pathlib import Path

from .columns import ALL_UP_TO
from .keys import ACCEPTED_STATUSES
from .loader import InputError
from .notebook import Shown
from .rowdiff import compare_rows, in_words, keep, the_same
from .util import n_of, percent, plain_status

ROW_CHANGE_SHARE = 0.10  # a table's row count is listed as changed when it moved by more than 10%
ENOUGH = 30  # rows on both sides, before a share or an average says anything


def _tables(d: dict) -> dict:
    return {t["name"]: t for t in d.get("tables", [])}


def _key(t: dict) -> str | None:
    if t.get("primary_key"):
        return t["primary_key"]["column"]
    ck = t.get("composite_key")
    return "(" + ", ".join(ck["columns"]) + ")" if ck else None


def _accepted(d: dict) -> dict:
    return {l["id"]: l for l in d.get("links", []) if l["status"] in ACCEPTED_STATUSES}


def _orphans(l: dict) -> int | None:
    o = ((l.get("health") or {}).get("orphans") or {})
    return None if o.get("checked") is False else (o.get("rows") or 0)


def diff_reports(old: dict, new: dict, always=()) -> dict:
    """What changed from one report to the next. What only one of the two runs looked for is left out, and named: it would look new or
    fixed and is neither. always: the --fail-on choices that are compared in any case, because a run must not pass for want of a check."""
    from .result import FAIL_ON_CHOICES, Profile, not_looked_for

    left_out = [c for c in FAIL_ON_CHOICES if c not in always and c in not_looked_for(old) + not_looked_for(new)]
    problems = Profile(new).compare(Profile(old), [c for c in FAIL_ON_CHOICES if c not in left_out])
    ot, nt = _tables(old), _tables(new)
    rows = []
    for name in sorted(set(ot) & set(nt)):
        a, b = ot[name]["rows"], nt[name]["rows"]
        if a != b and (a == 0 or abs(b - a) / a > ROW_CHANGE_SHARE):
            rows.append({"table": name, "before": a, "now": b})
    columns = []
    for name in sorted(set(ot) & set(nt)):
        oc = {c["name"]: c for c in ot[name]["columns"]}
        nc = {c["name"]: c for c in nt[name]["columns"]}
        for c in sorted(set(nc) - set(oc)):
            columns.append({"table": name, "column": c, "change": "added", "before": None, "now": nc[c]["type"]})
        for c in sorted(set(oc) - set(nc)):
            columns.append({"table": name, "column": c, "change": "removed", "before": oc[c]["type"], "now": None})
        for c in sorted(set(oc) & set(nc)):
            if oc[c]["type"] != nc[c]["type"]:
                columns.append({"table": name, "column": c, "change": "type", "before": oc[c]["type"],
                                "now": nc[c]["type"]})
            elif (oc[c].get("nulls") or 0) == 0 and (nc[c].get("nulls") or 0) > 0 and ot[name]["rows"]:
                columns.append({"table": name, "column": c, "change": "now has empty values", "before": 0,
                                "now": nc[c]["nulls"]})
    keys = [{"table": n, "before": _key(ot[n]), "now": _key(nt[n])} for n in sorted(set(ot) & set(nt))
            if _key(ot[n]) != _key(nt[n])]
    ol, nl = _accepted(old), _accepted(new)
    links_changed = []
    for i in sorted(set(ol) & set(nl)):
        a, b = _orphans(ol[i]), _orphans(nl[i])
        if ol[i]["status"] != nl[i]["status"] or a != b:
            links_changed.append({"link": i, "status_before": ol[i]["status"], "status_now": nl[i]["status"],
                                  "orphans_before": a, "orphans_now": b})
    return {
        "before": _run(old),
        "now": _run(new),
        "problems": {"new": problems["new"], "fixed": problems["fixed"], "unchanged": problems["unchanged"],
                     "worse": problems["worse"]},
        "not_compared": left_out,
        "tables_added": sorted(set(nt) - set(ot)),
        "tables_removed": sorted(set(ot) - set(nt)),
        "row_counts": rows,
        "columns": columns,
        "values": _what_columns_hold(ot, nt),
        "keys": keys,
        "links_added": [{"link": i, "status": nl[i]["status"], "orphans": _orphans(nl[i])}
                        for i in sorted(set(nl) - set(ol))],
        "links_removed": [{"link": i, "status": ol[i]["status"]} for i in sorted(set(ol) - set(nl))],
        "links_changed": links_changed,
    }


def _run(d: dict) -> dict:
    return {"source": d.get("source", {}).get("name"), "path": d.get("source", {}).get("path"), "generated_at": d.get("generated_at"),
            "tool_version": (d.get("tool") or {}).get("version"), "schema_version": d.get("schema_version")}


# ------------------------------------------------------------------ what the columns hold

def _what_columns_hold(old: dict, new: dict) -> list[dict]:
    """Where a column is not filled as it was: more or fewer empty values, a value that is new or gone, another average. Only
    what cannot be chance is listed; it is a fact, not a problem."""
    out = []
    for name in sorted(set(old) & set(new)):
        a, b = old[name]["rows"], new[name]["rows"]
        if min(a, b) < ENOUGH:
            continue
        there = {c["name"]: c for c in old[name]["columns"]}
        whole = not (old[name].get("sample") or new[name].get("sample"))
        for c in new[name]["columns"]:
            o = there.get(c["name"])
            if o is None or o["type"] != c["type"]:
                continue
            for x in [_empty(o, c, a, b), *(_known_values(o, c, a, b) if whole else ()), _average(o, c, a, b)]:
                if x:
                    out.append({"table": name, "column": c["name"], **x})
    return out


def _empty(o: dict, c: dict, a: int, b: int) -> dict | None:
    p, q = (o.get("nulls") or 0) / a, (c.get("nulls") or 0) / b
    both = (p * a + q * b) / (a + b)
    chance = 3 * (both * (1 - both) * (1 / a + 1 / b)) ** 0.5
    if p and abs(q - p) > chance and (abs(q - p) >= 0.1 or abs(q - p) >= 0.02 and max(p, q) >= 3 * min(p, q)):  # from none at all: see "columns"
        return {"change": "empty values", "before": round(p, 4), "now": round(q, 4)}
    return None


def _known_values(o: dict, c: dict, a: int, b: int) -> list[dict]:
    """The values of a column that has few of them, each in many rows: a status, a country, a type."""
    def tally(x: dict) -> dict | None:
        top = {str(v["value"]): v["count"] for v in x.get("top_values") or []}
        few = 0 < x["distinct"] <= ALL_UP_TO and len(top) == x["distinct"] and sum(top.values()) >= 3 * len(top)
        return top if few and not x.get("id_like") and x["type"] in ("text", "boolean") else None

    was, now = tally(o), tally(c)
    if was is None or now is None:
        return []
    return ([{"change": "new value", "value": v, "before": 0, "now": n} for v, n in now.items() if v not in was]
            + [{"change": "value gone", "value": v, "before": n, "now": 0} for v, n in was.items() if v not in now and n * b / a >= 5])


def _average(o: dict, c: dict, a: int, b: int) -> dict | None:
    if c["type"] not in ("integer", "decimal") or o.get("mean") is None or c.get("mean") is None or o["unique"] or c["unique"] or c.get("id_like"):
        return None

    def spread(x: dict) -> float:  # the variance, as far as twelve bars show it
        bins = (x.get("histogram") or {}).get("bins") or []
        n = sum(y["count"] for y in bins)
        return sum(y["count"] * (((y["from"] + y["to"]) / 2 - x["mean"]) ** 2 + (y["to"] - y["from"]) ** 2 / 12) for y in bins) / n if n else 0.0

    p, q, step = spread(o), spread(c), abs(c["mean"] - o["mean"])
    chance = 4 * (p / a + q / b) ** 0.5
    if step > chance and step >= 0.2 * abs(o["mean"]) and step >= 0.25 * max(p, q) ** 0.5:
        return {"change": "average", "before": o["mean"], "now": c["mean"]}
    return None


def value_in_words(x: dict) -> str:
    """What changed in a column, as the end of a sentence that starts with its name."""
    if x["change"] == "empty values":
        return f"{percent(x['before'])} of the rows were empty, now {percent(x['now'])}"
    if x["change"] == "average":
        return f"the average was {_short(x['before'])}, now {_short(x['now'])}"
    if x["change"] == "new value":
        return f"'{x['value']}' is new ({n_of(x['now'], 'row')})"
    return f"no row has '{x['value']}' any more ({n_of(x['before'], 'row')} had it)"


def _short(x) -> str:
    return f"{x:,.0f}" if abs(x) >= 1000 else f"{x:.4g}"


# ------------------------------------------------------------------ two states of the data

class Changes(Shown):
    """What changed. `data` is the JSON document; `failures()` and the write_ functions are those of a Profile."""

    def __init__(self, data: dict):
        self.data = data

    def __repr__(self) -> str:
        return f"<Changes in {self.data['now'].get('source')}: {in_short(self.data)}>"

    def failures(self, fail_on=("orphans",)) -> list[str]:
        """The plain sentences of what is new under `fail_on`: the choices of profile(), and "rows": rows that are new, gone or
        changed, and tables that only one side has. Empty: nothing."""
        from .result import FAIL_ON_CHOICES, FAIL_ON_KINDS

        asked = [fail_on] if isinstance(fail_on, str) else list(fail_on)
        if wrong := [x for x in asked if x not in (*FAIL_ON_CHOICES, "rows")]:
            raise InputError(f"--fail-on: unknown condition '{wrong[0]}'. Choose from: {', '.join((*FAIL_ON_CHOICES, 'rows'))}")
        if missing := [IN_WORDS[x] for x in asked if x in self.data["not_compared"]]:
            raise InputError(f"--fail-on: {', '.join(missing)} were not compared, because one of the two runs did not look for them")
        kinds = {k for x in asked if x != "rows" for k in FAIL_ON_KINDS[x]}
        out = [x["message"] for x in self.data["problems"]["new"] if x["issue"].split(":", 1)[0] in kinds]
        if "rows" in asked:
            if self.data.get("rows") is None:
                raise InputError("--fail-on rows compares the rows of two states of the data. Give the data on both sides, not a report")
            out += [f"{t}: only in the older data" for t in self.data["tables_removed"]] + [f"{t}: only in the newer data" for t in self.data["tables_added"]]
            out += [in_words(r) for r in self.data["rows"] if not the_same(r)]
        return out

    def _summary(self) -> dict:
        c = self.data
        items = [("New", x["message"]) for x in c["problems"]["new"]] + [("Fixed", x["message"]) for x in c["problems"]["fixed"]]
        items += [("Rows", in_words(r)) for r in c.get("rows") or [] if not the_same(r)]
        items += [("Column", f"{x['table']}.{x['column']}: {value_in_words(x)}") for x in c.get("values") or []]
        return {"title": c["now"].get("source") or "", "meta": f"compared with {_older(c)}",
                "tiles": [(label, value, "", tone) for label, value, tone in _tiles(c)], "items": items,
                "hint": "<code>.show()</code> for the whole page, <code>.write_html('changes.html')</code> to keep it"}

    def _page(self) -> str:
        return self.html()

    def html(self) -> str:
        return page(self.data)

    def markdown(self) -> str:
        return markdown(self.data)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.data, indent=indent, ensure_ascii=False)

    def write_html(self, path) -> Path:
        return _write(path, self.html())

    def write_markdown(self, path) -> Path:
        return _write(path, self.markdown())

    def write_json(self, path) -> Path:
        return _write(path, self.to_json() + "\n")


def _write(path, text: str) -> Path:
    from .result import write_text

    return write_text(path, text)


def compare(old, new, *, include_values: bool = True, mask_pii: bool = False, config: str | os.PathLike | bool | None = None,
            schema: str | list[str] | None = None, full: bool = False, max_rows: int | None = None, timeout: float | None = None,
            progress=None, _always=()) -> Changes:
    """What changed from one state of the data to the next.

    old and new: the data itself, as profile() takes it (a folder, a file, a database URL, DataFrames), or a report of it: the
    file that profile(...).write_json() or `profile --json` wrote, or a Profile. When both are the data, their rows are compared, too:
    matched by the key of the table, each row is new, gone, changed or the same. A table without a key is compared as whole rows.
    Tables are the same when their names are, up to capitals and a date in them (sales_2026_01, sales_2026_02), and
    when there is only one on both sides.

    include_values, mask_pii, config, schema, full, max_rows, timeout, progress: as in profile(), for both sides. The data is always
    read as a whole. While it runs, a copy of the older data is in a temporary folder, which is deleted at the end.
    Returns a Changes: `.data` (a dict), `.failures(fail_on)`, `.write_html()`, `.write_json()`, `.write_markdown()`, and `.show()`.
    """
    from .dbsource import is_url
    from .result import Profile, profile
    from .session import is_frames

    sides = [x if isinstance(x, Profile) else _report(x) for x in (old, new)]
    server = {k: v for k, v in (("schema", schema), ("full", full), ("max_rows", max_rows), ("timeout", timeout)) if v}
    urls = [side is None and not is_frames(x) and is_url(str(x)) for side, x in zip(sides, (old, new))]
    if server and not any(urls):
        raise InputError("--schema, --full, --max-rows and --timeout are for databases (a URL)")
    both, rows, kept, names = sides == [None, None], [], {}, {}

    def compare_here(s) -> None:
        names.update(same_tables(list(kept), [t.name for t in s.db.tables]))
        rows.extend(compare_rows(s, kept, names))

    with tempfile.TemporaryDirectory(prefix="relational-profiler-", ignore_cleanup_errors=True) as folder:
        for i, (x, then) in enumerate(((old, lambda s: kept.update(keep(s, folder))), (new, compare_here))):
            if sides[i] is None:
                sides[i] = profile(x, include_values=include_values, mask_pii=mask_pii, config=config, progress=progress,
                                   _also=("rows", then) if both else None, **(server if urls[i] else {}))
    a, b = (p.data for p in sides)
    names = names or same_tables([t["name"] for t in a["tables"]], [t["name"] for t in b["tables"]])
    c = diff_reports(_renamed(a, names), b, always=_always)
    c["renamed"], c["rows"] = names, rows if both else None
    c["personal_data_shown"] = _personal_shown(b, rows)
    return Changes(c)


def _report(x):
    """A file that is a report of an earlier run, as a Profile; None: it is data."""
    from .result import Profile
    from .session import is_frames

    if is_frames(x):
        return None
    path = Path(x)
    named = path.suffix.lower() == ".json"
    try:
        with open(path, "rb") as f:
            written = b'"schema_version"' in f.read(300)
    except OSError:  # a folder, a URL, or nothing
        if named and not path.is_dir():
            raise InputError(f"There is no file {x}") from None
        return None
    if not (named or written):
        return None
    try:
        p = Profile.from_json(path)
        good = "findings" in p.data and "tables" in p.data and "schema_version" in p.data
    except (ValueError, TypeError):  # not JSON, or not even text
        good = False
    if not good:
        raise InputError(f"{x} is not a report written with profile --json. To compare the data of JSON files, put those of each side "
                         f"into a folder")
    if not str(p.data["schema_version"]).startswith("1."):
        raise InputError(f"{x} has schema version {p.data['schema_version']}; this version of relational-profiler reads 1.x")
    return p


def same_tables(old: list[str], new: list[str]) -> dict[str, str]:
    """The tables that have another name now, as {name now: name then}: the capitals differ, or a date in the name of the file,
    or there is only one table on both sides."""
    if len(old) == len(new) == 1:
        return {new[0]: old[0]} if old != new else {}

    def undated(name: str) -> str:
        return re.sub(r"[\d\W_]+", "", name.lower()) if len(re.findall(r"\d", name)) >= 4 else ""

    out = {}
    for form in (str.lower, undated):
        for n in new:
            there, here = [o for o in old if form(o) == form(n)], [x for x in new if form(x) == form(n)]
            if form(n) and n not in old and n not in out and len(there) == len(here) == 1 and there[0] not in new and there[0] not in out.values():
                out[n] = there[0]
    return out


VALUES_IN_A_REPORT = {"top_values", "samples", "values", "value", "examples", "min", "max", "path"}


def _renamed(d: dict, names: dict[str, str]) -> dict:
    """The older report with the names that its tables have now, so that its problems can be matched."""
    if not names:
        return d
    now = {then: n for n, then in names.items()}
    word = re.compile(rf"(?<!\w)(?:{'|'.join(re.escape(x) for x in sorted(now, key=len, reverse=True))})(?!\w)")

    def walk(x):
        if isinstance(x, str):
            return word.sub(lambda m: now[m[0]], x)
        if isinstance(x, list):
            return [walk(y) for y in x]
        return {k: v if k in VALUES_IN_A_REPORT else walk(v) for k, v in x.items()} if isinstance(x, dict) else x

    return {**walk(d), "source": d.get("source")}


def _personal_shown(d: dict, rows: list[dict]) -> int:
    """How many columns of personal data have values among the examples and keys of changed rows."""
    seen = {(r["table"], c) for r in rows for c in [*(x["column"] for x in r["columns"] if x["examples"]),
                                                    *((r["key"] or []) if r["added_keys"] or r["removed_keys"] or any(x["examples"] for x in r["columns"]) else [])]}
    return sum(1 for t in d["tables"] for c in t["columns"] if (t["name"], c["name"]) in seen and (c.get("personal_data") or {}).get("kind", "secret") != "secret")


# ------------------------------------------------------------------ in words

IN_WORDS = {"rules": "rules in the data", "duplicates": "possible duplicates", "values": "values and rows that look wrong",
            "keys": "keys that several rows share"}


def about_the_runs(c: dict) -> list[str]:
    """What the reader must know about the two runs before the changes, as sentences."""
    out, a, b = [], c["before"].get("tool_version"), c["now"].get("tool_version")
    if c.get("renamed"):
        out.append("Compared as one table: " + ", ".join(f"{then} and {now}" for now, then in c["renamed"].items()))
    if c.get("not_compared"):
        out.append(f"Not compared: {', '.join(IN_WORDS[x] for x in c['not_compared'])}. One of the two runs did not look for them")
    if a and b and a != b:
        out.append(f"The runs were made with relational-profiler {a} and {b}. A newer version finds more, so a problem can be new in the "
                   f"report and old in the data")
    return out


def counts(c: dict) -> dict:
    return {"new_problems": len(c["problems"]["new"]), "fixed_problems": len(c["problems"]["fixed"]),
            "grown_problems": len(c["problems"]["worse"]),
            "tables_added": len(c["tables_added"]), "tables_removed": len(c["tables_removed"]),
            "columns_changed": len(c["columns"]), "links_added": len(c["links_added"]),
            "links_removed": len(c["links_removed"]), "links_changed": len(c["links_changed"]),
            "values_changed": len(c.get("values") or []), "tables_with_other_rows": sum(1 for r in c.get("rows") or [] if not the_same(r))}


def in_short(c: dict) -> str:
    """One line for the terminal and for Markdown."""
    k = counts(c)
    return (f"{n_of(k['new_problems'], 'new problem')}, {k['fixed_problems']} fixed, {k['grown_problems']} grown; "
            f"{n_of(k['tables_added'], 'table')} added, {k['tables_removed']} removed; {n_of(k['columns_changed'], 'column change')}; "
            f"{n_of(k['links_added'], 'link')} added, {k['links_removed']} removed, {k['links_changed']} changed")


def rows_in_words(c: dict, most: int = 15) -> list[str]:
    """The rows, for the terminal and for Markdown: one line for each table where they are not the same, and one for the others."""
    rows = c.get("rows")
    if rows is None:
        return []
    other, same = [r for r in rows if not the_same(r)], [r for r in rows if the_same(r)]

    def said(r: dict) -> str:
        return in_words(r) + (f". {r['note'][0].upper()}{r['note'][1:]}" if r["key"] and r["note"] else "")

    return ([said(r) for r in other[:most]] + [f"... and {len(other) - most} more tables"] * (len(other) > most)
            + ([f"the same in both: {_names([r['table'] for r in same])}"] if same else []))


def _names(names: list[str], most: int = 10) -> str:
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def _older(c: dict) -> str:
    """What the newer data was compared with: the older data, or the run of a report."""
    b = c["before"]
    if c.get("rows") is not None:
        return b["path"] if b.get("source") == c["now"].get("source") and b.get("path") else b.get("source") or "the older data"
    return f"the run of {_when(b)}" + (f" (relational-profiler {b['tool_version']})" if b.get("tool_version") else "")


def _when(run: dict) -> str:
    return (run.get("generated_at") or "?").replace("T", " ").replace("+00:00", " UTC")


def nothing_changed(c: dict) -> bool:
    return not any(v for v in counts(c).values())


# ------------------------------------------------------------------ HTML

e = html.escape


def _n(v) -> str:
    return "-" if v is None else f"{v:,}"


def _tiles(c: dict) -> list[tuple[str, str, str]]:
    """(label, value, tone)"""
    k, rows = counts(c), c.get("rows")
    out = [("New problems", _n(k["new_problems"]), "bad" if k["new_problems"] else "ok"),
           ("Fixed", _n(k["fixed_problems"]), "ok" if k["fixed_problems"] else ""),
           ("Grown", _n(k["grown_problems"]), "warn" if k["grown_problems"] else "")]
    if rows is not None:
        new, gone, changed = (sum(r[x] or 0 for r in rows) for x in ("added", "removed", "changed"))
        out += [("Rows new", _n(new), ""), ("Rows gone", _n(gone), ""), ("Rows changed", _n(changed), "")]
    return out + [("Tables added / removed", f"{k['tables_added']} / {k['tables_removed']}", ""),
                  ("Columns changed", _n(k["columns_changed"]), "warn" if k["columns_changed"] else ""),
                  ("Links added / removed", f"{k['links_added']} / {k['links_removed']}", "")]


def _rows_html(rows: list[dict]) -> str:
    """The rows of each table: how many are new, gone, changed; and which columns of the changed ones, with examples."""
    other = [(i, r) for i, r in enumerate(rows) if not the_same(r)]
    same = [r["table"] for r in rows if the_same(r)]
    out = ['<h3 id="rows">Rows</h3>']
    if other:
        out.append('<div class="scroll"><table class="grid"><thead><tr><th>Table</th><th>Matched by</th>'
                   + "".join(f'<th class="num">{x}</th>' for x in ("Before", "Now", "New", "Gone", "Changed", "The same")) + "</tr></thead><tbody>")
        for i, r in other:
            name = f"<code>{e(r['table'])}</code>"
            by = e(", ".join(r["key"])) if r["key"] else "whole rows" if r["added"] is not None else "-"
            out.append(f'<tr><td>{f"""<a href="#rows-{i}">{name}</a>""" if _more(r) else name}</td><td>{by}</td>'
                       + "".join(f'<td class="num">{x}</td>' for x in (_n(r["before"]), _n(r["now"]), _n(r["added"]), _n(r["removed"]),
                                                                         _n(r["changed"]) if r["key"] else "-", _n(r["same"]))) + "</tr>")
        out.append("</tbody></table></div>")
    if same:
        out.append(f'<p class="muted">The same in both: {e(_names(same, 60))}.</p>')
    for i, r in other:
        if _more(r):
            out.append(f'<div class="card" id="rows-{i}"><strong>{e(in_words(r))}</strong>' + _row_details(r) + "</div>")
    return "\n".join(out)


def _more(r: dict) -> bool:
    return bool(r["columns"] or r["added_keys"] or r["removed_keys"] or r["note"] and r["added"] is not None)


def _row_details(r: dict) -> str:
    out = [f'<p class="muted">{e(r["note"][0].upper() + r["note"][1:])}.</p>'] if r["note"] else []
    for label, keys, n in (("New", r["added_keys"], r["added"]), ("Gone", r["removed_keys"], r["removed"])):
        if keys:
            listed = ", ".join(f"<code>{e(k)}</code>" for k in keys)
            out.append(f"<p>{label}: {e(', '.join(r['key']))} {listed}{' and more' if n > len(keys) else ''}</p>")
    if r["columns"]:
        out.append('<table class="grid"><thead><tr><th>Column</th><th class="num">Rows changed</th><th>Examples</th></tr></thead><tbody>')
        for c in r["columns"]:
            shown = "<br>".join(f"{e(x['key'])}: {_value(x['before'])} \u2192 {_value(x['now'])}" for x in c["examples"])
            out.append(f'<tr><td class="cname">{e(c["column"])}</td><td class="num">{c["rows"]:,}</td><td class="said">{shown or "-"}</td></tr>')
        out.append("</tbody></table>")
    return "".join(out)


def _value(v) -> str:
    return '<span class="muted">empty</span>' if v is None else f"<code>{e(f'{v:.12g}' if isinstance(v, float) else str(v))}</code>"


def section(c: dict) -> str:
    """The "What changed" section, for the report of a --baseline run and for the compare page."""
    how = "Rows are matched by the key of their table, problems" if c.get("rows") is not None else "Problems are matched"
    out = ['<section id="changes"><h2>What changed</h2>',
           f'<p class="lead">Compared with {e(_older(c))}. {how} by the link or check they are about, not by their counts.</p>',
           *(f'<p class="muted">{e(x)}.</p>' for x in about_the_runs(c)), '<div class="tiles wide">']
    for label, value, tone in _tiles(c):
        out.append(f'<div class="tile {tone}"><div class="tlabel">{e(label)}</div><div class="tvalue">'
                   f'{e(value)}</div></div>')
    out.append("</div>")
    if nothing_changed(c):
        out.append(f'<p class="empty">Nothing changed: the same problems, {"rows, " if c.get("rows") is not None else ""}tables, columns, keys and links.</p>')

    def block(title: str, items: list[str]) -> None:
        if items:
            out.append(f'<h3>{e(title)} <span class="count">{len(items)}</span></h3><ul class="facts">'
                       + "".join(f"<li>{x}</li>" for x in items) + "</ul>")

    p = c["problems"]
    block("New problems", [e(x["message"]) for x in p["new"]])
    block("Fixed", [e(x["message"]) for x in p["fixed"]])
    block("Grown (more rows than before)", [f"{e(x['issue'])}: {_n(x['before'])} \u2192 {_n(x['now'])} rows"
                                            for x in p["worse"]])
    if c.get("rows"):
        out.append(_rows_html(c["rows"]))
    block("Tables added", [f"<code>{e(t)}</code>" for t in c["tables_added"]])
    block("Tables removed", [f"<code>{e(t)}</code>" for t in c["tables_removed"]])
    block("Row counts", [f"<code>{e(r['table'])}</code>: {_n(r['before'])} \u2192 {_n(r['now'])} rows"
                         for r in c["row_counts"]])
    block("Columns", [f"<code>{e(x['table'])}.{e(x['column'])}</code>: {e(x['change'])}"
                      + (f" ({e(str(x['before']))} \u2192 {e(str(x['now']))})" if x["change"] == "type" else "")
                      + (f" ({n_of(x['now'], 'row')})" if x["change"].startswith("now has") else "") for x in c["columns"]])
    block("What the columns hold", [f"<code>{e(x['table'])}.{e(x['column'])}</code>: {e(value_in_words(x))}" for x in c.get("values") or []])
    block("Keys", [f"<code>{e(x['table'])}</code>: {e(str(x['before']))} \u2192 {e(str(x['now']))}" for x in c["keys"]])
    block("Links added", [f"<code>{e(x['link'])}</code> ({e(plain_status(x['status']))}"
                          + (f", {_n(x['orphans'])} orphan rows" if x["orphans"] else "") + ")"
                          for x in c["links_added"]])
    block("Links removed", [f"<code>{e(x['link'])}</code> (was {e(plain_status(x['status']))})" for x in c["links_removed"]])
    block("Links changed", [f"<code>{e(x['link'])}</code>: "
                            + (f"{e(plain_status(x['status_before']))} \u2192 {e(plain_status(x['status_now']))}; "
                               if x["status_before"] != x["status_now"] else "")
                            + f"orphan rows {_n(x['orphans_before'])} \u2192 {_n(x['orphans_now'])}"
                            for x in c["links_changed"]])
    out.append("</section>")
    return "\n".join(out)


def page(c: dict) -> str:
    """A page of its own: `relational-profiler compare OLD NEW`."""
    from . import __version__
    from .page import page as frame
    from .page import when
    from .result import TOOL_URL

    now = c["now"]
    d = {"source": {"name": now.get("source") or ""}, "tool": {"version": __version__, "url": TOOL_URL}}
    return frame(d, "what changed", section(c), shown=c.get("personal_data_shown") or 0,
                 meta=f"compared with {_older(c)}" if c.get("rows") is not None else f"this run: {when(now)}")


def markdown(c: dict) -> str:
    out = [f"## relational-profiler: what changed in {c['now'].get('source') or ''}", "", f"**{in_short(c)}.**", "",
           *(y for x in about_the_runs(c) for y in (f"{x}.", ""))]
    for label, items in (("New", c["problems"]["new"]), ("Fixed", c["problems"]["fixed"])):
        for x in items[:25]:
            out.append(f"- {label}: {x['message']}")
    out += [f"- Rows: {x}" for x in rows_in_words(c, 25)]
    for x in c["columns"][:25]:
        out.append(f"- Column `{x['table']}.{x['column']}`: {x['change']}")
    for x in (c.get("values") or [])[:25]:
        out.append(f"- Column `{x['table']}.{x['column']}`: {value_in_words(x)}")
    for x in c["links_removed"][:25]:
        out.append(f"- Link removed: `{x['link']}`")
    from .brand import BRAND, MARKDOWN_URL

    out += ["", f"<sub>[relational-profiler by {BRAND}]({MARKDOWN_URL})</sub>"]
    return "\n".join(out) + "\n"
