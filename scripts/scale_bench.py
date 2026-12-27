"""Dev-only: time and memory for large files, and whether the answers are still right.

Writes an orders table of N rows (with customers, N / 20 rows, and products, 5,000 rows) into realdata/scale/, with
seven orphan rows near its end and five wrong line totals, then profiles the folder in a new process and checks what
was found. Not part of the package: relational-profiler describes data and never generates it.

  python scripts/scale_bench.py 10                     10 million rows as CSV, read in full
  python scripts/scale_bench.py 10 --parquet
  python scripts/scale_bench.py 100 --sample 1000000   links are still checked against every key of the files
  python scripts/scale_bench.py 10 --quick             the quick look
  python scripts/scale_bench.py 100 --clean            delete the files
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "realdata" / "scale"
ORPHANS, WRONG_TOTALS = 7, 5


def write(rows: int, kind: str) -> Path:
    import duckdb

    folder = ROOT / f"{rows // 1_000_000}m-{kind}"
    if (folder / "done").exists():
        return folder
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    con = duckdb.connect(config={"memory_limit": "900MB", "threads": 4, "temp_directory": str(folder / "spill")})
    con.execute("SET preserve_insertion_order = true")
    customers = rows // 20
    how = "(FORMAT PARQUET)" if kind == "parquet" else "(FORMAT CSV, HEADER)"

    def copy(name: str, sql: str) -> None:
        con.execute(f"COPY ({sql}) TO '{(folder / f'{name}.{kind}').as_posix()}' {how}")

    copy("customers", f"SELECT i AS customer_id, 'Company ' || i AS company, ['NO','SE','DK','DE','FR'][1 + i % 5] AS "
                      f"country, DATE '2015-01-01' + CAST(i % 1500 AS INTEGER) AS signup_date FROM range(1, {customers + 1}) t(i)")
    copy("products", "SELECT i AS product_id, 'Product ' || i AS label, 2 + (i * 37 % 900) / 10 AS price "
                     "FROM range(1, 5001) t(i)")
    copy("orders", f"""
        SELECT i AS order_id,
               CASE WHEN i > {rows - 1000} AND i <= {rows - 1000 + ORPHANS} THEN {customers} + i
                    ELSE 1 + CAST(hash(i) % {customers} AS BIGINT) END AS customer_id,
               p AS product_id, ['pending', 'shipped', 'delivered', 'cancelled'][1 + i % 4] AS status,
               DATE '2020-01-01' + CAST(i * 1800 // {rows} AS INTEGER) AS order_date,
               CASE WHEN i % 4 IN (1, 2) THEN DATE '2020-01-01' + CAST(i * 1800 // {rows} + i % 9 AS INTEGER) END
                   AS shipped_date, q AS quantity, 2 + (p * 37 % 900) / 10 AS unit_price,
               round(q * (2 + (p * 37 % 900) / 10), 2) + CASE WHEN i % {rows // WRONG_TOTALS} = 99 THEN 3 ELSE 0 END
                   AS line_total
        FROM (SELECT i, 1 + CAST(hash(i * 7) % 5000 AS BIGINT) AS p, 1 + CAST(hash(i * 13) % 9 AS BIGINT) AS q
              FROM range(1, {rows + 1}) t(i))""")
    con.close()
    shutil.rmtree(folder / "spill", ignore_errors=True)
    (folder / "done").write_text("")
    return folder


def peak_mb() -> float:
    """The most memory this process has used."""
    if os.name != "nt":
        import resource

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (n, ctypes.c_size_t) for n in ("peak", "now", "a", "b", "c", "d", "pagefile", "peak_pagefile")]

    c = Counters()
    c.cb = ctypes.sizeof(c)
    k32 = ctypes.WinDLL("kernel32")
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(c), c.cb)
    return c.peak / 1e6


def child(folder: str, sample: int | None, method: str, quick: bool) -> None:
    from relational_profiler import profile

    t = time.perf_counter()
    p = profile(folder, sample=sample, sample_method=method, quick=quick)
    secs = time.perf_counter() - t
    links = {l["id"]: (l["health"]["orphans"]["rows"], l["health"]["orphans"].get("estimated_rows"))
             for l in p.accepted_links}
    total = next((r for r in p.data.get("rules") or [] if r["id"].startswith("orders.line_total = ")), None)
    print(json.dumps({"seconds": round(secs, 1), "peak_mb": round(peak_mb()), "links": links,
                      "wrong_totals": total and total["exceptions"],
                      "other_findings": [f["message"][:150] for f in p.data["findings"]
                                         if (f["severity"] != "note" or f["kind"] in ("input", "possible_links"))
                                         and not (f["kind"] == "orphans" or (f.get("rule") or "").startswith("orders.line_total"))]}))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("millions", type=int)
    ap.add_argument("--parquet", action="store_true")
    ap.add_argument("--sample", type=int)
    ap.add_argument("--sample-method", default="first")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--clean", action="store_true")
    ap.add_argument("--write-only", action="store_true")
    ap.add_argument("--child", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.child:
        child(a.child, a.sample, a.sample_method, a.quick)
        return 0
    kind = "parquet" if a.parquet else "csv"
    if a.clean:
        shutil.rmtree(ROOT / f"{a.millions}m-{kind}", ignore_errors=True)
        return 0
    t = time.perf_counter()
    folder = write(a.millions * 1_000_000, kind)
    size = sum(f.stat().st_size for f in folder.iterdir() if f.is_file()) / 1e6
    print(f"{folder.name}: {size:,.0f} MB on disk (written in {time.perf_counter() - t:.0f} s)", flush=True)
    if a.write_only:
        return 0
    (folder / "done").rename(ROOT / f"{folder.name}.done")  # only data in the folder while it is read
    try:
        more = ["--sample", str(a.sample), "--sample-method", a.sample_method] if a.sample else []
        more += ["--quick"] if a.quick else []
        r = subprocess.run([sys.executable, __file__, str(a.millions), "--child", str(folder), *more], text=True,
                           stdout=subprocess.PIPE)
    finally:
        (ROOT / f"{folder.name}.done").rename(folder / "done")
    print(r.stdout.strip() or f"failed with exit code {r.returncode}")
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
