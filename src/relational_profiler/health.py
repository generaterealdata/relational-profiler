"""Relationship health for declared and inferred links: orphans, cardinality, join coverage, self-references, cycles."""

from __future__ import annotations

from .keys import Link
from .loader import Database, comparable, qi
from .sqltext import sql_as_text, sql_name, sql_table
from .util import json_value, n_of, rnd

ORPHAN_SAMPLES = 5
ORPHAN_ROW_SAMPLES = 10
NO_ROWS = "no rows"  # orphans.not_checked_reason: the child table is empty, so there was nothing to check
MAX_CYCLES = 50
MAX_CYCLE_LENGTH = 8

def orphan_sql(link: Link, child_key: str | None, same_kind: bool = True) -> str:
    """Plain SQL that lists the child rows whose value is not in the parent key."""
    c, p = sql_name(link.child_column), sql_name(link.parent_column)
    left, right = f"p.{p}", f"c.{c}"
    if not same_kind:  # whole numbers on one side, text on the other: compare as text
        left, right = sql_as_text(left), sql_as_text(right)
    lines = [
        "SELECT c.*",
        f"FROM {sql_table(link.child_table)} c",
        f"WHERE c.{c} IS NOT NULL",
        f"  AND NOT EXISTS (SELECT 1 FROM {sql_table(link.parent_table)} p WHERE {left} = {right})",
        f"ORDER BY c.{sql_name(child_key or link.child_column)};",
    ]
    return "\n".join(lines)


def check_links(db: Database, links: list[Link], include_values: bool = True,
                child_keys: dict[str, str | None] | None = None) -> None:
    """Fill `link.health` for every accepted (declared or inferred) link. child_keys: the chosen key column of
    each table, used to name the orphan rows by their own key."""
    from .composite import check as check_composite

    for i, link in enumerate(links):
        if link.accepted:
            db.part(i, len(links), link.child_table, 1)
            key = (child_keys or {}).get(link.child_table)
            values = include_values and not columns_shown(link, key) & db.hidden
            link.health = (check_composite(db, link, values, key) if link.composite
                           else _check(db, link, values, key))
            if link.health["child_rows"] == 0:  # nothing was checked, so never "no orphans"
                link.health["orphans"].update(rows=None, share=None, checked=False, not_checked_reason=NO_ROWS)


def columns_shown(link: Link, key: str | None) -> set[tuple[str, str]]:
    """(table, column) of every value that the orphan rows of a link are listed with: both sides and the row key."""
    cols = {(link.child_table, c) for c in (link.child_columns or [link.child_column])}
    cols |= {(link.parent_table, c) for c in (link.parent_columns or [link.parent_column])}
    return cols | {(link.child_table, key)} if key else cols


def orphan_rows_query(db: Database, link: Link) -> str:
    """DuckDB query over the loaded tables: the full child rows that have no parent."""
    ct, pt = db.table(link.child_table), db.table(link.parent_table)
    c, p, key = qi(link.child_column), qi(link.parent_column), pt.column(link.parent_column)
    return (f"SELECT t.* FROM {ct.sql} t WHERE t.{c} IS NOT NULL AND {comparable(f'CAST(t.{c} AS VARCHAR)', key)} NOT IN "
            f"(SELECT {comparable(f'CAST({p} AS VARCHAR)', key)} FROM {pt.sql} WHERE {p} IS NOT NULL)")


