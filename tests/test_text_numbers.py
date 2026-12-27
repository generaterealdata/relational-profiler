"""Numbers that a source with types stores as text: read as in a text file, wherever the data comes from (messy.read_text_numbers, sqlitetext.py)."""

from __future__ import annotations

import random
import sqlite3

import duckdb
import pytest

from relational_profiler import compare, profile
from relational_profiler.conditions import used_as_text

from conftest import write_csv

SOURCES = ["pandas", "csv", "sqlite", "duckdb", "parquet", "dump"]


def shop(n=400) -> dict[str, tuple[list[str], list[list]]]:
    """Orders with a total, and lines that add up to it. The numbers of the lines are texts, and one of them is none."""
    r = random.Random(5)
    orders, lines = [], []
    for o in range(1, n + 1):
        parts = [round(r.uniform(1, 90), 2) for _ in range(r.choice([1, 2, 3]))]
        orders.append([o, r.choice(["new", "paid", "sent"]), round(sum(parts), 2)])
        lines += [[len(lines) + i + 1, o, str(x), r.choice(["36", "38", "40"]), f"{r.randint(0, 9999):04d}", f"1.{r.randint(1, 20)}"] for i, x in enumerate(parts)]
    lines[70][2] = "35 EUR"
    orders[n * 3 // 4][2] += 10
    return {"orders": (["order_id", "status", "total_amount"], orders), "lines": (["line_id", "order_id", "amount", "shoe_size", "promo", "version"], lines)}


def source(folder, kind: str, tables: dict):
    """(the data, a function that runs a query on it)"""
    folder.mkdir(parents=True, exist_ok=True)
    if kind == "csv":
        for name, (head, rows) in tables.items():
            write_csv(folder, name, head, rows)
        return folder, None
    if kind == "sqlite":
        con = sqlite3.connect(folder / "shop.db")
        for name, (head, rows) in tables.items():
            types = ["TEXT" if any(isinstance(x[i], str) for x in rows) else "REAL" if any(isinstance(x[i], float) for x in rows) else "INTEGER" for i in range(len(head))]
            con.execute(f"CREATE TABLE {name} ({', '.join(f'{c} {t}' for c, t in zip(head, types))})")
            con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(head))})", rows)
        con.commit()
        con.close()
        return folder / "shop.db", lambda sql: sqlite3.connect(folder / "shop.db").execute(sql).fetchall()
    if kind == "dump":
        text = "-- PostgreSQL database dump\n"
        for name, (head, rows) in tables.items():
            types = ["text" if any(isinstance(x[i], str) for x in rows) else "numeric" for i in range(len(head))]
            text += f"CREATE TABLE {name} ({', '.join(f'{c} {t}' for c, t in zip(head, types))});\nCOPY {name} ({', '.join(head)}) FROM stdin;\n"
            text += "".join("\t".join("\\N" if v is None else str(v) for v in row) + "\n" for row in rows) + "\\.\n"
        (folder / "shop.sql").write_text(text, encoding="utf-8")
        return folder / "shop.sql", None
    pd = pytest.importorskip("pandas")
    frames = {name: pd.DataFrame(rows, columns=head) for name, (head, rows) in tables.items()}
    if kind == "pandas":
        def run(sql):
            con = duckdb.connect()
            for name, frame in frames.items():
                con.register(name, frame)
            return con.execute(sql).fetchall()

        return frames, run
    path = folder / "shop.duckdb"
    con = duckdb.connect(str(path) if kind == "duckdb" else ":memory:")
    for name, frame in frames.items():
        con.register("frame", frame)
        con.execute(f"CREATE TABLE {name} AS SELECT * FROM frame")
        if kind == "parquet":
            con.execute(f"COPY {name} TO '{(folder / name).as_posix()}.parquet' (FORMAT parquet)")
    con.close()
    if kind == "duckdb":
        return path, lambda sql: duckdb.connect(str(path), read_only=True).execute(sql).fetchall()

    def ask(sql):
        con = duckdb.connect()
        for name in tables:
            con.execute(f"CREATE VIEW {name} AS SELECT * FROM '{(folder / name).as_posix()}.parquet'")
        return con.execute(sql).fetchall()

    return folder, ask


def column(p, table: str, name: str) -> dict:
    return next(c for t in p.data["tables"] if t["name"] == table for c in t["columns"] if c["name"] == name)


def values(p) -> dict[str, dict]:
    return {r["id"]: r for r in p.data["value_checks"]}


