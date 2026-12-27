"""How a result looks in a notebook and in plain Python. A real JupyterLab was used by hand; see docs/python.md."""

import json
import re
import sys
import types
from pathlib import Path

import pytest

from relational_profiler import explore, profile, write_docs
from relational_profiler.cli import demo_path
from relational_profiler.progress import in_notebook, make_bar


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    return {"profile": profile(demo_path()), "explore": explore(demo_path()),
            "docs": write_docs(demo_path(), tmp_path_factory.mktemp("d") / "docs")}


class Kernel:
    """Stands in for IPython inside a Jupyter kernel, which is where a shell has a `kernel`."""

    def __init__(self, monkeypatch, kernel=True):
        self.shown, self.updates = [], []
        ipython, display = types.ModuleType("IPython"), types.ModuleType("IPython.display")
        shell = types.SimpleNamespace(config={"IPKernelApp": {}}, kernel=object() if kernel else None)
        ipython.get_ipython, ipython.display = (lambda: shell), display

        def show(data, raw=False, display_id=None):
            self.shown.append(data)
            return types.SimpleNamespace(update=lambda data, raw: self.updates.append(data["text/plain"]))

        display.display = show
        monkeypatch.setitem(sys.modules, "IPython", ipython)
        monkeypatch.setitem(sys.modules, "IPython.display", display)


def test_plain_text_forms(results):
    assert repr(results["profile"]) == "<Profile of demo_data: 7 tables, 1,011 rows, 7 links; 5 problems, 8 to check>"
    assert repr(results["explore"]) == "<Explore of demo_data: 7 tables, 35 columns, 1,011 rows, 7 links>"
    assert repr(results["docs"]).startswith("<Docs of demo_data: 7 tables, 35 columns, 7 links, in ")


@pytest.mark.parametrize("kind", ["profile", "explore", "docs"])
def test_the_summary_changes_nothing_around_it(results, kind):
    html = results[kind]._repr_html_()
    assert len(html) < 8_000
    assert not re.search(r"<(style|script|link|iframe)\b| class=| id=", html)
    assert "color:inherit" in html and "background" not in html  # readable in a dark theme and in a light one
    assert "relational-profiler by" in html and "GenerateRealData</a>" in html and ".show()" in html


def test_the_summary_says_what_matters(results):
    html = results["profile"]._repr_html_()
    assert "Orphan rows" in html and "have no match in customers.customer_id" in html and "and 11 more" in html and "Use --mask-pii before you share it" in html
    assert "7 tables without a description" in results["docs"]._repr_html_()


def test_a_name_cannot_break_out_of_the_summary(tmp_path):
    (tmp_path / "a.csv").write_text("id,x\n1,2\n2,3\n", encoding="utf-8")
    assert "&lt;img&gt;" in profile(tmp_path, name="<img>")._repr_html_()


@pytest.mark.parametrize("kind", ["profile", "explore", "docs"])
def test_show_puts_the_page_in_a_frame_of_its_own(results, kind, monkeypatch):
    kernel = Kernel(monkeypatch)
    results[kind].show(height=400)
    (data,) = kernel.shown
    html = data["text/html"]
    assert html.startswith("<iframe srcdoc=") and html.count("<") == 2 and "height:400px" in html
    assert "allow-same-origin" not in html  # the page cannot reach the notebook
    assert data["text/plain"] == repr(results[kind])


def test_all_pages_of_the_documentation_are_in_the_frame(results):
    page = results["docs"]._page()
    pages, style = json.loads(re.search(r"var all=(\[.*?\]),pages=", page, re.S).group(1))
    assert list(pages)[0] == "index.html" and set(pages) == {p.relative_to(results["docs"].folder).as_posix() for p in results["docs"].files}
    assert all(style not in p and p.count("@style@") == 1 and p.count("parent.postMessage") == 1 for p in pages.values())


def test_show_outside_a_notebook_says_what_to_do(results, capsys):
    results["profile"].show()
    assert "show() works in a Jupyter notebook" in capsys.readouterr().out


def test_progress_in_a_notebook_is_updated_in_place(monkeypatch):
    kernel = Kernel(monkeypatch)
    assert in_notebook()
    bar = make_bar()
    bar.show("Reading the data", 0.1, "orders")
    bar._draw()
    bar.close()
    assert len(kernel.shown) == 1 and kernel.updates[0].startswith("Reading the data: orders  [") and kernel.updates[-1] == ""


def test_a_plain_ipython_terminal_is_not_a_notebook(monkeypatch):
    Kernel(monkeypatch, kernel=False)
    assert not in_notebook()


def test_duckdb_may_refuse_the_bar_setting(monkeypatch):
    """Inside a notebook without ipywidgets DuckDB raises when its own progress bar is switched off."""
    import duckdb

    from relational_profiler import loader

    class Connection:
        def execute(self, sql):
            raise duckdb.InvalidInputException("required package 'ipywidgets' is missing")

    monkeypatch.setattr(loader.duckdb, "connect", lambda *a, **k: Connection())
    assert isinstance(loader.connect(), Connection)


def test_the_example_notebook_holds_real_outputs_and_nothing_private():
    path = Path(__file__).resolve().parents[1] / "docs" / "example.ipynb"
    text = path.read_text(encoding="utf-8")
    assert not re.search(r"[A-Z]:\\\\|/home/|/Users/|@", text) and len(text) < 60_000
    cells = [c for c in json.loads(text)["cells"] if c["cell_type"] == "code"]
    assert all(o["output_type"] != "error" for c in cells for o in c["outputs"])
    assert sum("text/html" in o.get("data", {}) for c in cells for o in c["outputs"]) == 4