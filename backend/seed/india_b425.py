"""B-425 and B-459: the gain budget the old onboarding default invented, on the Indian demonstration firm.

Onboarding used to write a gain budget of 10,000 on a mandate whose intake gave none, and since B-433 that figure refuses
direct orders. A person may also have given 10,000, and the mandate does not say which, so one is cleared only where what
is on file proves it was invented:

  * the mandate's budget is exactly 10,000;
  * one onboarding case created the mandate, and its intake records no budget;
  * that case's approval wrote the figure, and was not approved as modified;
  * no person has set it since. No tool or route changes a mandate's budget after it is created, so what is read is a
    source that keeps the mandate in step, and any entry of the audit log or the ledger that names its budget.

Anything else is left as it is and named, with the reason. Only the demonstration firm in India is read: a second run
clears nothing more. Called from `seed.india_demo_backfill`.
"""
from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import markets
from app.models.enums import AgentKey
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Mandate
from app.models.identity import AuditEvent
from app.models.onboarding import OnboardingCase
from app.models.tenant import Firm
from app.provenance import ledger

OLD_ONBOARDING_BUDGET = 10_000
ACTOR = "seed:india_b425"
EVENT = "gain_budget_default_cleared"


def _is_old_default(value) -> bool:
    try:
        return not isinstance(value, bool) and float(value) == OLD_ONBOARDING_BUDGET
    except (TypeError, ValueError):
        return False


async def _proof(session: AsyncSession, firm: Firm, mandate: Mandate, cases: list[OnboardingCase]) -> tuple[str | None, dict]:
    """(why the figure is left, {}) or (None, what proves it was invented)."""
    if mandate.source_system:
        return f"it is kept in step with {mandate.source_system}, which may state the figure", {}
    mine = [c for c in cases if str((c.materialized or {}).get("mandate_id")) == str(mandate.id)]
    if len(mine) != 1:
        return ("no onboarding case on file created it" if not mine else "more than one onboarding case names it"), {}
    case = mine[0]
    if (case.intake or {}).get("cgt_budget") not in (None, ""):
        return "its onboarding intake records a budget", {}
    approvals = [r for r in (await session.execute(select(Recommendation).where(
        Recommendation.firm_id == firm.id, Recommendation.agent_key == AgentKey.ONBOARDING_KYC_AML,
        Recommendation.subject_id == case.id))).scalars().all()
        if str(((r.payload or {}).get("execution_result") or {}).get("mandate_id")) == str(mandate.id)]
    if len(approvals) != 1:
        return "no onboarding approval on file shows what was written when it was created", {}
    approval = approvals[0]
    if approval.modified_payload is not None:
        return "its onboarding was approved as modified, so a person may have set the figure", {}
    wrote = ((((approval.payload or {}).get("proposal") or {}).get("mandate") or {}).get("constraints") or {}).get("cgt_budget")
    if not _is_old_default(wrote):
        return "the approved onboarding proposal did not write this figure", {}
    audited = (await session.execute(select(AuditEvent).where(
        AuditEvent.firm_id == firm.id, AuditEvent.event_type.like("mandate.%"), AuditEvent.subject == mandate.name))).scalars().all()
    entries = (await session.execute(select(LedgerEntry).where(LedgerEntry.firm_id == firm.id))).scalars().all()
    named = [e.detail for e in audited] + [e.content for e in entries
                                          if str((e.content or {}).get("mandate_id")) == str(mandate.id)]
    if any("cgt_budget" in json.dumps(n, default=str) for n in named if n):
        return "the record shows its budget being changed since", {}
    return None, {"case_id": str(case.id), "recommendation_id": str(approval.id)}


async def clear(session: AsyncSession, firm: Firm) -> list[str]:
    """Removes each invented budget that is proven so, and returns one line for every mandate carrying the old figure:
    cleared, or left with why."""
    if markets.code(firm.jurisdiction) != "IN" or not (firm.settings or {}).get("demonstration"):
        return []
    rows = [m for m in (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id)
                                              .order_by(Mandate.name, Mandate.id))).scalars().all()
            if _is_old_default((m.constraints or {}).get("cgt_budget"))]
    if not rows:
        return []
    cases = list((await session.execute(select(OnboardingCase).where(OnboardingCase.firm_id == firm.id))).scalars().all())
    say = markets.money_for(firm)
    figure = say(OLD_ONBOARDING_BUDGET)
    out = []
    for mandate in rows:
        why, proof = await _proof(session, firm, mandate, cases)
        if why:
            out.append(f"Left. {mandate.name} carries a gain budget of {figure}, the figure onboarding used to write when the "
                       f"intake gave none: {why}. Check it against the intake.")
            continue
        mandate.constraints = {k: v for k, v in (mandate.constraints or {}).items() if k != "cgt_budget"}
        await session.flush()
        await ledger.append_entry(session, firm_id=firm.id, event_type=EVENT, actor=ACTOR, content={
            "mandate_id": str(mandate.id), "mandate": mandate.name, "cgt_budget_removed": OLD_ONBOARDING_BUDGET, **proof,
            "reason": "Onboarding wrote it: the intake records no budget, the approval was not modified, and nothing on record "
                      "changes it since."})
        out.append(f"Cleared. {mandate.name}: the gain budget of {figure} is removed. Onboarding wrote it, its intake records "
                   "none, and nothing on record shows a person setting it.")
    return out
