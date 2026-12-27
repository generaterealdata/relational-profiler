"""Columns that say who: author_id, created_by, assigned_to, manager_id.

They name no table, so the names alone say nothing about a link. But they always mean a person: when there is a table of users or employees
and nobody else has the values, it is the one that is meant. In the same way they tell what is not meant: the manager of a department
is no department, although the numbers of departments are the same as those of employees.

Other roles are those of a row: parent_id, next_order_id. They refer to rows of their own table, unless they speak of something else: the
previous_status_id of a ticket is no ticket. The numbers do not tell, as every small number is one of a ticket as well (another_kind).
"""

from __future__ import annotations

import re

from .loader import Column, Table
from .names import PERSON_NAME, WEAK_TABLE_NAME, is_generic, name_words, names_key, normalize, role_of, singular, split_key_suffix, table_stems, undated
from .pii import MORE_PEOPLE, PERSON_TABLES, SINGLE_NAMES, THINGS

USERS = {"user", "person", "member"}
WORKERS = {"user", "person", "employee", "staff", "personnel", "worker"}
# Who a person is to a row. These are said of customers and companies, too: a car has an owner, and a letter a sender.
ANYBODY = {"author", "owner", "sender", "recipient", "receiver", "seller", "buyer", "follower", "followee", "inviter", "invitee", "commenter", "poster",
           "submitter", "uploader", "creator", "organizer", "organiser", "translator"}
# ...these only of people who work with the data
AT_WORK = {"editor", "assignee", "reporter", "reviewer", "approver", "requester", "requestor", "moderator"}
MANAGERS = {"manager", "mgr", "supervisor", "boss", "superior", "reports_to"}
# ...and these when there is a word for a key as well (head_id): a head and a lead alone are numbers of something else
MANAGERS_BY_KEY = {"head", "lead", "leader", "team_lead", "team_leader", "project_lead", "project_leader", "department_head"}
# What a person is called beside such a word: manager_staff_id, lead_user_id
SOMEONE = WORKERS | {"emp", "usr"}
# Tables of people who work, in other languages and in short
AT_WORK_TOO = {"emp", "crew", "mitarbeiter", "angestellte", "angestellten", "empleado", "trabajador", "trabajadore", "funcionario", "colaborador", "colaboradore",
               "empregado", "dipendente", "dipendenti", "impiegato", "impiegati", "employe", "salarie", "medewerker", "werknemer", "pracownik", "pracownicy",
               "zamestnanec", "zamestnanci", "medarbejder", "medarbetare", "ansatt", "ansatte", "personel", "calisan", "calisanlar",
               "сотрудник", "сотрудники", "员工", "社員", "従業員", "직원"}
# People whose manager is not one of them...
MANAGED_BY_OTHERS = {"customer", "client", "patient", "student", "pupil", "guest", "subscriber", "applicant", "candidate", "lead", "visitor", "passenger", "owner",
                     "account_holder", "tenant", "player", "participant", "recipient", "sender"}
# ...nor who has sent them, or stands by them; and the ones who have parents that are not
SENT_BY_OTHERS = {"patient", "student", "pupil", "guest", "applicant", "candidate", "lead", "visitor", "passenger", "tenant", "participant"}
WITH_PARENTS = {"student", "pupil", "child", "kid", "baby", "minor", "patient"}
SPONSORS = {"mentor", "sponsor", "referrer", "referred_by"}
# A row of any table can be called so: parent_node_id, previous_version_id
ANY_ROW = {"record", "row", "node", "entry", "entity", "element", "object", "version", "revision"}
DONE_BY = re.compile("(^|_)((creat|updat|modifi|chang|edit|approv|review|request|upload|delet|remov|clos|open|enter|record|post|submitt|resolv|report|confirm|check"
                     "|verifi|sign|invit|assign|add|insert|register|comment|moderat|authori[sz]|lock|archiv|cancell?|reject|handl|process|complet|prepar|logg"
                     "|inspect|test|audit|validat|start|finish|book|schedul|plann)ed_by|written_by|assigned_to)$")
KEYS_OF_PEOPLE = {"login", "username", "user_name", "email", "e_mail", "handle", "nickname"}
# Beside people, these own, send and sell things.
OTHER_OWNERS = {"company", "organization", "organisation", "supplier", "vendor", "partner", "business", "firm", "agency"}
NAMES_OF_PEOPLE = SINGLE_NAMES | {"name", "full_name", "fullname"}
NEARLY_ALL = 0.9


def _word(t: Table) -> str:
    return singular(undated(t.name).rsplit("_", 1)[-1])


def of_people(t: Table) -> bool:
    """Every row is a person: the table is called so, or it has a column with their names."""
    word = _word(t)
    return word in PERSON_TABLES | MORE_PEOPLE | WORKERS or word not in THINGS and any(
        (c.personal_data or {}).get("kind") == "person_name" and normalize(c.name) in NAMES_OF_PEOPLE for c in t.columns)


