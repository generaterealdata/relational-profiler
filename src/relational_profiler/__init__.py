"""relational-profiler: understand a whole database, not one table.

profile() finds problems, explore() shows charts and statistics, write_docs() writes documentation. All take the same inputs.
The package describes data; it never generates data and makes no masked copies of it. Nothing is sent anywhere.
"""

__version__ = "0.1.1"

__all__ = ["__version__", "explore", "profile", "write_docs"]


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


def write_docs(path, out_dir="database-docs", **options):
    """Documentation of a database: an index page and one page per table, with your own descriptions.

    Takes the same inputs as profile(). See `relational_profiler.dbdocs.write_docs` for the options.
    """
    from .dbdocs import write_docs as _write_docs

    return _write_docs(path, out_dir, **options)
