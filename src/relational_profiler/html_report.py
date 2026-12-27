"""The self-contained HTML report: one file, inline CSS and a few lines of JS, no external requests.

It shows summaries (plus at most 10 row keys per broken link and 5 rows per totals check), so its size grows with
the number of columns and links, not rows.
Every data value is HTML-escaped.
"""

from __future__ import annotations

import html

from .util import column_type, group_keys, n_of, not_run, orphans_clean, percent
from .duplicates import NOT_SEARCHED
from .health import NO_ROWS
from .exports import key_found, key_origin
from .keys import ACCEPTED_STATUSES
from .erd import linked_tables, mermaid, problem_tables, svg, table_anchors
from .brand import docs_url, finding_docs_url
from .page import ZOOM, ZOOM_JS, also, page, tips_html
from .parts import said_of
from .pii import LABELS

e = html.escape
MAX_CELL = 48
SEVERITY = {"problem": "Problem", "warning": "Check", "note": "Note"}  # how a finding is labelled
CROWDED_TABLES = 12  # more linked tables than this: offer "show only tables with problems"
MANY_FINDINGS = 8  # more findings than this: say which tables they are in, and offer to filter them
FIRST_TABLES = 12  # of the tables with findings; the others are a click away
FIRST_FINDINGS = {"warning": 10, "note": 3}  # of each kind, in a long list; the others are a click away. Problems are always all there
LINKS_SHOWN = 8  # of the declared links, and of those found only in the data; the broken ones come first
# what a finding is about, for the filter: a name for the group, and the kinds in it
TOPICS = {"Links": ("orphans", "self_pointing", "cycle", "possible_links", "no_declared_links", "link_table", "other_part"),
          "Keys": ("declared_key_broken", "repeated_key", "no_key"), "Totals": ("totals",), "Dates": ("dates", "dates_meaning"),
          "Rules": ("rule", "design"), "Duplicates": ("duplicates",), "Values": ("values", "lines"),
          "Personal data": ("pii", "pii_possible", "secret"), "Your checks": ("check", "check_warning")}
READING = "Reading"  # everything else: what was not read, read in part, or not checked
TOPIC_OF = {kind: topic for topic, kinds in TOPICS.items() for kind in kinds}


def _int(n) -> str:
    return "-" if n is None else f"{n:,}"


def _num(x) -> str:
    if x is None:
        return "-"
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        if float(x).is_integer():
            return f"{int(x):,}"
        return f"{x:,.2f}" if abs(x) >= 1 else f"{x:.4g}"
    return str(x)


def value_html(v, limit: int = MAX_CELL) -> str:
    """A data value for a table cell: escaped, cut, with spaces made visible."""
    if v is None:
        return '<span class="muted">null</span>'
    s = v if isinstance(v, str) else _num(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)
    title = ""
    if len(s) > limit:
        title = f' title="{e(s)}"'
        s = s[: limit - 1] + "\u2026"
    shown = e(s)
    if isinstance(v, str) and (v != v.strip() or v == ""):
        shown = shown.replace(" ", '<span class="sp">\u2423</span>') or '<span class="muted">(empty text)</span>'
    return f"<code{title}>{shown}</code>"


def _chip(status: str) -> str:
    labels = {"declared": "declared", "configured": "links file", "inferred": "found in the data", "possible": "possible",
              "rejected": "not a link"}
    return f'<span class="chip {status}">{labels.get(status, status)}</span>'


def _meter(x) -> str:
    w = max(0.0, min(1.0, float(x))) * 100
    return f'<span class="meter"><span style="width:{w:.1f}%"></span></span>'


def _spark(hist: dict | None) -> str:
    if not hist or not hist.get("bins"):
        return ""
    bins = hist["bins"]
    mx = max(b["count"] for b in bins) or 1
    w, h = 120, 26
    bw = w / len(bins)
    bars = []
    for i, b in enumerate(bins):
        bh = 0 if b["count"] == 0 else max(1.5, b["count"] / mx * (h - 2))
        label = f"{b['from']}" if hist.get("per_value") else f"{b['from']} to {b['to']}"
        bars.append(f'<rect x="{i * bw + 0.5:.1f}" y="{h - bh:.1f}" width="{max(bw - 1, 1):.1f}" height="{bh:.1f}">'
                    f'<title>{e(label)}: {b["count"]:,}</title></rect>')
    out = " and ".join(f"{hist[k]:,} {when}" for k, when in (("below", "before the year 1000"), ("above", "after 2199")) if hist.get(k))
    return (f'<svg class="spark" viewBox="0 0 {w} {h}" width="{w}" height="{h}">{"".join(bars)}</svg>'
            + (f'<div class="muted">without {out}</div>' if out else ""))


def _sql_box(box: str, sql: str | None) -> str:
    """SQL, with a button that copies it."""
    return "" if not sql else (f'<div class="sql"><button type="button" class="copy" data-target="{box}">Copy</button>'
                               f'<pre id="{box}">{e(sql)}</pre></div>')


# ------------------------------------------------------------------ sections

def tiles(d: dict) -> list[tuple]:
    """(label, value, small text, tone). One tile per check, each counting rows, so the row reads left to right."""
    s, links = d["summary"], d["summary"]["links"]
    conf = links.get("configured", 0)
    found = links["declared"] + conf + links["inferred"]
    nc = s.get("links_not_checked") or 0
    where = [f"in {n_of(s['links_with_orphans'], 'link')}"] if s["orphan_rows"] else []
    empty = s.get("links_without_rows") or 0
    all_empty = bool(empty) and empty == found
    if empty and not all_empty:
        where.append(f"{n_of(empty, 'link')} not checked: no rows")
    clean = {"none": "every link resolves"}.get(orphans_clean(d, False), "none in the rows that were read")
    if nc:  # never "every link resolves" while some links could not be checked
        where.append(f"{n_of(nc, 'link')} not checked")

    skipped = not_run(d)

    def check(name, label, rows, broken, total, noun, none, tone="warn"):
        if name in skipped:
            return label, "-", f"not checked: {skipped[name]}", ""
        if total is None:
            return label, "-", "switched off", ""
        if not total:
            return label, "-", none, ""
        return label, _int(rows), f"in {broken} of {n_of(total, noun)}", tone if rows else "ok"

    totals = d["totals"]
    dates = [r for r in d.get("date_checks") or [] if not r.get("likely_meaning_differs")]
    rules = [f for f in d["findings"] if f["kind"] == "rule"]

    def rows_in(name, label, kinds, one, many, off):
        """A tile that counts the rows of all findings of these kinds, and the tables they are in."""
        found = [f for f in d["findings"] if f["kind"] in kinds]
        if name in skipped and not found:
            return label, "-", f"not checked: {skipped[name]}", ""
        if off:
            return label, "-", "switched off", ""
        n = sum(f.get("rows") or 0 for f in found)
        return (label, _int(n), f"{one if n == 1 else many} in {n_of(len({f['table'] for f in found}), 'table')}" if found else "none found",
                "warn" if found else "ok")

    return [
        ("Tables", _int(s["tables"]), f"{n_of(s['columns'], 'column')}, {n_of(s['rows'], 'row')}", ""),
        ("Links", _int(found), ", ".join(
            [f"{links['declared']} declared"] + ([f"{conf} from the links file"] if conf else [])
            + [f"{links['inferred']} found"] + ([f"{links['possible']} possible"] if links["possible"] else [])), ""),
        ("Orphan rows", "-", "not checked: no rows", "") if all_empty else
        ("Orphan rows", _int(s["orphan_rows"]), "; ".join(where) or (clean if found else "no links"),
         "bad" if s["orphan_rows"] else "warn" if nc else "ok" if found else ""),
        check("totals", "Totals off", sum(r["mismatches"] for r in totals), s["totals_with_mismatches"], len(totals), "check",
              "no totals to compare"),
        check("dates", "Dates out of order", sum(r["violations"] for r in dates), sum(1 for r in dates if r["violations"]),
              len(dates), "check", "no dates to compare"),
        check("rules", "Rule exceptions", sum(f["rows"] for f in rules), len(rules),
              s.get("rules", 0) if d.get("rules") or d["settings"].get("auto_rules", True) else None, "rule",
              "no rules found"),
        rows_in("duplicates", "Duplicates", ("duplicates",), "extra row", "extra rows", d.get("duplicates") is None),
        rows_in("values", "Odd values", ("values", "repeated_key"), "row", "rows",
                not d["settings"].get("auto_values") and not d.get("value_checks")),
    ] + _own_tile(d, skipped)


def _own_tile(d: dict, skipped: dict) -> list[tuple]:
    """Only for people who wrote checks of their own: how many fail."""
    if "checks" in skipped:
        return [("Your checks", "-", f"not checked: {skipped['checks']}", "")]
    if not d.get("checks"):
        return []
    n = d["summary"]["checks"]
    parts = [f"{n['pass']} passed"] + [f"{n[k]} {word}" for k, word in (("warn", "to look at"), ("not_checked", "not checked"))
                                       if n[k]]
    return [("Your checks", f"{n['fail']} failed" if n["fail"] else "OK" if n["pass"] else "-", ", ".join(parts),
             "bad" if n["fail"] else "warn" if n["warn"] or n["not_checked"] else "ok")]


