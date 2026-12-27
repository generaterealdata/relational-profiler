"""The links file, `relational-profiler.yml`: what the data alone cannot tell.

It sits beside the data (in the profiled folder, or beside the profiled file) and is picked up on its own, or is
named with `--config`. Example:

    links:
      accept:
        - orders.sales_rep_id -> employees          # the guard held it back; employees' key is used
        - invoices.buyer -> clients.client_ref
      reject:
        - order_items.quantity -> warehouses.warehouse_id
        - orders.legacy_ref -> *                    # this column is never a link
    totals:
      - orders.total = sum(order_items.line_total)
      - check: invoices.amount = sum(invoice_lines.amount)
        tolerance: 0.05
        tolerance_pct: 1
        where:
          invoices: status = 'final'
    where:                                          # row filters for every totals check
      orders: status <> 'cancelled'
    ignore:
      tables: [audit_log, "tmp_*"]
      columns: ["*.updated_by"]
    rules:                                          # rules found in the data that are fine as they are
      ignore: ["customers.zip decides customers.city"]
      periods: ["contracts.employee_id: start_date to end_date"]   # one at a time for each employee
      limits: ["order_items.discount <= order_items.unit_price"]
    values:                                         # values that look wrong, but are right
      ignore: ["products.weight_kg placeholder -1"]
    pii:
      names: note                                   # or fail: names alone fail --fail-on pii
    checks:                                         # your own checks: see checks.py for every kind
      - never_empty: orders.customer_id
      - one_of: orders.status
        values: [new, paid, shipped]
        allow: 1%
        level: warn
    settings:
      min_score: 0.6
      tolerance: 0.01
      auto_rules: true

Names are matched without regard to upper/lower case; `ignore` takes `*` and `?` wildcards.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path

from .checks import CheckSpec, parse_checks
from .limits import parse_limit, parse_period
from .loader import InputError

CONFIG_NAMES = ("relational-profiler.yml", "relational-profiler.yaml")
TOP_KEYS = {"version", "links", "totals", "dates", "where", "ignore", "settings", "pii", "rules", "duplicates",
            "values", "checks"}
SETTINGS = {"min_score": float, "tolerance": float, "tolerance_pct": float, "auto_totals": bool, "auto_dates": bool,
            "auto_rules": bool, "auto_duplicates": bool, "auto_values": bool}


@dataclass
class LinkRule:
    child_table: str
    child_column: str
    parent_table: str | None  # None: any parent ("-> *")
    parent_column: str | None  # None: the parent table's key (accept) or any column (reject)
    text: str

    def matches(self, child_table: str, child_column: str, parent_table: str, parent_column: str) -> bool:
        def same(a: str | None, b: str) -> bool:
            return a is None or a.lower() == b.lower()

        return (same(self.child_table, child_table) and same(self.child_column, child_column)
                and same(self.parent_table, parent_table) and same(self.parent_column, parent_column))


@dataclass
class TotalsRule:
    text: str
    tolerance: float | None = None
    tolerance_pct: float | None = None
    where: dict[str, str] = field(default_factory=dict)


@dataclass
class Config:
    path: Path
    accept: list[LinkRule] = field(default_factory=list)
    reject: list[LinkRule] = field(default_factory=list)
    totals: list[TotalsRule] = field(default_factory=list)
    dates: list = field(default_factory=list)  # (text, tolerance_days)
    pii_names_fail: bool = False  # pii: names: fail - names alone fail --fail-on pii
    rules_ignore: list[str] = field(default_factory=list)  # rules: ignore: rule ids that are fine as they are
    rules_periods: list[str] = field(default_factory=list)  # rules: periods: one period at a time
    rules_limits: list[str] = field(default_factory=list)  # rules: limits: a column never above another
    duplicates_ignore: list[str] = field(default_factory=list)  # duplicates: ignore: tables not searched
    values_ignore: list[str] = field(default_factory=list)  # values: ignore: ids that are fine as they are
    checks: list[CheckSpec] = field(default_factory=list)  # your own checks
    where: dict[str, str] = field(default_factory=dict)
    ignore_tables: list[str] = field(default_factory=list)
    ignore_columns: list[str] = field(default_factory=list)
    settings: dict = field(default_factory=dict)

    def table_ignored(self, table: str) -> bool:
        return any(_glob(table, pat) for pat in self.ignore_tables)

    def column_ignored(self, table: str, column: str) -> bool:
        for pat in self.ignore_columns:
            t, _, c = pat.rpartition(".")
            if _glob(column, c) and _glob(table, t or "*"):
                return True
        return False

    def summary(self, full_path: bool = True) -> dict:
        return {"path": str(self.path) if full_path else self.path.name, "accepted": [r.text for r in self.accept],
                "rejected": [r.text for r in self.reject], "totals": [r.text for r in self.totals],
                "dates": [d[0] for d in self.dates],
                "ignored_tables": list(self.ignore_tables), "ignored_columns": list(self.ignore_columns),
                "ignored_rules": list(self.rules_ignore), "periods": list(self.rules_periods),
                "limits": list(self.rules_limits), "ignored_duplicates": list(self.duplicates_ignore),
                "ignored_values": list(self.values_ignore), "checks": len(self.checks)}


def _glob(name: str, pattern: str) -> bool:
    return fnmatch.fnmatchcase(name.lower(), pattern.lower())


def find_config(data_path) -> Path | None:
    """The links file beside the data: inside the folder, or in the folder of a single file."""
    p = Path(data_path)
    folder = p if p.is_dir() else p.parent
    for name in CONFIG_NAMES:
        if (folder / name).is_file():
            return folder / name
    return None


def _where(path: Path, what: str) -> str:
    return f"{path.name}: {what}"


def parse_link(text, path: Path, section: str, allow_any_parent: bool) -> LinkRule:
    if not isinstance(text, str) or "->" not in text:
        raise InputError(f"{_where(path, f'links.{section}')}: '{text}' is not a link. Write it as "
                         f"child_table.column -> parent_table (or parent_table.column).")
    left, right = (s.strip() for s in text.split("->", 1))
    if "." not in left:
        raise InputError(f"{_where(path, f'links.{section}')}: '{left}' must be table.column")
    ct, cc = (s.strip() for s in left.rsplit(".", 1))
    if right == "*":
        if not allow_any_parent:
            raise InputError(f"{_where(path, 'links.accept')}: '{text}' needs a parent table, not *")
        return LinkRule(ct, cc, None, None, text.strip())
    if "." in right:
        pt, pc = (s.strip() for s in right.rsplit(".", 1))
        if pc == "*":
            pc = None
    else:
        pt, pc = right, None
    if not ct or not cc or not pt:
        raise InputError(f"{_where(path, f'links.{section}')}: '{text}' is not a link")
    return LinkRule(ct, cc, pt, pc, text.strip())


def _str_map(value, path: Path, what: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        raise InputError(f"{_where(path, what)} must map table names to SQL conditions, e.g. "
                         f"orders: status <> 'cancelled'")
    return {k.strip(): v.strip() for k, v in value.items()}


def _str_list(value, path: Path, what: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise InputError(f"{_where(path, what)} must be a list of names")
    return value


def _number(value, path: Path, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise InputError(f"{_where(path, what)} must be a number of 0 or more, got {value!r}")
    return float(value)


def load_config(path) -> Config:
    p = Path(path)
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - PyYAML is a dependency
        raise InputError("reading relational-profiler.yml needs PyYAML (pip install pyyaml)") from exc
    try:
        text = p.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise InputError(f"--config: no file {p}") from None
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark else ""
        raise InputError(f"{p.name} is not valid YAML{where}: {getattr(exc, 'problem', None) or exc}") from None
    if doc is None:
        doc = {}
    if not isinstance(doc, dict):
        raise InputError(f"{p.name} must be a mapping with the sections {', '.join(sorted(TOP_KEYS))}")
    unknown = set(doc) - TOP_KEYS
    if unknown:
        raise InputError(f"{p.name}: unknown section {', '.join(sorted(map(str, unknown)))}. "
                         f"Sections: {', '.join(sorted(TOP_KEYS))}")
    if doc.get("version", 1) != 1:
        raise InputError(f"{p.name}: version {doc['version']} is not supported; this version reads version 1")
    cfg = Config(path=p)

    links = doc.get("links") or {}
    if not isinstance(links, dict) or set(links) - {"accept", "reject"}:
        raise InputError(f"{_where(p, 'links')} takes two lists: accept and reject")
    cfg.accept = [parse_link(x, p, "accept", False) for x in _as_list(links.get("accept"), p, "links.accept")]
    cfg.reject = [parse_link(x, p, "reject", True) for x in _as_list(links.get("reject"), p, "links.reject")]

    for i, item in enumerate(_as_list(doc.get("totals"), p, "totals")):
        what = f"totals[{i + 1}]"
        if isinstance(item, str):
            cfg.totals.append(TotalsRule(item))
            continue
        if not isinstance(item, dict) or "check" not in item or set(item) - {"check", "tolerance", "tolerance_pct",
                                                                             "where"}:
            raise InputError(f"{_where(p, what)}: write a check as 'parent.column = sum(child.column)', or as a "
                             f"mapping with check, tolerance, tolerance_pct and where")
        cfg.totals.append(TotalsRule(
            str(item["check"]),
            _number(item["tolerance"], p, f"{what}.tolerance") if "tolerance" in item else None,
            _number(item["tolerance_pct"], p, f"{what}.tolerance_pct") if "tolerance_pct" in item else None,
            _str_map(item.get("where"), p, f"{what}.where")))

    for i, item in enumerate(_as_list(doc.get("dates"), p, "dates")):
        what = f"dates[{i + 1}]"
        if isinstance(item, str):
            cfg.dates.append((item, 0.0))
        elif isinstance(item, dict) and "check" in item and not set(item) - {"check", "tolerance_days"}:
            tol = _number(item["tolerance_days"], p, f"{what}.tolerance_days") if "tolerance_days" in item else 0.0
            cfg.dates.append((str(item["check"]), tol))
        else:
            raise InputError(f"{_where(p, what)}: write a check as 'later_table.column >= earlier_table.column', "
                             f"or as a mapping with check and tolerance_days")

    pii = doc.get("pii") or {}
    if not isinstance(pii, dict) or set(pii) - {"names"} or pii.get("names", "note") not in ("note", "fail"):
        raise InputError(f"{_where(p, 'pii')} takes one setting: names: note (the default) or names: fail")
    cfg.pii_names_fail = pii.get("names") == "fail"

    rules = doc.get("rules") or {}
    if not isinstance(rules, dict) or set(rules) - {"ignore", "periods", "limits"}:
        raise InputError(f"{_where(p, 'rules')} takes three lists: ignore (rule ids as the report shows them), periods "
                         f"(contracts.employee_id: start_date to end_date) and limits (items.discount <= items.price)")
    cfg.rules_ignore = _str_list(rules.get("ignore"), p, "rules.ignore")
    # "table.column: start to end" is a mapping in YAML unless quoted: both ways of writing it are fine
    periods = rules.get("periods")
    if isinstance(periods, dict):
        periods = [periods]
    if isinstance(periods, list):
        periods = [f"{k}: {v}" for x in periods for k, v in x.items()] if all(isinstance(x, dict) for x in periods) \
            else periods
    cfg.rules_periods = _str_list(periods, p, "rules.periods")
    cfg.rules_limits = _str_list(rules.get("limits"), p, "rules.limits")
    for text in cfg.rules_periods:
        parse_period(text)
    for text in cfg.rules_limits:
        parse_limit(text)

    dups = doc.get("duplicates") or {}
    if not isinstance(dups, dict) or set(dups) - {"ignore"}:
        raise InputError(f"{_where(p, 'duplicates')} takes one list: ignore (tables not searched for duplicates)")
    cfg.duplicates_ignore = _str_list(dups.get("ignore"), p, "duplicates.ignore")

    values = doc.get("values") or {}
    if not isinstance(values, dict) or set(values) - {"ignore"}:
        raise InputError(f"{_where(p, 'values')} takes one list: ignore (tables, columns, or the names of findings about values, as the report shows them)")
    cfg.values_ignore = _str_list(values.get("ignore"), p, "values.ignore")

    cfg.checks = parse_checks(doc.get("checks"), _where(p, "checks"))

    cfg.where = _str_map(doc.get("where"), p, "where")

    ignore = doc.get("ignore") or {}
    if not isinstance(ignore, dict) or set(ignore) - {"tables", "columns"}:
        raise InputError(f"{_where(p, 'ignore')} takes two lists: tables and columns")
    cfg.ignore_tables = _str_list(ignore.get("tables"), p, "ignore.tables")
    cfg.ignore_columns = _str_list(ignore.get("columns"), p, "ignore.columns")
    for pat in cfg.ignore_columns:
        if "." not in pat:
            raise InputError(f"{_where(p, 'ignore.columns')}: '{pat}' must be table.column (wildcards allowed, "
                             f"e.g. *.updated_by)")

    settings = doc.get("settings") or {}
    if not isinstance(settings, dict) or set(settings) - set(SETTINGS):
        raise InputError(f"{_where(p, 'settings')} takes: {', '.join(SETTINGS)}")
    for k, v in settings.items():
        if SETTINGS[k] is bool:
            if not isinstance(v, bool):
                raise InputError(f"{_where(p, f'settings.{k}')} must be true or false")
            cfg.settings[k] = v
        else:
            cfg.settings[k] = _number(v, p, f"settings.{k}")
    return cfg


def _as_list(value, path: Path, what: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise InputError(f"{_where(path, what)} must be a list")
    return value
