"""PMS and AIF manager diligence, and AIF commitments against the illiquidity budget (B-447). Read only: recording and
verifying are the conversation's tools behind their Confirm cards, through the same modules. Staff only.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.api.shelf import ReaderDep as ShelfReaderDep
from app.aurea_core import counsel_review, illiquidity, manager_diligence
from app.core.db import get_db
from app.core.security import require_roles
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.tenant import Firm

router = APIRouter(tags=["manager-diligence"])
BudgetReaderDep = Depends(require_roles(*illiquidity.READERS))


@router.get("/api/shelf/diligence")
async def read_diligence(symbol: str | None = None, user: User = ShelfReaderDep, firm: Firm = Depends(current_firm),
                         session: AsyncSession = Depends(get_db)) -> dict:
    """Every manager's product on file, or those of one shelf product, as `read_manager_diligence` reads them."""
    instrument_id = None
    if symbol:
        from sqlalchemy import func, select

        instrument_id = (await session.execute(select(Instrument.id).where(
            Instrument.firm_id == firm.id, func.upper(Instrument.symbol) == symbol.strip().upper()))).scalar_one_or_none()
        if instrument_id is None:
            return {"applies": manager_diligence.applies(firm), "products": []}
    result = await manager_diligence.view(session, firm, role=user.role, instrument_id=instrument_id)
    return await counsel_review.annotate(session, firm, result)


@router.get("/api/illiquidity")
async def read_illiquidity(household: uuid.UUID | None = None, user: User = BudgetReaderDep, firm: Firm = Depends(current_firm),
                           session: AsyncSession = Depends(get_db)) -> dict:
    """AIF commitments against the illiquidity budget, for one household or all, as `read_liquidity_budget` reads them."""
    try:
        result = (await illiquidity.for_household(session, household, firm_id=firm.id, role=user.role) if household else
                  await illiquidity.for_firm(session, firm.id, role=user.role))
    except illiquidity.IlliquidityError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return await counsel_review.annotate(session, firm, result)
