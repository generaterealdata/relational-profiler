"""The SQL in a report lists exactly the rows that the report counts, also when a day is compared with a time. The same tables
and checks are used for files here, and for the servers in test_databases.py, test_sqlserver.py and test_oracle.py."""

import datetime as dt
import sqlite3

import duckdb
import pytest

from relational_profiler import profile

from conftest import table_statements
from test_odd_sources import blank_shop, check_blanks
from test_parts import PART_READ, archive_shop, check_parts
from test_relations import check_relations, relation_shop
from test_total_forms import check_totals, totals_shop
from test_values import check_odd_values, odd_tables

# (the tables, whether their first column is a key, what must be found and listed)
COUNTED = {"values": (odd_tables, False, check_odd_values), "relations": (relation_shop, True, check_relations), "totals": (totals_shop, True, check_totals),
           "parts": (archive_shop, True, check_parts), "blanks": (blank_shop, True, check_blanks)}

CONFIG = """
dates:
  - orders.shipped_on >= orders.ordered_at
  - orders.received_at >= orders.shipped_on
  - orders.ordered_at >= customers.signup_date
  - orders.shipped_on >= customers.created_at
  - check: orders.received_at >= orders.ordered_at
    tolerance_days: 0.5
  - check: orders.received_at >= customers.signup_date
    tolerance_days: 2
  - check: orders.packed_on >= customers.created_at
    tolerance_days: 1
  - check: orders.packed_on >= customers.signup_date
    tolerance_days: 1.5
checks:
  - compare: orders.shipped_on >= orders.ordered_at
  - compare: orders.ordered_at <= orders.shipped_on
  - between: customers.created_at
    max: 2025-03-20
"""
DATE_CHECKS = {"orders.shipped_on >= orders.ordered_at", "orders.received_at >= orders.shipped_on", "orders.ordered_at >= customers.signup_date",
               "orders.shipped_on >= customers.created_at", "orders.received_at >= orders.ordered_at", "orders.received_at >= customers.signup_date",
               "orders.packed_on >= customers.created_at", "orders.packed_on >= customers.signup_date"}
RULES = {"readings.beta_time >= readings.alpha_day", "readings.gamma_day >= readings.beta_time",
         "contracts.employee_id has one valid_from..valid_to period at a time", "leases.flat_id has one valid_from..valid_to period at a time",
         "orders.member_since copies customers.member_since", "orders.tier_since copies customers.tier_since"}


def mixed_dates() -> dict:
    """table -> (columns with K a whole number, D a day, T a time; rows). Most rows hold a day and a time of that same day, which
    is where comparing them as they are goes wrong."""
    def day(n):
        return dt.date(2025, 1, 1) + dt.timedelta(days=n)

    def at(n, hour=0, minute=0):
        return dt.datetime.combine(day(n), dt.time(hour, minute))

    customers = [(i, day(2 * i), at(2 * i, 15), day(300 + 3 * i), at(500 + 3 * i, 10 if i % 9 == 0 else 0)) for i in range(1, 41)]
    orders = []
    for i in range(1, 241):
        c = i % 40 + 1
        n = 2 * c + i % 3  # the day of the order: for a third of them the day the customer was created
        packed = {11: 2 * c - 1, 12: 2 * c - 2, 13: 2 * c - 3}.get(i, n)
        orders.append((i, c, at(n - 4 if i == 5 else n, 16), day(n - 12 if i == 7 else n),
                       at(*{8: (n - 1, 23), 9: (n - 1, 23), 10: (2 * c - 4, 5), 14: (n, 10), 16: (2 * c - 1, 5)}.get(i, (n, 18))), day(packed),
                       at(300 + 3 * c, 10 if i % 50 == 0 else 0), day(500 + 3 * c)))
    readings = [(i, day(i - (i % 2)), at(i - (3 if i == 21 else 0), 9, i % 60), day(i + i % 2 - (4 if i == 90 else 0))) for i in range(1, 251)]
    contracts, leases = [], []
    for i in range(240):  # six periods for each of 40, one after the other: the next one starts on the day the last one ended
        who, start = i // 6 + 1, i // 6 + 20 * (i % 6)
        late = 3 if i in (8, 100) else 0
        contracts.append((i + 1, who, day(start), at(start + 20 + late, 10)))
        leases.append((i + 1, who, at(start, 9), day(start + 20 + late)))
    contracts[30], leases[30] = (31, 6, day(5), at(5, 8)), (31, 6, at(5, 9), day(5))  # one day long
    return {"customers": ("customer_id K, signup_date D, created_at T, member_since D, tier_since T", customers),
            "orders": ("order_id K, customer_id K, ordered_at T, shipped_on D, received_at T, packed_on D, member_since T, tier_since D", orders),
            "readings": ("reading_id K, alpha_day D, beta_time T, gamma_day D", readings),
            "contracts": ("contract_id K, employee_id K, valid_from D, valid_to T", contracts),
            "leases": ("lease_id K, flat_id K, valid_from T, valid_to D", leases)}


