"""The transition glidepath, India (B-436).

    python -m tests.verify_transition

Against throwaway SQLite databases, this checks that:

  - the exit load calendar (`frictions`) reads a holding's record, then the scheme's, then "sold on an exchange", else not
    recorded and never zero, and works a load oldest lot first as a hand calculation does;
  - no year's sales take a taxpayer's counted gain past their budget, in date order; losses go first, then the lowest gain
    per rupee; part sales relieve the oldest lots; what does not fit is left over;
  - no exit load is paid where waiting avoids it, unless the draft says to sell without waiting;
  - a holding with something missing is listed as not assessed and not scheduled;
  - the exhibit's gain still to be realised never rises at flat prices, and distance from model weights is a hand figure;
  - drafting writes no row; adopting is an adviser's, behind a card, on the draft as it stands, and its figures do not
    move when prices do; it places no order and moves nothing; and
  - on the demonstration firm the Mehtas' five exits run over two tax years inside their budgets, added to their
    consolidation story without replacing it.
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
from app.api import transition as route
from app.aurea_core import consolidation as con
from app.aurea_core import (firm_time, frictions, held_away, law_figures, markets, model_governance, risk_profile, scheme_facts, sip,
                            tax_india as ti, transition as tr)
from app.aurea_core.rebalancing import counted_gain
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState
from app.llm import follow_ups
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.consent_registry import ConsentRecord
from app.models.consolidation import ConsolidationDecision, ConsolidationFacts
from app.models.enums import MarketType, OrderStatus, UserRole
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Account, Household, Mandate, Person
from app.models.held_away import HeldAwayHolding
from app.models.identity import User
from app.models.india_rem_e import AgreementContent
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.sip import Sip
from app.models.tenant import Firm
from app.models.trading import Order
from app.models.transition import TransitionEvent, TransitionPlan

PASS, FAIL = [], []
R = UserRole
FRONTEND = Path(__file__).resolve().parents[2] / "frontend"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, tr.TransitionError) as e:
        said = str(e)
        ok = all(c.lower() in said.lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {said[:200]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def weekday(day: date) -> date:
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def year_label(day: date) -> str:
    return markets.tax_year(markets.MARKETS["IN"], day)["label"]


def within_budgets(plan: dict, bases: dict | None = None) -> list[str]:
    """Worked from the sale rows alone: every taxpayer and year whose counted gain passes the budget, in date order."""
    over = []
    for payer in plan["taxpayers"]:
        for year in payer["years"]:
            if year["budget"] is None:
                continue
            rows = sorted((r for r in plan["sales"] if r["taxpayer"] == payer["taxpayer"]
                           and year_label(date.fromisoformat(r["date"])) == year["tax_year"]), key=lambda r: r["date"])
            running = dict((bases or {}).get((payer["taxpayer"], year["tax_year"])) or {})
            day = None
            for r in rows:
                running = {b: running.get(b, 0) + r["buckets"][b] for b in ti.BUCKETS}
                day = r["date"]
                same_day = [x for x in rows if x["date"] == day]
                if r is same_day[-1] and counted_gain(running) > year["budget"]["amount"] + 0.02:
                    over.append(f"{payer['taxpayer']} {year['tax_year']} on {day}: {counted_gain(running):,.2f}")
    return over


def pure() -> None:
    print("\n=== The exit load calendar ===")
    bought = date(2026, 1, 10)
    facts = scheme_facts.SchemeFacts(uuid.uuid4(), exit_load=[{"rate": 0.01, "within_days": 365}, {"rate": 0.005, "within_days": 730}],
                                     sources={"exit_load": scheme_facts.Source("SID", date(2026, 1, 1), "r")})
    two = frictions.from_scheme(facts)
    check("a scheme's slab holds through its last day", (frictions.rate_on(two, bought, bought + timedelta(days=365)),
                                                          frictions.rate_on(two, bought, bought + timedelta(days=366))), (0.01, 0.005))
    check("free the day after the longest period", (frictions.load_free_on(two, bought), frictions.rate_on(two, bought, bought + timedelta(days=731))),
          (bought + timedelta(days=731), 0.0))
    own = frictions.from_holding({"exit_load_rate": 0.01, "exit_load_days": 365, "document": "statement"})
    check("a holding's record: held fewer than N days", (frictions.rate_on(own, bought, bought + timedelta(days=364)),
                                                         frictions.load_free_on(own, bought)), (0.01, bought + timedelta(days=365)))
    forever = frictions.from_holding({"exit_load_rate": 0.02, "exit_load_days": None})
    check("a load with no period is never free", (frictions.never_free(forever), frictions.load_free_on(forever, bought),
                                                  frictions.rate_on(forever, bought, bought + timedelta(days=4000))), (True, None, 0.02))
    none = frictions.from_scheme(scheme_facts.SchemeFacts(uuid.uuid4(), exit_load=[]))
    check("a document that states none is no load", (none.charges, frictions.load_free_on(none, bought), frictions.say(none)),
          (False, bought, "Document states none"))
    check("no record is not recorded, never zero", (frictions.from_scheme(scheme_facts.SchemeFacts(uuid.uuid4())),
                                                   frictions.rate_on(None, bought, bought)), (None, None))
    etf = Instrument(symbol="X.NS", name="X", asset_class="equity", values_tags={})
    fund = Instrument(symbol="AMFI-1", name="F", asset_class="equity", values_tags={"amfi_code": "1", "fund_plan": "direct"})
    check("an exchange sale carries no fund load", frictions.load_of(instrument=etf, tax_class="equity_fund").basis, "exchange")
    check("a fund unit does not", (frictions.load_of(instrument=fund, tax_class="equity_fund"),
                                   frictions.load_of(form="folio", tax_class="listed_equity")), (None, None))
    check("a share in a demat does", frictions.load_of(form="demat", tax_class="listed_equity").basis, "exchange")
    check("the holding's record comes before the scheme's", frictions.load_of(instrument=fund, scheme=facts, holding={"exit_load_rate": 0.0}).basis, "holding")
    check("then the scheme's", frictions.load_of(instrument=fund, scheme=facts, holding={"exit_load_rate": None}).basis, "scheme")
    sold = date(2026, 9, 1)
    lots = [{"units": 100, "acquired_on": "2026-06-01"}, {"units": 200, "acquired_on": date(2024, 1, 1)}]
    worked = frictions.charge(own, lots, price=50.0, sold_on=sold, units=250)
    # The old lot goes first (200 units, no load), then 50 of the recent one at 1% of Rs 2,500.
    check("charged oldest lot first, across two lots", (worked["load"], worked["loaded_units"], [r["units"] for r in worked["rows"]]), (25.0, 50.0, [200, 50]))
    check("with no load recorded the charge is not recorded", frictions.charge(None, lots, price=50.0, sold_on=sold)["load"], None)
    cal = frictions.calendar(own, lots, price=50.0, today=sold, tax_class="equity_fund")
    check("the calendar gives the load-free day and the long-term day", [(c["load_free_on"], c["long_term_from"]) for c in cal],
          [("2024-12-31", ti.long_term_from("equity_fund", date(2024, 1, 1)).isoformat()),
           ("2027-06-01", ti.long_term_from("equity_fund", date(2026, 6, 1)).isoformat())])

    print("\n=== Inputs ===")
    ref = str(uuid.uuid4())
    check("an exit is read as holding, product reason and why",
          tr.parse_exits(f"{ref}: cost: Costs more than the index line"), [{"holding_id": ref, "product_reason": "cost",
                                                                          "reason": "Costs more than the index line"}])
    for label, value, words in (("consolidating is not a product reason", f"{ref}: consolidating: tidy the family's book up", "about the product"),
                                ("a reason is a sentence", f"{ref}: cost: dear", "sentence"), ("the shape is stated", ref, "holding_id")):
        try:
            tr.parse_exits(value)
            check(label, "read", "refused")
        except tr.TransitionError as e:
            check(label, words in str(e), True)
    check("five tax years unless said", (tr.parse_years(None), tr.parse_years("2")), (5, 2))
    for bad in (0, 11, "soon"):
        try:
            tr.parse_years(bad)
            check(f"years {bad} refused", "read", "refused")
        except tr.TransitionError:
            check(f"years {bad} refused", "refused", "refused")


async def main() -> int:
    pure()
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await fixture(s)
    finally:
        await db.dispose()
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await demonstration(s)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


async def fixture(s) -> None:
    india = Firm(id=uuid.uuid4(), name="Ganga", slug="ganga", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                 settings={"timezone": "Asia/Kolkata", "demonstration": True, "licences": ["investment_adviser"]})
    other = Firm(id=uuid.uuid4(), name="Other", slug="other", jurisdiction="IN", base_currency="INR", settings={"timezone": "Asia/Kolkata"})
    nz = Firm(id=uuid.uuid4(), name="Tui", slug="tui", jurisdiction="NZ", base_currency="NZD", settings={})
    s.add_all([india, other, nz])
    await s.flush()
    today = firm_time.today(india)
    users = {}
    for key, role, f in (("ann", R.ADVISER, india), ("para", R.PARAPLANNER, india), ("cora", R.COMPLIANCE, india), ("ops", R.OPERATIONS, india),
                         ("res", R.RESEARCH_CIO, india), ("pm", R.PORTFOLIO_TEAM, india), ("adm", R.ADMIN, india), ("cli", R.CLIENT, india),
                         ("oann", R.ADVISER, other), ("nann", R.ADVISER, nz)):
        users[key] = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t.test", full_name=key.title(), hashed_password="x", role=role, is_active=True)
        s.add(users[key])
    await s.flush()
    ann = users["ann"]

    def ex(u):
        return ToolExecutors(s, u.id, u.role, u.firm_id)

    async def counts() -> dict:
        return {name: (await s.execute(select(func.count()).select_from(table))).scalar_one() for name, table in Base.metadata.tables.items()}

    async def instrument(symbol, cls, tax_class, close=100, real=True, tags=None, name=None):
        i = Instrument(id=uuid.uuid4(), firm_id=india.id, symbol=symbol, name=name or symbol, asset_class=cls, market_type=MarketType.PUBLIC,
                       currency="INR", values_tags={"tax_class": tax_class, **(tags or {})})
        s.add(i)
        await s.flush()
        s.add(Price(firm_id=india.id, instrument_id=i.id, as_of=today, close=close, currency="INR",
                    source="yahoo" if real else "synthetic", is_real=real))
        return i

    meq = await instrument("MEQ.NS", "equity", "equity_fund", name="Model Equity ETF")
    debt = await instrument("ALPHA-DEBT", "fixed_income", "specified_fund", close=10, name="Alpha Debt Fund - Direct - Growth",
                            tags={"amfi_code": "900001", "fund_plan": "direct", "scheme": "Alpha Debt Fund", "amc": "Alpha Mutual Fund"})
    old = await instrument("OLD.NS", "equity", "listed_equity", name="Old Share")
    stale = await instrument("STALE.NS", "equity", "listed_equity", real=False, name="Stale Share")

    model = ModelPortfolio(id=uuid.uuid4(), firm_id=india.id, name="Core", drift_band=0.05)
    s.add(model)
    await s.flush()
    s.add_all([TargetAllocation(firm_id=india.id, model_id=model.id, asset_class="equity", target_weight=0.6, instrument_id=meq.id),
               TargetAllocation(firm_id=india.id, model_id=model.id, asset_class="fixed_income", target_weight=0.4, instrument_id=debt.id)])
    await s.flush()
    await model_governance.propose(s, india, users["res"], model=str(model.id), pack="Puts forward the lines this model holds, for a test.",
                                   pack_document="Test pack")
    await model_governance.decide(s, india, users["pm"], model=str(model.id), decision="approve", minutes_document="Test minutes")

    home = Household(id=uuid.uuid4(), firm_id=india.id, name="The Rao Family", values={})
    s.add(home)
    await s.flush()

    async def person(name):
        p = Person(id=uuid.uuid4(), firm_id=india.id, household_id=home.id, full_name=name,
                   profile={"tax": {"regime": "new", "marginal_rate": 0.30, "annual_income": 3_000_000}})
        s.add(p)
        await s.flush()
        return p

    asha, bimal = await person("Asha Rao"), await person("Bimal Rao")

    async def book(p, holdings, cash=0, budget=None):
        limits = {"service_track": "investment_adviser", **({"cgt_budget": budget} if budget is not None else {})}
        m = Mandate(id=uuid.uuid4(), firm_id=india.id, person_id=p.id, name=f"{p.full_name} mandate", mandate_type="advisory",
                    model_portfolio_id=model.id, suitability={"capacity_for_loss": "high"}, constraints=limits)
        s.add(m)
        await s.flush()
        a = Account(id=uuid.uuid4(), firm_id=india.id, mandate_id=m.id, name=f"{p.full_name} demat", currency="INR", custodian="CDSL",
                    cash_balance=cash)
        s.add(a)
        await s.flush()
        made = {}
        for inst, units, cost, days in holdings:
            h = Holding(id=uuid.uuid4(), firm_id=india.id, account_id=a.id, instrument_id=inst.id, quantity=units,
                        market_value=units * 100, cost_basis=units * cost)
            s.add(h)
            await s.flush()
            s.add(TaxLot(firm_id=india.id, holding_id=h.id, quantity=units, cost_per_unit=cost, acquired_on=today - timedelta(days=days)))
            made[inst.symbol] = h
        await s.flush()
        return m, a, made

    asha_mandate, asha_account, hers = await book(asha, [(old, 1000, 40, 800), (meq, 100, 90, 800), (stale, 10, 90, 800)], budget=100_000)
    _, _, his = await book(bimal, [(meq, 100, 90, 800)], cash=5000)

    lines = {}

    async def elsewhere(key, owner, house, label, units, price, lots=None, klass="equity_fund", load=(0.0, None), decision="exit",
                        symbol=None, planned=None, part=None, why="performance"):
        out = await held_away.record_holding(s, home.id, firm_id=india.id, by="test", institution=house, instrument_name=f"{key} fund",
                                             value=units * price, value_on=today, source_document="Account statement", account_label=label,
                                             symbol=symbol, isin=None, quantity=units, person_id=owner.id if owner else None)
        lid = uuid.UUID(out["holding_id"])
        lines[key] = str(lid)
        if lots is not None:
            await con.record_facts(s, india, R.OPERATIONS, by="ops", line_id=lid, form="demat" if label.startswith("Demat") else "folio",
                                   tax_class=klass, lots=[{"units": u, "cost_per_unit": c, "acquired_on": today - timedelta(days=d)} for u, c, d in lots],
                                   exit_load_rate=None if load is None else load[0], exit_load_days=None if load is None else load[1],
                                   document="Capital gains statement")
        if decision:
            terms = {"product_reason": why, "planned_on": planned or today, "units": part} if decision == "exit" else {}
            await con.record_classification(s, india, R.ADVISER, by="ann", line_ids=[lid], decision=decision,
                                            reason="The adviser's reason on file", **terms)

    await elsewhere("Loss", asha, "Beta Mutual Fund", "Folio F-1", 1000, 100, [(1000, 130, 700)])
    await elsewhere("Gain", asha, "Alpha Mutual Fund", "Folio F-2", 2000, 100, [(1000, 50, 800), (1000, 50, 200)], load=(0.01, 365))
    await elsewhere("Big", asha, "Gamma Mutual Fund", "Folio F-3", 25000, 50, [(25000, 40, 900)])
    await elsewhere("NoLots", asha, "Beta Mutual Fund", "Folio F-4", 10, 100, None)
    await elsewhere("NoLoad", asha, "Beta Mutual Fund", "Folio F-5", 100, 100, [(100, 90, 500)], load=None)
    await elsewhere("Kept", asha, "Beta Mutual Fund", "Folio F-6", 100, 100, [(100, 90, 500)], decision="keep_remap")
    await elsewhere("Joint", None, "Beta Mutual Fund", "Folio F-7", 100, 100, [(100, 90, 500)])
    await elsewhere("Listed", bimal, "Old Broker", "Demat DP-8", 1000, 100, [(1000, 60, 800)], load=None, symbol="MEQ.NS", part=500)
    await elsewhere("Loaded", bimal, "Delta Mutual Fund", "Folio F-9", 2000, 100, [(1000, 80, 800), (1000, 80, 200)], load=(0.01, 365))
    await elsewhere("Unsorted", bimal, "Delta Mutual Fund", "Folio F-10", 10, 100, None, decision=None)
    await sip.record(s, india, asha_account.id, by="test", instrument="ALPHA-DEBT", amount=10_000, day_of_month=5, starts_on=today,
                     ends_on=None, evidence_ref=None, simulated=True)
    await s.flush()
    old_exit = f"{hers['OLD.NS'].id}: cost: The adviser says this share should go"

    print("\n=== A draft writes nothing ===")
    before = await counts()
    plan = await tr.draft(s, home.id, firm_id=india.id, exits=old_exit)
    again = await tr.draft(s, home.id, firm_id=india.id, exits=old_exit)
    check("no row is added to any table", {k: v for k, v in (await counts()).items() if v != before[k]}, {})
    check("nothing is left unsaved in the session", (len(s.new), len(s.dirty), len(s.deleted)), (0, 0, 0))
    check("the same day and inputs give the same draft code", plan["fingerprint"], again["fingerprint"])
    check("it says it is a draft and an estimate", (plan["state"], plan["estimate"]), ("draft", True))

    print("\n=== Each taxpayer alone, inside the budget ===")
    by_name = {p["taxpayer"]: p for p in plan["taxpayers"]}
    check("no year passes any budget, in date order", within_budgets(plan), [])
    check("and the year's own figures say the same", [y for p in plan["taxpayers"] for y in p["years"]
                                                      if y["budget"] and y["counted_total"] > y["budget"]["amount"] + 0.01], [])
    mine = [r for r in plan["sales"] if r["taxpayer"] == "Asha Rao"]
    order = list(dict.fromkeys(r["holding"] for r in mine))
    check("losses first, then the lowest gain per rupee", order, ["Loss fund", "Big fund", "Gain fund", "Old Share"])
    big = [(r["units"], r["gain"], r["part"]) for r in mine if r["holding"] == "Big fund"]
    # Year one: the loss of 30,000 makes room, so 13,000 units at a gain of 10 each; then 10,000 a year; then the rest.
    check("part sales fill each year's room", big, [(13000, 130000.0, True), (10000, 100000.0, True), (2000, 20000.0, True)])
    years = by_name["Asha Rao"]["years"]
    check("four tax years, each at its budget", [(y["counted_total"], y["left"]) for y in years],
          [(100000.0, 0.0), (100000.0, 0.0), (100000.0, 0.0), (80000.0, 20000.0)])
    check("the budget is the mandate's, and named", (years[0]["budget"]["amount"], years[0]["budget"]["basis"]), (100000.0, "mandate"))
    gain_rows = [r for r in mine if r["holding"] == "Gain fund"]
    check("a part sale takes the oldest lot first", [(r["units"], len(r["lots"])) for r in gain_rows], [(1600, 2), (400, 1)])
    check("a later year starts on 1 April or the next weekday", sorted({r["date"] for r in mine})[1:],
          [weekday(date(int(y["tax_year"][:4]), 4, 1)).isoformat() for y in years[1:]])
    check("the exemption is read year by year, the loss set off first", [y["exemption"]["used_by_plan"] for y in years],
          [100000.0, 100000.0, 100000.0, 80000.0])
    check("so no tax is estimated inside the exemption", [y["tax_estimate"] for y in years], [0.0, 0.0, 0.0, 0.0])
    check("no budget on file holds nothing back, and is said", [(y["budget"], y["left"]) for y in by_name["Bimal Rao"]["years"]][0], (None, None))

    print("\n=== The load calendar ===")
    his_rows = [r for r in plan["sales"] if r["holding"] == "Loaded fund"]
    free = weekday(today + timedelta(days=165))
    check("the free lot goes now, the recent one waits for its load-free day", [(r["date"], r["units"]) for r in his_rows],
          [(weekday(today).isoformat(), 1000), (free.isoformat(), 1000)])
    check("no load is paid where waiting avoids it", (sum(r["exit_load"] or 0 for r in plan["sales"]), plan["totals"]["exit_load"]), (0, 0))
    check("the wait and what it avoids are shown", (his_rows[1]["waited_for_load"] is not None, his_rows[1]["load_avoided"]), (True, 1000.0))
    check("the calendar lists the loaded lot with its free day",
          [(c["holding"], c["load_free_on"]) for c in plan["load_calendar"] if c["holding"] == "Loaded fund"],
          [("Loaded fund", (today + timedelta(days=165)).isoformat())])
    hurried = await tr.draft(s, home.id, firm_id=india.id, exits=old_exit, sell_despite_load=lines["Loaded"])
    rows = [r for r in hurried["sales"] if r["holding"] == "Loaded fund"]
    check("told not to wait, it sells both today and shows the load", [(r["units"], r["exit_load"], r["sold_despite_load"]) for r in rows],
          [(2000, 1000.0, True)])
    listed = [r for r in plan["sales"] if r["holding"] == "Listed fund"]
    check("an exit of part of a holding sells that part", [(r["units"], r["gain"]) for r in listed], [(500, 20000.0)])
    check("a listed unit in a demat carries no fund load", listed[0]["load_terms"], "Sold on an exchange: no fund exit load")

    print("\n=== Not assessed, left over and the first steps ===")
    missing = {r["holding"]: r["missing"] for r in plan["not_assessed"]}
    check("each holding with something missing is listed", sorted(missing), ["Joint fund", "NoLoad fund", "NoLots fund"])
    check("with what is missing", (any("cost" in m for m in missing["NoLots fund"]), missing["NoLoad fund"],
                                   any("holder" in m for m in missing["Joint fund"])),
          (True, ["exit load: not recorded from the scheme document"], True))
    check("and none of them is scheduled", [r["holding"] for r in plan["sales"] if r["holding"] in missing], [])
    with_load = await tr.draft(s, home.id, firm_id=india.id, sell_despite_load=lines["NoLoad"])
    sold = [r for r in with_load["sales"] if r["holding"] == "NoLoad fund"]
    check("told to sell it anyway, its load reads not recorded, never zero", ([r["exit_load"] for r in sold], with_load["totals"]["load_not_recorded"]),
          ([None], 1))
    unpriced = await tr.draft(s, home.id, firm_id=india.id, exits=f"{hers['STALE.NS'].id}: cost: The adviser says this share should go")
    check("a holding with no real price is not assessed", [r["missing"] for r in unpriced["not_assessed"] if r["holding"] == "Stale Share"], [["a real price"]])
    check("the code change not yet made is listed first", [(r["holding"], r["action"], r["status"]) for r in plan["first"]],
          [("Kept fund", "code_change", "not_requested")])
    check("a holding nobody classified is listed, not sold", [r["holding"] for r in plan["unclassified"]], ["Unsorted fund"])
    check("holdings off the model on the managed book are named with their id",
          sorted(r["holding"] for r in plan["off_model"]), ["Stale Share"])
    short = await tr.draft(s, home.id, firm_id=india.id, exits=old_exit, years=2)
    check("what the years planned cannot take is left over",
          sorted((r["holding"], r["units"], r["why"]) for r in short["left_over"]),
          [("Big fund", 2000, "budget"), ("Gain fund", 2000, "budget"), ("Old Share", 1000, "budget")])
    check("and still no year passes a budget", within_budgets(short), [])

    print("\n=== The quarterly exhibit ===")
    exhibit = plan["exhibit"]
    to_go = [q["gain_to_realise"] for q in exhibit]
    check("it opens today with every gain to be realised", (exhibit[0]["quarter"], to_go[0]), ("Today", 470000.0))
    check("the gain still to be realised never rises", all(a >= b for a, b in zip(to_go, to_go[1:])), True)
    check("and reaches nothing when every sale is dated", to_go[-1], 0.0)
    check("left over gains stay in it", short["exhibit"][-1]["gain_to_realise"], 180000.0)
    now = next(t for t in exhibit[0]["taxpayers"] if t["taxpayer"] == "Bimal Rao")
    # Rs 1,10,000 of 3,16,000 is on the equity line; nothing is on the debt line; the rest, cash included, is off the model.
    hand = round((abs(110000 / 316000 - 0.6) + 0.4 + 206000 / 316000) / 2, 4)
    check("distance from model weights is a hand figure", now["distance_by_line"], hand)
    check("it falls as the sales are reinvested", exhibit[-1]["distance_by_line"] < exhibit[0]["distance_by_line"], True)
    last_day = date(int(exhibit[-1]["to"][:4]), int(exhibit[-1]["to"][5:7]), int(exhibit[-1]["to"][8:]))
    due = [d for y in range(today.year, last_day.year + 1) for m in range(1, 13) if today < (d := date(y, m, 5)) <= last_day]
    check("registered SIP instalments are counted to the end", round(sum(q["sip"] for q in exhibit), 2), 10_000.0 * len(due))
    check("the exhibit ends with the last sale's tax year", exhibit[-1]["to"][5:], "03-31")
    check("each sale is counted once", sum(q["sales"] for q in exhibit), len(plan["sales"]))
    alpha = [r for r in mine if r["holding"] == "Gain fund"]
    check("a sale reinvested in the same fund house is labelled a switch", {r["switch_within"] for r in alpha}, {"Alpha Mutual Fund"})
    check("and only there", {r["switch_within"] for r in mine if r["holding"] == "Big fund"}, {None})
    check("proceeds are not counted back into the scheme sold", [b["symbol"] for b in listed[0]["buys"]], ["ALPHA-DEBT"])
    check("the assumptions say prices are flat and it is no tracking error",
          (any("flat" in a for a in plan["assumptions"]), any("not a forward tracking error" in a for a in plan["assumptions"])), (True, True))

    print("\n=== A sale already on its way is not planned twice ===")
    working = Order(firm_id=india.id, account_id=asha_account.id, instrument_id=old.id, mandate_id=asha_mandate.id, side="sell",
                    status=OrderStatus.PLACED, quantity=100, filled_quantity=0, est_price=100, est_value=10000, est_realised_gain=6000)
    s.add(working)
    await s.flush()
    pending = await tr.draft(s, home.id, firm_id=india.id, exits=old_exit)
    check("its units are left to it", sum(r["units"] for r in pending["sales"] if r["holding"] == "Old Share"), 900)
    check("and its gain counts against this year", next(p for p in pending["taxpayers"] if p["taxpayer"] == "Asha Rao")["years"][0]["pending"], 6000.0)
    check("still inside the budget", [y for p in pending["taxpayers"] for y in p["years"]
                                      if y["budget"] and y["counted_total"] > y["budget"]["amount"] + 0.01], [])
    await s.delete(working)
    await s.flush()

    print("\n=== What a draft refuses ===")
    await refused("a held-away holding is classified in the workbench",
                  tr.draft(s, home.id, firm_id=india.id, exits=f"{lines['Kept']}: cost: Costs more than it should"), "classify_holding")
    await refused("a holding the model buys is not an exit",
                  tr.draft(s, home.id, firm_id=india.id, exits=f"{hers['MEQ.NS'].id}: cost: Costs more than it should"), "model changes first")
    await refused("a holding of nobody's here", tr.draft(s, home.id, firm_id=india.id, exits=f"{uuid.uuid4()}: cost: Costs more than it should"),
                  "not a holding")
    await refused("no load to stop waiting for", tr.draft(s, home.id, firm_id=india.id, sell_despite_load=lines["Kept"]), "no load")
    await refused("another firm's household", tr.draft(s, home.id, firm_id=other.id), "no such household")
    kiwi = Household(id=uuid.uuid4(), firm_id=nz.id, name="Kiwi", values={})
    s.add(kiwi)
    await s.flush()
    check("outside India it does not apply", (await tr.draft(s, kiwi.id, firm_id=nz.id))["applies"], False)

    print("\n=== Tools, roles and the card ===")
    check("a draft and a read change nothing; adopting stops for a Confirm",
          [TOOLS[k].change_state for k in ("draft_transition_plan", "read_transition_plan", "adopt_transition_plan")],
          [ToolChangeState.NO, ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION])
    check("only an adviser adopts", {r.value for r in TOOLS["adopt_transition_plan"].roles_required}, {"adviser"})
    check("a client holds none of them", [k for k in CLIENT_TOOLS if "transition" in k], [])
    await refused("the executor refuses a client's draft", ex(users["cli"]).draft_transition_plan({"household_id": str(home.id)}), "staff")
    await refused("and a client's read", ex(users["cli"]).read_transition_plan({"household_id": str(home.id)}), "staff")
    shown = await ex(users["cora"]).draft_transition_plan({"household_id": str(home.id), "exits": old_exit})
    check("compliance may draft, with the code in the answer", (shown["fingerprint"], shown["fingerprint"] in shown["message"]), (plan["fingerprint"], True))
    check("the answer says the distance is no tracking error", "not a tracking error" in shown["message"], True)
    none = await ex(ann).read_transition_plan({"household_id": str(home.id)})
    check("with nothing adopted it says so", (none["adopted"], "No transition plan is adopted" in none["message"]), (None, True))
    terms = {"household_id": str(home.id), "exits": old_exit, "draft": plan["fingerprint"], "document": "Adoption note signed by both",
             "reason": "Agreed at the review meeting"}
    await refused("no advice before the paperwork", ex(ann).preview_change("adopt_transition_plan", terms), "paperwork")
    for p in (asha, bimal):
        await risk_profile.submit(s, home.id, {q["key"]: q["options"][1] for q in risk_profile.QUESTIONS}, firm_id=india.id, by="test",
                                  role="adviser", subject_id=p.id)
    await risk_profile.submit(s, home.id, {q["key"]: q["options"][1] for q in risk_profile.QUESTIONS}, firm_id=india.id, by="test", role="adviser")
    for name in ("Asha Rao", "Bimal Rao"):
        for kind in ("advisory_agreement", "ai_use_disclosure", "investor_charter", "risk_profile", "non_sebi_declaration"):
            s.add(ConsentRecord(firm_id=india.id, household_id=home.id, kind=kind, status="granted", given_by=name, given_on=today,
                                method="e_signature", evidence="Signed pack", recorded_by="test"))
    s.add(AgreementContent(firm_id=india.id, household_id=home.id, annexure_a=True, mitc=True, source="person", source_document="Signed pack",
                           recorded_by="test"))
    await s.flush()
    before = await counts()
    card = (await ex(ann).preview_change("adopt_transition_plan", terms))["rows"]
    said = {r["label"]: r["value"] for r in card}
    check("the card names the client, version and sales", (said["Client"], said["Version"], said["Sales"].startswith(str(plan["totals"]["sales"]))),
          ("The Rao Family", "1", True))
    check("each taxpayer's year against the budget", all(f"Asha Rao, {y['tax_year']}" in said for y in years), True)
    check("what it does not do", "Places and approves no order" in said["Effect"], True)
    check("showing the card writes nothing", await counts(), before)
    await refused("a paraplanner does not adopt", ex(users["para"]).preview_change("adopt_transition_plan", terms), "adviser")
    await refused("nor an administrator", ex(users["adm"]).adopt_transition_plan(terms), "adviser")
    await refused("no draft code", ex(ann).preview_change("adopt_transition_plan", {**terms, "draft": ""}), "draft the plan first")
    await refused("another draft's code", ex(ann).preview_change("adopt_transition_plan", {**terms, "draft": "0" * 40}), "draft it again")
    await refused("other inputs than drafted", ex(ann).preview_change("adopt_transition_plan", {**terms, "years": 2}), "draft it again")
    await refused("no document", ex(ann).preview_change("adopt_transition_plan", {**terms, "document": ""}), "document")
    await refused("no reason", ex(ann).adopt_transition_plan({**terms, "reason": "ok"}), "why")
    check("nothing was written by the refusals", await counts(), before)

    print("\n=== Adopting freezes the figures ===")

    async def holdings_now():
        return sorted((str(h.id), float(h.quantity)) for h in (await s.execute(select(Holding))).scalars().all())

    async def cash_now():
        return sorted((str(a.id), float(a.cash_balance)) for a in (await s.execute(select(Account))).scalars().all())

    held, cash = await holdings_now(), await cash_now()
    done = await ex(ann).adopt_transition_plan(terms)
    check("version 1 on file with its document", (done["adopted"]["version"], done["adopted"]["document"], done["adopted"]["adopted_by"]),
          (1, "Adoption note signed by both", "ann@t.test"))
    after = await counts()
    check("one plan, one event, one ledger entry and nothing else",
          {k: after[k] - before[k] for k in after if after[k] != before[k]},
          {"transition_plan": 1, "transition_event": 1, "ledger_entry": 1})
    check("no order or proposal", (after[Order.__tablename__], after[Recommendation.__tablename__]), (0, 0))
    check("no holding or cash moved, and the SIP stands",
          (await holdings_now() == held, await cash_now() == cash, (await s.execute(select(Sip.ended_on))).scalar_one()), (True, True, None))
    frozen = done["adopted"]["plan"]["sales"]
    price = (await s.execute(select(Price).where(Price.instrument_id == old.id))).scalar_one()
    price.close = 150
    await s.flush()
    read = await tr.read(s, home.id, firm_id=india.id)
    check("a price move changes nothing adopted", [(r["date"], r["units"], r["value"], r["gain"]) for r in read["adopted"]["plan"]["sales"]],
          [(r["date"], r["units"], r["value"], r["gain"]) for r in frozen])
    fresh = await tr.draft(s, home.id, firm_id=india.id, exits=old_exit)
    check("while a new draft reads the new price",
          (fresh["fingerprint"] != plan["fingerprint"], sum(r["value"] for r in fresh["sales"] if r["holding"] == "Old Share")), (True, 150000.0))
    check("and a price move alone is not listed as moved", read["moved_since"], [])
    await refused("the old draft can no longer be adopted", ex(ann).preview_change("adopt_transition_plan", terms), "draft it again")
    big_line = uuid.UUID(lines["Big"])
    await con.record_classification(s, india, R.ADVISER, by="ann", line_ids=[big_line], decision="keep_remap", reason="Kept after all")
    read = await ex(ann).read_transition_plan({"household_id": str(home.id)})
    check("what has moved since is listed beside the frozen figures",
          ([(m["holding"], m["what"]) for m in read["moved_since"]], len(read["adopted"]["plan"]["sales"])),
          ([("Big fund", "No longer classified to exit")], len(frozen)))
    check("and the answer says the figures are as they stood", "as they stood then" in read["message"], True)
    fresh = await tr.draft(s, home.id, firm_id=india.id, exits=old_exit)
    second = await ex(ann).adopt_transition_plan({**terms, "draft": fresh["fingerprint"], "reason": "Re-drafted after the review"})
    check("a later adoption is a new version, the first kept", (second["adopted"]["version"], [v["version"] for v in second["versions"]]), (2, [2, 1]))
    events = (await s.execute(select(TransitionEvent.kind).join(TransitionPlan, TransitionPlan.id == TransitionEvent.plan_id)
                              .where(TransitionPlan.version == 1).order_by(TransitionEvent.seq))).scalars().all()
    check("and says it was superseded", list(events), ["adopted", "superseded"])
    check("the ledger carries both", (await s.execute(select(func.count()).select_from(LedgerEntry).where(
        LedgerEntry.event_type == "transition_plan_adopted"))).scalar_one(), 2)
    everyone = await ex(users["cora"]).read_transition_plan({})
    check("the firm's list names the household and its version", [(h["household"], h["version"]) for h in everyone["households"]], [("The Rao Family", 2)])
    check("another firm reads none", (await tr.for_firm(s, other.id))["households"], [])
    await refused("nor this household", tr.read(s, home.id, firm_id=other.id), "no such household")

    print("\n=== The page, the pane and what comes next ===")
    page = await route.household(home.id, user=ann, firm=india, db=s)
    check("the page reads the adopted plan and today's draft", (page["adopted"]["version"], page["draft"]["state"], page["can_adopt"]), (2, "draft", True))
    check("a paraplanner reads and does not adopt", (await route.household(home.id, user=users["para"], firm=india, db=s))["can_adopt"], False)
    check("the route is for the same readers, no client", R.CLIENT in tr.READERS, False)
    panes = (FRONTEND / "lib" / "paneViews.ts").read_text(encoding="utf-8")
    card = (FRONTEND / "app" / "workspace" / "components" / "artifacts" / "TransitionCard.tsx").read_text(encoding="utf-8")
    check("B-555: the card lists each legal figure by its label, never the raw key, and each has one",
          ("{f.label}</span>" in card, "f.key.replace" in card, [f["key"] for f in law_figures.cited(tr.LAW_KEYS, date.today()) if not f["label"]]),
          (True, False, []))
    renderer = (FRONTEND / "app" / "workspace" / "components" / "artifacts" / "ArtifactRenderer.tsx").read_text(encoding="utf-8")
    for key in ("draft_transition_plan", "adopt_transition_plan", "read_transition_plan"):
        check(f"{key} has its card and opens the Consolidation page", (f'case "{key}":' in renderer, f'case "{key}":' in panes), (True, True))
    next_ = follow_ups.derive(R.ADVISER, [{"tool_key": "draft_transition_plan", "inputs": {}, "result": plan}], india=True, firm_jurisdiction="IN")
    check("it offers what comes next", any("gain budget" in x for x in next_), True)


async def demonstration(s) -> None:
    from seed import india_demo, india_demo_backfill, india_mehta, india_transition

    print("\n=== The demonstration firm: the Mehtas ===")
    firm = await india_demo.build(s, quotes=None)
    await s.commit()
    # No market quotes are fetched here: the demonstration's reference closes stand in as the day's real prices.
    for p in (await s.execute(select(Price).where(Price.firm_id == firm.id))).scalars().all():
        p.is_real, p.source = True, "test"
    await s.flush()
    home = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == india_mehta.HOME))).scalar_one()
    before = await con.for_household(s, home.id, firm_id=firm.id)
    check("the L200-2 story stands before: one exit", before["summary"]["classified"], {"keep_remap": 13, "transfer": 0, "exit": 1, "unclassified": 1})

    async def count(model):
        return (await s.execute(select(func.count()).select_from(model).where(model.firm_id == firm.id))).scalar_one()

    facts, decisions = await count(ConsolidationFacts), await count(ConsolidationDecision)
    report: list[str] = []
    check("the seed adds an exit load and a classification to four folios", await india_transition.add(s, firm, report), 8)
    check("nothing is skipped", report, [])
    check("a second run adds nothing", await india_transition.add(s, firm, report), 0)
    view = await con.for_household(s, home.id, firm_id=firm.id)
    check("nine kept or re-mapped, five to exit", view["summary"]["classified"], {"keep_remap": 9, "transfer": 0, "exit": 5, "unclassified": 1})
    check("the records are added and none edited", (await count(ConsolidationFacts) - facts, await count(ConsolidationDecision) - decisions), (4, 4))
    check("the confirmed code changes stay on file", view["summary"]["code_changes"], {"confirmed": 11})
    added = (await s.execute(select(ConsolidationDecision).where(ConsolidationDecision.decided_by == india_transition.BY))).scalars().all()
    check("each says it is a demonstration record", all("Demonstration" in d.reason for d in added), True)
    check("the backfill runs the step", "india_transition.add" in Path(india_demo_backfill.__file__).read_text(encoding="utf-8"), True)

    plan = await tr.draft(s, home.id, firm_id=firm.id)
    for r in plan["sales"]:
        print(f"    {r['date']}  {r['taxpayer']:<13} {r['holding'][:48]:<48} units {r['units']:>10,.3f}  gain {r['gain']:>10,.0f}  load {r['exit_load']}")
    for p in plan["taxpayers"]:
        for y in p["years"]:
            print(f"    {p['taxpayer']} {y['tax_year']}: counted {y['counted_total']:,.0f} of {(y['budget'] or {}).get('amount')}, "
                  f"exemption used {y['exemption']['used_by_plan']:,.0f}, tax {y['tax_estimate']:,.0f}")
    for q in plan["exhibit"]:
        print(f"    {q['quarter']:<14} to realise {q['gain_to_realise']:>10,.0f}  by line {q['distance_by_line']}  by class {q['distance_by_class']}  sip {q['sip']:,.0f}")
    t = plan["totals"]
    check("codes and transfers come first, all confirmed, none left to do",
          (plan["kept"]["code_change_done"], plan["kept"]["transfer_done"], plan["first"]), (11, 2, []))
    check("five exits, all dated", (t["holdings_sold"], t["left_over"], t["not_assessed"]), (5, 0, 0))
    check("over two tax years", len(t["years"]), 2)
    check("no year passes a budget", within_budgets(plan), [])
    check("both spouses have sales and use the exemption", sorted(p["taxpayer"] for p in plan["taxpayers"]
                                                                 if p["years"] and p["years"][0]["exemption"]["used_by_plan"] > 0),
          sorted([india_mehta.ANJALI, india_mehta.VIVEK]))
    check("no exit load is paid", t["exit_load"], 0)
    # Gains come from the lots and statement values the demonstration recorded, never typed to match the document.
    lots = {h["line_id"]: h for h in view["holdings"]}
    worked = sum(lots[ref]["value"] - sum(l["units"] * l["cost_per_unit"] for l in lots[ref]["facts"]["lots"]) for ref in {r["ref"] for r in plan["sales"]})
    check("the gains are what the lots and values give", abs(t["gain"] - worked) < 1, True)
    check("measured against the approved models", sorted({m["label"] for p in plan["taxpayers"] for m in p["models"]}), ["v2026.4"])
    to_go = [q["gain_to_realise"] for q in plan["exhibit"]]
    check("gains remaining fall to nothing", (all(a >= b for a, b in zip(to_go, to_go[1:])), to_go[0] > 0, to_go[-1]), (True, True, 0.0))
    check("distance from model weights falls", plan["exhibit"][-1]["distance_by_line"] < plan["exhibit"][0]["distance_by_line"], True)
    check("the SIPs are counted in", sum(q["sip"] for q in plan["exhibit"]) > 0, True)
    adviser = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == R.ADVISER, User.is_active.is_(True))
                               .order_by(User.email).limit(1))).scalar_one()
    done = await tr.adopt(s, firm, R.ADVISER, by=adviser.full_name, household_id=home.id, draft_code=plan["fingerprint"],
                          document="Adoption note, a demonstration", reason="Adopted in the demonstration")
    check("the adviser can adopt it on the demonstration firm", done["adopted"]["version"], 1)
    check("no plan was seeded before it", done["versions"][-1]["adopted_by"], adviser.full_name)

    folio = india_transition.EXITS[0][0]
    line = (await s.execute(select(HeldAwayHolding).where(HeldAwayHolding.household_id == home.id, HeldAwayHolding.account_label == folio,
                                                          HeldAwayHolding.status == "current"))).scalar_one()
    await con.record_classification(s, firm, R.ADVISER, by=adviser.full_name, line_ids=[line.id], decision="keep_remap", reason="Kept after all")
    check("a classification a person records later is never overwritten", await india_transition.add(s, firm), 0)
    mine = (await s.execute(select(ConsolidationDecision).where(ConsolidationDecision.decided_by == india_transition.BY))).scalars().all()
    due = next(d for d in mine if d.holding_key != con.holding_key(line))
    due.planned_on = firm_time.today(firm)
    await s.flush()
    check("a planned day of its own that has come due moves ahead", (await india_transition.add(s, firm), due.planned_on),
          (1, firm_time.today(firm) + timedelta(days=india_transition.EXIT_IN)))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
