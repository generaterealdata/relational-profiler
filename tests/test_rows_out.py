"""--rows-out: the rows behind each finding as CSV files, with a list of all findings. The same check runs on the servers, in
test_databases.py, test_sqlserver.py and test_oracle.py."""

import csv
import datetime as dt
import sqlite3
from pathlib import Path

import duckdb
import pytest

from relational_profiler import profile, rowsout, write_all
from relational_profiler.cli import demo_path, main
from relational_profiler.loader import InputError

from conftest import saved, table_statements, write_csv
from test_sql_rows import COUNTED, mixed_date_tables, mixed_dates


def read(path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def with_files(folder: Path, data, **how):
    """profile() with rows_out=folder: every finding is in the list, and the file of a finding holds the rows it counts."""
    p = profile(data, rows_out=folder, **how)
    listed, wrong = read(folder / "findings.csv"), {}
    assert [(x["no"], x["kind"], x["finding"]) for x in listed] == [(str(i), f["kind"], f["message"]) for i, f in enumerate(p.data["findings"], 1)]
    assert {x["file"] for x in listed if x["file"]} == {f.name for f in p.saved_rows["files"]} and not p.saved_rows["failed"]
    for f, x in zip(p.data["findings"], listed):
        assert not x["file"] or len(read(folder / x["file"])) == int(x["rows_in_file"]) > 0
        if x["file"] and (int(x["rows_in_file"]) < f["rows"] if f["kind"] == "duplicates" else int(x["rows_in_file"]) != f["rows"]):
            wrong[x["finding"]] = x["rows_in_file"]
    assert not wrong
    return p


def few_rows(folder: Path, data, monkeypatch, **how) -> None:
    """With an end after two rows, and a source that cannot answer the first question: the list says so, and the files after it are
    written all the same."""
    monkeypatch.setattr(rowsout, "MOST", 2)
    asked, real = [], rowsout._about

    def first_breaks(d, f):
        about = real(d, f)
        if about.get("sql"):
            asked.append(about["sql"])
            return {**about, "sql": "SELECT * FROM no_such_table_here"} if len(asked) == 1 else about
        return about

    monkeypatch.setattr(rowsout, "_about", first_breaks)
    p = profile(data, rows_out=folder, **how)
    monkeypatch.undo()
    broken, *written = [x for x in read(folder / "findings.csv") if x["file"] or x["note"].startswith("could not be listed")]
    assert p.saved_rows["failed"] == 1 and broken["note"].startswith("could not be listed: ") and not broken["file"], broken
    assert len(written) == len(asked) - 1 and any(x["note"] == "the first 2" for x in written[:-1])
    for x in written:
        assert len(read(folder / x["file"])) == int(x["rows_in_file"]) <= 2
        assert x["note"] == "the first 2" or int(x["rows_in_file"]) >= int(x["rows"])


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    folder = tmp_path_factory.mktemp("rows")
    return with_files(folder, demo_path()), folder


def rows_of(folder, start: str) -> list[dict]:
    """The rows of the finding whose text starts like this."""
    return read(folder / next(x["file"] for x in read(folder / "findings.csv") if x["finding"].startswith(start)))


def test_the_files_of_the_demo_data(demo):
    p, folder = demo
    assert len(p.saved_rows["files"]) == 13 and p.saved_rows["path"] == str(folder)
    assert [(r["order_id"], r["customer_id"]) for r in rows_of(folder, "orders.customer_id: 3 rows")] == [("150", "62"), ("45", "61"), ("46", "61")]
    assert rows_of(folder, "customers.zip decides customers.city")[0] == {
        "customer_id": "33", "name": "Leo Dalton", "email": "leo.dalton33@example.com", "city": "Tacoma", "zip": "98101", "signup_date": "2025-05-22",
        "segment": "trade", "usual_city": "Seattle"}
    assert [r["name"] for r in rows_of(folder, "customers: 1 group of rows")] == ["Sam Ellis", "Sam Ellsi"]
    assert rows_of(folder, "products.name: 1 value has broken letters")[0]["name"] == "DÃ©cor brush 27"
    assert p.saved_rows["personal"] == ["customers.email", "customers.name", "employees.name"]
    notes = [x for x in read(folder / "findings.csv") if x["severity"] == "note"]
    assert notes and not any(x["file"] or x["note"] for x in notes)  # nothing to list, so nothing to explain


@pytest.mark.parametrize("what", list(COUNTED))
@pytest.mark.parametrize("engine", ["duckdb", "sqlite", "csv"])
def test_a_file_holds_the_counted_rows(tmp_path, engine, what):
    tables, keys, check = COUNTED[what]
    path = tmp_path / f"shop.{engine}"
    if engine == "csv":
        for name, rows in tables().items():
            write_csv(path, name, list(rows[0]), [list(r.values()) for r in rows])
    else:
        con = duckdb.connect(str(path)) if engine == "duckdb" else sqlite3.connect(path)
        for s in table_statements(tables(), {int: "INTEGER", float: "DECIMAL(14, 4)", str: "VARCHAR(200)", dt.date: "DATE"}, keys=keys):
            con.execute(s)
        con.commit()
        con.close()
    p = with_files(tmp_path / "rows", path)
    assert len(p.saved_rows["files"]) >= 3


@pytest.mark.parametrize("engine, time, more", [
    ("duckdb", "TIMESTAMP", {}), ("duckdb", "TIMESTAMPTZ", {"time_as": "'{}+00:00'"}), ("duckdb", "VARCHAR", {"day": "VARCHAR", "day_style": "%d.%m.%Y"}),
    ("sqlite", "TEXT", {"day": "TEXT", "day_style": "%d.%m.%Y", "time_style": "%d.%m.%Y %H:%M"}), ("sqlite", "TIMESTAMP", {})])
def test_dates_of_every_kind(tmp_path, date_config, engine, time, more):
    path = tmp_path / f"shop.{engine}"
    con = duckdb.connect(str(path)) if engine == "duckdb" else sqlite3.connect(path)
    for s in mixed_date_tables(time, **more):
        con.execute(s)
    con.commit()
    con.close()
    p = with_files(tmp_path / "rows", path, config=date_config)
    assert len([f for f in p.data["findings"] if f["kind"] in ("dates", "check") and f["rows"]]) >= 8


@pytest.mark.parametrize("as_text", [False, True])
@pytest.mark.parametrize("styles", [["%d.%m.%Y"], ["%m/%d/%Y", "%m/%d/%Y %H:%M"], ["%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M"], ["%Y-%m-%d", "%Y-%m-%d %H:%M:%S"]])
def test_dates_in_files(tmp_path, date_config, styles, as_text):
    """CSV files have them as the profiler read them. In a database that has them as text they are text again, also where a column has them
    in more than one way: the SQL is written for text, and still finds its rows."""
    data = tmp_path / "data"
    for name, (columns, rows) in mixed_dates().items():
        cols = [c.split()[0] for c in columns.split(", ")]
        write_csv(data, name, cols, [[v if isinstance(v, int) else v.strftime(styles[i % len(styles)]) for v in r] for i, r in enumerate(rows)])
    if as_text:
        con = duckdb.connect(str(tmp_path / "text.duckdb"))
        for f in data.iterdir():
            con.execute(f"CREATE TABLE {f.stem} AS FROM read_csv('{f.as_posix()}', all_varchar = true, header = true)")
        con.close()
    p = with_files(tmp_path / "rows", tmp_path / "text.duckdb" if as_text else data, config=date_config)
    late = rows_of(tmp_path / "rows", "orders.shipped_on >= orders.ordered_at")
    assert len(p.saved_rows["files"]) >= 8 and late
    ways = [*styles, "%Y-%m-%d %H:%M:%S"] if as_text else ["%Y-%m-%d", "%Y-%m-%d %H:%M:%S"]
    assert all(any(fits(r["shipped_on"], s) for s in ways) for r in late), late


def fits(text: str, style: str) -> bool:
    try:
        return bool(dt.datetime.strptime(text, style))
    except ValueError:
        return False

def shop(folder: Path) -> Path:
    """People with a password and a birthday that orders copy, and an order of nobody."""
    people = [[str(i), f"Ann Smith{i}", f"ann{i}@mail.test", f"s3cret{i * 7919 % 9973}x", f"{1950 + i % 50}-0{i % 9 + 1}-1{i % 10}"] for i in range(1, 61)]
    write_csv(folder, "customers", ["customer_id", "full_name", "email", "password", "date_of_birth"], people)
    write_csv(folder, "orders", ["order_id", "customer_id", "contact_email", "date_of_birth", "password"], [
        [str(i), "999" if i == 7 else str(i % 60 + 1), f"ann{i % 60 + 1}@mail.test", "1931-01-01" if i in (3, 4) else people[i % 60][4], people[i % 60][3]]
        for i in range(1, 241)])
    return folder


@pytest.mark.parametrize("source", ["csv", "sqlite", "sqlite text", "pandas"])
def test_values_that_could_not_be_read(tmp_path, source):
    """60 EUR among the amounts, next week among the days: the file of a finding holds the rows that it counts, neither more nor fewer. An order with
    such a line has no total that could be checked, two weights of 12 kg and 13 kg are not the same, and 12 kg and 12 kg are."""
    lines = [[i, (i - 1) // 3 + 1, 5 + i % 7 * 1.5] for i in range(1, 361)]
    day = [dt.date(2024, 1, 1) + dt.timedelta(days=i) for i in range(300)]
    orders = [[o, str(day[o]), str(day[o + o % 9]), 3, sum(a for _, x, a in lines if x == o)] for o in range(1, 121)]
    orders[8][4] += 5                                                 # a wrong total, a wrong count, and one shipped too early
    orders[20][3], orders[30][2] = 7, str(day[2])
    lines[13][2], orders[40][1], orders[50][4] = "60 EUR", "next week", "two"
    log = [["Oslo" if i % 2 else "Bonn", i * 7 % 190, i / 4] for i in range(1, 161)]
    log += [["Oslo", 500, "12 kg"], ["Oslo", 500, "13 kg"], ["Rome", 501, 3.5], ["Rome", 501, 3.5], ["Bonn", 502, "12 kg"], ["Bonn", 502, "12 kg"]]
    tables = {"orders": (["order_id", "ordered", "shipped", "line_count", "total"], orders), "order_lines": (["line_id", "order_id", "amount"], lines),
              "scale_log": (["town", "no", "weight"], log)}
    data = tmp_path / "shop"
    if source == "csv":
        for name, (head, rows) in tables.items():
            write_csv(data, name, head, rows)
    elif source == "pandas":
        pd = pytest.importorskip("pandas")
        data = {name: pd.DataFrame(rows, columns=head).astype({c: str for i, c in enumerate(head) if any(isinstance(r[i], str) for r in rows)}) for name, (head, rows) in tables.items()}
    else:
        data = tmp_path / "shop.db"
        con = sqlite3.connect(data)
        for name, (head, rows) in tables.items():
            kinds = ["TEXT" if source == "sqlite text" or isinstance(v, str) else "REAL" if isinstance(v, float) else "INTEGER" for v in rows[0]]
            con.execute(f"CREATE TABLE {name} ({', '.join(f'{c} {k}' for c, k in zip(head, kinds))})")
            con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(head))})", [[str(v) for v in r] if source == "sqlite text" else r for r in rows])
        con.commit()
        con.close()
    own = [("never_empty: order_lines.amount", 0), ("between: orders.total\n    min: 40", sum(o[4] < 40 for o in orders if o[4] != "two")),
           ("condition: order_lines\n    sql: amount > 6", sum(x[2] <= 6 for x in lines if x[2] != "60 EUR")), ("compare: orders.ordered <= orders.shipped", 1)]
    own = own[:{"csv": 4, "pandas": 1}.get(source, 3)]  # a column of a DataFrame that holds texts stays one, and so do the days of SQLite, with a word among them
    config = "checks:\n" + "".join(f"  - {x}\n" for x, _ in own) + "totals:\n  - orders.line_count = count(order_lines)\n"
    p = with_files(tmp_path / "rows", data, config=saved(tmp_path, config))
    totals = {"orders.line_count = count(order_lines)": 1, "orders.total = sum(order_lines.amount)": 1}
    assert {t["id"]: t["mismatches"] for t in p.data["totals"]} == totals
    assert [c["exceptions"] for c in p.data["checks"]] == [n for _, n in own]
    copies = [f for f in p.data["findings"] if "copies" in f["message"] or "same in every column" in f["message"]]
    assert [f["rows"] for f in copies if f["table"] == "scale_log"] == [2], copies


