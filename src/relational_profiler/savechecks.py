"""Write what holds in the data today as a links file, to check newer data with (profile --save-checks FILE.yml).

Links, totals, date orders, limits and periods that were found in the data are named in it, so a later run looks at them even when they no
longer hold well enough to be found. The checks are few, and of the kinds that good data keeps to: keys, columns that are never empty, the
order of two dates. What may change in good data as well, the list of codes, the form of a code and numbers that are never negative, only
warns. Every check was run on this data and passed.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

import yaml

from . import __version__
from .checks import parse_checks, run_checks
from .config import parse_link
from .datechecks import parse_date_spec
from .limits import parse_limit, parse_period
from .loader import Column, InputError, Table, qi
from .rules import _words
from .session import Session
from .totals import parse_total_spec
from .values import SIGNED

SURE = 300  # rows without an exception: then less than 1% of all rows can be one, with a certainty of 95%
ENOUGH = 30  # rows, for what the names say, too: a key, a link, two dates
SAME_FORM = 20  # different values, before their common form says anything


class _List(list):
    """Written on one line in the file: [new, paid, shipped]."""


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(_List, lambda dumper, x: dumper.represent_sequence("tag:yaml.org,2002:seq", x, flow_style=True))


def refuse_existing(path) -> Path:
    """The file to write. One that is there may hold somebody's own checks, so it is never replaced."""
    p = Path(path)
    if p.exists():
        raise InputError(f"--save-checks: {p} is there already. Name another file, or delete it first")
    return p


def save_checks(s: Session, data: dict, path) -> dict:
    """Write the file. What it holds is counted in the result: {"path", "links", "totals", "dates", "rules", "checks"}. A links file that is
    in use is taken over into it (without its comments), because a run takes one file."""
    p = refuse_existing(path)
    doc = copy.deepcopy(yaml.safe_load(s.cfg.path.read_text(encoding="utf-8-sig")) or {}) if s.cfg else {}
    found = {"links": _links(data), "totals": _totals(data), "dates": _dates(data), "periods": _periods(data), "limits": _limits(data), "checks": _checks(s, data)}
    links, rules = doc.get("links") or {}, doc.get("rules") or {}
    doc["links"] = {**links, "accept": _more(links.get("accept"), found["links"])}
    for part in ("totals", "dates", "checks"):
        doc[part] = _more(doc.get(part), found[part])
    doc["rules"] = {**rules, **{k: _more(rules.get(k), found[k]) for k in ("periods", "limits")}}
    doc = {k: v for k in ("version", "links", "totals", "where", "dates", "rules", *doc) if (v := _without_empty(doc.get(k)))}
    head = (f"# What holds in {data['source']['name']} today ({data['generated_at'][:10]}), written by relational-profiler {__version__}.\n"
            f"# Take out what is true only by chance, and add what you know: see links-file.md and checks.md in the documentation.\n"
            f"# Then check newer data with it:\n"
            f"#   relational-profiler profile DATA --config {p.name} --fail-on orphans,totals,dates,checks\n")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(head + yaml.dump(doc, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=110), encoding="utf-8", newline="\n")
    return {"path": str(p), "links": len(found["links"]), "totals": len(found["totals"]), "dates": len(found["dates"]),
            "rules": len(found["periods"]) + len(found["limits"]), "checks": sum(len(v) if isinstance(v := next(iter(x.values())), list) else 1 for x in found["checks"])}


def _more(own, new: list) -> list:
    own = [own] if isinstance(own, str) else list(own or [])
    return own + [x for x in new if x not in own]


def _without_empty(x):
    return {k: v for k, v in x.items() if v not in (None, [], {})} if isinstance(x, dict) else x


def _reads(parse, text: str) -> bool:
    """The file can say this: a name with a dot or a colon in it cannot be written there."""
    try:
        parse(text)
        return True
    except InputError:
        return False


# ------------------------------------------------------------------ what the run found

def _links(data: dict) -> list[str]:
    def fits(l: dict) -> bool:
        if l["status"] != "inferred" or len(l["child"]["columns"]) > 1 or not _reads(lambda x: parse_link(x, Path("checks"), "accept", False), l["id"]):
            return False
        rule = parse_link(l["id"], Path("checks"), "accept", False)
        return rule.matches(l["child"]["table"], l["child"]["column"], l["parent"]["table"], l["parent"]["column"])

    return [l["id"] for l in data["links"] if fits(l)]


def _totals(data: dict) -> list[str]:
    return [r["id"] for r in data["totals"] if r["origin"] == "auto" and not r["mismatches"] and r["parents_compared"] >= ENOUGH and _reads(parse_total_spec, r["id"])]


def _dates(data: dict) -> list[str]:
    return [r["id"] for r in data.get("date_checks") or [] if r["origin"] == "auto" and not r["violations"] and r["rows_compared"] >= ENOUGH
            and not r.get("likely_meaning_differs") and _reads(parse_date_spec, r["id"])]


def _holding(data: dict, kind: str) -> list[dict]:
    return [r for r in data.get("rules") or [] if r["kind"] == kind and r["confidence"] == "high" and not r["exceptions"]]


def _periods(data: dict) -> list[str]:
    texts = [f"{r['table']}.{', '.join(r['columns'][:-2])}: {r['columns'][-2]} to {r['columns'][-1]}" for r in _holding(data, "overlap")]
    return [x for x in texts if _reads(parse_period, x)]


