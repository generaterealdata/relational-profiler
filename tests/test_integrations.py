"""The GitHub Action (action.yml) and the pre-commit hook (.pre-commit-hooks.yaml) call the CLI correctly."""

import re
import shlex
from pathlib import Path

import yaml

from relational_profiler.cli import FAIL_ON_CHOICES, _parser, main

from conftest import write_csv

ROOT = Path(__file__).resolve().parent.parent


def test_action_inputs_and_command():
    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    assert action["runs"]["using"] == "composite"
    inputs = action["inputs"]
    assert set(inputs) == {"path", "url-env", "fail-on", "baseline", "mask-pii", "args", "out-dir", "extras",
                           "python-version"}
    assert inputs["mask-pii"]["default"] == "true"  # the job summary can be public
    assert inputs["fail-on"]["default"] in FAIL_ON_CHOICES
    profile_step = next(s for s in action["runs"]["steps"] if s.get("id") == "profile")
    script = profile_step["run"]
    # inputs reach the script only through environment variables, never pasted into the shell text
    assert "${{" not in script
    for step in action["runs"]["steps"]:
        assert "${{ inputs." not in step.get("run", "")
    # every option the script passes is one the CLI knows
    opts = set(re.findall(r"(--[a-z-]+)", script))
    known = {o for a in _parser()._subparsers._group_actions[0].choices["profile"]._actions for o in a.option_strings}
    assert opts <= known, opts - known


def test_every_lowest_version_is_tested_in_ci():
    """The jobs that install the lowest versions together cover every extra, and a missing server fails its job."""
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8"))["jobs"]
    extras = (ROOT / "pyproject.toml").read_text(encoding="utf-8").split("[project.optional-dependencies]\n")[1].split("\n[")[0]
    covered = set()
    for job in jobs.values():
        for step in job["steps"]:
            for names in re.findall(r'lowest-direct -e "\.\[([a-z,]+)\]"', step.get("run", "")):
                covered |= set(names.split(","))
        assert not job.get("services") or job["env"]["RP_TEST_REQUIRE_SERVERS"] == "1"
    assert covered == set(re.findall(r"^(\w+) = ", extras, re.M))


def test_pre_commit_hook_runs(folder, tmp_path, monkeypatch, capsys):
    hooks = yaml.safe_load((ROOT / ".pre-commit-hooks.yaml").read_text(encoding="utf-8"))
    hook = hooks[0]
    assert hook["id"] == "relational-profiler" and hook["pass_filenames"] is False
    assert re.search(hook["files"], "data/orders.csv") and re.search(hook["files"], "relational-profiler.yml")
    assert not re.search(hook["files"], ".github/workflows/tests.yml")
    entry = shlex.split(hook["entry"])
    assert entry[0] == "relational-profiler"
    write_csv(folder, "customers", ["customer_id"], [[str(i)] for i in range(1, 21)])
    write_csv(folder, "orders", ["order_id", "customer_id"], [[str(i), str(i % 20 + 1)] for i in range(1, 40)]
              + [["40", "99"]])
    work = tmp_path / "repo"
    work.mkdir()
    monkeypatch.chdir(work)
    argv = entry[1:] + [str(folder), "--fail-on", "orphans"]
    assert main(argv) == 1  # the orphan fails the commit
    assert list(work.iterdir()) == []  # --markdown - writes no file into the repository
    out = capsys.readouterr()
    assert "orders.customer_id" in out.out + out.err
