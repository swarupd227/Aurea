"""Governed model portfolios (B-431), read for the Models page. Reads only: a version, a decision, a review and a
retirement are each made through the conversation's tool, behind its Confirm card. A client reads none of it.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import model_governance
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/model-governance", tags=["model-governance"])
ReaderDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.RESEARCH_CIO,
                                  UserRole.COMPLIANCE, UserRole.OPERATIONS, UserRole.BRANCH_LEADER, UserRole.ADMIN))


@router.get("")
async def overview(user: User = ReaderDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    return await model_governance.overview(session, firm)


@router.get("/{model_id}")
async def read(model_id: uuid.UUID, user: User = ReaderDep, firm: Firm = Depends(current_firm),
               session: AsyncSession = Depends(get_db)) -> dict:
    try:
        model = await model_governance.find(session, firm_id=firm.id, ref=str(model_id))
    except model_governance.ModelError:
        raise HTTPException(status_code=404, detail="Model not found.")
    return await model_governance.view(session, firm, model)
