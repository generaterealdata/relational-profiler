"""Values that look wrong, found in every column without a rule from the user: broken letters, stand-ins for "not known", what a
spreadsheet has changed, one word spelled in two ways, codes that are not written like the others, numbers far from all the rest.
rowchecks.py does the same for whole rows.

Every result has the form of a rule (rules.rule_result), one per column and kind of mistake. With confidence "high" the values
themselves show the mistake, and it is a finding. With "medium" it may well be right, and it is listed in its section only.

All checks look for a column that is regular but for a few values. They stay silent when the exceptions are many (that is how the
column is then), when there are too few values to know what is regular, and in columns where anything goes (comments). Values of
personal columns are never quoted in a sentence, so a finding reads the same whatever is masked.
"""

from __future__ import annotations

import datetime as _dt
import re
import unicodedata
from fnmatch import fnmatchcase

from .loader import FIRST_DAY, LAST_DAY, MESSY_FORMATS, WIDE, Column, Database, Table, qi, ql, set_aside, stack
from .messy import (DAYLIKE, INFINITE, LONG_NUMBER, MAYBE_NULL_WORDS, NULL_WORDS, SHEET_ERROR, UNKNOWN_WORDS, ZERO_DAY, among_codes, mostly_numbers, read_strays,
                    text_counts, without_dates)
from .names import contact_name, normalize, reference_name, singular
from .rules import EXAMPLES, _Ctx, _words, rule_result
from .sqltext import (engine, sql_contains, sql_infinite, sql_is_one_of, sql_length, sql_literal, sql_name, sql_no_days, sql_no_match, sql_readable, sql_table,
                      sql_when)
from .util import example, json_value, n_of, percent

MANY = 20_000  # different values that are looked at one by one
LISTED = 30  # different values that a query may name
FEW_VALUES = 20  # a column needs so many values before anything counts as regular

# Names of columns where anything can stand
FREE = {"comment", "comments", "note", "notes", "description", "desc", "descr", "text", "message", "body", "remark", "remarks", "content",
        "contents", "summary", "bio", "biography", "review", "feedback", "detail", "details", "abstract", "story", "html", "json", "xml",
        "sql", "query", "log", "payload", "subject", "question", "answer", "instruction", "synopsis", "lyrics", "special", "feature",
        "formula", "regex", "pattern", "snippet", "headline", "caption", "quote", "reason", "info", "plot", "abstract"}
PLACES = {"city", "town", "municipality", "country", "state", "province", "region", "county", "district", "continent", "nationality"}
PEOPLE = {"name", "firstname", "lastname", "surname", "company", "customer", "contact", "street", "address", "email", "mail", "phone",
          "supplier", "vendor", "manufacturer", "brand", "employer"}
OTHER_NAMES = {"name", "brand"}  # not only people and companies: a package, a product or a band can be called Test


# ------------------------------------------------------------------ characters that should not be there

_BYTES = {bytes([b]).decode("cp1252", "ignore"): b for b in range(0x80, 0xA0)}  # what Windows shows for these bytes
_BYTES.pop("", None)
_LETTERS = {chr(b): ch for ch, b in _BYTES.items()}
_WINDOWS = "".join(_BYTES)
_MAC = {bytes([b]).decode("mac_roman"): b for b in range(0x80, 0x100)}  # what a Mac shows for these bytes
_MAC_RE = re.compile("\u221a[" + "".join(ch for ch, b in _MAC.items() if b < 0xC0) + "]|\u201a\u00c4[" + "".join(ch for ch, b in _MAC.items() if b < 0xC0) + "]")
_TWO_BYTES = "[\u00c2-\u00f4][" + r"\x80-\xbf" + _WINDOWS + "]"
_BROKEN = _TWO_BYTES + "|" + _MAC_RE.pattern
_UNSEEN = "[" + r"\x01-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\xa0\xad" + "\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]"
_BREAK = r"[\t\r\n" + "\u2028\u2029]"
_HTML = (r"&(?:amp|lt|gt|quot|apos|nbsp|#[0-9]{2,5}|#x[0-9a-fA-F]{2,4}|[aeiouAEIOU](?:uml|acute|grave|circ|tilde)|szlig|[cC]cedil|"
         r"[nN]tilde);|</?(?i:br|p|b|i|u|strong|em|div|span|li|ul|ol|table|tr|td|font|h[1-6]|a|img)(?: [^<>]*)?/?>")
_MONTHS = ("jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec|mrz|mär|mai|okt|dez|janv|févr|mars|avr|juin|juil|août|ene|abr|ago|dic|gen|"
           "mag|giu|lug|set|ott")
_SHEET = r"^\s*(?:#(?:REF!|VALUE!|DIV/0!|NAME\?|NUM!|NULL!|SPILL!|CALC!)|#{3,})\s*$"
_SHORT = r"^\s*[1-9](?:[.,][0-9]+)?[eE]\+[0-9]{2}\s*$"
_DAY = rf"^\s*(?i:[0-9]{{1,2}}[-. ]{{1,2}}(?:{_MONTHS})\.?|(?:{_MONTHS})\.?[- ][0-9]{{2}})\s*$"
_LETTER_GONE = r"[a-zß-ÿ]\?[a-zß-ÿ]"
_LOST = ("\ufffd", "ï¿½", "Ã¯Â¿Â½", "ÔøΩ")  # the sign for a letter that was lost, and what it becomes when it is saved in the wrong way again
ODD_LONG = "|".join((_BROKEN, _LOST[0], _LOST[3], _UNSEEN, _HTML))
ODD = "|".join((ODD_LONG, _BREAK, _SHEET, _SHORT, _DAY, _LETTER_GONE))

_TWO_BYTES_RE, _UNSEEN_RE, _BREAK_RE, _HTML_RE = re.compile(_TWO_BYTES), re.compile(_UNSEEN), re.compile(_BREAK), re.compile(_HTML)
_SHORT_RE, _DAY_RE, _GONE_RE = re.compile(_SHORT), re.compile(_DAY), re.compile(_LETTER_GONE)
_UNSEEN_NAMES = {0xA0: "no-break space", 0x200B: "zero-width space", 0xFEFF: "byte order mark", 0xAD: "soft hyphen", 0x2060: "word joiner"}
_ENDS = "™®»”“’…–—ªº"  # they stand behind a word in capitals, too: «CAFÉ», SOUFFLÉ™
_SIGNS = set("–—‘’‚“”„†•…‰‹›€™¡¢£¥§©ª«®°±²³´·¹º»¼½¾¿×÷\xa0\xad")  # signs that texts have, besides letters


def _byte(ch: str) -> int | None:
    return _BYTES.get(ch) or (ord(ch) if 0x80 <= ord(ch) <= 0xFF else None)


def repaired(text: str) -> tuple[str, set[str]] | None:
    """A text that was saved in one encoding and read in another (CafÃ©): what it was (Café), and the pieces that are wrong."""
    if text.isascii():
        return None
    out, pieces, sure, i = [], [], False, 0
    while found := _TWO_BYTES_RE.search(text, i):
        out.append(text[i:found.start()])
        i = found.start()
        first = ord(text[i])
        size = 2 if first <= 0xDF else 3 if first <= 0xEF else 4
        part, meant = [_byte(ch) for ch in text[i:i + size]], None
        if len(part) == size and all(b is not None and 0x80 <= b <= 0xBF for b in part[1:]):
            try:
                meant = bytes(part).decode("utf-8")
            except UnicodeDecodeError:
                pass
        before, after = text[i - 1:i], text[i + size:i + size + 1]
        if meant and size == 2 and text[i + 1] in _ENDS and not before.islower() and not after.isalpha():
            meant = None  # a real word with a sign behind it
        if meant and not 0x80 <= ord(meant[0]) < 0xA0:
            pieces.append(text[i:i + size])
            out.append(meant)
            sure = sure or first in (0xC2, 0xC3) or first in (0xE2, 0xEF, 0xF0) and size == len(pieces[-1]) and part[1] in (0x80, 0x82, 0x84, 0xBB, 0xBF, 0x9F) \
                or size == 2 and (before.isascii() and before.islower() or after.isascii() and after.islower())
            i += size
        else:
            out.append(text[i])
            i += 1
    out.append(text[i:])
    if pieces and (sure or len(pieces) >= 2):
        fixed = "".join(out)
        again = repaired(fixed)  # saved in the wrong way twice
        fixed = again[0] if again else fixed
        return (fixed, set(pieces)) if all(ch.isalnum() or ch in _SIGNS or ch == "\ufffd" for ch in fixed if not ch.isascii()) else None
    if odd := set(text) & set(_LETTERS):  # Windows-1252, read as Latin-1
        return "".join(_LETTERS.get(ch, ch) for ch in text), odd
    mac = {m[0] for m in _MAC_RE.finditer(text) if m[0][0] != "\u221a" or (text[m.start() - 1:m.start()] + text[m.end():m.end() + 1]).isalpha()}
    if mac:  # a Mac read it as Mac Roman
        return _MAC_RE.sub(lambda m: bytes(_MAC[ch] for ch in m[0]).decode("utf-8", "replace") if m[0] in mac else m[0], text), mac
    return None


