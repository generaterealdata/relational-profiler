"""DataFrames and Arrow tables as input (Python API only)."""

import pytest

import relational_profiler as rp
from relational_profiler.loader import InputError


def _link(p, child, parent):
    return next((l for l in p.data["links"] if l["child"]["table"] == child and l["parent"]["table"] == parent
                 and l["status"] in ("declared", "configured", "inferred")), None)


def test_pandas_frames_find_links_and_orphans():
    pd = pytest.importorskip("pandas")
    customers = pd.DataFrame({"customer_id": [1, 2, 3, 4], "name": ["Ann", "Bo", "Cy", "Di"]})
    # an integer column with a gap: pandas stores it as float (2.0, NaN); it must still match customer 2
    orders = pd.DataFrame({"order_id": range(1, 9),
                           "customer_id": [1, 2, 2, 3, None, 4, 1, 9],
                           "total": [10.0, 20.5, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0]})
    assert orders["customer_id"].dtype == "float64"
    p = rp.profile({"customers": customers, "orders": orders}, generated_at="2026-01-01T00:00:00+00:00")
    assert p.data["source"]["kind"] == "dataframe"
    assert p.data["source"]["name"] == "DataFrames"
    assert {t["format"] for t in p.data["tables"]} == {"dataframe"}
    assert {t["source"] for t in p.data["tables"]} == {"pandas DataFrame"}
    col = next(c for t in p.data["tables"] if t["name"] == "orders" for c in t["columns"] if c["name"] == "customer_id")
    assert col["kind"] == "integer"
    link = _link(p, "orders", "customers")
    assert link is not None
    assert link["health"]["orphans"]["rows"] == 1  # customer 9 is not there
    assert p.data["tables"][0]["primary_key"]["column"] == "customer_id"


def test_pandas_named_index_becomes_a_column_and_frames_are_not_changed():
    pd = pytest.importorskip("pandas")
    df = pd.DataFrame({"product_id": [10, 11, 12], "price": [1.5, 2.0, 3.0]}).set_index("product_id")
    before = df.copy()
    p = rp.profile(df)  # one frame alone is table "data"
    t = p.data["tables"][0]
    assert t["name"] == "data"
    assert [c["name"] for c in t["columns"]] == ["product_id", "price"]
    pd.testing.assert_frame_equal(df, before)


def test_polars_and_arrow():
    pl = pytest.importorskip("polars")
    pa = pytest.importorskip("pyarrow")
    users = pl.DataFrame({"user_id": [1, 2, 3], "email_ok": [True, False, True]})
    posts = pa.table({"post_id": [1, 2, 3, 4], "user_id": [1, 1, 3, 7]})
    p = rp.profile({"users": users, "posts": posts,
                    "lazy": pl.LazyFrame({"x": [1, 2]})})
    srcs = {t["name"]: t["source"] for t in p.data["tables"]}
    assert srcs == {"users": "Polars DataFrame", "posts": "Arrow Table", "lazy": "Polars LazyFrame"}
    link = _link(p, "posts", "users")
    assert link is not None and link["health"]["orphans"]["rows"] == 1


def test_frames_bad_input():
    pd = pytest.importorskip("pandas")
    with pytest.raises(InputError, match="not a pandas or Polars DataFrame"):
        rp.profile({"t": [1, 2, 3]})
    with pytest.raises(InputError, match="No DataFrames"):
        rp.profile({})
    with pytest.raises(InputError, match="Two tables are named"):
        rp.profile({"A": pd.DataFrame({"x": [1]}), "a": pd.DataFrame({"x": [1]})})
    with pytest.raises(InputError, match="in memory already"):
        rp.profile({"a": pd.DataFrame({"x": [1]})}, sample=10)


def test_frames_with_a_links_file(tmp_path):
    pd = pytest.importorskip("pandas")
    cfg = tmp_path / "links.yml"
    cfg.write_text("version: 1\nlinks:\n  accept:\n    - orders.buyer -> customers.customer_id\n", encoding="utf-8")
    customers = pd.DataFrame({"customer_id": [1, 2, 3]})
    orders = pd.DataFrame({"order_id": [1, 2, 3], "buyer": [1, 2, 5]})
    p = rp.profile({"customers": customers, "orders": orders}, config=cfg)
    link = next(l for l in p.data["links"] if l["status"] == "configured")
    assert link["child"]["column"] == "buyer" and link["health"]["orphans"]["rows"] == 1
    p.html()
    p.markdown()


def test_whole_numbers_with_gaps_are_whole_numbers():
    """pandas keeps them as 1.0, 2.0 and NaN. A price that has cents stays a decimal, and so does one without gaps."""
    pd = pytest.importorskip("pandas")
    n = 60
    parent = [float("nan") if i < 6 else float(i // 3 + 1) for i in range(1, n + 1)]
    replies = pd.DataFrame({"id": range(1, n + 1), "parent": parent, "likes": [float("nan") if i % 9 == 0 else float(i % 7) for i in range(n)],
                            "score": [float("nan") if i % 9 == 0 else i / 4 for i in range(n)], "weight": [float(i) for i in range(n)]})
    p = rp.profile({"replies": replies})
    assert {c["name"]: c["type"] for c in p.data["tables"][0]["columns"] if c["name"] != "id"} == {"parent": "integer", "likes": "integer", "score": "decimal", "weight": "decimal"}
    assert [l["id"] for l in p.accepted_links] == ["replies.parent -> replies.id"]
    assert str(replies["parent"].dtype) == "float64"  # the data of the caller is not changed
