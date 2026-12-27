"""The frame that every page has: styles, header, credit line, footer. One file, nothing loaded from outside."""

from __future__ import annotations

import html
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from .brand import BRAND, COPY_TEXT, COPY_URL, LOGO_HTML, REPORT_URL, copy_link, tips
from .util import n_of, personal_notice

e = html.escape
SOURCES = {"folder": "folder of files", "csv": "CSV file", "parquet": "Parquet file", "sqlite": "SQLite database",
           "postgresql": "PostgreSQL database", "mysql": "MySQL database", "sqlserver": "SQL Server database",
           "oracle": "Oracle database", "dataframe": "DataFrames", "json": "JSON file", "excel": "Excel workbook",
           "zip": "zip file", "duckdb": "DuckDB database", "sqldump": "SQL dump"}


@dataclass
class Together:
    """Pages that were written together and refer to each other (allpages.py). Addresses are seen from the folder that holds them."""
    pages: list[tuple[str, str, str]] = field(default_factory=list)  # (kind of page, its name in the tabs, address)
    tables: dict[str, dict[str, str]] = field(default_factory=dict)  # table -> kind of page -> address
    columns: dict[tuple[str, str], list[tuple[str, str]]] = field(default_factory=dict)  # (table, column) -> (address, what was found)


_together: ContextVar[Together] = ContextVar("relational_profiler_pages", default=Together())


@contextmanager
def together(pages: Together):
    token = _together.set(pages)
    try:
        yield
    finally:
        _together.reset(token)


def tabs(what: str, depth: int = 0) -> str:
    """The way to the other pages, when there are any. depth: how many folders below them this page is."""
    items = "".join(f'<a href="{e("../" * depth + to)}"{" aria-current=page" if kind == what else ""}>{e(label)}</a>'
                    for kind, label, to in _together.get().pages)
    return f'<nav class="pages" aria-label="Pages">{items}</nav>' if items else ""


def also(table: str, here: str, depth: int = 0) -> str:
    """Links to the same table on the other pages."""
    at = _together.get().tables.get(table, {})
    return "".join(f'<a class="also" href="{e("../" * depth + at[k])}">{label}</a>' for k, label in
                   (("report", "problems"), ("explore", "charts"), ("documentation", "documentation")) if k != here and k in at)


def found_in(table: str, column: str) -> list[tuple[str, str]]:
    """(address, what it says): what the report beside this page says about a column."""
    return _together.get().columns.get((table, column), [])


def when(d: dict) -> str:
    return (d.get("generated_at") or "?").replace("T", " ").replace("+00:00", " UTC")


def meta_line(d: dict) -> str:
    """What was read, how much of it, and when."""
    s, src = d["summary"], d["source"]
    return " \u00b7 ".join([src.get("server") or SOURCES.get(src["kind"], src["kind"]), n_of(s["tables"], "table"),
                            n_of(s["rows"], "row"), f"generated {when(d)}", f"relational-profiler {d['tool']['version']}"])


def tips_html(d: dict) -> str:
    """At most two tips that fit the data; nothing with --no-tips."""
    found = tips(d)
    return '<div class="tips">' + "".join(
        f'<p class="tip"><span class="tlabel">Tip</span>{e(x["text"])} <a href="{e(x["url"])}" rel="noopener">'
        f'Learn more</a></p>' for x in found) + "</div>" if found else ""


