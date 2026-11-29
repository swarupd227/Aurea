"""The error register (B-476), read for its page. Reads only: an error is opened, added to and reviewed through the conversation's
tools, behind their Confirm cards. A client reads none of it.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import error_register
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/error-register", tags=["error-register"])
ReaderDep = Depends(require_roles(UserRole.OPERATIONS, UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.PORTFOLIO_TEAM))


@router.get("")
async def register(days: int = error_register.DEFAULT_DAYS, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                   session: AsyncSession = Depends(get_db)) -> dict:
    return await error_register.staff_view(session, firm, user.role, days=days)