def visible(v, limit: int = 60, at: int = 0) -> str:
    """A value for an example, with a mark for every character that cannot be seen. at: the place in a long text that matters."""
    text = str(v)
    if len(text) > limit and at > limit // 2:
        text = "…" + text[at - limit // 3:]
    text = re.sub(f"{_UNSEEN}|{_BREAK}", lambda m: {"\n": "[line break]", "\r": "", "\t": "[tab]"}.get(m[0], f"[U+{ord(m[0]):04X}]"), text)
    return json_value(text, limit)


def _first(v: str, pieces) -> int:
    """Where the first of these pieces stands."""
    return min((i for p in pieces if (i := v.find(p)) >= 0), default=0)


_ADDRESS = re.compile(r"[^\s@,;:<>()\"']+@[^\s@,;:<>()\"']+\.[^\s@,;:<>()\"']{2,}")


def _listed(values, limit: int = 3) -> str:
    """'a', 'b' and 2 more. An e-mail address is personal wherever it stands, so a sentence does not show it."""
    shown = [f"'{visible(_ADDRESS.sub('[e-mail address]', str(v)), 40)}'" for v in values[:limit]]
    more = len(values) - len(shown)
    return ", ".join(shown) + f" and {more:,} more" if more else " and ".join([", ".join(shown[:-1]), shown[-1]] if len(shown) > 1 else shown)


# ------------------------------------------------------------------ forms with a rule of their own

EMAIL = r"[^@[:space:],;:<>()]+@([^@[:space:].,;:<>()]+\.)+[^@[:space:].,;:<>()]{2,}"
_OCTET = r"(25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])"
FORMS = {  # what the values are: (their pattern, how many must fit it)
    "e-mail addresses": (EMAIL, 0.9),
    "UUIDs": (r"[{]?[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}[}]?", 0.95),
    "IP addresses": (rf"({_OCTET}\.){{3}}{_OCTET}(/[0-9]{{1,2}})?|(([0-9a-fA-F]{{1,4}}:){{7}}[0-9a-fA-F]{{1,4}}|[0-9a-fA-F:]*::[0-9a-fA-F:.]*)(/[0-9]{{1,3}})?", 0.95),
    "web addresses": (r"https?://[^[:space:]]+", 0.95),
}
ONE_OF = {"e-mail addresses": "an e-mail address", "UUIDs": "a UUID", "IP addresses": "an IP address", "web addresses": "a web address",
          "numbers": "a number"}


def _digits_ok(kind: str, v: str) -> bool:
    """The last digit of these numbers is worked out from the others, so a slip of the finger shows."""
    x = re.sub(r"[ \-]", "", v).upper()
    if kind == "IBAN":
        if not re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}", x):
            return False
        return int("".join(str(int(ch, 36)) for ch in x[4:] + x[:4])) % 97 == 1
    if kind == "ISBN" and len(x) == 10:
        return bool(re.fullmatch(r"[0-9]{9}[0-9X]", x)) and sum((10 - i) * (10 if ch == "X" else int(ch)) for i, ch in enumerate(x)) % 11 == 0
    if not x.isdigit():
        return False
    if kind == "card number":
        return 12 <= len(x) <= 19 and sum(sum(divmod(int(ch) * 2, 10)) if i % 2 else int(ch) for i, ch in enumerate(reversed(x))) % 10 == 0
    return len(x) in (8, 12, 13, 14) and sum(int(ch) * (3 if i % 2 else 1) for i, ch in enumerate(reversed(x))) % 10 == 0


CHECKED = {"IBAN": r"[A-Z]{2}[0-9]{2}[A-Z0-9 ]{11,40}", "ISBN": r"[0-9][0-9 \-]{8,15}[0-9Xx]", "EAN or UPC": r"[0-9]{8}|[0-9]{12,14}",
           "card number": r"[0-9]([ \-]?[0-9]){12,18}"}


# ------------------------------------------------------------------ stand-ins

LOW_DAYS = ("0001-01-01", "1753-01-01", "1800-01-01", "1899-12-30", "1899-12-31", "1900-01-01", "1901-01-01", "1904-01-01", "1970-01-01")
HIGH_DAYS = ("2099-12-31", "2100-01-01", "2199-12-31", "2222-02-22", "2999-12-31", "3000-01-01", "3999-12-31", "9999-01-01", "9999-12-30",
             "9999-12-31")
OPEN_END = {"end", "ends", "ended", "until", "to", "thru", "through", "expires", "expiry", "expiration", "valid", "termination", "last"}
LIMITS = {32767: "16", 65535: "16", 2147483647: "32", 4294967295: "32", -2147483648: "32", 9223372036854775807: "64"}
SIGNED = {"balance", "change", "delta", "diff", "difference", "profit", "margin", "temperature", "temp", "tmin", "tmax", "tmean", "tavg", "offset", "timezone", "tz", "gmt", "utc",
          "lat", "lon", "lng", "latitude", "longitude", "altitude", "alt", "elevation", "elev", "score", "direction", "sign", "adjustment", "variance", "growth",
          "deviation", "delay", "x", "y", "z", "depth", "net", "result", "gap", "drift", "lag", "level", "correction", "gain", "loss", "return",
          "returns", "shift", "bias", "skew", "slope", "coefficient", "coef", "log", "index", "rank", "position", "order", "month", "day", "year"}
TESTS = {"test", "testing", "test test", "testtest", "test user", "test customer", "test name", "test1", "test 1", "asdf", "asdfg", "asdfgh", "asdasd",
         "qwerty", "qwertz", "xxx", "xxxx", "xxxxx", "dummy", "foobar", "lorem ipsum", "delete me", "do not use", "max mustermann", "john doe", "jane doe"}
_MADE_UP = re.compile(r"0*(\d)\1{4,}|0?1?234567(89?0?)?.*|(test|dummy|fake|none|no-?reply|no-?e?mail|unknown|example|asdf|qwert|xxx?|abc?|na|n/a|null|foo|user)"
                      r"[0-9]*(@.*)?|[^@]*@(test|example|none|nomail|noemail|fake|dummy|xxx?|abc?|asdf|na)\.[a-z]+", re.I)


def made_up(v: str) -> bool:
    """What people type to get past a field that must be filled: 0000000, 123456789, test@test.com."""
    x = v.strip()
    return bool(_MADE_UP.fullmatch(x) or _MADE_UP.fullmatch(re.sub(r"[ ().+/\-]", "", x)))


# ------------------------------------------------------------------ ranges

BOUNDS = {"latitude": (-90, 90), "lat": (-90, 90), "longitude": (-180, 180), "lng": (-180, 180), "lon": (-180, 180), "age": (0, 130),
          "month": (1, 12), "quarter": (1, 4)}
SIZES = {"weight", "height", "width", "length", "size", "area", "volume", "distance", "duration", "age", "capacity", "population"}
PRICES = {"price", "cost", "fee", "salary", "wage", "rent"}
AMOUNTS = {"quantity", "qty", "units", "stock", "pieces"}
PAST = {"birth", "born", "dob", "birthday", "birthdate"}
DONE = {"created", "registered", "registration", "signup", "signed", "joined", "updated", "modified", "inserted", "paid", "received", "shipped",
        "delivered", "ordered", "returned", "closed", "completed", "cancelled", "canceled", "visited", "sold", "sent", "opened", "logged",
        "order", "invoice", "payment", "transaction", "purchase", "sale", "login", "seen"}
PLANNED = {"due", "planned", "expected", "estimated", "scheduled", "next", "until", "expires", "expiry", "end", "deadline", "target", "valid", "from",
           "to", "required", "promised", "forecast", "start", "begin", "eta", "renewal", "delivery", "release"}


def _days(v) -> int:
    """A date or a time as a number of days."""
    return (v.date() if isinstance(v, _dt.datetime) else v).toordinal()


def _number(x) -> str:
    x = float(x)
    return f"{x:.6g}" if abs(x) >= 1e15 else f"{int(x):,}" if x.is_integer() else f"{x:,.6g}" if abs(x) < 1e5 else f"{x:,.2f}".rstrip("0").rstrip(".")


# ------------------------------------------------------------------ how a value is spelled

_JOINTS = re.compile(r"(?<=[^\W\d_])[\s.,'’`´_\-]+(?=\w)|(?<=\w)[\s.,'’`´_\-]+(?=[^\W\d_])|(?<=[^\W\d_])[.,\s]+$|^\s+|\s+$")
_BASE = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789", "A" * 26 + "a" * 26 + "9" * 10)


def spelled(v: str) -> str:
    """The value without what people write in more than one way: capitals, dots, hyphens, spaces between words. What stands
    between digits stays (10-20), and so do the signs behind a word (BBB-, C++)."""
    return _JOINTS.sub("", _JOINTS.sub("", _UNSEEN_RE.sub(" ", v).casefold()))