def test_personal_data_and_passwords(folder, tmp_path):
    p = with_files(tmp_path / "open", shop(folder))
    assert "orders.contact_email" in p.saved_rows["personal"] and not any("password" in c for c in p.saved_rows["personal"])
    orphan = rows_of(tmp_path / "open", "orders.customer_id: 1 row")[0]
    assert (orphan["contact_email"], orphan["password"]) == ("ann8@mail.test", "(hidden)")
    p = with_files(tmp_path / "masked", folder, mask_pii=True)
    assert p.saved_rows["personal"] == [] and len(p.saved_rows["files"]) >= 2
    orphan = rows_of(tmp_path / "masked", "orders.customer_id: 1 row")[0]
    assert orphan == {"order_id": "7", "customer_id": "999", "contact_email": "(hidden)", "date_of_birth": "(hidden)", "password": "(hidden)"}
    copies = rows_of(tmp_path / "masked", "orders.date_of_birth copies")
    assert [r["order_id"] for r in copies] == ["3", "4"] and {v for r in copies for k, v in r.items() if "birth" in k} == {"(hidden)"}
    assert any(k.startswith("customers_") for k in copies[0])  # the birthday of the customer stands next to the one of the order
    for f in (tmp_path / "masked").iterdir():
        text = f.read_text("utf-8-sig")
        assert "@mail.test" not in text and "s3cret" not in text and "1931" not in text, f.name
    assert not any("s3cret" in f.read_text("utf-8-sig") for f in (tmp_path / "open").iterdir())


