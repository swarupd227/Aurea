"""The security and access log (B-604), read for its page: failed sign-ins, who opened which household, refusals. Compliance
or an administrator; no adviser, branch leader or client reads who looked at what. Reads only.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import access_log
from app.core import decision_rights
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/access-log", tags=["access-log"])
# require_roles admits the firm's administrator to every check, so naming compliance gives decision_rights.ACCESS_LOG_READERS.
ReaderDep = Depends(require_roles(*(r for r in decision_rights.ACCESS_LOG_READERS if r != UserRole.ADMIN)))


@router.get("")
async def read(days: int | None = None, opened: uuid.UUID | None = None, user: User = ReaderDep,
               firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    """`opened` is the household whose readers are wanted. It is not named `household_id`, so reading the log of who opened a
    household is not itself recorded as opening it."""
    try:
        return await access_log.view(session, firm, role=user.role, days=days, household_id=opened)
    except access_log.AccessLogError as exc:
        raise HTTPException(400, str(exc))
