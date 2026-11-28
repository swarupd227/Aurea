"""The transition glidepath, India (B-436): the Consolidation page's read.

One household's plan as adopted, and as it would be drafted today. Reads only: drafting writes nothing, and adopting is the
conversation's tool behind its Confirm card (`aurea_core/transition.py`). No client route reads it, because a sale
schedule is advice.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import counsel_review, transition
from app.core.db import get_db
from app.core.security import require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/transition", tags=["transition"])
ReaderDep = Depends(require_roles(*sorted(transition.READERS, key=lambda r: r.value)))


@router.get("/households/{household_id}")
async def household(household_id: uuid.UUID, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                    db: AsyncSession = Depends(get_db)) -> dict:
    try:
        adopted = await transition.read(db, household_id, firm_id=firm.id)
        draft = await transition.draft(db, household_id, firm_id=firm.id)
    except transition.TransitionError as exc:
        raise HTTPException(status_code=404 if str(exc).startswith("No such household") else 422, detail=str(exc))
    if draft["applies"]:
        draft = await counsel_review.annotate(db, firm, draft)
    return {**adopted, "draft": draft, "can_adopt": user.role in transition.ADOPTERS}
