"""Family governance and family-office coverage (B-592, the 2035 outlook).

Two things, both from what a person recorded:

  - The family council, from its charter: members and their roles, the rules the family decides by (in the charter's words,
    never paraphrased), and how often it meets. A new charter is recorded as a new version and the latest adopted stands;
    nothing is edited. The meetings held are recorded from their minutes. The next meeting falls due from the last one
    recorded and the charter's cadence, so no meeting on record gives no date, and no meeting on record does not mean none
    was held. A charter that states no cadence gives no date either; it says so.
  - Which family-office services are on file for the household, read from where each is already kept: estate papers
    (`client_file`), protection policies (`protection`), a filed tax return (`tax_returns`, US only), health cover
    (`health_cover`), governance (here) and next-gen steps (the heir journey). Each reads on file, with its evidence, or not
    on file, never none: an attorney, an insurer or another adviser may hold what the firm does not. Giving has no record
    of its own here (its choices go to the advice file), so it reads not kept here. A service the household's market does
    not use here reads not used in this market.

It advises nothing, raises no task and changes no figure; a client does not read it, and reaches it through their adviser.
"""
from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.aurea_core.reviews import add_months
from app.models.enums import UserRole
from app.models.family_office import FamilyCharter, FamilyMeeting
from app.models.graph import Household, Person
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER})
READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS, UserRole.BRANCH_LEADER,
                     UserRole.COMPLIANCE, UserRole.ADMIN, UserRole.PORTFOLIO_TEAM})
SERVICES = ("estate_papers", "protection", "tax_return", "giving", "healthcare", "governance", "next_gen")
SERVICE_WORDS = {"estate_papers": "Estate papers", "protection": "Protection", "tax_return": "Tax return", "giving": "Giving",
                 "healthcare": "Health cover", "governance": "Family governance", "next_gen": "Next-gen steps"}
NOT_ON_FILE = "not on file: the firm holds no record, which does not mean there is none"
DECIDES = "nothing: it lays out what is on file; what a family should put in place is for the family and its adviser"


class FamilyOfficeError(Exception):
    """A read or a record that cannot be made, in words a person can act on."""


def _may(role: Any, allowed: frozenset, words: str) -> None:
    try:
        if UserRole(role) not in allowed:
            raise FamilyOfficeError(words)
    except ValueError:
        raise FamilyOfficeError(words)


def check_reader(role: Any) -> None:
    _may(role, READERS, "Family governance is read by the firm's staff; a client's adviser shares it.")


