"""Candidate primary keys and foreign keys found from the data.

Foreign-key score (0..1) = 0.5 x overlap + 0.3 x name + 0.1 x type match + 0.1 x distinct-count ratio.

- overlap: the share of the child's distinct values found in the parent key. Values that only match after
  trimming spaces / ignoring case, or after removing leading zeros, count at 0.9 of their share.
- name: how well the column and table names support the link (see names.name_support).
- type match: 1 for the same kind of values stored the same way, 0.8 for the same kind stored differently,
  0.5 for whole numbers against text.
- distinct-count ratio: 1 while the child has no more distinct values than the parent has keys.

Guards against the 1..N trap: whole numbers (and a few short text values) overlap by chance all the time
(order ids 1..50 "fit inside" customer ids 1..80). When the names do not support the link, overlap alone is not
enough: the score is capped at 0.30 with no name support (the candidate is rejected) and at 0.50 with weak
support (it stays a "possible" link). Distinctive text values (`CUST-0012`, UUIDs, e-mails) contained in another
table's key are real evidence even without name support; their score is capped at 0.75.

Dates are keys too, but link by rules of their own (datekeys.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .datekeys import DATE_KINDS, date_links, day_table, holds_dates, is_birth_date, mark_id_dates
from .loader import Column, Database, InputError, Table, qi
from .names import WEAK_TABLE_NAME, contact_name, is_generic, name_support, normalize, singular, split_key_suffix, table_stems
from .util import n_of, percent, rnd

KEY_KINDS = ("integer", "text")
NO_KEY_WARNING = "No single column is unique and never empty, so this table has no key."
NO_KEY_LEFT_WARNING = ("The columns that are unique and never empty hold amounts, long texts or birth dates, which are not used as "
                       "keys, so this table has no key.")
MAX_KEY_LENGTH = 100  # longer text is free text, not a key
POSSIBLE_FLOOR = 0.35
POSSIBLE_MIN_OVERLAP = 0.5
REJECTED_SHOWN_MIN_OVERLAP = 0.9
REJECTED_SHOWN_MAX = 50
REJECTED_FITS_SHOWN = 3
CAP_NO_NAME = 0.30
CAP_WEAK_NAME = 0.50
CAP_VALUES_ONLY = 0.75
# Natural keys: a parent's own key that holds short codes (airlines.carrier, airports.faa), found in a child column
# that is not named like a key. Names of things ("Rock", "Paris") are never codes.
CODE_RE = r"[A-Z0-9][A-Z0-9_./-]{1,14}"
CODE_MIN_DISTINCT = 10  # ...unless the column names are the same
CODE_MIN_OVERLAP = 0.9
SAME_NAME_MIN_OVERLAP = 0.7
DEFAULT_MIN_SCORE = 0.6
# declared: in the database; configured: accepted in relational-profiler.yml; inferred: found from the data
ACCEPTED_STATUSES = ("declared", "configured", "inferred")
STATUSES = ACCEPTED_STATUSES + ("possible", "rejected")


@dataclass
class KeyCandidate:
    table: str
    column: str
    score: float
    reasons: list[str]
    declared: bool = False
    chosen: bool = False
    day_table: str | None = None  # a date: what makes this a table with one row per day (datekeys.day_table)


@dataclass
class Link:
    child_table: str
    child_column: str
    parent_table: str
    parent_column: str
    status: str = "possible"  # declared, inferred, possible, rejected
    declared: bool = False
    score: float | None = None
    parts: dict | None = None
    evidence: list[str] = field(default_factory=list)
    guard: str | None = None
    match: dict | None = None
    note: str | None = None
    health: dict | None = None
    reason: str | None = None  # short reason a guard held the candidate back
    fits: list[dict] | None = None  # rejected: every key the values fit inside (best first)
    # Links of more than one column (composite.py): the column lists; child_column / parent_column then hold the
    # display form "(a, b)".
    child_columns: list[str] | None = None
    parent_columns: list[str] | None = None

    @property
    def composite(self) -> bool:
        return bool(self.child_columns) and len(self.child_columns) > 1

    @property
    def id(self) -> str:
        return f"{self.child_table}.{self.child_column} -> {self.parent_table}.{self.parent_column}"

    @property
    def accepted(self) -> bool:
        return self.status in ACCEPTED_STATUSES



# ------------------------------------------------------------------ primary keys

def _key_eligible(t: Table, c: Column) -> bool:
    p = c.profile
    if not p or t.row_count == 0 or c.kind not in KEY_KINDS + DATE_KINDS or is_birth_date(c):
        return False
    if c.is_text and p["length"] and p["length"]["max"] > MAX_KEY_LENGTH:
        return False
    return _one_per_row(c)


def _one_per_row(c: Column) -> bool:
    return bool(c.profile and c.profile["unique"] and c.profile["nulls"] == 0)


def _pk_name_score(t: Table, c: Column, days: str | None = None) -> tuple[float, str]:
    n = normalize(c.name)
    stem, suf = split_key_suffix(c.name)
    if n == "id":
        return 1.0, "named 'id'"
    if suf and stem in table_stems(t.name):
        return 1.0, f"named after the table ({c.name})"
    if n in ("code", "key", "uuid", "guid", "sku", "pk"):
        return 0.8, f"named '{c.name}'"
    if suf:
        return 0.6, "named like a key"
    if days:
        return 0.5, "the table has one row per day"
    if holds_dates(c):  # any other column is a better key than a time that happens to be different in every row
        return 0.05, "a date that is different in every row"
    return 0.2, "unique, but not named like a key"


def find_primary_keys(db: Database) -> dict[str, list[KeyCandidate]]:
    """Candidate keys per table, best first; the first one is the table's chosen key."""
    out: dict[str, list[KeyCandidate]] = {}
    mark_id_dates(db)
    for t in db.tables:
        cands = []
        declared = t.declared_pk[0] if len(t.declared_pk) == 1 else None
        for c in t.columns:
            eligible = _key_eligible(t, c)
            if not eligible and c.name != declared:
                continue
            clean = _one_per_row(c)
            days = day_table(db, t, c) if clean and holds_dates(c) else None
            ns, why = _pk_name_score(t, c, days)
            score = ns + (0.15 if c.position == 0 else 0.05 if c.position == 1 else 0.0)
            score += 0.05 if c.kind == "integer" else 0.0
            reasons = ["unique and never empty" if clean else "declared, but NOT unique and non-empty in the data",
                       why]
            if c.position == 0:
                reasons.append("first column")
            if t.row_count == 0:
                reasons[0] = "the table is empty"
            kc = KeyCandidate(t.name, c.name, rnd(min(score, 1.0), 3), reasons, declared=(c.name == declared),
                              day_table=days)
            if kc.declared:
                kc.reasons.insert(0, "declared primary key")
                if not clean and t.row_count > 0:  # an empty table breaks no key
                    p = c.profile or {}
                    dup = (p.get("rows", 0) - p.get("nulls", 0)) - p.get("distinct", 0)
                    t.warnings.append(
                        f"Declared primary key {c.name} is not unique and non-empty in the data "
                        f"({p.get('nulls', 0):,} empty, {n_of(dup, 'repeated value')})."
                    )
            cands.append(kc)
        cands.sort(key=lambda k: (not k.declared, -k.score, t.columns.index(t.column(k.column))))
        if cands:
            cands[0].chosen = True
        elif t.row_count > 0 and len(t.declared_pk) <= 1:
            t.warnings.append(NO_KEY_LEFT_WARNING if any(map(_one_per_row, t.columns)) else NO_KEY_WARNING)
        out[t.name] = cands
    return out