def _limits(data: dict) -> list[str]:
    texts = [f"{r['table']}.{r['columns'][0]} <= {r['table']}.{r['columns'][1]}" for r in _holding(data, "row_limit") if len(r["columns"]) == 2]
    return [x for x in texts if _reads(parse_limit, x)]


# ------------------------------------------------------------------ checks

def _checks(s: Session, data: dict) -> list[dict]:
    """The checks for each table, run on this data: those that pass."""
    linked = {(l["child"]["table"], c) for l in data["links"] if l["status"] in ("declared", "configured", "inferred") for c in l["child"]["columns"]}
    codes = {(r["table"], r["columns"][0]) for r in data.get("rules") or [] if r["kind"] == "code_list"}
    orders = [(r["table"], r["columns"]) for r in _holding(data, "date_order") if len(r["columns"]) == 2]
    own = {(x.kind, x.table.lower(), tuple(c.lower() for c in x.columns)) for x in (s.cfg.checks if s.cfg else [])}
    out = []
    for t in s.db.each_table():
        if not t.row_count:
            continue

        def new(kind: str, *columns: str) -> bool:
            return (kind, t.name.lower(), tuple(c.lower() for c in columns)) not in own

        key = list(t.declared_pk) or ([s.chosen[t.name]] if s.chosen.get(t.name) else list(s.composite[t.name].columns) if t.name in s.composite else [])
        if key and new("unique", *key):
            # one column of a table between two others may be different in every row today and not tomorrow, and so may columns without a name that says so
            by_chance = not t.declared_pk and ((t.name, key[0]) in linked if len(key) == 1 else t.several is not None and t.several.by_values)
            out += _passing(s, [{"unique": f"{t.name}.{key[0]}" if len(key) == 1 else f"{t.name}.({', '.join(key)})", **({"level": "warn"} if by_chance else {})}])
        filled = [c for c in t.columns if c.profile and not c.profile["nulls"] and c.nullable is not False and new("never_empty", c.name)
                  and t.row_count >= (ENOUGH if c.name in key or (t.name, c.name) in linked else SURE)]
        always = [x["never_empty"] for x in _passing(s, [{"never_empty": f"{t.name}.{c.name}"} for c in filled])]
        if always:
            out.append({"never_empty": always[0] if len(always) == 1 else _List(always)})
        for a, b in (columns for table, columns in orders if table == t.name):
            out += _passing(s, [{"compare": f"{t.name}.{a} >= {t.name}.{b}"}]) if new("compare", a, b) else []
        for c in t.columns:
            if (t.name, c.name) in s.db.hidden or not c.profile or not (new("one_of", c.name) and new("matches", c.name)):
                continue
            if (t.name, c.name) in codes and s.include_values and len(c.profile["top_values"]) == c.distinct:
                out += _passing(s, [{"one_of": f"{t.name}.{c.name}", "values": _List(v["value"] for v in c.profile["top_values"]), "level": "warn"}])
            elif form := _common_form(s, t, c, c.name in key or (t.name, c.name) in linked):
                out += _passing(s, [{"matches": f"{t.name}.{c.name}", "pattern": form, "level": "warn"}])
        zero = [x["between"] for x in _passing(s, [{"between": f"{t.name}.{c.name}", "min": 0} for c in t.columns
                                                   if c.name not in key and (t.name, c.name) not in linked and new("between", c.name) and _never_negative(c)])]
        if zero:
            out.append({"between": zero[0] if len(zero) == 1 else _List(zero), "min": 0, "level": "warn"})
    return out


def _never_negative(c: Column) -> bool:
    """A column of numbers without one below zero, whose name does not say that there can be one (balance, temperature, latitude)."""
    return c.kind in ("integer", "decimal") and not c.is_text and not c.id_like and c.non_null >= ENOUGH and c.low is not None and c.low >= 0 \
        and not (c.personal_data and c.personal_data["kind"] == "secret") and not _words(c.name) & SIGNED


def _passing(s: Session, items: list[dict]) -> list[dict]:
    out = []
    for item in items:
        try:
            if all(r["status"] == "pass" for r in run_checks(s.db, parse_checks([item]), s.chosen, s.composite, False)):
                out.append(item)
        except InputError:  # a name that the file cannot say
            continue
    return out


def _common_form(s: Session, t: Table, c: Column, number: bool) -> str | None:
    """The one form that all values of a code have, as a pattern: AB-1234 is [A-Z]{2}-[0-9]{4}. A code of digits only counts when some
    begin with a zero: others may just have grown to the same length."""
    if not c.is_text or not c.id_like or c.non_null < SURE or c.distinct < SAME_FORM:
        return None
    q = qi(c.name)
    first, last, zeros = s.db.con.execute(
        f"SELECT min(form), max(form), count(*) FILTER (WHERE starts_with(v, '0')) FROM (SELECT v, "
        f"regexp_replace(regexp_replace(regexp_replace(v, '[A-Z]', 'A', 'g'), '[a-z]', 'a', 'g'), '[0-9]', '9', 'g') AS form "
        f"FROM (SELECT {q} AS v FROM {t.sql} WHERE {q} IS NOT NULL))").fetchall()[0]
    if first != last or len(first) > 40 or "9" not in first or not first.isascii() or (not first.strip("9") and (number or not zeros)):
        return None
    group = {"A": "[A-Z]", "a": "[a-z]", "9": "[0-9]"}
    return "".join(f"{group[m[0][0]]}{{{len(m[0])}}}" if m[0][0] in group else re.escape(m[0]) for m in re.finditer(r"A+|a+|9+|[^Aa9]+", first))


__all__ = ["refuse_existing", "save_checks"]
