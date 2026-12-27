"""Name handling: normalising column and table names, ID-like names, singular forms and name similarity.

Everything here works on names only; it never looks at values. A database has few different names, and in a search for links
each is asked about thousands of times, so the answers are kept.
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import dropwhile, groupby, takewhile
from os.path import commonprefix

NAMES_KEPT = 50_000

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

# Names in one word (orderdate, UNITPRICE, shippostalcode; PostgreSQL makes them of OrderDate) are taken apart where every part is one of the
# words that names of columns are made of. Two or three parts, the last one of LAST_WORDS.
FIRST_WORDS = frozenset("""account acct actual address admin agent agreement airline airport album application appointment approval arrival article
    artist asset author authorship average avg balance bank batch begin bill billing birth block book bookcase booking bookseller bookstore branch
    brand budget building business buyer calendar call campaign car card carrier case category center change city claim class classroom client close
    closed closing column comment company component contact content contract cost country county coupon course coursework created creation credit
    currency current cust customer cycle daily day debit delivered delivery department departure deposit dept destination detail device discount
    display district division doctor document domain driver due editor effective email emp employee employer end entry equipment error event exam
    exchange expected expiration expiry external family field file final first fiscal flight freight full game given grade grand grandparent gross
    group guest head headquarter headteacher hire hired home homepage homework host hotel image import income industry insurance interest internal
    invoice ip issue item job join joined journal label language last lead league legal lesson level license line list loan local location login lot
    machine mail main maintenance manager manufacturer market material max maximum member membership menu message middle min minimum mobile model
    modified month net network node note notebook nurse object offer office open opening operator opportunity option ord order organisation
    organization origin original owner ownership package page paid parent part partner partnership party passenger patient pay payment payroll period
    person phone plan plant player policy position post postal postcard previous price primary priority prod product production profile profit
    program project promotion property provider province publish publisher purchase quarter question queue quote rating reason receipt received
    record reference refund region registration release rent rental reorder repair report request required reservation resource response result
    retail return review role room route salary sale sales sample schedule school score scorecard seat section segment seller serial server service
    session shift ship shipment shipped shipper shipping shop short site size sku source staff stage standard start state station status stock store
    street student style subject sum supplier support survey system table target task tax teacher team term territory test ticket time timeline
    timetable timezone title total track trade training transaction transfer transport travel trip truck type unit updated user value vehicle vendor
    version visit visitor warehouse web webpage website week weekday weekend weight work workbook workday worker workflow workgroup workshop
    workstation year yearbook zone""".split())
LAST_WORDS = sorted("""id no nr num number code key name date time price cost amount total qty quantity rate status type address city country state
    region street phone email title description desc level count value tax discount url category categories group ref year month weight size percent
    pct history rating score balance fee charge revenue profit sales margin income salary budget units duration distance currency""".split(), key=lambda w: (-len(w), w))
# These are words of their own, or known below as they are.
ONE_WORD = frozenset("""username postcode barcode headline baseline""".split()) | PHONE_NAMES | {"rownumber", "rownum", "rowname", "rownames"}
_DONE = re.compile("(last)?(?:([a-z]{3,}ed)(at|by|to)|((?:creat|updat|modifi|chang|post|publish|delet|clos|open|start|complet|approv|receiv|"
                   "shipp|submitt|request|register|issu|enter|add|hir)ed|paid|sent|sold|born)(on|at|by))")  # createdat, lastupdatedby, paidon

# Suffixes stripped from a column name to find what it refers to ("customer_id" -> "customer").
KEY_SUFFIXES = ("_id", "_key", "_code", "_sku", "_uuid", "_guid", "_no", "_nr", "_num", "_number", "_ref", "_fk",
                "_ident")
# Names that say "a key" without saying of what; two such names never support a link on their own.
GENERIC_KEY_NAMES = {"id", "key", "code", "pk", "uuid", "guid", "ref", "no", "nr", "num", "number", "ident",
                     "identifier"}

# Words for number, code, key and identifier in many languages, without accents. Beside the name of a table, before or after it or joined to
# it, they make the name of its key: customerid, deptno, cod_cliente, nr_klienta, kundennummer. Alone they say "a key" without saying of what.
KEY_WORDS = frozenset("""id key code sku uuid guid no nr num nbr number ref fk pk sk cd ident identifier
    codigo cod codice clave cve chave chiave cle clef numero nro matricula matricule numar cheie
    nummer schluessel schlussel kode kod sleutel nyckel noegle numer klucz cislo klic sifra broj kljuc szam azonosito kulcs kodu numara anahtar
    koodi tunnus avain kodas kood nomor nombor kunci ma so kodikos arithmos nomer код номер ид ключ κωδικος αριθμος κλειδι
    رقم رمز كود معرف کد شماره شناسه מספר קוד מזהה संख्या कोड क्रमांक आईडी รหัส หมายเลข เลขที่
    编号 編號 号码 號碼 代码 代碼 编码 編碼 号 號 番号 コード 번호 코드 아이디""".split())
COUNTS = {"num", "nbr", "number", "no", "nr", "nro", "numero", "numar", "broj", "so", "αριθμος", "מספר"}  # before a name also "how many": num_items
ENGLISH_KEY_WORDS = {"id", "key", "code", "sku", "uuid", "guid", "no", "nr", "num", "nbr", "number", "ref", "fk", "pk", "sk", "cd", "ident", "identifier"}
OF = {"de", "del", "do", "da", "di", "du", "des", "della", "dello", "dell", "van", "von", "der"}  # numero_de_commande
# ...and these are joined to the name: at its end, and before it
_JOINED_AFTER = sorted(KEY_WORDS - {"ma", "so", "ref", "cle", "clef", "cod", "cve", "pk", "fk"}, key=lambda w: (-len(w), w))
_JOINED_BEFORE = sorted({"id", "cod", "num", "nro", "fk", "pk"} | {w for w in KEY_WORDS if not w.isascii()}, key=lambda w: (-len(w), w))

# name_support for a column that ends with a table's name but is not named like a key: the values must back it up.
WEAK_TABLE_NAME = 0.45

# name_support for a short form of a table's name (inv_id), and for one with another word before it (home_dept_id): it can mean another table as well.
SHORT_NAME, SHORT_AFTER = 0.7, 0.65
# ...and for a column that says who (author_id, created_by), with a table of people (roles.py)
PERSON_NAME = 0.6

# Words that warehouse and legacy schemas put before and after the names of tables.
TABLE_PREFIXES = ("tbl_", "tb_", "tab_", "t_", "dim_", "fact_", "fct_", "stg_", "raw_", "src_")
TABLE_SUFFIXES = ("_tbl", "_table", "_dim", "_master", "_mst", "_mstr", "_data", "_info", "_raw")

# Short forms that are not simply the beginning of the word.
SHORT_FORMS = dict(x.split(":") for x in """acct:account appt:appointment asst:assistant cntry:country ctry:country crs:course cstmr:customer
    ctgry:category dept:department eqpt:equipment govt:government grp:group img:image invc:invoice mbr:member mfr:manufacturer mfg:manufacturer
    mgr:manager msg:message pmt:payment pymt:payment prd:product prj:project stdnt:student tchr:teacher trx:transaction txn:transaction usr:user
    vndr:vendor wh:warehouse whse:warehouse""".split())
THREE_LETTERS = {"acc", "cat", "cus", "dep", "dev", "doc", "emp", "inv", "itm", "loc", "mem", "ord", "org", "pat", "pos", "reg", "sub", "sup", "veh"}  # empid
# Things that have a name of their own, although a longer one begins with it: a car is no short form of a carrier, nor a book of a booking.
WHOLE_WORDS = frozenset("""act ad age app arm art band bank bar bath bed bid bill block blog book box boy build bus buy camp cap car card care
    cart case cell chain chart check child city class clip club coach color commit contract cook corn cost count court cover crew cross day deal
    design dish door draft drug engine exam factor farm fee feed field file film fine fire firm fish flight floor food form frame game gate gene
    girl gold group guide hall head health home horse host hour house ice issue item job key king lab lake land lead leg letter line link list
    lock log look mail man map mark market match meal measure meet member milk mine model month moon motor mouse news night note number object
    offer office oil order organ owner pack page paint pan paper parent park part partner party pass path patient pay pen person pet phone phrase
    picture pin place plan plane plant play point police poll pool port post pot power press price print process product program programme
    project quest question quota race rail rain rate read record region rent rep report rest review ride ring river road rock room root route row
    rule run sale salt scan schema school score screen sea seat sector sell set share shelf ship shoe shop show side sign sit site skill slip
    snow sound space sport stand star start state station step stock stone store storm story street study sun table tag talk task tax team tell
    term test text time title tool tour town toy track trade trail train transport travel tree trip truck turn type unit user value video view
    villa visit voice vote walk wall war ward watch water way weather web week wheel wife wind window wine wood word work world year zone""".split())
# How words of other languages change at their end when there are many of them: prodotto, prodotti; kategoria, kategorie; klient, klienci. And
# from what stands beside a word for a key: id_klienta, id_produktu, id_kategorii.
PLURALS = [x.split(":") for x in """o:i a:e e:i a:i io:i co:chi go:ghi ca:che ga:ghe a:y ie:ia je:ja o:a t:ci k:cy k:ci ec:cy ac:ci ek:ki al:aux
    ta:ci ka:cy ka:ci ca:ci u:y i:e ao:oes l:is m:ns z:ces ia:ie я:и а:ы а:и ь:и й:и е:я о:а ο:α ος:οι ας:ες ης:ες η:ες α:ες""".split()]

# Column-name stems that commonly point back into their own table.
SELF_REFERENCE_ROLES = {
    "parent", "manager", "mgr", "supervisor", "boss", "reports_to", "superior", "mentor", "referrer", "referred_by",
    "sponsor", "predecessor", "successor", "previous", "prev", "next", "original", "replaced_by", "replacement",
    "head", "lead", "leader", "root", "ancestor", "master", "merged_into", "duplicate_of", "copied_from",
}
# ...and of these, the ones that say as well what a number is about: next, lead (time), head (count)
UNSURE_ROLES = {"previous", "prev", "next", "original", "head", "lead", "leader", "root", "master"}
# Endings that are as often a place in a row (seat_number) as a key.
NUMBER_SUFFIXES = {"no", "nr", "num", "number"}

IRREGULAR_PLURALS = {
    "people": "person", "children": "child", "men": "man", "women": "woman", "mice": "mouse",
    "geese": "goose", "feet": "foot", "teeth": "tooth", "data": "data", "media": "media",
    "criteria": "criterion", "analyses": "analysis", "indices": "index", "matrices": "matrix",
}
NO_SINGULAR = {"status", "address", "news", "series", "species", "class", "process", "access", "bus", "gas",
               "campus", "virus", "census", "analysis", "basis", "axis", "chassis", "alias", "canvas", "atlas"}

# Folders that are not called after what is in them.
GENERIC_FOLDER_NAMES = {"csv", "csvs", "data", "dataset", "export", "exports", "output", "outputs", "out", "files",
                        "tables", "dump", "dumps", "raw", "parquet", "input", "inputs", "extract", "tmp", "temp"}

# Words that tell the parts and the versions of one table apart: orders_feb, sales_q1, customers_old.
MONTH_NAMES = set("""jan january januar januari janvier janeiro enero gennaio feb february februar februari fevrier fevereiro febrero febbraio
    mar march mrz maerz maart mars marco marzo apr april avril abril aprile may mai mei maio mayo maggio jun june juni juin junho junio giugno
    jul july juli juillet julho julio luglio aug august augustus aout agosto sep sept september septembre setembro septiembre settembre
    oct october okt oktober octobre outubro octubre ottobre nov november novembre novembro noviembre dec december dez dezember decembre
    dezembro diciembre dicembre""".split())
# Columns that programs add to count the rows; column0: the reader's name for one without a name.
ROW_NUMBERS = {"", "row", "rows", "rownames", "rowname", "row_names", "row_name", "rownum", "rownumber", "row_number", "row_num", "row_no", "row_nr",
               "row_index", "rn", "index", "idx", "column0", "column00", "unnamed_0", "x", "x1", "no", "nr", "sno", "s_no", "sr_no", "srno", "sl_no", "obs"}
ROW_WORDS = {"row", "index", "idx", "serial", "sr", "sl", "s", "seq", "sequence", "line", "lfd", "laufende", "running", "sira", "auto", "obs"}
OLDER_WORDS = {"old", "backup", "bak", "archive", "archived", "previous", "prev", "last", "orig", "original"}
NEWER_WORDS = {"new", "current", "latest", "final"}
PART_WORDS = MONTH_NAMES | OLDER_WORDS | NEWER_WORDS | {"year", "quarter", "month", "week", "day", "fy", "q", "h", "w", "kw", "cw", "part", "chunk", "batch",
                                                        "copy", "snapshot", "version", "ver", "v", "rev", "tmp", "temp"}

_NUMBER_AT_THE_END = re.compile("(?<=[^0-9_])_?[0-9]{1,2}$")
_DATE_AT_THE_END = re.compile(r"(?<=[^0-9_]{2})_?(19|20)[0-9]{2}(_?(0[1-9]|1[0-2])(_?[0-3][0-9])?)?$")  # sales_2025, sales_2025_01, sales_20250131
# Letters that Unicode does not take apart into a plain letter and an accent.
_SPELLED = str.maketrans({"ß": "ss", "ẞ": "SS", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D",
                          "ð": "d", "Ð": "D", "þ": "th", "Þ": "TH", "ı": "i"})
_BORDER = re.compile(r"(?<=[l9])(?=U)|(?<=U)(?=Ul)|(?<=x)(?=[Ul])|(?<=[Ul])(?=x)")  # between two words, in what _shape() says


def _plain_letters(name: str) -> str:
    """Latin and Greek letters without accents (código, πελάτη), wide forms as the usual ones, letters of other alphabets as they are."""
    if name.isascii():
        return name
    kept: list[str] = []
    for c in unicodedata.normalize("NFD", name.translate(_SPELLED)):
        if not (unicodedata.combining(c) and kept and kept[-1] < "\u0400"):
            kept.append(c)
    return unicodedata.normalize("NFKC", "".join(kept))


def _shape(name: str) -> str:
    """U for a capital, l for a small letter, 9 for a digit, x for a letter that is neither or a sign that belongs to one, _ for anything else."""
    return "".join("U" if c.isupper() else "l" if c.islower() else "9" if c.isdigit() else
                   "x" if c.isalpha() or unicodedata.category(c)[0] == "M" else "_" for c in name)


def _apart(word: str) -> str:
    """orderdate -> order_date, shippostalcode -> ship_postal_code, orderitems -> order_items. Any other word stays as it is."""
    if len(word) < 5 or word in FIRST_WORDS or word in ONE_WORD or not word.isascii():
        return word
    if done := _DONE.fullmatch(word):
        return "_".join(filter(None, done.groups()))
    for last in LAST_WORDS:
        if word.endswith(last) and (rest := word[:-len(last)]):
            if rest in FIRST_WORDS:
                return f"{rest}_{last}"
            for i in range(2, len(rest) - 1):
                if rest[:i] in FIRST_WORDS and rest[i:] in FIRST_WORDS:
                    return f"{rest[:i]}_{rest[i:]}_{last}"
    return next((f"{paper}_{word[len(paper):]}" for paper in PAPERS if word.startswith(paper) and singular(word[len(paper):]) in PARTS),
                "reports_to" if word == "reportsto" else word)


def _written_words(name: str) -> str:
    """The words of a name as they are written, in small letters: CustomerID -> customer_id, but customerid stays as it is."""
    name = _plain_letters(name.strip())
    shape = _shape(name)
    borders = {m.start() for m in _BORDER.finditer(shape)}
    s = "".join(("_" if i in borders else "") + ("_" if kind == "_" else c) for i, (c, kind) in enumerate(zip(name, shape)))
    return re.sub("_+", "_", s).strip("_").lower()


@lru_cache(NAMES_KEPT)
def normalize(name: str) -> str:
    """`CustomerID`, `customer id`, `Customer-Id`, `customerid` -> `customer_id`; `CódigoCliente` -> `codigo_cliente`; `КодКлиента` -> `код_клиента`."""
    return "_".join(map(_apart, _written_words(name).split("_")))


@lru_cache(NAMES_KEPT)
def without_number(name: str) -> str:
    """phone1, phone_2, first_name2 -> phone, phone, first_name: the normalised name without a number at its end."""
    return _NUMBER_AT_THE_END.sub("", normalize(name))


def undated(table: str) -> str:
    """customers_2025, orders_2025_01 -> customers, orders: a date in the name of a file says nothing about what its rows are."""
    return _DATE_AT_THE_END.sub("", normalize(table))


@lru_cache(NAMES_KEPT)
def plain(name: str) -> tuple[str, ...]:
    """The words of a table's name, without what tells the parts and versions of one table apart: orders_2025_01, orders_feb, orders_q1
    and orders_old are all ("order",)."""
    words = []
    for w in normalize(name).split("_"):
        if re.search("[0-9]", w):  # 2025, q1, orders2025; 3f2a9c is a code and no word
            w = found[1] if (found := re.fullmatch("([^0-9]*)[0-9]+", w)) else ""
        if w and w not in PART_WORDS and singular(w) not in PART_WORDS:
            words.append(singular(w))
    return tuple(words)


def in_common(names: list[str]) -> str:
    """The words that all these names begin with, but for numbers, as they are written: orders_2025_01 and orders_2025_02 -> orders."""
    words = [["".join(c for c, _ in g) for kind, g in groupby(zip(n, _shape(n)), lambda x: x[1] in "Ulx") if kind] for n in names]
    return "_".join(w[0] for w in takewhile(lambda w: len(set(w)) == 1, zip(*words)))


@lru_cache(NAMES_KEPT)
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


@lru_cache(NAMES_KEPT)
def whole_names(table: str) -> frozenset[str]:
    """The forms of a table's whole name: `order_items` -> {"order_items", "order_item", "orderitem"}; `tbl_Customers` -> {"customers", "customer"}."""
    t = undated(table)
    for prefix in TABLE_PREFIXES + ("tbl",):
        if t.startswith(prefix) and len(t) > len(prefix) + 2:
            t = t[len(prefix):]
            break
    stems = {t, singular(t)}
    if undated(table) != normalize(table):
        stems.add(normalize(table))  # customers_2025_id
    parts = t.split("_")
    if len(parts) > 1:
        last = singular(parts[-1])
        stems.add("_".join(parts[:-1] + [last]))
        stems.add("".join(parts[:-1] + [last]))  # orderitem
    return frozenset(s for s in stems if s)


