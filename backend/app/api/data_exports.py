"""Exports of the client master, the transactions, the SIP registry (B-615) and the contract records as JSON (B-653): what can
be exported, and the download.
`require_roles` admits compliance and, as everywhere, the administrator, which is `decision_rights.DATA_EXPORTERS`; the
module checks again. Each download writes one audit entry: who, which file and how many rows, never its contents.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import data_export
from app.core import decision_rights
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/data-exports", tags=["data-exports"])
ExporterDep = Depends(require_roles(*(r for r in decision_rights.DATA_EXPORTERS if r != UserRole.ADMIN)))


def _refused(exc: data_export.ExportError) -> HTTPException:
    said = str(exc)
    return HTTPException(status_code=403 if said == data_export.REFUSED else 404 if "not found" in said.lower() else 400, detail=said)


@router.get("")
async def summary(user: User = ExporterDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await data_export.summary(session, firm, role=user.role)
    except data_export.ExportError as exc:
        raise _refused(exc)


@router.get("/{dataset}/download")
async def download(dataset: str, household: uuid.UUID | None = None, request: str | None = None, user: User = ExporterDep,
                   firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> Response:
    """`household` narrows the file to one household, and is recorded as a read of it (core/access_note.py)."""
    try:
        name, text, _ = await data_export.download(session, firm, user, dataset, household_id=household, request=request)
    except data_export.ExportError as exc:
        raise _refused(exc)
    if name.endswith(".json"):
        return Response(content=text.encode("utf-8"), media_type="application/json; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename={name}", "Cache-Control": "no-store"})
    return Response(content=text.encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename={name}", "Cache-Control": "no-store"})
