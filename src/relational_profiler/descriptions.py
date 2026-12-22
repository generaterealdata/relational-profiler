"""The descriptions file: what people write about tables and columns, for the documentation.

    about: "What the whole database is for"
    tables:
      orders:
        description: "One row per order"
        columns:
          order_id: ""
          status: "paid, shipped, refunded or cancelled"

It belongs to its reader. New tables and columns are added to it with empty descriptions; nothing that is there is ever
changed or removed, comments and layout included. That is why new entries are put in as text and the result is read
again: when it does not hold exactly the old content plus the new entries, the file is left as it was.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

from .loader import InputError

FILE_NAME = "descriptions.yml"
HEADER = """\
# Descriptions for the documentation written by "relational-profiler docs".
# Write between the quotes. This file is yours: later runs only add new tables and columns, and never change your text.
# A description left empty shows the comment stored in the database, when there is one.

"""


class Descriptions:
    """What the file says, and what has to be added to it. path may not exist yet."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.exists = self.path.is_file()
        self.text, self.crlf = "", False
        self.data: dict = {}
        self.added: list[str] = []  # tables and table.columns put into the file by save()
        self.unknown: list[str] = []  # in the file, but not in what was read
        self.problem: str | None = None  # why new entries could not be added
        if self.exists:
            self._read()

    def _read(self) -> None:
        try:
            raw = self.path.read_bytes().decode("utf-8-sig")
            self.crlf = "\r\n" in raw
            self.text = raw.replace("\r\n", "\n")
            data = yaml.safe_load(self.text)
        except UnicodeDecodeError:
            raise InputError(f"{self.path} is not a UTF-8 text file") from None
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            where = f", line {mark.line + 1}" if mark else ""
            raise InputError(f"{self.path}{where} is not valid YAML; it was not changed") from None
        if data is None:
            data = {}
        tables = data.get("tables") if isinstance(data, dict) else None
        if not isinstance(data, dict) or (tables is not None and not isinstance(tables, dict)):
            raise InputError(f"{self.path}: expected 'tables:' with one entry per table; it was not changed")
        self.data = data

    # ---------------------------------------------------------------- reading

    @property
    def about(self) -> str:
        return _text(self.data.get("about"))

    def table(self, name: str) -> str:
        entry = _entry(self.data.get("tables"), name)
        return _text(entry.get("description")) if isinstance(entry, dict) else _text(entry)

    def column(self, table: str, name: str) -> str:
        entry = _entry(self.data.get("tables"), table)
        return _text(_entry(entry.get("columns"), name)) if isinstance(entry, dict) else ""

    # ---------------------------------------------------------------- adding

    def save(self, tables: dict[str, list[str]]) -> None:
        """Add what is missing. tables: every table that was read, with its columns."""
        have = self.data.get("tables") or {}
        self.unknown = _unknown(have, tables)
        new = {t: cols for t, cols in tables.items() if _key(have, t) is None}
        more: dict[str, list[str]] = {}  # a table written as `orders: "text"` stays as short as its writer made it
        for t, cols in tables.items():
            entry = _entry(have, t)
            if t not in new and isinstance(entry, dict):
                missing = [c for c in cols if _key(entry.get("columns"), c) is None]
                if missing:
                    more[_key(have, t)] = missing
        if self.exists and not new and not more:
            return
        text = self._with(new, more)
        if text is None:
            self.problem = (f"{self.path.name} was left as it is: new entries could not be added without touching what is there. "
                            f"Not in it: {_some([*new, *(f'{t}.{c}' for t, cols in more.items() for c in cols)])}")
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_name(self.path.name + ".part")
        part.write_bytes((text.replace("\n", "\r\n") if self.crlf else text).encode("utf-8"))
        os.replace(part, self.path)
        self.added = [*new, *(f"{t}.{c}" for t, cols in more.items() for c in cols)]

    def _with(self, new: dict[str, list[str]], more: dict[str, list[str]]) -> str | None:
        """The text of the file with the new entries, or None when they do not fit in."""
        if not self.data:
            head = self.text.rstrip("\n") + "\n\n" if self.text.strip() else HEADER
            result = head + 'about: ""\ntables:\n' + _tables(new, "  ")
            return result if yaml.safe_load(self.text) is None else None
        lines = self.text.rstrip("\n").split("\n")
        root = yaml.compose(self.text)
        inserts: list[tuple[int, str]] = []  # (after this many lines, text)
        tables = _child(root, "tables")
        if tables is None:
            inserts.append((len(lines), "tables:\n" + _tables(new, "  ")))
        elif not _is_block(tables):
            return None
        else:
            if new:
                inserts.append((_last_line(tables, lines), _tables(new, " " * tables.start_mark.column)))
            for key, columns in more.items():
                entry = _child(tables, key)
                if not _is_block(entry):
                    return None
                indent = " " * entry.start_mark.column
                there = _child(entry, "columns")
                if there is None:
                    inserts.append((_last_line(entry, lines), f"{indent}columns:\n" + _columns(columns, indent + "  ")))
                elif _is_block(there):
                    inserts.append((_last_line(there, lines), _columns(columns, " " * there.start_mark.column)))
                else:
                    return None
        # from the bottom up, so the line numbers stay right; new tables first, so they end up below a new column
        for at, text in sorted(inserts, key=lambda x: -x[0]):
            lines[at:at] = text.rstrip("\n").split("\n")
        result = "\n".join(lines) + "\n"
        return result if self._holds(result, new, more) else None

    def _holds(self, text: str, new: dict[str, list[str]], more: dict[str, list[str]]) -> bool:
        """True when text says everything the file said, and the new entries, and nothing else."""
        want = {**self.data, "tables": dict(self.data.get("tables") or {})}
        for t, columns in new.items():
            want["tables"][t] = {"description": "", "columns": dict.fromkeys(columns, "")}
        for t, columns in more.items():
            entry = want["tables"][t]
            want["tables"][t] = {**entry, "columns": {**(entry.get("columns") or {}), **dict.fromkeys(columns, "")}}
        try:
            return yaml.safe_load(text) == want
        except yaml.YAMLError:
            return False


