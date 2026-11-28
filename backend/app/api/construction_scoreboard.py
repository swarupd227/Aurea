"""India's construction scoreboard (B-448). Staff who advise, build or supervise read it; a client never does. Reading
only: an exception for a regular-plan holding is recorded through the conversation's tool, behind a Confirm card.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import construction_scoreboard
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/construction-scoreboard", tags=["construction-scoreboard"])
ReaderDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.RESEARCH_CIO,
                                  UserRole.COMPLIANCE, UserRole.BRANCH_LEADER))


@router.get("")
async def read(user: User = ReaderDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    return await construction_scoreboard.view(session, firm, role=str(user.role), user_id=user.id)
