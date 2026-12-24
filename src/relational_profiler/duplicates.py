"""Possible duplicates: the same person or company entered more than once ("Jon Smith" and "John Smith" with the
same e-mail address). Advisory: nothing fails a run unless `--fail-on duplicates` is given.

Method (our own code, after published record-linkage methods):
- Only tables that hold a name (a person's name, or a company's) and at least one column that can confirm it
  (an e-mail address, a phone number, a national ID, a date of birth or a street address) are searched. These
  identity columns come from the personal-data check (pii.py) and from column names (`company_name`, ...).
- Values are normalised: case, accents, punctuation and spacing do not count; name words are sorted ("Smith,
  John" = "John Smith"); phone numbers keep their last 9 digits; street, avenue, road... are abbreviated.
- Candidate pairs come from the sorted-neighbourhood method (Hernandez and Stolfo, 1995): the rows are sorted by
  each identity column in turn, and each row is compared with the next few rows only, so the work grows with the
  number of rows, not with its square.
- A pair is the same entity when the names are nearly the same (Jaro-Winkler similarity of 0.92 or more, and every
  number in them equal: "Bolt 10mm" is not "Bolt 12mm") AND a confirming column agrees, AND no e-mail, phone,
  national ID or date of birth that both rows hold differs. A matching name alone is never enough: two people may
  share one. Confidence is high when an e-mail, phone, national ID or date of birth agrees, medium when only the
  address does (medium is listed in the report's section, never a finding).
- A name with an initial (J. Smith, John Smith) matches when an e-mail, phone, national ID or date of birth agrees.
  A different e-mail or phone is accepted (people get new ones) only when the name is exactly the same and at least
  two other identity columns agree.
- A table can name the same person in many rows because it is about something else: sales, appointments, enrolments. There,
  the rows that match differ in what belongs to the event: a date, an amount, the link to a product or a course. When
  that is so for half of the pairs or more, the table is not reported, and a note says why (`_event_columns`).
- Pairs are joined into groups (A = B and B = C makes one group of three). The report shows the rows' own keys, how they
  matched, and the values that were compared, so that a person can judge the pair (not with mask_pii or without values).
"""

from __future__ import annotations

from .util import json_value, n_of
from .loader import Column, Database, Table, qi, ql
from .datekeys import holds_dates, is_birth_date
from .names import contact_name, normalize, singular, split_key_suffix, without_number
from .pii import DATE_IN_ANY_FORM, NAME_WORDS, person_table

WINDOW = 5  # rows compared after each row, per sort order
NAME_SIMILARITY = 0.92
ADDRESS_SIMILARITY = 0.92
MAX_GROUPS = 20
MAX_MEMBERS = 10  # rows of a group listed with their values
STRONG_KINDS = ("email", "phone", "national_id", "date_of_birth")
EVENT_SHARE = 0.5  # of the pairs that match, the share that differs in an event column before the table is about events
NOT_SEARCHED = "Not searched for duplicates"
COMPANY_WORDS = {"company", "organisation", "organization", "business", "firm", "employer", "vendor", "supplier",
                 "merchant", "account", "client", "customer", "shipper", "carrier", "partner"}

AMOUNTS = {"amount", "amt", "price", "total", "subtotal", "quantity", "qty", "fee", "cost", "charge", "paid", "discount", "tax", "net",
           "gross", "value", "units", "hours", "minutes", "duration", "nights", "guests", "seats"}
SUBJECTS = {"subject", "product", "item", "service", "course", "event", "treatment", "procedure", "room", "seat", "flight",
            "ticket", "order", "invoice", "booking", "reservation", "appointment", "visit"}
# what is noted about a person or a record, not about an event: created_at, last_order_date, lifetime_value, owner_id
ABOUT_THE_ROW = {"created", "creation", "updated", "update", "modified", "added", "inserted", "imported", "import", "exported", "export",
                 "loaded", "load", "synced", "sync", "changed", "entered", "entry", "extracted", "signup", "signed", "sign", "registered",
                 "registration", "joined", "join", "since", "member", "membership", "enrolled", "subscribed", "subscription",
                 "unsubscribed", "opt", "optin", "consent", "verified", "confirmed", "login", "seen", "active", "activity", "contacted",
                 "contact", "hire", "hired", "expires", "expiry", "valid", "until", "deleted", "first", "last", "latest", "next",
                 "lifetime", "spent", "average", "avg", "credit", "balance", "limit", "loyalty", "score", "count", "number", "preferred",
                 "favorite", "favourite", "level", "tier", "plan", "type", "status", "owner", "assigned", "manager", "rep", "agent",
                 "by", "source", "campaign", "country", "city", "region", "state", "category", "segment", "group", "currency",
                 "language", "company", "organisation", "organization", "account", "team", "department", "branch", "gender",
                 "industry", "household", "legacy", "external", "record", "row", "line", "batch", "file"}


