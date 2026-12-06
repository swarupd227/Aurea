"""Prove the gold disclosure (B-549, India L200-6 section 7): a holding recorded as digital gold or physical gold is a held-away
line counted once, read as gold, shown as outside securities regulation (a disclosure, never a ban), never priced from grams and
never consolidated; physical gold stays outside the financial slice, digital gold does not; a gold fund fact (ETF or fund of ETFs)
is recorded by research from the scheme document; the Confirm card shows the disclosure, a client holds no tool, and the legal
statement reads as assumed and unreviewed.

Runs against a throwaway SQLite database, with no network.

    python -m tests.verify_gold_disclosure
"""
from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from datetime import timedelta

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.aurea_core import asset_mix as am
from app.aurea_core import balance_sheet as bs
from app.aurea_core import consolidation, firm_time, india_savings, law_figures
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.asset_mix import AssetClassRecord
from app.models.enums import MarketType, UserRole as R
from app.models.graph import Household, Person
from app.models.held_away import HeldAwayHolding
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.tenant import Firm

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
PASS, FAIL = [], []
DOC = "A statement on file, filed"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
        check(label, "accepted", "refused")
    except (ExecutorError, india_savings.SavingsError, am.AssetMixError) as exc:
        check(label, all(c.lower() in str(exc).lower() for c in contains), True)


