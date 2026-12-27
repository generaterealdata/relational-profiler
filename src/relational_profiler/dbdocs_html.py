"""The pages of the documentation: the index, and one page per table."""

from __future__ import annotations

import html
import json
from urllib.parse import quote

from .brand import docs_url
from .descriptions import Descriptions
from .erd import LINK_ORIGIN, svg
from .exports import key_columns, key_found, key_origin, link_columns
from .keys import ACCEPTED_STATUSES
from .page import SOURCES, ZOOM, ZOOM_JS, also, page, tips_html
from .util import column_type, is_personal, n_of, not_shown

e = html.escape
LEGEND = ('<p class="legend"><span class="lg solid"></span> declared by the source or the links file '
          '<span class="lg dashed"></span> found in the data, not declared '
          '<span class="lg-text">Crow\'s foot = many rows on that side. Click a table to open its page.</span></p>')
HELP = f' <a class="docs" href="{e(docs_url("docs"))}" rel="noopener">What is this?</a>'
NEED_VALUES = ("code_list",)  # rules that say nothing without their values


def index_page(d: dict, texts: Descriptions, files: dict[str, str]) -> str:
    pages = {t: "tables/" + quote(f) for t, f in files.items()}
    links = accepted_links(d)
    declared = [l for l in links if l["status"] != "inferred"]
    found = [l for l in links if l["status"] == "inferred"]
    described = sum(1 for t in d["tables"] if about(t, texts))
    tiles = [("Tables", d["summary"]["tables"], f"{described} with a description"),
             ("Columns", d["summary"]["columns"], ""),
             ("Declared links", len(declared), "by the source or the links file"),
             ("Links found", len(found), "in the data, not declared")]
    out = ['<section id="overview">',
           "".join(f'<p class="about">{e(p)}</p>' for p in texts.about.split("\n") if p.strip()),
           '<div class="tiles">' + "".join(f'<div class="tile"><div class="tlabel">{a}</div><div class="tvalue">{b:,}</div>'
                                           f'<div class="tsub">{c}</div></div>' for a, b, c in tiles) + "</div>",
           "".join(f'<p class="muted">{e(x)}</p>' for x in made_from(d)), tips_html(d), _to_do(d, texts), "</section>",
           f'<section id="tables"><h2>Tables{HELP}</h2><p class="filter"><input id="search" type="search" '
           'placeholder="Search tables, columns and descriptions" aria-label="Search tables, columns and descriptions">'
           '</p><div id="found" hidden></div>',
           '<div class="scroll"><table class="grid" id="all"><thead><tr><th>Table</th><th>Description</th><th>Key</th>'
           '<th class="num">Columns</th><th>Points to</th><th>Used by</th></tr></thead><tbody>']
    for t in sorted(d["tables"], key=lambda t: t["name"].casefold()):
        to = sorted({l["parent"]["table"] for l in links if l["child"]["table"] == t["name"]})
        by = sorted({l["child"]["table"] for l in links if l["parent"]["table"] == t["name"]})
        out.append(f'<tr><td><a class="tname" href="{e(pages[t["name"]])}">{e(t["name"])}</a></td><td>{e(about(t, texts))}</td>'
                   f'<td>{_key(t)}</td><td class="num">{t["column_count"]}</td><td>{_names(to, pages)}</td>'
                   f'<td>{_names(by, pages)}</td></tr>')
    out.append("</tbody></table></div></section>")
    drawing = svg(d, pages=pages)
    if drawing:
        out.append(f'<section id="diagram"><h2>Diagram</h2>{LEGEND}<div class="erd-tools">{ZOOM}</div>'
                   f'<div class="erd-wrap">{drawing}</div></section>')
        out.append('<section id="links"><h2>Links</h2>' + _link_list("Declared", "written in the database, the schema or the links file",
                                                                     declared, pages)
                   + _link_list("Found in the data", "nothing declares them: the values and the names fit. Check one before you "
                                "rely on it", found, pages) + "</section>")
    data = [[t["name"], pages[t["name"]], about(t, texts), [[c["name"], column_about(t, c, texts)] for c in t["columns"]]]
            for t in d["tables"]]
    embedded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    nav = [("#tables", "Tables")] + ([("#diagram", "Diagram"), ("#links", "Links")] if drawing else [])
    return page({**d, "notices": []}, "documentation", "".join(out), nav=nav, css=CSS, js=f"var DATA={embedded};{ZOOM_JS}{SEARCH_JS}",
                shown=sum(personal_shown(d, t) for t in d["tables"]), depth=1,
                meta=f"{SOURCES.get(d['source']['kind'], d['source']['kind'])} \u00b7 {n_of(d['summary']['tables'], 'table')}")


