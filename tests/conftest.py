"""Helpers that write small hand-made datasets with known answers."""

from __future__ import annotations

import csv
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
