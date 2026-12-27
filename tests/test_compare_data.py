"""compare with the data itself: which rows are new, gone or changed between two states of the same tables. check_moved() also runs
on the servers, in test_databases.py, test_sqlserver.py and test_oracle.py."""

import csv
import datetime as dt
import json
import sqlite3

import duckdb
import pytest

from relational_profiler import compare, profile
from relational_profiler.cli import main
from relational_profiler.diff import same_tables
from relational_profiler.loader import InputError

from conftest import table_statements, write_csv

HEADER = ["customer_id", "name", "city", "credit", "since"]


def customers(n=40, start=1):
    return [[str(i), f"Name {i}", ("Lyon", "Bonn", "Oslo", "Turin")[i % 4], f"{i * 10.5:.2f}", f"2024-{i % 12 + 1:02d}-15"] for i in range(start, start + n)]


def folder(path, rows, table="customers", header=HEADER):
    write_csv(path, table, header, rows)
    return path


def of(changes, table="customers"):
    return next(r for r in changes.data["rows"] if r["table"] == table)


def counts(r):
    return r["added"], r["removed"], r["changed"], r["same"]


def test_rows_that_are_new_gone_and_changed(tmp_path):
    now = customers(42)
    now[4][2], now[9][2] = "Rome", ""  # another city, and none any more
    now[9][3] = "1.00"
    del now[20]  # customer 21
    c = compare(folder(tmp_path / "a", customers()), folder(tmp_path / "b", now))
    r = of(c)
    assert r["key"] == ["customer_id"] and counts(r) == (2, 1, 2, 37) and (r["before"], r["now"]) == (40, 41)
    assert r["added_keys"] == ["41", "42"] and r["removed_keys"] == ["21"]
    by_column = {x["column"]: x for x in r["columns"]}
    assert {k: x["rows"] for k, x in by_column.items()} == {"city": 2, "credit": 1}
    assert {"key": "5", "before": "Bonn", "now": "Rome"} in by_column["city"]["examples"]
    assert {"key": "10", "before": "Oslo", "now": None} in by_column["city"]["examples"]
    assert c.failures("rows") == ["customers: 2 new, 1 gone, 2 changed (city 2, credit 1), 37 the same"]
    page = c.html()
    assert '<a href="#rows-0">' in page and "Matched by" in page and "<code>Rome</code>" in page and '<span class="muted">empty</span>' in page


def test_nothing_changed(tmp_path):
    rows = customers()
    c = compare(folder(tmp_path / "a", rows), folder(tmp_path / "b", rows[::-1]))  # another order is no change
    assert counts(of(c)) == (0, 0, 0, 40) and c.failures(["rows", "orphans", "values"]) == []
    assert "Nothing changed: the same problems, rows, tables" in c.html()


def test_a_table_without_a_key_is_compared_as_whole_rows(tmp_path):
    rows = [[("ham", "egg", "tea")[i % 3], str(i % 2)] for i in range(30)]  # each row five times
    now = rows[1:] + [["pie", "1"], ["pie", "1"]]
    c = compare(folder(tmp_path / "a", rows, "sales", ["item", "qty"]), folder(tmp_path / "b", now, "sales", ["item", "qty"]))
    r = of(c, "sales")
    assert r["key"] is None and counts(r) == (2, 1, 0, 29) and "no key tells the rows apart" in r["note"]
    assert "2 new, 1 gone, 29 the same" in c.failures("rows")[0]


def test_a_key_that_was_given_out_again_is_not_used(tmp_path):
    """The same rows were loaded again and got other numbers: that is not a change of every row."""
    rows = customers()
    again = [[str(int(r[0]) % 40 + 1), *r[1:]] for r in rows]
    c = compare(folder(tmp_path / "a", rows), folder(tmp_path / "b", again))
    r = of(c)
    assert counts(r) == (0, 0, 0, 40) and r["key"] is None and "another customer_id now" in r["note"]


