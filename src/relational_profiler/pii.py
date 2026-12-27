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
  name says so and at least half the values match (a date of birth: a tenth of them, in any form);
- low: the name says so, but the values do not look like it (masked, hashed, empty, or something else).

Digits with dashes, dots or spaces are phone numbers only when the column is named like one, or when nearly every value
is written the way only phone numbers are (`_written_as_phones`): order numbers, ISBNs, ZIP+4 and dates look the same
otherwise. A column named after a person (doctor_name, `_names_a_person`; patient, `_called_a_person`) counts only when its values
look like names. A column with any other name counts when nearly all of its values look like full names and many of them have a first name
in them that is known (firstnames.py): a buyer, a created_by, a Kunde.
Emails that all use the reserved example domains (example.com, .test, .invalid, ...) are marked as test data.
"""

from __future__ import annotations

import re
from itertools import groupby

from .firstnames import FIRST_NAMES
from .loader import Database, qi, ql, some_rows, stack
from .names import PHONE_NAMES, normalize, singular, split_key_suffix, without_number

LABELS = {"email": "email address", "phone": "phone number", "person_name": "person's name",
          "address": "street address", "national_id": "national ID number", "card_number": "payment card number",
          "ip_address": "IP address", "date_of_birth": "date of birth", "secret": "password or key"}
PLURALS = {"email": "email addresses", "phone": "phone numbers", "person_name": "people's names",
           "address": "street addresses", "national_id": "national ID numbers", "card_number": "payment card numbers",
           "ip_address": "IP addresses", "date_of_birth": "dates of birth"}
NAME_WORDS = {
    "email": {"email", "e_mail", "mail", "email_address"},
    "phone": {"phone", "telephone", "mobile", "cell", "fax", "tel", "phone_number", "mobile_number"} | PHONE_NAMES,
    "person_name": {"first_name", "last_name", "full_name", "surname", "given_name", "middle_name", "family_name",
                    "firstname", "lastname", "fullname", "contact_name", "customer_name", "employee_name",
                    "user_name_full", "maiden_name", "forename", "vorname", "nachname", "prenom", "apellido", "apellidos", "cognome", "sobrenome",
                    "voornaam", "achternaam"},
    "address": {"address", "street", "address1", "address2", "address_line1", "address_line2", "street_address",
                "billing_address", "shipping_address", "home_address", "addr"},
    "national_id": {"ssn", "social_security", "social_security_number", "national_id", "national_insurance",
                    "nino", "nin", "tax_id", "tin", "passport", "passport_number", "bsn", "sin", "personnummer",
                    "aadhaar", "id_card", "id_number", "driver_license", "drivers_license", "licence_number"},
    "card_number": {"card_number", "card_no", "cc_number", "credit_card", "credit_card_number", "pan", "card_pan"},
    "ip_address": {"ip", "ip_address", "ipv4", "ipv6", "remote_addr", "remote_ip", "client_ip", "ip_addr"},
    "date_of_birth": {"dob", "birth_date", "birthdate", "date_of_birth", "dateofbirth", "birthday", "birth_day", "bday", "born_on",
                      "born", "birth", "birth_dt", "date_birth", "geburtsdatum", "fecha_nacimiento", "date_naissance",
                      "data_nascimento"},
}
# phone_type, email_verified: the last word says that the column tells something about the thing, and does not hold it.
ABOUT_IT = {"type", "kind", "status", "state", "flag", "verified", "confirmed", "valid", "validated", "count", "domain", "provider", "carrier", "model",
            "brand", "consent", "preference", "preferred", "optin", "optout", "in", "out", "country", "format", "label", "category", "sent", "opened",
            "bounced", "enabled", "disabled", "allowed", "score", "quality", "source", "length", "template", "campaign", "subject", "version"}
# These name a phone number only when the values are written like one: a contact number can also count contacts.
MAYBE_PHONE = {"contact", "contact_no", "contact_number", "contact_num", "contact_nr", "contactno", "contactnumber", "emergency_contact",
               "mob", "mob_no", "mobno", "ph", "ph_no", "phno", "phn", "sms", "sms_number", "hotline", "helpline"}
PERSON_TABLES = {"customer", "employee", "user", "person", "people", "contact", "member", "patient", "student",
                 "staff", "client", "author", "driver", "owner", "guest", "subscriber", "applicant", "candidate",
                 "teacher", "account_holder", "lead", "visitor", "passenger"}
# words for people that also name other things (an agent can be software, a tenant a company): the values must agree
MORE_PEOPLE = {"doctor", "physician", "nurse", "instructor", "manager", "agent", "tenant", "player", "participant",
               "recipient", "sender"}
# <word>_name with one word per value (Alice): enough only for words that never name a company or a program
ONLY_PEOPLE = {"person", "patient", "student", "teacher", "doctor", "physician", "nurse", "employee", "passenger", "guest",
               "author", "applicant", "candidate", "visitor", "instructor", "participant"}
# These words alone (patient, attending_doctor) are enough when nearly all of many different values are written like full names. Not the ones
# that are often teams, countries, companies or programs: guest, visitor, participant, applicant, client, agent, driver.
ALONE = {"person", "patient", "student", "teacher", "doctor", "physician", "nurse", "employee", "passenger", "author", "instructor", "manager",
         "customer", "member", "contact", "salesperson", "cashier"}
MANY_NAMES = 10
SOME_KNOWN, MANY_KNOWN = 0.05, 0.25  # the share of values with a usual first name: where the column is called after people, and anywhere else
VALUES_LOOKED_AT = 200_000  # for these first names, in one query
ROWS_TESTED = 1_000_000  # rows of a table whose values are tested against the patterns: the rest of a hundred million says nothing new
READ_TOGETHER = 1_000_000  # values of several tables that are read in one query
PLACE_WORDS = ("san", "santa", "santo", "sant", "saint", "sainte", "st", "ste", "sao", "sankt", "sint", "fort", "port", "mount", "mt", "lake", "new")  # San Diego
# What a column holds that is called so has a name as well, and it can be the one of a person (Hugo Boss, George Washington): such a column is never
# taken for names of people because of its values.
THINGS = {"city", "town", "place", "location", "country", "nation", "state", "region", "province", "district", "county", "village", "municipality", "island",
          "street", "road", "address", "destination", "origin", "school", "university", "college", "hospital", "church", "building", "room", "venue", "stadium",
          "station", "airport", "park", "team", "club", "party", "band", "company", "firm", "organisation", "organization", "institution", "employer", "business",
          "supplier", "vendor", "brand", "manufacturer", "maker", "make", "model", "product", "item", "article", "service", "title", "album", "song", "track",
          "movie", "film", "book", "game", "event", "award", "prize", "project", "program", "category", "group", "type", "status", "department", "position", "job",
          "file", "ship", "vessel", "boat", "horse", "animal", "pet", "dog", "cat", "storm", "species", "character", "store", "shop", "restaurant", "hotel"}
SINGLE_NAMES = {"first_name", "last_name", "surname", "given_name", "middle_name", "family_name", "firstname",
                "lastname", "maiden_name", "forename", "vorname", "nachname", "prenom", "apellido", "apellidos", "cognome", "sobrenome", "voornaam",
                "achternaam"}  # one word per value
PATTERNS = {  # DuckDB regular expressions over trim(value)
    "email": r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}",
    "phone": r"\+?[0-9(][0-9 ().\-]{5,18}[0-9]",
    "local_email": r"[^@\s]+@[^@\s.]+",
    "national_id": r"[0-9]{3}-[0-9]{2}-[0-9]{4}|[A-CEGHJ-PR-TW-Za-ceghj-pr-tw-z]{2}[0-9]{6}[A-Da-d]",
    "card_number": r"[0-9][0-9 \-]{11,21}[0-9]",
    # IPv6: eight groups, or shortened with ::; so that a time (10:30:00) or a hardware address is not one
    "ip_address": r"([0-9]{1,3}\.){3}[0-9]{1,3}|([0-9A-Fa-f]{1,4}:){7}[0-9A-Fa-f]{1,4}|[0-9A-Fa-f:]*::[0-9A-Fa-f:.]*",
    # Ada Lovelace, Dr. Ada K. Lovelace, Ludwig van Beethoven, Lovelace, Ada; and names in scripts without capitals
    "person_name": r"((Dr|Mr|Mrs|Ms|Miss|Mx|Prof|Sir|Dame|Rev)\.? )*\p{Lu}[\p{L}'’\-]+,?"
                   r"( (\p{Lu}\.?|\p{Lu}[\p{L}'’\-]+|van|von|der|den|de|da|di|del|dos|du|la|le|bin|binti|al|el|ten|ter)){0,4}"
                   r" (\p{Lu}[\p{L}'’\-]+)(,? (Jr|Sr|II|III|MD|PhD)\.?)?|[\p{Lo}\p{M}]{2,}([ ·・][\p{Lo}\p{M}]+){0,4}",
    # words that companies, teams and programs have in their names
    "company": r"(?i).*\b(inc|ltd|llc|llp|plc|corp|corporation|gmbh|ag|kg|bv|nv|sa|srl|spa|oy|ab|as|co|company|group|holdings?|"
               r"bank|services?|solutions|systems|software|technolog(y|ies)|partners|associates|industries|agency|school|"
               r"university|hospital|clinic|team|department|dept|unit|office|bot|driver|server|desk|support|system|admin|"
               r"account|test|user|plan|tier|member)\b.*",
    "single_name": r"\p{Lu}[\p{L}'\-]+( \p{Lu}[\p{L}'\-]+)?",
    "any_case": r"[\p{L}\p{M}][\p{L}\p{M}'’.\-]*,?( [\p{L}\p{M}][\p{L}\p{M}'’.\-]*,?){0,5}",  # anna garcia, for names of people only
    "mixed": r".*[0-9].*\p{L}.*|.*\p{L}.*[0-9].*",
    "address": r"(?i)[0-9]+[a-z]? [a-z].*\b(street|st|road|rd|avenue|ave|lane|ln|drive|dr|boulevard|blvd|way|"
               r"court|ct|place|pl|square|sq|terrace|close|crescent)\b.*",
}
FOR_PEOPLE = {"person_name", "company", "single_name", "any_case", "mixed"}  # these count only for a column that is named after people or an address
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
FEW = 0.1  # a column named like a date of birth is one when at least this share of its values are dates
_YEAR, _DAY, _SEP, _MONTH = "(1[89]|20)[0-9]{2}", "([0-2]?[0-9]|3[01])", "[-/. ]+", r"\p{L}{3,10}\.?"
# A date in any form, valid or not (0000-00-00, 03/04/80, 12-Mar-1980, March 12, 1980, 19800312, 12031980): only for columns
# named like a date of birth.
DATE_IN_ANY_FORM = "|".join((
    f"[0-9]{{4}}{_SEP}[0-9]{{1,2}}({_SEP}[0-9]{{1,2}})?([T ].*)?", f"[0-9]{{1,2}}{_SEP}[0-9]{{1,2}}{_SEP}([0-9]{{4}}|[0-9]{{2}})([T ,].*)?",
    f"{_DAY}(st|nd|rd|th)?[-/. ]*{_MONTH}[-/., ]*([0-9]{{4}}|[0-9]{{2}})([T ].*)?", f"[0-9]{{4}}{_SEP}{_MONTH}{_SEP}[0-9]{{1,2}}([T ].*)?",
    rf"(\p{{L}}+,? )?{_MONTH}[-/ ]*[0-9]{{1,2}}(st|nd|rd|th)?[-/, ]+([0-9]{{4}}|[0-9]{{2}})([T ].*)?",
    f"{_YEAR}[01][0-9][0-3][0-9]", f"[0-3]?[0-9][0-3][0-9]{_YEAR}", "[0-9]{2}(0[1-9]|1[0-2])[0-3][0-9]", "0{6,8}"))


def _name_kinds(column: str) -> set[str]:
    out = set()
    for n in {normalize(column), without_number(column)}:  # phone1, email_2 and address1 are named like phone, email and address
        words = set(n.split("_"))
        for kind, names in NAME_WORDS.items():
            if n in names or any(n.endswith("_" + x) or n.startswith(x + "_") for x in names if "_" in x or len(x) > 3):
                out.add(kind)
            elif kind in ("email", "phone", "ip_address") and words & {x for x in names if "_" not in x}:
                out.add(kind)
            elif kind == "date_of_birth" and "dob" in words:
                out.add(kind)
    return out


def _named_exactly(column: str, names: set) -> bool:
    """The name ends with one of these (home_phone_no, phone2), so the column holds the thing itself, not a count of it."""
    n = without_number(column)
    n = re.sub(r"_(no|nr|num|number)$", "", n) if n not in names else n
    return n in names or any(n.endswith("_" + x) for x in names)


def _person_table(table: str, words: set = PERSON_TABLES) -> bool:
    t = re.sub(r"(?<=[^0-9_])(_?[0-9]+)+$", "", normalize(table))  # contacts_2025
    return any(singular(p) in words or p in words for p in [t, singular(t), t.split("_")[-1]])


def _names_a_person(column: str, words: set) -> bool:
    """patient_name, attending_doctor_name, account_holder_name; not product_name, team_name or file_name."""
    n = without_number(column)
    who = n[:-5] if n.endswith("_name") else ""
    return bool(who) and (who in words or any(who.endswith("_" + w) for w in words))


def _called_a_person(column: str) -> bool:
    """patient, attending_doctor, sales_manager."""
    n = without_number(column)
    return n in ALONE or n.rsplit("_", 1)[-1] in ALONE


def person_table(table: str) -> bool:
    """A table of people by its name: customers, app_users, doctors."""
    return _person_table(table, PERSON_TABLES | MORE_PEOPLE)


def _full_names(c, s: dict, called_so: bool) -> bool:
    """Nearly all of many different values are written like a first and a last name, and many have a first name that is known: Costa Rica and Blue
    Ocean are written like names as well. called_so: the column is called after people, so a few will do, and none are needed where the names
    are not in Latin letters."""
    enough = SOME_KNOWN * s.get("latin", 0.0) if called_so else MANY_KNOWN
    return c.distinct >= MANY_NAMES and s.get("person_name", 0.0) >= MATCH and s.get("company", 0.0) < 0.05 and s.get("known", 0.0) >= enough


def _of_things(column: str) -> bool:
    """city, birth_place, team_name; not team_leader."""
    return singular(re.sub(r"_(name|title)s?$", "", without_number(column)).rsplit("_", 1)[-1]) in THINGS


def _people_by_value(t, c, s: dict) -> bool:
    """The column is named after people (doctor_name, doctor; or name, in a table of doctors) and its values are such names."""
    column = c.name
    if (_called_a_person(column) or without_number(column) == "name" and person_table(t.name)) and _full_names(c, s, True):
        return True
    named = _names_a_person(column, PERSON_TABLES | MORE_PEOPLE)
    if not named and not (without_number(column) == "name" and _person_table(t.name, MORE_PEOPLE)):
        return False
    if s.get("company", 0.0) >= 0.1:
        return False
    return s.get("person_name", 0.0) >= HALF or (_names_a_person(column, ONLY_PEOPLE) and s.get("any_case", 0.0) >= MATCH)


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
    texts = [(t, c) for t in db.tables for c in t.columns if c.db_type == "VARCHAR" and c.non_null > 0]
    known = _first_names(db, texts)
    shares = _shares(db, texts, known)
    for t in db.tables:
        for c in t.columns:
            if c.non_null == 0:
                continue
            if is_secret(c.name, "text" if c.is_text else c.kind):
                out[(t.name, c.name)] = _flag("secret", "high", [f"the name '{c.name}' says so"], None)
                continue
            by_name = _name_kinds(c.name)
            if without_number(c.name) in ("full_name", "fullname") and not _about_people(t):
                by_name.discard("person_name")  # teams and engines have full names too
            if without_number(c.name) == "name" and _person_table(t.name):
                by_name.add("person_name")
            if c.kind in ("date", "timestamp"):
                if "date_of_birth" in by_name:
                    out[(t.name, c.name)] = _flag("date_of_birth", "high",
                                                  [f"the name '{c.name}' says it is a date of birth"], None)
                continue
            if "date_of_birth" in by_name:
                share = _share_like(db, t, c, DATE_IN_ANY_FORM)
                if share >= FEW:
                    out[(t.name, c.name)] = _flag("date_of_birth", "high" if share >= MATCH else "medium", [
                        f"{share * 100:.0f}% of the values are written like dates", f"the name '{c.name}' says it is a date of birth"], share)
                    continue
            if _named_exactly(c.name, MAYBE_PHONE) and _phones_by_value(db, t, c):
                by_name.add("phone")
            if c.db_type != "VARCHAR":  # a phone number that was stored as a number: 9876543210
                if c.kind in ("integer", "decimal") and _named_exactly(c.name, NAME_WORDS["phone"] | MAYBE_PHONE) \
                        and _phones_by_value(db, t, c):
                    out[(t.name, c.name)] = _flag("phone", "high", ["the values are numbers as long as phone numbers",
                                                                    f"the name '{c.name}' says so"], None)
                continue
            s = {**shares.get((t.name, c.name), {}), **known.get((t.name, c.name), {})}
            if "person_name" not in by_name and _people_by_value(t, c, s):
                by_name.add("person_name")
            found = _judge(db, t, c, by_name, s)
            if found:
                out[(t.name, c.name)] = found
                c.full_names = found["kind"] == "person_name" and s.get("person_name", 0.0) >= MATCH
    return out


def _as_written(c) -> str:
    """The values as text; whole numbers stored as decimals (19800312.0) without their .0."""
    q = qi(c.name)
    return f"trim(CAST({f'TRY_CAST({q} AS HUGEINT)' if c.kind == 'decimal' and not c.is_text else q} AS VARCHAR))"


def _share_like(db: Database, t, c, rx: str) -> float:
    n, like = db.con.execute(f"SELECT count(v), count(*) FILTER (WHERE regexp_full_match(v, {ql(rx)})) FROM (SELECT {_as_written(c)} AS v "
                             f"FROM {t.sql}) WHERE v <> ''").fetchall()[0]
    return like / n if n else 0.0


def _phones_by_value(db: Database, t, c) -> bool:
    """For a name that alone does not settle it: nearly every value has as many digits as a phone number and is written like
    one. Plain digits must not be a running number, and 2025-48213 is not a phone number."""
    phone = f"regexp_full_match(v, {ql(PATTERNS['phone'])}) AND length(regexp_replace(v, '[^0-9]', '', 'g')) <= 15"
    n, written, plain, different, low, high = db.con.execute(
        f"SELECT count(v), count(*) FILTER (WHERE {phone} AND NOT regexp_matches(v, '^((19|20)[0-9]{{2}}[-. /]|[0-9]+$)')), "
        f"count(*) FILTER (WHERE regexp_full_match(v, '[0-9]{{8,15}}')), count(DISTINCT v) FILTER (WHERE regexp_full_match(v, '[0-9]{{8,15}}')), "
        f"min(TRY_CAST(v AS HUGEINT)), max(TRY_CAST(v AS HUGEINT)) FROM (SELECT {_as_written(c)} AS v FROM {t.sql}) WHERE v <> ''").fetchall()[0]
    if plain and (different < 2 or high - low < 10 * different):
        plain = 0
    return bool(n) and (written + plain) / n >= MATCH


def _speaks_of_people(t, column: str) -> bool:
    """The name can be the one of a column with names of people or addresses."""
    return (bool(_name_kinds(column) & {"person_name", "address"}) or _names_a_person(column, PERSON_TABLES | MORE_PEOPLE)
            or _called_a_person(column) or without_number(column) == "name" and (person_table(t.name) or _about_people(t)))


def plain_words(expr: str, letters: str = "a-z0-9") -> str:
    """SQL for a text in small letters, without accents, everything but these letters as spaces, single spaces."""
    # letters that strip_accents leaves alone: Wałęsa, Sørensen, Đorđe, Weiß
    plain = f"replace(translate(lower(strip_accents(CAST({expr} AS VARCHAR))), '\u0142\u00f8\u0111\u0131\u00f0', 'lodid'), '\u00df', 'ss')"
    return f"trim(regexp_replace(regexp_replace({plain}, '[^{letters}]+', ' ', 'g'), ' +', ' ', 'g'))"


def _together(columns: list[tuple]) -> list[list[tuple]]:
    """The columns, as (table, column), in parts for one query each: small tables together, because it takes longer to prepare a query with
    these patterns than to read a small table."""
    out, size = [], READ_TOGETHER + 1
    for _, some in groupby(columns, key=lambda x: x[0].name):
        some = list(some)
        more = some[0][0].row_count * len(some)
        if size + more > READ_TOGETHER or len(out[-1]) >= 200:
            out.append([])
            size = 0
        out[-1] += some
        size += more
    return out


def _below_each_other(part: list[tuple], most: int) -> str:
    """The values of these columns of one or more tables as rows: i, the place in the list, and v. most: rows of a table, about."""
    tables, start = [], 0
    for _, some in groupby(part, key=lambda x: x[0].name):
        some = list(some)
        tables.append(f"SELECT i + {start} AS i, v FROM {stack([f'trim(CAST({qi(c.name)} AS VARCHAR))' for _, c in some], some_rows(some[0][0], most))}")
        start += len(some)
    return f"({' UNION ALL '.join(tables)})"


def _maybe_names(db: Database, columns: list[tuple]) -> list[tuple]:
    """The columns with many different texts of the right length, some of which begin with two capital letters, among the first rows. In most
    tables there are none, and nothing more has to be read."""
    out = []
    for _, some in groupby(columns, key=lambda x: x[0].name):
        some = [(t, c) for t, c in some if c.distinct >= MANY_NAMES and not c.id_like and 2 <= ((c.profile or {}).get("length") or {}).get("avg", 0) <= 40]
        if not some:
            continue
        first = db.con.execute(f"SELECT {', '.join(f'CAST({qi(c.name)} AS VARCHAR)' for _, c in some)} FROM {some[0][0].sql} LIMIT 60").fetchall()
        for k, x in enumerate(some):
            seen = [r[k].split() for r in first if r[k] and r[k].strip()]
            if len(seen) < 10 or 4 * sum(len(w) > 1 and w[0][0].isalpha() and w[0][0] == w[0][0].upper() and w[-1][0] == w[-1][0].upper()
                                         and not any(ch.isdigit() for ch in "".join(w)) for w in seen) >= len(seen):
                out.append(x)
    return out


def _first_names(db: Database, columns: list[tuple]) -> dict[tuple[str, str], dict]:
    """(table, column) -> known: the share of its values with a usual first name (Anna Fischer, Dr. Anna Fischer, or Fischer, Anna), latin: the
    share with Latin letters. Of a large table a part of the rows is looked at."""
    out, columns = {}, _maybe_names(db, columns)
    if not columns:
        return out
    db.con.execute(f"CREATE TEMP TABLE __rp_first AS SELECT DISTINCT unnest(string_split({ql(' '.join(FIRST_NAMES.split()))}, ' ')) AS name")
    one = "IN (SELECT name FROM __rp_first)"
    for part in _together(columns):
        values = f"SELECT i, v, count(*) AS n FROM {_below_each_other(part, VALUES_LOOKED_AT // len(part))} WHERE v <> '' GROUP BY i, v"
        found = db.con.execute(f"SELECT i, sum(n), coalesce(sum(n) FILTER (WHERE yes AND w[1] NOT IN {PLACE_WORDS}), 0), "
                               f"coalesce(sum(n) FILTER (WHERE w[1] <> ''), 0) FROM (SELECT i, n, w, w[1] {one} OR w[2] {one} OR w[-1] {one} AS yes "
                               f"FROM (SELECT i, n, string_split({plain_words('v')}, ' ') AS w FROM ({values}))) GROUP BY i").fetchall()
        out |= {(part[i][0].name, part[i][1].name): {"known": int(known) / int(n), "latin": int(latin) / int(n)} for i, n, known, latin in found}
    db.con.execute("DROP TABLE __rp_first")
    return out


def _shares(db: Database, columns: list[tuple], known: dict) -> dict[tuple[str, str], dict]:
    """(table, column) -> the share of its values that fit each pattern. Where values repeat, each is tested once. The patterns that count
    only for a column of people are left out for the others: DuckDB prepares a pattern with the letters of all scripts anew for every query, which
    takes longer than all the rest in a small table."""
    out, groups = {}, {}
    for t, c in columns:
        people = _speaks_of_people(t, c.name) or known.get((t.name, c.name), {}).get("known", 0.0) >= MANY_KNOWN
        groups.setdefault((people, c.distinct <= c.non_null / 4), []).append((t, c))
    for (people, repeat), some in groups.items():
        tests = {k: rx for k, rx in {**PATTERNS, "example": EXAMPLE_DOMAINS}.items() if people or k not in FOR_PEOPLE}
        fits = ", ".join(f"coalesce(sum(n) FILTER (WHERE regexp_full_match(v, {ql(rx)})), 0)" for rx in tests.values())
        for part in _together(some):
            values = f"{_below_each_other(part, ROWS_TESTED)} WHERE v IS NOT NULL"
            values = f"SELECT i, v, count(*) AS n FROM {values} GROUP BY i, v" if repeat else f"SELECT i, v, 1 AS n FROM {values}"
            for i, n, *found in db.con.execute(f"SELECT i, sum(n), {fits} FROM ({values}) GROUP BY i").fetchall():
                out[(part[i][0].name, part[i][1].name)] = {k: int(x) / int(n) for k, x in zip(tests, found)}
    return out


def _flag(kind, confidence, reasons, share, test_data=False) -> dict:
    return {"kind": kind, "label": LABELS[kind], "confidence": confidence, "reasons": reasons,
            "share": None if share is None else round(share, 4), "test_data": test_data}


def _judge(db: Database, t, c, by_name: set, s: dict) -> dict | None:
    col = c.name
    # address_id, customer_email_key: a reference to a row, not the personal data itself
    if split_key_suffix(col)[1] in ("id", "key", "code", "fk", "ref", "uuid", "guid"):
        by_name = by_name & {"national_id", "card_number"}
    best = None
    for kind in ("email", "card_number", "national_id", "ip_address", "phone", "person_name", "address"):
        share = s.get(kind, 0.0)
        named = kind in by_name
        if kind == "email" and named and share < MATCH:
            share += s.get("local_email", 0.0)  # name@intranet: an address without a dot, when the name says e-mail
        if kind == "person_name" and without_number(col) in SINGLE_NAMES:
            share = max(s.get("single_name", 0.0), s.get("any_case", 0.0))  # first_name, last_name: one word per value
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
            share = share if _written_as_phones(db, t, col) else 0.0
        by_values = kind == "person_name" and not named and not _of_things(col) and _full_names(c, s, False) and (
            s["known"] >= HALF or without_number(col) != "name" or not _of_things(t.name))  # hotels.name: Victoria Lodge, Savoy Palace
        if kind == "person_name" and not named and not by_values:
            share = 0.0  # capitalised words alone are not enough: names of products, cities, ...
        conf = None
        reasons = []
        if share >= MATCH and (named or kind in STRONG):
            conf = "high"
        elif share >= MATCH or (named and share >= HALF):
            conf = "medium"
        elif kind == "person_name" and named and s.get("any_case", 0.0) >= MATCH and _names_a_person(col, ONLY_PEOPLE):
            conf, share = "medium", s["any_case"]  # patient_name: Alice, Bruno; anna garcia
        if share >= HALF:
            reasons.append(f"{share * 100:.0f}% of the values look like {PLURALS[kind]}")
        if by_values:
            reasons.append("many of them have a usual first name in them")
        if named:
            reasons.append(f"a '{col}' column in a table of people ({t.name})" if without_number(col) == "name"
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
        if kind != "date_of_birth" and normalize(col).split("_")[-1] not in ABOUT_IT:
            return _flag(kind, "low", [f"the name '{col}' says so, but the values do not look like "
                                       f"{PLURALS[kind]} (masked, hashed or something else)"], s.get(kind, 0.0))
    return None


def _luhn_share(db: Database, t, col: str) -> float:
    rows = [r[0] for r in db.con.execute(
        f"SELECT DISTINCT regexp_replace(trim(CAST({qi(col)} AS VARCHAR)), '[ \\-]', '', 'g') FROM {t.sql} "
        f"WHERE {qi(col)} IS NOT NULL LIMIT 500").fetchall()]
    digits = [r for r in rows if r and r.isdigit() and 13 <= len(r) <= 19]
    return (sum(1 for d in digits if _luhn(d)) / len(rows)) if rows else 0.0


# Ways of writing that phone numbers have and codes, dates and ranges do not.
PHONE_PLUS = r"\+[0-9(][0-9 ().\-]{6,20}[0-9]"  # +44 20 7946 0958
PHONE_BRACKETS = r"(\+?[0-9]{1,3}[ .\-]?)?\([0-9]{2,5}\)[ .\-]?[0-9][0-9 .\-]{4,}"  # (212) 555-0123, (02) 9999 1234
PHONE_3_3_4 = r"(1[ .\-])?[2-9][0-9]{2}[ .\-][2-9][0-9]{2}[ .\-][0-9]{4}"  # 212-555-0123: neither part starts with 0 or 1
PHONE_PAIRS = r"0[1-9]([ .\-][0-9]{2}){4}"  # 01 23 45 67 89
PHONE_ZERO = r"0{1,2}[1-9][0-9]{0,3}([ .\-][0-9]{2,8}){1,4}"  # 020 7946 0958, 0161 496 0000


def _written_as_phones(db: Database, t, col: str) -> bool:
    """Nearly every value is written the way only phone numbers are: a leading +, an area code in brackets, a well-known
    layout, or a leading 0 with groups of different lengths. Numbers with a leading 0 that all share one layout are a
    code (0012-3456), and a year or a date in front is an order number or a date."""
    v = "v"
    digits = f"length(regexp_replace({v}, '[^0-9]', '', 'g'))"

    def like(rx: str) -> str:
        return f"regexp_full_match({v}, {ql(rx)})"

    sure = (f"({like(PHONE_PLUS)} AND {digits} BETWEEN 8 AND 15 AND NOT {like('[+][0-9]*[.][0-9]+')}) OR "
            f"({like(PHONE_BRACKETS)} AND {digits} BETWEEN 7 AND 15 AND NOT regexp_matches({v}, '[(](19|20)[0-9]{{2}}[)]')) OR "
            f"{like(PHONE_3_3_4)} OR {like(PHONE_PAIRS)}")
    zero = (f"{like(PHONE_ZERO)} AND {digits} BETWEEN 9 AND 15 AND NOT "
            f"regexp_matches({v}, '^[0-9]{{1,2}}[.\\- ][0-9]{{1,2}}[.\\- ][0-9]{{4}}')")
    rows = db.con.execute(
        f"SELECT kind, count(*) FROM (SELECT CASE WHEN {sure} THEN 'phone' WHEN {zero} THEN regexp_replace({v}, '[0-9]', '9', 'g') "
        f"END AS kind FROM (SELECT trim(CAST({qi(col)} AS VARCHAR)) AS v FROM {t.sql} WHERE {qi(col)} IS NOT NULL)) "
        f"GROUP BY 1").fetchall()
    n = {k: c for k, c in rows}
    total, phones = sum(n.values()), n.pop("phone", 0)
    n.pop(None, None)
    layouts = sum(n.values())
    if layouts and (phones >= 0.1 * total or max(n.values()) < MATCH * layouts):
        phones += layouts
    return bool(total) and phones / total >= MATCH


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
