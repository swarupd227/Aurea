"""India's construction anchor map (B-450), read for its page. Compliance, a branch leader or an administrator. Reads
only: counsel's opinion on a rule is recorded through the conversation's tool, behind a Confirm card.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import anchor_map
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/anchor-map", tags=["anchor-map"])
ReaderDep = Depends(require_roles(UserRole.COMPLIANCE, UserRole.BRANCH_LEADER))


@router.get("")
async def read(user: User = ReaderDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    return await anchor_map.view(session, firm, role=str(user.role))
