"""What one row stands for in a table without an ID: a country and a year. And tables where nothing says it."""

import random
import sqlite3

import jsonschema
import pytest
import yaml

from relational_profiler import compare, explore, profile

from conftest import write_csv
from test_result import schema

COUNTRIES = ["France", "Germany", "Spain", "Italy", "Poland", "Norway", "Sweden", "Finland", "Austria", "Belgium", "Portugal", "Greece"]
HEAD = ["country", "year", "people", "life_expectancy"]


def panel(first=1980, last=2015, seed=3):
    """One row per country and year. The number of people is different in every row, by chance."""
    r = random.Random(seed)
    people = r.sample(range(1_000_000, 60_000_000), 2000)
    return [[c, y, people.pop(), round(r.uniform(60, 85), 1)] for c in COUNTRIES for y in range(first, last + 1)]


def table(p, name):
    return next(t for t in p.data["tables"] if t["name"] == name)


def of(p, part, name):
    return [r for r in p.data[part] if r["table"] == name]


def test_one_row_per_country_and_year(folder):
    rows = panel()
    rows[40][3] = 4500.0
    write_csv(folder, "population", HEAD, rows)
    p = profile(folder)
    jsonschema.validate(p.data, schema())
    t = table(p, "population")
    assert t["primary_key"] is None and t["composite_key"]["columns"] == ["country", "year"] and t["composite_key"]["unique"]
    assert t["warnings"] == [] and p.data["summary"]["tables_without_key"] == 0
    assert any("by chance" in x for x in t["composite_key"]["reasons"])
    # a finding says which row it is
    r, = of(p, "value_checks", "population")
    assert r["examples"] == [{"key": f"{rows[40][0]}, {rows[40][1]}", "life_expectancy": 4500.0}]
    assert f"{rows[40][0]}, {rows[40][1]}" in p.html() and "key <code>(country, year)</code>" in p.html()
    assert explore(folder).data["tables"][0]["key"] == ["country", "year"]


def test_a_time_that_could_not_be_read_is_a_part_of_the_key(folder):
    """The first period of a time zone begins at no time that a calendar has. It is there all the same, and the rows still have a key."""
    zones = [f"Europe/{x}" for x in ("Oslo", "Bern", "Rome", "Paris", "Minsk", "Sofia", "Riga", "Kiev", "Malta", "Vaduz")]
    write_csv(folder, "transitions", ["zone", "begin", "offset"], [[z, f"{1950 + i}-03-{10 + i % 9}T01:00:00Z" if i else "-32767-01-01T00:00:00Z", 3600 * (i % 3)] for z in zones for i in range(40)])
    p = profile(folder)
    t = table(p, "transitions")
    assert t["composite_key"]["columns"] == ["zone", "begin"] and t["composite_key"]["unique"] and not [f for f in p.data["findings"] if f["kind"] == "no_key"]
    begin = t["columns"][1]
    assert (begin["type"], begin["nulls"]) == ("timestamp", 10) and "10 of 400 values are not dates; read as empty" in begin["warnings"]


@pytest.mark.parametrize("name", ["rownames", "", "Unnamed: 0", "index", "row_number"])
def test_a_column_that_counts_the_rows_is_no_better_key(folder, name):
    write_csv(folder, "population", [name, *HEAD], [[i, *r] for i, r in enumerate(panel(), 1)])
    t = table(profile(folder), "population")
    assert t["primary_key"] is None and t["composite_key"]["columns"] == ["country", "year"]


def test_an_id_stays_the_key(folder):
    write_csv(folder, "population", ["id", *HEAD], [[i, *r] for i, r in enumerate(panel(), 1)])
    write_csv(folder, "towns", ["fips", "town", "state", "people"], [[1000 + 7 * i, f"Town {i % 30}", f"State {i // 30}", 500 * i % 7919] for i in range(240)])
    p = profile(folder)
    assert table(p, "population")["primary_key"]["column"] == "id"
    assert table(p, "towns")["primary_key"]["column"] == "fips"  # a number that may be a code gives way only to something over time