# ------------------------------------------------------------------ foreign keys

def _child_eligible(c: Column) -> bool:
    p = c.profile
    if not p or c.kind not in KEY_KINDS or p["rows"] - p["nulls"] == 0:
        return False
    if c.is_text and p["length"] and p["length"]["max"] > MAX_KEY_LENGTH:
        return False
    return True


def _type_match(c: Column, p: Column) -> tuple[float, str]:
    if c.kind == p.kind:
        what = "whole numbers" if c.kind == "integer" else "text"
        if c.db_type == p.db_type:
            return 1.0, f"both hold {what}"
        return 0.8, f"both hold {what}, stored differently"
    return 0.5, "one holds whole numbers, the other text"


def _norm_sql(expr: str) -> str:
    return f"lower(trim({expr}))"


def _zero_sql(expr: str) -> str:
    n = _norm_sql(expr)
    return f"CASE WHEN ltrim({n}, '0') = '' THEN '0' ELSE ltrim({n}, '0') END"


def _resolve_accept(db: Database, keys: dict[str, list[KeyCandidate]], rules) -> list[tuple]:
    """Links accepted in the links file, as (child_table, child_col, parent_table, parent_col, rule text)."""
    out = []
    for r in rules:
        ct, pt = db.find_table(r.child_table), db.find_table(r.parent_table)
        for given, t in ((r.child_table, ct), (r.parent_table, pt)):
            if t is None:
                raise InputError(f"relational-profiler.yml: links.accept '{r.text}': no table named '{given}'. "
                                 f"Tables: {', '.join(x.name for x in db.tables)}")
        cc = _find_column(ct, r.child_column, r.text)
        if r.parent_column is None:
            pc = next((k.column for k in keys.get(pt.name, []) if k.chosen), None)
            if pc is None:
                raise InputError(f"relational-profiler.yml: links.accept '{r.text}': {pt.name} has no single-column "
                                 f"key, so name the column: {r.child_table}.{r.child_column} -> {pt.name}.<column>")
        else:
            pc = _find_column(pt, r.parent_column, r.text)
        out.append((ct.name, cc, pt.name, pc, r.text))
    return out


