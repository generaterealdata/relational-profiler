"""The rows behind each finding as CSV files, and a list of all findings (profile --rows-out FOLDER).

A file holds what the SQL of the finding gives, which is the SQL in the report. It is run where it belongs: a database and a
SQLite file are asked again (only read), for files the rows that were read stand in under the names of the report. Possible duplicates
are the exception: no SQL can say which rows belong together, so all of them are written from the rows that were read, group by group.
"""

from __future__ import annotations

import csv
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import duckdb

from .loader import RAW, InputError, qi, set_aside, short_error
from .pii import values_hidden
from .servers import cell, plain
from .session import Session
from .sqltext import free_name, sql_name, sql_table

MOST = 100_000  # rows in one file: enough to work with, and a spreadsheet can open it
LIST = "findings.csv"
HEAD = ["no", "severity", "kind", "table", "rows", "finding", "file", "rows_in_file", "note"]
# kind of finding -> (the part of the document it is about, the key that names it there)
PARTS = {"totals": ("totals", "check"), "dates": ("date_checks", "check"), "dates_meaning": ("date_checks", "check"), "check": ("checks", "check"),
         "check_warning": ("checks", "check"), "rule": ("rules", "rule"), "design": ("rules", "rule"), "duplicates": ("duplicates", "rule"),
         "values": ("value_checks", "rule"), "repeated_key": ("value_checks", "rule")}
COUNTS = ("mismatches", "violations", "exceptions", "duplicate_rows")
NO_SQL = "no SQL for this here: the report has examples"


def refuse_folder(folder, data) -> Path:
    """The files must not land among the data, where the next run would read them as tables, nor replace a list that is not ours."""
    out = Path(folder)
    if out.exists() and not out.is_dir():
        raise InputError(f"--rows-out: {out} is a file. Name a folder")
    if isinstance(data, (str, Path)) and Path(data).is_dir() and out.resolve() == Path(data).resolve():
        raise InputError("--rows-out: the folder of the data would be read with these files in it next time. Name another folder")
    if (out / LIST).exists() and _listed(out) is None:
        raise InputError(f"--rows-out: {out / LIST} is not a list of findings. Name another folder")
    return out


def written_here(folder: Path) -> bool:
    """A folder with the rows that an earlier run found. Among the data it is no table."""
    return (folder / LIST).is_file() and _listed(folder) is not None


def _listed(out: Path) -> list[Path] | None:
    """The files that an earlier run wrote there; None when the list is somebody else's."""
    try:
        with open(out / LIST, encoding="utf-8-sig", newline="") as f:
            rows = csv.reader(f)
            if next(rows, None) != HEAD:
                return None
            return [out / r[6] for r in rows if len(r) == len(HEAD) and re.fullmatch(r"[0-9]+_[^/\\:]+\.csv", r[6])]
    except (OSError, UnicodeDecodeError, csv.Error):
        return None


def write_rows(s: Session, data: dict, folder) -> dict:
    """One file per finding that comes with SQL, numbered like the list. Returns {"path", "files", "personal", "failed"}."""
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    for old in _listed(out) or []:  # of a finding that may be gone by now
        old.unlink(missing_ok=True)
    listed, files, personal, failed = [], [], set(), 0
    home = s.db.con.execute("SELECT current_database()").fetchone()[0]
    with _source(s) as (ask, why_not):
        for n, f in enumerate(data["findings"], 1):
            about = _about(data, f)
            sql = about.get("sql")
            file, wrote, note = "", "", ""
            alike = next((t for t in s.db.tables if t.name == f["table"] and t.same), None) if f["kind"] == "duplicates" else None
            run, own = ask, not s.db.server and s.db.kind != "sqlite"
            if exact := own and s.db.exactly.get(sql):
                run = _asker(s.db.con, [qi(home)], exact if isinstance(exact, str) else _rows_where(*exact))
            elif sql and own and not why_not and _needs_text(s, f, about):
                run = _asker(s.db.con, ["rp_text"])
            if sql and why_not and not alike and not exact:
                note = why_not
            elif sql or alike:
                target = out / f"{n:03d}_{_name(f)}.csv"
                try:
                    count, more, seen = _write(s, target, sql, run) if alike is None else _write(s, target, None, _groups(s.db.con, home, alike), [alike])
                    file, wrote, note = target.name, count, f"the first {MOST:,}" if more else ""
                    if count:
                        files.append(target)
                        personal |= seen
                    else:
                        target.unlink()
                        file, wrote, note = "", "", "no rows any more: the data has changed since it was checked"
                except _Failed as exc:
                    target.unlink(missing_ok=True)
                    note, failed = f"could not be listed: {exc}", failed + 1
            elif f.get("rows"):
                note = NO_SQL
            listed.append([n, f["severity"], f["kind"], f.get("table") or "", f.get("rows") or "", f["message"], file, wrote, note])
    with open(out / LIST, "w", encoding="utf-8-sig", newline="") as f:  # with a mark, so Excel reads the letters right
        csv.writer(f).writerows([HEAD, *listed])
    return {"path": str(folder), "files": files, "personal": sorted(personal), "failed": failed}