def _event_columns(t: Table, taken: set[str], linked: set[str]) -> list[Column]:
    """Columns that say what happened, when, or for how much, in a table that may only name its people. None in a table of
    people or companies: its dates and links are about them. taken: the key and the columns that are compared."""
    if person_table(t.name) or singular(without_number(t.name).split("_")[-1]) in COMPANY_WORDS:
        return []
    out = []
    for c in t.columns:
        words = set(normalize(c.name).split("_"))
        if c.name in taken or c.personal_data or c.distinct < 2 or words & ABOUT_THE_ROW:
            continue
        reference = c.name in linked or (split_key_suffix(c.name)[1] in ("id", "key", "fk", "ref") and not contact_name(c.name)
                                         and not (c.profile or {}).get("unique"))
        if (holds_dates(c) and not is_birth_date(c) or c.kind in ("integer", "decimal") and words & AMOUNTS or words & SUBJECTS
                or reference):
            out.append(c)
    return out


def _role(t: Table, c: Column) -> str | None:
    f = c.personal_data
    if f and f["kind"] == "secret":
        return None
    if f and f["confidence"] in ("high", "medium"):
        if f["kind"] == "person_name":
            return "person"
        if f["kind"] in STRONG_KINDS or f["kind"] == "address":
            return f["kind"]
    words = set(normalize(c.name).split("_"))
    if c.is_text and not c.id_like and (normalize(c.name) in COMPANY_WORDS or
                                        ("name" in words and words & COMPANY_WORDS)):
        return "company"
    return None


def _norm(expr: str) -> str:
    """Lower case, no accents, punctuation as spaces, single spaces."""
    # letters that strip_accents leaves alone: Wałęsa, Sørensen, Đorđe, Weiß
    plain = f"replace(translate(lower(strip_accents(CAST({expr} AS VARCHAR))), '\u0142\u00f8\u0111\u0131\u00f0', 'lodid'), '\u00df', 'ss')"
    return f"trim(regexp_replace(regexp_replace({plain}, '[^a-z0-9]+', ' ', 'g'), ' +', ' ', 'g'))"


def _sorted_words(expr: str) -> str:
    return f"array_to_string(list_sort(string_split({expr}, ' ')), ' ')"


def _digits(expr: str) -> str:
    """The numbers in a text, never NULL: DuckDB before 1.5 joins an empty list to NULL, and NULL = NULL would drop
    every pair of names without a number, silently."""
    return f"coalesce(array_to_string(regexp_extract_all({expr}, '[0-9]+'), ' '), '')"


ABBREVIATIONS = [("street", "st"), ("avenue", "ave"), ("road", "rd"), ("drive", "dr"), ("boulevard", "blvd"),
                 ("lane", "ln"), ("apartment", "apt"), ("suite", "ste"), ("place", "pl"), ("court", "ct"),
                 ("square", "sq"), ("north", "n"), ("south", "s"), ("east", "e"), ("west", "w")]


def _address(expr: str) -> str:
    out = _norm(expr)
    for long, short in ABBREVIATIONS:
        out = f"regexp_replace({out}, '\\b{long}\\b', '{short}', 'g')"
    return out


def _nullif_empty(expr: str) -> str:
    return f"nullif({expr}, '')"


def find_duplicates(db: Database, child_keys: dict, include_values: bool, hidden: set,
                    ignore: list[str] | None = None, mask_pii: bool = False, links: list | None = None) -> list[dict]:
    """links: the accepted ones tell which columns refer to another table."""
    refs = {(x.child_table, x.child_column) for x in links or [] if x.accepted and not x.composite and x.child_table != x.parent_table}
    skip = {x.lower() for x in ignore or []}
    out = []
    for t in db.tables:
        if t.row_count < 2 or t.name.lower() in skip:
            continue
        r = _table(db, t, child_keys.get(t.name), include_values, hidden, include_values and not mask_pii,
                   {c for x, c in refs if x == t.name})
        if r:
            out.append(r)
    out.sort(key=lambda r: (r["confidence"] != "high", -r["duplicate_rows"], r["table"]))
    return out


