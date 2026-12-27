"""Lines of a file or a sheet that are no rows of data (a title, a total, the column names again) and broken lines. The rest
of the file is read all the same, and the report says what was left out."""

import datetime as dt
import gzip

import duckdb
import jsonschema
import pytest

from relational_profiler import profile
from relational_profiler.filelines import find_names, names_again, names_are_data
from relational_profiler.loader import load
from relational_profiler.util import joined

from conftest import write_csv, write_sqlite
from test_result import schema

HEAD = "order_id,name,amount,day"
ROWS = [f"{i},Name {i},{i * 3 % 17}.5,2024-01-{i % 28 + 1:02d}" for i in range(1, 41)]
KINDS = ["integer", "text", "decimal", "date"]


def read(folder, text, name="orders.csv"):
    (folder / name).write_bytes(text.encode("utf-8"))
    db = load(folder)
    t = db.tables[0]
    kinds, lines = [c.kind for c in t.columns], [(x.kind, x.rows) for x in t.lines]
    db.close()
    return t, kinds, lines


def lines(*x, end="\n"):
    return end.join(x) + end


def short(x):
    """A name for a case with a long text: pytest puts it into an environment variable, which cannot hold a whole file."""
    return f"{len(x)} characters" if isinstance(x, str) else None


@pytest.mark.parametrize("text, rows, found", ids=short, argvalues=[
    (lines(HEAD, *ROWS), 40, []),
    # above the names
    (lines("Sales report 2024", HEAD, *ROWS), 40, [("above", 1)]),
    (lines("Sales report 2024", "", HEAD, *ROWS), 40, [("above", 1)]),
    (lines("Sales report 2024,,,", ",,,", HEAD, *ROWS), 40, [("above", 1)]),
    (lines("# exported by X", "# 2024", HEAD, *ROWS), 40, [("above", 2)]),
    # inside
    (lines(HEAD, *ROWS[:20], ",,,", *ROWS[20:], ",,,"), 40, [("empty", 2)]),
    (lines(HEAD, *ROWS[:20], HEAD, *ROWS[20:]), 40, [("names_again", 1)]),
    (lines(HEAD, *ROWS[:20], ROWS[20] + ",extra", *ROWS[21:]), 39, [("too_long", 1)]),
    (lines(HEAD, *ROWS[:20], "21,Name 21", *ROWS[21:]), 40, [("too_short", 1)]),
    (lines(HEAD, *ROWS[:20], "21,Smith, John,3.5,2024-01-01", *ROWS[21:]), 39, [("too_long", 1)]),
    # at the end
    (lines(HEAD, *ROWS, "(40 rows affected)"), 40, [("note", 1)]),
    (lines(HEAD, *ROWS, "", "Source: ERP export,,,"), 40, [("note", 1)]),
    (lines(HEAD, *ROWS, "Total,,312.0,"), 40, [("total", 1)]),
    (lines(HEAD, *ROWS) + "41,Nam", 41, [("cut_off", 1)]),
    # at the end, and with more values than there are columns: DuckDB takes such a line for the column names
    (lines(HEAD, *ROWS[:39], ROWS[39] + ",extra"), 39, [("too_long", 1)]),
    (lines(HEAD, *ROWS[:38], ROWS[38] + ",x", ROWS[39] + ",y"), 38, [("too_long", 2)]),
    (lines(HEAD, *ROWS * 20, ROWS[39] + ",extra"), 800, [("too_long", 1)]),
    (lines(HEAD, *ROWS, "Total,,312.0,,1"), 40, [("too_long", 1)]),
    (lines(HEAD, *ROWS[:39], ROWS[39] + ",,,"), 40, []),
    (lines("Sales report 2024", HEAD, *ROWS[:39], ROWS[39] + ",extra"), 39, [("above", 1), ("too_long", 1)]),
    (lines(HEAD, *ROWS[:30], HEAD + ",city", *[x + ",Oslo" for x in ROWS[30:]]), 30, [("too_long", 11)]),  # a new column
    # a quote that is opened and not closed must not take the lines after it along
    (lines(HEAD, '1,"Name, 1",3.5,2024-01-02', *ROWS[1:20], '21,"Name 21,3.5,2024-01-01', *ROWS[21:]), 40, [("open_quote", 1)]),
    (lines(HEAD, *ROWS[:20], '21,"Name 21,3.5,2024-01-01', *ROWS[21:30], '31,"Name, 31",3.5,2024-01-02', *ROWS[31:]), 40, [("open_quote", 1)]),
    (lines(HEAD, *ROWS[:20], '21,"Name 21,3.5,2024-01-01', *ROWS[21:30], '31,"Name\n31",3.5,2024-01-02', *ROWS[31:]), 40, [("open_quote", 1)]),
    (lines(HEAD, '1,"Name 1,3.5,2024-01-02', '2,"Name 2,3.5,2024-01-02', '3,"Name, 3",3.5,2024-01-02', *ROWS[3:]), 40, [("open_quote", 2)]),
    (lines(HEAD, '1,"Name, 1",3.5,2024-01-02', *ROWS[1:39], '40,"Name 40,3.5,2024-01-01'), 40, [("open_quote", 1)]),
    (lines(HEAD, '1,"Name, 1",3.5,2024-01-02', *ROWS[1:39]) + '40,"Name 4', 40, [("cut_off", 1)]),
    (lines(HEAD, '1,"Name, 1",3.5,2024-01-02', *ROWS[1:20], '21,"Name, 21,3.5,2024-01-01', *ROWS[21:]), 39, [("too_long", 1), ("open_quote", 1)]),
    # values of several lines are fine
    (lines(HEAD, *ROWS[:20], '21,"Name\n21",3.5,2024-01-01', *ROWS[21:]), 40, []),
    (lines(HEAD, *ROWS[:20], '21,"Name\n21" ,3.5,2024-01-01', *ROWS[21:39], ROWS[39] + ",x"), 39, [("too_long", 1)]),
    # written in another way, and nothing wrong with it
    (lines(HEAD, *ROWS).replace(",", ";"), 40, []),
    (lines(HEAD, *ROWS).replace(",", "\t"), 40, []),
    (lines(HEAD, *ROWS).replace(",", "|"), 40, []),
    (lines(HEAD, *ROWS).replace(",", ", "), 40, []),
    (lines("sep=;", HEAD, *ROWS).replace(",", ";"), 40, []),
    (lines(*[x + "," for x in (HEAD, *ROWS)]), 40, []),
    ("\ufeff" + lines(HEAD, *ROWS), 40, []),
    (lines(HEAD, *ROWS, end="\r"), 40, []),
    (HEAD + "\r\n" + lines(*ROWS[:20]) + lines(*ROWS[20:], end="\r\n"), 40, []),
    (lines(HEAD, *ROWS[:20], "21,Na\0me 21,3.5,2024-01-01", *ROWS[21:]), 40, []),
    (lines(HEAD, *ROWS[:20], "21," + "x" * 3_000_000 + ",3.5,2024-01-01", *ROWS[21:]), 40, []),
])
def test_the_rows_of_a_file_with_other_lines_in_it(folder, text, rows, found):
    t, kinds, said = read(folder, text)
    assert [c.name for c in t.columns] == HEAD.split(",") and kinds == KINDS
    assert (t.row_count, said) == (rows, found)