@lru_cache(NAMES_KEPT)
def table_stems(table: str) -> frozenset[str]:
    """The words a column might use to refer to this table: its whole name, the last word of it (item for order_items), or what stands before a
    word that says nothing (customer for customer_master)."""
    whole = whole_names(table)
    before = {n[:-len(end)] for n in whole for end in TABLE_SUFFIXES if n.endswith(end)}
    last = {singular(n.rsplit("_", 1)[-1]) for n in (before or whole) if "_" in n}
    return whole | before | {singular(n) for n in before} | {w for w in last if w and not w.isdigit()}


# order_items, invoice_lines: what a paper is made of, so none is without them. A table that is called after another one for any other
# reason (customer_visits) can have nothing for a row
PARTS = {"item", "line", "lineitem", "detail", "position", "entry", "row", "part", "component", "piece", "leg", "step", "content"}
PAPERS = {"order", "invoice", "purchase", "sale", "receipt", "bill", "quote", "quotation", "offer", "cart", "basket", "shipment", "delivery", "note", "journal"}
WARES = {"product", "article", "good", "service"}


def called_after(child: str, parent: str) -> set[str]:
    """What the name of a table says besides the name of the other one: order_items and orders -> {"item"}."""
    name, stems = undated(child), table_stems(parent)
    stems = stems | {s.rsplit("_", 1)[0] for s in stems if s.endswith(("_header", "_head"))}  # sales_order_header, sales_order_detail
    for s in sorted((s for s in stems if len(s) >= 4), key=len, reverse=True):
        rest = name[len(s):].strip("_")
        if name.startswith(s) and len(rest) > 1:
            return {singular(w) for w in rest.split("_")}
    return set()


