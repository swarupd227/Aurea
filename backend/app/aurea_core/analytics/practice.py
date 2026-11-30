"""Layer 2.4 — Practice & business analytics (Analytics Companion §2.4).

The board-level view: capacity, fees billed, net new money, the pipeline and book integration. Every money figure is
read from what is on file over a stated period (B-504): fees from invoices (`billed`), new money from recorded
movements (`new_money`). The firm records no cost of serving a client, so cost, profit, margin, revenue yield and
lifetime value are not assessed and nothing stands in for them."""
from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.aurea_core.analytics import billed, new_money
from app.atlas.history import MINUTES_PER_ITEM, hours_reclaimed
from app.aurea_core.analytics._common import gather_brains, trailing_year
from app.models.enums import OnboardingStatus, RecommendationStatus
from app.models.governance import AgentRun, Recommendation
from app.models.onboarding import BookIntegrationBatch, OnboardingCase
from app.models.tenant import Firm

# What nothing on file can be worked into. Each is shown as not assessed.
NOT_ASSESSED = ("cost_to_serve", "profit", "margin", "revenue_yield", "lifetime_value")


async def compute(session: AsyncSession, firm_id: uuid.UUID, brains: list[dict] | None = None) -> dict:
    brains = brains if brains is not None else await gather_brains(session, firm_id)
    firm = await session.get(Firm, firm_id)
    frm, to = trailing_year(firm_time.today(firm))

    # ── Capacity & productivity ──
    total_runs = (await session.execute(select(func.count(AgentRun.id)).where(AgentRun.firm_id == firm_id))).scalar_one()
    decided = (
        await session.execute(
            select(func.count(Recommendation.id)).where(
                Recommendation.firm_id == firm_id,
                Recommendation.status.in_([RecommendationStatus.APPROVED, RecommendationStatus.MODIFIED,
                                           RecommendationStatus.DISMISSED, RecommendationStatus.EXECUTED]))
        )
    ).scalar_one()
    firm_aum = sum(b["totals"]["total_value"] for b in brains)

    # ── Fees billed, from invoices ──
    fees = await billed.compute(session, firm, frm, to)
    by_household = fees.pop("by_household")
    segment_of = {b["household"]["id"]: b["household"]["segment"] for b in brains}
    by_segment: dict[str, float] = {}
    unattributed = fees.pop("unattributed")
    for household, amount in by_household.items():
        if household in segment_of:
            by_segment[segment_of[household]] = by_segment.get(segment_of[household], 0.0) + amount
        else:
            unattributed += amount
    fees["by_segment"] = {s: round(v, 2) for s, v in sorted(by_segment.items(), key=lambda kv: -kv[1])}
    fees["unattributed"] = round(unattributed, 2)

    # ── Growth ──
    pipeline = (
        await session.execute(
            select(func.count(OnboardingCase.id)).where(
                OnboardingCase.firm_id == firm_id,
                OnboardingCase.status.notin_([OnboardingStatus.APPROVED, OnboardingStatus.REJECTED]))
        )
    ).scalar_one()
    held = [b["totals"].get("held_away") or 0 for b in brains]
    held = [v for v in held if v > 0]

    # ── NIGO rate ──
    total_cases = (
        await session.execute(select(func.count(OnboardingCase.id)).where(OnboardingCase.firm_id == firm_id))
    ).scalar_one()
    nigo_cases = (
        await session.execute(
            select(func.count(OnboardingCase.id)).where(OnboardingCase.firm_id == firm_id, OnboardingCase.nigo_flag.is_(True)))
    ).scalar_one()

    # ── M&A / book-integration ──
    batches = (await session.execute(select(BookIntegrationBatch).where(BookIntegrationBatch.firm_id == firm_id))).scalars().all()
    committed = sum(1 for x in batches if x.status == "committed")
    total_conflicts = sum((x.stats or {}).get("conflicts", 0) for x in batches)

    return {
        "period": {"from": frm.isoformat(), "to": to.isoformat()},
        "capacity": {"agent_runs": total_runs, "decisions": decided, "hours_reclaimed": hours_reclaimed(decided),
                     "minutes_per_decision": MINUTES_PER_ITEM, "clients": len(brains), "firm_aum": round(firm_aum, 2)},
        "fees": fees,
        "profitability": {k: None for k in NOT_ASSESSED},
        "growth": {"pipeline_cases": pipeline,
                   "net_new_money": await new_money.compute(session, firm, frm, to),
                   "held_away_on_file": round(sum(held), 2) if held else None, "households_held_away": len(held),
                   "nigo_cases": nigo_cases, "nigo_rate": round(nigo_cases / total_cases, 3) if total_cases else None},
        "book_integration": {"acquisitions": len(batches), "committed": committed,
                             "open_conflicts": total_conflicts,
                             "reconciliation_progress": round(committed / len(batches), 2) if batches else None},
    }