def page(d: dict, what: str, body: str, *, nav=(), js: str = "", css: str = "", title: str | None = None,
         heading: str | None = None, meta: str | None = None, above: str = "", shown: int = 0, depth: int = 0) -> str:
    """A whole HTML page. what: the kind of page, for its small title. nav: [(address, label)]. above: HTML over the
    heading (a way back to the index). shown: how many columns on the page show personal data. depth: see tabs()."""
    name, tool = d["source"]["name"] or "", d["tool"]
    notices = "".join(f'<p class="notice" role="status">{e(x)}.</p>' for x in d.get("notices") or [])
    if shown:
        notices += f'<p class="notice" role="status">{e(personal_notice(shown))}</p>'
    links = "".join(f'<a href="{e(to)}">{e(label)}</a>' for to, label in nav)
    return "\n".join([
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f'<meta name="generator" content="relational-profiler {e(tool["version"])}">',
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; "
        "script-src 'unsafe-inline'; img-src data:\">",
        f"<title>{e(title or name)} \u2013 relational-profiler {e(what)}</title>",
        f"<style>{CSS}{css}</style></head><body>",
        f'<header><div class="wrap"><div class="topline"><div class="eyebrow">relational-profiler {e(what)}</div>'
        f'<div class="credit">{LOGO_HTML}<span>relational-profiler \u00b7 by <a href="{e(REPORT_URL)}" '
        f'rel="noopener">{BRAND}</a></span></div></div>',
        f"{tabs(what, depth)}{above}<h1>{e(heading or name)}</h1>",
        f'<p class="meta">{e(meta_line(d) if meta is None else meta)}</p>',
        f'<nav class="toc">{links}</nav></div></header>',
        f'<main class="wrap">{notices}{body}</main>',
        '<footer><div class="wrap"><div>Made on this computer by '
        f'<a href="{e(tool["url"])}">relational-profiler</a> {e(tool["version"])}. '
        'Nothing was sent anywhere. This tool describes data; it does not generate, change or copy it.<br>'
        f'Made by <a href="{e(REPORT_URL)}" rel="noopener">{BRAND}</a>.</div>'
        + (f'<a class="cta" href="{e(COPY_URL)}" rel="noopener">{COPY_TEXT} \u2192</a>'
           if what == "report" and copy_link(d) else "") + "</div></footer>",
        f"<script>{js}</script>" if js else "",
        "</body></html>", ""])


