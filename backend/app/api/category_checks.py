"""Category checks for the Product shelf page (B-544). Read only: it is the module `category_checks` the tool `read_category_checks` reads."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import category_checks
from app.core.db import get_db
from app.core.security import require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/shelf/category-checks", tags=["shelf"])
ReaderDep = Depends(require_roles(*category_checks.READERS))


@router.get("")
async def read_category_checks(symbol: str | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                               session: AsyncSession = Depends(get_db)) -> dict:
    """The shelf's ratios against their caps and category minimums, and what holders pay, as the tool reads them."""
    try:
        return await category_checks.view(session, firm, role=str(user.role), symbol=symbol)
    except category_checks.CategoryError as exc:
        raise HTTPException(404, str(exc))
