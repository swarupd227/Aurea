"""What each agent is worth, on record (B-593, the 2035 outlook).

Per agent over a period on the firm's clock (the last 90 days unless asked otherwise), from its proposals alone:

  - raised: proposals it raised in the period, and where each stands now: open, approved, modified, carried out by a
    person, carried out on its own (a Tier 3 run inside its guardrails), refused (dismissed), rolled back, expired;
  - the shares of what a person decided that they approved, modified, refused or later rolled back;
  - time from raise to decision, the median and the slowest tenth, over proposals a person decided;
  - hours reclaimed at the platform's fixed minutes per decided proposal (`atlas.history.MINUTES_PER_ITEM`), counting a
    proposal a person decided and nothing else: a run, an open proposal, an expired one or one an agent carried out on
    its own saved nobody that preparation. The figure is an assumption and says so;
  - the evidence: the proposals counted, newest first, each with its status and dates;
  - beside it, the agent's tier as configured and as the licence caps it, per mandate type where one is set, and
    whether it is paused.

For supervision and the administrator, to keep or narrow an agent's autonomy. It changes no tier, pauses nothing and
ranks nothing: an agent that raises little may be the one that should.
"""
from __future__ import annotations

import statistics
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.atlas.history import MINUTES_PER_ITEM
from app.aurea_core import firm_time, licences
from app.models.enums import AutonomyTier, RecommendationStatus as S, UserRole
from app.models.governance import Recommendation
from app.models.tenant import AgentConfig, AutonomyPolicy, Firm

READERS = frozenset({UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.ADMIN})
DEFAULT_DAYS = 90
EVIDENCE = 10
HOURS_BASIS = (f"an assumption, not a measurement: {MINUTES_PER_ITEM} minutes of preparation per proposal a person decided; "
               "runs, open, expired and self-executed proposals count for nothing")
DECIDES = "nothing: it lays out the record; keeping or narrowing an agent's tier is a person's decision, made on its own control"


class AgentValueError(Exception):
    """A read that cannot be made, in words a person can act on."""


def check_reader(role: Any) -> None:
    try:
        if UserRole(role) in READERS:
            return
    except ValueError:
        pass
    raise AgentValueError("What each agent is worth is read by compliance, a branch leader or the administrator.")


def _start(firm: Firm, days: int, now: datetime | None = None) -> tuple[date, datetime]:
    today = firm_time.today(firm, now)
    first = today - timedelta(days=days - 1)
    return first, datetime(first.year, first.month, first.day, tzinfo=firm_time.zone(firm)).astimezone(timezone.utc)


def _aware(t: datetime | None) -> datetime | None:
    if t is None:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _bucket(r: Recommendation) -> str:
    st = S(r.status)
    if st == S.EXECUTED:
        return "executed_by_person" if r.decided_by else "executed_alone"
    return {S.PROPOSED: "open", S.APPROVED: "approved", S.MODIFIED: "modified", S.DISMISSED: "refused",
            S.ROLLED_BACK: "rolled_back", S.EXPIRED: "expired"}[st]


def decided_by_person(r: Recommendation) -> bool:
    return bool(r.decided_by) and S(r.status) in (S.APPROVED, S.MODIFIED, S.DISMISSED, S.EXECUTED, S.ROLLED_BACK)


def figures(recs: list[Recommendation]) -> dict:
    """One agent's figures from its proposals. Pure."""
    counts = {k: 0 for k in ("open", "approved", "modified", "executed_by_person", "executed_alone", "refused", "rolled_back", "expired")}
    for r in recs:
        counts[_bucket(r)] += 1
    decided = [r for r in recs if decided_by_person(r)]
    n = len(decided)
    waits = sorted(((_aware(r.decided_at) - _aware(r.created_at)).total_seconds() / 3600 for r in decided if r.decided_at and r.created_at))
    share = (lambda k: round(k / n, 3) if n else None)
    accepted = counts["approved"] + counts["modified"] + counts["executed_by_person"]
    return {"raised": len(recs), "by_status": counts, "decided_by_person": n,
            "shares": {"approved": share(accepted), "modified": share(counts["modified"]), "refused": share(counts["refused"]),
                       "rolled_back": share(counts["rolled_back"])},
            "decision_hours": {"median": round(statistics.median(waits), 1) if waits else None,
                               "slowest_tenth": round(waits[min(len(waits) - 1, int(len(waits) * 0.9))], 1) if waits else None,
                               "over": len(waits)},
            "hours_reclaimed": round(n * MINUTES_PER_ITEM / 60, 1)}


