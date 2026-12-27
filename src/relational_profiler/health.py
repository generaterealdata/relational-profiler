"""Relationship health for declared and inferred links: orphans, cardinality, join coverage, self-references, cycles."""

from __future__ import annotations

from .datekeys import DATE_KINDS, holds_dates
from .keys import Link
from .loader import FIRST_DAY, Column, Database, Table, as_text, comparable, qi, ql
from .parts import found_elsewhere, other_parts
from .sqltext import sql_filled, sql_join, sql_literal, sql_name, sql_not_blank, sql_table, sql_when
from .util import json_value, n_of, rnd, used_keys

ORPHAN_SAMPLES = 5
ORPHAN_ROW_SAMPLES = 10
NO_ROWS = "no rows"  # orphans.not_checked_reason: the child table is empty, so there was nothing to check
MAX_CYCLES = 50
MAX_CYCLE_LENGTH = 8


def orphan_sql(db: Database, link: Link, child_key: str | None) -> str | None:
    """Plain SQL that lists the child rows whose value is not in the parent key; None when the database cannot compare the two."""
    c = db.table(link.child_table).column(link.child_column)
    same = sql_join(c, db.table(link.parent_table).column(link.parent_column))
    if same is None:
        return None
    lines = [
        "SELECT c.*",
        f"FROM {sql_table(link.child_table)} c",
        f"WHERE {sql_filled(c, 'c.')}" + (f" AND {sql_not_blank(c, 'c.')}" if link.blank else ""),
        f"  AND NOT EXISTS (SELECT 1 FROM {sql_table(link.parent_table)} p WHERE {same})",
        *(f"  AND NOT EXISTS (SELECT 1 FROM {sql_table(t)} p WHERE {sql_join(c, db.table(t).column(k))})" for t, (k,) in link.other_parts),
        *(f"  AND NOT ({x})" for x in [_shown_no_end(c, link.no_end)] if x),
        f"ORDER BY c.{sql_name(child_key or link.child_column)};",
    ]
    return "\n".join(lines)


def _shown_no_end(c: Column, values: list[str]) -> str | None:
    if not values:
        return None
    if c.kind not in DATE_KINDS:
        return f"c.{sql_name(c.name)} IN ({', '.join(sql_literal(v if c.is_text else int(v)) for v in values)})"
    from datetime import date

    when = sql_when(c, True, "c.")
    days = sorted({v[:10] for v in values})
    return f"{when} IN ({', '.join(sql_literal(date.fromisoformat(d)) for d in days)})" + (f" OR NOT isfinite({when})" if c.endless else "")


def _says_no_end(link: Link, c: Column) -> tuple[str, ...]:
    """The ways to write "no end" in a column of days: 9999-12-31, also as the number 99991231, and infinity. A calendar has no such day and needs
    none, so a price that is still valid breaks no link that was only found from the data. A declared link is checked as it was declared."""
    from .values import HIGH_DAYS

    if link.declared:
        return ()
    if holds_dates(c):
        return HIGH_DAYS + (FIRST_DAY,) * c.endless
    return tuple(d.replace("-", "") for d in HIGH_DAYS) if c.kind == "integer" else ()


def _no_end(db: Database, link: Link, c: Column, found: list[str]) -> list[str]:
    """These values without a match say "no end", unless they are numbers and the parent holds no days."""
    if not found or holds_dates(c):
        return found
    p = qi(link.parent_column)
    keys, days = db.con.execute(f"SELECT count(*), count(*) FILTER (WHERE regexp_full_match(CAST({p} AS VARCHAR), '(19|20)[0-9]{{2}}(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])')) "
                                f"FROM {db.table(link.parent_table).sql} WHERE {p} IS NOT NULL").fetchall()[0]
    return found if days >= 7 and days >= 0.9 * keys else []  # perhaps with a row 0 or -1 for "not known"


def _without_end(link: Link, rows: int) -> None:
    """Say in the link why these rows are not counted."""
    link.evidence = link.evidence + [f"{n_of(rows, 'row')} {'has' if rows == 1 else 'have'} a day that says 'no end' (such as 9999-12-31), which {link.parent_table} needs no row for"]