def table_page(d: dict, t: dict, texts: Descriptions, files: dict[str, str]) -> str:
    name = t["name"]
    pages = {n: quote(f) for n, f in files.items()}
    links = accepted_links(d)
    out, into = ([l for l in links if l[side]["table"] == name] for side in ("child", "parent"))
    possible = [l for l in d["links"] if l["status"] == "possible" and name in (l["child"]["table"], l["parent"]["table"])]
    described = about(t, texts)
    body = [f'<section id="about"><p class="about">{e(described)}</p>' if described else
            '<section id="about"><p class="empty">No description yet.</p>', _facts(t), "</section>",
            f'<section id="columns"><h2>Columns <span class="count">{t["column_count"]}</span></h2>',
            _columns(d, t, texts, out, pages), "</section>"]
    nav = [("#columns", "Columns")]
    if links and (out or into or possible):
        nav.append(("#links", "Links"))
        drawing = svg(d, around=name, pages=pages)
        body.append('<section id="links"><h2>Links</h2>')
        if drawing:
            body.append(f'{LEGEND}<div class="erd-wrap">{drawing}</div>')
        body += [_link_list("Points to", "the row in the other table that belongs to a row of this one", out, pages),
                 _link_list("Used by", "tables whose rows point to this one", into, pages),
                 _link_list("Possible", "not confirmed: some values fit, but not enough speaks for them", possible, pages),
                 "</section>"]
    checks = _checks(d, name)
    if checks:
        nav.append(("#checks", "Checks and rules"))
        body.append(f'<section id="checks"><h2>Checks and rules</h2>{checks}</section>')
    return page({**d, "notices": []}, "documentation", "".join(body), nav=nav, css=CSS, title=f"{name} \u2013 {d['source']['name']}", heading=name,
                shown=personal_shown(d, t), depth=2, meta=f"table of {d['source']['name']}",
                above=f'<p class="up"><a href="../index.html">\u2190 All tables</a>{also(name, "documentation", 2)}</p>')


# ------------------------------------------------------------------ parts

def accepted_links(d: dict) -> list[dict]:
    return [l for l in d["links"] if l["status"] in ACCEPTED_STATUSES]


def about(t: dict, texts: Descriptions) -> str:
    return texts.table(t["name"]) or (t.get("comment") or "").strip()


def column_about(t: dict, c: dict, texts: Descriptions) -> str:
    return texts.column(t["name"], c["name"]) or (c.get("comment") or "").strip()


def _names(names: list[str], pages: dict[str, str]) -> str:
    return ", ".join(f'<a href="{e(pages[n])}">{e(n)}</a>' for n in names)


def _key(t: dict) -> str:
    key = key_columns(t)
    found = f' <span class="muted small">({key_found(t)})</span>' if key and key_origin(t) == "inferred" else ""
    return ", ".join(f'<span class="cname">{e(c)}</span>' for c in key) + found


def _facts(t: dict) -> str:
    key = _key(t)
    if not key:
        return '<p class="muted">No key: nothing declares one, and no column tells the rows apart.</p>' if t["rows"] else \
            '<p class="muted">No key is declared.</p>'
    return f'<p><span class="muted">Key:</span> {key}</p>'


def made_from(d: dict) -> list[str]:
    """What the reader must know about the source, as sentences."""
    if d["summary"].get("structure_only"):
        return ["Made from the structure alone, without rows: the types, keys and links are the declared ones."] if d["tables"] else []
    return [f"{x}." for x in d.get("notices") or []]


def personal_shown(d: dict, t: dict) -> int:
    """How many columns of a table show personal values on its page."""
    if not (d["settings"]["include_values"] and t["rows"]):
        return 0
    return sum(1 for c in t["columns"] if is_personal(c) and not c["values_hidden"] and example_values(c)[1])


def _to_do(d: dict, texts: Descriptions) -> str:
    out = []
    if not any(about(t, texts) for t in d["tables"]):
        out.append(f'<p class="muted">No table has a description yet. Write yours in <code>{e(texts.path.name)}</code> and run the '
                   'command again.</p>')
    if texts.unknown:
        names = ", ".join(f"<code>{e(x)}</code>" for x in texts.unknown[:20]) + (", \u2026" if len(texts.unknown) > 20 else "")
        out.append(f'<div class="card warn">Described in <code>{e(texts.path.name)}</code>, but no longer in the database: {names}</div>')
    if texts.problem:
        out.append(f'<div class="card warn">{e(texts.problem)}</div>')
    return "".join(out)


