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
support (it stays a "possible" link). For whole numbers a name is weak, too, when it can mean something else: how
many there are (orders.items) or a place in a row (seat_number). Distinctive text values (`CUST-0012`, UUIDs, e-mails) contained in another
table's key are real evidence even without name support; their score is capped at 0.75.

The same guards hold for a text column of whole numbers with a few other values in it ("unknown" among customer numbers).

Whole numbers that are far apart, written with leading zeros or days of a calendar do not match by chance (numberkeys.py). A column that says
who (author_id, created_by) means a table of people (roles.py).

A column that is named after its table (customers.customer_id) stays its key when a few of its values are repeated or empty.
Without it, one bad row would hide every link to the table, and with the links every check that follows them. The repeated
values are reported (values.py).

Several tables can fit one column: small numbers are among the keys of every larger table. The one that is called what the column says is the
parent then (items for item_id, and not bundle_items), as long as nearly all rows have a value in it: a few that have none are broken
links, and not a sign that the other table is meant (_first_by_name). A short form that can mean two tables (inv_id) is only a possible link.

Two columns of text with one name, when that is no name of a key or code (category_name, city), are a possible link and no more: when nearly all
values are in the other table, where each is there once. The values that are not there are named (health.py).

Dates are keys too, but link by rules of their own (datekeys.py).

When only a part of a table was read, the whole table is asked for the values, and whether a column is its key at all (whole.py). A column that
is named after its table needs no such proof.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .datekeys import DATE_KINDS, date_links, day_table, holds_dates, is_birth_date, mark_id_dates
from .loader import Column, Database, InputError, Table, in_source, qi, stack
from .names import ENGLISH_KEY_WORDS, KEY_WORDS, NUMBER_SUFFIXES, PERSON_NAME, SHORT_AFTER, SHORT_NAME, UNSURE_ROLES, WEAK_TABLE_NAME, contact_name, \
    counts_rows, has_key_word, id_like_name, is_generic, like_a_key, name_support, name_words, names_key, names_table, normalize, singular, split_for, split_key_suffix, \
    table_stems, whole_names
from .numberkeys import PADDED, NumberKeys
from .parts import likeness, one_name, own_part_first, said_of, same_again
from .roles import Who, another_kind
from .util import n_of, percent, rnd

KEY_KINDS = ("integer", "text")
NO_KEY_WARNING = "No single column is unique and never empty, so this table has no key."
NO_KEY_LEFT_WARNING = ("The columns that are unique and never empty hold amounts, long texts or birth dates, which are not used as "
                       "keys, so this table has no key.")
MAX_KEY_LENGTH = 100  # longer text is free text, not a key
MORE_TO_ASK = 3  # keys of a table that was read in part, when its best one is none
OWN_KEY_ROWS = 20  # a column named after its table is its key all the same when this many rows or more...
OWN_KEY_SPOILED = 0.01  # ...have a value of their own, but for this share (or two rows)
OWN_NUMBERS = 0.9  # so many rows with a value of their own: the column says which row it is, and not what the row is about
NAMED_ROWS = 0.9  # so many rows have a value in the table that is called after the column: it is the parent, although another one fits better
ROWS_LOOKED_AT = 1_000_000  # for that
# So many different values must be in a column before the others are broken links, when it has a value of its own in every row but is not the key of its
# table and is called after something else: customer_addresses.customer_id says who has an address, and the customers are not part of the data.
ALL_BUT_FEW = 0.9
MOST = 0.7  # ...when it can be a second key: employees.badge_no
MOSTLY_WHOLE = 0.9  # so many different values are whole numbers: a column of numbers, whatever else stands in it
WHOLE_NUMBERS = "count(*) FILTER (WHERE regexp_full_match(trim(v), '[+-]?[0-9]+'))"
LEAST_AND_MOST = "min(TRY_CAST(v AS DOUBLE)), max(TRY_CAST(v AS DOUBLE))"
VALUES_AT_ONCE = 1_000_000  # columns are looked up in the keys together as long as they have not more values than this
# a table that keeps more than one state of the same thing: its id repeats for a reason
PLACE_ROWS = 20  # with fewer rows, a column that holds only the first few numbers says nothing
KEEPS_STATES = {"valid", "effective", "version", "revision", "superseded", "history", "hist", "snapshot", "current", "archive", "audit", "log"}
POSSIBLE_FLOOR = 0.35
POSSIBLE_MIN_OVERLAP = 0.5
POSSIBLE_PER_COLUMN = 5  # so many keys are listed for one column; the note of the last one says how many more there are
REJECTED_SHOWN_MIN_OVERLAP = 0.9
REJECTED_SHOWN_MAX = 50
REJECTED_FITS_SHOWN = 3
CAP_NO_NAME = 0.30
CAP_WEAK_NAME = 0.50
CAP_VALUES_ONLY = 0.75
SAME_TEXTS = 0.9  # so many values of a column of names are in a column with the same name, where each is there once: a possible link
SAME_TEXTS_LEAST = 3  # different ones
# Natural keys: a parent's own key that holds short codes (airlines.carrier, airports.faa), found in a child column
# that is not named like a key, or in another column of the same table (courses.prerequisite_code). Names of things
# ("Rock", "Paris") are never codes.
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
    spoiled: dict | None = None  # a key with a few errors: {"values", "rows"} that are repeated, "empty" rows, "copies"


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
    # other parts and versions of the parent table, with the columns of their key, that have some of the values (parts.py)
    other_parts: list[tuple[str, list[str]]] = field(default_factory=list)
    # the values that are nowhere, when the loaded parent table alone does not say it (a sample, other parts): for --orphans-out
    missing: list[str] | None = None
    no_end: list[str] = field(default_factory=list)  # values that say "no end" (9999-12-31), which are not looked for (health.py)
    same_texts: bool = False  # possible only because both columns have one name and nearly the same texts: the note says which are missing (health.py)
    blank: int = 0  # rows with '' or spaces, which are no value: they break no link that the source does not declare (health.py)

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


