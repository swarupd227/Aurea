"""Conflicts inventory + obligations grid API (L200-7 §2.2, §3.1) — the page's side of `aurea_core.compliance_program`,
which the conversation's tools share: every check, history entry and ledger entry is made there."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import compliance_program as engine
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.compliance_program import ConflictInventoryItem, WSPRule
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/compliance-program", tags=["compliance-program"])
ProgramDep = Depends(require_roles(UserRole.ADMIN, UserRole.COMPLIANCE))


async def _done(work):
    try:
        return await work
    except engine.ProgramError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


async def _key(db: AsyncSession, firm: Firm, model, row_id: uuid.UUID, attr: str, what: str) -> str:
    row = (await db.execute(select(model).where(model.id == row_id, model.firm_id == firm.id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail=f"{what} not found.")
    return getattr(row, attr)


# ── Conflicts inventory ─────────────────────────────────────────────────────────

class ConflictIn(BaseModel):
    conflict_key: str
    title: str
    mechanism_of_harm: str
    mitigation: str
    disclosure: str
    owner: str | None = None
    review_cadence_days: int = 365
    notes: str | None = None


class ConflictUpdate(BaseModel):
    title: str | None = None
    mechanism_of_harm: str | None = None
    mitigation: str | None = None
    disclosure: str | None = None
    owner: str | None = None
    status: str | None = None
    review_cadence_days: int | None = None
    notes: str | None = None
    reason: str | None = None
    mark_reviewed: bool = False
    document: str | None = None
    reviewed_on: str | None = None


@router.get("/conflicts")
async def list_conflicts(user: User = ProgramDep, firm: Firm = Depends(current_firm),
                          db: AsyncSession = Depends(get_db)):
    return {"items": await engine.conflicts(db, firm_id=firm.id)}


async def _conflict_out(db: AsyncSession, firm: Firm, key: str) -> dict:
    return next(c for c in await engine.conflicts(db, firm_id=firm.id) if c["conflict_key"] == key)


@router.post("/conflicts")
async def create_conflict(body: ConflictIn, user: User = ProgramDep, firm: Firm = Depends(current_firm),
                           db: AsyncSession = Depends(get_db)):
    exists = (await db.execute(
        select(ConflictInventoryItem).where(
            ConflictInventoryItem.firm_id == firm.id,
            ConflictInventoryItem.conflict_key == body.conflict_key,
        )
    )).scalar_one_or_none()
    if exists:
        raise HTTPException(status_code=409, detail=f"Conflict key '{body.conflict_key}' already exists.")
    made = await _done(engine.record_conflict(db, firm, user.role, by=user.email, **body.model_dump()))
    return await _conflict_out(db, firm, made["conflict_key"])


@router.patch("/conflicts/{conflict_id}")
async def update_conflict(conflict_id: uuid.UUID, body: ConflictUpdate, user: User = ProgramDep,
                           firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    key = await _key(db, firm, ConflictInventoryItem, conflict_id, "conflict_key", "Conflict inventory item")
    changes = body.model_dump(exclude={"mark_reviewed", "document", "reviewed_on", "reason"}, exclude_none=True)
    notes = changes.pop("notes", None) if body.mark_reviewed else None
    if changes or not body.mark_reviewed:
        await _done(engine.record_conflict(db, firm, user.role, by=user.email, conflict_key=key, reason=body.reason, **changes))
    if body.mark_reviewed:
        await _done(engine.record_review(db, firm, user.role, by=user.email, conflict_key=key, document=body.document,
                                         reviewed_on=body.reviewed_on, notes=notes))
    return await _conflict_out(db, firm, key)


# ── Obligations grid ─────────────────────────────────────────────────────────────

class WSPIn(BaseModel):
    rule_key: str
    ontology_rule_id: str | None = None
    obligation: str
    designated_role: str
    supervisory_activity: str
    frequency: str
    evidence_description: str


class WSPUpdate(BaseModel):
    obligation: str | None = None
    designated_role: str | None = None
    supervisory_activity: str | None = None
    frequency: str | None = None
    evidence_description: str | None = None
    is_active: bool | None = None
    reason: str | None = None
    log_evidence: bool = False
    document: str | None = None
    evidenced_on: str | None = None
    note: str | None = None


@router.get("/wsp")
async def list_wsp(user: User = ProgramDep, firm: Firm = Depends(current_firm),
                    db: AsyncSession = Depends(get_db)):
    return {"items": await engine.grid(db, firm_id=firm.id, role=user.role)}


async def _wsp_out(db: AsyncSession, firm: Firm, role, key: str) -> dict:
    return next(r for r in await engine.grid(db, firm_id=firm.id, role=role) if r["rule_key"] == key)


@router.post("/wsp")
async def create_wsp(body: WSPIn, user: User = ProgramDep, firm: Firm = Depends(current_firm),
                      db: AsyncSession = Depends(get_db)):
    exists = (await db.execute(
        select(WSPRule).where(WSPRule.firm_id == firm.id, WSPRule.rule_key == body.rule_key)
    )).scalar_one_or_none()
    if exists:
        raise HTTPException(status_code=409, detail=f"WSP rule key '{body.rule_key}' already exists.")
    made = await _done(engine.record_obligation(db, firm, user.role, by=user.email,
                                                **body.model_dump(exclude={"ontology_rule_id"})))
    if body.ontology_rule_id:
        row = await db.get(WSPRule, uuid.UUID(made["id"]))
        row.ontology_rule_id = body.ontology_rule_id[:64]
        await db.flush()
    return await _wsp_out(db, firm, user.role, made["rule_key"])


@router.patch("/wsp/{wsp_id}")
async def update_wsp(wsp_id: uuid.UUID, body: WSPUpdate, user: User = ProgramDep,
                      firm: Firm = Depends(current_firm), db: AsyncSession = Depends(get_db)):
    key = await _key(db, firm, WSPRule, wsp_id, "rule_key", "WSP rule")
    changes = body.model_dump(exclude={"log_evidence", "document", "evidenced_on", "note", "reason"}, exclude_none=True)
    if changes or not body.log_evidence:
        await _done(engine.record_obligation(db, firm, user.role, by=user.email, rule_key=key, reason=body.reason, **changes))
    if body.log_evidence:
        await _done(engine.record_evidence(db, firm, user.role, by=user.email, rule_key=key, document=body.document,
                                           evidenced_on=body.evidenced_on, note=body.note))
    return await _wsp_out(db, firm, user.role, key)


# ── Summary (feeds L200-7 §10's metric catalog) ──────────────────────────────────

@router.get("/summary")
async def program_summary(user: User = ProgramDep, firm: Firm = Depends(current_firm),
                           db: AsyncSession = Depends(get_db)):
    return {
        "conflicts": await engine.conflicts_summary(db, firm_id=firm.id),
        "evidence_coverage": await engine.evidence_coverage(db, firm_id=firm.id, role=user.role),
    }