def made_of(child: str, parent: str) -> bool:
    """The rows of the child table are what a row of the parent is made of: the lines of an order."""
    more = called_after(child, parent)
    paper = any(singular(s.split("_")[-1]) in PAPERS for s in table_stems(parent))
    return bool(more) and more <= (PARTS | WARES if paper else PARTS)


@lru_cache(NAMES_KEPT)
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


def _says_id(c: str) -> bool:
    base = _NUMBER_AT_THE_END.sub("", c)
    return (c in ID_EXACT or c.endswith(ID_SUFFIXES) or c.startswith(ID_PREFIXES) or base in PHONE_NAMES
            or base != c and (base in CONTACT_EXACT or base.endswith(CONTACT_SUFFIXES)) and _says_id(base))


@lru_cache(NAMES_KEPT)
def id_like_name(col: str) -> bool:
    """True when the column name says it holds identifiers or codes."""
    return _says_id(normalize(col))


def kept_as_text(col: str) -> bool:
    """...and whole numbers under it are read as text. Under a name in one word (customerid) they stay numbers, as they were in the first versions:
    the conditions that people have written still work, and an older report can be compared with a new one."""
    return _says_id(_written_words(col))


@lru_cache(NAMES_KEPT)
def contact_name(col: str) -> bool:
    """Phone, fax, zip, e-mail: kept as text, but never evidence of a link on their own."""
    c = without_number(col)
    return c in CONTACT_EXACT or c in PHONE_NAMES or c.endswith(CONTACT_SUFFIXES)


