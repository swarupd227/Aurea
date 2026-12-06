"""The unbundling comparison, India (B-539): a unit-linked or endowment policy against a term policy plus a fund, on figures the
adviser states. Reading only, for the people who serve a client or supervise that service; no client route reads it. Keeping one
is the conversation's `record_unbundling_comparison` behind its Confirm card, which shares `aurea_core/unbundling.py` with this.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import counsel_review, unbundling
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/unbundling", tags=["unbundling"])
ReaderDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                                  UserRole.BRANCH_LEADER))


@router.get("")
async def read(household: uuid.UUID | None = None, policy: uuid.UUID | None = None, term_premium: float | None = None,
               term_cover: float | None = None, fund_return_percent: float | None = None, document: str | None = None,
               sip: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    if household is None:
        out = await unbundling.kept_for_firm(db, firm.id)
    else:
        try:
            out = await unbundling.comparison(db, firm.id, household_id=household, policy_id=policy, term_premium=term_premium,
                                              term_cover=term_cover, fund_return_percent=fund_return_percent, document=document, sip_id=sip)
        except unbundling.UnbundlingError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
    return {**await counsel_review.annotate(db, firm, out), "can_record": str(user.role) in unbundling.RECORDERS}
