""""Show me" for the client (B-591): what a decision on their book rested on, and who at the firm opened their file.

What a decision rested on. A proposal that moved money on the client's book (`decision_rights.BOOK_MOVING_AGENTS`) and was
decided reaches the client as fixed fields read off it, never its text: the day it was proposed and the day it was decided,
what became of it, the orders as placed (the changed set where it was changed), each asset class's weight before and the
target, and the model version it was worked to. Not the agent's reasoning, its evidence or confidence, the decision note,
or who proposed, decided or recorded anything. A rebalance runs on holdings and prices, not the planning assumptions, and
says so. A report's own basis is already on the report (`report_basis`, B-499), so it is not repeated here.

Who opened the file. A person on the firm's staff reading the household, on its page or in the conversation, is recorded
once per role, day and place (`record`): agents running on a schedule are not people opening a file, and are not counted.
The client sees the role and the day only when compliance switches `client_access_log` on (off by default), and the log
says the day it starts, because nothing before then was recorded.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.aurea_core.billing import _mandate_households
from app.core import foundation
from app.core.decision_rights import BOOK_MOVING_AGENTS
from app.models.enums import RecommendationStatus, UserRole
from app.models.file_access import FileAccess
from app.models.governance import Recommendation
from app.models.graph import Mandate
from app.models.tenant import Firm

SETTING = "client_access_log"
SHOWN_DAYS = 90
DECIDED = {RecommendationStatus.APPROVED.value: "approved", RecommendationStatus.MODIFIED.value: "approved with changes",
           RecommendationStatus.EXECUTED.value: "carried out", RecommendationStatus.ROLLED_BACK.value: "reversed"}
ROLE_WORDS = {UserRole.ADVISER.value: "Adviser", UserRole.PARAPLANNER.value: "Paraplanner", UserRole.PORTFOLIO_TEAM.value: "Portfolio team",
              UserRole.RESEARCH_CIO.value: "Research", UserRole.COMPLIANCE.value: "Compliance", UserRole.OPERATIONS.value: "Operations",
              UserRole.BRANCH_LEADER.value: "Branch leader", UserRole.ADMIN.value: "Administrator"}
RESTED_ON = ["your holdings and their prices on the day it was proposed", "the model portfolio version named"]
NOT_SHOWN = "the reasoning behind a proposal and who worked on it stay with your adviser, who can talk you through them"


def on(firm: Firm | None) -> bool:
    return bool(foundation.policy(firm).get(SETTING)) if firm else False


def _status(rec: Recommendation) -> str:
    return rec.status.value if hasattr(rec.status, "value") else str(rec.status)


def decision_view(rec: Recommendation, firm: Firm | None) -> dict:
    """One decided proposal as its client reads it: fixed fields only. Pure."""
    placed = rec.modified_payload or rec.payload or {}
    base = rec.payload or {}
    orders = [{"side": o.get("side"), "symbol": o.get("symbol"), "name": o.get("name"), "quantity": o.get("quantity"),
               "est_value": o.get("est_value")} for o in placed.get("order_set") or []]
    current, target = base.get("current_weights") or {}, base.get("target_weights") or {}
    version = base.get("model_version") or {}
    return {"id": str(rec.id), "mandate": (base.get("mandate") or {}).get("name") or rec.subject_label,
            "proposed_on": firm_time.today(firm, rec.created_at).isoformat() if rec.created_at else None,
            "decided_on": firm_time.today(firm, rec.decided_at).isoformat() if rec.decided_at else None,
            "outcome": DECIDED[_status(rec)], "orders": orders, "currency": base.get("currency"),
            "weights": [{"asset_class": k, "before": current.get(k), "target": target.get(k)} for k in sorted(set(current) | set(target))],
            "model": {"name": version.get("model"), "version": version.get("version"), "label": version.get("label")} if version else None,
            "rested_on": RESTED_ON if version else RESTED_ON[:1], "assumptions": "not used: a rebalance works from holdings and prices"}


async def decisions(session: AsyncSession, firm: Firm, household_id: uuid.UUID, *, limit: int = 10) -> dict:
    """The decided book-moving proposals on this household's mandates, newest decision first."""
    mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()
    owners = await _mandate_households(session, firm.id, list(mandates))
    mine = [m.id for m in mandates if owners.get(m.id) == household_id]
    recs = (await session.execute(select(Recommendation).where(
        Recommendation.firm_id == firm.id, Recommendation.subject_type == "mandate", Recommendation.subject_id.in_(mine),
        Recommendation.agent_key.in_(list(BOOK_MOVING_AGENTS)), Recommendation.status.in_(list(DECIDED)),
    ).order_by(Recommendation.decided_at.desc()).limit(limit))).scalars().all() if mine else []
    return {"household_id": str(household_id), "decisions": [decision_view(r, firm) for r in recs], "not_shown": NOT_SHOWN}


async def record(session: AsyncSession, firm_id: uuid.UUID, household_id, *, role, user_id=None, surface: str) -> bool:
    """A person on staff read this household: once per role, day and place. A client, the platform owner or an agent's
    own run is not recorded. Never raises into the read it follows."""
    try:
        role_value = UserRole(role).value
        hid = uuid.UUID(str(household_id))
    except (TypeError, ValueError):
        return False
    if role_value not in ROLE_WORDS:
        return False
    try:
        async with session.begin_nested():
            firm = await session.get(Firm, firm_id)
            from app.models.graph import Household

            h = await session.get(Household, hid)
            if h is None or h.firm_id != firm_id:
                return False
            day = firm_time.today(firm)
            seen = (await session.execute(select(FileAccess.id).where(
                FileAccess.household_id == hid, FileAccess.role == role_value, FileAccess.on == day, FileAccess.surface == surface).limit(1))).first()
            if seen:
                return False
            session.add(FileAccess(firm_id=firm_id, household_id=hid, role=role_value, on=day, surface=surface, user_id=user_id))
        return True
    except Exception:  # pragma: no cover - a log is never a reason to fail the read
        return False


async def access_log(session: AsyncSession, firm: Firm, household_id: uuid.UUID) -> dict:
    """The roles that opened this household's file, by day, as the client reads it: nothing until compliance switches it on."""
    if not on(firm):
        return {"household_id": str(household_id), "on": False, "entries": [], "since": None, "shown_days": SHOWN_DAYS}
    today = firm_time.today(firm)
    first = (await session.execute(select(FileAccess.on).where(FileAccess.household_id == household_id).order_by(FileAccess.on).limit(1))).scalar()
    rows = (await session.execute(select(FileAccess).where(
        FileAccess.household_id == household_id, FileAccess.on >= today - timedelta(days=SHOWN_DAYS)).order_by(FileAccess.on.desc()))).scalars().all()
    merged: dict = {}
    for r in rows:
        key = (r.on, r.role)
        merged.setdefault(key, {"on": r.on.isoformat(), "role": ROLE_WORDS.get(r.role, "Staff"), "where": set()})["where"].add(
            "your page" if r.surface == "page" else "a conversation")
    entries = [{**e, "where": sorted(e["where"])} for e in merged.values()]
    return {"household_id": str(household_id), "on": True, "entries": entries, "since": first.isoformat() if first else None,
            "shown_days": SHOWN_DAYS, "recorded_from": "the day this log started; nothing before it was recorded"}
