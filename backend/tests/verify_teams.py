"""A household's advice team (B-586).

    python -m tests.verify_teams

On the demo firm from seed/run.py in a throwaway SQLite file:
  - the lead is the adviser on record and is not changed here; adding them, or "adviser", is refused;
  - a member is added in a role from a date with a reason, on the audit log; the same role twice, a specialist with nothing
    covered, a date ahead, no reason and a client are refused;
  - only the household's own lead adviser, operations, a branch leader or an administrator changes it;
  - ending keeps the member on file with when and why; the adviser on record is untouched throughout;
  - a task to a role goes to who holds it; two in one role are named, none is refused;
  - the cockpit lists households served on a team and counts nothing new; it counts unassigned households rightly;
  - the tools: a read, and a change behind a Confirm card whose preview names what changes.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid

_DB = os.path.join(tempfile.mkdtemp(prefix="aurea_team_"), "t.db")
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
from app.aurea_core import advisers, firm_time, teams  # noqa: E402
from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.core.tools import TOOLS, ToolChangeState  # noqa: E402
from app.llm.executors import ExecutorError, ToolExecutors  # noqa: E402
from app.models.enums import UserRole  # noqa: E402
from app.models.graph import Household, RelationshipEdge  # noqa: E402
from app.models.identity import AuditEvent, User  # noqa: E402
from app.models.tenant import Firm  # noqa: E402

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, words: str) -> None:
    try:
        await coro
        check(label, "allowed", "refused")
    except (teams.TeamError, ExecutorError) as exc:
        check(label, words.lower() in str(exc).lower(), True)


async def main() -> int:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    from seed import run as seed_run
    await seed_run.seed()
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).order_by(Firm.created_at))).scalars().first()
        today = firm_time.today(firm)
        users = (await s.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True)))).scalars().all()
        by_role = {}
        for u in users:
            by_role.setdefault(UserRole(u.role), []).append(u)
        held = await advisers.of_households(s, firm.id)
        hh = next(h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.left_on.is_(None))
                                              .order_by(Household.name))).scalars().all() if h.id in held)
        lead = await s.get(User, held[hh.id])
        other_adviser = next((u for u in by_role[UserRole.ADVISER] if u.id != lead.id), None)
        para = by_role[UserRole.PARAPLANNER][0]
        ops = by_role[UserRole.OPERATIONS][0]
        compliance = by_role[UserRole.COMPLIANCE][0]
        client = (by_role.get(UserRole.CLIENT) or [None])[0]
        edges_before = (await s.execute(select(func.count(RelationshipEdge.id)).where(RelationshipEdge.kind == "adviser"))).scalar()

        def prep(actor, **kw):
            base = {"household_id": hh.id, "action": "add", "member": para.full_name, "role": "paraplanner", "reason": "Joined the book"}
            return teams.prepare_change(s, firm.id, actor=actor, today=today, **{**base, **kw})

        print("\n=== Refused ===")
        await refused("no reason", prep(lead, reason=" "), "reason")
        await refused("compliance may not change a team", prep(compliance), "lead adviser")
        if other_adviser:
            await refused("another adviser may not change this household's team", prep(other_adviser), "lead adviser")
        await refused("the lead is not added as a member", prep(lead, member=lead.full_name, role="co_adviser"), "already leads")
        await refused("'adviser' is changed by assign_adviser", prep(lead, role="lead adviser"), "assign_adviser")
        await refused("an unknown role", prep(lead, role="driver"), "not a team role")
        await refused("a specialist with nothing covered", prep(lead, role="specialist"), "specialist covers")
        await refused("a date ahead", prep(lead, since=(today.replace(year=today.year + 1)).isoformat()), "today or earlier")
        if client:
            await refused("a client is not on a team", prep(lead, member=client.full_name), "staff")

        print("\n=== Added ===")
        team = await teams.change(s, firm.id, actor=lead, household_id=hh.id, action="add", member=para.full_name, role="paraplanner",
                                  reason="Joined the book", since=None)
        m = team["members"][0]
        check("on the team as paraplanner from today, with the reason and who recorded it",
              (m["name"], m["role"], m["since"], m["reason"], m["recorded_by"]), (para.full_name, "paraplanner", today.isoformat(), "Joined the book", lead.full_name))
        check("the lead stays the adviser on record", team["lead"]["name"], lead.full_name)
        await refused("the same role twice", prep(lead), "already on")
        await teams.change(s, firm.id, actor=ops, household_id=hh.id, action="add", member=ops.full_name, role="service_associate",
                           reason="Service desk", since=None)
        await teams.change(s, firm.id, actor=ops, household_id=hh.id, action="add", member=compliance.full_name, role="specialist",
                           specialty="estate", reason="Estate questions", since=None)
        audits = (await s.execute(select(func.count(AuditEvent.id)).where(AuditEvent.event_type == "client.team_changed"))).scalar()
        check("each change on the audit log", audits, 3)

        print("\n=== A task to a role ===")
        check("the paraplanner role goes to its holder", (await teams.holder(s, firm.id, hh.id, "paraplanner")).id, para.id)
        check("'adviser' goes to the lead", (await teams.holder(s, firm.id, hh.id, "adviser")).id, lead.id)
        await refused("no co-adviser on record is refused", teams.holder(s, firm.id, hh.id, "co_adviser"), "no co adviser")
        await teams.change(s, firm.id, actor=lead, household_id=hh.id, action="add", member=ops.full_name, role="paraplanner",
                           reason="Cover", since=None)
        await refused("two paraplanners are named, never chosen between", teams.holder(s, firm.id, hh.id, "paraplanner"), "name one")

        print("\n=== Ended ===")
        await refused("ending someone in two roles needs the role", teams.change(s, firm.id, actor=lead, household_id=hh.id, action="end",
                                                                                member=ops.full_name, reason="Moved on"), "say which")
        team = await teams.change(s, firm.id, actor=lead, household_id=hh.id, action="end", member=ops.full_name, role="paraplanner",
                                  reason="Cover ended")
        check("ended stays on file with when and why", [(e["name"], e["role"], e["ended_on"], e["end_reason"]) for e in team["ended"]],
              [(ops.full_name, "paraplanner", today.isoformat(), "Cover ended")])
        check("and the paraplanner role has one holder again", (await teams.holder(s, firm.id, hh.id, "paraplanner")).id, para.id)
        await refused("ending someone not on it", teams.change(s, firm.id, actor=lead, household_id=hh.id, action="end",
                                                              member=lead.full_name, reason="x"), "not on")
        check("no adviser edge was touched", (await s.execute(select(func.count(RelationshipEdge.id)).where(RelationshipEdge.kind == "adviser"))).scalar(),
              edges_before)
        check("the adviser on record is unchanged", (await advisers.of_households(s, firm.id))[hh.id], lead.id)

        print("\n=== The cockpit ===")
        day = await advisers.day(s, firm, para)
        check("the paraplanner's day lists the household served on a team", [(t["household"], t["role"]) for t in day["team"]["items"]],
              [(hh.name, "paraplanner")])
        lead_day = await advisers.day(s, firm, lead)
        check("the lead's book is not changed by the team", lead_day["households"], sum(1 for v in held.values() if v == lead.id))
        active = set((await s.execute(select(Household.id).where(Household.firm_id == firm.id, Household.left_on.is_(None)))).scalars().all())
        check("unassigned counts households with no adviser, not every household", lead_day["unassigned"],
              len(active - set(held)))
        check("served_by leaves out the lead role", await teams.served_by(s, firm.id, lead.id), [])

        print("\n=== The conversation ===")
        check("read is a read; change waits for a Confirm card", (TOOLS["read_household_team"].change_state, TOOLS["change_household_team"].change_state),
              (ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION))
        check("no client holds either", any(UserRole.CLIENT in TOOLS[k].roles_required for k in ("read_household_team", "change_household_team")), False)
        ex = ToolExecutors(s, lead.id, lead.role, firm.id)
        read = await ex.read_household_team({"household_id": str(hh.id)})
        check("Astra names the lead and the team", (lead.full_name in read["message"], para.full_name in read["message"]), (True, True))
        before = (await s.execute(select(func.count(RelationshipEdge.id)).where(RelationshipEdge.kind == "team"))).scalar()
        preview = dict(await ex._team_preview({"household_id": str(hh.id), "action": "add", "member": ops.full_name, "role": "co_adviser",
                                               "reason": "Shared book"}))
        check("the Confirm card names the change and that the lead is unchanged", (preview["Add"], preview["Role"], preview["Lead adviser"]),
              (ops.full_name, "co adviser", "Unchanged"))
        check("a preview writes nothing", (await s.execute(select(func.count(RelationshipEdge.id)).where(RelationshipEdge.kind == "team"))).scalar(), before)
        task = await ex.create_task({"title": "Send the paperwork", "household_id": str(hh.id), "assignee_role": "paraplanner"})
        check("create_task to a role goes to its holder", task["tasks"][0]["assigned_to_name"], para.full_name)
        try:
            await ex.create_task({"title": "Something", "assignee_role": "paraplanner"})
            check("a role with no client is refused", "allowed", "refused")
        except ExecutorError as exc:
            check("a role with no client is refused", "client" in str(exc), True)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