def _find_column(t: Table, name: str, rule: str) -> str:
    for c in t.columns:
        if c.name == name:
            return c.name
    low = [c.name for c in t.columns if c.name.lower() == name.lower()]
    if len(low) == 1:
        return low[0]
    raise InputError(f"relational-profiler.yml: '{rule}': table {t.name} has no column '{name}'. "
                     f"Columns: {', '.join(c.name for c in t.columns)}")


def find_links(db: Database, keys: dict[str, list[KeyCandidate]], min_score: float = DEFAULT_MIN_SCORE,
               accept=(), reject=(), ignore_column=None, confirm=None) -> list[Link]:
    """Declared links (checked) plus links found from the data, with scores, evidence and a status.

    accept / reject: LinkRule lists from the links file. ignore_column(table, column) -> True leaves a column out
    of link discovery. confirm(child_table, child_col, parent_table, parent_col) -> (found distinct child values or
    None, evidence text or None): for a parent read as a sample, counts the child's values in the parent key on the
    server.
    """
    con = db.con
    tables = {t.name: t for t in db.tables}
    ignored = ignore_column or (lambda t, c: False)

    # Every candidate key (plus single-column declared FK targets) is a possible parent.
    parents: list[tuple[Table, Column]] = []
    seen = set()
    # A column the database declares as a reference to another table is not a key of its own table, even when it
    # happens to be unique (line_events.order_no, part of a two-column foreign key) - unless it is the table's chosen
    # key (a 1:1 table whose key is also a foreign key).
    fk_children = {(fk.child_table, c) for fk in db.declared_fks for c in fk.child_columns}
    for tname, cands in keys.items():
        for k in cands:
            if tables[tname].column(k.column).kind in DATE_KINDS:
                continue  # datekeys.date_links
            if (tname, k.column) in fk_children and not k.chosen:
                continue
            if (tname, k.column) not in seen and not ignored(tname, k.column):
                seen.add((tname, k.column))
                parents.append((tables[tname], tables[tname].column(k.column)))
    # text ids that hold days (day_id 2025-03-14) in a table with one row per day that is no calendar
    daily = {(t, k.column) for t, ks in keys.items() for k in ks
             if holds_dates(tables[t].column(k.column)) and k.day_table != "calendar" and (k.day_table or k.declared)}
    declared = _resolve_declared(db)
    configured = _resolve_accept(db, keys, accept)
    for d in declared + [c[:4] for c in configured]:
        pt = tables[d[2]]
        if (pt.name, d[3]) not in seen:
            seen.add((pt.name, d[3]))
            parents.append((pt, pt.column(d[3])))

    computed: dict[tuple, dict] = {}
    if parents:
        con.execute("CREATE OR REPLACE TEMP TABLE __rp_kv (key_id INTEGER, v VARCHAR)")
        con.execute("CREATE OR REPLACE TEMP TABLE __rp_kn (key_id INTEGER, v VARCHAR)")
        con.execute("CREATE OR REPLACE TEMP TABLE __rp_kz (key_id INTEGER, v VARCHAR)")
        for i, (pt, pc) in enumerate(parents):
            v = f"CAST({qi(pc.name)} AS VARCHAR)"
            src = f"FROM {pt.sql} WHERE {qi(pc.name)} IS NOT NULL"
            con.execute(f"INSERT INTO __rp_kv SELECT DISTINCT {i}, {v} {src}")
            con.execute(f"INSERT INTO __rp_kn SELECT DISTINCT {i}, {_norm_sql(v)} {src} AND trim({v}) <> ''")
            con.execute(f"INSERT INTO __rp_kz SELECT DISTINCT {i}, {_zero_sql(v)} {src} AND trim({v}) <> ''")
        key_distinct = dict(con.execute("SELECT key_id, count(*) FROM __rp_kv GROUP BY key_id").fetchall())
        coded = {i for i, n in con.execute(
            f"SELECT key_id, count(*) FILTER (WHERE NOT regexp_full_match(v, '{CODE_RE}')) FROM __rp_kv "
            f"GROUP BY key_id").fetchall() if n == 0}
        best_key = {t: next((k.column for k in ks if k.chosen), None) for t, ks in keys.items()}
        names_other = [_names_other_table(pt, pc, db) for pt, pc in parents]

        forced = {(c[0], c[1]) for c in configured}
        for ct in db.each_table():
            for cc in ct.columns:
                if (ct.name, cc.name) not in forced and (not _child_eligible(cc) or ignored(ct.name, cc.name)):
                    continue
                v = f"CAST({qi(cc.name)} AS VARCHAR)"
                con.execute(f"CREATE OR REPLACE TEMP TABLE __rp_cv AS SELECT DISTINCT {v} AS v FROM {ct.sql} "
                            f"WHERE {qi(cc.name)} IS NOT NULL")
                exact = dict(con.execute(
                    "SELECT k.key_id, count(*) FROM __rp_cv c JOIN __rp_kv k ON c.v = k.v GROUP BY 1").fetchall())
                norm = dict(con.execute(
                    f"SELECT k.key_id, count(DISTINCT c.v) FROM __rp_cv c JOIN __rp_kn k ON {_norm_sql('c.v')} = k.v "
                    f"GROUP BY 1").fetchall())
                zero = dict(con.execute(
                    f"SELECT k.key_id, count(DISTINCT c.v) FROM __rp_cv c JOIN __rp_kz k ON {_zero_sql('c.v')} = k.v "
                    f"GROUP BY 1").fetchall())
                cd = cc.distinct
                for i, (pt, pc) in enumerate(parents):
                    if pt.name == ct.name and pc.name == cc.name or pc.kind in DATE_KINDS:
                        continue
                    e, nm, z = exact.get(i, 0), norm.get(i, 0), zero.get(i, 0)
                    ns, nreason = name_support(ct.name, cc.name, pt.name, pc.name)
                    if holds_dates(cc) and holds_dates(pc) and (ns < 0.5 or (pt.name, pc.name) in daily):
                        continue  # the same days say nothing: datekeys.date_links
                    if ns == WEAK_TABLE_NAME and cc.kind != "text":
                        ns, nreason = 0.0, "the names give no support"  # units_on_order is a count, not an order
                    other = names_other[i]
                    if other and ns > 0 and normalize(cc.name) != normalize(pc.name):
                        ns, nreason = 0.0, (f"{pt.name}.{pc.name} names table {other}: it is a reference to "
                                            f"{other}, not a key of {pt.name}")
                    pd = key_distinct.get(i, 0)
                    server_note = None
                    if pt.sampled and confirm is not None and (ns >= 0.5 or (cc.kind == "text" and e > 0)):
                        # The parent was read as a sample: most of its keys were never loaded. Ask the server.
                        found, server_note = confirm(ct.name, cc.name, pt.name, pc.name)
                        if found is not None:
                            e, nm, z = found, max(nm, found), max(z, found)
                        pd = max(pd, pt.estimated_rows or 0)
                    if e == 0 and nm == 0 and z == 0 and ns < 0.9:
                        continue
                    natural = (i in coded and (best_key.get(pt.name) == pc.name or ns > 0.4) and pt.name != ct.name
                               and cc.kind == "text" and pc.kind == "text")
                    comp = _score(cc, pt, pc, cd, pd, e, nm, z, ns, nreason, pt.name == ct.name, natural)
                    if server_note:
                        comp["evidence"].insert(1, server_note)
                    comp["parent_ref"] = other
                    computed[(ct.name, cc.name, pt.name, pc.name)] = comp
        for tmp in ("__rp_kv", "__rp_kn", "__rp_kz", "__rp_cv"):
            con.execute(f"DROP TABLE IF EXISTS {tmp}")
    date_links(db, keys, declared + [c[:4] for c in configured], ignored, confirm, computed)

    return _assign_status(keys, declared, computed, min_score, configured, list(reject))


