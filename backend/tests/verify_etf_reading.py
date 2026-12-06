"""Prove index fund against ETF and an ETF's recorded screen (B-542, India L200-6).

  1. Only research and the portfolio team record, from a named source and its date, behind a Confirm card that writes nothing; a vehicle is said
     once and never read from a name; an index fund takes no spread, premium or traded value.
  2. Each fact stands on its own, a later record over an earlier one; a fact not recorded is "not assessed"; nothing is fetched or worked out.
  3. A screen is read against assumed lines: absent reads not assessed, a wide spread, low traded value, an old record or a large order is named.
  4. A direct market order on an ETF with an absent, stale or thin screen is FLAGGED on its card and refuses nothing; a readable screen, an index
     fund, an instrument not recorded as an ETF and a limit order say nothing.
  5. Scope: another firm and a firm outside India; the scheme screen carries the reading; the frontend is wired.

Runs against a throwaway SQLite database.

    python -m tests.verify_etf_reading
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import etf_facts, firm_time, order_guard
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import MarketType, UserRole
from app.models.etf_facts import EtfFact
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.portfolio import Instrument, Price
from app.models.tenant import Firm
from app.models.trading import Order

PASS, FAIL = [], []
FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
TOOLKEYS = ("read_etf_facts", "record_etf_facts")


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
    firm = Firm(id=uuid.uuid4(), name="in", slug="in-etf", base_currency="INR", jurisdiction="IN", regulator="SEBI",
                settings={"licences": ["pms_discretionary"]})
    s.add(firm)
    await s.flush()
    today = firm_time.today(firm)
    users = {}
    for role in (UserRole.RESEARCH_CIO, UserRole.ADVISER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE):
        u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{role}@t", full_name=str(role), role=role, hashed_password="x")
        s.add(u)
        users[role] = u
    await s.flush()
    research = ToolExecutors(s, users[UserRole.RESEARCH_CIO].id, UserRole.RESEARCH_CIO, firm.id)
    adviser = ToolExecutors(s, users[UserRole.ADVISER].id, UserRole.ADVISER, firm.id)

    async def instrument(symbol, name=None, cls="equity", **tags):
        i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=name or symbol, asset_class=cls, market_type=MarketType.PUBLIC,
                       currency="INR", values_tags=tags, private_attributes={})
        s.add(i)
        await s.flush()
        s.add(Price(firm_id=firm.id, instrument_id=i.id, as_of=today, close=100.0, currency="INR", source="test", is_real=True))
        await s.flush()
        return i

    # Invented products. A name that says "ETF" is no record of one.
    for sym, name in (("ETFA", "Invented Nifty ETF A"), ("ETFB", "Invented Gold ETF B"), ("ETFC", "Invented ETF C"), ("IDXF", "Invented Index Fund"),
                      ("NAMED", "Invented ETF In Name Only"), ("PLAIN", "Invented Share")):
        await instrument(sym, name)
    sch = await instrument("SCHX", "Invented Scheme X", amfi_code="123456", fund_plan="direct")
    person_h = Household(id=uuid.uuid4(), firm_id=firm.id, name="Rao", values={})
    s.add(person_h)
    await s.flush()
    p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=person_h.id, full_name="Rao")
    s.add(p)
    await s.flush()
    mandate = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name="Rao mandate", mandate_type="advisory",
                      suitability={"risk_profile": "growth", "capacity_for_loss": "high"}, constraints={"service_track": "pms_discretionary"})
    s.add(mandate)
    await s.flush()
    account = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name="Rao A/C", currency="INR", cash_balance=5_000_000)
    s.add(account)
    await s.flush()

    fresh = {"document": "Invented exchange screen, today", "as_of": str(today - timedelta(days=1))}

    async def rows_of(tool, inputs):
        return {r["label"]: r["value"] for r in (await research.preview_change(tool, inputs))["rows"]}

    async def rec(**kw):
        return await research.record_etf_facts({**fresh, **kw})

    async def count():
        return (await s.execute(select(func.count()).select_from(EtfFact))).scalar_one()

    async def recording():
        card = await rows_of("record_etf_facts", {"symbol": "ETFA", "vehicle": "etf", "spread_pct": 0.1, "premium_discount_pct": -0.2,
                                                   "avg_traded_value": 50_000_000, "traded_value_days": 30, **fresh})
        check("the card says each fact", (card["Vehicle"], card["Spread"], card["Premium or discount"], card["Average traded value"], card["Average spans"]),
              ("ETF", "0.1%", "0.2% discount", "50,000,000 a day", "30 days"))
        check("the card writes nothing", await count(), 0)
        base = {"symbol": "ETFA", "vehicle": "etf", "spread_pct": 0.1, "avg_traded_value": 50_000_000, "traded_value_days": 30, **fresh}
        for label, change, says in (
                ("a negative spread is refused", {"spread_pct": -1}, "spread"),
                ("a spread past the sanity line is refused", {"spread_pct": 40}, "spread"),
                ("a traded value with no days is refused", {"traded_value_days": None}, "how many days"),
                ("days with no traded value are refused", {"avg_traded_value": None}, "give both"),
                ("a premium of 90 percent is refused", {"premium_discount_pct": 90}, "premium or discount"),
                ("an unknown vehicle is refused", {"vehicle": "mutual"}, "vehicle"),
                ("a bad date is refused", {"as_of": "last week"}, "YYYY-MM-DD"),
                ("a date ahead is refused", {"as_of": str(today + timedelta(days=2))}, "cannot be ahead"),
                ("no source is refused", {"document": None}, "document"),
                ("an unknown product is refused", {"symbol": "NOPE"}, "no scheme"),
                ("a record that states nothing is refused", {"vehicle": None, "spread_pct": None, "avg_traded_value": None, "traded_value_days": None}, "at least one")):
            terms = {k: v for k, v in {**base, **change}.items() if v is not None}
            await refused(label, research.preview_change("record_etf_facts", terms), says)
        await refused("facts with no vehicle ever said are refused, and a name is no record",
                      research.preview_change("record_etf_facts", {"symbol": "NAMED", "spread_pct": 0.1, **fresh}), "nothing is read from its name")
        await refused("an adviser may not record", adviser.record_etf_facts(base), "research team")
        check("research and the portfolio team hold the write; a client holds none of the tools",
              ([("record_etf_facts" in tools_for_role(r)) for r in (UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM, UserRole.ADVISER, UserRole.COMPLIANCE)],
               [k in tools_for_role(UserRole.CLIENT) for k in TOOLKEYS]), ([True, True, False, False], [False, False]))
        check("a card for the write, none for the read", [TOOLS[k].change_state for k in TOOLKEYS], [ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION])

        await rec(symbol="ETFA", vehicle="etf", spread_pct=0.1, premium_discount_pct=-0.2, avg_traded_value=50_000_000, traded_value_days=30)
        await rec(symbol="ETFB", vehicle="etf")                       # an ETF recorded with no screen
        await rec(symbol="ETFC", vehicle="etf", spread_pct=1.2, avg_traded_value=2_000_000, traded_value_days=10)
        await rec(symbol="IDXF", vehicle="index fund")
        check("four recordings", await count(), 4)
        n = (await s.execute(select(func.count()).select_from(LedgerEntry).where(LedgerEntry.firm_id == firm.id, LedgerEntry.event_type == "etf_facts_recorded"))).scalar_one()
        check("each is on the ledger", n, 4)
        await refused("an index fund has no spread to record", rec(symbol="IDXF", spread_pct=0.1), "transacts at nav")

    await section("1. Recording", recording)

    async def standing():
        a = (await research.read_etf_facts({"symbol": "ETFA"}))["products"][0]
        check("what was recorded, with its source", (a["vehicle_label"], a["spread_pct"], a["premium_discount_pct"], a["avg_traded_value"], a["sources"]["spread_pct"]["document"]),
              ("ETF", 0.1, -0.2, 50_000_000.0, fresh["document"]))
        check("an ETF needs a demat and takes no SIP; an index fund the reverse",
              (a["needs"]["demat"], a["needs"]["sip"], (await research.read_etf_facts({"symbol": "IDXF"}))["products"][0]["needs"]["demat"],
               (await research.read_etf_facts({"symbol": "IDXF"}))["products"][0]["needs"]["sip"]), (True, False, False, True))
        b = (await research.read_etf_facts({"symbol": "ETFB"}))["products"][0]
        check("a fact not recorded is not assessed, never filled in", (b["spread_pct"], b["avg_traded_value"], b["screen"]["state"], "Spread" in b["not_assessed"]),
              (None, None, "not_assessed", True))
        later = {"document": "Invented exchange screen, later", "as_of": str(today)}
        done = await research.record_etf_facts({"symbol": "ETFA", **later, "spread_pct": 0.2})
        a = (await research.read_etf_facts({"symbol": "ETFA"}))["products"][0]
        check("a later record stands over an earlier one, fact by fact", (a["spread_pct"], a["avg_traded_value"]), (0.2, 50_000_000.0))
        old = {"document": "Invented exchange screen, old", "as_of": str(today - timedelta(days=30))}
        done = await research.record_etf_facts({"symbol": "ETFA", **old, "spread_pct": 3})
        a = (await research.read_etf_facts({"symbol": "ETFA"}))["products"][0]
        check("an older record does not stand over a newer, and says so", (a["spread_pct"], "later record" in done["message"]), (0.2, True))
        listing = await research.read_etf_facts({})
        check("the listing holds the products with a fact", sorted(x["symbol"] for x in listing["products"]), ["ETFA", "ETFB", "ETFC", "IDXF"])
        check("no iNAV is held, and the note says so", any("inav" in n.lower() for n in listing["not_modelled"]), True)
        check("the lines are named assumed and unreviewed", "Assumed lines" in listing["lines_note"] and "not reviewed" in listing["lines_note"], True)

    await section("2. What stands", standing)

    async def reading():
        base = etf_facts.EtfFacts(uuid.uuid4())
        src = lambda d: etf_facts.scheme_facts.Source("doc", d, "x")  # noqa: E731
        ok = etf_facts.EtfFacts(base.instrument_id, vehicle="etf", spread_pct=0.1, avg_traded_value=5e7, sources={"spread_pct": src(today), "avg_traded_value": src(today)})
        check("nothing recorded: not assessed", etf_facts.reading(base, today)["state"], "not_assessed")
        check("a readable screen is ok", etf_facts.reading(ok, today)["state"], "ok")
        wide = etf_facts.EtfFacts(base.instrument_id, vehicle="etf", spread_pct=2.0, avg_traded_value=5e7, sources=ok.sources)
        check("a wide spread is named", [r["kind"] for r in etf_facts.reading(wide, today)["reasons"]], ["thin"])
        low = etf_facts.EtfFacts(base.instrument_id, vehicle="etf", spread_pct=0.1, avg_traded_value=1e6, sources=ok.sources)
        check("a low traded value is named", [r["kind"] for r in etf_facts.reading(low, today)["reasons"]], ["thin"])
        old = {k: src(today - timedelta(days=30)) for k in ok.sources}
        stale = etf_facts.EtfFacts(base.instrument_id, vehicle="etf", spread_pct=0.1, avg_traded_value=5e7, sources=old)
        check("an old record is stale", sorted({r["kind"] for r in etf_facts.reading(stale, today)["reasons"]}), ["stale"])
        check("a large order against the day's traded value is named", [r["kind"] for r in etf_facts.reading(ok, today, order_value=2e6)["reasons"]], ["thin"])
        half = etf_facts.EtfFacts(base.instrument_id, vehicle="etf", spread_pct=0.1, sources={"spread_pct": src(today)})
        check("a missing half is named, not guessed", [r["kind"] for r in etf_facts.reading(half, today)["reasons"]], ["missing"])

    await section("3. Reading a screen", reading)

    async def placing():
        async def card(*lines, **extra):
            inputs = {"mandate_id": str(mandate.id), "reason": "Test", "orders": [{"side": side, "symbol": sym, "quantity": qty} for side, sym, qty in lines], **extra}
            return {r["label"]: r["value"] for r in (await adviser.preview_change("execute_orders", inputs))["rows"]}

        shown = await card(("buy", "ETFA", 10))
        check("a readable screen: nothing said", [k for k in shown if k.startswith("ETF ")], [])
        shown = await card(("buy", "ETFB", 10))
        check("an ETF with no screen is flagged, and the card still comes", ("ETF ETFB" in shown, "Order 1" in shown), (True, True))
        check("the flag names the limit-order discipline and the assumed lines", ("limit price" in shown["ETF ETFB"], "Assumed lines" in shown["ETF ETFB"]), (True, True))
        shown = await card(("buy", "ETFC", 5))
        check("a thin screen is flagged, with its figures", "ETF ETFC" in shown and "spread is 1.2%" in shown["ETF ETFC"], True)
        shown = await card(("buy", "IDXF", 10), ("buy", "NAMED", 10), ("buy", "PLAIN", 10))
        check("an index fund and an instrument not recorded as an ETF say nothing; a name is no record", [k for k in shown if k.startswith("ETF ")], [])
        shown = await card(("buy", "ETFA", 50000))
        check("an order that is a large share of the day's traded value is flagged", "ETF ETFA" in shown and "of a day's recorded traded value" in shown["ETF ETFA"], True)
        # A good screen that is older than the age line is flagged as stale.
        await instrument("ETFD", "Invented ETF D")
        await research.record_etf_facts({"symbol": "ETFD", "document": "Invented exchange screen, old", "as_of": str(today - timedelta(days=40)), "vehicle": "etf",
                                         "spread_pct": 0.1, "avg_traded_value": 5e7, "traded_value_days": 30})
        shown = await card(("buy", "ETFD", 1))
        check("a stale screen is flagged", "ETF ETFD" in shown and "days old" in shown["ETF ETFD"], True)

        # The guard separates a refusal from a flag: this set is flagged and refuses nothing, so the order places.
        before = (await s.execute(select(func.count()).select_from(Order))).scalar_one()
        done = await adviser.execute_orders({"mandate_id": str(mandate.id), "reason": "Test", "orders": [{"side": "buy", "symbol": "ETFB", "quantity": 3}]})
        check("a flagged order is placed: the check blocks nothing", (done["orders_settled"], (await s.execute(select(func.count()).select_from(Order))).scalar_one() - before), (1, 1))

        # A limit order is not flagged: the discipline is already followed.
        inst = {i.symbol: i for i in (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()}
        mk = lambda **kw: {"account_id": str(account.id), "instrument_id": str(inst["ETFB"].id), "side": "buy", "quantity": 1, "est_price": 100.0, "est_value": 100.0,  # noqa: E731
                           "symbol": "ETFB", "asset_class": "equity", "reason": "t", **kw}
        firm_row = await s.get(Firm, firm.id)
        check("a market order on it is flagged by the guard", len(await etf_facts.order_flags(s, firm_row, [mk()], inst)), 1)
        check("a limit order with its price is not", await etf_facts.order_flags(s, firm_row, [mk(order_type="limit", limit_price=99.0)], inst), [])
        review = await order_guard.review(s, firm=firm_row, mandate=mandate, account=account, orders=[mk()], instruments=inst, unpriced=[])
        check("the review flags it and refuses nothing", (len(review["etf_screen"]), review["refused"]), (1, []))

    await section("4. The order check flags, and blocks nothing", placing)

    async def scope():
        other = Firm(name="Other", slug="other-etf", jurisdiction="IN", base_currency="INR", settings={})
        us = Firm(name="US firm", slug="us-etf", jurisdiction="US", base_currency="USD", settings={})
        s.add_all([other, us])
        await s.flush()
        nobody = await ToolExecutors(s, users[UserRole.RESEARCH_CIO].id, UserRole.RESEARCH_CIO, other.id).read_etf_facts({})
        check("another firm sees none of this firm's facts", nobody["products"], [])
        gone = await ToolExecutors(s, users[UserRole.RESEARCH_CIO].id, UserRole.RESEARCH_CIO, us.id).read_etf_facts({})
        check("a firm outside India reads 'applies: false'", gone["applies"], False)
        from app.aurea_core import scheme_screen
        view = await scheme_screen.view(s, await s.get(Firm, firm.id), sch)
        check("the scheme screen carries the reading, none for a scheme with no fact", view["etf"], None)
        await research.record_etf_facts({"symbol": "SCHX", **fresh, "vehicle": "etf", "spread_pct": 0.1, "avg_traded_value": 5e7, "traded_value_days": 30})
        view = await scheme_screen.view(s, await s.get(Firm, firm.id), sch)
        check("and one with a fact", (view["etf"]["vehicle"], view["etf"]["screen"]["state"]), ("etf", "ok"))
        text = Path(etf_facts.__file__).read_text(encoding="utf-8")
        check("the module writes no holding, cash or lot", any(w in text for w in ("Holding(", "TaxLot(", "cash_balance")), False)

    await section("5. Scope", scope)

    async def wiring():
        text = lambda *p: FRONTEND.joinpath(*p).read_text(encoding="utf-8")  # noqa: E731
        check("the card is rendered for both tools", all(k in text("app", "workspace", "components", "artifacts", "ArtifactRenderer.tsx") for k in TOOLKEYS), True)
        check("the panes open the shelf", all(k in text("lib", "paneViews.ts") for k in TOOLKEYS), True)
        check("the shelf shows the product's facts", "shelf-etf-facts" in text("components", "views", "ProductsView.tsx"), True)

    await section("6. Wiring", wiring)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
