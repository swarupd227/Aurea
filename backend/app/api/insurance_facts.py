"""Insurance product facts, India (B-538): what is on file about a client's unit-linked policies, annuity quotes and health
cover terms, and the insurers' claim-settlement ratios. Reading only, for the people who serve a client or supervise that
service; no client route reads it. A change is the conversation's tool behind its Confirm card (`record_claim_ratio`,
`record_commercial_annuity`, `record_policy_values`, `record_health_policy`), which share their modules with the pages.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import counsel_review, insurance_facts
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/insurance-facts", tags=["insurance-facts"])
ReaderDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                                  UserRole.OPERATIONS, UserRole.BRANCH_LEADER))


@router.get("")
async def read(household: uuid.UUID | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm),
               db: AsyncSession = Depends(get_db)):
    if household is None:
        out = await insurance_facts.for_firm(db, firm.id)
    else:
        out = await insurance_facts.for_household(db, household, firm_id=firm.id)
        if out is None:
            raise HTTPException(status_code=404, detail="That household was not found.")
    return {**await counsel_review.annotate(db, firm, out), "can_record": str(user.role) in insurance_facts.RECORDERS}