def _doc(slug: str) -> str:
    return f' <a class="docs" href="{e(docs_url(slug))}" rel="noopener">What is this?</a>'


def _overview(d: dict) -> str:
    boxes = tiles(d)
    out = [f'<section id="overview"><div class="tiles{" nine" if len(boxes) > 8 else ""}">']
    for label, value, sub, tone in boxes:
        out.append(f'<div class="tile {tone}"><div class="tlabel">{label}</div><div class="tvalue">{value}</div>'
                   f'<div class="tsub">{e(sub)}</div></div>')
    out.append("</div>")
    if d.get("baseline"):
        out.append(_baseline(d["baseline"]))
    out.append('<h2>What needs attention</h2>')
    listed = [f for f in d["findings"] if f["message"] not in (d.get("notices") or [])]  # those are at the very top of the page
    if not listed:
        out.append('<p class="empty">' + ("Nothing in what was checked." if d.get("notices") or orphans_clean(d, False) != "none" else
                   "Nothing: every link resolves and no checks raised a warning.") + '</p>')
    else:
        places, explained = _finding_places(d), set()
        if len(listed) > MANY_FINDINGS:
            out.append(_where_to_look(d, listed))
        rest, folds = _folded(listed)
        out.append('<ul class="findings" id="findings">')
        for i, f in enumerate(listed):
            sev = f["severity"]
            label = SEVERITY[sev]
            place = places.get((f["kind"], f.get("link") or f.get("check") or f.get("rule")))
            go = f' <a class="go" href="#{place[0]}">{place[1]} \u2192</a>' if place else ""
            doc = finding_docs_url(f["kind"])
            if doc and doc not in explained:  # once per kind of finding; the section titles have it too
                explained.add(doc)
                go += f' <a class="docs" href="{e(doc)}" rel="noopener">What is this?</a>'
            more = f' data-rest="{rest[i]}"' if i in rest else ""
            out.append(f'<li class="{sev}" data-topic="{TOPIC_OF.get(f["kind"], READING)}" data-table="{e(f.get("table") or "")}"{more}>'
                       f'<span class="sev">{label}</span><span class="said">{e(f["message"])}{go}</span></li>')
            if i in folds:
                out.append(f'<li class="fold" data-rest="{folds[i][0]}" hidden><span class="sev"></span><button type="button" class="topic">'
                           f'{folds[i][1]:,} more like these</button></li>')
        out.append("</ul>")
    out.append(tips_html(d))
    if d.get("declared_vs_found"):
        out.append(_declared_vs_found(d))
    out.append("</section>")
    return "\n".join(out)


def _folded(findings: list[dict]) -> tuple[dict[int, int], dict[int, tuple[int, int]]]:
    """In a long list: {place of a finding that is a click away: number of its kind}, {place after which the button stands: (number of the
    kind, how many)}."""
    kinds: dict[tuple, list[int]] = {}
    for i, f in enumerate(findings):
        kinds.setdefault((f["severity"], f["kind"]), []).append(i)
    rest, folds = {}, {}
    for n, ((severity, _), places) in enumerate(kinds.items()):
        first = FIRST_FINDINGS.get(severity, len(places))
        if len(findings) > MANY_FINDINGS and len(places) > first + 2:
            rest.update({i: n for i in places[first:]})
            folds[places[-1]] = n, len(places) - first
    return rest, folds


def _where_to_look(d: dict, findings: list[dict]) -> str:
    """How many findings each table has of each kind, and a filter for the list below."""
    topics, tables = {}, {}
    for f in findings:
        topic = TOPIC_OF.get(f["kind"], READING)
        topics[topic] = topics.get(topic, 0) + 1
        if f.get("table"):
            tables.setdefault(f["table"], {}).setdefault(topic, []).append(f["severity"])
    order = [x for x in (*TOPICS, READING) if x in topics]
    levels = list(SEVERITY)
    sizes, anchors = {t["name"]: t["rows"] for t in d["tables"]}, table_anchors(d)

    def weight(table: str) -> tuple:
        said = [s for found in tables[table].values() for s in found]
        return tuple(-said.count(x) for x in levels)

    out = []
    if len(tables) > 1:
        heads = [x for x in order if any(x in found for found in tables.values())]
        rows = []
        for name in sorted(tables, key=weight):
            cells = []
            for x in heads:
                found = tables[name].get(x)
                worst = min(found, key=levels.index) if found else ""
                cells.append('<td class="num">' + (f'<button type="button" class="{worst}" data-topic="{x}" data-table="{e(name)}" title="Show '
                             f'{"it" if len(found) == 1 else "them"}">{len(found)}</button>' if found else "") + "</td>")
            place = f'<a href="#{anchors[name]}">{e(name)}</a>' if name in anchors else e(name)
            rows.append(f'<tr><td>{place}</td><td class="num muted">{_int(sizes.get(name))}</td>{"".join(cells)}</tr>')
        out.append('<div class="scroll"><table class="grid small where"><thead><tr><th>Findings in</th><th class="num">Rows</th>'
                   + "".join(f'<th class="num">{x}</th>' for x in heads) + f'</tr></thead><tbody>{"".join(rows[:FIRST_TABLES])}</tbody>'
                   + (f'<tbody id="moretables" hidden>{"".join(rows[FIRST_TABLES:])}</tbody>' if len(rows) > FIRST_TABLES else "") + "</table></div>")
        if len(rows) > FIRST_TABLES:
            out.append(f'<button type="button" class="topic" id="alltables">All {len(rows)} tables with findings</button>')
    buttons = "".join(f'<button type="button" class="topic" data-topic="{x}">{x} <span>{topics[x]}</span></button>' for x in order)
    choice = "".join(f'<option value="{e(x)}">{e(x)}</option>' for x in sorted(tables, key=str.lower))
    out.append(f'<div class="filter find"><button type="button" class="topic on" data-topic="">All <span>{len(findings)}</span></button>{buttons}'
               f'<select id="findtable" aria-label="Table"><option value="">all tables</option>{choice}</select>'
               '<input type="search" id="findtext" placeholder="Column or word" aria-label="Filter the findings by a word"></div>'
               '<p class="empty" id="findnone" hidden>No finding fits this filter.</p>')
    return "".join(out)


def _declared_vs_found(d: dict) -> str:
    v = d["declared_vs_found"]
    ids = link_anchors(d)

    def item(link_id: str, extra: str = "") -> str:
        a = ids.get(link_id)
        name = f'<a href="#{a}">{e(link_id)}</a>' if a else e(link_id)
        return f"<li>{name}{extra}</li>"

    no_rows = {l["id"] for l in d["links"]
               if l["health"] and l["health"]["orphans"].get("not_checked_reason") == NO_ROWS}
    broken = {x["link"]: x["orphan_rows"] for x in v["declared_broken"]}
    cols = []

    def listed(items: list[str], word: str) -> str:
        """The first ones, and the others a click away."""
        more = "".join(items[LINKS_SHOWN:])
        return f'<ul class="facts">{"".join(items[:LINKS_SHOWN])}</ul>' + (
            f'<details><summary class="small muted">and {len(items) - LINKS_SHOWN} more {word}</summary><ul class="facts">{more}</ul></details>' if more else "")

    if v["declared"]:
        first = sorted(v["declared"], key=lambda x: (x not in broken, x not in no_rows and x not in v["declared_not_checked"]))
        body = listed([item(x, f' <span class="bad-text">{n_of(broken[x], "orphan row")}</span>' if x in broken else
                            ' <span class="muted">(not checked: no rows)</span>' if x in no_rows else
                            ' <span class="muted">(not counted: parent sampled)</span>'
                            if x in v["declared_not_checked"] else ' <span class="ok-text">ok</span>')
                       for x in first], "links")
        cols.append(f'<div><h4>Declared in the database <span class="count">{len(v["declared"])}</span></h4>'
                    f'<p class="small muted">{len(broken)} broken by the data</p>{body}</div>')
    else:
        cols.append('<div><h4>Declared in the database <span class="count">0</span></h4><p class="small muted">'
                    'The database declares no foreign keys: every link below was found from the data alone.</p></div>')
    found = v["found_only_in_data"]
    body = listed([item(x["link"], f' <span class="muted">score {x["score"]:.2f}</span>'
                        + (f' <span class="bad-text">{n_of(x["orphan_rows"], "orphan row")}</span>'
                           if x["orphan_rows"] else ""))
                   for x in sorted(found, key=lambda x: not x["orphan_rows"])] or ['<li class="muted">none</li>'], "links")
    cols.append(f'<div><h4>Found only in the data <span class="count">{len(found)}</span></h4>'
                f'<p class="small muted">links the database does not declare</p>{body}</div>')
    if v["configured"]:
        body = "".join(item(x) for x in v["configured"])
        cols.append(f'<div><h4>From the links file <span class="count">{len(v["configured"])}</span></h4>'
                    f'<ul class="facts">{body}</ul></div>')
    return ('<div class="card dvf"><div class="total-head"><strong>Declared vs found in the data</strong></div>'
            f'<div class="dvf-cols">{"".join(cols)}</div></div>')


