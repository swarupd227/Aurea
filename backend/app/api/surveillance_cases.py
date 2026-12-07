"""Surveillance cases and the scenario book (B-568), read for their page. Reads only: an outcome, a quality check and a change
of values are recorded through the conversation's tools, behind their Confirm cards. A client or adviser reads none of it.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import scenario_book, surveillance_cases
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/surveillance-cases", tags=["surveillance-cases"])
ReaderDep = Depends(require_roles(*surveillance_cases.READERS))


def _role(user: User) -> UserRole:
    """`require_roles` admits an administrator to every check: they read as a branch leader does, flags and no household."""
    return user.role if user.role in surveillance_cases.READERS else UserRole.BRANCH_LEADER


@router.get("")
async def read(user: User = ReaderDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    return {**await surveillance_cases.for_firm(session, firm, role=_role(user)),
            "book": await scenario_book.for_firm(session, firm, role=_role(user))}
