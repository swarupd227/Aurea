"""Prove order records say what happened (B-463). A fill the book refuses is a settlement break: the blotter never reads it
settled however old it is, the campaign and scoreboard fill check never counts it, and the note, the card's result and a
rollback say so. A mutual fund order of an Indian firm is charged no brokerage while every other order is charged as
before, and the rebalancer and a systematic transfer are sized to match. A mutual fund order's date and NAV date reach the
blotter apart, and the US fifteen days for cost basis are given to no other market.

Runs against a throwaway SQLite database. Prices are invented for the test.

    python -m tests.verify_order_records
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents.drift_rebalancing import DriftRebalancingAgent
from app.api import onboarding
from app.aurea_core import blotter, construction_scoreboard as cs, firm_time, mf_orders, product_distribution, transfer_file
from app.aurea_core import orders as order_engine
from app.aurea_core.rebalancing import Position, optimise
from app.conduit import execution
from app.core.db import Base
from app.core.security import UserRole
from app.llm.executors import ToolExecutors
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.onboarding import OnboardingCase, TransferRequest
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot, Transaction
from app.models.tenant import Firm
from app.models.transfer_file import TransferFileEntry
from app.models.trading import Execution, Order

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
FEES = {"fee_bps": 10, "fee_minimum": 20}


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def book(s, code: str, slug: str, *, cash=100.0, licences=None):
    """A firm with one household, adviser, mandate and account."""
    ccy = {"IN": "INR", "US": "USD"}[code]
    settings = {"execution": dict(FEES), **({"licences": licences} if licences else {})}
    firm = Firm(id=uuid.uuid4(), name=slug, slug=slug, base_currency=ccy, jurisdiction=code, settings=settings)
    s.add(firm)
    await s.flush()
    adviser = User(id=uuid.uuid4(), firm_id=firm.id, email=f"a@{slug}.test", full_name="Adviser", role=UserRole.ADVISER, hashed_password="x")
    home = Household(id=uuid.uuid4(), firm_id=firm.id, name=f"{slug} household")
    s.add_all([adviser, home])
    await s.flush()
    person = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name=f"{slug} person")
    s.add(person)
    await s.flush()
    mandate = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name=f"{slug} mandate", mandate_type="advisory",
                      suitability={"capacity_for_loss": "high"}, constraints={})
    s.add(mandate)
    await s.flush()
    account = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name=f"{slug} account", currency=ccy, cash_balance=cash)
    s.add(account)
    await s.flush()
    return SimpleNamespace(firm=firm, adviser=adviser, home=home, person=person, mandate=mandate, account=account)


async def instrument(s, b, symbol, *, price=10, tags=None, cls="equity", market_symbol=None):
    i = Instrument(id=uuid.uuid4(), firm_id=b.firm.id, symbol=symbol, name=symbol, asset_class=cls, currency=b.firm.base_currency,
                   values_tags=tags or {}, market_symbol=market_symbol)
    s.add(i)
    await s.flush()
    s.add(Price(firm_id=b.firm.id, instrument_id=i.id, as_of=firm_time.today(b.firm), close=price, currency=b.firm.base_currency,
                source="test", is_real=True))
    await s.flush()
    return i


async def place(s, b, inst, side="buy", quantity=1.0, **more):
    result = await execution.execute_order_set(s, firm=b.firm, mandate_id=b.mandate.id, actor="adviser", order_set=[{
        "account_id": str(b.account.id), "instrument_id": str(inst.id), "side": side, "quantity": quantity, "symbol": inst.symbol,
        "reason": "Test"}], **more)
    found = (result["placed"] or result["failed"])[0]["order_id"]
    return result, await s.get(Order, uuid.UUID(found))


def line(order) -> dict:
    return {"account_id": str(order.account_id), "instrument_id": str(order.instrument_id), "side": str(order.side),
            "quantity": float(order.quantity)}


async def breaks(s) -> None:
    print("\n=== D9: a fill the book refuses ===")
    b = await book(s, "US", "us", cash=100.0)
    aaa = await instrument(s, b, "AAA")
    result, broke = await place(s, b, aaa, quantity=1000)
    check("the venue filled it and the book refused it", (str(broke.status), str(broke.settlement_status), result["orders_settled"],
          result["orders_failed"], result["settlement_breaks"]), ("filled", "failed", 0, 0, 1))
    check("nothing moved", (float(b.account.cash_balance), (await s.execute(select(Holding.id).where(Holding.account_id == b.account.id))).first(),
          (await s.execute(select(Transaction.id).where(Transaction.account_id == b.account.id))).first()), (100.0, None, None))
    broke.created_at = broke.created_at - timedelta(days=10)      # its settlement date is long past
    await s.flush()
    read = await blotter.for_firm(s, b.firm.id)
    row = read["trades"][0]
    check("past its date it is not settled: it is a break", (row["settles_on"] < read["as_of"], row["settled"], row["settlement"]),
          (True, False, "break"))
    check("with the book's reason, and no gain stated", ("overdraw" in row["break_reason"], row["realised_gain"]), (True, None))
    got = read["summary"]
    check("counted as a break and as nothing else", (got["settlement_breaks"], got["settled"], got["unsettled"], got["not_booked"], got["filled"]),
          (1, 0, 0, 0, 1))
    check("it is not booked and the fill check does not count it", (order_engine.booked(broke), order_engine.is_break(broke),
          cs._filled([line(broke)], [broke])), (False, True, False))

    broke.created_at = broke.created_at - timedelta(days=80)
    await s.flush()
    read = await blotter.for_firm(s, b.firm.id)
    check("older than the window it is still listed, and counted as a break alone", ([t["settlement"] for t in read["trades"]],
          read["trades"][0]["in_window"], read["summary"]["settlement_breaks"], read["summary"]["filled"], read["blocks"]),
          (["break"], False, 1, 0, []))
    check("for its household too", (await blotter.for_firm(s, b.firm.id, household_id=b.home.id))["summary"]["settlement_breaks"], 1)
    check("and for no other", (await blotter.for_firm(s, b.firm.id, household_id=uuid.uuid4()))["trades"], [])
    said = (await ToolExecutors(s, b.adviser.id, b.adviser.role, b.firm.id).read_trades({}))["message"]
    check("the conversation is told", ("1 settlement break(s)" in said, "not settled and not executed" in said), (True, True))

    print("\n=== What the book took ===")
    b.account.cash_balance = 10_000
    await s.flush()
    _, good = await place(s, b, aaa, quantity=100)
    read = await blotter.for_firm(s, b.firm.id)
    row = next(t for t in read["trades"] if t["id"] == str(good.id))
    check("booked today, it is unsettled until its date", (row["settlement"], row["settled"]), ("unsettled", False))
    good.created_at = good.created_at - timedelta(days=10)
    await s.flush()
    read = await blotter.for_firm(s, b.firm.id)
    row = next(t for t in read["trades"] if t["id"] == str(good.id))
    check("past its date it is settled", (row["settlement"], row["settled"], read["summary"]["settled"]), ("settled", True, 1))
    check("and the fill check counts it", (order_engine.booked(good), cs._filled([line(good)], [good])), (True, True))
    check("a set with one line broken is not filled", cs._filled([line(good), line(broke)], [good, broke]), False)

    bare = Order(firm_id=b.firm.id, account_id=b.account.id, instrument_id=aaa.id, mandate_id=b.mandate.id, side="buy", status="filled",
                 quantity=5, filled_quantity=5, avg_fill_price=10, history=[], lineage={})
    s.add(bare)
    await s.flush()
    bare.created_at = bare.created_at - timedelta(days=10)
    await s.flush()
    read = await blotter.for_firm(s, b.firm.id)
    row = next(t for t in read["trades"] if t["id"] == str(bare.id))
    check("filled with no book entry on record, it reads not booked", (row["settlement"], row["settled"], read["summary"]["not_booked"]),
          ("not_booked", False, 1))

    part = Order(firm_id=b.firm.id, account_id=b.account.id, instrument_id=aaa.id, mandate_id=b.mandate.id, side="buy",
                 status="partially_filled", quantity=10, filled_quantity=4, avg_fill_price=10, history=[], lineage={})
    s.add(part)
    await s.flush()
    s.add(Execution(firm_id=b.firm.id, order_id=part.id, quantity=4, price=10, fees=0, executed_at=part.created_at, settled=True))
    part.created_at = part.created_at - timedelta(days=10)
    await s.flush()
    row = next(t for t in (await blotter.for_firm(s, b.firm.id))["trades"] if t["id"] == str(part.id))
    check("part filled and its fill booked, as a product's sync leaves it", row["settlement"], "settled")

    print("\n=== A later fill does not clear a refused one ===")
    two = Order(firm_id=b.firm.id, account_id=b.account.id, instrument_id=aaa.id, mandate_id=b.mandate.id, side="buy", status="placed",
                quantity=20, history=[], lineage={})
    s.add(two)
    await s.flush()
    first = await order_engine.record_fill(s, two, quantity=10, price=100_000)
    try:
        await order_engine.settle(s, first)
    except order_engine.SettlementError:
        two.settlement_status = "failed"
    second = await order_engine.record_fill(s, two, quantity=10, price=1)
    await order_engine.settle(s, second)
    check("it stays a break", (str(two.status), str(two.settlement_status), two.settled_at), ("filled", "failed", None))
    both = Order(firm_id=b.firm.id, account_id=b.account.id, instrument_id=aaa.id, mandate_id=b.mandate.id, side="buy", status="placed",
                 quantity=20, history=[], lineage={})
    s.add(both)
    await s.flush()
    fills = [await order_engine.record_fill(s, both, quantity=10, price=1) for _ in range(2)]
    await order_engine.settle(s, fills[0])
    check("with a fill still to book it is not settled", str(both.settlement_status), "unsettled")
    await order_engine.settle(s, fills[1])
    check("with every fill booked it is", str(both.settlement_status), "settled")

    print("\n=== The note, the ledger and a rollback say so ===")
    real = order_engine.settle

    async def refuse(*a, **k):
        raise order_engine.SettlementError("The book refused it.")

    order_engine.settle = refuse
    try:
        done = await ToolExecutors(s, b.adviser.id, b.adviser.role, b.firm.id).execute_orders(
            {"mandate_id": str(b.mandate.id), "reason": "Client asked", "orders": [{"side": "buy", "symbol": "AAA", "quantity": 2}]})
    finally:
        order_engine.settle = real
    check("a direct order's result carries the break", (done["orders_settled"], done["orders_failed"], done["settlement_breaks"],
          [x["symbol"] for x in done["breaks"]]), (0, 0, 1, ["AAA"]))
    check("its message says neither settled nor executed", ("Settlement break: 1 order(s)" in done["message"],
          "neither settled nor executed (AAA: The book refused it)" in done["message"]), (True, True))
    entry = (await s.execute(select(LedgerEntry).where(LedgerEntry.event_type == "direct_order_placed",
                                                       LedgerEntry.firm_id == b.firm.id))).scalars().one()
    check("the ledger holds it", [x["symbol"] for x in entry.content["settlement_breaks"]], ["AAA"])
    check("a note with no break says nothing of one", execution.breaks_said([]), "")

    rec = SimpleNamespace(id=uuid.uuid4(), payload={})
    broke.recommendation_id = good.recommendation_id = rec.id
    await s.flush()
    undone = await DriftRebalancingAgent().rollback(SimpleNamespace(session=s), rec)
    check("a rollback does not call a break filled and settled", (undone["already_filled"], undone["settlement_breaks"],
          "1 had already filled and settled" in undone["note"], "settlement break stays" in undone["note"]), (1, 1, True, True))

    print("\n=== Nothing else counts a break ===")
    firsts = await onboarding._first_fills(s, [SimpleNamespace(id="case", materialized={"account_id": str(b.account.id)})])
    only = await book(s, "US", "us-only", cash=1.0)
    bbb = await instrument(s, only, "BBB")
    await place(s, only, bbb, quantity=100)
    none = await onboarding._first_fills(s, [SimpleNamespace(id="case", materialized={"account_id": str(only.account.id)})])
    check("a first purchase the book refused invested nothing", ("case" in firsts, none), (True, {}))
    told = await product_distribution.report(s, only.firm, bbb)
    check("nor did it buy a product", told["bought"], 0)
    check("one the book took did", (await product_distribution.report(s, b.firm, aaa))["bought"], 1)


async def fees(s) -> None:
    print("\n=== D10: no brokerage on an Indian mutual fund order ===")
    b = await book(s, "IN", "in", cash=100_000.0)
    direct = await instrument(s, b, "DEMO-DIRECT", price=100, tags={"amfi_code": "000001", "fund_plan": "direct"})
    regular = await instrument(s, b, "DEMO-REGULAR", price=100, tags={"fund_plan": "regular"})
    share = await instrument(s, b, "SHARE.NS", price=100)
    etf = await instrument(s, b, "ETF.NS", price=100, tags={"amfi_code": "000002"})
    gross = Decimal("50000")
    check("a direct and a regular plan pay none", [execution.compute_fees(b.firm, gross, i) for i in (direct, regular)],
          [Decimal("0.00"), Decimal("0.00")])
    check("a share and an exchange traded fund pay as before", [execution.compute_fees(b.firm, gross, i) for i in (share, etf)],
          [Decimal("50.00"), Decimal("50.00")])
    check("the minimum stands on a share", execution.compute_fees(b.firm, Decimal("1000"), share), Decimal("20.00"))
    us = Firm(jurisdiction="US", settings={"execution": dict(FEES)})
    check("outside India a fund is charged as before", execution.compute_fees(us, gross, direct), Decimal("50.00"))
    check("with no instrument said, the fee stands", execution.compute_fees(b.firm, gross), Decimal("50.00"))

    result, order = await place(s, b, direct, quantity=100)
    check("a fund purchase books no fee", (result["fees"], float(order.fees), float(b.account.cash_balance)), (0.0, 0.0, 90_000.0))
    lot = (await s.execute(select(TaxLot).join(Holding, Holding.id == TaxLot.holding_id).where(Holding.instrument_id == direct.id))).scalar_one()
    check("so its lot costs the NAV", float(lot.cost_per_unit), 100.0)
    result, order = await place(s, b, share, quantity=100)
    check("a share purchase is charged as before", (result["fees"], float(b.account.cash_balance)), (20.0, 79_980.0))
    result, order = await place(s, b, direct, side="sell", quantity=100)
    check("a redemption books no fee either", (result["fees"], result["realised_gain"], float(b.account.cash_balance)), (0.0, 0.0, 89_980.0))

    print("\n=== D10: the rebalancer sizes as settlement charges ===")

    def pick(ident):
        return Position("", ident, ident, ident, "equity", 0.0, 100.0, 0.0, "a", "c", unit_dp=3)

    def run(**more):
        return optimise(positions=[Position("h", "OLD", "OLD", "OLD", "fixed_income", 0.0, 100.0, 0.0, "a", "c")],
                        target_weights={"equity": 1.0}, cash=10_000.0, model_instruments={"equity": pick("FUND")}, fee_rate=0.001,
                        fee_minimum=20, **more)

    said = lambda r: [(o.side, o.quantity) for o in r.orders]  # noqa: E731
    check("with a fee, money is kept back for it", said(run()), [("buy", 99.8)])
    check("with none, every rupee buys units", said(run(no_fee={"FUND"})), [("buy", 100.0)])
    check("another instrument's exemption changes nothing", said(run(no_fee={"OTHER"})), [("buy", 99.8)])
    small = optimise(positions=[Position("h", "OLD", "OLD", "OLD", "fixed_income", 0.0, 100.0, 0.0, "a", "c")],
                     target_weights={"equity": 1.0}, cash=15.0, model_instruments={"equity": pick("FUND")}, fee_rate=0.001, fee_minimum=20,
                     no_fee={"FUND"})
    check("cash below a minimum fee still buys a unit that has none", said(small), [("buy", 0.15)])

    c = await book(s, "IN", "in-run", cash=100_000.0)
    fund = await instrument(s, c, "RUN-FUND", price=100, tags={"amfi_code": "000003", "fund_plan": "direct"})
    model = ModelPortfolio(id=uuid.uuid4(), firm_id=c.firm.id, name="All fund", drift_band=0.05)
    s.add(model)
    await s.flush()
    s.add(TargetAllocation(firm_id=c.firm.id, model_id=model.id, asset_class="equity", target_weight=1.0, instrument_id=fund.id))
    c.mandate.model_portfolio_id = model.id
    holding = Holding(id=uuid.uuid4(), firm_id=c.firm.id, account_id=c.account.id, instrument_id=fund.id, quantity=10, market_value=1000, cost_basis=1000)
    s.add(holding)
    await s.flush()
    s.add(TaxLot(firm_id=c.firm.id, holding_id=holding.id, quantity=10, cost_per_unit=100, acquired_on=firm_time.today(c.firm) - timedelta(days=400)))
    await s.flush()
    from app.atlas.base import AgentContext, Subject

    ctx = AgentContext(session=s, firm=c.firm, run=None, tier=None, guardrails={}, config={}, subject=Subject("mandate", c.mandate.id, c.mandate.name))
    agent = DriftRebalancingAgent()
    sensed = await agent.sense(ctx)
    check("a run reads which instruments the venue charges nothing on", sensed["no_fee"], [str(fund.id)])
    worked, _ = agent._optimise(ctx, sensed)
    check("and sizes the whole of the cash into the fund", [(o.side, o.symbol, o.quantity) for o in worked.orders], [("buy", "RUN-FUND", 1000.0)])
    orders = [{"account_id": o.account_id, "instrument_id": o.instrument_id, "side": o.side, "quantity": o.quantity, "symbol": o.symbol}
              for o in worked.orders]
    done = await execution.execute_order_set(s, firm=c.firm, mandate_id=c.mandate.id, order_set=orders)
    check("which settles with no break and no fee", (done["orders_settled"], done["settlement_breaks"], done["fees"],
          float(c.account.cash_balance)), (1, 0, 0.0, 0.0))

    print("\n=== D11: order date and NAV date on the blotter ===")
    c.firm.settings = {**c.firm.settings, "licences": ["investment_adviser"]}
    await s.flush()
    placed = (await s.execute(select(Order).where(Order.account_id == c.account.id))).scalar_one()
    day = firm_time.today(c.firm)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    await mf_orders.record(s, c.firm, UserRole.OPERATIONS, by="ops", order_id=placed.id, rail="bse_star_mf", rta="cams", cutoff_rule="standard",
                           order_on=day, order_time="10:00", nav_date_reported=day, document="Registrar confirmation, filed")
    row = (await blotter.for_firm(s, c.firm.id))["trades"][0]
    check("the row carries both dates and the rail", (row["mf"]["order_on"], row["mf"]["nav_date"], row["mf"]["rail_label"], row["fees"]),
          (day.isoformat(), day.isoformat(), "BSE StAR MF", 0.0))


async def basis(s) -> None:
    print("\n=== D12: the US fifteen days for cost basis ===")
    for code, slug in (("US", "us-basis"), ("IN", "in-basis")):
        b = await book(s, code, slug)
        today = firm_time.today(b.firm)
        case = OnboardingCase(firm_id=b.firm.id, prospect_name="A Prospect", registration_type="individual", status="intake")
        s.add(case)
        await s.flush()
        moved = TransferRequest(firm_id=b.firm.id, case_id=case.id, transfer_type="demat" if code == "IN" else "acat", direction="in",
                                status="settled")
        s.add(moved)
        await s.flush()
        s.add(TransferFileEntry(firm_id=b.firm.id, transfer_id=moved.id, kind="received", on=today - timedelta(days=40), detail={},
                                evidence="Statement, filed", recorded_by="ops"))
        await s.flush()
        read = await transfer_file.for_case(s, b.firm.id)
        row = read["transfers"][0]
        before = (await transfer_file.prepare_entry(s, b.firm.id, transfer_id=moved.id, kind="cost_basis", on=today,
                                                    evidence="Transfer statement, filed"))["before"]
        got = (row["stage"], row["cost_basis_due"], [x["days_late"] for x in row["late"]], read["late"], before["cost_basis_due"])
        if code == "US":
            due = (today - timedelta(days=25)).isoformat()
            check("a US file past fifteen days is late", got, ("received", due, [25], 1, due))
        else:
            check("an Indian file has no due date and is not late", got, ("received", None, [], 0, None))
    for jurisdiction, want in (("US", True), ("NZ", False), ("UK", False), ("IN", False), ("ZZ", False)):
        check(f"the rule in {jurisdiction}", transfer_file.basis_rule_applies(Firm(jurisdiction=jurisdiction)), want)


def screens() -> None:
    print("\n=== The card and the page ===")
    front = ROOT / "frontend"
    card = (front / "app/workspace/components/artifacts/TradesCard.tsx").read_text(encoding="utf-8")
    view = (front / "components/views/TradesView.tsx").read_text(encoding="utf-8")
    orders = (front / "app/workspace/components/artifacts/OrdersCard.tsx").read_text(encoding="utf-8")
    check("both draw the settlement state and the NAV date", [n for n, text in (("card", card), ("view", view))
          if "<SettlementChip" not in text or "<NavChips" not in text], [])
    check("a break has its chip and test id", ('data-testid="trade-break"' in card, 'data-testid="trade-nav"' in card,
          'data-testid="orders-break"' in orders, "Settlement breaks" in view), (True, True, True, True))
    from app.core.tools import TOOLS

    check("the tool tells the model never to call a break settled", "never say it settled or executed" in TOOLS["read_trades"].description, True)
    check("the transfer tool gives the fifteen days to a US firm alone", "for a US firm only" in TOOLS["read_transfer_files"].description, True)


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        for part in (breaks, fees, basis):
            async with Session() as s:
                await part(s)
    finally:
        await db.dispose()
    screens()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
