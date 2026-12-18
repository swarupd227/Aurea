"""Adviser capacity (B-588).

    python -m tests.verify_adviser_capacity

By hand, then on the demo firm from seed/run.py in a throwaway SQLite file:
  - reviews owed run from the next due date through 31 December at the household's cadence, an overdue one included;
    no date owes nothing and is counted apart;
  - with no capacity stated every adviser is not assessed, and no default appears;
  - only the administrator states it, with a reason, on the audit log, within its range; then load, headroom and over
    are the arithmetic against it; clearing returns to not assessed;
  - leads, on-team, open and overdue tasks are what is on file; an adviser reads their own row; a paraplanner none;
  - succession shows headroom only when a capacity is stated; nothing is assigned;
  - the tools: a read, and the setting behind a Confirm card whose preview writes nothing.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from datetime import date, timedelta

_DB = os.path.join(tempfile.mkdtemp(prefix="aurea_cap_"), "c.db")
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
from app.aurea_core import adviser_capacity, advisers, firm_time, succession, tasks, teams  # noqa: E402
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


def by_hand() -> None:
    print("\n=== Reviews owed to the end of the year ===")
    today = date(2026, 3, 10)
    check("annual, due in June: one", adviser_capacity.owed_this_year("2026-06-01", 12, today), 1)
    check("quarterly, due in April: April, July, October", adviser_capacity.owed_this_year("2026-04-01", 3, today), 3)
    check("overdue since January, half-yearly: January and July", adviser_capacity.owed_this_year("2026-01-15", 6, today), 2)
    check("due next year: none", adviser_capacity.owed_this_year("2027-02-01", 12, today), 0)
    check("no date: none", adviser_capacity.owed_this_year(None, 12, today), 0)


async def seeded() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    from seed import run as seed_run
    await seed_run.seed()
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).order_by(Firm.created_at))).scalars().first()
        today = firm_time.today(firm)
        users = (await s.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True)))).scalars().all()
        admin = next(u for u in users if UserRole(u.role) == UserRole.ADMIN)
        ops = next(u for u in users if UserRole(u.role) == UserRole.OPERATIONS)
        para = next(u for u in users if UserRole(u.role) == UserRole.PARAPLANNER)
        held = await advisers.of_households(s, firm.id)
        live = set((await s.execute(select(Household.id).where(Household.firm_id == firm.id, Household.left_on.is_(None)))).scalars().all())
        lead = await s.get(User, max(set(held.values()), key=lambda uid: sum(1 for v in held.values() if v == uid)))
        led = sum(1 for h, u in held.items() if u == lead.id and h in live)
        second = User(firm_id=firm.id, email="cap.second@example.test", full_name="Capacity Second", role=UserRole.ADVISER,
                      hashed_password="x", is_active=True)
        s.add(second)
        await s.flush()
        hh = next(h for h, u in held.items() if u == lead.id and h in live)
        await teams.change(s, firm.id, actor=ops, household_id=hh, action="add", member=second.full_name, role="co_adviser",
                           reason="Shared", since=None)
        s.add(tasks.new(firm.id, "Late thing", household=None, due_date=today - timedelta(days=3), assignee=second, by=ops.id))
        s.add(tasks.new(firm.id, "Later thing", household=None, due_date=today + timedelta(days=30), assignee=second, by=ops.id))
        await s.flush()
        edges = (await s.execute(select(func.count(RelationshipEdge.id)).where(RelationshipEdge.kind == "adviser"))).scalar()

        print("\n=== No capacity stated ===")
        view = await adviser_capacity.for_firm(s, firm.id)
        rows = {r["name"]: r for r in view["advisers"]}
        check("capacity is not assessed, with no default", (view["capacity"], {r["status"] for r in view["advisers"]}, rows[lead.full_name]["headroom"]),
              (None, {"not_assessed"}, None))
        check("the lead's households are counted", rows[lead.full_name]["leads"], led)
        check("the second adviser leads none and serves one on a team", (rows[second.full_name]["leads"], rows[second.full_name]["on_teams"]), (0, 1))
        check("open and overdue tasks are theirs", (rows[second.full_name]["open_tasks"], rows[second.full_name]["overdue_tasks"]), (2, 1))
        check("reviews owed are a count, never negative", rows[lead.full_name]["reviews_owed_this_year"] >= 0, True)
        plan = await succession.for_adviser(s, firm.id, lead.full_name)
        cand = next(c for r in plan["households"] for c in r["candidates"] if c["name"] == second.full_name)
        check("succession shows no headroom without a stated capacity", cand["headroom"], None)

        print("\n=== Stating it ===")
        for who, label in ((ops, "operations"), (lead, "an adviser")):
            try:
                adviser_capacity.prepare_set(firm, who, households=100, reason="Because we said so")
                check(f"{label} may not state it", "allowed", "refused")
            except adviser_capacity.CapacityError:
                check(f"{label} may not state it", "refused", "refused")
        for bad, words in ((0, "between"), ("many", "whole number")):
            try:
                adviser_capacity.prepare_set(firm, admin, households=bad, reason="A good reason")
                check(f"{bad!r} is refused", "allowed", "refused")
            except adviser_capacity.CapacityError as exc:
                check(f"{bad!r} is refused", words in str(exc), True)
        try:
            adviser_capacity.prepare_set(firm, admin, households=10, reason=" ")
            check("no reason is refused", "allowed", "refused")
        except adviser_capacity.CapacityError:
            check("no reason is refused", "refused", "refused")
        ex = ToolExecutors(s, admin.id, admin.role, firm.id)
        await ex._capacity_plan({"households": str(led - 1), "reason": "Book sizes agreed"})
        check("a preview writes nothing", adviser_capacity.stated(firm), None)
        view = await ex.set_adviser_capacity({"households": str(led - 1), "reason": "Book sizes agreed"})
        rows = {r["name"]: r for r in view["advisers"]}
        check("the lead is one over the firm's number", (rows[lead.full_name]["status"], rows[lead.full_name]["headroom"]), ("over", -1))
        check("the second has the whole capacity as headroom", (rows[second.full_name]["status"], rows[second.full_name]["headroom"]), ("within", led - 1))
        check("load is the arithmetic", rows[lead.full_name]["load"], round(led / (led - 1), 3))
        check("on the audit log with the reason", (await s.execute(select(AuditEvent.detail).where(AuditEvent.event_type == "firm.adviser_capacity_set"))).scalars().first(),
              {"before": None, "after": led - 1, "reason": "Book sizes agreed"})
        plan = await succession.for_adviser(s, firm.id, lead.full_name)
        cand = next(c for r in plan["households"] for c in r["candidates"] if c["name"] == second.full_name)
        check("succession now shows the candidate's headroom", cand["headroom"], led - 1)
        check("nobody was assigned", (await s.execute(select(func.count(RelationshipEdge.id)).where(RelationshipEdge.kind == "adviser"))).scalar(), edges)

        print("\n=== Who reads what ===")
        own = adviser_capacity.for_reader(view, second)
        check("an adviser reads their own row", ([r["name"] for r in own["advisers"]], own.get("scoped_to_you")), ([second.full_name], True))
        check("operations reads every adviser", len(adviser_capacity.for_reader(view, ops)["advisers"]), len(view["advisers"]))
        try:
            adviser_capacity.for_reader(view, para)
            check("a paraplanner is refused", "allowed", "refused")
        except adviser_capacity.CapacityError:
            check("a paraplanner is refused", "refused", "refused")

        print("\n=== Clearing it ===")
        view = await ex.set_adviser_capacity({"households": "none", "reason": "Under review"})
        check("cleared reads not assessed again", (view["capacity"], {r["status"] for r in view["advisers"]}), (None, {"not_assessed"}))
        try:
            await ex._capacity_plan({"households": "none", "reason": "Under review"})
            check("clearing none is refused", "allowed", "refused")
        except ExecutorError:
            check("clearing none is refused", "refused", "refused")

        print("\n=== The conversation ===")
        check("read is a read; setting waits for a Confirm card and is the administrator's",
              (TOOLS["read_adviser_capacity"].change_state, TOOLS["set_adviser_capacity"].change_state, TOOLS["set_adviser_capacity"].roles_required),
              (ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION, {UserRole.ADMIN}))
        read = await ToolExecutors(s, ops.id, ops.role, firm.id).read_adviser_capacity({})
        check("Astra says capacity is not assessed when none is stated", "not assessed" in read["message"], True)


async def main() -> int:
    by_hand()
    await seeded()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