def _own_in_source(db: Database, t: Table, c: Column) -> bool:
    """A declared key, some of whose values could not be read (a day before the year 1): each row has one of its own in the source."""
    return bool(c.aside) and db.con.execute(f"SELECT count(v) = count(*) AND count(DISTINCT v) = count(*) FROM (SELECT {in_source(c)} AS v FROM {t.every})").fetchall()[0][0]


def mark_keys(db: Database) -> None:
    """customerid holds identifiers, as customer_id does, and so does kundennummer when there is a table kunden."""
    for t in db.tables:
        for c in t.columns:
            if c.kind in KEY_KINDS and not c.id_like:
                name = t.said[c.name]
                c.id_like = id_like_name(c.name) or has_key_word(name) and any(
                    found[1] and found[0] in table_stems(o.name) for o in db.tables if (found := split_for(name, o.name)))


def _pk_name_score(t: Table, c: Column, days: str | None = None) -> tuple[float, str]:
    name = t.said[c.name]
    n = normalize(name)
    if n == "id":
        return 1.0, "named 'id'"
    if names_key(t.name, name) or names_key(t.name, c.name):
        return 1.0, f"named after the table ({c.name})"
    if n in ("code", "key", "uuid", "guid", "sku", "pk") or n in KEY_WORDS - ENGLISH_KEY_WORDS:
        return 0.8, f"named '{c.name}'"
    if split_key_suffix(name)[1] or like_a_key(n):
        return 0.6, "named like a key"
    if days:
        return 0.5, "the table has one row per day"
    if holds_dates(c):  # any other column is a better key than a time that happens to be different in every row
        return 0.05, "a date that is different in every row"
    return 0.2, "unique, but not named like a key"


def _own_key(db: Database, t: Table, c: Column) -> KeyCandidate | None:
    """The table's own id column although a few of its values are repeated or empty: a key with errors in it. Rows that are
    exact copies of others do not count as errors here: they are reported as what they are."""
    p, (named, why) = c.profile, _pk_name_score(t, c)
    if named < 1 or not p or c.kind not in KEY_KINDS or p["rows"] < OWN_KEY_ROWS or _one_per_row(c):
        return None
    if c.is_text and p["length"] and p["length"]["max"] > MAX_KEY_LENGTH:
        return None
    if any(set(normalize(x).split("_")) & KEEPS_STATES for x in (t.name, *(k.name for k in t.columns))):
        return None

    def fine(rows: int, filled: int, distinct: int) -> bool:
        return rows - distinct <= min(max(2, OWN_KEY_SPOILED * rows), 0.05 * rows) and distinct >= OWN_KEY_ROWS / 2

    q, copies = qi(c.name), False
    if not fine(p["rows"], p["rows"] - p["nulls"], p["distinct"]):
        if p["rows"] - p["nulls"] == p["distinct"]:
            return None  # only empty values are in the way, and too many of them
        once = db.con.execute(f"SELECT count(*), count({q}), count(DISTINCT {q}) FROM (SELECT DISTINCT * FROM {t.sql})").fetchall()[0]
        if not fine(*once):
            return None
        copies = True
    values, rows = db.con.execute(f"SELECT count(*), coalesce(sum(n), 0) FROM (SELECT count(*) AS n FROM {t.sql} WHERE {q} IS NOT NULL "
                                  f"GROUP BY {q} HAVING count(*) > 1)").fetchall()[0]
    what = [n_of(values, "repeated value")] * bool(values) + [f"{n_of(p['nulls'], 'row')} without a value"] * bool(p["nulls"])
    return KeyCandidate(t.name, c.name, 1.0, [f"unique but for {' and '.join(what)}", why],
                        spoiled={"values": values, "rows": int(rows), "empty": p["nulls"], "copies": copies})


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
            clean = _one_per_row(c) or c.name == declared and _own_in_source(db, t, c)
            days = day_table(db, t, c) if clean and holds_dates(c) else None
            ns, why = _pk_name_score(t, c, days)
            score = ns + (0.15 if c.position == 0 else 0.05 if c.position == 1 else 0.0)
            score += 0.05 if c.kind == "integer" else 0.0
            reasons = ["declared, but NOT unique and non-empty in the data" if not clean else
                       "unique and never empty" + (" in the rows that were read" if t.sampled and c.name != declared else ""), why]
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
        if not t.declared_pk:  # after a clean column that is named like a key, before the key of another table and what is unique by chance
            own = [k for c in t.columns if (k := _own_key(db, t, c))]
            clean = [k for k in cands if own and _pk_name_score(t, t.column(k.column), k.day_table)[0] >= 0.6
                     and not _names_other_table(t, t.column(k.column), db)]
            cands = clean + own + [k for k in cands if k not in clean] if own else cands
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


# The values of all keys are in __rp_kv. Besides as they are, they are compared without case and outer spaces, and without leading zeros. That
# changes nothing in a key of plain numbers, so these two tables hold only the other keys.
OTHER_WAYS = (("__rp_kn", _norm_sql), ("__rp_kz", _zero_sql))