def _side(l: dict, side: str, pages: dict[str, str]) -> str:
    table = l[side]["table"]
    return f'<a href="{e(pages[table])}">{e(table)}</a>.<span class="cname">{e(", ".join(link_columns(l, side)))}</span>'


def _link_list(title: str, about: str, links: list[dict], pages: dict[str, str]) -> str:
    if not links:
        return ""
    rows = "".join(f'<tr><td>{_side(l, "child", pages)}</td><td class="muted">\u2192</td><td>{_side(l, "parent", pages)}</td>'
                   f'<td><span class="chip {l["status"]}">{LINK_ORIGIN[l["status"]]}</span></td></tr>' for l in links)
    return (f'<h3>{title} <span class="count">{len(links)}</span></h3><p class="muted small">{about}</p>'
            f'<div class="scroll"><table class="grid links"><tbody>{rows}</tbody></table></div>')


def _columns(d: dict, t: dict, texts: Descriptions, links: list[dict], pages: dict[str, str]) -> str:
    """The columns. Whether a value is required and the default are shown when the source declares such things."""
    required = any(c.get("nullable") is not None for c in t["columns"])
    defaults = any(c.get("default") is not None for c in t["columns"])
    examples = d["settings"]["include_values"] and t["rows"]
    heads = ["Column", "Type"] + ["Required"] * required + ["Default"] * defaults + ["Description"] + ["Examples"] * bool(examples)
    out = ['<div class="scroll"><table class="grid"><thead><tr>' + "".join(f"<th>{h}</th>" for h in heads) + "</tr></thead><tbody>"]
    key = key_columns(t)
    for c in t["columns"]:
        own = [l for l in links if c["name"] in link_columns(l, "child")]
        marks = ('<span class="mark pk" title="part of the key">PK</span>' if c["name"] in key else "") + \
            ('<span class="mark fk" title="points to another table">FK</span>' if own else "")
        what = [e(column_about(t, c, texts))] if column_about(t, c, texts) else []
        for l in own:
            to = link_columns(l, "parent")[link_columns(l, "child").index(c["name"])]
            what.append(f'\u2192 <a href="{e(pages[l["parent"]["table"]])}">{e(l["parent"]["table"])}</a>.'
                        f'<span class="cname">{e(to)}</span> <span class="chip {l["status"]}">{LINK_ORIGIN[l["status"]]}</span>')
        if p := c.get("personal_data"):
            what.append(f'<span class="cwarn">Possible personal data: {e(p["label"])}</span>' if is_personal(c) else
                        '<span class="cwarn">Password or key: its values are never shown</span>')
        cells = [f'<span class="cname">{e(c["name"])}</span>{marks}', e(c.get("declared_type") or column_type(c))]
        if required:
            cells.append({False: "yes", True: "no"}.get(c.get("nullable"), ""))
        if defaults:
            cells.append(f"<code>{e(c['default'])}</code>" if c.get("default") is not None else "")
        cells.append("<br>".join(what))
        if examples:
            why, (word, values) = not_shown(c), example_values(c)
            cells.append(f'<span class="muted">{why}</span>' if why else word.join(f"<code>{e(x)}</code>" for x in values))
        out.append(f'<tr id="{e("c-" + c["name"])}">' + "".join(f"<td>{x}</td>" for x in cells) + "</tr>")
    return "".join(out) + "</tbody></table></div>"


def example_values(c: dict) -> tuple[str, list[str]]:
    """A few values of a column, and the words between them: a range, or common values."""
    if c.get("kind") in ("decimal", "date", "timestamp") and c.get("min") is not None and c["min"] != c["max"]:
        return " to ", [str(c["min"]), str(c["max"])]
    values = [str(v["value"]) for v in c.get("top_values") or [] if str(v.get("value") or "").strip()]
    return ", ", [v if len(v) <= 40 else v[:39] + "\u2026" for v in values[:3]]