def _check(db: Database, link: Link, include_values: bool, child_key: str | None = None) -> dict:
    con = db.con
    ct, pt = db.table(link.child_table), db.table(link.parent_table)
    if pt.sampled is not None and db.remote is not None:
        return _check_on_server(db, link, include_values, child_key)
    c, p = qi(link.child_column), qi(link.parent_column)
    cv, pv = f"CAST(t.{c} AS VARCHAR)", f"CAST({p} AS VARCHAR)"
    key = pt.column(link.parent_column)
    same = f"{comparable(cv, key)} = pk.v"
    pk = f"(SELECT DISTINCT {comparable(pv, key)} AS v FROM {pt.sql} WHERE {p} IS NOT NULL)"
    norm = "lower(trim({}))"
    zero = "CASE WHEN ltrim(lower(trim({0})), '0') = '' THEN '0' ELSE ltrim(lower(trim({0})), '0') END"

    total, nn, orphans, orphan_distinct = con.execute(
        f"SELECT count(*), count(t.{c}), count(*) FILTER (WHERE t.{c} IS NOT NULL AND pk.v IS NULL), "
        f"count(DISTINCT CASE WHEN t.{c} IS NOT NULL AND pk.v IS NULL THEN {cv} END) "
        f"FROM {ct.sql} t LEFT JOIN {pk} pk ON {same}"
    ).fetchone()

    samples, fix_case, fix_zero, by_key = [], 0, 0, []
    if child_key is not None:
        try:
            ct.column(child_key)
        except KeyError:
            child_key = None
    if orphans:
        orphan_rows = (f"SELECT {cv} AS v FROM {ct.sql} t LEFT JOIN {pk} pk ON {same} "
                       f"WHERE t.{c} IS NOT NULL AND pk.v IS NULL")
        if include_values:
            samples = [{"value": json_value(v), "count": n} for v, n in con.execute(
                f"SELECT v, count(*) AS n FROM ({orphan_rows}) GROUP BY v ORDER BY n DESC, v LIMIT {ORPHAN_SAMPLES}"
            ).fetchall()]
            if child_key is not None:
                k = f"t.{qi(child_key)}"
                by_key = [{"key": json_value(kv), "value": json_value(v)} for kv, v in con.execute(
                    f"SELECT {k}, {cv} FROM {ct.sql} t LEFT JOIN {pk} pk ON {same} "
                    f"WHERE t.{c} IS NOT NULL AND pk.v IS NULL "
                    f"ORDER BY TRY_CAST(CAST({k} AS VARCHAR) AS DOUBLE) NULLS LAST, CAST({k} AS VARCHAR) "
                    f"LIMIT {ORPHAN_ROW_SAMPLES}"
                ).fetchall()]
        fix_case = con.execute(
            f"SELECT count(*) FROM ({orphan_rows}) o WHERE {norm.format('o.v')} IN "
            f"(SELECT {norm.format(pv)} FROM {pt.sql} WHERE {p} IS NOT NULL)"
        ).fetchone()[0]
        fix_zero = con.execute(
            f"SELECT count(*) FROM ({orphan_rows}) o WHERE {zero.format('o.v')} IN "
            f"(SELECT {zero.format(pv)} FROM {pt.sql} WHERE {p} IS NOT NULL)"
        ).fetchone()[0]

    mn, avg, mx, parents_with_children = con.execute(
        f"SELECT min(n), avg(n), max(n), count(*) FROM (SELECT {comparable(cv, key)} AS v, count(*) AS n FROM {ct.sql} t "
        f"WHERE t.{c} IS NOT NULL AND {comparable(cv, key)} IN (SELECT v FROM {pk}) GROUP BY 1)"
    ).fetchone()
    parent_keys = con.execute(f"SELECT count(*) FROM {pk}").fetchone()[0]

    self_ref = link.child_table == link.parent_table
    self_pointing = None
    if self_ref:
        self_pointing = con.execute(
            f"SELECT count(*) FROM {ct.sql} t WHERE {cv} = CAST(t.{p} AS VARCHAR)"
        ).fetchone()[0]

    nulls = total - nn
    h = {
        "child_rows": total,
        "child_nulls": nulls,
        "orphans": {
            "rows": orphans,
            "share": rnd(orphans / nn) if nn else None,
            "distinct_values": orphan_distinct,
            "samples": samples,
            "fixed_by_trim_and_case": fix_case,
            # also trims and ignores case, so it is never lower than the line above
            "fixed_by_leading_zeros": fix_zero,
            "child_key": child_key,
            "rows_by_key": by_key,
            "sql": orphan_sql(link, child_key, ct.column(link.child_column).kind == pt.column(link.parent_column).kind)
            if orphans else None,
        },
        "cardinality": ("1:1" if (mx or 0) <= 1 else "1:N") if parents_with_children else None,
        "optional": nulls > 0,
        "children_per_parent": {"min": mn, "avg": rnd(avg, 3), "max": mx} if parents_with_children else None,
        "join_coverage": {
            "parent_keys": parent_keys,
            "parents_with_children": parents_with_children,
            "share": rnd(parents_with_children / parent_keys) if parent_keys else None,
        },
        "self_reference": self_ref,
        "self_pointing_rows": self_pointing,
        "sampled": {"child": ct.sampled is not None, "parent": pt.sampled is not None},
    }
    if pt.sampled is not None:
        # A parent read as a sample: a value missing from it may just be outside the sample. Not counted.
        o = h["orphans"]
        o.update(rows=None, share=None, distinct_values=0, samples=[], fixed_by_trim_and_case=0,
                 fixed_by_leading_zeros=0, rows_by_key=[], sql=orphan_sql(link, child_key,
                 ct.column(link.child_column).kind == pt.column(link.parent_column).kind))
        o["checked"] = False
        o["not_checked_reason"] = (f"{pt.name} was read as a sample ({n_of(pt.sampled['rows_read'], 'row')}), so a value "
                                   f"missing from it may be outside the sample; read it with --full to count orphans")
    return h


