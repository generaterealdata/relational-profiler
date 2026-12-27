"""relational-profiler: understand a whole database, not one table.

profile() finds problems, explore() shows charts and statistics, write_docs() writes documentation, write_all() all of them as pages
that are linked, and compare() says what changed from one state of the data to the next. All take the same inputs.
The package describes data; it never generates data and makes no masked copies of it. Nothing is sent anywhere.
"""

__version__ = "0.2.0"

__all__ = ["__version__", "compare", "explore", "profile", "write_all", "write_docs"]


def profile(path, **options):
    """Find keys, links and problems in a folder, a file, a database (a URL) or DataFrames.

    See `relational_profiler.result.profile` for the options. Returns a `Profile` object with `.problems`, `.data` (the JSON
    dict), `.write_html()`, `.write_json()`, `.write_markdown()` and more, and `.show()` for notebooks.
    """
    from .result import profile as _profile

    return _profile(path, **options)


def explore(path, **options):
    """Charts and statistics for every column, for how columns go together, and across linked tables.

    Takes the same inputs as profile(). See `relational_profiler.statistics.explore` for the options. Returns an object with
    `.write_html()` and `.data`.
    """
    from .statistics import explore as _explore

    return _explore(path, **options)


def compare(old, new, **options):
    """What changed from one state of the data to the next: problems, rows, tables, columns, keys and links.

    old and new are anything that profile() takes, or reports of earlier runs (report.json). See `relational_profiler.diff.compare` for
    the options. Returns an object with `.data`, `.failures()`, `.write_html()` and more.
    """
    from .diff import compare as _compare

    return _compare(old, new, **options)


def write_all(path, out_dir="relational-profiler-pages", **options):
    """The problems, the charts and the documentation as pages in one folder that link to each other; run it again, and one more
    page says what changed since the last time.

    Takes the same inputs as profile(). See `relational_profiler.allpages.write_all` for the options.
    """
    from .allpages import write_all as _write_all

    return _write_all(path, out_dir, **options)


def write_docs(path, out_dir="database-docs", **options):
    """Documentation of a database: an index page and one page per table, with your own descriptions.

    Takes the same inputs as profile(). See `relational_profiler.dbdocs.write_docs` for the options.
    """
    from .dbdocs import write_docs as _write_docs

    return _write_docs(path, out_dir, **options)
