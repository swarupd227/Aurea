"""A campaign's impact before it is opened, its minimum trade and the report it closes on (B-480).

    python -m tests.verify_campaign_report

Against a throwaway SQLite database, with the model and the research store stubbed, this checks that:

  - a preview writes nothing, and says who is in scope, who would trade, who needs nothing and who is not proposed,
    with exit loads, gains against each taxpayer's budget and the mandates with no real price named;
  - a trade under a stated minimum is left out and listed, a sale an IPS requires is not, and with no minimum stated
    the order set is unchanged;
  - the campaign opens with exactly what was previewed, and a later scheduled run keeps its minimum;
  - the portfolio team alone closes it, once its window has ended, behind a card that writes nothing;
  - completion by assets leaves out what has no real price and says so; drift after execution, gains against budgets and
    the named residue are on the report;
  - the report is frozen: nothing that changes afterwards changes it, and it is closed once.
"""
from __future__ import annotations

import asyncio
import copy
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents import drift_rebalancing as drift
from app.api import model_campaign as route
from app.atlas import runtime
from app.atlas.base import Subject
from app.aurea_core import campaign_report as cr, firm_time, gain_budget, model_campaign as mc, model_governance as mg, risk_profile
from app.aurea_core import scheme_lines
from app.aurea_core.rebalancing import Lot, Position, optimise
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.follow_ups import FOLLOWS
from app.models.client_experience import Message
from app.models.consent import TradeConsent
from app.models.consent_registry import ConsentRecord
from app.models.engagement import Task
from app.models.enums import AgentKey, HumanAction, MarketType, UserRole
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Account, Household, Mandate, Person, RelationshipEdge
from app.models.identity import AuditEvent, User
from app.models.india_rem_e import AgreementContent
from app.models.model_campaign import ModelCampaign, ModelCampaignClose
from app.models.portfolio import Holding, Instrument, InvestmentPolicy, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.scheme_facts import SchemeFact
from app.models.tenant import Firm
from app.models.trading import Order