def child_values(db: Database, table: str, column: str) -> list[str]:
    """The distinct non-empty values of a loaded column, as text."""
    t = db.table(table)
    c = qi(column)
    return [r[0] for r in db.con.execute(
        f"SELECT DISTINCT CAST({c} AS VARCHAR) FROM {t.sql} WHERE {c} IS NOT NULL").fetchall()]


def _not_checked(h: dict, reason: str, link: Link, child_key, same_kind: bool, suggestion: str | None = None) -> dict:
    """Orphans could not be counted: rows is None ("not checked", never 0), with the reason and, when an index
    would make the check possible, the CREATE INDEX statement to suggest (never run)."""
    o = h["orphans"]
    o.update(rows=None, share=None, distinct_values=0, samples=[], fixed_by_trim_and_case=0, fixed_by_leading_zeros=0,
             rows_by_key=[], sql=orphan_sql(link, child_key, same_kind), checked=False, not_checked_reason=reason,
             suggested_index=suggestion)
    return h


def _check_on_server(db: Database, link: Link, include_values: bool, child_key: str | None) -> dict:
    """The parent was read as a sample, so a value missing from the loaded rows may just be outside the sample.
    Look the child's distinct values up in the full parent key instead: on the server, through its index, or in the
    whole file (filesource.py). An orphan found this way is certain; for a sampled child it is counted in the rows read, and the
    whole-table number is an estimate."""
    from .dbsource import LookupFailed
    from .filesource import fill

    con = db.con
    ct, pt = db.table(link.child_table), db.table(link.parent_table)
    c, cv = qi(link.child_column), f"CAST(t.{qi(link.child_column)} AS VARCHAR)"
    same_kind = ct.column(link.child_column).kind == pt.column(link.parent_column).kind
    if child_key is not None:
        try:
            ct.column(child_key)
        except KeyError:
            child_key = None
    total, nn = con.execute(f"SELECT count(*), count({c}) FROM {ct.sql}").fetchone()
    nulls = total - nn
    h = {
        "child_rows": total,
        "child_nulls": nulls,
        "orphans": {"rows": 0, "share": rnd(0.0) if nn else None, "distinct_values": 0, "samples": [],
                    "fixed_by_trim_and_case": 0, "fixed_by_leading_zeros": 0, "child_key": child_key,
                    "rows_by_key": [], "sql": None, "checked": True, "checked_on_server": db.kind_of_remote == "server",
                    "checked_in_full_file": db.kind_of_remote == "file", "estimated_rows": None},
        "cardinality": None,
        "optional": nulls > 0,
        "children_per_parent": None,
        "join_coverage": {"parent_keys": pt.estimated_rows or pt.row_count, "parents_with_children": None,
                          "share": None},
        "self_reference": link.child_table == link.parent_table,
        "self_pointing_rows": None,
        "sampled": {"child": ct.sampled is not None, "parent": True},
    }
    remote = db.remote
    if not remote.has_index(pt.name, link.parent_column):
        return _not_checked(h, f"{pt.name} was read as a sample and {pt.name}.{link.parent_column} has no index, so "
                               f"looking the values up would scan the whole table on the server; use --full to count "
                               f"orphans", link, child_key, same_kind,
                            remote.index_suggestion(pt.name, [link.parent_column]))
    values = child_values(db, ct.name, link.child_column)
    try:
        found = remote.lookup(pt.name, link.parent_column, values)
    except LookupFailed as exc:
        return _not_checked(h, f"the lookup {remote.where} failed: {exc}", link, child_key, same_kind)
    missing = [v for v in values if v not in found]
    link.server_missing = missing  # for --orphans-out; not part of the report
    fill(con, "__rp_found", found)
    fill(con, "__rp_missing", missing)
    try:
        bad = f"SELECT t.*, {cv} AS __v FROM {ct.sql} t WHERE {cv} IN (SELECT v FROM __rp_missing)"
        orphans, orphan_distinct = con.execute(f"SELECT count(*), count(DISTINCT __v) FROM ({bad})").fetchone()
        o = h["orphans"]
        o.update(rows=orphans, share=rnd(orphans / nn) if nn else None, distinct_values=orphan_distinct,
                 sql=orphan_sql(link, child_key, same_kind) if orphans else None)
        if ct.sampled is not None and ct.estimated_rows and nn:
            o["estimated_rows"] = int(round(orphans / nn * ct.estimated_rows))
        if orphans:
            if include_values:
                o["samples"] = [{"value": json_value(v), "count": n} for v, n in con.execute(
                    f"SELECT __v, count(*) AS n FROM ({bad}) GROUP BY 1 ORDER BY n DESC, 1 LIMIT {ORPHAN_SAMPLES}"
                ).fetchall()]
                if child_key is not None:
                    k = qi(child_key)
                    o["rows_by_key"] = [{"key": json_value(kv), "value": json_value(v)} for kv, v in con.execute(
                        f"SELECT {k}, __v FROM ({bad}) ORDER BY TRY_CAST(CAST({k} AS VARCHAR) AS DOUBLE) NULLS LAST, "
                        f"CAST({k} AS VARCHAR) LIMIT {ORPHAN_ROW_SAMPLES}").fetchall()]
            # clean-up hints, also asked of the server: trimmed, and without leading zeros
            variants = {}
            for v in missing:
                for w in {v.strip(), v.strip().lstrip("0") or "0"}:
                    if w != v:
                        variants.setdefault(w, set()).add(v)
            try:
                hit = remote.lookup(pt.name, link.parent_column, list(variants)) if variants else set()
            except LookupFailed:
                hit = set()
            fixed_trim = {v for v in missing if v.strip() != v and v.strip() in hit}
            fixed_zero = fixed_trim | {v for w in hit for v in variants[w]}
            for name, fixed in (("fixed_by_trim_and_case", fixed_trim), ("fixed_by_leading_zeros", fixed_zero)):
                if fixed:
                    fill(con, "__rp_fixed", fixed)
                    o[name] = con.execute(f"SELECT count(*) FROM {ct.sql} t WHERE {cv} IN "
                                          f"(SELECT v FROM __rp_fixed)").fetchone()[0]
        mn, avg, mx, with_children = con.execute(
            f"SELECT min(n), avg(n), max(n), count(*) FROM (SELECT {cv} AS v, count(*) AS n FROM {ct.sql} t "
            f"WHERE {cv} IN (SELECT v FROM __rp_found) GROUP BY 1)").fetchone()
        if with_children:
            h["children_per_parent"] = {"min": mn, "avg": rnd(avg, 3), "max": mx}
            h["cardinality"] = "1:1" if (mx or 0) <= 1 else "1:N"
            if ct.sampled is None:  # every child row was read: these parents certainly have children
                jc = h["join_coverage"]
                jc["parents_with_children"] = with_children
                jc["share"] = rnd(with_children / jc["parent_keys"]) if jc["parent_keys"] else None
    finally:
        for tmp in ("__rp_found", "__rp_missing", "__rp_fixed"):
            con.execute(f"DROP TABLE IF EXISTS {tmp}")
    return h