def _resolve_accept(db: Database, keys: dict[str, list[KeyCandidate]], rules) -> list[tuple]:
    """Links accepted in the links file, as (child_table, child_col, parent_table, parent_col, rule text)."""
    out = []
    for r in rules:
        ct, pt = db.find_table(r.child_table), db.find_table(r.parent_table)
        for given, t in ((r.child_table, ct), (r.parent_table, pt)):
            if t is None:
                raise InputError(f"relational-profiler.yml: links.accept '{r.text}': no table named '{given}'. "
                                 f"Tables: {', '.join(x.name for x in db.tables)}")
        cc = ct.find_column(r.child_column, f"relational-profiler.yml: '{r.text}'").name
        if r.parent_column is None:
            pc = next((k.column for k in keys.get(pt.name, []) if k.chosen), None)
            if pc is None:
                raise InputError(f"relational-profiler.yml: links.accept '{r.text}': {pt.name} has no single-column "
                                 f"key, so name the column: {r.child_table}.{r.child_column} -> {pt.name}.<column>")
        else:
            pc = pt.find_column(r.parent_column, f"relational-profiler.yml: '{r.text}'").name
        out.append((ct.name, cc, pt.name, pc, r.text))
    return out


def find_links(db: Database, keys: dict[str, list[KeyCandidate]], min_score: float = DEFAULT_MIN_SCORE,
               accept=(), reject=(), ignore_column=None, whole=None) -> list[Link]:
    """Declared links (checked) plus links found from the data, with scores, evidence and a status.

    accept / reject: LinkRule lists from the links file. ignore_column(table, column) -> True leaves a column out
    of link discovery. whole: answers for tables of which only a part was read (whole.Whole). A key that turns out to be none is taken out of
    `keys`.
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
        for i, (pt, pc) in enumerate(parents):
            con.execute(f"INSERT INTO __rp_kv SELECT {'' if _all_different(pc) else 'DISTINCT '}{i}, CAST({qi(pc.name)} AS VARCHAR) FROM {pt.sql} "
                        f"WHERE {qi(pc.name)} IS NOT NULL")
        key_distinct, coded, padded, number_keys, bounds = {}, set(), set(), set(), {}
        others: list[set[int]] = [set() for _ in OTHER_WAYS]  # the keys that comparing in another way changes
        changes = ", ".join(f"bool_or({way('v')} <> v OR trim(v) = '')" for _, way in OTHER_WAYS)
        for i, odd, zeros, norm, zero, n, all_, *ends in con.execute(
                f"SELECT key_id, count(*) FILTER (WHERE NOT regexp_full_match(v, '{CODE_RE}')), count(*) FILTER (WHERE regexp_full_match(v, '0[0-9]+')), "
                f"{changes}, {WHOLE_NUMBERS}, count(*), {LEAST_AND_MOST} FROM __rp_kv GROUP BY key_id").fetchall():
            key_distinct[i] = all_
            for some, changed in zip(others, (norm, zero)):
                some |= {i} if changed else set()
            coded |= {i} if odd == 0 else set()
            padded |= {i} if zeros > PADDED * all_ else set()
            number_keys |= {i} if n >= MOSTLY_WHOLE * all_ else set()
            bounds[i] = ends
        for (table, way), some in zip(OTHER_WAYS, others):
            con.execute(f"CREATE OR REPLACE TEMP TABLE {table} AS SELECT DISTINCT key_id, {way('v')} AS v FROM __rp_kv WHERE key_id IN ({_ids(some)}) AND trim(v) <> ''")
        best_key = {t: next((k.column for k in ks if k.chosen), None) for t, ks in keys.items()}
        names_other = [_names_other_table(pt, pc, db) for pt, pc in parents]
        said, by_itself = [pt.said[pc.name] for pt, pc in parents], NumberKeys(con, parents, bounds)
        beside = [_beside_its_key(pt, pc, keys.get(pt.name, [])) for pt, pc in parents]
        forced, wanted = {(c[0], c[1]) for c in configured}, set(declared) | {c[:4] for c in configured}
        # keys for which only the rows that were read speak
        doubtful = {(t.name, k.column) for t in db.tables if t.sampled and whole for k in keys[t.name] if not _surely(t, k)} - {w[2:] for w in wanted}
        repeated: set[tuple[str, str]] = set()
        for ct in db.each_table():
            asked = [cc for cc in ct.columns if (ct.name, cc.name) in forced or (_child_eligible(cc) and not ignored(ct.name, cc.name))]
            for cc, (exact, norm, zero, cd, digits, least, largest) in _found_in_keys(con, ct, asked, parents, others):
                if not cd:
                    continue  # nothing but blanks
                short = ct.said[cc.name]
                numbers = cc.kind == "integer" or (cc.kind == "text" and digits >= MOSTLY_WHOLE * cd)
                own_name, mine = cd >= OWN_NUMBERS * cc.non_null and names_key(ct.name, cc.name), []
                who = None if own_name else Who(db.tables, ct, cc)
                having = [(pt, max(exact.get(i, 0), zero.get(i, 0)) / cd) for i, (pt, pc) in enumerate(parents) if best_key[pt.name] == pc.name] if who else []
                for i, (pt, pc) in enumerate(parents):
                    if pt.name == ct.name and pc.name == cc.name or pc.kind in DATE_KINDS or (pt.name, pc.name) in repeated:
                        continue
                    if normalize(pc.name) == normalize(cc.name) and same_again(ct, pt, pc.name) and (ct.name, cc.name, pt.name, pc.name) not in wanted \
                            and (cc.distinct >= OWN_NUMBERS * cc.non_null or not names_key(pt.name, pc.name)):
                        continue  # the orders of two months, or two versions of a list
                    if names_other[i] and own_name and normalize(pc.name) == normalize(cc.name) and (ct.name, cc.name, pt.name, pc.name) not in wanted:
                        continue  # payments.order_id refers to orders.order_id
                    e, nm, z = exact.get(i, 0), norm.get(i, 0), zero.get(i, 0)
                    ns, nreason = name_support(ct.name, cc.name, pt.name, pc.name)
                    if ns < 1 and (short != cc.name or said[i] != pc.name):  # c_custkey and o_custkey
                        ns, nreason = max((ns, nreason), name_support(ct.name, short, pt.name, said[i]), key=lambda x: x[0])
                    if own_name and numbers and ns > 0 and normalize(cc.name) != normalize(pc.name):
                        ns, nreason = 0.0, f"'{cc.name}' is different in every row of {ct.name} and named after it, so it is that table's own key"
                    if holds_dates(cc) and holds_dates(pc) and (ns < 0.5 or (pt.name, pc.name) in daily):
                        continue  # the same days say nothing: datekeys.date_links
                    if ns == WEAK_TABLE_NAME and (cc.kind != "text" or numbers):
                        ns, nreason = 0.0, "the names give no support"  # units_on_order is a count, not an order
                    person = who.support(pt, pc, ns, having) if who else None
                    ns, nreason = person or (ns, nreason)
                    other = names_other[i]
                    if other and ns > 0 and normalize(cc.name) != normalize(pc.name):
                        ns, nreason = 0.0, (f"{pt.name}.{pc.name} names table {other}: it is a reference to "
                                            f"{other}, not a key of {pt.name}")
                    pd = key_distinct.get(i, 0)
                    unlike = another_kind(db.tables, ct, cc, pc) if pt is ct and ns >= 0.5 else None
                    if ns > 0 and numbers and not person and (less := _other_meaning(
                            ct, cc, pt, pc, max(pd, pt.estimated_rows or 0) if pt.sampled else pd, (least, largest), bounds.get(i), ns, bool(unlike))):
                        ns, nreason = less
                    if unlike and not unlike[0]:
                        ns, nreason = WEAK_TABLE_NAME, unlike[1]
                    server_note, a_key = None, True
                    if pt.sampled and whole is not None and (ns >= 0.5 or (cc.kind == "text" and e > 0)):
                        # The parent was read as a sample: most of its keys were never loaded. Ask the whole table.
                        a_key = (pt.name, pc.name) not in doubtful or whole.is_key(pt.name, [pc.name])
                        if a_key is False:
                            repeated.add((pt.name, pc.name))
                        if not a_key and (a_key is False or best_key[pt.name] != pc.name):
                            continue
                        found, server_note = whole.values(ct.name, cc.name, pt.name, pc.name)
                        if found is not None:
                            e, nm, z = found, max(nm, found), max(z, found)
                        pd = max(pd, pt.estimated_rows or 0)
                        if person and ns == PERSON_NAME and max(e, z) < cd:
                            ns, nreason = who.not_all(pt)
                    if e == 0 and nm == 0 and z == 0 and ns < 0.9:
                        continue
                    by_number = numbers or i in number_keys
                    natural = (i in coded and (best_key.get(pt.name) == pc.name or ns > 0.4) and cc.kind == "text" and pc.kind == "text"
                               and not by_number and (pt is not ct or _codes_of_other_rows(con, ct, cc, pc, e)))
                    if by_number and ns < 0.5 and best_key[pt.name] == pc.name and not (other or own_name or contact_name(cc.name) or contact_name(pc.name)):
                        if i in padded and cc.is_text and normalize(cc.name) == normalize(pc.name) and e >= CODE_MIN_OVERLAP * cd:
                            natural = f"numbers written with leading zeros are codes, and both columns are called '{cc.name}'"
                        elif (proof := by_itself.proof(i, cd, max(e, z))) and (pt is not ct or _codes_of_other_rows(con, ct, cc, pc, e)):
                            natural = proof
                    texts = cc.kind == pc.kind == "text" and not by_number and pt is not ct and normalize(cc.name) == normalize(pc.name) \
                        and cd >= SAME_TEXTS_LEAST and max(e, nm) >= SAME_TEXTS * cd and a_key is True
                    comp = _score(cc, pt, pc, cd, pd, e, nm, z, ns, nreason, pt.name == ct.name, natural, by_number, texts)
                    if server_note:
                        comp["evidence"].insert(1, server_note)
                    comp["parent_ref"] = other
                    if comp["score"] >= min_score and pc.kind == "integer" and by_itself.only_days(i):
                        comp["held"] = True  # as for dates (datekeys.py)
                    elif comp["score"] >= min_score and a_key is None:
                        comp["held"] = f"{pt.name}.{pc.name} is different in every row that was read, but that could not be checked in the whole table"
                    elif comp["score"] >= min_score and (ct.name, cc.name, pt.name, pc.name) not in wanted and (why := _elsewhere(
                            cc, short, pt, pc, comp, *beside[i]) or unlike and (by_number or not _codes_of_other_rows(con, ct, cc, pc, e)) and unlike[1]):
                        comp["held"], comp["elsewhere"] = why, True
                    computed[(ct.name, cc.name, pt.name, pc.name)] = comp
                    if comp["score"] >= min_score and not other:
                        mine.append((_called(ct, cc, pt, ns), pt, pc, comp))
                if len(mine) > 1:
                    _first_by_name(con, ct, cc, numbers, mine)
        for tmp in ("__rp_kv", "__rp_kn", "__rp_kz", "__rp_cv"):
            con.execute(f"DROP TABLE IF EXISTS {tmp}")
        for t in tables.values():
            if none := {c for name, c in repeated if name == t.name}:
                _other_key(keys, t, none, whole)
        computed = {k: comp for k, comp in computed.items() if k[2:] not in repeated}
    date_links(db, keys, declared + [c[:4] for c in configured], ignored, whole, computed)

    return _assign_status(keys, declared, computed, min_score, configured, list(reject), tables)


def _surely(t: Table, k: KeyCandidate) -> bool:
    """The database or the name of the column says that it is the key, and not only the rows that were read."""
    return k.declared or _pk_name_score(t, t.column(k.column))[0] == 1


def _other_key(keys: dict[str, list[KeyCandidate]], t: Table, none: set[str], whole) -> None:
    """Take out columns that are different in every row that was read, but not in the whole table. The next one may be the key, or none is."""
    left = [k for k in keys[t.name] if k.column not in none]
    if not any(k.chosen for k in left):
        for _ in range(MORE_TO_ASK):
            if left and not _surely(t, left[0]) and whole.is_key(t.name, [left[0].column]) is False:
                left = left[1:]
        if left and not _surely(t, left[0]) and whole.is_key(t.name, [left[0].column]) is False:
            left = [k for k in left if _surely(t, k)]
        if left:
            left[0].chosen = True
        else:
            t.warnings.append(NO_KEY_WARNING)
    keys[t.name] = left


def _all_different(c: Column) -> bool:
    """No DISTINCT is needed. With millions of values that takes longer than everything that is done with them."""
    return bool(c.profile and c.profile["unique"])


def _ids(some) -> str:
    return ", ".join(map(str, sorted(some))) or "NULL"


def _found_in_keys(con, ct: Table, cols: list[Column], parents: list[tuple[Table, Column]], others: list[set[int]]):
    """Each column with how many of its different values are in each key (by number): as they are, after trimming and ignoring case,
    and without leading zeros; how many there are, without '' and spaces; how many are whole numbers, and the least and the largest of these. A
    small table is asked about all its columns at once, because planning a query then takes longer than running it."""
    at_once = max(1, VALUES_AT_ONCE // max(1, ct.row_count))
    for i in range(0, len(cols), at_once):
        yield from zip(cols[i:i + at_once], _found_at_once(con, ct, cols[i:i + at_once], parents, others))


def _found_at_once(con, ct: Table, cols: list[Column], parents: list[tuple[Table, Column]], others: list[set[int]]
                   ) -> list[tuple[dict, dict, dict, int, int, float | None, float | None]]:
    one = cols[0] if len(cols) == 1 else None
    own = next((i for i, (t, c) in enumerate(parents) if t is ct and c is one), None)  # a key is not looked up in itself: all of it is there
    filled = "trim(v) <> ''" if any(c.is_text for c in cols) else "v IS NOT NULL"
    different = f"(SELECT i, v FROM {stack([f'CAST({qi(c.name)} AS VARCHAR)' for c in cols], ct.sql)} WHERE {filled})"
    if not one or not _all_different(one):
        con.execute(f"CREATE OR REPLACE TEMP TABLE __rp_cv AS SELECT DISTINCT i, v FROM {different}")
        different = "__rp_cv"
    out, odd = [({}, {}, {}, 0, 0, None, None) for _ in cols], [0] * len(OTHER_WAYS)
    changes = ", ".join(f"count(*) FILTER (WHERE {way('v')} <> v)" for _, way in OTHER_WAYS)
    for i, norm, zero, *more in con.execute(f"SELECT i, {changes}, count(*), {WHOLE_NUMBERS}, {LEAST_AND_MOST} FROM {different} GROUP BY 1").fetchall():
        out[i], odd = ({}, {}, {}, *more), [odd[0] + norm, odd[1] + zero]

    def look_up(way: int, values: str, table: str, but: set[int]) -> None:
        but = but | ({own} if own is not None else set())
        where = f" WHERE k.key_id NOT IN ({_ids(but)})" if but else ""
        for i, key, n in con.execute(f"SELECT c.i, k.key_id, count(*) FROM {values} c JOIN {table} k ON c.v = k.v{where} GROUP BY 1, 2").fetchall():
            out[i][way][key] = out[i][way].get(key, 0) + n

    look_up(0, different, "__rp_kv", set())
    for way, ((table, change), changed) in enumerate(zip(OTHER_WAYS, others), 1):
        for found in out:  # what is found as it is, is found this way in the keys that it does not change
            found[way].update((key, n) for key, n in found[0].items() if key not in changed)
        if changed:
            look_up(way, f"(SELECT i, {change('v')} AS v FROM {different})", table, set())
        if odd[way - 1] and len(changed) < len(parents):  # 007 here, and 7 there
            look_up(way, f"(SELECT i, {change('v')} AS v FROM {different} WHERE {change('v')} <> v)", "__rp_kv", changed)
    if own is not None:
        for way in range(3):
            out[0][way][own] = out[0][3]
    return out


def _called(ct: Table, cc: Column, pt: Table, support: float) -> tuple[float, int]:
    """How well a table is called what the column says, to compare it with others that fit as well: item_id says items and not bundle_items.
    A table that is called after both (product_categories for products.category_id) is meant before categories, unless its rows belong to
    those of the child table, as order_items do to orders."""
    def words(name: str) -> set[str]:
        return {singular(w) for w in normalize(name).split("_")}

    if support == PERSON_NAME:
        return support, 0
    more = words(pt.name) - words(ct.said[cc.name])
    if more and more <= words(ct.name) and not any(names_key(ct.name, c.name) for c in pt.columns):
        return support, 1
    return support, -len(more)


def _first_by_name(con, ct: Table, cc: Column, numbers: bool, found: list) -> None:
    """Several tables have the values of a column. Marks the one that is called what the column says, when nearly all rows have a value in
    it, or, when a short form can mean two of them, both as possible only. found: (_called, table, key, what is known) of each."""
    best = min(found, key=lambda x: (-x[3]["score"], -x[3]["overlap"]))
    for called, pt, pc, comp in sorted(found, key=lambda x: (x[0], x[3]["score"]), reverse=True):
        if called <= best[0]:
            break
        if (comp["overlap"] if pt.sampled else _rows_found(con, ct, cc, pt, pc)) >= NAMED_ROWS:
            best = (called, pt, pc, comp)
            for other in found:
                if other[3] is not comp and other[0] < called:
                    other[3]["farther"] = True
            comp["first"] = True
            break
    called, pt, pc, comp = best
    unsure = called[0] in (SHORT_NAME, SHORT_AFTER, PERSON_NAME)
    for as_well, other, oc, theirs in found if numbers and (unsure or called[1] < 0) else ():
        if as_well != called or other is pt or theirs["overlap"] < comp["overlap"] - 0.02:
            continue
        # two words with one short form; or two tables of one kind (b2b_customers, b2c_customers) that are not the same rows twice
        if not one_name(pt, other) if unsure else not same_again(pt, other, pc.name) \
                and max(pc.distinct, oc.distinct) > 1.1 * min(pc.distinct, oc.distinct):
            comp["held"] = theirs["held"] = f"'{cc.name}' can mean {pt.name} as well as {other.name}, and both have its numbers"


def _rows_found(con, ct: Table, cc: Column, pt: Table, pc: Column) -> float:
    """The share of the rows with a value whose value is a key of the parent, however it is written."""
    v, k = (_zero_sql(f"CAST({qi(c.name)} AS VARCHAR)") for c in (cc, pc))
    rows, some = con.execute(f"SELECT count(*), count(*) FILTER (WHERE v IN (SELECT {k} FROM {pt.sql} WHERE {qi(pc.name)} IS NOT NULL)) FROM "
                             f"(SELECT {v} AS v FROM {ct.sql} WHERE trim(CAST({qi(cc.name)} AS VARCHAR)) <> '' LIMIT {ROWS_LOOKED_AT})").fetchall()[0]
    return some / rows if rows else 0.0


def _codes_of_other_rows(con, t: Table, cc: Column, pc: Column, found: int) -> bool:
    """The column holds the codes of other rows of its table (a course and the one to take before it), and not the code of its own row
    once more: an airport has the same code in several columns."""
    if cc.distinct < CODE_MIN_DISTINCT or found < CODE_MIN_OVERLAP * cc.distinct:
        return False
    own = con.execute(f"SELECT count(*) FROM {t.sql} WHERE {qi(cc.name)} = {qi(pc.name)}").fetchall()[0][0]
    return own <= 0.05 * cc.non_null


def _names_other_table(pt: Table, pc: Column, db: Database) -> str | None:
    """The other table a parent column is named after (store.address_id -> address), or None. Such a column is
    unique in a small table by chance, but it is a reference, not the table's key (found on Sakila)."""
    name = pt.said[pc.name]
    if names_key(pt.name, name) or names_key(pt.name, pc.name):
        return None
    return next((t.name for t in db.tables if t.name != pt.name and names_table(t.name, name)), None)


