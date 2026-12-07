"""Where each obligation's evidence is read from (B-559).

A grid row that a module evidences names the module and shows the module's latest record: a date and what it is. Whether a
row's evidence is "read from a module" is this table and nothing a person declares. A row with no reader is evidenced by a
person, with the document. A reader reads and writes nothing, and an empty module reads "nothing on file", never a pass.

Transaction monitoring is told to compliance alone (txn_monitoring), so its row shows nothing to any other role.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.core.security import UserRole
from app.models.tenant import Firm


@dataclass(frozen=True)
class Reader:
    module: str
    read: Callable[[AsyncSession, Firm], Awaitable[tuple[date, str] | None]]
    filing: str | None = None                 # a compliance-calendar obligation: its own due days say what is overdue
    roles: frozenset | None = None            # only these roles are told anything about it


def _on(firm: Firm, value) -> date:
    return firm_time.today(firm, value) if isinstance(value, datetime) else value


async def _latest(session: AsyncSession, firm: Firm, model, column, said: str, *where) -> tuple[date, str] | None:
    value = (await session.execute(select(column).where(model.firm_id == firm.id, column.is_not(None), *where)
                                   .order_by(column.desc()).limit(1))).scalar_one_or_none()
    return None if value is None else (_on(firm, value), said)


def _newest(*found):
    return max((f for f in found if f), key=lambda f: f[0], default=None)


async def _agreement(s, firm):
    from app.models.consent_registry import ConsentRecord
    from app.models.onboarding import OnboardingCase

    return _newest(
        await _latest(s, firm, ConsentRecord, ConsentRecord.given_on, "Agreement in the consent registry",
                      ConsentRecord.kind == "advisory_agreement", ConsentRecord.status == "granted"),
        await _latest(s, firm, OnboardingCase, OnboardingCase.agreement_signed_at, "Agreement signed at onboarding"))


async def _risk(s, firm):
    from app.models.risk_assessment import RiskAssessment

    return await _latest(s, firm, RiskAssessment, RiskAssessment.completed_at, "Questionnaire completed")


async def _advice(s, firm):
    from app.models.advice_file import AdviceRecommendation as A

    return await _latest(s, firm, A, A.recommended_on, "Advice on file")


async def _advice_audit(s, firm):
    from app.models.advice_audit import AdviceAuditResult as R

    return await _latest(s, firm, R, R.reviewed_on, "Sampled file reviewed")


async def _invoice(s, firm):
    from app.models.billing import Invoice

    return await _latest(s, firm, Invoice, Invoice.issued_at, "Invoice issued", Invoice.kind == "invoice")


async def _certificate(s, firm):
    from app.models.india_batch_c import AdviserCertification as C

    return await _latest(s, firm, C, C.issued_on, "Certificate recorded, latest issue")


def _filing(key: str) -> Reader:
    async def read(s, firm):
        from app.models.compliance_calendar import ComplianceFiling as F

        row = (await s.execute(select(F).where(F.firm_id == firm.id, F.obligation == key)
                               .order_by(F.filed_on.desc()).limit(1))).scalar_one_or_none()
        return None if row is None else (row.filed_on, f"Filed for {row.period}: {row.reference}")

    return Reader("Filing calendar", read, filing=key)


async def _complaint(s, firm):
    from app.models.complaints import Complaint, ComplaintEvent

    return _newest(await _latest(s, firm, Complaint, Complaint.received_on, "Complaint received"),
                   await _latest(s, firm, ComplaintEvent, ComplaintEvent.happened_on, "Complaint step recorded"))


async def _advertisement(s, firm):
    from app.models.india_batch_c import AdDecision

    return await _latest(s, firm, AdDecision, AdDecision.created_at, "Advertisement decided")


async def _separation(s, firm):
    from app.models.india_batch_c import GroupEntity, GroupTrail
    from app.models.segregation_control import SegregationRun

    return _newest(await _latest(s, firm, SegregationRun, SegregationRun.run_on, "Segregation control run"),
                   await _latest(s, firm, GroupEntity, GroupEntity.created_at, "Group entity recorded"),
                   await _latest(s, firm, GroupTrail, GroupTrail.statement_on, "Trail statement recorded"))


async def _screening(s, firm):
    from app.models.aml_review import ScreeningDecision as D

    return await _latest(s, firm, D, D.created_at, "Screening hit decided")


async def _monitoring(s, firm):
    from app.models.aml_monitoring import AlertDecision, AmlInvestigation

    return _newest(await _latest(s, firm, AlertDecision, AlertDecision.created_at, "Alert decided"),
                   await _latest(s, firm, AmlInvestigation, AmlInvestigation.reported_on, "Report recorded"))


async def _check(s, firm):
    from app.models.compliance import ComplianceCheck as C

    return await _latest(s, firm, C, C.created_at, "Recommendation checked")


async def _decision(s, firm):
    from app.models.governance import LedgerEntry as L

    return await _latest(s, firm, L, L.created_at, "Decision on the ledger", L.recommendation_id.is_not(None))


async def _churning(s, firm):
    from app.models.governance import AgentRun

    return await _latest(s, firm, AgentRun, AgentRun.created_at, "Reverse-churning run", AgentRun.agent_key == "reverse_churning")


async def _regulatory_change(s, firm):
    from app.models.regulatory_changes import RegulatoryChangeStep as R

    return await _latest(s, firm, R, R.happened_on, "Change read, assessed or acted on", R.kind.in_(("read", "impact", "procedure")))


async def _association(s, firm):
    from app.models.associations import Association, AssociationStep

    return _newest(await _latest(s, firm, Association, Association.created_at, "Arrangement recorded"),
                   await _latest(s, firm, AssociationStep, AssociationStep.happened_on, "Arrangement reviewed, changed or ended",
                                 AssociationStep.kind.in_(("review", "change", "end"))))


async def _aml_training(s, firm):
    from app.models.pmla_supervision import ComplianceTraining as T

    return await _latest(s, firm, T, T.held_on, "AML training recorded", T.subject == "aml")


async def _aml_test(s, firm):
    from app.models.audit_findings import AuditEngagement as A

    return await _latest(s, firm, A, A.opened_on, "Independent AML test opened", A.kind == "aml_test")


async def _rehearsal(s, firm):
    from app.models.pmla_supervision import EscalationRehearsal as R

    return await _latest(s, firm, R, R.held_on, "Escalation rehearsed")


async def _off_channel(s, firm):
    from app.models.communications import CommsAttestation as A, CommsRecord as C

    return _newest(await _latest(s, firm, C, C.recorded_on, "Advice outside Astra recorded"),
                   await _latest(s, firm, A, A.attested_on, "Period attested"))


SCREENING = Reader("Screening", _screening)
LEDGER = Reader("Audit ledger", _decision)

READERS: dict[str, Reader] = {
    "in.ia.agreement_mitc": Reader("Agreements and consents", _agreement),
    "in.ia.risk_profile": Reader("Risk profile", _risk),
    "in.ia.advice_record": Reader("Advice file", _advice),
    "in.ia.advice_sample_audit": Reader("Advice sample audit", _advice_audit),
    "in.ia.fee_invoice": Reader("Billing", _invoice),
    "in.ia.certificates": Reader("Adviser certificates", _certificate),
    "in.ia.annual_audit": _filing("compliance_audit"),
    "in.ia.half_yearly_report": _filing("iaasb_half_yearly"),
    "in.ia.segregation_certificate": _filing("segregation_certificate"),
    "in.ia.complaint_data": _filing("complaints_monthly"),
    "in.pms.monthly_report": _filing("pms_monthly_report"),
    "in.complaints.register": Reader("Complaints register", _complaint),
    "in.ads.preapproval": Reader("Advertisement approvals", _advertisement),
    "in.separation.group_trail": Reader("Advice and distribution", _separation),
    "in.pmla.training": Reader("Training register", _aml_training),
    "in.pmla.independent_test": Reader("Audits and findings", _aml_test),
    "in.pmla.escalation": Reader("AML supervision", _rehearsal),
    "in.pmla.screening": SCREENING,
    "in.pmla.monitoring": Reader("Transaction monitoring", _monitoring, roles=frozenset({UserRole.COMPLIANCE})),
    "in.records.decision_ledger": LEDGER,
    "in.change.register": Reader("Regulatory change register", _regulatory_change),
    "in.associations.register": Reader("Association register", _association),
    "in.channel.off_channel": Reader("Communications record", _off_channel),
    # The rows seeded for other markets that a module does evidence.
    "suitability.recommendation_review": Reader("Compliance checks", _check),
    "wash_sale.loss_harvest": Reader("Compliance checks", _check),
    "conduct.churning_turnover": Reader("Surveillance", _churning),
    "aml.screening_disposition": SCREENING,
    "records.decision_recorded": LEDGER,
}


async def conflict_facts(session: AsyncSession, firm: Firm) -> dict[str, str]:
    """What the modules hold about an Indian conflict, as a short figure. A conflict with no register here says so."""
    from app.aurea_core import associations, distribution_separation
    from app.models.india_gates import AdviserFeeRecord
    from app.models.product_distribution import ProductTargetMarket

    if not distribution_separation.applies(firm):
        return {}
    sep = await distribution_separation.check(session, firm)
    fees = (await session.execute(select(AdviserFeeRecord.id).where(
        AdviserFeeRecord.firm_id == firm.id, AdviserFeeRecord.kind == "second_opinion"))).all()
    markets_ = (await session.execute(select(ProductTargetMarket).where(ProductTargetMarket.firm_id == firm.id)
                                      .order_by(ProductTargetMarket.as_of, ProductTargetMarket.created_at))).scalars().all()
    latest = {m.instrument_id: m for m in markets_}
    conflicted = sum(1 for m in latest.values() if m.conflict != "none")
    return {
        "in.advice_vs_distribution": ("Not assessed: no group entity on file" if sep["state"] == "not_assessed" else
                                      f"Group entities on file: {sep['group_entities']}. Trail flags: {len(sep['flags'])}"),
        "in.second_opinion_fee": f"Second-opinion fees on file: {len(fees)}",
        "in.group_products": (f"Products with a target market: {len(latest)}. With a conflict: {conflicted}" if latest
                              else "Not assessed: no target market on file"),
        **await associations.conflict_facts(session, firm),   # B-566: referral arrangements and platform revenue share
    }