def _baseline(b: dict) -> str:
    when = (b["baseline"].get("generated_at") or "?").replace("T", " ").replace("+00:00", " UTC")
    tone = "bad" if b["new"] else "ok"
    out = [f'<div class="card baseline {tone}"><div class="total-head"><strong>Compared with the baseline</strong>'
           f'<span class="muted">run of {e(when)} \u00b7 checks: {e(", ".join(b["checked"]))}</span></div>',
           f'<p class="total-sum"><span class="{"bad-text" if b["new"] else "ok-text"}">{len(b["new"])} new</span>'
           f' \u00b7 {len(b["fixed"])} fixed \u00b7 {len(b["unchanged"])} unchanged</p>']
    for label, items in (("New", b["new"]), ("Fixed", b["fixed"])):
        if items:
            out.append(f'<p class="small"><strong>{label}</strong></p><ul class="facts">'
                       + "".join(f"<li>{e(x['message'])}</li>" for x in items) + "</ul>")
    if b["worse"]:
        out.append('<p class="small"><strong>Unchanged, but more rows</strong></p><ul class="facts">'
                   + "".join(f"<li>{e(x['issue'])}: {_int(x['before'])} \u2192 {n_of(x['now'], 'row')}</li>"
                             for x in b["worse"]) + "</ul>")
    out.append("</div>")
    return "\n".join(out)


def _finding_places(d: dict) -> dict[tuple, tuple]:
    """(finding kind, link / check / rule id) -> (the HTML id of the card that explains it, what is there)."""
    from .rules import DESIGN_KINDS

    out = {}

    def add(kind, items, prefix):
        for i, x in enumerate(items):
            out[(kind, x["id"])] = (f"{prefix}-{i}", "rows and SQL" if x.get("sql") else "details")

    for l in d["links"]:
        a = link_anchors(d)[l["id"]] if l["health"] else None
        if a:
            out[("orphans", l["id"])] = (a, "rows and SQL")
            out[("not_checked", l["id"])] = (a, "details")
    add("totals", d["totals"], "total")
    add("dates", d.get("date_checks") or [], "date")
    add("dates_meaning", d.get("date_checks") or [], "date")
    rules = d.get("rules") or []
    add("rule", _broken_rules(rules), "rule")
    add("design", [r for r in rules if r["kind"] in DESIGN_KINDS], "hint")
    add("duplicates", d.get("duplicates") or [], "dup")
    for kind in ("values", "repeated_key"):
        add(kind, d.get("value_checks") or [], "value")
    for kind in ("check", "check_warning", "not_checked"):
        add(kind, d.get("checks") or [], "check")
    return out


def about_columns(d: dict) -> dict[tuple[str, str], list[tuple[str, str]]]:
    """(table, column) -> [(the HTML id of the card, what was found)], for the page with the charts."""
    out: dict[tuple, list] = {}

    def add(table, columns, anchor, text):
        for c in columns:
            out.setdefault((table, c), []).append((anchor, text))

    anchors = link_anchors(d)
    for l in d["links"]:
        n = ((l["health"] or {}).get("orphans") or {}).get("rows")
        if n and l["status"] in ACCEPTED_STATUSES:
            child = l["child"]
            add(child["table"], child.get("columns") or [child["column"]], anchors[l["id"]],
                f"{n_of(n, 'row')} {'points' if n == 1 else 'point'} to no row of {l['parent']['table']}")
    for i, r in enumerate(d["totals"]):
        if r["mismatches"]:
            add(r["parent"]["table"], [r["parent"]["column"]], f"total-{i}", f"not {r['id'].split(' = ', 1)[1]} in {n_of(r['mismatches'], 'row')}")
    for i, r in enumerate(d.get("date_checks") or []):
        if r["violations"]:
            add(r["later"]["table"], [r["later"]["column"]], f"date-{i}", r["summary"])
    for i, r in enumerate(_broken_rules(d.get("rules") or [])):
        if r["confidence"] == "high":
            says = f"not {r['id'].split(' is ', 1)[1]} in {n_of(r['exceptions'], 'row')}" if r["kind"] == "kept_date" else r["summary"]
            add(r["table"], r["columns"][:1], f"rule-{i}", says)
    for i, r in enumerate(d.get("value_checks") or []):
        if r["confidence"] == "high" and len(r["columns"]) == 1:
            add(r["table"], r["columns"], f"value-{i}", r["summary"])
    return out


def _broken_rules(rules: list[dict]) -> list[dict]:
    from .rules import DESIGN_KINDS

    return [r for r in rules if r["kind"] not in DESIGN_KINDS and r["exceptions"]]


def link_anchors(d: dict) -> dict[str, str]:
    """An HTML id per link: `link-3`."""
    return {l["id"]: f"link-{i}" for i, l in enumerate(d["links"])}


def _diagram(d: dict) -> str:
    drawing = svg(d)
    mm = mermaid(d)
    out = ['<section id="diagram"><h2>Diagram</h2>']
    if drawing:
        out.append('<p class="legend"><span class="lg solid"></span> declared in the database or the links file '
                   '<span class="lg dashed"></span> found in the data <span class="lg red"></span> has orphan rows '
                   '<span class="lg-text">Crow\'s foot = many rows on that side. Click a table to jump to it.</span></p>')
        linked = linked_tables(d)
        bad = problem_tables(d) & linked
        crowded = len(linked) > CROWDED_TABLES and bad and len(bad) < len(linked)
        tools = ['<div class="erd-tools">']
        if crowded:
            tools.append(f'<label class="toggle"><input type="checkbox" id="erd-only"> Show only tables with '
                         f'problems ({len(bad)} of {n_of(len(linked), "table")})</label>')
        tools.append(ZOOM + "</div>")
        out.append("".join(tools))
        if crowded:
            out.append(f'<div class="erd-wrap" id="erd-all">{drawing}</div>')
            out.append(f'<div class="erd-wrap" id="erd-bad" hidden>{svg(d, only=bad, prefix="p")}</div>')
        else:
            out.append(f'<div class="erd-wrap">{drawing}</div>')
    else:
        out.append('<p class="empty">No links between tables were found, so there is nothing to draw.</p>')
    unlinked = d["graph"]["unlinked_tables"]
    if unlinked and drawing:
        anchors = table_anchors(d)
        items = ", ".join(f'<a href="#{anchors[n]}">{e(n)}</a>' for n in unlinked)
        out.append(f'<p class="muted">Not linked to any other table: {items}</p>')
    out.append('<details class="mermaid-src"><summary>Mermaid source (paste into GitHub Markdown or mermaid.live)'
               '</summary><button type="button" class="copy" data-target="mmd">Copy</button>'
               f'<pre id="mmd">{e(mm)}</pre></details>')
    out.append("</section>")
    return "\n".join(out)


def _col_link(anchors: dict, table: str, column: str) -> str:
    return f'<a href="#{anchors[table]}">{e(table)}</a>.{e(column)}'


