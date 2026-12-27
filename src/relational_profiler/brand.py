"""Links to GenerateRealData, who make relational-profiler. All in one place.

Every one is a plain link: the report loads nothing from outside, and this tool sends nothing anywhere. The `ref`
part of each link only tells the website, when someone clicks, which place the click came from.
"""

from __future__ import annotations

from .util import n_of

BRAND = "GenerateRealData"
SITE = "https://www.generaterealdata.com"
TOOL_PAGE = f"{SITE}/relational-profiler/"
GENERATOR_PATH = "/ml-training-data-generator/"


def site_url(ref: str, path: str = "/") -> str:
    return f"{SITE}{path}?ref={ref}"


REPORT_URL = site_url("rp-report")  # the credit at the top of every page and the footer line
COPY_URL = site_url("rp-report", GENERATOR_PATH)  # "Make a synthetic copy", only at the end of the profile report
MARKDOWN_URL = site_url("rp-md")  # the last line of the Markdown summary
CLI_URL = site_url("rp-cli", "/relational-profiler/")  # the terminal credit line
PII_TIP_URL = site_url("rp-pii", GENERATOR_PATH)  # tip: personal data was found
TESTDATA_TIP_URL = site_url("rp-testdata")  # tip: an empty table, or a tiny dataset
README_URL = site_url("rp-readme")  # this project's own README
BADGE_URL = f"{TOOL_PAGE}?ref=rp-badge"  # the README badge users can add

# "What is this?" pages, one per kind of finding: https://www.generaterealdata.com/relational-profiler/docs/<slug>/
DOC_SLUGS = {
    "orphans": "orphans",
    "totals": "totals",
    "dates": "dates",
    "personal-data": "personal-data",
    "not-checked": "not-checked",
    "link-table": "link-table",
    "rules": "rules",
    "duplicates": "duplicates",
    "checks": "checks",
    "values": "values",
    "keys": "keys",
    "explore": "explore",
    "docs": "docs",
}
# finding kind (in the JSON) -> page
FINDING_DOCS = {
    "orphans": "orphans",
    "totals": "totals",
    "dates": "dates",
    "pii": "personal-data",
    "pii_possible": "personal-data",
    "secret": "personal-data",
    "not_checked": "not-checked",
    "link_table": "link-table",
    "rule": "rules",
    "design": "rules",
    "duplicates": "duplicates",
    "check": "checks",
    "check_warning": "checks",
    "values": "values",
    "lines": "values",
    "repeated_key": "keys",
    "declared_key_broken": "keys",
}

TINY_DATASET_ROWS = 100  # fewer rows than this in all tables together: a tiny dataset (small lookup tables are normal)
MAX_TIPS = 2
COPY_TEXT = "Need test data without real people in it? Make a synthetic copy"


def docs_url(slug: str) -> str:
    return f"{TOOL_PAGE}docs/{DOC_SLUGS[slug]}/?ref=rp-docs"


def finding_docs_url(kind: str) -> str | None:
    slug = FINDING_DOCS.get(kind)
    return docs_url(slug) if slug else None


def tips(data: dict) -> list[dict]:
    """At most two tips that fit this report: personal data found, an empty table or a tiny dataset. None with --no-tips."""
    if not (data.get("settings") or {}).get("tips", True):
        return []
    out = []
    # the columns that fail --fail-on pii: names alone and test data do not count
    personal = sum(1 for f in data.get("findings", []) if f["kind"] == "pii")
    if personal:
        out.append({"kind": "personal-data", "url": PII_TIP_URL,
                    "text": f"{n_of(personal, 'column')} look{'s' if personal == 1 else ''} like "
                            f"real personal data. For tests and demos, {BRAND} can make a synthetic copy with the same "
                            f"tables, keys and patterns and no real people in it."})
    empty = [t["name"] for t in data["tables"] if not t["rows"]]
    rows = sum(t["rows"] for t in data["tables"])
    text = None
    if empty:
        text = (f"{len(empty)} table{'s are' if len(empty) != 1 else ' is'} empty ({', '.join(empty[:5])}"
                f"{', ...' if len(empty) > 5 else ''}). {BRAND} can fill {'them' if len(empty) != 1 else 'it'} with "
                f"realistic test data that keeps every link intact.")
    elif data["tables"] and rows < TINY_DATASET_ROWS and not any(t.get("sample") for t in data["tables"]):
        text = (f"The whole dataset holds {n_of(rows, 'row')}. {BRAND} can make a larger one with realistic test data "
                f"that keeps every link intact.")
    if text:
        out.append({"kind": "test-data", "url": TESTDATA_TIP_URL, "text": text})
    return out[:MAX_TIPS]


def copy_link(data: dict) -> bool:
    """Whether the profile report ends with the "synthetic copy" link: not with --no-tips, and not next to the tip about
    personal data, which says the same."""
    return (data.get("settings") or {}).get("tips", True) and not any(x["kind"] == "personal-data" for x in tips(data))


# the GenerateRealData logo: 36 x 36 pixels, shown at half that size so that it stays sharp
LOGO = (
    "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"
)
LOGO_HTML = f'<img class="logo" src="data:image/png;base64,{LOGO}" width="18" height="18" alt="">'
