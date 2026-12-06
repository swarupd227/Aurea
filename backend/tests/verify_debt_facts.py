"""Prove a debt scheme's recorded maturity, modified duration and yield, and the target-maturity ladder (B-545, India L200-6).

  1. Only research and the portfolio team record, from a named document and its date, behind a Confirm card that writes nothing.
  2. Each fact stands on its own, a later document over an earlier one; nothing is read from a name, and a fact not recorded is "not assessed".
  3. A yield carries the document's own name for it; no yield to maturity is worked; a matured or equity scheme is refused.
  4. The ladder lays each dated goal against the schemes whose recorded maturity is nearest, with the gap, the recorded facts and whether it is
     held; a goal with no date is not assessed; a scheme with no maturity is not on it; it names no likelihood and picks nothing.
  5. The single goal-likelihood rule stands: the ladder changes no likelihood, and the sizing view carries the ladder beside its categories.
  6. A client has no tool; another firm's household is not read; the frontend is wired and the ledger records each recording.

Runs against a throwaway SQLite database.

    python -m tests.verify_debt_facts
"""
from __future__ import annotations

import asyncio
import sys
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.debt_facts import DebtFact
from app.models.enums import AssetClass, MarketType, UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Goal, Household
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.tenant import Firm

PASS, FAIL = [], []
FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
TOOLKEYS = ("read_debt_facts", "record_debt_facts", "read_target_maturity_ladder")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def section(title: str, fn) -> None:
    print(f"\n=== {title} ===")
    try:
        await fn()
    except Exception as exc:  # noqa: BLE001
        FAIL.append(title)
        print(f"  FAIL  {title}: {type(exc).__name__}: {str(exc)[:300]}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except ExecutorError as e:
        ok = contains.lower() in str(e).lower()
        check(label if ok else f"{label} [{e}]", ok, True)
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await run(s)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


async def run(s) -> None:
    from seed import india_demo

    from app.aurea_core import debt_facts, firm_time, goal_sizing, scheme_facts

    firm = await india_demo.build(s, quotes=None)
    await s.commit()
    today = firm_time.today(firm)
    users = {u.role: u for u in (await s.execute(select(User).where(User.firm_id == firm.id))).scalars().all()}
    research = ToolExecutors(s, users[UserRole.RESEARCH_CIO].id, UserRole.RESEARCH_CIO, firm.id)
    adviser = ToolExecutors(s, users[UserRole.ADVISER].id, UserRole.ADVISER, firm.id)
    homes = {h.name: h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    sharma = homes["The Sharma Family"]

    # Invented schemes: the AMFI code tag is what makes an instrument a scheme here. No name below belongs to a real fund.
    def scheme(symbol, name, cls, **tags):
        inst = Instrument(firm_id=firm.id, symbol=symbol, name=name, asset_class=cls, market_type=MarketType.PUBLIC, currency="INR",
                          values_tags={"amfi_code": str(abs(hash(symbol)) % 10**6 + 100000), "fund_plan": "direct", **tags}, private_attributes={})
        s.add(inst)
        return inst

    a = scheme("TMF-A", "Invented Target Maturity Fund A", AssetClass.FIXED_INCOME)
    b = scheme("TMF-B", "Invented Target Maturity Fund B", AssetClass.FIXED_INCOME)
    c = scheme("TMF-C", "Invented 2099 Fund With A Year In Its Name", AssetClass.FIXED_INCOME)
    eq = scheme("EQ-A", "Invented Equity Fund", AssetClass.EQUITY)
    await s.flush()
    plain = {"document": "Invented factsheet, November 2026", "as_of": str(today - timedelta(days=10))}
    d_a, d_b = today + timedelta(days=365 * 4), today + timedelta(days=365 * 9)

    async def rows_of(tool, inputs):
        return {r["label"]: r["value"] for r in (await research.preview_change(tool, inputs))["rows"]}

    async def rec(**kw):
        return await research.record_debt_facts({**plain, **kw})

    async def count():
        return (await s.execute(select(func.count()).select_from(DebtFact))).scalar_one()

    async def recording():
        card = await rows_of("record_debt_facts", {"symbol": "TMF-A", "maturity_on": str(d_a), "modified_duration": 3.4, "stated_yield": 7.1,
                                                    "yield_basis": "yield to maturity", **plain})
        check("the card says each fact and the yield's own name", (card["Maturity"].endswith(str(d_a.year)), card["Modified duration"], card["Stated yield"], card["Yield is"].startswith("yield to maturity")),
              (True, "3.4 years", "7.1% a year", True))
        check("the card writes nothing", await count(), 0)
        for label, change, says in (
                ("a yield with no name is refused", {"yield_basis": None}, "name the yield"),
                ("a name with no yield is refused", {"stated_yield": None, "maturity_on": None, "modified_duration": None}, "give both"),
                ("a maturity not after the document is refused", {"maturity_on": str(today - timedelta(days=11))}, "after the document"),
                ("a duration of nothing is refused", {"modified_duration": 0}, "modified duration"),
                ("a yield past the sanity line is refused", {"stated_yield": 80}, "stated yield"),
                ("a bad date is refused", {"maturity_on": "next year"}, "YYYY-MM-DD"),
                ("an equity scheme takes none", {"symbol": "EQ-A"}, "takes no maturity"),
                ("an unknown scheme is refused", {"symbol": "NOPE"}, "no scheme"),
                ("no document is refused", {"document": None}, "document"),
                ("no date is refused", {"as_of": None}, "document's date")):
            terms = {"symbol": "TMF-A", "maturity_on": str(d_a), "modified_duration": 3.4, "stated_yield": 7.1, "yield_basis": "yield to maturity", **plain, **change}
            await refused(label, research.preview_change("record_debt_facts", {k: v for k, v in terms.items() if v is not None}), says)
        await refused("an adviser may not record", adviser.record_debt_facts({"symbol": "TMF-A", **plain, "maturity_on": str(d_a)}), "research team")
        check("the roles: research and portfolio team record, no one else holds the tool",
              ["record_debt_facts" in tools_for_role(r) for r in (UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM, UserRole.ADVISER, UserRole.COMPLIANCE, UserRole.CLIENT)],
              [True, True, False, False, False])
        check("a card for the write, none for the reads", [TOOLS[k].change_state for k in TOOLKEYS],
              [ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION, ToolChangeState.NO])
        check("a client holds none of the three", [k in tools_for_role(UserRole.CLIENT) for k in TOOLKEYS], [False] * 3)

        await rec(symbol="TMF-A", maturity_on=str(d_a), modified_duration=3.4, stated_yield=7.1, yield_basis="yield to maturity")
        await rec(symbol="TMF-B", maturity_on=str(d_b))
        await rec(symbol="TMF-C", modified_duration=5.2)
        check("three recordings", await count(), 3)
        ledger = (await s.execute(select(func.count()).select_from(LedgerEntry).where(LedgerEntry.firm_id == firm.id, LedgerEntry.event_type == "debt_facts_recorded"))).scalar_one()
        check("each is on the ledger", ledger, 3)

    await section("1. Recording", recording)

    async def standing():
        read = await research.read_debt_facts({"symbol": "TMF-A"})
        r = read["schemes"][0]
        check("what was recorded, with its document", (r["maturity_on"], r["modified_duration"], r["stated_yield"], r["yield_basis"], r["sources"]["maturity_on"]["document"]),
              (str(d_a), 3.4, 7.1, "yield to maturity", plain["document"]))
        b_row = (await research.read_debt_facts({"symbol": "TMF-B"}))["schemes"][0]
        check("a fact not recorded is not assessed, never filled in", (b_row["modified_duration"], b_row["stated_yield"], b_row["not_assessed"]),
              (None, None, ["Modified duration", "Stated yield"]))
        c_row = (await research.read_debt_facts({"symbol": "TMF-C"}))["schemes"][0]
        check("a year in the name is no maturity", (c_row["maturity_on"], "Maturity" in c_row["not_assessed"]), (None, True))
        later = {"document": "Invented factsheet, December 2026", "as_of": str(today - timedelta(days=2))}
        await research.record_debt_facts({"symbol": "TMF-A", **later, "modified_duration": 3.1})
        r = (await research.read_debt_facts({"symbol": "TMF-A"}))["schemes"][0]
        check("a later document stands over an earlier one, fact by fact", (r["modified_duration"], r["stated_yield"], r["maturity_on"]), (3.1, 7.1, str(d_a)))
        old = {"document": "Invented factsheet, October 2026", "as_of": str(today - timedelta(days=40))}
        done = await research.record_debt_facts({"symbol": "TMF-A", **old, "modified_duration": 9.9})
        r = (await research.read_debt_facts({"symbol": "TMF-A"}))["schemes"][0]
        check("an older document does not stand over a newer, and says so", (r["modified_duration"], "later document" in done["message"]), (3.1, True))
        listing = await research.read_debt_facts({})
        check("the listing holds schemes with a debt fact", sorted(x["symbol"] for x in listing["schemes"]), ["TMF-A", "TMF-B", "TMF-C"])
        check("no yield to maturity is worked and the note says so", any("yield to maturity" in n.lower() for n in listing["not_modelled"]), True)

    await section("2. What stands", standing)

    async def laddering():
        goals = (await s.execute(select(Goal).where(Goal.household_id == sharma.id))).scalars().all()
        dated = [g for g in goals if g.target_date]
        check("the demonstration household has dated goals", len(dated) > 0, True)
        goal = dated[0]
        goal.target_date = today + timedelta(days=365 * 4 + 20)
        await s.flush()
        out = await adviser.read_target_maturity_ladder({"household_id": str(sharma.id), "goal_id": str(goal.id)})
        g = out["goals"][0]
        check("nearest first: A is 20 days before the goal, B is years after",
              ([f["symbol"] for f in g["funds"]], g["funds"][0]["gap_days"], g["funds"][0]["side"], g["funds"][1]["side"]), (["TMF-A", "TMF-B"], -20, "before_goal", "after_goal"))
        check("the recorded facts sit beside it", (g["funds"][0]["modified_duration"], g["funds"][0]["stated_yield"], g["funds"][1]["stated_yield"]), (3.1, 7.1, None))
        check("a scheme with no maturity is not on the ladder", "TMF-C" not in [f["symbol"] for f in g["funds"]], True)
        check("not held by this household", [f["held"] for f in g["funds"]], [False, False])
        check("laid out, no likelihood and no pick", (any("likelihood" in f for f in g["funds"]), "likelihood" in g, "recommend" in str(out["note"]).lower()), (False, False, False))
        everything = await adviser.read_target_maturity_ladder({"household_id": str(sharma.id)})
        check("every goal is read without a goal id", len(everything["goals"]), len(goals))
        # A goal with no date is not assessed, and the horizon recorded on it is not turned into a date.
        goal.target_date = None
        goal.assumptions = {**goal.assumptions, "years": 6}
        await s.flush()
        nodate = (await adviser.read_target_maturity_ladder({"household_id": str(sharma.id), "goal_id": str(goal.id)}))["goals"][0]
        check("no date on file: not assessed, no funds", (nodate["status"], nodate["why"], nodate["funds"]), ("not_assessed", "no_date", []))
        # A scheme that has matured is left off and counted.
        await research.record_debt_facts({"symbol": "TMF-C", "document": "Invented factsheet, June 2020", "as_of": "2020-06-01", "maturity_on": "2020-12-01"})
        listed = await adviser.read_target_maturity_ladder({"household_id": str(sharma.id)})
        check("a scheme that has matured is left off the ladder and counted", (listed["matured_not_listed"], "TMF-C" in [f["symbol"] for g in listed["goals"] for f in g["funds"]]), (1, False))

    await section("3. The ladder", laddering)

    async def single_rule():
        from app.aurea_core.graph import household_brain
        from app.aurea_core import goal_tradeoff

        brain = await household_brain(s, sharma.id, firm_id=firm.id)
        before = goal_tradeoff.likelihoods(brain, today, sims=200)
        sized = await goal_sizing.for_household(s, sharma.id, firm_id=firm.id)
        after = goal_tradeoff.likelihoods(brain, today, sims=200)
        check("likelihoods are the same whether or not the ladder is laid", [g["success_probability"] for g in before["goals"]], [g["success_probability"] for g in after["goals"]])
        with_v = [r for r in sized["goals"] if r["vehicles"]]
        check("the sizing view carries the ladder beside the categories", all("target_maturity" in r["vehicles"] for r in with_v) and len(with_v) > 0, True)
        check("and its likelihood is the rule's", all(r["likelihood"] is not None for r in sized["goals"]), True)

    await section("4. One likelihood rule", single_rule)

    async def scope():
        other = Firm(name="Other", slug="other-debt", jurisdiction="IN", base_currency="INR", settings={})
        s.add(other)
        await s.flush()
        outsider = ToolExecutors(s, users[UserRole.RESEARCH_CIO].id, UserRole.RESEARCH_CIO, other.id)
        await refused("another firm's household", outsider.read_target_maturity_ladder({"household_id": str(sharma.id)}), "not found")
        nobody = await outsider.read_debt_facts({})
        check("another firm sees none of this firm's facts", nobody["schemes"], [])
        us = Firm(name="US firm", slug="us-debt", jurisdiction="US", base_currency="USD", settings={})
        s.add(us)
        await s.flush()
        gone = await ToolExecutors(s, users[UserRole.RESEARCH_CIO].id, UserRole.RESEARCH_CIO, us.id).read_debt_facts({})
        check("a firm outside India reads 'applies: false'", gone["applies"], False)
        check("module does not touch holdings or cash", "Holding(" in Path(debt_facts.__file__).read_text(encoding="utf-8"), False)

    await section("5. Scope", scope)

    async def wiring():
        text = lambda *p: (FRONTEND.joinpath(*p)).read_text(encoding="utf-8")  # noqa: E731
        check("the card is rendered for all three tools", all(k in text("app", "workspace", "components", "artifacts", "ArtifactRenderer.tsx") for k in TOOLKEYS), True)
        check("the panes open the shelf and the plan", all(k in text("lib", "paneViews.ts") for k in TOOLKEYS), True)
        check("the sizing view shows the ladder", "goal-target-maturity" in text("app", "workspace", "components", "artifacts", "GoalSizingCard.tsx"), True)
        check("the shelf shows a scheme's facts", "shelf-debt-facts" in text("components", "views", "ProductsView.tsx"), True)
        check("scheme_facts.py is untouched", "maturity_on" not in Path(scheme_facts.__file__).read_text(encoding="utf-8"), True)

    await section("6. Wiring", wiring)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
