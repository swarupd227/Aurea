"""The scheme screen for the Product shelf page (B-445). Read only: recording is the conversation's tools behind their
Confirm cards, through the same module.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.api.shelf import ReaderDep
from app.aurea_core import scheme_screen
from app.core.db import get_db
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/shelf/schemes", tags=["shelf"])


@router.get("/{symbol}/screen")
async def read_scheme_screen(symbol: str, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                             session: AsyncSession = Depends(get_db)) -> dict:
    """One scheme's measures, as the tool `read_scheme_screen` reads them. `scheme` is false for any other product."""
    try:
        inst = await scheme_screen.find_scheme(session, firm_id=firm.id, ref=symbol)
    except scheme_screen.ScreenError:
        return {"scheme": False}
    seen = await scheme_screen.view(session, firm, inst)
    return {"scheme": True, "view": seen} if seen["applies"] else {"scheme": False}