def test_a_last_line_of_texts_with_one_value_too_many(folder):
    t, _, said = read(folder, lines("name,city", *[f"Name {i},{'Oslo' if i % 2 else 'Lund'}" for i in range(8)], "Name 9,Oslo,x"))
    assert ([c.name for c in t.columns], t.row_count, said) == (["name", "city"], 8, [("too_long", 1)])


@pytest.mark.parametrize("rows", [["2024-01-02,Rent,Ann,3.5", "2024-01-04,Food,Ben,5.5"], []])
def test_what_stands_above_a_small_table(folder, rows):
    """More lines above the table than rows in it: they are left out all the same, and the report says so."""
    t, _, said = read(folder, lines("Account,DE12", "From,2024-01-01", "To,2024-01-31", "Balance,1234.56", "", "day,text,name,amount", *rows))
    assert ([c.name for c in t.columns], t.row_count, said) == (["day", "text", "name", "amount"], len(rows), [("above", 4)])
    t, _, said = read(folder, lines("Account,DE12", "Owner,Ann", "Bank,North", "country,2022,2023", *(["Italy,58.9,58.7"] if rows else [])))
    assert ([c.name for c in t.columns], t.row_count, said) == (["country", "2022", "2023"], int(bool(rows)), [("above", 3)])


def test_a_file_without_column_names(folder):
    t, kinds, said = read(folder, lines(*ROWS))
    assert [c.name for c in t.columns] == ["column_1", "column_2", "column_3", "column_4"]
    assert (t.row_count, kinds, said) == (40, KINDS, [("no_names", 1)])
    t, _, said = read(folder, lines("order_id,name,amount", *ROWS))
    assert [c.name for c in t.columns] == ["order_id", "name", "amount", "column_4"]
    assert (t.row_count, said) == (40, [("few_names", 1)])


