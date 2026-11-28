"""A rebalance to a governed model's scheme lines, with substitutions, and drift per scheme (B-432, B-452).

    python -m tests.verify_scheme_rebalance

Pure checks of the optimiser, then the agent against a throwaway SQLite database with the model and the research store
stubbed:

  - a held legacy holding is never topped up over a model line, and is sold only when its class is over its target;
  - the class targets that govern (the IPS's where one is in force) are split between the class's lines pro rata;
  - a purchase goes to the line, else its recorded substitute, else nothing, and each is said; sales are never stopped;
  - the wash-sale and trade windows, the shelf, the IPS limits and the licence's plan hold for line and substitute alike;
  - drift is shown per scheme, on the proposal, the run card, the approval card and the proposals read;
  - an ungoverned model rebalances as before, and nothing is placed once the model version has moved;
  - B-452: the fallback purchase never picks a holding the shelf bars or the IPS restricts.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents import drift_rebalancing as drift
from app.atlas import narration, runtime
from app.atlas.base import Subject
from app.aurea_core import firm_time, ips, model_governance as mg, risk_profile, scheme_lines
from app.aurea_core.rebalancing import Lot, Position, WashSaleGuard, optimise
from app.core.db import Base
from app.llm.embeddings import embedding_service
from app.llm.executors import ToolExecutors
from app.models.consent_registry import ConsentRecord
from app.models.enums import AgentKey, HumanAction, MarketType, UserRole
from app.models.governance import Recommendation
from app.models.graph import Account, Household, Mandate, Person, RelationshipEdge
from app.models.identity import User
from app.models.india_rem_e import AgreementContent
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.shelf import ProductDecision
from app.models.tenant import Firm
from app.models.trading import Order

PASS, FAIL = [], []
R = UserRole
FREE = {"fee_rate": 0.0, "fee_minimum": 0.0}


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


# -- Pure fixtures ------------------------------------------------------------------------------------------------------

def pos(symbol, value, cls="equity", cost=None, **extra) -> Position:
    """A holding at 100 a unit, bought for `cost` in all."""
    cost = value if cost is None else cost
    units = value / 100
    return Position(holding_id=f"h-{symbol}", instrument_id=symbol, symbol=symbol, name=symbol, asset_class=cls, market_value=value,
                    price=100.0, cost_basis=cost, account_id="acc", custodian="CDSL",
                    lots=[Lot(units, cost / units)] if units else [], **extra)


def choice(symbol, bar=None, price=100.0, tradeable=True, plan=True) -> dict:
    if not plan:
        return {"instrument_id": None, "symbol": symbol, "name": symbol, "bar": ["no_plan", "no plan of it is on file"]}
    return {"instrument_id": symbol, "symbol": symbol, "name": symbol, "bar": bar, "price": price, "tradeable": tradeable,
            "unit_dp": None, "account_id": "acc", "custodian": "CDSL"}


def line(symbol, weight, cls="equity", sub=None, family=(), stand_ins=(), **buys) -> dict:
    substitute = choice(sub) if isinstance(sub, str) else sub
    return {"asset_class": cls, "weight": weight, "role": None, "line": choice(symbol, **buys), "substitute": substitute,
            "family": [symbol, *family],
            "stand_ins": [*([substitute["symbol"]] if substitute else []), *stand_ins]}


def run(lines, positions, targets, cash=0.0, **extra):
    plan = scheme_lines.Plan.from_sensed(lines)
    return optimise(positions=positions, target_weights=targets, cash=cash, schemes=plan, **{**FREE, **extra})


def trades(result):
    return [(o.side, o.symbol, round(o.est_value)) for o in result.orders]


def buys(result):
    return [t for t in trades(result) if t[0] == "buy"]


def sells(result):
    return [t for t in trades(result) if t[0] == "sell"]


def row(result_or_rows, symbol):
    rows = getattr(result_or_rows, "schemes", result_or_rows)
    return next(r for r in rows if r["symbol"] == symbol)


def said(result, *words) -> bool:
    return any(all(w in l for w in words) for l in result.limitations)


def pure() -> None:
    sixty = {"equity": 0.6, "fixed_income": 0.4}
    debt = line("DEBT", 0.4, "fixed_income")

    print("\n=== Purchases go to the lines, never to a legacy holding ===")
    book = [pos("OLD", 20000), pos("DEBT", 80000, "fixed_income")]
    got = run([line("EQ", 0.6), debt], book, sixty)
    check("the line is bought, the legacy fund is not topped up", buys(got), [("buy", "EQ", 40000)])
    check("and is not sold while its class is under", sells(got), [("sell", "DEBT", 40000)])
    check("the legacy fund is labelled off the model, with its drift",
          (row(got, "OLD")["off_model"], row(got, "OLD")["held"], row(got, "OLD")["target"], row(got, "OLD")["after"]),
          (True, 0.2, 0.0, 0.2))
    check("the line's drift now, its target and after", tuple(row(got, "EQ")[k] for k in ("held", "target", "drift", "after")),
          (0.0, 0.6, -0.6, 0.4))
    check("the order says which line it is for", [(o.model_role, o.scheme, o.reason) for o in got.orders if o.side == "buy"],
          [("line", "EQ", "Buy the model's scheme")])

    two = [line("EQ", 0.2), line("EQ2", 0.4), debt]
    got = run(two, [pos("EQ", 15000), pos("OLD", 5000), pos("DEBT", 80000, "fixed_income")], sixty)
    check("a class's shortfall is split by what each line is short of its target", buys(got),
          [("buy", "EQ2", 35556), ("buy", "EQ", 4444)])
    check("which brings the class to target and no further", round(sum(v for _, _, v in buys(got))), 40000)

    print("\n=== The targets that govern, split pro rata ===")
    got = run(two, [pos("DEBT", 100000, "fixed_income")], {"equity": 0.3, "fixed_income": 0.7})
    check("an IPS's class target is split in the lines' proportions",
          (row(got, "EQ")["target"], row(got, "EQ2")["target"], buys(got)),
          (0.1, 0.2, [("buy", "EQ2", 20000), ("buy", "EQ", 10000)]))

    print("\n=== Selling in a class over its target ===")
    over = [pos("EQ", 30000, cost=29000), pos("EQ2", 20000, cost=19900), pos("OLD", 30000, cost=21000),
            pos("DEBT", 20000, "fixed_income")]
    got = run(two, over, sixty)
    check("what stands above its target is sold, in tax order; the line short of its own is kept",
          sells(got), [("sell", "EQ", 10000), ("sell", "OLD", 10000)])
    check("each says what it was", [(o.model_role, o.reason) for o in got.orders if o.side == "sell"],
          [("line", "Trim over-weight"), ("off_model", "Trim over-weight, off the model")])
    check("and the rows land after the orders", (row(got, "EQ")["after"], row(got, "OLD")["after"], row(got, "EQ2")["after"]),
          (0.2, 0.2, 0.2))
    plain = optimise(positions=over, target_weights=sixty, cash=0.0, **FREE)
    check("without a model of schemes the smallest gain goes first, as before", sells(plain)[0], ("sell", "EQ2", 20000))

    capped = [pos("EQ2", 30000, cost=33000), pos("OLD", 50000, cost=25000), pos("DEBT", 20000, "fixed_income")]
    got = run(two, capped, sixty, cgt_budget=1000)
    check("a budget caps the off-model sale, and the rest comes from what else the class holds",
          sells(got), [("sell", "OLD", 2000), ("sell", "EQ2", 18000)])
    check("the class still comes to target inside the budget",
          (round(sum(v for _, _, v in sells(got))), got.estimated_realised_gain <= 1000), (20000, True))
    check("one order per holding", len({(o.symbol, o.side) for o in got.orders}), len(got.orders))

    kept = [pos("EQ", 50000), pos("EQ2", 20000, protected=True), pos("OLD", 10000, protected=True), pos("DEBT", 20000, "fixed_income")]
    got = run(two, kept, sixty)
    check("a sale is not stopped: what is kept back is made up from the line, in one order", sells(got), [("sell", "EQ", 20000)])

    got = run(two, [pos("EQ", 20000), pos("EQ2", 40000), pos("OLD", 20000), pos("DEBT", 20000, "fixed_income")], sixty,
              not_buyable={"EQ", "OLD"})
    check("a holding the shelf bars is sold like any other", sells(got), [("sell", "OLD", 20000)])

    print("\n=== A line that cannot be bought: its substitute, else nothing ===")
    start = [pos("OLD", 20000), pos("DEBT", 80000, "fixed_income")]
    for label, extra, run_extra, code, word in (
            ("closed on the shelf", {"bar": ["shelf", "closed to new money by the research team"]}, {}, "shelf", "closed to new money"),
            ("restricted by the IPS", {}, {"restricted": {"EQ"}}, "ips", "restricted by the IPS"),
            ("no plan on file", {"plan": False}, {}, "no_plan", "no plan of it is on file"),
            ("no price", {"price": 0.0}, {}, "no_price", "no usable price"),
            ("in a wash-sale window", {}, {"wash": WashSaleGuard(no_buy={"EQ": {"on": "2026-11-20", "account": "demat",
             "clear_on": "2026-12-21"}})}, "window", "disallow that loss"),
            ("sold today", {}, {"wash": WashSaleGuard(no_buy={"EQ": {"on": "2026-11-28", "account": "demat", "clear_on": "2026-11-30",
             "say": "Sold today in demat, so buying it back today would net against that sale."}})}, "window", "would net")):
        got = run([line("EQ", 0.6, sub="EQS", **extra), debt], start, sixty, **run_extra)
        check(f"{label}: the substitute is bought", buys(got), [("buy", "EQS", 40000)])
        check(f"{label}: and it is said",
              (said(got, "EQS takes its place", word), row(got, "EQ")["bought"], row(got, "EQ")["why"], row(got, "EQ")["after"],
               [(o.model_role, o.scheme, o.reason) for o in got.orders if o.side == "buy"]),
              (True, "substitute", code, 0.4, [("substitute", "EQ", "Substitute for EQ")]))
    got = run([line("EQ", 0.6, sub="EQS"), debt], start, sixty,
              wash=WashSaleGuard(no_buy={"EQ": {"on": "2026-11-20", "account": "demat", "clear_on": "2026-12-21"}}))
    check("the window's hold is on the card's list", [(h["side"], h["symbol"], h["clear_on"]) for h in got.wash_sale_held],
          [("buy", "EQ", "2026-12-21")])

    shut = ["shelf", "closed to new money by the research team"]
    got = run([line("EQ", 0.6, bar=shut), debt], start, sixty)
    check("no substitute recorded: nothing is bought, nothing else topped up", buys(got), [])
    check("and the amount is the adviser's", (said(got, "40,000", "EQ is not bought", "no substitute", "Adviser to select"),
                                              row(got, "EQ")["bought"], row(got, "EQ")["why"]), (True, None, "shelf"))
    got = run([line("EQ", 0.6, bar=shut, sub=choice("EQS", bar=shut)), debt], start, sixty)
    check("a barred substitute is not bought either", (buys(got), said(got, "EQ: closed", "EQS: closed")), ([], True))
    got = run([line("EQ", 0.3, bar=shut), line("EQ2", 0.3), debt], start, sixty)
    check("one line's share is not moved to another", buys(got), [("buy", "EQ2", 20000)])
    got = run([line("EQ", 0.6, sub="EQS"), debt], start, sixty, restricted={"EQ", "EQS"})
    check("both restricted: neither", buys(got), [])

    got = run([line("EQ", 0.6, sub="EQS"), debt], [pos("EQ", 30000), pos("DEBT", 70000, "fixed_income")], sixty, max_position=0.3)
    check("no room under the position limit: the substitute", (buys(got)[0], row(got, "EQ")["why"]), (("buy", "EQS", 30000), "ips_limit"))
    got = run([line("EQ", 0.6), debt], [pos("EQ", 20000), pos("DEBT", 80000, "fixed_income")], sixty, max_position=0.3)
    check("part room: the line takes what fits and says the rest", (buys(got), said(got, "EQ is limited to 30%")),
          ([("buy", "EQ", 10000)], True))
    got = run([line("PVT", 0.6, tradeable=False, sub="EQS"), line("EQ2", 0.0001), debt], start, sixty)
    check("a private scheme is not substituted: it is arranged outside the OMS",
          (any(s == "EQS" for _, s, _ in buys(got)), said(got, "private-market holding"), row(got, "PVT")["why"]), (False, True, "private"))

    got = run([debt], start, sixty)
    check("a class the model names no scheme for is not filled from what is held", (buys(got), said(got, "names no scheme")), ([], True))
    check("and has its own row", [(r["asset_class"], r["why"], r["target"]) for r in got.schemes if r["symbol"] is None],
          [("equity", "no_scheme", 0.6)])

    print("\n=== Another plan or the substitute held counts toward its line ===")
    got = run([line("EQ", 0.6, sub="EQS", family=["EQ-REG"]), debt],
              [pos("EQS", 10000), pos("EQ-REG", 10000), pos("DEBT", 80000, "fixed_income")], sixty)
    check("only the shortfall is bought", buys(got), [("buy", "EQ", 40000)])
    check("and the row names what it includes", (row(got, "EQ")["held"], sorted(i["symbol"] for i in row(got, "EQ")["includes"])),
          (0.2, ["EQ-REG", "EQS"]))
    got = run([line("EQ", 0.6, sub="EQS", family=["EQ-REG"]), debt],
              [pos("EQ", 60000), pos("EQ-REG", 5000, cost=4000), pos("EQS", 5000, cost=4500), pos("DEBT", 30000, "fixed_income")], sixty)
    check("when the line is over, what stands in for it is sold before it", sorted(sells(got)),
          [("sell", "EQ-REG", 5000), ("sell", "EQS", 5000)])
    shared = [line("EQ", 0.4, bar=shut, sub="EQS"), line("EQ2", 0.2, sub="EQS"), debt]
    got = run(shared, [pos("EQS", 40000), pos("DEBT", 60000, "fixed_income")], sixty)
    check("a substitute two lines share counts to the barred one first",
          (row(got, "EQ")["held"], row(got, "EQ2")["held"], buys(got)), (0.4, 0.0, [("buy", "EQ2", 20000)]))

    print("\n=== Cash short, and a private class ===")
    got = run([line("EQ", 0.2), line("EQ2", 0.4), debt], [pos("DEBT", 70000, "fixed_income", protected=True)], sixty, cash=30000)
    check("short cash is shared in proportion", buys(got), [("buy", "EQ2", 20000), ("buy", "EQ", 10000)])
    check("and said once", len([l for l in got.limitations if l.startswith("'equity' needs")]), 1)
    got = run([line("PVT", 0.2, "alternatives", tradeable=False), line("EQ", 0.8)],
              [pos("EQ", 80000), pos("DEBT", 20000, "cash")], {"equity": 0.8, "alternatives": 0.2})
    check("a class only private schemes fill raises no rebalance by itself", (got.drifted, got.orders), (False, []))
    got = run([line("EQ", 0.6), line("DEBT", 0.4, "fixed_income")],
              [pos("PVT-OLD", 20000, tradeable=False), pos("DEBT", 80000, "fixed_income")], {"equity": 0.6, "fixed_income": 0.4})
    check("a private legacy holding does not stop a line being bought", (got.drifted, buys(got)), (True, [("buy", "EQ", 40000)]))

    got = run([line("EQ", 0.6), line("DEBT", 0.4, "fixed_income")], [], {"equity": 0.6, "fixed_income": 0.4}, cash=100000)
    check("a mandate holding only cash buys every line, into an account", sorted((o.symbol, o.account_id) for o in got.orders),
          [("DEBT", "acc"), ("EQ", "acc")])
    elsewhere = line("EQ", 0.6)
    elsewhere["line"]["account_id"] = "richest"
    got = run([elsewhere, line("DEBT", 0.4, "fixed_income")], [pos("DEBT", 40000, "fixed_income")], {"equity": 0.6, "fixed_income": 0.4},
              cash=60000)
    check("a scheme nobody holds goes where the holdings are, as before", [o.account_id for o in got.orders], ["acc"])

    print("\n=== B-452: the fallback purchase ===")
    held = pos("A", 1000, cost=900)
    for label, extra, word in (("barred by the shelf", {"not_buyable": {"A"}}, "barred by the product shelf"),
                               ("restricted by the IPS", {"restricted": {"A"}}, "restricted by the IPS")):
        got = optimise(positions=[held], target_weights={"equity": 0.6, "cash": 0.4}, cash=9000, model_instruments={"equity": held},
                       **FREE, **extra)
        check(f"a holding {label} is not bought as the fallback", (buys(got), said(got, word)), ([], True))
    other = pos("B", 0)
    got = optimise(positions=[held], target_weights={"equity": 0.6, "cash": 0.4}, cash=9000, model_instruments={"equity": other},
                   not_buyable={"A"}, **FREE)
    check("a pick that is not barred is still bought", buys(got), [("buy", "B", 5000)])
    got = optimise(positions=[held], target_weights={"equity": 0.6, "cash": 0.4}, cash=9000, model_instruments={"equity": held}, **FREE)
    check("and so is an unbarred holding", (buys(got), got.schemes, [o.model_role for o in got.orders]),
          ([("buy", "A", 5000)], [], [None]))


async def main() -> int:
    pure()
    embedding_service._tried = True

    async def _no_research(*a, **k):
        return []

    prompts: list[str] = []

    async def _fallback(ctx, *, fallback, prompt="", **k):
        prompts.append(prompt)
        return fallback

    drift.knowledge.retrieve = _no_research
    drift.narrate = _fallback

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            india = Firm(id=uuid.uuid4(), name="Ganga", slug="ganga", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                         settings={"timezone": "Asia/Kolkata", "demonstration": True, "execution": {"fee_bps": 0, "fee_minimum": 0},
                                   "licences": ["investment_adviser", "pms_discretionary", "mutual_fund_distributor"]})
            s.add(india)
            await s.flush()
            today = firm_time.today(india)
            users = {}
            for key, role in (("res", R.RESEARCH_CIO), ("pm", R.PORTFOLIO_TEAM), ("ann", R.ADVISER)):
                users[key] = User(id=uuid.uuid4(), firm_id=india.id, email=f"{key}@t.test", full_name=key.title(), hashed_password="x",
                                  role=role, is_active=True)
                s.add(users[key])
            await s.flush()
            res, pm, ann = users["res"], users["pm"], users["ann"]

            async def instrument(symbol, cls="equity", tags=None, name=None):
                i = Instrument(id=uuid.uuid4(), firm_id=india.id, symbol=symbol, name=name or symbol, asset_class=cls,
                               market_type=MarketType.PUBLIC, currency="INR",
                               values_tags={"tax_class": "listed_equity" if cls == "equity" else "specified_fund", **(tags or {})})
                s.add(i)
                await s.flush()
                s.add(Price(firm_id=india.id, instrument_id=i.id, as_of=today, close=100, currency="INR", source="yahoo", is_real=True))
                return i

            fund = lambda plan, scheme: {"fund_plan": plan, "scheme": scheme, "amfi_code": "100000"}  # noqa: E731
            flexi = await instrument("FLEXI-D", tags=fund("direct", "Invented Flexi"), name="Invented Flexi - Direct Plan - Growth")
            regular = await instrument("FLEXI-R", tags=fund("regular", "Invented Flexi"), name="Invented Flexi - Regular Plan - Growth")
            stand = await instrument("STAND-D", tags=fund("direct", "Invented Stand"), name="Invented Stand - Direct Plan - Growth")
            index = await instrument("INDEX", "equity")
            old = await instrument("LEGACY", "equity")
            debt = await instrument("DEBT", "fixed_income")

            async def model(name, lines):
                m = ModelPortfolio(id=uuid.uuid4(), firm_id=india.id, name=name, drift_band=0.05)
                s.add(m)
                await s.flush()
                for inst, weight in lines:
                    s.add(TargetAllocation(firm_id=india.id, model_id=m.id, asset_class=inst.asset_class, target_weight=weight,
                                           instrument_id=inst.id))
                await s.flush()
                return m

            core = await model("Core", [(flexi, 0.4), (index, 0.2), (debt, 0.4)])
            plain = await model("Plain", [(flexi, 0.6), (debt, 0.4)])

            def v(**symbols):
                return [{"symbol": sym.replace("_", "-"), "target_weight": w, **extra} for sym, (w, extra) in symbols.items()]

            async def version(label, lines):
                await mg.propose(s, india, res, model="Core", pack="Two schemes and a debt line, as the committee puts them.",
                                 pack_document=f"Pack {label}", lines=lines, label=label)
                await mg.decide(s, india, pm, model="Core", decision="approve", minutes_document=f"Minutes {label}")

            await version("v1", v(FLEXI_D=(0.4, {"substitute": "STAND-D"}), INDEX=(0.2, {}), DEBT=(0.4, {})))

            async def family(name):
                h = Household(id=uuid.uuid4(), firm_id=india.id, name=name, values={})
                s.add(h)
                await s.flush()
                p = Person(id=uuid.uuid4(), firm_id=india.id, household_id=h.id, full_name=f"{name} Person",
                           profile={"tax": {"regime": "new", "marginal_rate": 0.30, "annual_income": 6_000_000}})
                s.add(p)
                await s.flush()
                s.add(RelationshipEdge(firm_id=india.id, kind="adviser", from_type="user", from_id=ann.id, to_type="person", to_id=p.id))
                await risk_profile.submit(s, h.id, {q["key"]: q["options"][1] for q in risk_profile.QUESTIONS},
                                          firm_id=india.id, by="test", role="adviser")
                for kind in ("advisory_agreement", "ai_use_disclosure", "investor_charter", "risk_profile"):
                    s.add(ConsentRecord(firm_id=india.id, household_id=h.id, kind=kind, status="granted", given_by=name,
                                        given_on=today, method="e_signature", evidence="Signed pack", recorded_by="test"))
                s.add(AgreementContent(firm_id=india.id, household_id=h.id, annexure_a=True, mitc=True, source="person",
                                       source_document="Signed pack", recorded_by="test"))
                await s.flush()
                return p

            async def mandate(person, name, model_id, holdings=(), track="pms_discretionary", cash=0):
                m = Mandate(id=uuid.uuid4(), firm_id=india.id, person_id=person.id, name=name, mandate_type="advisory",
                            model_portfolio_id=model_id, suitability={"capacity_for_loss": "high"}, constraints={"service_track": track})
                s.add(m)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=india.id, mandate_id=m.id, name=f"{name} demat", currency="INR",
                            custodian="CDSL", cash_balance=cash)
                s.add(a)
                await s.flush()
                for inst, units in holdings:
                    h = Holding(id=uuid.uuid4(), firm_id=india.id, account_id=a.id, instrument_id=inst.id, quantity=units,
                                market_value=units * 100, cost_basis=units * 90)
                    s.add(h)
                    await s.flush()
                    s.add(TaxLot(firm_id=india.id, holding_id=h.id, quantity=units, cost_per_unit=90, acquired_on=today - timedelta(days=800)))
                await s.flush()
                return m

            async def propose(m):
                await runtime.run_agent(s, firm=india, agent_key=AgentKey.DRIFT_REBALANCING, subject=Subject("mandate", m.id, m.name),
                                        trigger="manual", require_human=True)
                await s.flush()
                return (await s.execute(select(Recommendation).where(
                    Recommendation.subject_id == m.id, Recommendation.agent_key == AgentKey.DRIFT_REBALANCING,
                    Recommendation.status == "proposed"))).scalar_one()

            def of(rec, side):
                return sorted((o["symbol"], o["quantity"]) for o in rec.payload["order_set"] if o["side"] == side)

            async def placed(rec):
                return (await s.execute(select(func.count()).select_from(Order).where(Order.recommendation_id == rec.id))).scalar_one()

            async def approve(rec):
                return await runtime.decide(s, firm=india, recommendation=rec, action=HumanAction.APPROVE, actor_id=pm.id,
                                            actor_label="pm@t.test")

            ex = ToolExecutors(s, pm.id, pm.role, india.id)

            print("\n=== An ungoverned model is as before ===")
            asha = await family("Rao")
            loose = await mandate(asha, "Ungoverned", plain.id, holdings=[(old, 200), (debt, 800)])
            rec = await propose(loose)
            check("it tops up what is already held in the class, as it did", of(rec, "buy"), [("LEGACY", 400)])
            check("with nothing of a scheme on it",
                  ("scheme_drift" in rec.payload, any("model_role" in o or "scheme" in o for o in rec.payload["order_set"]),
                   "scheme_drift" in ex._proposed_trades(rec), "scheme_drift" in narration.proposal_row(rec)["rebalance"]),
                  (False, False, False, False))

            print("\n=== The agent buys the lines of the approved version ===")
            bina = await family("Bose")
            m = await mandate(bina, "Governed", core.id, holdings=[(old, 200), (debt, 800)])
            rec = await propose(m)
            check("the schemes are bought, fund units to three decimals, and the legacy fund is not", of(rec, "buy"),
                  [("FLEXI-D", 266.666), ("INDEX", 133)])
            bought = dict(of(rec, "buy"))
            check("each in proportion to its weight, to the class target", (sorted(bought), round(sum(bought.values()))),
                  (["FLEXI-D", "INDEX"], 400))
            rows = {r["symbol"]: r for r in rec.payload["scheme_drift"]}
            check("drift per scheme on the proposal", {k: (r["held"], r["target"], r["off_model"]) for k, r in rows.items()},
                  {"FLEXI-D": (0.0, 0.4, False), "INDEX": (0.0, 0.2, False), "DEBT": (0.8, 0.4, False), "LEGACY": (0.2, 0.0, True)})
            check("and where the orders leave it", (round(rows["FLEXI-D"]["after"], 2), rows["LEGACY"]["after"], rows["DEBT"]["after"]),
                  (0.27, 0.2, 0.4))
            check("the run card carries it", sorted(r["symbol"] for r in narration.proposal_row(rec)["rebalance"]["scheme_drift"]),
                  ["DEBT", "FLEXI-D", "INDEX", "LEGACY"])
            check("and the proposals read", len(ex._proposed_trades(rec)["scheme_drift"]), 4)
            check("the rationale is told each scheme", "FLEXI-D: now 0.0% vs target 40.0%" in prompts[-1], True)
            fewer = {**rec.payload, "order_set": [o for o in rec.payload["order_set"] if o["symbol"] != "INDEX"]}
            check("a set a person modified is read against its own orders",
                  {r["symbol"]: r["after"] for r in scheme_lines.drift_of(fewer)}["INDEX"], 0.0)

            print("\n=== A regular plan is never bought under the adviser's licence ===")
            chitra = await family("Chitra")
            ia = await mandate(chitra, "Advised", core.id, track="investment_adviser", holdings=[(regular, 100), (debt, 900)])
            rec = await propose(ia)
            check("the direct plan is bought", sorted(sym for sym, _ in of(rec, "buy")), ["FLEXI-D", "INDEX"])
            flexi_row = next(r for r in rec.payload["scheme_drift"] if r["symbol"] == "FLEXI-D")
            check("the regular plan held counts toward the scheme, and is said",
                  (flexi_row["held"], flexi_row["includes"], dict(of(rec, "buy"))["FLEXI-D"] < 400),
                  (0.1, [{"symbol": "FLEXI-R", "weight": 0.1}], True))
            check("it is not labelled off the model", [r["symbol"] for r in rec.payload["scheme_drift"] if r["off_model"]], [])
            dist = await mandate(chitra, "Distributed", core.id, track="mutual_fund_distributor", holdings=[(debt, 1000)])
            rec = await propose(dist)
            check("a distributor's mandate buys the regular plan, never the direct",
                  sorted(sym for sym, _ in of(rec, "buy") if sym.startswith("FLEXI")), ["FLEXI-R"])

            print("\n=== A barred line uses its substitute, and says so ===")
            shut = ProductDecision(firm_id=india.id, instrument_id=flexi.id, status="closed", rationale="Closed by research",
                                   document="Due diligence paper", reviewed_on=today, decided_by="res", decided_by_role="research_cio")
            s.add(shut)
            await s.flush()
            dev = await family("Dev")
            m = await mandate(dev, "Barred", core.id, holdings=[(old, 200), (debt, 800)])
            rec = await propose(m)
            check("the substitute is bought in its place", sorted(sym for sym, _ in of(rec, "buy")), ["INDEX", "STAND-D"])
            check("the summary says so", "Substitute bought: STAND-D for FLEXI-D." in rec.summary, True)
            flexi_row = next(r for r in rec.payload["scheme_drift"] if r["symbol"] == "FLEXI-D")
            check("the row says why", (flexi_row["bought"], flexi_row["why"], "closed to new money" in flexi_row["why_text"],
                                       flexi_row["substitute"]), ("substitute", "shelf", True, "STAND-D"))
            check("the limitations too", any("STAND-D takes its place" in l for l in rec.evidence["limitations"]), True)
            card = {r["label"]: r["value"] for r in (await ex.preview_change(
                "decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"}))["rows"]}
            check("the approval card names it", ("STAND-D in place of FLEXI-D" in card.get("Substitute", ""),
                                                 "closed to new money" in card.get("Substitute", "")), (True, True))
            check("a card places nothing", await placed(rec), 0)
            await approve(rec)
            check("approved, the substitute is placed", (await placed(rec), rec.payload["execution_result"]["executed"]), (3, True))

            esha = await family("Esha")
            m = await mandate(esha, "Barred twice", core.id, holdings=[(debt, 1000)])
            rec = await propose(m)
            s.add(ProductDecision(firm_id=india.id, instrument_id=stand.id, status="closed", rationale="Closed meanwhile",
                                  document="Due diligence paper", reviewed_on=today, decided_by="res", decided_by_role="research_cio"))
            await s.flush()
            await approve(rec)
            check("a substitute closed since it was proposed places nothing",
                  (await placed(rec), rec.payload["execution_result"]["executed"]), (0, False))
            neither = await propose(await mandate(esha, "Neither", core.id, holdings=[(debt, 1000)]))
            check("with both closed, neither is bought and nothing else takes the share", sorted(sym for sym, _ in of(neither, "buy")),
                  ["INDEX"])
            card = {r["label"]: r["value"] for r in (await ex.preview_change(
                "decide_recommendation", {"recommendation_id": str(neither.id), "action": "approve"}))["rows"]}
            check("and the card says what is not bought", card.get("Not bought", "").startswith("FLEXI-D:"), True)
            for r in (await s.execute(select(ProductDecision))).scalars().all():
                await s.delete(r)
            await s.flush()

            print("\n=== The client's IPS governs the class targets ===")
            farah = await family("Farah")
            m = await mandate(farah, "Under IPS", core.id, holdings=[(debt, 1000)])
            await ips.record(s, m.id, firm_id=india.id, accepted_on=today, document="Signed IPS", by="ann", role="adviser",
                             targets={"equity": 0.3, "fixed_income": 0.7}, drift_band=0.05)
            rec = await propose(m)
            check("the IPS's class target, split in the lines' proportions",
                  ({r["symbol"]: r["target"] for r in rec.payload["scheme_drift"]}, of(rec, "buy")),
                  ({"FLEXI-D": 0.2, "INDEX": 0.1, "DEBT": 0.7}, [("FLEXI-D", 200), ("INDEX", 100)]))
            await ips.record(s, m.id, firm_id=india.id, accepted_on=today, document="Signed IPS two", by="ann", role="adviser",
                             targets={"equity": 0.3, "fixed_income": 0.7}, drift_band=0.05, restricted=["FLEXI-D"],
                             reason="The client asks for the scheme to be left out")
            seen_rec = await propose(m)
            check("a line the IPS restricts is replaced by its substitute", sorted(sym for sym, _ in of(seen_rec, "buy")),
                  ["INDEX", "STAND-D"])
            check("and the row says the IPS", next(r["why"] for r in seen_rec.payload["scheme_drift"] if r["symbol"] == "FLEXI-D"), "ips")

            print("\n=== A new version since it was proposed ===")
            gita = await family("Gita")
            m = await mandate(gita, "Moves", core.id, holdings=[(old, 200), (debt, 800)])
            rec = await propose(m)
            await version("v2", v(FLEXI_D=(0.3, {"substitute": "STAND-D"}), INDEX=(0.3, {}), DEBT=(0.4, {})))
            try:
                await approve(rec)
                refused = ""
            except Exception as e:  # noqa: BLE001 - the refusal is what is checked
                refused = str(e)
            check("approval after a new version is refused and places nothing",
                  ("Core v2" in refused, await placed(rec), str(rec.status)), (True, 0, "proposed"))
            rec = await propose(m)
            check("a fresh run is worked to the new lines", of(rec, "buy"), [("FLEXI-D", 200), ("INDEX", 200)])
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for label in FAIL:
        print("  FAILED:", label)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