def test_a_second_run_replaces_the_files_of_the_first(folder, tmp_path):
    out = tmp_path / "rows"
    first = with_files(out, shop(folder))
    (out / "mine.csv").write_text("kept", "utf-8")
    orders = (folder / "orders.csv").read_text("utf-8").replace("7,999,", "7,8,")
    (folder / "orders.csv").write_text(orders, "utf-8", newline="")
    second = with_files(out, folder)
    assert len(second.saved_rows["files"]) < len(first.saved_rows["files"])
    assert {f.name for f in out.iterdir()} == {f.name for f in second.saved_rows["files"]} | {"findings.csv", "mine.csv"}


def test_folders_that_are_refused(folder, tmp_path):
    shop(folder)
    before = sorted(f.name for f in folder.iterdir())
    with pytest.raises(InputError, match="the folder of the data"):
        profile(folder, rows_out=folder)
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "findings.csv").write_text("a,b\n1,2\n", "utf-8")
    with pytest.raises(InputError, match="is not a list of findings"):
        profile(folder, rows_out=tmp_path / "other")
    with pytest.raises(InputError, match="is a file"):
        profile(folder, rows_out=tmp_path / "other" / "findings.csv")
    assert sorted(f.name for f in folder.iterdir()) == before and (tmp_path / "other" / "findings.csv").read_text("utf-8") == "a,b\n1,2\n"