def _beside_its_key(pt: Table, pc: Column, found: list[KeyCandidate]) -> tuple[str | None, float]:
    """For a column that is different in every row of a table that has another key, and is not called after the table: this key, and how many of the
    values of a column with the same name must be in it."""
    own = next((k.column for k in found if k.chosen and k.column != pc.name and _surely(pt, k)), None) or len(pt.declared_pk) > 1 and f"({', '.join(pt.declared_pk)})"
    words = {w for x in name_words(pt.said[pc.name]) for w in x.split("_")}
    if not own or not words or names_key(pt.name, pt.said[pc.name]) or names_key(pt.name, pc.name):
        return None, 0.0
    about = words & {singular(w) for w in normalize(pt.name).split("_")}  # branch_visits.branch_no
    return own, ALL_BUT_FEW if about or split_key_suffix(pt.said[pc.name])[1] in ("id", "key", "uuid", "guid", "fk") else MOST


def _elsewhere(cc: Column, short: str, pt: Table, pc: Column, comp: dict, own: str | None, least: float) -> str | None:
    """Why the values that are missing say nothing: the column may refer to a table that is not part of the data."""
    if own and comp["overlap"] < least and comp["name"] < 0.85 and normalize(cc.name) == normalize(pc.name):
        return f"the key of {pt.name} is {own}, and not {pc.name}: both columns may refer to a table that is not here"
    if comp["name"] < 0.5 and comp["overlap"] < ALL_BUT_FEW and split_key_suffix(short)[1]:
        return f"'{cc.name}' is not called after {pt.name}, so it may refer to a table that is not here"
    return None


