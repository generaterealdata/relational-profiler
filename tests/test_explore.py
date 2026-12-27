"""explore(): every number is worked out again with pandas, and the page keeps its promises."""

import json
import random
import re

import numpy as np
import pandas as pd
import pytest

import relational_profiler
from relational_profiler import explore
from relational_profiler.statistics import _nice, _periods, _without_tails

from conftest import write_csv

N = 400


@pytest.fixture(scope="module")
def frames():
    rng = np.random.default_rng(7)
    products = pd.DataFrame({"product_id": range(1, 21), "category": [["Tools", "Paint", "Garden", None][i % 4] for i in range(20)]})
    customers = pd.DataFrame({"customer_id": range(1, 101), "segment": rng.choice(["retail", "trade"], 100),
                              "email": [f"p{i}.q{i}@mail{i % 7}.net" for i in range(100)]})
    size = rng.lognormal(3, 1, N).round(2)
    orders = pd.DataFrame({
        "order_id": range(1, N + 1), "customer_id": rng.integers(1, 81, N), "size": size,
        "weight": (size * 3 + rng.normal(0, 5, N)).round(3), "noise": rng.normal(0, 1, N),
        "status": rng.choice(["paid", "open", "void"], N, p=[.6, .3, .1]),
        "ordered": pd.Timestamp("2025-01-01") + pd.to_timedelta(rng.integers(0, 360, N), unit="D"),
        "note": rng.choice(["a", "b"], N), "gap": np.where(rng.random(N) < .3, np.nan, rng.normal(50, 9, N)),
        "constant": 5})
    orders["method"] = np.where(rng.random(N) < .8, orders["status"].map({"paid": "card", "open": "none", "void": "cash"}), "card")
    orders["fee"] = orders["status"].map({"paid": 10, "open": 20, "void": 40}) + rng.normal(0, 3, N)
    orders.loc[orders["gap"].isna(), "note"] = None
    items = pd.DataFrame({"item_id": range(1, 1001), "order_id": rng.integers(1, N + 1, 1000), "product_id": rng.integers(1, 21, 1000),
                          "amount": rng.gamma(2, 20, 1000).round(2)})
    items.loc[:4, "product_id"] = 99  # no such product
    return {"products": products, "customers": customers, "orders": orders, "order_items": items}


@pytest.fixture(scope="module")
def result(frames):
    return explore(frames, name="shop")


def table(x, name):
    return next(t for t in x.data["tables"] if t["name"] == name)


def column(x, name, col):
    return next(c for c in table(x, name)["columns"] if c["name"] == col)


def test_numbers_against_pandas(result, frames):
    for col in ("size", "weight", "noise", "gap", "fee"):
        s, n = frames["orders"][col].dropna(), column(result, "orders", col)["number"]
        q = s.quantile([.05, .25, .5, .75, .95]).tolist()
        assert [n["p5"], n["q1"], n["median"], n["q3"], n["p95"]] == pytest.approx(q)
        assert [n["count"], n["min"], n["max"], n["mean"], n["std"], n["skew"]] == pytest.approx(
            [len(s), s.min(), s.max(), s.mean(), s.std(), s.skew()])
        reach = 1.5 * (q[3] - q[1])
        assert n["outliers"] == ((s < q[1] - reach) | (s > q[3] + reach)).sum()


def test_large_numbers_keep_their_skew():
    s = pd.Series(np.random.default_rng(1).lognormal(0, 1, 500) + 1e9)
    assert column(explore({"t": pd.DataFrame({"x": s})}), "t", "x")["number"]["skew"] == pytest.approx(s.skew(), rel=1e-4)


def test_distribution_counts_every_value(result, frames):
    for col in ("size", "noise", "gap"):
        s, c = frames["orders"][col].dropna(), column(result, "orders", col)["chart"]
        assert sum(c["counts"]) + c["below"] + c["above"] == len(s)
        edges = c["start"] + c["step"] * np.arange(len(c["counts"]) + 1)
        assert c["counts"] == [int(((s >= a) & (s < b)).sum()) for a, b in zip(edges, edges[1:])]
        assert 8 <= len(c["counts"]) <= 24