def without_blank(link: Link) -> None:
    """Say in the link that these rows count as rows without a value."""
    what = "blank part in" if link.composite else "blank"
    link.evidence = link.evidence + [f"{n_of(link.blank, 'row')} {'has' if link.blank == 1 else 'have'} a {what} {link.child_column} ('' and not NULL), which counts as no value"]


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
        elif link.same_texts:
            link.note = f"{_not_there(db, link, include_values)}; {link.note}"


def _not_there(db: Database, link: Link, include_values: bool) -> str:
    """Which values of a possible link are not in the other table."""
    ct, pt, n = db.table(link.child_table), db.table(link.parent_table), link.match["child_distinct"]
    if pt.sampled is not None:
        return f"{link.match['matched_distinct']:,} of {n_of(n, 'different value')} are there"
    cv, pv = _values(ct, pt, link)
    rows = db.con.execute(f"SELECT v, count(*) AS n, count(*) OVER () FROM (SELECT {cv} AS v FROM {ct.sql} t) WHERE trim(v) <> '' AND v NOT IN "
                          f"(SELECT {pv} FROM {pt.sql} WHERE {qi(link.parent_column)} IS NOT NULL) GROUP BY v ORDER BY n DESC, v LIMIT 5").fetchall()
    if not rows:
        return f"all {n_of(n, 'different value')} are there"
    missing, said = rows[0][2], ""
    if include_values and not {(link.child_table, link.child_column), (link.parent_table, link.parent_column)} & (db.hidden | db.personal):
        shown = [f"'{json_value(v, 40)}'" for v, *_ in rows]
        said = ": " + (", ".join(shown) + f" and {missing - len(shown):,} more" if missing > len(shown) else " and ".join(filter(None, (", ".join(shown[:-1]), shown[-1]))))
    return f"{missing:,} of {n_of(n, 'different value')} {'is' if missing == 1 else 'are'} not there{said}"


def columns_shown(link: Link, key: str | None) -> set[tuple[str, str]]:
    """(table, column) of every value that the orphan rows of a link are listed with: both sides and the row key."""
    cols = {(link.child_table, c) for c in (link.child_columns or [link.child_column])}
    cols |= {(link.parent_table, c) for c in (link.parent_columns or [link.parent_column])}
    return cols | {(link.child_table, key)} if key else cols


def orphan_rows_query(db: Database, link: Link) -> str:
    """DuckDB query over the loaded tables: the full child rows that have no parent."""
    ct, pt = db.table(link.child_table), db.table(link.parent_table)
    c, key = qi(link.child_column), pt.column(link.parent_column)
    cv, pv = _values(ct, pt, link)
    blank = f" AND trim({cv}) <> ''" if link.blank else ""
    return (f"SELECT t.* FROM {ct.sql} t WHERE t.{c} IS NOT NULL{blank}{_but(cv, link.no_end)} AND {comparable(cv, key)} NOT IN "
            f"(SELECT {comparable(pv, key)} FROM {pt.sql} WHERE {qi(link.parent_column)} IS NOT NULL)")


def _but(value: str, no_end: list[str]) -> str:
    return f" AND {value} NOT IN ({', '.join(map(ql, no_end))})" if no_end else ""


def _values(ct: Table, pt: Table, link: Link) -> tuple[str, str]:
    """Both sides of a link as text that can be compared; the child has the alias t."""
    c, p = ct.column(link.child_column), pt.column(link.parent_column)
    return as_text(c, p)("t."), as_text(p, c)("")


def _compared(db: Database, link: Link):
    """How a value of the child t and the key of another part p of the parent table are compared (parts.found_elsewhere)."""
    c = db.table(link.child_table).column(link.child_column)
    return lambda keys: (comparable(as_text(c, keys[0])("t."), keys[0]), comparable(as_text(keys[0], c)("p."), keys[0])) if sql_join(c, keys[0]) else None


