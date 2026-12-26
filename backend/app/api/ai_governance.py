"""AI use-case inventory, change log, and entitlement-violation API (L200-8 §8)."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import ai_governance as engine
from app.core import decision_rights
from app.core.db import get_db, utcnow
from app.core.security import UserRole, require_roles
from app.models.ai_governance import (
    CHANGE_TYPES, RISK_TIERS, USE_CASE_CATEGORIES, AIChangeLogEntry, AIUseCase, EntitlementViolation,
)
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/admin/ai-governance", tags=["ai-governance"])
AdminDep = Depends(require_roles(UserRole.ADMIN, UserRole.COMPLIANCE))


def _use_case_out(uc: AIUseCase) -> dict:
    return {
        "id": str(uc.id), "use_case_key": uc.use_case_key, "name": uc.name, "category": uc.category,
        "description": uc.description, "owner": uc.owner, "risk_tier": uc.risk_tier, "tier_basis": uc.tier_basis, "status": uc.status,
        "review_cadence_days": uc.review_cadence_days,
        "last_reviewed_at": uc.last_reviewed_at.isoformat() if uc.last_reviewed_at else None,
    }


@router.get("/summary")
async def get_summary(user: User = AdminDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    return await engine.inventory_summary(db, firm.id)


@router.get("/register")
async def get_register(use: str | None = None, user: User = AdminDep, firm: Firm = Depends(current_firm),
                       db: AsyncSession = Depends(get_db)):
    """The AI register, read from the code (B-606). Read-only: every change to it is a conversation tool behind a Confirm
    card (set_ai_use, record_ai_evaluation, withdraw_ai_evaluation, accept_ai_change)."""
    from app.aurea_core import ai_register

    try:
        return await ai_register.register(db, firm, use=use)
    except ai_register.RegisterError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/use-cases")
async def list_use_cases(user: User = AdminDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(
        select(AIUseCase).where(AIUseCase.firm_id == firm.id).order_by(AIUseCase.risk_tier.desc(), AIUseCase.name)
    )).scalars().all()
    return {"items": [_use_case_out(u) for u in rows]}


class UseCaseIn(BaseModel):
    use_case_key: str
    name: str
    category: str = "agent"
    description: str
    owner: str
    risk_tier: str = "medium"
    review_cadence_days: int = 180


@router.post("/use-cases")
async def create_use_case(body: UseCaseIn, user: User = AdminDep, firm: Firm = Depends(current_firm),
                           db: AsyncSession = Depends(get_db)):
    if body.category not in USE_CASE_CATEGORIES:
        raise HTTPException(status_code=422, detail=f"category must be one of {USE_CASE_CATEGORIES}.")
    if body.risk_tier not in RISK_TIERS:
        raise HTTPException(status_code=422, detail=f"risk_tier must be one of {RISK_TIERS}.")
    # One row per use, and a tier is compliance's (B-606): a second row for a use must not stand over the tier it has.
    taken = (await db.execute(select(AIUseCase.id).where(AIUseCase.firm_id == firm.id, AIUseCase.use_case_key == body.use_case_key,
                                                         AIUseCase.status == "active"))).first()
    if taken is not None:
        raise HTTPException(status_code=409, detail="That use is already on the inventory; change it instead of adding it again.")
    if UserRole(user.role) not in decision_rights.AI_USE_TIER_OWNERS:
        raise HTTPException(status_code=403, detail="A use is added to the inventory by compliance, because adding it sets its risk tier.")
    row = AIUseCase(firm_id=firm.id, status="active", tier_basis="person", **body.model_dump())      # compliance's own decision (B-626)
    db.add(row)
    await db.flush()
    return _use_case_out(row)


class UseCaseUpdate(BaseModel):
    owner: str | None = None
    risk_tier: str | None = None
    status: str | None = None
    mark_reviewed: bool = False
    reason: str | None = None      # required with a risk tier (B-606)


@router.patch("/use-cases/{use_case_id}")
async def update_use_case(use_case_id: uuid.UUID, body: UseCaseUpdate, user: User = AdminDep,
                           firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    row = (await db.execute(
        select(AIUseCase).where(AIUseCase.id == use_case_id, AIUseCase.firm_id == firm.id)
    )).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Use case not found.")
    if body.risk_tier is not None and body.risk_tier not in RISK_TIERS:
        raise HTTPException(status_code=422, detail=f"risk_tier must be one of {RISK_TIERS}.")
    # A tier decides what a change to the use needs (B-607), so it is compliance's on this route as on the tool, with a reason.
    tier_moves = body.risk_tier is not None and body.risk_tier != row.risk_tier
    if tier_moves and UserRole(user.role) not in decision_rights.AI_USE_TIER_OWNERS:
        raise HTTPException(status_code=403, detail="A use's risk tier is compliance's to set, because it decides what a change to the use needs.")
    if tier_moves and not (body.reason or "").strip():
        raise HTTPException(status_code=422, detail="Give the reason for the tier; it goes on the change log.")

    changed = []
    if body.owner is not None and body.owner != row.owner:
        changed.append(f"owner: {row.owner} -> {body.owner}")
        row.owner = body.owner
    if body.risk_tier is not None and body.risk_tier != row.risk_tier:
        changed.append(f"risk_tier: {row.risk_tier} -> {body.risk_tier}")
        row.risk_tier, row.tier_basis = body.risk_tier, "person"
    if body.status is not None:
        row.status = body.status
    if body.mark_reviewed:
        row.last_reviewed_at = utcnow()

    if changed:
        await engine.log_change(
            db, firm.id, use_case_id=row.id, change_type="risk_tier",
            description=f"{row.name}: " + "; ".join(changed), changed_by=user.email,
            use_key=row.use_case_key, reason=(body.reason or "").strip() or None, actor_user_id=user.id,
        )
    await db.flush()
    return _use_case_out(row)


@router.get("/violations")
async def list_violations(user: User = AdminDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(
        select(EntitlementViolation).where(EntitlementViolation.firm_id == firm.id)
        .order_by(EntitlementViolation.occurred_at.desc()).limit(100)
    )).scalars().all()
    return {"items": [{
        "id": str(v.id), "occurred_at": v.occurred_at.isoformat(), "actor_role": v.actor_role,
        "violation_type": v.violation_type, "subject_key": v.subject_key, "detail": v.detail,
        "blocked": v.blocked,
    } for v in rows]}


class ChangeIn(BaseModel):
    use_case_id: uuid.UUID | None = None
    change_type: str = "other"
    description: str
    previous_value: str | None = None
    new_value: str | None = None


@router.get("/changes")
async def list_changes(user: User = AdminDep, firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(
        select(AIChangeLogEntry).where(AIChangeLogEntry.firm_id == firm.id)
        .order_by(AIChangeLogEntry.changed_at.desc()).limit(100)
    )).scalars().all()
    return {"items": [{
        "id": str(c.id), "use_case_id": str(c.use_case_id) if c.use_case_id else None,
        "change_type": c.change_type, "description": c.description, "previous_value": c.previous_value,
        "new_value": c.new_value, "changed_by": c.changed_by, "changed_at": c.changed_at.isoformat(),
    } for c in rows]}


@router.post("/changes")
async def create_change(body: ChangeIn, user: User = AdminDep, firm: Firm = Depends(current_firm),
                         db: AsyncSession = Depends(get_db)):
    """Retired (B-627). A change was once typed in here by hand, beside the log that detects one from what runs. That made
    two accounts of the same thing, and the typed one could say anything. The route stays so nothing that calls it gets
    a 404, and writes nothing: a change is detected from fingerprints and accepted by compliance through the AI register
    (aurea_core/ai_changes.py, accept_ai_change). Entries typed in before stay on the log, marked as typed."""
    raise HTTPException(status_code=410, detail="A change is no longer typed in. The AI register detects a changed prompt, tool "
                                                "catalogue or model from what runs, and compliance accepts it there with a reason.")
