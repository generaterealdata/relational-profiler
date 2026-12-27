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
  number of rows, not with its square. What is quick to see is asked first: does a confirming column agree?
- A pair is the same entity when the names are nearly the same (Jaro-Winkler similarity of 0.92 or more, not more than two letters
  or a fifth of them other ones, and every number in them equal: "Bolt 10mm" is not "Bolt 12mm") AND a confirming column agrees, AND no e-mail, phone,
  national ID or date of birth that both rows hold differs. A matching name alone is never enough: two people may
  share one. Confidence is high when an e-mail, phone, national ID or date of birth agrees, medium when only the
  address does (medium is listed in the report's section, never a finding).
- A name with an initial (J. Smith, John Smith) or without the middle name (Anna Berg, Anna Maria Berg) matches when an e-mail, phone, national
  ID or date of birth agrees; the address is not enough, because a whole family can have it.
  A different e-mail or phone is accepted (people get new ones) only when the name is exactly the same and at least
  two other identity columns agree.
- Of several people in a row (a customer and the salesperson) one is compared: the one the e-mail address belongs to (`_one_person`).
- Companies are compared without Ltd, Inc. and the like. The shops of a chain have one name and often one phone number: in another town or
  street it is another shop.
- A table can name the same person in many rows because it is about something else: sales, appointments, books, the players of each
  season. There, the rows that match differ in what belongs to it: a date, a year, an amount, the link to a product, a title. When
  that is so for half of the pairs or more, the table is not reported, and a note says why (`_other_columns`). In a large table
  a part of the rows says so. A comment, a web address and the like can differ for the same person, too. They only count when people come
  five times or more.
- Pairs are joined into groups (A = B and B = C makes one group of three). The report shows the rows' own keys, how they
  matched, and the values that were compared, so that a person can judge the pair (not with mask_pii or without values).
"""

from __future__ import annotations

import re

from .util import json_value, n_of
from .loader import Column, Database, Table, qi, ql
from .sqltext import free_name, sql_literal, sql_name, sql_table
from .datekeys import holds_dates, is_birth_date
from .names import contact_name, like_a_key, normalize, plain, split_key_suffix, table_stems, without_number
from .pii import DATE_IN_ANY_FORM, NAME_WORDS, SINGLE_NAMES, person_table, plain_words

WINDOW = 5  # rows compared after each row, per sort order
# in any alphabet: all characters but signs and spaces (ranges, because the classes for letters take twice as long to prepare)
LETTERS = r"a-z0-9\x{C0}-\x{1FFF}\x{2C00}-\x{2FFF}\x{3040}-\x{FDFF}\x{FE70}-\x{FEFF}\x{FF10}-\x{10FFFF}"
NAME_SIMILARITY = 0.92
TYPOS = 2  # letters of a name that may be other ones, or two that are swapped; of a long name a fifth of them
BEGINNING, SHORT = 100, 60  # letters of a long text (an article) that say whether it is another one; longer ones are not only written in another way
PAIRS_LOOKED_AT = 20_000  # of the pairs that match, to see what the table is about: a list of sales can have millions
ROWS_LOOKED_AT = 20_000  # and as many rows, or a twentieth of them, are looked at first in a table with five times as many
ADDRESS_SIMILARITY = 0.92
ALIKE = 1 / 3  # of the letters of a text that may be other ones, when it is only written in another way: Hauptstr. 5, Hauptstrasse 5
MAX_GROUPS = 20
MAX_MEMBERS = 10  # rows of a group listed with their values
MAX_KEYS = 1000  # rows of a group that are named
SQL_KEYS = 50  # ...and in the SQL: Oracle takes no more than 1,000 in one list
IN_A_FILE = 100_000  # rows of all groups that are kept for --rows-out
STRONG_KINDS = ("email", "phone", "national_id", "date_of_birth")
EVENT_SHARE = 0.5  # of the pairs that match, the share that differs in an event column before the table is about events
OFTEN = 5  # rows of the same person, on average: a log, messages
NEARLY_ALL = 0.9  # the same for a table called after people: the players of each season
NOT_SEARCHED = "Not searched for duplicates"
COMPANY_WORDS = {"company", "organisation", "organization", "business", "firm", "employer", "vendor", "supplier",
                 "merchant", "account", "client", "customer", "shipper", "carrier", "partner"}
# tables of organisations and of places: a column that is just called name holds theirs
ORGANISATIONS = COMPANY_WORDS | {"agency", "association", "bank", "charity", "contractor", "dealer", "distributor", "enterprise", "foundation", "institute",
                                 "institution", "manufacturer", "producer", "publisher", "reseller", "retailer", "sponsor", "subcontractor", "subsidiary",
                                 "wholesaler"}
PLACES = {"bakery", "branch", "cafe", "cinema", "clinic", "club", "college", "garage", "gym", "hospital", "hostel", "hotel", "kindergarten", "library", "museum",
          "office", "outlet", "pharmacy", "restaurant", "salon", "school", "shop", "store", "theater", "theatre", "university", "venue", "warehouse"}
ANY_TABLE = {"list", "master", "data", "table", "info", "directory", "overview", "record"}  # supplier_master, hotel_list
TOWN = {"city", "town", "village", "suburb", "municipality", "zip", "zipcode", "postcode", "postal", "postalcode"}
# Acme Inc., ACME Incorporated, The Acme Company. A customer can be a company as well, but Maria Sa is a person: the short ones only count for companies
LEGAL_FORMS = "inc|incorporated|ltd|limited|llc|llp|plc|corp|corporation|company|gmbh|mbh|ohg|sarl|srl|aps|oyj|pty|pvt|pte"
SHORT_FORMS = "lp|co|ag|kg|ug|sa|sas|spa|sl|bv|nv|ab|as|asa|oy|a s|s a|b v|n v|s r l|s p a|the|and|und|et|og|och"
# what tells two places or parts of one organisation apart: Hall A and Hall B, Harbour School North and South, Fund I and Fund II
UNITS = "[a-z]|[ivx]+|north|south|east|west|nord|sud|syd|sor|ost|vest|upper|lower|old|new|boys|girls|men|women"

AMOUNTS = {"amount", "amt", "price", "total", "subtotal", "quantity", "qty", "fee", "cost", "charge", "paid", "discount", "tax", "net",
           "gross", "value", "units", "hours", "minutes", "duration", "nights", "guests", "seats"}
SUBJECTS = {"subject", "product", "item", "service", "course", "event", "treatment", "procedure", "room", "seat", "flight",
            "ticket", "order", "invoice", "booking", "reservation", "appointment", "visit"}
PERIODS = {"year", "yr", "season", "month", "quarter", "week", "semester", "term", "edition"}  # as a number: a date is one by its values
# people who dealt with a row, and people whom others go to: the e-mail address or the phone number next to them is hardly theirs
CLERKS = {"salesperson", "salesman", "seller", "cashier", "clerk", "operator", "approver", "supervisor", "manager", "rep", "representative", "agent",
          "owner", "assignee", "assigned", "by"}
HELPERS = {"doctor", "physician", "nurse", "therapist", "teacher", "instructor", "trainer", "coach", "advisor", "adviser", "employee", "driver",
           "courier", "technician"}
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
                 "industry", "household", "legacy", "external", "record", "row", "line", "batch", "file"} | CLERKS
# texts that can say another thing about the same person each time
LOOSE = {"comment", "comments", "note", "notes", "remark", "remarks", "description", "desc", "text", "message", "bio", "biography", "info", "detail",
         "details", "username", "user", "login", "nickname", "nick", "handle", "url", "website", "web", "site", "homepage", "link", "linkedin", "image",
         "photo", "picture", "avatar", "hash", "tag", "tags", "keywords", "interests", "hobbies", "browser", "device", "referrer", "reason", "feedback"}
SAID = {"comment", "comments", "message", "text", "feedback"}  # ...but a table with another one in nearly every row is about these
_NAME_PART = re.compile(rf"(^|_)({'|'.join(sorted(SINGLE_NAMES | {'full_name', 'fullname', 'name'}, key=len, reverse=True))})$")


def _subject(t: Table) -> str:
    """What a row is, by the name of the table: hotel in hotels, partner_hotels, hotel_list and hotels_2025."""
    return next((w for w in reversed(plain(t.name)) if w not in ANY_TABLE), "")


def _about_people(t: Table) -> bool:
    return person_table(t.name) or _subject(t) in ORGANISATIONS


def _other_columns(t: Table, taken: set[str], linked: set[str]) -> tuple[list[Column], list[Column], list[Column]]:
    """(columns that say what happened, when, or for how much; other texts, such as the title of a book; texts that only count when people come
    often), in a table that may only name its people. In a table of people or companies only a year or a season, and what makes up its key: its
    dates and links are about them. taken: the key and the columns that are compared."""
    key = set(t.several.columns) if t.several and t.several.by_values else set()  # a row for each player and season
    events, things, loose = [], [], []
    for c in t.columns:
        words, theirs = set(normalize(c.name).split("_")), c.personal_data and c.personal_data["kind"] != "person_name"
        if c.name in taken or c.distinct < 2 or c.name not in key and (theirs or words & ABOUT_THE_ROW):
            continue
        named = split_key_suffix(c.name)[1] in ("id", "key", "fk", "ref") or len(words) == 1 and like_a_key(normalize(c.name))
        reference = c.name in linked or named and not contact_name(c.name) and not (c.profile or {}).get("unique")
        if c.name in key or words & PERIODS and not words & {"birth", "born"}:
            events.append(c)
        elif _about_people(t):
            continue
        elif (holds_dates(c) and not is_birth_date(c) or c.kind in ("integer", "decimal") and words & AMOUNTS or words & SUBJECTS
                or reference):
            events.append(c)
        elif c.kind == "text" and not c.id_like and (not words & LOOSE or words & SAID and c.distinct >= NEARLY_ALL * t.row_count):
            things.append(c)
        elif c.kind == "text" and not c.id_like and c.non_null >= NEARLY_ALL * t.row_count:
            loose.append(c)
    return events, things, sorted(loose, key=lambda c: -c.distinct)[:2]


def _who(column: str) -> str:
    """Whose name it is: customer in customer_name and customer_first_name, created_by in created_by, nobody in name and last_name."""
    return _NAME_PART.sub("", without_number(column))


def _one_person(t: Table, people: list[Column], others: list[Column]) -> list[Column]:
    """The columns with the name of one person: of a customer and the salesperson the one whose e-mail address or phone number (others) stands
    next to it, then the one the table is about, and last those who only dealt with the row."""
    by_who: dict[str, list[Column]] = {}
    for c in people:
        by_who.setdefault(_who(c.name), []).append(c)
    stems = table_stems(t.name) | {""}

    def order(who: str) -> tuple:
        theirs, words = who and any(normalize(o.name).startswith(who + "_") for o in others), set(who.split("_"))
        return not theirs, who not in stems, 2 if words & CLERKS else 1 if words & HELPERS else 0, by_who[who][0].position
    one = by_who[min(by_who, key=order)] if by_who else []
    return [c for c in one if without_number(c.name) in NAME_WORDS["person_name"]] or one


def _role(t: Table, c: Column) -> str | None:
    f = c.personal_data
    if f and f["kind"] == "secret":
        return None
    if f and f["confidence"] in ("high", "medium"):
        if f["kind"] == "person_name":
            return "person"
        if f["kind"] in STRONG_KINDS or f["kind"] == "address":
            return f["kind"]
    name, subject = without_number(c.name), _subject(t)
    words = set(name.split("_"))
    if c.is_text and not c.id_like and (name in COMPANY_WORDS or "name" in words and words & COMPANY_WORDS
                                        or subject in ORGANISATIONS | PLACES and name in ("name", subject, f"{subject}_name")):
        return "company"
    return None


def _sorted_words(expr: str) -> str:
    return f"array_to_string(list_sort(string_split({expr}, ' ')), ' ')"


def _without(words: str, expr: str) -> str:
    return rf"trim(regexp_replace(regexp_replace({expr}, '\b({words})\b', ' ', 'g'), ' +', ' ', 'g'))"


def _digits(expr: str) -> str:
    """The numbers in a text, never NULL: DuckDB before 1.5 joins an empty list to NULL, and NULL = NULL would drop
    every pair of names without a number, silently."""
    return f"coalesce(array_to_string(regexp_extract_all({expr}, '[0-9]+'), ' '), '')"


ABBREVIATIONS = [("street", "st"), ("avenue", "ave"), ("road", "rd"), ("drive", "dr"), ("boulevard", "blvd"),
                 ("lane", "ln"), ("apartment", "apt"), ("suite", "ste"), ("place", "pl"), ("court", "ct"),
                 ("square", "sq"), ("north", "n"), ("south", "s"), ("east", "e"), ("west", "w")]


def _address(expr: str) -> str:
    out = plain_words(expr, LETTERS)
    for long, short in ABBREVIATIONS:
        out = f"regexp_replace({out}, '\\b{long}\\b', '{short}', 'g')"
    return out


def _another_text(a: str, b: str) -> str:
    """SQL: not just the same, written in another way."""
    return (f"CASE WHEN {a} IS NULL OR {b} IS NULL OR {a} = {b} THEN FALSE WHEN greatest(length({a}), length({b})) > {SHORT} THEN TRUE "
            f"ELSE {_digits(a)} <> {_digits(b)} OR levenshtein({a}, {b}) > {ALIKE:.2f} * greatest(length({a}), length({b})) END")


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
    strong = [(k, c) for k in STRONG_KINDS for c in roles.get(k, [])]
    changeable = [i for i, (k, _) in enumerate(strong) if k in ("email", "phone")]
    addresses = roles.get("address", [])
    people, firms = _one_person(t, roles.get("person") or [], [c for _, c in strong] + addresses), roles.get("company") or []
    subject = _subject(t)
    if (people and firms and (who := _who(people[0].name)) not in table_stems(t.name) and firms[0].distinct >= NEARLY_ALL * firms[0].non_null
            and ("contact" in who.split("_") or subject in ORGANISATIONS | PLACES and not person_table(t.name))):
        people = []  # whom to ask for at a company, or its owner: the rows are the companies, not several people of each
    names = people or firms
    thing = "person" if people else subject if subject in PLACES else "company"
    if not names or not (strong or addresses):
        return None
    con = db.con
    work = f"dup_{t.ident}"
    name_expr = plain_words(" || ' ' || ".join(f"coalesce(CAST({qi(c.name)} AS VARCHAR), '')" for c in names), LETTERS)
    sel = ["row_number() OVER () AS rid",
           f"{qi(key)} AS k" if key else "NULL AS k",
           f"{_nullif_empty(_sorted_words(_without(LEGAL_FORMS if people else f'{LEGAL_FORMS}|{SHORT_FORMS}', name_expr)))} AS nm",
           f"split_part({name_expr}, ' ', 1) AS fw"]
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
    towns = [c for c in t.columns if not people and subject in PLACES and c.name not in cols and c.non_null and set(normalize(c.name).split("_")) & TOWN]
    sel += [f"lower(trim(CAST({qi(c.name)} AS VARCHAR))) AS t{i}" for i, c in enumerate(towns)]
    events, things, loose = _other_columns(t, {key, *cols}, linked)
    more = [c.name for c in events + things + loose]
    sel += [f"left(lower(trim(CAST({qi(c)} AS VARCHAR))), {BEGINNING}) AS e{i}" for i, c in enumerate(more)]
    by_row = key is None or t.shares(key)
    if show and by_row:  # with a key, the few values to show are read at the end
        sel += [f"{qi(c)} AS v{i}" for i, c in enumerate(cols)]
    con.execute(f"CREATE TEMP TABLE {qi(work)} AS SELECT {', '.join(sel)} FROM {t.sql}")
    try:
        con.execute(f"CREATE TEMP TABLE {qi(work + '_n')} AS SELECT *, {_digits('nm')} AS nd, "
                    f"{_digits('ad')} AS add_, regexp_replace(nm, '([{LETTERS}])[{LETTERS}]*', '\\1', 'g') AS ini, "
                    f"coalesce(array_to_string(regexp_extract_all(nm, '\\b({UNITS})\\b'), ' '), '') AS unit, "
                    f"regexp_extract_all(nm, '[{LETTERS}]{{2,}}') AS lw FROM {qi(work)} WHERE nm IS NOT NULL AND strlen(nm) >= 3")  # bytes
        compared = con.execute(f"SELECT count(*) FROM {qi(work + '_n')}").fetchall()[0][0]
        same = [f"(x.s{i} IS NOT NULL AND y.s{i} IS NOT NULL AND x.s{i} = y.s{i})" for i in range(len(strong))]
        clash = [f"(x.s{i} IS NOT NULL AND y.s{i} IS NOT NULL AND x.s{i} <> y.s{i})" for i in range(len(strong))]
        for i, (kind, c) in enumerate(strong):  # 1980-03-12 and 12-Mar-1980 may be the same day
            if kind == "date_of_birth" and c.kind not in ("date", "timestamp"):
                shape = "translate({}.s%d, '012345678', '999999999')" % i
                clash[i] = f"({clash[i]} AND {shape.format('x')} = {shape.format('y')})"
        initial = ("(x.ini = y.ini AND len(x.lw) <> len(y.lw) AND least(len(x.lw), len(y.lw)) >= 1 AND "
                   "(list_has_all(x.lw, y.lw) OR list_has_all(y.lw, x.lw)))")
        # Anna Berg and Anna Maria Berg, Juan Lopez and Juan Lopez Garcia; not Maria Berg and Anna Maria Berg
        longer = ("(x.fw = y.fw AND len(x.lw) <> len(y.lw) AND least(len(x.lw), len(y.lw)) >= 2 AND "
                  "(list_has_all(x.lw, y.lw) OR list_has_all(y.lw, x.lw)))") if people else "FALSE"
        addr_ok = ("(x.ad IS NOT NULL AND y.ad IS NOT NULL AND x.add_ = y.add_ AND "
                   f"jaro_winkler_similarity(x.ad, y.ad) >= {ADDRESS_SIMILARITY})")
        other_house = ("coalesce(x.ad IS NOT NULL AND y.ad IS NOT NULL AND CASE WHEN x.add_ <> '' AND y.add_ <> '' "
                       "THEN NOT list_has_any(string_split(x.add_, ' '), string_split(y.add_, ' ')) "  # no number of the one is in the other
                       f"WHEN x.add_ = y.add_ THEN NOT {addr_ok} ELSE FALSE END, FALSE)")
        others = [] if people else ["(x.unit <> '' AND y.unit <> '' AND x.unit <> y.unit)"]
        if not people and subject in PLACES:
            others += [f"coalesce(x.t{i} <> y.t{i}, FALSE)" for i in range(len(towns))] + ([other_house] if addresses else [])
        strong_any = " OR ".join(same) if same else "FALSE"
        firm = " OR ".join([c for i, c in enumerate(clash) if i not in changeable] + others) or "FALSE"
        soft = " OR ".join(clash[i] for i in changeable) or "FALSE"
        agree = " + ".join(f"CAST({x} AS INTEGER)" for x in same + [f"coalesce({addr_ok}, FALSE)"])
        clash_any = f"({firm}) OR (({soft}) AND NOT (x.nm = y.nm AND {agree} >= 2))"
        alike = f"jaro_winkler_similarity(x.nm, y.nm) >= {NAME_SIMILARITY}"
        differ = [_another_text(f"x.e{i}", f"y.e{i}") if c in things else f"coalesce(x.e{i} <> y.e{i}, FALSE)" for i, c in enumerate(events + things + loose)]
        if addresses and not _about_people(t):  # the houses of one owner
            more.append(addresses[0].name)
            differ.append(other_house)
        needed = ["rid", "nd", "ini", "fw", "nm", *(f"s{i}" for i in range(len(strong))), "ad", "add_"]
        row = f"struct_pack({', '.join(f'{c} := {c}' for c in needed)})"
        after = ", ".join(f"lead(x, {k}) OVER w" for k in range(1, WINDOW + 1))

        def search(some: str = "") -> None:
            """The pairs that are the same person, as the table _p. some: a condition for the rows, to look at a part of them."""
            con.execute(f"CREATE OR REPLACE TEMP TABLE {qi(work + '_c')} (r1 BIGINT, r2 BIGINT)")
            for v in ["nm", *(f"s{i}" for i in range(len(strong))), *["ad"] * bool(addresses)]:
                # Each row and the next WINDOW rows in this sort order: a window function and no join, so linear time. A million people have twenty
                # million such pairs, and next to none of them has anything else in common.
                con.execute(
                    f"INSERT INTO {qi(work + '_c')} SELECT least(x.rid, y.rid), greatest(x.rid, y.rid) FROM (SELECT x, unnest(ys) AS y FROM "
                    f"(SELECT x, [{after}] AS ys FROM (SELECT {row} AS x, {v} AS v, rid FROM {qi(work + '_n')} WHERE {v} IS NOT NULL{some}) "
                    f"WINDOW w AS (ORDER BY v, rid))) WHERE x.nd = y.nd AND CASE WHEN ({strong_any}) OR {addr_ok} "
                    f"THEN x.ini = y.ini OR x.fw = y.fw OR {alike} ELSE FALSE END")
            # The rows are joined by their numbers alone. That the numbers in both names are equal was asked above: to ask it again would let DuckDB
            # join all rows with all others by it first, which are billions of pairs.
            con.execute(
                f"CREATE OR REPLACE TEMP TABLE {qi(work + '_p')} AS WITH c AS (SELECT DISTINCT r1, r2 FROM {qi(work + '_c')}) "
                f"SELECT x.rid AS r1, y.rid AS r2, x.k AS k1, y.k AS k2, x.nm = y.nm AS name_same, "
                f"jaro_winkler_similarity(x.nm, y.nm) AS sim, {'[' + ', '.join(same) + ']' if same else 'CAST([] AS BOOLEAN[])'} AS sames, "
                f"{addr_ok} AS addr, {strong_any} AS strong_hit, {initial} AS by_initial, {longer} AS by_longer "
                f"FROM c JOIN {qi(work + '_n')} x ON x.rid = c.r1 JOIN {qi(work + '_n')} y ON y.rid = c.r2 "
                # an initial with one whole name (J. Smith) needs more than the address; with two (Eva M. Holm) it is a name like any other
                f"WHERE CASE WHEN {initial} THEN ({strong_any}) OR least(len(x.lw), len(y.lw)) > 1 WHEN {longer} THEN ({strong_any}) "
                f"ELSE {alike} AND damerau_levenshtein(x.nm, y.nm) <= greatest({TYPOS}, length(x.nm) // 5) END "
                f"AND NOT ({clash_any}) AND (({strong_any}) OR {addr_ok})")
            con.execute(f"DROP TABLE {qi(work + '_c')}")

        def something_else(parts: int = 1) -> str | None:
            """The note, when the rows are about something else. parts: the pairs are from one of so many parts of the rows."""
            found = con.execute(f"SELECT count(*) FROM {qi(work + '_p')}").fetchall()[0][0]
            if parts > 1 and found < PAIRS_LOOKED_AT // 100:
                return None
            often = found >= (OFTEN - 1) / 2 * compared / parts ** 2  # both rows of a pair must be in the part
            pairs, any_event, *n = con.execute(
                f"SELECT count(*), count(*) FILTER (WHERE {' OR '.join(f'd{i}' for i in range(len(events))) or 'FALSE'}), "
                f"{', '.join(f'count(*) FILTER (WHERE d{i})' for i in range(len(more)))} "
                f"FROM (SELECT {', '.join(f'{x} AS d{i}' for i, x in enumerate(differ))} FROM {qi(work + '_p')} p "
                f"JOIN {qi(work + '_n')} x ON x.rid = p.r1 JOIN {qi(work + '_n')} y ON y.rid = p.r2 "
                f"WHERE hash(p.r1, p.r2) % {max(1, round(found / PAIRS_LOOKED_AT))} = 0)").fetchall()[0]
            told: dict[str, int] = {}
            if any_event >= max(1, (NEARLY_ALL if _about_people(t) else EVENT_SHARE) * pairs) and (pairs >= 3 or not _about_people(t)):
                told = dict(zip(more[:len(events)], n))
            elif pairs:  # the title of a book, which hardly ever comes again; any other text must differ nearly every time
                own = {c: t.column(c).distinct >= NEARLY_ALL * t.column(c).non_null for c in more}
                told = {c: k for c, k in list(zip(more, n))[len(events):] if k >= (EVENT_SHARE if own[c] else NEARLY_ALL) * pairs and (own[c] or pairs >= 3)
                        and (often or c not in {x.name for x in loose})}
                any_event = max(told.values(), default=0)
            return _about_something_else(thing, None if parts > 1 else found, pairs, any_event, told) if told else None

        note = None
        if more and compared >= 5 * ROWS_LOOKED_AT:  # the same customer in each of a million sales: millions of pairs, and a part of the rows shows it
            parts = min(compared // ROWS_LOOKED_AT, 20)
            search(f" AND hash(rid) % {parts} = 0")
            note = something_else(parts)
        if not note:
            search()
            note = something_else() if more else None
        if note:
            t.warnings.append(note)
            return None
        groups, high, keys = _grouped(con, qi(work + "_p"))
        if not groups:
            return None
        show_keys = include_values and key is not None and (t.name, key) not in hidden
        for members in groups.values():
            members.sort(key=lambda r: (_natural(keys[r]), r))
        order = sorted(groups, key=lambda g: (g not in high, -len(groups[g]), [_natural(_key(keys[r])) for r in groups[g]] if show_keys else []))
        top = order[:MAX_GROUPS]
        group_of = {r: g for g in top for r in groups[g]}
        matched = {g: set() for g in top}
        cur = con.execute(f"SELECT DISTINCT r1, name_same, sim, sames, addr, by_initial, by_longer FROM {qi(work + '_p')} WHERE r1 IN (SELECT unnest(?))", [list(group_of)])
        while some := cur.fetchmany(10_000):
            for r1, name_same, sim, sames, addr, by_initial, by_longer in some:
                matched[group_of[r1]].update(
                    ["names the same" if name_same else "names the same but for an initial" if by_initial else
                     "names the same but for a name that only one of them has" if by_longer else f"names nearly the same ({sim:.2f})",
                     *(f"same {strong[i][1].name}" for i, s in enumerate(sames) if s), *["address the same or nearly the same"] * bool(addr)])
        raw = {}
        if show and by_row:
            some = ", ".join(str(r) for g in top for r in groups[g][:MAX_MEMBERS])
            raw = {r[0]: r[1:] for r in con.execute(f"SELECT rid, {', '.join(f'v{i}' for i in range(len(cols)))} "
                                                    f"FROM {qi(work)} WHERE rid IN ({some})").fetchall()}
    finally:
        for x in ("_p", "_n", "_c", ""):
            con.execute(f"DROP TABLE IF EXISTS {qi(work + x)}")
    out_groups = [{"rows": len(groups[g]), "keys": [_key(keys[r]) for r in groups[g][:MAX_KEYS]] if show_keys else [],
                   "matched": sorted(matched[g], key=lambda w: (not w.startswith("names"), w)), "confidence": "high" if g in high else "medium", "values": []}
                  for g in top]
    if show:
        shown = [groups[g][:MAX_MEMBERS] for g in top]
        if not by_row:
            some = [keys[r] for members in shown for r in members]
            by_key = {r[0]: r[1:] for r in con.execute(
                f"SELECT {qi(key)}, {', '.join(qi(c) for c in cols)} FROM {t.sql} WHERE {qi(key)} IN "
                f"({', '.join('?' for _ in some)})", some).fetchall()}
            raw = {r: by_key[keys[r]] for members in shown for r in members}
        for g, members in zip(out_groups, shown):
            g["values"] = [{c: json_value(v) for c, v in zip(cols, raw[r])} for r in members]
    conf = "high" if high else "medium"
    counted = [g for g in order if g in high or not high]
    extra, n = sum(len(groups[g]) - 1 for g in counted), len(counted)
    t.same = []
    for i, g in enumerate(counted, 1):
        if len(t.same) > IN_A_FILE:
            break
        t.same += [(r, i) for r in groups[g]]
    summary = (f"{n_of(n, 'group')} of rows look{'s' if n == 1 else ''} like the same "
               f"{thing} entered more than once ({extra:,} extra "
               f"row{'s' if extra != 1 else ''})")
    evidence = [f"compared {n_of(compared, 'row')} on {', '.join(cols)}",
                "names nearly the same (numbers in them equal) and confirmed by "
                + ("an e-mail, phone, national ID, date of birth or address" if strong else "the address"),
                "no pair with a differing national ID or date of birth is counted; a differing e-mail or phone is "
                "accepted only when the names are the same and two other columns agree"]
    listed = [g for g in out_groups if g["confidence"] == conf]
    return {"id": f"{t.name} duplicates", "table": t.name, "columns": cols, "key": key if show_keys else None,
            "rows_compared": compared, "groups": out_groups, "group_count": len(groups), "high_groups": len(high),
            "duplicate_rows": extra if high else 0, "confidence": conf, "evidence": evidence, "summary": summary,
            "sql": _sql(t, key, listed, n) if show_keys else None}


def _grouped(con, pairs: str) -> tuple[dict[int, list[int]], set[int], dict[int, object]]:
    """The pairs joined into groups (A = B and B = C makes one of three), by union-find: (group -> its rows, the groups that are certain, row -> its key)."""
    parent: dict[int, int] = {}

    def find(a: int) -> int:
        while parent.setdefault(a, a) != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    keys, sure = {}, set()
    cur = con.execute(f"SELECT r1, r2, k1, k2, strong_hit FROM {pairs} ORDER BY r1, r2")
    while some := cur.fetchmany(10_000):
        for r1, r2, k1, k2, strong_hit in some:
            keys[r1], keys[r2] = k1, k2
            a, b = find(r1), find(r2)
            if a != b:
                parent[b] = a
            if strong_hit:
                sure.add(r1)
    groups: dict[int, list[int]] = {}
    for r in keys:
        groups.setdefault(find(r), []).append(r)
    return groups, {find(r) for r in sure}, keys


def _sql(t: Table, key: str, groups: list[dict], all_groups: int) -> str:
    """The rows of these groups, one group after the other, with its number."""
    k, table = sql_name(key), sql_table(t.name)
    some = [", ".join(sql_literal(x) for x in g["keys"][:SQL_KEYS]) for g in groups]
    left_out = [f"the first {len(groups)} of {all_groups:,} groups"] * (len(groups) < all_groups) + [
        f"at most {SQL_KEYS} rows of a group"] * any(g["rows"] > SQL_KEYS for g in groups)
    note = f"-- {', '.join(left_out)}\n" if left_out else ""
    if len(some) == 1:
        return f"{note}SELECT *\nFROM {table}\nWHERE {k} IN ({some[0]})\nORDER BY {k};"
    number = "\n    ".join(f"WHEN {k} IN ({x}) THEN {i}" for i, x in enumerate(some, 1))
    return (f"{note}SELECT CASE\n    {number} END AS {free_name('group_no', t)}, t.*\nFROM {table} t\nWHERE {k} IN ({', '.join(some)})\n"
            f"ORDER BY 1, {k};")


def _about_something_else(who: str, found: int | None, pairs: int, differ: int, columns: dict[str, int]) -> str:
    """The note for a table that was left out: what the pairs differ in, most often first. found: None when only a part of the rows was looked at."""
    most = [c for c, n in sorted(columns.items(), key=lambda x: -x[1]) if n >= 0.2 * differ][:3]
    named = " and ".join([", ".join(most[:-1]), most[-1]] if len(most) > 1 else most)
    of = f"of {n_of(found or pairs, 'pair')} of rows with the same {who}" + (
        " that were looked at," if found is None else f", {pairs:,} were looked at, and" if pairs < found else ",")
    return (f"{NOT_SEARCHED}: {of} {differ:,} {'differs' if differ == 1 else 'differ'} in {named}. So the "
            f"rows are about something a {who} can have several of, such as sales, visits or books, not about a {who} entered twice.")


def _natural(v) -> tuple:
    """Whole numbers in number order (5 before 101), then text."""
    s = str(v)
    return (0, int(s), "") if s.isdigit() else (1, 0, s)


def _key(v):
    return json_value(v)
