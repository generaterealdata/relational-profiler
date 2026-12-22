"""Columns that look like personal data: emails, phones, names, addresses, national IDs, card numbers, IP addresses,
dates of birth. Detected from the column name and the values (a pattern match share over all non-empty values, and
the Luhn check for card numbers).

Being personal data and being hidden are two things. `Database.personal` holds every flagged column: the checks leave
those alone in the same way whatever is shown, so the findings do not depend on it. `Database.hidden` holds the columns
whose values must not appear in any output (top values, min / max, orphan samples, row keys, totals and date rows): the
personal ones with mask_pii or without values, and secrets always.

Secrets are passwords and keys (password, api_key, password_hash). Their column is known by its name alone.

Confidence:
- high: the values match a pattern that is personal on its own (email, card number that passes Luhn, national ID,
  IP address), or match a pattern and the name says so too;
- medium: the values match a weaker pattern (phone, person name, street address) without a name saying so, or the
  name says so and at least half the values match;
- low: the name says so, but the values do not look like it (masked, hashed, empty, or something else).
Emails that all use the reserved example domains (example.com, .test, .invalid, ...) are marked as test data.
"""

from __future__ import annotations

import re

from .loader import Database, qi, ql
from .names import normalize, singular, split_key_suffix

LABELS = {"email": "email address", "phone": "phone number", "person_name": "person's name",
          "address": "street address", "national_id": "national ID number", "card_number": "payment card number",
          "ip_address": "IP address", "date_of_birth": "date of birth", "secret": "password or key"}
PLURALS = {"email": "email addresses", "phone": "phone numbers", "person_name": "people's names",
           "address": "street addresses", "national_id": "national ID numbers", "card_number": "payment card numbers",
           "ip_address": "IP addresses", "date_of_birth": "dates of birth"}
NAME_WORDS = {
    "email": {"email", "e_mail", "mail", "email_address"},
    "phone": {"phone", "telephone", "mobile", "cell", "fax", "tel", "phone_number", "mobile_number"},
    "person_name": {"first_name", "last_name", "full_name", "surname", "given_name", "middle_name", "family_name",
                    "firstname", "lastname", "fullname", "contact_name", "customer_name", "employee_name",
                    "user_name_full", "maiden_name"},
    "address": {"address", "street", "address1", "address2", "address_line1", "address_line2", "street_address",
                "billing_address", "shipping_address", "home_address", "addr"},
    "national_id": {"ssn", "social_security", "social_security_number", "national_id", "national_insurance",
                    "nino", "nin", "tax_id", "tin", "passport", "passport_number", "bsn", "sin", "personnummer",
                    "aadhaar", "id_card", "id_number", "driver_license", "drivers_license", "licence_number"},
    "card_number": {"card_number", "card_no", "cc_number", "credit_card", "credit_card_number", "pan", "card_pan"},
    "ip_address": {"ip", "ip_address", "ipv4", "ipv6", "remote_addr", "remote_ip", "client_ip", "ip_addr"},
    "date_of_birth": {"dob", "birth_date", "birthdate", "date_of_birth", "birthday", "born_on", "born"},
}
PERSON_TABLES = {"customer", "employee", "user", "person", "people", "contact", "member", "patient", "student",
                 "staff", "client", "author", "driver", "owner", "guest", "subscriber", "applicant", "candidate",
                 "teacher", "account_holder", "lead", "visitor", "passenger"}
SINGLE_NAMES = {"first_name", "last_name", "surname", "given_name", "middle_name", "family_name", "firstname",
                "lastname", "maiden_name"}  # one word per value
PATTERNS = {  # DuckDB regular expressions over trim(value)
    "email": r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}",
    "phone": r"\+?[0-9(][0-9 ().\-]{5,18}[0-9]",
    "local_email": r"[^@\s]+@[^@\s.]+",
    "national_id": r"[0-9]{3}-[0-9]{2}-[0-9]{4}|[A-CEGHJ-PR-TW-Za-ceghj-pr-tw-z]{2}[0-9]{6}[A-Da-d]",
    "card_number": r"[0-9][0-9 \-]{11,21}[0-9]",
    "ip_address": r"([0-9]{1,3}\.){3}[0-9]{1,3}|[0-9A-Fa-f]{0,4}(:[0-9A-Fa-f]{0,4}){2,7}",
    "person_name": r"\p{Lu}[\p{L}'\-]+( \p{Lu}[\p{L}'\-]+){1,3}",
    "single_name": r"\p{Lu}[\p{L}'\-]+( \p{Lu}[\p{L}'\-]+)?",
    "mixed": r".*[0-9].*\p{L}.*|.*\p{L}.*[0-9].*",
    "address": r"(?i)[0-9]+[a-z]? [a-z].*\b(street|st|road|rd|avenue|ave|lane|ln|drive|dr|boulevard|blvd|way|"
               r"court|ct|place|pl|square|sq|terrace|close|crescent)\b.*",
}
# the last words of the name: user_password, password_hash and client_secret, but not token_count, secret_santa or
# password_changed_at
SECRET_NAME = re.compile(
    r"(^|_)((password|passwd|pwd|passphrase)[0-9]*(_(hash|hashed|salt|digest|md5|sha1|sha256|encrypted|enc|plain|text))?"
    r"|passwords|hashed_pass|pass_hash|secret(_(hash|value))?|secrets|((api|access|secret|private|encryption|signing)_?key)s?(_hash)?"
    r"|(access|refresh|auth|api|bearer|session)_?tokens?(_hash)?)$")
