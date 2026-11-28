"""The Indian demonstration firm's models as governed versions, v2026.4 (B-431).

The pack, the case and the minutes are INVENTED for the demonstration firm and say so. The version puts forward what
each model already holds, so no weight moves: research proposes it and the portfolio manager approves it through
`model_governance`, so every check a person's version answers to applies. It references the demonstration planning
vintage where `seed/india_cma.py` recorded one; otherwise the version names whatever is on file, or none. A follower's
rebalance is then worked to the version's scheme lines (B-432).

A model is left alone, and the run says so, where it has any version on record or no longer holds what the seed wrote:
a person has changed it. No third model is added.

Run from `seed.india_demo` when the firm is built and from `seed.india_demo_backfill` on a firm built before.
"""
from __future__ import annotations

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import model_governance
from app.models.assumptions import AssumptionSetVersion
from app.models.enums import AgentKey, RecommendationStatus, UserRole
from app.models.governance import Recommendation
from app.models.identity import User
from app.models.model_governance import ModelVersion
from app.models.portfolio import Instrument, ModelPortfolio, TargetAllocation
from seed.india_cma import VINTAGE
from seed.india_demo import MODELS

log = structlog.get_logger(__name__)

LABEL = "v2026.4"
PACK = ("Demonstration record, invented for the demonstration firm: puts forward the lines this model already holds as its "
        "first committee-approved version. No weight or scheme changes. It is not research and recommends nothing.")
PACK_DOCUMENT = "Demonstration proposal pack, invented for the demonstration firm"
MINUTES = "Demonstration committee minutes, invented for the demonstration firm"


async def _as_seeded(s: AsyncSession, firm, model: ModelPortfolio, targets: list) -> bool:
    rows = (await s.execute(select(TargetAllocation.asset_class, TargetAllocation.target_weight, Instrument.symbol)
                            .outerjoin(Instrument, Instrument.id == TargetAllocation.instrument_id)
                            .where(TargetAllocation.firm_id == firm.id, TargetAllocation.model_id == model.id))).all()
    held = sorted((str(c), round(float(w), 5), sym or "") for c, w, sym in rows)
    return held == sorted((cls.value, round(w, 5), sym) for cls, w, sym in targets) and abs(float(model.drift_band) - 0.05) < 1e-9


async def add(s: AsyncSession, firm, report: list[str] | None = None) -> int:
    """How many models were governed. A refusal is appended to `report` and undone alone."""
    if (firm.jurisdiction or "").upper() != "IN" or not (firm.settings or {}).get("demonstration"):
        return 0
    people = {}
    for role in (UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM):
        people[role] = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == role, User.is_active.is_(True))
                                        .order_by(User.email).limit(1))).scalars().first()
    research, manager = people[UserRole.RESEARCH_CIO], people[UserRole.PORTFOLIO_TEAM]
    if research is None or manager is None:
        return 0
    named = (await s.execute(select(AssumptionSetVersion.vintage).where(
        AssumptionSetVersion.firm_id == firm.id, AssumptionSetVersion.vintage == VINTAGE))).scalars().first()
    added = 0
    for _key, (name, _description, targets) in MODELS.items():
        model = (await s.execute(select(ModelPortfolio).where(ModelPortfolio.firm_id == firm.id, ModelPortfolio.name == name)
                                 .order_by(ModelPortfolio.created_at).limit(1))).scalars().first()
        if model is None or (await s.execute(select(ModelVersion.id).where(ModelVersion.model_id == model.id).limit(1))).first():
            continue
        if not await _as_seeded(s, firm, model, targets):
            if report is not None:
                report.append(f"The {name} model version: skipped, its lines or band are not what the demonstration wrote.")
            continue
        try:
            async with s.begin_nested():
                await model_governance.propose(s, firm, research, model=str(model.id), pack=PACK, pack_document=PACK_DOCUMENT,
                                               label=LABEL, vintage=named, demonstration=True)
                await model_governance.decide(s, firm, manager, model=str(model.id), decision="approve", minutes_document=MINUTES)
        except model_governance.ModelError as exc:
            if report is not None:
                report.append(f"The {name} model version: skipped, {exc}")
            log.warning("india_model_version_skipped", model=name, why=str(exc)[:500])
            continue
        added += 1
    return added


async def unversioned_proposals(s: AsyncSession, firm) -> int:
    """Open rebalancing proposals worked out before their model had a version: approving one is refused, so a person
    runs the rebalancer again. Reports, writes nothing."""
    rows = (await s.execute(select(Recommendation).where(
        Recommendation.firm_id == firm.id, Recommendation.agent_key == AgentKey.DRIFT_REBALANCING,
        Recommendation.status == RecommendationStatus.PROPOSED))).scalars().all()
    stale = 0
    for rec in rows:
        if await model_governance.refusal(s, firm, rec):
            stale += 1
    return stale
