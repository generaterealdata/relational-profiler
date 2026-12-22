"""ER diagrams from the result dict: Mermaid text (for .mmd files and GitHub) and an SVG drawn here (for the
HTML report, so the report opens offline without bundling a diagram library)."""

from __future__ import annotations

import html
import math
import re

from .util import column_type, n_of
from .health import NO_ROWS
from .keys import ACCEPTED_STATUSES

MERMAID_MAX_COLUMNS = 12
MIN_PER_COLUMN = 8
SVG_MAX_ROWS = 7
LINK_ORIGIN = {"declared": "declared by the source", "configured": "from the links file", "inferred": "found in the data",
               "possible": "possible, not confirmed"}
SVG_MAX_ROWS_STRUCTURE = 14  # with no rows to show anything about, the boxes hold more columns, with their types


def _accepted(data: dict) -> list[dict]:
    return [l for l in data["links"] if l["status"] in ACCEPTED_STATUSES]


def _key_columns(data: dict) -> dict[str, dict[str, set[str]]]:
    """{table: {column: {"PK", "FK"}}}"""
    out: dict[str, dict[str, set[str]]] = {t["name"]: {} for t in data["tables"]}
    for t in data["tables"]:
        if t["primary_key"]:
            out[t["name"]].setdefault(t["primary_key"]["column"], set()).add("PK")
        for c in (t.get("composite_key") or {}).get("columns") or []:  # every column of a key of several columns
            out[t["name"]].setdefault(c, set()).add("PK")
    for l in _accepted(data):
        for c in l["child"].get("columns") or [l["child"]["column"]]:
            out[l["child"]["table"]].setdefault(c, set()).add("FK")
    return out


def _link_column(l: dict, side: str) -> str:
    """The column a line is drawn to: the first one of a link of several columns."""
    return (l[side].get("columns") or [l[side]["column"]])[0]


# ------------------------------------------------------------------ Mermaid

_SAFE = re.compile(r"[^A-Za-z0-9_]")


def _mm_name(name: str) -> str:
    s = _SAFE.sub("_", name)
    if not s or not s[0].isalpha():
        s = "t_" + s
    return s


def _mm_attr(name: str) -> str:
    s = _SAFE.sub("_", name)
    if not s or not (s[0].isalpha() or s[0] == "_"):
        s = "c_" + s
    return s


def _mm_type(typ: str) -> str:
    """A type as Mermaid accepts it: letters, digits, - _ ( ) [ ]. A list in brackets (DECIMAL(10,2)) is left out."""
    s = re.sub(r"\([^)]*[^A-Za-z0-9)][^)]*\)", "", typ).strip()
    s = re.sub(r"[^A-Za-z0-9_()\[\]-]+", "_", s).strip("_")
    return s if s[:1].isalpha() else f"type_{s}" if s else "text"


def _mm_text(s: str) -> str:
    return s.replace('"', "'")


def mermaid(data: dict, structure: bool = False, columns: bool = True) -> str:
    """structure: leave out what changes with every load (orphan counts, notes about the run). columns=False: only the
    tables and their links."""
    keys = _key_columns(data)
    names, used = {}, set()
    for t in data["tables"]:
        n = _mm_name(t["name"])
        base, i = n, 2
        while n in used:
            n, i = f"{base}_{i}", i + 1
        used.add(n)
        names[t["name"]] = n
    lines = [f"%% {x}." for x in data.get("notices") or [] if not structure] + ["erDiagram"]
    for t in data["tables"]:
        tk = keys[t["name"]]
        cols = t["columns"]
        if len(cols) > MERMAID_MAX_COLUMNS:
            shown = [c for c in cols if c["name"] in tk]
            note = f"{n_of(len(cols) - len(shown), 'more column')} not shown"
        else:
            shown, note = cols, None
        label = names[t["name"]]
        head = label if label == t["name"] else f'{label}["{_mm_text(t["name"])}"]'
        if not columns:
            lines.append(f"    {head}")
            continue
        lines.append(f"    {head} {{")
        for c in shown:
            marks = ",".join(sorted(tk.get(c["name"], set()), key=lambda m: m != "PK"))
            attr = _mm_attr(c["name"])
            comment = c["name"] if attr != c["name"] else ""
            if note and c is shown[-1]:
                comment = (comment + "; " if comment else "") + note
            row = f"        {_mm_type(column_type(c))} {attr}"
            if marks:
                row += f" {marks}"
            if comment:
                row += f' "{_mm_text(comment)}"'
            lines.append(row)
        if not shown:
            lines.append(f'        text no_columns_shown "{n_of(len(cols), "column")}, none of them keys"')
        lines.append("    }")
    for l in _accepted(data):
        h = l["health"] or {}
        parent_side = "|o" if h.get("optional") else "||"
        child_side = "o|" if h.get("cardinality") == "1:1" else "o{"
        line = "--" if l["status"] in ("declared", "configured") else ".."
        label = l["child"]["column"]
        orphans = (h.get("orphans") or {}).get("rows") or 0
        if orphans and not structure:
            label += f" ({n_of(orphans, 'orphan')})"
        lines.append(f'    {names[l["parent"]["table"]]} {parent_side}{line}{child_side} '
                     f'{names[l["child"]["table"]]} : "{_mm_text(label)}"')
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ SVG