def _names_other_table(pt: Table, pc: Column, db: Database) -> str | None:
    """The other table a parent column is named after (store.address_id -> address), or None. Such a column is
    unique in a small table by chance, but it is a reference, not the table's key (found on Sakila)."""
    stem, suf = split_key_suffix(pc.name)
    if not suf or stem in table_stems(pt.name):
        return None
    for t in db.tables:
        if t.name != pt.name:
            ts = table_stems(t.name)
            if stem in ts or any(stem.endswith("_" + s) for s in ts):
                return t.name
    return None


def _score(cc, pt, pc, cd, pd, e, nm, z, ns, nreason, same_table=False, natural=False) -> dict:
    exact_c = e / cd if cd else 0.0
    norm_c = nm / cd if cd else 0.0
    zero_c = z / cd if cd else 0.0
    overlap = max(exact_c, 0.9 * norm_c, 0.9 * zero_c)
    ts, treason = _type_match(cc, pc)
    cd_eff = cd
    if overlap > exact_c:  # judged on cleaned-up values: count distinct values the same way
        cd_eff = min(cd, cc.profile.get("distinct_after_trim_and_case") or cd)
    r = cd_eff / pd if pd else float("inf")
    ds = 1.0 if r <= 1 else max(0.0, 2.0 - r)
    score = 0.5 * overlap + 0.3 * ns + 0.1 * ts + 0.1 * ds
    avg_len = (cc.profile.get("length") or {}).get("avg") or 0
    distinctive = cc.kind == "text" and cd >= 3 and avg_len >= 3
    keyish = (cc.id_like and not contact_name(cc.name)) or (pc.id_like and not contact_name(pc.name))
    guard = short = None
    same_name = normalize(cc.name) == normalize(pc.name) and not contact_name(cc.name)
    # short codes that nearly all exist in the parent's own key, backed by the name or by many different values
    by_code = natural and exact_c >= (SAME_NAME_MIN_OVERLAP if same_name else CODE_MIN_OVERLAP) and cd >= 2 and (same_name or ns > 0.4 or cd >= CODE_MIN_DISTINCT)
    if by_code:
        score = max(min(score, CAP_VALUES_ONLY), 0.65)
    elif ns < 0.5 and same_table:
        # two columns of one row often hold the same codes (an airport's ident and its GPS code): not a reference
        score = min(score, CAP_NO_NAME)
        guard = ("held back: a link inside one table needs a name that says so, such as parent_id or manager_id; "
                 f"the score is at most {CAP_NO_NAME:.2f}")
        short = "a column of the same table, and the name does not say it is a reference"
    elif ns < 0.5:
        names_say = "names don't match" if ns == 0 else "names match only weakly"
        if cc.kind == "text" and not keyish:
            cap = CAP_NO_NAME
            guard = ("held back: neither column is named like a key or code, and the names do not match. That both hold "
                     f"the same texts (names, cities) is not enough; the score is at most {cap:.2f}")
            short = "shared text values, neither column named like a key"
        elif not distinctive:
            cap = CAP_NO_NAME if ns == 0 else CAP_WEAK_NAME
            what = "whole numbers" if cc.kind == "integer" else "only a few short values"
            guard = (f"held back: the values are {what}, which often match by chance, and the names "
                     f"{'do not match' if ns == 0 else 'match only weakly'}; the score is at most {cap:.2f}")
            if cc.kind == "integer":
                p = {} if cc.personal_data else cc.profile or {}  # the reason is the same whether or not values are masked
                lo, hi = p.get("min"), p.get("max")
                rng = f" {lo}\u2013{hi}" if lo is not None and hi is not None else ""
                short = f"whole numbers{rng}, {names_say}"
            else:
                short = f"only {n_of(cd, 'short value')}, {names_say}"
        else:
            cap = CAP_VALUES_ONLY
        score = min(score, cap)
    evidence = []
    pname = f"{pt.name}.{pc.name}"
    evidence.append(f"{e:,} of {n_of(cd, 'different value')} ({percent(exact_c)}) are found in {pname}")
    if nm > e:
        evidence.append(f"{nm:,} of {cd:,} ({percent(norm_c)}) match after trimming spaces and ignoring upper/lower case")
    if z > max(e, nm):
        evidence.append(f"{z:,} of {cd:,} ({percent(zero_c)}) match after removing leading zeros: one side may have "
                        f"lost its zeros by being read as numbers")
    evidence.append(f"name: {nreason}")
    evidence.append(f"type: {treason}")
    evidence.append(f"{n_of(cd, 'different value')} here, {n_of(pd, 'key')} there")
    if by_code and ns < 0.5:
        found = "a code used as a key" if same_name or ns > 0.4 else "a code used as a key, found from the values only"
        evidence.append(f"{found}: {pname} is its table's key and holds only short codes, and "
                        + ("both columns have the same name" if same_name else
                           f"{cd:,} different codes of this column are in it"))
    elif ns < 0.5 and distinctive and keyish and not same_table:
        evidence.append("found from the values only: they are too special to match by chance, but the names do not say so")
    if guard:
        evidence.append(guard)
    return {
        "score": rnd(score, 3),
        "parts": {"overlap": rnd(overlap, 4), "name": rnd(ns, 3), "type": rnd(ts, 3), "distinct_ratio": rnd(ds, 3)},
        "match": {
            "child_distinct": cd, "parent_distinct": pd, "matched_distinct": e,
            "containment": rnd(exact_c, 4),
            "after_trim_and_case": rnd(norm_c, 4),
            "after_leading_zeros": rnd(zero_c, 4),
        },
        "evidence": evidence,
        "guard": guard,
        "reason": short,
        "overlap": overlap,
        "name": ns,
    }


