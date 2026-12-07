"""India's compliance scoreboard (B-574). Compliance, a branch leader, operations and an administrator read it; nobody
else does. Reading only.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import compliance_scoreboard
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/compliance-scoreboard", tags=["compliance-scoreboard"])
ReaderDep = Depends(require_roles(UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.OPERATIONS))


@router.get("")
async def read(user: User = ReaderDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    return await compliance_scoreboard.view(session, firm, actor=user)