def reference_name(col: str) -> bool:
    """Named like a key or a reference to one: id-like, but not a contact detail."""
    return id_like_name(col) and not contact_name(col)


def is_generic(col: str) -> bool:
    n = normalize(col)
    return n in GENERIC_KEY_NAMES or n in KEY_WORDS and n not in ("sku", "matricula", "matricule")


def _longest_first(stems) -> tuple[str, ...]:
    """In one order, so that the reason for a link is the same in every run."""
    return tuple(sorted(stems, key=lambda s: (-len(s), s)))


@lru_cache(NAMES_KEPT)
def _stems_in_order(table: str) -> tuple[str, ...]:
    return _longest_first(table_stems(table))


@lru_cache(NAMES_KEPT)
def _abbreviation_stems(table: str) -> tuple[str, ...]:
    """Single words only: `customers` -> customers, customer; `order_items` -> items, item."""
    t = undated(table)
    if "_" in t:
        last = t.split("_")[-1]
        return _longest_first({last, singular(last)})
    return _longest_first(s for s in table_stems(table) if "_" not in s)


@lru_cache(NAMES_KEPT)
def _short_for(a: str, b: str) -> bool:
    """cust for customer, dept for department; but not car for carrier: that is another thing."""
    if a in SHORT_FORMS:
        return SHORT_FORMS[a] == b
    return len(a) >= 3 and a != b and b.startswith(a) and (a not in WHOLE_WORDS or b in (a + "s", a + "es"))


