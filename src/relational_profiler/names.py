"""Name handling: normalising column and table names, ID-like names, singular forms and name similarity.

Everything here works on names only; it never looks at values.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

# Whole names (after normalising) that hold identifiers or codes, so their values are read as text.
ID_EXACT = {
    "id", "key", "code", "sku", "uuid", "guid", "ean", "upc", "gtin", "isbn", "iban", "bic", "swift",
    "zip", "zipcode", "zip_code", "postcode", "post_code", "postal_code", "postalcode",
    "phone", "telephone", "mobile", "fax", "pk", "fk", "ref", "barcode", "ident", "identifier",
}
# Name endings that mark an identifier or code.
ID_SUFFIXES = (
    "_id", "_ids", "_key", "_code", "_sku", "_uuid", "_guid", "_no", "_nr", "_num", "_number",
    "_ref", "_zip", "_zipcode", "_postcode", "_phone", "_fk", "_pk", "_ean", "_upc", "_isbn", "_ident",
)
ID_PREFIXES = ("id_", "fk_", "pk_")
# ID-like names that hold contact details, not references to another row: read as text (leading zeros), but two
# phone columns with the same values are not a link. Found on Northwind (Shippers.Phone vs Suppliers.Phone).
CONTACT_EXACT = {"zip", "zipcode", "zip_code", "postcode", "post_code", "postal_code", "postalcode",
                 "phone", "telephone", "mobile", "fax", "email", "e_mail"}
CONTACT_SUFFIXES = ("_zip", "_zipcode", "_postcode", "_postal_code", "_phone", "_fax", "_mobile", "_email")
# Phone numbers under the short and joined names people give them; phone1 and mobile_2 are found without their number.
PHONE_NAMES = {"cellphone", "cell_phone", "mobilephone", "homephone", "workphone", "officephone", "contactphone", "landline",
               "whatsapp", "msisdn", "phoneno", "phonenumber", "phonenum", "mobileno", "mobilenumber", "mobilenum", "telno",
               "telephoneno", "telephonenumber", "cellno", "cellnumber", "faxno", "faxnumber", "telefon", "telefono", "telefone"}

# Suffixes stripped from a column name to find what it refers to ("customer_id" -> "customer").
KEY_SUFFIXES = ("_id", "_key", "_code", "_sku", "_uuid", "_guid", "_no", "_nr", "_num", "_number", "_ref", "_fk",
                "_ident")
# Names that say "a key" without saying of what; two such names never support a link on their own.
GENERIC_KEY_NAMES = {"id", "key", "code", "pk", "uuid", "guid", "ref", "no", "nr", "num", "number", "ident",
                     "identifier"}

# name_support for a column that ends with a table's name but is not named like a key: the values must back it up.
WEAK_TABLE_NAME = 0.45

# Prefixes that warehouse and legacy schemas put on table names.
TABLE_PREFIXES = ("tbl_", "tb_", "t_", "dim_", "fact_", "fct_", "stg_", "raw_", "src_")

# Column-name stems that commonly point back into their own table.
SELF_REFERENCE_ROLES = {
    "parent", "manager", "supervisor", "boss", "reports_to", "superior", "mentor", "referrer", "referred_by",
    "sponsor", "predecessor", "successor", "previous", "prev", "next", "original", "replaced_by", "replacement",
    "head", "lead", "leader", "root", "ancestor", "master", "merged_into", "duplicate_of", "copied_from",
}

IRREGULAR_PLURALS = {
    "people": "person", "children": "child", "men": "man", "women": "woman", "mice": "mouse",
    "geese": "goose", "feet": "foot", "teeth": "tooth", "data": "data", "media": "media",
    "criteria": "criterion", "analyses": "analysis", "indices": "index", "matrices": "matrix",
}
NO_SINGULAR = {"status", "address", "news", "series", "species", "class", "process", "access", "bus", "gas",
               "campus", "virus", "census", "analysis", "basis", "axis", "chassis", "alias", "canvas", "atlas"}

_CAMEL_1 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_2 = re.compile(r"([a-z0-9])([A-Z])")
_NON_ALNUM = re.compile(r"[^0-9a-zA-Z]+")


def normalize(name: str) -> str:
    """`CustomerID`, `customer id`, `Customer-Id` -> `customer_id`."""
    s = _CAMEL_1.sub(r"\1_\2", name.strip())
    s = _CAMEL_2.sub(r"\1_\2", s)
    s = _NON_ALNUM.sub("_", s).strip("_").lower()
    return s


def without_number(name: str) -> str:
    """phone1, phone_2, first_name2 -> phone, phone, first_name: the normalised name without a number at its end."""
    return re.sub(r"(?<=[a-z])_?[0-9]{1,2}$", "", normalize(name))


def singular(word: str) -> str:
    """A small, rule-based English singular. Good enough for table names; not a full inflector."""
    w = word.lower()
    if w in IRREGULAR_PLURALS:
        return IRREGULAR_PLURALS[w]
    if w in NO_SINGULAR or len(w) <= 3:
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("sses") or w.endswith("shes") or w.endswith("ches") or w.endswith("xes") or w.endswith("zzes"):
        return w[:-2]
    if w.endswith("uses") and w[:-2] in NO_SINGULAR:
        return w[:-2]
    if w.endswith("ses") and w[:-2] in NO_SINGULAR:
        return w[:-2]
    if w.endswith("s") and not w.endswith("ss") and not w.endswith("us") and not w.endswith("is"):
        return w[:-1]
    return w


def table_stems(table: str) -> set[str]:
    """The words a column might use to refer to this table.

    `order_items` -> {"order_items", "order_item", "item"}; `tbl_Customers` -> {"customers", "customer"}.
    """
    t = normalize(table)
    for prefix in TABLE_PREFIXES:
        if t.startswith(prefix) and len(t) > len(prefix) + 2:
            t = t[len(prefix):]
            break
    stems = {t, singular(t)}
    parts = t.split("_")
    if len(parts) > 1:
        last = singular(parts[-1])
        stems.add(last)
        stems.add("_".join(parts[:-1] + [last]))
        stems.add("".join(parts[:-1] + [last]))  # orderitem
    return {s for s in stems if s}


def split_key_suffix(col: str) -> tuple[str, str]:
    """`customer_id` -> ("customer", "id"); `sku` -> ("sku", ""); `id_customer` -> ("customer", "id")."""
    c = normalize(col)
    for suffix in KEY_SUFFIXES:
        if c.endswith(suffix) and len(c) > len(suffix):
            return c[: -len(suffix)], suffix[1:]
    for prefix in ID_PREFIXES:
        if c.startswith(prefix) and len(c) > len(prefix):
            return c[len(prefix):], prefix[:-1]
    return c, ""


def id_like_name(col: str) -> bool:
    """True when the column name says it holds identifiers or codes (read as text, never as numbers)."""
    c = normalize(col)
    if c in ID_EXACT:
        return True
    if c.endswith(ID_SUFFIXES):
        return True
    if c.startswith(ID_PREFIXES):
        return True
    base = without_number(c)
    return base in PHONE_NAMES or base != c and contact_name(base) and id_like_name(base)


def contact_name(col: str) -> bool:
    """Phone, fax, zip, e-mail: kept as text, but never evidence of a link on their own."""
    c = without_number(col)
    return c in CONTACT_EXACT or c in PHONE_NAMES or c.endswith(CONTACT_SUFFIXES)


def reference_name(col: str) -> bool:
    """Named like a key or a reference to one: id-like, but not a contact detail."""
    return id_like_name(col) and not contact_name(col)


def is_generic(col: str) -> bool:
    return normalize(col) in GENERIC_KEY_NAMES


def _abbreviation_stems(table: str) -> set[str]:
    """Single words only: `customers` -> {customer, customers}; `order_items` -> {item, items}."""
    stems = {s for s in table_stems(table) if "_" not in s}
    t = normalize(table)
    if "_" in t:
        last = t.split("_")[-1]
        stems = {last, singular(last)}
    return stems


def _similar(a: str, b: str) -> bool:
    """Abbreviations (`cust` for `customer`) and near spellings (`custmer`)."""
    if len(a) >= 3 and len(a) < len(b) and b.startswith(a):
        return True
    return len(a) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.85


def name_support(child_table: str, child_col: str, parent_table: str, parent_col: str) -> tuple[float, str]:
    """How well the names support `child_table.child_col -> parent_table.parent_col`.

    Returns (score 0..1, a plain-English reason). Score 0 means the names give no support at all.
    """
    c = normalize(child_col)
    p = normalize(parent_col)
    stems = table_stems(parent_table)
    cstem, csuf = split_key_suffix(child_col)
    pstem, psuf = split_key_suffix(parent_col)
    same_table = normalize(child_table) == normalize(parent_table)
    p_generic = is_generic(parent_col)
    pname = f"{parent_table}.{parent_col}"

    # A column named after its own table is that table's key: category.category_id does not point at
    # film_category.film_id, even though "category" is also a name of film_category (found on Sakila).
    if csuf and cstem in table_stems(child_table) and (same_table or c != p):
        return 0.0, f"'{child_col}' is named after its own table {child_table}, so it is that table's own key"

    if c == p:
        if p_generic:
            return 0.0, f"both columns are named '{child_col}', which says nothing about what they refer to"
        if pstem in stems or cstem in stems:
            return 1.0, f"same column name '{child_col}', and it names table {parent_table}"
        if contact_name(child_col):
            return 0.3, f"same column name '{child_col}' in both tables, but it holds contact details, not keys"
        if not id_like_name(child_col):
            return 0.3, f"same column name '{child_col}' in both tables, but it is not named like a key or code"
        return 0.8, f"same column name '{child_col}' in both tables"

    if cstem in stems:
        if csuf and (p_generic or pstem in stems or csuf == psuf or pstem == cstem):
            return 1.0, f"'{child_col}' names table {parent_table} and its key {pname}"
        if not csuf:
            return 0.85, f"'{child_col}' is the name of table {parent_table}"
        return 0.7, f"'{child_col}' names table {parent_table}, but a different kind of key than {pname}"

    # Role prefix: billing_customer_id -> customers, parent_order_id -> orders. Only for key-like names:
    # UnitsOnOrder is a count, not a link to Orders (found on Northwind).
    for stem in stems:
        if (cstem.endswith("_" + stem) and (csuf or reference_name(child_col))
                and (p_generic or not csuf or csuf == psuf or pstem in stems)):
            return 0.9, f"'{child_col}' ends with '{stem}', a name of table {parent_table}"

    if same_table:
        if cstem in SELF_REFERENCE_ROLES or any(cstem.startswith(r + "_") for r in SELF_REFERENCE_ROLES):
            return 0.8, f"'{child_col}' is a typical name for a link back into the same table"

    # billing_customer_ref -> customer_ref; but only for key-like parent names: BillingAddress is not a link to
    # Customer.Address (found on Chinook)
    if (not p_generic and pstem and reference_name(parent_col) and (csuf or reference_name(child_col))
            and (c.endswith("_" + p) or cstem.endswith("_" + pstem))):
        return 0.6, f"'{child_col}' ends with the parent column name '{parent_col}'"

    # iso_country -> countries.code, home_airport -> airports.ident: the last word is the parent table and the
    # parent column is named like a key, but the column itself is not, so the values must back it up (keys.py)
    if not csuf and "_" in cstem and not same_table and (reference_name(parent_col) or p_generic):
        for stem in stems:
            if cstem.endswith("_" + stem):
                return WEAK_TABLE_NAME, f"'{child_col}' ends with '{stem}', a name of table {parent_table}"

    for stem in _abbreviation_stems(parent_table):
        if csuf and "_" not in cstem and _similar(cstem, stem):
            return 0.7, f"'{child_col}' looks like an abbreviation of table {parent_table}"

    if same_table and csuf and p_generic:
        return 0.3, f"'{child_col}' looks like a key column, inside the same table"

    if csuf and not p_generic and pstem and _similar(cstem, pstem):
        return 0.4, f"'{child_col}' and '{parent_col}' are similar names"

    return 0.0, "the names give no support"