def test_every_row_changed_in_one_column_is_a_change(tmp_path):
    """The key still says the same: only the names are other ones, for every row."""
    now = [[r[0], r[1].upper(), *r[2:]] for r in customers()]
    r = of(compare(folder(tmp_path / "a", customers()), folder(tmp_path / "b", now)))
    assert r["key"] == ["customer_id"] and counts(r) == (0, 0, 40, 0) and [x["column"] for x in r["columns"]] == ["name"]
    assert r["note"] == "every row has another name; without it, nothing changed"


def test_the_time_of_the_export_does_not_hide_other_changes(tmp_path, capsys):
    """All rows count as changed, and the report says in how many of them something else did."""
    def export(side, rows, at, run):
        return folder(tmp_path / side, [[*r, at, run] for r in rows], header=[*HEADER, "exported_at", "run"])

    now = customers(42)
    now[4][2], now[9][2], now[9][3] = "Rome", "", "1.00"
    old, new = export("a", customers(), "2026-11-30 08:00:00", "17"), export("b", now, "2026-12-31 08:00:00", "18")
    c = compare(old, new)
    assert counts(of(c)) == (2, 0, 40, 0) and of(c)["note"] == "every row has another exported_at and run; without them, 2 rows changed and 38 are the same"
    for text in (c.markdown(), c.html()):
        assert "Every row has another exported_at and run; without them, 2 rows changed and 38 are the same" in text
    assert main(["compare", str(old), str(new), "--out", str(tmp_path / "c.html"), "--fail-on", "rows"]) == 1
    assert "without them, 2 rows changed" in capsys.readouterr().out
    # not in all of them; and few rows say nothing about what is usual
    some = [[*r, "2026-12-31 08:00:00" if i else "2026-11-30 08:00:00", "17"] for i, r in enumerate(now[:40])]
    c = compare(old, folder(tmp_path / "c", some, header=[*HEADER, "exported_at", "run"]))
    assert of(c)["note"] == "nearly every row has another exported_at; without it, 2 rows changed and 38 are the same"
    few = [export(side, customers(12), at, "17") for side, at in (("d", "2026-11-30 08:00:00"), ("e", "2026-12-31 08:00:00"))]
    assert of(compare(*few))["note"] is None


def test_a_key_of_two_columns(tmp_path):
    rows = [[str(o), str(p), "3", f"{o + p}.50"] for o in range(1, 11) for p in (1, 2, 3)]
    now = [r[:] for r in rows]
    now[4][2] = "7"
    head = ["order_id", "product_id", "quantity", "price"]
    r = of(compare(folder(tmp_path / "a", rows, "lines", head), folder(tmp_path / "b", now, "lines", head)), "lines")
    assert sorted(r["key"]) == ["order_id", "product_id"] and counts(r) == (0, 0, 1, 29)
    assert r["columns"][0]["examples"] == [{"key": "2, 2", "before": 3, "now": 7}]


def sqlite_of(path, rows, types=("INTEGER PRIMARY KEY", "TEXT", "TEXT", "REAL", "TEXT"), name="Customers"):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute(f"CREATE TABLE {name} ({', '.join(f'{c} {t}' for c, t in zip(HEADER, types))})")
    con.executemany(f"INSERT INTO {name} VALUES (?, ?, ?, ?, ?)", [[x or None for x in r] for r in rows])
    con.commit()
    con.close()
    return path


def test_two_kinds_of_storage_hold_the_same_rows(tmp_path):
    """After moving a database: other types and other capitals in the names, and no row is different."""
    rows = [[*r[:4], r[4] + " 00:00:00"] for r in customers()]
    parquet = tmp_path / "p" / "customers.parquet"
    parquet.parent.mkdir()
    con = duckdb.connect()
    con.execute("CREATE TABLE t (customer_id INTEGER, name VARCHAR, city VARCHAR, credit DECIMAL(12, 3), since TIMESTAMP)")
    con.executemany("INSERT INTO t VALUES (?, ?, ?, ?, ?)", rows)
    con.execute(f"COPY t TO '{parquet.as_posix()}' (FORMAT parquet)")
    con.close()
    kinds = [folder(tmp_path / "csv", customers()), sqlite_of(tmp_path / "s.db", rows), parquet]
    for old in kinds:
        for new in kinds:
            c = compare(old, new)
            assert counts(c.data["rows"][0]) == (0, 0, 0, 40), (old, new, c.data["rows"][0])
            assert not c.data["tables_added"] and not c.data["tables_removed"], (old, new)