def _other_meaning(ct: Table, cc: Column, pt: Table, pc: Column, keys: int, ends: tuple, their_ends: list | None, support: float, unlike: bool = False
                   ) -> tuple[float, str] | None:
    """What else the name of a column of whole numbers can mean, as (name support, reason); None when it is clear. Small numbers are among
    the keys of any larger table, so for them the name must leave no doubt. ends: the least and the largest of its numbers. unlike: the name can
    speak of something else than the rows of this table (roles.another_kind)."""
    name, (stem, suf), largest = normalize(cc.name), split_key_suffix(cc.name), ends[1]
    if name == normalize(pc.name):
        if support >= 0.9 or not their_ends or None in (*ends, *their_ends):
            return None
        # nothing says what the numbers are of, and both tables count from the same number: each counts its own rows
        both = all(high - low + 1 <= n / OWN_NUMBERS for (low, high), n in ((ends, cc.distinct), (their_ends, keys))) and ends[0] == their_ends[0]
        if both and cc.distinct >= OWN_NUMBERS * cc.non_null and (ends[1] != their_ends[1] or counts_rows(cc.name)):
            return 0.0 if counts_rows(cc.name) else WEAK_TABLE_NAME, f"'{cc.name}' counts 1, 2, 3 in both tables, so its numbers can match by chance"
        if both and counts_rows(cc.name):
            return 0.0, f"'{cc.name}' only says which place a row has, so its numbers can match by chance"
        return None
    own = None if pt is ct else next((c.name for c in pt.columns if normalize(c.name) == name), None)
    if own:
        return 0.0, f"{pt.name} has a column '{own}' of its own, which is not its key"
    last = name.rsplit("_", 1)[-1]
    if not suf and singular(last) != last:
        return 0.0, f"'{cc.name}' can say how many {pt.name} there are"
    if not unlike and (suf and (suf not in NUMBER_SUFFIXES or split_key_suffix(pc.name)[1] in NUMBER_SUFFIXES) or pt is ct and stem not in UNSURE_ROLES):
        return None
    if cc.non_null >= PLACE_ROWS and largest is not None and largest <= keys / 2 and cc.distinct >= largest / 2:
        return WEAK_TABLE_NAME, f"'{cc.name}' holds the first few whole numbers only, so it can be a place in a row as well as a key of {pt.name}"
    return None


