"""Taking an evidence row off (B-603): the row stays, marked, and the decision ledger says so.

The ledger entry carries ids and the kind of record only. Who the row is about, and the reason as typed, stay on the row.
"""
from __future__ import annotations

import uuid

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.provenance.ledger import append_entry

EVENT = "record_withdrawn"
REASON_MAX = 500
_PARENTS = ("case_id", "household_id", "account_id")


class WithdrawalError(ValueError):
    """This cannot be taken off, with the reason."""


class AlreadyWithdrawn(WithdrawalError):
    pass


def clean_reason(reason: str | None) -> str:
    why = (reason or "").strip()
    if not why:
        raise WithdrawalError("Say why this is being removed. The record is kept, marked with your reason.")
    if len(why) > REASON_MAX:
        raise WithdrawalError(f"Keep the reason to {REASON_MAX} characters.")
    return why


async def withdraw(session: AsyncSession, row, *, firm_id: uuid.UUID, by: str, reason: str | None) -> None:
    """Mark the row withdrawn, once, and record it. The caller has checked whose it is and who may."""
    why = clean_reason(reason)
    model = type(row)
    marked = await session.execute(
        update(model).where(model.id == row.id, model.firm_id == firm_id, model.withdrawn_at.is_(None))
        .values(withdrawn_at=utcnow(), withdrawn_by=by, withdrawal_reason=why)
        .execution_options(synchronize_session=False))
    if not marked.rowcount:
        raise AlreadyWithdrawn("That has already been removed.")
    content = {"record": model.__tablename__, "record_id": str(row.id)}
    content.update({k: str(getattr(row, k)) for k in _PARENTS if getattr(row, k, None)})
    await append_entry(session, firm_id=firm_id, event_type=EVENT, content=content, actor=by)
    # As after a delete, the session no longer holds it, so a later get() asks the database and finds nothing.
    session.expunge(row)
