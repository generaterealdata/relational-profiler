"""Open the data once, the same way for every command: read it, look at the columns, find personal data, the
keys and the links. profile adds the checks, explore the statistics, docs the pages."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field

import duckdb

from .columns import profile_columns
from .composite import composite_links, find_composite_keys
from .config import Config, find_config, load_config
from .health import check_links
from .keys import (DEFAULT_MIN_SCORE, NO_KEY_LEFT_WARNING, NO_KEY_WARNING, STATUSES, Link, find_links,
                   find_primary_keys)
from .loader import Database, InputError, ReadOptions, frame_label, load, load_frames, stop_if_full
from .pii import detect as detect_pii
from .pii import scrub_profiles
from .progress import Steps, make_bar
from .sqltext import dialect
from .util import n_of

QUICK_ROWS = 100_000  # rows read of each table with --quick: fewer save no time, more cost it (docs/large-files.md)


@dataclass
class ReadHow:
    """How the data is read: the options that every command shares."""
    schema: str | list[str] | None = None
    sample: int | None = None
    sample_method: str = "first"
    full: bool = False
    quick: bool = False
    max_rows: int | None = None
    timeout: float | None = None
    mentioned: set = field(default_factory=set)  # the words in the user's own conditions, in lower case


@dataclass
class Session:
    """The opened data. Valid until open_data() ends: the tables live in DuckDB."""
    db: Database
    cfg: Config | None
    steps: Steps
    path: str  # a database URL is without its password
    name: str | None
    include_values: bool
    mask_pii: bool = False
    sample: int | None = None
    pii: dict = field(default_factory=dict)  # (table, column) -> what personal data it looks like
    keys: dict = field(default_factory=dict)  # table -> its key candidates
    links: list[Link] = field(default_factory=list)
    composite: dict = field(default_factory=dict)  # table -> a key of more than one column
    chosen: dict = field(default_factory=dict)  # table -> its key column, or None


def is_frames(path) -> bool:
    return isinstance(path, dict) or bool(frame_label(path))


def config_for(path, config) -> Config | None:
    """The links file to use: the one named, or the one beside the data. False: none."""
    from .dbsource import is_url

    if config is False:
        return None
    if config is None or config is True:
        if is_frames(path) or is_url(str(path)):  # there is no folder to look in
            return None
        found = find_config(path)
        return load_config(found) if found else None
    return load_config(config)


def _read(path, how: ReadHow, cfg: Config | None, steps: Steps) -> Database:
    from .dbsource import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT, DbOptions, is_url, load_database
    from .filesource import FileSource

    frames = path if isinstance(path, dict) else {"data": path} if is_frames(path) else None
    url = frames is None and is_url(str(path))
    if not url and (how.schema or how.full or how.max_rows is not None or how.timeout is not None):
        raise InputError("--schema, --full, --max-rows and --timeout are for databases (a URL), not files. Files are "
                         "read in full unless --sample is given")
    if how.quick and how.full:
        raise InputError("--quick and --full contradict each other: leave one of them out")
    if frames is not None:
        if how.sample is not None:
            raise InputError("sample is for files and databases: DataFrames are in memory already (pass df.head(n))")
        return load_frames(frames, how.mentioned)
    sample, method = how.sample, how.sample_method
    if how.quick:
        sample, method = sample or QUICK_ROWS, "random"
    ignore = cfg.table_ignored if cfg else None
    if url:
        schemas = [how.schema] if isinstance(how.schema, str) else list(how.schema or [])
        schemas = [x.strip() for part in schemas for x in part.split(",") if x.strip()]
        if how.timeout is not None and how.timeout <= 0:
            raise InputError("--timeout must be more than 0 seconds")
        return load_database(str(path), DbOptions(
            schemas=schemas or None, sample=sample, full=how.full,
            max_rows=DEFAULT_MAX_ROWS if how.max_rows is None else how.max_rows,
            timeout=DEFAULT_TIMEOUT if how.timeout is None else how.timeout, progress=steps, ignore=ignore,
            sample_method=method, mentioned=how.mentioned))
    db = load(path, ReadOptions(sample=sample, method=method, progress=steps, ignore=ignore, mentioned=how.mentioned))
    if any(t.sampled for t in db.tables):
        db.remote = FileSource(db)
    return db


@contextmanager
def open_data(path, how: ReadHow, cfg: Config | None, step_names, *, progress=None, name: str | None = None,
              min_score: float = DEFAULT_MIN_SCORE, include_values: bool = True, mask_pii: bool = False):
    """Read the data and find its keys and links; yields a Session. progress: True (a bar when somebody is watching),
    a Bar, a function called with a line of text per large table, or None."""
    steps = Steps(make_bar() if progress is True else progress or None, step_names)
    db = None
    try:
        steps.start("read")
        db = _read(path, how, cfg, steps)
        db.steps = steps
        s = Session(db, cfg, steps, db.path, name or ("DataFrames" if is_frames(path) else None), include_values, mask_pii,
                    sample=(how.sample or QUICK_ROWS) if how.quick and not is_frames(path) else how.sample)
        with dialect(db.dump_engine or db.kind, db.server_names):
            _find_structure(s, min_score)
            yield s
    except (duckdb.Error, MemoryError, OSError) as exc:
        stop_if_full(exc, "checking the data")
        raise
    finally:
        steps.finish()
        if db is not None:
            db.close()


def _find_structure(s: Session, min_score: float) -> None:
    db, cfg = s.db, s.cfg
    if cfg:
        _ignore_tables(db, cfg)
    s.steps.start("columns")
    profile_columns(db, include_values=s.include_values)
    s.pii = detect_pii(db)
    db.personal = set(s.pii)
    db.hidden = {k for k, f in s.pii.items() if f["kind"] == "secret" or s.mask_pii or not s.include_values}
    scrub_profiles(db)  # before anything shows a value
    for (tname, cname), flag in s.pii.items():
        db.table(tname).column(cname).personal_data = flag
    s.steps.start("links")
    s.keys = find_primary_keys(db)
    remote = db.remote is not None
    s.links = find_links(db, s.keys, min_score=min_score, accept=cfg.accept if cfg else (),
                         reject=cfg.reject if cfg else (), ignore_column=cfg.column_ignored if cfg else None,
                         confirm=_server_confirm(db) if remote else None)
    s.composite = find_composite_keys(db, s.keys, s.links)
    s.links += composite_links(db, s.composite, min_score, confirm=_server_confirm_tuples(db) if remote else None)
    order = {x: i for i, x in enumerate(STATUSES)}
    s.links.sort(key=lambda l: (order[l.status], l.child_table, l.child_column, l.parent_table, l.parent_column))
    for t in db.tables:  # a table with a key of more than one column has a key after all
        if t.name in s.composite:
            t.warnings = [w for w in t.warnings if w not in (NO_KEY_WARNING, NO_KEY_LEFT_WARNING)]
    s.chosen = {t: next((k.column for k in ks if k.chosen), None) for t, ks in s.keys.items()}
    _explain_link_tables(db, s.links, s.chosen)
    s.steps.start("orphans")
    check_links(db, s.links, include_values=s.include_values, child_keys=s.chosen)


LINK_TABLE_PREFIX = "Looks like a link table"


def _explain_link_tables(db: Database, links: list[Link], chosen: dict) -> None:
    """A table with no single-column key whose columns link to two or more tables is a link table (film_actor):
    its key is the pair. Say that instead of the bare "no key" warning (found on Sakila)."""
    for t in db.tables:
        if chosen.get(t.name) is not None or NO_KEY_WARNING not in t.warnings:
            continue
        refs = [l for l in links if l.accepted and l.child_table == t.name and l.parent_table != t.name]
        if len({l.parent_table for l in refs}) >= 2:
            cols = ", ".join(l.child_column for l in refs)
            parents = " and ".join(sorted({l.parent_table for l in refs}))
            t.warnings[t.warnings.index(NO_KEY_WARNING)] = (
                f"{LINK_TABLE_PREFIX} between {parents}, but ({cols}) repeats in some rows.")


def _server_confirm_tuples(db: Database):
    """For composite link discovery: count a child's combinations in a sampled parent's key, on the server."""
    from .composite import SEP, not_null, tuple_text
    from .dbsource import LookupFailed

    def confirm(child_table, child_cols, parent_table, parent_cols):
        pt = db.table(parent_table)
        if not db.remote.has_index_on(parent_table, parent_cols):
            return None, (f"{parent_table} was read as a sample and has no index on ({', '.join(parent_cols)}), so "
                          f"the match is from the sample only")
        ct = db.table(child_table)
        tuples = [r[0].split(SEP) for r in db.con.execute(
            f"SELECT DISTINCT {tuple_text('t', child_cols)} FROM {ct.sql} t WHERE {not_null('t', child_cols)}"
        ).fetchall()]
        try:
            found = len(db.remote.lookup_tuples(parent_table, parent_cols, tuples))
        except LookupFailed as exc:
            return None, f"checking {db.remote.where} failed ({exc}); the match is from the sample only"
        return found, (f"checked {db.remote.where}: {found:,} of {n_of(len(tuples), 'combination')} are in {parent_table} "
                       f"({parent_table} was read as a sample of {n_of(pt.sampled['rows_read'], 'row')})")

    return confirm


def _server_confirm(db: Database):
    """For link discovery: count a child's values in a sampled parent's key, on the server (through an index)."""
    from .dbsource import LookupFailed
    from .health import child_values

    cache: dict = {}

    def confirm(child_table, child_col, parent_table, parent_col):
        key = (child_table, child_col, parent_table, parent_col)
        if key in cache:
            return cache[key]
        pt = db.table(parent_table)
        if not db.remote.has_index(parent_table, parent_col):
            # Asking would scan the whole table on the server: say so instead, and how to get an answer.
            db.warnings.append(
                f"{child_table}.{child_col} -> {parent_table}.{parent_col}: could not be checked on the server. "
                f"{parent_table} was read as a sample and {parent_table}.{parent_col} has no index, so looking the "
                f"values up would scan the whole table; the link is judged on the sample only. Use --full, or add an "
                f"index on {parent_table}.{parent_col}.")
            cache[key] = (None, f"{parent_table} was read as a sample and {parent_table}.{parent_col} has no index, "
                                f"so the match is from the sample only")
            return cache[key]
        values = child_values(db, child_table, child_col, pt.column(parent_col))
        try:
            found = len(db.remote.lookup(parent_table, parent_col, values))
        except LookupFailed as exc:
            cache[key] = (None, f"checking {db.remote.where} failed ({exc}); the match is from the sample only")
            return cache[key]
        cache[key] = (found, f"checked {db.remote.where}: {found:,} of {n_of(len(values), 'different value')} are in "
                             f"{parent_table}.{parent_col} ({parent_table} was read as a sample of "
                             f"{n_of(pt.sampled['rows_read'], 'row')})")
        return cache[key]

    return confirm


def _ignore_tables(db: Database, cfg) -> None:
    """Tables named in ignore.tables are left out, with a note; so are declared keys that touch them."""
    keep = []
    for t in db.tables:
        if cfg.table_ignored(t.name):
            db.skipped.append({"file": t.source if t.format != "sqlite" else t.name,
                               "reason": "ignored in relational-profiler.yml"})
        else:
            keep.append(t)
    gone = {t.name for t in db.tables} - {t.name for t in keep}
    db.tables = keep
    db.declared_fks = [fk for fk in db.declared_fks if fk.child_table not in gone and fk.parent_table not in gone]
