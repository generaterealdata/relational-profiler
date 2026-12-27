"""What the whole table says when only some of its rows were read.

A value that is missing from the rows that were read can be further down. So a link into such a table is judged in the whole table: the values
are looked up on the server, through an index, or in the file. And a column that is different in every row that was read can repeat in the others
(a balance for each account, month after month): then it is no key, and nothing refers to it.
"""

from __future__ import annotations

from .composite import SEP, blank_part, not_null, tuple_text
from .dbsource import LookupFailed
from .health import child_values
from .loader import Database
from .util import n_of

LOOKED_AT = 300  # values of a key


class Whole:
    """Questions about tables of which a part was read. Each one is asked once."""

    def __init__(self, db: Database):
        self.db = db
        self.keys: dict[tuple, bool | None] = {}
        self.links: dict[tuple, tuple[int | None, str]] = {}

    def is_key(self, table: str, columns: list[str]) -> bool | None:
        """Whether the values that were read are in the whole table only once. None: that cannot be asked, because a server without an index on them
        would have to read the whole table."""
        key = (table, *columns)
        if key not in self.keys:
            self.keys[key] = self._is_key(table, columns)
        return self.keys[key]

    def _is_key(self, table: str, columns: list[str]) -> bool | None:
        if not self.db.remote.has_index_on(table, columns):
            return None
        some = self.db.con.execute(f"SELECT v FROM (SELECT DISTINCT {tuple_text('t', columns)} AS v FROM {self.db.table(table).sql} t "
                                   f"WHERE {not_null('t', columns)}) ORDER BY md5(v) LIMIT {LOOKED_AT}").fetchall()
        try:
            return not self.db.remote.lookup_tuples(table, columns, [tuple(r[0].split(SEP)) for r in some], twice=True)
        except LookupFailed:
            return None

    def values(self, child_table: str, child_col: str, parent_table: str, parent_col: str) -> tuple[int | None, str]:
        """How many values of the child are in the parent's key (None: not known), and what to say about it."""
        key = (child_table, child_col, parent_table, parent_col)
        if key not in self.links:
            self.links[key] = self._values(*key)
        return self.links[key]

    def _values(self, child_table: str, child_col: str, parent_table: str, parent_col: str) -> tuple[int | None, str]:
        db, pt = self.db, self.db.table(parent_table)
        if not db.remote.has_index(parent_table, parent_col):
            # Asking would scan the whole table on the server: say so instead, and how to get an answer.
            db.warnings.append(
                f"{child_table}.{child_col} -> {parent_table}.{parent_col}: could not be checked on the server. "
                f"{parent_table} was read as a sample and {parent_table}.{parent_col} has no index, so looking the "
                f"values up would scan the whole table; the link is judged on the sample only. Use --full, or add an "
                f"index on {parent_table}.{parent_col}.")
            return None, (f"{parent_table} was read as a sample and {parent_table}.{parent_col} has no index, "
                          f"so the match is from the sample only")
        values = [v for v in child_values(db, child_table, child_col, pt.column(parent_col)) if v.strip(" ")]
        try:
            found = len(db.remote.lookup(parent_table, parent_col, values))
        except LookupFailed as exc:
            return None, f"checking {db.remote.where} failed ({exc}); the match is from the sample only"
        return found, (f"checked {db.remote.where}: {found:,} of {n_of(len(values), 'different value')} are in {parent_table}.{parent_col} "
                       f"({parent_table} was read as a sample of {n_of(pt.sampled['rows_read'], 'row')})")

    def combinations(self, child_table: str, child_cols: list[str], parent_table: str, parent_cols: list[str]) -> tuple[int | None, str]:
        """The same for a key of several columns."""
        db, ct, pt = self.db, self.db.table(child_table), self.db.table(parent_table)
        if not db.remote.has_index_on(parent_table, parent_cols):
            return None, (f"{parent_table} was read as a sample and has no index on ({', '.join(parent_cols)}), so "
                          f"the match is from the sample only")
        tuples = [r[0].split(SEP) for r in db.con.execute(
            f"SELECT DISTINCT {tuple_text('t', child_cols)} AS v FROM {ct.sql} t WHERE {not_null('t', child_cols)} AND NOT {blank_part('v')}"
        ).fetchall()]
        try:
            found = len(db.remote.lookup_tuples(parent_table, parent_cols, tuples))
        except LookupFailed as exc:
            return None, f"checking {db.remote.where} failed ({exc}); the match is from the sample only"
        return found, (f"checked {db.remote.where}: {found:,} of {n_of(len(tuples), 'combination')} are in {parent_table} "
                       f"({parent_table} was read as a sample of {n_of(pt.sampled['rows_read'], 'row')})")
