"""The annual gain budget per taxpayer (B-433).

    python -m tests.verify_gain_budget

Against a throwaway SQLite database, with the model and the research store stubbed, this checks that:

  - the budget is read as recorded for the year, else the mandates', else the firm's saved figure, else none;
  - used is what the taxpayer realised across all their mandates and redeemed outside the book, after the year's losses as
    the Act sets them off, and a spouse's sales do not touch it;
  - a proposal is sized to what is left, a second one cannot take the headroom one awaiting consent holds, and approval,
    consent and a direct order refuse what would pass the budget, while a sale that adds no gain is never stopped;
  - with no budget on file nothing is refused and the card says so;
  - the consolidation schedule reads the same budget;
  - recording is an adviser's or paraplanner's, behind a card, added and never edited; and
  - a household outside India behaves as before.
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
from app.api import gain_budget as route
from app.atlas import runtime
from app.atlas.base import AgentContext, Subject
from app.aurea_core import consolidation as con
from app.aurea_core import firm_time, gain_budget as gb, held_away, markets, pre_advice, risk_profile, tax_india as ti
from app.aurea_core.rebalancing import Lot, Position, counted_gain, optimise
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, ONE_CLIENT_VIEWS, TOOLS, ToolChangeState
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.compliance import ComplianceCheck
from app.models.consent_registry import ConsentRecord
from app.models.enums import AgentKey, HumanAction, MarketType, OrderStatus, UserRole
from app.models.gain_budget import GainBudget
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Account, Household, Mandate, Person
from app.models.held_away import HeldAwayHolding
from app.models.identity import User
from app.models.india_rem_e import AgreementContent
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot, Transaction
from app.models.tenant import Firm
from app.models.trading import Order

PASS, FAIL = [], []
R = UserRole


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str, exc=(ExecutorError, gb.GainBudgetError, pre_advice.PreAdviceError)) -> None:
    try:
        await coro
    except exc as e:
        said = str(e)
        ok = all(c.lower() in said.lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {said[:230]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def pure() -> None:
    print("\n=== What counts against a budget ===")
    check("gains add up", counted_gain({"st_equity": 100, "lt_equity": 50}), 150.0)
    check("a short-term loss reduces any gain", counted_gain({"st_equity": -60, "lt_equity": 100}), 40.0)
    check("a long-term loss does not reduce a short-term gain", counted_gain({"st_equity": 100, "lt_equity": -60}), 100.0)
    check("a long-term loss reduces long-term gains", counted_gain({"lt_equity": -60, "lt_other": 100}), 40.0)
    check("never below zero", counted_gain({"st_equity": -60, "lt_equity": -5}), 0.0)

    print("\n=== The rebalancer holds a long-term loss apart from a short-term gain ===")
    today = firm_time.today(Firm(jurisdiction="IN", settings={"timezone": "Asia/Kolkata"}))
    book = [Position("e", "E", "E", "E", "equity", 20000, 100.0, 20000, "a", "X",
                     lots=[Lot(100, 150.0, today - timedelta(days=800), ti.LT_EQUITY),
                           Lot(100, 50.0, today - timedelta(days=100), ti.ST_EQUITY)]),
            Position("d", "D", "D", "D", "fixed_income", 0, 100.0, 0, "a", "X")]
    run = optimise(positions=book, target_weights={"equity": 0.0, "fixed_income": 1.0}, cash=0.0, fifo=True, whole_units=True,
                   cgt_budget=1000, fee_rate=0, fee_minimum=0)
    check("the short-term gain stops at the budget", (run.gains_by_bucket, counted_gain(run.gains_by_bucket)),
          ({ti.LT_EQUITY: -5000.0, ti.ST_EQUITY: 1000.0}, 1000.0))


async def main() -> int:
    pure()
    embedding_service._tried = True

    async def _no_research(*a, **k):
        return []

    async def _fallback(ctx, *, fallback, **k):
        return fallback

    drift.knowledge.retrieve = _no_research
    drift.narrate = _fallback

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            zero = {"fee_bps": 0, "fee_minimum": 0}
            india = Firm(id=uuid.uuid4(), name="Ganga", slug="ganga", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                         settings={"timezone": "Asia/Kolkata", "demonstration": True,
                                   "licences": ["investment_adviser", "pms_discretionary"], "execution": zero})
            other = Firm(id=uuid.uuid4(), name="Other", slug="other", jurisdiction="IN", base_currency="INR",
                         settings={"timezone": "Asia/Kolkata"})
            nz = Firm(id=uuid.uuid4(), name="Tui", slug="tui", jurisdiction="NZ", regulator="FMA", base_currency="NZD",
                      settings={"execution": zero})
            s.add_all([india, other, nz])
            await s.flush()
            today = firm_time.today(india)
            year = markets.tax_year(markets.MARKETS["IN"], today)["label"]
            following = markets.tax_year(markets.MARKETS["IN"], today + timedelta(days=366))["label"]
            last = markets.tax_year(markets.MARKETS["IN"], today - timedelta(days=366))["label"]
            users = {}
            for key, role, f in (("ann", R.ADVISER, india), ("para", R.PARAPLANNER, india), ("cora", R.COMPLIANCE, india),
                                 ("ops", R.OPERATIONS, india), ("adm", R.ADMIN, india), ("cli", R.CLIENT, india),
                                 ("oann", R.ADVISER, other), ("nann", R.ADVISER, nz)):
                users[key] = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t.test", full_name=key.title(), hashed_password="x",
                                  role=role, is_active=True)
                s.add(users[key])
            await s.flush()
            ann = users["ann"]

            def ex(u):
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            async def card(u, tool, inputs) -> list[tuple[str, str]]:
                return [(r["label"], r["value"]) for r in (await ex(u).preview_change(tool, inputs))["rows"]]

            def said_budget(rows) -> str:
                return " | ".join(v for k, v in rows if k == "Gain budget")

            async def instrument(f, symbol, cls, tax_class, close=100):
                i = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol=symbol, name=symbol, asset_class=cls, market_type=MarketType.PUBLIC,
                               currency=f.base_currency, values_tags={"tax_class": tax_class})
                s.add(i)
                await s.flush()
                s.add(Price(firm_id=f.id, instrument_id=i.id, as_of=today, close=close, currency=f.base_currency, source="yahoo", is_real=True))
                return i

            eq = await instrument(india, "EQ", "equity", "listed_equity")
            debt = await instrument(india, "DEBT", "fixed_income", "specified_fund")
            under = await instrument(india, "UNDER", "equity", "listed_equity")
            nz_eq = await instrument(nz, "NZEQ", "equity", "listed_equity")
            nz_debt = await instrument(nz, "NZDEBT", "fixed_income", "other_listed")

            async def model(f, e, d):
                m = ModelPortfolio(id=uuid.uuid4(), firm_id=f.id, name=f"{f.slug} core", drift_band=0.05)
                s.add(m)
                await s.flush()
                s.add_all([TargetAllocation(firm_id=f.id, model_id=m.id, asset_class="equity", target_weight=0.5, instrument_id=e.id),
                           TargetAllocation(firm_id=f.id, model_id=m.id, asset_class="fixed_income", target_weight=0.5, instrument_id=d.id)])
                await s.flush()
                return m

            core, nz_core = await model(india, eq, debt), await model(nz, nz_eq, nz_debt)

            async def family(f, name):
                h = Household(id=uuid.uuid4(), firm_id=f.id, name=name, values={})
                s.add(h)
                await s.flush()
                return h

            async def paperwork(f, h, name):
                # What an Indian adviser needs on file before advising (pre_advice): this suite is about the budget.
                await risk_profile.submit(s, h.id, {q["key"]: q["options"][1] for q in risk_profile.QUESTIONS},
                                          firm_id=f.id, by="test", role="adviser")
                for kind in ("advisory_agreement", "ai_use_disclosure", "investor_charter", "risk_profile"):
                    s.add(ConsentRecord(firm_id=f.id, household_id=h.id, kind=kind, status="granted", given_by=name,
                                        given_on=firm_time.today(f), method="e_signature", evidence="Signed pack", recorded_by="test"))
                s.add(AgreementContent(firm_id=f.id, household_id=h.id, annexure_a=True, mitc=True, source="person",
                                       source_document="Signed pack", recorded_by="test"))
                await s.flush()

            async def person(f, h, name):
                p = Person(id=uuid.uuid4(), firm_id=f.id, household_id=h.id, full_name=name,
                           profile={"tax": {"regime": "new", "marginal_rate": 0.30, "annual_income": 6_000_000}})
                s.add(p)
                await s.flush()
                return p

            async def book(f, p, name, model_id, *, constraints=None, track=None, units=1000, cost=80, instrument_=None):
                limits = dict(constraints or {})
                if track:
                    limits["service_track"] = track
                m = Mandate(id=uuid.uuid4(), firm_id=f.id, person_id=p.id, name=name, mandate_type="advisory", model_portfolio_id=model_id,
                            suitability={"capacity_for_loss": "high"}, constraints=limits)
                s.add(m)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=f.id, mandate_id=m.id, name=f"{name} demat", currency=f.base_currency,
                            custodian="CDSL", cash_balance=0)
                s.add(a)
                await s.flush()
                if units:
                    await hold(f, a, instrument_, units, cost)
                return m, a

            async def hold(f, a, i, units, cost, days=800):
                h = (await s.execute(select(Holding).where(Holding.account_id == a.id, Holding.instrument_id == i.id))).scalar_one_or_none()
                if h is None:
                    h = Holding(id=uuid.uuid4(), firm_id=f.id, account_id=a.id, instrument_id=i.id, quantity=0, market_value=0, cost_basis=0)
                    s.add(h)
                h.quantity = float(h.quantity or 0) + units
                h.market_value = float(h.market_value or 0) + units * 100
                h.cost_basis = float(h.cost_basis or 0) + units * cost
                await s.flush()
                s.add(TaxLot(firm_id=f.id, holding_id=h.id, quantity=units, cost_per_unit=cost, acquired_on=today - timedelta(days=days)))
                await s.flush()

            async def sold(a, gain, *, days=800, on=None, lots=True, instrument_=None):
                """A sale this year realising `gain` on 1,000 units, held `days`."""
                on = on or today
                cost = 200_000
                s.add(Transaction(firm_id=a.firm_id, account_id=a.id, instrument_id=(instrument_ or eq).id, txn_type="sell",
                                  quantity=1000, price=(cost + gain) / 1000, amount=cost + gain, trade_date=on,
                                  lineage={"lots": [{"quantity": 1000, "cost": cost,
                                                     "acquired_on": (on - timedelta(days=days)).isoformat()}]} if lots else {}))
                await s.flush()

            sharma = await family(india, "The Sharma Family")
            await paperwork(india, sharma, "Rajesh")
            rajesh = await person(india, sharma, "Rajesh Sharma")
            meera = await person(india, sharma, "Meera Sharma")
            m1, a1 = await book(india, rajesh, "Rajesh advisory", core.id, track="investment_adviser", instrument_=eq)
            m2, a2 = await book(india, rajesh, "Rajesh managed", core.id, track="pms_discretionary", instrument_=eq)
            mm, am = await book(india, meera, "Meera managed", core.id, track="pms_discretionary", instrument_=eq)

            async def pos(p, **kw):
                return await gb.position(s, india, person_id=p.id, **kw)

            print("\n=== Which budget ===")
            p = await pos(rajesh)
            check("with nothing recorded or saved, none", (p["budget"], p["left"], p["room"], p["used"]), (None, None, None, 0.0))
            m1.constraints = {**m1.constraints, "cgt_budget": 40000}
            m2.constraints = {**m2.constraints, "cgt_budget": 20000}
            await s.flush()
            p = await pos(rajesh)
            check("two mandates of one person share one budget",
                  (p["budget"]["amount"], p["budget"]["basis"], p["budget"]["source"]),
                  (60000.0, "mandate", "On the mandate: Rajesh advisory, Rajesh managed"))
            check("the spouse has none of it", (await pos(meera))["budget"], None)
            india.settings = {**india.settings, "foundation": {"default_cgt_budget": 90000}}
            await s.flush()
            check("the firm's saved figure where no mandate states one",
                  ((await pos(meera))["budget"]["amount"], (await pos(meera))["budget"]["basis"], (await pos(rajesh))["budget"]["basis"]),
                  (90000.0, "firm", "mandate"))
            india.settings = {k: v for k, v in india.settings.items() if k != "foundation"}
            await s.flush()

            print("\n=== Recording ===")
            terms = {"person_id": str(rajesh.id), "tax_year": year, "amount": "50,000", "document": "Signed note of 4 April",
                     "reason": "Agreed at the annual review"}
            shown = dict(await card(ann, "record_gain_budget", terms))
            check("the card names whose, which year and what", (shown["Taxpayer"], shown["Tax year"], shown["Gain budget"], shown["Used"]),
                  ("Rajesh Sharma", year, "₹50,000", "₹0"))
            check("and what it replaces", shown["Replaces"], "₹60,000 (On the mandate: Rajesh advisory, Rajesh managed)")
            check("the card writes nothing", (await s.execute(select(func.count()).select_from(GainBudget))).scalar_one(), 0)
            done = await ex(ann).execute("record_gain_budget", terms)
            check("recorded", (done["recorded"]["amount"], done["applies"]), (50000.0, True))
            p = await pos(rajesh)
            check("the record stands over the mandates", (p["budget"]["amount"], p["budget"]["basis"], p["budget"]["document"]),
                  (50000.0, "recorded", "Signed note of 4 April"))
            await ex(users["para"]).execute("record_gain_budget", {**terms, "amount": 15000, "reason": "Revised at the review"})
            p = await pos(rajesh)
            check("the latest stands and the earlier is kept",
                  (p["budget"]["amount"], (await s.execute(select(func.count()).select_from(GainBudget))).scalar_one()), (15000.0, 2))
            check("a later year falls back to the mandates", (await pos(rajesh, tax_year=following))["budget"]["basis"], "mandate")
            check("and it is on the ledger", (await s.execute(select(func.count()).select_from(LedgerEntry).where(
                LedgerEntry.firm_id == india.id, LedgerEntry.event_type == "gain_budget_recorded"))).scalar_one(), 2)
            for label, change, say in (
                    ("no document", {"document": ""}, "document"), ("no reason", {"reason": ""}, "why"),
                    ("a year that ended", {"tax_year": last}, "ended"), ("a year badly written", {"tax_year": "2026"}, "written like"),
                    ("no year", {"tax_year": ""}, "which tax year"), ("a negative figure", {"amount": -1}, "nothing or more"),
                    ("no figure", {"amount": ""}, "in rupees"), ("nobody", {"person_id": ""}, "whose"),
                    ("two taxpayers at once", {"entity_id": str(uuid.uuid4())}, "one person_id or one entity_id")):
                await refused(label, ex(ann).preview_change("record_gain_budget", {**terms, **change}), say)
            for who in ("cora", "ops", "adm"):
                await refused(f"{who} records none", gb.record(s, india, users[who].role, by="x", **terms), "adviser or paraplanner")
                await refused(f"{who} is shown no card", ex(users[who]).preview_change("record_gain_budget", terms), "adviser or paraplanner")
            await refused("another firm's adviser", ex(users["oann"]).preview_change("record_gain_budget", terms), "No such person")
            check("the tool pauses, and is the adviser's and paraplanner's",
                  (TOOLS["record_gain_budget"].change_state, TOOLS["record_gain_budget"].roles_required),
                  (ToolChangeState.PAUSE_FOR_CONFIRMATION, {R.ADVISER, R.PARAPLANNER}))
            check("a client holds neither tool", [t for t in ("read_gain_budget", "record_gain_budget")
                                                  if t in CLIENT_TOOLS or R.CLIENT in TOOLS[t].roles_required], [])
            check("and the tax view opens on one client", "tax" in ONE_CLIENT_VIEWS, True)

            print("\n=== A proposal is sized to what is left ===")

            async def open_proposal(m):
                return (await s.execute(select(Recommendation).where(
                    Recommendation.subject_id == m.id, Recommendation.agent_key == AgentKey.DRIFT_REBALANCING,
                    Recommendation.status == "proposed"))).scalar_one()

            async def propose(f, m):
                await runtime.run_agent(s, firm=f, agent_key=AgentKey.DRIFT_REBALANCING, subject=Subject("mandate", m.id, m.name),
                                        trigger="manual", require_human=True)
                await s.flush()
                return await open_proposal(m)

            async def sensed(f, m, **overrides):
                ctx = AgentContext(session=s, firm=f, run=None, tier=None, guardrails={}, config={"overrides": overrides},
                                   subject=Subject("mandate", m.id, m.name))
                return await drift.DriftRebalancingAgent().sense(ctx)

            async def approve(f, rec, **kw):
                return await runtime.decide(s, firm=f, recommendation=rec, action=kw.pop("action", HumanAction.APPROVE),
                                            actor_id=ann.id, actor_label="ann@t.test", **kw)

            async def orders_for(rec):
                return (await s.execute(select(func.count()).select_from(Order).where(Order.recommendation_id == rec.id))).scalar_one()

            first, second = await propose(india, m1), await propose(india, m2)
            check("each is sized to the whole budget while neither is approved",
                  [(r.payload["cgt_budget"], r.payload["estimated_realised_gain"]) for r in (first, second)],
                  [(15000.0, 10000.0), (15000.0, 10000.0)])
            block = first.payload["gain_budget"]
            check("the proposal carries the taxpayer's budget", (block["taxpayer"], block["amount"], block["basis"], block["used"], block["left"]),
                  ("Rajesh Sharma", 15000.0, "recorded", 0.0, 15000.0))
            check("a revision may hold it tighter", (await sensed(india, m1, cgt_budget=4000))["cgt_budget"], 4000.0)
            check("and never looser", (await sensed(india, m1, cgt_budget=900000))["cgt_budget"], 15000.0)
            shown = await card(ann, "decide_recommendation", {"recommendation_id": str(first.id), "action": "approve"})
            check("the approval card says what it adds and what is left",
                  all(x in said_budget(shown) for x in ("budget ₹15,000", "this adds ₹10,000", "₹5,000 left after it")), True)
            await approve(india, first)
            check("on the adviser's track the approval waits for consent",
                  (first.status, first.payload["client_consent"]["status"], await orders_for(first)), ("approved", "awaiting", 0))
            p = await pos(rajesh)
            check("what awaits consent is pending", (p["used"], p["pending"], p["left"]), (0.0, 10000.0, 5000.0))
            await refused("a second proposal cannot reuse that headroom: the card",
                          ex(ann).preview_change("decide_recommendation", {"recommendation_id": str(second.id), "action": "approve"}),
                          "Rajesh Sharma's gain budget", "awaits consent", "over it")
            await refused("nor the approval", approve(india, second), "gain budget", "over it")
            check("it is left open and nothing placed", (second.status, await orders_for(second)), ("proposed", 0))
            await refused("a modified set that still passes it is refused",
                          approve(india, second, action=HumanAction.MODIFY, modified_payload=dict(second.payload)), "over it")
            check("it can still be dismissed on the card", (await card(ann, "decide_recommendation", {
                "recommendation_id": str(second.id), "action": "dismiss"}))[0][0], "Decision")
            check("the spouse is untouched", ((await pos(meera))["pending"], (await sensed(india, mm))["cgt_budget"]), (0.0, None))

            second = await propose(india, m2)
            check("a fresh run is sized to what is left",
                  (second.payload["cgt_budget"], second.payload["estimated_realised_gain"], second.payload["gain_budget"]["pending"]),
                  (5000.0, 5000.0, 10000.0))
            results = (await s.execute(select(ComplianceCheck.results).where(ComplianceCheck.recommendation_id == second.id))
                       ).scalars().all()[-1]
            check("the budget rule passes on the cap", [r["status"] for r in results if r["rule_id"] == "in.mandate.cgt_budget"], ["pass"])
            await approve(india, second)
            p = await pos(rajesh)
            check("which places its orders, and they count as used", (await orders_for(second) > 0, p["used"], p["pending"], p["left"]),
                  (True, 5000.0, 10000.0, 0.0))
            await runtime.client_response(s, firm=india, recommendation=first, given=True, channel="email",
                                          evidence_ref="Email of today", note=None, actor_label="ann@t.test")
            p = await pos(rajesh)
            check("the consented proposal fits and is placed", (await orders_for(first) > 0, p["used"], p["pending"], p["left"]),
                  (True, 15000.0, 0.0, 0.0))

            print("\n=== The budget is asked again when the client answers ===")
            iyer = await family(india, "The Iyer Family")
            await paperwork(india, iyer, "Lata")
            lata = await person(india, iyer, "Lata Iyer")
            ml, al = await book(india, lata, "Lata advisory", core.id, track="investment_adviser", constraints={"cgt_budget": 12000},
                                instrument_=eq)
            held = await propose(india, ml)
            await approve(india, held)
            await sold(al, 6000)
            await runtime.client_response(s, firm=india, recommendation=held, given=True, channel="email",
                                          evidence_ref="Email of today", note=None, actor_label="ann@t.test")
            result = held.payload["execution_result"]
            check("nothing is placed past the budget", (result["executed"], await orders_for(held), held.status), (False, 0, "approved"))
            check("and the note says why", all(x in result["note"] for x in ("Nothing was placed", "Lata Iyer", "gain budget")), True)

            print("\n=== A sale already realised ===")
            kapoor = await family(india, "The Kapoor Family")
            dev, isha = await person(india, kapoor, "Dev Kapoor"), await person(india, kapoor, "Isha Kapoor")
            md, ad = await book(india, dev, "Dev one", core.id, track="pms_discretionary", constraints={"cgt_budget": 100000}, units=10000,
                                instrument_=eq)
            md2, ad2 = await book(india, dev, "Dev two", core.id, track="pms_discretionary", units=0)
            mi, ai = await book(india, isha, "Isha one", core.id, track="pms_discretionary", constraints={"cgt_budget": 100000}, units=1000,
                                instrument_=eq)
            await sold(ad, 30000)
            check("reduces what is left", ((await pos(dev))["used"], (await pos(dev))["left"]), (30000.0, 70000.0))
            await sold(ad2, 20000)
            check("across the person's mandates", ((await pos(dev))["used"], (await pos(dev))["left"]), (50000.0, 50000.0))
            await sold(ai, 90000)
            check("a spouse's gain is not his", ((await pos(dev))["used"], (await pos(isha))["used"]), (50000.0, 90000.0))
            await sold(ad, 40000, on=today - timedelta(days=500))
            check("nor is an earlier year's", (await pos(dev))["used"], 50000.0)
            check("the proposal is sized to the rest", (await sensed(india, md))["cgt_budget"], 50000.0)
            await sold(ad, -10000, days=800)
            check("a long-term loss comes off long-term gains", (await pos(dev))["used"], 40000.0)
            await sold(ad, 5000, days=100)
            await sold(ad, -50000, days=800)
            p = await pos(dev)
            check("and never off a short-term gain", (p["used"], p["left"]), (5000.0, 95000.0))
            await sold(ad, -8000, days=100)
            p = await pos(dev)
            check("a short-term loss not yet set off is room beside what is left", (p["used"], p["left"], p["room"]), (0.0, 100000.0, 103000.0))
            await sold(ad, 400000, lots=False)
            check("a sale with no lots is counted as not assessed, not guessed",
                  ((await pos(dev))["used"], (await pos(dev))["not_assessed"]["book_sales"]), (0.0, 1))
            p = await pos(isha)
            check("the exemption used is read beside it",
                  (p["exemption"]["used"], p["exemption"]["left"], p["exemption"]["limit"]), (90000.0, 35000.0, 125000))
            later = await pos(dev, tax_year=following)
            check("a later year starts empty", (later["used"], later["pending"], later["current"], later["exemption"]), (0.0, 0.0, False, None))

            print("\n=== An order sent and not yet on the book is pending ===")
            working = Order(firm_id=india.id, account_id=ai.id, instrument_id=eq.id, mandate_id=mi.id, side="sell", status=OrderStatus.PLACED,
                            quantity=200, filled_quantity=0, est_price=100, est_value=20000, est_realised_gain=4000)
            s.add(working)
            await s.flush()
            p = await pos(isha)
            check("its gain from the lots", (p["used"], p["pending"], p["left"], p["exemption"]["pending"]), (90000.0, 4000.0, 6000.0, 4000.0))

            print("\n=== A direct order ===")
            sell = lambda m, q, sym="EQ": {"mandate_id": str(m.id), "reason": "Client asked for cash",  # noqa: E731
                                           "orders": [{"symbol": sym, "side": "sell", "quantity": q}]}
            shown = await card(ann, "execute_orders", sell(mi, 100))
            check("inside the budget, the card says what it leaves",
                  all(x in said_budget(shown) for x in ("Isha Kapoor", "budget ₹1,00,000", "Used ₹90,000", "pending ₹4,000",
                                                        "this adds ₹2,000", "₹4,000 left after it")), True)
            await refused("over the budget it is refused at the card",
                          ex(ann).preview_change("execute_orders", sell(mi, 500)), "Nothing can be placed", "Isha Kapoor's gain budget", "over it")
            before = await orders_count(s, ai)
            await refused("and at Confirm", ex(ann).execute("execute_orders", sell(mi, 500)), "over it")
            check("with nothing placed", await orders_count(s, ai), before)
            await ex(ann).execute("execute_orders", sell(mi, 100))
            p = await pos(isha)
            check("one inside it is placed and counts", (p["used"], p["left"]), (92000.0, 4000.0))
            await hold(india, ai, under, 100, 300, days=100)
            working.status = OrderStatus.CANCELLED
            await ex(ann).execute("record_gain_budget", {"person_id": str(isha.id), "tax_year": year, "amount": 1000,
                                                         "document": "Mail from Isha", "reason": "Asked to stop realising"})
            check("a budget below what is used reads as over", ((await pos(isha))["left"], (await pos(isha))["over"]), (-91000.0, 91000.0))
            shown = await card(ann, "execute_orders", sell(mi, 50, "UNDER"))
            check("a sale at a loss is never stopped", "this sets off ₹10,000" in said_budget(shown), True)
            await refused("a gain on top of it is", ex(ann).preview_change("execute_orders", sell(mi, 10)), "over it")
            buy = {"mandate_id": str(md.id), "reason": "Invest the cash", "orders": [{"symbol": "DEBT", "side": "buy", "quantity": 1}]}
            ad.cash_balance = 1000
            await s.flush()
            check("a purchase says nothing about it", said_budget(await card(ann, "execute_orders", buy)), "")

            print("\n=== No budget on file ===")
            rao = await family(india, "The Rao Family")
            om = await person(india, rao, "Om Rao")
            mo, ao = await book(india, om, "Om one", core.id, track="pms_discretionary", units=100000, cost=40, instrument_=eq)
            shown = await card(ann, "execute_orders", sell(mo, 50000))
            check("a direct order is not refused and the card says there is none",
                  "no gain budget on file, so nothing is held to one" in said_budget(shown), True)
            free = await propose(india, mo)
            check("a proposal has none and breaches nothing",
                  (free.payload["cgt_budget"], free.payload["gain_budget"]["amount"], free.evidence["guardrail_breaches"],
                   free.payload["estimated_realised_gain"]), (None, None, [], 3_000_000.0))
            shown = await card(ann, "decide_recommendation", {"recommendation_id": str(free.id), "action": "approve"})
            check("its approval card says so", ("no gain budget on file" in said_budget(shown),
                                                dict(shown)["Realised gain"].endswith("no budget on file")), (True, True))
            await approve(india, free)
            check("and it is placed", await orders_for(free) > 0, True)
            mo.constraints = {**mo.constraints, "cgt_budget": 0}
            await s.flush()
            check("a budget of nothing is a budget", ((await pos(om))["budget"]["amount"], (await sensed(india, mo))["cgt_budget"]), (0.0, 0.0))

            print("\n=== The consolidation schedule reads the same budget ===")
            nair = await family(india, "The Nair Family")
            anil = await person(india, nair, "Anil Nair")
            mn, an = await book(india, anil, "Anil one", core.id, track="pms_discretionary", constraints={"cgt_budget": 800000}, units=1000,
                                instrument_=eq)
            out = await held_away.record_holding(s, nair.id, firm_id=india.id, by="test", institution="Beta MF", instrument_name="Old Fund",
                                                 value=1_000_000, value_on=today - timedelta(days=3), source_document="Statement",
                                                 person_id=anil.id, account_label="Folio 9", quantity=1000)
            line = await s.get(HeldAwayHolding, uuid.UUID(out["holding_id"]))
            await con.record_facts(s, india, R.ADVISER, by="test", line_id=line.id, document="Capital gains statement",
                                   lots=f"1000 @ 700 on {(today - timedelta(days=900)).isoformat()}", tax_class="equity_fund")
            exit_terms = dict(line_ids=[line.id], decision="exit", reason="Adds exposure already held", product_reason="concentration",
                              planned_on=today.isoformat())
            prep = await con.prepare_classification(s, india, R.ADVISER, **exit_terms)
            check("an exit card reads the mandate's budget first", (prep["budget"]["amount"], prep["budget"]["left_after"]), (800000.0, 500000.0))
            await gb.record(s, india, R.ADVISER, by="ann", person_id=anil.id, tax_year=year, amount=350000, document="Signed note",
                            reason="Agreed for the year")
            s.add(Order(firm_id=india.id, account_id=an.id, instrument_id=eq.id, mandate_id=mn.id, side="sell", status=OrderStatus.PLACED,
                        quantity=1000, filled_quantity=0, est_price=100, est_value=100000, est_realised_gain=20000))
            await s.flush()
            await con.record_classification(s, india, R.ADVISER, by="ann", **exit_terms)
            g = (await con.for_household(s, nair.id, firm_id=india.id))["schedule"][0]
            check("then the record, with what awaits in the managed book",
                  (g["budget"]["amount"], g["budget"]["basis"], g["used"], g["pending"], g["left"], g["over"], g["rows"][0]["within_budget"]),
                  (350000.0, "recorded", 300000.0, 20000.0, 30000.0, 0.0, True))
            p = await pos(anil)
            check("a scheduled exit is not yet used", (p["used"], p["used_outside"], p["pending"]), (0.0, 0.0, 20000.0))
            ops = dict(by="ops")
            item = await con.open_item(s, india, R.OPERATIONS, kind="exit", line_ids=[line.id], evidence="Redemption form",
                                       on=today.isoformat(), **ops)
            item_id = item["items"][0]["item_id"]
            for step in ("consented", "submitted", "confirmed"):
                await con.record_step(s, india, R.OPERATIONS, item_id=item_id, step=step, evidence="Filed letter", on=today.isoformat(),
                                      reference="STMT-1", **ops)
            p = await pos(anil)
            check("a redeemed exit is used, from outside the book", (p["used"], p["used_outside"], p["pending"], p["left"]),
                  (300000.0, 300000.0, 20000.0, 30000.0))
            check("and counts to the exemption", p["exemption"]["used"], 125000.0)
            check("so the next proposal is sized to what is left", (await sensed(india, mn))["cgt_budget"], 30000.0)
            g = (await con.for_household(s, nair.id, firm_id=india.id))["schedule"][0]
            check("the schedule does not count it twice", (g["used"], g["left"]), (300000.0, 30000.0))
            await hold(india, an, eq, 3000, 50)
            await refused("a direct order sees the exit too", ex(ann).preview_change("execute_orders", sell(mn, 3000)), "gain budget", "over it")

            print("\n=== Reading ===")
            read = await ex(ann).execute("read_gain_budget", {"household_id": str(sharma.id)})
            check("each taxpayer alone", [(r["taxpayer"], r["budget"] is not None) for r in read["taxpayers"]],
                  [("Meera Sharma", False), ("Rajesh Sharma", True)])
            mine = read["taxpayers"][1]
            check("with the earlier records", [r["amount"] for r in mine["records"]], [50000.0, 15000.0])
            check("the law figure carries counsel's mark", "counsel" in read["law"][0], True)
            check("it says it is an estimate and what is left out", (read["estimate"], len(read["not_modelled"]) > 3), (True, True))
            firm_view = await ex(users["cora"]).execute("read_gain_budget", {})
            check("the firm's view counts them", (firm_view["applies"], firm_view["counts"]["over"] >= 1), (True, True))
            page = await route.read(household=sharma.id, tax_year=None, user=ann, firm=india, session=s)
            check("the page reads the same", [r["left"] for r in page["taxpayers"]], [r["left"] for r in read["taxpayers"]])
            await refused("another firm reads nothing", ex(users["oann"]).execute("read_gain_budget", {"household_id": str(sharma.id)}), "access denied")
            await refused("a year badly written", ex(ann).execute("read_gain_budget", {"tax_year": "next"}), "written like")

            print("\n=== Outside India, as before ===")
            chen = await family(nz, "The Chen Family")
            wei = await person(nz, chen, "Wei Chen")
            mz, az = await book(nz, wei, "Wei one", nz_core.id, constraints={"cgt_budget": 5000}, units=1000, instrument_=nz_eq)
            await sold(az, 4000, instrument_=nz_eq)
            before = await sensed(nz, mz)
            # A household taxed in New Zealand carries no gain budget at all (B-704): a gain on shares held on capital
            # account is not taxed there. This section used to take New Zealand as its example of a budget applied whole.
            check("a New Zealand taxpayer's stored budget is not carried, and it says why",
                  (before["cgt_budget"], before["gain_budget"], bool(before.get("gain_budget_off"))), (None, None, True))
            rec = await propose(nz, mz)
            check("the proposal carries no taxpayer block and no budget", ("gain_budget" in rec.payload, rec.payload["cgt_budget"]), (False, None))
            check("a revision's figure is not carried either", (await sensed(nz, mz, cgt_budget=9000))["cgt_budget"], None)
            # Elsewhere, as before: a household of the same firm taxed in the UK.
            hart = await family(nz, "The Hartley Family")
            hart.values = {"jurisdiction": "UK"}
            james = await person(nz, hart, "James Hartley")
            mu, _au = await book(nz, james, "James one", nz_core.id, constraints={"cgt_budget": 5000}, units=1000, instrument_=nz_eq)
            there = await sensed(nz, mu)
            check("the mandate's budget applies whole, with nothing netted off", (there["cgt_budget"], there["gain_budget"]), (5000, None))
            check("a revision's figure replaces it as before", (await sensed(nz, mu, cgt_budget=9000))["cgt_budget"], 9000)
            shown = await card(users["nann"], "execute_orders", sell(mz, 900, "NZEQ"))
            check("a direct order reads no budget", said_budget(shown), "")
            check("nothing to review", await gb.review_orders(s, nz, rec.payload["order_set"]), [])
            await refused("none is recorded there", ex(users["nann"]).preview_change("record_gain_budget", {**terms, "person_id": str(wei.id)}),
                          "taxed in India")
            read = await ex(users["nann"]).execute("read_gain_budget", {"household_id": str(chen.id)})
            check("and the read says it does not apply", read["applies"], False)

            print("\n=== Revising from the studio (B-457) ===")
            from app.api import studio
            out = await studio.revise_recommendation(rec.id, studio.ReviseIn(note="Hold the gain lower", cgt_budget=4000),
                                                     user=users["nann"], firm=nz, db=s)
            await s.flush()
            await s.refresh(rec)
            now_open = (await s.execute(select(Recommendation).where(
                Recommendation.subject_id == mz.id, Recommendation.agent_key == AgentKey.DRIFT_REBALANCING,
                Recommendation.status == "proposed"))).scalars().all()
            check("the original is closed as superseded", (rec.status, (rec.decision_note or "").startswith("Superseded")), ("dismissed", True))
            check("and one new proposal stands in its place", [(r.id != rec.id, r.payload.get("revised_from")) for r in now_open], [(True, str(rec.id))])
            check("the revise says what it raised", bool(out.get("new_recommendation")), True)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for label in FAIL:
        print(f"  FAILED: {label}")
    return 1 if FAIL else 0


async def orders_count(s, account) -> int:
    return (await s.execute(select(func.count()).select_from(Order).where(Order.account_id == account.id))).scalar_one()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
