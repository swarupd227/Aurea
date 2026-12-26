"""The data request register (B-610), read for its tab on the Consents page. Reads only: a request and each step on it
are recorded through the conversation's tool, behind its Confirm card. `require_roles` lets an administrator through, and
the module refuses them: the register is read by the people who look after clients and by compliance.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import data_requests
from app.core.db import get_db
from app.core.security import require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/data-requests", tags=["data-requests"])
ReaderDep = Depends(require_roles(*data_requests.RECORDERS))


@router.get("")
async def register(household: uuid.UUID | None = None, reference: str | None = None, user: User = ReaderDep,
                   firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await data_requests.for_firm(session, firm, role=user.role, household_id=household, reference=reference)
    except data_requests.DataRequestError as exc:
        said = str(exc)
        raise HTTPException(status_code=403 if said == data_requests.REFUSED_READ else 404, detail=said)
