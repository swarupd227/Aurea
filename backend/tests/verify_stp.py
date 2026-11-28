"""A systematic transfer from a liquid fund (B-439): recorded from the client's signed instruction, each transfer run at
real NAVs with its gain and exit load shown.

    python -m tests.verify_stp

Against a throwaway SQLite database, this checks that:

  - recording refuses what is not a liquid fund into another scheme of one fund house, a plan the licence does not buy,
    a licence that places no order, a venue other than paper, and a simulated instruction off a demonstration firm;
  - the Confirm card shows what a transfer would do today, its gain, load and the sale-and-purchase rule, writes
    nothing, and no client holds any of the tools;
  - a transfer is two orders or neither, once a month, first-in first-out on the liquid fund, spending no other cash;
  - a missing or synthetic NAV, too few units, pledged units, cash held back, a closed fund, a same-day trade, the gain
    budget, the capacity ceiling, a guardian and a departure each miss it, recorded and not retried;
  - an order that fails after the first filled leaves neither on the book.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import exits, firm_time, law_figures, pledges, sip, stp
from app.conduit import execution
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.follow_ups import derive
from app.models.cash_movement import CashRequest
from app.models.enums import MarketType, UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, Price, TaxLot, Transaction
from app.models.scheme_facts import SchemeFact
from app.models.stp import Stp
from app.models.tenant import Firm
from app.models.trading import Order

PASS, FAIL = [], []
R = UserRole
ROOT = Path(__file__).resolve().parents[2]
LIQUID = "Open Ended Schemes(Debt Scheme - Liquid Fund)"
HOUSE = "Ganga Mutual Fund"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def says(label: str, said, *contains: str) -> None:
    ok = all(c.lower() in str(said or "").lower() for c in contains)
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: {str(said)[:230]}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, stp.StpError) as e:
        says(label, e, *contains)
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            india = Firm(id=uuid.uuid4(), name="Ganga", slug="ganga", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                         settings={"timezone": "Asia/Kolkata", "demonstration": True,
                                   "licences": ["investment_adviser", "pms_discretionary", "research_analyst"],
                                   "execution": {"fee_bps": 10, "fee_minimum": 20}})
            other = Firm(id=uuid.uuid4(), name="Other", slug="other", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                         settings={"licences": ["pms_discretionary"]})
            s.add_all([india, other])
            await s.flush()
            today = firm_time.today(india)
            users = {}
            for key, role, f in (("ann", R.ADVISER, india), ("para", R.PARAPLANNER, india), ("cora", R.COMPLIANCE, india),
                                 ("cli", R.CLIENT, india), ("odd", R.ADVISER, other)):
                users[key] = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t.test", full_name=key.title(), hashed_password="x",
                                  role=role, is_active=True)
                s.add(users[key])
            await s.flush()

            def ex(u):
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            async def card(tool, inputs, u=None) -> dict:
                out: dict = {}
                for r in (await ex(u or users["ann"]).preview_change(tool, inputs))["rows"]:
                    out[r["label"]] = f"{out[r['label']]}\n{r['value']}" if r["label"] in out else r["value"]
                return out

            async def instrument(symbol, cls, nav, *, house=HOUSE, plan="direct", tax="specified_fund", category=None, real=True):
                tags = {"tax_class": tax, "amfi_code": str(100000 + len(symbol) * 7 + sum(map(ord, symbol))), "fund_plan": plan,
                        **({"amc": house} if house else {}), **({"amfi_category": category} if category else {})}
                i = Instrument(id=uuid.uuid4(), firm_id=india.id, symbol=symbol, name=f"{symbol} Fund", asset_class=cls,
                               market_type=MarketType.PUBLIC, currency="INR", values_tags=tags)
                s.add(i)
                await s.flush()
                if nav:
                    s.add(Price(firm_id=india.id, instrument_id=i.id, as_of=today - timedelta(days=1), close=nav, currency="INR",
                                source="amfi" if real else "synthetic", is_real=real))
                return i

            liq = await instrument("LIQ", "fixed_income", 1000, category=LIQUID)
            eq = await instrument("EQ", "equity", 50, tax="equity_fund")
            regular = await instrument("EQREG", "equity", 40, plan="regular", tax="equity_fund")
            outside = await instrument("OUT", "equity", 40, house="Kaveri Mutual Fund", tax="equity_fund")
            nohouse = await instrument("NOHOUSE", "equity", 40, house=None, tax="equity_fund")
            short = await instrument("SHORTDUR", "fixed_income", 10)
            nonav = await instrument("NONAV", "equity", None, tax="equity_fund")
            recorded = await instrument("CASHPLUS", "fixed_income", 100)
            stale_head = await instrument("WASLIQ", "fixed_income", 100, category=LIQUID)
            share = Instrument(id=uuid.uuid4(), firm_id=india.id, symbol="SHARE", name="A Share", asset_class="equity",
                               market_type=MarketType.PUBLIC, currency="INR", values_tags={"tax_class": "listed_equity"})
            s.add(share)

            def fact(i, **values):
                return SchemeFact(firm_id=india.id, instrument_id=i.id, as_of=today - timedelta(days=30), document="Scheme information document",
                                  recorded_by="research", recorded_by_role="research_cio", **values)

            s.add_all([fact(liq, exit_load=[{"rate": 0.01, "within_days": 30}]), fact(recorded, debt_kind="liquid"),
                       fact(stale_head, debt_kind="ultra_short")])
            await s.flush()

            async def book(name, *, cash=10_000, track="pms_discretionary", capacity="high", lots=((30, 900, 400), (100, 990, 20)),
                           equity_units=0, born=None, budget=None, fund=None):
                h = Household(id=uuid.uuid4(), firm_id=india.id, name=f"The {name} Family", values={})
                s.add(h)
                await s.flush()
                p = Person(id=uuid.uuid4(), firm_id=india.id, household_id=h.id, full_name=name, date_of_birth=born,
                           profile={"tax": {"regime": "new", "marginal_rate": 0.30, "annual_income": 6_000_000}})
                s.add(p)
                await s.flush()
                m = Mandate(id=uuid.uuid4(), firm_id=india.id, person_id=p.id, name=f"{name} managed", mandate_type="advisory",
                            suitability={"capacity_for_loss": capacity},
                            constraints={"service_track": track, **({"cgt_budget": budget} if budget is not None else {})})
                s.add(m)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=india.id, mandate_id=m.id, name=f"{name} folio", currency="INR",
                            custodian="CAMS", cash_balance=cash)
                s.add(a)
                await s.flush()
                source = fund or liq
                for inst, rows in ((source, lots), (eq, ((equity_units, 40, 500),) if equity_units else ())):
                    if not rows:
                        continue
                    total = sum(r[0] for r in rows)
                    holding = Holding(id=uuid.uuid4(), firm_id=india.id, account_id=a.id, instrument_id=inst.id, quantity=total,
                                      market_value=total * (1000 if inst is liq else 50), cost_basis=sum(r[0] * r[1] for r in rows))
                    s.add(holding)
                    await s.flush()
                    for units, cost, age in rows:
                        s.add(TaxLot(firm_id=india.id, holding_id=holding.id, quantity=units, cost_per_unit=cost,
                                     acquired_on=today - timedelta(days=age)))
                await s.flush()
                return h, m, a

            def terms(a, **change):
                return {"account_id": str(a.id), "source": "LIQ", "target": "EQ", "amount": 50_000, "day_of_month": 1,
                        "starts_on": (today - timedelta(days=40)).isoformat(), "evidence_ref": "Signed STP form, client file", **change}

            async def record(a, **change) -> Stp:
                t = terms(a, **change)
                t.pop("account_id")
                t["starts_on"] = date.fromisoformat(t["starts_on"])
                t.setdefault("ends_on", None)
                return await stp.record(s, india, a.id, by="ann@t.test", **t)

            async def state(a):
                await s.flush()
                holdings = sorted((str(i), float(q)) for i, q in (await s.execute(
                    select(Holding.instrument_id, Holding.quantity).where(Holding.account_id == a.id))).all())
                lots = sorted(float(q) for (q,) in (await s.execute(select(TaxLot.quantity).join(Holding, Holding.id == TaxLot.holding_id)
                                                                      .where(Holding.account_id == a.id))).all())
                cash = float((await s.execute(select(Account.cash_balance).where(Account.id == a.id))).scalar_one())
                orders = (await s.execute(select(func.count(Order.id)).where(Order.account_id == a.id))).scalar_one()
                trades = (await s.execute(select(func.count(Transaction.id)).where(Transaction.account_id == a.id,
                                                                                 Transaction.txn_type.in_(("buy", "sell"))))).scalar_one()
                return holdings, [q for q in lots if q > 0], round(cash, 2), orders, trades

            h, m, a = await book("Rao")
            _, _, a_reg = await book("Regular", track="investment_adviser")
            _, _, a_ra = await book("Analyst", track="research_analyst")

            print("\n=== What may be recorded ===")
            await refused("a share is not a fund", record(a, target="SHARE"), "not one")
            await refused("the same fund both ways", record(a, target="LIQ"), "same")
            await refused("another fund house", record(a, target="OUT"), "one fund house", "Kaveri")
            await refused("no fund house on file", record(a, target="NOHOUSE"), "No fund house is on file")
            await refused("a source not recorded as liquid", record(a, source="SHORTDUR"), "liquid fund")
            await refused("a recorded debt kind stands over the AMFI heading", record(a, source="WASLIQ"), "liquid fund")
            check("a recorded debt kind of liquid says so",
                  "Recorded as liquid" in (await stp.liquid_basis(s, india, recorded)), True)
            await refused("a regular plan under an adviser", record(a_reg, target="EQREG"), "regular plan")
            await refused("a licence that places no order", record(a_ra), "no order is placed")
            await refused("no amount", record(a, amount=0), "more than nothing")
            await refused("day 29", record(a, day_of_month=29), "1 to 28")
            await refused("no instruction on file", record(a, evidence_ref=""), "signed STP instruction")
            await refused("ending before the first transfer", record(a, starts_on=today.isoformat(),
                                                                     ends_on=today + timedelta(days=1), day_of_month=((today.day + 1) % 28) + 1),
                          "transfer")
            india.settings = {**india.settings, "demonstration": False}
            await refused("a simulated instruction off a demonstration firm", record(a, simulated=True, evidence_ref=None), "demonstration firms only")
            india.settings = {**india.settings, "demonstration": True, "execution": {"venue": "a-broker"}}
            await refused("a venue other than paper", record(a), "venue")
            india.settings = {**india.settings, "execution": {"fee_bps": 10, "fee_minimum": 20}}
            await refused("another firm's account", stp.record(s, other, a.id, by="x", source="LIQ", target="EQ", amount=1, day_of_month=1,
                                                               starts_on=today, ends_on=None, evidence_ref="Signed form"), "No such account")
            check("nothing was written by any refusal", (await s.execute(select(func.count(Stp.id)))).scalar_one(), 0)

            print("\n=== The Confirm card ===")
            before = await state(a)
            shown = await card("record_stp", terms(a))
            says("the liquid fund's basis", shown.get("Liquid fund"), "AMFI category")
            says("what a transfer would do today", shown.get("If due today"), "Redeem 50 LIQ", "Buy 998.001 EQ", "NAV")
            says("its gain, oldest lots first", shown.get("Gain on it, oldest lots first"), "Gain about ₹3,200", "short-term ₹3,200", "long-term ₹0")
            says("its exit load", shown.get("Exit load"), "LIQ: ₹200", "20 units")
            says("STT: the purchase assessed, the redemption not", shown.get("STT"), "LIQ: not assessed", "EQ: ")
            says("a sale and a purchase for tax", shown.get("Tax"), "redemption", "purchase", "not an exchange")
            says("the switch rule travels with it", shown.get("Switch rule"), "Assumed", "Counsel")
            says("no budget is said", shown.get("Gain budget"), "no gain budget on file")
            says("what is held covers", shown.get("Held now"), "130.000 LIQ", "about 2 transfer")
            says("both or neither", shown.get("Then"), "both orders or neither", "not retried")
            says("the paper venue", shown.get("Venue"), "Paper", "No exit load is booked")
            check("the card writes nothing", await state(a), before)
            check("no STP from a card", (await s.execute(select(func.count(Stp.id)))).scalar_one(), 0)
            await refused("the card refuses what recording would", ex(users["ann"]).preview_change("record_stp", terms(a, target="OUT")), "one fund house")
            check("each change stops for a Confirm", [TOOLS[k].change_state for k in ("record_stp", "end_stp", "read_stps")],
                  [ToolChangeState.PAUSE_FOR_CONFIRMATION, ToolChangeState.PAUSE_FOR_CONFIRMATION, ToolChangeState.NO])
            check("no client holds any of them", [k for k in ("read_stps", "record_stp", "end_stp") if k in tools_for_role(R.CLIENT)], [])
            check("compliance reads and records nothing",
                  [k for k in ("read_stps", "record_stp", "end_stp") if k in tools_for_role(R.COMPLIANCE)], ["read_stps"])
            check("who records", sorted(r.value for r in TOOLS["record_stp"].roles_required), ["adviser", "paraplanner", "portfolio_team"])

            print("\n=== A transfer ===")
            done = await ex(users["ann"]).record_stp(terms(a))
            says("recorded, and nothing moved", done["message"], "Nothing was transferred now", "redemption and a purchase")
            check("recording moves nothing", await state(a), before)
            row = (await s.execute(select(Stp))).scalar_one()
            first = sip.next_instalment(1, today - timedelta(days=40), today)
            check("the first transfer date is the card's", row.first_on, first)
            await refused("the same transfer twice over the same dates", record(a), "already running")
            if first > today:
                check("nothing before the first date shown", await stp.run_due(s, india, today=today), {"transferred": 0, "missed": 0})
            check("it transfers", await stp.run_due(s, india, today=first), {"transferred": 1, "missed": 0})
            leg = row.history[-1]
            check("redeemed: 50 units at 1,000", (leg["redeem"]["units"], leg["redeem"]["nav"], leg["redeem"]["gross"], leg["redeem"]["fees"]),
                  (50.0, 1000.0, 50000.0, 50.0))
            check("bought with what it brought, after both fees", (leg["purchase"]["units"], leg["purchase"]["nav"], leg["purchase"]["fees"]),
                  (998.001, 50.0, 49.9))
            check("the NAV's date is kept", leg["redeem"]["nav_on"], (today - timedelta(days=1)).isoformat())
            check("booked gain: 50,000 less fee 50 less cost 30x900 + 20x990", leg["gain"], 3150.0)
            check("oldest lots first", [(l["acquired_on"], l["units"], l["gain"]) for l in leg["lots"]],
                  [((today - timedelta(days=400)).isoformat(), 30.0, 3000.0), ((today - timedelta(days=20)).isoformat(), 20.0, 200.0)])
            check("short and long term before fees", (leg["short_term_gain"], leg["long_term_gain"]), (3200.0, 0))
            check("exit load: 1% on the 20 units inside 30 days", (leg["exit_load"]["amount"], leg["exit_load"]["loaded_units"]), (200.0, 20.0))
            rate = float(law_figures.value("in_stt_equity_fund_purchase_rate", today))
            check("STT: none assessed on the redemption", leg["stt"]["redemption"]["amount"], None)
            check("STT on the purchase at its law figure", leg["stt"]["purchase"]["amount"], round(998.001 * 50 * rate, 2))
            after = await state(a)
            check("units moved", sorted(q for _, q in after[0]), [80.0, 998.001])
            check("the old lot is gone, the newer trimmed", after[1], [80.0, 998.001])
            check("no other cash is spent", after[2], round(10_000 + 49_950 - (998.001 * 50 + 49.9), 2))
            check("two orders, two trades", after[3:], (2, 2))
            check("on the ledger", (await s.execute(select(func.count(LedgerEntry.id)).where(LedgerEntry.event_type == "stp_transfer"))).scalar_one(), 1)
            check("once a month", await stp.run_due(s, india, today=first), {"transferred": 0, "missed": 0})
            check("and not later in the month either", await stp.run_due(s, india, today=first + timedelta(days=20)), {"transferred": 0, "missed": 0})

            read = await ex(users["cora"]).read_stps({"household_id": str(h.id)})
            view = read["stps"][0]
            check("the read counts it", (view["transferred"], view["missed"], view["units_redeemed"], view["units_bought"], view["gain"]),
                  (1, 0, 50.0, 998.001, 3150.0))
            check("what is left covers one more", (view["held"]["units"], view["held"]["covers"]), (80.0, 1))
            check("the switch rule with counsel's word", [(f["key"], "counsel" in f) for f in read["law"]], [("in_switch_rule", True)])
            says("the message states the transfer and the tax", read["message"], "booked gain ₹3,150", "not an exchange")

            second = first + timedelta(days=32)
            check("the next month transfers again", await stp.run_due(s, india, today=second), {"transferred": 1, "missed": 0})
            third = second + timedelta(days=32)
            held_before = await state(a)
            check("too few units: missed", await stp.run_due(s, india, today=third), {"transferred": 0, "missed": 1})
            says("  saying what is held", row.history[-1]["reason"], "holds 30 units", "below", "part-transferred")
            check("  nothing part-transferred", await state(a), held_before)
            check("  and not retried", await stp.run_due(s, india, today=third), {"transferred": 0, "missed": 0})

            print("\n=== Two orders or neither ===")
            await stp.end(s, india, row.id, by="ann@t.test", reason="Done with this one")
            _, _, b = await book("Bose")
            _, _, c = await book("Chawla")
            one, two = await record(b), await record(c, day_of_month=1)
            real_poll = execution.PaperVenue.poll

            async def fail_b(self, session, order):
                if str(order.side) == "buy" and order.account_id == b.id:
                    raise execution.VenueError("the venue would not take the purchase")
                return await real_poll(self, session, order)

            untouched = await state(b)
            execution.PaperVenue.poll = fail_b
            try:
                out = await stp.run_due(s, india, today=first)
            finally:
                execution.PaperVenue.poll = real_poll
            check("one fails, the other still goes", out, {"transferred": 1, "missed": 1})
            says("why", one.history[-1]["reason"], "Neither order stands", "would not take the purchase")
            check("the redemption that filled is undone: units, lots, cash, orders, trades", await state(b), untouched)
            check("the other account moved", (await state(c))[3:], (2, 2))

            from app.aurea_core import orders as order_engine

            real_settle = order_engine.settle

            async def break_buy(session, execution_, **k):
                order = await session.get(Order, execution_.order_id)
                if str(order.side) == "buy" and order.account_id == b.id:
                    raise order_engine.SettlementError("the book refused the purchase")
                return await real_settle(session, execution_, **k)

            order_engine.settle = break_buy
            try:
                await stp.run_due(s, india, today=second)
            finally:
                order_engine.settle = real_settle
            says("a settlement break undoes both too", one.history[-1]["reason"], "Neither order stands", "book refused")
            check("  the book as it was", await state(b), untouched)
            await s.commit()
            check("  and it stays so once committed", await state(b), untouched)
            for r in (one, two):
                await stp.end(s, india, r.id, by="ann@t.test", reason="Next case")

            print("\n=== What misses a transfer ===")

            async def missed(label, a_, row_, *contains, on=None):
                was = await state(a_)
                await stp.run_due(s, india, today=on or first)
                last = row_.history[-1]
                check(f"{label}: missed", last["status"], "missed")
                says(f"{label}: why", last.get("reason"), *contains)
                check(f"{label}: neither order", await state(a_), was)
                await stp.end(s, india, row_.id, by="ann@t.test", reason="Next case")

            _, _, d = await book("Das")
            r = await record(d)
            fake = Price(firm_id=india.id, instrument_id=eq.id, as_of=today, close=50, currency="INR", source="synthetic", is_real=False)
            s.add(fake)
            await s.flush()
            await missed("a synthetic NAV on the target", d, r, "No real NAV for EQ Fund")
            await s.delete(fake)
            r = await record(d)
            fake = Price(firm_id=india.id, instrument_id=liq.id, as_of=today, close=1000, currency="INR", source="synthetic", is_real=False)
            s.add(fake)
            await s.flush()
            says("the card says a transfer today would be missed", (await card("record_stp", terms(d, target="NONAV"))).get("If due today"),
                 "would be missed", "No real NAV")
            await missed("a synthetic NAV on the liquid fund", d, r, "No real NAV for LIQ Fund")
            await s.delete(fake)
            r = await record(d, target="NONAV")
            await missed("no NAV at all", d, r, "No real NAV for NONAV Fund")

            _, _, e = await book("Eapen")
            r = await record(e)
            await pledges.record(s, india, R.ADVISER, by="ann@t.test", account_id=e.id, instrument="LIQ", lender="A lender", units=100,
                                 marked_on=today - timedelta(days=5), document="Lender's confirmation on file")
            await missed("pledged units", e, r, "pledged")

            _, _, f = await book("Fernandes", cash=5_000)
            r = await record(f)
            ask = CashRequest(firm_id=india.id, account_id=f.id, kind="withdrawal", amount=8_000, payee="Client", status="requested",
                              requested_by="test", reason="Tax payment")
            s.add(ask)
            await s.flush()
            await missed("cash held back beyond what is there", f, r, "held back", "nothing is bought")
            ask.amount = 4_000
            await s.flush()
            r = await record(f)
            await stp.run_due(s, india, today=first)
            check("a hold the cash covers does not stop it, and stays covered",
                  (r.history[-1]["status"], (await state(f))[2] >= 5_000), ("transferred", True))

            _, _, g = await book("Gill")
            r = await record(g)
            closed = SchemeFact(firm_id=india.id, instrument_id=eq.id, as_of=today - timedelta(days=1), document="Addendum", inflow_status="suspended",
                                recorded_by="research", recorded_by_role="research_cio")
            s.add(closed)
            await s.flush()
            await refused("a closed fund takes no new STP", record(g, source="CASHPLUS"), "inflows are suspended")
            await missed("a fund closed after it was recorded", g, r, "inflows are suspended")
            await s.delete(closed)

            _, _, i_ = await book("Iyengar")
            r = await record(i_)
            s.add(Transaction(firm_id=india.id, account_id=i_.id, instrument_id=liq.id, txn_type="buy", quantity=1, price=1000, amount=1000,
                              trade_date=today, lineage={}))
            await s.flush()
            await missed("the liquid fund bought today", i_, r, "Bought today")

            _, _, j = await book("Joshi", budget=100)
            says("the card shows the budget refusal", (await card("record_stp", terms(j))).get("If due today"), "would be missed", "gain budget")
            r = await record(j)
            await missed("past the gain budget", j, r, "gain budget")

            _, _, k = await book("Kamat", capacity="low", equity_units=1_500)
            r = await record(k)
            await missed("equity over the capacity ceiling", k, r, "ceiling")

            _, _, l_ = await book("Lal", born=today - timedelta(days=365 * 10))
            r = await record(l_)
            await missed("a minor with no guardian", l_, r, "guardian")

            _, mm, n = await book("Menon")
            r = await record(n)
            mm.exit_hold = exits.LEAVING
            await s.flush()
            await missed("a departing client", n, r, "leaving")

            print("\n=== Ending ===")
            _, _, o = await book("Oberoi")
            r = await record(o, day_of_month=1)
            await refused("ending needs a reason", ex(users["ann"]).preview_change("end_stp", {"stp_id": str(r.id), "reason": ""}), "why")
            await refused("another firm ends nothing", ex(users["odd"]).preview_change("end_stp", {"stp_id": str(r.id), "reason": "mine now"}), "No such STP")
            check("another firm reads nothing", (await ex(users["odd"]).read_stps({}))["stps"], [])
            check("another firm's household reads nothing", (await ex(users["odd"]).read_stps({"household_id": str(h.id)}))["stps"], [])
            said = await card("end_stp", {"stp_id": str(r.id), "reason": "Client's written instruction"})
            check("the end card names it", (said["Out of"], said["Into"], said["Reason"]), ("LIQ Fund", "EQ Fund", "Client's written instruction"))
            await ex(users["para"]).end_stp({"stp_id": str(r.id), "reason": "Client's written instruction"})
            check("ended: nothing more", await stp.run_due(s, india, today=first), {"transferred": 0, "missed": 0})
            check("what it bought stays (two transfers' orders and trades)", (await state(c))[3:], (4, 4))
            await refused("ending it again", ex(users["ann"]).preview_change("end_stp", {"stp_id": str(r.id), "reason": "again"}), "already ended")

            print("\n=== Wiring ===")
            offered = derive(R.ADVISER, [{"tool_key": "record_stp", "inputs": {}, "result": {}}])
            check("a next step offered", any("STPs" in x for x in offered), True)
            worker = (ROOT / "backend" / "app" / "atlas" / "worker.py").read_text(encoding="utf-8")
            check("the worker runs them", 'scheduler.add_job(_run_stps' in worker, True)
            renderer = (ROOT / "frontend" / "app" / "workspace" / "components" / "artifacts" / "ArtifactRenderer.tsx").read_text(encoding="utf-8")
            check("each tool shows the card", all(f'case "{k}":' in renderer for k in ("read_stps", "record_stp", "end_stp")), True)
            from seed import ai_governance_backfill

            listed = {row_[0] for row_ in ai_governance_backfill._TOOLS}
            check("in the AI inventory", {"read_stps", "record_stp", "end_stp"} <= listed, True)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
