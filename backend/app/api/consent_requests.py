"""Requests for a client's consent to trades (B-479), read for the Consents page's trade requests tab. Reads only: a
request is sent through the conversation's tool, behind its Confirm card, and an answer is recorded from the evidence.
A client reads none of it, and an adviser reads their own households.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import consent_requests
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.graph import Household
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/consent-requests", tags=["consent-requests"])
ReaderDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                                  UserRole.OPERATIONS, UserRole.BRANCH_LEADER))


@router.get("")
async def requests(household: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                   session: AsyncSession = Depends(get_db)) -> dict:
    if household is not None:
        row = await session.get(Household, household)
        if row is None or row.firm_id != firm.id:
            raise HTTPException(status_code=404, detail="Household not found.")
    try:
        return await consent_requests.overview(session, firm, role=user.role, user_id=user.id, household_id=household)
    except consent_requests.NotAllowed as exc:
        raise HTTPException(status_code=403, detail=str(exc))
