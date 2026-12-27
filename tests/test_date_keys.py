"""Dates as keys (datekeys.py), and the links from other dates to a calendar. Dates that only hold the same days are not linked,
and neither are daily summaries."""

import datetime as dt
import sqlite3

import duckdb
import jsonschema
import pytest

from relational_profiler import profile
from relational_profiler.cli import main

from conftest import write_csv
from test_result import schema

FORMATS = {"iso": "%Y-%m-%d", "german": "%d.%m.%Y", "american": "%m/%d/%Y"}


def day(i, style="iso"):
    return (dt.date(2025, 1, 1) + dt.timedelta(days=i)).strftime(FORMATS[style])


def shop(style="iso", bad=None):
    """120 days, 200 sales of which two are on days that the calendar does not have, and a rate for each of the same days."""
    sales = [[i, day(i * 7 % 120, style), i * 1.5] for i in range(1, 201)]
    sales[4][1], sales[9][1] = day(400, style), bad or day(500, style)
    return {"calendar": (["day", "label"], [[day(i, style), f"d{i}"] for i in range(120)]),
            "sales": (["sale_id", "sale_day", "amount"], sales),
            "rates": (["rate_date", "eur"], [[day(i, style), 1 + i / 997] for i in range(120)])}


def sqlite_db(path, tables, types):
    """types: table -> the column definitions."""
    con = sqlite3.connect(path)
    for t, (cols, rows) in tables.items():
        con.execute(f"CREATE TABLE {t} ({types[t]})")
        con.executemany(f"INSERT INTO {t} VALUES ({', '.join('?' * len(cols))})", rows)
    con.commit()
    return con


def shop_types(kind, declared):
    return {"calendar": f"day {kind}{' PRIMARY KEY' if declared else ''}, label TEXT", "rates": f"rate_date {kind} NOT NULL UNIQUE, eur REAL",
            "sales": f"sale_id INTEGER PRIMARY KEY, sale_day {kind}, amount REAL"}


def links(p, *statuses):
    return {l["id"]: l for l in p.data["links"] if not statuses or l["status"] in statuses}


def warnings(p, table):
    return next(t["warnings"] for t in p.data["tables"] if t["name"] == table)


def key(p, table):
    k = next(t["primary_key"] for t in p.data["tables"] if t["name"] == table)
    return k and k["column"]


def check_shop(p):
    jsonschema.validate(p.data, schema())
    assert [key(p, t) for t in ("calendar", "rates", "sales")] == ["day", "rate_date", "sale_id"]
    assert not warnings(p, "calendar") and not warnings(p, "rates")
    found = links(p)
    assert set(found) == {"sales.sale_day -> calendar.day", "rates.rate_date -> calendar.day"}  # never calendar -> rates
    assert all(l["status"] == "inferred" for l in found.values())
    link = found["sales.sale_day -> calendar.day"]
    assert link["health"]["orphans"]["rows"] == 2 and any("calendar is a calendar, and day is its key" in x for x in link["evidence"])
    assert not p.data["date_checks"]
    return link["health"]["orphans"]


@pytest.mark.parametrize("declared", [True, False])
@pytest.mark.parametrize("kind, style, bad", [("TEXT", "iso", None), ("TEXT", "german", None), ("TEXT", "american", None), ("DATE", "iso", None),
                                              ("TEXT", "iso", "2025-02-30"), ("TEXT", "german", "30.02.2025"), ("TEXT", "iso", "unknown")])
def test_a_calendar_in_sqlite(tmp_path, kind, style, bad, declared):
    con = sqlite_db(tmp_path / "shop.sqlite", shop(style, bad), shop_types(kind, declared))
    p = profile(tmp_path / "shop.sqlite", orphans_out=tmp_path / "orphans")
    o = check_shop(p)
    assert [r[0] for r in con.execute(o["sql"]).fetchall()] == [5, 10]
    assert (tmp_path / "orphans" / "sales.sale_day__calendar.day.csv").read_text(encoding="utf-8").count("\n") == 3
    con.close()


@pytest.mark.parametrize("how", ["text", "datetime", "mixed"])
def test_a_calendar_in_dataframes(how):
    pd = pytest.importorskip("pandas")
    frames = {t: pd.DataFrame(rows, columns=cols) for t, (cols, rows) in shop().items()}
    if how != "text":
        for t, c in (("sales", "sale_day"), ("rates", "rate_date")) + ((("calendar", "day"),) if how == "datetime" else ()):
            frames[t][c] = pd.to_datetime(frames[t][c])
    check_shop(profile(frames))