def find_cycles(links: list[Link]) -> list[dict]:
    """Simple cycles between tables, through accepted links (self-references are reported separately)."""
    edges: dict[str, dict[str, str]] = {}
    for l in links:
        if l.accepted and l.child_table != l.parent_table:
            # edge from child to parent (the direction of the reference)
            edges.setdefault(l.child_table, {}).setdefault(l.parent_table, l.id)
    nodes = sorted(set(edges) | {p for d in edges.values() for p in d})
    index = {n: i for i, n in enumerate(nodes)}
    cycles: list[dict] = []

    def dfs(start: str, node: str, path: list[str], on_path: set[str]):
        if len(cycles) >= MAX_CYCLES:
            return
        for nxt in sorted(edges.get(node, {})):
            if nxt == start and len(path) > 1:
                ids = [edges[path[i]][path[(i + 1) % len(path)]] for i in range(len(path))]
                cycles.append({"tables": list(path), "links": ids})
            elif nxt not in on_path and index[nxt] > index[start] and len(path) < MAX_CYCLE_LENGTH:
                on_path.add(nxt)
                path.append(nxt)
                dfs(start, nxt, path, on_path)
                path.pop()
                on_path.discard(nxt)

    for n in nodes:
        dfs(n, n, [n], {n})
    return cycles


def graph_summary(db: Database, links: list[Link]) -> dict:
    """Tables with no accepted link, tables that only parent, and tables that only reference."""
    acc = [l for l in links if l.accepted]
    as_child = {l.child_table for l in acc if l.child_table != l.parent_table}
    as_parent = {l.parent_table for l in acc if l.child_table != l.parent_table}
    linked = {l.child_table for l in acc} | {l.parent_table for l in acc}
    names = [t.name for t in db.tables]
    return {
        "unlinked_tables": [n for n in names if n not in linked],
        "root_tables": [n for n in names if n in as_parent and n not in as_child],
        "leaf_tables": [n for n in names if n in as_child and n not in as_parent],
    }
