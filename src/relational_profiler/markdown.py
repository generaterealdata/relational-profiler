"""A short Markdown summary, sized for a pull-request comment. GitHub renders the Mermaid block as a diagram."""

from __future__ import annotations

from .util import group_keys, is_personal, n_of, not_run, orphans_clean, percent, personal_notice, plain_status, problems_first
from .health import NO_ROWS
from .keys import ACCEPTED_STATUSES
from .brand import BRAND, MARKDOWN_URL
from .erd import mermaid


def _cell(s: str) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


MAX_ROWS = 25


def _more(items: list) -> list[str]:
    """The last line of a list that is cut off."""
    return [f"- ... {len(items) - MAX_ROWS:,} more"] * (len(items) > MAX_ROWS)


def render(d: dict, diagram: bool = True) -> str:
    s = d["summary"]
    links = s["links"]
    acc = [l for l in d["links"] if l["status"] in ACCEPTED_STATUSES]
    out = [f"## relational-profiler: {_cell(d['source']['name'])}", ""]
    nc = s.get("links_not_checked") or 0
    empty = [l for l in acc if l["health"] and l["health"]["orphans"].get("not_checked_reason") == NO_ROWS]
    clean = orphans_clean(d, bool(nc or empty))
    if empty and len(empty) == len(acc):
        orphans = "orphans not checked: no rows"
    else:
        orphans = f"{n_of(s['orphan_rows'], 'orphan row')}: " + (
            "orphans found" if s["orphan_rows"] else
            {"none": "all links resolve"}.get(clean, clean))
        if empty:
            orphans += f"; {n_of(len(empty), 'link')} not checked: no rows"
    for note in d.get("notices") or []:
        out += [f"> **{_cell(note)}.**", ""]
    if shown := personal_notice(s.get("personal_data_shown", 0)):
        out += [f"> **{shown}**", ""]
    skipped = not_run(d)
    conf = links.get("configured", 0)
    out.append(f"**{n_of(s['tables'], 'table')}, {n_of(s['rows'], 'row')}. {n_of(links['declared'] + conf + links['inferred'], 'link')} "
               f"({links['declared']} declared, " + (f"{conf} from the links file, " if conf else "")
               + f"{links['inferred']} found in the data), "
               f"{orphans}"
               + (f"; {n_of(nc, 'link')} not checked" if nc else "") + ".**")
    out.append("")
    unchecked = [l for l in acc if l["health"] and l["health"]["orphans"].get("checked") is False and l not in empty]
    if unchecked:
        out += ["Not checked for orphans:", ""]
        for l in unchecked[:MAX_ROWS]:
            o = l["health"]["orphans"]
            tip = f" Suggested index (never run by this tool): `{_cell(o['suggested_index'])}`" \
                if o.get("suggested_index") else ""
            out.append(f"- `{_cell(l['id'])}`: not checked: {_cell(o['not_checked_reason'])}.{tip}")
        out += _more(unchecked) + [""]
    v = d.get("declared_vs_found")
    if v and s["rows"]:
        out.append(f"Declared vs found in the data: {len(v['declared'])} declared "
                   f"({len(v['declared_broken'])} broken by the data), {len(v['found_only_in_data'])} found only "
                   f"in the data" + (f", {len(v['configured'])} from the links file" if v["configured"] else "") + ".")
        for x in v["declared_broken"][:MAX_ROWS]:
            out.append(f"- declared, broken: `{_cell(x['link'])}` ({n_of(x['orphan_rows'], 'orphan row')})")
        out.append("")

    b = d.get("baseline")
    if b:
        out.append(f"**Compared with the baseline: {len(b['new'])} new, {len(b['fixed'])} fixed, "
                   f"{len(b['unchanged'])} unchanged.**")
        out.append("")
        for label, items in (("New", b["new"]), ("Fixed", b["fixed"])):
            for x in items[:MAX_ROWS]:
                out.append(f"- {label}: {_cell(x['message'])}")
        for x in b["worse"][:MAX_ROWS]:
            out.append(f"- More rows: `{_cell(x['issue'])}`: {x['before'] or 0:,} -> {x['now'] or 0:,}")
        if b["new"] or b["fixed"] or b["worse"]:
            out.append("")

    bad = [l for l in acc if l["health"] and l["health"]["orphans"]["rows"]]
    if bad:
        out += ["| Link | Orphan rows | Share | Rows (by key) | Values |", "|---|---:|---:|---|---|"]
        for l in bad[:MAX_ROWS]:
            o = l["health"]["orphans"]
            samples = ", ".join(f"`{_cell(x['value'])}`" for x in o["samples"][:3]) or "-"
            keys = "-"
            if o.get("rows_by_key"):
                keys = f"{_cell(o['child_key'])} " + ", ".join(_cell(r["key"]) for r in o["rows_by_key"][:5])
                if o["rows"] > 5:
                    keys += ", ..."
            out.append(f"| `{_cell(l['id'])}` | {o['rows']:,} | {percent(o['share'])} | {keys} | {samples} |")
        if len(bad) > MAX_ROWS:
            out.append(f"| ... {len(bad) - MAX_ROWS} more | | | | |")
        out.append("")
        out += ["<details><summary>SQL that lists the orphan rows</summary>", ""]
        for l in bad[:MAX_ROWS]:
            sql = l["health"]["orphans"].get("sql")
            if sql:
                out += [f"`{_cell(l['id'])}`", "", "```sql", sql, "```", ""]
        out += ["</details>", ""]

    own = d.get("checks") or []
    if own:
        n = s["checks"]
        out += [f"Your checks: {n['pass']} passed, {n['fail']} failed, {n['warn']} to look at"
                + (f", {n['not_checked']} not checked" if n["not_checked"] else "") + ".", ""]
        broken = [r for r in own if r["status"] != "pass"]
        for r in broken[:MAX_ROWS]:
            out.append(f"- {r['status'].replace('_', ' ')}: `{_cell(r['id'])}`: {_cell(r['summary'])}")
        out += _more(broken) + [""] * bool(broken)

    if d["totals"] and "totals" not in skipped:
        out += ["Totals checks (they fail a run only with `--fail-on totals`):", ""]
        shown, more = problems_first(d["totals"], "mismatches", MAX_ROWS)
        for r in shown:
            mark = "differs" if r["mismatches"] else "ok"
            out.append(f"- {mark}: `{_cell(r['id'])}`: {_cell(r['summary'])}")
            for x in r.get("explanations") or []:
                tip = f" Try `{_cell(x['suggestion'])}`." if x["suggestion"] else ""
                out.append(f"  - {_cell(x['message'])}.{tip}")
        out += [f"- ... {more} more"] * bool(more) + [""]

    dates = [r for r in d.get("date_checks") or [] if not r.get("likely_meaning_differs")]  # those are among the other findings
    if dates and "dates" not in skipped:
        out += ["Date order checks (they fail a run only with `--fail-on dates`):", ""]
        shown, more = problems_first(dates, "violations", MAX_ROWS)
        for r in shown:
            mark = "out of order" if r["violations"] else "ok"
            out.append(f"- {mark}: `{_cell(r['id'])}`: {_cell(r['summary'])}")
        out += [f"- ... {more} more"] * bool(more) + [""]

    broken = [r for r in d.get("rules") or [] if r["exceptions"] and r["kind"] not in ("copied_column", "code_list")]
    if broken:
        out += ["Rules in the data with exceptions (only high confidence counts for `--fail-on rules`):", ""]
        for r in broken[:MAX_ROWS]:
            out.append(f"- {r['confidence']}: `{_cell(r['id'])}`: {_cell(r['summary'])}")
        out += _more(broken) + [""]

    dups = [r for r in d.get("duplicates") or [] if r["confidence"] == "high"]
    if dups:
        out += ["Possible duplicates (the same person or company entered more than once):", ""]
        for r in dups[:MAX_ROWS]:
            keys = "; ".join(group_keys(g) for g in r["groups"][:5] if g["keys"])
            out.append(f"- `{_cell(r['table'])}`: {_cell(r['summary'])}" + (f" (keys {_cell(keys)})" if keys else ""))
            for g in [g for g in r["groups"] if g.get("values")][:5]:
                out.append("  - " + "; ".join(", ".join(_cell(v) for v in row.values() if v is not None) for row in g["values"]))
        out += _more(dups) + [""]

    odd = [f for f in d["findings"] if f["kind"] in ("repeated_key", "values", "lines")]
    if odd:
        out += ["Values and rows that look wrong (they fail a run only with `--fail-on values` or `--fail-on keys`):", ""]
        out += [f"- {_cell(f['message'])}" for f in odd[:MAX_ROWS]] + _more(odd) + [""]

    personal = [(t["name"], c) for t in d["tables"] for c in t["columns"] if is_personal(c)]
    if personal:
        out += ["Columns that look like personal data:", ""]
        for table, c in personal[:MAX_ROWS]:
            f = c["personal_data"]
            out.append(f"- `{_cell(table)}.{_cell(c['name'])}`: {f['label']} ({f['confidence']}"
                       + (", test data)" if f["test_data"] else ")"))
        out += _more(personal) + [""]

    other = [f for f in d["findings"] if f["kind"] not in ("orphans", "totals", "dates", "not_checked", "pii", "pii_possible", "rule",
                                                          "duplicates", "check", "check_warning", "repeated_key", "values", "lines")]
    if other:
        out += ["Other findings:", ""]
        for f in other[:MAX_ROWS]:
            out.append(f"- {f['severity']}: {_cell(f['message'])}")
        out += _more(other) + [""]

    if acc:
        out += ["<details><summary>All links</summary>", "",
                "| Link | Where from | Score | Rows per parent | Orphan rows |", "|---|---|---:|---|---:|"]
        for l in acc:
            h = l["health"] or {}
            score = "-" if l["score"] is None else f"{l['score']:.2f}"
            o = h.get("orphans") or {}
            orph = f"not checked{': no rows' if l in empty else ''}" if o.get("checked") is False else f"{o.get('rows') or 0:,}"
            out.append(f"| `{_cell(l['id'])}` | {plain_status(l['status'])} | {score} | "
                       f"{ {'1:1': 'one', '1:N': 'many'}.get(h.get('cardinality'), '-') } | {orph} |")
        out += ["", "</details>", ""]

    if diagram and acc:
        out += ["<details><summary>ER diagram</summary>", "", "```mermaid", mermaid(d).rstrip(), "```", "",
                "</details>", ""]
    out.append(f"<sub>relational-profiler {d['tool']['version']}: describes data, never generates it. "
               f"Nothing was sent anywhere.</sub>")
    out += ["", f"<sub>[relational-profiler by {BRAND}]({MARKDOWN_URL})</sub>"]
    return "\n".join(out) + "\n"
