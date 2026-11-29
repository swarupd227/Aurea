"""Corporate actions API (L200-4 §5) — capture, entitlement, election, posting."""
from __future__ import annotations

import uuid
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import corporate_actions as engine, holder_actions
from app.aurea_core.corporate_actions import CorporateActionError, CorporateActionNotFound
from app.core.decision_rights import STAFF
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.corporate_actions import CorporateAction, CorporateActionEntitlement
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.tenant import Firm

router = APIRouter(prefix="/api/corporate-actions", tags=["corporate-actions"])
# Capture/posting is asset-servicing ops work (L200-4 §10's "settlements/asset servicing"
# team); reading stays open to any staff role, an adviser to their own clients' holders.
StaffDep = Depends(require_roles(*STAFF))
OpsDep = Depends(require_roles(UserRole.OPERATIONS, UserRole.ADMIN, UserRole.COMPLIANCE))
# Posting changes a book: the same roles as the post_corporate_action_entitlement tool.
PostDep = Depends(require_roles(UserRole.OPERATIONS, UserRole.ADMIN))
# The client's election is recorded by the people who take their instruction: the record_election tool's roles.
ElectDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER))


def _refused(exc: CorporateActionError) -> HTTPException:
    return HTTPException(status_code=404 if isinstance(exc, CorporateActionNotFound) else 422, detail=str(exc))


def _action_out(a: CorporateAction) -> dict:
    return {
        "id": str(a.id), "instrument_id": str(a.instrument_id), "action_type": a.action_type,
        "status": a.status, "is_voluntary": a.is_voluntary,
        "record_date": a.record_date.isoformat() if a.record_date else None,
        "ex_date": a.ex_date.isoformat() if a.ex_date else None,
        "payable_date": a.payable_date.isoformat() if a.payable_date else None,
        "election_deadline": a.election_deadline.isoformat() if a.election_deadline else None,
        "details": a.details, "source": a.source,
    }


def _entitlement_out(e: CorporateActionEntitlement) -> dict:
    return {
        "id": str(e.id), "corporate_action_id": str(e.corporate_action_id),
        "account_id": str(e.account_id), "status": e.status,
        "shares_entitled": float(e.shares_entitled),
        "election_choice": e.election_choice,
        "election_made_at": e.election_made_at.isoformat() if e.election_made_at else None,
        "cash_amount": float(e.cash_amount) if e.cash_amount is not None else None,
        "share_amount": float(e.share_amount) if e.share_amount is not None else None,
        "posted_at": e.posted_at.isoformat() if e.posted_at else None,
        "verified_at": e.verified_at.isoformat() if e.verified_at else None,
        "cost_basis_adjustment": e.cost_basis_adjustment,
        "elected_quantity": float(e.elected_quantity) if e.elected_quantity is not None else None,
        "evidence_ref": e.evidence_ref,
        "tax_deducted": float(e.tax_deducted) if e.tax_deducted is not None else None,
    }


class ActionIn(BaseModel):
    instrument_id: uuid.UUID
    action_type: str
    is_voluntary: bool = False
    record_date: date | None = None
    ex_date: date | None = None
    payable_date: date | None = None
    election_deadline: datetime | None = None
    details: dict = {}
    source: str | None = Field(None, max_length=CorporateAction.source.type.length)