def _ends_short(stem: str, table: str) -> bool:
    """home_dept for departments, current_addr for customer_address."""
    return "_" in stem and any(_short_for(stem.rsplit("_", 1)[-1], s) for s in _abbreviation_stems(table))


@lru_cache(NAMES_KEPT)
def _other_form(word: str, table: str, loose: bool = False) -> bool:
    """The word is a short form of the table's name, or its singular in another language: cust and customers, klient and klienci. loose: or
    any other form of it (nr_klienta), for a column that says in another way that it is the table's key."""
    written = undated(table).rsplit("_", 1)[-1]
    if any(len(word) - len(a) >= 4 and word.endswith(a) and written == word[:-len(a)] + b for a, b in PLURALS):
        return True
    for name in _abbreviation_stems(table):
        same = len(commonprefix((word, name)))
        if _short_for(word, name) or loose and same >= 4 and max(len(word), len(name)) - same <= 3:
            return True
    return False


@lru_cache(NAMES_KEPT)
def _similar(a: str, b: str) -> bool:
    """Written nearly the same: custmer and customer. So are contact and contract, so this proves nothing."""
    return len(a) >= 4 and (a in b or SequenceMatcher(None, a, b).ratio() >= 0.85)


@lru_cache(NAMES_KEPT)
def _parted(name: str) -> tuple[tuple[str, str, bool], ...]:
    """Every way to take a word for a key off a normalised name: (what is left, the word, whether it stood before it)."""
    words, out = name.split("_"), []
    if len(words) > 1:
        if words[-1] in KEY_WORDS:
            out.append(("_".join(words[:-1]), words[-1], False))
        if words[0] in KEY_WORDS:
            out.append(("_".join([*dropwhile(OF.__contains__, words[1:-1]), words[-1]]), words[0], True))
    out += [(name[:-len(w)], w, False) for w in _JOINED_AFTER if name.endswith(w)]
    out += [(name[len(w):], w, True) for w in _JOINED_BEFORE if name.startswith(w)]
    return tuple(x for x in out if (len(x[0]) >= 3 or x[0] and not x[0].isascii()) and x[0].strip("_") == x[0])


