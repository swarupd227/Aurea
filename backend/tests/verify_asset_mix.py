"""Prove the asset mix across the whole balance sheet (B-427): its parts and the unclassified add up to the assets net
worth counts, a total that more detailed figures stand in for is not counted twice, a holding is classified only from
what is on file (never from a name, and a hybrid with no recorded split is not halved), the financial slice is read
apart with both shares, money in another currency is listed and left out, a record is added from a document by the
right role and never contradicts the class on file, no client reads it, and the demonstration records add to the
Mehtas' story without changing it.

Runs against a throwaway SQLite database, with no network.

    python -m tests.verify_asset_mix
"""
from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import structlog
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import balance_sheet as api
from app.aurea_core import asset_mix as am
from app.aurea_core import balance_sheet as bs
from app.aurea_core import consolidation, estate_register, financial_plan, firm_time, held_away, india_savings, protection, scheme_facts
from app.aurea_core.graph import household_brain
from app.core.db import Base, utcnow
from app.core.tools import OPEN_VIEWS, TOOLS, ToolChangeState, tools_for_role, validate_tool_call
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.asset_mix import AssetClassRecord
from app.models.balance_sheet import BalanceItem
from app.models.enums import MarketType, UserRole as R
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.held_away import HeldAwayHolding
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, Price
from app.models.scheme_facts import SchemeFact
from app.models.tenant import Firm

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))

PASS, FAIL = [], []
DOC = "A statement on file, filed"
FRONTEND = Path(__file__).resolve().parents[2] / "frontend"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, am.AssetMixError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:150]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def classes(view: dict, scope: str = "amount") -> dict:
    return {c["key"]: c[scope] for c in view["classes"] if c[scope]}


def subs(view: dict, key: str) -> dict:
    return {s["key"]: s["amount"] for c in view["classes"] if c["key"] == key for s in c["subs"]}


def pure() -> None:
    print("\n=== Classifying, from what is on file only ===")
    def inst(asset_class, **tags):
        return SimpleNamespace(asset_class=asset_class, values_tags=tags)

    def one(**kw):
        shares, financial, credit, _ = am.classify(**kw)
        return [(c, s, round(v, 4)) for c, s, v in shares], financial, credit

    facts = scheme_facts.SchemeFacts(uuid.uuid4(), cap_segment="mid")
    check("a scheme's recorded cap segment is read", one(instrument=inst("equity"), facts=facts)[0], [("equity", "mid", 1.0)])
    check("with none recorded, the size is not said", one(instrument=inst("equity"))[0], [("equity", None, 1.0)])
    check("a hybrid with no recorded split is unclassified, not halved",
          one(instrument=inst("multi_asset"), facts=facts)[0], [("unclassified", "hybrid", 1.0)])
    check("a commodity is not read as gold", one(instrument=inst("commodity"))[0], [("unclassified", "commodity", 1.0)])
    gold = am.Standing(parts=[{"class": "gold", "sub": None, "share": 1.0}])
    check("until someone records it", one(instrument=inst("commodity"), general=gold)[0], [("gold", "security", 1.0)])
    check("a listed property trust is REIT and InvIT", one(instrument=inst("property", tax_class="reit_invit"))[0], [("reit_invit", None, 1.0)])
    check("an NPS account's equity is what its statement states, the rest unclassified",
          one(savings="nps", details={"equity_share_percent": 40}, line_class="multi_asset")[0],
          [("equity", None, 0.4), ("unclassified", "remainder", 0.6)])
    check("and with no share stated it is not split", one(savings="nps", details={}, line_class="multi_asset")[0], [("unclassified", "hybrid", 1.0)])
    check("a unit-linked policy is not split", one(savings="ulip", line_class="multi_asset")[0], [("unclassified", "unit_linked", 1.0)])
    check("a Sovereign Gold Bond is gold, and financial", one(savings="sgb", line_class="commodity")[:2], ([("gold", "sovereign_gold_bond", 1.0)], True))
    check("PPF is debt, sovereign", one(savings="ppf", line_class="fixed_income")[::2], ([("debt", "small_savings", 1.0)], {"sovereign": 1.0}))
    check("EPF is debt with no rating said", one(savings="epf")[::2], ([("debt", "provident_fund", 1.0)], None))
    check("a recorded tax class of physical gold is gold outside the financial slice",
          one(tax_class="physical_gold")[:2], ([("gold", "physical", 1.0)], False))
    check("a class recorded on the line is read", one(line_class="fixed_income")[0], [("debt", None, 1.0)])
    check("nothing on file is unclassified", one()[0], [("unclassified", "no_class", 1.0)])
    parts = am.split_value(100.01, [("equity", None, 1 / 3), ("debt", None, 1 / 3), ("cash", None, 1 / 3)], None)
    check("the parts add up to the value", round(sum(p.amount for p in parts), 6), 100.01)
    check("a split as a document states it", am.parse_split("equity: large cap 40%; equity: mid 25%; debt 30%"),
          [{"class": "equity", "sub": "large", "share": 0.4}, {"class": "equity", "sub": "mid", "share": 0.25}, {"class": "debt", "sub": None, "share": 0.3}])
    for label, bad in (("more than 100%", "equity 70%; debt 40%"), ("a class twice", "equity 10%; equity 20%"),
                       ("a class that is not one", "hybrid 50%"), ("no share", "equity; debt")):
        try:
            am.parse_split(bad)
            check(f"a split with {label} is refused", "accepted", "refused")
        except am.AssetMixError:
            check(f"a split with {label} is refused", "refused", "refused")


