"""Documentation of a database: an index page and one page per table, as HTML files that open offline or as Markdown.

The pages are made from the result of profile() and the descriptions file, and from nothing else: no dates, row counts or
run times, so the same database gives the same files and a change in git is a change in the database.
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

from .dbsource import is_url
from .descriptions import FILE_NAME, Descriptions
from .keys import ACCEPTED_STATUSES
from .loader import InputError
from .notebook import Shown, book, counted
from .result import profile, source_name, write_text
from .session import is_frames
from .util import n_of, personal_notice

FORMATS = {"html": ("html",), "markdown": ("markdown",), "both": ("html", "markdown")}
_OURS = re.compile(r'<meta name="generator" content="relational-profiler |^\ufeff?<!-- Written by relational-profiler\.')
INDEX = {"html": "index.html", "markdown": "README.md"}
_RESERVED = {"con", "prn", "aux", "nul", *(f"{x}{i}" for x in ("com", "lpt") for i in range(1, 10))}


def write_docs(path: str | os.PathLike, out_dir: str | os.PathLike = "database-docs", *,
               format: str = "html", descriptions: str | os.PathLike | None = None, include_values: bool = False,
               mask_pii: bool = False, tips: bool = True,
               name: str | None = None, config: str | os.PathLike | bool | None = None, schema: str | list[str] | None = None,
               sample: int | None = None, sample_method: str = "first", full: bool = False, max_rows: int | None = None,
               timeout: float | None = None, progress=None) -> Docs:
    """Write the documentation of a database into a folder: index.html, tables/<table>.html and descriptions.yml.

    format: "html", "markdown" (README.md and tables/<table>.md, which GitHub and GitLab show as pages) or "both".

    path and the options mean the same as in profile(); a file with CREATE TABLE statements and no rows is enough.
    descriptions: the file with your own descriptions (default: descriptions.yml in out_dir). New tables and columns are
    added to it with empty descriptions; what you wrote is never changed. include_values=True adds example values;
    mask_pii=True leaves out those of personal data. Passwords and keys are never shown. Returns a Docs: folder, files, added,
    unknown, data.
    """
    out = Path(out_dir)
    if out.is_file():
        raise InputError(f"{out} is a file; name a folder for the documentation")
    if format not in FORMATS:
        raise InputError(f"format must be one of {', '.join(FORMATS)}, not {format!r}")
    _check_replace([out / INDEX[f] for f in FORMATS[format]])
    texts = Descriptions(descriptions or out / FILE_NAME)  # a mistake in it shows before the database is read
    if name is None and not is_frames(path) and not is_url(str(path)):
        name = source_name(path)
    data = profile(path, include_values=include_values, mask_pii=mask_pii, tips=tips, name=name, config=config, schema=schema, sample=sample,
                   sample_method=sample_method, full=full, max_rows=max_rows, timeout=timeout, progress=progress,
                   auto_duplicates=False, auto_values=False).data
    texts.save({t["name"]: [c["name"] for c in t["columns"]] for t in data["tables"]})
    return Docs(data, texts, out, FORMATS[format])


class Docs(Shown):
    """What write_docs() wrote: folder, index, files, added and unknown entries of the descriptions file, and data.
    show() in a notebook."""

    def __init__(self, data: dict, texts: Descriptions, folder: Path, formats: tuple[str, ...] = ("html",)):
        from . import dbdocs_html, dbdocs_md

        self.data, self.folder, self.descriptions = data, folder, texts
        self.personal_shown = sum(dbdocs_html.personal_shown(data, t) for t in data["tables"])  # columns with personal values
        self.added, self.unknown = texts.added, texts.unknown
        names, written = file_names([t["name"] for t in data["tables"]]), {}
        for f in dict.fromkeys(("html", *formats)):  # show() needs the HTML pages in any case
            make, end = (dbdocs_html, ".html") if f == "html" else (dbdocs_md, ".md")
            files = {t: n + end for t, n in names.items()}
            pages = {INDEX[f]: make.index_page(data, texts, files)}
            pages.update({f"tables/{files[t['name']]}": make.table_page(data, t, texts, files) for t in data["tables"]})
            if f == "html":
                self._pages = pages
            if f in formats:
                written.update(pages)
        _check_replace([folder / name for name in written])
        self.files = [write_text(folder / name, text) for name, text in written.items()]
        self.index = folder / INDEX[formats[0]]
        self.removed = _remove_old(folder / "tables", {Path(name).name for name in written}, formats)

    def __repr__(self) -> str:
        s = self.data["summary"]
        links = sum(s["links"].get(k, 0) for k in ACCEPTED_STATUSES)
        return f"<Docs of {self.data['source']['name']}: {counted((s['tables'], 'table'), (s['columns'], 'column'), (links, 'link'))}, in {self.folder}>"

    def _summary(self) -> dict:
        d, s, texts = self.data, self.data["summary"], self.descriptions
        about = [t["name"] for t in d["tables"] if not (texts.table(t["name"]) or t.get("comment"))]
        links = s["links"]
        items = [("Written", str(self.index))]
        items += [("Note", note)] if (note := personal_notice(self.personal_shown)) else []
        items += [("To do", f"{n_of(len(about), 'table')} without a description: write them in {texts.path}")] if about else []
        items += [("Gone", f"{x} is described, but no longer in the database") for x in self.unknown]
        items += [("To do", texts.problem)] if texts.problem else []
        return {"title": d["source"]["name"], "meta": "documentation", "items": items,
                "tiles": [("Tables", f"{s['tables']:,}", "", ""), ("Columns", f"{s['columns']:,}", "", ""),
                          ("Declared links", f"{links['declared'] + links.get('configured', 0):,}", "", ""),
                          ("Links found", f"{links['inferred']:,}", "in the data, not declared", "")],
                "hint": "<code>.show()</code> for the pages"}

    def _page(self) -> str:
        return book(self._pages)


def file_names(tables: list[str]) -> dict[str, str]:
    """A file name for each table, without its ending, that works on every system, also where Orders and orders are the same
    file."""
    out, used = {}, set()
    for t in sorted(tables):
        base = re.sub(r"[^\w.-]", "_", t).strip(".")[:100] or "table"
        if base.split(".")[0].lower() in _RESERVED:
            base = "_" + base
        name, i = base, 2
        while _same_file(name) in used:
            name, i = f"{base}~{i}", i + 1
        used.add(_same_file(name))
        out[t] = name
    return out


def _same_file(name: str) -> str:
    """Equal for two names that some systems keep as one file: only the case differs, or how an accent is stored."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def _may_replace(path: Path) -> bool:
    """True for a page of ours, or when there is none yet."""
    if not path.exists():
        return True
    with open(path, encoding="utf-8", errors="replace") as f:
        return bool(_OURS.search(f.read(1000)))


def _check_replace(paths: list[Path]) -> None:
    for p in paths:
        if not _may_replace(p):
            raise InputError(f"{p} was not written by relational-profiler; choose another folder")


def _remove_old(folder: Path, keep: set[str], formats: tuple[str, ...]) -> list[str]:
    """Delete the pages of tables that are gone; only pages this tool wrote, in the formats written now."""
    kept, ends = {_same_file(k) for k in keep}, [".html" if f == "html" else ".md" for f in formats]
    gone = [p for end in ends for p in sorted(folder.glob("*" + end)) if _same_file(p.name) not in kept and _may_replace(p)]
    for p in gone:
        p.unlink()
    return list(dict.fromkeys(p.stem for p in gone))
