"""The explore page: statistics.py's numbers as one self-contained HTML file."""

from __future__ import annotations

from .brand import docs_url
from .charts import bars, columns, grid, number, ranges, table
from .statistics import MAX_GROUPS, share_of
from .html_report import value_html, e
from .page import also, found_in, page, tips_html
from .util import n_of

OPEN_TABLES = 4  # with more tables than this, they start folded

HELP = f' <a class="docs" href="{e(docs_url("explore"))}" rel="noopener">What is this?</a>'


def render(d: dict) -> str:
    across = _across(d)
    many = len(d["tables"]) > OPEN_TABLES
    sections = ['<section id="overview">', _tiles(d), _tables_list(d), tips_html(d), _how_to_read(), "</section>", across,
                '<section id="columns"><h2>Table by table</h2>'
                '<p class="filter"><input id="find" type="search" placeholder="Find a table or column" aria-label="Find a table or '
                'column"> <label class="toggle"><input type="checkbox" id="astable"> Show charts as tables</label></p>']
    sections += [_table(t, i, not many) for i, t in enumerate(d["tables"])]
    for s in d["skipped"]:
        sections.append(f'<p class="muted small">Not read: <code>{e(s["file"])}</code> ({e(s["reason"])})</p>')
    sections.append("</section>")
    nav = [("#overview", "Overview")] + ([("#across", "Across tables")] if across else []) + [("#columns", "Table by table")]
    if not many:
        nav += [(f"#t{i}", t["name"]) for i, t in enumerate(d["tables"])]
    return page(d, "explore", "".join(sections), nav=nav, css=CSS, js=JS, shown=d["summary"]["personal_data_shown"])


def _tiles(d: dict) -> str:
    s = d["summary"]
    cells = sum(c["rows"] for t in d["tables"] for c in t["columns"])
    empty = sum(c["empty"] for t in d["tables"] for c in t["columns"])
    tiles = [("Tables", f"{s['tables']:,}", n_of(s["rows"], "row")), ("Columns", f"{s['columns']:,}", ""),
             ("Links", f"{s['links']:,}", "between the tables"),
             ("Empty values", share_of(empty, cells) if cells else "-", f"{empty:,} of {cells:,}")]
    if s["personal_data_columns"]:
        tiles.append(("Personal data", f"{s['personal_data_columns']:,}", "columns" if s["personal_data_shown"] else "columns, values not shown"))
    if s["sampled_tables"]:
        tiles.append(("Read in part", f"{s['sampled_tables']:,}", "of the tables: a sample"))
    return '<div class="tiles">' + "".join(
        f'<div class="tile"><div class="tlabel">{a}</div><div class="tvalue">{b}</div><div class="tsub">{e(c)}</div></div>'
        for a, b, c in tiles) + "</div>" + "".join(f'<p class="muted">{e(x)}.</p>' for x in d["notes"])


def _read_as(t: dict) -> str:
    smp = t["sample"]
    if not smp:
        return ""
    how = "a random sample" if smp["method"] == "random" else "the first rows"
    of = f" of about {smp['estimated_rows']:,}" if smp.get("estimated_rows") else ""
    return f"Only {n_of(smp['rows_read'], 'row')}{of} were read ({how}): every number and chart here is about those rows"


