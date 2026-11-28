"""Prove the completed after-tax view (B-438, L200-3 India sections 2, 3 and 6).

  1. The switch rule is a law_figures row: assumed, unreviewed, with its source and day, in counsel's tracker.
  2. Every real figure is (1 + the yearly return after tax) / (1 + inflation) - 1, on the planning assumptions' inflation,
     named with whose it is; with none recorded nothing after inflation is worked. Debt volatility only where recorded.
  3. No stated return reads not assessed. An equity savings fund is taxed by the tax class recorded on the scheme its
     return names, and is not assessed without one.
  4. A household's IDCW holdings are listed from the recorded option, managed and held elsewhere; a name is never read.
  5. A scheme sold and another of the same fund house bought is said on the order cards, the run card and the
     consolidation read, with the rule's source and day. Nothing writes, and a client holds none of it.

Runs against a throwaway SQLite database. No outside service is called.

    python -m tests.verify_after_tax_view
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.agents.drift_rebalancing as drift
import app.models  # noqa: F401  - registers every table on Base.metadata
from app.atlas import runtime
from app.atlas.base import Subject
from app.atlas.narration import rebalance_figures
from app.core.db import Base
from app.core.security import hash_password
from app.core.tools import TOOLS, tools_for_role
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import AgentKey, MarketType, UserRole
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Account, Household, Mandate, Person
from app.models.held_away import HeldAwayHolding
from app.models.identity import User
from app.models.india_tax_planning import StatedReturn
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.tenant import Firm

PASS, FAIL = [], []
BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "frontend"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def close(label: str, got, want, within: float = 0.011) -> None:
    ok = got is not None and abs(got - want) <= within
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {round(want, 4)!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except ExecutorError as e:
        ok = contains.lower() in str(e).lower()
        check(label if ok else f"{label} [{e}]", ok, True)
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def section(title: str, fn) -> None:
    """One part's checks. A part that raises is one failure, and the rest still run."""
    print(f"\n=== {title} ===")
    try:
        await fn()
    except Exception as exc:  # noqa: BLE001 - reported as a failure with what raised
        FAIL.append(title)
        print(f"  FAIL  {title}: {type(exc).__name__}: {str(exc)[:400]}")


def real(row: dict, amount: float, months: int, cpi: float) -> float:
    """The stated formula, from the figures the row carries."""
    yearly = (row["after_tax_value"] / amount) ** (12 / months) - 1
    return ((1 + yearly) / (1 + cpi) - 1) * 100


async def main() -> int:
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
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await run(s)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  failed: {f}")
    return 1 if FAIL else 0