def test_a_calendar_in_csv_and_duckdb(folder, tmp_path):
    for t, (cols, rows) in shop("german").items():
        write_csv(folder, t, cols, rows)
    check_shop(profile(folder))
    con = duckdb.connect(str(tmp_path / "shop.duckdb"))
    for t in ("calendar", "sales", "rates"):
        con.execute(f"CREATE TABLE {t} AS SELECT * FROM read_csv('{(folder / t).as_posix()}.csv', dateformat='%d.%m.%Y')")
    con.close()
    o = check_shop(profile(tmp_path / "shop.duckdb"))
    con = duckdb.connect(str(tmp_path / "shop.duckdb"), read_only=True)
    assert [r[0] for r in con.execute(o["sql"]).fetchall()] == [5, 10]
    con.close()


def test_the_two_sides_can_be_written_differently(tmp_path):
    tables = {**shop("german"), "calendar": shop("iso")["calendar"]}
    con = sqlite_db(tmp_path / "shop.sqlite", tables, shop_types("TEXT", True))
    o = check_shop(profile(tmp_path / "shop.sqlite"))
    assert [r[0] for r in con.execute(o["sql"]).fetchall()] == [5, 10]
    con.close()


@pytest.mark.parametrize("kind", ["TEXT", "DATE"])
def test_a_declared_date_key_is_called_broken_only_when_it_is(tmp_path, kind):
    days = [[day(i)] for i in range(30)]
    broken = [[day(i)] for i in (*range(30), 3)] + [[None]]
    con = sqlite_db(tmp_path / "t.sqlite", {"good": (["day"], days), "bad": (["day"], broken)},
                    {"good": f"day {kind} PRIMARY KEY", "bad": f"day {kind}"})
    con.close()
    p = profile(tmp_path / "t.sqlite")
    assert warnings(p, "good") == [] and key(p, "good") == "day"
    assert warnings(p, "bad") == ["No single column is unique and never empty, so this table has no key."]


def test_a_broken_declared_key_still_says_so(tmp_path):
    """SQLite takes empty values in a text primary key."""
    con = sqlite_db(tmp_path / "t.sqlite", {"days": (["day", "n"], [[day(i), i] for i in range(30)] + [[None, 30], [None, 31]])},
                    {"days": "day TEXT PRIMARY KEY, n REAL"})
    con.close()
    assert warnings(profile(tmp_path / "t.sqlite"), "days") == [
        "Declared primary key day is not unique and non-empty in the data (2 empty, 0 repeated values)."]


def test_the_same_days_are_no_link(folder):
    """No table here is about days, or the names do not say that one means the other."""
    n = 150
    write_csv(folder, "orders", ["order_id", "order_date", "shipped"], [[i, day(i % 90), day(i % 90 + 2)] for i in range(1, n)])
    write_csv(folder, "payments", ["payment_id", "paid_on"], [[i, day(i % 90)] for i in range(1, n)])
    write_csv(folder, "fx", ["rate_date", "eur"], [[day(i), 1 + i / 997] for i in range(100)])  # one row per day, by chance or not
    write_csv(folder, "launches", ["launched", "site"], [[day(i * 9), f"site {i % 3}"] for i in range(20)])  # unique, but no table of days
    p = profile(folder)
    assert not links(p, "inferred", "declared")
    held = links(p, "possible")
    assert set(held) == {f"{x} -> fx.rate_date" for x in ("orders.order_date", "orders.shipped", "payments.paid_on")}
    assert all("two columns of dates often hold the same days by chance" in " ".join(l["evidence"]) for l in held.values())


DAYS = 60
EXTRA = {"orders_count": ("INTEGER", lambda i: i * 7 % 53 + 3), "views": ("INTEGER", lambda i: i * 11 % 97 + 5),
         "revenue": ("REAL", lambda i: i * 13.7 % 977), "month": ("INTEGER", lambda i: int(day(i)[5:7])),
         "weekday": ("VARCHAR(10)", lambda i: dt.date.fromisoformat(day(i)).strftime("%A")), "is_holiday": ("INTEGER", lambda i: int(i % 30 == 0))}


