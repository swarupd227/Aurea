"""A one-off spend as a scenario lever: "can I afford this?" (B-583).

    python -m tests.verify_one_off_spend

The demo firm from seed/run.py in a throwaway SQLite file (the Chens):
  - the amount and year are both needed, in today's money as the person says it, and a year already past is refused;
  - spent before retirement it comes out of that year's saving; in retirement it adds to that year's draw; either way the
    retirement likelihood is no higher, and a bigger spend costs more than a smaller one;
  - the goals' shared book is smaller by what the spend is worth today at the discount rate, named;
  - what it gives up is the amount itself, with its basis; it ranks beside other saved scenarios;
  - running changes and saves nothing; saving is a Confirm card and changes no record.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

_DB = os.path.join(tempfile.mkdtemp(prefix="aurea_oo_"), "oo.db")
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
from app.aurea_core import firm_time, planning, retirement, scenarios  # noqa: E402
from app.aurea_core.graph import household_brain  # noqa: E402
from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.core.tools import TOOLS, ToolChangeState  # noqa: E402
from app.llm.executors import ToolExecutors  # noqa: E402
from app.models.enums import UserRole  # noqa: E402
from app.models.graph import Goal, Household  # noqa: E402
from app.models.identity import User  # noqa: E402
from app.models.scenarios import PlanScenario  # noqa: E402
from app.models.tenant import Firm  # noqa: E402

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def refused(label: str, fn, *says: str) -> None:
    try:
        fn()
    except scenarios.ScenarioError as e:
        ok = all(x.lower() in str(e).lower() for x in says)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:110]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def arefused(label: str, coro, *says: str) -> None:
    try:
        await coro
    except Exception as e:  # noqa: BLE001 - the executor wraps it
        ok = all(x.lower() in str(e).lower() for x in says)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:110]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def main() -> int:
    print("\n=== The lever ===")
    refused("an amount with no year", lambda: scenarios.clean({"one_off_amount": 50_000}), "both")
    refused("a year with no amount", lambda: scenarios.clean({"one_off_year": 2030}), "both")
    refused("nothing spent", lambda: scenarios.clean({"one_off_amount": 0, "one_off_year": 2030}), "more than nothing")
    check("amount and year read as numbers", scenarios.clean({"one_off_amount": "80000", "one_off_year": "2030"}), {"one_off_amount": 80_000.0, "one_off_year": 2030})

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    from seed import run as seed_run
    await seed_run.seed()
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).order_by(Firm.created_at))).scalars().first()
        adviser = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == UserRole.ADVISER))).scalars().first()
        hh = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name.like("%Chen%")))).scalars().first()
        today = firm_time.today(firm)
        plan = await retirement.for_household(s, hh.id, firm_id=firm.id)
        retire_year = today.year + plan["years_to_retirement"]
        print(f"\n  (the Chens retire in {retire_year}; the plan runs from {plan['current_age']})")
        await arefused("a year already past", scenarios.run(s, firm, hh.id, {"one_off_amount": 50_000, "one_off_year": today.year - 1}), "already spent")

        print("\n=== Before retirement: out of that year's saving ===")
        soon = await scenarios.run(s, firm, hh.id, {"one_off_amount": 150_000, "one_off_year": today.year + 1})
        check("the retirement likelihood is no higher", soon["after"]["retirement_success"] <= soon["before"]["retirement_success"], True)
        check("and it costs something", soon["change"]["retirement_points"] < 0, True)
        more = await scenarios.run(s, firm, hh.id, {"one_off_amount": 400_000, "one_off_year": today.year + 1})
        check("a bigger spend costs more", more["after"]["retirement_success"] <= soon["after"]["retirement_success"], True)

        print("\n=== In retirement: on top of that year's draw ===")
        late = await scenarios.run(s, firm, hh.id, {"one_off_amount": 150_000, "one_off_year": retire_year + 3})
        check("the retirement likelihood is no higher", late["after"]["retirement_success"] <= late["before"]["retirement_success"], True)
        direct = await retirement.for_household(s, hh.id, firm_id=firm.id, overrides={"one_off": {"amount": 150_000, "year": retire_year + 3}})
        check("the engine's draw that year carries it, grown with inflation", direct["success_probability"], late["after"]["retirement_success"])

        print("\n=== The goals ===")
        brain = await household_brain(s, hh.id, firm_id=firm.id)
        rate, _ = planning.discount_of(brain)
        smaller = scenarios._less_by_one_off(brain, {"one_off_amount": 100_000.0, "one_off_year": today.year + 5}, today)
        check("the goals' book is smaller by the spend's worth today at the discount rate",
              round(brain["totals"]["total_value"] - smaller["totals"]["total_value"]), round(100_000 / (1 + rate) ** 5))
        check("each goal's likelihood is no higher", all(g["after"] <= g["before"] + 1e-9 for g in soon["change"]["goals"]), True)

        print("\n=== What it gives up ===")
        part = next(p for p in soon["given_up"]["parts"] if p["lever"] == "one_off")
        check("the amount itself, in today's money", part["amount"], 150_000)
        check("with its basis: the year and the discount rate", (str(today.year + 1) in part["basis"], f"{rate:.2%}" in part["basis"]), (True, True))
        check("points per 10,000 given up are worked", soon["points_per_10k"] is not None, True)

        print("\n=== The conversation: running saves nothing, saving changes no record ===")
        before = ((await s.execute(select(func.count(PlanScenario.id)))).scalar(), [(g.name, float(g.target_amount)) for g in (await s.execute(select(Goal))).scalars().all()])
        ex = ToolExecutors(s, adviser.id, adviser.role, firm.id)
        r = await ex.execute("run_plan_scenario", {"household_id": str(hh.id), "one_off_amount": 80_000, "one_off_year": today.year + 2})
        check("Astra runs it", r["levers"], {"one_off_amount": 80_000.0, "one_off_year": today.year + 2})
        check("and saves nothing", (await s.execute(select(func.count(PlanScenario.id)))).scalar(), before[0])
        check("saving is a Confirm card", TOOLS["save_plan_scenario"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
        check("both tools take the lever", all({"one_off_amount", "one_off_year"} <= {i.name for i in TOOLS[k].inputs} for k in ("run_plan_scenario", "save_plan_scenario")), True)
        saved = await ex.execute("save_plan_scenario", {"household_id": str(hh.id), "name": "Study abroad", "one_off_amount": 80_000, "one_off_year": today.year + 2})
        check("saved under its name", saved["name"], "Study abroad")
        ranked = await scenarios.saved(s, firm, hh.id)
        check("and ranked beside the others", any(x["name"] == "Study abroad" and x["rank"] for x in ranked["scenarios"]), True)
        check("no goal was touched", [(g.name, float(g.target_amount)) for g in (await s.execute(select(Goal))).scalars().all()], before[1])
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