def _resolve_declared(db: Database) -> list[tuple[str, str, str, str]]:
    """Single-column declared FKs as (child_table, child_col, parent_table, parent_col). Declared keys of more than
    one column are checked by composite.py."""
    out = []
    for fk in db.declared_fks:
        if len(fk.child_columns) != 1:
            continue
        pt = db.find_table(fk.parent_table)
        if pt is None:
            db.warnings.append(
                f"Declared foreign key {fk.child_table}.{fk.child_columns[0]} points to table {fk.parent_table}, "
                f"which does not exist."
            )
            continue
        pcol = fk.parent_columns[0]
        if pcol is None:
            if len(pt.declared_pk) == 1:
                pcol = pt.declared_pk[0]
            else:
                db.warnings.append(
                    f"Declared foreign key {fk.child_table}.{fk.child_columns[0]} -> {pt.name} names no column and "
                    f"{pt.name} has no single-column primary key; not checked."
                )
                continue
        try:
            pt.column(pcol)
            db.table(fk.child_table).column(fk.child_columns[0])
        except KeyError:
            db.warnings.append(f"Declared foreign key {fk.child_table}.{fk.child_columns[0]} -> {pt.name}.{pcol} "
                               f"names a column that does not exist; not checked.")
            continue
        out.append((fk.child_table, fk.child_columns[0], pt.name, pcol))
    return out