CHAR_W = 7.0
ROW_H = 20
HEAD_H = 28
GAP_X = 96
GAP_Y = 26
PAD = 24


def _ranks(tables: list[str], edges: list[tuple[str, str]]) -> dict[str, int]:
    """Longest-path layering: parents to the left of their children. Back edges of cycles are ignored."""
    children: dict[str, list[str]] = {t: [] for t in tables}
    for p, c in edges:
        if p != c:
            children[p].append(c)
    order, state = [], {}

    def visit(n):  # DFS that skips back edges
        state[n] = 1
        for m in sorted(children[n]):
            if state.get(m) is None:
                visit(m)
        state[n] = 2
        order.append(n)

    for t in sorted(tables):
        if state.get(t) is None:
            visit(t)
    pos = {n: i for i, n in enumerate(reversed(order))}
    rank = {t: 0 for t in tables}
    for n in reversed(order):
        for m in children[n]:
            if pos[m] > pos[n]:  # forward edge
                rank[m] = max(rank[m], rank[n] + 1)
    return rank


def problem_tables(data: dict) -> set[str]:
    """Tables on either side of a link with orphan rows, plus tables with a broken declared key."""
    out = set()
    for l in _accepted(data):
        if ((l["health"] or {}).get("orphans") or {}).get("rows"):
            out |= {l["child"]["table"], l["parent"]["table"]}
    out |= {f["table"] for f in data["findings"] if f["kind"] == "declared_key_broken" and f.get("table")}
    return out


def linked_tables(data: dict) -> set[str]:
    acc = _accepted(data)
    return {l["child"]["table"] for l in acc} | {l["parent"]["table"] for l in acc}


