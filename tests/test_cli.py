import json
import subprocess
import sys

import pytest

from relational_profiler import profile
from relational_profiler.cli import main

from conftest import write_csv


def data(folder, orphans=True):
    write_csv(folder, "customers", ["customer_id", "name"], [[str(i), f"N{i}"] for i in range(1, 11)])
    rows = [[str(i), str(i % 10 + 1), "10.00", "paid"] for i in range(1, 21)]
    if orphans:
        rows.append(["21", "99", "10.00", "cancelled"])
    write_csv(folder, "orders", ["order_id", "customer_id", "total", "status"], rows)
    write_csv(folder, "order_items", ["item_id", "order_id", "line_total"],
              [[str(i), str(i % 20 + 1), "5.00"] for i in range(1, 41)])
    return folder


def test_profile_writes_outputs(folder, tmp_path, capsys):
    out = tmp_path / "o"
    code = main(["profile", str(data(folder)), "--out", str(out / "r.html"), "--json", str(out / "r.json"),
                 "--mmd", str(out / "r.mmd"), "--markdown", str(out / "r.md")])
    assert code == 0
    for name in ("r.html", "r.json", "r.mmd", "r.md"):
        assert (out / name).stat().st_size > 0
    text = capsys.readouterr().out
    assert "Orphans: 1 row in 1 link" in text
    assert json.loads((out / "r.json").read_text("utf-8"))["schema_version"] == "1.0"


def test_fail_on_orphans(folder, tmp_path, capsys):
    code = main(["profile", str(data(folder)), "--json", str(tmp_path / "r.json"), "--fail-on", "orphans"])
    assert code == 1
    err = capsys.readouterr().err
    assert "orders.customer_id: 1 row" in err and "no match in customers.customer_id" in err
    clean = tmp_path / "clean"
    assert main(["profile", str(data(clean, orphans=False)), "--json", str(tmp_path / "c.json"),
                 "--fail-on", "orphans", "-q"]) == 0


def test_totals_never_fail_unless_asked(folder, tmp_path):
    args = ["profile", str(data(folder, orphans=False)), "--json", str(tmp_path / "r.json"), "-q"]
    assert main(args) == 0
    r = json.loads((tmp_path / "r.json").read_text("utf-8"))
    assert r["totals"][0]["mismatches"] == 0
    # make one total off, and ask for totals to fail
    p = folder / "orders.csv"
    p.write_text(p.read_text("utf-8").replace("1,2,10.00,paid", "1,2,11.00,paid"), "utf-8")
    assert main(args) == 0
    assert main(args + ["--fail-on", "orphans,totals"]) == 1


def test_where_and_tolerance_flags(folder, tmp_path):
    main(["profile", str(data(folder)), "--json", str(tmp_path / "r.json"), "-q",
          "--where", "orders: status <> 'cancelled'", "--tolerance", "0.5", "--tolerance-pct", "1"])
    r = json.loads((tmp_path / "r.json").read_text("utf-8"))
    assert r["settings"]["where"] == {"orders": "status <> 'cancelled'"}
    assert r["totals"][0]["parents_compared"] == 20
    assert r["totals"][0]["tolerance"] == {"absolute": 0.5, "percent": 1.0}


