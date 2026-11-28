"""The annual gain budget per taxpayer (B-433), read for the Tax page. Reads only: a budget is recorded through the
conversation's tool, behind its Confirm card. A client reads none of it.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import counsel_review, gain_budget
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/gain-budget", tags=["gain-budget"])
ReaderDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                                  UserRole.OPERATIONS, UserRole.BRANCH_LEADER, UserRole.ADMIN))


@router.get("")
async def read(household: uuid.UUID | None = None, tax_year: str | None = None, user: User = ReaderDep,
               firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    try:
        result = (await gain_budget.for_household(session, household, firm_id=firm.id, tax_year=tax_year) if household else
                  await gain_budget.for_firm(session, firm.id, tax_year=tax_year))
    except gain_budget.GainBudgetError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if result is None:
        raise HTTPException(status_code=404, detail="Household not found.")
    return await counsel_review.annotate(session, firm, result)
