"""What each agent is worth, on record (B-593).

    python -m tests.verify_agent_value

Pure, then on the demo firm from seed/run.py in a throwaway SQLite file:
  - each proposal lands in one place: open, approved, modified, carried out by a person or on its own, refused, rolled
    back, expired; the shares are of what a person decided;
  - hours reclaimed count a proposal a person decided and nothing else (not open, expired or self-executed), at the
    platform's fixed minutes, and say they are an assumption;
  - raise-to-decision hours are the median and the slowest tenth over what a person decided;
  - the period is the firm's days, a proposal before it is left out, and a period outside 7 to 730 days is refused;
  - beside each agent stand its tier as configured and as the licence caps it, per mandate type, and whether it is paused;
  - reading changes no tier and writes nothing; only compliance, a branch leader or the administrator reads;
  - the conversation's read says the hours are an assumption.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid
from datetime import timedelta

_DB = os.path.join(tempfile.mkdtemp(prefix="aurea_av_"), "v.db")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///" + _DB.replace("\\", "/")

import sqlalchemy.ext.asyncio as sa_async  # noqa: E402

_real_engine = sa_async.create_async_engine


def _engine(url, **kw):
    if str(url).startswith("sqlite"):
        for k in ("pool_size", "max_overflow", "pool_pre_ping"):
            kw.pop(k, None)
    return _real_engine(url, **kw)


sa_async.create_async_engine = _engine

from sqlalchemy import func, select  # noqa: E402

import app.models  # noqa: F401,E402
from app.atlas.history import MINUTES_PER_ITEM  # noqa: E402
from app.aurea_core import agent_value, firm_time  # noqa: E402
from app.core.db import Base, SessionLocal, engine, utcnow  # noqa: E402
from app.core.tools import TOOLS, ToolChangeState  # noqa: E402
from app.llm.executors import ExecutorError, ToolExecutors  # noqa: E402
from app.models.enums import AgentKey, AutonomyTier, MandateType, RecommendationStatus as S, UserRole  # noqa: E402
from app.models.governance import AgentRun, AutonomyChange, Recommendation  # noqa: E402
from app.models.identity import User  # noqa: E402
from app.models.tenant import AgentConfig, AutonomyPolicy, Firm  # noqa: E402

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, words: str) -> None:
    try:
        await coro
        check(label, "allowed", "refused")
    except (agent_value.AgentValueError, ExecutorError) as exc:
        ok = words in str(exc)
        check(label, ok if ok else str(exc), True)


def rec(status, *, person=True, hours=None, at=None, **kw) -> Recommendation:
    now = at or utcnow()
    return Recommendation(status=status, decided_by=uuid.uuid4() if person and status != S.PROPOSED else None, created_at=now,
                          decided_at=now + timedelta(hours=hours) if hours is not None else None, title="t", **kw)


def pure() -> None:
    print("\n=== Each proposal lands in one place ===")
    recs = [rec(S.PROPOSED), rec(S.APPROVED, hours=2), rec(S.MODIFIED, hours=4), rec(S.EXECUTED, hours=6), rec(S.EXECUTED, person=False),
            rec(S.DISMISSED, hours=8), rec(S.ROLLED_BACK, hours=10), rec(S.EXPIRED, person=False)]
    f = agent_value.figures(recs)
    check("the counts", f["by_status"], {"open": 1, "approved": 1, "modified": 1, "executed_by_person": 1, "executed_alone": 1,
                                         "refused": 1, "rolled_back": 1, "expired": 1})
    check("decided by a person: approved, modified, carried out, refused, rolled back", f["decided_by_person"], 5)
    check("hours count only those, at the fixed minutes", f["hours_reclaimed"], round(5 * MINUTES_PER_ITEM / 60, 1))
    check("shares are of what a person decided", f["shares"], {"approved": 0.6, "modified": 0.2, "refused": 0.2, "rolled_back": 0.2})
    check("raise to decision: median and slowest tenth", (f["decision_hours"]["median"], f["decision_hours"]["slowest_tenth"], f["decision_hours"]["over"]),
          (6.0, 10.0, 5))
    none = agent_value.figures([rec(S.PROPOSED), rec(S.EXECUTED, person=False)])
    check("nothing decided: no shares, no hours, no wait", (none["shares"]["approved"], none["hours_reclaimed"], none["decision_hours"]["median"]), (None, 0.0, None))


async def main() -> int:
    pure()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    from seed import run as seed_run
    await seed_run.seed()
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).order_by(Firm.created_at))).scalars().first()
        users = (await s.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True)))).scalars().all()
        comp = next(u for u in users if UserRole(u.role) == UserRole.COMPLIANCE)
        adviser = next(u for u in users if UserRole(u.role) == UserRole.ADVISER)
        used = {str(k) for (k,) in (await s.execute(select(Recommendation.agent_key).where(Recommendation.firm_id == firm.id).distinct())).all()}
        key = next(k.value for k in AgentKey if k.value not in used)
        run = AgentRun(firm_id=firm.id, agent_key=key, status="completed", tier=AutonomyTier.TIER_1, trigger="test")
        s.add(run)
        await s.flush()
        now = utcnow()
        add = lambda status, **kw: s.add(rec(status, run_id=run.id, firm_id=firm.id, agent_key=key, tier=AutonomyTier.TIER_1, summary="s", **kw))
        add(S.APPROVED, hours=3, at=now - timedelta(days=5))
        add(S.DISMISSED, hours=1, at=now - timedelta(days=20))
        add(S.PROPOSED, at=now - timedelta(days=2))
        add(S.APPROVED, hours=1, at=now - timedelta(days=200))          # before a 90-day period
        await s.flush()

        print("\n=== The period and the agent ===")
        out = await agent_value.for_firm(s, firm, agent_key=key)
        a = out["agents"][0]
        check("one agent asked for, one row", (len(out["agents"]), a["agent_key"]), (1, key))
        check("the last 90 days on the firm's clock", (out["period"]["days"], out["period"]["to"]), (90, firm_time.today(firm).isoformat()))
        check("a proposal before the period is left out", (a["raised"], a["by_status"]["approved"], a["by_status"]["refused"], a["by_status"]["open"]), (3, 1, 1, 1))
        check("hours for the two a person decided", a["hours_reclaimed"], round(2 * MINUTES_PER_ITEM / 60, 1))
        check("the evidence is the proposals counted, newest first", [e["bucket"] for e in a["evidence"]], ["open", "approved", "refused"])
        longer = await agent_value.for_firm(s, firm, agent_key=key, days=365)
        check("a longer period takes it in", longer["agents"][0]["raised"], 4)
        await refused("a period under 7 days is refused", agent_value.for_firm(s, firm, days=3), "7 to 730")
        await refused("a period that is not a number is refused", agent_value.for_firm(s, firm, days="soon"), "number of days")
        check("the hours say they are an assumption", out["hours_basis"].startswith("an assumption"), True)
        whole = await agent_value.for_firm(s, firm)
        check("every agent with a proposal or a setting is listed", {key} <= {r["agent_key"] for r in whole["agents"]}, True)
        check("totals are the firm's", whole["totals"]["raised"], sum(r["raised"] for r in whole["agents"]))

        print("\n=== Beside its tier, and nothing changes ===")
        s.add(AutonomyPolicy(firm_id=firm.id, agent_key=key, mandate_type=None, tier=AutonomyTier.TIER_2, guardrails={}, rationale="test"))
        s.add(AutonomyPolicy(firm_id=firm.id, agent_key=key, mandate_type=MandateType.DISCRETIONARY, tier=AutonomyTier.TIER_3, guardrails={}, rationale="test"))
        await s.flush()
        cfg_before = [(str(c.agent_key), str(c.default_tier), c.paused) for c in (await s.execute(select(AgentConfig).where(AgentConfig.firm_id == firm.id))).scalars().all()]
        changes_before = (await s.execute(select(func.count(AutonomyChange.id)))).scalar()
        out = await agent_value.for_firm(s, firm, agent_key=key)
        tier = out["agents"][0]["tier"]
        check("the configured tier, and as the licence caps it", (tier["configured"], tier["effective"]), ("tier_2", "tier_2"))
        # The seeded firm holds New Zealand's two licences since B-803, and neither reaches Tier 3.
        check("per mandate type where one is set, capped the same way", tier["by_mandate"],
              [{"mandate_type": "discretionary", "configured": "tier_3", "effective": "tier_2"}])
        cfg_after = [(str(c.agent_key), str(c.default_tier), c.paused) for c in (await s.execute(select(AgentConfig).where(AgentConfig.firm_id == firm.id))).scalars().all()]
        check("reading changes no tier and pauses nothing", cfg_after, cfg_before)
        check("and records no autonomy change", (await s.execute(select(func.count(AutonomyChange.id)))).scalar(), changes_before)

        print("\n=== Who reads, and the conversation ===")
        await refused("an adviser does not read", _reader(adviser.role), "compliance, a branch leader or the administrator")
        await refused("a client does not read", _client(), "compliance")
        ex = ToolExecutors(s, comp.id, comp.role, firm.id)
        msg = (await ex.read_agent_value({"agent_key": key}))["message"]
        check("Astra says the hours are an assumption and the tier is a person's", ("an assumption" in msg, "person's decision" in msg), (True, True))
        check("a read, no Confirm card", TOOLS["read_agent_value"].change_state, ToolChangeState.NO)
        await refused("the tool refuses an adviser", ToolExecutors(s, adviser.id, adviser.role, firm.id).read_agent_value({}), "compliance")

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


async def _reader(role):
    agent_value.check_reader(role)


async def _client():
    agent_value.check_reader(UserRole.CLIENT)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