def mixed_date_tables(time: str, day: str = "DATE", prefix: str = "", day_as: str = "'{}'", time_as: str = "'{}'", rows_at_once: int = 80,
                      day_style: str = "%Y-%m-%d", time_style: str = "%Y-%m-%d %H:%M:%S") -> list[str]:
    """The statements that make the tables. time, day: the types; day_as, time_as: how a value is written."""
    def value(v):
        return str(v) if isinstance(v, int) else time_as.format(v.strftime(time_style)) if isinstance(v, dt.datetime) else day_as.format(v.strftime(day_style))

    out, fill = [], []
    for name, (columns, rows) in mixed_dates().items():
        cols = [c.split() for c in columns.split(", ")]
        types = {"K": "INT", "D": day, "T": time}
        out.append(f"CREATE TABLE {prefix}{name} ({', '.join(f'{c} {types[k]}' for c, k in cols)}, PRIMARY KEY ({cols[0][0]}))")
        for start in range(0, len(rows), rows_at_once):
            fill.append(f"INSERT INTO {prefix}{name} VALUES " + ", ".join(
                f"({', '.join(map(value, r))})" for r in rows[start:start + rows_at_once]))
    return out + fill


def check_counts(p, run) -> None:
    """Every count in the report that comes with SQL is the number of rows that the SQL gives."""
    dates = {r["id"].lower(): r["violations"] for r in p.data["date_checks"]}
    assert DATE_CHECKS <= set(dates) and all(dates[d] for d in DATE_CHECKS), dates
    rules = {r["id"].lower(): r["exceptions"] for r in p.data["rules"]}
    assert RULES <= set(rules) and all(rules[r] for r in RULES), rules
    own = [c for c in p.data["checks"] if c["exceptions"]]
    assert len(own) == 3
    counted = [(r["id"], r["violations"], r["sql"]) for r in p.data["date_checks"]] + [(r["id"], r["exceptions"], r["sql"]) for r in p.data["rules"] + own]
    counted += [(l["id"], l["health"]["orphans"]["rows"], l["health"]["orphans"]["sql"]) for l in p.accepted_links]
    wrong = {}
    for what, n, sql in counted:
        assert sql or not n, f"no SQL for {what}"
        if n and (got := len(run(sql.rstrip(";")))) != n:
            wrong[what] = f"{n} counted, {got} listed by: {sql}"
    assert not wrong, "\n\n".join(f"{k}: {v}" for k, v in wrong.items())


@pytest.mark.parametrize("time, more", [("TIMESTAMP", {}), ("TIMESTAMPTZ", {"time_as": "'{}+00:00'"}), ("VARCHAR", {"day": "VARCHAR"}),
                                        ("VARCHAR", {"time_style": "%d.%m.%Y %H:%M"}), ("TIMESTAMP", {"day": "VARCHAR", "day_style": "%d.%m.%Y"})])
def test_the_sql_lists_the_counted_rows_in_duckdb(tmp_path, date_config, time, more):
    path = tmp_path / "shop.duckdb"
    con = duckdb.connect(str(path))
    for s in mixed_date_tables(time, **more):
        con.execute(s)
    con.close()
    p = profile(path, config=date_config)
    con = duckdb.connect(str(path), read_only=True)
    con.execute("SET TimeZone = 'America/New_York'")
    check_counts(p, lambda sql: con.execute(sql).fetchall())
    con.close()


@pytest.mark.parametrize("time, more", [("TIMESTAMP", {}), ("TEXT", {"day": "TEXT"}), ("TEXT", {"time_style": "%Y-%m-%dT%H:%M"}),
                                        ("TEXT", {"day": "TEXT", "day_style": "%d.%m.%Y", "time_style": "%d.%m.%Y %H:%M"})])
def test_the_sql_lists_the_counted_rows_in_sqlite(tmp_path, date_config, time, more):
    path = tmp_path / "shop.sqlite"
    con = sqlite3.connect(path)
    for s in mixed_date_tables(time, **more):
        con.execute(s)
    con.commit()
    check_counts(profile(path, config=date_config), lambda sql: con.execute(sql).fetchall())
    con.close()


@pytest.mark.parametrize("what", list(COUNTED))
@pytest.mark.parametrize("engine", ["duckdb", "sqlite"])
def test_the_sql_of_every_check_lists_the_counted_rows(tmp_path, engine, what):
    tables, keys, check = COUNTED[what]
    path = tmp_path / f"shop.{engine}"
    con = duckdb.connect(str(path)) if engine == "duckdb" else sqlite3.connect(path)
    for s in table_statements(tables(), {int: "INTEGER", float: "DECIMAL(14, 4)", str: "VARCHAR(200)", dt.date: "DATE"}, keys=keys):
        con.execute(s)
    con.commit()
    con.close()
    p, sampled = profile(path), profile(path, sample=PART_READ) if what == "parts" else None
    con = duckdb.connect(str(path), read_only=True) if engine == "duckdb" else sqlite3.connect(path)
    check(p, lambda sql: con.execute(sql).fetchall())
    if sampled:
        assert sum(t["sample"] is not None for t in sampled.data["tables"]) == 2
        check(sampled, lambda sql: con.execute(sql).fetchall())
    con.close()


def test_the_sql_lists_the_counted_rows_in_dataframes(date_config):
    pd = pytest.importorskip("pandas")
    frames = {name: pd.DataFrame(rows, columns=[c.split()[0] for c in columns.split(", ")]) for name, (columns, rows) in mixed_dates().items()}
    p = profile(frames, config=date_config)
    con = duckdb.connect()
    for name, frame in frames.items():
        con.register(name, frame)
    check_counts(p, lambda sql: con.execute(sql).fetchall())
    con.close()