def known_rules(d: dict, table: str) -> tuple[list[tuple], list[tuple]]:
    """What holds for a table, in words: your own checks as (name or None, rule, where), and what was found in the data as
    (rule, whether some rows break it). How many rows break one belongs in the profile report."""
    own = [(None if c["id"] == c["rule"] else c["id"], c["rule"], c.get("where")) for c in d.get("checks") or [] if c["table"] == table]
    if not d["summary"]["rows"]:
        return own, []
    found = [(_total_in_words(r), r["mismatches"]) for r in d["totals"] if table in (r["parent"]["table"], r["child"]["table"])]
    found += [(f"{r['later']['table']}.{r['later']['column']} is not before {r['earlier']['table']}.{r['earlier']['column']}", r["violations"])
              for r in d.get("date_checks") or []
              if table in (r["later"]["table"], r["earlier"]["table"]) and not r.get("likely_meaning_differs")]
    found += [(r["rule"], r["exceptions"]) for r in d.get("rules") or [] if r["table"] == table and r["kind"] not in NEED_VALUES]
    return own, [(rule, bool(broken)) for rule, broken in found]


def _total_in_words(r: dict) -> str:
    """orders.total is the sum of order_items.line_total. A total of more than one column is written as in the report."""
    total, child, how = f"{r['parent']['table']}.{r['parent']['column']}", r["child"], r.get("how") or "sum"
    if len(r["parent"].get("columns") or [0]) > 1 or len(child.get("columns") or [0]) > 1:
        return r["id"]
    if how == "count":
        return f"{total} is the number of {child['table']} rows"
    return f"{total} is the {how} of {child['table']}.{child['column']}"


def _checks(d: dict, table: str) -> str:
    own, found = known_rules(d, table)
    parts = []
    if own:
        parts.append(_rule_list("Your checks", "from the links file; <code>relational-profiler profile</code> tests them", [
            (("" if name is None else f"<b>{e(name)}</b>: ") + e(rule) + (f' <span class="muted">where {e(where)}</span>' if where else ""), "")
            for name, rule, where in own]))
    if found:
        parts.append(_rule_list("Found in the data", "nothing declares them: this is how the data behaves",
                                [(e(rule), "with exceptions" if broken else "") for rule, broken in found]))
    return "".join(parts)


def _rule_list(title: str, about: str, rules: list[tuple[str, str]]) -> str:
    items = "".join(f'<li>{text}{f" <span class={chr(34)}warn-text small{chr(34)}>({note})</span>" if note else ""}</li>'
                    for text, note in rules)
    return f'<h3>{title} <span class="count">{len(rules)}</span></h3><p class="muted small">{about}</p><ul class="facts">{items}</ul>'


CSS = """
.about{font-size:15px;max-width:880px;margin:18px 0 6px;white-space:pre-line}.up{margin:12px 0 0;font-size:13px}
table.grid{border:1px solid var(--border)}table.grid .tname{font-weight:650}td .chip{white-space:nowrap}
table.links{width:auto;min-width:min(100%,620px)}#links h3,#checks h3{margin-bottom:0}#links h3+p,#checks h3+p{margin:2px 0 8px}
svg.erd .here rect,svg.erd .here .head{stroke:var(--accent);stroke-width:2}
#found{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:4px 16px 10px;margin-bottom:12px}
#found p{margin:8px 0}#found mark{background:var(--warn-soft);color:inherit;border-bottom:2px solid var(--warn)}
"""

SEARCH_JS = """
(function(){var box=document.getElementById('search'),out=document.getElementById('found'),all=document.getElementById('all');
function put(parent,text,q){var at=text.toLowerCase().indexOf(q);if(at<0){parent.append(text);return}
var m=document.createElement('mark');m.textContent=text.slice(at,at+q.length);parent.append(text.slice(0,at),m,text.slice(at+q.length))}
function line(href,name,about,q){var p=document.createElement('p'),a=document.createElement('a');a.href=href;put(a,name,q);p.append(a);
if(about){p.append(' \\u2013 ');put(p,about,q)}return p}
function has(text,q){return text.toLowerCase().indexOf(q)>=0}
box.addEventListener('input',function(){var q=box.value.trim().toLowerCase();out.textContent='';out.hidden=!q;all.hidden=!!q;if(!q)return;
var hits=[];DATA.forEach(function(t){if(has(t[0],q)||has(t[2],q))hits.push([has(t[0],q)?0:2,t[1],t[0],t[2]]);
t[3].forEach(function(c){if(has(c[0],q)||has(c[1],q))hits.push([has(c[0],q)?1:3,t[1]+'#'+encodeURIComponent('c-'+c[0]),t[0]+'.'+c[0],c[1]])})});
hits.sort(function(a,b){return a[0]-b[0]});hits.slice(0,200).forEach(function(h){out.append(line(h[1],h[2],h[3],q))});
if(!hits.length)out.textContent='Nothing found.';else if(hits.length>200)out.append((hits.length-200)+' more: type a longer word.')})})();
"""
