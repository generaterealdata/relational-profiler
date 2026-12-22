"""Personal data: shown by default, with a notice; left out of every output with mask_pii. Passwords and keys: never shown."""

import csv

import jsonschema
import pytest

from relational_profiler import explore, profile, write_docs
from relational_profiler.cli import main
from relational_profiler.pii import is_secret

from conftest import write_csv
from test_result import schema

FIRST = ["Alice", "Bruno", "Chen", "Dalia", "Emeka", "Freya", "Goran", "Hana", "Ivan", "Julia"]
LAST = ["Moreau", "Okafor", "Lindqvist", "Tanaka", "Silva", "Novak", "Haddad", "Kowalski", "Rossi", "Byrne"]
# test card numbers that pass the Luhn check
CARDS = ["4111111111111111", "5500005555555559", "4012888888881881", "378282246310005", "6011111111111117"]


def people(folder, domain="mailbox.org"):
    rows = []
    for i in range(1, 21):
        rows.append([str(i), f"{FIRST[i % 10]} {LAST[(i * 3) % 10]}", f"{FIRST[i % 10].lower()}{i}@{domain}",
                     f"+44 20 7946 {i:04d}", f"{100 + i:03d}-{10 + i:02d}-{1000 + i:04d}", CARDS[i % 5],
                     f"10.0.{i}.{i * 2}", f"19{70 + i % 30}-0{1 + i % 9}-1{i % 10}", f"{i} Baker Street",
                     f"***-**-{1000 + i}", f"{9000000000000000 + i * 7}", f"{48000 + i}"])
    write_csv(folder, "users", ["user_id", "full_name", "email", "phone", "ssn", "card_number", "ip_address",
                                "date_of_birth", "address", "tax_id", "order_ref", "account_no"], rows)
    write_csv(folder, "products", ["product_id", "name"], [[str(i), f"Garden Hose {i}"] for i in range(1, 11)])
    # sessions: its only unique column is the IP address, so that is its key; user 99 does not exist
    write_csv(folder, "sessions", ["ip", "user_id"],
              [[f"192.168.1.{i}", str(99 if i == 3 else i % 20 + 1)] for i in range(1, 31)])
    return folder


def flags(p):
    return {(t["name"], c["name"]): c["personal_data"] for t in p.data["tables"] for c in t["columns"]
            if c["personal_data"]}


def test_kinds_and_confidence(folder):
    p = profile(people(folder))
    jsonschema.validate(p.data, schema())
    f = flags(p)
    got = {k: (v["kind"], v["confidence"]) for k, v in f.items()}
    assert got[("users", "full_name")] == ("person_name", "high")
    assert got[("users", "email")] == ("email", "high")
    assert got[("users", "phone")] == ("phone", "high")
    assert got[("users", "ssn")] == ("national_id", "high")
    assert got[("users", "card_number")] == ("card_number", "high")
    assert got[("users", "ip_address")] == ("ip_address", "high")
    assert got[("users", "date_of_birth")] == ("date_of_birth", "high")
    assert got[("users", "address")] == ("address", "high")
    assert got[("users", "tax_id")] == ("national_id", "low")  # masked: the name says so, the values do not
    assert got[("sessions", "ip")] == ("ip_address", "high")
    # not personal: plain numbers are not phones, 16 digits that fail Luhn are not cards, product names are not
    # people's names
    for col in (("users", "order_ref"), ("users", "account_no"), ("users", "user_id"), ("products", "name")):
        assert col not in f, col
    assert p.data["summary"]["personal_data_columns"] == 10 and p.data["summary"]["personal_data_real"] == 9
    kinds = {(x["table"], x["kind"]) for x in p.data["findings"] if x["kind"].startswith("pii")}
    assert ("users", "pii") in kinds and ("users", "pii_possible") in kinds


PERSONAL = ["Alice", "Moreau", "@mailbox.org", "+44 20 7946", "101-11-1001", "4111111111111111", "10.0.1.2", "Baker Street",
            "192.168.1.3", "1971-0"]