def _score(cc, pt, pc, cd, pd, e, nm, z, ns, nreason, same_table=False, natural=False, numbers=False, texts=False) -> dict:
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
    distinctive = cc.kind == "text" and not numbers and cd >= 3 and avg_len >= 3
    keyish = (cc.id_like and not contact_name(cc.name)) or (pc.id_like and not contact_name(pc.name))
    guard = short = held = None
    same_name = normalize(cc.name) == normalize(pc.name) and not contact_name(cc.name)
    # short codes that nearly all exist in the parent's own key, backed by the name or by many different values
    by_code = isinstance(natural, str) or natural and exact_c >= (SAME_NAME_MIN_OVERLAP if same_name else CODE_MIN_OVERLAP) and cd >= 2 and (same_name or ns > 0.4 or cd >= CODE_MIN_DISTINCT)
    if by_code:
        score = max(min(score, CAP_VALUES_ONLY), 0.65)
    elif ns < 0.5 and same_table:
        # two columns of one row often hold the same codes (an airport's ident and its GPS code): not a reference
        score = min(score, CAP_NO_NAME)
        guard = ("held back: a link inside one table needs a name that says so, such as parent_id or manager_id; "
                 f"the score is at most {CAP_NO_NAME:.2f}")
        short = "a column of the same table, and the name does not say it is a reference"
    elif ns < 0.5 and texts and not (distinctive and keyish):
        score = max(POSSIBLE_FLOOR, min(score, CAP_WEAK_NAME))
        held = f"both columns are called '{cc.name}', which is not the name of a key or a code"
        guard = f"held back: {held}; the score is at most {CAP_WEAK_NAME:.2f}"
    elif ns < 0.5:
        names_say = "names don't match" if ns == 0 else "names match only weakly"
        if cc.kind == "text" and not keyish:
            cap = CAP_NO_NAME
            guard = ("held back: neither column is named like a key or code, and the names do not match. That both hold "
                     f"the same texts (names, cities) is not enough; the score is at most {cap:.2f}")
            short = "shared text values, neither column named like a key"
        elif not distinctive:
            cap = CAP_NO_NAME if ns == 0 else CAP_WEAK_NAME
            what = "whole numbers" if numbers else "only a few short values"
            guard = (f"held back: the values are {what}, which often match by chance, and the names "
                     f"{'do not match' if ns == 0 else 'match only weakly'}; the score is at most {cap:.2f}")
            if numbers:
                p = {} if cc.personal_data or cc.kind != "integer" else cc.profile or {}  # the same whether or not values are masked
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
    if isinstance(natural, str):
        evidence.append(natural)
    elif by_code and ns < 0.5:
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
        "held": held,
        "same_texts": bool(held),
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