def test_the_names_line_has_too_few_names_and_no_column_holds_numbers(folder):
    """DuckDB leaves such a line out without a word and takes the first row of data for the names."""
    t, _, said = read(folder, lines("code,name", *[f"x{i},Name {i},Oslo" for i in range(40)]))
    assert ([c.name for c in t.columns], t.row_count, said) == (["code", "name", "column_3"], 40, [("few_names", 1)])


def test_a_title_and_a_broken_line(folder):
    """Together they made the whole file one column that is called like the title."""
    t, kinds, said = read(folder, lines("Sales of Anna", HEAD, *ROWS[:20], "21,Smith, John,3.5,2024-01-01", *ROWS[21:]))
    assert (t.row_count, kinds, said) == (39, KINDS, [("above", 1), ("too_long", 1)])


@pytest.mark.parametrize("text, left_out", [
    (lines("name", "Smith, John", "Doe, Jane", "Berg, Anna", "Ek, Per"), [("above", 1)]),
    (lines("comment", "Fine, thanks, bye", "Hello", "No, never", "Yes, please, now", "It came late, sadly"), []),
    (lines("place", "Oslo, Norway, Europe", "Bergen, Norway, Europe", "Lund, Sweden, Europe", "Visby, Sweden, Europe"), [("above", 1)]),
])
def test_one_column_of_texts_with_commas(folder, text, left_out):
    """What DuckDB makes of such a file stays as it is: nothing in it shows that the commas separate columns. When that leaves
    the first line out, it is said."""
    from relational_profiler.loader import connect

    con = connect()
    (folder / "orders.csv").write_text(text, encoding="utf-8")
    theirs = con.execute(f"SELECT * FROM read_csv('{(folder / 'orders.csv').as_posix()}', all_varchar=true, header=true)")
    names, rows = [d[0] for d in theirs.description], len(theirs.fetchall())
    con.close()
    t, _, said = read(folder, text)
    assert ([c.name for c in t.columns], t.row_count, said) == (names, rows, left_out)


def test_lines_without_their_last_values_can_be_the_way_a_file_is_written(folder):
    """Some programs leave empty values at the end of a line out. Nothing is broken then."""
    t, _, said = read(folder, lines(HEAD, *[x if i % 3 else x.rsplit(",", 1)[0] for i, x in enumerate(ROWS)]))
    assert (t.row_count, t.column("day").kind, said) == (40, "date", [])


def test_a_broken_line_far_down_and_a_packed_file(folder):
    many = [f"{i},Name {i},{i % 17}.5,2024-01-01" for i in range(1, 30001)]
    text = lines(HEAD, *many[:25000], "25001,Smith, John,3.5,2024-01-01", *many[25001:])
    (folder / "orders.csv.gz").write_bytes(gzip.compress(text.encode("utf-8")))
    db = load(folder)
    t = db.tables[0]
    assert t.row_count == 29999 and [(x.kind, x.at) for x in t.lines] == [("too_long", [25002])]
    db.close()


def test_the_line_numbers_are_those_of_the_file(folder):
    """Values of several lines and empty lines above a broken line count as lines."""
    text = lines(HEAD, '1,"Name\n\n1",3.5,2024-01-02', "", *ROWS[1:10], ROWS[10] + ",x", '12,"Name 12,3.5,2024-01-02', *ROWS[12:20], "21,Name 21",
                 *ROWS[21:])
    t, _, _ = read(folder, text)
    at = {x.kind: x.at for x in t.lines}
    physical = text.split("\n")
    assert t.row_count == 39
    assert at == {k: [physical.index(x) + 1] for k, x in (("too_long", ROWS[10] + ",x"), ("too_short", "21,Name 21"),
                                                          ("open_quote", '12,"Name 12,3.5,2024-01-02'))}


