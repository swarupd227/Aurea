"""Licences and client consent.

Reading is for staff. Recording a client's answer is for advisers and paraplanners, who hold the
client relationship; it is not a client action, and it is not an approval (runtime.decide is that).
The agent-facing tool is the same action behind a confirmation card.
"""
from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.atlas import runtime
from app.aurea_core import compliance_calendar, consent, licences, pre_advice
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.governance import Recommendation
from app.models.graph import Household
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/licences", tags=["licences"])
ReaderDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                                  UserRole.OPERATIONS, UserRole.BRANCH_LEADER, UserRole.ADMIN))
RECORDERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER})


class AnswerIn(BaseModel):
    given: bool
    channel: str
    evidence_ref: str | None = None
    note: str | None = None
    wants_changes: bool = False


@router.get("")
async def read(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import governance

    result = await licences.overview(db, firm)
    if user.role not in governance.READERS:
        result.pop("rate_card", None)
        result.pop("governance", None)      # the register and the licence map are compliance's, a branch leader's, operations' and the admin's
        result.pop("separation", None)      # the group and its flags are read by the same people
    return {**result, "can_record": user.role in RECORDERS}


@router.get("/nz")
async def read_nz(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """New Zealand: the licences on file, each DIMS mandate's documents, the limit breaks and the adviser register
    (aurea_core/nz_licence.py). Reads only; every record is made in the conversation, behind its Confirm card."""
    from app.aurea_core import nz_licence

    if not nz_licence.is_nz(firm):
        return {"applies": False}
    return {**await nz_licence.pack(db, firm), "awaiting_consent": await consent.awaiting(db, firm)}


@router.get("/nz/registers")
async def read_nz_registers(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """New Zealand: the registers beside the licences (B-735 to B-737, B-795): complaints, the compliance calendar, incidents,
    the outsourcing record and access and correction requests, each for the roles that read it and None for the rest.
    Reads only; every record is made in the conversation, behind its Confirm card."""
    from app.aurea_core import nz_calendar, nz_complaints, nz_incidents, nz_outsourcing, nz_privacy_requests, nz_registration

    if not nz_registration.is_nz(firm):
        return {"applies": False}
    role = UserRole(user.role)
    calendar_readers = {UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.OPERATIONS, UserRole.ADMIN}
    return {
        "applies": True, "market": "NZ",
        "registration": nz_registration.summary(firm),
        "complaints": await nz_complaints.staff_view(db, firm, role) if role in nz_complaints.READERS else None,
        "calendar": await nz_calendar.overview(db, firm) if role in calendar_readers else None,
        "incidents": await nz_incidents.staff_view(db, firm, role) if role in nz_incidents.READERS else None,
        "outsourcing": await nz_outsourcing.staff_view(db, firm, role) if role in nz_outsourcing.READERS else None,
        "requests": await nz_privacy_requests.for_firm(db, firm, role=role) if role in nz_privacy_requests.RECORDERS else None,
    }


@router.post("/consents/{recommendation_id}")
async def answer(recommendation_id: uuid.UUID, body: AnswerIn, user: User = ReaderDep,
                 firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    if user.role not in RECORDERS:
        raise HTTPException(status_code=403, detail="Recording a client's answer is for advisers and paraplanners.")
    rec = (await db.execute(select(Recommendation).where(
        Recommendation.id == recommendation_id, Recommendation.firm_id == firm.id))).scalar_one_or_none()
    if rec is None:
        raise HTTPException(status_code=404, detail="Proposal not found.")
    try:
        rec = await runtime.client_response(
            db, firm=firm, recommendation=rec, given=body.given, wants_changes=body.wants_changes, channel=body.channel,
            evidence_ref=body.evidence_ref, note=body.note, actor_label=user.email)
    except consent.ConsentError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except runtime.AlreadyDecidedError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    await db.commit()
    return {"id": str(rec.id), "status": rec.status, "client_consent": (rec.payload or {}).get("client_consent"),
            "execution_result": (rec.payload or {}).get("execution_result")}


class FilingIn(BaseModel):
    obligation: str
    period: str
    reference: str
    filed_on: date | None = None
    note: str | None = None


class RegistrationIn(BaseModel):
    details: dict
    reason: str


@router.get("/pre-advice/{household_id}")
async def before_advice(household_id: uuid.UUID, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                        db: AsyncSession = Depends(get_db)):
    try:
        return await pre_advice.status(db, firm, household_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/filings")
async def record_filing(body: FilingIn, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                        db: AsyncSession = Depends(get_db)):
    """The tool record_compliance_filing behind its Confirm card is the same action."""
    if user.role != UserRole.COMPLIANCE:
        raise HTTPException(status_code=403, detail="A filing is recorded by compliance.")
    try:
        result = await compliance_calendar.record_filing(db, firm, by=user.email, note=body.note, obligation=body.obligation,
                                                         period=body.period, filed_on=body.filed_on, reference=body.reference)
    except compliance_calendar.CalendarError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.put("/registration")
async def record_registration(body: RegistrationIn, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                              db: AsyncSession = Depends(get_db)):
    """The tool record_sebi_registration behind its Confirm card is the same action."""
    if user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="The firm's registration and officers are its administrator's to record.")
    try:
        result = await compliance_calendar.record_officers(db, firm, user, details=body.details, reason=body.reason)
    except compliance_calendar.CalendarError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


# ── India row 7: residence and a minor's guardian ───────────────────────────────────────────────────────────

class ResidencyIn(BaseModel):
    person_id: uuid.UUID
    document: str
    tax_year: str | None = None
    days_in_india: int | None = None
    days_prior_four_years: int | None = None
    days_prior_seven_years: int | None = None
    nonresident_years_of_prior_ten: int | None = None
    indian_citizen_or_pio: bool | None = None
    left_for_employment_abroad: bool | None = None
    visiting_india: bool | None = None
    india_income: float | None = None
    taxed_elsewhere: bool | None = None
    fema_status: str | None = None
    country_of_residence: str | None = None
    accounts: list[str] | None = None
    pis_permission: str | None = None
    tax_residencies: list[str] | None = None
    us_person: bool | None = None
    us_indicia: list[str] | None = None
    self_certified_on: date | None = None
    note: str | None = None


class GuardianIn(BaseModel):
    minor_person_id: uuid.UUID
    guardian_name: str | None = None
    relationship: str
    document: str
    guardian_person_id: uuid.UUID | None = None
    note: str | None = None


@router.get("/residency")
async def residence(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, guardianship, residency

    return await counsel_review.annotate(db, firm, {**await residency.overview(db, firm), "guardians": await guardianship.overview(db, firm),
                                                    "can_record": user.role in residency.RECORDERS})


@router.get("/residency/{household_id}")
async def household_residence(household_id: uuid.UUID, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                              db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, residency

    try:
        return await counsel_review.annotate(db, firm, await residency.household_view(db, firm, household_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/residency")
async def record_residence(body: ResidencyIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_residency behind its Confirm card is the same action."""
    from app.aurea_core import residency

    if user.role not in residency.RECORDERS:
        raise HTTPException(status_code=403, detail="A residence is recorded by an adviser, a paraplanner or operations.")
    data = body.model_dump(exclude={"note"})
    try:
        result = await residency.record(db, firm, by=user.email, note=body.note, **data)
    except residency.ResidencyError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/guardians")
async def record_guardian(body: GuardianIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_guardian behind its Confirm card is the same action."""
    from app.aurea_core import guardianship, residency

    if user.role not in residency.RECORDERS:
        raise HTTPException(status_code=403, detail="A guardian is recorded by an adviser, a paraplanner or operations.")
    try:
        result = await guardianship.record(db, firm, by=user.email, **body.model_dump())
    except guardianship.GuardianError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


# ── India row 8: Portfolio Manager clients ──────────────────────────────────────────────────────────────────

class PmsIn(BaseModel):
    mandate_id: uuid.UUID
    strategy: str
    kind: str
    signed_on: date
    document: str
    initial_corpus: float | None = None
    segregated: bool | None = None
    benchmarks: list[str] | None = None
    fee_type: str | None = None
    fixed_rate: float | None = None
    performance_rate: float | None = None
    hurdle_rate: float | None = None
    high_water_mark: bool | None = None
    operating_expense_rate: float | None = None
    exit_load: list[float] | None = None
    note: str | None = None


@router.get("/pms")
async def portfolio_manager_clients(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, pms

    return await counsel_review.annotate(db, firm, {**await pms.overview(db, firm), "can_record": user.role in pms.RECORDERS})


@router.get("/pms/{mandate_id}/report")
async def portfolio_manager_report(mandate_id: uuid.UUID, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                                   db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, pms

    try:
        return await counsel_review.annotate(db, firm, await pms.client_report(db, firm, mandate_id))
    except pms.PmsError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/pms")
async def record_portfolio_manager_agreement(body: PmsIn, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                                             db: AsyncSession = Depends(get_db)):
    """The tool record_pms_agreement behind its Confirm card is the same action."""
    from app.aurea_core import pms

    if user.role not in pms.RECORDERS:
        raise HTTPException(status_code=403, detail="A PMS agreement is recorded by the portfolio team, operations or an adviser.")
    try:
        result = await pms.record(db, firm, by=user.email, **body.model_dump())
    except pms.PmsError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


# ── India row 9: the Account Aggregator and consolidated statements ────────────────────────────────────────

class AaConsentIn(BaseModel):
    household_id: uuid.UUID
    artefact_id: str
    aggregator: str
    purpose_code: str
    fi_types: list[str]
    data_from: date
    data_to: date
    expires_on: date
    document: str
    person_id: uuid.UUID | None = None
    fetch_type: str | None = "onetime"
    consent_start: date | None = None
    note: str | None = None


class AaRevokeIn(BaseModel):
    reason: str
    document: str | None = None


class EcasIn(BaseModel):
    household_id: uuid.UUID
    kind: str
    statement_date: date
    document: str
    lines: str
    person_id: uuid.UUID | None = None
    period_from: date | None = None


@router.get("/aggregator")
async def aggregator_overview(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import account_aggregator

    return {**await account_aggregator.overview(db, firm), "can_record": user.role in account_aggregator.RECORDERS}


@router.post("/aggregator/consents")
async def record_aggregator_consent(body: AaConsentIn, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                                    db: AsyncSession = Depends(get_db)):
    """The tool record_aggregator_consent behind its Confirm card is the same action."""
    from app.aurea_core import account_aggregator

    if user.role not in account_aggregator.RECORDERS:
        raise HTTPException(status_code=403, detail="A consent is recorded by an adviser, a paraplanner or operations.")
    try:
        result = await account_aggregator.record_consent(db, firm, by=user.email, **body.model_dump())
    except account_aggregator.AggregatorError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/aggregator/consents/{consent_id}/revoke")
async def revoke_aggregator_consent(consent_id: uuid.UUID, body: AaRevokeIn, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                                    db: AsyncSession = Depends(get_db)):
    from app.aurea_core import account_aggregator

    if user.role not in account_aggregator.RECORDERS:
        raise HTTPException(status_code=403, detail="A withdrawal is recorded by an adviser, a paraplanner or operations.")
    try:
        result = await account_aggregator.revoke_consent(db, firm, by=user.email, consent_id=consent_id, reason=body.reason, document=body.document)
    except account_aggregator.AggregatorError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/aggregator/pull")
async def pull_aggregator(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import account_aggregator

    if user.role not in account_aggregator.RECORDERS:
        raise HTTPException(status_code=403, detail="Fetching is for an adviser, a paraplanner or operations.")
    try:
        result = await account_aggregator.pull(db, firm, by=user.email)
    except account_aggregator.AggregatorError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/aggregator/statements")
async def record_ecas(body: EcasIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_ecas behind its Confirm card is the same action."""
    from app.aurea_core import account_aggregator

    if user.role not in account_aggregator.RECORDERS:
        raise HTTPException(status_code=403, detail="A statement is recorded by an adviser, a paraplanner or operations.")
    data = body.model_dump()
    try:
        result = await account_aggregator.record_ecas(db, firm, by=user.email, lines_text=data.pop("lines"), **data)
    except account_aggregator.AggregatorError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    result.pop("held_away", None)
    await db.commit()
    return result


# ── India row 10: the complaints register and the advertising check ────────────────────────────────────────

class ComplaintIn(BaseModel):
    complainant: str
    source: str
    category: str
    summary: str
    received_on: date | None = None
    household_id: uuid.UUID | None = None
    scores_reference: str | None = None
    reference: str | None = None
    document: str | None = None
    about_advice: bool | None = None


class ComplaintStepIn(BaseModel):
    kind: str
    happened_on: date | None = None
    outcome: str | None = None
    reference: str | None = None
    note: str | None = None
    link_kind: str | None = None
    link: str | None = None


class ComplaintDaysIn(BaseModel):
    ack_days: int | None = None
    target_days: int | None = None
    reason: str


class AdvertisingIn(BaseModel):
    text: str
    kind: str = "message"


@router.get("/complaints")
async def complaints_register(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import complaints, counsel_review

    return await counsel_review.annotate(db, firm, await complaints.staff_view(db, firm, user.role))


@router.get("/complaints/annexure-c/{period}")
async def complaints_annexure(period: str, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import complaints

    if user.role not in complaints.READERS:
        raise HTTPException(status_code=403, detail="The register is read by compliance, a branch leader and operations.")
    try:
        return {"annexure_c": await complaints.annexure_c(db, firm, period)}
    except complaints.ComplaintError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/complaints")
async def record_complaint(body: ComplaintIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_complaint behind its Confirm card is the same action."""
    from app.aurea_core import complaints

    try:
        result = await complaints.record_complaint(db, firm, user.role, by=user.email, **body.model_dump())
    except complaints.ComplaintError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    if user.role not in complaints.READERS:
        return {"recorded": result["recorded"]}
    return result


@router.post("/complaints/{reference}/steps")
async def record_complaint_step(reference: str, body: ComplaintStepIn, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                                db: AsyncSession = Depends(get_db)):
    """The tool record_complaint_step behind its Confirm card is the same action."""
    from app.aurea_core import complaints

    try:
        result = await complaints.record_event(db, firm, user.role, by=user.email, complaint=reference, **body.model_dump())
    except complaints.ComplaintError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    if user.role not in complaints.READERS:
        return {"recorded": result["recorded"]}
    return result


@router.put("/complaints/days")
async def set_complaint_days(body: ComplaintDaysIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool set_complaint_targets behind its Confirm card is the same action; compliance's alone."""
    from app.aurea_core import complaints

    try:
        result = await complaints.set_targets(db, firm, actor=user, **body.model_dump())
    except complaints.ComplaintError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/advertising/check")
async def check_advertising(body: AdvertisingIn, user: User = ReaderDep, firm: Firm = Depends(current_firm)):
    """Findings only: the check approves nothing, and its patterns are not exhaustive."""
    from app.aurea_core import advertising

    return advertising.for_firm(firm, body.text, body.kind)
# ── India row 11: the tax engine's records. Row 12: KYC ─────────────────────────────────────────────────────────

class TaxLossIn(BaseModel):
    person_id: uuid.UUID | None = None
    entity_id: uuid.UUID | None = None
    tax_year: str
    kind: str
    amount: float
    used: float | None = None
    return_filed_on: date | None = None
    document: str
    note: str | None = None


class GrandfatherIn(BaseModel):
    instrument_id: uuid.UUID | None = None
    symbol: str | None = None
    fmv_per_unit: float
    document: str
    note: str | None = None


class KycIn(BaseModel):
    person_id: uuid.UUID | None = None
    entity_id: uuid.UUID | None = None
    case_id: uuid.UUID | None = None
    party_name: str | None = None
    document: str
    ckyc_number: str | None = None
    kra_name: str | None = None
    kra_status: str | None = None
    kyc_completed_on: date | None = None
    verification_mode: str | None = None
    ipv_on: date | None = None
    aadhaar_last4: str | None = None
    aadhaar_xml_dated: date | None = None
    pan_aadhaar_linked: bool | None = None
    id_proof_kind: str | None = None
    id_proof_valid_to: date | None = None
    address_proof_kind: str | None = None
    address_proof_dated: date | None = None
    address_proof_valid_to: date | None = None
    risk_band: str | None = None
    pep: bool | None = None
    structure: str | None = None
    beneficial_owners: list[dict] | None = None
    trigger: str | None = None
    trigger_on: date | None = None
    note: str | None = None


@router.get("/tax-records")
async def tax_records(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import tax_india_full

    return {**await tax_india_full.records(db, firm), "can_record": user.role in tax_india_full.RECORDERS}


@router.post("/tax-losses")
async def record_tax_loss(body: TaxLossIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_tax_loss behind its Confirm card is the same action."""
    from app.aurea_core import tax_india_full

    if user.role not in tax_india_full.RECORDERS:
        raise HTTPException(status_code=403, detail="A capital loss is recorded by an adviser, a paraplanner, operations or the portfolio team.")
    try:
        result = await tax_india_full.record_loss(db, firm, by=user.email, **body.model_dump())
    except tax_india_full.TaxFactError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/grandfather-values")
async def record_grandfather_value(body: GrandfatherIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_grandfather_value behind its Confirm card is the same action."""
    from app.aurea_core import tax_india_full

    if user.role not in tax_india_full.RECORDERS:
        raise HTTPException(status_code=403, detail="A 2018 value is recorded by an adviser, a paraplanner, operations or the portfolio team.")
    try:
        result = await tax_india_full.record_fmv(db, firm, by=user.email, **body.model_dump())
    except tax_india_full.TaxFactError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/kyc")
async def kyc(household_id: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import kyc_india

    return {**await kyc_india.overview(db, firm, household_id=household_id), "can_record": user.role in kyc_india.RECORDERS}


@router.post("/kyc")
async def record_kyc(body: KycIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_kyc behind its Confirm card is the same action."""
    from app.aurea_core import kyc_india

    if user.role not in kyc_india.RECORDERS:
        raise HTTPException(status_code=403, detail="KYC is recorded by an adviser, a paraplanner, operations or compliance.")
    data = body.model_dump(exclude={"note", "beneficial_owners"})
    try:
        result = await kyc_india.record(db, firm, by=user.email, note=body.note, beneficial_owners_text=body.beneficial_owners, **data)
    except kyc_india.KycError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


# ── India row 13: SEBI's family of client, and the family's estate records ─────────────────────────────────────

class FamilyIn(BaseModel):
    person_id: uuid.UUID
    of_person_id: uuid.UUID
    relation: str
    dependent: bool | None = None
    document: str


class NominationIn(BaseModel):
    person_id: uuid.UUID
    asset_kind: str
    label: str
    status: str
    document: str
    nominees: list[dict] | str | None = None
    declaration_on: date | None = None


class WillStatusIn(BaseModel):
    person_id: uuid.UUID
    document: str
    personal_law: str | None = None
    registered: bool | None = None
    registration_ref: str | None = None
    probate: str | None = None
    probate_ref: str | None = None
    executor: str | None = None
    as_of: date | None = None


class HufIn(BaseModel):
    entity_id: uuid.UUID
    karta_name: str
    coparceners: list[dict] | str
    document: str
    karta_person_id: uuid.UUID | None = None
    as_of: date | None = None


class GratuityIn(BaseModel):
    person_id: uuid.UUID
    employer: str
    amount: float
    document: str
    as_of: date | None = None
    payable_on: date | None = None
    years_of_service: float | None = None


def _estate_recorder(user: User) -> None:
    from app.aurea_core import india_estate

    if user.role not in india_estate.RECORDERS:
        raise HTTPException(status_code=403, detail="A family or estate record is made by an adviser, a paraplanner or operations.")


@router.get("/family")
async def sebi_family_overview(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import india_estate, sebi_family

    from app.aurea_core import counsel_review

    return await counsel_review.annotate(db, firm, {**await sebi_family.overview(db, firm), "can_record": user.role in india_estate.RECORDERS})


@router.get("/family/{household_id}")
async def sebi_family_household(household_id: uuid.UUID, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                                db: AsyncSession = Depends(get_db)):
    from app.aurea_core import sebi_family

    from app.aurea_core import counsel_review

    try:
        return await counsel_review.annotate(db, firm, await sebi_family.household_view(db, firm, household_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/family")
async def record_sebi_family(body: FamilyIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_sebi_family behind its Confirm card is the same action."""
    from app.aurea_core import sebi_family

    _estate_recorder(user)
    try:
        result = await sebi_family.record(db, firm, by=user.email, **body.model_dump())
    except sebi_family.FamilyError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/estate")
async def india_estate_overview(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import india_estate

    from app.aurea_core import counsel_review

    return await counsel_review.annotate(db, firm, {**await india_estate.overview(db, firm), "can_record": user.role in india_estate.RECORDERS})


@router.get("/estate/{household_id}")
async def india_estate_household(household_id: uuid.UUID, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                                 db: AsyncSession = Depends(get_db)):
    from app.aurea_core import india_estate

    from app.aurea_core import counsel_review

    try:
        return await counsel_review.annotate(db, firm, await india_estate.household_view(db, firm, household_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


async def _record_estate(db, firm, user, name: str, body: BaseModel):
    from app.aurea_core import india_estate

    _estate_recorder(user)
    try:
        result = await getattr(india_estate, name)(db, firm, by=user.email, **body.model_dump())
    except india_estate.EstateError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/estate/nominations")
async def record_asset_nomination(body: NominationIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_asset_nomination behind its Confirm card is the same action."""
    return await _record_estate(db, firm, user, "record_nomination", body)


@router.post("/estate/will")
async def record_will_status(body: WillStatusIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_will_status behind its Confirm card is the same action."""
    return await _record_estate(db, firm, user, "record_will_status", body)


@router.post("/estate/huf")
async def record_huf(body: HufIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_huf behind its Confirm card is the same action."""
    return await _record_estate(db, firm, user, "record_huf", body)


@router.post("/estate/gratuity")
async def record_gratuity(body: GratuityIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_gratuity behind its Confirm card is the same action."""
    return await _record_estate(db, firm, user, "record_gratuity", body)


# ── India row 14: the governance register, the licence map and counsel's review of each law figure ─────────────

class PolicyIn(BaseModel):
    kind: str
    version: str
    owner: str
    approved_on: date
    document: str
    approved_by: str | None = None
    next_review_on: date | None = None
    note: str | None = None


class CounselIn(BaseModel):
    figure_key: str
    reviewer: str
    reviewed_on: date
    outcome: str
    document: str
    note: str | None = None


@router.get("/governance")
async def governance_view(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The licence map, the policy register and counsel's review of each figure. Read by compliance, a branch leader, operations and an administrator."""
    from app.aurea_core import counsel_review, governance

    if user.role not in governance.READERS:
        raise HTTPException(status_code=403, detail="The governance register is read by compliance, a branch leader, operations and an administrator.")
    result = {"applies": governance.applies(firm), "map": await governance.licence_map(db, firm), "policies": await governance.policies(db, firm),
              "counsel": await counsel_review.overview(db, firm), "can_record": user.role in governance.RECORDERS}
    return await counsel_review.annotate(db, firm, result)


@router.get("/dates")
async def india_dates(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The Indian firm's own dates for the Regulatory Countdown (its households' are on the countdown route)."""
    from app.aurea_core import regulatory_countdown

    return await regulatory_countdown.india_firm(db, firm.id) or {"analysis": None}


@router.post("/governance/policies")
async def record_governance_policy(body: PolicyIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_governance_policy behind its Confirm card is the same action."""
    from app.aurea_core import governance

    try:
        result = await governance.record_policy(db, firm, user.role, by=user.email, **body.model_dump())
    except governance.GovernanceError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/governance/counsel")
async def record_counsel_review(body: CounselIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_counsel_review behind its Confirm card is the same action."""
    from app.aurea_core import counsel_review

    try:
        result = await counsel_review.record(db, firm, user.role, by=user.email, **body.model_dump())
    except counsel_review.CounselError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


# ── India, the L100 items: ticket-size gates (B-290), accredited investors (B-291), fee terms (B-292), the rate card (B-300) ──

class AccreditedIn(BaseModel):
    person_id: uuid.UUID
    document: str
    state: str = "granted"
    certificate_ref: str | None = None
    agency: str | None = None
    valid_from: date | None = None
    valid_to: date | None = None
    criteria: list[str] = []
    reason: str | None = None


class FeeTermIn(BaseModel):
    household_id: uuid.UUID
    kind: str
    document: str
    effective_on: date | None = None
    mode: str | None = None
    advance_months: int | None = None
    assets: float | None = None
    rate: float | None = None
    fee: float | None = None
    reason: str | None = None


class WatchIn(BaseModel):
    figure_key: str
    reason: str
    state: str = "awaiting_budget"


@router.get("/ticket-gates/{household_id}")
async def ticket_gates(household_id: uuid.UUID, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, product_gates

    return await counsel_review.annotate(db, firm, await product_gates.open_to(db, firm, household_id))


@router.get("/accredited")
async def accredited_view(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import accredited, counsel_review

    return await counsel_review.annotate(db, firm, {**await accredited.overview(db, firm), "can_record": user.role in accredited.RECORDERS})


@router.post("/accredited")
async def record_accredited(body: AccreditedIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_accredited_investor behind its Confirm card is the same action."""
    from app.aurea_core import accredited

    try:
        result = await accredited.record(db, firm, user.role, by=user.email, **body.model_dump())
    except accredited.AccreditedError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/fee-terms")
async def fee_terms(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import adviser_fees, counsel_review

    return await counsel_review.annotate(db, firm, {**await adviser_fees.overview(db, firm), "can_record": user.role in adviser_fees.RECORDERS})


@router.post("/fee-terms")
async def record_fee_term(body: FeeTermIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_adviser_fee_term behind its Confirm card is the same action."""
    from app.aurea_core import adviser_fees

    try:
        result = await adviser_fees.record(db, firm, user.role, by=user.email, **body.model_dump())
    except adviser_fees.FeeTermError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/rate-card")
async def rate_card_view(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, governance, rate_card

    if user.role not in governance.READERS:
        raise HTTPException(status_code=403, detail="The rate card is read by compliance, a branch leader, operations and an administrator.")
    return await counsel_review.annotate(db, firm, {**await rate_card.overview(db, firm), "can_record": user.role in counsel_review.RECORDERS})


@router.post("/rate-card/watch")
async def record_figure_watch(body: WatchIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_figure_watch behind its Confirm card is the same action."""
    from app.aurea_core import counsel_review, rate_card

    try:
        await counsel_review.record_watch(db, firm, user.role, by=user.email, **body.model_dump())
    except counsel_review.CounselError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return await rate_card.overview(db, firm)


# ── India: a client's language and WhatsApp (B-301), DigiLocker and eSign (B-302) ──────────────────────────────────
# Reads only: recording is a tool behind a Confirm card (record_client_language, record_whatsapp_template, pull_digilocker, send_for_esign,
# record_digilocker_kyc, record_esigned_agreement) and sending is send_client_message.
@router.get("/channels")
async def channels_view(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import whatsapp

    result = await whatsapp.overview(db, firm)
    if result["applies"]:
        result["deliveries"] = await whatsapp.deliveries(db, firm.id, None, limit=10)
    return result


@router.get("/india-stack")
async def india_stack_view(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import india_stack

    return await india_stack.overview(db, firm)
# ── India, batch A: remittances (B-293), SIP mandates (B-295), the shelf's other classes and pledges (B-296), tax habits (B-299) ──

class LrsIn(BaseModel):
    person_id: uuid.UUID
    document: str
    remitted_on: date | None = None
    amount_usd: float | None = None
    amount_inr: float | None = None
    purpose: str | None = None
    bank: str | None = None
    tcs: float | None = None
    reverses_id: uuid.UUID | None = None
    reason: str | None = None


class MandateIn(BaseModel):
    account_id: uuid.UUID
    reference: str
    document: str
    mandate_type: str | None = None
    per_debit_limit: float | None = None
    starts_on: date | None = None
    expires_on: date | None = None
    last4: str | None = None
    status: str = "active"
    cancel: bool = False
    reason: str | None = None


class SavingsIn(BaseModel):
    household_id: uuid.UUID
    kind: str
    institution: str
    value: float
    value_on: date
    document: str
    person_id: uuid.UUID | None = None
    rate: float | None = None
    maturity_on: date | None = None
    account_label: str | None = None
    details: dict = {}


class PledgeIn(BaseModel):
    account_id: uuid.UUID
    units: float
    document: str
    instrument: str | None = None
    lender: str | None = None
    marked_on: date | None = None
    release_of: uuid.UUID | None = None


class GiftIn(BaseModel):
    giver_id: uuid.UUID
    receiver_id: uuid.UUID
    relationship: str
    gifted_on: date
    value: float
    description: str
    document: str
    consideration: float | None = None
    instrument: str | None = None
    quantity: float | None = None


@router.get("/lrs")
async def lrs_view(household_id: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, lrs

    result = await lrs.household_view(db, firm, household_id) if household_id else await lrs.overview(db, firm)
    return await counsel_review.annotate(db, firm, {**result, "can_record": user.role in lrs.RECORDERS})


@router.post("/lrs")
async def record_lrs(body: LrsIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_lrs_remittance behind its Confirm card is the same action."""
    from app.aurea_core import lrs

    try:
        result = await lrs.record(db, firm, user.role, by=user.email, **body.model_dump())
    except lrs.LrsError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/sip-mandates")
async def sip_mandates_view(household_id: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, sip_mandates

    return await counsel_review.annotate(db, firm, {**await sip_mandates.overview(db, firm, household_id=household_id), "can_record": user.role in sip_mandates.RECORDERS})


@router.post("/sip-mandates")
async def record_sip_mandate(body: MandateIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_sip_mandate behind its Confirm card is the same action."""
    from app.aurea_core import sip_mandates

    try:
        result = await sip_mandates.record(db, firm, user.role, by=user.email, **body.model_dump())
    except sip_mandates.MandateError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/savings")
async def savings_view(household_id: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, india_savings

    result = await india_savings.household_view(db, firm, household_id) if household_id else await india_savings.overview(db, firm)
    return await counsel_review.annotate(db, firm, {**result, "can_record": user.role in india_savings.RECORDERS})


@router.post("/savings")
async def record_savings(body: SavingsIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_savings_holding behind its Confirm card is the same action."""
    from app.aurea_core import india_savings

    try:
        result = await india_savings.record(db, firm, user.role, by=user.email, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/pledges")
async def pledges_view(household_id: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, pledges

    return await counsel_review.annotate(db, firm, {**await pledges.overview(db, firm, household_id=household_id), "can_record": user.role in pledges.RECORDERS})


@router.post("/pledges")
async def record_pledge(body: PledgeIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_pledge behind its Confirm card is the same action."""
    from app.aurea_core import pledges

    try:
        result = await pledges.record(db, firm, user.role, by=user.email, **body.model_dump())
    except pledges.PledgeError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/tax-habits/{household_id}")
async def tax_habits_view(household_id: uuid.UUID, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, tax_habits

    try:
        result = await tax_habits.household_view(db, firm, household_id)
    except tax_habits.HabitError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return await counsel_review.annotate(db, firm, {**result, "can_record": user.role in tax_habits.RECORDERS})


@router.post("/tax-habits/gifts")
async def record_gift(body: GiftIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_tax_gift behind its Confirm card is the same action."""
    from app.aurea_core import tax_habits

    try:
        result = await tax_habits.record_gift(db, firm, user.role, by=user.email, **body.model_dump())
    except tax_habits.HabitError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


# ── India, batch C: a mutual fund order's rail and NAV day (B-294), advice kept apart from distribution (B-297), adviser certification and
# advertisement pre-approval (B-298) ──

class MfOrderIn(BaseModel):
    order_id: uuid.UUID
    document: str
    rail: str | None = None
    rta: str | None = None
    cutoff_rule: str | None = None
    order_on: date | None = None
    order_time: str | None = None
    nav_date_reported: date | None = None
    folio: str | None = None
    funds_realised_on: date | None = None
    amount_inr: float | None = None
    reason: str | None = None
    exit_load_charged: float | None = None


class GroupEntityIn(BaseModel):
    name: str
    document: str
    relationship: str | None = None
    holds_arn: bool | None = None
    arn: str | None = None
    ended: bool = False
    reason: str | None = None


class GroupTrailIn(BaseModel):
    household_id: uuid.UUID
    entity: str
    statement_on: date
    document: str
    amount_inr: float | None = None
    ceased: bool = False
    reason: str | None = None


class SchemeTerIn(BaseModel):
    scheme: str
    plan: str
    ter_pct: float
    as_of: date
    document: str


class CertificationIn(BaseModel):
    user_id: uuid.UUID
    kind: str
    certificate_number: str
    issued_on: date
    expires_on: date
    document: str
    status: str = "valid"


class DistributorNumberIn(BaseModel):
    kind: str
    number: str
    valid_from: date
    valid_to: date
    document: str
    holder: str | None = None
    user_id: uuid.UUID | None = None
    arn: str | None = None
    status: str = "valid"
    status_on: date | None = None


class AdSubmitIn(BaseModel):
    title: str
    text: str
    channel: str
    supersedes_id: uuid.UUID | None = None


class AdDecideIn(BaseModel):
    decision: str
    reason: str
    expires_on: date | None = None
    external_reference: str | None = None


@router.get("/mf-orders")
async def mf_orders_view(household_id: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, mf_orders

    return await counsel_review.annotate(db, firm, {**await mf_orders.overview(db, firm, household_id=household_id), "can_record": user.role in mf_orders.RECORDERS})


@router.post("/mf-orders")
async def record_mf_order(body: MfOrderIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_mf_order behind its Confirm card is the same action."""
    from app.aurea_core import mf_orders

    try:
        result = await mf_orders.record(db, firm, user.role, by=user.email, **body.model_dump())
    except mf_orders.MfOrderError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/separation")
async def separation_view(household_id: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import distribution_separation as ds, governance

    result = await ds.overview(db, firm, household_id=household_id)
    if user.role not in governance.READERS and user.role != UserRole.RESEARCH_CIO:
        result.pop("check", None)     # the flags are compliance's, a branch leader's, operations' and the admin's
    return {**result, "can_record_group": user.role in ds.ENTITY_RECORDERS, "can_record_trail": user.role in ds.TRAIL_RECORDERS, "can_record_ter": user.role in ds.TER_RECORDERS}


@router.post("/group-entities")
async def record_group_entity(body: GroupEntityIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_group_entity behind its Confirm card is the same action."""
    from app.aurea_core import distribution_separation as ds

    try:
        result = await ds.record_entity(db, firm, user.role, by=user.email, **body.model_dump())
    except ds.SeparationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/group-trail")
async def record_group_trail(body: GroupTrailIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_group_trail behind its Confirm card is the same action."""
    from app.aurea_core import distribution_separation as ds

    try:
        result = await ds.record_trail(db, firm, user.role, by=user.email, **body.model_dump())
    except ds.SeparationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/scheme-ter")
async def record_scheme_ter(body: SchemeTerIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_scheme_ter behind its Confirm card is the same action."""
    from app.aurea_core import distribution_separation as ds

    try:
        result = await ds.record_ter(db, firm, user.role, by=user.email, **body.model_dump())
    except ds.SeparationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/certifications")
async def certifications_view(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import adviser_certification as ac

    return {**await ac.overview(db, firm), "can_record": user.role in ac.RECORDERS}


@router.post("/certifications")
async def record_certification(body: CertificationIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_adviser_certification behind its Confirm card is the same action."""
    from app.aurea_core import adviser_certification as ac

    try:
        result = await ac.record(db, firm, user.role, by=user.email, **body.model_dump())
    except ac.CertificationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/distributor-numbers")
async def distributor_numbers_view(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import distributor_numbers as dn

    return {**await dn.overview(db, firm), "can_record": user.role in dn.RECORDERS}


@router.post("/distributor-numbers")
async def record_distributor_number(body: DistributorNumberIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_distributor_number behind its Confirm card is the same action."""
    from app.aurea_core import distributor_numbers as dn

    try:
        result = await dn.record(db, firm, user.role, by=user.email, **body.model_dump())
    except dn.NumberError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/ad-approvals")
async def ad_approvals_view(approval_id: uuid.UUID | None = None, text: str | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                            db: AsyncSession = Depends(get_db)):
    from app.aurea_core import ad_approval

    if approval_id is not None:
        return await ad_approval.verify_citation(db, firm, approval_id, text)
    return {**await ad_approval.overview(db, firm), "can_decide": user.role in ad_approval.DECIDERS, "can_submit": user.role in ad_approval.SUBMITTERS}


@router.post("/ad-approvals")
async def submit_ad(body: AdSubmitIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool submit_ad_copy behind its Confirm card is the same action."""
    from app.aurea_core import ad_approval

    try:
        result = await ad_approval.submit(db, firm, user, **body.model_dump())
    except ad_approval.AdApprovalError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/ad-approvals/{submission_id}/decide")
async def decide_ad(submission_id: uuid.UUID, body: AdDecideIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool decide_ad_copy behind its Confirm card is the same action."""
    from app.aurea_core import ad_approval

    try:
        result = await ad_approval.decide(db, firm, user, submission_id=submission_id, **body.model_dump())
    except ad_approval.AdApprovalError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


# ── India, batch E: the mutual fund cut-off figures (B-330), counsel's family-of-entities determination (B-331), what an agreement carried (B-324) ──

class MfFigureIn(BaseModel):
    figure_key: str
    value: str
    source: str
    as_of: date
    reason: str


class FamilyDeterminationIn(BaseModel):
    entity: str
    determination: str
    counsel_name: str
    determined_on: date
    document: str


class AgreementContentsIn(BaseModel):
    household_id: uuid.UUID
    annexure_a: bool
    mitc: bool
    document: str
    reason: str | None = None


@router.get("/mf-figures")
async def mf_figures_view(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import mf_figures

    return {**await mf_figures.overview(db, firm), "can_record": user.role in mf_figures.RECORDERS}


@router.post("/mf-figures")
async def record_mf_figure(body: MfFigureIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_mf_figure behind its Confirm card is the same action."""
    from app.aurea_core import mf_figures

    try:
        result = await mf_figures.record(db, firm, user.role, by=user.email, actor=user, **body.model_dump())
    except mf_figures.FigureError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/family-determinations")
async def record_family_determination(body: FamilyDeterminationIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_family_determination behind its Confirm card is the same action."""
    from app.aurea_core import distribution_separation as ds

    try:
        result = await ds.record_determination(db, firm, user.role, by=user.email, **body.model_dump())
    except ds.SeparationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/agreement-contents/{household_id}")
async def agreement_contents_view(household_id: uuid.UUID, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import agreement_contents

    hh = await db.get(Household, household_id)
    if hh is None or hh.firm_id != firm.id:
        raise HTTPException(status_code=404, detail="Household not found")
    return {**await agreement_contents.view(db, firm, household_id), "can_record": user.role in agreement_contents.RECORDERS}


@router.post("/agreement-contents")
async def record_agreement_contents(body: AgreementContentsIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_agreement_contents behind its Confirm card is the same action."""
    from app.aurea_core import agreement_contents

    try:
        result = await agreement_contents.record(db, firm, user.role, by=user.email, **body.model_dump())
    except agreement_contents.AgreementContentError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


# ── The remainders (B-303, B-283): a manager's staff, the PMS unit ledger, a verifier's letter, a fee-line debit, a minor's papers ──

class AffiliationIn(BaseModel):
    person_id: uuid.UUID
    manager: str
    document: str
    affiliation: str = "employee"
    state: str = "in_force"
    effective_on: str | None = None


class UnitValueIn(BaseModel):
    mandate_id: uuid.UUID
    as_of: str
    nav_per_unit: float
    document: str
    units: float | None = None


class VerificationIn(BaseModel):
    strategy: str
    verifier: str
    period_start: str
    period_end: str
    letter_date: str
    scope: str
    document: str
    state: str = "verified"
    reason: str | None = None


class FeeDebitIn(BaseModel):
    fee_line_id: uuid.UUID


@router.get("/manager-staff")
async def manager_staff_view(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, manager_staff

    return await counsel_review.annotate(db, firm, {**await manager_staff.overview(db, firm), "can_record": user.role in manager_staff.RECORDERS})


@router.post("/manager-staff")
async def record_manager_staff(body: AffiliationIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_manager_affiliation behind its Confirm card is the same action."""
    from app.aurea_core import manager_staff

    try:
        result = await manager_staff.record(db, firm, user.role, by=user.email, **body.model_dump())
    except manager_staff.StaffError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/pms-ledger")
async def pms_ledger_view(mandate_id: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, pms_ledger

    view = await pms_ledger.ledger_view(db, firm, mandate_id=mandate_id)
    if view["applies"]:
        view["lines"] = await pms_ledger.open_lines(db, firm)
        view["can_record"] = user.role in pms_ledger.RECORDERS
        view["can_debit"] = user.role in pms_ledger.DEBITORS
    return await counsel_review.annotate(db, firm, view)


@router.post("/pms-ledger/values")
async def record_pms_value(body: UnitValueIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_pms_unit_value behind its Confirm card is the same action."""
    from app.aurea_core import pms_ledger

    try:
        result = await pms_ledger.record_unit_value(db, firm, user.role, by=user.email, **body.model_dump())
    except pms_ledger.LedgerError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/pms-ledger/verifications")
async def record_pms_letter(body: VerificationIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool record_pms_verification behind its Confirm card is the same action."""
    from app.aurea_core import pms_ledger

    try:
        result = await pms_ledger.record_verification(db, firm, user.role, by=user.email, **body.model_dump())
    except pms_ledger.LedgerError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/pms-ledger/debit")
async def debit_pms_line(body: FeeDebitIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """The tool debit_pms_fee_line behind its Confirm card is the same action; the page's button is the same Confirm."""
    from app.aurea_core import pms_ledger

    try:
        result = await pms_ledger.debit_fee_line(db, firm, user.role, by=user.email, fee_line_id=body.fee_line_id)
    except pms_ledger.LedgerError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.get("/guardian-papers")
async def guardian_papers(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import counsel_review, guardianship

    return await counsel_review.annotate(db, firm, await guardianship.papers(db, firm))


# ── A loan against securities (B-547). The tools record_securities_loan and close_securities_loan behind their Confirm cards are the same actions. ──

class SecuritiesLoanIn(BaseModel):
    household_id: uuid.UUID
    lender: str
    sanctioned_amount: float
    advance_rate: float
    interest_rate: float
    sanctioned_on: date
    document: str
    drawn_amount: float | None = None
    drawn_on: date | None = None
    margin_call_ltv: float | None = None
    rate_type: str | None = None
    person_id: uuid.UUID | None = None
    platform_earns: str | None = None
    earning_note: str | None = None
    earning_document: str | None = None
    replaces_id: uuid.UUID | None = None


class SecuritiesLoanCloseIn(BaseModel):
    loan_id: uuid.UUID
    reason: str
    document: str


@router.get("/securities-loans")
async def securities_loans_view(household_id: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import securities_loans

    return {**await securities_loans.overview(db, firm, household_id=household_id), "can_record": user.role in securities_loans.RECORDERS}


@router.post("/securities-loans")
async def record_securities_loan(body: SecuritiesLoanIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import securities_loans

    try:
        result = await securities_loans.record_loan(db, firm, user.role, by=user.email, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/securities-loans/close")
async def close_securities_loan(body: SecuritiesLoanCloseIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import securities_loans

    try:
        result = await securities_loans.close_loan(db, firm, user.role, by=user.email, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


# ── A PMS manager's tax drag (B-546). The tools read_pms_tax_drag and record_pms_realised behind its Confirm card are the same actions. ──

class PmsRealisedIn(BaseModel):
    mandate_id: uuid.UUID
    tax_year: str
    document: str
    source: str | None = None
    st_equity: float | None = None
    lt_equity: float | None = None
    st_slab: float | None = None
    lt_other: float | None = None
    turnover_ratio: float | None = None
    reported_return_pct: float | None = None
    opening_value: float | None = None


@router.get("/pms-tax-drag")
async def pms_tax_drag_view(mandate_id: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import pms_tax_drag

    try:
        view = await pms_tax_drag.overview(db, firm, mandate_id=mandate_id)
    except pms_tax_drag.DragError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {**view, "can_record": user.role in pms_tax_drag.RECORDERS}


@router.post("/pms-tax-drag")
async def record_pms_realised(body: PmsRealisedIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import pms_tax_drag

    try:
        result = await pms_tax_drag.record_realised_year(db, firm, user.role, by=user.email, **body.model_dump())
    except (pms_tax_drag.DragError, pms_tax_drag.pms_ledger.LedgerError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


# ── International routes (B-548). The tools record_overseas_fund_headroom, record_gift_city_fund and record_foreign_holding behind their Confirm cards are the same actions. ──

class OverseasHeadroomIn(BaseModel):
    symbol: str
    limit_kind: str
    headroom_usd: float
    notice_on: date
    document: str
    subscriptions: str | None = None


class GiftCityFundIn(BaseModel):
    symbol: str
    structure: str
    fund_house: str
    notice_on: date
    document: str
    fund_currency: str | None = None
    minimum_usd: float | None = None
    expense_ratio_pct: float | None = None
    redemption_terms: str | None = None
    lock_in_months: int | None = None
    lrs_applies: str | None = None
    tax_note: str | None = None


class ForeignHoldingIn(BaseModel):
    person_id: uuid.UUID
    symbol: str
    broker: str
    country: str
    statement_on: date
    document: str
    first_acquired_on: date | None = None


@router.get("/international-routes")
async def international_routes_view(user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import international_routes as ir

    try:
        return {**await ir.overview(db, firm, user.role), "can_record_funds": user.role in ir.FUND_RECORDERS, "can_record_holdings": user.role in ir.HOLDING_RECORDERS}
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc))


@router.get("/international-routes/foreign-assets")
async def foreign_asset_items(person_id: uuid.UUID, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import international_routes as ir

    try:
        return await ir.disclosure_checklist(db, firm, user.role, person_id=person_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/international-routes/headroom")
async def record_overseas_headroom(body: OverseasHeadroomIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import international_routes as ir

    try:
        result = await ir.record_headroom(db, firm, user.role, by=user.email, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/international-routes/gift-city-fund")
async def record_gift_city_fund(body: GiftCityFundIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import international_routes as ir

    try:
        result = await ir.record_gift_fund(db, firm, user.role, by=user.email, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result


@router.post("/international-routes/foreign-holding")
async def record_foreign_holding(body: ForeignHoldingIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    from app.aurea_core import international_routes as ir

    try:
        result = await ir.record_foreign_holding(db, firm, user.role, by=user.email, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await db.commit()
    return result
