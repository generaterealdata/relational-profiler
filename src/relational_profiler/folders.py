"""Which tables a sub-folder or a zip file holds.

The parts of a large export lie in a folder of their own, so files with the same columns are one table, named after the folder, and
partition folders such as year=2025 become columns. When the files have different columns (raw/customers.csv and raw/orders.csv), each of
them is a table, as in the folder that was given. A few files that are unlike all the others (a summary beside the 365 files of a year)
are tables of their own, and change nothing for the rest.
"""

from __future__ import annotations

import gzip
import os
import re
import unicodedata
import zipfile
import zlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import duckdb

from .loader import SKIP_FOLDERS, Database, InputError, ql, stop_if_full, strip_ext
from .names import GENERIC_FOLDER_NAMES, in_common, normalize, plain
from .util import n_of

MOST = 0.8  # so many files with the same columns, and at least three, are the parts of a table, whatever else lies beside them
# columns that any table can have: files with nothing else (id, name) are one table only when they are named alike, too
IN_ANY_TABLE = {"id", "key", "code", "name", "title", "label", "description", "desc", "value", "text", "type", "status", "active", "enabled", "sort", "order",
                "position", "rank", "created", "updated", "modified", "last", "update", "at", "on", "date", "by"}
# folders and files that are not called after what is in them
SAYS_NOTHING = GENERIC_FOLDER_NAMES | {"processed", "clean", "cleaned", "interim", "external", "landing", "staging", "stage", "bronze", "silver", "gold",
                                       "source", "sources", "src", "import", "imports", "download", "downloads", "latest", "current", "archive",
                                       "part", "parts", "chunk", "file", "page", "batch", "split", "table"}


@dataclass
class Found:
    """A table in a sub-folder: one file, or many files of a folder."""
    name: str
    place: tuple[str, ...]  # the folders that it is in, and its name: for two tables of one name
    files: list[Path]
    fmt: str
    source: str  # as the report shows it
    folder: Path | None = None  # the files in this folder are one table


def passed_over(folder: Path) -> bool:
    """Hidden folders, those of tools, and what this tool has written itself."""
    from .rowsout import written_here

    return folder.name.startswith((".", "_")) or folder.name in SKIP_FOLDERS or written_here(folder)


def tables_in(db: Database, folder: Path, before: str = "") -> list[Found]:
    """The tables in a sub-folder of the input, at any depth. before: what the report writes in front of its name."""
    here, (files, other) = unicodedata.normalize("NFC", folder.name), _files(folder)
    shown = f"{before}{here}/"
    if other:
        db.skipped.append({"file": shown, "reason": f"{n_of(other, 'file')} in it {'is' if other == 1 else 'are'} not CSV or Parquet, and in a sub-folder "
                                                         f"only those are read"})
    elif not files:
        db.skipped.append({"file": shown, "reason": "a folder with no CSV or Parquet files"})
    kinds = Counter(map(_format, files))
    fmt = max(("csv", "parquet"), key=kinds.__getitem__)
    first = {_without_ending(p) for p in files if _format(p) == fmt}
    keep, twice = [], 0
    for p in files:
        if p.stat().st_size == 0:
            db.skipped.append({"file": shown + p.relative_to(folder).as_posix(), "reason": "an empty file"})
        elif _format(p) != fmt and _without_ending(p) in first:
            twice += 1
        else:
            keep.append(p)
    if twice:
        db.skipped.append({"file": shown, "reason": f"{n_of(twice, 'file')} left out: the same names are there as {fmt} files"})
    found = _tables(db.con, folder, (here,), keep, {})
    for t in found:
        t.source = before + t.source
    return found


def tables_in_zip(db: Database, path: Path, tmp: Path) -> list[Found]:
    """The tables in a zip file, by the same rules as in a folder. Its files are unpacked below tmp."""
    to, found, taken = tmp / f"{path.name}.files", [], set()
    try:
        with zipfile.ZipFile(path) as z:
            for m in sorted({m.filename: m for m in z.infolist()}.values(), key=lambda m: m.filename.lower()):  # of two with one name the later one counts
                shown, name = f"{path.name}/{m.filename}", m.filename.rsplit("/", 1)[-1]
                if m.is_dir() or name.startswith(".") or m.filename.startswith("__MACOSX/"):
                    continue
                if not (kind := strip_ext(name)):
                    db.skipped.append({"file": shown, "reason": "not a CSV or Parquet file"})
                    continue
                if m.filename.lower() in taken:  # Orders.csv and orders.csv, which are one file on many disks
                    m.filename = f"{m.filename[:-len(name)]}{len(taken)}_{name}"
                taken.add(m.filename.lower())
                try:
                    out = Path(z.extract(m, to))  # takes care of names such as ../x.csv
                except OSError as exc:
                    stop_if_full(exc, f"reading {shown}")
                    db.unread(shown, f"could not be unpacked: {exc.strerror or exc}")
                    continue
                if out.parent == to:
                    found.append(Found(kind[0], (kind[0],), [out], kind[1], shown))
    except zipfile.BadZipFile:
        raise InputError(f"{path.name}: not a readable zip file") from None
    except (RuntimeError, zlib.error, EOFError) as exc:
        raise InputError(f"{path.name}: cannot be unpacked ({'it has a password' if 'password' in str(exc) else exc})") from None
    for folder in sorted(p for p in to.iterdir() if p.is_dir() and not passed_over(p)) if to.is_dir() else ():
        found += tables_in(db, folder, f"{path.name}/")
    return found