def svg(data: dict, only: set[str] | None = None, prefix: str = "m", *, around: str | None = None,
        pages: dict[str, str] | None = None) -> str:
    """The diagram as SVG. only: draw just these tables and the links between them. prefix: marker ids, unique per
    drawing (a marker defined in a hidden drawing does not render in another). around: one table and its neighbours.
    pages: the address of each table's page, for documentation: the structure alone, without row counts and orphans."""
    acc = _accepted(data)
    if around is not None:
        acc = [l for l in acc if around in (l["child"]["table"], l["parent"]["table"])]
    if only is not None:
        acc = [l for l in acc if l["child"]["table"] in only and l["parent"]["table"] in only]
    keys = _key_columns(data)
    tinfo = {t["name"]: t for t in data["tables"]}
    linked = sorted({l["child"]["table"] for l in acc} | {l["parent"]["table"] for l in acc},
                    key=lambda n: [t["name"] for t in data["tables"]].index(n))
    if not linked:
        return ""
    edges = [(l["parent"]["table"], l["child"]["table"]) for l in acc]
    rank = _ranks(linked, edges)

    # rows shown in each box: PK first, then FKs, then "+ n more"
    structure = data["summary"].get("structure_only") or around is not None
    limit = SVG_MAX_ROWS_STRUCTURE if structure else SVG_MAX_ROWS
    rows: dict[str, list[tuple[str, str]]] = {}
    types: dict[tuple[str, str], str] = {}  # shown when there are no rows: then the types are what there is to see
    for n in linked:
        tk = keys[n]
        cols = [c["name"] for c in tinfo[n]["columns"]]
        key_cols = sorted((c for c in cols if c in tk), key=lambda c: ("PK" not in tk[c], cols.index(c)))
        shown = [(c, "/".join(sorted(tk[c], key=lambda m: m != "PK"))) for c in key_cols[:limit]]
        if structure:
            shown += [(c, "") for c in cols if c not in tk][:limit - len(shown)]
            types.update({(n, c["name"]): column_type(c)[:22] for c in tinfo[n]["columns"]})
        rest = len(cols) - len(shown)
        if rest > 0:
            shown.append((f"+ {n_of(rest, 'more column')}", ""))
        rows[n] = shown

    width = {}
    for n in linked:
        head = n if pages else f"{n}  {n_of(tinfo[n]['rows'], 'row')}"
        longest = max([len(head)] + [len(r[0]) + 6 + len(types.get((n, r[0]), "")) for r in rows[n]])
        width[n] = max(150, min(400 if structure else 300, int(longest * CHAR_W + 20)))
    height = {n: HEAD_H + ROW_H * len(rows[n]) + 6 for n in linked}

    layers: dict[int, list[str]] = {}
    for n in linked:
        layers.setdefault(rank[n], []).append(n)
    nb: dict[str, set[str]] = {n: set() for n in linked}
    for p, c in edges:
        if p != c:
            nb[p].add(c)
            nb[c].add(p)
    # barycenter ordering, a few sweeps
    index = {n: i for layer in layers.values() for i, n in enumerate(layer)}
    for _ in range(6):
        for r in sorted(layers):
            layer = layers[r]
            def bary(n):
                ns = [index[m] for m in nb[n] if rank[m] != r]
                return sum(ns) / len(ns) if ns else index[n]
            layer.sort(key=lambda n: (bary(n), n))
            for i, n in enumerate(layer):
                index[n] = i

    # A long layer (a hub with dozens of child tables) is wrapped into side-by-side columns, so the drawing does
    # not become one very tall strip.
    per_col = max(MIN_PER_COLUMN, math.ceil(math.sqrt(len(linked)) * 1.6))
    columns: list[list[str]] = []
    for r in sorted(layers):
        layer = layers[r]
        parts = math.ceil(len(layer) / per_col)
        size = math.ceil(len(layer) / parts)
        columns += [layer[i:i + size] for i in range(0, len(layer), size)]

    xs, x = {}, PAD
    col_w = [max(width[n] for n in col) for col in columns]
    for col, w in zip(columns, col_w):
        for n in col:
            xs[n] = x + (w - width[n]) / 2
        x += w + GAP_X
    total_w = x - GAP_X + PAD
    col_h = [sum(height[n] for n in col) + GAP_Y * (len(col) - 1) for col in columns]
    max_h = max(col_h)
    ys = {}
    for col, h in zip(columns, col_h):
        y = PAD + (max_h - h) / 2
        for n in col:
            ys[n] = y
            y += height[n] + GAP_Y
    total_h = max_h + 2 * PAD

    def row_y(table: str, column: str) -> float:
        for i, (c, _) in enumerate(rows[table]):
            if c == column:
                return ys[table] + HEAD_H + ROW_H * i + ROW_H / 2
        return ys[table] + HEAD_H / 2

    e = html.escape
    anchors = table_anchors(data)
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" class="erd" viewBox="0 0 {total_w:.0f} {total_h:.0f}" '
        f'width="{total_w:.0f}" height="{total_h:.0f}" role="img" aria-label="Entity-relationship diagram">',
        "<defs>",
    ]
    shapes = {"many": ("12", "M0,6 L12,0 M0,6 L12,6 M0,6 L12,12"), "one": ("12", "M7,0 L7,12"),
              "parent": ("0", "M4,0 L4,12 M8,0 L8,12")}
    for tone in ("ok", "bad"):
        for name, (ref, path) in shapes.items():
            out.append(f'<marker id="{prefix}-{name}-{tone}" class="mk {tone}" viewBox="0 0 12 12" refX="{ref}" refY="6" '
                       f'markerWidth="12" markerHeight="12" orient="auto" markerUnits="userSpaceOnUse">'
                       f'<path d="{path}" fill="none" stroke-width="1.4"/></marker>')
    out.append("</defs>")
    # edges first, so boxes sit on top
    for l in acc:
        p, c = l["parent"]["table"], l["child"]["table"]
        h = l["health"] or {}
        orphans = 0 if pages else (h.get("orphans") or {}).get("rows") or 0
        y1, y2 = row_y(p, _link_column(l, "parent")), row_y(c, _link_column(l, "child"))
        if p == c:
            x1 = xs[p] + width[p]
            d = f"M{x1:.1f},{y1:.1f} C{x1 + 46:.1f},{y1:.1f} {x1 + 46:.1f},{y2:.1f} {x1:.1f},{y2:.1f}"
            lx, ly = x1 + 36, min(y1, y2) - 9  # above the loop, clear of the box edge
        elif xs[c] > xs[p] + width[p]:
            x1, x2 = xs[p] + width[p], xs[c]
            dx = max(30, (x2 - x1) / 2)
            d = f"M{x1:.1f},{y1:.1f} C{x1 + dx:.1f},{y1:.1f} {x2 - dx:.1f},{y2:.1f} {x2:.1f},{y2:.1f}"
            lx, ly = x2 - 34, y2 - 6
        elif xs[c] + width[c] < xs[p]:
            x1, x2 = xs[p], xs[c] + width[c]
            dx = max(30, (x1 - x2) / 2)
            d = f"M{x1:.1f},{y1:.1f} C{x1 - dx:.1f},{y1:.1f} {x2 + dx:.1f},{y2:.1f} {x2:.1f},{y2:.1f}"
            lx, ly = x2 + 34, y2 - 6
        else:  # same column of boxes: loop out to the right
            x1, x2 = xs[p] + width[p], xs[c] + width[c]
            bulge = max(x1, x2) + 60
            d = f"M{x1:.1f},{y1:.1f} C{bulge:.1f},{y1:.1f} {bulge:.1f},{y2:.1f} {x2:.1f},{y2:.1f}"
            lx, ly = bulge - 14, (y1 + y2) / 2
        cls = "edge bad" if orphans else "edge"
        if l["status"] == "inferred":
            cls += " inferred"
        tone = "bad" if orphans else "ok"
        end = f"{prefix}-one-{tone}" if h.get("cardinality") == "1:1" else f"{prefix}-many-{tone}"
        tip = f"{l['id']} ({LINK_ORIGIN[l['status']]})" if pages else _edge_tip(l, orphans)
        out.append(f'<g class="{cls}"><title>{e(tip)}</title><path d="{d}" fill="none" '
                   f'marker-start="url(#{prefix}-parent-{tone})" marker-end="url(#{end})"/>')
        if orphans:
            out.append(f'<text class="edge-label" x="{lx:.1f}" y="{ly:.1f}" text-anchor="middle">'
                       f'{n_of(orphans, "orphan")}</text>')
        out.append("</g>")
    for n in linked:
        x, y, w, hgt = xs[n], ys[n], width[n], height[n]
        anchor = anchors[n]
        size = "" if pages else n_of(tinfo[n]["rows"], "row") + ", "
        out.append(f'<a href="{e(pages[n]) if pages else "#" + anchor}"><g class="box{" here" if n == around else ""}">'
                   f'<title>{e(n)}: {size}{n_of(tinfo[n]["column_count"], "column")}</title>')
        out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w}" height="{hgt}" rx="6"/>')
        out.append(f'<path class="head" d="M{x:.1f},{y + HEAD_H:.1f} V{y + 6:.1f} Q{x:.1f},{y:.1f} {x + 6:.1f},{y:.1f} '
                   f'H{x + w - 6:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + 6:.1f} V{y + HEAD_H:.1f} Z"/>')
        out.append(f'<text class="tname" x="{x + 10:.1f}" y="{y + 18:.1f}">{e(n)}</text>')
        if not pages:
            out.append(f'<text class="trows" x="{x + w - 10:.1f}" y="{y + 18:.1f}" text-anchor="end">'
                       f'{tinfo[n]["rows"]:,}</text>')
        for i, (cname, mark) in enumerate(rows[n]):
            ry = y + HEAD_H + ROW_H * i + 14
            typ = types.get((n, cname))
            cls = "col" if mark or typ else "more"
            out.append(f'<text class="{cls}" x="{x + 10:.1f}" y="{ry:.1f}">{e(cname)}</text>')
            if typ:
                out.append(f'<text class="trows" x="{x + w - 10 - (len(mark) + 1) * 7 * bool(mark):.1f}" y="{ry:.1f}" '
                           f'text-anchor="end">{e(typ)}</text>')
            if mark:
                out.append(f'<text class="mark" x="{x + w - 10:.1f}" y="{ry:.1f}" text-anchor="end">{e(mark)}</text>')
        out.append("</g></a>")
    out.append("</svg>")
    return "\n".join(out)


def _edge_tip(l: dict, orphans: int) -> str:
    h = l["health"] or {}
    unchecked = (h.get("orphans") or {}).get("not_checked_reason")
    score = "" if l["score"] is None else f", score {l['score']:.2f}"
    state = (n_of(orphans, "orphan row") if orphans else "orphans not checked: no rows" if unchecked == NO_ROWS else
             "orphans not checked" if unchecked else "no orphans")
    return f"{l['id']} ({l['status']}{score}, {h.get('cardinality') or '-'}, {state})"


def table_anchors(data: dict) -> dict[str, str]:
    """A unique HTML id per table: `t3-orders`."""
    return {t["name"]: f"t{i}-" + re.sub(r"[^A-Za-z0-9_-]", "_", t["name"]) for i, t in enumerate(data["tables"])}