async def main_part(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="I", slug="i", base_currency="INR", jurisdiction="IN", settings={"timezone": "Asia/Kolkata"})
    s.add(firm)
    await s.flush()
    today = firm_time.today(firm)
    users = {r: User(id=uuid.uuid4(), firm_id=firm.id, email=f"{r.value}@i", full_name=r.value, role=r, hashed_password="x")
             for r in (R.ADVISER, R.RESEARCH_CIO, R.CLIENT, R.COMPLIANCE)}
    s.add_all(users.values())
    home = Household(id=uuid.uuid4(), firm_id=firm.id, name="Invented household")
    s.add(home)
    await s.flush()
    one = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="First Person", profile={})
    s.add(one)
    fund = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="INV-GOLDF", name="Invented Gold Fund", asset_class="commodity",
                      market_type=MarketType.PUBLIC, currency="INR", values_tags={}, private_attributes={})
    s.add(fund)
    await s.flush()
    on = (today - timedelta(days=3)).isoformat()

    def ex(role):
        return ToolExecutors(s, users[role].id, role, firm.id)

    adviser, research = ex(R.ADVISER), ex(R.RESEARCH_CIO)
    base = {"household_id": str(home.id), "person_id": str(one.id), "value_on": on, "document": DOC}

    print("\n=== The facts are recorded, and counted once ===")
    check("the kinds exist, outside securities", sorted(india_savings.OUTSIDE_SECURITIES), ["digital_gold", "physical_gold"])
    check("recording is behind a Confirm, as the savings tool is", TOOLS["record_savings_holding"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
    card = {r["label"]: r["value"] for r in (await adviser.preview_change("record_savings_holding", {
        **base, "kind": "digital_gold", "institution": "An invented app", "value": 50000, "grams": 7.5, "platform": "An invented app, vault partner named"}))["rows"]}
    check("the card names the disclosure and the grams", (card["Class"], card["Grams"], "Outside securities regulation" in card["Regulation"]), ("Digital gold", "7.5", True))
    check("showing it wrote nothing", (await s.execute(select(func.count()).select_from(HeldAwayHolding))).scalar_one(), 0)
    view = await adviser.execute("record_savings_holding", {**base, "kind": "digital_gold", "institution": "An invented app", "value": 50000, "grams": "7.5",
                                                            "platform": "An invented app, vault partner named"})
    await adviser.execute("record_savings_holding", {**base, "kind": "physical_gold", "institution": "Family locker", "value": 200000, "grams": 30,
                                                     "form": "coins and bars", "custody": "A bank locker"})
    holdings = (await india_savings.household_view(s, firm, home.id))["holdings"]
    digital = next(h for h in holdings if h["kind"] == "digital_gold")
    physical = next(h for h in holdings if h["kind"] == "physical_gold")
    check("each carries the disclosure and its own figure", [(h["outside_securities_regulation"], h["regulation_figure"]) for h in (digital, physical)],
          [(True, "in_gold_outside_securities")] * 2)
    check("the grams are what the document shows, and are not priced", (digital["details"]["grams"], digital["priced"], digital["value"]), (7.5, False, 50000.0))
    check("the rule is listed with the holding", [r["kind"] for r in (await india_savings.household_view(s, firm, home.id))["rules"]], ["digital_gold", "physical_gold"])
    check("a newer statement replaces the line, never a second", await _count(s), 2)
    await adviser.execute("record_savings_holding", {**base, "kind": "digital_gold", "institution": "An invented app", "value": 52000, "grams": 7.5})
    check("replaced, counted once", (await _count(s), sorted(h["value"] for h in (await india_savings.household_view(s, firm, home.id))["holdings"])), (2, [52000.0, 200000.0]))
    check("nothing consolidates them", {"digital_gold", "physical_gold"} <= consolidation.NOT_CONSOLIDATED, True)

    print("\n=== Refusals ===")
    await refused("grams must be a number", adviser.preview_change("record_savings_holding", {**base, "kind": "physical_gold", "institution": "x", "value": 1, "grams": "lots"}), "grams")
    await refused("grams above nothing", adviser.preview_change("record_savings_holding", {**base, "kind": "digital_gold", "institution": "x", "value": 1, "grams": 0}), "more than nothing")
    await refused("research records no holding", research.preview_change("record_savings_holding", {**base, "kind": "digital_gold", "institution": "x", "value": 1}), "adviser")
    check("a client holds neither the tool nor the read", [k in tools_for_role(R.CLIENT) for k in ("record_savings_holding", "read_india_savings", "record_asset_class")], [False] * 3)

    print("\n=== The asset mix reads it as gold, outside securities ===")
    await bs.record_item(s, home.id, firm_id=firm.id, by="x", kind="gold", name="Coins at home", amount=10000, as_of=today - timedelta(days=3), source_document=DOC)
    await bs.record_item(s, home.id, firm_id=firm.id, by="x", kind="cash", name="Deposit", amount=1000, as_of=today - timedelta(days=3), source_document=DOC)
    mix = await am.for_household(s, home.id, firm_id=firm.id)
    gold = next(c for c in mix["classes"] if c["key"] == "gold")
    check("gold by kind", {x["key"]: x["amount"] for x in gold["subs"]}, {"physical": 210000.0, "digital": 52000.0})
    check("physical gold is outside the financial slice, digital is not", (gold["amount"], gold["financial"]), (262000.0, 52000.0))
    check("the disclosure sums both, and the physical gold item the person recorded", mix["outside_securities"]["amount"], 262000.0)
    check("with each part named", {p["key"]: p["label"] for p in mix["outside_securities"]["parts"]}, {"physical": "Physical gold", "digital": "Digital gold"})
    check("and a share of all assets", mix["outside_securities"]["share_of_assets"], round(262000 / mix["totals"]["assets"], 4))
    check("the mix still adds up to the assets", round(sum(c["amount"] for c in mix["classes"]), 2), mix["totals"]["assets"])
    check("net worth counts each once", mix["totals"]["assets"], (await bs.for_household(s, home.id, firm_id=firm.id))["assets"]["total"])
    check("nothing recorded reads as nothing, not as zero holdings of something",
          am.summarise([])["outside_securities"], {"amount": 0.0, "share_of_assets": None, "parts": [], "figure": "in_gold_outside_securities"})
    check("a record may name only gold for them", [am.allowed(savings=k) for k in ("digital_gold", "physical_gold")], [({"gold"}, False)] * 2)

    print("\n=== The gold fund fact ===")
    base_rec = {"symbol": "INV-GOLDF", "document": "Scheme document, filed", "as_of": (today - timedelta(days=5)).isoformat()}
    await refused("an adviser records no instrument", adviser.preview_change("record_asset_class", {**base_rec, "asset_class": "gold", "sub_class": "fund_of_etf"}), "research team")
    await refused("an unknown kind", research.preview_change("record_asset_class", {**base_rec, "asset_class": "gold", "sub_class": "digital"}), "etf, fund_of_etf")
    shown = {r["label"]: r["value"] for r in (await research.preview_change("record_asset_class", {**base_rec, "asset_class": "gold", "sub_class": "fund_of_etf"}))["rows"]}
    check("the card says how it will read", "gold fund (fund of etfs)" in shown["Reads"], True)
    check("showing it wrote nothing", (await s.execute(select(func.count()).select_from(AssetClassRecord))).scalar_one(), 0)
    await research.execute("record_asset_class", {**base_rec, "asset_class": "gold", "sub_class": "fund_of_etf"})
    check("it is read from the record", (await s.execute(select(func.count()).select_from(AssetClassRecord))).scalar_one(), 1)
    check("a fund is a security, so not in the disclosure", (await am.for_household(s, home.id, firm_id=firm.id))["outside_securities"]["amount"], 262000.0)

    print("\n=== The legal statement ===")
    fig = law_figures.cited(["in_gold_outside_securities"], today)[0]
    check("it is assumed, with its source and date", ("ASSUMED" in fig["source"], bool(fig["as_of"])), (True, True))
    check("and has no counsel opinion", fig.get("counsel") in (None, {}) or not (fig.get("counsel") or {}).get("recorded"), True)


async def _count(s) -> int:
    return (await s.execute(select(func.count()).select_from(HeldAwayHolding).where(HeldAwayHolding.status == "current"))).scalar_one()


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await main_part(s)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