@lru_cache(NAMES_KEPT)
def split_for(col: str, table: str, same: bool = False) -> tuple[str, str]:
    """split_key_suffix() for a column that may be called after this table. Then a word for a key counts in every language, joined to the name or
    before it, too: customerid, cod_cliente and kundennummer for customers, clientes and kunden. same: the table's own key is called so; then
    num_cliente cannot say how many there are."""
    stem, suf = split_key_suffix(col)
    name, stems = normalize(col), table_stems(table)
    if stem in stems or name in ID_EXACT or contact_name(col):
        return stem, suf
    ways = [(rest, w, before) for rest, w, before in _parted(name) if same or not before or w not in COUNTS | {"key"} or w not in ("no", "key")
            and rest in stems and rest != undated(table) and singular(rest) == rest]
    for rest, w, _ in ways:
        if rest in stems:
            return rest, w
    for rest, w, _ in ways:
        if rest in SELF_REFERENCE_ROLES or any(rest.endswith("_" + s) for s in stems):
            return rest, w
    for rest, w, before in ways:  # a joined name may be another word by chance: val-id, tur-no
        if (len(rest) > 3 or not rest.isascii() or "_" in name or rest in THREE_LETTERS) and _other_form(rest, table, same or w not in ENGLISH_KEY_WORDS) \
                or _ends_short(rest, table):
            return rest, w
    return stem, suf