@pytest.mark.parametrize("kind", SOURCES)
def test_a_bad_cell_is_reported_and_the_other_numbers_are_used(tmp_path, kind):
    data, run = source(tmp_path / "data", kind, shop())
    p = profile(data, config=False, rows_out=tmp_path / "rows")
    (name, bad), = values(p).items()
    assert name == "lines.amount no numbers" and bad["exceptions"] == 1 and bad["confidence"] == "high"
    assert bad["summary"].endswith("values is not a number: '35 EUR'")
    assert [f["severity"] for f in p.data["findings"] if f["kind"] == "values"] == ["warning"]
    assert column(p, "lines", "amount")["type"] == "decimal"
    assert {c: column(p, "lines", c)["type"] for c in ("promo", "version")} == {"promo": "text", "version": "text" if kind != "csv" else "decimal"}
    if kind != "csv":  # nothing says that a size is an amount
        assert column(p, "lines", "shoe_size")["type"] == "text" and "stored as text; read as numbers" in column(p, "lines", "amount")["warnings"]
    (total,) = p.data["totals"]
    assert total["id"] == "orders.total_amount = sum(lines.amount)" and total["parents_compared"] == 399 and total["mismatches"] == 1
    if run:  # what is shown gives what was counted
        assert len(run(bad["sql"])) == 1 and len(run(total["sql"])) == 1
    if kind != "dump":
        assert {f.name[:3]: len(f.read_text(encoding="utf-8-sig").splitlines()) for f in p.saved_rows["files"]} == {"001": 2, "002": 2}


@pytest.mark.parametrize("kind", ["pandas", "sqlite", "duckdb", "parquet"])
def test_blanks_signs_and_texts_that_an_engine_takes_for_numbers(tmp_path, kind):
    """1_000, inf and 0x1F are numbers for DuckDB, and N/A stands for nothing."""
    tables = shop()
    lines = tables["lines"][1]
    for x in lines:
        x[2] = f"${float(x[2]):,.2f}" if x[2] != "35 EUR" else x[2]
    lines[10][2], lines[20][2], lines[30][2], lines[40][2], lines[50][2] = "1_000", "inf", "", "N/A", None
    data, run = source(tmp_path, kind, tables)
    p = profile(data, config=False, checks=[{"never_empty": "lines.amount"}, {"between": "lines.amount", "min": 5}, {"condition": "lines", "sql": "amount * 2 > 9"}])
    bad = values(p)["lines.amount no numbers"]
    assert bad["exceptions"] == 3 and "'1_000', '35 EUR' and 'inf'" in bad["summary"]
    empty, low, rule = p.data["checks"]
    assert empty["exceptions"] == 3 and low["exceptions"] and rule["exceptions"]
    for r in (bad, empty, low, rule):
        assert len(run(r["sql"])) == r["exceptions"], r["sql"]
    (total,) = p.data["totals"]
    assert len(run(total["sql"])) == total["mismatches"] > 1


def test_what_is_not_an_amount_stays_text(tmp_path):
    """Texts that are numbers in every row, without a name that says it, codes with zeros in front, and a column with many other texts."""
    r = random.Random(1)
    rows = [[i, f"3.{r.randint(1, 30)}", str(r.randint(36, 46)), f"{r.randint(0, 999):05d}", r.choice(["12", "14", "16", "S", "M"]), str(r.randint(1, 9))] for i in range(300)]
    data, _ = source(tmp_path, "duckdb", {"items": (["item_id", "python", "size", "amount_code", "fits", "rating"], rows)})
    p = profile(data, config=False)
    assert {c["name"]: c["type"] for c in p.data["tables"][0]["columns"]} == {"item_id": "text", "python": "text", "size": "text", "amount_code": "text", "fits": "text",
                                                                            "rating": "text"}
    assert not p.data["value_checks"]


def test_amounts_that_are_text_in_every_row_are_numbers(tmp_path):
    """So the total does not vanish when the last bad cell is corrected."""
    tables = shop()
    tables["lines"][1][70][2] = "35.00"
    data, _ = source(tmp_path, "sqlite", tables)
    p = profile(data, config=False)
    assert len(p.data["totals"]) == 1 and column(p, "lines", "amount")["type"] == "decimal" and "lines.amount no numbers" not in values(p)


@pytest.mark.parametrize("kind", ["pandas", "sqlite", "duckdb"])
def test_a_condition_that_needs_the_text(tmp_path, kind):
    """Then the column stays text, and the report still names the bad cell and says why it is left out."""
    data, run = source(tmp_path, kind, shop())
    p = profile(data, config=False, where={"lines": "amount NOT LIKE '%USD'"})
    bad = values(p)["lines.amount no numbers"]
    assert bad["exceptions"] == 1 and "'35 EUR'" in bad["summary"] and len(run(bad["sql"])) == 1
    assert "because your own conditions use its text" in bad["evidence"][0] and not p.data["totals"]
    p = profile(data, config=False, where={"lines": "amount > 0"})  # this one works with the numbers
    assert len(p.data["totals"]) == 1 and column(p, "lines", "amount")["type"] == "decimal"


