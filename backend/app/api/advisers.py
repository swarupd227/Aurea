"""Whose client each household is, and the day at the top of the cockpit. Assigning goes through the conversation's
tool, behind a Confirm card, with its reason.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import advisers
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/advisers", tags=["advisers"])
STAFF = (UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.RESEARCH_CIO, UserRole.COMPLIANCE,
         UserRole.OPERATIONS, UserRole.BRANCH_LEADER, UserRole.ADMIN)


@router.get("")
async def read(user: User = Depends(require_roles(*STAFF)), firm: Firm = Depends(current_firm),
               session: AsyncSession = Depends(get_db)) -> dict:
    return await advisers.for_firm(session, firm.id)


@router.get("/households/{household_id}/team")
async def household_team(household_id: uuid.UUID, user: User = Depends(require_roles(*STAFF)), firm: Firm = Depends(current_firm),
                         session: AsyncSession = Depends(get_db)) -> dict:
    """A household's lead and advice team (B-586). Changing it is the change_household_team tool and its Confirm card."""
    from fastapi import HTTPException

    from app.aurea_core import teams

    try:
        return await teams.of_household(session, firm.id, household_id)
    except teams.TeamError as exc:
        raise HTTPException(404, str(exc))


@router.get("/{adviser_id}/succession")
async def succession_plan(adviser_id: uuid.UUID, user: User = Depends(require_roles(*STAFF)), firm: Firm = Depends(current_firm),
                          session: AsyncSession = Depends(get_db)) -> dict:
    """An adviser's book laid out for succession (B-587). Each hand-over is assign_adviser and its Confirm card."""
    from fastapi import HTTPException

    from app.aurea_core import succession

    try:
        return succession.for_reader(await succession.for_adviser(session, firm.id, str(adviser_id)), user)
    except succession.SuccessionError as exc:
        raise HTTPException(403 if "is read by" in str(exc) else 404, str(exc))


@router.get("/households/{household_id}/private-markets")
async def private_markets_route(household_id: uuid.UUID, user: User = Depends(require_roles(*STAFF)), firm: Firm = Depends(current_firm),
                                session: AsyncSession = Depends(get_db)) -> dict:
    """A household's private fund commitments and their pacing (B-590). Recording is the conversation's tools behind Confirm cards."""
    from fastapi import HTTPException

    from app.aurea_core import private_markets

    try:
        private_markets.check_reader(user.role)
    except private_markets.PrivateMarketsError as exc:
        raise HTTPException(403, str(exc))
    out = await private_markets.for_household(session, household_id, firm_id=firm.id)
    if out is None:
        raise HTTPException(404, "Household not found.")
    return out


@router.get("/households/{household_id}/family-office")
async def family_office_route(household_id: uuid.UUID, user: User = Depends(require_roles(*STAFF)), firm: Firm = Depends(current_firm),
                              session: AsyncSession = Depends(get_db)) -> dict:
    """A household's family council and family-office coverage (B-592). Recording is the conversation's tools behind Confirm cards."""
    from fastapi import HTTPException

    from app.aurea_core import family_office

    try:
        family_office.check_reader(user.role)
    except family_office.FamilyOfficeError as exc:
        raise HTTPException(403, str(exc))
    out = await family_office.for_household(session, household_id, firm_id=firm.id)
    if out is None:
        raise HTTPException(404, "Household not found.")
    return out


@router.get("/life-signals")
async def life_signals_route(household: uuid.UUID | None = None, user: User = Depends(require_roles(*STAFF)), firm: Firm = Depends(current_firm),
                             session: AsyncSession = Depends(get_db)) -> dict:
    """Facts on file that may be a life event (B-589). Dismissing one is dismiss_life_signal and its Confirm card."""
    from fastapi import HTTPException

    from app.aurea_core import life_signals

    try:
        return await life_signals.for_reader(session, firm, user, household)
    except life_signals.LifeSignalError as exc:
        raise HTTPException(404 if "not found" in str(exc) else 403, str(exc))


@router.get("/capacity")
async def capacity(user: User = Depends(require_roles(*STAFF)), firm: Firm = Depends(current_firm),
                   session: AsyncSession = Depends(get_db)) -> dict:
    """Adviser capacity against the firm's stated number (B-588). Setting it is set_adviser_capacity and its Confirm card."""
    from fastapi import HTTPException

    from app.aurea_core import adviser_capacity

    try:
        return adviser_capacity.for_reader(await adviser_capacity.for_firm(session, firm.id), user)
    except adviser_capacity.CapacityError as exc:
        raise HTTPException(403, str(exc))


@router.get("/my-day")
async def my_day(user: User = Depends(require_roles(*STAFF)), firm: Firm = Depends(current_firm),
                 session: AsyncSession = Depends(get_db)) -> dict:
    return await advisers.day(session, firm, user)