def test_a_far_value_does_not_squeeze_the_chart():
    c = column(explore({"t": pd.DataFrame({"x": [float(i % 50) for i in range(999)] + [1e7]})}), "t", "x")
    assert c["chart"]["above"] == 1 and len(c["chart"]["counts"]) >= 10
    assert "far away: 1 row after the last bar" in explore({"t": pd.DataFrame({"x": [float(i % 50) for i in range(999)] + [1e7]})}).html()


def test_dates_against_pandas(result, frames):
    c, s = column(result, "orders", "ordered"), frames["orders"]["ordered"]
    assert c["chart"]["unit"] == "month"
    want = s.groupby(s.dt.to_period("M")).size()
    assert dict(zip([m[:7] for m in c["chart"]["marks"]], c["chart"]["counts"])) == {str(k): v for k, v in want.items()}
    assert c["time"]["min"][:10] == str(s.min().date()) and c["time"]["max"][:10] == str(s.max().date())


@pytest.mark.parametrize("days, unit", [(20, "day"), (200, "week"), (900, "month"), (9000, "year")])
def test_periods(days, unit):
    s = pd.Series(pd.date_range("2001-03-05", periods=days))
    c = column(explore({"t": pd.DataFrame({"d": s})}), "t", "d")
    assert c["chart"]["unit"] == unit and sum(c["chart"]["counts"]) == days and 0 not in c["chart"]["counts"][1:-1]


def test_a_gap_in_time_is_noted():
    s = pd.concat([pd.Series(pd.date_range("2025-01-01", periods=120)), pd.Series(pd.date_range("2025-08-01", periods=120))])
    c = column(explore({"t": pd.DataFrame({"d": s})}), "t", "d")
    assert c["notes"] == ["No rows in 3 of 11 months"]


def test_common_values_patterns_and_notes(result, frames):
    c = column(result, "orders", "status")
    want = frames["orders"]["status"].value_counts()
    assert {x["value"]: x["rows"] for x in c["common"]} == want.to_dict()
    assert column(result, "orders", "constant")["notes"] == ["Always the same value"]
    t = explore({"t": pd.DataFrame({"code": [f"AB-{i:04}" for i in range(50)], "word": ["x" * (i % 7 + 1) for i in range(50)],
                                    "rare": ["same"] * 49 + ["other"], "none": [None] * 50, "zero": [0.0] * 45 + [1., 2, 3, 4, 9]})})
    assert column(t, "t", "code")["text"]["patterns"] == [{"pattern": "AA-9999", "rows": 50}]
    assert column(t, "t", "word")["text"]["patterns"][0] == {"pattern": "a\u2026", "rows": 42}
    assert column(t, "t", "rare")["notes"] == ["Nearly always the same value: 98% of the rows"]
    assert column(t, "t", "none")["notes"] == ["Always empty"]
    assert column(t, "t", "zero")["notes"][0] == "90% of the values are 0"


def test_empty_together(result, frames):
    o = frames["orders"]
    both = int((o["gap"].isna() & o["note"].isna()).sum())
    assert table(result, "orders")["missing"] == [{"columns": ["note", "gap"], "rows": both}] or \
        table(result, "orders")["missing"][0]["rows"] == both


def test_copies_of_rows():
    x = explore({"t": pd.DataFrame({"a": [1, 1, 2, 2, 2], "b": ["x", "x", "y", "y", "z"]})})
    assert table(x, "t")["same_rows"] == 2


def cramers_v(a, b):
    t = pd.crosstab(a, b).to_numpy()
    n = t.sum()
    want = np.outer(t.sum(1), t.sum(0)) / n
    r, k = t.shape
    phi2 = max(0, ((t - want) ** 2 / want).sum() / n - (r - 1) * (k - 1) / (n - 1))
    return np.sqrt(phi2 / min(k - (k - 1) ** 2 / (n - 1) - 1, r - (r - 1) ** 2 / (n - 1) - 1))