@router.get("")
async def list_actions(status: str | None = None, user: User = StaffDep, firm: Firm = Depends(current_firm),
                        db: AsyncSession = Depends(get_db)):
    query = select(CorporateAction).where(CorporateAction.firm_id == firm.id)
    if status:
        query = query.where(CorporateAction.status == status)
    rows = (await db.execute(query.order_by(CorporateAction.ex_date))).scalars().all()
    held = await holder_actions.scope(db, firm_id=firm.id, role=user.role, user_id=user.id)

    items = []
    for a in rows:
        inst = await db.get(Instrument, a.instrument_id)
        entitlements = (await db.execute(
            select(CorporateActionEntitlement).where(
                CorporateActionEntitlement.corporate_action_id == a.id,
                CorporateActionEntitlement.firm_id == firm.id,
            )
        )).scalars().all()
        if held is not None:
            mine = {e["entitlement_id"] for e in await engine.holders(db, a, firm_id=firm.id, households=held)}
            entitlements = [e for e in entitlements if str(e.id) in mine]
        items.append({
            **_action_out(a),
            **engine.deadline_view(firm, a.election_deadline),
            "symbol": inst.symbol if inst and inst.firm_id == firm.id else None,
            "entitlement_count": len(entitlements),
            "entitlements_posted": sum(1 for e in entitlements if e.posted_at is not None),
        })
    return {"items": items, "timeliness": await holder_actions.timeliness(db, firm, held)}


@router.post("")
async def create_action(body: ActionIn, user: User = OpsDep, firm: Firm = Depends(current_firm),
                         db: AsyncSession = Depends(get_db)):
    try:
        row = await engine.create_action(db, firm_id=firm.id, **body.model_dump())
    except CorporateActionError as exc:
        raise _refused(exc) from exc
    return _action_out(row)


@router.post("/{action_id}/compute-entitlements")
async def compute_entitlements(action_id: uuid.UUID, user: User = OpsDep, firm: Firm = Depends(current_firm),
                                db: AsyncSession = Depends(get_db)):
    try:
        created = await engine.compute_entitlements(db, action_id, firm_id=firm.id)
    except CorporateActionError as exc:
        raise _refused(exc) from exc
    return {"created": [_entitlement_out(e) for e in created]}


@router.get("/{action_id}/entitlements")
async def list_entitlements(action_id: uuid.UUID, user: User = StaffDep, firm: Firm = Depends(current_firm),
                             db: AsyncSession = Depends(get_db)):
    held = await holder_actions.scope(db, firm_id=firm.id, role=user.role, user_id=user.id)
    try:
        [event] = await engine.read(db, firm_id=firm.id, corporate_action_id=action_id, limit=None, households=held)
    except CorporateActionError as exc:
        raise _refused(exc) from exc
    rows = {str(e.id): e for e in (await db.execute(
        select(CorporateActionEntitlement).where(
            CorporateActionEntitlement.corporate_action_id == action_id,
            CorporateActionEntitlement.firm_id == firm.id,
        )
    )).scalars().all()}
    return {"items": [{**_entitlement_out(rows[v["entitlement_id"]]), **v} for v in event["entitlements"]]}


class ElectionIn(BaseModel):
    choice: str
    quantity: float | None = Field(None, allow_inf_nan=False)
    evidence: str | None = None


@router.post("/entitlements/{entitlement_id}/elect")
async def elect_entitlement(entitlement_id: uuid.UUID, body: ElectionIn, user: User = ElectDep,
                             firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    try:
        row = await holder_actions.record_election(
            db, firm, user.role, user.id, by=user.email, entitlement_id=entitlement_id, choice=body.choice,
            quantity=body.quantity, evidence=body.evidence)
    except CorporateActionError as exc:
        raise _refused(exc) from exc
    return _entitlement_out(row)


class PostIn(BaseModel):
    cash_amount: float | None = Field(None, allow_inf_nan=False)
    share_amount: float | None = Field(None, allow_inf_nan=False)
    cost_basis_adjustment: dict | None = None
    tax_deducted: float | None = Field(None, allow_inf_nan=False)
    effective_on: date | None = None
    document: str | None = Field(None, max_length=300)


@router.post("/entitlements/{entitlement_id}/post")
async def post_entitlement(entitlement_id: uuid.UUID, body: PostIn, user: User = PostDep,
                            firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    try:
        row = await engine.post_entitlement(
            db, entitlement_id, firm_id=firm.id, actor=user.email, **body.model_dump(),
        )
    except CorporateActionError as exc:
        raise _refused(exc) from exc
    return _entitlement_out(row)
