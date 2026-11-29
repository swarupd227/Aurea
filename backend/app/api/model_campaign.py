"""Model-change campaigns (B-437), read for the Models page's Campaigns tab, with a campaign's impact before it opens and
its close report (B-480). Reads only: a campaign is opened and closed through the conversation's tools, behind their
Confirm cards. A client reads none of it, and an adviser reads their own households.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_firm
from app.aurea_core import campaign_report, model_campaign
from app.core.db import get_db
from app.core.security import UserRole, require_roles
from app.models.identity import User
from app.models.tenant import Firm

router = APIRouter(prefix="/api/model-campaigns", tags=["model-campaigns"])
ReaderDep = Depends(require_roles(UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                                  UserRole.BRANCH_LEADER))


@router.get("")
async def overview(user: User = ReaderDep, firm: Firm = Depends(current_firm), session: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await model_campaign.overview(session, firm, role=user.role, user_id=user.id)
    except model_campaign.NotAllowed as exc:
        raise HTTPException(status_code=403, detail=str(exc))


@router.get("/impact")
async def impact(model: str, minimum_trade: str | None = None, user: User = ReaderDep, firm: Firm = Depends(current_firm),
                 session: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await campaign_report.impact(session, firm, role=user.role, user_id=user.id, model=model,
                                            minimum_trade=minimum_trade)
    except model_campaign.NotAllowed as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except model_campaign.CampaignError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/{campaign_id}")
async def read(campaign_id: uuid.UUID, user: User = ReaderDep, firm: Firm = Depends(current_firm),
               session: AsyncSession = Depends(get_db)) -> dict:
    try:
        campaign = await model_campaign.find(session, firm, campaign=campaign_id)
        return await model_campaign.view(session, firm, campaign, role=user.role, user_id=user.id)
    except model_campaign.NotAllowed as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except model_campaign.CampaignError:
        raise HTTPException(status_code=404, detail="Campaign not found.")