def moved_tables() -> dict:
    names, cities = ("Zoë Müller", "José Peña", "Anna Weiß", "Łukasz O'Hara", "Bo"), ("Lyon", "Bonn", "Oslo", "Turin")
    day = dt.date(2024, 1, 15)
    return {"customers": [{"customer_id": i, "name": f"{names[i % 5]} {i}", "city": cities[i % 4], "credit": i * 10.5, "since": day + dt.timedelta(days=i)}
                          for i in range(1, 41)],
            "orders": [{"order_id": i, "customer_id": i % 40 + 1, "note": f"leave at door {i}" if i % 3 else None, "total": i * 7.25,
                        "ordered_on": day + dt.timedelta(days=100 + i)} for i in range(1, 121)]}


def check_moved(folder, url, run, own: str = "", **how):
    """moved_tables() in files and on a server, and no row is different, until some are. run(sql): as the owner of the tables; own: what
    stands before their names; how: the options for the server."""
    files, tables = folder / "files", moved_tables()
    for name, rows in tables.items():
        write_csv(files, name, list(rows[0]), [list(r.values()) for r in rows])

    def rows_of(c) -> dict:
        assert not c.data["tables_added"] and not c.data["tables_removed"]
        return {r["table"].lower(): r for r in c.data["rows"]}

    for old, new in ((files, url), (url, files), (url, url)):
        c = compare(old, new, **how)
        assert {t: counts(r) for t, r in rows_of(c).items()} == {t: (0, 0, 0, len(rows)) for t, rows in tables.items()}, c.data["rows"]
        assert c.failures(["rows", "values", "orphans"]) == []
    run(f"UPDATE {own}customers SET city = 'Rome', credit = 1.25 WHERE customer_id = 7")
    run(f"DELETE FROM {own}orders WHERE order_id = 3")
    c = compare(files, url, **how)
    found = rows_of(c)
    assert counts(found["customers"]) == (0, 0, 1, 39) and counts(found["orders"]) == (0, 1, 0, 119)
    assert {x["column"].lower(): (x["examples"][0]["key"], x["examples"][0]["before"], x["examples"][0]["now"]) for x in found["customers"]["columns"]} == {
        "city": ("7", "Turin", "Rome"), "credit": ("7", 73.5, 1.25)}
    assert found["orders"]["removed_keys"] == ["3"]
    password = str(url).rpartition("@")[0].rpartition(":")[2]
    assert not password or not any(password in text for text in (c.html(), c.markdown(), c.to_json()))
    return c


@pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
def test_data_moved_from_files_into_a_database(tmp_path, engine):
    path = tmp_path / f"shop.{engine}"
    make = table_statements(moved_tables(), {int: "INTEGER", float: "DECIMAL(14, 4)", str: "VARCHAR(200)", dt.date: "DATE"})
    connect = sqlite3.connect if engine == "sqlite" else duckdb.connect

    def run(*statements):
        con = connect(str(path))
        for s in statements:
            con.execute(s)
        con.commit()
        con.close()

    run(*make)
    check_moved(tmp_path, path, run)


def test_numbers_written_with_fewer_digits_are_the_same(tmp_path):
    def table(path, form):
        return folder(path, [[str(i), form(i / 7 * 100)] for i in range(1, 61)], "rates", ["rate_id", "rate"])

    full, fifteen, two = table(tmp_path / "a", repr), table(tmp_path / "b", lambda x: f"{x:.15g}"), table(tmp_path / "c", lambda x: f"{x:.2f}")
    assert counts(of(compare(full, fifteen), "rates")) == (0, 0, 0, 60)
    assert of(compare(full, two), "rates")["changed"] > 40  # rounded to cents: other numbers


