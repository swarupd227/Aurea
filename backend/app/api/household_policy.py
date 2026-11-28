"""A household's allocation policy against actual (B-430). Staff who advise or supervise read it; a client never does.
The client's adviser records a version through the conversation's tool, behind a Confirm card: there is no write route.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import household_policy
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/household-policy", tags=["household-policy"])
ReaderDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                                  UserRole.OPERATIONS, UserRole.BRANCH_LEADER))


@router.get("")
async def read(household: uuid.UUID, user: User = ReaderDep, firm: Firm = Depends(current_firm),
               session: AsyncSession = Depends(get_db)) -> dict:
    result = await household_policy.for_household(session, household, firm_id=firm.id)
    if result is None:
        raise HTTPException(status_code=404, detail="Household not found.")
    result["can_record"] = user.role in household_policy.RECORDERS
    return result