NOTICE = "Use --mask-pii before you share it."


def everything(folder, out, capsys, *options, **settings):
    """What every command writes and prints for a folder: {output: text}."""
    p = profile(folder, **settings)
    texts = {"json": p.to_json(), "html": p.html(), "markdown": p.markdown(), "mermaid": p.mermaid(), "dbml": p.dbml(),
             "dictionary": p.data_dictionary(), "notebook": p._repr_html_(), "repr": repr(p)}
    x = explore(folder, **settings)
    texts["explore"], texts["explore data"], texts["explore notebook"] = x.html(), str(x.data), x._repr_html_()
    docs = write_docs(folder, out / "docs", format="both", **{"include_values": True, **settings})
    texts.update({f"docs {f.name}": f.read_text(encoding="utf-8") for f in docs.files})
    capsys.readouterr()
    assert main(["profile", str(folder), "--print-only", *options]) == 0
    assert main(["explore", str(folder), "--out", str(out / "x.html"), *options]) == 0
    texts["terminal"] = capsys.readouterr().out
    return texts


def test_values_are_shown_by_default_with_one_notice(folder, tmp_path, capsys):
    texts = everything(people(folder), tmp_path, capsys)
    for name in ("json", "html", "explore", "docs users.html", "docs users.md"):
        assert "4111111111111111" in texts[name], name
    assert "Shows personal data from 10 columns. " + NOTICE in texts["html"]
    for name in ("html", "markdown", "dictionary", "notebook", "explore", "explore notebook", "docs index.html", "docs README.md",
                 "docs users.html", "docs users.md"):
        assert texts[name].count(NOTICE) == 1, name
    for name in ("mermaid", "dbml", "docs products.html"):  # no personal value in them
        assert NOTICE not in texts[name], name
    assert main(["profile", str(folder), "--out", str(tmp_path / "r.html")]) == 0
    assert capsys.readouterr().out.count("Shows personal data from 10 columns. " + NOTICE) == 1


@pytest.mark.parametrize("option, setting", [("--mask-pii", {"mask_pii": True}), ("--no-values", {"include_values": False})])
def test_masked_in_every_output(folder, tmp_path, capsys, option, setting):
    texts = everything(people(folder), tmp_path, capsys, option, **setting)
    for name, text in texts.items():
        for s in (*PERSONAL, NOTICE):
            assert s not in text, (name, s)


def test_masked_columns_say_so(folder):
    p = profile(people(folder), mask_pii=True)
    cols = {(t["name"], c["name"]): c for t in p.data["tables"] for c in t["columns"]}
    email = cols[("users", "email")]
    assert email["top_values"] == [] and email["min"] is None and email["max"] is None
    # the broken link sessions.user_id -> users.user_id is named by its key, the IP address: no row keys shown
    link = {l["id"]: l for l in p.data["links"]}["sessions.user_id -> users.user_id"]
    o = link["health"]["orphans"]
    assert o["rows"] == 1 and o["rows_by_key"] == [] and o["samples"] == []
    assert "Their values are not shown in this report" in p.html()
    assert email["values_hidden"] == "personal data" and p.data["summary"]["personal_data_shown"] == 0
    assert p.data["summary"]["personal_data_columns"] == 10


