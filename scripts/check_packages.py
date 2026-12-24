"""Check the wheel and the sdist before they are published: the version, the tag, the changelog, and that they hold no file
that is not in the repository.

    python -m build
    python scripts/check_packages.py dist [--tag v0.1.0] [--notes notes.md]

--notes writes the changelog text of this version, for the GitHub release.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "src/relational_profiler/"
MADE = re.compile(r"PKG-INFO|setup\.cfg|src/relational_profiler\.egg-info/[^/]+")  # made by the build, not in the repository


def problems(dist: Path, tag: str, version: str, notes: str, tracked: set[str]) -> list[str]:
    out = []
    if tag and tag != f"v{version}":
        out.append(f"the tag is {tag}, but __version__ is {version}")
    if not notes:
        out.append(f"CHANGELOG.md has no text under '## [{version}] - YYYY-MM-DD'")
    base = f"relational_profiler-{version}"
    want = {f"{base}-py3-none-any.whl", f"{base}.tar.gz"}
    have = {p.name for p in dist.iterdir()}
    if have != want:
        return out + [f"{dist} holds {sorted(have)}, not {sorted(want)}"]

    with zipfile.ZipFile(dist / f"{base}-py3-none-any.whl") as z:
        wheel = {n for n in z.namelist() if not n.endswith("/")}
    code = {"src/" + n for n in wheel if not n.startswith(f"{base}.dist-info/")}
    expected = {f for f in tracked if f.startswith(PACKAGE)}
    out += [f"the wheel holds {n}, which is not part of the package in the repository" for n in sorted(code - expected)]
    out += [f"the wheel lacks {n}" for n in sorted(expected - code)]

    with tarfile.open(dist / f"{base}.tar.gz") as t:
        sdist = {m.name.removeprefix(base + "/") for m in t.getmembers() if not m.isdir()}
    out += [f"the sdist holds {n}, which is not in the repository" for n in sorted(sdist - tracked) if not MADE.fullmatch(n)]
    out += [f"the sdist lacks {n}" for n in sorted((expected | {"LICENSE", "NOTICE", "README.md", "pyproject.toml"}) - sdist)]
    return out


def main() -> int:
    a = argparse.ArgumentParser(description="Check the wheel and the sdist before they are published.")
    a.add_argument("dist", type=Path)
    a.add_argument("--tag", default="", help="must be v and the version; empty: not checked")
    a.add_argument("--notes", type=Path, help="write the changelog text of this version to this file")
    a = a.parse_args()
    init = (ROOT / PACKAGE / "__init__.py").read_text(encoding="utf-8")
    version = re.search(r'^__version__ = "(.+)"$', init, re.M)[1]
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    section = re.search(rf"^## \[{re.escape(version)}\] - \d{{4}}-\d\d-\d\d\n(.*?)(?=^## \[|\Z)", changelog, re.M | re.S)
    notes = section[1].strip() if section else ""
    tracked = set(subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)
                  .stdout.decode("utf-8").split("\0")) - {""}
    found = problems(a.dist, a.tag, version, notes, tracked)
    for p in found:
        print("PROBLEM:", p)
    if found:
        return 1
    if a.notes:
        a.notes.write_text(notes + "\n", encoding="utf-8", newline="\n")
    print(f"Version {version}{', tag ' + a.tag if a.tag else ', no tag to check'}: both packages hold only files of the repository")
    return 0


if __name__ == "__main__":
    sys.exit(main())