def _day(value, label: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except (TypeError, ValueError):
        raise FamilyOfficeError(f"Give {label} as YYYY-MM-DD.")


def _doc(value, what: str) -> str:
    doc = str(value or "").strip()
    if len(doc) < 3:
        raise FamilyOfficeError(f"Name the document it was read from: {what}.")
    return doc[:300]


def _list(value) -> list:
    """The conversation hands a list over as a list, as JSON text, or as lines."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        import json

        try:
            parsed = json.loads(value)
            value = parsed if isinstance(parsed, list) else [parsed]
        except ValueError:
            value = [x for x in value.replace(";", "\n").splitlines()]
    return [x for x in (value if isinstance(value, list) else [value]) if x not in (None, "")]


async def _household(session: AsyncSession, firm: Firm, household_id: Any) -> Household:
    try:
        h = await session.get(Household, uuid.UUID(str(household_id)))
    except (TypeError, ValueError):
        h = None
    if h is None or h.firm_id != firm.id:
        raise FamilyOfficeError("Household not found.")
    return h


# ── The council ────────────────────────────────────────────────────────────────────────────────

def standing_charter(charters: list[FamilyCharter]) -> FamilyCharter | None:
    """The latest adopted; two adopted the same day, the later recorded."""
    return max(charters, key=lambda c: (c.adopted_on, c.created_at or 0), default=None)


def next_meeting(charter: FamilyCharter | None, meetings: list[FamilyMeeting], today: date) -> dict:
    """When the council next meets, from the last meeting recorded and the charter's cadence. Pure."""
    last = max((m.held_on for m in meetings), default=None)
    if charter is None:
        return {"due_on": None, "overdue": False, "basis": "no charter on file"}
    if not charter.meeting_every_months:
        return {"due_on": None, "overdue": False, "basis": "the charter states no cadence"}
    if last is None:
        return {"due_on": None, "overdue": False, "basis": "no meeting on record, which does not mean none was held"}
    due = add_months(last, int(charter.meeting_every_months))
    return {"due_on": due.isoformat(), "overdue": due < today, "days_over": (today - due).days if due < today else 0,
            "basis": f"the last meeting on record and the charter's cadence of {charter.meeting_every_months} months"}


def _charter_view(c: FamilyCharter) -> dict:
    return {"id": str(c.id), "adopted_on": c.adopted_on.isoformat(), "document": c.source_document, "members": list(c.members or []),
            "decision_rules": list(c.decision_rules or []), "meeting_every_months": c.meeting_every_months}


def _meeting_view(m: FamilyMeeting) -> dict:
    return {"id": str(m.id), "held_on": m.held_on.isoformat(), "attendees": list(m.attendees or []), "covered": m.covered,
            "decisions": list(m.decisions or []), "document": m.source_document}


# ── Coverage ───────────────────────────────────────────────────────────────────────────────────

def _on(evidence: str, **more) -> dict:
    return {"status": "on_file", "evidence": evidence, **more}


def _off(**more) -> dict:
    return {"status": "not_on_file", "evidence": NOT_ON_FILE, **more}


async def coverage(session: AsyncSession, firm: Firm, h: Household, people: list[Person], charter: FamilyCharter | None,
                   meetings: list[FamilyMeeting]) -> list[dict]:
    from app.aurea_core import markets
    from app.models.client_experience import HeirJourney
    from app.models.client_file import EstateDocument
    from app.models.health_cover import HealthPolicy
    from app.models.protection import ProtectionPolicy
    from app.models.tax_return import TaxReturn

    pids = [p.id for p in people]
    rows: dict[str, dict] = {}

    docs = (await session.execute(select(EstateDocument).where(EstateDocument.firm_id == firm.id, EstateDocument.person_id.in_(pids)))).scalars().all() if pids else []
    if docs:
        kinds = sorted({d.kind.replace("_", " ") for d in docs})
        latest = max(d.signed_on for d in docs)
        rows["estate_papers"] = _on(f"{len(docs)} document(s): {', '.join(kinds)}", count=len(docs), latest=latest.isoformat())
    else:
        rows["estate_papers"] = _off()

    pols = (await session.execute(select(ProtectionPolicy).where(ProtectionPolicy.firm_id == firm.id, ProtectionPolicy.household_id == h.id,
                                                                 ProtectionPolicy.status == "in_force"))).scalars().all()
    rows["protection"] = (_on(f"{len(pols)} policy(ies) in force: {', '.join(sorted({p.kind.replace('_', ' ') for p in pols}))}", count=len(pols))
                          if pols else _off())

    market = markets.of_household(firm, h.values)
    if market and market.code == "US":
        rets = (await session.execute(select(TaxReturn).where(TaxReturn.firm_id == firm.id, TaxReturn.household_id == h.id))).scalars().all()
        rows["tax_return"] = (_on(f"{len(rets)} return(s), latest for {max(r.tax_year for r in rets)}", count=len(rets),
                                  latest=str(max(r.tax_year for r in rets))) if rets else _off())
    else:
        rows["tax_return"] = {"status": "not_used", "evidence": "a filed return is recorded here for a US household only"}

    rows["giving"] = {"status": "not_kept_here", "evidence": "no giving record is kept here; a giving choice is on the advice file"}

    health = (await session.execute(select(HealthPolicy).where(HealthPolicy.firm_id == firm.id, HealthPolicy.household_id == h.id,
                                                               HealthPolicy.status == "in_force"))).scalars().all()
    rows["healthcare"] = _on(f"{len(health)} health policy(ies) in force", count=len(health)) if health else _off()

    if charter:
        rows["governance"] = _on(f"charter adopted {charter.adopted_on.isoformat()}, {len(meetings)} meeting(s) on record",
                                 latest=charter.adopted_on.isoformat())
    else:
        rows["governance"] = _off()

    heirs = [p for p in people if p.is_next_gen]
    if not heirs:
        rows["next_gen"] = {"status": "not_on_file", "evidence": "no member is marked next generation here"}
    else:
        journeys = (await session.execute(select(HeirJourney).where(HeirJourney.firm_id == firm.id, HeirJourney.person_id.in_([p.id for p in heirs])))).scalars().all()
        steps = [s for j in journeys for s in (j.steps or [])]
        done = sum(1 for s in steps if s.get("done"))
        rows["next_gen"] = (_on(f"{len(journeys)} journey(s), {done} of {len(steps)} steps done", count=len(journeys))
                            if journeys else _off(evidence=f"{len(heirs)} next-gen member(s), no journey started"))
    return [{"service": k, "label": SERVICE_WORDS[k], **rows[k]} for k in SERVICES]


async def for_household(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict | None:
    firm = await session.get(Firm, firm_id)
    h = await session.get(Household, household_id)
    if h is None or firm is None or h.firm_id != firm_id:
        return None
    today = firm_time.today(firm)
    charters = (await session.execute(select(FamilyCharter).where(FamilyCharter.firm_id == firm_id, FamilyCharter.household_id == household_id))).scalars().all()
    meetings = (await session.execute(select(FamilyMeeting).where(FamilyMeeting.firm_id == firm_id, FamilyMeeting.household_id == household_id)
                                      .order_by(FamilyMeeting.held_on.desc()))).scalars().all()
    people = (await session.execute(select(Person).where(Person.firm_id == firm_id, Person.household_id == household_id))).scalars().all()
    charter = standing_charter(list(charters))
    cover = await coverage(session, firm, h, list(people), charter, list(meetings))
    return {"household_id": str(household_id), "household": h.name, "as_of": today.isoformat(),
            "charter": _charter_view(charter) if charter else None,
            "charter_basis": "the latest charter adopted" if charter else "no charter on file, which does not mean the family has none",
            "earlier_charters": [_charter_view(c) for c in sorted(charters, key=lambda c: c.adopted_on, reverse=True) if charter and c.id != charter.id],
            "meetings": [_meeting_view(m) for m in meetings], "next_meeting": next_meeting(charter, list(meetings), today),
            "coverage": cover, "on_file": sum(1 for c in cover if c["status"] == "on_file"),
            "not_on_file": sum(1 for c in cover if c["status"] == "not_on_file"), "decides": DECIDES}


# ── Recording ──────────────────────────────────────────────────────────────────────────────────

async def prepare_charter(session: AsyncSession, firm: Firm, *, role: Any, household_id: Any, members: Any, adopted_on: Any, source_document: Any,
                          decision_rules: Any = None, meeting_every_months: Any = None) -> dict:
    _may(role, RECORDERS, "A family charter is recorded by an adviser or a paraplanner, from the signed charter.")
    h = await _household(session, firm, household_id)
    adopted = _day(adopted_on, "the date it was adopted")
    if adopted > firm_time.today(firm):
        raise FamilyOfficeError("A charter is recorded once it has been adopted.")
    out_members = []
    for raw in _list(members):
        if isinstance(raw, str):
            name, _, role_words = raw.partition(":") if ":" in raw else raw.partition(" - ")
            raw = {"name": name, "role": role_words}
        if not isinstance(raw, dict):
            raise FamilyOfficeError("Give each member as a name and a role.")
        name, words, pid = str(raw.get("name") or "").strip(), str(raw.get("role") or "").strip(), raw.get("person_id")
        if pid:
            try:
                person = await session.get(Person, uuid.UUID(str(pid)))
            except (TypeError, ValueError):
                person = None
            if person is None or person.firm_id != firm.id:
                raise FamilyOfficeError("A member named by id is not one of this firm's people.")
            name = name or person.full_name
        if len(name) < 2 or not words:
            raise FamilyOfficeError("Give each member as a name and the role the charter gives them.")
        out_members.append({"person_id": str(pid) if pid else None, "name": name[:200], "role": words[:120]})
    if not out_members:
        raise FamilyOfficeError("Give the council's members as the charter names them, each with a role.")
    rules = [str(r).strip()[:500] for r in _list(decision_rules) if str(r).strip()]
    every = None
    if meeting_every_months not in (None, ""):
        try:
            every = int(str(meeting_every_months).strip())
        except ValueError:
            raise FamilyOfficeError("Give how often the council meets as a number of months.")
        if not 1 <= every <= 36:
            raise FamilyOfficeError("Give how often the council meets as 1 to 36 months.")
    return {"household": h, "members": out_members, "decision_rules": rules, "meeting_every_months": every, "adopted_on": adopted,
            "document": _doc(source_document, "the signed charter")}


async def record_charter(session: AsyncSession, firm: Firm, *, role: Any, recorded_by: str, **terms) -> dict:
    p = await prepare_charter(session, firm, role=role, **terms)
    row = FamilyCharter(firm_id=firm.id, household_id=p["household"].id, members=p["members"], decision_rules=p["decision_rules"],
                        meeting_every_months=p["meeting_every_months"], adopted_on=p["adopted_on"], source_document=p["document"], recorded_by=recorded_by)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="family_charter_recorded", actor=recorded_by,
                              content={"charter_id": str(row.id), "household_id": str(row.household_id), "adopted_on": row.adopted_on.isoformat(),
                                       "members": len(row.members), "document": row.source_document})
    return await for_household(session, row.household_id, firm_id=firm.id)


async def prepare_meeting(session: AsyncSession, firm: Firm, *, role: Any, household_id: Any, held_on: Any, source_document: Any,
                          attendees: Any = None, covered: Any = None, decisions: Any = None) -> dict:
    _may(role, RECORDERS, "A family meeting is recorded by an adviser or a paraplanner, from its minutes or a note.")
    h = await _household(session, firm, household_id)
    held = _day(held_on, "the day it was held")
    if held > firm_time.today(firm):
        raise FamilyOfficeError("A meeting is recorded once it has been held; a booking is not a meeting.")
    who = [str(a).strip()[:200] for a in _list(attendees) if str(a).strip()]
    if not who:
        raise FamilyOfficeError("Give who attended, as the minutes name them.")
    what = (str(covered).strip()[:2000] or None) if covered else None
    decided = [str(d).strip()[:500] for d in _list(decisions) if str(d).strip()]
    if not what and not decided:
        raise FamilyOfficeError("Give what the meeting covered or what it decided, as the minutes record it.")
    return {"household": h, "held_on": held, "attendees": who, "covered": what, "decisions": decided,
            "document": _doc(source_document, "the minutes or a meeting note")}


async def record_meeting(session: AsyncSession, firm: Firm, *, role: Any, recorded_by: str, **terms) -> dict:
    p = await prepare_meeting(session, firm, role=role, **terms)
    row = FamilyMeeting(firm_id=firm.id, household_id=p["household"].id, held_on=p["held_on"], attendees=p["attendees"], covered=p["covered"],
                        decisions=p["decisions"], source_document=p["document"], recorded_by=recorded_by)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="family_meeting_recorded", actor=recorded_by,
                              content={"meeting_id": str(row.id), "household_id": str(row.household_id), "held_on": row.held_on.isoformat(),
                                       "attendees": len(row.attendees), "document": row.source_document})
    return await for_household(session, row.household_id, firm_id=firm.id)