def _table(db: Database, t: Table, key: str | None, include_values: bool, hidden: set, show: bool,
           linked: set[str]) -> dict | None:
    roles: dict[str, list[Column]] = {}
    for c in t.columns:
        if c.name == key or c.kind == "empty":
            continue
        role = _role(t, c)
        if role:
            roles.setdefault(role, []).append(c)
    people = roles.get("person") or []  # customer_name before account_manager_name
    names = [c for c in people if without_number(c.name) in NAME_WORDS["person_name"]] or people or roles.get("company") or []
    strong = [(k, c) for k in STRONG_KINDS for c in roles.get(k, [])]
    changeable = [i for i, (k, _) in enumerate(strong) if k in ("email", "phone")]
    addresses = roles.get("address", [])
    if not names or not (strong or addresses):
        return None
    con = db.con
    work = f"dup_{t.ident}"
    name_expr = " || ' ' || ".join(f"coalesce(CAST({qi(c.name)} AS VARCHAR), '')" for c in names)
    sel = ["row_number() OVER () AS rid",
           f"{qi(key)} AS k" if key else "NULL AS k",
           f"{_nullif_empty(_sorted_words(_norm(name_expr)))} AS nm"]
    for i, (kind, c) in enumerate(strong):
        q = qi(c.name)
        if kind == "email":
            e = f"nullif(lower(trim(CAST({q} AS VARCHAR))), '')"
        elif kind == "phone":
            p = f"regexp_replace(CAST({q} AS VARCHAR), '[^0-9]', '', 'g')"
            e = f"CASE WHEN length({p}) >= 7 THEN right({p}, 9) END"
        elif kind == "national_id":
            e = f"nullif(regexp_replace(upper(CAST({q} AS VARCHAR)), '[^A-Z0-9]', '', 'g'), '')"
        elif c.kind in ("date", "timestamp"):
            e = f"CAST({q} AS VARCHAR)"
        else:  # a date of birth that was kept as text or as a number: "not known" and 0000-00-00 are no dates
            v = f"trim(CAST({q} AS VARCHAR))"
            e = (f"CASE WHEN regexp_full_match({v}, {ql(DATE_IN_ANY_FORM)}) AND NOT regexp_matches({v}, '^0000|0000$|^[0/. -]+$') "
                 f"THEN {v} END")
        sel.append(f"{e} AS s{i}")
    addr_expr = " || ' ' || ".join(f"coalesce(CAST({qi(c.name)} AS VARCHAR), '')" for c in addresses)
    sel.append(f"{_nullif_empty(_address(addr_expr))} AS ad" if addresses else "CAST(NULL AS VARCHAR) AS ad")
    cols = list(dict.fromkeys(c.name for c in names + [c for _, c in strong] + addresses))
    events = _event_columns(t, {key, *cols}, linked)
    sel += [f"CAST({qi(c.name)} AS VARCHAR) AS e{i}" for i, c in enumerate(events)]
    if show and key is None:  # with a key, the few values to show are read at the end
        sel += [f"{qi(c)} AS v{i}" for i, c in enumerate(cols)]
    con.execute(f"CREATE TEMP TABLE {qi(work)} AS SELECT {', '.join(sel)} FROM {t.sql}")
    try:
        con.execute(f"CREATE TEMP TABLE {qi(work + '_n')} AS SELECT *, {_digits('nm')} AS nd, "
                    f"{_digits('ad')} AS add_, regexp_replace(nm, '([a-z0-9])[a-z0-9]*', '\\1', 'g') AS ini, "
                    f"regexp_extract_all(nm, '[a-z0-9]{{2,}}') AS lw FROM {qi(work)} WHERE nm IS NOT NULL AND length(nm) >= 3")
        compared = con.execute(f"SELECT count(*) FROM {qi(work + '_n')}").fetchall()[0][0]
        passes = ["nm"] + [f"s{i}" for i in range(len(strong))] + (["ad"] if addresses else [])
        blocks = []
        for v in passes:
            # each row and the next WINDOW rows in this sort order: window functions, no join, so linear time
            nxt = ", ".join(f"lead(rid, {k}) OVER w" for k in range(1, WINDOW + 1))
            blocks.append(
                f"SELECT least(r1, r2) AS r1, greatest(r1, r2) AS r2 FROM (SELECT r1, unnest(nb) AS r2 FROM "
                f"(SELECT rid AS r1, [{nxt}] AS nb FROM {qi(work + '_n')} WHERE {v} IS NOT NULL "
                f"WINDOW w AS (ORDER BY {v}, rid))) WHERE r2 IS NOT NULL")
        same = [f"(x.s{i} IS NOT NULL AND y.s{i} IS NOT NULL AND x.s{i} = y.s{i})" for i in range(len(strong))]
        clash = [f"(x.s{i} IS NOT NULL AND y.s{i} IS NOT NULL AND x.s{i} <> y.s{i})" for i in range(len(strong))]
        for i, (kind, c) in enumerate(strong):  # 1980-03-12 and 12-Mar-1980 may be the same day
            if kind == "date_of_birth" and c.kind not in ("date", "timestamp"):
                shape = "translate({}.s%d, '012345678', '999999999')" % i
                clash[i] = f"({clash[i]} AND {shape.format('x')} = {shape.format('y')})"
        initial = ("(x.ini = y.ini AND len(x.lw) <> len(y.lw) AND least(len(x.lw), len(y.lw)) >= 1 AND "
                   "(list_has_all(x.lw, y.lw) OR list_has_all(y.lw, x.lw)))")
        addr_ok = ("(x.ad IS NOT NULL AND y.ad IS NOT NULL AND x.add_ = y.add_ AND "
                   f"jaro_winkler_similarity(x.ad, y.ad) >= {ADDRESS_SIMILARITY})")
        strong_any = " OR ".join(same) if same else "FALSE"
        firm = " OR ".join(c for i, c in enumerate(clash) if i not in changeable) or "FALSE"
        soft = " OR ".join(clash[i] for i in changeable) or "FALSE"
        agree = " + ".join(f"CAST({x} AS INTEGER)" for x in same + [f"coalesce({addr_ok}, FALSE)"])
        clash_any = f"({firm}) OR (({soft}) AND NOT (x.nm = y.nm AND {agree} >= 2))"
        differ = [f"coalesce(x.e{i} <> y.e{i}, FALSE)" for i in range(len(events))]
        con.execute(
            f"CREATE TEMP TABLE {qi(work + '_p')} AS WITH c AS (SELECT DISTINCT r1, r2 FROM ({' UNION ALL '.join(blocks)})) "
            f"SELECT x.rid AS r1, y.rid AS r2, x.k AS k1, y.k AS k2, x.nm = y.nm AS name_same, "
            f"jaro_winkler_similarity(x.nm, y.nm) AS sim, {'[' + ', '.join(same) + ']' if same else 'CAST([] AS BOOLEAN[])'} AS sames, "
            f"{addr_ok} AS addr, {strong_any} AS strong_hit, {initial} AS by_initial"
            + "".join(f", {x} AS d{i}" for i, x in enumerate(differ)) + " "
            f"FROM c JOIN {qi(work + '_n')} x ON x.rid = c.r1 JOIN {qi(work + '_n')} y ON y.rid = c.r2 "
            f"WHERE (jaro_winkler_similarity(x.nm, y.nm) >= {NAME_SIMILARITY} OR ({initial} AND ({strong_any}))) "
            f"AND x.nd = y.nd AND NOT ({clash_any}) AND (({strong_any}) OR {addr_ok})")
        if events:
            pairs, *n = con.execute(
                f"SELECT count(*), count(*) FILTER (WHERE {' OR '.join(f'd{i}' for i in range(len(events)))}), "
                f"{', '.join(f'count(*) FILTER (WHERE d{i})' for i in range(len(events)))} FROM {qi(work + '_p')}").fetchall()[0]
            if pairs and n[0] >= EVENT_SHARE * pairs:
                t.warnings.append(_about_events("person" if people else "company", pairs, n[0], dict(zip([c.name for c in events], n[1:]))))
                return None
        rows = con.execute(f"SELECT r1, r2, k1, k2, name_same, sim, sames, addr, strong_hit, by_initial FROM {qi(work + '_p')} "
                           f"ORDER BY r1, r2").fetchall()
        raw = {}
        if show and key is None and rows:
            some = ", ".join(str(r) for r in sorted({r for x in rows for r in x[:2]}))
            raw = {r[0]: r[1:] for r in con.execute(f"SELECT rid, {', '.join(f'v{i}' for i in range(len(cols)))} "
                                                    f"FROM {qi(work)} WHERE rid IN ({some})").fetchall()}
    finally:
        con.execute(f"DROP TABLE IF EXISTS {qi(work + '_p')}")
        con.execute(f"DROP TABLE IF EXISTS {qi(work + '_n')}")
        con.execute(f"DROP TABLE IF EXISTS {qi(work)}")
    if not rows:
        return None
    # groups: union-find over the matching pairs
    parent: dict[int, int] = {}

    def find(a: int) -> int:
        while parent.setdefault(a, a) != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    keys, how, high = {}, {}, {}
    for r1, r2, k1, k2, name_same, sim, sames, addr, strong_hit, by_initial in rows:
        keys[r1], keys[r2] = k1, k2
        a, b = find(r1), find(r2)
        if a != b:
            parent[b] = a
        what = ["names the same" if name_same else "names the same but for an initial" if by_initial else
                f"names nearly the same ({sim:.2f})"]
        what += [f"same {strong[i][1].name}" for i, s in enumerate(sames) if s]
        if addr:
            what.append("address the same or nearly the same")
        how[(r1, r2)] = what
        high[(r1, r2)] = bool(strong_hit)
    groups: dict[int, list[int]] = {}
    for rid in keys:
        groups.setdefault(find(rid), []).append(rid)
    show_keys = include_values and key is not None and (t.name, key) not in hidden
    out_groups = []
    for members in groups.values():
        members.sort(key=lambda r: (_natural(keys[r]), r))
        pairs = [p for p in how if p[0] in members]
        conf = "high" if any(high[p] for p in pairs) else "medium"
        reasons = sorted({w for p in pairs for w in how[p]}, key=lambda w: (not w.startswith("names"), w))
        out_groups.append({"rows": len(members), "keys": [_key(keys[r]) for r in members] if show_keys else [],
                           "matched": reasons, "confidence": conf, "values": [], "members": members[:MAX_MEMBERS]})
    out_groups.sort(key=lambda g: (g["confidence"] != "high", -g["rows"], [_natural(k) for k in g["keys"]]))
    if show:
        if key is not None:
            some = [keys[r] for g in out_groups[:MAX_GROUPS] for r in g["members"]]
            by_key = {r[0]: r[1:] for r in con.execute(
                f"SELECT {qi(key)}, {', '.join(qi(c) for c in cols)} FROM {t.sql} WHERE {qi(key)} IN "
                f"({', '.join('?' for _ in some)})", some).fetchall()}
            raw = {r: by_key[keys[r]] for g in out_groups[:MAX_GROUPS] for r in g["members"]}
        for g in out_groups[:MAX_GROUPS]:
            g["values"] = [{c: json_value(v) for c, v in zip(cols, raw[r])} for r in g["members"]]
    for g in out_groups:
        del g["members"]
    high_groups = [g for g in out_groups if g["confidence"] == "high"]
    dup_rows = sum(g["rows"] - 1 for g in high_groups)
    conf = "high" if high_groups else "medium"
    counted = high_groups if high_groups else out_groups
    extra = sum(g["rows"] - 1 for g in counted)
    n = len(counted)
    summary = (f"{n_of(n, 'group')} of rows look{'s' if n == 1 else ''} like the same "
               f"{'person' if roles.get('person') else 'company'} entered more than once ({extra:,} extra "
               f"row{'s' if extra != 1 else ''})")
    evidence = [f"compared {n_of(compared, 'row')} on {', '.join(cols)}",
                "names nearly the same (numbers in them equal) and confirmed by "
                + ("an e-mail, phone, national ID, date of birth or address" if strong else "the address"),
                "no pair with a differing national ID or date of birth is counted; a differing e-mail or phone is "
                "accepted only when the names are the same and two other columns agree"]
    sql = None
    if show_keys:
        listed = [k for g in out_groups[:MAX_GROUPS] for k in g["keys"]]
        from .sqltext import sql_name, sql_table

        lits = ", ".join(str(k) if isinstance(k, (int, float)) else "'" + str(k).replace("'", "''") + "'"
                         for k in listed)
        sql = f"SELECT *\nFROM {sql_table(t.name)}\nWHERE {sql_name(key)} IN ({lits})\nORDER BY {sql_name(key)};"
    return {"id": f"{t.name} duplicates", "table": t.name, "columns": cols, "key": key if show_keys else None,
            "rows_compared": compared, "groups": out_groups[:MAX_GROUPS], "group_count": len(out_groups),
            "duplicate_rows": dup_rows, "confidence": conf, "evidence": evidence, "sql": sql, "summary": summary}


def _about_events(who: str, pairs: int, differ: int, columns: dict[str, int]) -> str:
    """The note for a table that was left out: what the pairs differ in, most often first."""
    most = [c for c, n in sorted(columns.items(), key=lambda x: -x[1]) if n >= 0.2 * differ][:3]
    named = " and ".join([", ".join(most[:-1]), most[-1]] if len(most) > 1 else most)
    return (f"{NOT_SEARCHED}: of {n_of(pairs, 'pair')} of rows with the same {who}, {differ:,} differ in {named}. So the rows are "
            f"about something that happens more than once, such as a sale or a visit, not about a {who} entered twice.")


def _natural(v) -> tuple:
    """Whole numbers in number order (5 before 101), then text."""
    s = str(v)
    return (0, int(s), "") if s.isdigit() else (1, 0, s)


def _key(v):
    return json_value(v)
