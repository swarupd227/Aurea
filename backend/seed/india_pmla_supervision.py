"""Demonstration AML supervision records on the demonstration firm (B-573). Every record is INVENTED and says so.

  the FIU-IND registration reference, only where none is recorded
  training for part of the staff, so the register also shows who has none on file
  an independent AML test with one open finding, on the audit register, and the day the next is planned
  one escalation rehearsal with a gap
  a facts chronology on the seeded open investigation, only while nobody but the seed has touched it

Each part is written only where nothing of its kind is on file, so nothing a person recorded is added to or changed. No holding,
cash or lot is written. Safe to run twice.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.aurea_core import audit_findings, firm_time, pmla_supervision, tasks, txn_monitoring
from app.models.aml_monitoring import AmlInvestigation
from app.models.audit_findings import AuditEngagement
from app.models.graph import Household
from app.models.pmla_supervision import AmlTestPlan, ComplianceTraining, EscalationRehearsal
from seed import india_pmla

FILED = "Invented demonstration record: no such document exists"
REFERENCE = "DEMO-FIU-REG-0001 (invented)"


async def _none(s, firm, model, *where) -> bool:
    return not (await s.execute(select(model.id).where(model.firm_id == firm.id, *where).limit(1))).first()


async def add(s, firm) -> int:
    """How many records were written."""
    if firm.slug != "india-demo" or (firm.settings or {}).get("demonstration") is not True:
        return 0
    written = 0
    registration = dict((firm.settings or {}).get("sebi_registration") or {})
    if not registration.get("fiu_ind_registration") and not registration.get("fiu_ind_registration_document"):
        registration.update(fiu_ind_registration=REFERENCE, fiu_ind_registration_document=FILED)
        firm.settings = {**(firm.settings or {}), "sebi_registration": registration}
        await s.flush()
        written += 1
    staff = await tasks.staff(s, firm.id)
    actor = next((u for u in staff if str(u.role) == "compliance"), None)
    if actor is None:
        return written
    today = firm_time.today(firm)

    def ago(days: int):
        return today - timedelta(days=days)

    if await _none(s, firm, ComplianceTraining):
        trained = [u.full_name for u in staff if str(u.role) in ("compliance", "operations")]
        rows = await pmla_supervision.record_training(
            s, firm, actor, people=trained, subject="aml", covered="Demonstration: structuring under the cash line, pass-through "
            "movements and third-party funding", held_on=ago(120), delivered_by="Demonstration trainer (invented)",
            next_due_on=today + timedelta(days=245), document=FILED)
        written += len(rows)
    if await _none(s, firm, AuditEngagement, AuditEngagement.kind == "aml_test"):
        test = await audit_findings.open_engagement(
            s, firm, actor, kind="aml_test", by_whom="Demonstration reviewer (invented), outside the firm",
            period_from=ago(455), period_to=ago(91), opened_on=ago(60), sample_frame=["aml"], document=FILED)
        await audit_findings.add_finding(
            s, firm, actor, source_kind="aml_test", audit=test.reference, source_ref="demo-aml-test-1", owner=actor.full_name,
            found_on=ago(40), due_on=today + timedelta(days=20), title="Demonstration (invented): training not on file for advisers",
            words="Demonstration: the reviewer found no AML training record for client-facing staff.", document=FILED)
        written += 2
    if await _none(s, firm, AmlTestPlan):
        await pmla_supervision.record_test_plan(s, firm, actor, planned_on=today + timedelta(days=280), document=FILED)
        written += 1
    if await _none(s, firm, EscalationRehearsal) and pmla_supervision.registration(firm)["principal_officer"]:
        await pmla_supervision.record_rehearsal(
            s, firm, actor, held_on=ago(45), scenario="Demonstration: an adviser raises a doubtful deposit to the Principal Officer",
            result="gaps", findings="Demonstration: no deputy was named for a day the Principal Officer is away.",
            participants=[u.full_name for u in staff if str(u.role) in ("compliance", "operations")],
            officer_took_part="yes", clock_rehearsed="yes", document=FILED)
        written += 1
    return written + await _chronology(s, firm)


async def _chronology(s, firm) -> int:
    home = (await s.execute(select(Household).where(Household.firm_id == firm.id,
                                                    Household.name == india_pmla.OPEN))).scalar_one_or_none()
    if home is None:
        return 0
    inv = (await s.execute(select(AmlInvestigation).where(
        AmlInvestigation.firm_id == firm.id, AmlInvestigation.household_id == home.id,
        AmlInvestigation.status == "open"))).scalars().first()
    steps = (inv.steps or []) if inv else []
    if inv is None or inv.suspicion_on is None or inv.opened_by != india_pmla.COMPLIANCE \
            or any(x.get("by") != india_pmla.COMPLIANCE or x.get("chronology") for x in steps):
        return 0
    moves = india_pmla.MONEY[india_pmla.OPEN]
    today = firm_time.today(firm)
    facts = [{"on": (today - timedelta(days=days)).isoformat(),
              "fact": f"{'Deposit' if kind == 'deposit' else 'Withdrawal'} of Rs {amount:,} on the household's account",
              "source": "Demonstration transaction record (invented)"} for kind, amount, days in moves]
    await txn_monitoring.record_step(s, firm.id, by=india_pmla.COMPLIANCE, investigation_id=inv.id, step="facts", chronology=facts, on=None,
                                     note=f"Facts set out for the determination ({india_pmla.SOURCE})")
    return 1