async def run(s) -> None:
    from app.aurea_core import counsel_review, firm_time, fund_switches, law_figures, market_assumptions, rate_card, scheme_facts
    from seed import india_demo

    firm = await india_demo.build(s, quotes=None)
    await s.commit()
    today = firm_time.today(firm)
    users = {u.role: u for u in (await s.execute(select(User).where(User.firm_id == firm.id))).scalars().all()}
    for role in (UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM, UserRole.ADVISER, UserRole.COMPLIANCE):
        if role not in users:
            users[role] = User(firm_id=firm.id, email=f"{role.value}@b438.test", full_name=role.value, hashed_password=hash_password("pw"),
                               role=role, is_active=True)
            s.add(users[role])
    await s.flush()
    homes = {h.name: h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    people = {p.full_name: p for p in (await s.execute(select(Person).where(Person.firm_id == firm.id))).scalars().all()}
    sharma, rajesh = homes["The Sharma Family"], people["Rajesh Sharma"]
    other = Firm(name="Other", slug="other-b438", jurisdiction="IN", base_currency="INR", settings={})
    s.add(other)
    await s.flush()

    def ex(role, f=firm):
        return ToolExecutors(s, users[role].id, role, f.id)

    adv, research = ex(UserRole.ADVISER), ex(UserRole.RESEARCH_CIO)
    outsider = ex(UserRole.ADVISER, other)

    async def rows_of(executor, tool, inputs):
        return {r["label"]: r["value"] for r in (await executor.preview_change(tool, inputs))["rows"]}

    async def count(model, *where):
        return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()

    async def read(**inputs):
        return await adv.execute("read_after_tax_comparison", {"household_id": str(sharma.id), **inputs})

    def mine(result):
        return next(t for t in result["taxpayers"] if t["name"] == "Rajesh Sharma")

    def scheme(symbol, name, cls="equity", tags=None, f=firm, price=100.0):
        inst = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol=symbol, name=name, asset_class=cls, market_type=MarketType.PUBLIC,
                          currency="INR", values_tags=tags or {})
        s.add(inst)
        s.add(Price(firm_id=f.id, instrument_id=inst.id, as_of=firm_time.today(f), close=price, currency="INR", source="amfi", is_real=True))
        return inst

    async def rule():
        fig = law_figures.get("in_switch_rule", today)
        check("the rule says it is assumed, with its day", (fig.source.startswith("ASSUMED"), fig.as_of, "not re-read" in fig.source),
              (True, date(2026, 11, 28), True))
        check("it says a switch is a redemption and a purchase", all(w in fig.label for w in ("redemption", "purchase", "merger")), True)
        view = await counsel_review.overview(s, firm)
        row = next(r for r in view["figures"] if r["key"] == "in_switch_rule")
        check("counsel's tracker lists it, not reviewed", row["counsel"]["state"], "not_reviewed")
        check("it is not on the Budget's rate card", "in_switch_rule" in [k for k, _ in rate_card.listed_keys(today)], False)

    await section("1. The switch rule", rule)

    async def inflation():
        r = await read()
        i = r["inflation"]
        check("inflation is the market's suggestion, named as that, with its source",
              (i["state"], i["rate"], i["whose"], "suggested, not a regulatory value" in i["source"]), ("on_file", 5.5, "market", True))
        check("debt volatility is not recorded, so no figure is shown", (r["debt_volatility"]["state"], r["debt_volatility"]["rate"]),
              ("not_recorded", None))
        me = mine(r)
        for h in [x for x in me["held"] if x["state"] == "assessed"]:
            close(f"{h['label']}: the real return is the formula", h["real_return"], real(h, 1e6, 36, 0.055))
            close(f"{h['label']}: and its value in today's money", h["real_value"], h["after_tax_value"] / 1.055 ** 3, 0.02)
        deposit = next(x for x in me["held"] if x["vehicle"] == "deposit")
        slab = 0.30 * 1.10 * 1.04
        close("a 7% deposit at the top slab loses to inflation", deposit["real_return"], ((1 + 0.07 * (1 - slab)) / 1.055 - 1) * 100)
        check("which reads below nothing", deposit["real_return"] < 0, True)
        arb = next(x for x in me["held"] if x["vehicle"] == "arbitrage_fund")
        close("beside it with the exemption unused, the same formula", arb["if_exemption_unused"]["real_return"],
              real(arb["if_exemption_unused"], 1e6, 36, 0.055))
        for p in me["plans"]:
            for side in ("growth", "income"):
                close(f"{p['label']} {side}: the same formula", p[side]["real_return"], real(p[side], 1e6, 36, 0.055))
        check("the formula is named among the assumptions", any("(1 + inflation) - 1" in a for a in r["assumptions"]), True)

        for figure, value in (("inflation.cpi", 0.045), ("volatility.fixed_income", 0.04)):
            await research.execute("record_assumption_set", {"changes": [{"figure": figure, "value": value, "source": "A demonstration committee note"}],
                                                             "reason": "A demonstration record"})
        r = await read(months=12, amount=500000)
        i, v = r["inflation"], r["debt_volatility"]
        check("the firm's recorded inflation stands over the suggestion, with its version",
              (i["rate"], i["whose"], i["source"], i["version"] is not None), (4.5, "firm", "A demonstration committee note", True))
        check("and its recorded debt volatility is shown beside it", (v["state"], v["rate"], v["whose"]), ("on_file", 4.0, "firm"))
        debt = next(x for x in mine(r)["held"] if x["vehicle"] == "debt_fund")
        close("the real figure moves with it", debt["real_return"], real(debt, 500000, 12, 0.045))

        kept, own = market_assumptions.SUGGESTED["IN"], other.settings
        market_assumptions.SUGGESTED["IN"] = {k: a for k, a in kept.items() if k != "inflation"}
        try:
            await ex(UserRole.ADVISER, other).execute("record_stated_return", {
                "vehicle": "deposit", "name": "A deposit", "rate_percent": 7, "stated_on": today.isoformat(), "document": "Rate sheet on file"})
            h = Household(firm_id=other.id, name="Rao Family", values={})
            s.add(h)
            await s.flush()
            s.add(Person(firm_id=other.id, household_id=h.id, full_name="Asha Rao", profile={"tax": {"marginal_rate": 0.3}}))
            await s.flush()
            none = await outsider.execute("read_after_tax_comparison", {"household_id": str(h.id)})
        finally:
            market_assumptions.SUGGESTED["IN"] = kept
        row = next(x for x in none["taxpayers"][0]["held"] if x["vehicle"] == "deposit")
        check("with no inflation recorded nothing after inflation is worked, and no platform figure stands in",
              (none["inflation"]["state"], none["inflation"]["rate"], row["state"], row["real_return"], row["real_value"]),
              ("not_recorded", None, "assessed", None, None))
        check("and the answer says so", "Nothing after inflation is worked" in none["message"], True)
        check("another firm's settings are untouched", other.settings, own)

    await section("2. After inflation", inflation)

    async def equity_savings():
        r = await read()
        by = {h["vehicle"]: h for h in mine(r)["held"]}
        check("no stated return reads not assessed", (by["equity_savings"]["state"], by["equity_savings"]["short"], "real_return" in by["equity_savings"]),
              ("not_assessed", "No stated return", False))
        scheme("DEMO-EQSAV", "A demonstration equity savings fund (invented)", "multi_asset",
                      {"amfi_code": "999101", "fund_plan": "direct", "amc": "Demo Mutual Fund"})
        s.add(Instrument(firm_id=firm.id, symbol="DEMO-NOTE", name="A demonstration note (invented)", asset_class="fixed_income",
                         market_type=MarketType.PUBLIC, currency="INR", values_tags={}))
        await s.flush()
        new = {"vehicle": "equity_savings", "name": "A demonstration equity savings fund (invented)", "rate_percent": 8.2,
               "stated_on": today.isoformat(), "document": "Factsheet on file"}
        await refused("an equity savings return names its scheme", adv.preview_change("record_stated_return", new), "name the equity savings fund")
        await refused("a scheme not on file is refused", adv.preview_change("record_stated_return", {**new, "scheme": "NOPE"}), "no scheme here")
        await refused("an instrument with no AMFI code is refused", adv.preview_change("record_stated_return", {**new, "scheme": "DEMO-NOTE"}), "amfi code")
        await refused("no other vehicle takes a scheme", adv.preview_change("record_stated_return", {**new, "vehicle": "debt_fund", "scheme": "DEMO-EQSAV"}),
                      "equity savings fund only")
        await refused("another firm's scheme is not found", outsider.preview_change("record_stated_return", {**new, "scheme": "DEMO-EQSAV"}), "no scheme here")
        before = await count(StatedReturn, StatedReturn.firm_id == firm.id)
        card = await rows_of(adv, "record_stated_return", {**new, "scheme": "DEMO-EQSAV"})
        check("the card names the scheme and says it has no tax class", (card["Scheme"].startswith("DEMO-EQSAV"), "not assessed" in card["Tax class on the scheme"]),
              (True, True))
        check("and writes nothing", await count(StatedReturn, StatedReturn.firm_id == firm.id), before)
        await adv.execute("record_stated_return", {**new, "scheme": "999101"})
        r = await read()
        row = next(h for h in mine(r)["held"] if h["vehicle"] == "equity_savings")
        check("recorded, with no tax class it is not assessed",
              (row["state"], row["short"], "DEMO-EQSAV" in row["needs"], "after_tax_value" in row), ("not_assessed", "Tax class not recorded", True, False))
        check("no growth or income plan is worked for it", "equity_savings" in [p["vehicle"] for p in mine(r)["plans"]], False)
        check("and the answer says why", "No tax class is recorded" in r["message"], True)

        async def classed(klass, day):
            await scheme_facts.record_facts(s, firm, UserRole.RESEARCH_CIO, by="research", symbol="DEMO-EQSAV", tax_class=klass,
                                            document=f"Scheme document, demonstration, read for {klass}", as_of=day)
            return await read()

        r = await classed("equity_fund", today - timedelta(days=3))
        me = mine(r)
        by = {h["vehicle"]: h for h in me["held"]}
        gross = 1e6 * 1.082 ** 3
        es = by["equity_savings"]
        close("recorded equity-oriented: the long-term equity rate", es["after_tax_value"], gross - (gross - 1e6) * 0.125 * 1.10 * 1.04)
        close("with the exemption unused beside it", es["if_exemption_unused"]["after_tax_value"],
              gross - max(gross - 1e6 - 125_000, 0) * 0.125 * 1.10 * 1.04)
        close("and after inflation", es["real_return"], real(es, 1e6, 36, 0.045))
        check("the row names the class and its document", (es["scheme"]["tax_class"], "read for equity_fund" in es["scheme"]["tax_class_document"]),
              ("equity_fund", True))
        check("and its two plans are laid out", "equity_savings" in [p["vehicle"] for p in me["plans"]], True)
        r = await classed("specified_fund", today - timedelta(days=2))
        es = next(h for h in mine(r)["held"] if h["vehicle"] == "equity_savings")
        close("recorded specified: the whole gain at slab", es["after_tax_value"], gross - (gross - 1e6) * 0.30 * 1.10 * 1.04)
        check("on the slab basis", es["basis"], "Gain at slab when sold")
        r = await classed("other_listed", today - timedelta(days=1))
        es = next(h for h in mine(r)["held"] if h["vehicle"] == "equity_savings")
        check("any other class is not worked", (es["state"], es["short"]), ("not_assessed", "Tax class not worked"))
        entry = (await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == firm.id, LedgerEntry.event_type == "stated_return_recorded")
                                 .order_by(LedgerEntry.created_at.desc()))).scalars().first()
        check("the ledger names the scheme", entry.content.get("scheme"), "DEMO-EQSAV")
        await refused("the same return twice is refused", adv.record_stated_return({**new, "scheme": "DEMO-EQSAV"}), "already on file")
        check("an input for it is on the tool", "scheme" in [i.name for i in TOOLS["record_stated_return"].inputs], True)

    await section("3. Equity savings by the recorded tax class", equity_savings)

    async def options():
        account = (await s.execute(select(Account).join(Mandate, Account.mandate_id == Mandate.id)
                                   .where(Mandate.firm_id == firm.id, Mandate.person_id == rajesh.id))).scalars().first()
        paid = scheme("DEMO-IDCW", "A demonstration fund - IDCW (invented)", tags={"amfi_code": "999201", "fund_plan": "direct", "isin": "INF000000001"})
        named = scheme("DEMO-NAMED", "A demonstration fund - IDCW payout, nothing recorded (invented)", tags={"amfi_code": "999202", "fund_plan": "direct"})
        grows = scheme("DEMO-GROWS", "A demonstration fund - Growth (invented)", tags={"amfi_code": "999203", "fund_plan": "direct"})
        await s.flush()
        for symbol, option in (("DEMO-IDCW", "idcw"), ("DEMO-GROWS", "growth")):
            await scheme_facts.record_facts(s, firm, UserRole.RESEARCH_CIO, by="research", symbol=symbol, option=option,
                                            document="Scheme document, demonstration", as_of=today)
        before = (await read())["options"]
        for inst in (paid, named, grows):
            s.add(Holding(firm_id=firm.id, account_id=account.id, instrument_id=inst.id, quantity=10, market_value=1000, cost_basis=900))

        def line(name, isin):
            return HeldAwayHolding(firm_id=firm.id, household_id=sharma.id, person_id=rajesh.id, institution="A demonstration fund house",
                                   account_label="Folio 1", isin=isin, instrument_name=name, quantity=5, value=500, currency="INR",
                                   value_on=today, source_document="Demonstration statement", recorded_by="test", attributes={})

        s.add_all([line("A demonstration fund - IDCW (invented)", "INF000000001"), line("Something not on file - IDCW", "INF000000999")])
        await s.flush()
        r = await read()
        o = r["options"]
        check("the managed and the held-away IDCW holding are listed",
              sorted((h["symbol"], h["owner"], h["where"]) for h in o["idcw"]),
              [("DEMO-IDCW", "Rajesh Sharma", "held_away"), ("DEMO-IDCW", "Rajesh Sharma", "managed")])
        check("each with the option's document and day", all(h["document"] and h["as_of"] == today.isoformat() for h in o["idcw"]), True)
        check("a name that says IDCW is not read: no option recorded", "DEMO-NAMED" in [h["symbol"] for h in o["not_recorded"]], True)
        check("growth is counted", o["growth"] - before["growth"], 1)
        check("a line matched to no scheme is counted, not guessed", o["unmatched_elsewhere"] - before["unmatched_elsewhere"], 1)
        check("a share is in none of them", [h for h in o["not_recorded"] if h["symbol"] in ("INFY.NS", "RELIANCE.NS")], [])
        check("the answer counts them", "IDCW option holdings: 2" in r["message"], True)
        check("with no household there are none", (await adv.read_after_tax_comparison({}))["options"], None)

    await section("4. IDCW holdings", options)

    async def switches():
        def inst(symbol, amc, **tags):
            return Instrument(symbol=symbol, values_tags={"amfi_code": "1", "amc": amc, **tags})

        have = {i.symbol: i for i in (inst("A", "UTI Mutual Fund"), inst("B", "UTI"), inst("C", "HDFC Mutual Fund"),
                                      Instrument(symbol="ETF", values_tags={}), Instrument(symbol="NOAMC", values_tags={"amfi_code": "2"}))}
        o = lambda side, symbol: {"side": side, "symbol": symbol}
        check("a sale and a buy in one fund house", fund_switches.between([o("sell", "A"), o("buy", "B")], have),
              [{"amc": "UTI Mutual Fund", "sells": ["A"], "buys": ["B"]}])
        check("two fund houses are not a switch", fund_switches.between([o("sell", "A"), o("buy", "C")], have), [])
        check("a sale alone, or two buys, is none", (fund_switches.between([o("sell", "A")], have),
                                                     fund_switches.between([o("buy", "A"), o("buy", "B")], have)), ([], []))
        check("one scheme sold and bought back is none", fund_switches.between([o("sell", "A"), o("buy", "A")], have), [])
        check("no fund house on file says nothing", fund_switches.between([o("sell", "NOAMC"), o("buy", "ETF")], have), [])

        ganga = Firm(name="Ganga", slug="ganga-b438", jurisdiction="IN", base_currency="INR",
                     settings={"timezone": "Asia/Kolkata", "execution": {"fee_bps": 0, "fee_minimum": 0}})
        tui = Firm(name="Tui", slug="tui-b438", jurisdiction="NZ", base_currency="NZD", settings={})
        s.add_all([ganga, tui])
        await s.flush()
        pm = User(firm_id=ganga.id, email="pm@b438.test", full_name="Pete", hashed_password=hash_password("pw"), role=UserRole.PORTFOLIO_TEAM, is_active=True)
        s.add(pm)
        await s.flush()
        gx = ToolExecutors(s, pm.id, pm.role, ganga.id)
        day = firm_time.today(ganga)
        old = scheme("OLD-FUND", "A debt fund to leave (invented)", "fixed_income", {"amfi_code": "999301", "fund_plan": "direct",
                     "amc": "Demo Mutual Fund", "tax_class": "specified_fund"}, f=ganga)
        new = scheme("NEW-FUND", "A fund to enter (invented)", tags={"amfi_code": "999302", "fund_plan": "direct", "amc": "Demo Mutual Fund",
                                                                   "tax_class": "equity_fund"}, f=ganga)
        away = scheme("AWAY-FUND", "A fund of another house (invented)", tags={"amfi_code": "999303", "fund_plan": "direct", "amc": "Other Mutual Fund",
                                                                             "tax_class": "equity_fund"}, f=ganga)
        model = ModelPortfolio(firm_id=ganga.id, name="Core", drift_band=0.05)
        h = Household(firm_id=ganga.id, name="Nair Family", values={})
        s.add_all([model, h])
        await s.flush()
        s.add(TargetAllocation(firm_id=ganga.id, model_id=model.id, asset_class="equity", target_weight=1.0, instrument_id=new.id))
        p = Person(firm_id=ganga.id, household_id=h.id, full_name="Dev Nair")
        s.add(p)
        await s.flush()
        m = Mandate(firm_id=ganga.id, person_id=p.id, name="Dev mandate", mandate_type="advisory", model_portfolio_id=model.id,
                    suitability={"capacity_for_loss": "high"}, constraints={})
        a = Account(firm_id=ganga.id, mandate=m, name="Dev account", currency="INR", custodian="CDSL", cash_balance=0)
        s.add_all([m, a])
        await s.flush()
        held = Holding(firm_id=ganga.id, account_id=a.id, instrument_id=old.id, quantity=100, market_value=10000, cost_basis=8000)
        s.add(held)
        await s.flush()
        s.add(TaxLot(firm_id=ganga.id, holding_id=held.id, quantity=100, cost_per_unit=80, acquired_on=day - timedelta(days=800)))
        await s.flush()

        order = lambda *pairs: {"mandate_id": str(m.id), "reason": "The client asked for it",
                                "orders": [{"side": side, "symbol": symbol, "quantity": q} for side, symbol, q in pairs]}
        card = await rows_of(gx, "execute_orders", order(("sell", "OLD-FUND", 10), ("buy", "NEW-FUND", 5)))
        check("the direct order's card says the switch", card.get("Switch"),
              "Sell OLD-FUND and buy NEW-FUND, both Demo Mutual Fund. For tax a sale and a purchase, not an exchange")
        check("with the rule's day, counsel's state and its source",
              all(w in card.get("Switch rule", "") for w in ("Assumed", "28 November 2026", "not reviewed", "s.2(47)")), True)
        check("another house's buy says nothing", "Switch" in await rows_of(gx, "execute_orders", order(("sell", "OLD-FUND", 10), ("buy", "AWAY-FUND", 5))), False)
        check("a sale alone says nothing", "Switch" in await rows_of(gx, "execute_orders", order(("sell", "OLD-FUND", 10))), False)
        check("the card writes nothing", float(held.quantity), 100.0)

        run_ = await runtime.run_agent(s, firm=ganga, agent_key=AgentKey.DRIFT_REBALANCING, subject=Subject("mandate", m.id, m.name),
                                       trigger="manual", require_human=True)
        await s.flush()
        rec = (await s.execute(select(Recommendation).where(Recommendation.run_id == run_.id))).scalar_one()
        want = [{"amc": "Demo Mutual Fund", "sells": ["OLD-FUND"], "buys": ["NEW-FUND"]}]
        check("the rebalancer's proposal carries it", rec.payload.get("switches"), want)
        check("and the run card gets it", rebalance_figures(rec.payload).get("switches"), want)
        check("a proposal with none carries nothing", "switches" in rebalance_figures({**rec.payload, "switches": []}), False)
        rows = dict(await gx._proposal_preview(rec, "approve", None))
        check("the approval card says it", (rows.get("Switch", "").startswith("Sell OLD-FUND and buy NEW-FUND"), "Switch rule" in rows), (True, True))
        check("a dismissal does not", "Switch" in dict(await gx._proposal_preview(rec, "dismiss", "Not now")), False)

        from app.aurea_core import consent

        kept = consent.prepare_answer

        async def prepared(*a_, **k):
            return {"consent": SimpleNamespace(orders=rec.payload["order_set"]), "simulated": False}

        consent.prepare_answer = prepared
        try:
            answered = dict(await gx._consent_preview({"recommendation_id": str(rec.id), "given": True, "channel": "email", "evidence_ref": "e-1"}))
            declined = dict(await gx._consent_preview({"recommendation_id": str(rec.id), "given": False, "channel": "email", "evidence_ref": "e-1"}))
        finally:
            consent.prepare_answer = kept
        check("the client's yes says it, and a no does not", ("Switch" in answered, "Switch" in declined), (True, False))
        nz_orders = [{"side": "sell", "symbol": "OLD-FUND"}, {"side": "buy", "symbol": "NEW-FUND"}]
        check("outside India nothing is said", await fund_switches.for_orders(s, tui, nz_orders), [])

        c = await adv.execute("read_consolidation", {"household_id": str(sharma.id)})
        law = next(f for f in c["law"] if f["key"] == "in_switch_rule")
        check("the consolidation read carries the rule, sourced, dated and unreviewed",
              (law["as_of"], law["source"].startswith("ASSUMED"), law["counsel"]["state"]), ("2026-11-28", True, "not_reviewed"))
        check("and says it", "a sale and a purchase" in c["message"], True)
        r = await read()
        law = next(f for f in r["figures"] if f["key"] == "in_switch_rule")
        check("so does the after-tax read", (law["as_of"], law["counsel"]["state"], "sale and a purchase" in r["message"]),
              ("2026-11-28", "not_reviewed", True))

    await section("5. A switch is a sale and a purchase", switches)

    async def surface():
        check("a client holds none of it", [k for k in ("read_after_tax_comparison", "record_stated_return") if k in tools_for_role(UserRole.CLIENT)], [])
        check("the stated return's writers are as before", sorted(str(r.value) for r in TOOLS["record_stated_return"].roles_required),
              ["adviser", "paraplanner", "portfolio_team"])
        await refused("operations records none", ex(UserRole.OPERATIONS).record_stated_return(
            {"vehicle": "deposit", "name": "A deposit", "rate_percent": 6, "stated_on": today.isoformat(), "document": "Rate sheet"}), "adviser")
        art = FRONTEND / "app" / "workspace" / "components" / "artifacts"
        card = (art / "IndiaTaxPlanningCard.tsx").read_text(encoding="utf-8")
        chip = (art / "SwitchRuleChip.tsx").read_text(encoding="utf-8")
        check("the after-tax card shows inflation, volatility, real figures, IDCW holdings and the rule",
              [w in card for w in ("after-tax-inflation", "after-tax-debt-volatility", "after-tax-real", "idcw-holding", "SwitchRuleChip rules={data.figures}")],
              [True] * 5)
        check("the consolidation card and page show the rule",
              ("SwitchRuleChip rules={result.law}" in (art / "ConsolidationCard.tsx").read_text(encoding="utf-8"),
               "SwitchRuleChip rules={data.law}" in (FRONTEND / "components" / "views" / "ConsolidationView.tsx").read_text(encoding="utf-8")),
              (True, True))
        check("the run card shows the pair", "SwitchChips switches={r.switches}" in (art / "AgentRunCard.tsx").read_text(encoding="utf-8"), True)
        check("the chips have their test ids", [w in chip for w in ('data-testid="switch-rule"', 'data-testid="switch-orders"')], [True, True])
        boot = (BACKEND / "app" / "db_bootstrap.py").read_text(encoding="utf-8")
        check("a deployed database gains the column", "ALTER TABLE india_stated_return ADD COLUMN IF NOT EXISTS instrument_id" in boot, True)

    await section("6. The surface", surface)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