class _Failed(Exception):
    """The source could not answer; the message is safe to show."""


def _about(data: dict, f: dict) -> dict:
    """The part of the document that a finding is about, with its SQL."""
    if f["kind"] == "orphans":
        return next(x["health"]["orphans"] for x in data["links"] if x["id"] == f["link"])
    part, name = PARTS.get(f["kind"], (None, None))
    found = [x for x in data.get(part) or [] if x["id"] == f[name]]
    same = [x for x in found if f.get("rows") in [x.get(c) for c in COUNTS]]
    return (same or found or [{}])[0]


def _needs_text(s: Session, f: dict, about: dict) -> bool:
    """A column of a text file was read as numbers or dates, but for a few values (12 kg), and the SQL asks for these, or only whether there is
    something, or for rows that are the same in every column."""
    t, sql = s.db.find_table(f["table"]) if f.get("table") else None, about["sql"]
    if t and about.get("kind") == "copied_rows":
        return any(c.aside == "VARCHAR" for c in t.columns)
    for c in t.columns if t else ():
        name = rf"(?<![\w$]){re.escape(sql_name(c.name))}(?![\w$])"
        if c.aside == "VARCHAR" and 0 < len(re.findall(name, sql)) == len(re.findall(rf"{name} IS (?:NOT )?NULL|TRIM\({name}\) IN \(", sql)):
            return True
    return False


def _name(f: dict) -> str:
    """orphans_orders.customer_id_customers.customer_id: short enough for every file system."""
    what = f.get("link") or f.get("check") or f.get("rule") or f.get("table") or ""
    return re.sub(r"[^\w.]+", "_", f"{f['kind']} {what}")[:90].strip("._")


def _rows_where(t, condition: str, order: str) -> str:
    """The rows of a table that a check of the user counted, as the source has them."""
    return f"SELECT {', '.join(_as_written(c, text=True) for c in t.columns)} FROM {t.every} t WHERE {condition}{f' ORDER BY {order}' if order else ''}"


@contextmanager
def _source(s: Session):
    """(run, why not): run(sql) gives the names of the columns, then the rows one by one."""
    if s.db.server:
        yield _server(s.db.remote), None
    elif s.db.kind == "sqlite":
        con = sqlite3.connect(Path(s.db.path).resolve().as_uri() + "?mode=ro", uri=True)
        con.text_factory = lambda b: b.decode("utf-8", "rp-1252")  # loader.py: as it was read
        try:
            yield _asker(con), None
        finally:
            con.close()
    elif s.db.kind == "sqldump":
        yield None, "the SQL in the report is for the database that the dump comes from"
    else:
        with _named_tables(s) as places:
            yield _asker(s.db.con, places), None


def _asker(con, places=(None,), instead: str | None = None):
    """places: the databases to ask, one after the other, until one of them can answer. instead: another way to ask for the same."""
    def run(sql):
        for place in places:
            if place:
                con.execute(f"USE {place}")
            try:
                cur = con.execute(instead or sql)
                break
            except duckdb.Error:
                if place == places[-1]:
                    raise
        yield [d[0] for d in cur.description]
        while batch := cur.fetchmany(1000):
            yield from batch

    return run


def _server(remote):
    from .dbsource import LookupFailed

    def run(sql):
        try:
            yield from remote.query(sql.rstrip("; \n"), MOST + 1)
        except LookupFailed as exc:
            raise _Failed(str(exc)) from None

    return run


def _groups(con, home: str, t):
    """The rows of all groups that look like the same person or company, one group after the other, with its number in front."""
    def run(_):
        rows, numbers = ([x[i] for x in t.same] for i in (0, 1))
        cur = con.execute(f"SELECT g.n AS {qi(free_name('group_no', t))}, x.* EXCLUDE (__rp_row) FROM (SELECT *, row_number() OVER () AS place FROM "
                          f"(SELECT unnest(?) AS r, unnest(?) AS n)) g JOIN (SELECT row_number() OVER () AS __rp_row, {', '.join(map(_as_written, t.columns))} "
                          f"FROM {qi(home)}.main.{t.every}) x ON x.__rp_row = g.r ORDER BY g.place", [rows, numbers])
        yield [d[0] for d in cur.description]
        while batch := cur.fetchmany(1000):
            yield from batch

    return run


