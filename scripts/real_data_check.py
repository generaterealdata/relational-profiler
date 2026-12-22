"""Dev-only: profile well-known public sample databases and print timings. Not part of the package.

Expects the files below in realdata/ (git-ignored; download them yourself, licences checked 2026-12-21):
  realdata/chinook/Chinook_Sqlite.sqlite   https://github.com/lerocha/chinook-database (MIT-style, Luis Rocha)
  realdata/northwind/northwind.db          https://github.com/jpwhite3/northwind-SQLite3 (MIT, JP White)
  realdata/sakila/schema.sql + insert-data.sql
                                           https://github.com/jOOQ/sakila, sqlite-sakila-db (BSD-2-Clause)
Sakila ships as SQL scripts; this builds realdata/sakila/sakila.sqlite from them on first run.
Reports are written to realdata/<name>/report.html and report.json.

    python scripts/real_data_check.py
"""

from __future__ import annotations

import csv
import sqlite3
import sys
import time
from pathlib import Path

from relational_profiler import profile

ROOT = Path(__file__).resolve().parents[1] / "realdata"


def build_sakila() -> Path:
    db = ROOT / "sakila" / "sakila.sqlite"
    if not db.exists():
        tmp = db.with_suffix(".building")
        tmp.unlink(missing_ok=True)
        con = sqlite3.connect(tmp)
        con.execute("PRAGMA journal_mode = MEMORY")
        con.execute("PRAGMA synchronous = OFF")
        # the insert script has no transaction: without one, SQLite writes every row to disk on its own
        for part in ("schema.sql", "insert-data.sql"):
            con.executescript("BEGIN;\n" + (ROOT / "sakila" / part).read_text(encoding="utf-8") + "\nCOMMIT;")
        con.close()
        tmp.rename(db)
    return db


def export_csv(db: Path) -> Path:
    """Every table to a CSV file, so the links have to be found from the data (CSV files declare nothing)."""
    out = db.parent / "csv"
    out.mkdir(exist_ok=True)
    con = sqlite3.connect(db)
    tables = [t for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                        "AND name NOT LIKE 'sqlite_%'")]
    for t in tables:
        cur = con.execute(f'SELECT * FROM "{t}"')
        with open(out / f"{t}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow([c[0] for c in cur.description])
            for row in cur:
                w.writerow(["" if v is None else v.hex() if isinstance(v, bytes) else v for v in row])
    con.close()
    return out


def declared_links(db: Path) -> set[str]:
    con = sqlite3.connect(db)
    out = set()
    for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
        pk = [r[1] for r in con.execute(f'PRAGMA table_info("{t}")') if r[5]]
        for r in con.execute(f'PRAGMA foreign_key_list("{t}")'):
            parent_col = r[4]
            if parent_col is None:
                ppk = [x[1] for x in con.execute(f'PRAGMA table_info("{r[2]}")') if x[5]]
                parent_col = ppk[0] if len(ppk) == 1 else None
            out.add(f"{t}.{r[3]} -> {r[2]}.{parent_col}")
        del pk
    con.close()
    return out


def from_data_only(name: str, db: Path) -> None:
    folder = export_csv(db)
    t0 = time.perf_counter()
    p = profile(folder)
    secs = time.perf_counter() - t0
    p.write_html(db.parent / "report-csv.html")
    p.write_json(db.parent / "report-csv.json")
    want = {x.lower() for x in declared_links(db)}
    got = {l["id"].lower() for l in p.accepted_links}
    hit, missed, extra = want & got, want - got, got - want
    print(f"{name} as CSV (no declared links): {secs:.1f} s; found {len(hit)} of {len(want)} declared links, "
          f"{len(extra)} other links")
    for x in sorted(missed):
        child = x.split(" -> ")[0]
        cand = [l for l in p.data["links"] if f"{l['child']['table']}.{l['child']['column']}".lower() == child]
        if cand:
            c = cand[0]
            fits = ", ".join(f"{f['table']}.{f['column']}" for f in c.get("fits_into") or [])
            how = f"{c['status']} {c['score']}: {c.get('reason') or c.get('note') or ''}" + \
                  (f"; fits inside {fits}" if fits else "")
        else:
            col = next((cc for t in p.data["tables"] if t["name"].lower() == child.split(".")[0]
                        for cc in t["columns"] if cc["name"].lower() == child.split(".")[1]), None)
            how = "not a candidate" + (f": {col['nulls']:,} nulls of {col['nulls'] + (col['distinct'] or 0)}+ "
                                       f"values, table rows {next(t['rows'] for t in p.data['tables'] if t['name'].lower() == child.split('.')[0]):,}"
                                       if col else "")
        print(f"  missed: {x} ({how})")
    for x in sorted(extra):
        print(f"  other:  {x}")
    for l in p.data["links"]:
        if l["status"] == "possible":
            print(f"  possible {l['score']}: {l['id']}")


def main() -> int:
    targets = {
        "chinook": ROOT / "chinook" / "Chinook_Sqlite.sqlite",
        "northwind": ROOT / "northwind" / "northwind.db",
        "sakila": build_sakila(),
    }
    only = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--csv" in sys.argv:
        for name, path in targets.items():
            if not only or name in only:
                from_data_only(name, path)
        return 0
    for name, path in targets.items():
        if only and name not in only:
            continue
        t0 = time.perf_counter()
        p = profile(path)
        secs = time.perf_counter() - t0
        p.write_html(path.parent / "report.html")
        p.write_json(path.parent / "report.json")
        s = p.data["summary"]
        lk = s["links"]
        print(f"{name}: {s['tables']} tables, {s['rows']:,} rows, {secs:.1f} s; links {lk['declared']} declared, "
              f"{lk['inferred']} found, {lk['possible']} possible, {lk['rejected']} rejected; "
              f"orphan rows {s['orphan_rows']:,}; totals checks {s['totals_checks']}")
        for f in p.data["findings"]:
            print(f"  {f['severity']}: {f['message'][:240]}")
        for l in p.data["links"]:
            if l["status"] != "rejected":
                print(f"  link {l['status']:9} {l['score'] if l['score'] is not None else '-':>5}  {l['id']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
