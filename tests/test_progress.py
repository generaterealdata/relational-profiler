"""The progress line: only for a person who is watching, and only a rough range for long runs."""

from __future__ import annotations

import io
import re
import time

import pytest

from conftest import write_csv
from relational_profiler import profile, progress
from relational_profiler.cli import main
from relational_profiler.progress import STEPS, Bar, Steps, make_bar, time_range


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.mark.parametrize("seconds, said", [
    (5, None), (30, "about 20-50 seconds"), (50, "about 30-70 seconds"), (70, "up to 2 minutes"),
    (130, "about 1-4 minutes"), (600, "about 7-14 minutes"), (7200, "about 1-3 hours")])
def test_only_a_range(seconds, said):
    assert time_range(seconds) == said


def test_no_bar_without_a_person(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    assert make_bar(io.StringIO()) is None  # a file or a pipe
    bar = make_bar(Terminal())
    assert isinstance(bar, Bar)
    bar.close()
    monkeypatch.setenv("CI", "true")
    assert make_bar(Terminal()) is None


def test_steps_only_move_forward():
    bar = Bar(Terminal())
    steps, seen = Steps(bar, ["read", "links", "rules"]), []
    for name in ("read", "links", "rules"):
        steps.start(name)
        seen.append(bar.share)
        for i in range(3):
            steps.part(i, 3, f"t{i}", 1)
            seen.append(bar.share)
    steps.finish()
    assert seen == sorted(seen) and seen[0] == 0 and seen[-1] < 1
    assert set(steps.seconds) == {"read", "links", "rules"}


def test_a_long_run_shows_a_range_and_a_short_one_does_not():
    bar = Bar(Terminal())
    bar._stop.set()
    bar.label, bar.share, bar._share_at = "Finding keys and links", 0.25, 5.0  # 20 seconds in all
    assert "left" not in bar.line(5.0)
    bar._share_at = 30.0  # two minutes in all
    line = bar.line(30.0)
    assert "about 1-3 minutes left" in line and "0:30" in line and "Finding keys and links" in line
    assert not re.search(r"\d%", line)
    bar._ahead, bar._ahead_since = 0.5, 30.0  # one long query: the bar still moves, and never says it is done
    assert bar.reached(30.0) < bar.reached(60.0) < bar.reached(600.0) <= 0.75
    assert bar.left(600.0) >= 0.25 * 120


def test_the_line_is_drawn_and_removed(monkeypatch):
    monkeypatch.setattr(progress, "QUIET_START", 0.0)
    out = Terminal()
    steps = Steps(Bar(out), ["read"])
    steps.start("read")
    steps.part(0, 1, "orders.csv", 1)
    time.sleep(0.7)
    steps.finish()
    text = out.getvalue()
    assert "Reading the data: orders.csv" in text and "\n" not in text
    assert text.endswith("\r") and set(text.split("\r")[-2]) == {" "}  # nothing is left on the line


def test_a_short_run_draws_nothing():
    out = Terminal()
    steps = Steps(Bar(out), ["read"])
    steps.start("read")
    steps.finish()
    assert out.getvalue() == ""


def test_command_line_shows_no_bar_in_a_pipe(folder, tmp_path, capsys):
    write_csv(folder, "a", ["a_id"], [[1], [2]])
    assert main(["profile", str(folder), "--out", str(tmp_path / "r.html")]) == 0
    assert capsys.readouterr().err == ""


def test_every_step_of_a_run_is_known(folder):
    write_csv(folder, "a", ["a_id", "x"], [[i, i] for i in range(50)])
    p = profile(folder)
    assert list(p.step_seconds) == ["read", "columns", "links", "orphans", "totals", "dates", "rules", "duplicates", "values"]
    assert set(p.step_seconds) <= set(STEPS)
    assert "rules" not in profile(folder, quick=True).step_seconds


def test_a_plain_function_gets_lines_of_text():
    lines = []
    Steps(lines.append).say("Reading orders (about 5 rows)")
    assert lines == ["Reading orders (about 5 rows)"]
