"""Price history from a file (B-444). Staff read it; a client never does. Operations, the portfolio team, research and
administrators load and withdraw: on the Prices page the file is read by the page, shown as counts, and loaded only when
the person confirms; the conversation's tools do the same behind a Confirm card. Both go through
`aurea_core/price_history.py`.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import price_history
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/price-history", tags=["price-history"])
ReaderDep = Depends(require_roles(*(UserRole(r) for r in sorted(price_history.READERS))))
LoaderDep = Depends(require_roles(*(UserRole(r) for r in sorted(price_history.LOADERS))))


class FileIn(BaseModel):
    csv_text: str
    source: str | None = None
    file_name: str | None = None
    symbol: str | None = None


class WithdrawIn(BaseModel):
    reason: str


def _args(body: FileIn) -> dict:
    return {"text": body.csv_text, "source_note": body.source, "file_name": body.file_name, "symbol": body.symbol}


@router.get("")
async def read(symbol: str | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm),
               session: AsyncSession = Depends(get_db)) -> dict:
    try:
        result = (await price_history.for_instrument(session, firm.id, symbol) if symbol else
                  await price_history.for_firm(session, firm.id))
    except price_history.PriceHistoryError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {**result, "can_load": str(user.role) in price_history.LOADERS}


@router.post("/preview")
async def preview(body: FileIn, user: User = LoaderDep, firm: Firm = Depends(current_firm),
                  session: AsyncSession = Depends(get_db)) -> dict:
    try:
        plan = await price_history.prepare(session, firm.id, role=str(user.role), require_source=False, **_args(body))
    except price_history.PriceHistoryError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return price_history.preview_view(plan)


@router.post("")
async def load(body: FileIn, user: User = LoaderDep, firm: Firm = Depends(current_firm),
               session: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await price_history.load(session, firm.id, by=user, role=str(user.role), channel=price_history.PAGE, **_args(body))
    except price_history.PriceHistoryError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/{import_id}/withdraw")
async def withdraw(import_id: uuid.UUID, body: WithdrawIn, user: User = LoaderDep, firm: Firm = Depends(current_firm),
                   session: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await price_history.withdraw(session, import_id, firm_id=firm.id, by=user, role=str(user.role), reason=body.reason)
    except price_history.PriceHistoryError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