def test_how_a_condition_uses_a_column():
    assert used_as_text(["a > 0 AND b IS NOT NULL", "c BETWEEN 1 AND 5", "2 < d", "e * f > 1", "g IN (1, 2)"]).isdisjoint("abcdefg")
    assert {"a", "b", "c", "d", "e"} <= used_as_text(["a LIKE '%x'", "b = '5'", "length(c) > 2", "d <> ''", 'e IN (\'1\')'])


def test_a_large_frame_with_one_text_far_down(tmp_path):
    """pandas keeps numbers and one text in such a column, and DuckDB looks at the first rows only."""
    pd = pytest.importorskip("pandas")
    frame = pd.DataFrame({"payment_id": range(1, 5001), "amount": [i % 97 + 0.5 for i in range(5000)]})
    frame["amount"] = frame["amount"].astype(object)
    frame.loc[4500, "amount"] = "35 EUR"
    p = profile({"payments": frame}, config=False)
    assert values(p)["payments.amount no numbers"]["summary"] == "1 of 5,000 values is not a number: '35 EUR'"
    assert column(p, "payments", "amount")["max"] == 96.5 and frame.loc[4500, "amount"] == "35 EUR"


@pytest.mark.parametrize("kind", SOURCES)
def test_another_bad_cell_is_a_change(tmp_path, kind):
    before, now = shop(), shop()
    now["lines"][1][70][2], now["lines"][1][90][2] = "36 EUR", "1.5"
    found = compare(source(tmp_path / "a", kind, before)[0], source(tmp_path / "b", kind, now)[0], config=False)
    r = next(x for x in found.data["rows"] if x["table"] == "lines")
    assert r["changed"] == 2 and [(c["column"], c["rows"]) for c in r["columns"]] == [("amount", 2)]
    assert r["columns"][0]["examples"][0]["before"] == "35 EUR" and r["columns"][0]["examples"][0]["now"] == "36 EUR"


@pytest.mark.parametrize("kind", SOURCES)
def test_hidden_values_are_not_in_the_sql(tmp_path, kind):
    """The query then asks for characters that no number has. For a dump nobody knows how its database says that, so there is no query."""
    tables = shop()
    for i, x in (10, "1_000"), (20, "inf"), (30, "9 kg"), (40, "N/A"):
        tables["lines"][1][i][2] = x
    data, run = source(tmp_path, kind, tables)
    p = profile(data, config=False, include_values=False, checks=[{"never_empty": "lines.amount"}, {"between": "lines.amount", "min": 5}])
    assert not [x for x in ("35 EUR", "1_000", "'inf'", "9 kg") if x in str(p.data) + p.html() + p.markdown()]
    assert values(p)["lines.amount no numbers"]["exceptions"] == 4
    (total,), low = p.data["totals"], p.data["checks"][1]
    if kind == "dump":
        assert total["sql"] is None and low["sql"] is None
    if run:
        assert len(run(total["sql"])) == total["mismatches"] and len(run(low["sql"])) == low["exceptions"] > 0


def test_a_hidden_value_made_of_the_characters_of_a_number(tmp_path):
    tables = shop()
    tables["lines"][1][70][2] = "12-14"
    data, _ = source(tmp_path, "duckdb", tables)
    p = profile(data, config=False, include_values=False)
    assert values(p)["lines.amount no numbers"]["exceptions"] == 1 and p.data["totals"][0]["sql"] is None and "12-14" not in str(p.data)
    assert "'12-14'" in profile(data, config=False).data["totals"][0]["sql"]


def bad_number_tables() -> dict[str, list[dict]]:
    """For a database: the tables of shop() as rows with names."""
    return {name.replace("lines", "order_lines"): [dict(zip(head, row)) for row in rows] for name, (head, rows) in shop(120).items()}


def check_bad_number(p, run) -> None:
    """On a server the text is kept, since its SQL would stop at such a value. The report names the value and says what that means."""
    (bad,) = (r for r in p.data["value_checks"] if r["id"].lower() == "order_lines.amount no numbers")
    assert bad["exceptions"] == 1 and bad["confidence"] == "high" and bad["summary"].endswith("values is not a number: '35 EUR'")
    assert "kept as text, because the database stores it as text, and left out of the totals" in bad["evidence"][0]
    assert len(run(bad["sql"].rstrip(";"))) == 1 and not [t for t in p.data["totals"] if "amount)" in t["id"].lower()]
    assert not [r["id"] for r in p.data["value_checks"] if r["id"].lower().startswith(("order_lines.shoe_size", "order_lines.promo", "order_lines.version"))]