def under(score: float, least: float) -> str:
    """With a third digit when two are not enough: 0.60 is not under 0.60."""
    digits = 3 if round(score, 2) == round(least, 2) else 2
    return f"score {score:.{digits}f} is under {least:.2f} (--min-score)"


def _make_link(key, comp, status) -> Link:
    link = Link(*key, status=status)
    if comp:
        link.score = comp["score"]
        link.parts = comp["parts"]
        link.match = comp["match"]
        link.evidence = list(comp["evidence"])
        link.guard = comp["guard"]
        link.reason = comp.get("reason")
        link.same_texts = status == "possible" and bool(comp.get("same_texts"))
    return link


def _fit_rank(l: Link) -> tuple:
    """Order for the keys a rejected column fits into: full overlap first, then the tightest container (fewest
    parent keys), so sales_rep_id 1..9 lists employees (12 keys) before customers (60) and order lines (505)."""
    m = l.match or {}
    share = max(m.get("containment") or 0, m.get("after_trim_and_case") or 0, m.get("after_leading_zeros") or 0)
    return (-round(share, 4), m.get("parent_distinct") or 0, -((l.parts or {}).get("name") or 0), l.id)


def _assign_status(keys, declared, computed, min_score, configured=(), reject=(), tables=None) -> list[Link]:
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
            not kc[1].get("first"),
            bool(kc[1].get("elsewhere")),  # what may refer to a table that is not here comes after what refers to one that is
            -kc[1]["score"],
            chosen.get(kc[0][2]) != kc[0][3],  # the parent's chosen key first
            -kc[1]["overlap"],
            kc[0][2], kc[0][3],
        ))
        parts = own_part_first(tables, items, lambda c: c["score"] >= min_score and not c.get("held")) if tables and len(items) > 1 else {}
        shown = set()  # of the parts of one table, one is a link or a possible one
        best_taken = child in declared_children
        best_id = best = parent = None
        listed, more = [], 0
        for key, comp in items:
            s = comp["score"]
            good = s >= min_score and not comp.get("held")
            if parts.get(key) in shown:
                continue
            if good and not best_taken:
                link = _make_link(key, comp, "inferred")
                if key in parts:
                    shown.add(parts[key])
                    link.evidence += _as_good(key, [k for k, c in items if parts.get(k) == parts[key] and k != key and c["score"] >= min_score])
                inferred.append(link)
                best_taken = True
                best_id, best, parent = link.id, comp, key[2:]
            elif s >= POSSIBLE_FLOOR:
                # Alternatives for a column the database already links are noise (Sakila listed 25), and so are
                # candidates whose values mostly do not fit.
                strong_name = comp["name"] >= 0.9 and chosen.get(key[2]) == key[3]
                if child in declared_children or (comp["overlap"] < POSSIBLE_MIN_OVERLAP and not strong_name):
                    continue
                # a column that already has a link: list only alternatives that are as good as a link, and not
                # columns that are themselves references (customer.store_id -> staff.store_id: found on Sakila). When the names
                # say less and no more values are found, there is nothing to choose: order_item_id is in order_items, not in invoice_items.
                # Nor is there when the other one is only a second key of the same table.
                if best_taken and (not good or comp.get("same_texts") or comp.get("parent_ref") or comp.get("farther") or parent and parent[0] == key[2] and chosen.get(key[2]) == parent[1]
                                   or (comp["name"] < best["name"] and comp["overlap"] <= best["overlap"])):
                    continue
                if key in parts:
                    shown.add(parts[key])
                if len(listed) == POSSIBLE_PER_COLUMN:
                    more += 1
                    continue
                link = _make_link(key, comp, "possible")
                if comp.get("held"):
                    link.note = (comp["held"] if isinstance(comp["held"], str) else "dates are linked by themselves only to a calendar") \
                        + "; if this is a link, accept it in relational-profiler.yml"
                elif good:
                    link.note = ("another parent fits this column better: "
                                 + (best_id or "the declared foreign key"))
                else:
                    link.note = f"the {under(s, min_score)}"
                listed.append(link)
            elif comp["guard"] and comp["overlap"] >= REJECTED_SHOWN_MIN_OVERLAP:
                link = _make_link(key, comp, "rejected")
                link.note = "it would look like a link if only the values counted"
                others.append(link)
        if more:
            listed[-1].note += f"; {n_of(more, 'more key')} {'fits' if more == 1 else 'fit'} this column as well"
        others += listed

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
    pairs = {(l.child_table, l.child_column, l.parent_table, l.parent_column): l for l in possible}
    links.extend(l for l in possible if not (l.same_texts and (rev := pairs.get((l.parent_table, l.parent_column, l.child_table, l.child_column))) and _prefer(rev, l)))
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


def _as_good(key: tuple, others: list[tuple]) -> list[str]:
    """What to say when a column fits several parts of one table."""
    if not others:
        return []
    named = likeness(key[0], key[2]) > max(likeness(key[0], o[2]) for o in others)
    return [f"these values are in {said_of([o[2] for o in others])}, too, which {'have' if len(others) > 1 else 'has'} the same columns"
            + (f"; the name of {key[2]} is closest to {key[0]}" if named else "")]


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
    stem, suf = split_for(l.parent_column, l.parent_table, True)
    return bool(suf) and stem in whole_names(l.parent_table)


__all__ = ["KeyCandidate", "Link", "find_primary_keys", "find_links", "DEFAULT_MIN_SCORE", "ACCEPTED_STATUSES",
           "NO_KEY_WARNING", "NO_KEY_LEFT_WARNING", "STATUSES", "is_generic"]
