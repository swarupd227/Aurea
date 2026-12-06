"""A passive product's recorded vehicle, spread, premium or discount and traded value for the Product shelf page (B-542). Read only: it is the
module `etf_facts` that the tool `read_etf_facts` reads. Recording is the tool `record_etf_facts`, behind its Confirm card."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import etf_facts
from app.core.db import get_db
from app.core.security import require_roles
from app.models.enums import UserRole
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/shelf/etf-facts", tags=["shelf"])
READERS = (UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE, UserRole.OPERATIONS,
           UserRole.BRANCH_LEADER, UserRole.RESEARCH_CIO)
ReaderDep = Depends(require_roles(*READERS))


@router.get("")
async def read_etf_facts(symbol: str | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                         session: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await etf_facts.overview(session, firm, symbol)
    except etf_facts.EtfError as exc:
        raise HTTPException(404, str(exc))