async def household(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="I", slug="i", base_currency="INR", jurisdiction="IN", settings={"timezone": "Asia/Kolkata"})
    other = Firm(id=uuid.uuid4(), name="J", slug="j", base_currency="INR", jurisdiction="IN", settings={})
    s.add_all([firm, other])
    await s.flush()
    today = firm_time.today(firm)
    users = {}
    for role in (R.ADVISER, R.PARAPLANNER, R.OPERATIONS, R.RESEARCH_CIO, R.PORTFOLIO_TEAM, R.COMPLIANCE, R.BRANCH_LEADER, R.CLIENT):
        users[role] = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{role.value}@i", full_name=role.value, role=role, hashed_password="x")
    s.add_all(users.values())
    home = Household(id=uuid.uuid4(), firm_id=firm.id, name="Invented household")
    s.add(home)
    await s.flush()
    one = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="First Person", profile={"held_away": 999, "tax": {"pension_pot": 70}})
    two = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="Second Person", profile={"held_away": 500, "tax": {"pension_pot": 30}})
    s.add_all([one, two])
    await s.flush()
    mandate = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=one.id, name="Invented mandate", mandate_type="advisory", suitability={}, constraints={})
    s.add(mandate)
    await s.flush()
    account = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name="Invented demat", currency="INR", cash_balance=1000)
    s.add(account)
    await s.flush()

    def instrument(symbol, asset_class, name=None, **tags):
        row = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=name or f"Invented {symbol}", asset_class=asset_class,
                         market_type=MarketType.PUBLIC, currency="INR", values_tags=tags, private_attributes={})
        s.add(row)
        return row

    etf = instrument("INV-ETF", "equity", isin="INF000AAAA01")
    mid = instrument("INV-MID", "equity", amfi_code="999001", isin="INF000AAAA02")
    gilt = instrument("INV-GILT", "fixed_income", amfi_code="999002")
    hybrid = instrument("INV-HYB", "multi_asset", amfi_code="999003")
    metal = instrument("INV-METAL", "commodity", name="Invented Gold ETF")
    reit = instrument("INV-REIT", "property", tax_class="reit_invit")
    bees = instrument("INV-OTHER", "equity", isin="INF000AAAA09")
    await s.flush()
    for row, facts in ((mid, {"cap_segment": "mid"}), (gilt, {"debt_kind": "gilt", "credit_profile": {"sovereign": 0.9}})):
        s.add(SchemeFact(created_at=utcnow(), firm_id=firm.id, instrument_id=row.id, as_of=today, document=DOC, recorded_by="x",
                         recorded_by_role="research_cio", **facts))
    for row, value, source in ((etf, 4000, "nse"), (mid, 3000, "amfi"), (gilt, 2000, "amfi"), (hybrid, 1500, "amfi"), (metal, 500, "synthetic"), (reit, 800, "nse")):
        s.add(Holding(id=uuid.uuid4(), firm_id=firm.id, account_id=account.id, instrument_id=row.id, quantity=1, market_value=value, cost_basis=value))
        s.add(Price(firm_id=firm.id, instrument_id=row.id, as_of=today, close=value, currency="INR", source=source, is_real=source != "synthetic"))
    await s.flush()

    async def line(owner, institution, name, value, **kw):
        out = await held_away.record_holding(s, home.id, firm_id=firm.id, by="x", institution=institution, instrument_name=name, value=value,
                                             value_on=today - timedelta(days=5), source_document=DOC, person_id=owner.id if owner else None, **kw)
        return uuid.UUID(out["holding_id"])

    by_isin = await line(one, "House A", "A fund under another symbol", 100, symbol="NOT-HERE", isin="INF000AAAA02")
    by_symbol = await line(one, "House A", "A fund by symbol", 200, symbol="INV-GILT", account_label="F2")
    named = await line(one, "House A", "Invented Gold ETF", 300, account_label="F3")
    clash = await line(one, "House A", "A clashing line", 150, symbol="INV-OTHER", isin="INE000ZZZZ01", account_label="F4")
    classed = await line(one, "House A", "A bond the statement classes", 250, asset_class="fixed_income", account_label="F5")
    loose = await line(one, "House B", "An invented balanced fund", 600, account_label="F6")
    await line(one, "Abroad", "A foreign line", 90, currency="USD", symbol="INV-ETF")
    for kind, value, extra in (("epf", 400, {}), ("ppf", 350, {}), ("sgb", 120, {}), ("nps", 1000, {"details": {"equity_share_percent": 25}})):
        await india_savings.record(s, firm, R.ADVISER, by="x", household_id=home.id, person_id=one.id, kind=kind, institution=f"{kind} office",
                                   value=value, value_on=today - timedelta(days=5), document=DOC, **extra)

    async def item(kind, name, amount, person=None, **kw):
        out = await bs.record_item(s, home.id, firm_id=firm.id, by="x", kind=kind, name=name, amount=amount, as_of=today - timedelta(days=5),
                                   source_document=DOC, person_id=person.id if person else None, **kw)
        return uuid.UUID(out["item_id"])

    await item("held_away_investment", "House A", 5000, one)       # the lines at House A stand in for it
    await item("held_away_investment", "House C", 700, one)        # nothing lists it
    await item("cash", "A deposit", 900)
    await item("property", "A flat", 20000)
    await item("property", "A flat abroad", 800, currency="USD")
    await item("business", "A firm of theirs", 3000)
    await item("gold", "Coins", 1100)
    await item("other_asset", "A car", 400)
    await item("pension", "An employer's scheme", 250, one)        # stands in for the first person's pots
    await item("mortgage", "A lender", 6000)

    print("\n=== It adds up to what net worth counts ===")
    sheet = await bs.for_household(s, home.id, firm_id=firm.id)
    mix = await am.for_household(s, home.id, firm_id=firm.id)
    held = await am.positions(s, home.id, firm_id=firm.id)
    check("the assets are the balance sheet's", mix["totals"]["assets"], sheet["assets"]["total"])
    check("the classes and the unclassified add up to them", round(sum(c["amount"] for c in mix["classes"]), 2), mix["totals"]["assets"])
    check("every position's parts add up to it", [p.name for p in held if abs(sum(x.amount for x in p.parts) - p.value) > 1e-6], [])
    check("subclasses add up to their class", [c["key"] for c in mix["classes"] if c["subs"] and abs(sum(x["amount"] for x in c["subs"]) - c["amount"]) > 0.01], [])
    check("a total its lines stand in for is not counted", sorted(p.name for p in held if p.source == "balance_item" and p.name.startswith("House")), ["House C"])
    check("a debt is not a position", any(p.name == "A lender" for p in held), False)
    check("a profile figure counts only where nothing stands in for it",
          sorted((p.owner, p.value) for p in held if p.source == "profile"), [("Second Person", 30.0), ("Second Person", 500.0)])

    print("\n=== Classified from what is on file ===")
    by_line = {p.line_id: [(x.cls, x.sub) for x in p.parts] for p in held if p.line_id}
    check("by ISIN, with the scheme's cap segment", by_line[by_isin], [("equity", "mid")])
    check("by symbol, with its debt kind", by_line[by_symbol], [("debt", "gilt")])
    check("never by name", by_line[named], [("unclassified", "no_class")])
    # Recording the line copied its class from the symbol, so the class is on the line; the instrument itself is not taken.
    check("a symbol whose instrument has another ISIN is not matched",
          next((p.instrument_id, p.basis) for p in held if p.line_id == clash), (None, "Class recorded on the line"))
    check("a class on the line counts, with its duration not said", by_line[classed], [("debt", None)])
    check("a line with nothing is unclassified", by_line[loose], [("unclassified", "no_class")])
    got = {p.symbol: p.parts for p in held if p.source == "managed" and p.symbol}
    check("a hybrid with no split is unclassified whole", [(x.cls, x.sub, x.amount) for x in got["INV-HYB"]], [("unclassified", "hybrid", 1500.0)])
    check("a commodity named gold is still not gold", got["INV-METAL"][0].sub, "commodity")
    # Equity: 3000 + 100 mid; 4000 ETF, 250 NPS and the 150 line classed equity have no size on file.
    check("equity by size", subs(mix, "equity"), {"mid": 3100.0, None: 4400.0})
    check("debt by duration", subs(mix, "debt"), {"gilt": 2200.0, "small_savings": 350.0, "provident_fund": 400.0, None: 250.0})
    credit = {c["key"]: c["amount"] for c in mix["debt_credit"]}
    check("debt by rating, what is not stated said", credit, {"sovereign": 2330.0, "not_stated": 870.0})
    check("gold, REIT, cash, property and business",
          {k: v for k, v in classes(mix).items() if k in ("gold", "reit_invit", "cash", "property", "business")},
          {"gold": 1220.0, "reit_invit": 800.0, "cash": 1900.0, "property": 20000.0, "business": 3000.0})
    check("unclassified, by why", subs(mix, "unclassified"),
          {"no_class": 900.0, "hybrid": 1500.0, "commodity": 500.0, "remainder": 750.0, "total_only": 950.0, "profile": 530.0, "other_asset": 400.0})
    check("each unclassified thing is listed with why", round(sum(u["amount"] for u in mix["unclassified"]), 2), mix["totals"]["unclassified"])
    check("an invented price is said", mix["synthetic"], True)

    print("\n=== The financial slice, apart ===")
    outside = 20000 + 3000 + 1100 + 400
    check("property, a business, physical gold and other assets are not financial",
          (mix["totals"]["not_financial"], mix["totals"]["financial"]), (float(outside), round(mix["totals"]["assets"] - outside, 2)))
    gold = next(c for c in mix["classes"] if c["key"] == "gold")
    check("gold shows both amounts", (gold["amount"], gold["financial"]), (1220.0, 120.0))
    check("and both shares", (gold["share_of_assets"], gold["share_of_financial"]),
          (round(1220 / mix["totals"]["assets"], 4), round(120 / mix["totals"]["financial"], 4)))
    prop = next(c for c in mix["classes"] if c["key"] == "property")
    check("a home is in all assets and in no financial share", (prop["share_of_financial"], prop["share_of_assets"]),
          (0.0, round(20000 / mix["totals"]["assets"], 4)))
    check("the financial shares add to one", round(sum(c["share_of_financial"] for c in mix["classes"]), 2), 1.0)
    check("money in another currency is listed", sorted((n["name"], n["amount"]) for n in mix["not_converted"]),
          [("A flat abroad", 800.0), ("A foreign line", 90.0)])
    some = am.summarise([p for p in held if p.account_id == account.id])
    check("any subset can be summarised by account", some["totals"]["assets"], 12800.0)
    check("every position can be assigned", [p.name for p in held if p.source in ("managed", "held_away") and not (p.account_id or p.holding_key)], [])

    print("\n=== Who may, and what is refused ===")

    def ex(role, firm_id=None):
        return ToolExecutors(s, users[role].id, role, firm_id or firm.id)

    research, adviser = ex(R.RESEARCH_CIO), ex(R.ADVISER)

    async def card(executor, inputs):
        return {r["label"]: r["value"] for r in (await executor.preview_change("record_asset_class", inputs))["rows"]}

    async def records() -> int:
        return (await s.execute(select(func.count()).select_from(AssetClassRecord))).scalar_one()

    check("recording waits for a Confirm", TOOLS["record_asset_class"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
    check("reading changes nothing", TOOLS["read_asset_mix"].change_state, ToolChangeState.NO)
    check("a client holds neither", [k in tools_for_role(R.CLIENT) for k in ("read_asset_mix", "record_asset_class")], [False, False])
    check("nor may call one", validate_tool_call(R.CLIENT, "read_asset_mix", {"household_id": str(home.id)})[0], False)
    check("compliance reads and records nothing", [k in tools_for_role(R.COMPLIANCE) for k in ("read_asset_mix", "record_asset_class")], [True, False])
    check("research records and reads no client's mix", [k in tools_for_role(R.RESEARCH_CIO) for k in ("read_asset_mix", "record_asset_class")], [False, True])
    route = next(r for r in api.router.routes if r.path.endswith("/asset-mix"))
    check("the route only reads", sorted(route.methods), ["GET"])
    try:
        await api.ReaderDep.dependency(user=users[R.CLIENT])
        check("the route refuses a client", "read", "refused")
    except HTTPException as exc:
        check("the route refuses a client", exc.status_code, 403)
    routed = await api.read_asset_mix(home.id, user=users[R.ADVISER], firm=firm, db=s)
    check("the page reads the same view", routed["classes"], mix["classes"])
    try:
        await api.read_asset_mix(home.id, user=users[R.ADVISER], firm=other, db=s)
        check("another firm finds no household", "read", "refused")
    except HTTPException as exc:
        check("another firm finds no household", exc.status_code, 404)
    await refused("nor by the tool", ex(R.ADVISER, other.id).execute("read_asset_mix", {"household_id": str(home.id)}), "not found")
    said = await adviser.execute("read_asset_mix", {"household_id": str(home.id)})
    check("the model is told both shares", ("of financial assets" in said["message"], "of all" in said["message"]), (True, True))

    base = {"document": "Fund factsheet, filed", "as_of": (today - timedelta(days=20)).isoformat()}
    split = {**base, "symbol": "INV-HYB", "split": "equity 65%; debt 30%"}
    await refused("an adviser records no instrument", adviser.preview_change("record_asset_class", split), "research team or the portfolio team")
    await refused("research records no client's holding",
                  research.preview_change("record_asset_class", {**base, "holding_id": str(loose), "asset_class": "equity"}), "adviser, paraplanner or operations")
    await refused("two targets", research.preview_change("record_asset_class", {**split, "holding_id": str(loose)}), "Name one thing")
    await refused("no document", research.preview_change("record_asset_class", {**split, "document": ""}), "document")
    await refused("a future document", research.preview_change("record_asset_class", {**split, "as_of": (today + timedelta(days=1)).isoformat()}), "cannot be ahead")
    await refused("nothing to record", research.preview_change("record_asset_class", {**base, "symbol": "INV-HYB"}), "class, a split or a credit")
    await refused("one class for a hybrid", research.preview_change("record_asset_class", {**base, "symbol": "INV-HYB", "asset_class": "equity"}), "record the split")
    await refused("equity recorded as debt", research.preview_change("record_asset_class", {**base, "symbol": "INV-ETF", "asset_class": "debt"}), "on file as equity")
    await refused("a commodity recorded as equity", research.preview_change("record_asset_class", {**base, "symbol": "INV-METAL", "asset_class": "equity"}), "on file as")
    await refused("a savings class changed", adviser.preview_change("record_asset_class", {**base, "holding_id": str(next(
        p.line_id for p in held if p.name == "Employees' Provident Fund")), "asset_class": "equity"}), "on file as debt")
    await refused("a scheme's size recorded here", research.preview_change("record_asset_class", {**base, "symbol": "INV-MID", "asset_class": "equity", "sub_class": "small"}),
                  "record_scheme_facts")
    await refused("a duration on equity", research.preview_change("record_asset_class", {**base, "symbol": "INV-ETF", "asset_class": "equity", "sub_class": "gilt"}), "subclass")
    await refused("a rating on equity", research.preview_change("record_asset_class", {**base, "symbol": "INV-ETF", "credit_profile": "AAA 100%"}), "goes with debt")
    await refused("another firm's holding", ex(R.ADVISER, other.id).preview_change("record_asset_class", {**base, "holding_id": str(loose), "asset_class": "equity"}), "not found")
    check("nothing was written by any of that", await records(), 0)

    print("\n=== Recording from a document ===")
    shown = await card(research, split)
    check("the card says how it reads now and will", ("becomes" in shown["Reads"], "Equity" in shown["Reads"], "Unclassified" in shown["Reads"]), (True, True, True))
    check("and what it applies to", shown["Applies to"].startswith("Every holding"), True)
    check("showing it writes nothing", await records(), 0)
    result = await research.execute("record_asset_class", split)
    check("an instrument's record carries no client's figures", sorted(set(result) & {"positions", "classes", "household_id", "totals"}), [])
    held = await am.positions(s, home.id, firm_id=firm.id)
    got = {p.symbol: [(x.cls, x.amount) for x in p.parts] for p in held if p.source == "managed" and p.symbol}
    check("the recorded split is read, what it leaves out stays unclassified", got["INV-HYB"], [("equity", 975.0), ("debt", 450.0), ("unclassified", 75.0)])
    await research.record_asset_class({**base, "symbol": "INV-METAL", "asset_class": "gold"})
    after = await am.for_household(s, home.id, firm_id=firm.id)
    check("gold is read once recorded", classes(after)["gold"], 1720.0)
    check("no record changes the assets or net worth",
          (after["totals"]["assets"], (await bs.for_household(s, home.id, firm_id=firm.id))["net_worth"]), (mix["totals"]["assets"], sheet["net_worth"]))

    own = {**base, "holding_id": str(loose), "split": "equity 50%; debt 50%", "credit_profile": "AAA 60%"}
    shown = await card(adviser, own)
    check("a client's holding names the client", (shown["Client"], shown["Credit"].endswith("not stated 40%")), ("Invented household", True))
    result = await adviser.execute("record_asset_class", own)
    check("and returns their mix", (result["household_id"], bool(result["classes"])), (str(home.id), True))
    row = await s.get(HeldAwayHolding, loose)
    newer = await line(one, "House B", "An invented balanced fund", 660, account_label="F6", replaces_id=row.id)
    held = await am.positions(s, home.id, firm_id=firm.id)
    check("the record stays with the holding's next statement", [(x.cls, x.amount) for p in held if p.line_id == newer for x in p.parts],
          [("equity", 330.0), ("debt", 330.0)])
    await refused("an ended line takes none", adviser.preview_change("record_asset_class", {**base, "holding_id": str(loose), "asset_class": "equity"}), "has ended")
    older = {"holding_id": str(newer), "document": "An older factsheet, found later", "as_of": (today - timedelta(days=90)).isoformat(), "split": "equity 100%"}
    check("the card says an older document will not stand", "later document stands" in (await card(adviser, older))["Standing"], True)
    await adviser.record_asset_class(older)
    held = await am.positions(s, home.id, firm_id=firm.id)
    check("it is kept and does not stand", [x.cls for p in held if p.line_id == newer for x in p.parts], ["equity", "debt"])
    await adviser.record_asset_class({**base, "holding_id": str(classed), "asset_class": "debt", "sub_class": "corporate_bond"})
    held = await am.positions(s, home.id, firm_id=firm.id)
    check("a duration refines a class on the line", [(x.cls, x.sub) for p in held if p.line_id == classed for x in p.parts], [("debt", "corporate_bond")])
    check("each record is added and on the ledger", (await records(), (await s.execute(select(func.count()).select_from(LedgerEntry).where(
        LedgerEntry.firm_id == firm.id, LedgerEntry.event_type == "asset_class_recorded"))).scalar_one()), (5, 5))
    check("another firm reads none of it", await am.standing(s, firm_id=other.id), ({}, {}))

    print("\n=== Physical gold on the balance sheet ===")
    sheet = await bs.for_household(s, home.id, firm_id=firm.id)
    check("it has its own bucket", sheet["assets"]["gold"], 1100.0)
    check("and counts in the assets", sheet["assets"]["total"], round(sum(v for k, v in sheet["assets"].items() if k != "total"), 2))
    check("it is not liquid", sheet["liquid"], round(sheet["assets"]["managed"] + sheet["assets"]["held_away"]
                                                     + sheet["assets"]["retirement_accounts"] + sheet["assets"]["cash"], 2))
    check("a client reads the line, and no mix", ("Coins" in str(bs.for_client(sheet)), "share_of_financial" in str(bs.for_client(sheet))), (True, False))
    cover = await protection.for_household(s, home.id, firm_id=firm.id)
    check("it does not close a protection gap", cover["assets"]["total"], sheet["liquid"])
    flat = financial_plan._projection(sheet, [], 0.0, today)[0]
    check("the net worth projection holds it flat with the other fixed assets", flat["fixed"], round(20000 + 3000 + 1100 + 400))
    register = await estate_register.household_register(s, firm, home.id)
    check("the asset register lists it", any(a["label"] == "Coins" for a in register["assets"]), True)

    print("\n=== The pane ===")
    check("the view opens on the client's net worth", OPEN_VIEWS["net_worth"][0], "/studio/net-worth")
    panes = (FRONTEND / "lib" / "paneViews.ts").read_text(encoding="utf-8")
    renderer = (FRONTEND / "app" / "workspace" / "components" / "artifacts" / "ArtifactRenderer.tsx").read_text(encoding="utf-8")
    check("both tools have a pane and a card", all(f'case "{k}"' in text for k in ("read_asset_mix", "record_asset_class") for text in (panes, renderer)), True)


async def demonstration(s) -> None:
    print("\n=== The demonstration records add to the Mehtas and change nothing ===")
    from seed import india_asset_mix, india_demo, india_demo_backfill, india_mehta

    real = india_asset_mix.add

    async def later(session, firm, report=None):
        return 0

    india_asset_mix.add = later          # the firm as it stood before this item
    try:
        firm = await india_demo.build(s, quotes=None)
    finally:
        india_asset_mix.add = real
    await s.flush()
    home = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == india_mehta.HOME))).scalar_one()

    async def snapshot() -> tuple:
        items = (await s.execute(select(BalanceItem.id, BalanceItem.amount, BalanceItem.status).where(BalanceItem.firm_id == firm.id))).all()
        lines = (await s.execute(select(HeldAwayHolding.id, HeldAwayHolding.value, HeldAwayHolding.status).where(HeldAwayHolding.firm_id == firm.id))).all()
        holdings = (await s.execute(select(Holding.id, Holding.quantity, Holding.market_value).where(Holding.firm_id == firm.id))).all()
        return set(map(tuple, items)), set(map(tuple, lines)), set(map(tuple, holdings))

    before = await snapshot()
    was = await am.for_household(s, home.id, firm_id=firm.id)
    midcap = (await s.execute(select(HeldAwayHolding).where(HeldAwayHolding.household_id == home.id, HeldAwayHolding.status == "current",
                                                            HeldAwayHolding.instrument_name.like("Coromandel Midcap%")))).scalar_one()
    await am.record_class(s, firm, R.ADVISER, by="adviser@firm", holding_id=midcap.id, asset_class="equity", sub_class="small",
                          document="A person's own factsheet, filed", as_of=midcap.value_on)
    report: list[str] = []
    added = await india_asset_mix.add(s, firm, report)
    check("the gold, the gold ETF's class and the invented holdings a person left", (added, report), (6, []))
    check("run again, nothing more", await india_asset_mix.add(s, firm, report), 0)
    after = await snapshot()
    check("no balance item, line or holding on file changed", tuple(b <= a for b, a in zip(before, after)), (True, True, True))
    check("the one thing added to the balance sheet is the gold", (len(after[0] - before[0]), len(after[1] - before[1]), len(after[2] - before[2])), (1, 0, 0))
    gold = (await s.execute(select(BalanceItem).where(BalanceItem.household_id == home.id, BalanceItem.kind == "gold"))).scalar_one()
    check("it says it is a demonstration record", ("demonstration" in gold.name, "Demonstration record" in gold.source_document), (True, True))
    rows = (await s.execute(select(AssetClassRecord).where(AssetClassRecord.firm_id == firm.id, AssetClassRecord.recorded_by == india_asset_mix.BY))).scalars().all()
    check("and so does each class", [r.document for r in rows if "Demonstration record" not in r.document], [])
    held = await am.positions(s, home.id, firm_id=firm.id)
    check("what a person recorded stands", [(x.cls, x.sub) for p in held if p.line_id == midcap.id for x in p.parts], [("equity", "small")])
    mix = await am.for_household(s, home.id, firm_id=firm.id)
    sheet = await bs.for_household(s, home.id, firm_id=firm.id)
    check("the Mehtas' mix adds up to their assets", (mix["totals"]["assets"], round(sum(c["amount"] for c in mix["classes"]), 2)),
          (sheet["assets"]["total"], sheet["assets"]["total"]))
    check("which rose by the gold alone", round(mix["totals"]["assets"] - was["totals"]["assets"], 2), float(india_asset_mix.GOLD_AMOUNT))
    check("physical gold and gold held as securities both show", sorted(subs(mix, "gold")), ["physical", "security"])
    check("the balanced fund is left unclassified", any(u["name"].startswith("Coromandel Balanced Advantage") for u in mix["unclassified"]), True)
    check("every class the case speaks of has something", sorted(k for k in classes(mix) if k != "unclassified"),
          ["cash", "debt", "equity", "gold", "property", "reit_invit"])
    for c in mix["classes"]:
        print(f"    {c['label']:<18} financial {c['financial']:>14,.0f} ({(c['share_of_financial'] or 0):.1%})   all {c['amount']:>14,.0f} ({(c['share_of_assets'] or 0):.1%})")
    source = Path(india_demo_backfill.__file__).read_text(encoding="utf-8")
    check("the backfill runs the step", "india_asset_mix.add" in source, True)
    plain = Firm(id=uuid.uuid4(), name="P", slug="p", base_currency="INR", jurisdiction="IN", settings={})
    s.add(plain)
    await s.flush()
    check("a firm that is not a demonstration gets none", await india_asset_mix.add(s, plain), 0)


async def main() -> int:
    pure()
    for part in (household, demonstration):
        db = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with db.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with async_sessionmaker(db, expire_on_commit=False)() as s:
                await part(s)
        finally:
            await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
