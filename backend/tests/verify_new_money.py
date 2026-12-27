"""New money first (B-435): drift closed by free cash and registered SIP flow before any trim sale.

    python -m tests.verify_new_money

Against a throwaway SQLite database, with the model and the research store stubbed, this checks that:

  - with no trim the optimiser buys from cash and sells only what the IPS or an exclusion requires;
  - the SIP flow is the registrations' schedule, step-ups included, and a missed, unfit-mandate, barred or ended SIP is
    not counted, with why;
  - the months to inside the bands match a hand calculation, as registered and redirected;
  - with no months recorded the sales are proposed as before, and the figures are shown beside them;
  - within the recorded months no holding is trimmed; once they have passed, or equity is over its capacity ceiling, or
    cash is under the IPS floor, the sales return;
  - cash held back for a payment is not free;
  - approval raises one task, changes no SIP, asks no consent for an empty set, and rolls back;
  - the read tool, the Confirm card and the recording are role checked, for India only, and no client holds either.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents import drift_rebalancing as drift
from app.atlas import narration, runtime
from app.atlas.base import Subject
from app.aurea_core import construction_scoreboard as cs
from app.aurea_core import firm_time, new_money, risk_profile, sip_step_up
from app.aurea_core.rebalancing import Lot, Position, optimise
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, tools_for_role
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.follow_ups import derive
from app.models.cash_movement import CashRequest
from app.models.consent import TradeConsent
from app.models.consent_registry import ConsentRecord
from app.models.construction_scoreboard import BandObservation
from app.models.engagement import Task
from app.models.enums import AgentKey, HumanAction, MarketType, UserRole
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.india_batch_a import DebitMandate
from app.models.india_rem_e import AgreementContent
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.sip import Sip
from app.models.tenant import Firm
from app.models.trading import Order

PASS, FAIL = [], []
R = UserRole


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, new_money.NewMoneyError) as e:
        said = str(e)
        ok = all(c.lower() in said.lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {said[:200]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def position(symbol, cls, value, *, excluded=False, protected=False):
    return Position(holding_id=symbol, instrument_id=symbol, symbol=symbol, name=symbol, asset_class=cls, market_value=value,
                    price=100.0, cost_basis=value * 0.8, account_id="a", custodian="X", excluded=excluded, protected=protected,
                    lots=[Lot(value / 100.0, 80.0)])


def sides(orders):
    return [(o.side, o.symbol, round(o.quantity, 3)) for o in orders]


def pure() -> None:
    print("\n=== The optimiser with no trim ===")
    book = [position("EQ", "equity", 700_000), position("DEBT", "fixed_income", 200_000)]
    target = {"equity": 0.6, "fixed_income": 0.4}
    free = {"fee_rate": 0, "fee_minimum": 0}
    full = optimise(positions=book, target_weights=target, cash=100_000, **free)
    check("trimmed as before", sides(full.orders), [("sell", "EQ", 1000.0), ("buy", "DEBT", 2000.0)])
    only = optimise(positions=book, target_weights=target, cash=100_000, trim=False, **free)
    check("cash alone yields buys only", sides(only.orders), [("buy", "DEBT", 1000.0)])
    check("and the shortfall says nothing is trimmed for it", any("no holding is trimmed" in x for x in only.limitations), True)
    check("it still reads as drifted", (only.drifted, only.needs_rebalance), (True, True))
    filled = optimise(positions=[position("EQ", "equity", 600_000), position("DEBT", "fixed_income", 200_000)],
                      target_weights=target, cash=200_000, **free)
    check("drift that is only uninvested cash is buys only", sides(filled.orders), [("buy", "DEBT", 2000.0)])
    kept = optimise(positions=book, target_weights=target, cash=100_000, held_back=60_000, trim=False, **free)
    check("cash held back is not spent", sides(kept.orders), [("buy", "DEBT", 400.0)])
    must = optimise(positions=book, target_weights=target, cash=0.0, restricted={"EQ"}, trim=False, **free)
    check("a holding the IPS restricts is still sold", sides(must.orders)[0], ("sell", "EQ", 7000.0))
    limit = optimise(positions=book, target_weights=target, cash=0.0, max_position=0.7, trim=False, **free)
    check("and one over its position limit is sold down to it", sides(limit.orders)[0], ("sell", "EQ", 700.0))
    split = [position("EQ", "equity", 650_000), position("SIN", "equity", 50_000, excluded=True), position("DEBT", "fixed_income", 200_000)]
    out = optimise(positions=split, target_weights=target, cash=100_000, trim=False, **free)
    check("an excluded holding in a class that is over is still sold, and nothing else",
          [(o.side, o.symbol) for o in out.orders], [("sell", "SIN"), ("buy", "DEBT")])
    private = optimise(positions=[position("EQ", "equity", 900_000),
                                  Position("p", "PVT", "PVT", "PVT", "alternatives", 0.0, 100.0, 0, "a", "X", tradeable=False)],
                       target_weights={"equity": 0.7, "alternatives": 0.3}, cash=0, trim=False, **free)
    check("a sleeve nothing can fill is named on the result", private.cannot_fill, ["alternatives"])

    print("\n=== Where redirected flow goes ===")
    values = {"equity": 700.0, "fixed_income": 300.0, "cash": 0.0}
    put = new_money.redirected(values, target, 60.0, {"equity", "fixed_income"})
    check("all to the class under target", {c: round(v, 2) for c, v in put.items()}, {"fixed_income": 60.0})
    two = new_money.redirected({"equity": 800.0, "fixed_income": 150.0, "commodity": 50.0},
                               {"equity": 0.6, "fixed_income": 0.3, "commodity": 0.1}, 100.0, {"equity", "fixed_income", "commodity"})
    check("shared by how short each is (180 and 60 of 1,100)", {c: round(v, 2) for c, v in two.items()},
          {"commodity": 25.0 * 1.0, "fixed_income": 75.0})
    check("none to a class over its target, even when it is all that can be bought",
          new_money.redirected(values, target, 60.0, {"equity"}), None)
    over = new_money.redirected(values, target, 600.0, {"equity", "fixed_income"})
    check("a large flow keeps the weights and overfills nothing", round(sum(over.values()), 2), 600.0)

    today = date(2026, 3, 20)
    check("months from today", [new_money.month_of(d, today) for d in (date(2026, 3, 25), date(2026, 4, 5), date(2026, 4, 25), date(2026, 5, 5))],
          [1, 1, 2, 2])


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
            nz = Firm(id=uuid.uuid4(), name="Tui", slug="tui", jurisdiction="NZ", regulator="FMA", base_currency="NZD",
                      settings={"execution": zero})
            s.add_all([india, nz])
            await s.flush()
            today = firm_time.today(india)
            users = {}
            for key, role, f in (("ann", R.ADVISER, india), ("para", R.PARAPLANNER, india), ("cora", R.COMPLIANCE, india),
                                 ("rita", R.RESEARCH_CIO, india), ("adm", R.ADMIN, india), ("cli", R.CLIENT, india),
                                 ("nann", R.ADVISER, nz)):
                users[key] = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t.test", full_name=key.title(), hashed_password="x",
                                  role=role, is_active=True)
                s.add(users[key])
            await s.flush()
            ann = users["ann"]

            def ex(u):
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            async def card(u, tool, inputs) -> dict:
                return {r["label"]: r["value"] for r in (await ex(u).preview_change(tool, inputs))["rows"]}

            async def instrument(f, symbol, cls, tags):
                i = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol=symbol, name=f"{symbol} Fund", asset_class=cls,
                               market_type=MarketType.PUBLIC, currency=f.base_currency, values_tags=tags)
                s.add(i)
                await s.flush()
                s.add(Price(firm_id=f.id, instrument_id=i.id, as_of=today, close=100, currency=f.base_currency, source="amfi", is_real=True))
                return i

            eq = await instrument(india, "EQ", "equity", {"tax_class": "equity_fund", "amfi_code": "100001", "fund_plan": "direct"})
            debt = await instrument(india, "DEBT", "fixed_income", {"tax_class": "specified_fund", "amfi_code": "100002", "fund_plan": "direct"})
            nzq = await instrument(nz, "NZEQ", "equity", {"tax_class": "listed_equity"})
            nzb = await instrument(nz, "NZB", "fixed_income", {"tax_class": "listed_equity"})

            models = {}
            for f, a, b in ((india, eq, debt), (nz, nzq, nzb)):
                m = ModelPortfolio(id=uuid.uuid4(), firm_id=f.id, name=f"{f.slug} sixty forty", drift_band=0.05)
                s.add(m)
                await s.flush()
                s.add_all([TargetAllocation(firm_id=f.id, model_id=m.id, asset_class="equity", target_weight=0.6, instrument_id=a.id),
                           TargetAllocation(firm_id=f.id, model_id=m.id, asset_class="fixed_income", target_weight=0.4, instrument_id=b.id)])
                models[f.id] = m

            async def book(name, *, f=None, cash=100_000, track="pms_discretionary", capacity="high", sips=(), pair=None):
                f = f or india
                first, second = pair or (eq, debt)
                h = Household(id=uuid.uuid4(), firm_id=f.id, name=f"The {name} Family", values={})
                s.add(h)
                await s.flush()
                p = Person(id=uuid.uuid4(), firm_id=f.id, household_id=h.id, full_name=name,
                           profile={"tax": {"regime": "new", "marginal_rate": 0.30, "annual_income": 6_000_000}})
                s.add(p)
                await s.flush()
                if f is india:
                    await risk_profile.submit(s, h.id, {q["key"]: q["options"][1] for q in risk_profile.QUESTIONS},
                                              firm_id=f.id, by="test", role="adviser")
                    for kind in ("advisory_agreement", "ai_use_disclosure", "investor_charter", "risk_profile"):
                        s.add(ConsentRecord(firm_id=f.id, household_id=h.id, kind=kind, status="granted", given_by=name,
                                            given_on=firm_time.today(f), method="e_signature", evidence="Signed pack", recorded_by="test"))
                    s.add(AgreementContent(firm_id=f.id, household_id=h.id, annexure_a=True, mitc=True, source="person",
                                           source_document="Signed pack", recorded_by="test"))
                m = Mandate(id=uuid.uuid4(), firm_id=f.id, person_id=p.id, name=f"{name} managed", mandate_type="advisory",
                            model_portfolio_id=models[f.id].id, suitability={"capacity_for_loss": capacity},
                            constraints={"service_track": track} if f is india else {})
                s.add(m)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=f.id, mandate_id=m.id, name=f"{name} folio", currency=f.base_currency,
                            custodian="CAMS", cash_balance=cash)
                s.add(a)
                await s.flush()
                for i, units in ((first, 7000), (second, 2000)):
                    holding = Holding(id=uuid.uuid4(), firm_id=f.id, account_id=a.id, instrument_id=i.id, quantity=units,
                                      market_value=units * 100, cost_basis=units * 80)
                    s.add(holding)
                    await s.flush()
                    s.add(TaxLot(firm_id=f.id, holding_id=holding.id, quantity=units, cost_per_unit=80, acquired_on=today - timedelta(days=500)))
                rows = []
                for spec in sips:
                    i, amount = spec[0], spec[1]
                    terms = {"history": [], **(spec[2] if len(spec) > 2 else {})}
                    row = Sip(id=uuid.uuid4(), firm_id=f.id, account_id=a.id, instrument_id=i.id, amount=amount, day_of_month=5,
                              starts_on=today - timedelta(days=100), evidence_ref="Signed registration", recorded_by="test", **terms)
                    s.add(row)
                    rows.append(row)
                await s.flush()
                return h, m, a, rows

            both = ((eq, 20_000), (debt, 40_000))

            async def run(m, f=None, *, require_human=True):
                await runtime.run_agent(s, firm=f or india, agent_key=AgentKey.DRIFT_REBALANCING, subject=Subject("mandate", m.id, m.name),
                                        trigger="manual", require_human=require_human)
                await s.flush()
                return (await s.execute(select(Recommendation).where(
                    Recommendation.subject_id == m.id, Recommendation.agent_key == AgentKey.DRIFT_REBALANCING,
                    Recommendation.status == "proposed"))).scalar_one_or_none()

            def orders_of(rec):
                return [(o["side"], o["symbol"], o["quantity"]) for o in rec.payload["order_set"]]

            async def record_months(m, n, reason="Client is investing monthly"):
                await new_money.set_months(s, india, R.ADVISER, by="ann@t.test", mandate_id=str(m.id), months=n, reason=reason)

            async def sip_state():
                rows = (await s.execute(select(Sip).order_by(Sip.id))).scalars().all()
                return [(str(r.id), float(r.amount), str(r.instrument_id), r.ended_on, r.last_month, len(r.history or [])) for r in rows]

            async def tasks_of(h):
                return (await s.execute(select(Task).where(Task.household_id == h.id, Task.source == new_money.TASK_SOURCE)
                                        .order_by(Task.created_at))).scalars().all()

            print("\n=== The SIP flow ===")
            h0, m0, a0, rows0 = await book("Flow", sips=(
                (eq, 10_000, {"step_up_percent": 10, "step_up_every_months": 6}),
                (debt, 20_000, {"history": [{"status": "missed", "on": (today - timedelta(days=20)).isoformat(), "reason": "short of cash"}]}),
                (debt, 30_000, {"ended_on": today}),
                (debt, 5_000, {"ends_on": today - timedelta(days=1)})))
            got = await new_money.flows(s, india, m0, barred={}, today=today)
            check("only the live SIP with its last instalment bought is counted", [x["symbol"] for x in got["counted"]], ["EQ"])
            stepped = got["counted"][0]
            terms = sip_step_up.terms(rows0[0])
            check("each instalment is the registration's, step-ups included",
                  all(i["amount"] == sip_step_up.amount_on(terms, date.fromisoformat(i["on"])) for i in stepped["schedule"]), True)
            check("one a month", [i["month"] for i in stepped["schedule"]], list(range(1, 37)))
            check("a year of it by hand", new_money.flow_by(got["counted"], 12)["equity"],
                  round(sum(sip_step_up.amount_on(terms, date.fromisoformat(i["on"])) for i in stepped["schedule"][:12]), 2))
            check("no debit mandate on file is said, not a no", "debit mandate not on file" in stepped["note"], True)
            check("a missed one is named with why", [("missed" in x["why"], "short of cash" in x["why"]) for x in got["left_out"]], [(True, True)])
            barred = await new_money.flows(s, india, m0, barred={eq.id: "closed to purchases"}, today=today)
            check("a barred fund's SIP is not counted", (barred["counted"], any("closed to purchases" in x["why"] for x in barred["left_out"])), ([], True))

            def debit(account, ref, *, limit=10_500, status="active"):
                return DebitMandate(firm_id=india.id, account_id=account.id, reference=ref, mandate_type="nach", kind="registered",
                                    per_debit_limit=limit, starts_on=today - timedelta(days=100), status=status,
                                    source_document="Registration", recorded_by="test", event_on=today)

            s.add(debit(a0, "UMRN1"))
            await s.flush()
            limited = (await new_money.flows(s, india, m0, barred={}, today=today))["counted"][0]
            check("instalments above the debit mandate's limit are not counted",
                  (max(i["amount"] for i in limited["schedule"]) <= 10_500, "not counted" in limited["note"]), (True, True))
            h9, m9, a9, _ = await book("Paused", sips=((debt, 20_000),))
            s.add(debit(a9, "UMRN2", limit=50_000, status="paused"))
            await s.flush()
            paused = await new_money.flows(s, india, m9, barred={}, today=today)
            check("a paused debit mandate's SIP is not counted", (paused["counted"], "paused" in paused["left_out"][0]["why"]), ([], True))

            print("\n=== A governed model's lines (B-432) ===")
            second = await instrument(india, "EQ2", "equity", {"tax_class": "equity_fund", "amfi_code": "100004", "fund_plan": "direct"})

            def choice(i, bar=None):
                return {"symbol": i.symbol, "instrument_id": str(i.id), "bar": bar}

            lines = [{"asset_class": "equity", "line": choice(eq, ["shelf", "closed"]), "substitute": choice(second)},
                     {"asset_class": "fixed_income", "line": choice(debt), "substitute": None}]
            look = dict(positions=[], picks=[], exclusions=set(), barred={}, restricted=[], max_position=None, cash=0.0)
            offered = await new_money.fillable(s, india, m0, lines=lines, **look)
            check("a SIP goes to the line, else its substitute",
                  {c: [(f["symbol"], f["line"]) for f in rows] for c, rows in offered.items()},
                  {"equity": [("EQ2", "EQ")], "fixed_income": [("DEBT", "DEBT")]})
            offered = await new_money.fillable(s, india, m0, lines=lines, **{**look, "barred": {debt.id: "closed"}})
            check("never a fund the shelf bars", sorted(offered), ["equity"])

            def line_row(symbol, target, after):
                return {"asset_class": "equity", "symbol": symbol, "off_model": False, "target": target, "after": after}

            governed = SimpleNamespace(total_value=1000.0, schemes=[line_row("A", 0.3, 0.1), line_row("B", 0.1, 0.05)])
            funds = [{"symbol": x, "name": x, "line": x} for x in ("A", "B")]
            check("a class's amount is shared by what each line is short (230 and 60)",
                  [(x["symbol"], x["monthly"]) for x in new_money._schemes(governed, "equity", funds, 290.0, 1100.0)],
                  [("A", 230.0), ("B", 60.0)])

            print("\n=== No months recorded: sales as before, figures beside them ===")
            h1, m1, a1, _ = await book("Rao", sips=both)
            rec = await run(m1)
            found = rec.payload["new_money"]
            check("sales as before", orders_of(rec), [("sell", "EQ", 1000.0), ("buy", "DEBT", 2000.0)])
            check("nothing is held back, and why", (found["deferred"], found["basis"], "no waiting months" in found["why_sales"]), (False, None, True))
            check("months by hand: three as registered, two redirected",
                  (found["months"]["as_registered"], found["months"]["redirected"]), (3, 2))
            check("free cash used", (found["free_cash"], found["free_cash_used"], found["monthly"]), (100_000.0, 100_000.0, 60_000.0))
            check("the redirection by class and scheme",
                  [(r["asset_class"], r["now_monthly"], r["suggested_monthly"], [x["symbol"] for x in r["schemes"]]) for r in found["split"]],
                  [("equity", 20_000.0, 0.0, []), ("fixed_income", 40_000.0, 60_000.0, ["DEBT"])])
            classes = {c["asset_class"]: c for c in found["classes"]}
            check("equity now, after free cash, and after two months redirected",
                  (classes["equity"]["now"], classes["equity"]["after_new_money"], classes["equity"]["redirected"], found["at_month"]),
                  (0.7, 0.7, 0.625, 2))
            check("no task to raise", found["follow_up"], None)

            print("\n=== Within the recorded months: no trim ===")
            await record_months(m1, 2)
            before = await sip_state()
            again = await run(m1)
            found = again.payload["new_money"]
            check("the same open proposal is brought up to date", (again.id == rec.id, (await s.execute(select(func.count()).select_from(
                Recommendation).where(Recommendation.subject_id == m1.id, Recommendation.status == "proposed"))).scalar_one()), (True, 1))
            check("buys from free cash only", orders_of(again), [("buy", "DEBT", 1000.0)])
            check("held back for a redirection", (found["deferred"], found["basis"], found["follow_up"]["kind"]), (True, "redirected", "redirect"))
            check("the words say no trim sale", again.summary.startswith("No trim sale"), True)
            figs = narration.rebalance_figures(again.payload)
            check("the run card carries it", (figs["new_money"]["basis"], figs["gain"]), ("redirected", 0))
            listed = next(r for r in (await ex(ann).read_recommendations({}))["recommendations"] if r["id"] == str(again.id))
            check("and the proposals list", listed["new_money"]["basis"], "redirected")
            shown = await card(ann, "decide_recommendation", {"recommendation_id": str(again.id), "action": "approve"})
            check("the approval card says no trim and what approving adds",
                  ("No trim sale" in shown["New money first"], "no SIP is changed" in shown["On approval"]), (True, True))
            await runtime.decide(s, firm=india, recommendation=again, action=HumanAction.APPROVE, actor_id=ann.id, actor_label="ann@t.test")
            tasks = await tasks_of(h1)
            check("approval raises one redirect task, due in a week",
                  ([(t.title, t.due_date) for t in tasks], "record_sip" in tasks[0].detail),
                  ([(f"Redirect SIPs: {m1.name}", today + timedelta(days=7))], True))
            check("the buy was placed", (await s.execute(select(func.count()).select_from(Order).where(Order.recommendation_id == again.id))).scalar_one(), 1)
            check("the result names the task", "No SIP was changed" in again.payload["execution_result"]["note"], True)
            check("approval writes no SIP", await sip_state(), before)

            h2, m2, a2, _ = await book("Iyer", sips=both)
            await record_months(m2, 3)
            rec = await run(m2)
            check("three months: the SIPs as registered are enough", (rec.payload["new_money"]["basis"], rec.payload["new_money"]["follow_up"]["kind"],
                                                                      rec.payload["new_money"]["split"]), ("as_registered", "watch", []))
            h3, m3, a3, _ = await book("Nair", sips=both)
            await record_months(m3, 1)
            rec = await run(m3)
            check("one month is not enough: sales as before",
                  (orders_of(rec), "within the 1 month" in rec.payload["new_money"]["why_sales"]),
                  ([("sell", "EQ", 1000.0), ("buy", "DEBT", 2000.0)], True))

            print("\n=== When the sales come back ===")
            h4, m4, a4, _ = await book("Das", sips=both)
            await record_months(m4, 5)
            s.add(BandObservation(firm_id=india.id, mandate_id=m4.id, term="equity", first_seen=today - timedelta(days=95), last_seen=today))
            await s.flush()
            rec = await run(m4)
            window = rec.payload["new_money"]["window"]
            check("months run from the day it was first seen outside", (window["left"], window["observed"], rec.payload["new_money"]["deferred"]),
                  (2, True, True))
            await record_months(m4, 3)
            rec = await run(m4)
            check("once they have passed the sales are proposed",
                  (rec.payload["new_money"]["deferred"], "have passed" in rec.payload["new_money"]["why_sales"], orders_of(rec)[0][0]),
                  (False, True, "sell"))
            h5, m5, a5, _ = await book("Bose", capacity="low", sips=both)
            await record_months(m5, 12)
            rec = await run(m5)
            check("equity over its capacity ceiling does not wait",
                  (rec.payload["new_money"]["deferred"], "capacity ceiling" in rec.payload["new_money"]["why_sales"]), (False, True))
            h6, m6, a6, _ = await book("Sen")
            await record_months(m6, 12)
            rec = await run(m6)
            check("no SIP counted: sales as before",
                  (rec.payload["new_money"]["deferred"], rec.payload["new_money"]["why_sales"], orders_of(rec)[0]),
                  (False, "no SIP flow is counted on this mandate", ("sell", "EQ", 1000.0)))
            sensed = {"record": {"months": 12}, "window": {"months": 12, "left": 12, "since": today.isoformat()},
                      "flows": {"counted": [], "left_out": []}}
            base = optimise(positions=[position("EQ", "equity", 700_000), position("DEBT", "fixed_income", 290_000)],
                            target_weights={"equity": 0.6, "fixed_income": 0.4}, cash=10_000, trim=False, min_cash=0.05)
            floor = new_money.assess(read=sensed, base=base, drifted=True, drift_band=0.05, class_bands=None, cash=10_000, held_back=0,
                                     min_cash=0.05, equity_max=1.0, fillable={}, today=today)
            check("cash under the IPS floor does not wait", (floor["deferred"], floor["why_sales"], floor["free_cash"]),
                  (False, "cash is under the floor in the IPS", 0.0))

            print("\n=== Cash held back is not free ===")
            h7, m7, a7, _ = await book("Roy", sips=both)
            s.add(CashRequest(firm_id=india.id, account_id=a7.id, kind="withdrawal", amount=60_000, payee="Roy", reason="School fees",
                              requested_by="x"))
            await s.flush()
            await record_months(m7, 6)
            rec = await run(m7)
            check("only what is left over a payment buys", (rec.payload["new_money"]["free_cash"], orders_of(rec)),
                  (40_000.0, [("buy", "DEBT", 400.0)]))

            print("\n=== Nothing to buy: a task and no consent to ask ===")
            h8, m8, a8, _ = await book("Pillai", cash=0, track="investment_adviser", sips=both)
            await record_months(m8, 3)
            rec = await run(m8)
            found = rec.payload["new_money"]
            check("no order at all, redirected in three months, seven as registered",
                  (orders_of(rec), found["months"]["redirected"], found["months"]["as_registered"]), ([], 3, 7))
            shown = await card(ann, "decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"})
            check("its card says what approving does", ("task" in shown["On approval"], "No trim sale" in shown["New money first"]), (True, True))
            before = await sip_state()
            await runtime.decide(s, firm=india, recommendation=rec, action=HumanAction.APPROVE, actor_id=ann.id, actor_label="ann@t.test")
            check("approved, with a task, no consent asked and no order",
                  (str(rec.status), len(await tasks_of(h8)),
                   (await s.execute(select(func.count()).select_from(TradeConsent).where(TradeConsent.recommendation_id == rec.id))).scalar_one(),
                   (await s.execute(select(func.count()).select_from(Order).where(Order.recommendation_id == rec.id))).scalar_one()),
                  ("approved", 1, 0, 0))
            check("and no SIP written", await sip_state(), before)
            check("while the task stands nothing is raised again", await run(m8), None)
            await runtime.rollback(s, firm=india, recommendation=rec, actor_id=ann.id, actor_label="ann@t.test")
            check("rolling back takes the task off the list", [str(t.status) for t in await tasks_of(h8)], ["dismissed"])
            back = await run(m8)
            check("and a later run raises it again", back is not None and back.payload["new_money"]["deferred"], True)
            await runtime.decide(s, firm=india, recommendation=back, action=HumanAction.DISMISS, actor_id=ann.id, actor_label="ann@t.test")
            check("a dismissal adds no task", [str(t.status) for t in await tasks_of(h8)], ["dismissed"])

            print("\n=== With consent still to come ===")
            h10, m10, a10, _ = await book("Menon", track="investment_adviser", sips=both)
            await record_months(m10, 2)
            rec = await run(m10)
            before = await sip_state()
            await runtime.decide(s, firm=india, recommendation=rec, action=HumanAction.APPROVE, actor_id=ann.id, actor_label="ann@t.test")
            waiting = (await s.execute(select(TradeConsent).where(TradeConsent.recommendation_id == rec.id))).scalar_one()
            check("the task is raised at approval while the buy waits for consent",
                  (len(await tasks_of(h10)), waiting.status, len(waiting.orders), await sip_state() == before), (1, "awaiting", 1, True))
            await runtime.client_response(s, firm=india, recommendation=rec, given=True, channel="simulated", evidence_ref=None,
                                          note=None, actor_label="ann@t.test")
            check("consent places the buy and adds no second task",
                  (len(await tasks_of(h10)), (await s.execute(select(func.count()).select_from(Order).where(Order.recommendation_id == rec.id))).scalar_one()),
                  (1, 1))

            print("\n=== Outside India ===")
            hn, mn, an, _ = await book("Ngata", f=nz, pair=(nzq, nzb))
            rec = await run(mn, nz)
            # A New Zealand taxpayer carries no gain budget since B-704, so the sale is no longer cut to 750 units by one.
            check("a New Zealand run reads no new money, and is held to no gain budget", (orders_of(rec), "new_money" in rec.payload),
                  ([("sell", "NZEQ", 999.9999), ("buy", "NZB", 1999.9998)], False))

            print("\n=== B-453: an ungoverned mandate holding only cash ===")
            hc, mc, ac, _ = await book("Cashonly", f=nz, pair=(nzq, nzb))
            for row in (await s.execute(select(Holding).where(Holding.account_id == ac.id))).scalars().all():
                await s.delete(row)
            await s.flush()
            rec = await run(mc, nz)
            check("it buys", bool(rec and [o for o in rec.payload["order_set"] if o["side"] == "buy"]), True)
            check("and every order names the account its cash is in", sorted({o["account_id"] for o in rec.payload["order_set"]}) if rec else None,
                  [str(ac.id)])

            print("\n=== The tools ===")
            h11, m11, a11, _ = await book("Gupta", sips=both)
            terms = {"mandate_id": str(m11.id), "months": 2, "reason": "Investing monthly; avoid selling"}
            read = await ex(users["cora"]).execute("read_new_money", {"mandate_id": str(m11.id)})
            check("the read: figures, no record", (read["applies"], read["record"], read["found"]["months"]["redirected"]), (True, None, 2))
            check("said with figures, flat prices and nothing changed",
                  all(x in read["message"] for x in ("redirected 2 month(s)", "No waiting months", "flat", "Nothing was sold, placed or changed")), True)
            shown = await card(ann, "set_new_money_months", terms)
            check("the card names before, after, the figures and the effect",
                  (shown["Months to wait"], "redirected 2 month(s)" in shown["Today"], "No SIP is changed" in shown["Effect"]),
                  ("Not recorded becomes 2 month(s)", True, True))
            check("the card writes nothing", new_money.record(m11), None)
            for label, change, said in (("no months", {"months": None}, "no default"), ("a word", {"months": "soon"}, "no default"),
                                        ("too long", {"months": 37}, "to 36"), ("negative", {"months": -1}, "to 36"),
                                        ("no reason", {"reason": ""}, "reason")):
                await refused(label, ex(ann).preview_change("set_new_money_months", {**terms, **change}), said)
            for who in ("para", "cora", "adm", "cli"):
                await refused(f"{who} records none", ex(users[who]).preview_change("set_new_money_months", terms), "adviser records")
            await refused("outside India", ex(users["nann"]).preview_change("set_new_money_months", {**terms, "mandate_id": str(mn.id)}), "taxed in India")
            await refused("another firm's mandate", ex(users["nann"]).read_new_money({"mandate_id": str(m11.id)}), "not found")
            for who in ("cli", "rita"):
                await refused(f"{who} reads none", ex(users[who]).read_new_money({"mandate_id": str(m11.id)}), "advise, trade or supervise")
            outside = await ex(users["nann"]).read_new_money({"mandate_id": str(mn.id)})
            check("the read outside India works nothing out", (outside["applies"], "Indian firm" in outside["message"]), (False, True))
            check("who holds them",
                  (TOOLS["read_new_money"].change_state, TOOLS["set_new_money_months"].change_state, TOOLS["set_new_money_months"].roles_required,
                   [t for t in ("read_new_money", "set_new_money_months") if t in CLIENT_TOOLS or t in tools_for_role(R.CLIENT)]),
                  (ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION, {R.ADVISER}, []))
            done = await ex(ann).execute("set_new_money_months", terms)
            check("recorded with who and why", (new_money.record(m11)["months"], new_money.record(m11)["reason"], done["found"]["deferred"]),
                  (2, terms["reason"], True))
            check("on the ledger once", (await s.execute(select(func.count()).select_from(LedgerEntry).where(
                LedgerEntry.firm_id == india.id, LedgerEntry.event_type == "new_money_months_recorded",
                LedgerEntry.content["mandate_id"].as_string() == str(m11.id)))).scalar_one(), 1)
            await refused("the same months twice", ex(ann).preview_change("set_new_money_months", terms), "already recorded")
            off = await ex(ann).execute("set_new_money_months", {**terms, "months": 0, "reason": "Sell as usual"})
            check("0 records that sales do not wait", (off["found"]["deferred"], "not to wait" in off["found"]["why_sales"]), (False, True))
            check("follow-ups are offered", [bool(derive(R.ADVISER, [{"tool": t, "tool_key": t, "inputs": {}, "result": done}], india=True))
                                             for t in ("read_new_money", "set_new_money_months")], [True, True])

            print("\n=== The scoreboard ===")
            view = await cs.view(s, india, role=R.ADMIN, user_id=users["adm"].id)
            drifted = next(m for m in view["metrics"] if m["key"] == "drift_compliance")
            counted = drifted["data"]["new_money"]
            check("it counts the proposals worked new money first",
                  (counted["read"] >= 5, counted["waited"] >= 3, counted["read"] > counted["waited"],
                   any(c.startswith("New money first:") for c in drifted["chips"]),
                   "Whether SIP flow later closed a drift is not measured" in drifted["missing"]), (True, True, True, True, True))
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