def _make_link(key, comp, status) -> Link:
    link = Link(*key, status=status)
    if comp:
        link.score = comp["score"]
        link.parts = comp["parts"]
        link.match = comp["match"]
        link.evidence = list(comp["evidence"])
        link.guard = comp["guard"]
        link.reason = comp.get("reason")
    return link


def _fit_rank(l: Link) -> tuple:
    """Order for the keys a rejected column fits into: full overlap first, then the tightest container (fewest
    parent keys), so sales_rep_id 1..9 lists employees (12 keys) before customers (60) and order lines (505)."""
    m = l.match or {}
    share = max(m.get("containment") or 0, m.get("after_trim_and_case") or 0, m.get("after_leading_zeros") or 0)
    return (-round(share, 4), m.get("parent_distinct") or 0, -((l.parts or {}).get("name") or 0), l.id)


def _assign_status(keys, declared, computed, min_score, configured=(), reject=()) -> list[Link]:
    chosen = {t: next((k.column for k in ks if k.chosen), None) for t, ks in keys.items()}
    links: list[Link] = []
    file_rejected: list[Link] = []

    def rejected_by(key) -> object | None:
        """A reject rule covers the pair of columns in both directions."""
        rev = (key[2], key[3], key[0], key[1])
        return next((r for r in reject if r.matches(*key) or r.matches(*rev)), None)

    kept_declared = []
    for d in declared:
        link = _make_link(d, computed.get(d), "declared")
        link.declared = True
        link.evidence.insert(0, "declared as a foreign key in the database")
        if link.match is None:
            link.evidence.append("no values of this column were found in the parent key")
        rule = rejected_by(d)
        if rule:
            link.status, link.reason = "rejected", "rejected in relational-profiler.yml"
            link.note = f"declared in the database, but rejected in relational-profiler.yml ({rule.text})"
            file_rejected.append(link)
            continue
        kept_declared.append(d)
        links.append(link)
    declared = kept_declared
    for c in configured:
        key = c[:4]
        if key in set(declared):
            continue  # declared already; the file adds nothing
        link = _make_link(key, computed.get(key), "configured")
        link.evidence.insert(0, f"accepted in relational-profiler.yml ({c[4]})")
        if link.guard:
            link.evidence.append("it would have been held back; the links file says it is a link")
        if link.match is None:
            link.evidence.append("no values of this column were found in the parent key")
        links.append(link)
    declared_set = set(declared) | {c[:4] for c in configured}
    declared_children = {(d[0], d[1]) for d in declared_set}
    rejected_declared = {(l.child_table, l.child_column, l.parent_table, l.parent_column) for l in file_rejected}

    by_child: dict[tuple, list] = {}
    by_rule: dict[int, list] = {}
    for key, comp in computed.items():
        if key in declared_set or key in rejected_declared:
            continue
        rule = rejected_by(key)
        if rule:
            by_rule.setdefault(id(rule), []).append((rule, key, comp))
            continue
        by_child.setdefault((key[0], key[1]), []).append((key, comp))
    # each reject rule that took something away is listed once, with its best candidate
    for matches in by_rule.values():
        matches.sort(key=lambda m: -m[2]["score"])
        rule, key, comp = matches[0]
        if comp["score"] < POSSIBLE_FLOOR and not comp["guard"]:
            continue
        link = _make_link(key, comp, "rejected")
        link.reason = "rejected in relational-profiler.yml"
        link.note = (f"rejected in relational-profiler.yml ({rule.text})"
                     + (f"; {len(matches)} possible links left out" if len(matches) > 1 else ""))
        file_rejected.append(link)

    inferred: list[Link] = []
    others: list[Link] = []
    for child, items in by_child.items():
        items.sort(key=lambda kc: (
            -kc[1]["score"],
            chosen.get(kc[0][2]) != kc[0][3],  # the parent's chosen key first
            -kc[1]["overlap"],
            kc[0][2], kc[0][3],
        ))
        best_taken = child in declared_children
        best_id = None
        for key, comp in items:
            s = comp["score"]
            good = s >= min_score and not comp.get("held")
            if good and not best_taken:
                link = _make_link(key, comp, "inferred")
                inferred.append(link)
                best_taken = True
                best_id = link.id
            elif s >= POSSIBLE_FLOOR:
                # Alternatives for a column the database already links are noise (Sakila listed 25), and so are
                # candidates whose values mostly do not fit.
                strong_name = comp["name"] >= 0.9 and chosen.get(key[2]) == key[3]
                if child in declared_children or (comp["overlap"] < POSSIBLE_MIN_OVERLAP and not strong_name):
                    continue
                # a column that already has a link: list only alternatives that are as good as a link, and not
                # columns that are themselves references (customer.store_id -> staff.store_id: found on Sakila)
                if best_taken and (not good or comp.get("parent_ref")):
                    continue
                link = _make_link(key, comp, "possible")
                if comp.get("held"):
                    link.note = "dates are linked by themselves only to a calendar; if this is a link, accept it in relational-profiler.yml"
                elif good:
                    link.note = ("another parent fits this column better: "
                                 + (best_id or "the declared foreign key"))
                else:
                    link.note = f"the score {s:.2f} is under {min_score:.2f} (--min-score)"
                others.append(link)
            elif comp["guard"] and comp["overlap"] >= REJECTED_SHOWN_MIN_OVERLAP:
                link = _make_link(key, comp, "rejected")
                link.note = "it would look like a link if only the values counted"
                others.append(link)

    # Mutual pairs (a 1:1 pair of keys, or a key that happens to be unique on both sides): keep one direction;
    # the other says nothing new and is dropped.
    by_pair = {(l.child_table, l.child_column, l.parent_table, l.parent_column): l for l in inferred + links}
    dropped = set()
    for l in list(inferred):
        rev = by_pair.get((l.parent_table, l.parent_column, l.child_table, l.child_column))
        if rev is None or id(l) in dropped or id(rev) in dropped:
            continue
        if rev.status in ("declared", "configured") or _prefer(rev, l):
            dropped.add(id(l))
    inferred = [l for l in inferred if id(l) not in dropped]

    links.extend(inferred)
    accepted_pairs = {(l.child_table, l.child_column, l.parent_table, l.parent_column) for l in links
                      if l.accepted}
    # the reverse of an accepted link says nothing new (Territories.TerritoryID -> EmployeeTerritories.TerritoryID)
    possible = [l for l in others if l.status == "possible"
                and (l.parent_table, l.parent_column, l.child_table, l.child_column) not in accepted_pairs]
    links.extend(possible)
    # Rejected candidates are listed to show the guard at work: one row per child column, only for columns that
    # have no other link and are not their own table's key, with every key the values fit into (top 3).
    linked_children = {(l.child_table, l.child_column) for l in links}
    by_rejected_child: dict[tuple, list[Link]] = {}
    for l in others:
        k = (l.child_table, l.child_column)
        if l.status != "rejected" or k in linked_children or chosen.get(l.child_table) == l.child_column:
            continue
        by_rejected_child.setdefault(k, []).append(l)
    rejected = []
    for cands in by_rejected_child.values():
        cands.sort(key=_fit_rank)
        best = cands[0]
        best.fits = [{"table": c.parent_table, "column": c.parent_column,
                      "share": max((c.match or {}).get(x) or 0 for x in
                                   ("containment", "after_trim_and_case", "after_leading_zeros")),
                      "parent_keys": (c.match or {}).get("parent_distinct")}
                     for c in cands[:REJECTED_FITS_SHOWN]]
        if len(cands) > 1:
            best.note = (f"the values fit inside {n_of(len(cands), 'key')}; it would look like a link if only the values counted")
        rejected.append(best)
    file_cols = {(l.child_table, l.child_column) for l in file_rejected}
    rejected = [l for l in rejected if (l.child_table, l.child_column) not in file_cols]
    rejected.sort(key=lambda l: (-(l.parts or {}).get("overlap", 0), l.id))
    links.extend(rejected[:REJECTED_SHOWN_MAX])
    links.extend(file_rejected)
    order = {s: i for i, s in enumerate(STATUSES)}
    links.sort(key=lambda l: (order[l.status], l.child_table, l.child_column, l.parent_table, l.parent_column))
    return links