def another_kind(tables: list[Table], t: Table, c: Column, key: Column) -> tuple[bool, str] | None:
    """Why a column that begins with a word for a role may refer to something else than the rows of its own table, and whether it can be them all
    the same: previous_status_id of tickets, manager_id of stores, sponsor_id of events. None when nothing says so: parent_id,
    next_order_id of orders, manager_id of employees."""
    role, what = role_of(t.said[c.name], t.name)
    if not role:
        return None
    own = split_key_suffix(t.said[key.name])[0]  # emp_id says who the rows are, whatever the table is called
    words = table_stems(t.name) | {own, _word(t)}
    people = of_people(t) or bool(words & (WORKERS | AT_WORK_TOO | PERSON_TABLES | MORE_PEOPLE))
    if what:
        last = singular(what.rsplit("_", 1)[-1])
        if what == own or last in ANY_ROW or people and last in SOMEONE:
            return None
        named = next((o.name for o in tables if o is not t and {what, last} & table_stems(o.name)), None)
        return not named and not (last in SOMEONE and words & THINGS), f"'{c.name}' speaks of a {what.replace('_', ' ')}, " + (
            f"as table {named} does" if named else f"and {t.name} is not called so: it may refer to a table that is not here")
    if role == "parent" and words & WITH_PARENTS:
        return True, f"'{c.name}' can be a person who is not in {t.name}"
    manager = role in MANAGERS | MANAGERS_BY_KEY
    if not manager and role not in SPONSORS or people and not words & (MANAGED_BY_OTHERS if manager else SENT_BY_OTHERS):
        return None
    if role.startswith("refer") and words & (OTHER_OWNERS | {"account"}):
        return None
    return not words & THINGS, f"'{c.name}' says who, and that " + (f"need not be one of {t.name}" if people else f"is no row of {t.name}, as far as the names say")


class Who:
    """What the name of one column says about who is meant. False when it says nothing."""

    def __init__(self, tables: list[Table], ct: Table, cc: Column):
        name = ct.said[cc.name]
        stem, suf = split_key_suffix(name)
        self.table, self.column = ct, cc.name
        self.called: set[str] = set()  # what a table of the people that it can mean is called
        self.manager = self.owner = False
        for s in (stem, *sorted(name_words(name) - {stem})):
            before, _, person = s.rpartition("_")
            s, person = (before, person) if before and person in SOMEONE else (s, "")  # the lead_user_id says who is the lead
            last = s.rsplit("_", 1)[-1]
            self.manager = s in MANAGERS or last in MANAGERS or s in MANAGERS_BY_KEY and bool(suf or s != stem)
            self.owner = last in ANYBODY
            self.called = WORKERS if self.manager or last in AT_WORK or DONE_BY.search(s) else USERS if self.owner else set()
            if self.called:  # unless a table says it better: authors for author_id
                self.called = set() if any({s, last, person} & table_stems(t.name) for t in tables) else self.called
                break

    def __bool__(self) -> bool:
        return bool(self.called)

    def not_all(self, pt: Table) -> tuple[float, str]:
        return WEAK_TABLE_NAME, f"'{self.column}' says who, but {pt.name} does not have all of them"

    def support(self, pt: Table, pc: Column, ns: float, having: list[tuple[Table, float]]) -> tuple[float, str] | None:
        """How well the name supports a link to this table, with the reason; None: nothing to add to what names.name_support says (ns).
        having: the tables with the share of the values that are among their keys."""
        ct, said = self.table, f"'{self.column}' says who"
        others = [(t, 1.0 if t.sampled else share) for t, share in having if t is not pt and t is not ct]
        if pt is ct and ns >= 0.8 and self.manager and _word(ct) not in WORKERS:
            meant = next((t for t, share in others if _word(t) in self.called and share >= NEARLY_ALL), None)
            if meant and of_people(ct):  # an agent's supervisor is another agent, or one of the employees
                return WEAK_TABLE_NAME, f"{said}, and that can be a row of {meant.name} as well"
            if meant or _word(ct) in THINGS:
                return 0.0 if meant else WEAK_TABLE_NAME, f"{said}, and {ct.name} is no table of people"
        if ns >= PERSON_NAME or _word(pt) not in self.called:
            return None
        if not (is_generic(pc.name) or names_key(pt.name, pc.name) or normalize(pc.name) in KEYS_OF_PEOPLE):
            return None
        if not pt.sampled and next((share for t, share in having if t is pt), 0) < 1:
            return self.not_all(pt)
        rival = next((t for t, share in others if self.owner and share == 1 and _word(t) not in self.called and (of_people(t) or _word(t) in OTHER_OWNERS)), None)
        if rival:
            return WEAK_TABLE_NAME, f"{said}, and that can be a row of {rival.name} as well as of {pt.name}"
        return PERSON_NAME, f"{said}, and {pt.name} is a table of people"