def _link_row(l: dict, anchors: dict, ids: dict, files: dict | None = None) -> str:
    h = l["health"]
    child = _col_link(anchors, l["child"]["table"], l["child"]["column"])
    parent = _col_link(anchors, l["parent"]["table"], l["parent"]["column"])
    score = "-" if l["score"] is None else f'{l["score"]:.2f}'
    if l["status"] == "configured" and l["score"] is not None:
        score = f'<span class="muted" title="the score from the data alone; the links file accepts the link">{score}</span>'
    if h:
        o = h["orphans"]
        card = {"1:1": "one", "1:N": "many"}.get(h["cardinality"], "-")
        if h["self_reference"]:
            card += ", same table"
        cov = percent(h["join_coverage"]["share"])
        if o.get("not_checked_reason") == NO_ROWS:
            orph = '<span class="muted">not checked: no rows</span>'
        elif o.get("checked") is False:
            orph = '<span class="warn-text">not checked</span>'
        elif o["rows"]:
            orph = f'<span class="bad-text">{_int(o["rows"])}</span> <span class="muted">({percent(o["share"])})</span>'
        else:
            orph = '<span class="ok-text">0</span>'
    else:
        card = cov = orph = '<span class="muted">-</span>'
    lid = ids[l["id"]]
    if l["status"] == "rejected":
        fits = l.get("fits_into") or []
        fit_txt = ", ".join(f'{_col_link(anchors, x["table"], x["column"])} <span class="muted">'
                            f'({"all values" if x["share"] >= 1 else percent(x["share"]) + " of values"}, '
                            f'{n_of(x["parent_keys"] or 0, "key")})</span>'
                            for x in fits) or '<span class="muted">-</span>'
        summary = (f'<summary><span class="lc">{child}</span><span>{fit_txt}</span>'
                   f'<span class="why">{e(l.get("reason") or "names do not support a link")}</span></summary>')
    else:
        summary = (f'<summary><span class="lc">{child} <span class="arrow">\u2192</span> {parent}</span>'
                   f'<span>{_chip(l["status"])}</span><span class="num">{score}</span>'
                   f'<span>{card}</span><span class="num">{cov}</span><span class="num">{orph}</span></summary>')
    out = [f'<details class="link {l["status"]}" id="{lid}">{summary}', '<div class="link-body">']
    if l["status"] == "rejected":
        out.append(f'<p class="small muted">Scored against {parent}: {score}.</p>')
    if l["note"]:
        out.append(f'<p class="note">{e(l["note"])}</p>')
    if l["score_parts"]:
        p = l["score_parts"]
        out.append('<div class="parts">')
        for key, label, weight in (("overlap", "Values found", "50%"), ("name", "Names alike", "30%"),
                                   ("type", "Same type", "10%"), ("distinct_ratio", "Number of values", "10%")):
            out.append(f'<div><span class="plabel">{label} <span class="muted">x {weight}</span></span>'
                       f'{_meter(p[key])}<span class="num">{p[key]:.2f}</span></div>')
        out.append("</div>")
    if l["evidence"]:
        out.append('<ul class="evidence">' + "".join(f"<li>{e(x)}</li>" for x in l["evidence"]) + "</ul>")
    if h:
        o = h["orphans"]
        facts = [f"{n_of(h['child_rows'], 'child row')}, {_int(h['child_nulls'])} with no value"
                 + (" (the link is optional)" if h["optional"] else "")]
        cpp = h["children_per_parent"]
        if cpp:
            facts.append(f"children per parent: min {cpp['min']:,}, average {cpp['avg']:,.2f}, max {cpp['max']:,}")
        jc = h["join_coverage"]
        if jc["parents_with_children"] is None:
            facts.append(f"parent rows with children: not known ({e(l['parent']['table'])} and "
                         f"{e(l['child']['table'])} were both read as samples)")
        else:
            of = f"{_int(jc['parents_with_children'])} of {n_of(jc['parent_keys'] or 0, 'parent row')}" if jc["share"] is not None \
                else n_of(jc["parents_with_children"], "parent row")
            facts.append(f"{of} {'has' if jc['parents_with_children'] == 1 else 'have'} children" + (f" ({percent(jc['share'])})" if jc["share"] is not None else ""))
        if o.get("checked_on_server"):
            facts.append(f"{e(l['parent']['table'])} was read as a sample: the child's values were looked up in "
                         f"{e(l['parent']['table'])}.{e(l['parent']['column'])} on the server, through its index")
        if o.get("checked_in_full_file"):
            facts.append(f"{e(l['parent']['table'])} was read as a sample: the child's values were looked up in "
                         f"every row of its file")
        if o.get("not_checked_reason") == NO_ROWS:
            facts = ["orphans not checked: no rows"]
        elif o.get("checked") is False:
            facts.append(f'<span class="warn-text">orphans not counted: {e(o.get("not_checked_reason") or "")}</span>')
        if o.get("estimated_rows") is not None and o["rows"]:
            facts.append(f"about {n_of(o['estimated_rows'], 'orphan row')} in the whole of "
                         f"{e(l['child']['table'])} (estimated from the sample)")
        if h["self_pointing_rows"]:
            facts.append(f"{n_of(h['self_pointing_rows'], 'row')} pointing at itself")
        if o["rows"]:
            facts.append(f"{n_of(o['rows'], 'orphan row')} with {n_of(o['distinct_values'], 'different value')}")
            if o["fixed_by_trim_and_case"]:
                facts.append(f"{n_of(o['fixed_by_trim_and_case'], 'orphan row')} would match after trimming spaces "
                             f"and ignoring case")
            if o["fixed_by_leading_zeros"] > o["fixed_by_trim_and_case"]:
                facts.append(f"{n_of(o['fixed_by_leading_zeros'], 'orphan row')} would match if leading zeros were "
                             f"ignored")
        if x := o.get("in_other_parts"):
            facts.append(f"{n_of(x['rows'], 'row')} with a value that is not in {e(l['parent']['table'])}, but in {e(said_of(x['tables'], 5))}: "
                         f"{'other parts or versions' if len(x['tables']) > 1 else 'another part or version'} of the same table")
        out.append('<ul class="facts">' + "".join(f"<li>{x}</li>" for x in facts) + "</ul>")
        if o["samples"]:
            out.append('<p class="samples">Orphan values: ' + ", ".join(
                f'{value_html(s["value"])} <span class="muted">x{s["count"]:,}</span>' for s in o["samples"]) + "</p>")
        if o["rows"]:
            out.append(_fix_block(l, o, lid, files))
    out.append("</div></details>")
    return "\n".join(out)


def _fix_block(l: dict, o: dict, lid: str, files: dict | None = None) -> str:
    """How to fix it: the bad rows by their own key, and SQL that lists all of them."""
    out = ['<div class="fix"><h4>The rows to fix</h4>']
    rows = o.get("rows_by_key") or []
    ct, cc = l["child"]["table"], l["child"]["column"]
    if rows:
        shown = f"first {len(rows)} of {_int(o['rows'])}" if o["rows"] > len(rows) else f"all {_int(o['rows'])}"
        out.append(f'<p class="small muted">{shown}, by {e(ct)}.{e(o["child_key"])}</p>')
        out.append(f'<div class="scroll"><table class="grid small keys"><thead><tr><th>{e(ct)}.{e(o["child_key"])}</th>'
                   f'<th>{e(cc)}</th></tr></thead><tbody>'
                   + "".join(f"<tr><td>{value_html(r['key'])}</td><td>{value_html(r['value'])}</td></tr>" for r in rows)
                   + "</tbody></table></div>")
    elif o.get("child_key") is None:
        out.append(f'<p class="small muted">{e(ct)} has no single-column key, so the rows are not listed by key; '
                   f'the query below lists them.</p>')
    if o.get("sql"):
        hint = ""
        if files and files.get(ct):
            hint = (f" For the files themselves, in DuckDB write the file name in quotes in place of a table name: "
                    f"<code>FROM '{e(files[ct])}' AS c</code>.")
        out.append(f'<p class="small muted">Every such row, in plain SQL that runs in SQLite, DuckDB and PostgreSQL.'
                   f'{hint} <code>--rows-out FOLDER</code> writes the rows of every finding to CSV files.</p>')
        out.append(_sql_box(f"{lid}-sql", o["sql"]))
    out.append("</div>")
    return "\n".join(out)


def _links(d: dict) -> str:
    anchors = table_anchors(d)
    ids = link_anchors(d)
    files = {t["name"]: t["source"] for t in d["tables"] if t["format"] in ("csv", "parquet") and not t["source"].endswith(")")}  # not "orders/ (12 csv files)"
    acc = [l for l in d["links"] if l["status"] in ACCEPTED_STATUSES]
    poss = [l for l in d["links"] if l["status"] == "possible"]
    rej = [l for l in d["links"] if l["status"] == "rejected"]
    head = ('<div class="link-head"><span>Child column \u2192 parent key</span><span>Status</span>'
            '<span class="num">Score</span><span>Rows per parent</span><span class="num">Parents used</span>'
            '<span class="num">Orphan rows</span></div>')
    out = ['<section id="links"><h2>Links' + _doc("orphans") + '</h2>',
           f'<p class="lead">A link means that a column (the child) points to a row of another table (the parent): '
           f'orders.customer_id to customers.customer_id. A value that is not there is an orphan. Links that nothing declares '
           f'are found in the data and get a score from 0 to 1. It counts how many of the values are in the other table (50%), '
           f'how alike the names are (30%), whether the types are the same (10%) and whether the parent has enough different '
           f'values (10%). From {d["settings"]["min_score"]:.2f} up a link is taken as found. Open a row to see why, and the '
           f'rows to fix.</p>']
    if acc:
        out.append(head)
        out += [_link_row(l, anchors, ids, files) for l in acc]
    else:
        out.append('<p class="empty">No links were declared or found.</p>')
    if poss:
        out.append(f'<h3>Possible links <span class="count">{len(poss)}</span></h3>'
                   '<p class="lead">The score is too low, or another table fits the same column better. Not in the '
                   'diagram and not checked for orphans. If one is right, accept it in the links file.</p>')
        out.append(head)
        out += [_link_row(l, anchors, ids, files) for l in poss]
    if rej:
        out.append(f'<details class="rejected-block"><summary><h3>Not taken as links <span class="count">'
                   f'{len(rej)}</span></h3> <span class="muted small">the values are in another table too, but nothing else '
                   f'says that they belong together, or the links file rejects them</span></summary>'
                   f'<p class="lead">Small numbers match by chance: every quantity from 1 to 4 is also a warehouse number. '
                   f'So matching values alone are not enough. Each row lists the tables whose key the values fit, the best '
                   f'fit first. A real link whose name gives no hint can land here too: if the first one listed is right, '
                   f'accept it in the links file.</p>')
        out.append('<div class="link-head rej"><span>Column</span><span>Values fit inside (best first)</span>'
                   '<span>Why it is not taken as a link</span></div>')
        out += [_link_row(l, anchors, ids, files) for l in rej]
        out.append("</details>")
    out.append("</section>")
    return "\n".join(out)