def test_large_amounts_that_differ_by_a_cent_are_not_the_same(tmp_path):
    rows = [[str(i), f"{98765432100 + i}.25"] for i in range(1, 41)]
    now = [r[:] for r in rows]
    now[7][1] = now[7][1].replace(".25", ".26")
    assert counts(of(compare(folder(tmp_path / "a", rows, "t", ["id", "amount"]), folder(tmp_path / "b", now, "t", ["id", "amount"])), "t")) == (0, 0, 1, 39)


def test_leading_zeros_that_got_lost_are_a_change(tmp_path):
    """02139 opened in a spreadsheet becomes 2139."""
    rows = [[str(i), f"0{2100 + i}"] for i in range(1, 41)]
    lost = [[a, b.lstrip("0")] for a, b in rows]
    r = of(compare(folder(tmp_path / "a", rows, "t", ["id", "box"]), folder(tmp_path / "b", lost, "t", ["id", "box"])), "t")
    assert r["changed"] == 40 and r["columns"][0]["examples"][0] == {"key": "1", "before": "02101", "now": 2101}


def test_one_stray_text_does_not_change_every_number(tmp_path):
    """One 'unknown' makes the column of a file text; the numbers beside it are the same as before."""
    rows, now = customers(), customers()
    now[3][3] = "unknown"
    r = of(compare(folder(tmp_path / "a", rows), folder(tmp_path / "b", now)))
    assert counts(r) == (0, 0, 1, 39) and r["columns"][0]["column"] == "credit"


