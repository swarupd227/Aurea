"""The product shelf. Reading is for staff. The research team and the portfolio team decide on a product; an
adviser, paraplanner or operations records a client's standing; the research team or a branch leader turns on
"approved products only". The agent-facing tools are the same actions behind a confirmation card.
"""
from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import shelf
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/shelf", tags=["shelf"])
ReaderDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                                  UserRole.OPERATIONS, UserRole.BRANCH_LEADER, UserRole.RESEARCH_CIO))
DECIDERS = (UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM)
SWITCHERS = (UserRole.RESEARCH_CIO, UserRole.BRANCH_LEADER)


class DecisionIn(BaseModel):
    symbol: str
    status: str
    rationale: str = ""
    document: str = ""
    next_review_on: date | None = None
    minimum_class: str | None = None
    family: str | None = None
    share_class: str | None = None
    expense_ratio_pct: float | None = None
    diversified: bool | None = None
    category: str | None = None


class EnforceIn(BaseModel):
    on: bool


@router.get("")
async def read_shelf(user: User = ReaderDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    return {**await shelf.for_firm(session, firm.id), "can_decide": user.role in DECIDERS, "can_switch": user.role in SWITCHERS}


@router.get("/products/{symbol}")
async def read_product(symbol: str, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                       session: AsyncSession = Depends(get_db)) -> dict:
    """One product: its target market, whether it may be offered, and who it fits. An adviser reads their own
    clients, as `read_product_fit` does; only compliance learns how many were left off for monitoring."""
    from app.aurea_core import product_distribution as pd, product_file, product_fit

    try:
        inst = await pd.instrument(session, firm.id, symbol)
    except pd.DistributionError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    state = await pd.offerable(session, firm, inst)
    signed = state["signoff"]
    role = UserRole(user.role)
    fit = await product_fit.for_book(session, firm, inst, adviser_id=user.id if role == UserRole.ADVISER else None)
    if role != UserRole.COMPLIANCE:
        fit.pop("withheld", None)
        fit["counts"].pop("withheld", None)
    fit["scope"] = "your clients" if role == UserRole.ADVISER else "the firm"
    return {"target": {"symbol": inst.symbol, "product": inst.name, "asset_class": str(inst.asset_class),
                       "target_market": pd.tm_view(state["target_market"]), "offerable": state["offerable"], "why_not": state["why_not"],
                       "shelf_status": state["decision"].status if state["decision"] else None,
                       "signoff": {"by": signed.decided_by, "on": signed.decided_on.isoformat(), "reason": signed.reason} if signed else None},
            "fit": fit, "approval": state["approval"],
            # The product's whole file (B-551): read-only, from the records other modules keep.
            "file": await product_file.reading(session, firm, inst, role=role, user=user)}


@router.get("/schemes/{symbol}")
async def read_scheme(symbol: str, user: User = ReaderDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    """A product's recorded scheme facts, as the tool `read_scheme` reads them (B-426). `scheme` is false for a
    product that is not an Indian mutual fund scheme."""
    from app.aurea_core import scheme_facts

    if not scheme_facts.applies(firm):
        return {"scheme": False}
    try:
        inst = await scheme_facts.find(session, firm_id=firm.id, ref=symbol)
    except scheme_facts.SchemeError:
        return {"scheme": False}
    return {"scheme": True, "view": await scheme_facts.view(session, firm, inst)}


@router.post("/decisions")
async def record_decision(body: DecisionIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    if user.role not in DECIDERS:
        raise HTTPException(status_code=403, detail="The research or portfolio team decides on a product.")
    try:
        await shelf.record_decision(session, firm.id, by=user.email, role=user.role, symbol=body.symbol, status=body.status, rationale=body.rationale,
                                    document=body.document, next_review_on=body.next_review_on, minimum_class=body.minimum_class, family=body.family,
                                    share_class=body.share_class, expense_ratio=body.expense_ratio_pct / 100 if body.expense_ratio_pct is not None else None,
                                    is_diversified=body.diversified, category=body.category)
    except shelf.ShelfError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return await shelf.for_firm(session, firm.id)


@router.post("/enforcement")
async def set_enforcement(body: EnforceIn, user: User = ReaderDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    if user.role not in SWITCHERS:
        raise HTTPException(status_code=403, detail="The research team or a branch leader sets this.")
    try:
        return await shelf.set_enforcement(session, firm.id, on=body.on, by=user.email)
    except shelf.ShelfError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