def test_a_quote_that_is_not_closed_in_a_long_file(folder, monkeypatch):
    """Not all the rest of the file is held in memory to find that out."""
    from relational_profiler import filelines

    monkeypatch.setattr(filelines, "VALUE_LINES", 50)
    many = [f'{i},"Name, {i}",{i % 17}.5,2024-01-01' if i < 9 else f"{i},Name {i},{i % 17}.5,2024-01-01" for i in range(1, 3001)]
    many[300] = '301,"Name 301,3.5,2024-01-01'
    t, kinds, said = read(folder, lines(HEAD, *many))
    assert (t.row_count, kinds, said, t.lines[0].at) == (3000, KINDS, [("open_quote", 1)], [302])


@pytest.mark.parametrize("text, names", [
    ("region,2022,2023,2024\nNorth,1,2,3\nSouth,4,5,6\nEast,7,8,9\nWest,1,5,3\n", ["region", "2022", "2023", "2024"]),  # years
    ("0,1,2\n5,7,9\n8,8,8\n1,2,3\n", ["0", "1", "2"]),  # the numbers that pandas gives columns without a name
    ("a,b\n1,2\n", ["a", "b"]),
    ("code,label\nx,1\nTotal,2\ny,3\nz,4\nq,5\n", ["code", "label"]),
])
def test_names_that_look_like_data(folder, text, names):
    t, _, said = read(folder, text)
    assert [c.name for c in t.columns] == names and said == []


def test_a_word_for_total_is_not_always_a_total(folder):
    """A category called Total, a text at the end like the others, and the last row of a table of words."""
    write_csv(folder, "a", ["kind", "amount"], [["Net", "5"], ["Gross", "7"], ["Tax", "2"], ["Shipping", "9"], ["Total", "8"]])
    write_csv(folder, "b", ["b_id", "comment", "day"], [[str(i), f"A text of some words {i}", "2024-01-01"] for i in range(9)])
    db = load(folder)
    assert [(t.row_count, t.lines) for t in db.tables] == [(5, []), (9, [])]
    db.close()


def test_what_the_report_says(folder):
    (folder / "orders.csv").write_text(lines("Sales of Anna", HEAD, *ROWS[:20], "21,Smith, John,3.5,2024-01-01", *ROWS[21:], "Total,,300,"),
                                       encoding="utf-8")
    p = profile(folder)
    jsonschema.validate(p.data, schema())
    found = [(f["severity"], f["message"]) for f in p.data["findings"] if f["kind"] == "lines"]
    assert found == [
        ("problem", "orders: 1 line has more values than there are columns (line 23), so nobody can say which value belongs where; left out"),
        ("warning", "orders: the last line is a total, not a row of data ('Total'); left out"),
        ("note", "orders: 1 line above the column names ('Sales of Anna') was left out")]
    assert "line 23" in p.html() and "line 23" in p.markdown()
    assert "Anna" not in profile(folder, include_values=False).to_json()


def test_the_names_as_a_row_of_a_database(tmp_path):
    path = write_sqlite(tmp_path / "x.sqlite", "CREATE TABLE q (id INTEGER, amount REAL); INSERT INTO q VALUES ('id', 'amount');"
                        + "".join(f"INSERT INTO q VALUES ({i}, {i / 2});" for i in range(20)))
    t = profile(path).data["tables"][0]
    assert (t["rows"], [c["type"] for c in t["columns"]]) == (20, ["text", "decimal"])
    assert t["lines"][0]["message"] == "1 row holds the column names: the first line of a file was probably imported as data; left out"


NAMES = ["order_id", "name", "amount", "day"]
SHEET = [[i, f"Name {i}", i * 3 % 17 + .5, dt.datetime(2024, 1, i % 28 + 1)] for i in range(1, 41)]