def test_three_columns(folder):
    r = random.Random(4)
    rows = [[f"{y}-{m:02d}", s, k, r.randint(1, 900)] for y in (2022, 2023, 2024) for m in range(1, 13) for s in ("North", "South", "West") for k in ("gas", "oil", "wood")]
    write_csv(folder, "sales", ["month", "region", "product", "tons"], rows)
    assert table(profile(folder), "sales")["composite_key"]["columns"] == ["month", "region", "product"]


def test_a_second_row_for_a_country_and_a_year(tmp_path):
    """It is listed, and its SQL gives the two rows. There may be a reason for it, so it is no finding."""
    rows = panel()
    rows.insert(200, [*rows[199][:2], 7, 70.0])
    con = sqlite3.connect(tmp_path / "x.db")
    con.execute("CREATE TABLE population (country TEXT, year INTEGER, people INTEGER, life_expectancy REAL)")
    con.executemany("INSERT INTO population VALUES (?, ?, ?, ?)", rows)
    con.commit()
    p = profile(tmp_path / "x.db")
    jsonschema.validate(p.data, schema())
    ck = table(p, "population")["composite_key"]
    assert ck["columns"] == ["country", "year"] and not ck["unique"] and ck["repeated"] == 1
    r, = of(p, "value_checks", "population")
    assert r["id"] == "population (country, year) is not unique" and r["confidence"] == "medium" and r["exceptions"] == 2
    assert f"{rows[199][0]}, {rows[199][1]}" in r["summary"] and r["examples"] == [{"country": rows[199][0], "year": rows[199][1], "rows": 2}]
    assert sorted(con.execute(r["sql"]).fetchall()) == sorted(map(tuple, rows[199:201]))
    con.close()
    assert not [f for f in p.data["findings"] if f.get("table") == "population"]
    hidden = profile(tmp_path / "x.db", include_values=False)
    r, = of(hidden, "value_checks", "population")
    assert r["examples"] == [] and rows[199][0] not in r["summary"]


def test_a_second_row_in_a_small_table(folder):
    """It stands out when every country has every year. A patient who comes twice on one day does not: most patients do not come on most days."""
    r = random.Random(5)
    rows = [[c, y, r.randint(1000, 9000)] for c in COUNTRIES[:5] for y in range(2010, 2022)]
    write_csv(folder, "indicators", ["country", "year", "index_value"], [*rows, ["Spain", 2015, 4321]])
    days = [(f"Patient {i}", f"2025-{m:02d}-{d:02d}") for i in range(25) for m in (3, 4) for d in range(1, 29)]
    visits = [[*x, r.choice(["check", "advice", "vaccine"]), 10 * r.randint(2, 9)] for x in r.sample(days, 300)]
    write_csv(folder, "visits", ["patient", "visit_date", "reason", "price"], [*visits, [*visits[70][:2], "x-ray", 120]])
    p = profile(folder)
    assert table(p, "indicators")["composite_key"]["columns"] == ["country", "year"] and table(p, "visits")["composite_key"] is None
    r, = [r for r in p.data["value_checks"] if r["kind"] == "repeated_key"]
    assert r["table"] == "indicators" and "Spain, 2015" in r["summary"] and r["confidence"] == "medium"


def test_copies_are_reported_as_copies(folder):
    rows = panel()
    write_csv(folder, "population", HEAD, [*rows, rows[7]])
    r, = of(profile(folder), "value_checks", "population")
    assert r["kind"] == "copied_rows"


def test_columns_that_hardly_ever_repeat_prove_nothing(folder):
    """Any two of them tell the rows apart, whatever they are about."""
    r = random.Random(8)
    rows = [[f"note {r.randint(1, 400)}", f"place {r.randint(1, 300)}", r.choice(["a", "b"]), round(r.uniform(1, 9), 1)] for _ in range(80)]
    write_csv(folder, "visits", ["remark", "spot", "kind", "score"], rows)
    t = table(profile(folder), "visits")
    assert t["composite_key"] is None and any("has no key" in w for w in t["warnings"])


