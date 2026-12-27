"""The account a custodian opened for a New Zealand onboarding case, as a person recorded it (B-751).

A New Zealand firm has no custodian connected and is given no US stand-in (B-810), so the account opener opens nothing
for it. The custodian opens the account on its own paper; a person in operations, or the adviser, then records what
that paper says: the custodian's name, the platform the account is run on where the document names one, the reference
the custodian gave, the day it was opened and the document it came from. Added and never edited: a correction is a new
version with its reason, and the highest version stands.

The account's state is still worked out, never set (`account_states.py`). That reading takes "the custodian has opened
the account" from the case's custodian evidence, which until now only a connector wrote. This record is that evidence
for a New Zealand case: recording it writes the same four facts onto the case (name, reference, opened, when) and the
custodian's name onto the account in the book, and `account_states.state_of` reads "open" from them as it does for a
connector's. Nothing here names a state, and nothing is transferred into an account with no such record
(`api/onboarding.py` refuses a transfer in until the case reads opened).

Two facts that are kept apart, and where they are one:
  - Who may hold a DIMS mandate's money and property is the mandate's own record (`dims_gate.py`, FMC Act 2013 s 445:
    a body corporate other than the licensee). That is the appointment, with what the document shows about the
    custodian.
  - That a custodian opened this account, with this reference, on this day, is recorded here. That is the account.
For a case whose mandate is on the DIMS track the custodian's name is one fact, so it is not typed twice: it is taken
from the mandate's DIMS custodian record, a name that disagrees with it is refused, and with no DIMS custodian on file,
or one that does not count under s 445, the account is not recorded until that is. On the advice track there is no
DIMS appointment, and the name is what the person read off the custodian's confirmation.

Nothing here looks a custodian up, checks that it is licensed or says the firm complies. Not on file means nothing is
recorded here, not that no account exists.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, time, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import account_states, dims_gate, firm_time, law_figures, licences, markets
from app.core.db import utcnow
from app.models.enums import UserRole
from app.models.graph import Account, Mandate
from app.models.identity import AuditEvent
from app.models.nz_custody import CustodianAccountRecord
from app.models.onboarding import OnboardingCase, TransferRequest
from app.models.tenant import Firm

RECORDERS = frozenset({UserRole.OPERATIONS, UserRole.ADVISER})
REFUSED_ROLE = "Operations or the adviser records the account a custodian opened, from the custodian's confirmation."
# A connector's stand-in is not a custodian anybody recorded (agents/custodian_account_opener.US_STAND_INS, and India's).
STAND_INS = ("mock_schwab", "schwab", "simulated_depository", "mock_depository")
SOURCE_KEY = "nz_dims_custody"
SHOWN_VERSIONS = 5


class CustodyError(ValueError):
    """Why the custodian's account cannot be recorded."""


def applies(firm) -> bool:
    return markets.code(getattr(firm, "jurisdiction", None)) == "NZ"