CSS = """
:root{color-scheme:light dark;--bg:#f6f7f8;--surface:#fff;--text:#1c2126;--muted:#5f6b77;--border:#e1e4e8;--strong:#c9ced4;
--accent:#0e6c8a;--accent-soft:#e3f1f5;--ok:#23794a;--warn:#9a5a00;--warn-soft:#fdf3e2;--bad:#bf3326;
--bad-soft:#fbe9e7;--head:#eef2f5;--edge:#7d8996;--code:#f1f3f5}
@media (prefers-color-scheme:dark){:root{--bg:#131619;--surface:#1b1f23;--text:#e4e7ea;--muted:#9aa5b0;
--border:#2c3238;--strong:#414951;--accent:#5bb6d3;--accent-soft:#17313a;--ok:#5cc489;--warn:#e9a23b;
--warn-soft:#33270f;--bad:#ff7a6b;--bad-soft:#3a1d1a;--head:#232a30;--edge:#7f8b97;--code:#232a30}}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,
"Helvetica Neue",Arial,sans-serif}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12.5px}
code{background:var(--code);padding:1px 4px;border-radius:4px;white-space:pre-wrap;word-break:break-word}
.wrap{max-width:1240px;margin:0 auto;padding:0 24px}
header{background:var(--surface);border-bottom:1px solid var(--border)}
header .wrap{padding-top:22px;padding-bottom:0}
.eyebrow{font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.topline{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
.credit{font-size:12px;color:var(--muted);display:flex;align-items:center;gap:6px}
.credit .logo{flex:none}@media (prefers-color-scheme:dark){.credit .logo{filter:brightness(1.3)}}
a.docs{font-size:12px;font-weight:400;margin-left:8px;white-space:nowrap}
.tips{margin:14px 0 4px;display:grid;gap:8px}
.tip{margin:0;padding:10px 14px;border:1px solid var(--border);border-radius:8px;background:var(--surface);font-size:13px}
.tip .tlabel{font-weight:600;margin-right:6px}
h1{font-size:26px;margin:4px 0 2px;font-weight:650;word-break:break-word}
.meta{color:var(--muted);margin:0 0 14px}
nav.pages{display:flex;gap:6px;flex-wrap:wrap;margin:12px 0 10px}
nav.pages a{padding:5px 14px;border:1px solid var(--border);border-radius:999px;color:var(--text);font-weight:500}
nav.pages a:hover{border-color:var(--strong);text-decoration:none}
nav.pages a[aria-current]{background:var(--accent-soft);border-color:var(--accent);color:var(--accent);font-weight:600}
a.also{font-size:12px;margin-left:10px;white-space:nowrap}
nav.toc{display:flex;gap:4px;flex-wrap:wrap}
nav.toc a{padding:8px 12px;border-bottom:2px solid transparent;color:var(--muted);font-weight:500}
nav.toc a:hover{color:var(--text);border-bottom-color:var(--strong);text-decoration:none}
section{padding:8px 0 18px}
h2{font-size:19px;margin:26px 0 10px;font-weight:650}
h3{font-size:15px;margin:22px 0 6px;font-weight:600;display:inline-block}
.count{display:inline-block;min-width:22px;padding:0 6px;border-radius:10px;background:var(--head);
font-size:12px;text-align:center;color:var(--muted);margin-left:4px}
.lead{color:var(--muted);margin:4px 0 12px;max-width:880px}
.muted{color:var(--muted)}.small{font-size:12.5px}
.empty{color:var(--muted);font-style:italic}
.notice{margin:18px 0 0;padding:12px 16px;border:1px solid var(--warn);border-left-width:5px;border-radius:8px;
background:var(--warn-soft);font-weight:600}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(132px,1fr));gap:10px;margin-top:20px}
.tiles.wide{grid-template-columns:repeat(auto-fit,minmax(176px,1fr))}
.tiles.nine{grid-template-columns:repeat(auto-fit,minmax(max(132px,20% - 10px),1fr))}
.tile{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:12px}
.tile.bad{border-color:var(--bad);background:var(--bad-soft)}
.tile.warn{border-color:var(--warn);background:var(--warn-soft)}
.tlabel{font-size:11.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.02em;white-space:nowrap}
.tvalue{font-size:26px;font-weight:650;font-variant-numeric:tabular-nums;line-height:1.25}
.tile.bad .tvalue{color:var(--bad)}.tile.warn .tvalue{color:var(--warn)}.tile.ok .tvalue{color:var(--ok)}
.tsub{font-size:12.5px;color:var(--muted)}
ul.findings{list-style:none;padding:0;margin:0;background:var(--surface);border:1px solid var(--border);
border-radius:10px;overflow:hidden}
ul.findings li{display:flex;gap:12px;padding:9px 14px;border-top:1px solid var(--border);align-items:baseline}
ul.findings li:first-child{border-top:0}
@media screen{ul.findings li.rest{display:none}}@media print{ul.findings li.fold{display:none}}
.said,.total-sum strong,details.maybe summary span{white-space:pre-wrap}
.sev{flex:0 0 66px;font-size:11.5px;font-weight:600;text-transform:uppercase;letter-spacing:.04em}
li.problem .sev{color:var(--bad)}li.warning .sev{color:var(--warn)}li.note .sev{color:var(--muted)}
.legend{color:var(--muted);font-size:13px;display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center}
.lg{display:inline-block;width:28px;height:0;border-top:2px solid var(--edge);vertical-align:middle;margin-right:-8px}
.lg.dashed{border-top-style:dashed}.lg.red{border-top-color:var(--bad)}
.erd-wrap{background:var(--surface);border:1px solid var(--border);border-radius:10px;overflow:auto;max-height:78vh}
svg.erd{display:block;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12px}
svg.erd .box rect{fill:var(--surface);stroke:var(--strong)}
svg.erd .box .head{fill:var(--head);stroke:var(--strong)}
svg.erd .box:hover rect,svg.erd .box:hover .head{stroke:var(--accent)}
svg.erd .tname{font-weight:700;fill:var(--text);font-family:system-ui,"Segoe UI",sans-serif;font-size:13px}
svg.erd .trows{fill:var(--muted);font-size:11px}
svg.erd .col{fill:var(--text)}svg.erd .more{fill:var(--muted);font-style:italic;font-size:11px}
svg.erd .mark{fill:var(--accent);font-size:10.5px;font-weight:700}
svg.erd .edge path{stroke:var(--edge);stroke-width:1.4}
svg.erd .edge.inferred path{stroke-dasharray:6 4}
svg.erd .edge.bad path{stroke:var(--bad);stroke-width:2}
svg.erd .edge:hover path{stroke-width:3}
svg.erd .mk.ok path{stroke:var(--edge)}svg.erd .mk.bad path{stroke:var(--bad)}
svg.erd .edge-label{fill:var(--bad);font-size:11px;font-weight:600;paint-order:stroke;stroke:var(--surface);
stroke-width:4px}
[hidden]{display:none!important}
label.toggle{display:inline-flex;gap:6px;align-items:center;font-size:13px;cursor:pointer}
.erd-tools{display:flex;flex-wrap:wrap;gap:8px 18px;align-items:center;justify-content:space-between;
margin:0 0 8px}
.zoom{display:inline-flex;gap:4px;align-items:center;margin-left:auto}
.zoom button{padding:3px 10px;border:1px solid var(--strong);border-radius:6px;background:var(--surface);
color:var(--text);cursor:pointer;font:inherit;font-size:12.5px;min-width:30px}
.zoom button:hover{border-color:var(--accent)}
#erd-scale{min-width:44px;text-align:right}
.mermaid-src{margin-top:10px}
.mermaid-src summary{cursor:pointer;color:var(--muted)}
.mermaid-src pre{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:12px;
overflow:auto;max-height:360px}
button.copy{float:right;margin:6px 0;padding:4px 12px;border:1px solid var(--strong);border-radius:6px;
background:var(--surface);color:var(--text);cursor:pointer}
.link-head,details.link>summary{display:grid;grid-template-columns:minmax(280px,3.2fr) 120px 64px 80px 100px 150px;
gap:10px;align-items:center;padding:8px 14px}
.link-head{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em;padding-bottom:4px}
details.link{background:var(--surface);border:1px solid var(--border);border-radius:8px;margin-bottom:6px}
details.link>summary{cursor:pointer;list-style:none}
details.link>summary::-webkit-details-marker{display:none}
details.link>summary:hover{background:var(--head);border-radius:8px}
details.link[open]>summary{border-bottom:1px solid var(--border)}
details.link.rejected,details.link.possible{opacity:.92}
.lc{word-break:break-word}.arrow{color:var(--muted);padding:0 2px}
.num{text-align:right;font-variant-numeric:tabular-nums}
.link-body{padding:10px 16px 14px}
p.note{margin:0 0 8px;color:var(--warn)}
.parts{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:4px 24px;margin-bottom:8px}
.parts>div{display:grid;grid-template-columns:1fr 90px 40px;gap:8px;align-items:center}
.plabel{font-size:13px}
.meter{display:inline-block;width:90px;height:7px;background:var(--head);border-radius:4px;overflow:hidden;
vertical-align:middle}
.meter>span{display:block;height:100%;background:var(--accent)}
ul.evidence,ul.facts{margin:6px 0;padding-left:18px}
ul.evidence li,ul.facts li{margin:2px 0}
.samples{margin:6px 0 0}
.chip{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:500;border:1px solid}
.chip.declared,.chip.configured{color:var(--accent);border-color:var(--accent)}
.chip.inferred{color:var(--ok);border-color:var(--ok)}
.chip.possible{color:var(--warn);border-color:var(--warn)}
.chip.rejected{color:var(--muted);border-color:var(--strong)}
.bad-text{color:var(--bad);font-weight:600}.ok-text{color:var(--ok)}.warn-text{color:var(--warn)}
details.rejected-block>summary{cursor:pointer}
.link-head.rej,details.link.rejected>summary{grid-template-columns:minmax(200px,1.1fr) 2.3fr 1.5fr}
.why{color:var(--warn);font-size:13px}
.fix{margin-top:10px;padding-top:8px;border-top:1px dashed var(--border)}
.fix h4{margin:0 0 2px;font-size:13.5px}
.fix p{margin:2px 0 6px}
.sql{position:relative}
.sql pre{background:var(--code);border-radius:8px;padding:10px 12px;margin:4px 0 0;overflow:auto;white-space:pre}
.sql button.copy{position:absolute;right:8px;top:6px;margin:0}
a.go{font-size:12.5px;white-space:nowrap;margin-left:6px}
ul.explain{margin:2px 0 8px;padding-left:18px}ul.explain li{margin:3px 0}
h4.sub{font-size:13.5px;margin:12px 0 4px}
.card.dvf{margin-top:14px}.dvf-cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:4px 28px}
.dvf-cols h4{margin:8px 0 0;font-size:13.5px}.dvf-cols p{margin:0}
.card.baseline{margin-top:14px}.card.baseline.bad{border-left:4px solid var(--bad)}
.card.baseline.ok{border-left:4px solid var(--ok)}
.card{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:12px 16px;margin-bottom:12px}
.card.warn{border-left:4px solid var(--warn)}
.card.bad{border-left:4px solid var(--bad)}
.total-head{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}
.total-sum{margin:8px 0 4px}
table.grid{border-collapse:collapse;width:100%;background:var(--surface)}
table.grid th{text-align:left;font-size:12px;color:var(--muted);font-weight:600;text-transform:uppercase;
letter-spacing:.03em;padding:8px 10px;border-bottom:1px solid var(--strong);white-space:nowrap}
table.grid td{padding:7px 10px;border-bottom:1px solid var(--border);vertical-align:top}
table.grid tr:last-child td{border-bottom:0}
table.grid th.num{text-align:right}
table.small{width:auto;min-width:min(640px,100%);margin-top:6px}table.small code{word-break:normal;overflow-wrap:break-word}
table.small.same,table.small.where{min-width:0}table.small.keys{min-width:0;width:420px}
table.same tbody+tbody .how td{border-top:1px solid var(--strong)}table.same .how td{padding-top:12px}
.filter{margin:0 0 10px}
.filter input,.filter select{width:100%;max-width:380px;padding:7px 10px;border:1px solid var(--strong);border-radius:6px;
background:var(--surface);color:var(--text);font:inherit}
.find{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-top:12px;scroll-margin-top:10px}
.filter.find input,.filter.find select{width:auto;max-width:240px;padding:4px 8px;font-size:13px}
button.topic{padding:4px 11px;border:1px solid var(--strong);border-radius:14px;background:var(--surface);color:var(--text);
cursor:pointer;font:inherit;font-size:13px}
button.topic span{color:var(--muted)}button.topic:hover{border-color:var(--accent)}
button.topic.on{border-color:var(--accent);background:var(--accent-soft)}
table.where{border:1px solid var(--border);border-radius:10px;margin:0 0 6px}
table.where td{padding:3px 10px}table.where td:first-child{font-weight:600}
table.where button{min-width:34px;padding:1px 8px;border:1px solid transparent;border-radius:6px;background:var(--head);color:var(--text);
cursor:pointer;font:inherit;font-size:13px;font-variant-numeric:tabular-nums}
table.where button:hover{border-color:currentColor}
table.where .warning{background:var(--warn-soft);color:var(--warn)}table.where .problem{background:var(--bad-soft);color:var(--bad)}
details.maybe>summary{cursor:pointer}details.maybe summary span{margin-left:8px}
details.table{background:var(--surface);border:1px solid var(--border);border-radius:10px;margin-bottom:10px}
details.table>summary{display:flex;gap:16px;flex-wrap:wrap;align-items:baseline;padding:11px 16px;cursor:pointer}
details.table[open]>summary{border-bottom:1px solid var(--border)}
details.table .tname{font-weight:650;font-size:15px}
details.table>p{margin:8px 16px}
.scroll{overflow-x:auto}
table.cols{table-layout:fixed;min-width:960px}
table.cols td{overflow-wrap:anywhere}
table.cols td:first-child{overflow-wrap:normal;word-break:break-word}
.cname{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12.5px;font-weight:600}
.mark{display:inline-block;font-size:10.5px;font-weight:700;padding:0 5px;border-radius:4px;margin-left:3px;
border:1px solid var(--strong);color:var(--muted)}
.mark.pk{color:var(--accent);border-color:var(--accent)}.mark.fk{color:var(--ok);border-color:var(--ok)}
.mark.uk{font-weight:500}
.info{color:var(--muted);cursor:help}
td.top{font-size:12.5px;max-width:260px}
.cwarn{color:var(--warn);font-size:12.5px}
.sp{color:var(--warn)}
svg.spark{max-width:100%;height:auto}
svg.spark rect{fill:var(--accent);opacity:.8}
svg.spark rect:hover{opacity:1}
footer{border-top:1px solid var(--border);margin-top:28px;background:var(--surface)}
footer .wrap{padding:18px 24px 28px;display:flex;flex-wrap:wrap;gap:10px 28px;justify-content:space-between;
align-items:center;color:var(--muted);font-size:13px}
footer .cta{font-weight:600}
@media (max-width:760px){.link-head{display:none}details.link>summary{grid-template-columns:1fr 1fr 1fr}
.lc{grid-column:1/-1}}
@media print{nav.toc,.filter,button.copy{display:none}details{break-inside:avoid}}
"""

