"""The documentation as Markdown: README.md with a Mermaid diagram, and one file per table, for GitHub and GitLab."""

from __future__ import annotations

import re
from pathlib import PurePath
from urllib.parse import quote

from .brand import BRAND, MARKDOWN_URL
from .dbdocs_html import about, accepted_links, column_about, example_values, known_rules, made_from, personal_shown
from .descriptions import Descriptions
from .erd import LINK_ORIGIN, mermaid
from .exports import key_columns, key_found, key_origin, link_columns
from .util import column_type, is_personal, n_of, not_shown, personal_notice

MARKER = "<!-- Written by relational-profiler. The next run replaces this file; write your own texts in {texts}. -->"
# GitHub draws no Mermaid diagram above these sizes
MAX_DIAGRAM_CHARS, MAX_DIAGRAM_LINKS = 48_000, 480


def index_page(d: dict, texts: Descriptions, files: dict[str, str]) -> str:
    s, links = d["summary"], accepted_links(d)
    pages = {t: "tables/" + quote(f) for t, f in files.items()}
    declared = [l for l in links if l["status"] != "inferred"]
    found = [l for l in links if l["status"] == "inferred"]
    out = [_marker(texts), f"# {_text(d['source']['name'])}", _notice(sum(personal_shown(d, t) for t in d["tables"])), _paragraphs(texts.about),
           f"{n_of(s['tables'], 'table')}, {n_of(s['columns'], 'column')}. {n_of(len(declared), 'declared link')}, {len(found)} found in the data.",
           *(_text(x) for x in made_from(d)), *_to_do(d, texts), "## Tables",
           _table(("Table", "Description", "Key", "Columns", "Points to", "Used by"), [
               (f"[{_text(t['name'])}]({pages[t['name']]})", _text(about(t, texts)), _key(t), str(t["column_count"]),
                _names({l["parent"]["table"] for l in links if l["child"]["table"] == t["name"]}, pages),
                _names({l["child"]["table"] for l in links if l["parent"]["table"] == t["name"]}, pages))
               for t in sorted(d["tables"], key=lambda t: t["name"].casefold())], right=(3,))]
    if links:
        out += ["## Diagram", _diagram(d, len(links)), "## Links",
                *_link_list("Declared", "Written in the database, the schema or the links file.", declared, pages),
                *_link_list("Found in the data", "Nothing declares them: the values and the names fit. Check one before you rely on it.",
                            found, pages)]
    return _join(out + [f"<sub>[relational-profiler by {BRAND}]({MARKDOWN_URL})</sub>"])


def table_page(d: dict, t: dict, texts: Descriptions, files: dict[str, str]) -> str:
    name, links = t["name"], accepted_links(d)
    pages = {n: quote(f) for n, f in files.items()}
    out_links, into = ([l for l in links if l[side]["table"] == name] for side in ("child", "parent"))
    possible = [l for l in d["links"] if l["status"] == "possible" and name in (l["child"]["table"], l["parent"]["table"])]
    out = [_marker(texts), "[\u2190 All tables](../README.md)", f"# {_text(name)}", _notice(personal_shown(d, t)),
           _paragraphs(about(t, texts)) or "*No description yet.*",
           f"**Key:** {_key(t)}" if key_columns(t) else "No key: nothing declares one" + (", and no column tells the rows apart." if t["rows"] else "."),
           "## Columns", _columns(d, t, texts, out_links, pages)]
    if out_links or into or possible:
        out += ["## Links", *_link_list("Points to", "The row in the other table that belongs to a row of this one.", out_links, pages),
                *_link_list("Used by", "Tables whose rows point to this one.", into, pages),
                *_link_list("Possible", "Not confirmed: some values fit, but not enough speaks for them.", possible, pages)]
    own, found = known_rules(d, name)
    if own or found:
        out.append("## Checks and rules")
    if own:
        out += ["### Your checks", "\n".join(
            "- " + ("" if label is None else f"**{_text(label)}**: ") + _text(rule) + (f" (where {_code(where)})" if where else "")
            for label, rule, where in own)]
    if found:
        out += ["### Found in the data", "Nothing declares them: this is how the data behaves.",
                "\n".join(f"- {_text(rule)}" + (" (with exceptions)" if broken else "") for rule, broken in found)]
    return _join(out)


# ------------------------------------------------------------------ parts

def _marker(texts: Descriptions) -> str:
    return MARKER.format(texts=re.sub(r"[^\w. ()-]|--", "_", PurePath(texts.path).name))


def _notice(shown: int) -> str:
    return f"> **{personal_notice(shown)}**" if shown else ""


def _to_do(d: dict, texts: Descriptions) -> list[str]:
    out, file = [], _code(PurePath(texts.path).name)
    if not any(about(t, texts) for t in d["tables"]):
        out.append(f"No table has a description yet. Write yours in {file} and run the command again.")
    if texts.unknown:
        out.append(f"Described in {file}, but no longer in the database: " + ", ".join(_code(x) for x in texts.unknown[:20])
                   + (", \u2026" if len(texts.unknown) > 20 else ""))
    return out + ([_text(texts.problem)] if texts.problem else [])


