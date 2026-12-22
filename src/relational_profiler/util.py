"""Small helpers shared by the modules."""

from __future__ import annotations

import datetime as _dt
import decimal
import math

MAX_VALUE_CHARS = 120
DATABASES = ("sqlite", "postgresql", "mysql", "sqlserver", "oracle")  # sources that can declare foreign keys


def json_value(v, max_chars: int = MAX_VALUE_CHARS):
    """Make a DuckDB value safe for JSON: dates as ISO text, decimals as floats, long text cut."""
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return str(v)
        return v
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        v = v.hex()
    s = str(v)
    if len(s) > max_chars:
        s = s[: max_chars - 1] + "\u2026"
    return s


def ratio(a, b) -> float | None:
    if not b:
        return None
    return a / b


def rnd(x, digits: int = 4):
    if x is None:
        return None
    return round(float(x), digits)


def column_type(c: dict) -> str:
    """The type to show for a column of the result: what the values are, or what the source declares when there are
    no values to look at (an empty table, a schema without data)."""
    if c["type"] == "empty":
        return c.get("declared_type") or "empty"
    return c["type"]


def not_run(data: dict) -> dict[str, str]:
    """The checks of a report that were not run, and why: {"totals": "no rows"} or {"totals": "quick look"}."""
    if data["summary"].get("structure_only"):
        return dict.fromkeys(("totals", "dates", "rules", "duplicates"), "no rows")
    quick = data.get("quick")
    return dict.fromkeys(quick["checks_not_run"], "quick look") if quick else {}


def orphans_clean(data: dict, not_checked: bool) -> str:
    """What "no orphan rows" may claim: every link, or only the links or rows that could be looked at."""
    if not_checked:
        return "none in the links that were checked"
    linked = {l["child"]["table"] for l in data["links"] if l["health"]}
    if any(t.get("sample") and t["name"] in linked for t in data["tables"]):
        return "none in the rows that were read"
    return "none"


def percent(share) -> str:
    """0.125 as `12.5%`. Never "0%" or "100%" for something that is almost, but not quite."""
    if share is None:
        return "-"
    if 0 < share < 0.001:
        return "under 0.1%"
    if 0.999 < share < 1:
        return "over 99.9%"
    return f"{share * 100:.1f}%".replace(".0%", "%")


def n_of(n, noun: str) -> str:
    """`1 row`, `3 rows`, `1 extra row`, `1,200 distinct values`."""
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


def personal_notice(shown: int) -> str | None:
    """Said once at the top of a page and once in the terminal when personal values are in the output."""
    return f"Shows personal data from {n_of(shown, 'column')}. Use --mask-pii before you share it." if shown else None


def plain_status(status: str) -> str:
    """The status of a link in words; the JSON file keeps the short names."""
    return {"configured": "from the links file", "inferred": "found in the data", "rejected": "not taken as a link"}.get(status, status)


def personal_label(c: dict) -> str | None:
    """`personal data: email address` or `password or key`, for a note beside a column of the result."""
    p = c.get("personal_data")
    return None if not p else p["label"] if p["kind"] == "secret" else f"personal data: {p['label']}"


def is_personal(c: dict) -> bool:
    return bool(c.get("personal_data")) and c["personal_data"]["kind"] != "secret"


def not_shown(c: dict) -> str | None:
    """`not shown: personal data` for a column of the result whose values are left out."""
    why = c.get("values_hidden")
    return f"not shown: {'password or key' if why == 'secret' else why}" if why else None


def how_read(kind: str) -> str:
    """How a database was read, in words that are true for it: SQL Server has no read-only sessions."""
    return "only SELECT statements sent" if kind == "sqlserver" else "read-only"
