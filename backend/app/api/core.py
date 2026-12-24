"""Aurea Core API — the unified client brain, planning & risk."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import behavioural, firm_time, goal_tradeoff, planning, regulatory_countdown, retirement, tax_intelligence
from app.aurea_core.graph import household_brain, list_households
from app.core.db import get_db
from app.core.security import get_current_user, staff_user
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/core", tags=["core"], dependencies=[Depends(staff_user)])


@router.get("/households")
async def households(firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    return await list_households(db, firm.id)


@router.get("/households/{household_id}")
async def household_detail(
    household_id: uuid.UUID, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Scoped to the caller's firm. The check that used to sit here compared the household's
    # id with the id that fetched it, so it could never fail; another firm's household
    # came back in full.
    brain = await household_brain(db, household_id, firm_id=firm.id)
    if not brain:
        raise HTTPException(status_code=404, detail="Household not found")
    # The investor class a member is certified as, from the document on file, never from AUM (B-125).
    from app.aurea_core import firm_time, shelf

    classes = await shelf.household_classes(db, firm.id, today=firm_time.today(firm))
    from app.aurea_core import client_basis

    await client_basis.record(db, firm.id, household_id, role=user.role, user_id=user.id, surface="page")   # B-591
    return {**brain, "investor_class": classes.get(household_id)}


@router.get("/households/{household_id}/planning")
async def household_planning(
    household_id: uuid.UUID, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)
):
    """Goals-based projections, whole-portfolio risk and stress testing for a household."""
    brain = await household_brain(db, household_id, firm_id=firm.id)
    if not brain:
        raise HTTPException(status_code=404, detail="Household not found")
    total = brain["totals"]["total_value"]
    by_class = brain["totals"]["by_asset_class"]
    allocation = {k: v for k, v in by_class.items()}

    # On the firm's capital market assumptions when it has set them (B-167), as every projection is.
    risk = planning.portfolio_risk(allocation, total, cma=planning.cma_of(brain))
    stress = planning.stress_test(allocation)

    # The goals as every other screen sees them (goal_tradeoff.likelihoods), not a copy of the engine.
    planned = goal_tradeoff.likelihoods(brain, firm_time.today(firm))
    goal_projections = [
        {"goal": g["name"], "kind": g["kind"], "on_track": g["on_track"], "probability_of_success": g["success_probability"],
         "projected_median": g["projected_median"], "projected_p10": g["projected_p10"], "projected_p90": g["projected_p90"],
         "target_amount": g["target_amount"], "years": g["years"], "shortfall": g["shortfall"],
         "horizon": g["horizon"], "assumed": g["assumed"], "estimate": True, "tier": g.get("tier")}
        for g in planned["goals"]]

    return {
        "household_id": str(household_id),
        "total_value": total,
        "allocation": allocation,
        "risk": risk,
        "stress_test": stress,
        "goals": goal_projections,
        "goals_assumed": planned["assumed"],
        "goals_tiers": planned.get("tiers"),
        "earnings": planned["earnings"]["basis"],
        "assumptions_source": planning.source_of(brain),
    }


@router.get("/households/{household_id}/retirement")
async def household_retirement(
    household_id: uuid.UUID,
    retirement_age: int | None = None, longevity_age: int | None = None,
    annual_income: float | None = None, annual_contribution: float | None = None,
    firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db),
):
    """Retirement income & decumulation projection. Optional query params drive what-if analysis."""
    overrides = {k: v for k, v in {
        "retirement_age": retirement_age, "longevity_age": longevity_age,
        "annual_income": annual_income, "annual_contribution": annual_contribution,
    }.items() if v is not None}
    plan = await retirement.for_household(db, household_id, firm_id=firm.id, overrides=overrides)
    if not plan:
        raise HTTPException(status_code=404, detail="Household not found")
    return plan


@router.get("/households/{household_id}/estate")
async def household_estate(
    household_id: uuid.UUID, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)
):
    """Estate & succession analysis — wealth breakdown, trust governance, heir readiness, succession gaps
    (`aurea_core/estate.py`, which the conversation's read_estate reads too)."""
    from app.aurea_core import estate

    result = await estate.for_household(db, household_id, firm_id=firm.id)
    if not result:
        raise HTTPException(status_code=404, detail="Household not found")
    return result


@router.post("/households/{household_id}/goal-tradeoff")
async def household_goal_tradeoff(
    household_id: uuid.UUID,
    body: dict,
    firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db),
):
    """Multi-goal trade-off engine: shared-capital MC across all household goals.

    Body (all optional):
      priorities       {goal_id: rank}      — override goal priority ranks
      goal_overrides   {goal_id: {years_delta, target_scale, extra_contribution}}
      annual_income    float                — override for human-capital calculation
    """
    plan = await goal_tradeoff.for_household(
        db, household_id,
        firm_id=firm.id,
        priority_overrides=body.get("priorities"),
        goal_overrides=body.get("goal_overrides"),
        annual_income=body.get("annual_income"),
    )
    if not plan:
        raise HTTPException(status_code=404, detail="Household not found")
    return plan


