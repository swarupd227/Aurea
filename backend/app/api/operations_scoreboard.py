"""India's operations scoreboard (B-481). Staff who handle or supervise transactions read it; a client and research never
do. Reading only.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import operations_scoreboard
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/operations-scoreboard", tags=["operations-scoreboard"])
ReaderDep = Depends(require_roles(UserRole.OPERATIONS, UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM,
                                  UserRole.COMPLIANCE, UserRole.BRANCH_LEADER))


@router.get("")
async def read(user: User = ReaderDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    return await operations_scoreboard.view(session, firm, role=str(user.role), user_id=user.id)