def _uuid(value, what: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        raise CustodyError(f"Give the {what}.")


async def in_force(session: AsyncSession, case_id: uuid.UUID) -> CustodianAccountRecord | None:
    return (await session.execute(select(CustodianAccountRecord).where(CustodianAccountRecord.case_id == case_id)
                                  .order_by(CustodianAccountRecord.version.desc()).limit(1))).scalars().first()


def record_view(r: CustodianAccountRecord | None) -> dict | None:
    if r is None:
        return None
    return {"id": str(r.id), "version": r.version, "custodian": r.custodian, "platform": r.platform,
            "account_reference": r.account_reference, "opened_on": r.opened_on.isoformat(), "document": r.document,
            "from_dims_record": r.dims_custodian_id is not None, "reason": r.reason, "recorded_by": r.recorded_by,
            "recorded_by_role": r.recorded_by_role}


async def mandate_of(session: AsyncSession, firm: Firm, case: OnboardingCase) -> Mandate | None:
    """The mandate the case was opened into, if it has been."""
    mid = (case.materialized or {}).get("mandate_id")
    if not mid:
        return None
    try:
        mandate = await session.get(Mandate, uuid.UUID(str(mid)))
    except ValueError:
        return None
    return mandate if mandate is not None and mandate.firm_id == firm.id else None


async def _state(session: AsyncSession, firm: Firm, case: OnboardingCase) -> dict | None:
    """The account's worked-out state, for a case that has been activated. Before that, the documents and compliance
    gates decide it, and the board reads those (`api/onboarding.states_overview`); here it reads None."""
    if not case.activated_at:
        return None
    from app.api.onboarding import _first_fills

    transfers = list((await session.execute(select(TransferRequest).where(TransferRequest.case_id == case.id))).scalars().all())
    fills = await _first_fills(session, [case])
    st = account_states.state_of(case, data_complete=True, gates_blocking=False, transfers=transfers, first_fill=fills.get(case.id))
    owner, _sla = account_states.POLICY[st["state"]]
    return {"state": st["state"], "step": account_states.STATES.index(st["state"]) + 1, "steps": len(account_states.STATES),
            "owner": owner, "since": firm_time.today(firm, st["since"]).isoformat() if st["since"] else None}


async def case_view(session: AsyncSession, firm: Firm, case: OnboardingCase) -> dict:
    """One onboarding account: what is recorded about its custodian, and where the account stands. Writes nothing."""
    today = firm_time.today(firm)
    rows = (await session.execute(select(CustodianAccountRecord).where(CustodianAccountRecord.case_id == case.id)
                                  .order_by(CustodianAccountRecord.version.desc()))).scalars().all()
    mandate = await mandate_of(session, firm, case)
    on_dims = dims_gate.on_dims_track(firm, mandate)
    dims = await dims_gate.custodian_in_force(session, mandate.id) if on_dims else None
    track = licences.track_for(firm, mandate) if mandate is not None else None
    state = await _state(session, firm, case)
    opened = case.custodian_push_status == "active"
    return {"case_id": str(case.id), "account": case.prospect_name, "registration_type": case.registration_type,
            "status": str(case.status), "activated": bool(case.activated_at), "as_of": today.isoformat(),
            "record": record_view(rows[0]) if rows else None,
            "versions": [{"version": r.version, "custodian": r.custodian, "account_reference": r.account_reference,
                          "opened_on": r.opened_on.isoformat(), "document": r.document, "reason": r.reason,
                          "recorded_by": r.recorded_by} for r in rows[:SHOWN_VERSIONS]],
            # What the case carries with no record behind it: an account marked open by an earlier seed or a connector.
            "opened": opened, "opened_without_record": bool(opened and not rows),
            "reference_on_case": case.custodian_account_id,
            "mandate_id": str(mandate.id) if mandate else None, "mandate": mandate.name if mandate else None,
            "track": track.key if track else None, "track_name": track.name if track else None,
            "dims": {"applies": on_dims, "custodian": dims_gate.custodian_view(dims),
                     "counts": (dims_gate.custodian_state(dims.body_corporate, dims.is_licensee, dims.associated,
                                                          dims.condition_document)[0] == dims_gate.ON_FILE) if dims else None,
                     "source": law_figures.get(SOURCE_KEY, today).source} if on_dims else {"applies": False},
            "state": state}


async def overview(session: AsyncSession, firm: Firm, *, case_id=None) -> dict:
    """Every onboarding account of a New Zealand firm that has been activated, or one case, with its custodian record."""
    if not applies(firm):
        return {"applies": False, "accounts": []}
    q = select(OnboardingCase).where(OnboardingCase.firm_id == firm.id).order_by(OnboardingCase.created_at.desc(), OnboardingCase.id)
    if case_id is not None:
        q = q.where(OnboardingCase.id == _uuid(case_id, "onboarding case"))
    cases = [c for c in (await session.execute(q)).scalars().all() if str(c.status) != "rejected" or case_id is not None]
    if case_id is not None and not cases:
        raise CustodyError("Case not found.")
    if case_id is None:
        cases = [c for c in cases if c.activated_at or c.custodian_push_status == "active"]
    accounts = [await case_view(session, firm, c) for c in cases]
    return {"applies": True, "as_of": firm_time.today(firm).isoformat(), "accounts": accounts,
            "counts": {"accounts": len(accounts), "recorded": sum(1 for a in accounts if a["record"]),
                       "not_on_file": sum(1 for a in accounts if not a["record"] and not a["opened"]),
                       "opened_without_record": sum(1 for a in accounts if a["opened_without_record"])}}


# ── Recording it, from the custodian's confirmation ──────────────────────────────────────────────────────────────────

def _opened_at(firm: Firm, case: OnboardingCase, day: date, today: date) -> datetime:
    """The instant the clocks measure from. The record holds a day, so: the instant already on the case if it falls on
    that day; now, for an account opened today; otherwise the end of that day on the firm's calendar, so an account
    signed and opened on one day never reads as opened before it was signed."""
    was = case.custodian_push_at
    if was is not None and firm_time.today(firm, was) == day:
        return was
    if day == today:
        return utcnow()
    return datetime.combine(day, time(23, 59, 59), tzinfo=firm_time.zone(firm)).astimezone(timezone.utc)


async def prepare(session: AsyncSession, firm: Firm, role, *, case_id=None, custodian: str | None = None, platform: str | None = None,
                  account_reference: str | None = None, opened_on=None, document: str | None = None, reason: str | None = None) -> dict:
    """Every check `record` makes, with nothing written."""
    if not applies(firm):
        raise CustodyError("A custodian's account is recorded by a person for a firm in New Zealand. Elsewhere the account "
                           "opener records what the connected custodian returns.")
    if role not in RECORDERS:
        raise CustodyError(REFUSED_ROLE)
    case = await session.get(OnboardingCase, _uuid(case_id, "onboarding case"))
    if case is None or case.firm_id != firm.id:
        raise CustodyError("Case not found.")
    if str(case.status) == "rejected":
        raise CustodyError("This case is closed.")
    if str(case.status) != "approved" or not case.activated_at:
        raise CustodyError("This account has not been activated in the book yet, so there is nothing for a custodian to have "
                           "opened. Record the custodian's account once the case is approved and activated.")
    today = firm_time.today(firm)
    reference = " ".join((account_reference or "").split())
    if len(reference) < 3:
        raise CustodyError("Give the account reference the custodian gave, as its confirmation shows it.")
    if len(reference) > 64:
        raise CustodyError("Give the account reference in 64 characters or fewer.")
    try:
        day = opened_on if isinstance(opened_on, date) else date.fromisoformat(str(opened_on or "").strip())
    except ValueError:
        raise CustodyError("Give the day the custodian opened the account, as YYYY-MM-DD.")
    if day > today:
        raise CustodyError("The day the account was opened cannot be in the future.")
    doc = " ".join((document or "").split())
    if len(doc) < 5:
        raise CustodyError("Name the document this comes from and where it is filed: the custodian's account confirmation, its welcome letter.")
    if len(doc) > 300:
        raise CustodyError("Name the document in 300 characters or fewer.")
    where = " ".join((platform or "").split()) or None
    if where and len(where) > 120:
        raise CustodyError("Name the platform in 120 characters or fewer.")
    named = " ".join((custodian or "").split())
    mandate = await mandate_of(session, firm, case)
    dims = None
    if dims_gate.on_dims_track(firm, mandate):
        # One fact, one store: who holds a DIMS mandate's assets is the mandate's record, and this account follows it.
        dims = await dims_gate.custodian_in_force(session, mandate.id)
        if dims is None:
            raise CustodyError(f"{mandate.name} is on the DIMS track and no DIMS custodian is on file for it. Record who holds its "
                               "assets first (record_dims_custodian): a DIMS custodian is a body corporate other than the "
                               "licensee (FMC Act 2013 s 445).")
        state, why = dims_gate.custodian_state(dims.body_corporate, dims.is_licensee, dims.associated, dims.condition_document)
        if state != dims_gate.ON_FILE:
            raise CustodyError(f"The DIMS custodian on file for {mandate.name} is {dims.name}, {why}, so it does not count under "
                               "FMC Act 2013 s 445. Record the custodian that holds the assets first (record_dims_custodian).")
        if named and named.lower() != dims.name.lower():
            raise CustodyError(f"The DIMS custodian on file for {mandate.name} is {dims.name}, not {named}. If the custodian has "
                               "changed, record that on the mandate first (record_dims_custodian); the account follows it.")
        named = dims.name
    if len(named) < 2:
        raise CustodyError("Name the custodian, as its confirmation names it.")
    if len(named) > 120:
        raise CustodyError("Name the custodian in 120 characters or fewer.")
    if named.lower() in STAND_INS:
        raise CustodyError(f"'{named}' is a connector's stand-in here, not a custodian. Give the custodian's name as its document shows it.")
    other = (await session.execute(select(OnboardingCase).where(
        OnboardingCase.firm_id == firm.id, OnboardingCase.id != case.id,
        func.lower(OnboardingCase.custodian_account_id) == reference.lower()))).scalars().first()
    if other is not None:
        raise CustodyError(f"Reference {reference} is already on {other.prospect_name}'s account. A custodian gives each account its own.")
    why = " ".join((reason or "").split()) or None
    before = await in_force(session, case.id)
    if before is not None:
        if why is None:
            raise CustodyError("A custodian's account is already on record for this case: say why it is recorded again.")
        if (before.custodian, before.platform, before.account_reference, before.opened_on, before.document) == (named, where, reference, day, doc):
            raise CustodyError("Nothing changes: this account is already on file.")
    elif case.custodian_account_id and case.custodian_account_id.lower() != reference.lower() and why is None:
        raise CustodyError(f"This case already carries the reference {case.custodian_account_id}, with no record behind it. Say why "
                           f"{reference} is the one to record.")
    return {"case": case, "mandate": mandate, "dims": dims, "custodian": named, "platform": where, "account_reference": reference,
            "opened_on": day, "document": doc, "reason": why, "before": before, "today": today,
            "track": licences.track_for(firm, mandate) if mandate is not None else None}


async def record(session: AsyncSession, firm: Firm, role, *, by: str, actor=None, **terms) -> dict:
    p = await prepare(session, firm, role, **terms)
    case = p["case"]
    # Under a lock on the case, so two recordings cannot take the same version.
    await session.execute(select(OnboardingCase.id).where(OnboardingCase.id == case.id).with_for_update())
    version = ((await session.execute(select(func.max(CustodianAccountRecord.version)).where(
        CustodianAccountRecord.case_id == case.id))).scalar() or 0) + 1
    row = CustodianAccountRecord(created_at=utcnow(), firm_id=firm.id, case_id=case.id, version=version, custodian=p["custodian"],
                                 platform=p["platform"], account_reference=p["account_reference"], opened_on=p["opened_on"],
                                 document=p["document"], dims_custodian_id=p["dims"].id if p["dims"] is not None else None,
                                 reason=p["reason"], recorded_by=by, recorded_by_role=str(getattr(role, "value", role)))
    session.add(row)
    # The evidence the worked-out state reads, as a connector would have left it (account_states.state_of).
    was = {"custodian_name": case.custodian_name, "custodian_account_id": case.custodian_account_id,
           "custodian_push_status": case.custodian_push_status}
    case.custodian_push_at = _opened_at(firm, case, p["opened_on"], p["today"])
    case.custodian_name = p["custodian"]
    case.custodian_account_id = p["account_reference"]
    case.custodian_push_status = "active"
    account_id = (case.materialized or {}).get("account_id")
    if account_id:
        try:
            account = await session.get(Account, uuid.UUID(str(account_id)))
        except ValueError:
            account = None
        if account is not None and account.firm_id == firm.id:
            account.custodian = p["custodian"]
    session.add(AuditEvent(firm_id=firm.id, actor_id=getattr(actor, "id", None), actor_email=getattr(actor, "email", None) or by,
                           event_type="custodian_account.recorded", subject=case.prospect_name[:200],
                           detail={"case_id": str(case.id), "version": version, "custodian": row.custodian, "platform": row.platform,
                                   "account_reference": row.account_reference, "opened_on": row.opened_on.isoformat(),
                                   "document": row.document, "from_dims_record": row.dims_custodian_id is not None,
                                   "reason": row.reason, "was": was}))
    await session.flush()
    return await case_view(session, firm, case)
