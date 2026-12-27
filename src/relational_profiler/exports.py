"""Exports from the result dict: DBML (for dbdiagram.io and other DBML tools) and a Markdown data dictionary.

Both describe what was found. Links found in the data (not declared) are marked as such, and possible links are
written as comments, so nothing guessed is presented as declared."""

from __future__ import annotations

import re

from .util import column_type, n_of, not_shown, personal_label, personal_notice
from .health import NO_ROWS
from .keys import ACCEPTED_STATUSES

_PLAIN_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PLAIN_TYPE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\([0-9, ]*\))?$")


def key_columns(t: dict) -> list[str]:
    if t.get("composite_key"):
        return list(t["composite_key"]["columns"])
    if t.get("primary_key"):
        return [t["primary_key"]["column"]]
    return []


def key_origin(t: dict) -> str | None:
    if t.get("composite_key"):
        return t["composite_key"].get("origin") or "inferred"
    if t.get("primary_key"):
        return t["primary_key"]["origin"]
    return None


def key_found(t: dict) -> str:
    """Where a key that nothing declares was found."""
    return "found in the rows that were read" if t.get("sample") else "found in the data"


def link_columns(l: dict, side: str) -> list[str]:
    return l[side].get("columns") or [l[side]["column"]]


# ------------------------------------------------------------------ DBML

def _dn(name: str) -> str:
    return name if _PLAIN_NAME.match(name) else '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _dtype(c: dict) -> str:
    t = (c.get("declared_type") or c["type"] or "text").strip()
    return t if _PLAIN_TYPE.match(t) else '"' + t.replace('"', "'") + '"'