def _dates(d: dict) -> str:
    checks = d.get("date_checks") or []
    out = ['<section id="dates"><h2>Date order checks' + _doc("dates") + '</h2>',
           "<p class=\"lead\">A child's date should not come before its parent's (an order before its customer signed "
           "up, a payment before its order), and some dates in one row come in order (ordered, shipped, delivered). "
           "Found by column names and types, or named in the links file. Advice, not an error: a migration or a "
           "back-dated import can explain them.</p>"]
    if not checks:
        out.append('<p class="empty">No date pairs were found to compare. Name them in the links file under '
                   '<code>dates:</code>, e.g. <code>orders.order_date &gt;= customers.signup_date</code>.</p>')
    cards, fine = _problems_first(checks, "violations")
    other = [(i, r) for i, r in cards if r.get("likely_meaning_differs")]  # after the others, and closed
    for i, r in [x for x in cards if x not in other] + other:
        if other and i == other[0][0]:
            out.append('<details class="card maybe"><summary><strong>One of the two dates probably means something else</strong> '
                       f'<span class="count">{len(other)}</span></summary>')
        bad = bool(r["violations"])
        out.append(f'<div class="card total{" warn" if bad else ""}" id="date-{i}">')
        out.append(f'<div class="total-head"><code>{e(r["id"])}</code><span class="muted">'
                   f'{"found by name" if r["origin"] == "auto" else "from the links file"}</span></div>')
        out.append(f'<p class="total-sum"><strong>{e(r["summary"])}</strong></p>')
        facts = [("along " + e(r["link"])) if r["link"] else "inside one table",
                 f"compared as {e(r['compared_as'])}s"]
        if r["tolerance_days"]:
            facts.append(f"tolerance: {_num(r['tolerance_days'])} day{'' if r['tolerance_days'] == 1 else 's'}")
        out.append('<ul class="facts muted">' + "".join(f"<li>{x}</li>" for x in facts) + "</ul>")
        if r["worst"]:
            key = e(r["child_key"] or "row")
            out.append('<h4 class="sub">The rows that are most out of order</h4>')
            out.append(f'<div class="scroll"><table class="grid small"><thead><tr><th>{e(r["later"]["table"])}.{key}</th>'
                       f'<th>{e(r["later"]["column"])}</th><th>{e(r["earlier"]["table"])}.{e(r["earlier"]["column"])}'
                       f'</th><th class="num">Days early</th></tr></thead><tbody>')
            for w in r["worst"]:
                days = -w["days"] if w["days"] is not None else None
                out.append(f'<tr><td>{value_html(w["key"])}</td><td>{value_html(w["later"])}</td><td>{value_html(w["earlier"])}</td>'
                           f'<td class="num">{_num(days)}</td></tr>')
            out.append("</tbody></table></div>")
        out.append(_sql_box(f"date-sql-{i}", r["sql"]))
        out.append("</div>")
    out.append("</details>" * bool(other))
    out.append(_fine_ones(fine, "date", "In order in every row"))
    out.append("</section>")
    return "\n".join(out)


FEW = 3  # so many checks without a problem get a card of their own; more become one closed list


def _problems_first(checks: list[dict], what: str) -> tuple[list, list]:
    """(number, check) for the cards, those with a problem first, and for the closed list of the others."""
    bad = [(i, r) for i, r in enumerate(checks) if r[what]]
    fine = [(i, r) for i, r in enumerate(checks) if not r[what]]
    return (bad + fine, []) if len(fine) <= FEW else (bad, fine)


def _fine_ones(fine: list, name: str, title: str) -> str:
    if not fine:
        return ""
    return (f'<details class="card maybe"><summary><strong>{title}</strong> <span class="count">{len(fine)}</span></summary>'
            '<div class="scroll"><table class="grid small"><thead><tr><th>Check</th><th>Result</th><th>Along</th></tr></thead><tbody>'
            + "".join(f'<tr id="{name}-{i}"><td><code>{e(r["id"])}</code></td><td>{e(r["summary"])}</td>'
                      f'<td class="muted">{e(r["link"] or "inside one table")}</td></tr>' for i, r in fine) + "</tbody></table></div></details>")


RULE_KIND_LABELS = {"column_rule": "one column decides another", "conditional": "filled depending on a status",
                    "derived": "computed from other columns", "date_order": "date order",
                    "overlap": "overlapping periods", "row_limit": "limit inside a row",
                    "rare_value": "rare spelling", "state_rows": "a status and the rows that go with it",
                    "no_rows": "no rows in another table", "two_rows": "more than one row in another table",
                    "kept_date": "a date kept from another table", "loop": "rows in a circle",
                    "copied_column": "copied from the parent row", "code_list": "list of codes"}