def spearman(a, b):
    """pandas needs SciPy for this one: the plain correlation of the ranks is the same."""
    both = a.notna() & b.notna()
    return a[both].rank().corr(b[both].rank())


def ratio(x, g):
    n, k = len(x), g.nunique()
    inside = ((x - x.groupby(g).transform("mean")) ** 2).sum()
    return np.sqrt(1 - inside / ((x - x.mean()) ** 2).sum() * (n - 1) / (n - k))


def test_columns_that_go_together_against_pandas(result, frames):
    o = frames["orders"]
    got = {tuple(r["columns"]): r for r in table(result, "orders")["relations"]}
    assert got["size", "weight"]["strength"] == pytest.approx(spearman(o["size"], o["weight"]), abs=1e-4)
    assert got["size", "weight"]["measure"] == "Spearman's rank correlation"
    assert got["status", "method"]["strength"] == pytest.approx(cramers_v(o["status"], o["method"]), abs=1e-4)
    assert got["fee", "status"]["strength"] == pytest.approx(ratio(o["fee"], o["status"]), abs=1e-4)
    assert got["fee", "method"]["strength"] == pytest.approx(ratio(o["fee"], o["method"]), abs=1e-4)
    assert len(got) == 4, got.keys()  # nothing goes together by chance
    page = result.html()
    assert "Going together does not mean that one causes the other" in page
    assert all(m in page for m in ("Spearman&#x27;s rank correlation", "Cram\u00e9r&#x27;s V", "correlation ratio"))


def test_correlation_with_empty_values_and_ties():
    rng = np.random.default_rng(3)
    a = pd.Series(rng.integers(0, 6, 300).astype(float))
    b = pd.Series(a * 2 + rng.integers(0, 6, 300))
    a[rng.random(300) < .2] = np.nan
    r = table(explore({"t": pd.DataFrame({"a": a, "b": b})}), "t")["relations"][0]
    assert r["strength"] == pytest.approx(spearman(a, b), abs=1e-4) and r["rows"] == a.notna().sum()


def test_no_pattern_in_random_data():
    rng = np.random.default_rng(11)
    f = pd.DataFrame({f"n{i}": rng.normal(size=60) for i in range(12)} | {f"g{i}": rng.choice(list("abcdefgh"), 60) for i in range(8)})
    assert table(explore({"t": f}), "t")["relations"] == []


# ---------------------------------------------------------------- across tables

def test_children_per_parent_against_pandas(result, frames):
    x = next(c for c in result.data["across"]["children"] if c["link"] == "orders.customer_id -> customers.customer_id")
    n = frames["orders"].groupby("customer_id").size().reindex(frames["customers"]["customer_id"], fill_value=0)
    assert (x["parents"], x["rows"], x["max"], x["without"]) == (100, N, n.max(), (n == 0).sum())
    assert x["mean"] == pytest.approx(n.mean()) and x["median"] == pytest.approx(n.median(), abs=0.5)
    assert x["chart"]["counts"] == n.value_counts().reindex(range(n.max() + 1), fill_value=0).tolist()


def test_a_measure_by_a_linked_category_counts_every_row_once(result, frames):
    g = {(x["by_table"], x["by"]): x for x in result.data["across"]["groups"] if x["table"] == "order_items"}
    x = g["products", "category"]
    i = frames["order_items"].merge(frames["products"], how="left", on="product_id")
    want = i.groupby("category")["amount"].sum()
    assert {y["value"]: y["total"] for y in x["groups"] if y["value"]} == pytest.approx(want.to_dict())
    rest = {y["label"]: y["rows"] for y in x["groups"] if not y["value"]}
    assert rest == {"no category": int((i["category"].isna() & (i["product_id"] <= 20)).sum()), "no row in products": 5}
    assert x["total"] == pytest.approx(frames["order_items"]["amount"].sum())
    two = [x for x in result.data["across"]["groups"] if len(x["links"]) == 2]
    assert all(x["total"] == pytest.approx(frames["order_items"]["amount"].sum()) for x in two)


