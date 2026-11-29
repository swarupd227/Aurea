"""The transaction register (B-466), read for its section of the Trades page. Reads only: a submission and what answered it are
recorded through the conversation's tool, behind its Confirm card. A client reads none of it.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import txn_register
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/transaction-register", tags=["transaction-register"])
ReaderDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                                  UserRole.OPERATIONS, UserRole.BRANCH_LEADER))


@router.get("")
async def register(household: uuid.UUID | None = Query(None), months: int = txn_register.DEFAULT_MONTHS, user: User = ReaderDep,
                   firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await txn_register.staff_view(session, firm, user.role, months=months, household_id=household)
    except txn_register.TxnRegisterError as exc:
        raise HTTPException(404, str(exc))
