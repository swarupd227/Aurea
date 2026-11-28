"""The research file and the exit protocol for the Product shelf page (B-446). Read only: recording and deciding are the
conversation's tools behind their Confirm cards, through the same modules.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.api.shelf import ReaderDep
from app.aurea_core import product_exit, research_file
from app.core.db import get_db
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/shelf", tags=["shelf"])


@router.get("/research")
async def read_research_files(user: User = ReaderDep, firm: Firm = Depends(current_firm),
                              session: AsyncSession = Depends(get_db)) -> dict:
    """Every scheme's file and the watch triggers waiting, as `read_research_file` reads them."""
    return await research_file.overview(session, firm, role=user.role)


@router.get("/research/{symbol}")
async def read_research_file(symbol: str, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                             session: AsyncSession = Depends(get_db)) -> dict:
    """One scheme's file. `scheme` is false for any other product and outside India."""
    if not research_file.applies(firm):
        return {"scheme": False}
    try:
        inst = await research_file.find_scheme(session, firm_id=firm.id, ref=symbol)
    except research_file.ResearchError:
        return {"scheme": False}
    return {"scheme": True, "view": await research_file.view(session, firm, inst, role=user.role)}


@router.get("/exits")
async def read_exits(user: User = ReaderDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    """The products being exited, or closed and still held. An adviser's counts are of their own households."""
    return await product_exit.overview(session, firm, role=user.role, user_id=user.id)


@router.get("/exits/{symbol}")
async def read_exit(symbol: str, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                    session: AsyncSession = Depends(get_db)) -> dict:
    """Who holds one product, as `read_exit_protocol` reads it. Nothing outside India."""
    if not product_exit.applies(firm):
        return {"applies": False, "basis": "none"}
    try:
        inst = await product_exit.find(session, firm_id=firm.id, ref=symbol)
        return await product_exit.view(session, firm, inst, role=user.role, user_id=user.id)
    except product_exit.ExitError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
