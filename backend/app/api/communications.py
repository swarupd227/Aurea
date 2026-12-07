"""The communications record (B-572), read for its page. Reads only: every write is a conversation tool behind its Confirm
card. A client reads none of it.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import communications
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/communications", tags=["communications"])
ReaderDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                                  UserRole.BRANCH_LEADER))


@router.get("")
async def record(household_id: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                 session: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await communications.overview(session, firm, user.role, actor=user, household_id=household_id)
    except communications.CommsError as exc:
        # require_roles lets a firm's admin through every check; the module does not give them this record.
        raise HTTPException(status_code=404 if household_id else 403, detail=str(exc))