# ------------------------------------------------------------------ names

def _key(entries, name: str):
    """The key of `entries` that stands for this name: the same one, or else the same but for upper and lower case."""
    if not isinstance(entries, dict):
        return None
    if name in entries:
        return name
    return next((k for k in entries if str(k).casefold() == name.casefold()), None)


def _entry(entries, name: str):
    key = _key(entries, name)
    return entries[key] if key is not None else {}


def _text(value) -> str:
    return "" if value is None or isinstance(value, (dict, list)) else str(value).strip()


def _unknown(have: dict, tables: dict[str, list[str]]) -> list[str]:
    known = {t.casefold(): {c.casefold() for c in cols} for t, cols in tables.items()}
    out = []
    for t, entry in have.items():
        columns = known.get(str(t).casefold())
        if columns is None:
            out.append(str(t))
        elif isinstance(entry, dict) and isinstance(entry.get("columns"), dict):
            out += [f"{t}.{c}" for c in entry["columns"] if str(c).casefold() not in columns]
    return out


def _some(names: list[str], most: int = 8) -> str:
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


# ------------------------------------------------------------------ the text of the file

def _name(name: str) -> str:
    """A name as a YAML key, quoted when it would otherwise mean something else (yes, 12, a: b)."""
    return yaml.safe_dump(name, allow_unicode=True, width=10 ** 9).split("\n")[0]


def _columns(columns: list[str], indent: str) -> str:
    return "".join(f'{indent}{_name(c)}: ""\n' for c in columns)


def _tables(tables: dict[str, list[str]], indent: str) -> str:
    return "".join(f'{indent}{_name(t)}:\n{indent}  description: ""\n{indent}  columns:\n' + _columns(cols, indent + "    ")
                   for t, cols in tables.items())


def _is_block(node) -> bool:
    return isinstance(node, yaml.MappingNode) and not node.flow_style and bool(node.value)


def _child(node, key):
    for k, v in node.value if isinstance(node, yaml.MappingNode) else []:
        if yaml.safe_load(yaml.serialize(k)) == key:
            return v
    return None


def _last_line(node, lines: list[str]) -> int:
    """How many lines there are up to and including the last one of this entry."""
    while isinstance(node, (yaml.MappingNode, yaml.SequenceNode)) and not node.flow_style and node.value:
        node = node.value[-1][1] if isinstance(node, yaml.MappingNode) else node.value[-1]
    end = node.end_mark.line + (1 if node.end_mark.column else 0)
    end = max(min(end, len(lines)), 1)
    while end > node.start_mark.line + 1 and not lines[end - 1].strip():  # blank lines after a longer text
        end -= 1
    return end
