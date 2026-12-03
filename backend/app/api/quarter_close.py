"""The quarter-end close (B-514). Staff read it; every write is a tool behind a Confirm card, never a route."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import quarter_close
from app.core.db import get_db
from app.core.security import require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/quarter-close", tags=["quarter-close"])
ReaderDep = Depends(require_roles(*quarter_close.READERS))


@router.get("")
async def read(quarter: str | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm),
               session: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await quarter_close.view(session, firm, str(user.role), quarter=quarter)
    except quarter_close.CloseError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