def _key(t: dict) -> str:
    key = key_columns(t)
    return ", ".join(_code(c) for c in key) + (f" ({key_found(t)})" if key and key_origin(t) == "inferred" else "")


def _names(names: set[str], pages: dict[str, str]) -> str:
    return ", ".join(f"[{_text(n)}]({pages[n]})" for n in sorted(names))


def _diagram(d: dict, links: int) -> str:
    """The diagram with the columns of every table; without them, or not at all, when GitHub could not draw it."""
    for columns in (True, False):
        text = mermaid(d, structure=True, columns=columns)
        if links <= MAX_DIAGRAM_LINKS and len(text) <= MAX_DIAGRAM_CHARS:
            return f"```mermaid\n{text}```" + ("" if columns else "\n\nThe columns are left out here, because there are many tables.")
    return "Too many tables to draw here. The HTML pages (`--format html`) have the whole diagram."


def _side(l: dict, side: str, pages: dict[str, str]) -> str:
    return f"[{_text(l[side]['table'])}]({pages[l[side]['table']]}).{_code(', '.join(link_columns(l, side)))}"


def _link_list(title: str, what: str, links: list[dict], pages: dict[str, str]) -> list[str]:
    return [f"### {title}", what, _table(("From", "To", "Where from"), [
        (_side(l, "child", pages), _side(l, "parent", pages), LINK_ORIGIN[l["status"]]) for l in links])] if links else []


def _columns(d: dict, t: dict, texts: Descriptions, links: list[dict], pages: dict[str, str]) -> str:
    """The same columns as on the HTML page: Required and Default only when the source declares such things."""
    required = any(c.get("nullable") is not None for c in t["columns"])
    defaults = any(c.get("default") is not None for c in t["columns"])
    values = d["settings"]["include_values"] and t["rows"]
    rows = []
    for c in t["columns"]:
        own = [l for l in links if c["name"] in link_columns(l, "child")]
        what = [_text(column_about(t, c, texts))] if column_about(t, c, texts) else []
        what += [f"\u2192 [{_text(l['parent']['table'])}]({pages[l['parent']['table']]})."
                 f"{_code(link_columns(l, 'parent')[link_columns(l, 'child').index(c['name'])])} ({LINK_ORIGIN[l['status']]})" for l in own]
        if c.get("personal_data"):
            what.append(f"Possible personal data: {_text(c['personal_data']['label'])}" if is_personal(c) else "Password or key: its values are never shown")
        row = [_code(c["name"]) + (" **PK**" if c["name"] in key_columns(t) else "") + (" **FK**" if own else ""),
               _text(c.get("declared_type") or column_type(c))]
        if required:
            row.append({False: "yes", True: "no"}.get(c.get("nullable"), ""))
        if defaults:
            row.append(_code(c["default"]) if c.get("default") is not None else "")
        row.append("<br>".join(what))
        if values:
            why, (word, shown) = not_shown(c), example_values(c)
            row.append(f"*{why}*" if why else word.join(_code(x) for x in shown))
        rows.append(row)
    return _table(["Column", "Type"] + ["Required"] * required + ["Default"] * defaults + ["Description"] + ["Examples"] * bool(values), rows)


# ------------------------------------------------------------------ Markdown

def _join(blocks: list[str]) -> str:
    return "\n\n".join(b for b in blocks if b) + "\n"


def _table(heads, rows, right=()) -> str:
    def line(cells):
        return "| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |"
    return "\n".join([line(heads), "|" + "|".join("---:" if i in right else "---" for i in range(len(heads))) + "|", *map(line, rows)])


def _text(s) -> str:
    """Text that shows as it is written, on one line: nothing in it is taken for Markdown or HTML."""
    s = re.sub(r"\s*\n\s*", "\n", str(s).strip())
    s = re.sub(r"([\\`*\[\]~]|(?<!\w)_|_(?!\w))", r"\\\1", s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    return s.replace("\n", "<br>")


def _paragraphs(s: str) -> str:
    """The lines of a longer text as paragraphs. A line that starts like a heading or a list is still just text."""
    lines = [re.sub(r"^(#|[-+]|\d+(?=[.)]))", lambda m: m[0] + "&#8203;" if m[0].isdigit() else "\\" + m[0], _text(x)) for x in s.split("\n")]
    return "\n\n".join(x for x in lines if x)


def _code(s) -> str:
    """A name or a value as code."""
    s = re.sub(r"\s", " ", str(s))
    ticks = "`" * (max((len(x) for x in re.findall("`+", s)), default=0) + 1)
    return f"{ticks} {s} {ticks}" if "`" in s else f"{ticks}{s}{ticks}" if s.strip() else "(blank)"