def test_two_links_up(tmp_path):
    (tmp_path / "categories.csv").write_text("category_id,category_name\n1,Tea\n2,Coffee\n3,Water\n")
    (tmp_path / "products.csv").write_text("product_id,category_id\n" + "".join(f"{i},{i % 3 + 1}\n" for i in range(1, 31)))
    (tmp_path / "sales.csv").write_text("sale_id,product_id,amount\n" + "".join(f"{i},{i % 30 + 1},{i}\n" for i in range(1, 91)))
    x, = [g for g in explore(tmp_path).data["across"]["groups"] if g["table"] == "sales"]
    assert (x["by_table"], x["by"], len(x["links"]), x["total"]) == ("categories", "category_name", 2, 90 * 91 / 2)


def test_a_parent_key_with_repeats_is_never_joined(tmp_path):
    """A declared key that repeats would count rows twice."""
    import sqlite3

    con = sqlite3.connect(tmp_path / "x.db")
    con.executescript("CREATE TABLE product (sku TEXT, category TEXT); CREATE TABLE sale (sale_id INTEGER PRIMARY KEY, "
                      "sku TEXT REFERENCES product(sku), amount REAL)")
    con.executemany("INSERT INTO product VALUES (?, ?)", [(f"s{i % 40}", "ab"[i % 2]) for i in range(41)])
    con.executemany("INSERT INTO sale VALUES (?, ?, ?)", [(i, f"s{i % 40}", 1.0) for i in range(200)])
    con.commit()
    con.close()
    a = explore(tmp_path / "x.db").data["across"]
    assert a["groups"] == [] and a["children"][0]["parents"] == 40 and a["children"][0]["rows"] == 200


# ---------------------------------------------------------------- personal data, values, samples, the page

def test_personal_data_is_shown_and_masked_on_request(result, frames):
    c = column(result, "customers", "email")
    assert c["personal"] and c["chart"] and c["text"] and c["hidden"] is None
    assert "Shows personal data from 1 column. Use --mask-pii before you share it." in result.html()
    masked = explore(frames, mask_pii=True)
    c = column(masked, "customers", "email")
    assert c["hidden"] and c["distinct"] == 100 and not (c["common"] or c["chart"] or c["text"] or c["number"])
    text = json.dumps(masked.data) + masked.html()
    assert not re.search(r"p\d+\.q\d+@", text) and "no values and no charts" in text and "Shows personal data" not in text
    # what goes together and what the tables say does not depend on it
    assert masked.data["across"] == result.data["across"]
    assert [t["relations"] for t in masked.data["tables"]] == [t["relations"] for t in result.data["tables"]]


def test_people_who_come_again_are_groups(tmp_path):
    """Sales by salesperson; with mask_pii, and by first names, nothing."""
    r = random.Random(3)
    staff = ["Anna Adler", "Ben Bauer", "Carla Costa", "David Dietz", "Elena Evans", "Felix Fischer", "Greta Garcia", "Hugo Hansen", "Ivan Jansen", "Julia Keller"]
    rows = [[i, staff[i % 10], staff[i % 10].split()[0], round(r.gauss(100 + 40 * (i % 10), 20), 2)] for i in range(1, 401)]
    write_csv(tmp_path, "sales", ["sale_id", "salesperson", "first_name", "amount"], rows)
    x = explore(tmp_path)
    assert [y["columns"] for y in table(x, "sales")["relations"]] == [["amount", "salesperson"]] and "Hugo Hansen" in x.html()
    hidden = explore(tmp_path, mask_pii=True)
    assert table(hidden, "sales")["relations"] == [] and "Hugo Hansen" not in hidden.html()


def test_no_values(frames):
    x = explore(frames, include_values=False)
    text = json.dumps(x.data) + x.html()
    for word in ("Tools", "Paint", "retail", "trade", "paid", '"void"'):
        assert word not in text, word
    assert x.data["across"]["groups"] == [] and x.data["across"]["children"]
    assert column(x, "orders", "size")["number"]["mean"]