NOT_SECRET = {"is", "has", "needs", "requires", "require", "no", "show", "allow", "reset", "forgot", "must", "use"}
STRONG = {"email", "card_number", "national_id", "ip_address"}  # a value match alone is high confidence
EXAMPLE_DOMAINS = r"(?i).*@([a-z0-9-]+\.)*(example\.(com|org|net)|[a-z0-9-]+\.(test|example|invalid|localhost))"
MATCH, HALF = 0.9, 0.5


def _name_kinds(column: str) -> set[str]:
    n = normalize(column)
    words = set(n.split("_"))
    out = set()
    for kind, names in NAME_WORDS.items():
        if n in names or any(n.endswith("_" + x) or n.startswith(x + "_") for x in names if "_" in x or len(x) > 3):
            out.add(kind)
        elif kind in ("email", "phone", "ip_address") and words & {x for x in names if "_" not in x}:
            out.add(kind)
    return out


def _person_table(table: str) -> bool:
    t = normalize(table)
    return any(singular(p) in PERSON_TABLES or p in PERSON_TABLES for p in [t, singular(t), t.split("_")[-1]])


def _about_people(t) -> bool:
    """A table of people by its name, or one with another column only people have (an e-mail, a surname...)."""
    return _person_table(t.name) or any(_name_kinds(c.name) - {"address"} for c in t.columns
                                        if normalize(c.name) not in ("full_name", "fullname"))


def is_secret(name: str, kind: str = "text") -> bool:
    """The column is named like a password or a key. A number counts only for passwords: 123456 is one, an access_key
    1, 2, 3 is not."""
    n = normalize(name)
    if not SECRET_NAME.search(n) or n.split("_")[0] in NOT_SECRET or kind in ("boolean", "date", "timestamp", "decimal"):
        return False
    return kind != "integer" or "passw" in n or "pwd" in n


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def detect(db: Database) -> dict[tuple[str, str], dict]:
    """(table, column) -> {kind, label, confidence, reasons, share, test_data} for every flagged column."""
    out: dict[tuple[str, str], dict] = {}
    for t in db.tables:
        text_cols = [c for c in t.columns if c.db_type == "VARCHAR" and c.non_null > 0]
        shares = _shares(db, t, text_cols)
        for c in t.columns:
            if c.non_null == 0:
                continue
            if is_secret(c.name, "text" if c.is_text else c.kind):
                out[(t.name, c.name)] = _flag("secret", "high", [f"the name '{c.name}' says so"], None)
                continue
            by_name = _name_kinds(c.name)
            if normalize(c.name) in ("full_name", "fullname") and not _about_people(t):
                by_name.discard("person_name")  # teams and engines have full names too
            if c.name.lower() == "name" and _person_table(t.name):
                by_name.add("person_name")
            if c.kind in ("date", "timestamp"):
                if "date_of_birth" in by_name:
                    out[(t.name, c.name)] = _flag("date_of_birth", "high",
                                                  [f"the name '{c.name}' says it is a date of birth"], None)
                continue
            if c.db_type != "VARCHAR":
                continue
            s = shares.get(c.name, {})
            found = _judge(db, t, c.name, by_name, s)
            if found:
                out[(t.name, c.name)] = found
    return out


def _shares(db: Database, t, cols) -> dict:
    if not cols:
        return {}
    parts = []
    for i, c in enumerate(cols):
        v = f"trim(CAST({qi(c.name)} AS VARCHAR))"
        parts.append(f"count({qi(c.name)}) AS n{i}")
        for k, rx in PATTERNS.items():
            parts.append(f"count(*) FILTER (WHERE regexp_full_match({v}, {ql(rx)})) AS {k}{i}")
        parts.append(f"count(*) FILTER (WHERE regexp_full_match({v}, {ql(EXAMPLE_DOMAINS)})) AS example{i}")
    row = db.con.execute(f"SELECT {', '.join(parts)} FROM {t.sql}").fetchone()
    width = 2 + len(PATTERNS)
    out = {}
    for i, c in enumerate(cols):
        vals = row[i * width:(i + 1) * width]
        n = vals[0] or 0
        res = {k: (vals[1 + j] / n if n else 0.0) for j, k in enumerate(PATTERNS)}
        res["example"] = vals[-1] / n if n else 0.0
        res["n"] = n
        out[c.name] = res
    return out


def _flag(kind, confidence, reasons, share, test_data=False) -> dict:
    return {"kind": kind, "label": LABELS[kind], "confidence": confidence, "reasons": reasons,
            "share": None if share is None else round(share, 4), "test_data": test_data}