@contextmanager
def _named_tables(s: Session):
    """The tables that were read, under the names that the SQL uses, in a database of their own that holds nothing else. With conditions of the
    user that compare keys with numbers, one more: there these keys are numbers. And one in which columns of text files that hold a few values
    that are no numbers or dates (12 kg) are text again."""
    con = s.db.con
    home = con.execute("SELECT current_database()").fetchone()[0]
    places = ["rp_numbers"] * any(t.numbers for t in s.db.tables) + ["rp_rows"]
    every = places + ["rp_text"] * any(c.aside == "VARCHAR" for t in s.db.tables for c in t.columns)
    for place in every:
        con.execute(f"ATTACH ':memory:' AS {place}")
    try:
        for place in every:
            for t in s.db.tables:
                schema, name = s.db.server_names.get(t.name) or ("main", t.name)
                columns = ", ".join(_as_written(c, place == "rp_numbers" and c.name.lower() in t.numbers, place == "rp_text") for c in t.columns)
                con.execute(f"CREATE SCHEMA IF NOT EXISTS {place}.{qi(schema)}")
                con.execute(f"CREATE VIEW {place}.{qi(schema)}.{qi(name)} AS SELECT {columns} FROM {qi(home)}.main.{t.every}")
        yield places
    finally:
        con.execute(f"USE {qi(home)}")
        for place in every:
            con.execute(f"DETACH {place}")


def _as_written(c, number: bool = False, text: bool = False) -> str:
    """A column of Table.every as the source has it: a date that is text there is text again (in the usual way of the column, where it has several,
    or the one that has a time in it), and infinity is infinity. text: so is a column of a text file in which a value could not be read."""
    q, how = qi(c.name), c.text_date
    if number:
        return f"CAST({q} AS BIGINT) AS {q}"
    if c.raw:
        return f"{qi(c.name + RAW)} AS {q}"
    again = q
    if how is not None:
        formats = how.formats()
        iso = how.order in ("iso", "zoned") and (not formats or len(how.layouts) > 1)
        usual = next((f for f in formats or () if "%H" in f), formats and formats[0])
        again = how.text_again(q) or (f"strftime({q}, '{usual}')" if formats and not iso else f"CAST({q} AS VARCHAR)")
    if c.aside and (how or text or c.aside != "VARCHAR"):
        again = f"coalesce({set_aside(c)}, {again if how else f'TRY_CAST({q} AS {c.aside})'})"
    elif c.endless:  # in a text file
        again = f"CASE WHEN lower(trim({set_aside(c)})) IN ('infinity', '-infinity') THEN CAST(trim({set_aside(c)}) AS {c.db_type}) ELSE {q} END"
    return q if again == q else f"{again} AS {q}"


def _write(s: Session, target: Path, sql: str | None, run, tables: list | None = None) -> tuple[int, bool, set[str]]:
    """Returns how many rows were written, whether there are more, and the columns with personal data among them. tables: those that the
    rows are from, when the SQL does not say it."""
    tables = tables or [t for t in s.db.tables if re.search(rf"(?<![\w$]){re.escape(sql_table(t.name))}(?![\w$])", sql)] or s.db.tables
    hidden, flagged = {}, {}
    for t in tables:
        for c in t.columns:
            if values_hidden(c, t.name, s.db):
                hidden[c.name.lower()] = f"{t.name}.{c.name}"
            elif c.personal_data:
                flagged[c.name.lower()] = f"{t.name}.{c.name}"
    known = {c.name.lower() for t in tables for c in t.columns} | {"group_no"}

    def about(name, columns: dict) -> str | None:
        """The column of these that a column of the answer holds, also as customers_email or usual_email."""
        x = str(name).lower()
        return columns.get(x) or (None if x in known else next((c for k, c in columns.items() if x.endswith("_" + k)), None))

    rows = run(sql)
    try:
        names = next(rows, [])
        hide = [about(x, hidden) is not None for x in names]
        n, more = 0, False
        with open(target, "w", encoding="utf-8-sig", newline="") as f:
            f.write(",".join(map(_cell, names)) + "\r\n")
            for row in rows:
                if n == MOST:
                    more = True
                    break
                f.write(",".join("(hidden)" if h and v is not None else _cell(v) for v, h in zip(row, hide)) + "\r\n")
                n += 1
    except (duckdb.Error, sqlite3.Error) as exc:
        raise _Failed(short_error(exc)) from None
    finally:
        rows.close()
    return n, more, {c for x, h in zip(names, hide) if not h and (c := about(x, flagged))}


def _cell(v) -> str:
    """A value for a CSV file: no value is nothing between the commas, an empty text is \"\"."""
    text = plain(v)
    return text if v is None or text and not re.search(r'[",\r\n]|^\s|\s$', text) else cell(text)