@pytest.mark.parametrize("rows, names, count, found", [
    ([NAMES, *SHEET], NAMES, 40, []),
    ([[], [], NAMES, *SHEET], NAMES, 40, []),  # it used to be "an empty sheet"
    ([["Sales report 2024"], [], NAMES, *SHEET], NAMES, 40, ["above"]),
    ([["Sales report"], ["Printed by the ERP system", None, "Page 1"], NAMES, *SHEET], NAMES, 40, ["above"]),
    ([[None, *x] for x in [NAMES, *SHEET]], NAMES, 40, []),
    ([NAMES, *SHEET, ["Total", None, sum(r[2] for r in SHEET), None]], NAMES, 40, ["total"]),
    ([NAMES, *SHEET, [], ["Source: ERP export of January"]], NAMES, 40, ["note"]),
    (SHEET, ["column_1", "column_2", "column_3", "column_4"], 40, ["no_names"]),
    ([NAMES, *[[*r, f"x{r[0] % 3}"] for r in SHEET]], [*NAMES, "column_5"], 40, []),  # a column without a name used to vanish
])
def test_odd_sheets(tmp_path, rows, names, count, found):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    for r in rows:
        wb.active.append(r)
    wb.save(tmp_path / "orders.xlsx")
    db = load(tmp_path / "orders.xlsx")
    t = db.tables[0]
    assert ([c.name for c in t.columns], t.row_count, [x.kind for x in t.lines]) == (names, count, found)
    db.close()


def test_a_file_that_cannot_be_read_never_looks_clean(folder):
    write_csv(folder, "orders", ["order_id", "total"], [[str(i), "1"] for i in range(5)])
    (folder / "customers.csv").write_bytes(b"\x00\xff\x00\x9f" * 50)
    (folder / "broken.jsonl").write_text('{"a": 1}\n{"a": \n', encoding="utf-8")
    (folder / "nothing.json").write_text("[]", encoding="utf-8")
    p = profile(folder)
    jsonschema.validate(p.data, schema())
    [a, b] = [f["message"] for f in p.data["findings"] if f["kind"] == "not_checked"]
    assert a.startswith("broken.jsonl: broken.jsonl, line 2: not JSON") and b.startswith("customers.csv: could not be read: ")
    assert len(p.failures(["not-checked"])) == 2
    assert [f["message"] for f in p.data["findings"] if f["kind"] == "skipped"] == ["skipped nothing.json: no records in it"]


def test_where_the_names_are():
    assert find_names([["Report"], ["a", "b", "c"], ["1", "2", "3"], ["4", "5", "6"]]) == 1
    assert find_names([["a", "b", "c"], ["1", "2", "3"]]) == 0
    assert find_names([["1", "2", "3"], ["4", "5", "6"]]) == 0  # no names anywhere
    assert names_are_data(["5", "2024-01-02"], ["number", "date"], lambda i: False)
    assert not names_are_data(["2021", "2022"], ["number", "number"], lambda i: False)
    assert names_are_data(["7", "Oslo"], ["number", "text"], lambda i: True)  # Oslo stands below as well
    assert not names_are_data(["7", "Oslo"], ["number", "text"], lambda i: False)


def test_more_than_a_thousand_columns():
    """DuckDB refuses a sum of more than a thousand parts, so a long one is made of groups."""
    con, names = duckdb.connect(), [f"c{i}" for i in range(1200)]
    con.execute(f"CREATE TABLE t ({', '.join(f'{n} VARCHAR' for n in names)})")
    for row in (names, ["1"] * 1200, names[:700] + [""] * 500, names[:500] + [""] * 700):
        con.execute(f"INSERT INTO t VALUES ({', '.join(repr(x) for x in row)})")
    assert con.execute(f"SELECT count(*) FROM t WHERE {names_again(names, [f'trim({n})' for n in names])}").fetchone() == (2,)
    assert con.execute(f"SELECT {joined([f'CAST(length({n}) = 1 AS INTEGER)' for n in names])} FROM t").fetchall()[1] == (1200,)
    assert con.execute(f"SELECT {joined(names, ' || ')} FROM t").fetchall()[1] == ("1" * 1200,)


@pytest.mark.parametrize("name, other", [("rowid", "name"), ("RowID", "rowid_"), ("ROWID", "rowid__")])
def test_a_column_that_is_called_rowid(name, other, tmp_path):
    """DuckDB calls its own number of a row so. The values go down here: taken for it, the wrong lines would be left out."""
    t, kinds, found = read(tmp_path, lines(HEAD.replace("order_id", name).replace("name", other), *ROWS[::-1], "Total,,312.0,"))
    assert (t.row_count, kinds, found) == (40, KINDS, [("total", 1)])
    assert [c.name for c in t.columns] == [name, other, "amount", "day"]
    c = profile(tmp_path).data["tables"][0]["columns"][0]
    assert (c["name"], c["distinct"], int(c["min"]), int(c["max"])) == (name, 40, 1, 40)