def _check(db: Database, link: Link, include_values: bool, child_key: str | None = None) -> dict:
    con = db.con
    ct, pt = db.table(link.child_table), db.table(link.parent_table)
    if pt.sampled is not None and db.remote is not None:
        return _check_on_server(db, link, include_values, child_key)
    c, p = qi(link.child_column), qi(link.parent_column)
    cv, pv = _values(ct, pt, link)
    key = pt.column(link.parent_column)
    same = f"{comparable(cv, key)} = pk.v"
    pk = known = f"(SELECT DISTINCT {comparable(pv, key)} AS v FROM {pt.sql} WHERE {p} IS NOT NULL)"
    without = f"t.{c} IS NOT NULL AND pk.v IS NULL"
    norm = "lower(trim({}))"
    zero = "CASE WHEN ltrim(lower(trim({0})), '0') = '' THEN '0' ELSE ltrim(lower(trim({0})), '0') END"

    def counted(keys: str) -> tuple:
        return con.execute(
            f"SELECT count(*), count(t.{c}), count(*) FILTER (WHERE {without} AND trim({cv}) = ''), count(*) FILTER (WHERE {without}), "
            f"count(DISTINCT CASE WHEN {without} THEN {cv} END) FROM {ct.sql} t LEFT JOIN {keys} pk ON {same}"
        ).fetchone()

    total, nn, blank, orphans, orphan_distinct = counted(pk)
    if blank and not link.declared:  # a database compares '' with the keys as well when it checks what it declares
        without, link.blank, nn = f"{without} AND trim({cv}) <> ''", blank, nn - blank
        *_, orphans, orphan_distinct = counted(pk)
        without_blank(link)
    if orphans and (says := _says_no_end(link, ct.column(link.child_column))):
        link.no_end = _no_end(db, link, ct.column(link.child_column), [r[0] for r in con.execute(
            f"SELECT DISTINCT {cv} FROM {ct.sql} t LEFT JOIN {pk} pk ON {same} WHERE {without} AND left({cv}, 10) IN ({', '.join(map(ql, says))}) ORDER BY 1").fetchall()])
        if link.no_end:
            without, before = without + _but(cv, link.no_end), orphans
            *_, orphans, orphan_distinct = counted(pk)
            _without_end(link, before - orphans)
    not_here = orphans
    if orphans and pt.sampled is None and (others := other_parts(db, link)):
        gone = [r[0] for r in con.execute(f"SELECT DISTINCT {cv} FROM {ct.sql} t LEFT JOIN {pk} pk ON {same} WHERE {without}").fetchall()]
        if there := found_elsewhere(db, link, others, gone, cv, _compared(db, link)):
            from .filesource import fill

            fill(con, "__rp_elsewhere", there)
            link.missing = [v for v in gone if v not in there]
            known = f"(SELECT v FROM {pk} UNION SELECT {comparable('v', key)} FROM __rp_elsewhere)"
            *_, orphans, orphan_distinct = counted(known)

    samples, fix_case, fix_zero, by_key = [], 0, 0, []
    if child_key is not None:
        try:
            ct.column(child_key)
        except KeyError:
            child_key = None
    if orphans:
        orphan_rows = f"SELECT {cv} AS v FROM {ct.sql} t LEFT JOIN {known} pk ON {same} WHERE {without}"
        if include_values:
            samples = [{"value": json_value(v), "count": n} for v, n in con.execute(
                f"SELECT v, count(*) AS n FROM ({orphan_rows}) GROUP BY v ORDER BY n DESC, v LIMIT {ORPHAN_SAMPLES}"
            ).fetchall()]
            if child_key is not None:
                k = f"t.{qi(child_key)}"
                by_key = [{"key": json_value(kv), "value": json_value(v)} for kv, v in con.execute(
                    f"SELECT {k}, {cv} FROM {ct.sql} t LEFT JOIN {known} pk ON {same} WHERE {without} "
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
            "sql": orphan_sql(db, link, child_key) if orphans else None,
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
    if link.other_parts:
        h["orphans"]["in_other_parts"] = {"rows": not_here - orphans, "tables": [t for t, _ in link.other_parts]}
        con.execute("DROP TABLE IF EXISTS __rp_elsewhere")
    if pt.sampled is not None:
        # A parent read as a sample: a value missing from it may just be outside the sample. Not counted.
        o = h["orphans"]
        o.update(rows=None, share=None, distinct_values=0, samples=[], fixed_by_trim_and_case=0,
                 fixed_by_leading_zeros=0, rows_by_key=[], sql=orphan_sql(db, link, child_key))
        o["checked"] = False
        o["not_checked_reason"] = (f"{pt.name} was read as a sample ({n_of(pt.sampled['rows_read'], 'row')}), so a value "
                                   f"missing from it may be outside the sample; read it with --full to count orphans")
    return h


def child_values(db: Database, table: str, column: str, key) -> list[str]:
    """The distinct non-empty values of a loaded column, as the text to look for in this key column."""
    t = db.table(table)
    return [r[0] for r in db.con.execute(
        f"SELECT DISTINCT {as_text(t.column(column), key)('')} FROM {t.sql} WHERE {qi(column)} IS NOT NULL").fetchall()]


def _not_checked(h: dict, reason: str, sql: str | None, suggestion: str | None = None) -> dict:
    """Orphans could not be counted: rows is None ("not checked", never 0), with the reason and, when an index
    would make the check possible, the CREATE INDEX statement to suggest (never run)."""
    o = h["orphans"]
    o.update(rows=None, share=None, distinct_values=0, samples=[], fixed_by_trim_and_case=0, fixed_by_leading_zeros=0,
             rows_by_key=[], sql=sql, checked=False, not_checked_reason=reason,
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
    c, cv = qi(link.child_column), _values(ct, pt, link)[0]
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
        "join_coverage": used_keys(pt, None),
        "self_reference": link.child_table == link.parent_table,
        "self_pointing_rows": None,
        "sampled": {"child": ct.sampled is not None, "parent": True},
    }
    remote, sql = db.remote, orphan_sql(db, link, child_key)
    if not remote.has_index(pt.name, link.parent_column):
        return _not_checked(h, f"{pt.name} was read as a sample and {pt.name}.{link.parent_column} has no index, so "
                               f"looking the values up would scan the whole table on the server; use --full to count "
                               f"orphans", sql, remote.index_suggestion(pt.name, [link.parent_column]))
    values = child_values(db, ct.name, link.child_column, pt.column(link.parent_column))
    try:
        found = remote.lookup(pt.name, link.parent_column, values)
    except LookupFailed as exc:
        return _not_checked(h, f"the lookup {remote.where} failed: {exc}", sql)
    missing = [v for v in values if v not in found]
    if not link.declared and (blank := [v for v in missing if not v.strip(" ")]):
        missing = [v for v in missing if v.strip(" ")]
        link.blank = con.execute(f"SELECT count(*) FROM {ct.sql} t WHERE {cv} IN ({', '.join(map(ql, blank))})").fetchall()[0][0]
        nn, h["child_nulls"], h["optional"], sql = nn - link.blank, nulls + link.blank, True, orphan_sql(db, link, child_key)
        without_blank(link)
    says = _says_no_end(link, ct.column(link.child_column))
    link.no_end = _no_end(db, link, ct.column(link.child_column), sorted(v for v in missing if v[:10] in says))
    if link.no_end:
        missing, sql = [v for v in missing if v not in link.no_end], orphan_sql(db, link, child_key)
        _without_end(link, con.execute(f"SELECT count(*) FROM {ct.sql} t WHERE {cv} IN ({', '.join(map(ql, link.no_end))})").fetchall()[0][0])
    elsewhere = found_elsewhere(db, link, other_parts(db, link), missing, cv, _compared(db, link)) if missing else set()
    if elsewhere:
        missing, sql = [v for v in missing if v not in elsewhere], orphan_sql(db, link, child_key)
    link.missing = missing
    fill(con, "__rp_found", found)
    fill(con, "__rp_missing", missing)
    try:
        bad = f"SELECT t.*, {cv} AS __v FROM {ct.sql} t WHERE {cv} IN (SELECT v FROM __rp_missing)"
        orphans, orphan_distinct = con.execute(f"SELECT count(*), count(DISTINCT __v) FROM ({bad})").fetchone()
        o = h["orphans"]
        o.update(rows=orphans, share=rnd(orphans / nn) if nn else None, distinct_values=orphan_distinct,
                 sql=sql if orphans else None)
        if elsewhere:
            fill(con, "__rp_fixed", elsewhere)
            o["in_other_parts"] = {"rows": con.execute(f"SELECT count(*) FROM {ct.sql} t WHERE {cv} IN (SELECT v FROM __rp_fixed)").fetchone()[0],
                                   "tables": [t for t, _ in link.other_parts]}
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
                h["join_coverage"] = used_keys(pt, with_children)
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