def _examples_table(rows: list[dict], names: dict | None = None) -> str:
    """names: what stands at the head of a column, where the name in the JSON says less."""
    if not rows:
        return ""
    heads = [h for h in rows[0] if h != "key" or any(r.get(h) is not None for r in rows)]  # a table without a key
    out = ['<div class="scroll"><table class="grid small"><thead><tr>' + "".join(f"<th>{e((names or {}).get(h, h).replace('_', ' '))}</th>" for h in heads)
           + "</tr></thead><tbody>"]
    for r in rows:
        out.append("<tr>" + "".join(f"<td>{value_html(r.get(h))}</td>" for h in heads) + "</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def _rules(d: dict) -> str:
    from .rules import DESIGN_KINDS

    rules = d.get("rules")
    if rules is None:  # --no-rules, or a quick look
        return ""
    broken = _broken_rules(rules)
    holding = [r for r in rules if r["kind"] not in DESIGN_KINDS and not r["exceptions"]]
    hints = [r for r in rules if r["kind"] in DESIGN_KINDS]
    out = ['<section id="rules"><h2>Rules in the data' + _doc("rules") + '</h2>',
           '<p class="lead">Rules the rows (almost) always follow, found in the data: one column deciding another '
           '(a postal code and its city), a column filled depending on a status, a column computed from others, dates '
           'in order, one period at a time (contracts, prices), limits inside a row (a discount above the price), '
           'rare misspellings, and what one table says about another (a paid order has a payment). '
           'Confidence <strong>high</strong> means the column names back up what the '
           'values show; only those count for <code>--fail-on rules</code>. Advice, not an error: list a rule that is '
           'fine as it is under <code>rules: ignore:</code> in the links file.</p>']
    if not rules:
        out.append('<p class="empty">No rules were found. Tables need at least 30 rows to be searched.</p>')
    for i, r in enumerate(broken):
        warn = r["confidence"] == "high"
        out.append(f'<div class="card total{" warn" if warn else ""}" id="rule-{i}">')
        out.append(f'<div class="total-head"><code>{e(r["id"])}</code><span class="muted">'
                   f'{e(RULE_KIND_LABELS[r["kind"]])} \u00b7 confidence {e(r["confidence"])}</span></div>')
        out.append(f'<p class="total-sum"><strong>{e(r["summary"])}</strong></p>')
        out.append(f'<p class="small">Rule: {e(r["rule"])}</p>')
        out.append('<ul class="facts muted">' + "".join(f"<li>{e(x)}</li>" for x in r["evidence"]) + "</ul>")
        if r["examples"]:
            a, b = r["columns"][:2] if r["kind"] == "column_rule" else ("", "")
            out.append('<h4 class="sub">Examples</h4>' + _examples_table(r["examples"], {"value": a, "usual": f"usual {b}", "other": f"other {b}"} if a else None))
        out.append(_sql_box(f"rule-sql-{i}", r["sql"]) + "</div>")
    if holding:
        out.append('<h3>Rules that hold in every row</h3><div class="scroll"><table class="grid small"><thead><tr><th>Rule</th><th>Kind</th>'
                   '<th>Confidence</th><th class="num">Rows checked</th></tr></thead><tbody>')
        for r in holding:
            out.append(f'<tr><td>{e(r["rule"])} <span class="muted">({e(r["table"])})</span></td>'
                       f'<td>{e(RULE_KIND_LABELS[r["kind"]])}</td><td>{e(r["confidence"])}</td>'
                       f'<td class="num">{_int(r["rows_checked"])}</td></tr>')
        out.append("</tbody></table></div>")
    if hints:
        out.append('<h3>About the design <span class="muted small">(hints, not problems)</span></h3><ul class="explain">')
        for j, r in enumerate(hints):
            item = f"<strong>{e(r['rule'])}</strong>: {e(r['summary'])}. {e('; '.join(r['evidence']))}."
            if r["examples"]:
                item += _examples_table(r["examples"])
            out.append(f'<li id="hint-{j}">{item}{_sql_box(f"hint-sql-{j}", r["sql"])}</li>')
        out.append("</ul>")
    out.append("</section>")
    return "\n".join(out)


def _groups_with_values(r: dict) -> str:
    """Each group of rows that look like the same person or company, with the values that were compared."""
    cols = list(next(g["values"][0] for g in r["groups"] if g["values"]))
    heads = ([r["key"]] if r["key"] and r["key"] not in cols else []) + cols
    out = ['<div class="scroll"><table class="grid small same"><thead><tr>' + "".join(f"<th>{e(h)}</th>" for h in heads)
           + "</tr></thead>"]
    for g in r["groups"]:
        out.append(f'<tbody><tr class="how"><td colspan="{len(heads)}">{e("; ".join(g["matched"]))} '
                   f'<span class="muted">(confidence {e(g["confidence"])})</span></td></tr>')
        for i, row in enumerate(g["values"]):
            key = [g["keys"][i]] if len(heads) > len(cols) else []
            out.append("<tr>" + "".join(f"<td>{value_html(v)}</td>" for v in key + [row[c] for c in cols]) + "</tr>")
        if g["rows"] > len(g["values"]):
            out.append(f'<tr><td colspan="{len(heads)}" class="muted">and {n_of(g["rows"] - len(g["values"]), "more row")}</td></tr>')
        out.append("</tbody>")
    return "".join(out) + "</table></div>"


def _duplicates(d: dict) -> str:
    dups = d.get("duplicates")
    if dups is None:  # --no-duplicates, or a quick look
        return ""
    out = ['<section id="duplicates"><h2>Possible duplicates' + _doc("duplicates") + '</h2>',
           '<p class="lead">The same person or company entered more than once: names nearly the same, confirmed by '
           'the same e-mail address, phone number, national ID or date of birth (high confidence) or only by the '
           'address (medium, listed here but not under "What needs attention"). A matching name alone never counts. '
           '<code>--fail-on duplicates</code> fails a run on the high-confidence ones.</p>']
    left_out = [(t["name"], w) for t in d["tables"] for w in t["warnings"] if w.startswith(NOT_SEARCHED)]
    out += [f'<p class="small muted"><code>{e(name)}</code>: {e(w[0].lower() + w[1:])}</p>' for name, w in left_out]
    if not dups:
        out.append('<p class="empty">No duplicates found. Tables are searched when they hold a name and an e-mail, '
                   'phone, national ID, date of birth or address.</p>')
    for i, r in enumerate(dups):
        warn = r["confidence"] == "high"
        out.append(f'<div class="card total{" warn" if warn else ""}" id="dup-{i}">')
        out.append(f'<div class="total-head"><code>{e(r["table"])}</code><span class="muted">confidence '
                   f'{e(r["confidence"])}</span></div>')
        out.append(f'<p class="total-sum"><strong>{e(r["summary"])}</strong></p>')
        out.append('<ul class="facts muted">' + "".join(f"<li>{e(x)}</li>" for x in r["evidence"]) + "</ul>")
        if any(g["values"] for g in r["groups"]):
            out.append(_groups_with_values(r))
        elif r["groups"]:
            key = e(r["key"] or "rows")
            out.append(f'<div class="scroll"><table class="grid small"><thead><tr><th>{e(r["table"])}.{key}</th><th>How they match</th>'
                       f'<th>Confidence</th></tr></thead><tbody>')
            for g in r["groups"]:
                keys = group_keys(g, 30) if g["keys"] else n_of(g["rows"], "row")
                out.append(f'<tr><td>{e(keys)}</td><td>{e("; ".join(g["matched"]))}</td>'
                           f'<td>{e(g["confidence"])}</td></tr>')
            out.append("</tbody></table></div>")
        if r["group_count"] > len(r["groups"]):
            out.append(f'<p class="small muted">and {n_of(r["group_count"] - len(r["groups"]), "more group")}</p>')
        out.append(_sql_box(f"dup-sql-{i}", r["sql"]) + "</div>")
    out.append("</section>")
    return "\n".join(out)


VALUE_KIND_LABELS = {"repeated_key": "a key that rows share", "row_count": "the table was cut off", "copied_rows": "copies of rows",
                     "empty_rows": "nearly empty rows", "repeated_value": "a number that rows share", "missing": "left empty in a few rows",
                     "stops": "not filled any more", "gap": "a hole in time", "wrong_type": "another type", "spreadsheet": "changed by a spreadsheet",
                     "encoding": "broken letters", "characters": "marks that cannot be seen", "not_valid": "not valid", "placeholder": "a stand-in",
                     "range": "out of range", "far_value": "far from the others", "other_column": "belongs somewhere else",
                     "format": "written in another way", "spelling": "one thing in two spellings", "cut_off": "cut off"}


def _value_card(r: dict, i: int) -> str:
    return "".join([
        f'<p class="total-sum"><strong>{e(r["summary"])}</strong></p>' if r["confidence"] == "high" else "",
        f'<p class="small">Should be: {e(r["rule"])}</p>',
        '<ul class="facts muted">' + "".join(f"<li>{e(x)}</li>" for x in r["evidence"]) + "</ul>",
        '<h4 class="sub">Examples</h4>' + _examples_table(r["examples"]) if r["examples"] else "",
        _sql_box(f"value-sql-{i}", r["sql"])])


def _values(d: dict) -> str:
    """The certain ones as cards, the others closed below them."""
    found, all_of_them = d.get("value_checks") or [], bool(d["settings"].get("auto_values")) and "values" not in not_run(d)
    if not found and not all_of_them:
        return ""
    out = ['<section id="values"><h2>Values and rows that look wrong' + _doc("values") + "</h2>",
           '<p class="lead">What usually goes wrong with data, looked for in every column: stand-ins for "not known" (9999, 1900-01-01, n/a), '
           'broken letters, one word in two spellings, numbers and dates far from all others, texts that were cut off, codes and dates that a '
           'spreadsheet changed, copies of rows, a key that rows share. Advice, not an error: list one that is fine as it is under '
           '<code>values: ignore:</code> in the links file. <code>--fail-on values</code> and <code>--fail-on keys</code> fail a run.</p>'
           if all_of_them else '<p class="lead">Only the keys were looked at: every link to a table depends on them.</p>']
    if not found:
        out.append('<p class="empty">Nothing found.</p>')
    for i, r in enumerate(found):
        if r["confidence"] == "high":
            out.append(f'<div class="card total warn" id="value-{i}"><div class="total-head"><code>{e(r["id"])}</code>'
                       f'<span class="muted">{VALUE_KIND_LABELS[r["kind"]]}</span></div>{_value_card(r, i)}</div>')
    maybe = [(i, r) for i, r in enumerate(found) if r["confidence"] != "high"]
    if maybe:
        out.append(f'<h3>Perhaps wrong <span class="count">{len(maybe)}</span></h3><p class="lead">There may be a good reason for these, so they '
                   f'are not under "What needs attention".</p>')
        out += [f'<details class="card maybe" id="value-{i}"><summary><code>{e(r["id"])}</code> <span>{e(r["summary"])}</span></summary>'
                f'{_value_card(r, i)}</details>' for i, r in maybe]
    out.append("</section>")
    return "\n".join(out)


CHECK_LABELS = {"pass": "Passed", "fail": "Failed", "warn": "Warning", "not_checked": "Not checked"}


def _own_checks(d: dict) -> str:
    checks = d.get("checks")
    if not checks:
        return ""
    out = ['<section id="checks"><h2>Your checks' + _doc("checks") + '</h2>',
           '<p class="lead">Checks written in the links file under <code>checks:</code>. An empty value passes every '
           'check except "never empty". A failed one fails <code>--fail-on checks</code>; a warning does not.</p>']
    order = {"fail": 0, "warn": 1, "not_checked": 2, "pass": 3}
    shown = sorted(enumerate(checks), key=lambda x: order[x[1]["status"]])
    for i, r in shown:
        if r["status"] == "pass" and not r["exceptions"]:
            continue
        tone = {"fail": " bad", "warn": " warn"}.get(r["status"], "")
        out.append(f'<div class="card total{tone}" id="check-{i}">')
        out.append(f'<div class="total-head"><code>{e(r["id"])}</code><span class="muted">'
                   f'{CHECK_LABELS[r["status"]]}</span></div>')
        out.append(f'<p class="total-sum"><strong>{e(r["summary"])}</strong></p>')
        if r["id"] != r["rule"]:
            out.append(f'<p class="small">Check: {e(r["rule"])}</p>')
        if r["examples"]:
            out.append('<h4 class="sub">Rows</h4>' + _examples_table(r["examples"]))
        out.append(_sql_box(f"check-sql-{i}", r["sql"]) + "</div>")
    passed = [(i, r) for i, r in shown if r["status"] == "pass" and not r["exceptions"]]
    if passed:
        out.append('<h3>Passed</h3><div class="scroll"><table class="grid small"><thead><tr><th>Check</th><th>Table</th><th>Result</th></tr>'
                   '</thead><tbody>')
        for i, r in passed:
            out.append(f'<tr id="check-{i}"><td>{e(r["id"])}</td><td>{e(r["table"])}</td><td>{e(r["summary"])}</td></tr>')
        out.append("</tbody></table></div>")
    out.append("</section>")
    return "\n".join(out)


def _changes(d: dict) -> str:
    """With --baseline: what changed since the earlier run."""
    if not d.get("changes"):
        return ""
    from .diff import section

    return section(d["changes"])


def _personal(d: dict) -> str:
    rows = [(t["name"], c) for t in d["tables"] for c in t["columns"] if c.get("personal_data")]
    shown = "Their values are shown like any others; <code>--mask-pii</code> hides them." \
        if d["summary"].get("personal_data_shown") else "Their values are not shown in this report."
    if d["summary"].get("secret_columns"):
        shown += " Passwords and keys are never shown."
    out = ['<section id="personal"><h2>Personal data' + _doc("personal-data") + '</h2>',
           f'<p class="lead">Columns that look like personal data, by their name and their values. {shown} E-mail addresses at '
           f'reserved example domains are marked as test data. <code>--fail-on pii</code> fails a run on the real-looking '
           f'columns, for repositories that must not hold real personal data.</p>']
    if not rows:
        out.append('<p class="empty">Not checked: no rows. The search needs values as well as names.</p>'
                   if d["summary"].get("structure_only") else
                   '<p class="empty">No column looks like personal data.</p>')
    else:
        anchors = table_anchors(d)
        out.append('<div class="scroll"><table class="grid"><thead><tr><th>Column</th><th>Looks like</th><th>Confidence</th>'
                   '<th>Why</th></tr></thead><tbody>')
        for table, c in rows:
            f = c["personal_data"]
            conf = f["confidence"] + (" (test data)" if f["test_data"] else "")
            tone = "muted" if f["test_data"] or f["confidence"] == "low" else "warn-text"
            out.append(f'<tr><td><a href="#{anchors[table]}">{e(table)}</a>.<span class="cname">{e(c["name"])}</span>'
                       f'</td><td>{e(f["label"])}</td><td class="{tone}">{e(conf)}</td>'
                       f'<td class="small">{e("; ".join(f["reasons"]))}</td></tr>')
        out.append("</tbody></table></div>")
    out.append("</section>")
    return "\n".join(out)


def _totals(d: dict) -> str:
    out = ['<section id="totals"><h2>Totals checks' + _doc("totals") + '</h2>',
           '<p class="lead">A number of a parent row compared with the sum of its child rows (or how many there are, or their average), '
           'one parent row at a time. This is information, not an error: real totals often differ because of tax, discounts, '
           'shipping, refunds, cancelled or deleted rows, and rounding.</p>']
    if not d["totals"]:
        out.append('<p class="empty">No totals checks. They are found by name (a parent <code>total</code>, <code>amount</code> or '
                   '<code>order_count</code>) when the numbers of the child rows agree; add your own with '
                   '<code>--total "orders.total = order_items.quantity x price"</code>.</p>')
    cards, fine = _problems_first(d["totals"], "mismatches")
    for i, r in cards:
        bad, how = bool(r["mismatches"]), r.get("how") or "sum"
        longer = len(r["parent"].get("columns") or [1]) > 1 or len(r["child"].get("columns") or [1]) > 1
        out.append(f'<div class="card total{" warn" if bad else ""}" id="total-{i}">')
        found_by = "requested" if r["origin"] != "auto" else "found in the data" if longer or how != "sum" else "found by name"
        out.append(f'<div class="total-head"><code>{e(r["id"])}</code><span class="muted">{found_by}</span></div>')
        out.append(f'<p class="total-sum"><strong>{e(r["summary"])}</strong></p>')
        facts = [f"along {e(r['link'])}",
                 f"tolerance: {_num(r['tolerance']['absolute'])}"
                 + (f" or {_num(r['tolerance']['percent'])}% of the parent" if r["tolerance"]["percent"] else "")]
        if r["filters"]["parent"]:
            facts.append(f"{e(r['parent']['table'])} rows only where <code>{e(r['filters']['parent'])}</code>")
        if r["filters"]["child"]:
            facts.append(f"{e(r['child']['table'])} rows only where <code>{e(r['filters']['child'])}</code>")
        if r["parents_without_children"]:
            facts.append(f"{n_of(r['parents_without_children'], 'parent row')} {'has' if r['parents_without_children'] == 1 else 'have'} no child rows"
                         + (" (child sum 0)" if how == "sum" else ""))
        if r["parent_nulls"]:
            facts.append(f"{n_of(r['parent_nulls'], 'parent row')} skipped: no value")
        out.append('<ul class="facts muted">' + "".join(f"<li>{x}</li>" for x in facts) + "</ul>")
        if r.get("explanations"):
            items = []
            for x in r["explanations"]:
                item = e(x["message"][0].upper() + x["message"][1:])
                if x["suggestion"]:
                    item += f'. Try <code>{e(x["suggestion"])}</code>'
                items.append(f"<li>{item}</li>")
            out.append('<h4 class="sub">What the gaps look like</h4><ul class="explain">' + "".join(items) + "</ul>")
        elif bad:
            out.append('<h4 class="sub">What the gaps look like</h4><p class="small muted">No common pattern (rows that are there twice, '
                       'a status, a fixed ratio or fee, zero totals, rounding) explains these gaps.</p>')
        if r["worst"]:
            out.append('<h4 class="sub">The rows that differ most</h4>')
            should = {"count": "Rows counted", "average": "Average"}.get(how) or ("Should be" if longer else "Sum of children")
            out.append('<div class="scroll"><table class="grid small"><thead><tr><th>Parent key</th><th class="num">Parent value</th>'
                       f'<th class="num">{should}</th><th class="num">Gap</th></tr></thead><tbody>')
            for w in r["worst"]:
                out.append(f'<tr><td>{value_html(w["key"])}</td><td class="num">{_num(w["parent_value"])}</td>'
                           f'<td class="num">{_num(w["child_sum"])}</td><td class="num">{_num(w["gap"])}</td></tr>')
            out.append("</tbody></table></div>")
        out.append(_sql_box(f"total-sql-{i}", r.get("sql")) + "</div>")
    out.append(_fine_ones(fine, "total", "Right in every row"))
    out.append("</section>")
    return "\n".join(out)


def _column_row(c: dict, pk: str | None, fks: set[str], key_cols: set[str] | None = None, rows: int = 1, odd: list | None = None) -> str:
    marks = []
    if c["name"] == pk or c["name"] in (key_cols or set()):
        marks.append('<span class="mark pk">PK</span>')
    if c["name"] in fks:
        marks.append('<span class="mark fk">FK</span>')
    if c["key_candidate"] and c["name"] != pk:
        marks.append('<span class="mark uk" title="unique and never empty">unique</span>')
    typ = e(column_type(c))
    if c["read_as_text_reason"]:
        typ += f' <span class="info" title="kept as text: {e(c["read_as_text_reason"])}">\u24d8</span>'
    nulls, distinct = (_int(c["nulls"]), _int(c["distinct"])) if rows else ("-", "-")
    if c["nulls"]:
        nulls += f' <span class="muted">{percent(c["null_share"])}</span>'
    if c["length"]:
        chars = f'{_int(c["length"]["min"])}\u2013{_int(c["length"]["max"])} chars'
        if c["min"] is not None:
            rng = f'{value_html(c["min"], 20)} \u2013 {value_html(c["max"], 20)}<div class="muted">{chars}</div>'
        else:
            rng = chars
    elif c["min"] is not None:
        rng = f'{value_html(c["min"], 22)} \u2013 {value_html(c["max"], 22)}'
    else:
        rng = '<span class="muted">-</span>'
    if c["mean"] is not None:
        rng += f'<div class="muted">mean {_num(c["mean"])}</div>'
    top = ""
    if c["top_values"]:
        top = "<br>".join(f'{value_html(t["value"], 28)} <span class="muted">{t["count"]:,}</span>'
                          for t in c["top_values"][:3])
    elif c["unique"]:
        top = '<span class="muted">all different</span>'
    notes = "".join(f'<div class="cwarn">{e(w)}</div>' for w in c["warnings"])
    notes += "".join(f'<div><a href="#{a}">{e(said)}</a></div>' for a, said in odd or ())
    pd = c.get("personal_data")
    if pd:
        text = (LABELS["secret"] if pd["kind"] == "secret" else
                f'personal data: {pd["label"]} ({pd["confidence"]}{", test data" if pd["test_data"] else ""})')
        notes = f'<div class="cwarn">{e(text)}{"; values not shown" if c["values_hidden"] else ""}</div>{notes}'
    return (f'<tr data-name="{e(c["name"].lower())}"><td><span class="cname">{e(c["name"])}</span> {"".join(marks)}</td>'
            f'<td>{typ}</td><td class="num">{nulls}</td><td class="num">{distinct}</td>'
            f'<td>{rng}</td><td class="top">{top}</td><td>{_spark(c["histogram"])}</td><td>{notes}</td></tr>')


def _sample_label(t: dict) -> str:
    s = t.get("sample")
    if not s:
        return ""
    how = "a random sample" if s.get("method") == "random" else "the first rows"
    est = f" of about {s['estimated_rows']:,}" if s.get("estimated_rows") else ""
    note = f": {s['note']}" if s.get("note") else ""
    return f" ({e(how)}{est}{e(note)})"


def _tables(d: dict) -> str:
    anchors = table_anchors(d)
    fks: dict[str, set[str]] = {}
    for l in d["links"]:
        if l["status"] in ACCEPTED_STATUSES:
            for c in l["child"].get("columns") or [l["child"]["column"]]:
                fks.setdefault(l["child"]["table"], set()).add(c)
    odd: dict[tuple, list] = {}  # (table, column) -> what the value checks say about it, and where
    for i, r in enumerate(d.get("value_checks") or []):
        if len(r["columns"]) == 1:
            what = r["id"].removeprefix(f"{r['table']}.{r['columns'][0]} ")
            odd.setdefault((r["table"], r["columns"][0]), []).append((f"value-{i}", f"{what} ({n_of(r['exceptions'], 'row')})" if r["exceptions"] else what))
    many = len(d["tables"]) > 8
    out = ['<section id="tables"><h2>Tables</h2>',
           '<div class="filter"><input type="search" id="colfilter" placeholder="Filter tables and columns" '
           'aria-label="Filter tables and columns"></div>']
    for t in d["tables"]:
        pk = t["primary_key"]["column"] if t["primary_key"] else None
        ck = t.get("composite_key")
        pair = next((w for w in t["warnings"] if w.startswith("Looks like a link table")), None)
        origin = "declared" if key_origin(t) == "declared" else key_found(t)
        if pk:
            key = f'key <code>{e(pk)}</code> <span class="muted">({origin})</span>'
        elif ck:
            state = "" if ck["unique"] else ' <span class="bad-text">not unique</span>'
            key = (f'key <code>({e(", ".join(ck["columns"]))})</code> <span class="muted">({origin}, '
                   f'{n_of(len(ck["columns"]), "column")})</span>{state}')
        elif pair and "(" in pair:
            cols = pair[pair.index("(") + 1:pair.index(")")]
            key = f'link table, key <code>({e(cols)})</code> <span class="muted">(probably)</span>'
        else:
            key = ('<span class="muted">no key declared</span>' if d["summary"].get("structure_only") else
                   '<span class="warn-text">no key found</span>' if t["rows"]
                   else '<span class="muted">empty</span>')
        out.append(f'<details class="table" id="{anchors[t["name"]]}" data-name="{e(t["name"].lower())}"'
                   f'{"" if many else " open"}><summary><span class="tname">{e(t["name"])}</span>'
                   f'<span class="muted">{n_of(t["rows"], "row")}{_sample_label(t)} \u00b7 {n_of(t["column_count"], "column")} \u00b7 '
                   f'{e(t["format"])}</span><span>{key}</span>{also(t["name"], "report")}</summary>')
        for x in t.get("lines") or ():
            out.append(f'<p class="{"muted small" if x["severity"] == "note" else "cwarn"}">{e(x["message"][0].upper() + x["message"][1:])}</p>')
        for w in t["warnings"]:
            out.append(f'<p class="{"muted small" if w == pair or w.startswith(NOT_SEARCHED) else "cwarn"}">{e(w)}</p>')
        others = [k for k in t["key_candidates"] if k["column"] != pk]
        if others:
            out.append('<p class="muted small">Other unique columns: '
                       + ", ".join(f'<code>{e(k["column"])}</code>' for k in others[:8]) + "</p>")
        out.append('<div class="scroll"><table class="grid cols"><colgroup><col style="width:17%">'
                   '<col style="width:11%"><col style="width:8%"><col style="width:7%"><col style="width:19%">'
                   '<col style="width:14%"><col style="width:11%"><col style="width:13%"></colgroup>'
                   '<thead><tr><th>Column</th><th>Type</th>'
                   '<th class="num">Empty</th><th class="num">Different</th><th>Range</th><th>Top values</th>'
                   '<th>Spread</th><th>Notes</th></tr></thead><tbody>')
        key_cols = set((ck or {}).get("columns") or [])
        out += [_column_row(c, pk, fks.get(t["name"], set()), key_cols, t["rows"], odd.get((t["name"], c["name"]))) for c in t["columns"]]
        out.append("</tbody></table></div></details>")
    left: dict[str, list[str]] = {}
    for x in d["skipped"]:
        left.setdefault(x["reason"], []).append(x["file"])
    if left:
        out.append("<h3>Not read</h3><ul class=\"facts\">" + "".join(
            f"<li>{', '.join(f'<code>{e(f)}</code>' for f in files)}: {e(why)}</li>" for why, files in left.items()) + "</ul>")
    out.append("</section>")
    return "\n".join(out)


JS = ZOOM_JS + """
document.querySelectorAll('button.copy').forEach(function(b){b.addEventListener('click',function(){
var el=document.getElementById(b.dataset.target);var t=el.textContent;function done(){b.textContent='Copied';
setTimeout(function(){b.textContent='Copy'},1500)}
if(navigator.clipboard){navigator.clipboard.writeText(t).then(done,function(){sel(el)})}else{sel(el)}
function sel(n){var r=document.createRange();r.selectNodeContents(n);var s=getSelection();s.removeAllRanges();
s.addRange(r)}})});
var f=document.getElementById('colfilter');if(f){f.addEventListener('input',function(){var q=f.value.trim().toLowerCase();
document.querySelectorAll('details.table').forEach(function(t){var tm=!q||t.dataset.name.indexOf(q)>=0;var any=false;
t.querySelectorAll('tbody tr').forEach(function(r){var m=tm||r.dataset.name.indexOf(q)>=0;r.style.display=m?'':'none';
if(m)any=true});t.style.display=(tm||any)?'':'none';if(q&&any)t.open=true})})}
function openTo(id){for(var n=document.getElementById(id);n;n=n.parentElement){if(n.tagName==='DETAILS')n.open=true}}
document.querySelectorAll('a[href^="#"]').forEach(function(a){a.addEventListener('click',function(){
var id=(a.getAttribute('href')||'').slice(1);if(id&&document.getElementById(id))openTo(id)})});
if(location.hash.length>1&&document.getElementById(location.hash.slice(1)))openTo(location.hash.slice(1));
var word=document.getElementById('findtext'),tab=document.getElementById('findtable'),topic='',opened={};
function find(){var q=word.value.trim().toLowerCase(),n=0,all=!topic&&!tab.value&&!q;
document.querySelectorAll('#findings li').forEach(function(li){var rest=li.dataset.rest,away=all&&rest!==undefined&&!opened[rest];
if(li.className==='fold'){li.hidden=!away;return}
var ok=(!topic||li.dataset.topic===topic)&&(!tab.value||li.dataset.table===tab.value)&&(!q||li.textContent.toLowerCase().indexOf(q)>=0);
li.style.display=ok?'':'none';li.classList.toggle('rest',away);if(ok)n++});document.getElementById('findnone').hidden=n>0;
document.querySelectorAll('.find button.topic').forEach(function(b){b.classList.toggle('on',b.dataset.topic===topic)})}
if(word){word.addEventListener('input',find);tab.addEventListener('change',find);find();
document.querySelectorAll('#findings li.fold button').forEach(function(b){b.addEventListener('click',function(){
opened[b.parentElement.dataset.rest]=true;find()})});
document.querySelectorAll('.find button.topic,table.where button').forEach(function(b){b.addEventListener('click',function(){
topic=b.dataset.topic;if(b.dataset.table!==undefined){tab.value=b.dataset.table;word.value='';
word.parentElement.scrollIntoView({block:'start'})}find()})})}
var more=document.getElementById('alltables');if(more){more.addEventListener('click',function(){
document.getElementById('moretables').hidden=false;more.hidden=true})}
var only=document.getElementById('erd-only');if(only){only.addEventListener('change',function(){
document.getElementById('erd-all').hidden=only.checked;document.getElementById('erd-bad').hidden=!only.checked;
applyZoom()})}
"""


def render(d: dict) -> str:
    skipped = not_run(d)  # checks that were not run have no section: the notice at the top says why
    sections = [x for x in (
        ("overview", "Overview", _overview(d)),
        ("changes", "What changed", _changes(d)),
        ("checks", "Your checks", _own_checks(d)),
        ("diagram", "Diagram", _diagram(d)),
        ("links", "Links", _links(d)),
        ("totals", "Totals", "" if "totals" in skipped else _totals(d)),
        ("dates", "Dates", "" if "dates" in skipped else _dates(d)),
        ("rules", "Rules", "" if "rules" in skipped else _rules(d)),
        ("duplicates", "Duplicates", "" if "duplicates" in skipped else _duplicates(d)),
        ("values", "Values", _values(d)),
        ("personal", "Personal data", _personal(d)),
        ("tables", "Tables", _tables(d)),
    ) if x[2]]
    return page(d, "report", "".join(text for _, _, text in sections), shown=d["summary"].get("personal_data_shown", 0), nav=[(f"#{i}", label) for i, label, _ in sections], js=JS)