def test_nothing_that_is_found_depends_on_masking(folder):
    """Findings, links, rules, scores and checks are the same; only the values shown differ."""
    people(folder)
    write_csv(folder, "visits", ["visit_id", "email", "seen_on"],
              [[str(i), "nobody@mailbox.org" if i == 4 else f"{FIRST[i % 10].lower()}{i}@mailbox.org", "1930-01-01"] for i in range(1, 21)])
    write_csv(folder, "contacts", ["contact_id", "full_name", "email", "city", "postcode"],
              [[str(i), f"{FIRST[i % 10]} {LAST[(i * 7) % 10]}", f"c{i if i != 30 else 20}@mailbox.org", "Oslo" if i % 5 else "Moss", f"0{i % 5}50"]
               for i in range(1, 31)])
    checks = [{"unique": "contacts.email"}, {"matches": "users.phone", "pattern": "^\\+47"}, {"newest": "users.date_of_birth", "max_age_days": 9},
              {"one_of": "contacts.full_name", "values": ["Ann Lee"]}]
    shown, masked = (profile(folder, checks=checks, mask_pii=m, generated_at="x") for m in (False, True))
    assert "nobody@mailbox.org" in shown.to_json() and "nobody@mailbox.org" not in masked.to_json()
    a, b = shown.data, masked.data
    assert a["findings"] == b["findings"] and a["warnings"] == b["warnings"] and a["graph"] == b["graph"]
    ours = ("id", "status", "score", "score_parts", "match", "evidence", "guard", "reason", "fits_into", "note")
    assert [{k: l[k] for k in ours} for l in a["links"]] == [{k: l[k] for k in ours} for l in b["links"]]
    values = {"examples", "sql", "worst", "samples", "rows_by_key", "groups", "keys", "values", "key"}
    for part in ("rules", "duplicates", "checks", "date_checks", "totals"):
        assert [{k: v for k, v in r.items() if k not in values} for r in a[part]] == \
            [{k: v for k, v in r.items() if k not in values} for r in b[part]], part
    same = {k: v for k, v in a["summary"].items() if k != "personal_data_shown"}
    assert same == {k: v for k, v in b["summary"].items() if k != "personal_data_shown"}
    for t, u in zip(a["tables"], b["tables"]):
        assert (t["primary_key"], t["key_candidates"], t["warnings"]) == (u["primary_key"], u["key_candidates"], u["warnings"])


# ---------------------------------------------------------------- passwords and keys

def test_names_of_secrets():
    for name in ("password", "passwd", "pwd", "secret", "api_key", "apiKey", "ACCESS_KEY", "private_key", "access_token", "password_hash",
                 "user_password", "client_secret"):
        assert is_secret(name), name
    for name in ("token_count", "secret_santa", "password_changed_at", "secretary", "api_key_id", "max_tokens", "key", "public_key",
                 "is_secret", "passwords_reset"):
        assert not is_secret(name), name


@pytest.mark.parametrize("option, setting", [((), {}), (("--mask-pii",), {"mask_pii": True}), (("--no-values",), {"include_values": False})])
def test_secrets_are_hidden_in_every_output(folder, tmp_path, capsys, option, setting):
    write_csv(folder, "accounts", ["account_id", "login", "password", "api_key", "token_count"],
              [[str(i), f"login{i}", f"hunter{i % 7}", f"sk-live-{i:05d}", str(i % 3)] for i in range(1, 31)])
    write_csv(folder, "sessions", ["session_id", "account_id", "password"],
              [[str(i), str(i if i != 9 else 77), f"hunter{i % 7}"] for i in range(1, 31)])
    texts = everything(folder, tmp_path, capsys, *option, **setting)
    for name, text in texts.items():
        assert "hunter" not in text and "sk-live" not in text, name
    p = profile(folder, orphans_out=tmp_path / "orphans", **setting)
    jsonschema.validate(p.data, schema())
    assert {k: f["kind"] for k, f in flags(p).items()} == {("accounts", "password"): "secret", ("accounts", "api_key"): "secret",
                                                           ("sessions", "password"): "secret"}
    notes = [f for f in p.data["findings"] if f["kind"] == "secret"]
    assert len(notes) == 3 and {f["severity"] for f in notes} == {"note"}
    assert notes[0]["message"] == "accounts.api_key looks like a password or key; its values are never shown"
    s = p.data["summary"]
    assert (s["secret_columns"], s["personal_data_columns"], s["personal_data_shown"]) == (3, 0, 0)
    assert "never shown" in texts["terminal"] and "accounts.password" in texts["terminal"]
    with open(p.orphan_files[0], encoding="utf-8", newline="") as f:
        assert list(csv.DictReader(f)) == [{"session_id": "9", "account_id": "77", "password": "(hidden)"}]