def _prefer(a: Link, b: Link) -> bool:
    """True when link a is the better direction of a mutual pair: the names decide first, then the score."""
    an, bn = (a.parts or {}).get("name", 0), (b.parts or {}).get("name", 0)
    if abs(an - bn) >= 0.15:
        return an > bn
    # event_id in both events and line_events: the column names the table "events", so that is the parent
    a_named, b_named = _names_parent(a), _names_parent(b)
    if a_named != b_named:
        return a_named
    if (a.score or 0) != (b.score or 0):
        return (a.score or 0) > (b.score or 0)
    ac, bc = (a.match or {}).get("containment", 0), (b.match or {}).get("containment", 0)
    if ac != bc:
        return ac > bc
    ad, bd = (a.match or {}).get("child_distinct", 0), (b.match or {}).get("child_distinct", 0)
    if ad != bd:
        return ad < bd
    return a.id < b.id  # a full tie: keep exactly one direction, the same one every run


def _names_parent(l: Link) -> bool:
    """The parent column is named after its own table: events.event_id, not line_events.event_id."""
    stem, suf = split_key_suffix(l.parent_column)
    t = normalize(l.parent_table)
    return bool(suf) and stem in (t, singular(t))


__all__ = ["KeyCandidate", "Link", "find_primary_keys", "find_links", "DEFAULT_MIN_SCORE", "ACCEPTED_STATUSES",
           "NO_KEY_WARNING", "NO_KEY_LEFT_WARNING", "STATUSES", "is_generic"]
