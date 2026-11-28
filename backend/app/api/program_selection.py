"""The program-selection file (B-440). Staff who advise or supervise read it; a client never does. An adviser or
paraplanner records through the conversation's tool, behind a Confirm card.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import counsel_review, program_costs, program_selection
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/program-selection", tags=["program-selection"])
ReaderDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                                  UserRole.BRANCH_LEADER))


@router.get("")
async def read(household: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm),
               session: AsyncSession = Depends(get_db)) -> dict:
    result = (await program_selection.for_household(session, household, firm_id=firm.id) if household else
              await program_selection.for_firm(session, firm.id))
    if result is None:
        raise HTTPException(status_code=404, detail="Household not found.")
    result["can_record"] = str(user.role) in program_selection.RECORDERS
    return await counsel_review.annotate(session, firm, result)


@router.get("/costs")
async def costs(household: uuid.UUID, amount: float | None = None, model: str | None = None, years: int | None = None, user: User = ReaderDep,
                firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    """Each program's yearly cost for one household (B-441). Reads only: the tool compare_program_costs is the same."""
    try:
        result = await program_costs.compare(session, firm.id, household_id=household, amount=amount, model=model, years=years)
    except program_costs.CostError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    result["can_record"] = str(user.role) in program_costs.RECORDERS
    return await counsel_review.annotate(session, firm, result)