def test_a_sample_is_named(tmp_path, frames):
    for n, f in frames.items():
        f.to_csv(tmp_path / f"{n}.csv", index=False)
    x = explore(tmp_path, sample=300)
    page = x.html()
    assert "Only 300 rows of about 400 were read (the first rows)" in page and "Read in part" in page
    assert "order_items.order_id -&gt; orders.order_id" in page and "Left out, because" in page
    assert all("order_items" not in c["link"] for c in x.data["across"]["children"])


def test_the_page_is_self_contained_and_escaped(tmp_path):
    bad = '<script>alert("x")</script>'
    f = pd.DataFrame({bad: [bad, "b", "b"] * 20, "n": range(60)})
    page = explore({"t": f}, name=bad).html()
    assert bad not in page and "&lt;script&gt;alert" in page
    assert not re.search(r'(src|href)="(?!#|data:image/png;base64,|https://(www\.generaterealdata\.com|github\.com)/)', page)
    assert "default-src 'none'" in page and "prefers-color-scheme:dark" in page
    assert "relational-profiler explore" in page and "GenerateRealData</a>" in page


def test_many_tables_and_columns_stay_small():
    rng = np.random.default_rng(5)
    wide = pd.DataFrame({f"m{i}": rng.normal(size=80) for i in range(80)} | {f"g{i}": rng.choice(list("abcd"), 80) for i in range(40)})
    small = {f"table_{i}": pd.DataFrame({"id": range(1, 41), "amount": rng.random(40), "kind": rng.choice(list("xyz"), 40),
                                         "made_on": pd.date_range("2025-01-01", periods=40)}) for i in range(69)}
    page = explore({"wide": wide, **small}).html()
    assert len(page) < 700_000, len(page)


def test_nothing_to_say():
    x = explore({"empty": pd.DataFrame({"a": pd.Series([], dtype="float64")}), "one": pd.DataFrame({"b": [1.5]})})
    assert "No rows, so there is nothing to draw" in x.html()


def test_python_api_and_tips(tmp_path, frames):
    out = explore(frames, tips=False).write_html(tmp_path / "sub" / "explore.html")
    page = out.read_text("utf-8")
    assert "Learn more" not in page and "GenerateRealData" in page
    explore(frames)
    assert callable(relational_profiler.explore)  # a submodule of that name would take its place


def test_round_steps_and_tails():
    assert [_nice(x) for x in (0.7, 1.2, 2.2, 3, 7, 0.03)] == [1, 2, 2.5, 5, 10, pytest.approx(0.05)]
    assert _nice(0.4, True) == 1 and _nice(33, True) == 50
    assert _without_tails(0, 1e6, 1, 10) == (0, 10) and _without_tails(0, 12, 1, 10) == (0, 12)
    import datetime as dt
    assert len(_periods(dt.date(2024, 1, 31), dt.date(2025, 1, 1), "month")) == 13


def test_a_sample_shows_which_columns_have_common_patterns(folder, monkeypatch):
    from relational_profiler import statistics

    r = random.Random(4)
    words = "red blue big small old new wide narrow Oslo Rome lamp chair table".split()
    write_csv(folder, "things", ["thing_id", "code", "token", "room", "about", "town"], [
        [str(i), f"AB-{i:04d}", f"{r.getrandbits(80):020x}", f"Room {i}" if i % 60 == 0 else "", " ".join(r.choice(words) for _ in range(9)), r.choice(["Århus", "Köln", "Łódź"])]
        for i in range(1, 1201)])

    def patterns():
        return {c["name"]: c["text"]["patterns"] for c in explore(folder).data["tables"][0]["columns"] if c.get("text")}

    in_all_rows = patterns()
    monkeypatch.setattr(statistics, "SOME_ROWS", 50)
    assert patterns() == in_all_rows
    assert in_all_rows["code"] == [{"pattern": "AA-9999", "rows": 1200}] and in_all_rows["token"] is None and in_all_rows["about"] is None
    assert [x["pattern"] for x in in_all_rows["room"]] == ["Aa\u2026 9\u2026"] and sum(x["rows"] for x in in_all_rows["town"]) == 1200
