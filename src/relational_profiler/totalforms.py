"""Totals that are more than the sum of one column, and other numbers that a parent row keeps about its child rows:

    orders.total = sum(order_items.quantity x unit_price x (1 - discount)) + shipping + tax
    posts.comment_count = count(comments)
    products.avg_rating = average(reviews.rating)

The names say which columns can take part. Every form they allow is tried on a few hundred parent rows; the simplest one that fits best is
then checked on all rows, and it counts only when nearly all of them agree, several of them with more than one child row. A form that
fits a few rows by chance does not get that far.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from itertools import combinations

from .keys import Link
from .conditions import as_written
from .loader import Column, Database, paired, qi
from .names import made_of, normalize, singular
from .totals import (AVERAGE, CLEAR_MATCH, CLEAR_PARENTS, COUNT, PART_WORDS, QUANTITY_WORDS, SUM, Check, TotalsSpec, gaps_sql, money_words, numeric,
                     subject, tolerance_of)

# columns next to a total that are added to the sum of the lines, or taken off
ADDED = {"tax", "taxes", "vat", "gst", "shipping", "freight", "delivery", "handling", "postage", "packing", "fee", "fees", "surcharge", "tip",
         "gratuity", "duty", "duties", "insurance", "deposit", "adjustment", "rounding", "transport", "carriage", "levy"}
TAKEN_OFF = {"discount", "discounts", "disc", "voucher", "coupon", "rebate", "reduction", "promo", "promotion", "credit", "refund", "refunded",
             "allowance", "deduction", "deductions"}
RATES = {"rate", "pct", "percent", "percentage"}
PER_PIECE = {"unit", "each", "per", "piece", "list", "selling", "single"}  # unit_price: the price of what quantity counts
COUNTED = {"count", "cnt", "number", "num", "nr", "nb", "total", "qty", "quantity"}  # comment_count, number_of_orders
FILLERS = {"of", "all", "overall", "lifetime", "current", "the"}
AVERAGED = {"avg", "average", "mean"}
RATED = {"rating", "score", "star", "grade"}  # products.rating is the average of reviews.rating or reviews.stars, whatever it is called
SAMPLE = 400  # parent rows that the forms are tried on
MOST_ROWS = 200  # child rows of one parent; larger parents say no more and take longer
MAX_PARENT_PARTS, MAX_CHILD_PARTS = 4, 2


def _words(name: str) -> set[str]:
    return {singular(w) for w in normalize(name).split("_") if w}


def _options(c: Column) -> list[tuple[str, str]]:
    """How a column can change a total, by its name and its values: as an amount, a share (0.2) or a percentage (20)."""
    w = set(normalize(c.name).split("_"))
    sign = "-" if w & TAKEN_OFF else "+" if w & ADDED else ""
    if not sign or c.low is None or c.low == c.high == 0:
        return []
    low, high, out = float(c.low), float(c.high), []
    if not w & RATES:
        out.append((sign, c.name))
        if sign == "-" and low < 0:
            out.append(("+", c.name))  # a discount that is stored as a negative number
    if low >= 0 and high <= 1:
        out.append(("x" + sign, c.name))
    elif low >= 0 and high <= 100 and (w & RATES or sign == "-"):
        out.append(("%" + sign, c.name))
    return out


def _subsets(options: list[tuple[str, str]], most: int) -> list[tuple]:
    """Every choice of some columns, shares before amounts, the shorter ones first."""
    options = sorted(options, key=lambda o: len(o[0]), reverse=True)
    return [some for n in range(most + 1) for some in combinations(options, n) if len({c for _, c in some}) == n]


def _calc(how: str, x: float, v: float) -> float:
    if how == "+":
        return x + v
    if how == "-":
        return x - v
    v = v / 100 if how[0] == "%" else v
    return x * (1 + v if how[1] == "+" else 1 - v)


class _Sample:
    """The numeric columns of two linked tables, and what they hold in some parent rows and their child rows."""

    def __init__(self, db: Database, check: Check, wrong: bool = False):
        """wrong: half of the rows are ones in which the check does not agree."""
        link, where = check.link, check.where
        self.db, self.check = db, check
        self.pt, self.ct = db.table(link.parent_table), db.table(link.child_table)
        self.parent = [c for c in self.pt.columns if numeric(c) and not c.id_like and c.name != link.parent_column][:60]
        self.child = [c for c in self.ct.columns if numeric(c) and not c.id_like and c.name != link.child_column][:40]
        self.quantities = [c for c in self.child if set(normalize(c.name).split("_")) & QUANTITY_WORDS][:3]
        lp, lc = self.pt.column(link.parent_column), self.ct.column(link.child_column)
        pf = f" AND ({as_written(self.pt, where[self.pt.name])})" if self.pt.name in where else ""
        cf = f" AND ({as_written(self.ct, where[self.ct.name])})" if self.ct.name in where else ""

        def numbers(cols: list[Column]) -> str:
            return "".join(f", CAST({qi(c.name)} AS DOUBLE)" for c in cols)

        ck = paired(lc, lp)("")
        rows = (f"SELECT x.k, * EXCLUDE (k, n) FROM (SELECT {paired(lp, lc)('')} AS k{numbers(self.parent)} FROM {self.pt.every} WHERE {qi(lp.name)} IS NOT NULL{pf}) x "
                f"JOIN (SELECT {ck} AS k, count(*) AS n FROM {self.ct.every} WHERE {qi(lc.name)} IS NOT NULL{cf} GROUP BY 1 HAVING count(*) <= {MOST_ROWS}) c USING (k)")
        by = f"ORDER BY (n >= 2) DESC, hash(k) LIMIT {SAMPLE // 2 if wrong else SAMPLE}"
        found = db.con.execute(f"{rows} {by}").fetchall()
        if wrong:
            found += db.con.execute(f"{gaps_sql(db, check)}{rows} WHERE k IN (SELECT k FROM m WHERE bad AND pv <> 0) {by}").fetchall()
        kept = {r[0]: r[1:] for r in found}
        self.keys = list(kept)
        self.of_parent = {c.name: [kept[k][i] for k in self.keys] for i, c in enumerate(self.parent)}
        self.lines: dict[str, list[dict]] = {k: [] for k in self.keys}
        names = [c.name for c in self.child]
        for k, *vals in db.con.execute(f"SELECT {ck} AS k{numbers(self.child)} FROM {self.ct.every} WHERE {qi(lc.name)} IS NOT NULL{cf} AND {ck} IN "
                                       f"(SELECT unnest(?::VARCHAR[]))", [self.keys]).fetchall():
            self.lines[k].append(dict(zip(names, vals)))
        self.known: dict[tuple, list[float]] = {}

    def adds_up_to(self, how: str, first: str, parts: tuple) -> list[float]:
        """What the child rows of each parent row give."""
        if (how, first, parts) not in self.known:
            out = []
            for k in self.keys:
                values = []
                for line in self.lines[k]:
                    x = 1.0 if how == COUNT else line[first]
                    for h, c in parts:
                        v = line[c]
                        x = None if x is None or h == "x" and v is None else x * v if h == "x" else _calc(h, x, v or 0.0)
                    if x is not None:
                        values.append(x)
                out.append(sum(values) / len(values) if how == AVERAGE and values else sum(values))
            self.known[how, first, parts] = out
        return self.known[how, first, parts]

    def misses(self, total: str, sums: list[float], plus: tuple, tol: float, most: int) -> int:
        """In how many rows the form does not give the total; counting stops above most."""
        n, more = 0, [(h, self.of_parent[c]) for h, c in plus]
        for i, (want, x) in enumerate(zip(self.of_parent[total], sums)):
            if want:
                for h, values in more:
                    x = _calc(h, x, values[i] or 0.0)
                if abs(want - x) > max(tol, self.check.pct / 100 * abs(want)) + 1e-9:
                    n += 1
                    if n > most:
                        break
        return n

    # -------------------------------------------------------------- what the names allow

    def bases(self, total: Column) -> list[tuple[str, str, tuple]]:
        """What a number of the parent row can be, by its name: (how, the column, more columns), without discounts and the like."""
        w, own, out = _words(total.name), _words(self.ct.name), []
        what = w - COUNTED - FILLERS
        if w & COUNTED and what and what <= own:
            out += [(COUNT, "", ())] + [(SUM, q.name, ()) for q in self.quantities]
        if w & AVERAGED or w <= RATED:
            rated = w & RATED and w - AVERAGED <= own | RATED
            out += [(AVERAGE, c.name, ()) for c in self.child if (x := _words(c.name)) - own == w - AVERAGED - own or rated and x & RATED and x <= own | RATED]
        if not money_words(total.name):
            return out
        tables = self.pt.name, self.ct.name
        mine = subject(total.name, *tables)
        for c in self.child:
            theirs, priced = subject(c.name, *tables), set(normalize(c.name).split("_")) & PART_WORDS
            if not (priced or mine):
                continue
            if theirs == mine:
                out.append((SUM, c.name, ()))
            if theirs - PER_PIECE == mine and c not in self.quantities:
                out += [(SUM, q.name, (("x", c.name),)) for q in self.quantities]
        return out

    def forms(self, total: Column, bases: list[tuple[str, str, tuple]]) -> list[tuple[str, str, tuple, tuple]]:
        """All forms of a total, the simple ones first."""
        grand = not subject(total.name, self.pt.name, self.ct.name)  # the tax of an order has no shipping in it
        plus = _subsets([o for c in self.parent if c.name != total.name for o in _options(c)][:8] if grand else [], MAX_PARENT_PARTS)
        parts = [o for c in self.child for o in _options(c)][:5] if grand else []
        out = []
        for how, first, more in bases:
            used = {first, *(c for _, c in more)}
            if how == SUM and money_words(total.name):
                out += [(how, first, more + some, p) for some in _subsets([o for o in parts if o[1] not in used], MAX_CHILD_PARTS) for p in plus]
            else:
                out.append((how, first, more, ()))
        return sorted(out, key=lambda f: len(f[2]) + len(f[3]))

    def best(self, total: Column, forms: list, most: int) -> tuple[tuple, int] | None:
        """The form with the fewest misses. A longer one must be better in two rows at least."""
        found, rows = None, sum(1 for v in self.of_parent[total.name] if v)
        if rows < CLEAR_PARENTS:
            return None
        tol = {how: tolerance_of(self.db, replace(self.check, spec=self.spec(total, (how, "", (), ())))) for how in {f[0] for f in forms}}
        for form in forms:
            how, first, parts, plus = form
            n = self.misses(total.name, self.adds_up_to(how, first, parts), plus, tol[how], most)
            if n <= most:
                found = form, n
                if n < 2:
                    break
                most = n - 2
        return found

    def spec(self, total: Column, form: tuple) -> TotalsSpec:
        how, first, parts, plus = form
        return replace(self.check.spec, parent_table=self.pt.name, parent_column=total.name, child_table=self.ct.name, child_column=first, parts=parts,
                       plus=plus, how=how, loose=False)


def _clear(db: Database, check: Check) -> tuple[bool, int]:
    """(nearly all rows agree, and several of them with more than one child row; how many do not). Rows with a total of 0 are left out of
    the share: they are often cancelled, and say nothing about the form."""
    n, ok, several, totals, bad = db.con.execute(
        gaps_sql(db, check) + "SELECT count(*) FILTER (WHERE pv <> 0), count(*) FILTER (WHERE pv <> 0 AND NOT bad), count(*) FILTER (WHERE pv <> 0 AND NOT bad AND n >= 2), "
                              "count(DISTINCT pv) FILTER (WHERE NOT bad AND n >= 2), count(*) FILTER (WHERE bad) FROM m").fetchone()
    return bool(n) and ok >= CLEAR_MATCH * n and several >= CLEAR_PARENTS and totals >= 3, bad


def better_form(db: Database, check: Check) -> TotalsSpec | None:
    """The same total with more columns, when that explains most of the rows that do not agree."""
    s = check.spec
    if s.how != SUM:
        return None
    sample = _Sample(db, check, wrong=True)
    total = next((c for c in sample.parent if c.name == s.parent_column), None)
    if total is None or s.child_column not in [c.name for c in sample.child]:
        return None
    base = (SUM, s.child_column, s.parts)
    bases = [base] + ([(SUM, q.name, (("x", s.child_column),)) for q in sample.quantities if q.name != s.child_column] if s.plain else [])
    now = sample.misses(total.name, sample.adds_up_to(*base), s.plus, check.tol, SAMPLE)
    if now < 2 or not (found := sample.best(total, sample.forms(total, bases), min(now // 2, now - 2))):
        return None
    more = sample.spec(total, found[0])
    if more.id == s.id:
        return None
    clear, bad = _clear(db, replace(check, spec=more))
    before = _clear(db, check)[1]
    return more if clear and bad <= min(before // 2, before - 2) else None


def more_totals(db: Database, links: list[Link], results: list[tuple[Check, dict]], ready: Callable[[TotalsSpec, Link], Check]) -> list[Check]:
    """The totals, counts and averages that are not found as a pair of two columns. A total has one source: when one table explains it,
    another one that explains it less well counts something else. Only what a row is made of (order_items) is always compared with it."""
    done = {(c.spec.parent_table, c.spec.parent_column, c.spec.child_table) for c, _ in results}
    good, found_here = [c.spec for c, r in results if (r["match_share"] or 0) >= CLEAR_MATCH], []
    for link in links:
        if not link.accepted or link.composite or link.child_table == link.parent_table or db.table(link.child_table).sampled:
            continue
        sample = None
        pt, ct = db.table(link.parent_table), db.table(link.child_table)
        if not any(numeric(c) for c in pt.columns) or ct.row_count < 2 * CLEAR_PARENTS:
            continue
        for total in pt.columns:
            if (pt.name, total.name, ct.name) in done or not numeric(total) or total.id_like or total.name == link.parent_column or total.distinct < 3 \
                    or not _words(total.name) & (COUNTED | AVERAGED | RATED) and not money_words(total.name):
                continue
            sample = sample or _Sample(db, ready(TotalsSpec(pt.name, total.name, ct.name, "", "auto"), link))
            if total not in sample.parent:
                continue
            forms = [f for f in sample.forms(total, sample.bases(total)) if not _judged(f)]
            rows = sum(1 for v in sample.of_parent[total.name] if v)
            if not forms or not (found := sample.best(total, forms, int(rows * 0.2))):
                continue
            check = ready(sample.spec(total, found[0]), link)
            if check.spec.how == SUM and money_words(total.name) and (more := better_form(db, check)):
                check = replace(check, spec=more)
            clear, bad = _clear(db, check)
            if clear:
                found_here.append((sample, check, bad))
    good += [c.spec for _, c, _ in found_here]
    least: dict[tuple, int] = {}  # total -> how many rows do not agree with its best explanation
    for spec, bad in [(c.spec, r["mismatches"]) for c, r in results] + [(c.spec, bad) for _, c, bad in found_here]:
        key = spec.parent_table, spec.parent_column
        least[key] = min(bad, least.get(key, bad))
    out, said = [], {(c.spec.parent_table, c.spec.parent_column) for c, r in results if not r["mismatches"]}
    for sample, check, bad in found_here:
        s = check.spec
        key = s.parent_table, s.parent_column
        if (made_of(s.child_table, s.parent_table) or bad == least[key] and key not in said) and not (s.plus and _in_the_row(sample, s, good)):
            said.add(key)
            out.append(check)
    return out


def _judged(form: tuple) -> bool:
    """One amount against the sum of another: totals.auto_specs has looked at that already."""
    how, first, parts, plus = form
    return how == SUM and not parts and not plus and bool(set(normalize(first).split("_")) & PART_WORDS)


def _in_the_row(sample: _Sample, s: TotalsSpec, good: list[TotalsSpec]) -> bool:
    """The parent row has its own subtotal, which is checked already: total = subtotal + tax is a rule inside the row (rules.py)."""
    for other in good:
        if other is not s and (other.parent_table, other.child_table) == (s.parent_table, s.child_table) and len(other.plus) < len(s.plus) \
                and other.parent_column in sample.of_parent:
            values = [v or 0.0 for v in sample.of_parent[other.parent_column]]
            rows = sum(1 for v in sample.of_parent[s.parent_column] if v)
            if sample.misses(s.parent_column, values, s.plus, sample.check.tol, SAMPLE) <= 0.1 * rows:
                return True
    return False
