"""Every page about one database in one folder, linked with each other: the problems, the charts, the documentation, and from the second
run on what changed since the last one. The data is read once.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote

from . import diff
from .dbdocs import Docs, _check_replace, file_names
from .dbsource import is_url
from .descriptions import FILE_NAME, Descriptions
from .erd import table_anchors
from .html_report import about_columns
from .loader import InputError
from .page import Together, together
from .result import Profile, profile, source_name
from .session import is_frames
from .statistics import look

REPORT, CHARTS, CHANGES, JSON = "report.html", "explore.html", "changes.html", "report.json"


class Pages:
    """What write_all() made: folder, report (a Profile), charts (an Explore), docs (a Docs), changes (a diff.Changes since the last run in
    this folder, or None) and files."""

    def __init__(self, folder: Path, report: Profile, charts, docs: Docs, changes: diff.Changes | None, files: list[Path]):
        self.folder, self.report, self.charts, self.docs, self.changes, self.files = folder, report, charts, docs, changes, files

    def __repr__(self) -> str:
        return f"<Pages about {self.report.data['source']['name']} in {self.folder}: {', '.join(p.name for p in self.files)}>"


def write_all(path: str | os.PathLike, out_dir: str | os.PathLike = "relational-profiler-pages", *, compare: bool = True,
              descriptions: str | os.PathLike | None = None, include_values: bool = True, mask_pii: bool = False, tips: bool = True,
              name: str | None = None, config: str | os.PathLike | bool | None = None, schema: str | list[str] | None = None,
              sample: int | None = None, sample_method: str = "first", full: bool = False, max_rows: int | None = None,
              timeout: float | None = None, progress=None) -> Pages:
    """Write report.html, explore.html, docs/index.html and report.json into a folder, as pages that link to each other.

    When the folder holds the report.json of an earlier run on the same data, changes.html says what changed since then
    (compare=False: never). path and the options mean the same as in profile(); descriptions as in write_docs() (default:
    docs/descriptions.yml in the folder). The documentation shows example values here, because the report beside it does;
    include_values=False or mask_pii=True hides them in every page. Returns a Pages: folder, report, charts, docs, changes, files.
    """
    out = Path(out_dir)
    if out.is_file():
        raise InputError(f"{out} is a file; name a folder for the pages")
    _check_replace([out / x for x in (REPORT, CHARTS, CHANGES, "docs/index.html")])
    last = _last_run(out / JSON)
    texts = Descriptions(descriptions or out / "docs" / FILE_NAME)  # a mistake in it shows before the data is read
    if name is None and not is_frames(path) and not is_url(str(path)):
        name = source_name(path)
    made = []
    p = profile(path, include_values=include_values, mask_pii=mask_pii, tips=tips, name=name, config=config, schema=schema, sample=sample,
                sample_method=sample_method, full=full, max_rows=max_rows, timeout=timeout, progress=progress,
                _also=("statistics", lambda s: made.append(look(s, {"include_values": include_values, "mask_pii": mask_pii, "tips": tips}))))
    d, x = p.data, made[0]
    texts.save({t["name"]: [c["name"] for c in t["columns"]] for t in d["tables"]})
    changes = diff.Changes(diff.diff_reports(last.data, d)) if last and compare and _same_data(last.data, d) else None

    with together(_addresses(d, bool(changes))):
        docs = Docs(d, texts, out / "docs")
        files = [p.write_html(out / REPORT), x.write_html(out / CHARTS), docs.index]
        if changes:
            files.append(changes.write_html(out / CHANGES))
        else:  # one of another database, or of a run that is not the last one any more
            (out / CHANGES).unlink(missing_ok=True)
    files.append(p.write_json(out / JSON))  # at the end: a run that fails leaves the last one to compare with
    return Pages(out, p, x, docs, changes, files)


def _last_run(path: Path) -> Profile | None:
    if not path.exists():
        return None
    try:
        p = Profile.from_json(path)
        ours = p.data["tool"]["name"] == "relational-profiler"
    except (ValueError, KeyError, TypeError):
        ours = False
    if not ours:
        raise InputError(f"{path} was not written by relational-profiler; choose another folder")
    return p if str(p.data["schema_version"]).startswith("1.") and not p.data.get("quick") else None


def _same_data(old: dict, new: dict) -> bool:
    """The last run was about this data, too: it has its name, and a table that is still there."""
    return old["source"]["name"] == new["source"]["name"] and bool({t["name"] for t in old["tables"]} & {t["name"] for t in new["tables"]})


def _addresses(d: dict, changes: bool) -> Together:
    anchors, files = table_anchors(d), file_names([t["name"] for t in d["tables"]])
    pages = [("report", "Problems", REPORT), ("explore", "Charts", CHARTS), ("documentation", "Documentation", "docs/index.html")]
    tables = {t["name"]: {"report": f"{REPORT}#{anchors[t['name']]}", "explore": f"{CHARTS}#t{i}",
                          "documentation": f"docs/tables/{quote(files[t['name']])}.html"} for i, t in enumerate(d["tables"])}
    return Together(pages + [("what changed", "What changed", CHANGES)] * changes, tables,
                    {k: [(f"{REPORT}#{a}", said) for a, said in found] for k, found in about_columns(d).items()})


__all__ = ["Pages", "write_all"]