async def _tiers(session: AsyncSession, firm: Firm) -> dict[str, dict]:
    configs = (await session.execute(select(AgentConfig).where(AgentConfig.firm_id == firm.id))).scalars().all()
    policies = (await session.execute(select(AutonomyPolicy).where(AutonomyPolicy.firm_id == firm.id))).scalars().all()
    out: dict[str, dict] = {}
    for c in configs:
        tier = c.default_tier or AutonomyTier.TIER_1
        out[str(c.agent_key)] = {"configured": str(tier), "effective": str(licences.cap(firm, tier)), "paused": bool(c.paused), "by_mandate": []}
    for p in policies:
        row = out.setdefault(str(p.agent_key), {"configured": str(AutonomyTier.TIER_1), "effective": str(licences.cap(firm, AutonomyTier.TIER_1)),
                                                "paused": False, "by_mandate": []})
        if p.mandate_type is None:
            row["configured"], row["effective"] = str(p.tier), str(licences.cap(firm, p.tier))
        else:
            row["by_mandate"].append({"mandate_type": str(p.mandate_type), "configured": str(p.tier), "effective": str(licences.cap(firm, p.tier))})
    return out


def _name(agent_key: str) -> str:
    from app.aurea_core.autonomy import _name as name

    return name(agent_key)


async def for_firm(session: AsyncSession, firm: Firm, *, days: Any = None, agent_key: Any = None, now: datetime | None = None) -> dict:
    try:
        span = int(days) if days not in (None, "") else DEFAULT_DAYS
    except (TypeError, ValueError):
        raise AgentValueError("Give the period as a number of days.")
    if not 7 <= span <= 730:
        raise AgentValueError("Give the period as 7 to 730 days.")
    first, since = _start(firm, span, now)
    q = select(Recommendation).where(Recommendation.firm_id == firm.id, Recommendation.created_at >= since)
    if agent_key:
        q = q.where(Recommendation.agent_key == str(agent_key))
    recs = (await session.execute(q.order_by(Recommendation.created_at.desc()))).scalars().all()
    by: dict[str, list[Recommendation]] = {}
    for r in recs:
        by.setdefault(str(r.agent_key), []).append(r)
    tiers = await _tiers(session, firm)
    keys = sorted(set(by) | (set() if agent_key else set(tiers)) | ({str(agent_key)} if agent_key else set()), key=_name)
    rows = []
    for k in keys:
        mine = by.get(k, [])
        rows.append({"agent_key": k, "agent": _name(k), **figures(mine),
                     "tier": tiers.get(k, {"configured": None, "effective": None, "paused": False, "by_mandate": []}),
                     "evidence": [{"id": str(r.id), "title": r.title, "status": str(r.status), "bucket": _bucket(r),
                                   "raised_on": firm_time.today(firm, _aware(r.created_at)).isoformat() if r.created_at else None,
                                   "decided_on": firm_time.today(firm, _aware(r.decided_at)).isoformat() if r.decided_at else None,
                                   "subject": r.subject_label} for r in mine[:EVIDENCE]]})
    total = figures(list(recs))
    return {"period": {"from": first.isoformat(), "to": firm_time.today(firm, now).isoformat(), "days": span},
            "agents": rows, "totals": {"raised": total["raised"], "decided_by_person": total["decided_by_person"],
                                       "hours_reclaimed": total["hours_reclaimed"], "executed_alone": total["by_status"]["executed_alone"]},
            "hours_basis": HOURS_BASIS, "decides": DECIDES, "licence_ceiling": str(licences.ceiling(firm)) if licences.ceiling(firm) else None}