def _judge(db: Database, t, col: str, by_name: set, s: dict) -> dict | None:
    # address_id, customer_email_key: a reference to a row, not the personal data itself
    if split_key_suffix(col)[1] in ("id", "key", "code", "fk", "ref", "uuid", "guid"):
        by_name = by_name & {"national_id", "card_number"}
    best = None
    for kind in ("email", "card_number", "national_id", "ip_address", "phone", "person_name", "address"):
        share = s.get(kind, 0.0)
        named = kind in by_name
        if kind == "email" and named and share < MATCH:
            share += s.get("local_email", 0.0)  # name@intranet: an address without a dot, when the name says e-mail
        if kind == "person_name" and normalize(col) in SINGLE_NAMES:
            share = s.get("single_name", 0.0)  # first_name, last_name: one word per value
        if kind == "address" and named and share < HALF and s.get("mixed", 0.0) >= HALF:
            # free-form addresses (Av. Brigadeiro Faria Lima, 2170): named so, text with numbers: medium at most
            mixed = s["mixed"]
            cand = _flag(kind, "medium", [f"the name '{col}' says so",
                                          f"{mixed * 100:.0f}% of the values are text with numbers, like addresses"],
                         mixed)
            if best is None:
                best = cand
            continue
        if kind == "card_number" and share >= HALF:
            share = share * _luhn_share(db, t, col)
        if kind == "phone" and not named and share >= MATCH:
            share = share if _formatted_phones(db, t, col) else 0.0  # plain numbers are ids, not phones
        if kind == "person_name" and not named:
            share = 0.0  # capitalised words alone are not enough: names of products, cities, ...
        conf = None
        reasons = []
        if share >= MATCH and (named or kind in STRONG):
            conf = "high"
        elif share >= MATCH or (named and share >= HALF):
            conf = "medium"
        if share >= HALF:
            reasons.append(f"{share * 100:.0f}% of the values look like {PLURALS[kind]}")
        if named:
            reasons.append(f"a '{col}' column in a table of people ({t.name})" if normalize(col) == "name"
                           else f"the name '{col}' says so")
        if conf:
            test = kind == "email" and s.get("example", 0.0) >= MATCH
            if test:
                reasons.append("they use reserved example domains (example.com and the like): test data")
            cand = _flag(kind, conf, reasons, share, test)
            if best is None or ("high", "medium").index(conf) < ("high", "medium").index(best["confidence"]):
                best = cand
    if best:
        return best
    for kind in sorted(by_name):  # the name says so, the values do not show it
        if kind != "date_of_birth":
            return _flag(kind, "low", [f"the name '{col}' says so, but the values do not look like "
                                       f"{PLURALS[kind]} (masked, hashed or something else)"], s.get(kind, 0.0))
    return None


def _luhn_share(db: Database, t, col: str) -> float:
    rows = [r[0] for r in db.con.execute(
        f"SELECT DISTINCT regexp_replace(trim(CAST({qi(col)} AS VARCHAR)), '[ \\-]', '', 'g') FROM {t.sql} "
        f"WHERE {qi(col)} IS NOT NULL LIMIT 500").fetchall()]
    digits = [r for r in rows if r and r.isdigit() and 13 <= len(r) <= 19]
    return (sum(1 for d in digits if _luhn(d)) / len(rows)) if rows else 0.0


def _formatted_phones(db: Database, t, col: str) -> bool:
    """Most values carry phone formatting (+, spaces, dashes, brackets) and 7 to 15 digits."""
    n, ok = db.con.execute(
        f"SELECT count(*), count(*) FILTER (WHERE regexp_matches(trim(CAST({qi(col)} AS VARCHAR)), '[ ()+.\\-]') AND "
        f"length(regexp_replace(CAST({qi(col)} AS VARCHAR), '[^0-9]', '', 'g')) BETWEEN 7 AND 15) "
        f"FROM {t.sql} WHERE {qi(col)} IS NOT NULL").fetchone()
    return bool(n) and ok / n >= MATCH


def values_hidden(c, table: str, db: Database) -> str | None:
    """Why the values of a column are not shown: "personal data", "secret", or None when they may be."""
    if (table, c.name) not in db.hidden:
        return None
    return "secret" if c.personal_data and c.personal_data["kind"] == "secret" else "personal data"


def counts(db: Database, flags: dict, include_values: bool) -> dict:
    """The numbers for a summary: columns with personal data, those whose values are shown, and columns with secrets."""
    secret = sum(1 for f in flags.values() if f["kind"] == "secret")
    shown = sum(1 for k, f in flags.items() if include_values and k not in db.hidden)
    return {"personal_data_columns": len(flags) - secret, "personal_data_shown": shown, "secret_columns": secret}


def scrub_profiles(db: Database) -> None:
    """Take the values of hidden columns out of their profiles: top values, min / max, histograms, averages."""
    for table, col in db.hidden:
        c = db.table(table).column(col)
        p = c.profile or {}
        p["top_values"] = []
        p["min"] = p["max"] = None
        p["histogram"] = None
        p["mean"] = None
