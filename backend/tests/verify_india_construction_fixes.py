"""The India rebalance defects (B-425): fund units, a model's nominations, and a gain budget nobody recorded.

    python -m tests.verify_india_construction_fixes

Against a throwaway SQLite database, with the model and the research store stubbed, this checks that:

  - on an Indian book a mutual fund scheme is sold and bought in units to three decimals, while a share and an
    exchange-listed fund stay whole, in the rebalancer, at settlement and in the exemption harvest; elsewhere the
    rebalancer carries four decimals as before;
  - setting a model's weights keeps what it buys, a class may have several lines, the weights are still summed, and
    a change that would drop or guess a nomination is refused, from the conversation and from the page alike;
  - an Indian mandate with no gain budget recorded is proposed with none and breaches nothing, a budget the mandate or
    the firm saved is applied, and a firm elsewhere takes the platform's default as before;
  - onboarding writes an Indian mandate no budget the intake did not give;
  - the backfill removes an old 10,000 budget only where the onboarding that wrote it records none and nothing shows a
    person setting it, leaves every other one with its reason, touches only the Indian demonstration firm, and a second
    run changes nothing (B-459).
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents import drift_rebalancing as drift
from app.agents import onboarding as onb
from app.api import portfolios
from app.atlas import runtime
from app.atlas.base import Subject
from app.aurea_core import firm_time, platform_admin, rulebook, tax_habits, tax_india as ti
from app.aurea_core.rebalancing import Lot, Position, indian_unit_dp, optimise
from app.core import foundation
from app.core.db import Base
from app.core.security import hash_password
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.compliance import ComplianceCheck
from app.models.enums import AgentKey, AutonomyTier, HumanAction, MarketType, UserRole
from app.models.governance import AgentRun, LedgerEntry, Recommendation
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import AuditEvent, User
from app.models.onboarding import OnboardingCase
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.tenant import AgentConfig, Firm
from app.provenance import ledger
from seed import india_b425

PASS, FAIL = [], []
R = UserRole


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except Exception as e:  # noqa: BLE001 - the tool and the route refuse with their own types
        said = str(getattr(e, "detail", e))
        ok = isinstance(e, (ExecutorError,)) or getattr(e, "status_code", None) is not None
        ok = ok and all(c.lower() in said.lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {said[:150]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def three_dp(q: float) -> bool:
    return abs(q * 1000 - round(q * 1000)) < 1e-6


def whole(q: float) -> bool:
    return float(q).is_integer()


# ── The solver and the harvest, with no database ─────────────────────────────────────────────

def units() -> None:
    print("\n=== Which instruments trade in fractions ===")
    fund = {"amfi_code": "122639", "fund_plan": "direct"}
    check("a scheme with an AMFI code is three decimals", indian_unit_dp("PPFAS-FLEXI-DIRECT", None, fund), 3)
    check("so is a scheme known by its plan alone", indian_unit_dp("NARMADA-FLEXI-DEMO", None, {"fund_plan": "direct"}), 3)
    check("a share is whole", indian_unit_dp("INFY.NS", "INFY.NS", {"tax_class": "listed_equity"}), 0)
    check("a listed ETF is whole even with a scheme code", indian_unit_dp("NIFTYBEES.NS", None, {"amfi_code": "140084"}), 0)
    check("with nothing on file it is whole", indian_unit_dp("ABC", None, None), 0)

    print("\n=== A fund sale and buy carry three decimals; a share stays whole ===")
    today = firm_time.today(Firm(jurisdiction="IN", settings={"timezone": "Asia/Kolkata"}))
    old = today - timedelta(days=800)

    def book():
        return [
            Position("f", "FUND", "FUND", "Fund", "equity", 6000 * 89.74, 89.74, 6000 * 60, "a", "X",
                     lots=[Lot(2500.125, 60.0, old, ti.LT_EQUITY), Lot(3499.875, 60.0, old, ti.LT_EQUITY)], unit_dp=3),
            Position("s", "SH", "SH.NS", "Share", "property", 200 * 1185.0, 1185.0, 200 * 800, "a", "X",
                     lots=[Lot(200, 800.0, old, ti.LT_EQUITY)]),
            Position("d", "DEBT", "DEBT", "Debt fund", "fixed_income", 1000 * 35.01, 35.01, 1000 * 30, "a", "X",
                     lots=[Lot(1000, 30.0, old, ti.LT_OTHER)], unit_dp=3),
        ]

    target = {"equity": 0.3, "property": 0.1, "fixed_income": 0.6}
    run = optimise(positions=book(), target_weights=target, cash=0.0, fifo=True, whole_units=True, fee_rate=0, fee_minimum=0)
    by = {(o.side, o.symbol): o.quantity for o in run.orders}
    check("it sells the fund and the share and buys the debt fund", sorted(by),
          [("buy", "DEBT"), ("sell", "FUND"), ("sell", "SH.NS")])
    check("the fund sale is in thousandths, not whole", (three_dp(by[("sell", "FUND")]), whole(by[("sell", "FUND")])), (True, False))
    check("the fund buy likewise", (three_dp(by[("buy", "DEBT")]), whole(by[("buy", "DEBT")])), (True, False))
    check("the share is whole", whole(by[("sell", "SH.NS")]), True)
    spent = sum(o.quantity * o.est_price for o in run.orders if o.side == "buy")
    raised = sum(o.quantity * o.est_price for o in run.orders if o.side == "sell")
    check("buys are paid for out of the sales", spent <= raised + 1e-6, True)

    capped = optimise(positions=book()[:1] + book()[2:], target_weights={"equity": 0.5, "fixed_income": 0.5}, cash=0.0,
                      fifo=True, whole_units=True, cgt_budget=1000)
    sale = next(o for o in capped.orders if o.side == "sell")
    check("a budget stops a fund sale in thousandths, inside the budget",
          (sale.quantity, capped.estimated_realised_gain <= 1000, capped.guardrail_breaches),
          (int(1000 / 29.74 * 1000) / 1000, True, []))

    # A model pick nobody holds yet.
    pick = Position("", "NEW", "NEW", "New fund", "fixed_income", 0.0, 41.37, 0.0, "", "", unit_dp=3)
    new = optimise(positions=book()[:1], target_weights={"equity": 0.5, "fixed_income": 0.5}, cash=0.0, fifo=True,
                   whole_units=True, model_instruments={"fixed_income": pick})
    bought = next(o for o in new.orders if o.side == "buy")
    check("a scheme nobody holds is bought in thousandths", (bought.symbol, three_dp(bought.quantity), whole(bought.quantity)),
          ("NEW", True, False))

    exit_all = optimise(positions=book()[:1], target_weights={"equity": 1.0}, cash=0.0, fifo=True, whole_units=True,
                        restricted={"FUND"})
    check("a whole holding is sold to the last thousandth", [o.quantity for o in exit_all.orders if o.side == "sell"], [6000.0])
    dear = Position("l", "LIQ", "LIQ", "Liquid fund", "equity", round(100.123 * 3456.781, 2), 3456.781, 0.0, "a", "X",
                    lots=[Lot(100.123, 3000.0, old, ti.LT_EQUITY)], unit_dp=3)
    check("the value on file is a fraction under its units", dear.market_value / dear.price < 100.123, True)
    gone = optimise(positions=[dear], target_weights={"cash": 1.0}, cash=0.0, fifo=True, whole_units=True, restricted={"LIQ"})
    check("and it still sells every unit, with nothing said to be left",
          ([o.quantity for o in gone.orders], gone.limitations), ([100.123], []))

    print("\n=== Elsewhere, four decimals as before ===")
    plain = optimise(positions=[Position("h", "EQ", "EQ", "EQ", "equity", 900, 7.0, 900, "a", "X", lots=[Lot(900 / 7, 7.0)]),
                                Position("b", "BD", "BD", "BD", "fixed_income", 100, 3.0, 100, "a", "X", lots=[Lot(100 / 3, 3.0)])],
                     target_weights={"equity": 0.5, "fixed_income": 0.5}, cash=0.0, fee_rate=0, fee_minimum=0)
    check("a sale and a buy", [(o.side, o.quantity) for o in plain.orders], [("sell", 57.1428), ("buy", 133.3332)])

    print("\n=== The exemption harvest ===")
    lot = lambda q, c: {"quantity": q, "cost": c, "acquired_on": old}
    rows = [{"symbol": "FUND", "name": "Fund", "tax_class": "equity_fund", "account": "A", "account_id": "a", "price": 89.74,
             "unit_dp": 3, "lots": [lot(5000.0, 60.0)]}]
    got = ti._exemption_harvest(rows, 125000.0, today, 0.13)[0]
    check("a fund's units are found to three decimals, inside the exemption",
          (got["quantity"], got["gain"] <= 125000), (int(125000 / (89.74 - 60.0) * 1000) / 1000, True))
    share = ti._exemption_harvest([{**rows[0], "symbol": "SH.NS", "unit_dp": 0}], 125000.0, today, 0.13)[0]
    check("a share is found whole", share["quantity"], int(125000 / (89.74 - 60.0)))


# ── The database ─────────────────────────────────────────────────────────────────────────────

async def main() -> int:
    units()
    embedding_service._tried = True

    async def _no_research(*a, **k):
        return []

    async def _fallback(ctx, *, fallback, **k):
        return fallback

    drift.knowledge.retrieve = _no_research
    drift.narrate = _fallback
    onb.narrate = _fallback

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            zero_fees = {"fee_bps": 0, "fee_minimum": 0}
            india = Firm(id=uuid.uuid4(), name="Ganga", slug="ganga", jurisdiction="IN", base_currency="INR",
                         settings={"timezone": "Asia/Kolkata", "execution": zero_fees})
            nz = Firm(id=uuid.uuid4(), name="Tui", slug="tui", jurisdiction="NZ", base_currency="NZD",
                      settings={"execution": zero_fees})
            # New Zealand carries no gain budget since B-704, so "elsewhere, as before" is shown on a UK firm and a UK-taxed household.
            uk = Firm(id=uuid.uuid4(), name="Thames", slug="thames", jurisdiction="UK", regulator="FCA", base_currency="GBP",
                      settings={"execution": zero_fees})
            s.add_all([india, nz, uk])
            await s.flush()
            people = {}
            for key, role, f in (("pete", R.PORTFOLIO_TEAM, india), ("ann", R.ADVISER, india), ("cora", R.COMPLIANCE, india),
                                 ("ncora", R.COMPLIANCE, nz)):
                people[key] = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t.test", full_name=key.title(),
                                   hashed_password=hash_password("pw"), role=role, is_active=True)
                s.add(people[key])
            await s.flush()
            today = firm_time.today(india)

            def ex(u):
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            async def card(u, tool, inputs) -> dict:
                return {r["label"]: r["value"] for r in (await ex(u).preview_change(tool, inputs))["rows"]}

            def inst(firm, sym, cls, close, tags):
                i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=sym, name=sym, asset_class=cls,
                               market_type=MarketType.PUBLIC, currency=firm.base_currency, values_tags=tags)
                s.add(i)
                s.add(Price(firm_id=firm.id, instrument_id=i.id, as_of=today, close=close, currency=firm.base_currency,
                            source="yahoo", is_real=True))
                return i

            flexi = inst(india, "FLEXI-DIRECT", "equity", 89.74, {"amfi_code": "122639", "fund_plan": "direct", "tax_class": "equity_fund"})
            index = inst(india, "INDEX-DIRECT", "equity", 165.10, {"amfi_code": "120716", "fund_plan": "direct", "tax_class": "equity_fund"})
            debt = inst(india, "DEBT-DIRECT", "fixed_income", 35.01, {"amfi_code": "118987", "fund_plan": "direct", "tax_class": "specified_fund"})
            gilt = inst(india, "GILT5YBEES.NS", "fixed_income", 65.0, {"tax_class": "specified_fund"})
            share = inst(india, "INFY.NS", "property", 1185.0, {"tax_class": "listed_equity"})
            nz_eq = inst(nz, "FNZ", "equity", 7.0, {"amfi_code": "1"})   # a fund tag changes nothing outside India
            nz_bd = inst(nz, "NZB", "fixed_income", 3.0, {})
            await s.flush()

            async def model(firm, name):
                m = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name=name, drift_band=0.05)
                s.add(m)
                await s.flush()
                return m

            core = await model(india, "Core")
            nz_model = await model(nz, "NZ Core")
            s.add_all([TargetAllocation(firm_id=nz.id, model_id=nz_model.id, asset_class="equity", target_weight=0.5),
                       TargetAllocation(firm_id=nz.id, model_id=nz_model.id, asset_class="fixed_income", target_weight=0.5)])

            # ── A model's nominations ────────────────────────────────────────────────────────
            print("\n=== Setting a model's weights ===")
            mid = str(core.id)
            line = lambda cls, w, sym=None: {"asset_class": cls, "target_weight": w, **({"symbol": sym} if sym else {})}

            async def held():
                names = {i.id: i.symbol for i in (await s.execute(select(Instrument))).scalars().all()}
                return sorted((str(t.asset_class), names.get(t.instrument_id), float(t.target_weight)) for t in (await s.execute(
                    select(TargetAllocation).where(TargetAllocation.model_id == core.id))).scalars().all())

            first = {"model_id": mid, "targets": [line("equity", 0.3, "FLEXI-DIRECT"), line("equity", 0.2, "index-direct"),
                                                  line("fixed_income", 0.4, "DEBT-DIRECT"), line("property", 0.1)]}
            shown = await card(people["pete"], "set_model_targets", first)
            check("the card names what the model will buy", shown["Buys"],
                  "— → equity FLEXI-DIRECT 30.0%, equity INDEX-DIRECT 20.0%, fixed income DEBT-DIRECT 40.0%")
            check("nothing is written by the card", await held(), [])
            await ex(people["pete"]).execute("set_model_targets", first)
            check("two lines in one class are accepted, each with its instrument", await held(),
                  [("equity", "FLEXI-DIRECT", 0.3), ("equity", "INDEX-DIRECT", 0.2), ("fixed_income", "DEBT-DIRECT", 0.4),
                   ("property", None, 0.1)])
            check("the capacity reading sums a class's lines", (await platform_admin.read_section(s, india, "model_portfolios"))["rows"][0]["equity"], 0.5)
            row = (await platform_admin.read_section(s, india, "model_portfolios"))["rows"][0]
            check("the settings read names what it buys", row["buys"], "FLEXI-DIRECT 30.0%, INDEX-DIRECT 20.0%, DEBT-DIRECT 40.0%")
            await refused("the same lines are already so", ex(people["pete"]).preview_change("set_model_targets", first), "already so")
            await refused("weights are summed across a class's lines", ex(people["pete"]).preview_change("set_model_targets", {
                "model_id": mid, "targets": [line("equity", 0.3, "FLEXI-DIRECT"), line("equity", 0.3, "INDEX-DIRECT"),
                                             line("fixed_income", 0.5, "DEBT-DIRECT")]}), "sum to 1.0")
            split = {"model_id": mid, "targets": [line("equity", 0.2, "FLEXI-DIRECT"), line("equity", 0.3, "INDEX-DIRECT"),
                                                  line("fixed_income", 0.4, "DEBT-DIRECT"), line("property", 0.1)]}
            check("a new split inside a class is a change", "FLEXI-DIRECT 20.0%" in (await card(people["pete"], "set_model_targets", split))["Buys"], True)

            await refused("one unnamed line for a class that buys two is refused, not guessed", ex(people["pete"]).preview_change(
                "set_model_targets", {"model_id": mid, "targets": [line("equity", 0.5), line("fixed_income", 0.4), line("property", 0.1)]}),
                "FLEXI-DIRECT", "INDEX-DIRECT", "symbol")
            await refused("one instrument twice", ex(people["pete"]).preview_change("set_model_targets", {
                "model_id": mid, "targets": [line("equity", 0.5, "FLEXI-DIRECT"), line("equity", 0.5, "FLEXI-DIRECT")]}), "given twice")
            await refused("a class twice with no symbol", ex(people["pete"]).preview_change("set_model_targets", {
                "model_id": mid, "targets": [line("equity", 0.5), line("equity", 0.5)]}), "equity is given twice")
            await refused("a symbol this firm does not hold", ex(people["pete"]).preview_change("set_model_targets", {
                "model_id": mid, "targets": [line("equity", 1.0, "FNZ")]}), "No instrument", "FNZ")
            await refused("an equity fund is not filed under fixed income", ex(people["pete"]).preview_change("set_model_targets", {
                "model_id": mid, "targets": [line("fixed_income", 1.0, "FLEXI-DIRECT")]}), "FLEXI-DIRECT is equity")
            await refused("an adviser sets no model", ex(people["ann"]).preview_change("set_model_targets", first), "portfolio team")

            two = {"model_id": mid, "targets": [line("equity", 0.5, "FLEXI-DIRECT"), line("fixed_income", 0.4), line("property", 0.1)]}
            await ex(people["pete"]).execute("set_model_targets", two)
            check("naming one instrument replaces the two; an unnamed class keeps its own", await held(),
                  [("equity", "FLEXI-DIRECT", 0.5), ("fixed_income", "DEBT-DIRECT", 0.4), ("property", None, 0.1)])

            print("\n=== Set twice with no symbol, and the nominations survive ===")
            for eq, fi in ((0.45, 0.45), (0.55, 0.35)):
                plain = {"model_id": mid, "targets": [line("equity", eq), line("fixed_income", fi), line("property", 0.1)]}
                shown = await card(people["pete"], "set_model_targets", plain)
                await ex(people["pete"]).execute("set_model_targets", plain)
                check(f"at {eq:.0%} the model still buys both", await held(),
                      [("equity", "FLEXI-DIRECT", eq), ("fixed_income", "DEBT-DIRECT", fi), ("property", None, 0.1)])
            check("and the card said so", "DEBT-DIRECT 35.0%" in shown["Buys"], True)

            print("\n=== The page's route does the same ===")
            In = portfolios.TargetWeightIn
            await portfolios.set_targets(core.id, [In(asset_class="equity", target_weight=0.5), In(asset_class="fixed_income", target_weight=0.4),
                                                   In(asset_class="property", target_weight=0.1)], user=people["pete"], firm=india, db=s)
            check("a save with no symbols keeps them", await held(),
                  [("equity", "FLEXI-DIRECT", 0.5), ("fixed_income", "DEBT-DIRECT", 0.4), ("property", None, 0.1)])
            await portfolios.set_targets(core.id, [In(asset_class="equity", target_weight=0.5, symbol="FLEXI-DIRECT"),
                                                   In(asset_class="fixed_income", target_weight=0.2, symbol="DEBT-DIRECT"),
                                                   In(asset_class="fixed_income", target_weight=0.2, symbol="GILT5YBEES.NS"),
                                                   In(asset_class="property", target_weight=0.1)], user=people["pete"], firm=india, db=s)
            got = await portfolios.get_model_portfolio(core.id, firm=india, db=s)
            check("the page reads each line's symbol", [(t["asset_class"], t["symbol"]) for t in got["targets"] if t["asset_class"] == "fixed_income"],
                  [("fixed_income", "DEBT-DIRECT"), ("fixed_income", "GILT5YBEES.NS")])
            await refused("the route sums the weights", portfolios.set_targets(core.id, [In(asset_class="equity", target_weight=0.5)],
                                                                             user=people["pete"], firm=india, db=s), "sum to 1.0")
            await refused("and refuses a class that is not one", portfolios.set_targets(core.id, [In(asset_class="gold", target_weight=1.0)],
                                                                                      user=people["pete"], firm=india, db=s), "not an asset class")
            await ex(people["pete"]).execute("set_model_targets", {"model_id": mid, "targets": [
                line("equity", 0.3, "FLEXI-DIRECT"), line("fixed_income", 0.6, "DEBT-DIRECT"), line("property", 0.1)]})

            # ── The gain budget ──────────────────────────────────────────────────────────────
            print("\n=== A mandate with no budget on file ===")

            async def client(firm, name, model_id, constraints, values=None):
                h = Household(id=uuid.uuid4(), firm_id=firm.id, name=f"{name} Family", values=values or {})
                s.add(h)
                await s.flush()
                p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=name)
                s.add(p)
                await s.flush()
                m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name=f"{name} mandate", mandate_type="advisory",
                            model_portfolio_id=model_id, suitability={"capacity_for_loss": "high"}, constraints=constraints)
                a = Account(id=uuid.uuid4(), firm_id=firm.id, mandate=m, name=f"{name} account", currency=firm.base_currency,
                            custodian="CDSL", cash_balance=0)
                s.add_all([m, a])
                await s.flush()
                return p, m, a

            async def hold(firm, account, i, qty, price, cost):
                h = Holding(id=uuid.uuid4(), firm_id=firm.id, account_id=account.id, instrument_id=i.id, quantity=qty,
                            market_value=round(qty * price, 2), cost_basis=round(qty * cost, 2))
                s.add(h)
                await s.flush()
                s.add(TaxLot(firm_id=firm.id, holding_id=h.id, quantity=qty, cost_per_unit=cost, acquired_on=today - timedelta(days=800)))
                await s.flush()
                return h

            meera, m_meera, a_meera = await client(india, "Meera", core.id, {})
            fund_holding = await hold(india, a_meera, flexi, 20000.5, 89.74, 40.0)
            await hold(india, a_meera, share, 400, 1185.0, 500.0)
            await hold(india, a_meera, debt, 1000.25, 35.01, 30.0)

            async def propose(firm, m) -> Recommendation:
                run = await runtime.run_agent(s, firm=firm, agent_key=AgentKey.DRIFT_REBALANCING,
                                              subject=Subject("mandate", m.id, m.name), trigger="manual", require_human=True)
                await s.flush()
                return (await s.execute(select(Recommendation).where(Recommendation.run_id == run.id))).scalar_one()

            async def budget_of(firm, m):
                agent = drift.DriftRebalancingAgent()
                from app.atlas.base import AgentContext

                ctx = AgentContext(session=s, firm=firm, run=None, tier=None, guardrails={}, config={},
                                   subject=Subject("mandate", m.id, m.name))
                return (await agent.sense(ctx))["cgt_budget"]

            rec = await propose(india, m_meera)
            check("it proposes with no budget", (rec.payload["cgt_budget"], rec.evidence["cgt_budget"]), (None, None))
            check("the gain is not cut to the platform's 15,000", rec.payload["estimated_realised_gain"] > 15000, True)
            check("and nothing is breached", rec.evidence["guardrail_breaches"], [])
            results = (await s.execute(select(ComplianceCheck.results).where(ComplianceCheck.recommendation_id == rec.id))).scalars().one()
            check("the budget rule reads not applicable", [r["status"] for r in results if r["rule_id"] == "in.mandate.cgt_budget"], ["na"])
            orders = {(o["side"], o["symbol"]): o["quantity"] for o in rec.payload["order_set"]}
            funds = {k: q for k, q in orders.items() if k[1] in ("FLEXI-DIRECT", "DEBT-DIRECT")}
            check("the proposal's fund orders are in thousandths",
                  (sorted(funds), all(three_dp(q) for q in funds.values()), any(not whole(q) for q in funds.values())),
                  ([("buy", "DEBT-DIRECT"), ("sell", "FLEXI-DIRECT")], True, True))
            check("its share orders are whole", [whole(q) for k, q in orders.items() if k[1] == "INFY.NS"], [True])
            shown = await card(people["ann"], "decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"})
            check("the decision card says no budget is on file", shown["Realised gain"].endswith(", no budget on file"), True)
            sold = orders[("sell", "FLEXI-DIRECT")]
            await runtime.decide(s, firm=india, recommendation=rec, action=HumanAction.APPROVE, actor_id=people["ann"].id,
                                 actor_label=people["ann"].email)
            await s.flush()
            await s.refresh(fund_holding)
            check("approved, the book moves by those units", round(float(fund_holding.quantity), 3), round(20000.5 - sold, 3))

            print("\n=== The exemption harvest on a fund ===")
            asha, m_asha, a_asha = await client(india, "Asha", core.id, {"cgt_budget": 10000})
            await hold(india, a_asha, flexi, 5000.0, 89.74, 40.0)
            harvest = await tax_habits.gain_harvest(s, india, asha, today)
            q = harvest["candidates"][0]["quantity"]
            check("the yearly harvest names units to three decimals", (three_dp(q), whole(q), harvest["total_step_up"] <= 125000), (True, False, True))

            print("\n=== A budget somebody recorded ===")
            check("the mandate's own", await budget_of(india, m_asha), 10000)
            check("the firm's policy has none to start with", (foundation.policy(india)["default_cgt_budget"], foundation.defaults(india)["default_cgt_budget"]), (None, None))
            book = await rulebook.for_firm(s, india)
            setting = next(x for x in book["settings"] if x["key"] == "default_cgt_budget")
            check("the rulebook shows none, and no default", (setting["value"], setting["default"], setting["set_by_firm"]), (None, None, False))
            check("saving the page unchanged stores nothing", rulebook.changed_settings(india, foundation.policy(india)), {})
            _, m_ravi, a_ravi = await client(india, "Ravi", core.id, {})
            await hold(india, a_ravi, flexi, 20000.5, 89.74, 40.0)
            check("with nothing saved, none", await budget_of(india, m_ravi), None)
            change = {"key": "default_cgt_budget", "value": "200000", "reason": "The committee's figure"}
            shown = await card(people["cora"], "set_agent_control", change)
            check("compliance's card shows it from none", shown["Now"], "None on file")
            await ex(people["cora"]).execute("set_agent_control", change)
            check("the firm's saved figure is applied", await budget_of(india, m_ravi), 200000.0)
            rec = await propose(india, m_ravi)
            check("and holds the proposal to it", (rec.payload["cgt_budget"], rec.payload["estimated_realised_gain"] <= 200000), (200000.0, True))
            s.add(AgentConfig(firm_id=india.id, agent_key=str(AgentKey.DRIFT_REBALANCING), config={"foundation": {"default_cgt_budget": 50000}}))
            await s.flush()
            cfg = (await s.execute(select(AgentConfig).where(AgentConfig.firm_id == india.id))).scalars().first()
            check("the agent's own saved figure comes first", await budget_of(india, m_ravi), 50000)
            await s.delete(cfg)
            m_ravi.constraints = {"cgt_budget": 0}
            await s.flush()
            check("a mandate's budget of nothing is a budget", await budget_of(india, m_ravi), 0)

            print("\n=== A firm elsewhere, as before ===")
            _, m_nz, a_nz = await client(nz, "Kiri", nz_model.id, {})
            await hold(nz, a_nz, nz_eq, 9000 / 7, 7.0, 5.0)
            await hold(nz, a_nz, nz_bd, 1000 / 3, 3.0, 3.0)
            check("the platform's default stands", (foundation.policy(nz)["default_cgt_budget"], foundation.defaults(nz)["default_cgt_budget"]), (15000, 15000))
            rec = await propose(nz, m_nz)
            check("a New Zealand taxpayer is held to no gain budget (B-704)", rec.payload["cgt_budget"], None)
            _, m_uk, a_uk = await client(nz, "Hal", nz_model.id, {}, values={"jurisdiction": "UK"})
            await hold(nz, a_uk, nz_eq, 9000 / 7, 7.0, 5.0)
            await hold(nz, a_uk, nz_bd, 1000 / 3, 3.0, 3.0)
            check("a mandate with none, taxed in the UK, is held to it", await budget_of(nz, m_uk), 15000)
            check("and quantities carry four decimals, fund tag or not",
                  (any(not three_dp(o["quantity"]) for o in rec.payload["order_set"]),
                   all(abs(o["quantity"] * 10000 - round(o["quantity"] * 10000)) < 1e-5 for o in rec.payload["order_set"])), (True, True))
            shown = next(x for x in (await rulebook.for_firm(s, nz))["settings"] if x["key"] == "default_cgt_budget")
            check("its rulebook is unchanged", (shown["value"], shown["default"]), (15000, 15000))

            print("\n=== A household taxed in India at a firm elsewhere ===")
            _, m_nri, a_nri = await client(nz, "Dev", nz_model.id, {}, values={"jurisdiction": "IN"})
            await hold(nz, a_nri, nz_eq, 100, 7.0, 5.0)
            check("takes no platform default", await budget_of(nz, m_nri), None)
            await rulebook.set_setting(s, nz, actor=people["ncora"], key="default_cgt_budget", value=12000, reason="Ours")
            check("takes one the firm saved", await budget_of(nz, m_nri), 12000.0)

            # ── Onboarding ───────────────────────────────────────────────────────────────────
            print("\n=== Onboarding writes no budget nobody gave ===")

            async def proposed(firm, name, intake):
                case = OnboardingCase(id=uuid.uuid4(), firm_id=firm.id, prospect_name=name, intake=intake, segment="private_wealth")
                s.add(case)
                await s.flush()
                await runtime.run_agent(s, firm=firm, agent_key=AgentKey.ONBOARDING_KYC_AML,
                                        subject=Subject("onboarding_case", case.id, name), trigger="manual", require_human=True)
                await s.flush()
                await s.refresh(case)
                return case.proposal["mandate"]["constraints"]

            check("an Indian intake with none writes none", await proposed(india, "Nila Rao", {"risk_profile": "balanced"}),
                  {"values_exclusions": []})
            check("one the intake gave is kept", (await proposed(india, "Om Rao", {"cgt_budget": 250000}))["cgt_budget"], 250000)
            check("nor in New Zealand (B-704)", await proposed(nz, "Tama Reid", {"risk_profile": "balanced"}), {"values_exclusions": []})
            check("elsewhere, as before", await proposed(uk, "Tom Reid", {"risk_profile": "balanced"}),
                  {"cgt_budget": 10000, "values_exclusions": []})

            # ── The backfill and the old budgets (B-459) ─────────────────────────────────────
            print("\n=== The backfill clears only a budget proven invented ===")

            async def onboarded(name, intake, *, wrote=10000, constraints=None, modified=False, approval=True, firm=None):
                firm = firm or india
                _, m, _ = await client(firm, name, core.id, constraints or {"cgt_budget": 10000, "values_exclusions": []})
                case = OnboardingCase(id=uuid.uuid4(), firm_id=firm.id, prospect_name=name, intake=intake, segment="private_wealth",
                                      materialized={"mandate_id": str(m.id)})
                s.add(case)
                await s.flush()
                if approval:
                    payload = {"proposal": {"mandate": {"constraints": {"cgt_budget": wrote, "values_exclusions": []}}},
                               "execution_result": {"executed": True, "mandate_id": str(m.id)}}
                    run = AgentRun(id=uuid.uuid4(), firm_id=firm.id, agent_key=AgentKey.ONBOARDING_KYC_AML)
                    s.add(run)
                    await s.flush()
                    s.add(Recommendation(firm_id=firm.id, run_id=run.id, agent_key=AgentKey.ONBOARDING_KYC_AML, title=f"Onboard {name}",
                                         summary="", rationale="", subject_type="onboarding_case", subject_id=case.id,
                                         subject_label=name, status="executed", tier=AutonomyTier.TIER_2, payload=payload,
                                         modified_payload=payload if modified else None))
                    await s.flush()
                return m

            invented = await onboarded("Invented", {"risk_profile": "balanced"})
            blank = await onboarded("Blank", {"cgt_budget": ""})
            given = await onboarded("Given", {"cgt_budget": 10000})
            changed = await onboarded("Modified", {}, modified=True)
            unshown = await onboarded("Unshown", {}, approval=False)
            otherwise = await onboarded("Otherwise", {}, wrote=250000)
            audited = await onboarded("Audited", {})
            s.add(AuditEvent(firm_id=india.id, actor_email="a@t.test", event_type="mandate.updated", subject=audited.name,
                             detail={"changed": {"cgt_budget": [None, 10000]}}))
            ledgered = await onboarded("Ledgered", {})
            await ledger.append_entry(s, firm_id=india.id, event_type="mandate_changed", actor="a@t.test",
                                      content={"mandate_id": str(ledgered.id), "cgt_budget": 10000})
            retyped = await onboarded("Retyped", {})
            s.add(AuditEvent(firm_id=india.id, actor_email="a@t.test", event_type="mandate.updated", subject=retyped.name,
                             detail={"mandate_type": "advisory"}))
            synced = await onboarded("Synced", {})
            synced.source_system = "crm.dynamics"
            another = await onboarded("Another", {}, constraints={"cgt_budget": 12000})
            await s.flush()
            held = {m.id: dict(m.constraints or {}) for m in (await s.execute(select(Mandate))).scalars().all()}
            check("a firm that is not a demonstration is not touched", await india_b425.clear(s, india), [])
            india.settings = {**(india.settings or {}), "demonstration": True}
            nz.settings = {**(nz.settings or {}), "demonstration": True}
            check("a firm elsewhere is not read", await india_b425.clear(s, nz), [])
            lines = await india_b425.clear(s, india)
            await s.flush()
            now = {m.id: dict(m.constraints or {}) for m in (await s.execute(select(Mandate))).scalars().all()}
            check("only the proven ones are cleared", sorted(m.name for m in (invented, blank, retyped) if "cgt_budget" not in now[m.id]),
                  ["Blank mandate", "Invented mandate", "Retyped mandate"])
            check("the rest of their constraints stay", now[invented.id], {"values_exclusions": []})
            check("no other mandate is changed", {k for k in held if held[k] != now[k]}, {invented.id, blank.id, retyped.id})
            check("it prints what it cleared", sorted(l.split(".")[1].strip() for l in lines if l.startswith("Cleared.")),
                  ["Blank mandate: the gain budget of ₹10,000 is removed", "Invented mandate: the gain budget of ₹10,000 is removed",
                   "Retyped mandate: the gain budget of ₹10,000 is removed"])
            why = {l.split(" carries ")[0].removeprefix("Left. "): l for l in lines if l.startswith("Left.")}
            for name, said_ in (("Asha", "no onboarding case"), ("Given", "intake records a budget"), ("Modified", "approved as modified"),
                                ("Unshown", "no onboarding approval"), ("Otherwise", "did not write this figure"),
                                ("Audited", "changed since"), ("Ledgered", "changed since"), ("Synced", "crm.dynamics")):
                check(f"{name} is left, with the reason", said_ in why.get(f"{name} mandate", ""), True)
            check("another figure is not read", any("Another mandate" in l for l in lines), False)
            check("each removal is on the ledger", len((await s.execute(select(LedgerEntry).where(
                LedgerEntry.firm_id == india.id, LedgerEntry.event_type == "gain_budget_default_cleared"))).scalars().all()), 3)
            again = await india_b425.clear(s, india)
            await s.flush()
            check("a second run clears nothing more", ([l for l in again if l.startswith("Cleared.")], sorted(again)),
                  ([], sorted(l for l in lines if l.startswith("Left."))))
            check("and changes nothing", {m.id: dict(m.constraints or {}) for m in (await s.execute(select(Mandate))).scalars().all()}, now)

            # What onboarding itself writes and an approval stores is what the proof reads.
            kept = await proposed(uk, "Ari Tane", {})
            check("the old onboarding's figure sits where the proof looks", kept["cgt_budget"], 10000)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for label in FAIL:
        print(f"  FAILED: {label}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
