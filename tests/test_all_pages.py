"""The command `all`: every page about one database in one folder, linked with each other, from one reading of the data."""

import html
import json
import re
import shutil
from pathlib import Path
from urllib.parse import unquote

import pytest

from relational_profiler import session, write_all
from relational_profiler.cli import demo_path, main
from relational_profiler.loader import InputError

from conftest import write_csv


def pages(folder: Path) -> dict[str, str]:
    return {f.relative_to(folder).as_posix(): f.read_text("utf-8") for f in sorted(folder.rglob("*.html"))}


def dead_links(folder: Path) -> list[str]:
    """Links of the pages to a file, or to a place in a page, that is not there."""
    texts, out = pages(folder), []
    ids = {name: set(re.findall(r'\bid="([^"]+)"', t)) for name, t in texts.items()}
    for name, t in texts.items():
        for href in {html.unescape(x) for x in re.findall(r'<a\b[^>]*\bhref="([^"]*)"', t)}:
            if re.match(r"[a-z]+:", href):
                continue
            to, _, place = href.partition("#")
            target = (folder / name).parent.joinpath(unquote(to)).resolve() if to else folder.resolve() / name
            if not target.is_file():
                out.append(f"{name}: {href}")
            elif place and place not in ids[target.relative_to(folder.resolve()).as_posix()]:
                out.append(f"{name}: {href} (no such place)")
    return out


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    """The demo data in a folder of its own, and its pages."""
    data = tmp_path_factory.mktemp("all") / "shop"
    shutil.copytree(demo_path(), data)
    return data, write_all(data, data.parent / "pages")


def test_the_pages_and_their_links(shop):
    _, made = shop
    texts = pages(made.folder)
    assert {"report.html", "explore.html", "docs/index.html", "docs/tables/orders.html"} <= set(texts) and "changes.html" not in texts
    assert dead_links(made.folder) == []
    for name, t in texts.items():
        up = "../" * name.count("/")
        [nav] = re.findall(r'<nav class="pages".*?</nav>', t)
        assert re.findall(r'href="([^"]*)"', nav) == [up + x for x in ("report.html", "explore.html", "docs/index.html")], name
        here = {"report.html": "Problems", "explore.html": "Charts"}.get(name, "Documentation")
        assert re.findall(r"aria-current=page>([^<]*)", nav) == [here], name
    assert made.report.data["summary"]["problems"] == 5 and made.changes is None
    assert [f.name for f in made.files] == ["report.html", "explore.html", "index.html", "report.json"]


def test_a_table_has_the_way_to_its_other_pages(shop):
    texts = pages(shop[1].folder)
    for name, others in (("report.html", {"explore.html#", "docs/tables/orders.html"}), ("explore.html", {"report.html#", "docs/tables/orders.html"}),
                         ("docs/tables/orders.html", {"../../report.html#", "../../explore.html#"})):
        hrefs = {x for x in re.findall(r'<a class="also" href="([^"]*)"', texts[name])}
        assert all(any(h.startswith(o) for h in hrefs) for o in others), name


def test_the_charts_say_what_was_found_in_a_column(shop):
    """A column with a finding has a mark on the charts page that leads to the rows in the report."""
    t = pages(shop[1].folder)["explore.html"]
    marks = re.findall(r'<p class="cwarn">([^<]+) <a href="(report\.html#[^"]+)">(?:rows and SQL|details) ', t)
    assert len(marks) >= 5 and len(set(marks)) == len(marks)
    assert "3 rows point to no row of customers" in [said for said, _ in marks]


def test_the_data_is_read_once(shop, tmp_path, monkeypatch):
    read, real = [], session.load
    monkeypatch.setattr(session, "load", lambda *a, **k: (read.append(a), real(*a, **k))[1])
    write_all(shop[0], tmp_path / "pages")
    assert len(read) == 1


def test_a_later_run_says_what_changed(shop, tmp_path):
    data = tmp_path / "shop"
    shutil.copytree(shop[0], data)
    out = tmp_path / "pages"
    write_all(data, out)
    texts = out / "docs" / "descriptions.yml"
    texts.write_text(texts.read_text("utf-8").replace("about:", "about: Words of mine #", 1), "utf-8")
    orders = (data / "orders.csv").read_text("utf-8").splitlines()
    first = orders[1].split(",")
    first[1] = "987"  # a customer that does not exist
    (data / "orders.csv").write_text("\n".join([orders[0], ",".join(first), *orders[2:]]) + "\n", "utf-8")
    made = write_all(data, out)
    assert "Words of mine" in (out / "docs" / "index.html").read_text("utf-8")
    assert [x["issue"] for x in made.changes.data["problems"]["worse"]] == ["orphans: orders.customer_id -> customers.customer_id"]
    assert (out / "changes.html").is_file() and dead_links(out) == []
    for name, t in pages(out).items():
        assert f'href="{"../" * name.count("/")}changes.html"' in re.search(r'<nav class="pages".*?</nav>', t)[0], name
    # the same data once more: the page is there, and says that nothing changed
    again = write_all(data, out)
    assert again.changes and not any(again.changes.data["problems"][k] for k in ("new", "fixed", "worse"))
    # and when it is not wanted, there is none, also not the one of the last time
    assert write_all(data, out, compare=False).changes is None and not (out / "changes.html").exists() and dead_links(out) == []


