"""What changed between two runs (two report.json files): problems, tables, columns, keys and links.

Used by `relational-profiler compare OLD.json NEW.json` (a page of its own) and by `profile --baseline` (a "What
changed" section in the report). Problems are matched as in --baseline: by the link or check they are about.
"""

from __future__ import annotations

import html

from .util import n_of, plain_status
from .keys import ACCEPTED_STATUSES

ROW_CHANGE_SHARE = 0.10  # a table's row count is listed as changed when it moved by more than 10%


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


def diff_reports(old: dict, new: dict) -> dict:
    from .result import FAIL_ON_CHOICES, Profile

    problems = Profile(new).compare(Profile(old), FAIL_ON_CHOICES)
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
            elif (oc[c].get("nulls") or 0) == 0 and (nc[c].get("nulls") or 0) > 0:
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
        "before": {"source": old.get("source", {}).get("name"), "generated_at": old.get("generated_at"),
                   "tool_version": (old.get("tool") or {}).get("version"), "schema_version": old.get("schema_version")},
        "now": {"source": new.get("source", {}).get("name"), "generated_at": new.get("generated_at"),
                "tool_version": (new.get("tool") or {}).get("version"), "schema_version": new.get("schema_version")},
        "problems": {"new": problems["new"], "fixed": problems["fixed"], "unchanged": problems["unchanged"],
                     "worse": problems["worse"]},
        "tables_added": sorted(set(nt) - set(ot)),
        "tables_removed": sorted(set(ot) - set(nt)),
        "row_counts": rows,
        "columns": columns,
        "keys": keys,
        "links_added": [{"link": i, "status": nl[i]["status"], "orphans": _orphans(nl[i])}
                        for i in sorted(set(nl) - set(ol))],
        "links_removed": [{"link": i, "status": ol[i]["status"]} for i in sorted(set(ol) - set(nl))],
        "links_changed": links_changed,
    }


def counts(c: dict) -> dict:
    return {"new_problems": len(c["problems"]["new"]), "fixed_problems": len(c["problems"]["fixed"]),
            "grown_problems": len(c["problems"]["worse"]),
            "tables_added": len(c["tables_added"]), "tables_removed": len(c["tables_removed"]),
            "columns_changed": len(c["columns"]), "links_added": len(c["links_added"]),
            "links_removed": len(c["links_removed"]), "links_changed": len(c["links_changed"])}


def nothing_changed(c: dict) -> bool:
    return not any(v for v in counts(c).values())


# ------------------------------------------------------------------ HTML

e = html.escape


def _n(v) -> str:
    return "-" if v is None else f"{v:,}"


def section(c: dict) -> str:
    """The "What changed" section, for the report of a --baseline run and for the compare page."""
    k = counts(c)
    when = (c["before"].get("generated_at") or "?").replace("T", " ").replace("+00:00", " UTC")
    tiles = [("New problems", k["new_problems"], "bad" if k["new_problems"] else "ok"),
             ("Fixed", k["fixed_problems"], "ok" if k["fixed_problems"] else ""),
             ("Grown", k["grown_problems"], "warn" if k["grown_problems"] else ""),
             ("Tables added / removed", f"{k['tables_added']} / {k['tables_removed']}", ""),
             ("Columns changed", k["columns_changed"], "warn" if k["columns_changed"] else ""),
             ("Links added / removed", f"{k['links_added']} / {k['links_removed']}", "")]
    out = ['<section id="changes"><h2>What changed</h2>',
           f'<p class="lead">Compared with the run of {e(when)}'
           + (f' (relational-profiler {e(c["before"]["tool_version"])})' if c["before"].get("tool_version") else "")
           + '. Problems are matched by the link or check they are about, not by their counts.</p>',
           '<div class="tiles">']
    for label, value, tone in tiles:
        out.append(f'<div class="tile {tone}"><div class="tlabel">{e(label)}</div><div class="tvalue">'
                   f'{e(str(value))}</div></div>')
    out.append("</div>")
    if nothing_changed(c):
        out.append('<p class="empty">Nothing changed: the same problems, tables, columns, keys and links.</p>')

    def block(title: str, items: list[str]) -> None:
        if items:
            out.append(f'<h3>{e(title)} <span class="count">{len(items)}</span></h3><ul class="facts">'
                       + "".join(f"<li>{x}</li>" for x in items) + "</ul>")

    p = c["problems"]
    block("New problems", [e(x["message"]) for x in p["new"]])
    block("Fixed", [e(x["message"]) for x in p["fixed"]])
    block("Grown (more rows than before)", [f"{e(x['issue'])}: {_n(x['before'])} \u2192 {_n(x['now'])} rows"
                                            for x in p["worse"]])
    block("Tables added", [f"<code>{e(t)}</code>" for t in c["tables_added"]])
    block("Tables removed", [f"<code>{e(t)}</code>" for t in c["tables_removed"]])
    block("Row counts", [f"<code>{e(r['table'])}</code>: {_n(r['before'])} \u2192 {_n(r['now'])} rows"
                         for r in c["row_counts"]])
    block("Columns", [f"<code>{e(x['table'])}.{e(x['column'])}</code>: {e(x['change'])}"
                      + (f" ({e(str(x['before']))} \u2192 {e(str(x['now']))})" if x["change"] == "type" else "")
                      for x in c["columns"]])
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
    """A page of its own: `relational-profiler compare OLD.json NEW.json`."""
    from . import __version__
    from .page import page as frame
    from .page import when
    from .result import TOOL_URL

    now = c["now"]
    d = {"source": {"name": now.get("source") or ""}, "tool": {"version": __version__, "url": TOOL_URL}}
    return frame(d, "what changed", section(c), meta=f"this run: {when(now)}")


def markdown(c: dict) -> str:
    k = counts(c)
    out = [f"## relational-profiler: what changed in {c['now'].get('source') or ''}", "",
           f"**{n_of(k['new_problems'], 'new problem')}, {k['fixed_problems']} fixed, {k['grown_problems']} grown; "
           f"{n_of(k['tables_added'], 'table')} added, {k['tables_removed']} removed; {n_of(k['columns_changed'], 'column change')}; "
           f"{n_of(k['links_added'], 'link')} added, {k['links_removed']} removed, {k['links_changed']} changed.**", ""]
    for label, items in (("New", c["problems"]["new"]), ("Fixed", c["problems"]["fixed"])):
        for x in items[:25]:
            out.append(f"- {label}: {x['message']}")
    for x in c["columns"][:25]:
        out.append(f"- Column `{x['table']}.{x['column']}`: {x['change']}")
    for x in c["links_removed"][:25]:
        out.append(f"- Link removed: `{x['link']}`")
    from .brand import BRAND, MARKDOWN_URL

    out += ["", f"<sub>[relational-profiler by {BRAND}]({MARKDOWN_URL})</sub>"]
    return "\n".join(out) + "\n"