def test_markdown_to_stdout(folder, capsys):
    assert main(["profile", str(data(folder)), "--markdown", "-"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("## relational-profiler:")
    assert "Links:" not in out  # the console summary is not mixed into the Markdown


def test_default_output_is_report_html(folder, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["profile", str(data(folder)), "-q"]) == 0
    assert (tmp_path / "report.html").exists()


def test_input_errors_exit_2(tmp_path, capsys):
    assert main(["profile", str(tmp_path / "missing")]) == 2
    assert "Path not found" in capsys.readouterr().err
    assert main(["profile", str(tmp_path), "--fail-on", "everything"]) == 2
    assert main(["profile", str(tmp_path), "--total", "nonsense"]) == 2
    assert main([]) == 2


def test_no_values_flag(folder, tmp_path):
    main(["profile", str(data(folder)), "--json", str(tmp_path / "r.json"), "--no-values", "-q"])
    r = json.loads((tmp_path / "r.json").read_text("utf-8"))
    assert r["settings"]["include_values"] is False
    assert all(c["top_values"] == [] for t in r["tables"] for c in t["columns"])


def test_demo_command(tmp_path, capsys):
    out = tmp_path / "demo"
    assert main(["demo", "--out-dir", str(out)]) == 0
    for name in ("report.html", "report.json", "erd.mmd", "summary.md"):
        assert (out / name).exists()
    assert "relational-profiler profile" in capsys.readouterr().out


def test_module_entry_point_and_version():
    r = subprocess.run([sys.executable, "-m", "relational_profiler", "--version"], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.startswith("relational-profiler ")


def test_name_option(folder, tmp_path):
    main(["profile", str(data(folder)), "--json", str(tmp_path / "r.json"), "--name", "Nightly export", "-q"])
    assert json.loads((tmp_path / "r.json").read_text("utf-8"))["source"]["name"] == "Nightly export"


def test_no_values_leaves_out_the_folders_above_the_data(tmp_path, capsys):
    """A full path can hold a person's user name: not in the source, the title, the links file or an error text."""
    folder = tmp_path / "jane.doe" / "data"
    data(folder)
    (folder / "relational-profiler.yml").write_text("ignore:\n  tables: [none]\n", encoding="utf-8")
    (folder / "broken.parquet").write_bytes(b"PAR1 not a parquet file PAR1")
    out = tmp_path / "out"
    out.mkdir()
    args = ["--out", str(out / "r.html"), "--json", str(out / "r.json"), "--markdown", str(out / "r.md"),
            "--dictionary", str(out / "d.md"), "--dbml", str(out / "e.dbml")]
    assert main(["profile", str(folder), "--no-values", *args]) == 0
    assert main(["explore", str(folder), "--no-values", "--out", str(out / "x.html")]) == 0
    r = json.loads((out / "r.json").read_text("utf-8"))
    assert r["source"]["path"] == r["source"]["name"] == "data" and r["config"]["path"] == "relational-profiler.yml"
    assert "'broken.parquet'" in next(x["reason"] for x in r["skipped"] if x["file"] == "broken.parquet")
    for f in out.iterdir():
        assert "jane.doe" not in f.read_text("utf-8"), f.name
    assert "jane.doe" not in capsys.readouterr().out
    assert main(["profile", str(folder), "--json", str(out / "r.json"), "-q"]) == 0
    assert json.loads((out / "r.json").read_text("utf-8"))["source"]["path"] == str(folder)


def test_error_texts_keep_only_the_file_name():
    from relational_profiler.loader import short_error

    for text, short in [("Footer error in file 'C:\\Users\\Al O'Brien\\d\\b.parquet'", "Footer error in file 'b.parquet'"),
                        ('Cannot open file "/home/al/x.csv": denied', 'Cannot open file "x.csv": denied'),
                        ("Could not convert 'a/b' to INT32", "Could not convert 'a/b' to INT32")]:
        assert short_error(Exception(text)) == short


def test_the_summary_starts_with_a_verdict_and_ends_with_what_to_open(folder, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["profile", str(data(folder))]) == 0
    lines = capsys.readouterr().out.rstrip().splitlines()
    warnings = profile(folder).data["summary"]["warnings"]
    assert warnings == 1 and lines[0] == "1 problem, 1 thing to check"
    assert lines[-1] == "Open report.html in your browser to see more."
    write_csv(tmp_path / "clean", "colours", ["colour_id", "colour"], [["1", "red"], ["2", "blue"]])
    assert main(["profile", str(tmp_path / "clean")]) == 0
    assert capsys.readouterr().out.startswith("No problems found, nothing to check\n")


def test_print_only_writes_nothing(folder, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["profile", str(data(folder)), "--print-only"]) == 0
    out = capsys.readouterr().out
    assert "Orphans: 1 row in 1 link" in out and "No file was written" in out and "Wrote" not in out
    assert main(["profile", str(folder), "--print-only", "--fail-on", "orphans"]) == 1
    capsys.readouterr()
    for more in (["--out", "x.html"], ["--json", "x.json"], ["--markdown", "-"], ["--mmd", "x.mmd"], ["--dbml", "x.dbml"],
                 ["--dictionary", "x.md"], ["--orphans-out", "o"], ["--open"]):
        assert main(["profile", str(folder), "--print-only", *more]) == 2
        assert f"--print-only writes no file, so it cannot be used with {more[0]}" in capsys.readouterr().err
    assert not list(tmp_path.glob("*.*")) and not (tmp_path / "o").exists()


def test_open_shows_the_page(folder, tmp_path, capsys, monkeypatch):
    import webbrowser

    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url: not opened.append(url))
    monkeypatch.chdir(tmp_path)
    data(folder)
    runs = [(["profile", str(folder), "--open"], "report.html"),
            (["profile", str(folder), "--json", "r.json", "--open"], "report.html"),
            (["explore", str(folder), "--open"], "explore.html"),
            (["docs", str(folder), "--open"], "database-docs/index.html"),
            (["docs", str(folder), "--format", "both", "--open", "-q"], "database-docs/index.html"),
            (["compare", "r.json", "r.json", "--open"], "changes.html")]
    for args, page in runs:
        assert main(args) == 0
        assert opened.pop() == (tmp_path / page).resolve().as_uri() and not opened
        assert "in your browser." in capsys.readouterr().out or "-q" in args
    monkeypatch.setattr(webbrowser, "open", lambda url: False)  # a server without a screen
    assert main(["explore", str(folder), "--open"]) == 0
    assert "No browser could be started here. Open explore.html" in capsys.readouterr().out
    assert main(["docs", str(folder), "--format", "markdown", "--open"]) == 2
    assert "--open shows the HTML pages" in capsys.readouterr().err and not opened


def test_help_has_the_common_options_first(capsys):
    for command in ("profile", "explore", "docs"):
        with pytest.raises(SystemExit):
            main([command, "--help"])
        text = capsys.readouterr().out
        common, advanced = text.split("\nadvanced:\n")
        assert "--open" in common and "--mask-pii" in common and "--sample N" in common and "--url-env" in common
        assert "--config" in advanced and "--no-tips" in advanced and "--timeout" in advanced