def test_a_folder_among_the_data_is_no_table(folder):
    """The rows of one run and the pages of another, both written into the folder of the data."""
    before = profile(shop(folder)).data
    profile(folder, rows_out=folder / "wrong rows")
    write_all(folder, folder / "relational-profiler-pages")
    after = profile(folder).data
    assert [t["name"] for t in after["tables"]] == [t["name"] for t in before["tables"]] and after["findings"] == before["findings"]
    write_csv(folder / "audit", "findings", ["finding_id", "text"], [[i, f"text {i}"] for i in range(9)])  # somebody else's
    assert "audit" in [t["name"] for t in profile(folder).data["tables"]]


@pytest.mark.parametrize("option, says", [(["--sample", "50"], "every row must be read"), (["--quick"], "every row must be read"),
                                          (["--no-values"], "--no-values writes no value"), (["--print-only"], "--rows-out")])
def test_options_that_do_not_go_together(folder, tmp_path, capsys, option, says):
    assert main(["profile", str(shop(folder)), "--rows-out", str(tmp_path / "rows"), *option]) == 2
    assert says in capsys.readouterr().err and not (tmp_path / "rows").exists()


@pytest.mark.parametrize("engine", ["csv", "sqlite"])
def test_a_file_has_an_end_and_one_that_fails_stops_nothing(tmp_path, monkeypatch, engine):
    if engine == "csv":
        for name, rows in COUNTED["values"][0]().items():
            write_csv(tmp_path / "shop", name, list(rows[0]), [list(r.values()) for r in rows])
    else:
        con = sqlite3.connect(tmp_path / "shop")
        for s in table_statements(COUNTED["values"][0](), {int: "INTEGER", float: "DECIMAL(14, 4)", str: "VARCHAR(200)", dt.date: "DATE"}, keys=False):
            con.execute(s)
        con.commit()
        con.close()
    few_rows(tmp_path / "rows", tmp_path / "shop", monkeypatch)