def test_the_names_of_the_files_may_hold_a_date(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    folder(a, customers(), "customers_2026-01")
    folder(a, [[str(i), str(i % 40 + 1)] for i in range(1, 61)], "orders_2026-01", ["order_id", "customer_id"])
    folder(b, customers(41), "customers_2026-02")
    folder(b, [[str(i), str(i % 40 + 1) if i != 8 else "777"] for i in range(1, 61)], "orders_2026-02", ["order_id", "customer_id"])
    c = compare(a, b)
    assert c.data["renamed"] == {"customers_2026-02": "customers_2026-01", "orders_2026-02": "orders_2026-01"}
    assert not c.data["tables_added"] and counts(of(c, "customers_2026-02")) == (1, 0, 0, 40)
    assert [x["issue"] for x in c.data["problems"]["new"]] == ["orphans: orders_2026-02.customer_id -> customers_2026-02.customer_id"]
    assert [x["link"] for x in c.data["links_changed"]] == ["orders_2026-02.customer_id -> customers_2026-02.customer_id"]
    assert "customers_2026-01 and customers_2026-02" in c.html()


def test_two_single_files_are_one_table(tmp_path):
    rows, now = customers(), customers()
    now[0][2] = "Rome"
    c = compare(folder(tmp_path / "a", rows, "before") / "before.csv", folder(tmp_path / "b", now, "after") / "after.csv")
    assert counts(of(c, "after")) == (0, 0, 1, 39) and c.data["renamed"] == {"after": "before"}


@pytest.mark.parametrize("old, new, same", [
    (["Orders", "items"], ["orders", "items"], {"orders": "Orders"}),
    (["sales_2025", "sales_2026"], ["sales_2026", "sales_2027"], {}),  # which one is which, nobody can say
    (["sales_202501"], ["sales_202502", "sales"], {"sales_202502": "sales_202501"}),
    (["a", "b"], ["a", "c"], {}),
    (["jan"], ["feb"], {"feb": "jan"}),
    (["address1", "x"], ["address2", "x"], {}),  # a number is no date
    (["log_2026_01", "people"], ["log_2026_02", "people"], {"log_2026_02": "log_2026_01"}),
])
def test_same_tables(old, new, same):
    assert same_tables(old, new) == same


def test_values_are_hidden_when_asked(tmp_path):
    header = ["customer_id", "email", "password", "city"]

    def people(secret):
        return [[str(i), f"anna{i}@mail.test" if i != 5 else f"{secret}@mail.test", f"{secret}-{i}-hunter2", "Bonn"] for i in range(1, 41)]

    a, b = folder(tmp_path / "a", people("old"), "people", header), folder(tmp_path / "b", people("new"), "people", header)
    c = compare(a, b)
    r = {x["column"]: x for x in of(c, "people")["columns"]}
    assert r["email"]["examples"][0]["now"] == "new@mail.test" and c.data["personal_data_shown"] == 1
    assert r["password"]["rows"] == 40 and r["password"]["examples"] == []  # that they changed can be said, never what they are
    assert "Shows personal data from 1 column" in c.html()
    for hide in ({"mask_pii": True}, {"include_values": False}):
        c = compare(a, b, **hide)
        assert {x["column"]: x["rows"] for x in of(c, "people")["columns"]} == {"password": 40, "email": 1}
        assert c.data["personal_data_shown"] == 0
        for text in (c.html(), c.to_json(), c.markdown()):
            assert "@mail.test" not in text and "hunter2" not in text
    assert "hunter2" not in compare(a, b).to_json()


def test_the_command_with_two_folders(tmp_path, capsys):
    now = customers(41)
    now[0][2] = "Rome"
    a, b = folder(tmp_path / "a", customers()), folder(tmp_path / "b", now)
    out = [tmp_path / f"c.{x}" for x in ("html", "json", "md")]
    how = ["compare", str(a), str(b), "--out", str(out[0]), "--json", str(out[1]), "--markdown", str(out[2])]
    assert main(how) == 0
    said = capsys.readouterr().out
    assert "customers: 1 new, 0 gone, 1 changed (city 1), 39 the same" in said and "city" in out[2].read_text("utf-8")
    assert json.loads(out[1].read_text("utf-8"))["rows"][0]["changed"] == 1
    assert "compared with a" in out[0].read_text("utf-8")
    assert main([*how, "--fail-on", "rows", "-q"]) == 1
    assert "compared with" in (err := capsys.readouterr().err) and "customers: 1 new" in err
    assert main(["compare", str(a), str(a), "--out", str(out[0]), "--fail-on", "rows", "-q"]) == 0


def test_a_table_that_only_one_side_has_fails_rows(tmp_path):
    a, b = folder(tmp_path / "a", customers()), folder(tmp_path / "b", customers())
    folder(b, [["1", "x"], ["2", "y"]], "notes", ["note_id", "text"])
    assert compare(a, b).failures("rows") == ["notes: only in the newer data"]
    assert compare(b, a).failures("rows") == ["notes: only in the older data"]


def test_a_report_on_one_side_has_no_rows(tmp_path, capsys):
    a, b = folder(tmp_path / "a", customers()), folder(tmp_path / "b", customers(45))
    profile(a).write_json(tmp_path / "a.json")
    c = compare(tmp_path / "a.json", b)
    assert c.data["rows"] is None and c.data["row_counts"] == [{"table": "customers", "before": 40, "now": 45}]
    with pytest.raises(InputError, match="Give the data on both sides"):
        c.failures("rows")
    assert main(["compare", str(tmp_path / "a.json"), str(b), "--out", str(tmp_path / "c.html"), "--fail-on", "rows"]) == 2
    assert not (tmp_path / "c.html").exists()  # nothing that looks like a pass is left behind


def test_dataframes(tmp_path):
    pd = pytest.importorskip("pandas")
    old = pd.DataFrame(customers(), columns=HEADER)
    new = old.copy()
    new.loc[3, "city"] = "Rome"
    c = compare({"customers": old}, {"customers": new})
    assert counts(of(c)) == (0, 0, 1, 39)
    assert "Rows" in c._repr_html_() and "1 changed (city 1)" in c._repr_html_()


def test_what_the_columns_hold(tmp_path):
    header = ["order_id", "status", "phone", "amount", "note"]

    def orders(n, status, empty, amount):
        return [[str(i), status[i % len(status)], "" if i % 100 < empty else f"555-{i:04d}", f"{amount + i % 7}.50", ""] for i in range(1, n + 1)]

    a = folder(tmp_path / "a", orders(400, ["open", "paid", "lost"], 5, 40), "orders", header)
    b = folder(tmp_path / "b", orders(500, ["open", "paid", "returned"], 40, 80), "orders", header)
    c = compare(a, b)
    found = {(x["column"], x["change"], x.get("value")) for x in c.data["values"]}
    assert found == {("status", "new value", "returned"), ("status", "value gone", "lost"), ("phone", "empty values", None), ("amount", "average", None)}
    text = c.markdown()
    assert "5% of the rows were empty, now 40%" in text and "'returned' is new (167 rows)" in text and "the average was 43.49, now 83.49" in text
    assert "no row has 'lost' any more (133 rows had it)" in text
    assert compare(a, a).data["values"] == []


def test_small_moves_of_a_column_are_not_listed(tmp_path):
    import random

    def sample(seed, n):
        rng = random.Random(seed)
        return [[str(i), rng.choice(["open", "paid", "sent"]), "" if rng.random() < 0.05 else f"x{rng.randint(1, 10**6)}", str(rng.randint(1, 100))]
                for i in range(1, n + 1)]

    header = ["order_id", "status", "code_text", "amount"]
    for seed in range(4):
        a, b = folder(tmp_path / f"a{seed}", sample(seed, 200), "orders", header), folder(tmp_path / f"b{seed}", sample(seed + 50, 260), "orders", header)
        assert compare(a, b).data["values"] == [], seed


def test_urls_come_from_the_environment(monkeypatch, tmp_path, capsys):
    a = folder(tmp_path / "a", customers())
    assert main(["compare", str(a), "env:RP_NO_SUCH_VARIABLE", "--out", str(tmp_path / "c.html")]) == 2
    assert "RP_NO_SUCH_VARIABLE" in capsys.readouterr().err
    monkeypatch.setenv("RP_SHOP", "shop")
    assert main(["compare", str(a), "env:RP_SHOP", "--out", str(tmp_path / "c.html")]) == 2
    assert "does not hold a database URL" in capsys.readouterr().err
    monkeypatch.setenv("RP_SHOP", "postgresql://reader:Sup3r-Secret@127.0.0.1:1/shop")
    assert main(["compare", str(a), "env:RP_SHOP", "--out", str(tmp_path / "c.html")]) == 2
    assert "Sup3r-Secret" not in (err := capsys.readouterr().err) and "shell history" not in err


def test_wrong_input_is_said_plainly(tmp_path, capsys):
    a = folder(tmp_path / "a", customers())
    (tmp_path / "people.json").write_text('[{"id": 1}]', encoding="utf-8")
    for bad, why in ((tmp_path / "none", "Path not found"), (tmp_path / "none.json", "There is no file"),
                     (tmp_path / "people.json", "put those of each side into a folder")):
        assert main(["compare", str(a), str(bad), "--out", str(tmp_path / "c.html")]) == 2
        assert why in capsys.readouterr().err
    assert main(["compare", str(a), str(a), "--schema", "x", "--out", str(tmp_path / "c.html")]) == 2
    assert "are for databases" in capsys.readouterr().err
    assert main(["compare", str(a), str(a), "--fail-on", "row"]) == 2
    assert "unknown condition 'row'" in capsys.readouterr().err


def test_the_copy_of_the_older_data_is_deleted(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "temp"))
    (tmp_path / "temp").mkdir()
    a, b = folder(tmp_path / "a", customers()), folder(tmp_path / "b", customers())
    compare(a, b)
    assert list((tmp_path / "temp").iterdir()) == []


def test_odd_names_and_values(tmp_path):
    header = ["the id", 'say "hi"', "o'clock", "Ünïcode", "a,b"]
    rows = [[str(i), f'"{i}"', f"it's {i}", "żółć", "<b>&amp;</b>"] for i in range(1, 31)]
    now = [r[:] for r in rows]
    now[2][1], now[3][2], now[4][3], now[5][4] = 'x"y', "o''", "", "<script>"
    for name, content in (("a", rows), ("b", now)):
        (tmp_path / name).mkdir()
        with open(tmp_path / name / "odd table's.csv", "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows([header, *content])
    c = compare(tmp_path / "a", tmp_path / "b")
    r = c.data["rows"][0]
    assert counts(r) == (0, 0, 4, 26) and {x["column"] for x in r["columns"]} == set(header[1:])
    assert "<script>" not in c.html().split("<main", 1)[1].split("</main>")[0]
