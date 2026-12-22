"""Make docs/example.ipynb and run it, so its outputs are the real ones. Needs nbformat, nbclient, ipykernel and pandas.

    python scripts/make_example_notebook.py
"""

import tempfile
from pathlib import Path

import nbformat
from nbclient import NotebookClient
from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook

CELLS = [
    "# relational-profiler in a notebook\n\nThis uses the small demo shop that comes with the package. It is made-up data with "
    "problems planted on purpose. Put your own folder, file, database URL or `{\"orders\": df, ...}` in its place.",
    ">from importlib.resources import files\n\nfrom relational_profiler import explore, profile, write_docs\n\n"
    "data = str(files(\"relational_profiler\") / \"demo_data\")",
    "## What is wrong with the data?\n\nThe last line of a cell shows a summary. `p.show()` puts the whole report into the notebook.",
    ">p = profile(data)\np",
    "Everything is also there as plain Python. The rows that point to a customer who does not exist:",
    ">[x for x in p.orphans if x[\"child_table\"] == \"orders\"][0][\"keys\"]",
    "## What does it look like?\n\nCharts and statistics for every column and across linked tables: `x.show()`, or "
    "`x.write_html(\"explore.html\")`.",
    ">x = explore(data)\nx",
    "## Documentation\n\nOne page per table, in a folder you can keep in git, with your own descriptions in `descriptions.yml`.",
    ">write_docs(data, \"database-docs\")",
    "## DataFrames\n\nTables you already have in memory, by name:",
    ">import pandas as pd\n\ncustomers = pd.DataFrame({\"customer_id\": [1, 2, 3], \"city\": [\"Pune\", \"Delhi\", \"Pune\"]})\n"
    "orders = pd.DataFrame({\"order_id\": [10, 11, 12, 13], \"customer_id\": [1, 1, 3, 9], \"total\": [20.0, 35.5, 12.0, 8.25]})\n\n"
    "profile({\"customers\": customers, \"orders\": orders})",
]


def main() -> None:
    nb = new_notebook(cells=[new_code_cell(c[1:]) if c.startswith(">") else new_markdown_cell(c) for c in CELLS])
    nb.metadata["kernelspec"] = {"name": "python3", "display_name": "Python 3", "language": "python"}
    for i, c in enumerate(nb.cells):
        c["id"] = f"cell-{i}"
    with tempfile.TemporaryDirectory() as folder:
        NotebookClient(nb, timeout=120, resources={"metadata": {"path": folder}}).execute()
    for c in nb.cells:
        c.metadata.pop("execution", None)  # the times of this run
    nb.metadata.pop("language_info", None)
    out = Path(__file__).resolve().parents[1] / "docs" / "example.ipynb"
    out.write_text(nbformat.writes(nb) + "\n", encoding="utf-8", newline="\n")
    print("wrote", out)


if __name__ == "__main__":
    main()
