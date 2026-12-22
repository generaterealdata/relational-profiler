"""Key lookups in the whole file, for tables of which only a sample was loaded.

A value missing from a sampled parent may just be outside the sample, so orphans are never judged on the sample:
the child's values are looked for in the parent's full key, by reading the key column of the file once more. This is
the file version of dbsource.Remote (lookups on a database server) and has the same methods.

One pass over a file answers every question about a key column that can be foreseen: the first lookup in a column
also looks for the values of every other column that could refer to it, and the answers are kept.
"""

from __future__ import annotations

import duckdb

from .dbsource import LookupFailed
from .loader import Database, Table, short_error, qi, stop_if_full


def fill(con, table: str, values, column: str = "v") -> None:
    """A one-column text table with these values (one statement: executemany is slow for many rows)."""
    con.execute(f"CREATE OR REPLACE TEMP TABLE {table} ({column} VARCHAR)")
    values = list(values)
    for i in range(0, len(values), 200_000):
        con.execute(f"INSERT INTO {table} SELECT unnest(CAST(? AS VARCHAR[]))", [values[i:i + 200_000]])


class FileSource:
    where = "in the whole file"

    def __init__(self, db: Database):
        self.db = db
        self.found: dict[tuple, set] = {}  # (table, column) -> values known to be in the full key
        self.asked: dict[tuple, set] = {}  # ... and every value that was looked for

    def has_index(self, table: str, column: str) -> bool:
        return True  # a file is read from start to end: no index is needed and nobody else is slowed down

    def has_index_on(self, table: str, columns: list[str]) -> bool:
        return True

    def index_suggestion(self, table: str, columns: list[str]) -> None:
        return None

    def _source(self, t: Table) -> str:
        return t.full_sql or t.sql

    def _expr(self, t: Table, column: str) -> str:
        c = t.column(column)
        e = c.read_expr if t.full_sql and c.read_expr else qi(column)
        # types were decided on the sample; a value further down that does not fit the type is not an error here
        return f"CAST({e.replace('CAST(', 'TRY_CAST(').replace('TRY_TRY_', 'TRY_')} AS VARCHAR)"

    def _other_values(self, t: Table, column: str) -> set[str]:
        """The values of every other column of the same kind: candidates for a link to this key."""
        kind, out = t.column(column).kind, set()
        for other in self.db.tables:
            for c in other.columns:
                if (other is t and c.name == column) or c.kind != kind or not c.id_like or not c.profile:
                    continue
                if c.distinct > 200_000 or len(out) > 1_000_000:
                    continue
                out.update(r[0] for r in self.db.con.execute(
                    f"SELECT DISTINCT CAST({qi(c.name)} AS VARCHAR) FROM {other.sql} "
                    f"WHERE {qi(c.name)} IS NOT NULL").fetchall())
        return out

    def _scan(self, sql: str, doing: str) -> set:
        try:
            return {r[0] for r in self.db.con.execute(sql).fetchall()}
        except duckdb.Error as exc:
            stop_if_full(exc, doing)
            raise LookupFailed(short_error(exc)) from None

    def lookup(self, table: str, column: str, values: list[str]) -> set[str]:
        """The input values that are in the full table.column."""
        key, t = (table, column), self.db.table(table)
        known = self.asked.setdefault(key, set())
        new = set(values) - known
        if new:
            if not known:
                new |= self._other_values(t, column)
            fill(self.db.con, "__rp_wanted", new)
            hits = self._scan(f"SELECT DISTINCT v FROM (SELECT {self._expr(t, column)} AS v FROM {self._source(t)}) "
                              f"WHERE v IN (SELECT v FROM __rp_wanted)", f"looking up keys of {table}")
            self.db.con.execute("DROP TABLE IF EXISTS __rp_wanted")
            known |= new
            self.found.setdefault(key, set()).update(hits)
        found = self.found.get(key, set())
        return {v for v in values if v in found}

    def lookup_tuples(self, table: str, columns: list[str], tuples: list[list[str]]) -> set[tuple]:
        from .composite import SEP

        key, t = (table, tuple(columns)), self.db.table(table)
        known = self.asked.setdefault(key, set())
        texts = {SEP.join(x) for x in tuples}
        new = texts - known
        if new:
            fill(self.db.con, "__rp_wanted", new)
            joined = f" || '{SEP}' || ".join(self._expr(t, c) for c in columns)
            hits = self._scan(f"SELECT DISTINCT v FROM (SELECT {joined} AS v FROM {self._source(t)}) "
                              f"WHERE v IN (SELECT v FROM __rp_wanted)", f"looking up keys of {table}")
            self.db.con.execute("DROP TABLE IF EXISTS __rp_wanted")
            known |= new
            self.found.setdefault(key, set()).update(hits)
        found = self.found.get(key, set())
        return {tuple(x) for x in tuples if SEP.join(x) in found}

    def close(self) -> None:
        pass