def test_names_of_people_are_a_key_only_with_a_time(folder):
    """Two people can have the same name; in one year there is one row for each all the same."""
    first, last = ["Anna", "Ben", "Clara", "David", "Eva", "Felix", "Greta", "Hugo"], ["Fischer", "Weber", "Wagner", "Becker", "Schulz", "Hoffmann", "Koch"]
    write_csv(folder, "members", ["first_name", "last_name", "club"], [[a, b, f"Club {i % 3}"] for i, (a, b) in enumerate((a, b) for a in first for b in last)])
    r = random.Random(2)
    write_csv(folder, "points", ["last_name", "season", "points"], [[b, y, r.randint(1, 40)] for y in range(2005, 2025) for b in last])
    p = profile(folder)
    assert table(p, "members")["composite_key"] is None
    assert table(p, "points")["composite_key"]["columns"] == ["last_name", "season"]


def test_a_name_in_a_place_or_of_an_order_is_a_key(folder):
    """The guests of an episode, the ten best films of each critic: two people with one name hardly meet there."""
    first, last = ["Anna", "Ben", "Clara", "David", "Eva", "Felix", "Greta", "Hugo"], ["Fischer", "Weber", "Wagner", "Becker", "Schulz", "Hoffmann", "Koch"]
    names, r = [f"{a} {b}" for a in first for b in last], random.Random(4)
    write_csv(folder, "guests", ["production_code", "guest", "role"], [[f"S{s:02d}E{e:02d}", x, "self"] for s in range(1, 7) for e in range(1, 12) for x in r.sample(names, 5)])
    write_csv(folder, "best_films", ["critic", "rank", "genre"], [[x, k, r.choice(["drama", "comedy"])] for x in names[:30] for k in range(1, 11)])
    write_csv(folder, "seats", ["guest", "genre", "wine"], [[x, g, r.choice(["red", "white"])] for x in names for g in ("drama", "comedy")])
    p = profile(folder)
    assert table(p, "guests")["composite_key"]["columns"] == ["production_code", "guest"]
    assert table(p, "best_films")["composite_key"]["columns"] == ["critic", "rank"]
    assert table(p, "seats")["composite_key"] is None  # nothing but texts


def test_two_tables_with_a_row_per_country_and_year_do_not_refer_to_each_other(folder):
    write_csv(folder, "population", HEAD, panel())
    write_csv(folder, "income", ["country", "year", "income"], [[*r[:2], r[2] % 997] for r in panel(1990, 2020)])
    p = profile(folder)
    assert not p.accepted_links and not [f for f in p.data["findings"] if f["kind"] == "orphans"]


def test_a_large_table(folder):
    """Most combinations fall out on the first rows; the key is one for all of them."""
    r = random.Random(6)
    rows = [[f"S{s:03d}", f"2024-{m:02d}-{d:02d}", h, round(r.gauss(15, 4), 1)] for s in range(1, 41) for m in range(1, 4) for d in range(1, 29) for h in range(0, 24, 3)]
    assert len(rows) > 20_000
    write_csv(folder, "readings", ["station", "day", "hour", "degrees"], rows)
    assert table(profile(folder), "readings")["composite_key"]["columns"] == ["station", "day", "hour"]


def test_two_states_are_compared_by_it(tmp_path):
    old, new = panel(), panel(last=2016)
    new = [r for r in new if r[0] != "Greece"]
    before = {(c, y): (n, x) for c, y, n, x in old}
    new = [[c, y, *before.get((c, y), (5, 71.0))] for c, y, _, _ in new]
    new[3][3] = 12.5
    write_csv(tmp_path / "a", "population", HEAD, old)
    write_csv(tmp_path / "b", "population", HEAD, new)
    r = compare(tmp_path / "a", tmp_path / "b").data["rows"][0]
    assert r["key"] == ["country", "year"] and (r["added"], r["removed"], r["changed"]) == (11, 36, 1)
    assert r["columns"][0]["examples"][0]["key"] == f"{new[3][0]}, {new[3][1]}"


def test_a_saved_check_only_warns(tmp_path):
    write_csv(tmp_path / "data", "population", HEAD, panel())
    profile(tmp_path / "data", save_checks=tmp_path / "checks.yml")
    checks = yaml.safe_load((tmp_path / "checks.yml").read_text("utf-8"))["checks"]
    assert {"unique": "population.(country, year)", "level": "warn"} in checks