def daily(path, kind, name, column, extra, declared=True, reference=""):
    """Orders of 61 days, and a table with a row for each of the first 60: the last day is not filled in yet."""
    engine, typ = kind.split()
    con = duckdb.connect(str(path)) if engine == "duckdb" else sqlite3.connect(path)
    con.execute(f"CREATE TABLE {name} ({column} {typ}{' PRIMARY KEY' if declared else ''}{''.join(f', {x} {EXTRA[x][0]}' for x in extra)})")
    con.execute(f"CREATE TABLE orders (order_id INTEGER PRIMARY KEY, order_date {typ}{reference}, amount REAL)")
    con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * (len(extra) + 1))})", [[day(i)] + [EXTRA[x][1](i) for x in extra] for i in range(DAYS)])
    con.executemany("INSERT INTO orders VALUES (?, ?, ?)", [[i, day(i % (DAYS + 1)), i * 1.5] for i in range(1, 300)])
    con.commit()
    con.close()
    return path


def fails(path, tmp_path, *more):
    """The exit code of --fail-on orphans, which the GitHub Action uses by default."""
    return main(["profile", str(path), "--json", str(tmp_path / "r.json"), "--fail-on", "orphans", *more])


@pytest.mark.parametrize("name, column, extra", [
    ("daily_sales", "day", ["orders_count", "revenue"]), ("page_views_daily", "day", ["views"]),
    ("daily_sales", "day", ["month", "weekday", "revenue"]), ("daily_sales", "order_date", ["orders_count"]),
    ("sales_by_day", "order_day", ["month", "weekday", "orders_count"]), ("stats", "order_date", ["revenue"]),
    ("days", "day", ["revenue"]), ("calendar_sales", "day", ["revenue"])])
@pytest.mark.parametrize("kind", ["duckdb DATE", "duckdb VARCHAR", "sqlite TEXT", "sqlite DATE"])
@pytest.mark.parametrize("declared", [True, False])
def test_a_daily_summary_is_no_calendar(tmp_path, kind, name, column, extra, declared):
    """It is filled at night, so a day without a row is no broken data: never a link by itself, whatever the names are."""
    path = daily(tmp_path / "shop.db", kind, name, column, extra, declared)
    assert fails(path, tmp_path) == 0
    p = profile(path, min_score=0.3)  # not with a low score either
    held = links(p)[f"orders.order_date -> {name}.{column}"]
    assert key(p, name) == column and held["status"] == "possible" and not [f for f in p.data["findings"] if f["kind"] == "orphans"]
    assert held["health"] is None and any(f"{name} is no calendar" in x for x in held["evidence"])


@pytest.mark.parametrize("name, extra", [("calendar", []), ("fiscal_calendar", ["revenue"]), ("dim_date", ["orders_count"]), ("days", ["month"]), ("calendar_us", ["weekday"]),
                                         ("d_tage", ["month", "weekday", "is_holiday"])])
@pytest.mark.parametrize("kind", ["duckdb DATE", "sqlite TEXT"])
def test_a_calendar_is_named_so_or_holds_only_facts_about_the_day(tmp_path, kind, name, extra):
    path = daily(tmp_path / "shop.db", kind, name, "day", extra)
    assert links(profile(path), "inferred")[f"orders.order_date -> {name}.day"]["health"]["orphans"]["rows"] == 4
    assert fails(path, tmp_path) == 1


@pytest.mark.parametrize("kind", ["duckdb DATE", "sqlite TEXT"])
def test_a_daily_summary_can_be_declared_or_accepted(tmp_path, kind):
    declared = daily(tmp_path / "declared.db", kind, "daily_sales", "day", ["revenue"], reference="" if "duck" in kind else " REFERENCES daily_sales(day)")
    if "sqlite" in kind:  # SQLite does not enforce it, DuckDB would refuse the rows
        assert links(profile(declared), "declared")["orders.order_date -> daily_sales.day"]["health"]["orphans"]["rows"] == 4
        assert fails(declared, tmp_path) == 1
    (tmp_path / "links.yml").write_text("links:\n  accept:\n    - orders.order_date -> daily_sales.day\n", encoding="utf-8")
    accepted = daily(tmp_path / "accepted.db", kind, "daily_sales", "day", ["revenue"])
    assert links(profile(accepted, config=tmp_path / "links.yml"), "configured")["orders.order_date -> daily_sales.day"]["health"]["orphans"]["rows"] == 4
    assert fails(accepted, tmp_path, "--config", str(tmp_path / "links.yml")) == 1