@lru_cache(NAMES_KEPT)
def role_of(col: str, table: str) -> tuple[str, str]:
    """The word for a role that a column begins with, and what else its name speaks of: parent_post_id -> ("parent", "post"), manager_id -> ("manager",
    ""). ("", "") when there is none, or when it is this table that it speaks of: parent_order_id in orders, parent_dept_id in departments."""
    stem = split_for(col, table)[0]
    role = max((r for r in SELF_REFERENCE_ROLES if stem == r or stem.startswith(r + "_")), key=len, default="")
    what = stem[len(role) + 1:] if role else ""
    if what and (any(stem.endswith("_" + s) for s in table_stems(table)) or _ends_short(stem, table)):
        return "", ""
    return role, what


def name_words(col: str) -> set[str]:
    """What is left of the name of a column without the word for a key in it, in every way to read it: authorid -> {"author"}."""
    return {rest for rest, _, _ in _parted(normalize(col))}


def has_key_word(col: str) -> bool:
    """There is a word for a key in it, in any language, or the end of another word that looks like one (paid)."""
    return bool(_parted(normalize(col)))


@lru_cache(NAMES_KEPT)
def names_key(table: str, col: str) -> bool:
    """The column is called after this table, and like a key: customer_id, custid, customerno, cod_cliente."""
    stem, suf = split_for(col, table, True)
    return bool(suf) and (stem in table_stems(table) or _other_form(stem, table, True))


@lru_cache(NAMES_KEPT)
def names_table(table: str, col: str) -> bool:
    """...or with a word before it for what the other row is to this one: billing_customer_id."""
    stem, suf = split_for(col, table, True)
    return bool(suf) and (names_key(table, col) or any(stem.endswith("_" + s) for s in table_stems(table)))


@lru_cache(NAMES_KEPT)
def counts_rows(col: str) -> bool:
    """sr_no, row_number, index: a column that only counts the rows of its table, whatever else is in it."""
    n = normalize(col)
    return n in ROW_NUMBERS or any(rest in ROW_WORDS for rest in (split_key_suffix(col)[0], *(x[0] for x in _parted(n)))) and n not in ROW_WORDS


def without_beginning(names: list[str]) -> list[str]:
    """The names without a short beginning that all of them have: c_custkey, c_name, c_phone -> custkey, name, phone. It says nothing about a column."""
    plain_names = [normalize(n) for n in names]
    first = {n.partition("_")[0] for n in plain_names}
    if len(names) < 3 or len(first) > 1 or not 1 <= len(one := first.pop()) <= 3 or one in KEY_WORDS or not all(n[len(one) + 1:] for n in plain_names):
        return names
    return [n[len(one) + 1:] for n in plain_names]


@lru_cache(NAMES_KEPT)
def like_a_key(name: str) -> bool:
    """Named like a key in another language or in one word, without a table to compare it with: rechnungsnummer, cislo_faktury, salesrepid."""
    return any(not (before and (w in COUNTS or w == "key")) and w not in ("ma", "so") and ("_" + w in name or w + "_" in name or not before and w != "no")
               for _, w, before in _parted(name))


