"""The audit binder (B-562), read for its page and downloaded once frozen. Reads only: freezing is the conversation's tool,
behind its Confirm card. `require_roles` lets an administrator through, and the module refuses them: the binder is
compliance's and a branch leader's.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import audit_binder
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/audit-binder", tags=["audit-binder"])
ReaderDep = Depends(require_roles(UserRole.COMPLIANCE, UserRole.BRANCH_LEADER))


def _refused(exc: audit_binder.BinderError) -> HTTPException:
    said = str(exc)
    status = 403 if said == audit_binder.REFUSED_READ else 404 if said.startswith("No frozen binder") else 400
    return HTTPException(status_code=status, detail=said)


@router.get("")
async def binder(period_from: str | None = None, period_to: str | None = None, audit: str | None = None,
                 reference: str | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                 session: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await audit_binder.view(session, firm, user, period_from=period_from, period_to=period_to, audit=audit,
                                       reference=reference)
    except audit_binder.BinderError as exc:
        raise _refused(exc)


@router.get("/{reference}/download")
async def download(reference: str, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                   session: AsyncSession = Depends(get_db)) -> Response:
    try:
        name, text = await audit_binder.download(session, firm, user, reference)
    except audit_binder.BinderError as exc:
        raise _refused(exc)
    return Response(content=text.encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename={name}"})
