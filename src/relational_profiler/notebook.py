"""How a result looks in a Jupyter notebook: a compact summary as the last line of a cell, and show() for the whole page.

The summary has inline styles only and takes the text colour of the notebook, so it changes nothing around it and can be
read in a light and in a dark theme. The whole page sits in a frame of its own (sandboxed: it reaches nothing outside).
"""

from __future__ import annotations

import html
import json
import re

from .brand import BRAND, REPORT_URL
from .progress import in_notebook
from .util import n_of

e = html.escape
MAX_ITEMS = 6
LINE = "1px solid rgba(128,128,128,.4)"
TONES = {"bad": "#cf4436", "warn": "#c98a1b", "ok": "#2f9e60", "": "rgba(128,128,128,.4)"}


class Shown:
    """What Profile, Explore and Docs share: how they appear in a notebook and in plain Python."""

    def _summary(self) -> dict:
        """title, meta, tiles [(label, value, small text, tone)], items [(label, text)], hint."""
        raise NotImplementedError

    def _page(self) -> str:
        """The page that show() puts into the notebook."""
        raise NotImplementedError

    def _repr_html_(self) -> str:
        return summary_html(**self._summary())

    def show(self, height: int = 720) -> None:
        """Show the whole page inside the notebook. Outside of a notebook, write it to a file instead."""
        if not in_notebook():
            print("show() works in a Jupyter notebook. Elsewhere, write the page to a file and open that.")
            return
        from IPython.display import display

        display({"text/html": frame(self._page(), height), "text/plain": repr(self)}, raw=True)


def summary_html(title: str, meta: str, tiles: list[tuple], items: list[tuple[str, str]], hint: str) -> str:
    boxes = "".join(
        f'<div style="border:{LINE};border-left:4px solid {TONES[tone]};border-radius:6px;padding:5px 12px 6px;min-width:96px">'
        f'<div style="font-size:11.5px;opacity:.75;white-space:nowrap">{e(label)}</div>'
        f'<div style="font-size:19px;font-weight:600;line-height:1.3">{value}</div>'
        f'<div style="font-size:11.5px;opacity:.75">{e(small)}</div></div>' for label, value, small, tone in tiles)
    rows = "".join(f'<div style="padding:4px 0;border-top:{LINE}"><b style="display:inline-block;min-width:66px;font-size:12px">'
                   f'{e(label)}</b> {e(text)}</div>' for label, text in items[:MAX_ITEMS])
    if len(items) > MAX_ITEMS:
        rows += f'<div style="padding:4px 0;border-top:{LINE};opacity:.75">and {len(items) - MAX_ITEMS} more</div>'
    return (f'<div style="font:13px/1.45 system-ui,\'Segoe UI\',sans-serif;max-width:1000px;padding:4px 0;color:inherit">'
            f'<div style="font-size:16px;font-weight:600">{e(title)}</div><div style="opacity:.75;margin-bottom:8px">{e(meta)}</div>'
            f'<div style="display:flex;flex-wrap:wrap;gap:8px">{boxes}</div>'
            + (f'<div style="margin-top:10px">{rows}</div>' if rows else "") +
            f'<div style="margin-top:8px;font-size:12px;opacity:.75">{hint} \u00b7 relational-profiler by <a href="{e(REPORT_URL)}" '
            f'target="_blank" rel="noopener" style="color:inherit;text-decoration:underline">{BRAND}</a></div></div>')


# In a page that is given as text, the browser takes "#part" for an address of the notebook. So the page follows such links
# itself, opens others in a new tab, and asks the frame around it for another page of the documentation.
INSIDE_JS = """
document.addEventListener('click',function(ev){var a=ev.target.closest&&ev.target.closest('a[href]');if(!a)return;
var to=a.getAttribute('href');if(/^https?:/.test(to)){a.setAttribute('target','_blank');return}ev.preventDefault();
if(to.charAt(0)==='#')go(to.slice(1));else parent.postMessage({page:to},'*')});
function go(id){var el=document.getElementById(id)||document.getElementById(decodeURIComponent(id));if(el)el.scrollIntoView()}
"""


def _with_links(page: str) -> str:
    before, end, after = page.rpartition("</body></html>")
    return f"{before}<script>{INSIDE_JS}</script>{end}{after}"


def frame(page: str, height: int) -> str:
    return (f'<iframe srcdoc="{e(_with_links(page))}" sandbox="allow-scripts allow-popups allow-popups-to-escape-sandbox" '
            f'title="relational-profiler" style="display:block;box-sizing:border-box;width:100%;height:{int(height)}px;border:{LINE};border-radius:8px"></iframe>')


def book(pages: dict[str, str]) -> str:
    """Several pages that link to each other as one: {address: page}, the first one is shown first."""
    style = re.search(r"<style>.*?</style>", next(iter(pages.values())), re.S).group(0)  # the same in every page
    short = {k: _with_links(p.replace(style, "@style@")) for k, p in pages.items()}
    data = json.dumps([short, style], ensure_ascii=False).replace("<", "\\u003c")
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Documentation</title>
<style>html,body,iframe{{margin:0;width:100%;height:100%;border:0;display:block;overflow:hidden}}</style></head>
<body><iframe id="view" title="page"></iframe><script>
(function(){{var all={data},pages=all[0],view=document.getElementById('view'),here;
function open(name,part){{if(!pages[name])return;here=name;view.srcdoc=pages[name].replace('@style@',function(){{return all[1]}})
.replace('</body></html>',function(){{return part?'<script>go('+JSON.stringify(part).replace(/</g,'\\\\u003c')+')</'+'script></body></html>':'</body></html>'}})}}
window.addEventListener('message',function(ev){{if(ev.source!==view.contentWindow||!ev.data||!ev.data.page)return;
var to=new URL(ev.data.page,'http://docs/'+here);open(decodeURIComponent(to.pathname.slice(1)),to.hash.slice(1))}});
open({json.dumps(next(iter(pages)))},'')}})();
</script></body></html>"""


def counted(*parts: tuple[int, str]) -> str:
    """`7 tables, 1,011 rows, 7 links`."""
    return ", ".join(n_of(n, noun) for n, noun in parts)