PASS, FAIL = [], []
R = UserRole
ROOT = Path(__file__).resolve().parents[2]
MINIMUM = 5000


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str, exc=(ExecutorError, mc.CampaignError)) -> None:
    try:
        await coro
    except exc as e:
        said = str(getattr(e, "detail", e))
        ok = all(c.lower() in said.lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {said[:220]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def main() -> int:
    embedding_service._tried = True

    async def _no_research(*a, **k):
        return []

    async def _fallback(ctx, *, fallback, **k):
        return fallback

    drift.knowledge.retrieve = _no_research
    drift.narrate = _fallback

    optimiser()
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            await suite(s)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


# -- The optimiser alone ------------------------------------------------------------------------------------------------

def optimiser() -> None:
    print("\n=== The minimum trade, in the optimiser ===")

    def position(symbol, cls, value, cost=0.9, price=100.0, account="a"):
        return Position(holding_id=symbol, instrument_id=symbol, symbol=symbol, name=symbol, asset_class=cls,
                        market_value=value, price=price, cost_basis=value * cost, account_id=account, custodian="c",
                        lots=[Lot(value / price, price * cost)])

    said = lambda r: sorted((o.side, o.symbol, o.quantity) for o in r.orders)  # noqa: E731
    left = lambda r: sorted((d["side"], d["symbol"], d["value"]) for d in r.dropped)  # noqa: E731

    def worked(**extra):
        return optimise(positions=[position("EQA", "equity", 60000.0), position("EQB", "equity", 3000.0, cost=0.5),
                                   position("DEBT", "fixed_income", 37000.0)],
                        target_weights={"equity": 0.5, "fixed_income": 0.5}, cash=0.0, fee_rate=0.0, fee_minimum=0.0, **extra)

    plain = worked()
    check("with no minimum, both equity holdings are trimmed", said(plain),
          [("buy", "DEBT", 130.0), ("sell", "EQA", 100.0), ("sell", "EQB", 30.0)])
    check("and nothing is listed as left out", plain.dropped, [])
    check("no minimum is the same result as none stated", worked(min_trade=None) == plain, True)
    check("a minimum nothing falls under changes nothing", worked(min_trade=100.0) == plain, True)
    small = worked(min_trade=MINIMUM)
    check("a sale under the minimum is left out", said(small), [("buy", "DEBT", 100.0), ("sell", "EQA", 100.0)])
    check("and listed with its amount", left(small), [("sell", "EQB", 3000.0)])
    check("the purchase is paid from what is still sold", sum(o.est_value for o in small.orders if o.side == "buy"), 10000.0)
    check("its gain is not counted", (plain.estimated_realised_gain, small.estimated_realised_gain), (2500.0, 1000.0))
    check("the limitation says why", any("under the minimum trade of $5,000: sell 30 EQB" in x for x in small.limitations), True)
    buys = worked(min_trade=20000.0)
    check("a purchase under the minimum is left out too, and sales before it", (said(buys), {d["symbol"] for d in buys.dropped}),
          ([], {"EQA", "EQB"}))
    cash = optimise(positions=[position("EQA", "equity", 47000.0), position("DEBT", "fixed_income", 47000.0)],
                    target_weights={"equity": 0.5, "fixed_income": 0.5}, cash=6000.0, drift_band=0.001, fee_rate=0.0,
                    fee_minimum=0.0, min_trade=MINIMUM)
    check("a purchase alone under the minimum is left out and listed",
          (said(cash), left(cash)), ([], [("buy", "DEBT", 3000.0), ("buy", "EQA", 3000.0)]))
    forced = worked(min_trade=MINIMUM, restricted={"EQB"})
    check("a sale the IPS requires is never left out", (("sell", "EQB", 30.0) in said(forced), forced.dropped), (True, []))

    new = Position(holding_id="", instrument_id="NEW", symbol="NEW", name="NEW", asset_class="equity", market_value=0.0,
                   price=100.0, cost_basis=0.0, account_id="a", custodian="c")

    def swap(**extra):
        plan = scheme_lines.Plan([scheme_lines.SchemeLine("equity", 0.03, scheme_lines.Choice("NEW", "NEW", new), family={"NEW"})])
        return optimise(positions=[position("GONE", "equity", 3000.0), position("DEBT", "fixed_income", 97000.0)],
                        target_weights={"equity": 0.03, "fixed_income": 0.97}, cash=0.0, fee_rate=0.0, fee_minimum=0.0,
                        schemes=plan, funds={"DEBT", "GONE"}, swap={"leaving": {"GONE"}, "moved": set()}, **extra)

    check("a campaign swap with no minimum moves it", said(swap()), [("buy", "NEW", 30.0), ("sell", "GONE", 30.0)])
    under = swap(min_trade=MINIMUM)
    check("under the minimum nothing is sold and nothing bought", (said(under), left(under)), ([], [("sell", "GONE", 3000.0)]))
    check("and no scheme reads as bought", [r["bought"] for r in under.schemes if r["bought"]], [])

    def split(**extra):
        def line(symbol):
            p = Position(holding_id="", instrument_id=symbol, symbol=symbol, name=symbol, asset_class="equity", market_value=0.0,
                         price=100.0, cost_basis=0.0, account_id="a", custodian="c")
            return scheme_lines.SchemeLine("equity", 0.03, scheme_lines.Choice(symbol, symbol, p), family={symbol})

        return optimise(positions=[position("GONE", "equity", 6000.0), position("DEBT", "fixed_income", 94000.0)],
                        target_weights={"equity": 0.06, "fixed_income": 0.94}, cash=0.0, fee_rate=0.0, fee_minimum=0.0,
                        schemes=scheme_lines.Plan([line("N1"), line("N2")]), funds={"DEBT", "GONE"},
                        swap={"leaving": {"GONE"}, "moved": set()}, **extra)

    check("one scheme replaced by two moves in two purchases", said(split()),
          [("buy", "N1", 30.0), ("buy", "N2", 30.0), ("sell", "GONE", 60.0)])
    both = split(min_trade=MINIMUM)
    check("with both purchases under the minimum the sale is not made for them", (said(both), left(both),
          both.estimated_realised_gain),
          ([], [("buy", "N1", 3000.0), ("buy", "N2", 3000.0), ("sell", "GONE", 6000.0)], 0.0))


# -- The campaign --------------------------------------------------------------------------------------------------------

async def suite(s) -> None:
    zero = {"fee_bps": 0, "fee_minimum": 0}
    firm = Firm(id=uuid.uuid4(), name="Ganga", slug="ganga", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                settings={"timezone": "Asia/Kolkata", "demonstration": True, "execution": zero,
                          "licences": ["investment_adviser", "pms_discretionary", "mutual_fund_distributor"]})
    other = Firm(id=uuid.uuid4(), name="Other", slug="other", jurisdiction="IN", base_currency="INR",
                 settings={"timezone": "Asia/Kolkata"})
    s.add_all([firm, other])
    await s.flush()
    today = firm_time.today(firm)
    users = {}
    for key, role, f in (("res", R.RESEARCH_CIO, firm), ("pm", R.PORTFOLIO_TEAM, firm), ("ann", R.ADVISER, firm),
                         ("bo", R.ADVISER, firm), ("para", R.PARAPLANNER, firm), ("cora", R.COMPLIANCE, firm),
                         ("ops", R.OPERATIONS, firm), ("lead", R.BRANCH_LEADER, firm), ("adm", R.ADMIN, firm),
                         ("cli", R.CLIENT, firm), ("opm", R.PORTFOLIO_TEAM, other)):
        users[key] = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t.test", full_name=key.title(), hashed_password="x",
                          role=role, is_active=True)
        s.add(users[key])
    await s.flush()
    res, pm, ann, bo = users["res"], users["pm"], users["ann"], users["bo"]

    def ex(u):
        return ToolExecutors(s, u.id, u.role, u.firm_id)

    async def card(u, tool, inputs) -> dict[str, str]:
        return {r["label"]: r["value"] for r in (await ex(u).preview_change(tool, inputs))["rows"]}

    async def count(table, *where) -> int:
        return (await s.execute(select(func.count()).select_from(table).where(*where))).scalar_one()

    async def everything() -> dict:
        """Every row of every table, so that "writes nothing" means nothing."""
        await s.flush()
        out = {}
        for table in Base.metadata.sorted_tables:
            rows = (await s.execute(select(table))).all()
            out[table.name] = sorted(repr(tuple(r)) for r in rows)
        return out

    def changed(before: dict, after: dict) -> list[str]:
        return [t for t in before if before[t] != after[t]]

    async def instrument(symbol, cls, real=True):
        i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=symbol, asset_class=cls, market_type=MarketType.PUBLIC,
                       currency="INR", values_tags={"tax_class": "listed_equity" if cls == "equity" else "specified_fund"})
        s.add(i)
        await s.flush()
        s.add(Price(firm_id=firm.id, instrument_id=i.id, as_of=today, close=100, currency="INR",
                    source="yahoo" if real else "synthetic", is_real=real))
        return i

    eq, eq2, eq3 = await instrument("EQ", "equity"), await instrument("EQ2", "equity"), await instrument("EQ3", "equity")
    debt, old = await instrument("DEBT", "fixed_income"), await instrument("OLD", "equity")
    syn = await instrument("SYN", "fixed_income", real=False)
    s.add(SchemeFact(firm_id=firm.id, instrument_id=eq.id, as_of=today, document="Scheme information document",
                     exit_load=[{"rate": 0.01, "within_days": 1000}], recorded_by="res", recorded_by_role="research_cio"))
    await s.flush()

    async def model(name, lines):
        m = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name=name, drift_band=0.05)
        s.add(m)
        await s.flush()
        for i, weight in lines:
            s.add(TargetAllocation(firm_id=firm.id, model_id=m.id, asset_class=i.asset_class, target_weight=weight, instrument_id=i.id))
        await s.flush()
        return m

    core = await model("Core", [(eq, 0.3), (eq3, 0.2), (debt, 0.5)])

    async def family(name, adviser):
        h = Household(id=uuid.uuid4(), firm_id=firm.id, name=name, values={})
        s.add(h)
        await s.flush()
        p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=f"{name} Person",
                   profile={"tax": {"regime": "new", "marginal_rate": 0.30, "annual_income": 6_000_000}})
        s.add(p)
        await s.flush()
        s.add(RelationshipEdge(firm_id=firm.id, kind="adviser", from_type="user", from_id=adviser.id, to_type="person", to_id=p.id))
        await risk_profile.submit(s, h.id, {q["key"]: q["options"][1] for q in risk_profile.QUESTIONS},
                                  firm_id=firm.id, by="test", role="adviser")
        for kind in ("advisory_agreement", "ai_use_disclosure", "investor_charter", "risk_profile"):
            s.add(ConsentRecord(firm_id=firm.id, household_id=h.id, kind=kind, status="granted", given_by=name,
                                given_on=today, method="e_signature", evidence="Signed pack", recorded_by="test"))
        s.add(AgreementContent(firm_id=firm.id, household_id=h.id, annexure_a=True, mitc=True, source="person",
                               source_document="Signed pack", recorded_by="test"))
        await s.flush()
        return h, p

    mandates: dict[str, Mandate] = {}
    homes: dict[str, Household] = {}
    people: dict[str, Person] = {}

    async def client(key, holdings, track="investment_adviser", adviser=None, ips=None, restricted=()):
        home, person = await family(key.title(), adviser or ann)
        m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name=f"{key.title()} mandate", mandate_type="advisory",
                    model_portfolio_id=core.id, suitability={"capacity_for_loss": "high"}, constraints={"service_track": track})
        s.add(m)
        await s.flush()
        a = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name=f"{key} demat", currency="INR", custodian="CDSL",
                    cash_balance=0)
        s.add(a)
        await s.flush()
        for i, units in holdings:
            h = Holding(id=uuid.uuid4(), firm_id=firm.id, account_id=a.id, instrument_id=i.id, quantity=units,
                        market_value=units * 100, cost_basis=units * 90)
            s.add(h)
            await s.flush()
            s.add(TaxLot(firm_id=firm.id, holding_id=h.id, quantity=units, cost_per_unit=90, acquired_on=today - timedelta(days=800)))
        if ips:
            s.add(InvestmentPolicy(firm_id=firm.id, mandate_id=m.id, version=1, accepted_on=today - timedelta(days=90),
                                   document="Signed IPS", targets=ips, drift_band=0.05, restricted=list(restricted),
                                   recorded_by="ann", recorded_by_role="adviser"))
        await s.flush()
        mandates[key], homes[key], people[key] = m, home, person
        return m

    at_v1 = [(eq, 300), (eq3, 200), (debt, 500)]
    await client("waiter", at_v1)                                    # consent asked, never answered
    await client("managed", at_v1, track="pms_discretionary", adviser=bo)
    await client("late", at_v1, track="pms_discretionary")
    await client("unpriced", [(eq, 300), (eq3, 200), (debt, 400), (syn, 100)], track="pms_discretionary", adviser=bo)
    await client("decliner", at_v1, adviser=bo)
    await client("small", [(eq, 30), (eq3, 20), (debt, 50)])         # every trade under the minimum
    await client("matching", [(eq2, 405), (eq3, 135), (debt, 460)])  # needs nothing
    await client("required", [(eq2, 375), (eq3, 125), (debt, 490), (old, 10)], track="pms_discretionary",
                 ips={"equity": 0.5, "fixed_income": 0.5}, restricted=["OLD"])
    await client("holding", at_v1)
    mandates["holding"].exit_hold = "client_leaving"
    await s.flush()
    year = gain_budget.year_of(today)["label"]

    async def budget(key, amount):
        await gain_budget.record(s, firm, R.ADVISER, by="Ann", person_id=people[key].id, tax_year=year, amount=amount,
                                 document="Signed tax note", reason="Agreed with the client")

    await budget("managed", 100000)
    await budget("late", 100000)

    async def approve_version(lines, label):
        await mg.propose(s, firm, res, model="Core", lines=lines, label=label, pack="The committee puts this version forward.",
                         pack_document=f"Pack {label}")
        await mg.decide(s, firm, pm, model="Core", decision="approve", minutes_document=f"Minutes {label}")
        await s.flush()

    await approve_version(None, "v2026.4")
    await approve_version([{"symbol": "EQ2", "target_weight": 0.405}, {"symbol": "EQ3", "target_weight": 0.135},
                           {"symbol": "DEBT", "target_weight": 0.46}], "v2026.5")

    async def recs(key, status=None):
        q = select(Recommendation).where(Recommendation.subject_id == mandates[key].id,
                                         Recommendation.agent_key == AgentKey.DRIFT_REBALANCING)
        if status:
            q = q.where(Recommendation.status == status)
        return (await s.execute(q)).scalars().all()

    def trades(orders):
        return sorted((o["side"], o["symbol"], o["quantity"]) for o in orders)

    print("\n=== The tools and who holds them ===")
    look, shut = TOOLS["preview_campaign_impact"], TOOLS["close_model_campaign"]
    check("the preview changes nothing", look.change_state, ToolChangeState.NO)
    check("closing stops for a Confirm", shut.change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
    check("the portfolio team closes", shut.roles_required, {R.PORTFOLIO_TEAM})
    check("the preview is a client file", look.roles_required, TOOLS["read_model_campaign"].roles_required)
    check("a client holds neither", [t for t in ("preview_campaign_impact", "close_model_campaign")
                                     if t in CLIENT_TOOLS or R.CLIENT in TOOLS[t].roles_required], [])
    check("each offers a next step", [t for t in ("preview_campaign_impact", "close_model_campaign") if t not in FOLLOWS], [])
    renderer = (ROOT / "frontend/app/workspace/components/artifacts/ArtifactRenderer.tsx").read_text(encoding="utf-8")
    panes = (ROOT / "frontend/lib/paneViews.ts").read_text(encoding="utf-8")
    check("each draws a card and opens the view", [t for t in ("preview_campaign_impact", "close_model_campaign")
          if f'case "{t}":' not in renderer or f'case "{t}":' not in panes], [])
    check("the pane passes the preview", "preview={pane.query.preview" in
          (ROOT / "frontend/app/workspace/components/WorkPane.tsx").read_text(encoding="utf-8"), True)
    bootstrap = (ROOT / "backend/app/db_bootstrap.py").read_text(encoding="utf-8")
    check("a deployed database gets the new column", "ADD COLUMN IF NOT EXISTS min_trade" in bootstrap, True)
    modules = [(ROOT / "backend/app" / p).read_text(encoding="utf-8") for p in
               ("aurea_core/campaign_report.py", "llm/campaign_report_executors.py")]
    check("the report has no way to message, decide, consent or place, and reads no SIP",
          [w for w in ("client_experience", "execute_order", "conduit", "client_response(", "runtime.decide(", "consent.record(",
                       "run_agent(", "sip_mandates", "aurea_core import sip", "new_money.sensed")
           if any(w in m for m in modules)], [])

    print("\n=== Preview: nothing is written ===")
    before = await everything()
    got = await ex(pm).execute("preview_campaign_impact", {"model": "Core", "minimum_trade": MINIMUM})
    check("no row of any table is added or changed", changed(before, await everything()), [])
    check("nothing is pending in the session", (len(s.new), len(s.dirty), len(s.deleted)), (0, 0, 0))
    by = {r["client"].lower(): r for r in got["rows"]}
    check("everyone who follows is in scope", (got["counts"]["in_scope"], sorted(by) == sorted(mandates)), (9, True))
    check("who trades, who needs nothing, who is not proposed", {k: r["outcome"] for k, r in by.items()},
          {"waiter": "trades", "managed": "trades", "late": "trades", "unpriced": "trades", "decliner": "trades",
           "required": "trades", "small": "under_minimum", "matching": "nothing", "holding": "skipped"})
    check("counted", {k: got["counts"][k] for k in ("trades", "nothing", "under_minimum", "skipped")},
          {"trades": 6, "nothing": 1, "under_minimum": 1, "skipped": 1})
    check("with the reason a gate gives", "On hold" in by["holding"]["why"], True)
    check("the small book's trades are listed", sorted((d["side"], d["symbol"], d["value"]) for d in by["small"]["dropped"]),
          [("sell", "DEBT", 400.0), ("sell", "EQ", 3000.0), ("sell", "EQ3", 600.0)])
    check("one trade of a larger book falls under it too",
          [(d["side"], d["symbol"], d["value"]) for d in by["managed"]["dropped"]], [("sell", "DEBT", 4000.0)])
    check("the sale the IPS requires stays", (by["required"]["sells"] >= 1,
          any(d["symbol"] == "OLD" for d in by["required"]["dropped"])), (True, False))
    check("exit load on the sales", (by["managed"]["exit_load"], bool(by["managed"]["exit_load_free_on"])), (300.0, True))
    check("the unpriced book is named and not valued",
          (by["unpriced"]["assets"], by["unpriced"]["sell_value"], "SYN has no real price" in by["unpriced"]["unpriced"],
           got["assets"]["unpriced"], got["trades"]["not_valued"]), (None, None, True, 1, 1))
    check("assets in scope count only priced books", got["assets"]["in_scope"], 710000.0)
    taxed = {t["taxpayer"]: t for t in got["taxpayers"]}
    check("gains against each taxpayer's budget",
          (taxed["Managed Person"]["amount"], taxed["Managed Person"]["adds"] > 0, taxed["Managed Person"]["over"],
           taxed["Waiter Person"]["amount"]), (100000.0, True, False, None))
    check("SIP money is said not to be read", (cr.SIP_NOT_READ in got["not_read"], "SIP money is not read" in got["message"]),
          (True, True))
    plain = await ex(pm).execute("preview_campaign_impact", {"model": "Core"})
    pby = {r["client"].lower(): r for r in plain["rows"]}
    check("with no minimum nothing is left out", (plain["minimum_trade"], plain["trades"]["dropped"], pby["small"]["outcome"],
          pby["managed"]["sells"]), (None, 0, "trades", by["managed"]["sells"] + 1))
    await refused("a minimum is an amount", ex(pm).execute("preview_campaign_impact", {"model": "Core", "minimum_trade": -5}),
                  "above zero")
    mine = await ex(bo).execute("preview_campaign_impact", {"model": "Core"})
    check("an adviser previews their own households", (mine["scope"], sorted(r["client"] for r in mine["rows"])),
          ("yours", ["Decliner", "Managed", "Unpriced"]))
    check("through the route too", (await route.impact("Core", None, user=users["cora"], firm=firm, session=s))["counts"]["in_scope"], 9)
    await refused("research previews no client list", ex(res).execute("preview_campaign_impact", {"model": "Core"}), "")
    await refused("a client previews nothing", ex(users["cli"]).execute("preview_campaign_impact", {"model": "Core"}), "")
    await refused("nor by the route", route.impact("Core", None, user=users["cli"], firm=firm, session=s), "read by advisers",
                  exc=(HTTPException,))
    await refused("another firm finds no model", ex(users["opm"]).execute("preview_campaign_impact", {"model": "Core"}), "no model")
    check("still nothing written", changed(before, await everything()), [])

    print("\n=== Opening carries the minimum, and matches the preview ===")
    end = today + timedelta(days=10)
    terms = {"model": "Core", "window_ends": end.isoformat(), "reason": "Committee model change.", "minimum_trade": MINIMUM}
    shown = await card(pm, "open_model_campaign", terms)
    check("the card names the minimum", shown["Minimum trade"].startswith("₹5,000"), True)
    check("and today's impact", shown["Impact today"], "would trade 6, every trade under the minimum 1, needs nothing 1")
    check("and each follower's", (shown["Managed · Managed mandate"].startswith("Today it would raise"),
          "under the minimum" in shown["Small · Small mandate"], "needs nothing" in shown["Matching · Matching mandate"]),
          (True, True, True))
    check("the card writes nothing", changed(before, await everything()), [])
    opened = await ex(pm).execute("open_model_campaign", terms)
    campaign = await s.get(ModelCampaign, uuid.UUID(opened["campaign_id"]))
    state = {m["client"].lower(): m for m in opened["rows"]}
    check("the campaign keeps the minimum", (float(campaign.min_trade), opened["minimum_trade"]), (5000.0, 5000.0))
    check("the small book is listed as under it, with its trades",
          (state["small"]["state"], "sell 30 EQ" in state["small"]["note"], await recs("small")), ("under_minimum", True, []))
    managed = (await recs("managed"))[0]
    check("the proposal holds what was previewed", (sum(1 for o in managed.payload["order_set"] if o["side"] == "sell"),
          sum(1 for o in managed.payload["order_set"] if o["side"] == "buy")), (by["managed"]["sells"], by["managed"]["buys"]))
    check("and lists what it left out", (managed.payload["dropped_trades"]["minimum"],
          [(d["side"], d["symbol"]) for d in managed.payload["dropped_trades"]["trades"]], managed.payload["campaign"]["minimum_trade"]),
          (5000.0, [("sell", "DEBT")], 5000.0))
    check("no order under it", [o for o in managed.payload["order_set"] if o["est_value"] < MINIMUM], [])
    await refused("the minimum does not move", mc.prepare(s, firm, pm, model="Core", minimum_trade=100), "does not change")
    await refused("nor in a preview of the open campaign", cr.impact(s, firm, role=pm.role, user_id=pm.id, model="Core",
                  minimum_trade=100), "does not change")
    again = await cr.impact(s, firm, role=pm.role, user_id=pm.id, model="Core")
    check("a preview of an open campaign shows who has a proposal", (again["minimum_trade"], again["counts"]["kept"],
          again["counts"]["under_minimum"]), (5000.0, 6, 1))
    first = trades(managed.payload["order_set"])
    await runtime.run_agent(s, firm=firm, agent_key=AgentKey.DRIFT_REBALANCING, trigger="schedule", require_human=True,
                            subject=Subject("mandate", mandates["managed"].id, "Managed mandate"))
    open_now = await recs("managed", "proposed")
    check("a scheduled run keeps one proposal and the minimum",
          (len(open_now), trades(open_now[0].payload["order_set"]) == first, bool(open_now[0].payload.get("dropped_trades"))),
          (1, True, True))
    await refused("an open window is not closed", cr.prepare_close(s, firm, pm, campaign=str(campaign.id)), "window runs to")

    print("\n=== Decisions, then the window ends ===")
    rec = {k: (await recs(k, "proposed"))[0] for k in ("waiter", "managed", "late", "unpriced", "decliner", "required")}
    for key, who in (("waiter", ann), ("managed", pm), ("late", pm), ("unpriced", pm), ("decliner", bo), ("required", pm)):
        await runtime.decide(s, firm=firm, recommendation=rec[key], action=HumanAction.APPROVE, actor_id=who.id,
                             actor_label=who.email, note=None)
    await runtime.client_response(s, firm=firm, recommendation=rec["decliner"], given=False, channel="simulated", evidence_ref=None,
                                  note="Prefers to wait", actor_label=bo.email)
    await s.flush()

    async def ordered_on(key, days: int):
        moment = datetime.now(timezone.utc) - timedelta(days=days)
        for o in (await s.execute(select(Order).where(Order.recommendation_id == rec[key].id))).scalars().all():
            o.completed_at = moment
        await s.flush()

    for key in ("managed", "unpriced", "required"):
        await ordered_on(key, 3)                       # filled inside the window; `late` is filled today, after it
    campaign.window_end = today - timedelta(days=1)
    await s.flush()
    await budget("late", 100)                          # a budget the campaign's sales have passed, recorded since

    print("\n=== Closing: who may, and the card ===")
    for who in ("ann", "para", "cora", "ops", "lead", "res", "adm", "cli"):
        await refused(f"{who} closes none", cr.close(s, firm, users[who], campaign=str(campaign.id)), "portfolio team")
    await refused("another firm closes none", cr.close(s, other, users["opm"], campaign=str(campaign.id)), "not on this firm")
    await refused("a campaign is named", cr.prepare_close(s, firm, pm), "say which")
    before = await everything()
    shown = await card(pm, "close_model_campaign", {"model": "Core"})
    check("the card writes nothing", changed(before, await everything()), [])
    check("completion by count", shown["Completed within the window"], "3 of 6 proposed, 50.0%")
    check("by assets, saying what is left out",
          ("over 5 mandate(s)" in shown["Completed by assets"], "Unpriced · Unpriced mandate: SYN has no real price"
           in shown["Left out of the figure by assets"]), (True, True))
    check("the residue is named with its reason", ("Prefers to wait" in shown["Decliner · Decliner mandate"],
          "after the window" in shown["Late · Late mandate"], "On hold" in shown["Holding · Holding mandate"]), (True, True, True))

    print("\n=== The report ===")
    messages, orders_n, consents = await count(Message), await count(Order), await count(TradeConsent)
    proposals = await count(Recommendation)
    done = await ex(pm).execute("close_model_campaign", {"model": "Core"})
    report = done["close"]
    check("closed, with nothing placed, sent or decided",
          (done["status"], await count(Order), await count(Message), await count(TradeConsent), await count(Recommendation)),
          ("closed", orders_n, messages, consents, proposals))
    check("on the ledger and the audit log", (await count(LedgerEntry, LedgerEntry.event_type == "model_campaign_closed"),
          await count(AuditEvent, AuditEvent.event_type == "model_campaign.closed")), (1, 1))
    check("completion by count", report["completion"], {"executed": 3, "of": 6, "rate_pct": 50.0})
    rows = {r["client"].lower(): r for r in report["rows"]}
    proposed_priced = ["waiter", "managed", "late", "decliner", "required"]
    of = round(sum(rows[k]["assets"] for k in proposed_priced), 2)
    executed = round(rows["managed"]["assets"] + rows["required"]["assets"], 2)
    check("completion by assets is over priced proposed books",
          (report["by_assets"]["executed"], report["by_assets"]["of"], report["by_assets"]["rate_pct"], report["by_assets"]["mandates"]),
          (executed, of, round(100 * executed / of, 1), 5))
    check("the unpriced one is excluded and says so",
          (rows["unpriced"]["assets"], [(u["client"], u["why"]) for u in report["by_assets"]["unpriced"]]),
          (None, [("Unpriced", "SYN has no real price")]))
    check("drift after execution against tolerance",
          (report["drift"]["executed"], report["drift"]["measured"], report["drift"]["not_assessed"], report["drift"]["within"]),
          (4, 3, 1, 3))
    check("each executed book against the model's band or its IPS",
          (rows["managed"]["drift"]["basis"], rows["managed"]["drift"]["band"], rows["managed"]["drift"]["replaced_held"],
           rows["required"]["drift"]["basis"], rows["unpriced"]["drift"]["assessed"]), ("model", 0.05, 0.0, "ips", False))
    check("scheme gaps are figures beside it", bool(rows["managed"]["drift"]["scheme_gap"]["symbol"]), True)
    gains = {g["taxpayer"]: g for g in report["gains"]}
    check("gains against budgets", (gains["Managed Person"]["verdict"], gains["Late Person"]["verdict"],
          gains["Unpriced Person"]["verdict"]), ("inside", "over", "no_budget"))
    sold = sum(o["est_value"] for o in rec["managed"].payload["order_set"] if o["side"] == "sell")
    check("the campaign's own realised gain, from the book", gains["Managed Person"]["campaign_gain"], round(sold * 0.1, 2))
    check("the exemption is a figure", gains["Managed Person"]["exemption"]["limit"] > 0, True)
    check("and counted", {k: report["gain_totals"][k] for k in ("inside", "over", "no_budget")}, {"inside": 1, "over": 1, "no_budget": 2})
    residue = {r["client"] for r in report["rows"] if r["residue"]}
    check("the residue is everyone who moved late or not at all", residue, {"Waiter", "Late", "Decliner", "Small", "Holding"})
    check("each with a reason", [r["client"] for r in report["rows"] if r["residue"] and not r["reason"]], [])
    check("a book that needed nothing is not residue", rows["matching"]["residue"], False)
    check("the unfinished client has its adviser's task", (bool(rows["waiter"]["task"]), rows["waiter"]["task"]["due"],
          report["residue_totals"]["with_task"], report["residue_totals"]["without_task"]), (True, today.isoformat(), 1, 4))
    check("raised once", await count(Task, Task.source == mc.TASK_SOURCE), 1)
    check("no exemption or harvest is claimed preserved", "preserv" in done["message"].lower(), False)
    check("the conversation names the residue", ("Residue 5" in done["message"], "Left out of the figure by assets" in done["message"]),
          (True, True))

    print("\n=== Frozen ===")
    stored = (await s.execute(select(ModelCampaignClose))).scalar_one()
    kept = copy.deepcopy(stored.report)
    for p in (await s.execute(select(Price).where(Price.firm_id == firm.id))).scalars().all():
        p.close, p.source, p.is_real = 250, "yahoo", True
    mandates["holding"].exit_hold = None
    await budget("late", 900000)
    await runtime.client_response(s, firm=firm, recommendation=rec["waiter"], given=True, channel="simulated", evidence_ref=None,
                                  note=None, actor_label=ann.email)
    await s.flush()
    live = await ex(pm).execute("read_model_campaign", {"campaign_id": str(campaign.id)})
    check("the campaign's live reading moves on", {m["client"]: m["state"] for m in live["rows"]}["Waiter"], "executed")
    check("the report does not", {k: live["close"][k] for k in kept} == kept, True)
    await s.refresh(stored)
    check("nor does the record", stored.report == kept, True)
    await refused("it is closed once", cr.close(s, firm, pm, model="Core"), "was closed on", "frozen")
    await refused("and the card refuses too", ex(pm).preview_change("close_model_campaign", {"model": "Core"}), "frozen")
    check("one close on record", await count(ModelCampaignClose), 1)
    await refused("a closed campaign is not added to", mc.prepare(s, firm, pm, model="Core"), "closed on")

    print("\n=== Reading it ===")
    yours = await ex(bo).execute("read_model_campaign", {"model": "Core"})
    check("an adviser reads their own households, adding up to them alone",
          (yours["close"]["scope"], sorted(r["client"] for r in yours["close"]["rows"]), yours["close"]["completion"],
           sorted(g["taxpayer"] for g in yours["close"]["gains"]), yours["close"]["by_assets"]["mandates"]),
          ("yours", ["Decliner", "Managed", "Unpriced"], {"executed": 2, "of": 3, "rate_pct": 66.7},
           ["Managed Person", "Unpriced Person"], 2))
    through = await route.read(campaign.id, user=users["cora"], firm=firm, session=s)
    check("the route carries the frozen report", (through["close"]["completion"], through["status"]),
          ({"executed": 3, "of": 6, "rate_pct": 50.0}, "closed"))
    listed = await route.overview(user=users["cora"], firm=firm, session=s)
    check("the list says it is closed, without the report", (listed["campaigns"][0]["status"],
          listed["campaigns"][0]["closed_on"], "close" in listed["campaigns"][0]), ("closed", today.isoformat(), False))
    await refused("research reads none of it", ex(res).execute("read_model_campaign", {"model": "Core"}), "")
    await refused("nor a client", ex(users["cli"]).execute("read_model_campaign", {"model": "Core"}), "")

    print("\n=== A superseded campaign closes, and no minimum leaves everything in ===")
    await approve_version([{"symbol": "EQ", "target_weight": 0.5}, {"symbol": "DEBT", "target_weight": 0.5}], "v2027.1")
    opened = await ex(pm).execute("open_model_campaign", {"model": "Core", "window_ends": end.isoformat(), "reason": "Next version."})
    check("no minimum is stored where none is stated",
          (opened["minimum_trade"], (await s.get(ModelCampaign, uuid.UUID(opened["campaign_id"]))).min_trade), (None, None))
    check("no proposal carries a dropped trade", [r.id for k in mandates for r in await recs(k, "proposed")
          if (r.payload or {}).get("dropped_trades") and r.payload["campaign"]["label"] == "v2027.1"], [])
    await approve_version([{"symbol": "EQ2", "target_weight": 0.5}, {"symbol": "DEBT", "target_weight": 0.5}], "v2027.2")
    done = await ex(pm).execute("close_model_campaign", {"campaign_id": opened["campaign_id"]})
    check("closed as superseded, with nothing executed", (done["close"]["closed_as"], done["close"]["completion"]["executed"],
          done["close"]["drift"]["measured"], done["close"]["gains"]), ("superseded", 0, 0, []))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
