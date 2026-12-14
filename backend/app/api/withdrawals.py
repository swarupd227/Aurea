"""The reason a removal gives, for every route that takes evidence off (B-603). It travels in the body, never the address."""
from __future__ import annotations

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import withdrawal


class WithdrawalIn(BaseModel):
    reason: str = ""


async def take_off(db: AsyncSession, row, firm, user, body: WithdrawalIn | None) -> None:
    try:
        await withdrawal.withdraw(db, row, firm_id=firm.id, by=user.email, reason=body.reason if body else None)
    except withdrawal.AlreadyWithdrawn as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except withdrawal.WithdrawalError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
