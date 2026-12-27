"""Whether a New Zealand DIMS mandate is open: five things on file, each recorded by a person from a document (B-727).

A discretionary investment management service decides for the client, so before it does anything the client agreement,
the written investment authority, the investment proposal, the service disclosure statement and a custodian are on
file (FMC Act 2013 ss 430, 431, 437, 445; FMC Regulations 2014 regs 204 to 206, 226). Until all five are, the DIMS track
is not open: a book-moving approval is refused, a direct order is refused, and `act()` places nothing, each naming what
is missing.

Where each is kept. The agreement, the proposal and the disclosure statement are the client's documents and sit in the
consent registry (`consents.py`, the New Zealand kinds), where the household stands in for the investor. The investment
authority has terms the rebalancer reads, so it has its own versions (`investment_authority.py`). The custodian is
recorded here: its name, that it is a body corporate, and that it is not the licensee; an associated person counts only
with the licence condition that permits it on file (s 445(2)). Nothing here is worked out. A document not on file reads
"not on file", which does not mean it does not exist, and nothing here says the firm complies.

A document dated after the authority was granted is on file and is named as late: the Act asks for each at or before
the grant, and a late one is a person's to look at, not something a gate can put right.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import consents, firm_time, investment_authority, law_figures, licences
from app.core import decision_rights
from app.core.db import utcnow
from app.models.consent_registry import ConsentRecord
from app.models.enums import UserRole
from app.models.graph import Household, LegalEntity, Mandate, Person
from app.models.identity import AuditEvent
from app.models.nz_dims import DimsCustodian
from app.models.tenant import Firm

CUSTODIAN_RECORDERS = frozenset({UserRole.ADVISER, UserRole.PORTFOLIO_TEAM, UserRole.OPERATIONS})
ON_FILE, NOT_ON_FILE, NOT_MET = "on_file", "not_on_file", "not_met"
# The five, in the order a file is built: (key, label, the consent kind or None, the law figure it is cited from).
ITEMS = (
    ("client_agreement", "Client agreement", "nz_dims_client_agreement", "nz_dims_client_agreement"),
    ("investment_authority", "Investment authority", None, "nz_dims_investment_authority"),
    ("investment_proposal", "Investment proposal", "nz_dims_investment_proposal", "nz_dims_investment_proposal"),
    ("service_disclosure", "Service disclosure statement", "nz_dims_service_disclosure", "nz_dims_service_disclosure"),
    ("custodian", "Custodian", None, "nz_dims_custody"),
)
CITATION = "FMC Act 2013 ss 430, 431, 437, 445; FMC Regulations 2014 regs 204 to 206, 226"


class DimsGateError(ValueError):
    """Why this cannot be recorded, or why the DIMS track is not open."""


def holds_dims(firm) -> bool:
    return any(l.key == licences.NZ_DIMS for l in licences.held(firm))


def on_dims_track(firm, mandate: Mandate | None) -> bool:
    track = licences.track_for(firm, mandate) if mandate is not None else None
    return track is not None and track.key == licences.NZ_DIMS


async def household_of(session: AsyncSession, mandate: Mandate) -> Household | None:
    owner = await session.get(Person, mandate.person_id) if mandate.person_id else None
    owner = owner or (await session.get(LegalEntity, mandate.entity_id) if mandate.entity_id else None)
    return await session.get(Household, owner.household_id) if owner is not None and owner.household_id else None


async def custodian_in_force(session: AsyncSession, mandate_id: uuid.UUID) -> DimsCustodian | None:
    return (await session.execute(select(DimsCustodian).where(DimsCustodian.mandate_id == mandate_id)
                                  .order_by(DimsCustodian.version.desc()).limit(1))).scalars().first()


def custodian_view(row: DimsCustodian | None) -> dict | None:
    if row is None:
        return None
    return {"id": str(row.id), "version": row.version, "name": row.name, "appointed_on": row.appointed_on.isoformat(),
            "document": row.document, "body_corporate": row.body_corporate, "is_licensee": row.is_licensee,
            "associated": row.associated, "condition_document": row.condition_document, "recorded_by": row.recorded_by,
            "reason": row.reason}


def custodian_state(body_corporate: bool, is_licensee: bool, associated: bool, condition_document: str | None) -> tuple[str, str | None]:
    """Whether a custodian is one s 445 allows, and if not, what stands against it."""
    if is_licensee:
        return NOT_MET, "recorded as the licensee itself"
    if not body_corporate:
        return NOT_MET, "not recorded as a body corporate"
    if associated and not condition_document:
        return NOT_MET, "an associated person, and the licence condition permitting it is not on file"
    return ON_FILE, None


def _item(key: str, label: str, figure: str, today: date, state: str, *, dated: date | None = None, document: str | None = None,
          detail: str | None = None, late: bool = False) -> dict:
    return {"key": key, "label": label, "state": state, "dated": dated.isoformat() if dated else None, "document": document,
            "detail": detail, "late": late, "source": law_figures.get(figure, today).source}


async def status(session: AsyncSession, firm: Firm, mandate: Mandate) -> dict:
    """The five things for one mandate, and whether the DIMS track is open for it. Writes nothing."""
    today = firm_time.today(firm)
    household = await household_of(session, mandate)
    base = {"mandate_id": str(mandate.id), "mandate": mandate.name, "household_id": str(household.id) if household else None,
            "household": household.name if household else None, "as_of": today.isoformat(), "citation": CITATION}
    if not on_dims_track(firm, mandate):
        return {**base, "applies": False, "open": None, "items": [], "missing": [], "late": []}
    rows = list((await session.execute(select(ConsentRecord).where(
        ConsentRecord.firm_id == firm.id, ConsentRecord.household_id == household.id))).scalars().all()) if household else []
    stands = consents.standing(rows)
    authority = await investment_authority.in_force(session, mandate.id)
    granted = authority.granted_on if authority else None
    custodian = await custodian_in_force(session, mandate.id)
    items = []
    for key, label, kind, figure in ITEMS:
        if kind is not None:
            r = stands.get(kind)
            if r is None or r.status != "granted":
                items.append(_item(key, label, figure, today, NOT_ON_FILE, detail="withdrawn" if r is not None else None))
            else:
                items.append(_item(key, label, figure, today, ON_FILE, dated=r.given_on, document=r.evidence,
                                   late=bool(granted and r.given_on > granted)))
        elif key == "investment_authority":
            items.append(_item(key, label, figure, today, ON_FILE if authority else NOT_ON_FILE, dated=granted,
                               document=authority.document if authority else None))
        elif custodian is None:
            items.append(_item(key, label, figure, today, NOT_ON_FILE))
        else:
            state, why = custodian_state(custodian.body_corporate, custodian.is_licensee, custodian.associated, custodian.condition_document)
            items.append(_item(key, label, figure, today, state, dated=custodian.appointed_on, document=custodian.document,
                               detail=custodian.name + (f": {why}" if why else ""),
                               late=bool(state == ON_FILE and granted and custodian.appointed_on > granted)))
    missing = [i["label"] + (f" ({i['detail']})" if i["state"] == NOT_MET and i["detail"] else "") for i in items if i["state"] != ON_FILE]
    return {**base, "applies": True, "open": not missing, "items": items, "missing": missing,
            "late": [i["label"] for i in items if i["late"]]}


def refusal_text(s: dict) -> str:
    return (f"The DIMS track is not open for {s['mandate']}. Not on file: {'; '.join(s['missing'])}. Each is recorded by a "
            f"person from its document ({CITATION}).")


async def mandate_refusal(session: AsyncSession, firm: Firm, mandate: Mandate | None) -> str | None:
    """Why nothing may be decided or placed on this mandate yet, or None. A mandate on any other track is never held."""
    if mandate is None or not on_dims_track(firm, mandate):
        return None
    s = await status(session, firm, mandate)
    return None if s["open"] else refusal_text(s)


async def refusal(session: AsyncSession, firm: Firm, rec) -> str | None:
    """Why this book-moving proposal may not be approved yet (`runtime.decide`), or None."""
    if not holds_dims(firm) or not decision_rights.moves_the_book(rec.agent_key):
        return None
    if rec.subject_type != "mandate" or not rec.subject_id:
        return None
    return await mandate_refusal(session, firm, await session.get(Mandate, rec.subject_id))


async def for_firm(session: AsyncSession, firm: Firm) -> list[dict]:
    """Every active mandate on the DIMS track, with its five."""
    if not holds_dims(firm):
        return []
    out = []
    for m in (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id, Mandate.is_active.is_(True))
                                    .order_by(Mandate.name, Mandate.id))).scalars().all():
        if on_dims_track(firm, m):
            out.append(await status(session, firm, m))
    return out


# ── The custodian, recorded from its document ────────────────────────────────────────────────────────────────────────

def _flag(value, what: str) -> bool:
    if isinstance(value, bool):
        return value
    said = str(value if value is not None else "").strip().lower()
    if said in ("true", "yes"):
        return True
    if said in ("false", "no"):
        return False
    raise DimsGateError(f"Say whether {what}, as the document shows it: true or false.")


async def prepare_custodian(session: AsyncSession, firm: Firm, role, *, mandate_id=None, name: str | None = None, appointed_on=None,
                            document: str | None = None, body_corporate=None, is_licensee=None, associated=None,
                            condition_document: str | None = None, reason: str | None = None) -> dict:
    """Every check `record_custodian` makes, with nothing written."""
    if not holds_dims(firm):
        raise DimsGateError("A DIMS custodian is recorded for a New Zealand firm that holds a DIMS licence.")
    if role not in CUSTODIAN_RECORDERS:
        raise DimsGateError("An adviser, the portfolio team or operations records a DIMS custodian, from the custody or client agreement.")
    try:
        mid = mandate_id if isinstance(mandate_id, uuid.UUID) else uuid.UUID(str(mandate_id))
    except ValueError:
        raise DimsGateError("Give the mandate.")
    mandate = await session.get(Mandate, mid)
    if mandate is None or mandate.firm_id != firm.id:
        raise DimsGateError("Mandate not found.")
    if not mandate.is_active:
        raise DimsGateError("This mandate is not active.")
    who = " ".join((name or "").split())
    if len(who) < 2:
        raise DimsGateError("Name the custodian, as the document names it.")
    if len(who) > 200:
        raise DimsGateError("Name the custodian in 200 characters or fewer.")
    today = firm_time.today(firm)
    try:
        day = appointed_on if isinstance(appointed_on, date) else date.fromisoformat(str(appointed_on or "").strip())
    except ValueError:
        raise DimsGateError("Give the day the custodian was appointed, as YYYY-MM-DD.")
    if day > today:
        raise DimsGateError("The appointment's day cannot be in the future.")
    doc = " ".join((document or "").split())
    if len(doc) < 5:
        raise DimsGateError("Name the document that appoints the custodian and where it is filed.")
    if len(doc) > 300:
        raise DimsGateError("Name the document in 300 characters or fewer.")
    corporate = _flag(body_corporate, "the custodian is a body corporate")
    licensee = _flag(is_licensee, "the custodian is the licensee itself")
    linked = _flag(associated if associated not in (None, "") else False, "the custodian is an associated person of the licensee")
    if not licensee and who.lower() == " ".join((firm.name or "").split()).lower():
        raise DimsGateError(f"{who} is this firm's own name. If the firm holds the assets itself, record it as the licensee.")
    condition = " ".join((condition_document or "").split()) or None
    if condition and not linked:
        raise DimsGateError("A licence condition is recorded only for an associated custodian.")
    why = " ".join((reason or "").split()) or None
    before = await custodian_in_force(session, mandate.id)
    if before is not None:
        if why is None:
            raise DimsGateError("A custodian is already on record for this mandate: say why it is recorded again.")
        same = (before.name, before.appointed_on, before.document, before.body_corporate, before.is_licensee, before.associated,
                before.condition_document) == (who, day, doc, corporate, licensee, linked, condition)
        if same:
            raise DimsGateError("Nothing changes: this custodian is already on file.")
    return {"mandate": mandate, "household": await household_of(session, mandate), "name": who, "appointed_on": day, "document": doc,
            "body_corporate": corporate, "is_licensee": licensee, "associated": linked, "condition_document": condition, "reason": why,
            "before": before, "counts": custodian_state(corporate, licensee, linked, condition)}


async def record_custodian(session: AsyncSession, firm: Firm, role, *, by: str, actor=None, **terms) -> dict:
    p = await prepare_custodian(session, firm, role, **terms)
    mandate = p["mandate"]
    # Under a lock on the mandate, so two recordings cannot take the same version.
    await session.execute(select(Mandate.id).where(Mandate.id == mandate.id).with_for_update())
    version = ((await session.execute(select(func.max(DimsCustodian.version)).where(DimsCustodian.mandate_id == mandate.id))).scalar() or 0) + 1
    row = DimsCustodian(created_at=utcnow(), firm_id=firm.id, mandate_id=mandate.id, version=version, name=p["name"],
                        appointed_on=p["appointed_on"], document=p["document"], body_corporate=p["body_corporate"],
                        is_licensee=p["is_licensee"], associated=p["associated"], condition_document=p["condition_document"],
                        reason=p["reason"], recorded_by=by)
    session.add(row)
    session.add(AuditEvent(firm_id=firm.id, actor_id=getattr(actor, "id", None), actor_email=getattr(actor, "email", None) or by,
                           event_type="dims_custodian.recorded", subject=mandate.name[:200],
                           detail={"mandate_id": str(mandate.id), "version": version, "name": row.name, "document": row.document,
                                   "body_corporate": row.body_corporate, "is_licensee": row.is_licensee, "associated": row.associated,
                                   "reason": row.reason}))
    await session.flush()
    return {"custodian": custodian_view(row), "gate": await status(session, firm, mandate)}
