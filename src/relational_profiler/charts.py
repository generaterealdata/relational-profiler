"""The charts of the explore page: small inline SVG drawings, with no library. Each carries its counts in data-
attributes, so a few lines of script can show a value under the pointer or turn a chart into a table."""

from __future__ import annotations

import datetime as _dt
import html

e = html.escape
W, TOP, FLOOR, H = 320, 16, 88, 104  # drawing size; bars stand on FLOOR
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def number(x) -> str:
    """A number for people: 1,234 or 12.35 or 0.0021."""
    if x is None:
        return "-"
    x = float(x)
    if x.is_integer() and abs(x) < 1e15:
        return f"{int(x):,}"
    if abs(x) >= 1e15 or 0 < abs(x) < 1e-4:
        return f"{x:.3g}"
    text = f"{x:,.0f}" if abs(x) >= 10000 else f"{x:,.2f}" if abs(x) >= 1 else f"{x:.4f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def period(day: str, unit: str) -> str:
    d = _dt.date.fromisoformat(day)
    return {"year": f"{d.year}", "month": f"{MONTHS[d.month - 1]} {d.year}"}.get(unit, f"{d.day} {MONTHS[d.month - 1]} {d.year}")


def _bar(x: float, w: float, h: float) -> str:
    r = min(3.0, w / 3, h)
    if w < 6 or h < 3:
        return f"M{x:.1f} {FLOOR}v{-h:.1f}h{w:.1f}v{h:.1f}z"
    return f"M{x:.1f} {FLOOR}v{r - h:.1f}q0-{r:.1f} {r:.1f}-{r:.1f}h{w - 2 * r:.1f}q{r:.1f} 0 {r:.1f} {r:.1f}v{h - r:.1f}z"


def columns(chart: dict, what: str, noun: str = "row") -> str:
    """Bars side by side: how many rows fall in each step (of a number, a length or time). what: for screen readers."""
    counts = chart["counts"]
    n, most = len(counts), max(counts) or 1
    width = W / n
    gap = max(2 if width >= 7 else 1 if width >= 3 else 0, width - 30)
    time = chart["kind"] == "time"
    heights = [0 if not c else max(1.5, c / most * (FLOOR - TOP)) for c in counts]
    if time and n > 45:  # many periods: a line
        points = "L".join(f"{(i + .5) * width:.1f} {FLOOR - h:.1f}" for i, h in enumerate(heights))
        first, last = width / 2, (n - .5) * width
        drawing = (f'<path class="area" d="M{first:.1f} {FLOOR}L{points}L{last:.1f} {FLOOR}z"/><path class="line" d="M{points}"/>')
    else:
        drawing = '<path d="' + "".join(_bar(i * width + gap / 2, width - gap, h) for i, h in enumerate(heights) if h) + '"/>'
    if time:
        ends = [period(chart["marks"][0], chart["unit"]), period(chart["marks"][-1], chart["unit"])]
        data = f'data-unit="{chart["unit"]}" data-from="{chart["marks"][0]}"'
    else:
        last = chart["start"] + chart["step"] * (n if not chart["each"] else n - 1)
        ends = [number(chart["start"]), number(last)]
        data = f'data-from="{chart["start"]!r}" data-step="{chart["step"]!r}"' + (' data-each="1"' if chart["each"] else "")
    out = (f'<svg class="c" viewBox="0 0 {W} {H}" role="img" aria-label="{e(what)}" data-noun="{e(noun)}" {data} '
           f'data-n="{",".join(map(str, counts))}"><path class="axis" d="M0 {TOP}H{W}M0 {FLOOR}H{W}"/>{drawing}'
           f'<text x="0" y="11">{most:,} {e(noun)}{"" if most == 1 else "s"}</text>'
           f'<text x="0" y="{H - 2}">{e(ends[0])}</text><text x="{W}" y="{H - 2}" class="end">{e(ends[1])}</text></svg>')
    left = [f"{chart[k]:,} {noun}{'' if chart[k] == 1 else 's'} {side}" for k, side in
            (("below", "before the first bar"), ("above", "after the last bar")) if chart[k]]
    return out + (f'<p class="cut">Not drawn, because far away: {" and ".join(left)}</p>' if left else "")


