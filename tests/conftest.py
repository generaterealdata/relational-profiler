"""Helpers that write small hand-made datasets with known answers."""

from __future__ import annotations

import csv
import datetime as dt
import sqlite3
from pathlib import Path

import pytest


def write_csv(folder: Path, name: str, header: list[str], rows: list[list]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.csv"
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow(["" if v is None else v for v in r])
    return path


def table_statements(tables: dict, types: dict, prefix: str = "", keys: bool = True, day: str = "'{}'", text: str = "'{}'", rows_at_once: int = 100) -> list[str]:
    """CREATE TABLE and INSERT for tables given as lists of rows (dicts), for any engine. types: int, float, str and date -> the type of
    a column with such values; keys: the first column is the primary key; day, text: how a day and a text are written."""
    def value(v):
        return "NULL" if v is None else day.format(v.isoformat()) if isinstance(v, dt.date) else text.format(v.replace("'", "''")) if isinstance(v, str) else repr(v)

    out = []
    for name, rows in tables.items():
        kinds = {}
        for c in rows[0]:
            there = {type(r[c]) for r in rows if r[c] is not None}
            kinds[c] = types[float if float in there else there.pop()]
        key = f", PRIMARY KEY ({next(iter(kinds))})" if keys else ""
        out.append(f"CREATE TABLE {prefix}{name} ({', '.join(f'{c} {k}' for c, k in kinds.items())}{key})")
        for start in range(0, len(rows), rows_at_once):
            out.append(f"INSERT INTO {prefix}{name} VALUES " + ", ".join(f"({', '.join(map(value, r.values()))})" for r in rows[start:start + rows_at_once]))
    return out


def saved(folder: Path, text: str) -> Path:
    """A links file with this text."""
    (folder / "links.yml").write_text(text, encoding="utf-8")
    return folder / "links.yml"


def listed(p, run) -> None:
    """Every count that comes with SQL is the number of rows that the SQL gives in the source, and none is without it. The SQL for copies
    gives each row once, and how often it is there; the SQL for values that are not unique lists all rows that share one. SQLite and SQL Server
    have no patterns, so a check with one has no SQL there."""
    counted = [(r["id"], r["violations"], r["sql"], 0) for r in p.data["date_checks"]]
    counted += [(r["id"], r["exceptions"], r["sql"], 0) for r in p.data["rules"] + p.data["value_checks"]]
    counted += [(c["id"], c["exceptions"], c["sql"], c["kind"] == "unique") for c in p.data.get("checks") or [] if c["sql"] or c["kind"] != "matches"]
    counted += [(x["id"], x["health"]["orphans"]["rows"], x["health"]["orphans"]["sql"], 0) for x in p.accepted_links]
    wrong = {}
    for what, n, sql, more in counted:
        assert sql or not n, f"no SQL for {what}"
        if n:
            copies = "COUNT(*) AS copies" in sql
            rows = run(f"SELECT copies - 1 FROM ({sql.rpartition('ORDER BY')[0]}) g" if copies else sql.rstrip(";"))
            got = sum(r[0] for r in rows) if copies else len(rows)
            if got != n and not (more and got > n):
                wrong[what] = f"{n} counted, {got} listed by: {sql}"
    assert not wrong, "\n\n".join(f"{k}: {v}" for k, v in wrong.items())


def write_sqlite(path: Path, script: str) -> Path:
    con = sqlite3.connect(path)
    con.executescript(script)
    con.commit()
    con.close()
    return path


WORDS = ("invoice shipment refund ticket visit review claim quote contract booking lesson payout batch parcel "
         "route device sensor reading alert badge coupon voucher survey answer note task comment rating bundle "
         "lease permit license audit receipt deposit transfer grant payslip timesheet shift rota venue session "
         "seat pass tag label locker kiosk ledger journal chapter episode track album playlist stream channel "
         "message thread mention").split()


def wide_schema(folder: Path, tables: int = 50, orphans: bool = True) -> Path:
    """A schema with many tables for the diagram: 4 hubs, then three levels of tables that each point at one
    table of the level above through `<singular>_id`. Three links get orphan rows."""
    hubs = ["regions", "stores", "customers", "products"]
    write_csv(folder, "regions", ["region_id", "name"], [[str(i), f"R{i}"] for i in range(1, 6)])
    write_csv(folder, "stores", ["store_id", "region_id"], [[str(i), str(i % 5 + 1)] for i in range(1, 21)])
    write_csv(folder, "customers", ["customer_id", "store_id"], [[str(i), str(i % 20 + 1)] for i in range(1, 101)])
    write_csv(folder, "products", ["product_id", "name"], [[str(i), f"P{i}"] for i in range(1, 31)])
    made = list(hubs)
    rows = {"regions": 5, "stores": 20, "customers": 100, "products": 30}
    level_parents = ["stores", "customers", "products"]
    bad = set()
    for i in range(tables - len(hubs)):
        name = WORDS[i] + "s" if i < len(WORDS) else WORDS[i - len(WORDS)] + "_items"
        parent = level_parents[i % len(level_parents)]
        n = 40 + i
        bad_row = orphans and i in (5, 17, 33)
        if bad_row:
            bad.add(name)
        pcol = parent[:-1] + "_id"
        write_csv(folder, name, [name[:-1] + "_id", pcol, "amount"],
                  [[str(r), str(rows[parent] + 7) if bad_row and r == 3 else str(r % rows[parent] + 1), "1.5"]
                   for r in range(1, n + 1)])
        made.append(name)
        rows[name] = n
        if i % 4 == 3:  # every fourth table becomes a parent for the tables after it
            level_parents.append(name)
    return folder


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    return d


@pytest.fixture
def date_config(tmp_path: Path) -> Path:
    """The links file for the tables of test_sql_rows.py."""
    from test_sql_rows import CONFIG
    (tmp_path / "links.yml").write_text(CONFIG, encoding="utf-8")
    return tmp_path / "links.yml"