def _no_accents(v: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", v) if not unicodedata.combining(ch))


def _written_as(text: str) -> str:
    """The SQL for what a code looks like: A for a capital, a for a small letter, 9 for a digit."""
    for of, to in (("[A-Z]", "A"), ("[a-z]", "a"), ("[0-9]", "9")):
        text = f"regexp_replace({text}, '{of}', '{to}', 'g')"
    return text


def _skeleton(shape: str) -> str:
    """AA-9999 -> A-9: what is left of a shape when the length of its parts does not count."""
    return re.sub(r"(.)\1+", r"\1", shape)


# ------------------------------------------------------------------ one table

class Look:
    """One table while its values are looked at. The results are in `out`."""

    def __init__(self, ctx: _Ctx, t: Table, today: _dt.date):
        self.ctx, self.t, self.today, self.out = ctx, t, today, []
        self.named: dict[str, set[str]] = {}  # column -> texts that a check has reported: the next checks leave them alone
        self._seen: dict[str, list] = {}

    # --- small helpers
    def ask(self, sql: str, params=()) -> list:
        return self.ctx.db.con.execute(sql, params).fetchall()

    def count(self, where: str) -> int:
        return self.ask(f"SELECT count(*) FROM {self.t.sql} WHERE {where}")[0][0]

    def tally(self, conditions: list[str], source: str | None = None) -> list[int]:
        out = []
        for i in range(0, len(conditions), WIDE):
            part = ", ".join(f"count(*) FILTER (WHERE {x})" for x in conditions[i:i + WIDE])
            out += self.ask(f"SELECT {part} FROM {source or self.t.sql}")[0]
        return out

    def values(self, c: Column) -> list[tuple[str, int]]:
        """The different texts of a column with their number of rows, the most frequent first; nothing when there are too many."""
        if c.distinct > MANY:
            return []
        if c.name not in self._seen:
            self._seen[c.name] = self.ask(f"SELECT {qi(c.name)}, count(*) FROM {self.t.sql} WHERE {qi(c.name)} IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1")
        gone = self.named.get(c.name, ())
        return [x for x in self._seen[c.name] if x[0] not in gone]

    def quotes(self, c: Column) -> bool:
        """Its values may stand in a sentence."""
        return self.ctx.include_values and not self.ctx.personal(self.t, c)

    def shows(self, *cols: Column) -> bool:
        return self.ctx.values_ok(self.t.name, *(c.name for c in cols))

    def is_link(self, c: Column) -> bool:
        return (self.t.name, c.name) in self.ctx.link_children

    def examples(self, c: Column, where: str, more=None, by: str | None = None, at=None) -> list[dict]:
        """Some of the rows: their key and the value. more(value): further cells, such as what it should be; at(value): the place in a
        long text that matters."""
        if not self.shows(c):
            return []
        told, out = self.ctx.told_by(self.t), []
        for k, v in self.ask(f"SELECT {self.ctx.key_expr(self.t)}, {qi(c.name)} FROM {self.t.sql} WHERE {where} "
                             f"ORDER BY {by or self.ctx.by_key(self.t) + ', 2'} LIMIT {EXAMPLES}"):
            cell = {c.name: visible(v, at=at(v) if at else 0) if isinstance(v, str) else json_value(v)}
            rest = more(v) if more else {}
            out.append(example(json_value(k), cell, **rest) if told and told != [c.name] else {**cell, **rest})
        return out

    def is_one_of(self, c: Column, texts: list[str], case: bool = False) -> tuple[str, str | None]:
        """(the condition for DuckDB, the same for the reader: None when it would be too long or show what is hidden)"""
        shown = sql_is_one_of(c, texts, case=case) if len(texts) <= LISTED and self.shows(c) else None
        return f"{qi(c.name)} IN ({', '.join(map(ql, texts))})", shown

    def add(self, kind: str, what: str, c: Column | None, summary: str, n: int, rule: str, evidence=(), shown: str | None = None,
            sure: bool = True, examples=(), of: int | None = None, cols=None, sql: str | None = None) -> None:
        t, evidence = self.t, list(evidence)
        if t.sampled:
            evidence.append(f"only {n_of(t.sampled['rows_read'], 'row')} of {t.name} {'was' if t.sampled['rows_read'] == 1 else 'were'} read, so there may be more")
        sql = sql or (f"SELECT *\nFROM {sql_table(t.name)}\nWHERE {shown};" if shown else None)
        self.out.append(rule_result(kind, f"{t.name}.{c.name} {what}" if c else f"{t.name} {what}", t.name, cols or ([c.name] if c else []), rule,
                                    "high" if sure else "medium", evidence, of if of is not None else c.non_null if c else t.row_count, n,
                                    list(examples), sql, summary))

    def report_texts(self, kind: str, what: str, c: Column, texts: list[str], say, rule: str, evidence=(), sure: bool = True, more=None,
                     case: bool = False, quote: bool = False) -> None:
        """A result about some texts of a column. say(number of rows, "'a' and 'b'" or ""): the sentence. quote: they are nobody's name or address."""
        where, shown = self.is_one_of(c, texts, case)
        n = self.count(where)
        self.named.setdefault(c.name, set()).update(texts)
        self.add(kind, what, c, say(n, _listed(texts) if self.quotes(c) or quote and self.ctx.include_values else ""), n, rule, evidence, shown, sure,
                 self.examples(c, where, more))

    # --- which columns
    def texts(self) -> list[Column]:
        return [c for c in self.t.columns if c.is_text and c.kind == "text" and c.non_null and not _secret(c)]

    def numbers(self) -> list[Column]:
        return [c for c in self.t.columns if c.kind in ("integer", "decimal") and not c.is_text and c.non_null >= FEW_VALUES and c.low is not None
                and c.high is not None and not c.id_like and not _secret(c) and not self.is_link(c) and c.name != self.ctx.key(self.t)]

    def dates(self) -> list[Column]:
        return [c for c in self.t.columns if c.kind in ("date", "timestamp") and not c.is_text and c.non_null >= FEW_VALUES and c.low is not None]

    def run(self) -> list[dict]:
        for c in self.t.columns:
            if c.strays:
                self.strays(c)
        self.odd_characters()
        self.words_for_empty()
        self.forms()
        texts = self.texts()
        for c in texts:
            self.days_that_are_none(c)
            self.numbers_that_are_none(c)
            self.stand_in_texts(c)
            self.in_the_wrong_column(c)
            self.code_format(c)
            self.spellings(c)
            self.cut_off(c)
        for c in self.numbers():
            self.stand_in_numbers(c)
            self.ranges(c)
            self.far_numbers(c)
        self.no_place()
        for c in self.dates():
            self.stand_in_days(c)
            self.far_days(c)
            self.future(c)
        return self.out

    # --- values of another type
    def strays(self, c: Column) -> None:
        s = c.strays
        n, what, texts = s["rows"], s["what"], [v for v, _ in s["values"]]
        said = f": {_listed(texts)}" if self.quotes(c) else ""
        endless = all(INFINITE.fullmatch(v) for v in texts)
        shown = None if not self.shows(c) else sql_infinite(c) if s.get("infinite") else sql_no_days(c, texts) if c.gaps else sql_is_one_of(c, texts, trim=True)
        if shown and engine() == "sqlite" and any(INFINITE.fullmatch(v) for v in texts):  # an infinite number there is not the text inf
            shown = f"({shown} OR {sql_infinite(c)})"
        examples = self._stray_rows(c) if self.shows(c) else []
        if all(SHEET_ERROR.fullmatch(v) for v in texts):
            self.add("spreadsheet", "spreadsheet errors", c, f"{n_of(n, 'value')} of {s['of']:,} {'is an error' if n == 1 else 'are errors'} of a "
                     f"spreadsheet{said}", n, f"{c.name} holds {what}", ["a formula in the spreadsheet did not work when the file was saved",
                     f"the column was read as {what} without them"], shown, examples=examples, of=s["of"])
        elif s.get("late"):
            self.add("wrong_type", "no dates", c, f"{n:,} of {n_of(s['of'], 'value')} {'has' if n == 1 else 'have'} a year after 9999{said}", n,
                     f"the years of {c.name} have four digits", ["probably a slip of the finger in the year", "the column was read without them"], shown,
                     examples=examples, of=s["of"])
        else:
            self.add("wrong_type", f"no {what}", c, f"{n:,} of {n_of(s['of'], 'value')} {f'is not a {what[:-1]}' if n == 1 else f'are not {what}'}{said}",
                     n, f"{c.name} holds {what}", ["a division by zero gives such a value"] * endless + ["MySQL writes 0000-00-00 for a date that was missing or "
                     "wrong"] * all(v.startswith(ZERO_DAY) for v in texts) + [f"the column was read as {what} without them"],
                     shown, examples=examples, of=s["of"])

    def _stray_rows(self, c: Column) -> list[dict]:
        """For each of the values that were set aside, the first row that has it."""
        told, x = self.ctx.told_by(self.t), f"trim(CAST({set_aside(c)} AS VARCHAR))"
        rows = self.ask(f"SELECT k, v, n FROM (SELECT {self.ctx.key_expr(self.t)} AS k, {x} AS v, count(*) OVER (PARTITION BY {x}) AS n, "
                        f"row_number() OVER (PARTITION BY {x} ORDER BY {self.ctx.by_key(self.t)}) AS place FROM {self.t.every} "
                        f"WHERE {x} IN ({', '.join(ql(v) for v, _ in c.strays['values'])})) WHERE place = 1 ORDER BY n DESC, v LIMIT {EXAMPLES}")
        return [example(json_value(k), {c.name: visible(v)}, rows=n) if told and told != [c.name] else {c.name: visible(v), "rows": n} for k, v, n in rows]

    def days_that_are_none(self, c: Column) -> None:
        """A text column of a source with types that holds dates, but for a few (0000-00-00, 2023-02-30, next week)."""
        if not c.dateish or c.non_null < FEW_VALUES:
            return
        probe = Column(c.name, c.position, "text", "VARCHAR")
        counts = text_counts(self.ctx.db.con, self.t.sql, [probe])[c.name]
        read_strays(self.ctx.db.con, self.t.sql, probe, qi(c.name), counts, c.non_null)
        if not probe.strays or probe.strays["what"] != "dates":
            return
        texts = [v for v, _ in probe.strays["values"]]
        why = "these days do not exist, so" if all(DAYLIKE.fullmatch(v) for v in texts) else "because of " + ("this one" if len(texts) == 1 else "these")
        self.report_texts("wrong_type", "no dates", c, texts, lambda n, said: f"{n:,} of {n_of(c.non_null, 'value')} "
                          f"{'is not a date' if n == 1 else 'are not dates'}{f': {said}' if said else ''}", f"{c.name} holds dates",
                          [f"{why} the column was kept as text and left out of the date checks"])

    def numbers_that_are_none(self, c: Column) -> None:
        """A text column that holds numbers, but for a few values (35 EUR), where the text had to be kept: in a database, whose SQL would stop at them, and
        where the user's own conditions need the text. Everywhere else the numbers were read (messy.read_strays)."""
        db, q = self.ctx.db, qi(c.name)
        kept = c.name.lower() in db.read.as_text
        if self.t.format in MESSY_FORMATS or not (db.server or kept) or c.id_like or c.dateish or c.non_null < FEW_VALUES or self.is_link(c):
            return
        if not mostly_numbers([v for v, in self.ask(f"SELECT {q} FROM {self.t.sql} WHERE {q} IS NOT NULL LIMIT 1000")]):
            return
        probe = Column(c.name, c.position, "text", "VARCHAR")
        counts = text_counts(db.con, self.t.sql, [probe])[c.name]
        without_dates(counts, numbers=False)
        read_strays(db.con, self.t.sql, probe, q, counts, c.non_null)
        if not (s := probe.strays):
            return
        texts = [v for v, _ in s["values"]]
        where = f"trim({q}) IN ({', '.join(map(ql, texts))})"
        self.named.setdefault(c.name, set()).update(v for v, in self.ask(f"SELECT DISTINCT {q} FROM {self.t.sql} WHERE {where}"))
        why = "your own conditions use its text" if kept else "the database stores it as text"
        n, said = s["rows"], f": {_listed(texts)}" if self.quotes(c) else ""
        self.add("wrong_type", "no numbers", c, f"{n:,} of {n_of(s['of'], 'value')} {'is not a number' if n == 1 else 'are not numbers'}{said}", n,
                 f"{c.name} holds numbers", [f"the column was kept as text, because {why}, and left out of the totals and the checks of numbers"],
                 sql_is_one_of(c, texts, trim=True) if self.shows(c) else None, examples=self.examples(c, where), of=s["of"])

    # --- characters
    def odd_characters(self) -> None:
        cols = self.texts()
        for c, n in zip(cols, self.tally([f"regexp_matches({qi(c.name)}, {ql(ODD_LONG if _free(c) else ODD)})" for c in cols])):
            if n:
                self._odd(c)

    def _odd(self, c: Column) -> None:
        q, free = qi(c.name), _free(c)
        found = self.ask(f"SELECT {q}, count(*) FROM {self.t.sql} WHERE regexp_matches({q}, {ql(ODD_LONG if free else ODD)}) "
                         f"GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT {MANY}")
        fixed, wrong, unseen, breaks, html, lost = {}, {}, set(), set(), set(), []
        rows = dict.fromkeys(("unseen", "breaks", "html", "gone"), 0)
        short, days, errors, gone = [], [], [], []
        for v, n in found:
            if SHEET_ERROR.fullmatch(v.strip()):
                errors.append(v)
            elif _SHORT_RE.search(v):
                short.append(v)
            elif not free and _DAY_RE.search(v):
                days.append(v)
            elif better := repaired(v):
                fixed[v], wrong[v] = better
            elif any(x in v for x in _LOST):
                lost.append(v)
            elif parts := _HTML_RE.findall(v) and [m[0] for m in _HTML_RE.finditer(v)]:
                html |= set(parts)
                rows["html"] += n
            elif (seen := {ch for ch in _UNSEEN_RE.findall(v) if not free or ch < " "}) and not _other_script(v):
                unseen |= seen
                rows["unseen"] += n
            elif not free and _BREAK_RE.search(v):
                breaks |= set(_BREAK_RE.findall(v))
                rows["breaks"] += n
            elif not free and _GONE_RE.search(v) and not re.search(r"[/=&@]", v):
                gone.append(v)
                rows["gone"] += n
        lost += [v for v, x in fixed.items() if "\ufffd" in x]
        fixed = {v: x for v, x in fixed.items() if "\ufffd" not in x}
        if fixed:
            pieces = sorted({p for v in fixed for p in wrong[v]})
            best = min(fixed, key=lambda v: (len(v), v))
            place = _first(best, pieces)
            such = f", such as '{visible(best, 40, place)}' for '{visible(fixed[best], 40, place)}'" if self.quotes(c) else ""
            self._pieces("encoding", "broken letters", c, pieces, lambda n: f"{n_of(n, 'value')} {'has' if n == 1 else 'have'} broken letters{such}",
                         f"the letters in {c.name} are the ones that were typed", ["the file was saved as UTF-8 and read as something else; read it again as UTF-8, "
                         "and the letters are right"], more=lambda v: {"probably": visible((repaired(v) or [v])[0], at=_first(v, pieces))})
        if lost:
            self._pieces("encoding", "lost letters", c, [x for x in _LOST if any(x in v for v in lost)], lambda n: f"{n_of(n, 'value')} "
                         f"{'has' if n == 1 else 'have'} the sign \ufffd in place of a letter that was lost", f"the letters in {c.name} are the ones that were typed",
                         ["the letters were lost when the data was saved in another encoding; only the original has them"])
        if gone and rows["gone"] <= 0.05 * c.non_null and _named(c, PLACES | PEOPLE):
            self.report_texts("encoding", "question marks in words", c, gone, lambda n, said: f"{n_of(n, 'value')} {'has' if n == 1 else 'have'} a question "
                              f"mark inside a word{f' ({said})' if said else ''}, where a letter was probably lost", f"the letters in {c.name} are the ones that were typed",
                              ["a database that cannot store a letter writes a question mark instead"])
        if html and rows["html"] <= (0.05 if free else 0.2) * c.non_null + 1:
            self._pieces("characters", "HTML", c, sorted(html), lambda n: f"{n_of(n, 'value')} {'holds' if n == 1 else 'hold'} pieces of HTML "
                         f"({', '.join(sorted(html)[:3])})", f"{c.name} holds plain text", ["the text was taken from a web page or a form without "
                         "turning it back into plain text"], sure=not free)
        if unseen and (free or rows["unseen"] <= 0.2 * c.non_null + 1):
            names = list(dict.fromkeys(_UNSEEN_NAMES.get(ord(ch), "control character" if ch < " " or "\x7f" <= ch < "\xa0" else "invisible mark")
                                       for ch in sorted(unseen)))
            self._pieces("characters", "invisible characters", c, sorted(unseen), lambda n: f"{n_of(n, 'value')} {'holds' if n == 1 else 'hold'} "
                         f"characters that cannot be seen ({', '.join(names)}), so {'it does' if n == 1 else 'they do'} not match the same text without them",
                         f"{c.name} holds nothing that cannot be seen", ["they come from web pages, spreadsheets and documents"])
        if breaks and rows["breaks"] <= 0.05 * c.non_null + 1 and not _named(c, {"address", "street", "addr", "addresses"}):
            tab = breaks == {"\t"}
            self._pieces("characters", "tabs" if tab else "line breaks", c, sorted(breaks), lambda n: f"{n_of(n, 'value')} {'holds' if n == 1 else 'hold'} a "
                         f"{'tab' if tab else 'line break'}", f"each {c.name} is one line", ["it breaks the file when it is saved as CSV without quotes"])
        self._from_a_sheet(c, errors, short, days)

    def _pieces(self, kind: str, what: str, c: Column, pieces: list[str], say, rule: str, evidence, sure: bool = True, more=None) -> None:
        """A result about pieces of text: every row that holds one of them."""
        where = " OR ".join(f"contains({qi(c.name)}, {ql(p)})" for p in pieces)
        n = self.count(where)
        shown = sql_contains(c, pieces) if len(pieces) <= LISTED else None
        if c.distinct <= MANY:
            self.named.setdefault(c.name, set()).update(v for v, _ in self.values(c) if any(p in v for p in pieces))
        self.add(kind, what, c, say(n), n, rule, evidence, shown, sure, self.examples(c, f"({where})", more, at=lambda v: _first(v, pieces)))

    def _from_a_sheet(self, c: Column, errors: list[str], short: list[str], days: list[str]) -> None:
        if errors:
            self.report_texts("spreadsheet", "spreadsheet errors", c, errors, lambda n, said: f"{n_of(n, 'value')} {'is an error' if n == 1 else 'are errors'} "
                              f"of a spreadsheet{f' ({said})' if said else ''}", f"{c.name} holds text",
                              ["a formula in the spreadsheet did not work when the file was saved"])
        if short:
            q = qi(c.name)
            long, plain = self.tally([f"regexp_full_match(trim({q}), '[0-9]{{{LONG_NUMBER},}}')", f"regexp_full_match(trim({q}), '[0-9]+')"])
            if long and plain + len(short) >= 0.5 * c.non_null:
                self.report_texts("spreadsheet", "shortened numbers", c, short, lambda n, said: f"{n_of(n, 'long number')} {'was' if n == 1 else 'were'} "
                                  f"shortened by a spreadsheet{f' ({said})' if said else ''}, and the last digits are lost", f"{c.name} holds whole numbers",
                                  [f"the others have up to {c.profile['length']['max']} digits", "a spreadsheet shows long numbers this way, and saves them "
                                   "the way it shows them; format the column as text before saving"])
        if (days and c.distinct >= FEW_VALUES and len(days) <= 0.1 * c.distinct and not c.dateish and not _named(c, {"date", "day", "month", "period"})
                and self.tally([f"contains(trim({qi(c.name)}), ' ')"])[0] <= 0.1 * c.non_null):  # codes are one word; a film can be called 13 July
            self.report_texts("spreadsheet", "codes turned into dates", c, days, lambda n, said: f"{n_of(n, 'value')} {'was' if n == 1 else 'were'} probably "
                              f"turned into {'a date' if n == 1 else 'dates'} by a spreadsheet{f' ({said})' if said else ''}", f"{c.name} holds no dates",
                              ["a spreadsheet takes codes such as MAR1 or 3-1 for days; format the column as text before opening the file"])

    # --- forms with a rule of their own
    def forms(self) -> None:
        cols = [c for c in self.texts() if c.non_null >= FEW_VALUES and not self.is_link(c)]
        rx = [(c, what, p, least) for c in cols for what, (p, least) in FORMS.items()] + [(c, k, p, 0.8) for c in cols for k, p in CHECKED.items()]
        # whole numbers kept as text: only the check digits
        rx += [(c, k, p, 0.8) for c in self.t.columns if c.is_text and c.kind == "integer" and c.distinct >= 50 and not self.is_link(c)
               for k, p in CHECKED.items() if k != "IBAN" and c.profile["length"]["max"] >= 8]
        if not rx:
            return
        names, patterns = (list(dict.fromkeys(x)) for x in ((c.name for c, *_ in rx), (p for _, _, p, _ in rx)))
        look = stack([f"trim({qi(n)})" for n in names], f"(SELECT * FROM {self.t.sql} LIMIT 1000)")
        fits = ", ".join(f"count(*) FILTER (WHERE regexp_full_match(v, {ql(p)}))" for p in patterns)
        seen = {names[i]: (n, dict(zip(patterns, held)))
                for i, n, *held in self.ask(f"SELECT i, count(*), {fits} FROM {look} WHERE v IS NOT NULL GROUP BY i")}
        done = set()
        for c, what, p, least in rx:
            n, held = seen.get(c.name, (0, {}))
            if c.name in done or not n or held[p] < least * n:
                continue
            if what in FORMS:
                done.add(c.name)
                self._form(c, what, p, least)
            elif c.distinct >= 50:
                if self._check_digits(c, what):
                    done.add(c.name)

    def _form(self, c: Column, what: str, pattern: str, least: float) -> None:
        q = qi(c.name)
        where = f"NOT regexp_full_match(trim({q}), {ql(pattern)}) AND trim({q}) <> ''"
        n, blank = self.tally([where, f"trim({q}) = ''"])
        if not n or n > (1 - least) * c.non_null + 1:
            return
        words = [v for v, in self.ask(f"SELECT DISTINCT {q} FROM {self.t.sql} WHERE {where} AND length({q}) < 20 ORDER BY 1") if _unknown(v, True)]
        if words:  # NA among web addresses
            self._words_for_unknown(c, words)
            where += f" AND {q} NOT IN ({', '.join(map(ql, words))})"
            n = self.count(where)
            if not n:
                return
        texts = [v for v, in self.ask(f"SELECT {q} FROM {self.t.sql} WHERE {where} GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT {LISTED + 1}")]
        self.named.setdefault(c.name, set()).update(texts)
        shown = None if words or blank else sql_no_match(f"TRIM({sql_name(c.name)})", pattern)
        if shown is None and len(texts) <= LISTED and self.shows(c):
            shown = sql_is_one_of(c, texts)
        said = f": {_listed(texts)}" if self.quotes(c) and len(texts) <= LISTED else ""
        plain = what == "web addresses" and all(re.match(r"[^\s@]+\.[a-z]{2,}(/.*)?$", v.strip()) for v in texts)  # www.example.com
        one = ONE_OF[what].replace("an ", "a ", 1)
        self.add("not_valid", "not valid", c, f"{n:,} of {n_of(c.non_null, 'value')} {f'is not {one}'.replace(' a ', ' a valid ') if n == 1 else f'are not valid {what}'}{said}",
                 n, f"{c.name} holds valid {what}", [f"{percent(1 - n / c.non_null)} of the values are {what}"], shown, not plain, self.examples(c, where))

    def _check_digits(self, c: Column, kind: str) -> bool:
        values = self.values(c)
        if not values:
            return False
        bad = [v for v, _ in values if not _digits_ok(kind, v)]
        if len(bad) > 0.05 * len(values):
            return False  # other numbers of the same length
        if bad:
            self.report_texts("not_valid", "check digits", c, bad, lambda n, said: f"{n_of(n, 'value')} {'has' if n == 1 else 'have'} a wrong check digit"
                              f"{f' ({said})' if said else ''}: a digit was mistyped or left out", f"each {c.name} has the right check digit",
                              [f"{len(values) - len(bad):,} of {n_of(len(values), 'different value')} pass the test for {kind} numbers; by chance, 1 in 10 would"])
        return True

    # --- stand-ins for "not known"
    def words_for_empty(self) -> None:
        """A database column that holds the text 'NULL' or 'N/A'. In a text file these words are read as empty, and a note says so."""
        cols = [c for c in self.texts() if c.non_null >= FEW_VALUES]
        words = [w for w in NULL_WORDS if any(ch.isalpha() for ch in w)] + ["na"]
        for c, n in zip(cols, self.tally([f"lower(trim({qi(c.name)})) IN ({', '.join(map(ql, words))})" for c in cols])):
            if not n or n == c.non_null:
                continue
            found = [v for v, in self.ask(f"SELECT DISTINCT {qi(c.name)} FROM {self.t.sql} WHERE lower(trim({qi(c.name)})) IN ({', '.join(map(ql, words))}) ORDER BY 1")]
            person = _named(c, {"name", "surname", "lastname", "family"})
            found = [v for v in found if not (v.strip() in ("NA", "NAN") and among_codes(self.ctx.db.con, self.t.sql, qi(c.name), v.strip())
                                              or v.strip() == "Null" and person or v.strip().lower() == "na" and v.strip() != "NA")]
            sure = [v for v in found if v.strip().lower() not in ("na", "n/a")]
            maybe = [v for v in found if v not in sure]
            if sure:
                self._words_for_unknown(c, sure + maybe)
            elif maybe:  # somebody may have meant it: not applicable
                self._words_for_unknown(c, maybe, sure=_named(c, PLACES) or (c.personal_data or {}).get("kind") in ("person_name", "email", "phone", "address"))

    def stand_in_texts(self, c: Column) -> None:
        kind = (c.personal_data or {}).get("kind")
        values = self.values(c)
        if not values or c.non_null < FEW_VALUES:
            return
        alone = c.distinct >= 0.7 * c.non_null
        if alone and not self.is_link(c) and (kind in ("email", "phone", "national_id", "card_number") or reference_name(c.name) or contact_name(c.name)):
            top, second = values[0], values[1][1] if len(values) > 1 else 0
            odd = {v for v, _ in values if made_up(v)}
            fake = [v for v, n in values if n >= 2 and v in odd] if len(odd) <= 0.2 * len(values) else []  # in test data they all look made up
            if not fake and top[1] >= 5 and top[1] >= 5 * second and c.name != self.ctx.key(self.t):
                fake = [top[0]]
            if fake:
                sure = odd.issuperset(fake)
                self.report_texts("placeholder", "one value again and again", c, fake, lambda n, said: f"{n_of(n, 'row')} {'holds' if n == 1 else 'hold'} "
                                  f"{said or ('the same value' if len(fake) == 1 else f'one of {len(fake)} values')}, probably a stand-in for 'not known'",
                                  f"each {c.name} is there once",
                                  [f"{percent(c.distinct / c.non_null)} of the values are different", "it looks made up" if sure else
                                   f"the next most frequent value stands in {n_of(second, 'row')}"], sure)
        if _free(c) or not _named(c, PLACES | PEOPLE) and kind not in ("person_name", "email", "address"):
            return
        people = kind in ("person_name", "email", "address") or _named(c, PLACES | PEOPLE - OTHER_NAMES)
        words = [(v, n) for v, n in self.values(c) if re.sub(r"[\W_]+", " ", v).strip().lower() in TESTS or _unknown(v)]
        test = [v for v, _ in words if not _unknown(v)]
        unknown = [v for v, n in words if _unknown(v) and (people or v.strip().lower() in NOT_NAMES)
                   and not (n == 1 and c.profile["unique"])]  # a row of its own for "not known", which others refer to
        if test and sum(n for v, n in words if v in test) <= 0.05 * c.non_null:
            self.report_texts("placeholder", "test values", c, test, lambda n, said: f"{n_of(n, 'row')} {'holds' if n == 1 else 'hold'} a word that people type "
                              f"to try something out (test, asdf, xxx){f': {said}' if said else ''}", f"{c.name} holds real values", ["left over from a test"], people)
        if unknown and sum(n for v, n in words if v in unknown) <= 0.5 * c.non_null:
            self._words_for_unknown(c, unknown)

    def _words_for_unknown(self, c: Column, words: list[str], sure: bool = True) -> None:
        self.report_texts("placeholder", "words for not known", c, words, lambda n, said: f"{n_of(n, 'row')} {'holds' if n == 1 else 'hold'} "
                          f"{said or 'a word for not known'} instead of nothing", f"{c.name} is empty when it is not known",
                          ["these rows count as filled, and they look like one group of their own"], sure, quote=True)

    def stand_in_days(self, c: Column) -> None:
        low, high = _days(c.low), _days(c.high)
        if low > _dt.date(1970, 1, 1).toordinal() and high < _dt.date(2099, 12, 31).toordinal():
            return
        day = f"CAST(CAST({qi(c.name)} AS DATE) AS VARCHAR)"
        rows = dict(self.ask(f"SELECT {day}, count(*) FROM {self.t.sql} WHERE {day} IN ({', '.join(map(ql, LOW_DAYS + HIGH_DAYS))}) GROUP BY 1"))
        if c.endless:  # infinity was read as these, and says what it means
            rows = {d: n for d, n in rows.items() if d not in (FIRST_DAY, LAST_DAY)}
        if not rows:
            return
        rest = self.ask(f"SELECT min(CAST({qi(c.name)} AS DATE)), max(CAST({qi(c.name)} AS DATE)), count(*) FROM {self.t.sql} "
                        f"WHERE {day} NOT IN ({', '.join(map(ql, LOW_DAYS + HIGH_DAYS))})")[0]
        if not rest[2]:
            return
        start, end = _days(rest[0]), _days(rest[1])
        found = []
        for d in sorted(rows):
            at = _dt.date.fromisoformat(d).toordinal()
            apart = start - at if d in LOW_DAYS else at - end
            old = d <= "1900-01-01" or d >= "2999"
            if apart >= max(5 * 365, 0.2 * (end - start)) and (rows[d] >= 2 or old and apart >= 20 * 365):
                found.append(d)
        if not found:
            return
        n = sum(rows[d] for d in found)
        left = [x for x in (sql_when(c, True),) if x]
        shown = f"{left[0]} IN ({', '.join(sql_literal(_dt.date.fromisoformat(d)) for d in found)})" if left else None
        open_end = all(d in HIGH_DAYS for d in found) and bool(_words(c.name) & OPEN_END)
        nearest = f"the first real date is {rest[0]}" if any(d in LOW_DAYS for d in found) else f"the last real date is {rest[1]}"
        self.add("placeholder", "placeholder dates", c, f"{n_of(n, 'row')} {'holds' if n == 1 else 'hold'} {' or '.join(found)}, a stand-in for "
                 f"'{'no end' if open_end else 'not known'}'", n, f"{c.name} is empty when it is not known",
                 [nearest] * self.quotes(c) + ["averages, ages and periods that are worked out from it are wrong"], shown, not open_end,
                 self.examples(c, f"{day} IN ({', '.join(map(ql, found))})"))

    def stand_in_numbers(self, c: Column) -> None:
        q, words = qi(c.name), _words(c.name)
        if c.distinct < 10:
            return
        found = []
        for v, side in ((c.low, "min"), (c.high, "max")):
            x = float(v)
            if not x.is_integer():
                x = x if round(x, 2) in (999.99, 9999.99, 99999.99, 999999.99) else 0.5
            nines = bool(re.fullmatch(r"-?9{2,}(\.99)?", f"{x:.2f}".removesuffix(".00")))
            if not (x == -1 or nines and abs(x) > 99 or int(x) in LIMITS):
                continue
            n, next_one = self.ask(f"SELECT count(*) FILTER (WHERE {q} = ?), {side}({q}) FILTER (WHERE {q} <> ?) FROM {self.t.sql}", [v, v])[0]
            if next_one is None:
                continue
            rest = float(next_one)
            if side == "min":
                ok = x < 0 <= rest and (n >= 3 or x < -1 and n >= 2) and float(c.high) >= 10
                sure = not words & SIGNED
            else:
                ok = 0 < rest <= x / 3 and (n >= 3 or int(x) in LIMITS)
                sure = rest <= x / 10
            if ok:
                found.append((x, n, sure, rest))
        for x, n, sure, rest in found:
            limit = LIMITS.get(int(x))
            what = (f"the largest number that {limit} bits can hold, so a larger one was probably cut" if limit and x > 0 else "a stand-in for 'not known'")
            lit = repr(int(x)) if x.is_integer() else repr(x)
            self.add("placeholder", f"placeholder {lit}", c, f"{n_of(n, 'row')} {'holds' if n == 1 else 'hold'} {lit}, probably {what}", n,
                     f"{c.name} is empty when it is not known", [f"the next value is {_number(rest)}", "sums and averages that include it are wrong"],
                     f"{sql_name(c.name)} = {lit}", sure, self.examples(c, f"{q} = {lit}"))
            self.named.setdefault(c.name, set()).add(lit)

    # --- numbers and dates
    def ranges(self, c: Column) -> None:
        q, last = qi(c.name), normalize(c.name).split("_")[-1]
        low, high = float(c.low), float(c.high)
        bounds = BOUNDS.get(last) if len(normalize(c.name).split("_")) <= 2 else None
        if bounds and (low < bounds[0] or high > bounds[1]):
            out = f"({q} < {bounds[0]} OR {q} > {bounds[1]})"
            n = self.count(out + self._not_named(c))
            if 0 < n <= max(1, 0.05 * c.non_null):
                shown = f"({sql_name(c.name)} < {bounds[0]} OR {sql_name(c.name)} > {bounds[1]})" + self._not_named(c, shown=True)
                self.add("range", "out of range", c, f"{n_of(n, 'value')} {'is' if n == 1 else 'are'} not between {bounds[0]} and {bounds[1]}", n,
                         f"{c.name} is between {bounds[0]} and {bounds[1]}", [f"the others are, as every {last} must be"], shown,
                         examples=self.examples(c, out + self._not_named(c)))
            return
        words = _words(c.name)
        if low >= 0 or words & SIGNED or words & {"discount", "refund", "credit", "adjusted"} or c.non_null < 50:
            return
        n = self.count(f"{q} < 0" + self._not_named(c))  # for names that do not say that it is a size or an amount, very few
        if 0 < n <= max(2, 0.01 * c.non_null if words & (SIZES | PRICES | AMOUNTS) else min(20, 0.001 * c.non_null)):
            self.add("range", "negative", c, f"{n_of(n, 'value')} {'is' if n == 1 else 'are'} negative", n, f"{c.name} is not negative",
                     [f"{percent(1 - n / c.non_null)} of the values are 0 or more"] + ["refunds and corrections may be written this way"],
                     f"{sql_name(c.name)} < 0" + self._not_named(c, shown=True), False, self.examples(c, f"{q} < 0" + self._not_named(c)))

    def _not_named(self, c: Column, shown: bool = False) -> str:
        """Leave out the numbers that a check has reported as stand-ins."""
        name = sql_name(c.name) if shown else qi(c.name)
        return "".join(f" AND {name} <> {x}" for x in sorted(self.named.get(c.name, ()))) + (sql_readable(c) if shown else "")

    def far_numbers(self, c: Column) -> None:
        """A few numbers that are at least 20 times as large as the largest of all the others: another unit, or a point that is missing.
        Sizes of towns and companies differ that much for real, so the others must lie close together."""
        if c.non_null < 50 or c.distinct < FEW_VALUES or not c.bins or _words(c.name) & {"year", "population", "revenue", "bytes"}:
            return
        q, few = qi(c.name), max(3, int(0.005 * c.non_null))
        if sum(c.bins[1:]) > few and sum(c.bins[:-1]) > few and max(c.bins) < c.non_null - 2 * few:
            return
        skip = self._not_named(c)
        for sign in (1, -1):
            top = self.ask(f"SELECT v, count(*) FROM (SELECT {q} * {sign} AS v FROM {self.t.sql} WHERE {q} IS NOT NULL{skip}) GROUP BY 1 ORDER BY 1 DESC LIMIT {few + 1}")
            n, cut = 0, None
            for (a, k), (b, _) in zip(top, top[1:]):
                n += k
                if n > few:
                    break
                if float(a) > 0 and float(a) >= 20 * max(float(b), 0) and float(b) > (0 if sign == 1 else float("-inf")):
                    cut = (float(a), float(b), n)
            if cut is None:
                continue
            first, rest, n = cut
            middle, low = self.ask(f"SELECT median(abs({q})), min(abs({q})) FROM {self.t.sql} WHERE {q} * {sign} <= {rest!r}")[0]
            widest = max(abs(rest), abs(float(c.low if sign == 1 else c.high)) if sign == -1 else abs(rest))
            if not middle or widest / float(middle) > (10 if first < 100 * widest else 100) or first < 20 * widest:
                continue
            where = f"{q} * {sign} >= {first!r}{skip}"
            bound = _plain_number(first * sign)
            shown = f"{sql_name(c.name)} {'>=' if sign == 1 else '<='} {bound}" + self._not_named(c, shown=True)
            far = [float(v) * sign for v, _ in top if float(v) >= first]
            nearest = _number(rest * sign)
            self.add("far_value", "far from the others" if sign == 1 else "far below the others", c, f"{n_of(n, 'value')} {'is' if n == 1 else 'are'} far "
                     f"{'above' if sign == 1 else 'below'} all others: {', '.join(map(_number, far[:3]))}{' ...' if len(far) > 3 else ''}; the next is {nearest}"
                     if self.quotes(c) else f"{n_of(n, 'value')} {'is' if n == 1 else 'are'} far {'above' if sign == 1 else 'below'} all others", n,
                     f"the values of {c.name} are close together", ["another unit, a missing decimal point or a slip of the finger"], shown,
                     examples=self.examples(c, where, by=f"2 {'DESC' if sign == 1 else ''}"))

    def far_days(self, c: Column) -> None:
        """A few dates that lie years apart from all the others (0024-05-01, 2204-05-01)."""
        if c.non_null < 50 or c.distinct < FEW_VALUES:
            return
        q, few = f"CAST({qi(c.name)} AS DATE)", max(3, int(0.005 * c.non_null))
        stand_ins = self._day_stand_ins(c)
        known = f" AND CAST({q} AS VARCHAR) NOT IN ({', '.join(map(ql, LOW_DAYS + HIGH_DAYS if stand_ins else (FIRST_DAY, LAST_DAY)))})" if stand_ins or c.endless else ""
        far: list[tuple] = []  # (side, first day of the others, rows, days)
        ends = {}
        for side in ("ASC", "DESC"):
            ends[side] = [(_days(d), d, k) for d, k in self.ask(f"SELECT d, count(*) FROM (SELECT {q} AS d FROM {self.t.sql} WHERE {q} IS NOT NULL{known}) "
                                                                f"GROUP BY 1 ORDER BY 1 {side} LIMIT {few + 1}")]
        cuts = {}
        for side, days in ends.items():
            n = 0
            for (a, d, k), (b, e, _) in zip(days, days[1:]):
                n += k
                if n > few:
                    break
                if abs(a - b) >= 5 * 365:
                    cuts[side] = (n, e, [x for _, x, _ in days if (x <= d if side == "ASC" else x >= d)])
        if not cuts:
            return
        first = cuts["ASC"][1] if "ASC" in cuts else ends["ASC"][0][1]
        last = cuts["DESC"][1] if "DESC" in cuts else ends["DESC"][0][1]
        span = _days(last) - _days(first)
        for side, (n, edge, days) in cuts.items():
            gap = min(abs(_days(x) - _days(edge)) for x in days)
            if gap >= max(5 * 365, 5 * span) and span >= 0:
                far.append((side, edge, n, days))
        if not far:
            return
        n = sum(x[2] for x in far)
        duck = " OR ".join(f"{q} {'<' if side == 'ASC' else '>'} DATE '{edge.isoformat()}'" for side, edge, *_ in far)
        when = sql_when(c, True)
        shown = " OR ".join(f"{when} {'<' if side == 'ASC' else '>'} {sql_literal(_dt.date.fromisoformat(edge.isoformat()[:10]))}" for side, edge, *_ in far) if when else None
        if known and shown:
            shown, duck = f"({shown}) AND isfinite({when})" if c.endless and not stand_ins else None, f"({duck}){known}"
        listed = [d.isoformat()[:10] for x in far for d in x[3]]
        self.named.setdefault(c.name, set()).update(listed)
        self.add("far_value", "far from the others", c, f"{n_of(n, 'date')} {'is' if n == 1 else 'are'} years away from all others"
                 + (f": {', '.join(listed[:3])}{' ...' if len(listed) > 3 else ''}; the others are from {first} to {last}" if self.quotes(c) else ""), n,
                 f"the dates of {c.name} are close together", ["probably a slip of the finger in the year"], shown,
                 examples=self.examples(c, f"({duck})"))

    def _day_stand_ins(self, c: Column) -> bool:
        return any(r["kind"] == "placeholder" and r["columns"] == [c.name] for r in self.out)

    def future(self, c: Column) -> None:
        words = _words(c.name)
        born = bool(words & PAST) or (c.personal_data or {}).get("kind") == "date_of_birth"
        if _days(c.high) <= self.today.toordinal() + 1 or words & PLANNED or not (born or words & DONE):
            return
        q, limit = f"CAST({qi(c.name)} AS DATE)", (self.today + _dt.timedelta(days=1)).isoformat()
        known = [x for x in self.named.get(c.name, ()) if x > limit]
        not_these = f" AND CAST({q} AS VARCHAR) NOT IN ({', '.join(map(ql, LOW_DAYS + HIGH_DAYS + tuple(known)))})"
        n = self.count(f"{q} > DATE '{limit}'{not_these}")
        if not n or n > (0.2 if born else 0.01) * c.non_null + 1:
            return
        when = sql_when(c, True)
        same = n == self.count(f"{q} > DATE '{limit}'" + f" AND {q} <> DATE '{LAST_DAY}'" * c.endless)
        shown = f"{when} > {sql_literal(_dt.date.fromisoformat(limit))}" + f" AND isfinite({when})" * c.endless if when and same else None
        self.add("range", "in the future", c, f"{n_of(n, 'date')} {'is' if n == 1 else 'are'} in the future", n, f"{c.name} is in the past",
                 ["a year with two digits was probably read as 20.. instead of 19.."] if born else ["something that has happened has a date in the past"], shown,
                 examples=self.examples(c, f"{q} > DATE '{limit}'{not_these}"))

    def no_place(self) -> None:
        """Latitude and longitude are both 0: a place in the sea off Africa, which stands for "not known"."""
        cols = {normalize(c.name).split("_")[-1]: c for c in self.t.columns if c.kind in ("integer", "decimal") and not c.is_text and c.non_null >= FEW_VALUES}
        lat = cols.get("latitude") or cols.get("lat")
        lon = cols.get("longitude") or cols.get("lng") or cols.get("lon") or (cols.get("long") if lat else None)
        if lat is None or lon is None:
            return
        a, b = qi(lat.name), qi(lon.name)
        both, near = self.tally([f"{a} = 0 AND {b} = 0", f"abs({a}) < 1 AND abs({b}) < 1 AND NOT ({a} = 0 AND {b} = 0)"])
        if both and not near and both <= 0.5 * lat.non_null:
            self.add("placeholder", "0 and 0", lat, f"{lat.name} and {lon.name} are both 0 in {n_of(both, 'row')}: a place in the sea off Africa, so probably "
                     f"a stand-in for 'not known'", both, f"{lat.name} and {lon.name} are empty when the place is not known",
                     ["no other row is near that place"], f"{sql_name(lat.name)} = 0 AND {sql_name(lon.name)} = 0", cols=[lat.name, lon.name])

    # --- a value that belongs somewhere else
    def in_the_wrong_column(self, c: Column) -> None:
        if _free(c) or c.non_null < 50 or c.id_like or not _named(c, PLACES | {"name", "firstname", "lastname", "surname", "title", "category", "status", "type",
                                                                           "department", "color", "colour", "brand"}):
            return
        words = _words(c.name)
        kinds = {"e-mail addresses": rf"\s*{EMAIL.replace('[:space:]', chr(92) + 's')}\s*", "web addresses": r"\s*(https?://|www\.)\S+\s*"}
        if words & (PLACES | {"firstname", "lastname", "surname", "status", "department"}) or {"first", "name"} <= words or {"last", "name"} <= words:
            kinds["numbers"] = r"\s*[+-]?[0-9]+([.,][0-9]+)*\s*"
        for what, rx in kinds.items():
            q = qi(c.name)
            where = f"regexp_full_match({q}, {ql(rx)})"
            n = self.count(where)
            if not n or n > 0.05 * c.non_null:
                continue
            if what == "numbers" and self.count(f"regexp_matches({q}, '[0-9]')") > n + 0.02 * c.non_null:
                continue  # numbers are part of the names here
            texts = [v for v, _ in self.ask(f"SELECT {q}, count(*) FROM {self.t.sql} WHERE {where} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT {MANY}")]
            quote = self.quotes(c) and what != "e-mail addresses"  # they are personal wherever they stand
            self.named.setdefault(c.name, set()).update(texts)
            _, shown = self.is_one_of(c, texts) if quote or not self.ctx.db.hidden else ("", None)
            self.add("other_column", what, c, f"{n_of(n, 'value')} {f'is {ONE_OF[what]}' if n == 1 else f'are {what}'}{f' ({_listed(texts)})' if quote else ''}, "
                     f"which probably belong{'s' if n == 1 else ''} in another column", n, f"{c.name} holds no {what}",
                     ["columns were probably mixed up when the row was entered or imported"], shown,
                     examples=self.examples(c, where) if quote or not self.ctx.db.hidden else [])

    # --- codes
    def code_format(self, c: Column) -> None:
        """Codes that nearly all have one form (AB-1234) and a few that do not."""
        kind = (c.personal_data or {}).get("kind")
        if (_free(c) or self.is_link(c) or c.distinct < 50 or c.dateish or contact_name(c.name) or kind not in (None, "national_id")
                or c.profile["length"]["max"] > 60 or _words(c.name) & {"zip", "postal", "postcode", "plate", "url", "ip", "version", "time", "phone"}):
            return
        q = qi(c.name)
        shape, most = _written_as(q), 500
        if self.ask(f"SELECT count(DISTINCT {shape}) FROM (SELECT {q} FROM {self.t.sql} WHERE {q} IS NOT NULL LIMIT 5000)")[0][0] >= most:
            return  # random keys have no form, and there may be millions of them
        rows = self.ask(f"SELECT {_written_as('v')}, count(*), sum(n), min(v), max(v) FROM (SELECT {q} AS v, count(*) AS n FROM {self.t.sql} "
                        f"WHERE {q} IS NOT NULL GROUP BY 1) GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT {most}")
        if len(rows) < 2 or len(rows) >= most or "9" not in rows[0][0]:
            return
        by_form: dict[str, list] = {}
        for r in rows:
            by_form.setdefault(_skeleton(r[0]), []).append(r)
        forms = sorted(by_form.items(), key=lambda x: -sum(r[1] for r in x[1]))
        usual, top = forms[0]
        if usual.count("9") == 0 or usual.count(" ") > 2 or re.fullmatch(r"[+-]?9([.,:]9)*", usual):  # numbers, times and versions
            return
        others = [r for _, group in forms[1:] for r in group]
        long = sum(r[1] for r in top)
        main = max(top, key=lambda r: r[1])
        if main[1] >= 0.99 * long - 2:  # nearly all have the same length, too: then a shorter number is wrong when the others start with zeros
            zeros = self.ask(f"SELECT count(*) FROM (SELECT DISTINCT {q} AS v FROM {self.t.sql}) WHERE regexp_matches(v, '(^|[^0-9])0[0-9]+')")[0][0]
            for r in top:
                if r is main:
                    continue
                runs, mine = re.findall("9+", main[0]), re.findall("9+", r[0])
                letters = re.sub("9+", "9", main[0]) != re.sub("9+", "9", r[0])
                year = len(runs) == len(mine) and any(len(a) == 4 and len(b) == 2 for a, b in zip(runs, mine)) and len(runs) > 1
                if letters or year or zeros >= 0.2 * long and any(len(b) < len(a) for a, b in zip(runs, mine)):
                    others.append(r)
        good = c.distinct - sum(r[1] for r in others)
        bad = sum(r[1] for r in others)
        if not others or good < 50 or bad > max(3 if good >= 100 else 2, 0.01 * c.distinct) or sum(r[2] for r in others) > max(5, 0.01 * c.non_null):
            return
        shapes = [r[0] for r in others]
        texts = [v for v, _ in self.ask(f"SELECT {q}, count(*) FROM {self.t.sql} WHERE {shape} IN ({', '.join(map(ql, shapes))}) GROUP BY 1 ORDER BY 2 DESC, 1")]
        texts = [v for v in texts if v not in self.named.get(c.name, ())]
        if not texts:
            return
        form = main[0] if main[1] >= 0.9 * long else usual
        self.report_texts("format", "format", c, texts, lambda n, said: f"{n_of(n, 'value')} {'is' if n == 1 else 'are'} not written like the others "
                          f"({form}){f': {said}' if said else ''}", f"{c.name} is written like {form}, where A is a letter and 9 a digit",
                          [f"{good:,} of {n_of(c.distinct, 'different value')} are written this way"], more=None)

    # --- one word in two spellings
    def spellings(self, c: Column) -> None:
        words = _words(c.name)
        people = self.ctx.personal(self.t, c)
        if (_free(c) or c.id_like or c.distinct < 2 or c.distinct > 0.7 * c.non_null or c.non_null < 10 or people and not c.full_names
                or c.dateish or words & {"unit", "uom", "symbol", "ticker", "gene", "url", "path", "file", "filename", "hash", "token", "slug", "code", "locale",
                                         "zone", "timezone", "tz"}):
            return
        values = [(v, n) for v, n in self.values(c) if sum(ch.isalpha() for ch in v) >= 3 and not re.search(r"[/\\@]|\.[a-z0-9]{2,4}$", v)]
        if _names_in_a_program([v for v, _ in self.values(c)]):
            return
        written: dict[str, list] = {}  # the text with single spaces -> how it is written, the most frequent first
        for v, n in values:
            written.setdefault(" ".join(_UNSEEN_RE.sub(" ", v).split()), []).append((v, n))
        spaced = {v: tidy for tidy, same in written.items() if len(same) > 1 for v, _ in same if v != tidy}
        if spaced:
            first = next(v for v, _ in values if v in spaced)
            such = f": '{visible(first, 40)}' for '{visible(spaced[first], 40)}'"
            self.report_texts("spelling", "extra spaces", c, list(spaced), lambda n, said: f"{n_of(n, 'row')} {'has' if n == 1 else 'have'} spaces before, behind or "
                              f"between the words that other rows with the same text do not have{such if said else ''}", f"{c.name} holds no extra spaces",
                              ["they differ only by spaces, so they count as different values"], more=lambda v: {"without them": visible(spaced[v])}, case=True)
        groups: dict[str, dict[str, list]] = {}
        for tidy, same in written.items():
            plain = spelled(tidy)
            groups.setdefault(_no_accents(plain), {}).setdefault(plain, []).append((tidy, sum(n for _, n in same)))
        fixes, sure_all = {}, []
        for forms in groups.values():
            # an accent can make another word (Hà, Hạ): only a spelling without any is taken for the same one
            bare = [k for k in forms if k == _no_accents(k)]
            sets = [sum((forms[k] for k in forms), [])] if len(forms) == 2 and bare else list(forms.values())
            for same in sets:
                if len(same) < 2:
                    continue
                same.sort(key=lambda x: (-x[1], x[0].isupper(), x[0]))
                usual = same[0][0]
                for tidy, _ in same[1:]:
                    for v, _ in written[tidy]:
                        if v not in spaced:
                            fixes[v] = written[usual][0][0]
                            sure_all.append(tidy.casefold() == usual.casefold())
        if not fixes:
            return
        texts = list(fixes)
        sure = all(sure_all) or c.distinct <= 100 and not people
        if not sure and any(sure_all):  # what differs by capitals only is certain; the rest may be other places or names
            texts, sure = [v for v, s in zip(fixes, sure_all) if s], True
        first = next(v for v, _ in values if v in set(texts))
        such = f"'{visible(first, 40)}' for '{visible(fixes[first], 40)}'"
        self.report_texts("spelling", "spellings", c, texts, lambda n, said: f"{n_of(n, 'row')} {'writes' if n == 1 else 'write'} a value in another way than "
                          f"other rows do" + ((f": {such}" if len(texts) == 1 else f": {such} and {len(texts) - 1:,} more") if said else ""),
                          f"each {c.name} is spelled in one way", ["they differ only by capitals, spaces, accents or dots, so they count as different values"], sure,
                          more=lambda v: {"usually": visible(fixes[v])}, case=True)

    # --- texts that were cut
    def cut_off(self, c: Column) -> None:
        size = c.profile["length"]
        if c.non_null < 30 or size["max"] < 20 or size["avg"] < 10 or c.id_like or size["min"] == size["max"]:
            return
        q, longest = qi(c.name), size["max"]
        rows = dict(self.ask(f"SELECT length({q}), count(*) FROM {self.t.sql} WHERE length({q}) >= {longest - 10} GROUP BY 1"))
        n = rows.get(longest, 0)
        near = sum(v for k, v in rows.items() if k != longest) / min(10, longest - 1)
        round_one = longest % 5 == 0 or any(longest in (2 ** k - 1, 2 ** k) for k in range(5, 17)) or longest in (254, 510, 1023, 1999, 3999, 7999)
        if n < 5 or n < 5 * max(1, near) or n > 0.7 * c.non_null or not round_one:
            return
        different, ends, stops = self.ask(f"SELECT count(DISTINCT regexp_replace({q}, '[0-9]+', '', 'g')), count(DISTINCT right({q}, 5)), "
                                          f"count(*) FILTER (WHERE regexp_matches({q}, '[.!?]$')) FROM {self.t.sql} WHERE length({q}) = {longest}")[0]
        if different < max(5, 0.5 * n) or ends < 5 or stops > 0.5 * n:
            return  # the same text with other numbers, or texts that end the way they should
        self.add("cut_off", "cut off", c, f"{n_of(n, 'text')} {'is' if n == 1 else 'are'} exactly {longest:,} characters long, the most there is: probably cut off",
                 n, f"{c.name} holds whole texts", [f"only {near:.1f} texts on average have each of the ten lengths below", "the place it was stored in had no room for "
                 "more; the rest is only in the original"], f"{sql_length(sql_name(c.name))} = {longest}", examples=self.examples(c, f"length({q}) = {longest}"))


def _plain_number(x: float) -> str:
    return repr(int(x)) if float(x).is_integer() else repr(x)


def _secret(c: Column) -> bool:
    return bool(c.personal_data) and c.personal_data["kind"] == "secret"


def _named(c: Column, words: set[str]) -> bool:
    own = _words(c.name)
    return bool((own | {singular(w) for w in own}) & words) or normalize(c.name).replace("_", "") in words


def _free(c: Column) -> bool:
    """A column where anything can stand, by its name or by the length of its texts."""
    size = (c.profile or {}).get("length") or {}
    return _named(c, FREE) or (size.get("avg") or 0) > 60 or (size.get("max") or 0) > 500


NOT_NAMES = ("unknown", "not available", "not applicable", "not known", "no data", "unbekannt", "keine angabe", "inconnu", "desconocido", "sconosciuto")


def _names_in_a_program(values: list[str]) -> bool:
    """Names of functions, packages or variables (geom_point, as.numeric, readLines), where View and view are two things."""
    one_word = sum(" " not in v.strip() for v in values)
    joined = sum(bool(re.search(r"[a-z][A-Z]|[A-Za-z0-9][._][A-Za-z0-9]", v)) for v in values)
    return len(values) >= 10 and one_word >= 0.9 * len(values) and joined >= 0.2 * len(values)


def _unknown(v: str, short: bool = False) -> bool:
    """A word for "not known". short: also NA and none, which can be names, and signs."""
    x = v.strip().lower()
    return x in UNKNOWN_WORDS + MAYBE_NULL_WORDS + NULL_WORDS if short else x in UNKNOWN_WORDS and any(ch.isalpha() for ch in x)


def _other_script(v: str) -> bool:
    """Marks that cannot be seen belong into Arabic, Hebrew and Indian texts and into emoji."""
    return any(0x590 <= ord(ch) <= 0x1FFF or ord(ch) > 0x2FFF and ord(ch) != 0xFEFF for ch in v)


KINDS = ("repeated_key", "row_count", "copied_rows", "empty_rows", "repeated_value", "missing", "stops", "gap", "wrong_type", "spreadsheet", "encoding",
         "characters", "not_valid", "placeholder", "range", "far_value", "other_column", "format", "spelling", "cut_off")


def run_value_checks(db: Database, keys: dict, links: list, chosen: dict, include_values: bool, hidden: set, ignore: list[str] | None = None,
                     auto: bool = True, today: _dt.date | None = None) -> list[dict]:
    """Values and rows that look wrong, the certain ones first. auto: False leaves only the keys that are not unique, which every link
    to the table depends on."""
    from .rowchecks import look_at_rows, repeated_keys

    ctx = _Ctx(db, links, chosen, include_values, hidden, 0.0, 0.0)
    found = repeated_keys(ctx, keys)
    for t in db.each_table() if auto else ():
        if t.row_count:
            found += look_at_rows(ctx, t) + Look(ctx, t, today or _dt.date.today()).run()
    skip = [x.lower() for x in ignore or []]

    def fine(r: dict) -> bool:
        """The links file names it: by its name in the report, or everything about its table or its column."""
        names = [r["id"], r["table"]] + [f"{r['table']}.{c}" for c in r["columns"] if len(r["columns"]) == 1]
        return any(n.lower() == x or fnmatchcase(n.lower(), x) for n in names for x in skip)

    place = {(t.name, c.name): (i, c.position) for i, t in enumerate(db.tables) for c in t.columns}
    tables = {t.name: i for i, t in enumerate(db.tables)}
    found = [r for r in found if not fine(r)]
    found.sort(key=lambda r: (r["confidence"] != "high", tables[r["table"]], place.get((r["table"], (r["columns"] or [""])[0]), (0, -1))[1], KINDS.index(r["kind"])))
    return found


__all__ = ["KINDS", "Look", "made_up", "repaired", "run_value_checks", "spelled", "visible"]