def bars(rows: list[tuple[str, float, str]], whole: float | None = None) -> str:
    """Bars under each other: (label as HTML, value, value as text). whole: what a full bar stands for; None: the largest."""
    top = whole or max((v for _, v, _ in rows), default=0) or 1
    return '<div class="bars">' + "".join(
        f'<span class="bl">{label}</span><svg class="b" aria-hidden="true">{_part(v / top)}</svg><span class="bv">{e(text)}</span>' for label, v, text in rows) + "</div>"


def _part(share: float) -> str:
    return f'<rect width="{max(0.5, 100 * share):.1f}%" height="10" rx="2"/>' if share else ""


def ranges(chart: dict) -> str:
    """For each group the middle half of its values, and the middle value as a line."""
    groups = chart["groups"]
    lo, hi = min(g["q1"] for g in groups), max(g["q3"] for g in groups)
    span = (hi - lo) or 1

    def at(x):
        return 2 + 96 * (x - lo) / span

    out = []
    for g in groups:
        a, m, b = at(g["q1"]), at(g["median"]), at(g["q3"])
        text = g["labels"] or [number(g[k]) for k in ("q1", "median", "q3")]
        tip = f"{g['value']}: half of the {g['rows']:,} rows between {text[0]} and {text[2]}, middle value {text[1]}"
        out.append(f'<span class="bl">{e(str(g["value"]))}</span><svg class="b" data-tip="{e(tip)}"><rect class="half" x="{a:.1f}%" '
                   f'width="{max(1.0, b - a):.1f}%" height="10" rx="2"/><rect x="{m - .4:.1f}%" width="3" height="10"/></svg>'
                   f'<span class="bv">{e(text[1])}</span>')
    return f'<div class="bars">{"".join(out)}</div>'


def grid(chart: dict, x: str, y: str) -> str:
    """Two numbers against each other: the more rows in a square, the darker it is."""
    size, most = chart["size"], max((c[2] for c in chart["cells"]), default=1)
    cell = 180 / size
    shade = [f'<rect x="{30 + i * cell:.1f}" y="{180 - (j + 1) * cell:.1f}" width="{cell - 1:.1f}" height="{cell - 1:.1f}" '
             f'opacity="{0.12 + 0.88 * (n / most) ** 0.5:.2f}" data-tip="{n:,} rows"/>' for i, j, n in chart["cells"]]

    def label(v):
        return e(v if isinstance(v, str) else number(v))

    return (f'<svg class="g" viewBox="0 0 214 212" role="img" aria-label="{e(y)} against {e(x)}"><path class="axis" d="M30 0V180H212"/>'
            f'{"".join(shade)}<text x="30" y="193">{label(chart["x"][0])}</text><text x="210" y="193" class="end">{label(chart["x"][1])}'
            f'</text><text x="120" y="207" class="mid">{e(x)}</text><text transform="translate(26 180) rotate(-90)">{label(chart["y"][0])}'
            f'</text><text transform="translate(26 0) rotate(-90)" class="end">{label(chart["y"][1])}</text>'
            f'<text transform="translate(12 90) rotate(-90)" class="mid">{e(y)}</text></svg>')


def table(chart: dict, down: str, across: str) -> str:
    """Two categories against each other: the share of each row's total, shaded."""
    head = "".join(f"<th>{e(str(c))}</th>" for c in chart["columns"])
    body = "".join(f"<tr><th>{e(str(r))}</th>" + "".join(
        f'<td style="background:color-mix(in srgb,var(--accent) {round(70 * v)}%,transparent)">{round(100 * v)}%</td>' for v in line)
        + "</tr>" for r, line in zip(chart["rows"], chart["shares"]))
    return (f'<div class="scroll"><table class="heat"><caption>Each line: how the rows with this {e(down)} spread over {e(across)}'
            f'</caption><tr><th></th>{head}</tr>{body}</table></div>')