def test_a_duckdb_file_with_schemas(tmp_path):
    """The SQL names the schema, and runs in the database as it is shown."""
    path = tmp_path / "shop.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA crm")
    con.execute("CREATE TABLE crm.customers AS SELECT i AS customer_id, 'N' || i AS name FROM range(1, 51) t(i)")
    con.execute("CREATE TABLE orders AS SELECT i AS order_id, i % 53 + 1 AS customer_id FROM range(1, 301) t(i)")
    con.close()
    p = with_files(tmp_path / "rows", path)
    [link], con = p.accepted_links, duckdb.connect(str(path), read_only=True)
    assert link["parent"]["table"] == "crm.customers" and "FROM crm.customers" in link["health"]["orphans"]["sql"]
    assert len(con.execute(link["health"]["orphans"]["sql"]).fetchall()) == link["health"]["orphans"]["rows"] > 0
    con.close()


def test_dataframes_and_a_dump(folder, tmp_path):
    pd = pytest.importorskip("pandas")
    shop(folder)
    frames = {f.stem: pd.read_csv(f) for f in folder.iterdir()}
    with_files(tmp_path / "frames", frames)
    assert rows_of(tmp_path / "frames", "orders.customer_id: 1 row")[0]["order_id"] == "7"
    dump = tmp_path / "shop.sql"
    dump.write_text("-- MySQL dump 10.13\n" + ";\n".join(table_statements(
        {"customers": [{"customer_id": i, "name": f"N{i}"} for i in range(1, 51)], "orders": [{"order_id": i, "customer_id": i % 53 + 1} for i in range(1, 301)]},
        {int: "int", str: "varchar(20)"})) + ";\n", "utf-8")
    p = profile(dump, rows_out=tmp_path / "dump")
    x = read(tmp_path / "dump" / "findings.csv")[0]
    assert x["kind"] == "orphans" and x["file"] == "" and "the database that the dump comes from" in x["note"] and p.saved_rows["files"] == []


def test_the_command(folder, tmp_path, capsys):
    out = tmp_path / "rows"
    assert main(["profile", str(shop(folder)), "--json", str(tmp_path / "r.json"), "--rows-out", str(out)]) == 0
    said = capsys.readouterr()
    assert f"files in {out}, one per finding; findings.csv there lists all" in said.out
    assert f"note: the files in {out} hold full rows, with personal data in" in said.err and "s3cret" not in said.out + said.err
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "--rows-out", str(out), "--mask-pii"]) == 0
    assert "personal data in" not in capsys.readouterr().err