def test_a_default_password_is_a_password_too(tmp_path):
    (tmp_path / "s.sql").write_text("CREATE TABLE users (id int PRIMARY KEY, password varchar(40) DEFAULT 'changeme', city text DEFAULT 'Oslo');",
                                    encoding="utf-8")
    docs = write_docs(tmp_path / "s.sql", tmp_path / "d", format="both")
    for f in docs.files:
        assert "changeme" not in f.read_text(encoding="utf-8")
    assert "Oslo" in (tmp_path / "d" / "tables" / "users.html").read_text(encoding="utf-8")


def test_orphan_files_say_when_personal_data_is_inside(folder, tmp_path, capsys):
    people(folder)
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "--mask-pii", "--orphans-out", str(tmp_path / "o")]) == 0
    err = capsys.readouterr().err
    assert "hold full rows, with personal data in sessions.ip. Keep them out of shared places." in err
    assert "192.168.1.3" in (tmp_path / "o" / "sessions.user_id__users.user_id.csv").read_text(encoding="utf-8")


def test_names_alone_are_a_note(folder, tmp_path):
    """Made-up names cannot be told from real ones: alone they are a note and do not fail --fail-on pii. Next to a
    real contact or identity column in the same table they fail; `pii: names: fail` makes them fail anyway."""
    write_csv(folder, "members", ["member_id", "full_name"],
              [[str(i), f"{FIRST[i % 10]} {LAST[i % 10]}"] for i in range(1, 11)])
    p = profile(folder)
    [f] = [x for x in p.data["findings"] if x.get("table") == "members"]
    assert f["kind"] == "pii_possible" and "only names and no contact details, so this is just a note" in f["message"]
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "--fail-on", "pii", "-q"]) == 0
    (folder / "relational-profiler.yml").write_text("pii:\n  names: fail\n", encoding="utf-8")
    assert main(["profile", str(folder), "--json", str(tmp_path / "r.json"), "--fail-on", "pii", "-q"]) == 1
    # next to a real phone number in the same table: fails without the setting
    other = tmp_path / "with_phone"
    write_csv(other, "members", ["member_id", "full_name", "phone"],
              [[str(i), f"{FIRST[i % 10]} {LAST[i % 10]}", f"+44 20 7946 {i:04d}"] for i in range(1, 11)])
    p = profile(other)
    name = next(x for x in p.data["findings"] if x.get("table") == "members" and "full_name" in x["message"])
    assert name["kind"] == "pii" and "next to members.phone in the same table" in name["message"]


def test_demo_passes_fail_on_pii(tmp_path):
    """The demo's names are made up and its e-mails use example.com: --fail-on pii passes."""
    from relational_profiler.cli import demo_path

    assert main(["profile", str(demo_path()), "--json", str(tmp_path / "r.json"), "--fail-on", "pii", "-q"]) == 0


def test_bad_pii_setting(folder):
    from relational_profiler.loader import InputError

    write_csv(folder, "t", ["t_id"], [["1"]])
    (folder / "relational-profiler.yml").write_text("pii:\n  names: maybe\n", encoding="utf-8")
    with pytest.raises(InputError, match="names: note"):
        profile(folder)


def test_fail_on_pii(folder, tmp_path):
    real = people(folder)
    assert main(["profile", str(real), "--json", str(tmp_path / "r.json"), "--fail-on", "pii", "-q"]) == 1
    # test data: only reserved example domains, no other personal columns
    test = tmp_path / "fixtures"
    write_csv(test, "users", ["user_id", "email"], [[str(i), f"user{i}@example.com"] for i in range(1, 11)])
    assert main(["profile", str(test), "--json", str(tmp_path / "t.json"), "--fail-on", "pii", "-q"]) == 0
    p = profile(test)
    assert flags(p)[("users", "email")]["test_data"] is True
    assert [x["kind"] for x in p.data["findings"] if x.get("table") == "users"] == ["pii_possible"]