def _files(folder: Path) -> tuple[list[Path], int]:
    """The CSV and Parquet files under it, and how many files of the other formats there are."""
    from .formats import extension_kind

    found, other = [], 0
    for here, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if not passed_over(Path(here, d))]
        for name in names:
            if not name.startswith("."):
                if strip_ext(name):
                    found.append(Path(here, name))
                elif extension_kind(name):
                    other += 1
    return sorted(found), other


def _format(p: Path) -> str:
    return strip_ext(p.name)[1]


def _without_ending(p: Path) -> tuple[Path, str]:
    return p.parent, strip_ext(p.name)[0].lower()


def _tables(con, folder: Path, place: tuple[str, ...], files: list[Path], known: dict) -> list[Found]:
    below: dict[str, list[Path]] = {}  # the files by the sub-folder that they are in; "": in the folder itself
    for p in files:
        inside = p.relative_to(folder).parts
        below.setdefault(inside[0] if len(inside) > 1 else "", []).append(p)
    parts = [p for sub, ps in below.items() if "=" in sub for p in ps]  # year=2025: one table, also when a column was added later
    if parts:
        fmt = Counter(map(_format, parts)).most_common(1)[0][0]
        out = [_one_table(folder, place, [p for p in parts if _format(p) == fmt])] + [_one_file(folder, place, p) for p in parts if _format(p) != fmt]
        below = {sub: ps for sub, ps in below.items() if "=" not in sub}
    elif not files:
        return []
    else:
        alike = _alike(con, files, known)
        others = [p for p in files if p not in set(alike)]
        where = [sub for sub, ps in below.items() if set(alike) & set(ps)]
        if not others or len(alike) >= max(3, MOST * len(files)) and (len(where) > 1 or where == [""]):
            return [_one_table(folder, place, alike, bool(others))] + [_one_file(folder, place, p) for p in others]
        out = []
    out += [_one_file(folder, place, p) for p in below.pop("", [])]
    for sub, ps in below.items():
        out += _tables(con, folder / sub, (*place, unicodedata.normalize("NFC", sub)), ps, known)
    return out


def _alike(con, files: list[Path], known: dict) -> list[Path]:
    """The largest group of files that are parts of one table, as far as their columns and names tell."""
    columns = {p: _columns(con, p, known) for p in files}
    (fmt, main), _ = Counter((_format(p), columns[p]) for p in files).most_common(1)[0]
    name = Counter(_words(p) for p in files if columns[p] == main and _format(p) == fmt).most_common(1)[0][0]
    any_table = all(set(normalize(c).split("_")) <= IN_ANY_TABLE for c in main)

    def belongs(p: Path) -> bool:
        if columns[p] == main:
            return not any_table or _words(p) == name
        return _words(p) == name and 2 * len(columns[p] & main) >= max(len(columns[p]), len(main))  # a column was added in the meantime

    return [p for p in files if _format(p) == fmt and belongs(p)]


def _words(p: Path) -> tuple[str, ...]:
    return plain(strip_ext(p.name)[0])


def _columns(con, p: Path, known: dict) -> frozenset[str]:
    """The names of the columns in a file. CSV files that begin with the same line have the same ones, so of a thousand parts only one is
    looked at more closely."""
    fmt, first = _format(p), b""
    if fmt == "csv":
        try:
            with (gzip.open if p.name.lower().endswith(".gz") else open)(p, "rb") as f:
                first = f.readline(1 << 20)
        except (OSError, EOFError, zlib.error):
            pass
    key = first if first.strip() else p
    if key not in known:
        scan = f"read_csv({ql(str(p))}, all_varchar=true, header=true)" if fmt == "csv" else f"read_parquet({ql(str(p))})"
        try:
            names = [d[0] for d in con.execute(f"SELECT * FROM {scan} LIMIT 0").description]
        except duckdb.Error:  # another encoding, or broken further down
            names = [x.strip(' "\r\n') for x in re.split(r"[,;\t|]", first.decode("cp1252", "replace"))]
        known[key] = frozenset(n.lower() for n in names)
    return known[key]


def _one_file(folder: Path, place: tuple[str, ...], p: Path) -> Found:
    stem, fmt = strip_ext(p.name)
    inside = p.relative_to(folder).parts[:-1]
    return Found(stem, (*place, *inside, stem), [p], fmt, "/".join((*place, *inside, p.name)))


def _one_table(folder: Path, place: tuple[str, ...], files: list[Path], others: bool = False) -> Found:
    """Named after the folder, or after the files when the folder's name says nothing: raw/customers.csv, 2025/orders_01.csv."""
    fmt, name, parts = _format(files[0]), place[-1], []
    for p in files:
        parts += [k for part in p.relative_to(folder).parts[:-1] if "=" in part and (k := part.split("=", 1)[0]) not in parts]
    if not parts and (others or name.lower() in SAYS_NOTHING or not re.search(r"[^\W\d_]", name)):
        stems = [strip_ext(p.name)[0] for p in files]
        same = in_common(stems)
        if len(same) >= 3 and not set(same.lower().split("_")) <= SAYS_NOTHING:
            name = stems[0] if len(stems) == 1 else same
    source = f"{'/'.join(place)}/ ({len(files)} {fmt} file{'s' if len(files) != 1 else ''}" + (f", partitioned by {', '.join(parts)})" if parts else ")")
    return Found(name, place if name == place[-1] else (*place, name), files, fmt, source, folder)


__all__ = ["Found", "passed_over", "tables_in", "tables_in_zip"]