@router.get("/households/{household_id}/behavioural")
async def household_behavioural(
    household_id: uuid.UUID, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)
):
    """Behavioural finance profile: bias scores, stress playbook, transcript signals, adviser coaching."""
    result = await behavioural.for_household(db, household_id, firm_id=firm.id)
    if not result:
        raise HTTPException(status_code=404, detail="Household not found")
    return result


@router.get("/households/{household_id}/tax-intel")
async def household_tax_intel(
    household_id: uuid.UUID, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)
):
    """Tax intelligence: jurisdiction-dispatched modules (NZ / US / UK)."""
    result = await tax_intelligence.for_household(
        db, household_id, firm.jurisdiction, firm_id=firm.id, window=True)
    if not result:
        raise HTTPException(status_code=404, detail="Household not found")
    return result


@router.get("/households/{household_id}/wash-sale-calendar")
async def household_wash_sale_calendar(
    household_id: uuid.UUID, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)
):
    """Household-wide wash-sale calendar (L200-4 §7.2) — the lots a loss-harvest would
    disallow right now, and which account's recent purchase is the reason. Lighter than
    the full tax-intel report (no jurisdiction modules), and household-scoped by
    construction (any account under any mandate under any person/entity in the household)."""
    result = await tax_intelligence.household_wash_sale_calendar(db, household_id, firm_id=firm.id)
    if not result:
        raise HTTPException(status_code=404, detail="Household not found")
    return result


@router.get("/households/{household_id}/performance")
async def household_performance(
    household_id: uuid.UUID, tax_year: str | None = None, user: User = Depends(staff_user),
    firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)
):
    """XIRR and TWRR for a household's securities, each goal's and each held scheme's, with attribution and what the
    figures do and do not cover (`aurea_core/performance.py`, `return_measures.py`). The conversation reads the same."""
    from app.aurea_core import gain_budget, return_measures

    try:
        result = await return_measures.household_view(db, household_id, firm_id=firm.id, tax_year=tax_year,
                                                      with_tax=user.role in gain_budget.READERS)
    except gain_budget.GainBudgetError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if result is None:
        raise HTTPException(status_code=404, detail="Household not found")
    return result


@router.get("/return-policy")
async def return_policy(firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    """When the firm does not show a return, and its history (B-507). Recorded in the conversation, behind its card."""
    from app.aurea_core import return_measures

    return await return_measures.policy_view(db, firm_id=firm.id)


@router.get("/households/{household_id}/regulatory-countdown")
async def household_regulatory_countdown(
    household_id: uuid.UUID, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)
):
    """Jurisdiction-aware regulatory deadline analysis: US estate tax sunset, UK IHT pension inclusion."""
    result = await regulatory_countdown.for_household(
        db, household_id, firm.jurisdiction, firm_id=firm.id)
    if not result:
        raise HTTPException(status_code=404, detail="Household not found")
    return result


@router.get("/regulatory-countdown/firm")
async def firm_regulatory_countdown(
    firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)
):
    """Firm-wide regulatory countdown — all US and UK households with active countdown analyses."""
    results = await regulatory_countdown.for_firm(db, firm.id, firm.jurisdiction)
    return {"results": results, "total": len(results), "india_firm": await regulatory_countdown.india_firm(db, firm.id)}


@router.post("/portfolio-whatif")
async def portfolio_whatif(
    body: dict, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)
):
    """Risk/return + stress for a hypothetical allocation (drives the client what-if panel)."""
    allocation = {k: float(v) for k, v in (body.get("allocation") or {}).items()}
    total = sum(allocation.values()) or 0.0
    return {
        "total": round(total, 2),
        "risk": planning.portfolio_risk(allocation, total, cma=planning.effective_cma(firm.settings)),
        "stress": planning.stress_test(allocation),
        "assumptions_source": planning.cma_source(firm.settings),
    }


@router.post("/projection")
async def ad_hoc_projection(
    body: dict, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)
):
    """A what-if projection from inputs the caller states in full. Nothing is filled in: a household's goals
    are read through goal_tradeoff.likelihoods, and this is for a figure someone is trying out."""
    missing = [k for k in ("current_value", "allocation", "years", "target_amount") if body.get(k) in (None, "", {})]
    if missing:
        raise HTTPException(status_code=400, detail=f"State every input of a what-if. Missing: {', '.join(missing)}.")
    proj = planning.project_goal(
        current_value=float(body["current_value"]),
        allocation=body["allocation"],
        annual_contribution=float(body.get("annual_contribution", 0)),
        annual_withdrawal=float(body.get("annual_withdrawal", 0)),
        years=int(body["years"]),
        target_amount=float(body["target_amount"]),
        cma=planning.effective_cma(firm.settings),
        success_target=planning.assumption_set(firm.settings, firm.jurisdiction)["success_target"]["goals"],
    )
    return {**proj.__dict__, "assumptions_source": planning.cma_source(firm.settings),
            "assumptions_version": (firm.settings or {}).get("assumption_version")}
