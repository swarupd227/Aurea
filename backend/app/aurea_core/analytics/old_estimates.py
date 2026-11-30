"""Wallet Share Scout proposals raised on a guessed figure, from before B-504.

The scout once worked "held away" out from a share assumed for the client's segment where nothing was on file. This
lists each such proposal, open or decided, and `expire_old` closes the undecided ones through the proposals' own door,
on the ledger. A decided one, and the task it added, is listed for a person and left as it is."""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core.graph import household_brain
from app.models.enums import AgentKey, RecommendationStatus
from app.models.governance import Recommendation

WHY = "It states an amount held away that is not on file: it was worked from a share assumed for the client's segment."


async def find(session: AsyncSession, firm_id: uuid.UUID) -> list[dict]:
    """Each consolidation proposal with no basis recorded whose amount is not what is on file today."""
    rows = (await session.execute(select(Recommendation).where(
        Recommendation.firm_id == firm_id, Recommendation.agent_key == AgentKey.WALLET_SHARE_SCOUT.value))).scalars().all()
    on_file: dict = {}
    out = []
    for rec in sorted(rows, key=lambda r: (str(r.created_at), str(r.id))):
        payload = rec.payload or {}
        if payload.get("signal") != "wallet_share" or payload.get("held_away_basis"):
            continue
        if rec.status in (RecommendationStatus.EXPIRED,):
            continue
        if rec.subject_id not in on_file:
            brain = await household_brain(session, rec.subject_id, firm_id=firm_id) if rec.subject_id else None
            on_file[rec.subject_id] = float(brain["totals"].get("held_away") or 0) if brain else 0.0
        stated = float(payload.get("held_away") or 0)
        if abs(stated - on_file[rec.subject_id]) <= 1:
            continue
        out.append({"recommendation_id": str(rec.id), "title": rec.title, "household": rec.subject_label,
                    "status": str(rec.status), "stated": round(stated, 2), "on_file": round(on_file[rec.subject_id], 2),
                    "why": WHY})
    return out


async def expire_old(session: AsyncSession, firm_id: uuid.UUID) -> list[dict]:
    """Close the undecided ones `find` names, saying why. Idempotent; no task or decided proposal is touched."""
    from app.atlas import proposals

    closed = []
    for item in await find(session, firm_id):
        if item["status"] != RecommendationStatus.PROPOSED.value:
            continue
        rec = (await session.execute(select(Recommendation).where(Recommendation.id == uuid.UUID(item["recommendation_id"]))
                                     .with_for_update().execution_options(populate_existing=True))).scalar_one()
        if str(rec.status) != RecommendationStatus.PROPOSED.value:
            continue
        await proposals.expire(session, rec, run_id=None, reason=item["why"])
        closed.append(item)
    await session.flush()
    return closed
