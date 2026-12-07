"""AML supervision records (B-573), read for their page. Reads only: training, rehearsals and the test plan are recorded
through the conversation's tools, behind their Confirm cards. A client reads none of it.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import pmla_supervision
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/pmla-supervision", tags=["pmla-supervision"])
ReaderDep = Depends(require_roles(UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.OPERATIONS))


@router.get("")
async def supervision(user: User = ReaderDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    return await pmla_supervision.overview(session, firm, user)
