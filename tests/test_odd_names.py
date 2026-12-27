"""Columns that are called like something the tool uses inside its own SQL. The result must be the one with any other names."""

import datetime as dt
import random
import re

import duckdb
import pandas as pd
import pytest

from relational_profiler import explore, profile
from relational_profiler.sqltext import free_name
from relational_profiler.util import example

DAY = dt.date(2024, 1, 1)
ROLES = ["number", "who", "begins", "ends", "hours", "pay", "wages", "sort"]
# what automatic rules look for depends on the names, so the rules are named here
RULES = """
rules:
  periods: ["shifts.who: begins to ends"]
  limits: ["shifts.pay <= shifts.wages"]
dates: ["shifts.ends >= shifts.begins"]
checks:
  - {one_of: shifts.sort, values: [night, day, late]}
  - {unique: "shifts.(who, hours)"}
  - {between: shifts.pay, max: 58}
"""


def shifts():
    """Shifts of employees, one after the other, but for a few that begin too early or end before they begin; and other small errors."""
    r, last, rows = random.Random(1), {}, []
    for i in range(1, 401):
        who = r.randint(1, 50)
        begin = last.get(who, 0) + r.randint(1, 4)
        end = begin + r.randint(3, 9)
        last[who] = end - (6 if i % 60 == 0 else 0)
        hours, pay = r.randint(2, 9), r.randint(10, 60)
        rows.append([i, who, DAY + dt.timedelta(days=begin), DAY + dt.timedelta(days=begin - 2 if i % 77 == 0 else end), hours, pay,
                     pay - 1 if i % 97 == 0 else hours * pay, "nihgt" if i % 111 == 0 else r.choice(["night", "day", "late"])])
    return rows


def outcome(names, folder):
    """What is found in the table: how many rows, and the values of the examples. The shown SQL gives the rows that are counted."""
    text = re.sub(rf"\b({'|'.join(ROLES)})\b", lambda m: names[ROLES.index(m[1])], RULES)
    (folder / "rules.yml").write_text("version: 1\n" + text, "utf-8")
    data = pd.DataFrame(shifts(), columns=names)
    p = profile({"shifts": data}, config=folder / "rules.yml", progress=False)
    explore({"shifts": data}, progress=False).html()
    con = duckdb.connect()
    con.register("df", data)
    con.execute("CREATE TABLE shifts AS SELECT * FROM df")
    out = {}
    for part, count in (("rules", "exceptions"), ("date_checks", "violations"), ("checks", "exceptions")):
        for r in p.data[part]:
            if r["kind"] in ("overlap", "row_limit", "same_table", "one_of", "unique", "between"):
                rows = len(con.execute(r["sql"]).fetchall()) if r.get("sql") else 0
                assert rows == r[count] or r["kind"] == "unique" and rows > r[count], (r["id"], rows, r["sql"])  # it lists the first of them, too
                assert part == "checks" or all(next(iter(x)) == "key" for x in r.get("examples") or r["worst"])
                out[part, r["kind"]] = (r[count], [list(map(str, x.values())) for x in r.get("examples") or r["worst"]])
    con.close()
    return out, [[(str(v["value"]), v["count"]) for v in c["top_values"]] for c in p.data["tables"][0]["columns"]]


@pytest.fixture(scope="module")
def expected(tmp_path_factory):
    found, tops = outcome(ROLES, tmp_path_factory.mktemp("neutral"))
    assert len(found) == 6 and all(n for n, _ in found.values()), found
    return found, tops


@pytest.mark.parametrize("names", [
    ["key", "k0", "s", "e", "n", "v", "x", "a"], ["id", "v", "s_", "e_", "k", "n", "k0", "key"], ["k", "n", "ps_", "pe_", "v", "q", "r", "s"],
    ["r", "key", "previous_start", "previous_end", "n", "rows", "copies", "child_total"], ["v", "t", "d", "o", "p", "c", "b", "i"],
    ["rowid", "rp_x", "lo", "hi", "q", "e", "days", "value"]], ids=lambda x: "-".join(x[:3]))
def test_the_result_does_not_depend_on_the_names(names, expected, tmp_path):
    found, tops = outcome(names, tmp_path)
    assert found == expected[0]
    assert tops == expected[1]


def test_a_name_for_an_added_column():
    class Fake:
        def __init__(self, *names):
            self.columns = [type("C", (), {"name": n}) for n in names]

    assert free_name("copies", Fake("a", "b")) == "copies"
    assert free_name("copies", Fake("a", "Copies")) == "copies_2"
    assert free_name("copies", Fake("copies", "COPIES_2")) == "copies_3"


def test_a_row_as_an_example():
    assert example(7, {"city": "Oslo"}, should_be="Bergen") == {"key": 7, "city": "Oslo", "should_be": "Bergen"}
    assert example(7, {"key": "Oslo"}) == {"key": 7, "key (column)": "Oslo"}
    assert example(7, {"days": 3}, days=9) == {"key": 7, "days (column)": 3, "days": 9}
