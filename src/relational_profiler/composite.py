"""Keys and links of more than one column.

- Declared composite primary keys are checked: unique and never empty, as a combination.
- A table with no single-column key gets the smallest combination of key-like columns (2, then 3) that is unique
  and never empty in the data: film_actor (actor_id, film_id).
- Declared composite foreign keys are checked for orphans, tuple by tuple. A tuple with an empty part is not
  checked (as databases do: MATCH SIMPLE).
- Composite links are found in the data only by name: a table that holds every column of another table's
  composite key, under the same names, is a candidate; it becomes a link when enough of its tuples are found.
- When the parent was read as a sample, the tuples are looked up on the server through an index that covers the
  key's columns, as for single columns (health.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations

from .keys import KeyCandidate, Link
from .loader import Database, Table, comparable, qi
from .names import id_like_name, normalize
from .util import json_value, n_of, rnd

MAX_KEY_COLUMNS = 3  # combinations tried for an inferred key
MAX_CANDIDATE_COLUMNS = 8  # key-like columns of one table that are combined
ORPHAN_SAMPLES = 5
ORPHAN_ROW_SAMPLES = 10
SEP = "\u241f"  # joins the parts of a tuple into one text value (a character no key holds)


@dataclass
class CompositeKey:
    table: str
    columns: list[str]
    origin: str  # declared or inferred
    unique: bool
    rows_with_empty: int = 0
    repeated: int = 0
    reasons: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"columns": list(self.columns), "origin": self.origin, "unique": self.unique,
                "rows_with_empty": self.rows_with_empty, "repeated": self.repeated, "reasons": list(self.reasons)}


def display(columns: list[str]) -> str:
    return "(" + ", ".join(columns) + ")"


def tuple_text(alias: str, columns: list[str], keys: list | None = None) -> str:
    """The parts of a tuple as one text value, for DISTINCT, IN and joins in DuckDB. keys: the parent's key columns,
    to compare the way the database does."""
    parts = [f"CAST({alias}.{qi(c)} AS VARCHAR)" for c in columns]
    if keys:
        parts = [comparable(p, k) for p, k in zip(parts, keys)]
    return "concat_ws('" + SEP + "', " + ", ".join(parts) + ")"


def not_null(alias: str, columns: list[str]) -> str:
    return " AND ".join(f"{alias}.{qi(c)} IS NOT NULL" for c in columns)


def _check_unique(db: Database, t: Table, columns: list[str]) -> tuple[int, int, int]:
    """(rows with an empty part, repeated combinations, rows) for a combination of columns."""
    any_null = " OR ".join(f"t.{qi(c)} IS NULL" for c in columns)
    rows, empty = db.con.execute(
        f"SELECT count(*), count(*) FILTER (WHERE {any_null}) FROM {t.sql} t").fetchone()
    distinct = db.con.execute(
        f"SELECT count(*) FROM (SELECT DISTINCT {', '.join('t.' + qi(c) for c in columns)} FROM {t.sql} t "
        f"WHERE {not_null('t', columns)})").fetchone()[0]
    return empty, (rows - empty) - distinct, rows


# ------------------------------------------------------------------ keys

def find_composite_keys(db: Database, keys: dict[str, list[KeyCandidate]], links: list[Link]) -> dict[str, CompositeKey]:
    """Declared composite keys (checked), and inferred ones for tables with no single-column key."""
    out: dict[str, CompositeKey] = {}
    link_children = {(l.child_table, l.child_column) for l in links if l.accepted}
    for t in db.tables:
        if len(t.declared_pk) > 1:
            cols = list(t.declared_pk)
            empty, repeated, _ = _check_unique(db, t, cols)
            ok = empty == 0 and repeated == 0
            ck = CompositeKey(t.name, cols, "declared", ok, empty, repeated, ["declared primary key"])
            if t.row_count == 0:
                ck.reasons.append("the table is empty")
            elif ok:
                ck.reasons.append("unique and never empty in the data")
            else:
                t.warnings.append(f"Declared primary key {display(cols)} is not unique and never empty in the data "
                                  f"({n_of(empty, 'row')} with an empty part, {n_of(repeated, 'repeated combination')}).")
            out[t.name] = ck
            continue
        own = next((k for k in keys.get(t.name, []) if k.chosen), None)
        # a time that is different in every row, in a table that is not about days, is a key only when nothing better is
        by_chance = own is not None and not own.declared and not own.day_table and t.column(own.column).kind in ("date", "timestamp")
        if t.row_count == 0 or (own and not by_chance) or t.declared_pk:
            continue
        found = _infer_key(db, t, link_children)
        if found and by_chance:
            own.chosen = False
            found.reasons.remove("no single column is")
        if found:
            out[t.name] = found
    return out


def _infer_key(db: Database, t: Table, link_children: set) -> CompositeKey | None:
    cands = []
    for c in t.columns:
        p = c.profile or {}
        if p.get("nulls") or c.kind not in ("integer", "text", "date") or (p.get("distinct") or 0) < 2:
            continue
        is_link = (t.name, c.name) in link_children
        if not (is_link or c.id_like or id_like_name(c.name)):
            continue
        cands.append((0 if is_link else 1, c.position, c.name))
    cands.sort()
    names = [n for _, _, n in cands[:MAX_CANDIDATE_COLUMNS]]
    for size in range(2, MAX_KEY_COLUMNS + 1):
        for combo in combinations(names, size):
            cols = sorted(combo, key=lambda n: t.column(n).position)
            empty, repeated, _ = _check_unique(db, t, cols)
            if empty == 0 and repeated == 0:
                links = [c for c in cols if (t.name, c) in link_children]
                reasons = ["unique and never empty in the data", "no single column is"]
                if len(links) == len(cols):
                    reasons.append("every column of it links to another table: a link table")
                return CompositeKey(t.name, cols, "inferred", True, 0, 0, reasons)
    return None


# ------------------------------------------------------------------ links

def composite_links(db: Database, ckeys: dict[str, CompositeKey], min_score: float, confirm=None) -> list[Link]:
    """Declared composite foreign keys, and composite links found by name."""
    out: list[Link] = []
    declared_pairs = set()
    for fk in db.declared_fks:
        if len(fk.child_columns) < 2:
            continue
        ct, pt = db.find_table(fk.child_table), db.find_table(fk.parent_table)
        if ct is None or pt is None:
            db.warnings.append(f"Declared foreign key {fk.child_table}{display(fk.child_columns)} -> "
                               f"{fk.parent_table}: a table was not read; not checked.")
            continue
        pcols = list(fk.parent_columns)
        if any(c is None for c in pcols):
            pcols = list(pt.declared_pk)
        if len(pcols) != len(fk.child_columns) or not _has_columns(ct, fk.child_columns) or not _has_columns(pt, pcols):
            db.warnings.append(f"Declared foreign key {fk.child_table}{display(fk.child_columns)} -> {pt.name}"
                               f"{display(pcols)}: the columns do not match; not checked.")
            continue
        link = _link(ct.name, list(fk.child_columns), pt.name, pcols, "declared")
        link.declared = True
        link.evidence = ["declared as a foreign key in the database", f"a key of {n_of(len(pcols), 'column')}"]
        out.append(link)
        declared_pairs.add((ct.name, tuple(fk.child_columns), pt.name))

    for ck in ckeys.values():
        if not ck.unique:
            continue
        pt = db.table(ck.table)
        want = [normalize(c) for c in ck.columns]
        for ct in db.tables:
            if ct.name == pt.name:
                continue
            by_name = {normalize(c.name): c.name for c in ct.columns}
            if not all(w in by_name for w in want):
                continue
            ccols = [by_name[w] for w in want]
            if (ct.name, tuple(ccols), pt.name) in declared_pairs:
                continue
            scored = _score(db, ct, ccols, pt, ck.columns, confirm)
            if scored is None:
                continue
            score, evidence, match = scored
            status = "inferred" if score >= min_score else "possible"
            link = _link(ct.name, ccols, pt.name, list(ck.columns), status)
            link.score, link.evidence, link.match = score, evidence, match
            link.parts = {"overlap": match["containment"], "name": 1.0, "type": 1.0,
                          "distinct_ratio": 1.0 if match["child_distinct"] <= max(match["parent_distinct"], 1) else 0.5}
            if status == "possible":
                link.note = f"score {score:.2f} is under {min_score:.2f} (--min-score)"
            out.append(link)
    return out


def _has_columns(t: Table, cols) -> bool:
    names = {c.name for c in t.columns}
    return all(c in names for c in cols)


def _link(ct: str, ccols: list[str], pt: str, pcols: list[str], status: str) -> Link:
    link = Link(ct, display(ccols), pt, display(pcols), status=status)
    link.child_columns, link.parent_columns = list(ccols), list(pcols)
    return link


def _score(db: Database, ct: Table, ccols: list[str], pt: Table, pcols: list[str], confirm):
    con = db.con
    child = (f"SELECT DISTINCT {tuple_text('t', ccols)} AS v FROM {ct.sql} t WHERE {not_null('t', ccols)}")
    parent = (f"SELECT DISTINCT {tuple_text('p', pcols)} AS v FROM {pt.sql} p WHERE {not_null('p', pcols)}")
    cd = con.execute(f"SELECT count(*) FROM ({child})").fetchone()[0]
    if cd == 0:
        return None
    pd = con.execute(f"SELECT count(*) FROM ({parent})").fetchone()[0]
    found = con.execute(f"SELECT count(*) FROM ({child}) c WHERE c.v IN ({parent})").fetchone()[0]
    evidence = []
    if pt.sampled and confirm is not None:
        on_server, note = confirm(ct.name, ccols, pt.name, pcols)
        if on_server is not None:
            found = on_server
        pd = max(pd, pt.estimated_rows or 0)
        if note:
            evidence.append(note)
    share = found / cd
    score = round(0.5 * share + 0.3 + 0.1 + 0.1 * (1.0 if cd <= max(pd, 1) else 0.5), 3)
    evidence.insert(0, f"{found:,} of {n_of(cd, 'different combination')} ({share * 100:.1f}%) are found in "
                       f"{pt.name}{display(pcols)}")
    evidence += [f"name: {ct.name} holds every column of {pt.name}'s key {display(pcols)}, under the same names",
                 f"{n_of(cd, 'different combination')} here, {n_of(pd, 'key')} there"]
    match = {"child_distinct": cd, "parent_distinct": pd, "matched_distinct": found, "containment": rnd(share, 4),
             "after_trim_and_case": rnd(share, 4), "after_leading_zeros": rnd(share, 4)}
    return score, evidence, match


# ------------------------------------------------------------------ health

def orphan_sql(link: Link, child_key: str | None) -> str:
    from .sqltext import sql_name, sql_table

    pairs = " AND ".join(f"p.{sql_name(p)} = c.{sql_name(c)}" for c, p in zip(link.child_columns, link.parent_columns))
    order = sql_name(child_key) if child_key else ", ".join(f"c.{sql_name(c)}" for c in link.child_columns)
    order = f"c.{order}" if child_key else order
    return "\n".join([
        "SELECT c.*",
        f"FROM {sql_table(link.child_table)} c",
        "WHERE " + " AND ".join(f"c.{sql_name(c)} IS NOT NULL" for c in link.child_columns),
        f"  AND NOT EXISTS (SELECT 1 FROM {sql_table(link.parent_table)} p WHERE {pairs})",
        f"ORDER BY {order};",
    ])


def check(db: Database, link: Link, include_values: bool, child_key: str | None) -> dict:
    """Orphans, cardinality and coverage for a link of more than one column."""
    from .dbsource import LookupFailed
    from .filesource import fill

    con = db.con
    ct, pt = db.table(link.child_table), db.table(link.parent_table)
    if child_key is not None and not _has_columns(ct, [child_key]):
        child_key = None
    cv = tuple_text("t", link.child_columns)
    complete = not_null("t", link.child_columns)
    total, nn = con.execute(f"SELECT count(*), count(*) FILTER (WHERE {complete}) FROM {ct.sql} t").fetchone()
    h = {
        "child_rows": total,
        "child_nulls": total - nn,
        "orphans": {"rows": 0, "share": rnd(0.0) if nn else None, "distinct_values": 0, "samples": [],
                    "fixed_by_trim_and_case": 0, "fixed_by_leading_zeros": 0, "child_key": child_key,
                    "rows_by_key": [], "sql": None},
        "cardinality": None,
        "optional": total - nn > 0,
        "children_per_parent": None,
        "join_coverage": {"parent_keys": 0, "parents_with_children": 0, "share": None},
        "self_reference": False,
        "self_pointing_rows": None,
        "sampled": {"child": ct.sampled is not None, "parent": pt.sampled is not None},
    }
    o = h["orphans"]
    keys = [pt.column(c) for c in link.parent_columns]
    same = tuple_text("t", link.child_columns, keys)
    parent_set = (f"SELECT DISTINCT {tuple_text('p', link.parent_columns, keys)} AS v FROM {pt.sql} p "
                  f"WHERE {not_null('p', link.parent_columns)}")
    missing = None
    if pt.sampled is not None and db.remote is not None:
        o["checked"] = True
        o["checked_on_server"] = db.kind_of_remote == "server"
        o["checked_in_full_file"] = db.kind_of_remote == "file"
        o["estimated_rows"] = None
        h["join_coverage"] = {"parent_keys": pt.estimated_rows or pt.row_count, "parents_with_children": None,
                              "share": None}
        if not db.remote.has_index_on(pt.name, link.parent_columns):
            reason = (f"{pt.name} was read as a sample and has no index on {display(link.parent_columns)}, so looking "
                      f"the combinations up would scan the whole table on the server; use --full to count orphans")
            o.update(rows=None, share=None, checked=False, not_checked_reason=reason, sql=orphan_sql(link, child_key),
                     suggested_index=db.remote.index_suggestion(pt.name, link.parent_columns))
            return h
        tuples = [r[0] for r in con.execute(f"SELECT DISTINCT {cv} FROM {ct.sql} t WHERE {complete}").fetchall()]
        try:
            found = db.remote.lookup_tuples(pt.name, link.parent_columns, [v.split(SEP) for v in tuples])
        except LookupFailed as exc:
            o.update(rows=None, share=None, checked=False, not_checked_reason=f"the lookup {db.remote.where} failed: {exc}",
                     sql=orphan_sql(link, child_key), suggested_index=None)
            return h
        found_v = {SEP.join(t) for t in found}
        missing = [v for v in tuples if v not in found_v]
        link.server_missing_tuples = missing
    fill(con, "__rp_cmissing", missing or [])
    try:
        if missing is not None:
            pass
        else:
            con.execute(f"INSERT INTO __rp_cmissing SELECT DISTINCT {cv} FROM {ct.sql} t WHERE {complete} "
                        f"AND {same} NOT IN ({parent_set})")
        bad = f"SELECT t.*, {cv} AS __v FROM {ct.sql} t WHERE {complete} AND {cv} IN (SELECT v FROM __rp_cmissing)"
        orphans, distinct = con.execute(f"SELECT count(*), count(DISTINCT __v) FROM ({bad})").fetchone()
        o.update(rows=orphans, share=rnd(orphans / nn) if nn else None, distinct_values=distinct,
                 sql=orphan_sql(link, child_key) if orphans else None)
        if missing is not None and ct.sampled is not None and ct.estimated_rows and nn:
            o["estimated_rows"] = int(round(orphans / nn * ct.estimated_rows))
        if orphans and include_values:
            o["samples"] = [{"value": json_value(display(v.split(SEP))), "count": n} for v, n in con.execute(
                f"SELECT __v, count(*) AS n FROM ({bad}) GROUP BY 1 ORDER BY n DESC, 1 LIMIT {ORPHAN_SAMPLES}"
            ).fetchall()]
            if child_key is not None:
                k = qi(child_key)
                o["rows_by_key"] = [{"key": json_value(kv), "value": display(v.split(SEP))} for kv, v in con.execute(
                    f"SELECT {k}, __v FROM ({bad}) ORDER BY TRY_CAST(CAST({k} AS VARCHAR) AS DOUBLE) NULLS LAST, "
                    f"CAST({k} AS VARCHAR) LIMIT {ORPHAN_ROW_SAMPLES}").fetchall()]
        good = f"{cv} NOT IN (SELECT v FROM __rp_cmissing)"
        mn, avg, mx, with_children = con.execute(
            f"SELECT min(n), avg(n), max(n), count(*) FROM (SELECT {same} AS v, count(*) AS n FROM {ct.sql} t "
            f"WHERE {complete} AND {good} GROUP BY 1)").fetchone()
        if with_children:
            h["children_per_parent"] = {"min": mn, "avg": rnd(avg, 3), "max": mx}
            h["cardinality"] = "1:1" if (mx or 0) <= 1 else "1:N"
        if pt.sampled is None:
            parent_keys = con.execute(f"SELECT count(*) FROM ({parent_set})").fetchone()[0]
            h["join_coverage"] = {"parent_keys": parent_keys, "parents_with_children": with_children or 0,
                                  "share": rnd((with_children or 0) / parent_keys) if parent_keys else None}
        else:
            h["join_coverage"] = {"parent_keys": pt.estimated_rows or pt.row_count,
                                  "parents_with_children": with_children if ct.sampled is None else None,
                                  "share": None}
    finally:
        con.execute("DROP TABLE IF EXISTS __rp_cmissing")
    return h


def missing_rows_query(db: Database, link: Link) -> str:
    """For --orphans-out: the full rows of a composite link's orphans (fills __rp_cmissing first)."""
    con = db.con
    ct, pt = db.table(link.child_table), db.table(link.parent_table)
    cv = tuple_text("t", link.child_columns)
    complete = not_null("t", link.child_columns)
    from .filesource import fill

    missing = getattr(link, "server_missing_tuples", None)
    fill(con, "__rp_cmissing", missing or [])
    if missing is None:
        keys = [pt.column(c) for c in link.parent_columns]
        parent = (f"SELECT {tuple_text('p', link.parent_columns, keys)} FROM {pt.sql} p "
                  f"WHERE {not_null('p', link.parent_columns)}")
        con.execute(f"INSERT INTO __rp_cmissing SELECT DISTINCT {cv} FROM {ct.sql} t WHERE {complete} "
                    f"AND {tuple_text('t', link.child_columns, keys)} NOT IN ({parent})")
    return f"SELECT t.* FROM {ct.sql} t WHERE {complete} AND {cv} IN (SELECT v FROM __rp_cmissing)"