def name_support(child_table: str, child_col: str, parent_table: str, parent_col: str) -> tuple[float, str]:
    """How well the names support `child_table.child_col -> parent_table.parent_col`.

    Returns (score 0..1, a plain-English reason). Score 0 means the names give no support at all.
    """
    same, same_table = normalize(child_col) == normalize(parent_col), normalize(child_table) == normalize(parent_table)
    c, p, stems = normalize(child_col), normalize(parent_col), table_stems(parent_table)
    cstem, csuf = split_for(child_col, parent_table, same)
    pstem, psuf = split_for(parent_col, parent_table, True)
    p_generic = is_generic(parent_col)
    pname = f"{parent_table}.{parent_col}"

    # A column named after its own table is that table's key: category.category_id does not point at film_category.film_id, even though
    # "category" is also a name of film_category (found on Sakila). When only the last word is the same (user_roles.role_id), it can be a
    # reference as well: keys.py looks at the values.
    own, key = split_for(child_col, child_table, True)
    if key and (same_table or not same) and own in (table_stems if same_table else whole_names)(child_table):
        return 0.0, f"'{child_col}' is named after its own table {child_table}, so it is that table's own key"

    if same:
        if p_generic:
            return 0.0, f"both columns are named '{child_col}', which says nothing about what they refer to"
        if pstem in stems:
            return 1.0, f"same column name '{child_col}', and it names table {parent_table}"
        if contact_name(child_col):
            return 0.3, f"same column name '{child_col}' in both tables, but it holds contact details, not keys"
        if psuf and _other_form(pstem, parent_table, True):
            return 0.9, f"same column name '{child_col}', and it is called after table {parent_table}"
        if not id_like_name(child_col) and not like_a_key(c):
            return 0.3, f"same column name '{child_col}' in both tables, but it is not named like a key or code"
        return 0.8, f"same column name '{child_col}' in both tables"

    if cstem in stems and same_table:
        return 0.0, f"'{child_col}' is the name of its own table"  # time_dim.t_time is a time, and refers to no other row
    if cstem in stems:
        if csuf and (p_generic or pstem in stems or csuf == psuf or pstem == cstem or names_key(parent_table, parent_col)):
            return 1.0, f"'{child_col}' names table {parent_table} and its key {pname}"
        if not csuf:
            return 0.85, f"'{child_col}' is the name of table {parent_table}"
        return 0.7, f"'{child_col}' names table {parent_table}, but a different kind of key than {pname}"

    # Role prefix: billing_customer_id -> customers, parent_order_id -> orders. Only for key-like names:
    # UnitsOnOrder is a count, not a link to Orders (found on Northwind).
    for stem in _stems_in_order(parent_table):
        if (cstem.endswith("_" + stem) and (csuf or reference_name(child_col))
                and (p_generic or not csuf or csuf == psuf or pstem in stems)):
            return 0.9, f"'{child_col}' ends with '{stem}', a name of table {parent_table}"

    if same_table:
        # parent, manager_id, next_order_id, parent_category; but not lead_time, head_count or previous_price
        if cstem in SELF_REFERENCE_ROLES or any(cstem.startswith(r + "_") and (csuf or cstem[len(r) + 1:] in stems) for r in SELF_REFERENCE_ROLES):
            return 0.8, f"'{child_col}' is a typical name for a link back into the same table"

    if psuf and c.endswith("_" + p) and names_key(parent_table, parent_col):  # customers_idcustomers -> idcustomers
        return 0.9, f"'{child_col}' ends with '{parent_col}', the key of table {parent_table}"

    # billing_customer_ref -> customer_ref; but only for key-like parent names: BillingAddress is not a link to
    # Customer.Address (found on Chinook)
    if (not p_generic and pstem and (reference_name(parent_col) or psuf) and (csuf or reference_name(child_col))
            and (c.endswith("_" + p) or cstem.endswith("_" + pstem))):
        return 0.6, f"'{child_col}' ends with the parent column name '{parent_col}'"

    # iso_country -> countries.code, home_airport -> airports.ident: the last word is the parent table and the
    # parent column is named like a key, but the column itself is not, so the values must back it up (keys.py)
    if not csuf and "_" in cstem and not same_table and (reference_name(parent_col) or p_generic):
        for stem in _stems_in_order(parent_table):
            if cstem.endswith("_" + stem):
                return WEAK_TABLE_NAME, f"'{child_col}' ends with '{stem}', a name of table {parent_table}"

    if csuf and "_" not in cstem and _other_form(cstem, parent_table, csuf not in ENGLISH_KEY_WORDS):
        return SHORT_NAME, f"'{child_col}' looks like a short form of table {parent_table}"
    if csuf and (p_generic or pstem in stems or csuf == psuf) and _ends_short(cstem, parent_table):
        return SHORT_AFTER, f"'{child_col}' ends with a short form of table {parent_table}"

    if same_table and csuf and p_generic:
        return 0.3, f"'{child_col}' looks like a key column, inside the same table"

    if csuf and not p_generic and pstem and _similar(cstem, pstem):
        return 0.4, f"'{child_col}' and '{parent_col}' are similar names"
    if csuf and "_" not in cstem and any(_similar(cstem, stem) for stem in _abbreviation_stems(parent_table)):
        return 0.4, f"'{child_col}' is written nearly like table {parent_table}, but it can be another word"

    return 0.0, "the names give no support"