def test_other_data_is_not_compared(shop, tmp_path):
    out = tmp_path / "pages"
    write_csv(tmp_path / "library", "books", ["book_id", "title"], [[str(i), f"Book {i}"] for i in range(1, 40)])
    write_all(shop[0], out)
    made = write_all(tmp_path / "library", out)
    assert made.changes is None and not (out / "changes.html").exists() and json.loads((out / "report.json").read_text("utf-8"))["source"]["name"] == "library"
    assert set(pages(out)) == {"report.html", "explore.html", "docs/index.html", "docs/tables/books.html"}  # the pages of the other tables are gone


@pytest.mark.parametrize("name", ["report.html", "report.json", "docs/index.html"])
def test_files_of_others_are_never_replaced(shop, tmp_path, name):
    out = tmp_path / "pages"
    (out / name).parent.mkdir(parents=True)
    (out / name).write_text('{"mine": 1}' if name.endswith("json") else "<h1>Mine</h1>", "utf-8")
    with pytest.raises(InputError):
        write_all(shop[0], out)
    assert [f.relative_to(out).as_posix() for f in out.rglob("*") if f.is_file()] == [name]


@pytest.mark.parametrize("option", ["mask_pii", "no values"])
def test_values_are_hidden_in_every_page(folder, tmp_path, option):
    write_csv(folder, "people", ["person_id", "full_name", "email", "password", "city"],
              [[str(i), f"Zelda Quirk{i}", f"zelda{i}@quirk.test", f"pw-{i * 7919 % 9973}-x", ["Lisbon", "Porto"][i % 2]] for i in range(1, 61)])
    write_csv(folder, "visits", ["visit_id", "person_id", "email"], [[str(i), str(i % 64 + 1), f"zelda{i % 60 + 1}@quirk.test"] for i in range(1, 201)])
    made = write_all(folder, tmp_path / "pages", **({"mask_pii": True} if option == "mask_pii" else {"include_values": False}))
    for f in made.folder.rglob("*"):
        if f.is_file():
            t = f.read_text("utf-8")
            assert "Zelda" not in t and "@quirk.test" not in t and "pw-" not in t, f.name
            assert option == "mask_pii" or "Lisbon" not in t, f.name
    assert dead_links(made.folder) == []


def test_the_command(shop, tmp_path, capsys, monkeypatch):
    opened = []
    monkeypatch.setattr("relational_profiler.cli._open_page", lambda path, wanted: opened.append((Path(path).name, wanted)) or "")
    out = tmp_path / "pages"
    assert main(["all", str(shop[0]), "--out-dir", str(out), "--open"]) == 0
    said = capsys.readouterr().out
    for line in (f"What is wrong with the data:  {out / 'report.html'}", f"What the data looks like:     {out / 'explore.html'}",
                 f"Documentation of the tables:  {out / 'docs' / 'index.html'}"):
        assert line in said
    assert "What changed" not in said and opened == [("report.html", True)]
    assert main(["all", str(shop[0]), "--out-dir", str(out)]) == 0
    assert f"What changed since last time: {out / 'changes.html'}" in capsys.readouterr().out
    assert main(["all", str(shop[0] / "orders.csv"), "--out-dir", str(shop[0] / "orders.csv")]) == 2


def test_the_default_folder_is_one_of_its_own(shop, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["all", str(shop[0]), "-q"]) == 0
    assert [f.name for f in tmp_path.iterdir()] == ["relational-profiler-pages"] and capsys.readouterr().out == ""


def test_dataframes(tmp_path):
    pd = pytest.importorskip("pandas")
    made = write_all({"a table": pd.DataFrame({"a_id": range(1, 41), "wort & \u00fc": ["x", "y"] * 20})}, tmp_path / "pages")
    assert dead_links(made.folder) == [] and made.docs.index.is_file()
    assert repr(made).startswith("<Pages about ")
