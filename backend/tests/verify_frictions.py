"""India's rebalancing frictions (B-434): exit load, securities transaction tax, short-term lots and what waiting changes.

    python -m tests.verify_frictions

Against a throwaway SQLite database, with the model and the research store stubbed, this checks that:

  - STT is assessed only for the cases the research note states, from law figures that start unreviewed, and anything
    else is not assessed with what is needed;
  - an exit load matches a hand calculation across lots, an unrecorded one is not assessed and never nil, and a price
    that is not real gives no rupee figure;
  - the day a lot turns long-term is the tax engine's, and what waiting changes is worked at today's price held flat, with
    no tax figure for a later tax year;
  - proposals, the approval card, the direct order card and the read tool carry the figures, for India only;
  - a mandate an adviser records as holding loaded units has only the load-free front of each queue trimmed, an
    unrecorded load held with it, an IPS sale not held, the approval stopped where the set takes loaded units, and a
    direct order flagged and not refused;
  - the exit load charged is recorded from a redemption's confirmation, and the scoreboard's leakage is that over the
    redemptions that state it.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents import drift_rebalancing as drift
from app.atlas import narration, runtime
from app.atlas.base import Subject
from app.aurea_core import construction_scoreboard as cs
from app.aurea_core import counsel_review, firm_time, law_figures, markets, mf_orders, order_guard, rate_card, risk_profile
from app.aurea_core import frictions as fr
from app.aurea_core import tax_india as ti
from app.aurea_core.rebalancing import Lot, Position, optimise
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, tools_for_role
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.follow_ups import derive
from app.models.consent_registry import ConsentRecord
from app.models.enums import AgentKey, HumanAction, MarketType, OrderStatus, UserRole
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.india_rem_e import AgreementContent
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.scheme_facts import SchemeFact
from app.models.tenant import Firm
from app.models.trading import Order

PASS, FAIL = [], []
R = UserRole


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str, exc=(ExecutorError, fr.FrictionError, mf_orders.MfOrderError)) -> None:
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
    day = date(2026, 6, 1)

    def inst(symbol, **tags):
        return Instrument(symbol=symbol, name=symbol, asset_class="equity", values_tags=tags)

    share = inst("ABC.NS", tax_class="listed_equity")
    etf = inst("ETF.NS", tax_class="equity_fund")
    fund = inst("FUND", tax_class="equity_fund", amfi_code="1", fund_plan="direct")
    debt = inst("DEBT", tax_class="specified_fund", amfi_code="2")

    print("\n=== STT figures: read from the research note, unreviewed ===")
    figures = [law_figures.get(k, day) for k in fr.STT_FIGURES]
    check("the four rates as the note states them", [f.value for f in figures], [0.001, 0.0, 0.00001, 0.00001])
    check("each says it is assumed, names the note, what it cites and what was not read, with an as-of day",
          [all(x in f.source for x in ("ASSUMED", "indian_investor_tax.md section 8", "HSBC", "were not read"))
           and f.label.startswith("ASSUMED") and f.as_of == date(2026, 10, 31) for f in figures], [True] * 4)
    check("counsel's tracker starts each not reviewed",
          [counsel_review.status_of(f.key, None, day)["state"] for f in figures], ["not_reviewed"] * 4)
    check("and the February rate card lists them", [dict(rate_card.listed_keys(day)).get(k) for k in fr.STT_FIGURES], ["budget"] * 4)

    print("\n=== Which trades are assessed ===")
    got = lambda i, side: (fr.stt_rule(i, side)["state"], fr.stt_rule(i, side)["figure"])  # noqa: E731
    check("a share bought or sold", (got(share, "buy"), got(share, "sell")), (("assessed", fr.STT_DELIVERY),) * 2)
    check("an equity ETF sold on the exchange", got(etf, "sell"), ("assessed", fr.STT_FUND_EXCHANGE))
    check("an equity fund redeemed to the fund", got(fund, "sell"), ("assessed", fr.STT_FUND_REDEEM))
    check("an equity fund bought", got(fund, "buy"), ("assessed", fr.STT_FUND_BUY))
    rule = fr.stt_rule(debt, "sell")
    check("a debt fund is not assessed, and says what is needed",
          (rule["state"], "STT schedule" in rule["needs"], rule["rate"]), ("not_assessed", True, None))
    check("a unit with no tax class recorded is not assessed",
          fr.stt_rule(inst("X.NS"), "sell")["needs"], "no tax class is recorded on the instrument")
    check("an amount with no real price is not assessed", (fr._stt(share, "sell", None, day)["amount"], fr._stt(share, "sell", None, day)["needs"]),
          (None, "a real price"))
    check("delivery STT on Rs 1,00,000", fr._stt(share, "sell", 100_000, day)["amount"], 100.0)

    print("\n=== One sale: load, lots and waiting, by hand ===")
    load = fr.Load((fr.Slab(0.01, 366),), "scheme", "SID")
    first, second = date(2025, 7, 1), date(2026, 5, 1)
    lots = [{"units": 500, "cost_per_unit": 120, "acquired_on": second}, {"units": 1000, "cost_per_unit": 50, "acquired_on": first}]
    position = {"tax_year": "2026-27", "realised": {b: 0.0 for b in ti.BUCKETS}, "brought": {}, "slab_rate": 0.3,
                "income": 6_000_000, "exempt_left": 125_000}
    s = fr.sale(units=1200, price=100.0, lots=lots, today=day, load=load, tax_class="equity_fund", position=position)
    check("oldest first across two lots", [(r["acquired_on"], r["units"]) for r in s["lots"]], [(first.isoformat(), 1000), (second.isoformat(), 200)])
    check("the load by hand: (1000 + 200) x 100 x 1%", (s["exit_load"]["amount"], s["exit_load"]["loaded_units"]), (1200.0, 1200.0))
    check("the long-term day is the tax engine's",
          [r["long_term_from"] for r in s["lots"]], [ti.long_term_from("equity_fund", d).isoformat() for d in (first, second)])
    check("both lots short-term: units, gain and the days they clear",
          (s["short_term"]["units"], s["short_term"]["gain"], s["short_term"]["clears_from"], s["short_term"]["clears_to"]),
          (1200.0, 46_000.0, "2026-07-02", "2027-05-02"))
    check("today's tax: net short-term gain 46,000 at 20% with 10% surcharge and 4% cess", s["tax_today"], round(46_000 * 0.20 * 1.10 * 1.04, 2))
    w = {x["on"]: x for x in s["waits"]}
    check("a waiting day for each lot's load and long-term date", sorted(w), ["2026-07-02", "2027-05-02"])
    one = w["2026-07-02"]
    check("on the first: only the newer lot still loaded, and short", (one["exit_load"], one["exit_load_saved"], one["short_term_units"]),
          (200.0, 1000.0, 200.0))
    # Then: lt gain 50,000 inside the exemption, a short-term loss of 4,000 on the newer lot: no tax.
    check("and the tax, the older gain long-term inside the exemption", (one["tax"], one["tax_change"]), (0.0, -s["tax_today"]))
    last = w["2027-05-02"]
    check("a later tax year has the load but no tax figure",
          (last["exit_load"], last["tax"], last["tax_change"], "Tax Year 2027-28" in last["tax_needs"]), (0.0, None, None, True))
    gone = fr.sale(units=100, price=100.0, lots=lots, today=day, load=load, tax_class="equity_fund", position=position, skip=950)
    check("a second order takes the units after the first", [r["units"] for r in gone["lots"]], [50, 50])

    none = fr.sale(units=1200, price=100.0, lots=lots, today=day, load=None, tax_class="equity_fund", position=position)
    check("an unrecorded load is not assessed, never nil",
          (none["exit_load"]["state"], none["exit_load"]["amount"], none["exit_load"]["terms"], [r["load_today"] for r in none["lots"]]),
          ("not_assessed", None, "Exit load not recorded", [None, None]))
    check("and a wait has no load figure either", [x["exit_load"] for x in none["waits"]], [None, None])
    stated = fr.sale(units=100, price=100.0, lots=lots, today=day, load=fr.Load((), "scheme"), tax_class="equity_fund")
    check("a document that states none is nil", (stated["exit_load"]["state"], stated["exit_load"]["amount"]), ("none", 0.0))
    check("with no taxpayer's year there is no tax figure", (stated["tax_today"], bool(stated["tax_needs"])), (None, True))
    unpriced = fr.sale(units=1200, price=None, lots=lots, today=day, load=load, tax_class="equity_fund", position=position)
    check("no real price: no rupee figure, the dates stand",
          (unpriced["exit_load"]["amount"], unpriced["short_term"]["gain"], unpriced["tax_today"], unpriced["short_term"]["clears_from"]),
          (None, None, None, "2026-07-02"))
    short = fr.sale(units=2000, price=100.0, lots=lots, today=day, load=load, tax_class="equity_fund", position=position)
    check("lots that do not cover the sale are not assessed",
          (short["lots"], short["exit_load"]["amount"], "do not cover 500" in short["lots_needs"]), (None, None, True))
    slab = fr.sale(units=100, price=100.0, lots=[{"units": 100, "cost_per_unit": 90, "acquired_on": first}], today=day,
                   load=fr.Load((), "scheme"), tax_class="specified_fund", position={**position, "slab_rate": None})
    check("a specified fund never turns long-term, and with no slab rate the tax is not said",
          (slab["short_term"]["never_long_units"], slab["waits"], slab["never_clears"], slab["tax_today"], "slab rate" in slab["tax_needs"]),
          (100.0, [], True, None, True))

    print("\n=== The load-free front of a queue ===")
    check("older lot free, newer loaded", fr.free_front(load, lots, date(2026, 8, 1)), (1000.0, second + timedelta(days=366)))
    check("nothing free while the oldest is loaded", fr.free_front(load, lots, day), (0.0, date(2026, 7, 2)))
    check("an unrecorded load: nothing known free", fr.free_front(None, lots, day), (0.0, None))

    def pos(cap=None, excluded=False):
        return Position("h", "i", "FUND", "Fund", "equity", 100_000, 100, 80_000, "a", "c",
                        lots=[Lot(300, 80, acquired_on=date(2024, 1, 1)), Lot(700, 80, acquired_on=date(2026, 5, 1))],
                        unit_dp=3, load_cap=cap, load_note="under an exit load until 2 May 2027", excluded=excluded)

    debt_pos = Position("", "d", "DEBT", "Debt", "fixed_income", 0, 100, 0, "a", "c", unit_dp=3)
    run = lambda p, **kw: optimise(positions=[p], target_weights={"equity": 0.5, "fixed_income": 0.5}, cash=0, fifo=True,  # noqa: E731
                                   whole_units=True, model_instruments={"fixed_income": debt_pos}, fee_rate=0, fee_minimum=0, **kw)
    free = run(pos())
    check("with no hold the trim is 500 units", [(o.side, o.quantity, o.load_exempt) for o in free.orders if o.side == "sell"], [("sell", 500.0, False)])
    held = run(pos(cap=300))
    check("with the hold only the load-free front is sold", [(o.side, o.quantity) for o in held.orders if o.side == "sell"], [("sell", 300.0)])
    check("what waits is said with why",
          ([(h["units"], h["value"]) for h in held.load_held], any("200 FUND held back" in x and "holds loaded units" in x for x in held.limitations)),
          ([(200.0, 20000.0)], True))
    check("buys are funded from what was sold", [o.quantity for o in held.orders if o.side == "buy"], [300.0])
    check("and the shortfall names the hold", any("sell units held for an exit load" in x for x in held.limitations), True)
    check("a hold with nothing free sells none", [o for o in run(pos(cap=0)).orders if o.side == "sell"], [])
    must = run(pos(cap=300), restricted={"i"})
    check("a sale the IPS requires is not held, and is marked", [(o.quantity, o.load_exempt) for o in must.orders if o.side == "sell"], [(1000.0, True)])
    out = run(pos(cap=300, excluded=True))
    check("nor one an exclusion requires", [(o.quantity, o.load_exempt) for o in out.orders if o.side == "sell"], [(500.0, True)])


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
            users = {}
            for key, role, f in (("ann", R.ADVISER, india), ("para", R.PARAPLANNER, india), ("cora", R.COMPLIANCE, india),
                                 ("ops", R.OPERATIONS, india), ("rita", R.RESEARCH_CIO, india), ("adm", R.ADMIN, india),
                                 ("cli", R.CLIENT, india), ("oann", R.ADVISER, other), ("nann", R.ADVISER, nz)):
                users[key] = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t.test", full_name=key.title(), hashed_password="x",
                                  role=role, is_active=True)
                s.add(users[key])
            await s.flush()
            ann = users["ann"]

            def ex(u):
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            async def card(u, tool, inputs) -> dict:
                return {r["label"]: r["value"] for r in (await ex(u).preview_change(tool, inputs))["rows"]}

            async def instrument(f, symbol, cls, tags, close=100, real=True):
                i = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol=symbol, name=symbol, asset_class=cls, market_type=MarketType.PUBLIC,
                               currency=f.base_currency, values_tags=tags)
                s.add(i)
                await s.flush()
                s.add(Price(firm_id=f.id, instrument_id=i.id, as_of=today, close=close, currency=f.base_currency,
                            source="amfi" if real else "synthetic", is_real=real))
                return i

            fund = await instrument(india, "FUND", "equity", {"tax_class": "equity_fund", "amfi_code": "100001", "fund_plan": "direct"})
            debt = await instrument(india, "DEBT", "fixed_income", {"tax_class": "specified_fund", "amfi_code": "100002", "fund_plan": "direct"})
            bare = await instrument(india, "BARE", "equity", {"tax_class": "equity_fund", "amfi_code": "100003", "fund_plan": "direct"})
            share = await instrument(india, "SHARE.NS", "equity", {"tax_class": "listed_equity"})
            fake = await instrument(india, "FAKE.NS", "equity", {"tax_class": "listed_equity"}, real=False)
            nz_eq = await instrument(nz, "NZEQ", "equity", {"tax_class": "listed_equity"})

            def facts(i, load):
                s.add(SchemeFact(firm_id=i.firm_id, instrument_id=i.id, as_of=today - timedelta(days=10), document="Scheme document on file",
                                 exit_load=load, recorded_by="r", recorded_by_role="research_cio"))

            facts(fund, [{"rate": 0.01, "within_days": 365}])
            facts(debt, [])
            await s.flush()

            core = ModelPortfolio(id=uuid.uuid4(), firm_id=india.id, name="ganga core", drift_band=0.05)
            s.add(core)
            await s.flush()
            s.add_all([TargetAllocation(firm_id=india.id, model_id=core.id, asset_class="equity", target_weight=0.5, instrument_id=fund.id),
                       TargetAllocation(firm_id=india.id, model_id=core.id, asset_class="fixed_income", target_weight=0.5, instrument_id=debt.id)])

            async def family(f, name):
                h = Household(id=uuid.uuid4(), firm_id=f.id, name=name, values={})
                s.add(h)
                await s.flush()
                return h

            async def paperwork(f, h, name):
                await risk_profile.submit(s, h.id, {q["key"]: q["options"][1] for q in risk_profile.QUESTIONS},
                                          firm_id=f.id, by="test", role="adviser")
                for kind in ("advisory_agreement", "ai_use_disclosure", "investor_charter", "risk_profile"):
                    s.add(ConsentRecord(firm_id=f.id, household_id=h.id, kind=kind, status="granted", given_by=name,
                                        given_on=firm_time.today(f), method="e_signature", evidence="Signed pack", recorded_by="test"))
                s.add(AgreementContent(firm_id=f.id, household_id=h.id, annexure_a=True, mitc=True, source="person",
                                       source_document="Signed pack", recorded_by="test"))
                await s.flush()

            async def book(f, h, name, model_id=None, *, track="pms_discretionary", holdings=()):
                p = Person(id=uuid.uuid4(), firm_id=f.id, household_id=h.id, full_name=name,
                           profile={"tax": {"regime": "new", "marginal_rate": 0.30, "annual_income": 6_000_000}})
                s.add(p)
                await s.flush()
                m = Mandate(id=uuid.uuid4(), firm_id=f.id, person_id=p.id, name=f"{name} managed", mandate_type="advisory",
                            model_portfolio_id=model_id, suitability={"capacity_for_loss": "high"},
                            constraints={"service_track": track} if f is india else {})
                s.add(m)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=f.id, mandate_id=m.id, name=f"{name} demat", currency=f.base_currency,
                            custodian="CDSL", cash_balance=0)
                s.add(a)
                await s.flush()
                for i, lots in holdings:
                    units = sum(q for q, _ in lots)
                    h_ = Holding(id=uuid.uuid4(), firm_id=f.id, account_id=a.id, instrument_id=i.id, quantity=units,
                                 market_value=units * 100, cost_basis=units * 80)
                    s.add(h_)
                    await s.flush()
                    s.add_all([TaxLot(firm_id=f.id, holding_id=h_.id, quantity=q, cost_per_unit=80, acquired_on=today - timedelta(days=d))
                               for q, d in lots])
                    await s.flush()
                return m, a

            sharma = await family(india, "The Sharma Family")
            await paperwork(india, sharma, "Rajesh")
            # 300 units old and free, 700 bought 40 days ago and loaded.
            m1, a1 = await book(india, sharma, "Rajesh", core.id, holdings=[(fund, [(300, 800), (700, 40)])])
            m2, a2 = await book(india, sharma, "Meera", holdings=[(fund, [(100, 500), (50, 200), (30, 100)]), (bare, [(10, 40)]),
                                                                  (share, [(20, 40)]), (fake, [(5, 40)])])
            nz_home = await family(nz, "The Ngata Family")
            nzm, nza = await book(nz, nz_home, "Aroha", holdings=[(nz_eq, [(10, 40)])])

            def order(a, i, units, side="sell"):
                return {"side": side, "account_id": str(a.id), "instrument_id": str(i.id), "quantity": units, "symbol": i.symbol}

            print("\n=== Orders on the book ===")
            found = await fr.for_orders(s, firm=india, orders=[order(a2, fund, 160), order(a2, bare, 10), order(a2, share, 20),
                                                              order(a2, fake, 5), order(a2, debt, 10, "buy")])
            by = {r["symbol"]: r for r in found["orders"]}
            check("the load by hand: 60 loaded units of 160 at 1%", (by["FUND"]["exit_load"]["amount"], by["FUND"]["exit_load"]["loaded_units"]),
                  (60.0, 60.0))
            check("redemption STT on Rs 16,000", by["FUND"]["stt"]["amount"], 0.16)
            check("delivery STT on a share sale of Rs 2,000, no fund load",
                  (by["SHARE.NS"]["stt"]["amount"], by["SHARE.NS"]["exit_load"]["state"]), (2.0, "exchange"))
            check("a scheme with no load on file is not assessed", (by["BARE"]["exit_load"]["state"], by["BARE"]["exit_load"]["amount"]),
                  ("not_assessed", None))
            check("a synthetic price gives no rupee figure",
                  (by["FAKE.NS"]["price"], by["FAKE.NS"]["stt"]["amount"], by["FAKE.NS"]["short_term"]["gain"]), (None, None, None))
            check("a debt fund bought: no STT figure and no load on the purchase",
                  (by["DEBT"]["stt"]["amount"], by["DEBT"]["exit_load"]["state"]), (None, "purchase"))
            t = found["totals"]
            check("totals add what is assessed and count what is not",
                  (t["exit_load"], t["exit_load_not_assessed"], t["stt"], t["stt_not_assessed"]), (60.0, 1, 2.17, 2))
            check("the turning-long days are the tax engine's",
                  [r["long_term_from"] for r in by["FUND"]["lots"]],
                  [ti.long_term_from("equity_fund", today - timedelta(days=d)).isoformat() for d in (500, 200, 100)])
            position = await ti.position_for(s, india, m2, today=today)
            for w in by["FUND"]["waits"]:
                same = markets.tax_year(markets.MARKETS["IN"], date.fromisoformat(w["on"]))["label"] == position["tax_year"]
                check(f"waiting to {w['on']}: a tax figure only inside this tax year", w["tax"] is not None, same)
            check("the figures cited are the STT law figures used", [f["key"] for f in found["law"]], sorted({fr.STT_DELIVERY, fr.STT_FUND_REDEEM}))
            check("each carries counsel's state", [f["counsel"]["state"] for f in found["law"]], ["not_reviewed"] * 2)
            check("a household outside India has none", await fr.for_orders(s, firm=nz, orders=[order(nza, nz_eq, 5)]), None)
            check("another firm's account is not read", await fr.for_orders(s, firm=other, orders=[order(a2, fund, 5)]), None)

            print("\n=== The direct order card ===")
            place = {"mandate_id": str(m2.id), "orders": [{"symbol": "FUND", "side": "sell", "quantity": 160}], "reason": "Raising cash"}
            shown = await card(ann, "execute_orders", place)
            check("it names the load", "₹60" in shown["Exit load"] and "1% within 365 days" in shown["Exit load"], True)
            check("STT, short-term lots, waiting and the basis",
                  ("0.001%" in shown["STT"], "60 units in 2 lot(s)" in shown["Short-term"], "load ₹60 becomes" in shown["If you wait"],
                   "Counsel has not reviewed the rates used" in shown["Basis"]), (True, True, True, True))
            check("with no hold it carries no hold note", "holds loaded units" in str(shown), False)
            nz_card = await card(users["nann"], "execute_orders", {"mandate_id": str(nzm.id), "reason": "Trim",
                                                                   "orders": [{"symbol": "NZEQ", "side": "sell", "quantity": 5}]})
            check("a New Zealand card is as before", [k for k in ("Exit load", "STT", "If you wait") if k in nz_card], [])

            print("\n=== The read tool ===")
            read = await ex(ann).execute("read_sale_frictions", {"mandate_id": str(m2.id)})
            check("every holding in full", (read["applies"], read["source"], sorted(r["symbol"] for r in read["orders"])),
                  (True, "holdings", ["BARE", "FAKE.NS", "FUND", "SHARE.NS"]))
            check("the answer says not assessed, never nil, and that nothing was placed",
                  all(x in read["message"] for x in ("BARE: not assessed", "never nil", "Nothing was sold or placed")), True)
            check("each figure shows counsel has not reviewed it", [f["counsel"]["state"] for f in read["law"]], ["not_reviewed"] * len(read["law"]))
            named = await ex(users["cora"]).execute("read_sale_frictions", {"mandate_id": str(m2.id),
                                                                            "orders": [{"symbol": "FUND", "side": "sell", "quantity": 160}]})
            check("named orders", (named["source"], named["totals"]["exit_load"]), ("orders", 60.0))
            for label, u, inputs, said in (
                    ("another firm's mandate", users["oann"], {"mandate_id": str(m2.id)}, "not found"),
                    ("nothing named", ann, {}, "mandate_id"),
                    ("an unknown symbol", ann, {"mandate_id": str(m2.id), "orders": [{"symbol": "ZZZ", "quantity": 1}]}, "unknown instrument"),
                    ("a negative quantity", ann, {"mandate_id": str(m2.id), "orders": [{"symbol": "FUND", "quantity": -1}]}, "above zero"),
                    ("research, which reads no client file", users["rita"], {"mandate_id": str(m2.id)}, "advise, trade or supervise"),
                    ("a client", users["cli"], {"mandate_id": str(m2.id)}, "advise, trade or supervise")):
                await refused(label, ex(u).read_sale_frictions(inputs), said)
            check("it changes nothing and no client holds either tool",
                  (TOOLS["read_sale_frictions"].change_state, [t for t in ("read_sale_frictions", "set_load_hold")
                                                              if t in CLIENT_TOOLS or t in tools_for_role(R.CLIENT)],
                   R.RESEARCH_CIO in TOOLS["read_sale_frictions"].roles_required), (ToolChangeState.NO, [], False))
            check("a follow-up is offered", bool(derive(R.ADVISER, [{"tool": "read_sale_frictions", "tool_key": "read_sale_frictions",
                                                                  "inputs": {}, "result": read}], india=True)), True)

            print("\n=== A proposal carries them ===")

            async def propose(m):
                await runtime.run_agent(s, firm=india, agent_key=AgentKey.DRIFT_REBALANCING, subject=Subject("mandate", m.id, m.name),
                                        trigger="manual", require_human=True)
                await s.flush()
                return (await s.execute(select(Recommendation).where(
                    Recommendation.subject_id == m.id, Recommendation.agent_key == AgentKey.DRIFT_REBALANCING,
                    Recommendation.status == "proposed"))).scalar_one()

            async def approve(rec):
                return await runtime.decide(s, firm=india, recommendation=rec, action=HumanAction.APPROVE, actor_id=ann.id,
                                            actor_label="ann@t.test")

            async def placed(rec):
                return (await s.execute(select(func.count()).select_from(Order).where(Order.recommendation_id == rec.id))).scalar_one()

            rec = await propose(m1)
            f = rec.payload["frictions"]
            sale = next(r for r in f["orders"] if r["side"] == "sell")
            check("with no hold: 500 sold, 200 of them loaded at 1%", (sale["quantity"], sale["exit_load"]["amount"]), (500.0, 200.0))
            check("and no hold on the payload", "load_hold" in rec.payload, False)
            figs = narration.rebalance_figures(rec.payload)
            check("the run card has them", (figs["frictions"]["totals"]["exit_load"], "load_hold" in figs), (200.0, False))
            listed = next(r for r in (await ex(ann).read_recommendations({}))["recommendations"] if r["id"] == str(rec.id))
            check("the proposals list has them without the lot rows",
                  (listed["frictions"]["totals"]["exit_load"], any("lots" in r for r in listed["frictions"]["orders"])), (200.0, False))
            decide = await card(ann, "decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"})
            check("the approval card works them today", ("₹200" in decide["Exit load"], "If you wait" in decide, "STT" in decide), (True, True, True))
            dismiss = await card(ann, "decide_recommendation", {"recommendation_id": str(rec.id), "action": "dismiss"})
            check("a dismissal shows none", "Exit load" in dismiss, False)
            asked = await ex(ann).execute("read_sale_frictions", {"recommendation_id": str(rec.id)})
            check("and the read tool takes the proposal", (asked["source"], asked["totals"]["exit_load"]), ("proposal", 200.0))
            smaller = {**rec.payload, "order_set": [{**o, "quantity": 1} if o["side"] == "sell" else o for o in rec.payload["order_set"]]}
            check("a set changed since keeps no stale figure", (fr.stored(smaller)["orders_changed"], fr.stored(smaller)["totals"]["sales"]), (1, 0))

            print("\n=== Recording that loaded units are held ===")
            terms = {"mandate_id": str(m1.id), "hold": True, "reason": "Client asked to avoid exit loads"}
            check("no setting is no setting", (fr.hold_record(m1), fr.holds_loaded(m1)), (None, False))
            shown = await card(ann, "set_load_hold", terms)
            check("the card says before, after and what is loaded",
                  (shown["Loaded units"], "FUND: 700 units, free from" in shown["Under load now"], "Nothing is sold or placed" in shown["Effect"]),
                  ("Not recorded becomes Held", True, True))
            check("the card writes nothing", fr.hold_record(m1), None)
            for label, change, say in (("no reason", {"reason": ""}, "reason"), ("no value", {"hold": None}, "no default"),
                                       ("a word that is neither", {"hold": "maybe"}, "no default")):
                await refused(label, ex(ann).preview_change("set_load_hold", {**terms, **change}), say)
            for who in ("para", "cora", "ops", "adm"):
                await refused(f"{who} records none", ex(users[who]).preview_change("set_load_hold", terms), "adviser records")
            await refused("another firm's adviser", ex(users["oann"]).preview_change("set_load_hold", terms), "not found")
            await refused("outside India", ex(users["nann"]).preview_change("set_load_hold", {**terms, "mandate_id": str(nzm.id)}), "taxed in India")
            check("the tool pauses and is the adviser's",
                  (TOOLS["set_load_hold"].change_state, TOOLS["set_load_hold"].roles_required), (ToolChangeState.PAUSE_FOR_CONFIRMATION, {R.ADVISER}))

            # The open proposal takes loaded units: recording the hold stops its approval.
            done = await ex(ann).execute("set_load_hold", terms)
            check("recorded on the mandate with who, when and why",
                  (m1.constraints["hold_loaded_units"]["on"], m1.constraints["hold_loaded_units"]["reason"], m1.constraints["service_track"],
                   done["hold"]["on"]), (True, "Client asked to avoid exit loads", "pms_discretionary", True))
            check("and on the ledger", (await s.execute(select(func.count()).select_from(LedgerEntry).where(
                LedgerEntry.firm_id == india.id, LedgerEntry.event_type == "exit_load_hold_recorded"))).scalar_one(), 1)
            await refused("the same setting twice", ex(ann).preview_change("set_load_hold", terms), "already recorded")
            await refused("the approval card refuses the older set",
                          ex(ann).preview_change("decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"}),
                          "holds loaded units", "200 of the FUND")
            await approve(rec)
            result = rec.payload["execution_result"]
            check("and approving it from a page places nothing",
                  (result["executed"], await placed(rec), "not known to be free of load" in result["note"]), (False, 0, True))

            print("\n=== A direct order is flagged, not refused ===")
            direct = await card(ann, "execute_orders", {"mandate_id": str(m1.id), "reason": "Client needs cash",
                                                        "orders": [{"symbol": "FUND", "side": "sell", "quantity": 400}]})
            check("the card flags it", "This mandate holds loaded units, and this order sells some" in direct["Note"], True)
            free = await fr.hold_conflicts(s, india, m1, [order(a1, fund, 300)])
            check("a sale inside the free front raises nothing", free, [])
            check("two sales share one queue", len(await fr.hold_conflicts(s, india, m1, [order(a1, fund, 200), order(a1, fund, 200)])), 1)
            check("a sale the IPS requires is not read", await fr.hold_conflicts(s, india, m1, [{**order(a1, fund, 900), "load_exempt": True}]), [])

            print("\n=== The next run keeps to the load-free front ===")
            rec.status = "dismissed"
            await s.flush()
            again = await propose(m1)
            sold = [(o["symbol"], o["quantity"]) for o in again.payload["order_set"] if o["side"] == "sell"]
            check("only the 300 free units are sold", sold, [("FUND", 300.0)])
            check("what waits is on the proposal", [(h["symbol"], h["units"]) for h in again.payload["load_hold"]["held"]], [("FUND", 200.0)])
            check("with no load on what is sold", again.payload["frictions"]["totals"]["exit_load"], 0.0)
            check("the run card carries both", sorted(k for k in narration.rebalance_figures(again.payload) if k in ("frictions", "load_hold")),
                  ["frictions", "load_hold"])
            await approve(again)
            check("it is approved and placed", (again.payload["execution_result"]["executed"], await placed(again) > 0), (True, True))
            m3, a3 = await book(india, sharma, "Anya", core.id, holdings=[(bare, [(1000, 800)])])
            await ex(ann).execute("set_load_hold", {"mandate_id": str(m3.id), "hold": "true", "reason": "Avoid loads"})
            unknown = await propose(m3)
            check("a scheme with no load on file is held, and said so",
                  ([o for o in unknown.payload["order_set"] if o["side"] == "sell"],
                   "no exit load is on file" in unknown.payload["load_hold"]["held"][0]["why"]), ([], True))
            await ex(ann).execute("set_load_hold", {"mandate_id": str(m3.id), "hold": False, "reason": "Released at review"})
            released = await propose(m3)
            check("released, the run trims as before",
                  ([o["quantity"] for o in released.payload["order_set"] if o["side"] == "sell"], "load_hold" in released.payload), ([500.0], False))

            print("\n=== The exit load charged, from the confirmation ===")

            async def filled(a, i, units, side="sell", recommendation=None):
                o = Order(id=uuid.uuid4(), firm_id=a.firm_id, account_id=a.id, instrument_id=i.id, mandate_id=a.mandate_id, side=side,
                          status=OrderStatus.FILLED, quantity=units, filled_quantity=units, avg_fill_price=100,
                          recommendation_id=recommendation)
                s.add(o)
                await s.flush()
                return o

            base = (await s.execute(select(func.count()).select_from(Order).where(Order.firm_id == india.id, Order.side == "sell"))).scalar_one()
            for o in (await s.execute(select(Order).where(Order.firm_id == india.id))).scalars().all():
                await s.delete(o)
            await s.flush()
            check("the placed redemption above was on the book", base, 1)

            async def metric(u):
                view = await cs.view(s, india, role=u.role, user_id=u.id)
                return {m["key"]: m for m in view["metrics"]}.get("exit_load"), view

            m, _ = await metric(users["cora"])
            check("with no redemption it is not assessed", (m["assessed"], m["missing"][0]), (False, "No mutual fund redemption is on the book"))
            one, two, three = await filled(a2, fund, 100), await filled(a2, fund, 50), await filled(a2, debt, 10)
            bought, exch = await filled(a2, fund, 10, "buy"), await filled(a2, share, 10)
            m, _ = await metric(users["cora"])
            check("with nothing recorded, still not assessed: three redemptions, no share sale or purchase",
                  (m["assessed"], m["data"]["redemptions"], m["data"]["unrecorded"], m["missing"][0]),
                  (False, 3, 3, "No redemption has its exit load recorded"))
            rail = {"rail": "bse_star_mf", "rta": "cams", "cutoff_rule": "standard", "order_on": today.isoformat(), "order_time": "11:00",
                    "nav_date_reported": today.isoformat(), "document": "CAMS confirmation on file"}
            card_ = await card(users["ops"], "record_mf_order", {**rail, "order_id": str(one.id), "exit_load_charged": 80})
            check("the card shows the charge", card_["Exit load charged"], "₹80.00")
            await ex(users["ops"]).execute("record_mf_order", {**rail, "order_id": str(one.id), "exit_load_charged": 80})
            await ex(users["ops"]).execute("record_mf_order", {**rail, "order_id": str(three.id), "exit_load_charged": 0})
            await ex(users["ops"]).execute("record_mf_order", {**rail, "order_id": str(two.id)})
            rows = {r["order_id"]: r for r in (await mf_orders.overview(s, india))["orders"]}
            check("recorded, nil where the confirmation says none, and not recorded where it says nothing",
                  [rows[str(o.id)]["exit_load_charged"] for o in (one, three, two)], [80.0, 0.0, None])
            await refused("a purchase pays none", ex(users["ops"]).preview_change("record_mf_order", {**rail, "order_id": str(bought.id), "exit_load_charged": 5}),
                          "purchase pays no exit load")
            for label, value, say in (("below nothing", -1, "below nothing"), ("more than the redemption", 10_001, "more than the redemption"),
                                      ("not a figure", "lots", "in rupees")):
                await refused(label, ex(users["ops"]).preview_change("record_mf_order", {
                    **rail, "order_id": str(two.id), "exit_load_charged": value, "reason": "Correction"}), say)
            await ex(users["ops"]).execute("record_mf_order", {**rail, "order_id": str(one.id), "folio": "F-1", "reason": "Folio added"})
            check("a correction that does not state it keeps it",
                  {r["order_id"]: r["exit_load_charged"] for r in (await mf_orders.overview(s, india))["orders"]}[str(one.id)], 80.0)
            m, view = await metric(users["cora"])
            check("leakage: Rs 80 over the two redemptions that state it",
                  (m["assessed"], m["numerator"]["value"], m["denominator"]["value"], m["rate_pct"]), (True, 80.0, 11000.0, 0.7))
            check("the one with none recorded is listed and left out",
                  (m["data"]["unrecorded"], m["count"], sorted(r[5] for r in m["rows"])),
                  (1, "₹80 on 1 of 2 redemption(s) recorded", ["Not recorded", "₹0", "₹80"]))
            _, seen = await metric(users["rita"])
            check("research, which reads no client file, does not read it", "Exit-load leakage" in seen["left_out"], True)
            check("the tool takes the charge", "exit_load_charged" in [i.name for i in TOOLS["record_mf_order"].inputs], True)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