def _tables_list(d: dict) -> str:
    rows = []
    for i, t in enumerate(d["tables"]):
        notes = sum(1 for c in t["columns"] if c["notes"])
        rows.append(f'<tr><td><a href="#t{i}">{e(t["name"])}</a>{" <span class=chip>sample</span>" if t["sample"] else ""}</td>'
                    f'<td class="num">{t["rows"]:,}</td><td class="num">{len(t["columns"])}</td>'
                    f'<td class="num">{notes or ""}</td></tr>')
    return ('<div class="scroll"><table class="grid list"><thead><tr><th>Table</th><th class="num">Rows</th><th class="num">Columns</th>'
            f'<th class="num">Columns with a remark</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def _how_to_read() -> str:
    return f"""<details class="how"><summary>How to read this page{HELP}</summary>""" + """<ul class="facts">
<li><b>Average</b> is the sum divided by the count. The <b>middle value</b> (median) has as many values below it as above it; a few
very large values move the average but not the middle value.</li>
<li><b>Half of the values</b> lie between the two numbers named (the first and third quartile). <b>Far away from the rest</b> means more
than one and a half times that range outside of it.</li>
<li><b>Spread</b> is the standard deviation. <b>Skew</b> is 0 when both sides look alike, positive with a long tail of large values, negative
with one of small values.</li>
<li><b>Columns that go together</b> are measured from 0 (no pattern) to 1 (one tells you the other). Each line names its measure.
Going together does <b>not</b> mean that one causes the other: both can follow from something else.</li>
<li><b>Shape of the values</b>: A stands for a capital letter, a for a small one, 9 for a digit, \u2026 for more of the same.</li>
</ul></details>"""


# ------------------------------------------------------------------ across tables

def _across(d: dict) -> str:
    a, out = d["across"], []
    for x in a["children"]:
        out.append(_children(x))
    groups = [_groups(g) for g in a["groups"]]
    if not out and not groups:
        if not a["left_out"]:
            return ""
    body = ['<section id="across"><h2>Across tables</h2><p class="lead">What the links between the tables say. Only links that the '
            'database declares, that the links file names or that the data clearly shows are used, and every row is counted once.</p>']
    if groups:
        body.append(f'<h3>By a category of a linked table</h3><div class="cards">{"".join(groups)}</div>')
    if out:
        body.append(f'<h3>How many rows belong to one</h3><div class="cards">{"".join(out)}</div>')
    if a["left_out"]:
        body.append(f'<p class="muted">Left out, because a table on one side was read as a sample: '
                    f'{", ".join(f"<code>{e(x)}</code>" for x in a["left_out"])}</p>')
    return "".join(body) + "</section>"


def _children(x: dict) -> str:
    child, parent = e(x["child"]), e(x["parent"])
    has = x["parents"] - x["without"]
    if x["max"] <= 1:
        text = f"{has:,} of {n_of(x['parents'], 'row')} of {parent} have one row in {child}, the others none." if x["without"] else \
            f"Every row of {parent} has exactly one row in {child}."
        return f'<div class="card"><h4>{child} per {parent}</h4><p>{text}</p></div>'
    text = (f"{number(round(x['mean'], 2))} on average, middle value {number(x['median'])}, at most {x['max']:,}. "
            + (f"{x['without']:,} of {n_of(x['parents'], 'row')} of {parent} have none." if x["without"] else
               f"Every row of {parent} has at least one."))
    chart = columns(x["chart"], f"How many rows of {x['parent']} have so many rows in {x['child']}") + \
        f'<p class="under">rows of {child} for one row of {parent}</p>' if x["chart"] else ""
    return (f'<div class="card"><h4>{child} per {parent}</h4>{chart}<p>{text}</p><p class="muted small">through '
            f'<code>{e(x["link"])}</code></p></div>')


def _groups(g: dict) -> str:
    what = f"Sum of {g['table']}.{g['measure']}" if g["measure"] else f"Rows of {g['table']}"
    rows = [(e(str(x["value"])) if x["value"] is not None else f'<i class="muted">{e(x["label"])}</i>', x["total"],
             f"{number(x['total'])} ({share_of(x['total'], g['total'])})") for x in g["groups"]]
    through = " and ".join(f"<code>{e(x)}</code>" for x in g["links"])
    return (f'<div class="card"><h4>{e(what)} by {e(g["by_table"])}.{e(g["by"])}</h4>{bars(rows)}'
            f'<p class="muted small">{number(g["total"])} in all, through {through}</p></div>')


# ------------------------------------------------------------------ one table

def _table(t: dict, i: int, is_open: bool) -> str:
    out = [f'<details class="table" id="t{i}" data-name="{e(t["name"].lower())}"{" open" if is_open else ""}><summary>'
           f'<span class="tname">{e(t["name"])}</span><span class="muted">{n_of(t["rows"], "row")} \u00b7 '
           f'{n_of(len(t["columns"]), "column")}</span>{also(t["name"], "explore")}</summary>']
    if t["sample"]:
        out.append(f'<p class="cwarn">{e(_read_as(t))}.</p>')
    if t["same_rows"]:
        out.append(f'<p class="cwarn">{n_of(t["same_rows"], "row")} {"is an exact copy" if t["same_rows"] == 1 else "are exact copies"} '
                   f'of another row.</p>')
    if not t["rows"]:
        out.append('<p class="muted">No rows, so there is nothing to draw.</p>')
    out.append(f'<div class="cards">{"".join(_column(c, found_in(t["name"], c["name"])) for c in t["columns"])}</div>')
    if t["missing"]:
        rows = [(", ".join(f"<code>{e(c)}</code>" for c in m["columns"]), m["rows"], f"{m['rows']:,} ({share_of(m['rows'], t['rows'])})")
                for m in t["missing"]]
        out.append(f'<div class="block"><h4>Empty together</h4><p class="muted small">Rows in which exactly these columns have no '
                   f'value.</p>{bars(rows, t["rows"])}</div>')
    out.append(_relations(t))
    return "".join(out) + "</details>"


def _relations(t: dict) -> str:
    if not t["compared"]["rows"]:
        return ""
    head = '<div class="block"><h4>Columns that go together</h4>'
    if not t["relations"]:
        return head + (f'<p class="muted">None of the {t["compared"]["columns"]} columns compared show a clear pattern with another '
                       f'one.</p></div>')
    note = "Going together does not mean that one causes the other." + (
        f" Worked out on {t['compared']['rows']:,} random rows." if t["compared"]["rows"] < t["rows"] else "")
    items, drawn = [], []
    for r in t["relations"]:
        a, b = (f"<code>{e(x)}</code>" for x in r["columns"])
        x = abs(r["strength"])
        how = "very closely" if x >= 0.9 else "closely" if x >= 0.7 else "clearly" if x >= 0.5 else "somewhat"
        if r["kind"] == "numbers":
            text = f"{a} and {b} {'rise together' if r['strength'] > 0 else 'move in opposite directions'}, {how}"
        elif r["kind"] == "categories":
            text = f"{a} and {b} go together, {how}"
        else:
            text = f"{a} differs {how} by {b}"
        items.append(f'<li>{text} <span class="muted">({e(r["measure"])} {r["strength"]:.2f})</span></li>')
        if c := r.get("chart"):
            a, b = r["columns"]
            drawing = grid(c, a, b) if c["kind"] == "grid" else table(c, a, b) if c["kind"] == "table" else \
                ranges(c) + '<p class="under">The bar holds the middle half of the values, the line is the middle value</p>'
            drawn.append(f'<div class="card"><h4>{e(a)} {"and" if r["kind"] != "number by category" else "by"} {e(b)}</h4>{drawing}</div>')
    return head + f'<p class="muted small">{note}</p><ul class="facts">{"".join(items)}</ul><div class="cards">{"".join(drawn)}</div></div>'


ROLES = {"key": "key", "link": "link", "identifier": "ID or code"}


def _column(c: dict, found=()) -> str:
    """found: (address, what it says) of what the report beside this page says about the column."""
    filled = c["rows"] - c["empty"]
    chips = f'<span class="chip type">{e(c["type"])}</span>' + (f'<span class="chip">{ROLES[c["role"]]}</span>' if c["role"] else "")
    facts = [f"{share_of(c['empty'], c['rows'])} empty" if c["empty"] else "never empty", f"{c['distinct']:,} different"] if c["rows"] else []
    out = [f'<div class="card col" data-name="{e(c["name"].lower())}"><h4><code>{e(c["name"])}</code>{chips}</h4>']
    if facts:
        out.append('<p class="muted small">' + " \u00b7 ".join(facts) + "</p>")
    if c["hidden"] == "secret":
        out.append('<p class="cwarn">Looks like a password or key: no values and no charts, ever.</p>')
    elif c["personal"]:
        hidden = ": no values and no charts" if c["hidden"] else ""
        out.append(f'<p class="cwarn">Looks like personal data ({e(c["personal"])}){hidden}.</p>')
    out += [f'<p class="cwarn">{e(said)} <a href="{e(to)}">rows and SQL \u2192</a></p>' for to, said in found]
    out += [f'<p class="remark">{e(x)}.</p>' for x in c["notes"]]
    if c["chart"]:
        kind = c["chart"]["kind"]
        out.append(columns(c["chart"], {"time": f"{c['name']} over time", "lengths": f"Lengths of {c['name']}"}.get(
            kind, f"Distribution of {c['name']}")))
        if kind != "numbers":
            out.append(f'<p class="under">{"number of characters" if kind == "lengths" else "rows per " + c["chart"]["unit"]}</p>')
    if n := c["number"]:
        out.append(_facts([
            ("average", number(n["mean"])), ("middle value", number(n["median"])),
            ("half of the values", f"{number(n['q1'])} to {number(n['q3'])}"),
            ("smallest, largest", f"{number(n['min'])}, {number(n['max'])}"), ("spread", number(n["std"])),
            ("skew", "-" if n["skew"] is None else f"{n['skew']:.2f}"),
            ("far from the rest", f"{n['outliers']:,}") if n["outliers"] else None,
            ("below zero", f"{n['negative']:,}") if n["negative"] else None, ("zero", f"{n['zeros']:,}") if n["zeros"] else None]))
    if x := c["time"]:
        out.append(_facts([("first", _day(x["min"])), ("middle", _day(x["median"])), ("last", _day(x["max"]))]))
    if c["common"]:
        shown = sum(x["rows"] for x in c["common"])
        rows = [(value_html(x["value"], 34), x["rows"], f"{x['rows']:,} ({share_of(x['rows'], filled)})") for x in c["common"]]
        if shown < filled:
            more = c["distinct"] - len(c["common"])
            rows.append((f'<i class="muted">{n_of(more, "other")}</i>', 0,
                         f"{filled - shown:,} ({share_of(filled - shown, filled)})"))
        out.append(bars(rows, filled if c["distinct"] <= MAX_GROUPS else None))
    if x := c["text"]:
        lengths = f"{x['min']}" if x["min"] == x["max"] else f"{x['min']} to {x['max']} ({number(x['avg'])} on average)"
        out.append(f'<p class="small"><span class="muted">characters:</span> {lengths}</p>')
        if x["patterns"]:
            shapes = ", ".join(f"<code>{e(p['pattern'])}</code> {share_of(p['rows'], filled)}" for p in x["patterns"][:3])
            out.append(f'<p class="small"><span class="muted">shape of the values:</span> {shapes}</p>')
    return "".join(out) + "</div>"


def _day(x: str) -> str:
    return x[:10] if x.endswith("T00:00:00") else x.replace("T", " ")


def _facts(rows: list) -> str:
    return '<dl class="nums">' + "".join(f"<div><dt>{a}</dt><dd>{e(b)}</dd></div>" for a, b in filter(None, rows)) + "</dl>"


CSS = """
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(310px,1fr));gap:12px;margin:10px 0}
details.table>.cards,details.table>.block{margin:12px 16px}
.cards .card{margin:0;min-width:0;content-visibility:auto;contain-intrinsic-size:auto 240px}
.card h4{margin:0 0 4px;font-size:14px;overflow-wrap:anywhere}.card h4 code{background:none;padding:0;font-size:13.5px;margin-right:6px}
.card p{margin:4px 0}.col h4 .chip{margin-right:4px;font-weight:500;font-size:11px;color:var(--muted);border-color:var(--strong)}
.col h4 .chip.type{color:var(--accent);border-color:var(--accent)}
.remark{color:var(--warn);font-size:13px}.under{color:var(--muted);font-size:11.5px;text-align:center}
.cut{color:var(--muted);font-size:11.5px}
svg.c,svg.g{display:block;width:100%;height:auto;margin:6px 0 0;fill:var(--accent)}svg.g{max-width:280px}
svg.c text,svg.g text{fill:var(--muted);font:10px system-ui,"Segoe UI",sans-serif}.end{text-anchor:end}.mid{text-anchor:middle}
svg .axis{stroke:var(--border);fill:none}svg .line{fill:none;stroke:var(--accent);stroke-width:2;stroke-linejoin:round}
svg .area{opacity:.12}svg .hover{fill:var(--text);opacity:.12}
.bars{display:grid;grid-template-columns:minmax(70px,38%) 1fr auto;gap:5px 8px;align-items:center;margin:8px 0;font-size:12.5px}
.bl{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.block .bl{white-space:normal}
.bl code{background:none;padding:0;white-space:nowrap}
svg.b{width:100%;height:10px;fill:var(--accent)}svg.b .half{opacity:.3}
.bv{font-variant-numeric:tabular-nums;color:var(--muted);white-space:nowrap}
dl.nums{display:grid;grid-template-columns:1fr 1fr;gap:2px 14px;margin:8px 0 0;font-size:12.5px}
dl.nums div{display:flex;justify-content:space-between;gap:8px;border-bottom:1px solid var(--border)}
dl.nums dt{color:var(--muted)}dl.nums dd{margin:0;font-variant-numeric:tabular-nums;text-align:right;overflow-wrap:anywhere}
table.heat{border-collapse:separate;border-spacing:2px;font-size:12px}table.heat th{font-weight:500;text-align:left;padding:2px 6px}
table.heat td{text-align:right;padding:3px 6px;border-radius:3px}table.heat caption{text-align:left;color:var(--muted);font-size:11.5px}
table.list{max-width:820px;margin-top:16px;border:1px solid var(--border);border-radius:10px}.how{margin-top:14px}
.how summary{cursor:pointer;color:var(--muted)}.how ul{max-width:900px}
table.vals{border-collapse:collapse;font-size:12px;width:100%}table.vals td{border-bottom:1px solid var(--border);padding:2px 4px}
.valbox{max-height:180px;overflow:auto}
#tip{position:fixed;z-index:9;pointer-events:none;background:var(--text);color:var(--bg);padding:3px 8px;border-radius:5px;font-size:12px;
max-width:320px}
.filter{display:flex;gap:18px;flex-wrap:wrap;align-items:center}.filter input[type=checkbox]{width:auto}
"""

JS = """
(function(){
var tip=document.createElement('div');tip.id='tip';tip.hidden=true;document.body.appendChild(tip);
function nice(x){return Number(x.toPrecision(12)).toLocaleString('en-US',{maximumFractionDigits:6})}
function counts(s){return s.dataset.n.split(',').map(Number)}
function label(s,i){var d=s.dataset;if(d.unit){var t=new Date(d.from+'T00:00:00Z');
if(d.unit==='day')t.setUTCDate(t.getUTCDate()+i);else if(d.unit==='week')t.setUTCDate(t.getUTCDate()+7*i);
else if(d.unit==='month')t.setUTCMonth(t.getUTCMonth()+i);else t.setUTCFullYear(t.getUTCFullYear()+i);
var o={timeZone:'UTC',year:'numeric'};if(d.unit!=='year')o.month='short';if(d.unit==='day'||d.unit==='week')o.day='numeric';
return (d.unit==='week'?'week of ':'')+t.toLocaleDateString('en-GB',o)}
var a=+d.from+i*d.step;return d.each?nice(a):nice(a)+' to under '+nice(a+ +d.step)}
function rows(s,n){return n.toLocaleString('en-US')+' '+s.dataset.noun+(n===1?'':'s')}
var mark=null;function clear(){tip.hidden=true;if(mark){mark.remove();mark=null}}
document.addEventListener('mousemove',function(ev){var s=ev.target.closest&&ev.target.closest('svg.c,[data-tip]');clear();if(!s)return;
var text=s.dataset.tip;if(!text){var b=s.getBoundingClientRect(),n=counts(s),i=Math.floor((ev.clientX-b.left)/b.width*n.length);
if(i<0||i>=n.length)return;text=label(s,i)+': '+rows(s,n[i]);var w=320/n.length;
mark=document.createElementNS('http://www.w3.org/2000/svg','rect');mark.setAttribute('class','hover');mark.setAttribute('x',i*w);
mark.setAttribute('y',16);mark.setAttribute('width',w);mark.setAttribute('height',72);s.appendChild(mark)}
tip.textContent=text;tip.hidden=false;var r=tip.getBoundingClientRect();
tip.style.left=Math.min(ev.clientX+12,innerWidth-r.width-8)+'px';tip.style.top=Math.max(4,ev.clientY-r.height-10)+'px'});
document.addEventListener('scroll',clear,true);
document.getElementById('astable').addEventListener('change',function(){var on=this.checked;
document.querySelectorAll('svg.c').forEach(function(s){var t=s.nextElementSibling;
if(!(t&&t.className==='valbox')){if(!on)return;t=document.createElement('div');t.className='valbox';var h='';
counts(s).forEach(function(n,i){if(n)h+='<tr><td>'+label(s,i)+'</td><td class="num">'+n.toLocaleString('en-US')+'</td></tr>'});
t.innerHTML='<table class="vals">'+h+'</table>';s.after(t)}t.hidden=!on;s.style.display=on?'none':''})});
var f=document.getElementById('find');f.addEventListener('input',function(){var q=f.value.trim().toLowerCase();
document.querySelectorAll('details.table').forEach(function(t){var all=!q||t.dataset.name.indexOf(q)>=0,any=false;
t.querySelectorAll('.col').forEach(function(c){var m=all||c.dataset.name.indexOf(q)>=0;c.style.display=m?'':'none';if(m)any=true});
t.style.display=all||any?'':'none';if(q&&any)t.open=true})});
function openTo(id){for(var n=document.getElementById(id);n;n=n.parentElement)if(n.tagName==='DETAILS')n.open=true}
document.querySelectorAll('a[href^="#"]').forEach(function(a){a.addEventListener('click',function(){
openTo(a.getAttribute('href').slice(1))})});if(location.hash.length>1)openTo(location.hash.slice(1));
})();
"""