def _dnote(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'").replace("\n", " ") + "'"


def _dref_side(table: str, cols: list[str]) -> str:
    if len(cols) == 1:
        return f"{_dn(table)}.{_dn(cols[0])}"
    return f"{_dn(table)}.({', '.join(_dn(c) for c in cols)})"


def dbml(data: dict) -> str:
    src = data["source"]
    out = [f"// {src['name']}: tables, keys and links found by relational-profiler {data['tool']['version']}",
           "// Links marked 'found in the data' were not declared anywhere; check them before relying on them.",
           *[f"// {x}." for x in data.get("notices") or []], ""]
    for t in data["tables"]:
        key = key_columns(t)
        note = f"{n_of(t['rows'], 'row')}" + (f" (from {t['source']})" if t.get("source") else "")
        if key and key_origin(t) == "inferred":
            note += f"; the key was {key_found(t)}, not declared"
        out.append(f"Table {_dn(t['name'])} [note: {_dnote(note)}] {{")
        for c in t["columns"]:
            settings = []
            if len(key) == 1 and c["name"] == key[0]:
                settings.append("pk")
            if c.get("nulls") == 0 and t["rows"] > 0:
                settings.append("not null")
            bits = []
            if label := personal_label(c):
                bits.append(label)
            if c.get("read_as_text_reason"):
                bits.append(f"read as text: {c['read_as_text_reason']}")
            if bits:
                settings.append(f"note: {_dnote('; '.join(bits))}")
            row = f"  {_dn(c['name'])} {_dtype(c)}"
            if settings:
                row += f" [{', '.join(settings)}]"
            out.append(row)
        if len(key) > 1:
            out += ["", "  indexes {", f"    ({', '.join(_dn(c) for c in key)}) [pk]", "  }"]
        out += ["}", ""]
    for l in data["links"]:
        if l["status"] not in ACCEPTED_STATUSES and l["status"] != "possible":
            continue
        h = l.get("health") or {}
        rel = "-" if h.get("cardinality") == "1:1" else ">"
        ref = f"Ref: {_dref_side(l['child']['table'], link_columns(l, 'child'))} {rel} " \
              f"{_dref_side(l['parent']['table'], link_columns(l, 'parent'))}"
        orphans = (h.get("orphans") or {}).get("rows") or 0
        about = {"declared": "declared", "configured": "from the links file",
                 "inferred": f"found in the data (score {l['score']:.2f})" if l.get("score") is not None
                 else "found in the data",
                 "possible": "possible: not accepted, check by hand"}[l["status"]]
        if (h.get("orphans") or {}).get("not_checked_reason") == NO_ROWS:
            about += "; orphans not checked: no rows"
        if orphans:
            about += f"; {n_of(orphans, 'orphan row')}"
        out.append(f"// {about}")
        out.append(("// " if l["status"] == "possible" else "") + ref)
    return "\n".join(out).rstrip() + "\n"


# ------------------------------------------------------------------ Markdown data dictionary

def _md(text) -> str:
    s = "" if text is None else str(text)
    return s.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").replace("<", "&lt;").replace(">", "&gt;")


def _num(x) -> str:
    if isinstance(x, float):
        return f"{x:,.4g}" if abs(x) < 1e15 else f"{x:.4g}"
    if isinstance(x, int):
        return f"{x:,}"
    return str(x)


def _code(value) -> str:
    """A value as inline code in a table cell (pipes escaped; backticks would end the code span)."""
    s = str(value)[:40].replace("`", "'").replace("\n", " ").replace("|", "\\|")
    return f"`{s}`" if s.strip() else "(blank)"


def _values(c: dict) -> str:
    """The Values cell, already escaped for a Markdown table."""
    if why := not_shown(c):
        return f"({why})"
    if c.get("kind") in ("integer", "decimal", "date", "timestamp") and c.get("min") is not None:
        lo, hi = c["min"], c["max"]
        return _md(_num(lo) if lo == hi else f"{_num(lo)} to {_num(hi)}")
    tops = [v for v in c.get("top_values") or [] if v.get("value") is not None][:3]
    if tops:
        return ", ".join(_code(v["value"]) for v in tops)
    return ""


def data_dictionary(data: dict) -> str:
    src = data["source"]
    s = data["summary"]
    refs_out: dict[tuple[str, str], list[str]] = {}
    refs_in: dict[str, list[str]] = {}
    for l in data["links"]:
        if l["status"] not in ACCEPTED_STATUSES:
            continue
        cc, pc = link_columns(l, "child"), link_columns(l, "parent")
        how = "declared" if l["status"] in ("declared", "configured") else "found in the data"
        target = f"{l['parent']['table']}.{', '.join(pc)}"
        for c in cc:
            refs_out.setdefault((l["child"]["table"], c), []).append(f"links to {target} ({how})")
        refs_in.setdefault(l["parent"]["table"], []).append(f"{l['child']['table']}.{', '.join(cc)}")
    out = [f"# Data dictionary: {_md(src['name'])}", "",
           f"{n_of(s['tables'], 'table')}, {n_of(s['columns'], 'column')}, {n_of(s['rows'], 'row')}. Written by relational-profiler "
           f"{data['tool']['version']} on {data['generated_at'][:10]} from what is in the data; keys and links that "
           f"were not declared are marked \"found in the data\".", ""]
    for note in data.get("notices") or []:
        out += [f"**{note}.**", ""]
    if shown := personal_notice(s.get("personal_data_shown", 0)):
        out += [f"**{shown}**", ""]
    if data["tables"]:
        out += ["| Table | Rows | Key | Columns |", "|---|---:|---|---:|"]
        for t in data["tables"]:
            key = key_columns(t)
            out.append(f"| [{_md(t['name'])}](#{_anchor(t['name'])}) | {t['rows']:,} | "
                       f"{_md(', '.join(key)) or '-'} | {t['column_count']} |")
        out.append("")
    for t in data["tables"]:
        key = key_columns(t)
        out += [f"## {_md(t['name'])}", ""]
        facts = [f"{n_of(t['rows'], 'row')}", f"from {_md(t['source'])}"]
        if key:
            facts.append(f"key: {_md(', '.join(key))}" + (f" ({key_found(t)})" if key_origin(t) == "inferred"
                                                         else " (declared)"))
        else:
            facts.append("no key found")
        if t.get("sample"):
            facts.append(f"sampled: {n_of(t['sample']['rows_read'], 'row')} read")
        out += ["; ".join(facts) + ".", ""]
        if refs_in.get(t["name"]):
            out += ["Referenced by: " + ", ".join(_md(x) for x in sorted(set(refs_in[t["name"]]))) + ".", ""]
        out += ["| Column | Type | Empty | Different | Values | Notes |", "|---|---|---:|---:|---|---|"]
        for c in t["columns"]:
            notes = []
            if c["name"] in key:
                notes.append("key")
            notes += refs_out.get((t["name"], c["name"]), [])
            if label := personal_label(c):
                notes.append(label)
            if c.get("read_as_text_reason"):
                notes.append(f"read as text: {c['read_as_text_reason']}")
            notes += c.get("warnings") or []
            distinct = "-" if t["rows"] == 0 else _num(c.get("distinct") or 0)
            share = c.get("null_share") or 0
            empty = "-" if t["rows"] == 0 else ("0" if not share else "<1%" if share < 0.01 else f"{share * 100:.0f}%")
            typ = column_type(c)
            if c.get("declared_type") and c["declared_type"].lower() != typ.lower():
                typ += f" ({c['declared_type']})"
            out.append(f"| {_md(c['name'])} | {_md(typ)} | {empty} | {distinct} | "
                       f"{_values(c)} | {_md('; '.join(notes))} |")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def _anchor(name: str) -> str:
    """GitHub's heading anchor: lower case, spaces to hyphens, most punctuation dropped."""
    return re.sub(r"[^\w\- ]", "", name.lower()).replace(" ", "-")