@pytest.mark.parametrize("name, status", [("daily_store_sales", "possible"), ("store_stats", "possible"), ("prices", "inferred")])
def test_a_summary_of_each_store_and_day_is_no_parent(tmp_path, name, status):
    """Its key is declared, and the last days are not filled in yet. A price that is missing for a day is another matter."""
    con = sqlite3.connect(tmp_path / "shop.db")
    con.execute(f"CREATE TABLE {name} (store_id INTEGER, sale_date TEXT, amount REAL, PRIMARY KEY (store_id, sale_date))")
    con.execute("CREATE TABLE sales (sale_id INTEGER PRIMARY KEY, store_id INTEGER, sale_date TEXT)")
    days = [f"2025-{m:02d}-{d:02d}" for m in (1, 2, 3) for d in range(1, 29)]
    stores = [3, 5, 8, 13, 21]
    con.executemany(f"INSERT INTO {name} VALUES (?, ?, ?)", [(k, d, i * 7.5 + k) for i, d in enumerate(days[:-3]) for k in stores])
    con.executemany("INSERT INTO sales VALUES (?, ?, ?)", [(i, stores[i * 7 % 5], days[i * 13 % 84]) for i in range(1, 601)])
    con.commit()
    con.close()
    p = profile(tmp_path / "shop.db")
    link = next(x for x in p.data["links"] if x["id"] == f"sales.(store_id, sale_date) -> {name}.(store_id, sale_date)")
    assert link["status"] == status and bool([f for f in p.data["findings"] if f["kind"] == "orphans"]) == (status == "inferred")
    assert status == "inferred" or f"{name} is called like a summary, which is filled later than the rows it sums up" in link["note"]


def test_ids_that_are_days_follow_the_same_rule(tmp_path):
    """day_id holds 2025-01-31: read as text, because it is named like an id."""
    for name, extra, code in (("daily_sales", "revenue", 0), ("calendar", "month", 1)):
        path = tmp_path / name
        write_csv(path, name, ["day_id", extra], [[day(i), EXTRA[extra][1](i)] for i in range(DAYS)])
        write_csv(path, "orders", ["order_id", "day_id"], [[i, day(i % (DAYS + 1))] for i in range(1, 300)])
        assert set(links(profile(path), "inferred")) == ({f"orders.day_id -> {name}.day_id"} if code else set())
        assert fails(path, tmp_path) == code


def test_times_and_birth_dates_do_not_refer_to_a_calendar(folder):
    write_csv(folder, "calendar", ["day", "label"], [[day(i), f"d{i}"] for i in range(120)])
    write_csv(folder, "babies", ["baby_id", "birth_date", "weighed_at"], [[i, day(i % 100), f"{day(i % 100)} 10:{i % 60:02d}:00"] for i in range(1, 150)])
    assert not links(profile(folder))


def test_a_time_different_in_every_row_is_the_last_choice(folder):
    """A number or a pair of ids is a better key; a birth date is none, and the note does not claim that nothing is unique."""
    stamp = [f"2025-03-{i % 28 + 1:02d} 10:{i % 60:02d}:{i // 60:02d}" for i in range(100)]
    write_csv(folder, "clicks", ["clicked_at", "kind"], [[x, f"k{i % 3}"] for i, x in enumerate(stamp)])
    write_csv(folder, "scores", ["scored_at", "user_id", "game_id"], [[x, i % 10, i // 10] for i, x in enumerate(stamp)])
    write_csv(folder, "babies", ["birth_date", "ward"], [[day(i), f"w{i % 3}"] for i in range(50)])
    p = profile(folder)
    assert key(p, "clicks") == "clicked_at" and not warnings(p, "clicks")
    assert next(t["composite_key"]["columns"] for t in p.data["tables"] if t["name"] == "scores") == ["user_id", "game_id"]
    assert key(p, "babies") is None and "birth dates, which are not used as keys" in warnings(p, "babies")[0]


def test_a_sampled_calendar(folder):
    """The days are looked up in the whole file, so a day outside the sample is no orphan."""
    for t, (cols, rows) in shop().items():
        write_csv(folder, t, cols, rows)
    p = profile(folder, sample=60)
    link = links(p, "inferred")["sales.sale_day -> calendar.day"]
    assert link["health"]["orphans"]["rows"] == 2 and link["health"]["orphans"]["checked_in_full_file"]