ZOOM = ('<span class="zoom" role="group" aria-label="Zoom the diagram">'
        '<button type="button" data-zoom="fit">Fit to width</button>'
        '<button type="button" data-zoom="out" aria-label="Zoom out">\u2212</button>'
        '<button type="button" data-zoom="in" aria-label="Zoom in">+</button>'
        '<button type="button" data-zoom="1">100%</button>'
        '<span class="muted small" id="erd-scale"></span></span>')

# for the .erd-wrap in the section with id "diagram"
ZOOM_JS = """
var zoom=1,fit=false;
function shown(){var w=[].slice.call(document.querySelectorAll('#diagram .erd-wrap')).filter(function(x){
return !x.hidden});return w.length?w[0]:null}
function applyZoom(){var wrap=shown();if(!wrap)return;var s=wrap.querySelector('svg.erd');if(!s)return;
var w=+s.getAttribute('width'),h=+s.getAttribute('height');var z=zoom;
if(fit){z=Math.min(1,(wrap.clientWidth-2)/w)}z=Math.max(0.2,Math.min(3,z));zoom=z;
s.style.width=(w*z)+'px';s.style.height=(h*z)+'px';var l=document.getElementById('erd-scale');
if(l)l.textContent=Math.round(z*100)+'%'}
document.querySelectorAll('.zoom button').forEach(function(b){b.addEventListener('click',function(){
var k=b.dataset.zoom;fit=(k==='fit');if(k==='in')zoom*=1.25;else if(k==='out')zoom/=1.25;else if(k==='1')zoom=1;
applyZoom()})});
(function(){var wrap=shown();if(!wrap)return;var s=wrap.querySelector('svg.erd');
if(s&&+s.getAttribute('width')>wrap.clientWidth)fit=true;applyZoom()})();
window.addEventListener('resize',function(){if(fit)applyZoom()});
"""
