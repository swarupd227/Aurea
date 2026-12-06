"""Prove India's construction scoreboard (B-448, L200-3 India section 9): the metric catalogue with numerators,
denominators and names.

  - each metric equals a hand count of a seeded book;
  - an empty denominator reads not assessed and says what is missing, never a zero or a pass;
  - an adviser reads their own households, other roles the firm, and a metric a role may not read is left out;
  - nothing is folded into a pass: an accepted breach is outside, an excepted regular holding is not direct, a budget with
    a sale nobody could work out is not within, a synthetic price measures nothing;
  - age runs from the first observation, which the worker alone writes;
  - a regular-plan exception is recorded behind a Confirm card, once, and edits nothing; a client holds no tool;
  - the page is in Insights, opens beside the conversation, and the demonstration backfill records the first sightings.

Runs against throwaway SQLite databases.

    python -m tests.verify_construction_scoreboard
"""
from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import construction_scoreboard as cs
from app.aurea_core import firm_time, pre_advice
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, OPEN_VIEWS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.follow_ups import FOLLOWS
from app.models.consent import TradeConsent
from app.models.construction_scoreboard import BandObservation, PlanException
from app.models.enums import UserRole as R
from app.models.governance import AgentRun, LedgerEntry, Recommendation
from app.models.graph import Account, Household, Mandate, Person, RelationshipEdge
from app.models.identity import User
from app.models.portfolio import (Holding, Instrument, InvestmentPolicy, IpsException, ModelPortfolio, Price, TargetAllocation,
                                  Transaction)
from app.models.program_selection import ProgramOption, ProgramSelection
from app.models.scheme_facts import SchemeFact
from app.models.shelf import ProductDecision
from app.models.tenant import Firm
from app.models.trading import Order

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
KEYS = ("read_construction_scoreboard", "record_plan_exception")
EIGHT = ["model_coverage", "consent_execution", "drift_compliance", "direct_plan_share", "gain_budget", "exit_load", "program_files",
         "research_currency"]
SHELF = ["wrapper_coverage", "tier_exposure", "legacy_workdown", "eligibility_logged", "review_by_tier"]     # B-550
THIRTEEN = EIGHT + SHELF
LABELS = ["Model coverage", "Consent-to-execution rate", "Drift compliance", "Direct-plan share", "Realised-gain budget usage",
          "Exit-load leakage", "Program-suitability files", "Research currency", "Wrapper-comparison coverage", "Tier exposure",
          "Legacy-product workdown", "Eligibility checks logged", "Review currency by tier"]


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, cs.ScoreboardError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:170]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def by_key(result: dict) -> dict:
    return {m["key"]: m for m in result["metrics"]}


def sides(m: dict):
    return (m["numerator"]["value"], m["denominator"]["value"], m["rate_pct"]) if m["assessed"] else None


def catalogue() -> None:
    print("\n=== The tools, who holds them, and where it opens ===")
    read, record = TOOLS["read_construction_scoreboard"], TOOLS["record_plan_exception"]
    check("reading changes nothing", read.change_state, ToolChangeState.NO)
    check("recording stops for a Confirm", record.change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
    check("read by those who advise, build or supervise", read.roles_required,
          {R.ADVISER, R.PARAPLANNER, R.PORTFOLIO_TEAM, R.RESEARCH_CIO, R.COMPLIANCE, R.BRANCH_LEADER})
    check("recorded by an adviser or paraplanner", record.roles_required, {R.ADVISER, R.PARAPLANNER})
    check("a client holds neither", [k for k in KEYS if k in CLIENT_TOOLS or k in tools_for_role(R.CLIENT)], [])
    check("the catalogue is the document's, in its order", [(s.key, s.label) for s in cs.METRICS], list(zip(THIRTEEN, LABELS)))
    check("research reads no client advice, consent, tax or selection file",
          [s.key for s in cs.METRICS if R.RESEARCH_CIO in s.readers],
          ["model_coverage", "direct_plan_share", "research_currency", "tier_exposure", "legacy_workdown", "review_by_tier"])
    for key, tool in (("consent_execution", "read_licences"), ("drift_compliance", "read_ips_monitoring"), ("gain_budget", "read_gain_budget"),
                      ("program_files", "read_program_selection")):
        spec = next(s for s in cs.METRICS if s.key == key)
        wider = {r for r in spec.readers - {R.ADMIN} if r not in TOOLS[tool].roles_required}
        check(f"{key} is read by nobody {tool} refuses", wider, set())
    check("open_view opens it for its readers", OPEN_VIEWS.get("construction"),
          ("/studio/construction", "Construction scoreboard", set(read.roles_required)))
    check("the conversation offers next steps", [k for k in KEYS if k not in FOLLOWS], [])
    route = (ROOT / "backend" / "app" / "api" / "construction_scoreboard.py").read_text(encoding="utf-8")
    check("the route admits no client and no operations",
          [w for w in ("CLIENT", "OPERATIONS") if w in route.split("ReaderDep =", 1)[1].split("\n\n", 1)[0]], [])
    check("the route only reads", [w for w in ("router.post", "router.put", "router.delete") if w in route], [])
    check("the client's own view reads none of it",
          "construction_scoreboard" in (ROOT / "backend" / "app" / "aurea_core" / "client_view.py").read_text(encoding="utf-8"), False)
    worker = (ROOT / "backend" / "app" / "atlas" / "worker.py").read_text(encoding="utf-8")
    check("the worker records the sightings", ("construction_scoreboard.observe" in worker, 'id="band_observation"' in worker), (True, True))

    front = ROOT / "frontend"
    read_ = lambda p: (front / p).read_text(encoding="utf-8")  # noqa: E731
    renderer, panes = read_("app/workspace/components/artifacts/ArtifactRenderer.tsx"), read_("lib/paneViews.ts")
    check("each tool draws a card and opens the view", [k for k in KEYS if f'case "{k}":' not in renderer or f'case "{k}":' not in panes], [])
    nav = read_("lib/nav.ts")
    check("the page is in the Insights section", '"/studio/construction"' in nav.split('key: "insights"', 1)[1].split("] }", 1)[0], True)
    line = next(l for l in nav.splitlines() if 'href: "/studio/construction"' in l)
    check("its menu entry is India's", 'market: "IN"' in line, True)
    check("the pane and the page show one view", ("ConstructionScoreboardView" in read_("app/workspace/components/WorkPane.tsx"),
          "ConstructionScoreboardView" in read_("app/(app)/studio/construction/page.tsx")), (True, True))
    card = read_("app/workspace/components/artifacts/ConstructionScoreboardCard.tsx")
    check("the card shows numerators, denominators, names and what is missing", [w for w in (
        "construction-card", "construction-numerator", "construction-denominator", "construction-names", "construction-missing",
        "construction-not-assessed") if w not in card], [])


class Book:
    """A small Indian firm, seeded so every figure can be counted by hand."""

    def __init__(self, s, firm, today):
        self.s, self.firm, self.today = s, firm, today

    def user(self, name, role, firm=None):
        u = User(id=uuid.uuid4(), firm_id=(firm or self.firm).id, email=f"{uuid.uuid4().hex}@x.test", full_name=name, role=role,
                 hashed_password="x", is_active=True)
        self.s.add(u)
        return u

    def product(self, symbol, asset_class, *, real=True, **tags):
        i = Instrument(id=uuid.uuid4(), firm_id=self.firm.id, symbol=symbol, name=f"Invented {symbol}", asset_class=asset_class,
                       currency="INR", values_tags=tags)
        self.s.add(i)
        self.s.add(Price(firm_id=self.firm.id, instrument_id=i.id, as_of=self.today, close=100, currency="INR",
                         source="amfi" if real else "synthetic", is_real=real))
        return i

    async def home(self, name, adviser=None, left=False):
        h = Household(id=uuid.uuid4(), firm_id=self.firm.id, name=name, left_on=self.today - timedelta(days=3) if left else None)
        self.s.add(h)
        await self.s.flush()
        p = Person(id=uuid.uuid4(), firm_id=self.firm.id, household_id=h.id, full_name=f"{name} Holder")
        self.s.add(p)
        if adviser is not None:
            self.s.add(RelationshipEdge(firm_id=self.firm.id, kind="adviser", from_type="user", from_id=adviser.id, to_type="household",
                                        to_id=h.id))
        await self.s.flush()
        return h, p

    async def mandate(self, person, name, holdings, *, track="investment_adviser", model=None, budget=None):
        constraints = {"service_track": track} | ({"cgt_budget": budget} if budget is not None else {})
        m = Mandate(id=uuid.uuid4(), firm_id=self.firm.id, person_id=person.id, name=name, mandate_type="advisory", suitability={},
                    constraints=constraints, model_portfolio_id=model.id if model else None)
        self.s.add(m)
        await self.s.flush()
        a = Account(id=uuid.uuid4(), firm_id=self.firm.id, mandate_id=m.id, name=f"{name} account", currency="INR", cash_balance=0)
        self.s.add(a)
        await self.s.flush()
        rows = {}
        for instrument, value in holdings:
            row = Holding(firm_id=self.firm.id, account_id=a.id, instrument_id=instrument.id, quantity=value / 100, market_value=value,
                          cost_basis=value)
            self.s.add(row)
            rows[instrument.symbol] = row
        await self.s.flush()
        return m, a, rows

    def sale(self, account, instrument, *, price, cost, held_days, lots=True):
        quantity = 100
        lineage = {"lots": [{"quantity": quantity, "cost": cost, "acquired_on": (self.today - timedelta(days=held_days)).isoformat()}]}
        self.s.add(Transaction(firm_id=self.firm.id, account_id=account.id, instrument_id=instrument.id, txn_type="sell", quantity=quantity,
                               price=price, amount=price * quantity, trade_date=self.today, lineage=lineage if lots else {}))

    async def proposal(self, mandate, account, instrument, *, title, status, consent, filled=None, minutes=0, days=0, note=None):
        run = AgentRun(id=uuid.uuid4(), firm_id=self.firm.id, agent_key="drift_rebalancing", status="awaiting_approval", tier="tier_2",
                       trigger="manual", context={})
        self.s.add(run)
        await self.s.flush()
        noon = datetime.combine(self.today, time(6, 0), tzinfo=timezone.utc)
        asked = noon - timedelta(days=days) + timedelta(minutes=minutes)
        line = {"side": "buy", "symbol": instrument.symbol, "instrument_id": str(instrument.id), "account_id": str(account.id),
                "quantity": 10, "est_value": 1000}
        rec = Recommendation(id=uuid.uuid4(), firm_id=self.firm.id, run_id=run.id, agent_key="drift_rebalancing", tier="tier_2",
                             status=status, title=title, summary="s", rationale="r", confidence=0.9, priority=1, payload={}, evidence={},
                             citations=[], subject_type="mandate", subject_id=mandate.id, decision_note=note, created_at=asked)
        self.s.add(rec)
        await self.s.flush()
        if consent is not None:
            self.s.add(TradeConsent(firm_id=self.firm.id, recommendation_id=rec.id, mandate_id=mandate.id, licence="investment_adviser",
                                    status=consent, orders=[line], order_digest="x", requested_by="adviser", created_at=asked,
                                    recorded_at=None if consent == "awaiting" else asked + timedelta(days=days)))
        if filled is not None:
            self.s.add(Order(firm_id=self.firm.id, account_id=account.id, instrument_id=instrument.id, mandate_id=mandate.id,
                             recommendation_id=rec.id, side="buy", quantity=10, filled_quantity=filled,
                             status="filled" if filled >= 10 else "partially_filled" if filled else "rejected",
                             settlement_status="settled" if filled >= 10 else "unsettled"))      # on the book (B-463)
        await self.s.flush()
        return rec


async def db_checks() -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await scenario(s)
    finally:
        await db.dispose()


async def scenario(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="Oak", slug="oak-in", base_currency="INR", jurisdiction="IN",
                settings={"licences": ["investment_adviser", "pms_discretionary"]})
    bare = Firm(id=uuid.uuid4(), name="Bare", slug="bare-in", base_currency="INR", jurisdiction="IN", settings={})
    us = Firm(id=uuid.uuid4(), name="US", slug="us-c", base_currency="USD", jurisdiction="US", settings={})
    s.add_all([firm, bare, us])
    await s.flush()
    today = firm_time.today(firm)
    b = Book(s, firm, today)
    ann, bo, pat = b.user("Ann Adviser", R.ADVISER), b.user("Bo Adviser", R.ADVISER), b.user("Pat Para", R.PARAPLANNER)
    cora, rita, pm = b.user("Cora Compliance", R.COMPLIANCE), b.user("Rita Research", R.RESEARCH_CIO), b.user("Pia Manager", R.PORTFOLIO_TEAM)
    bran, opal, cleo = b.user("Bran Branch", R.BRANCH_LEADER), b.user("Opal Ops", R.OPERATIONS), b.user("Cleo Client", R.CLIENT)
    nina, uma = b.user("Nina Adviser", R.ADVISER, bare), b.user("Uma Adviser", R.ADVISER, us)
    await s.flush()

    def ex(u, firm_id=None):
        return ToolExecutors(s, u.id, u.role, firm_id or u.firm_id)

    async def read(u, f=None):
        return await cs.view(s, f or firm, role=u.role, user_id=u.id)

    print("\n=== An empty book: nothing is a zero or a pass ===")
    empty = await cs.view(s, bare, role=R.ADVISER, user_id=nina.id)
    check("all thirteen are listed", [m["key"] for m in empty["metrics"]], THIRTEEN)
    check("none is assessed", [m["key"] for m in empty["metrics"] if m["assessed"]], [])
    check("each says not assessed and what is missing",
          [m["key"] for m in empty["metrics"] if m["count"] != "not assessed" or not m["missing"]], [])
    check("with no figure behind any of them",
          [m["key"] for m in empty["metrics"] if (m["numerator"], m["denominator"], m["rate_pct"]) != (None, None, None)], [])
    check("no licence on file is said", "No licence on file" in by_key(empty)["direct_plan_share"]["missing"][0], True)
    check("a US firm is not read", (await cs.view(s, us, role=R.ADVISER, user_id=uma.id))["applies"], False)
    await refused("operations does not read it", cs.view(s, firm, role=R.OPERATIONS, user_id=opal.id), "read by")
    await refused("nor does a client", cs.view(s, firm, role=R.CLIENT, user_id=cleo.id), "read by")

    # ── The book ────────────────────────────────────────────────────────────
    direct = b.product("DIR", "equity", fund_plan="direct", amfi_code="900001")
    regular = b.product("REG", "fixed_income", fund_plan="regular", amfi_code="900002")
    noplan = b.product("NOPLAN", "equity", amfi_code="900003")
    share = b.product("SHARE", "equity")
    stale = b.product("STALE", "fixed_income", real=False, fund_plan="regular", amfi_code="900004")
    unheld = b.product("UNHELD", "equity")
    model = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name="Half and half", drift_band=0.05)
    s.add(model)
    for cls in ("equity", "fixed_income"):
        s.add(TargetAllocation(firm_id=firm.id, model_id=model.id, asset_class=cls, target_weight=0.5))
    await s.flush()

    alpha, alpha_p = await b.home("Alpha", ann)
    beta, beta_p = await b.home("Beta", bo)
    gamma, gamma_p = await b.home("Gamma")
    delta, delta_p = await b.home("Delta")
    epsilon, epsilon_p = await b.home("Epsilon")
    gone, gone_p = await b.home("Gone", ann, left=True)
    a_ia, a_acc, a_rows = await b.mandate(alpha_p, "Alpha advised", [(direct, 600000), (regular, 300000), (share, 100000)], model=model,
                                          budget=150000)
    a_pms, _, _ = await b.mandate(alpha_p, "Alpha PMS", [(regular, 999999)], track="pms_discretionary")
    b_ia, b_acc, _ = await b.mandate(beta_p, "Beta advised", [(direct, 100000), (regular, 400000), (noplan, 50000), (stale, 70000)],
                                     model=model, budget=100000)
    g_m, g_acc, _ = await b.mandate(gamma_p, "Gamma managed", [(direct, 500000), (regular, 500000)], track="pms_discretionary", model=model)
    d_m, d_acc, d_rows = await b.mandate(delta_p, "Delta managed", [(direct, 800000), (regular, 200000)], track="pms_discretionary",
                                         model=model)
    e_m, _, _ = await b.mandate(epsilon_p, "Epsilon managed", [(share, 100000)], track="pms_discretionary")
    await b.mandate(gone_p, "Gone advised", [(regular, 1000000)], model=model, budget=1)

    ips = InvestmentPolicy(id=uuid.uuid4(), firm_id=firm.id, mandate_id=d_m.id, version=1, accepted_on=today - timedelta(days=100),
                           targets={"equity": 0.6, "fixed_income": 0.4}, drift_band=0.05, restricted=[], profile={},
                           document="Signed IPS", recorded_by="a", recorded_by_role="adviser")
    s.add(ips)
    await s.flush()
    for term in ("allocation:equity", "allocation:fixed_income"):
        s.add(IpsException(firm_id=firm.id, mandate_id=d_m.id, policy_id=ips.id, term=term, excess=0.15, until=today + timedelta(days=30),
                           reason="Waiting for the year end", accepted_by="ann@x.test"))

    # Consents: one filled, one awaiting (9 days), one declined, one given and part filled, one withdrawn, one of Beta's awaiting.
    await b.proposal(a_ia, a_acc, direct, title="Filled", status="executed", consent="given", filled=10, days=20)
    await b.proposal(a_ia, a_acc, direct, title="Declined", status="dismissed", consent="declined", days=15)
    await b.proposal(a_ia, a_acc, direct, title="Part filled", status="approved", consent="given", filled=4, days=12)
    await b.proposal(a_ia, a_acc, direct, title="Rolled back", status="rolled_back", consent="awaiting", days=11)
    await b.proposal(a_ia, a_acc, direct, title="Awaiting Alpha", status="approved", consent="awaiting", days=9)
    await b.proposal(b_ia, b_acc, direct, title="Awaiting Beta", status="approved", consent="awaiting", days=3)

    b.sale(a_acc, share, price=5000, cost=300000, held_days=500)                 # long-term gain 2,00,000
    b.sale(b_acc, share, price=1200, cost=100000, held_days=30)                  # short-term gain 20,000
    _, d2_acc, _ = await b.mandate(delta_p, "Delta second", [], track="pms_discretionary", model=model, budget=50000)
    b.sale(d2_acc, share, price=900, cost=0, held_days=30, lots=False)           # no lots: not assessed

    def selection(home, statuses, gates=None):
        row = ProgramSelection(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, version=1, decided_on=today - timedelta(days=30),
                               document="File note", assets={}, gates=gates or {}, recorded_by="a", recorded_by_role="adviser")
        s.add(row)
        for n, (program, status) in enumerate(statuses):
            s.add(ProgramOption(firm_id=firm.id, selection_id=row.id, position=n, program=program, status=status, reason="Reason on file"))

    selection(alpha, [("mf_model", "chosen"), ("pms", "declined")], {"pms": {"state": "open"}})     # a gate crossed since
    selection(beta, [("mf_model", "chosen"), ("pms", "deferred")])
    selection(gamma, [("mf_model", "chosen"), ("pms", "shortlisted")])

    def decide(i, ago, status="approved", next_in=None):
        s.add(ProductDecision(firm_id=firm.id, instrument_id=i.id, status=status, rationale="Team view", document="Paper on file",
                              reviewed_on=today - timedelta(days=ago),
                              next_review_on=None if next_in is None else today + timedelta(days=next_in),
                              decided_by="r", decided_by_role="research_cio"))

    decide(direct, 10, next_in=30)
    decide(regular, 200, next_in=100)
    decide(regular, 100, status="watch", next_in=50)
    decide(regular, 20, status="watch", next_in=-1)
    decide(noplan, 10)
    decide(stale, 60, next_in=-5)
    decide(unheld, 40, status="watch", next_in=10)
    s.add(SchemeFact(firm_id=firm.id, instrument_id=direct.id, as_of=today - timedelta(days=15), document="Factsheet on file",
                     exit_load=[], recorded_by="r", recorded_by_role="research_cio"))
    await s.flush()

    everyone = await read(cora)
    m = by_key(everyone)

    print("\n=== Scope and entitlement ===")
    check("compliance reads the firm's five households, not the one that left", (everyone["scope"], everyone["households"]), ("firm", 5))
    check("and all thirteen", ([x["key"] for x in everyone["metrics"]], everyone["left_out"]), (THIRTEEN, []))
    check("a measure links only to a page the reader's menu has",
          (m["gain_budget"]["view"], by_key(await read(ann))["gain_budget"]["view"], m["drift_compliance"]["view"]),
          (None, "/studio/tax", "/studio/ips"))
    for who in (pat, pm, bran):
        got = await read(who)
        check(f"{who.full_name} reads the firm's thirteen", (got["scope"], len(got["metrics"])), ("firm", 13))
    seen = await read(rita)
    check("research reads six", [x["key"] for x in seen["metrics"]],
          ["model_coverage", "direct_plan_share", "research_currency", "tier_exposure", "legacy_workdown", "review_by_tier"])
    check("and is told which seven it does not", seen["left_out"],
          ["Consent-to-execution rate", "Drift compliance", "Realised-gain budget usage", "Exit-load leakage", "Program-suitability files",
           "Wrapper-comparison coverage", "Eligibility checks logged"])

    print("\n=== 1. Model coverage is worked from approved versions, and names what is outside (B-431, B-455) ===")
    mc = m["model_coverage"]
    check("no model is approved, so none of the priced book is inside", sides(mc), (0, 4099999, 0.0))
    d = mc["data"]
    check("mandates with and without a model", (d["mandates"], d["with_model"], d["without_model"]), (7, 5, 2))
    check("what is outside is named, the largest first, then what has no real price",
          [(r[1], r[3]) for r in mc["rows"]],
          [("Alpha advised", "Model not governed"), ("Delta managed", "Model not governed"), ("Gamma managed", "Model not governed"),
           ("Alpha PMS", "No model"), ("Epsilon managed", "No model"), ("Delta second", "Model not governed"),
           ("Beta advised", "No real price")])
    check("a mandate on a synthetic price is left out of both sides and said",
          (d["unpriced"], mc["rows"][-1][4], "synthetic price" in mc["missing"][0]), (1, "not assessed", True))
    check("an adviser's coverage is their own households'", sides(by_key(await read(ann))["model_coverage"]), (0, 1999999, 0.0))

    print("\n=== 2. Consent-to-execution ===")
    c = m["consent_execution"]
    check("one of five filled; the withdrawn one is left out", sides(c), (1, 5, 20.0))
    check("each state counted", {k: c["data"][k] for k in cs.CONSENT_STATES},
          {"awaiting": 2, "not_executed": 1, "declined": 1, "withdrawn": 1, "executed": 1})
    check("non-responders by name, the longest waiting first",
          [(r[0], r[1], r[4]) for r in c["rows"][:2]], [("Alpha", "Awaiting Alpha", "9 d"), ("Beta", "Awaiting Beta", "3 d")])
    check("with their adviser", [r[5] for r in c["rows"][:2]], ["Ann Adviser", "Bo Adviser"])
    check("with no campaign on record, no window is said", any("No model-change campaign is on record" in x for x in c["missing"]), True)

    print("\n=== 3. Drift compliance, before any observation ===")
    dr = m["drift_compliance"]
    check("one of three measured is inside", sides(dr), (1, 3, 33.3))
    check("outside, accepted, not assessed and inside",
          {k: dr["data"][k] for k in cs.BAND_STATES}, {"outside": 1, "accepted": 1, "not_assessed": 4, "inside": 1})
    items = {i["mandate"]: i for i in dr["data"]["items"]}
    check("an accepted breach is not inside", items["Delta managed"]["state"], "accepted")
    check("a synthetic price measures nothing", (items["Beta advised"]["state"], items["Beta advised"]["why_not"]),
          ("not_assessed", "a holding has no real price"))
    check("no IPS and no model is said", items["Epsilon managed"]["why_not"], "no IPS and no model")
    check("the classes outside, with their weights",
          [(t["asset_class"], t["weight"]) for t in items["Alpha advised"]["terms"]], [("equity", 0.7), ("fixed_income", 0.3)])
    row = next(r for r in dr["rows"] if r[1] == "Alpha advised")
    check("age is not invented before the first sighting", row[5], "not yet observed; not yet observed")
    check("reading writes nothing", (await s.execute(select(func.count()).select_from(BandObservation))).scalar_one(), 0)

    print("\n=== The worker's sightings ===")
    first = await cs.observe(s, firm)
    check("one sighting for each class outside", (first["opened"], first["closed"]), (4, 0))
    again = await cs.observe(s, firm)
    check("a second pass the same day opens nothing", (again["opened"], again["seen"], again["closed"]), (0, 4, 0))
    check("a firm outside India is not observed", (await cs.observe(s, us))["applies"], False)
    quoted = (await s.execute(select(Price).where(Price.instrument_id == stale.id))).scalar_one()
    quoted.source = "declared_valuation"
    await s.flush()
    check("a valuation a person recorded measures it",
          next(i for i in by_key(await read(cora))["drift_compliance"]["data"]["items"] if i["mandate"] == "Beta advised")["state"] != "not_assessed", True)
    quoted.source = "synthetic"
    await s.delete(quoted)
    await s.flush()
    check("and no price at all does not",
          next(i for i in by_key(await read(cora))["drift_compliance"]["data"]["items"] if i["mandate"] == "Beta advised")["why_not"],
          "a holding has no real price")
    s.add(Price(firm_id=firm.id, instrument_id=stale.id, as_of=today, close=100, currency="INR", source="synthetic", is_real=False))
    await s.flush()
    for seen_row in (await s.execute(select(BandObservation))).scalars().all():
        seen_row.first_seen = today - timedelta(days=10)
    await s.flush()
    dr = by_key(await read(cora))["drift_compliance"]
    row = next(r for r in dr["rows"] if r[1] == "Alpha advised")
    since = (today - timedelta(days=10)).isoformat()
    check("aged from the first observation", row[5], f"10 d, since {since}; 10 d, since {since}")
    check("the reason on file: the consent still awaited", row[6], "Rebalance approved, waiting for the client's consent")
    row = next(r for r in dr["rows"] if r[1] == "Delta managed")
    check("an accepted breach carries who accepted it and why", ("ann@x.test" in row[6], "Waiting for the year end" in row[6]), (True, True))
    await b.proposal(d_m, d_acc, direct, title="Delta rebalance", status="dismissed", consent=None, note="Client is travelling")
    row = next(r for r in by_key(await read(cora))["drift_compliance"]["rows"] if r[1] == "Delta managed")
    check("a dismissal since it was seen outside is shown", "Rebalance dismissed: Client is travelling" in row[6], True)

    price = (await s.execute(select(Price).where(Price.instrument_id == direct.id))).scalar_one()
    price.is_real = False
    await s.flush()
    held = await cs.observe(s, firm)
    check("a mandate that cannot be measured today keeps its sightings", (held["closed"], held["opened"]), (0, 0))
    price.is_real = True
    a_rows["DIR"].market_value, a_rows["REG"].market_value = 400000, 500000
    await s.flush()
    back = await cs.observe(s, firm)
    check("back inside closes them", (back["closed"], back["seen"]), (2, 2))
    a_rows["DIR"].market_value, a_rows["REG"].market_value = 600000, 300000
    await s.flush()
    anew = await cs.observe(s, firm)
    check("a new breach is a new sighting, aged from today", anew["opened"], 2)
    row = next(r for r in by_key(await read(cora))["drift_compliance"]["rows"] if r[1] == "Alpha advised")
    check("  and reads so", row[5], f"0 d, since {today.isoformat()}; 0 d, since {today.isoformat()}")

    print("\n=== 4. Direct-plan share ===")
    dp = by_key(await read(cora))["direct_plan_share"]
    check("direct of recorded and valued, on adviser mandates only", sides(dp), (700000, 1400000, 50.0))
    check("each pot by hand", dp["data"]["values"],
          {"regular": 700000, "excepted": 0, "not_recorded": 50000, "not_valued": 0, "direct": 700000})
    check("holdings counted", dp["data"]["counts"], {"regular": 2, "excepted": 0, "not_recorded": 1, "not_valued": 1, "direct": 2})
    check("the regular holdings by name", [(r[0], r[2]) for r in dp["rows"][:2]], [("Beta", "REG"), ("Alpha", "REG")])
    check("an equity share is not a fund", any(r[2] == "SHARE" for r in dp["rows"]), False)

    print("\n=== 5. Gain budgets, each taxpayer alone ===")
    gb = by_key(await read(cora))["gain_budget"]
    check("one of three with a budget is within", sides(gb), (1, 3, 33.3))
    check("over, not assessed, within and none", {k: gb["data"][k] for k in cs.GAIN_STATES},
          {"over": 1, "unassessed": 1, "within": 1, "none": 2})
    people = {t["client"]: t for t in gb["data"]["taxpayers"]}
    check("Alpha is over by hand", (people["Alpha"]["used"], people["Alpha"]["left"], people["Alpha"]["exemption_used"]),
          (200000, -50000, 125000))
    check("Beta is within", (people["Beta"]["used"], people["Beta"]["left"], people["Beta"]["exemption_used"]), (20000, 80000, 0))
    check("a sale nobody could work out is not within", (people["Delta"]["state"], people["Delta"]["not_assessed"]), ("unassessed", 1))
    check("exemption harvested per client", (gb["data"]["exemption_full"], gb["data"]["exemption_none"]), (1, 4))
    check("the gains are never netted between taxpayers", "used" in gb["numerator"]["label"].lower(), False)

    print("\n=== 6. Exit-load leakage ===")
    el = m["exit_load"]
    check("not assessed with no redemption on the book", (el["assessed"], el["missing"][0], el["data"]["redemptions"]),
          (False, "No mutual fund redemption is on the book", 0))
    check("terms on file counted over held schemes", (el["data"]["held_schemes"], el["data"]["terms_recorded"]), (4, 1))
    check("and the terms on file are a chip beside it", el["chips"], ["Exit load terms on file for 1 of 4 held scheme(s)"])

    print("\n=== 7. Program-suitability files ===")
    pf = m["program_files"]
    check("one of five households is current with a rejection", sides(pf), (1, 5, 20.0))
    check("each state", {k: pf["data"][k] for k in cs.FILE_STATES}, {"refresh": 1, "none": 2, "no_rejection": 1, "current": 1})
    states = {i["client"]: i["state"] for i in pf["data"]["items"]}
    check("by name", states, {"Alpha": "refresh", "Beta": "current", "Gamma": "no_rejection", "Delta": "none", "Epsilon": "none"})
    check("the rejection is named", next(r for r in pf["rows"] if r[0] == "Beta")[3], "Portfolio Management Service deferred")

    print("\n=== 8. Research currency ===")
    rc = m["research_currency"]
    check("one of five held products is in date", sides(rc), (1, 5, 20.0))
    check("each state", {k: rc["data"][k] for k in cs.REVIEW_STATES},
          {"past_due": 2, "never": 1, "no_date": 1, "current": 1, "not_held": 1})
    products = {i["symbol"]: i for i in rc["data"]["items"]}
    check("past due by days", (products["REG"]["days_past"], products["STALE"]["days_past"]), (1, 5))
    check("watch aged from the first decision of the run", products["REG"]["watch_days"], 100)
    check("the count says past due", rc["count"], "1 of 5 in date; 2 past due")
    check("scheme facts carry their date, and none reads past due for it",
          (products["DIR"]["facts_as_of"], products["NOPLAN"]["facts_as_of"]), ((today - timedelta(days=15)).isoformat(), None))
    check("with no research file, no trigger is counted and that is said",
          (rc["data"]["triggers"]["raised"], any("No watch trigger has been raised" in x for x in rc["missing"]),
           any("have no research file" in x for x in rc["missing"])), (0, True, True))

    print("\n=== An adviser reads their own households ===")
    mine, his = by_key(await read(ann)), by_key(await read(bo))
    check("Ann's scope", ((await read(ann))["scope"], (await read(ann))["households"]), ("yours", 1))
    check("consents", (sides(mine["consent_execution"]), sides(his["consent_execution"])), ((1, 4, 25.0), (0, 1, 0.0)))
    check("drift", (sides(mine["drift_compliance"]), sides(his["drift_compliance"])), ((0, 1, 0.0), None))
    check("direct share", (sides(mine["direct_plan_share"]), sides(his["direct_plan_share"])),
          ((600000, 900000, 66.7), (100000, 500000, 20.0)))
    check("gain budgets", (sides(mine["gain_budget"]), sides(his["gain_budget"])), ((0, 1, 0.0), (1, 1, 100.0)))
    check("program files", (sides(mine["program_files"]), sides(his["program_files"])), ((0, 1, 0.0), (1, 1, 100.0)))
    check("research on what their clients hold", (sides(mine["research_currency"]), mine["research_currency"]["data"]["not_held"]),
          ((1, 3, 33.3), 0))
    other = [name for name in ("Beta", "Gamma", "Delta", "Epsilon") if name in str(mine)]
    check("no other household is named to Ann", other, [])
    nobody = b.user("Una Assigned", R.ADVISER)
    await s.flush()
    alone = await read(nobody)
    check("an adviser with no households reads nothing assessed but research of nothing",
          (alone["households"], alone["assessed"]), (0, 0))

    print("\n=== A regular-plan exception ===")
    terms = {"mandate_id": str(b_ia.id), "symbol": "REG", "reason": "Exit load runs until March, then switch",
             "document": "Signed note of 2 November"}
    real_gate = pre_advice.household_refusal
    await refused("the pre-advice gate applies", ex(bo).preview_change("record_plan_exception", terms), "")

    async def met(*_a, **_k):
        return None

    pre_advice.household_refusal = met
    try:
        for who in (cora, rita, pm, bran, opal, cleo):
            await refused(f"{who.full_name} records none", ex(who).execute("record_plan_exception", terms), "adviser or paraplanner")
        await refused("another adviser's household", ex(ann).preview_change("record_plan_exception", terms), "not one of your households")
        await refused("a direct plan", ex(bo).preview_change("record_plan_exception", {**terms, "symbol": "DIR"}), "direct plan")
        await refused("a plan nobody recorded", ex(bo).preview_change("record_plan_exception", {**terms, "symbol": "NOPLAN"}), "regular plan")
        await refused("a holding the mandate does not hold",
                      ex(ann).preview_change("record_plan_exception", {**terms, "mandate_id": str(a_ia.id), "symbol": "STALE"}), "holds nothing")
        await refused("a mandate on another track",
                      ex(ann).preview_change("record_plan_exception", {**terms, "mandate_id": str(a_pms.id)}), "investment adviser")
        await refused("no reason", ex(bo).preview_change("record_plan_exception", {**terms, "reason": ""}), "why")
        await refused("no document", ex(bo).preview_change("record_plan_exception", {**terms, "document": ""}), "document")
        await refused("a made-up mandate", ex(bo).preview_change("record_plan_exception", {**terms, "mandate_id": "x"}), "from read_")
        await refused("another firm's mandate", ex(nina).preview_change("record_plan_exception", terms), "")
        card = await ex(bo).preview_change("record_plan_exception", terms)
        named = {r["label"]: r["value"] for r in card["rows"]}
        check("the card names the client, holding, reason and document",
              (named["Client"], named["Holding"].startswith("REG"), named["Reason"], named["Document"]),
              ("Beta", True, terms["reason"], terms["document"]))
        check("and writes nothing", (await s.execute(select(func.count()).select_from(PlanException))).scalar_one(), 0)
        done = await ex(bo).execute("record_plan_exception", terms)
        check("recorded once", (await s.execute(select(func.count()).select_from(PlanException))).scalar_one(), 1)
        check("the answer shows the direct-plan share alone", [x["key"] for x in done["metrics"]], ["direct_plan_share"])
        await refused("the same words again", ex(bo).execute("record_plan_exception", terms), "already on file")
        await ex(pat).execute("record_plan_exception", {**terms, "reason": "Client declined the switch for now"})
    finally:
        pre_advice.household_refusal = real_gate
    rows = (await s.execute(select(PlanException).order_by(PlanException.seq))).scalars().all()
    check("a later one is added and the first stays", [(r.seq, r.reason[:6]) for r in rows], [(1, "Exit l"), (2, "Client")])
    check("on the ledger", (await s.execute(select(func.count()).select_from(LedgerEntry).where(
        LedgerEntry.event_type == "plan_exception_recorded"))).scalar_one(), 2)
    dp = by_key(await read(cora))["direct_plan_share"]
    check("the excepted holding is still not direct", sides(dp), (700000, 1400000, 50.0))
    check("and is shown apart", (dp["data"]["values"]["excepted"], dp["data"]["values"]["regular"]), (400000, 300000))
    row = next(r for r in dp["rows"] if r[0] == "Beta" and r[2] == "REG")
    check("with the reason that stands", (row[3], "Client declined the switch" in row[5]), ("Regular, exception on file", True))
    check("nothing was ordered or changed", ((await s.execute(select(func.count()).select_from(Order).where(Order.recommendation_id.is_(None))))
          .scalar_one(), (regular.values_tags or {}).get("fund_plan")), (0, "regular"))

    print("\n=== In the conversation ===")
    answer = await ex(cora).execute("read_construction_scoreboard", {})
    check("it says each measure", [label for label in LABELS if label not in answer["message"]], [])
    check("and not assessed with what is missing", "Exit-load leakage: not assessed. Missing:" in answer["message"], True)
    check("figures with their rate", "Direct-plan share: " in answer["message"] and "(50%)" in answer["message"], True)
    await refused("a client reads nothing", ex(cleo).execute("read_construction_scoreboard", {}), "")
    check("a US firm is told it is India's", (await ex(uma).execute("read_construction_scoreboard", {}))["applies"], False)
    view = await ex(cora).execute("open_view", {"view": "construction"})
    check("open_view opens it", view["view"], "/studio/construction")
    from app.llm import construction_executors

    cut, construction_executors.NAMED = construction_executors.NAMED, 2
    try:
        short = by_key(await ex(cora).execute("read_construction_scoreboard", {}))["consent_execution"]
        check("a long list of names is cut and counted", (len(short["rows"]), short["rows_more"], len(short["data"]["items"])), (2, 4, 2))
    finally:
        construction_executors.NAMED = cut

    print("\n=== A household that leaves leaves every figure ===")
    beta.left_on = today
    await s.flush()
    after = by_key(await read(cora))
    check("its consents, holdings and file go", (sides(after["consent_execution"]), sides(after["direct_plan_share"]),
          after["program_files"]["data"]["households"]), ((1, 4, 25.0), (600000, 900000, 66.7), 4))


async def real_consent(s, firm, comp) -> None:
    """The product's own flow: a rebalance, an adviser's approval, the client's answer, and the orders on the book."""
    print("\n=== Consent-to-execution, through the product's own flow ===")
    from app.agents import drift_rebalancing as drift
    from app.atlas import runtime
    from app.atlas.base import Subject
    from app.aurea_core import kyc_india, pms
    from app.models.enums import AgentKey, HumanAction

    async def nothing(*_a, **_k):
        return []

    async def plain(ctx, *, fallback, **_k):
        return fallback

    async def met(*_a, **_k):
        return None

    before = (drift.knowledge.retrieve, drift.narrate, pre_advice.refusal, pms.refusal, kyc_india.refusal)
    drift.knowledge.retrieve, drift.narrate = nothing, plain
    pre_advice.refusal = pms.refusal = kyc_india.refusal = met       # the paperwork gates have their own suites
    try:
        adviser = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == R.ADVISER))).scalars().first()
        rec = None
        for mandate in (await s.execute(select(Mandate).where(Mandate.firm_id == firm.id, Mandate.is_active.is_(True))
                                        .order_by(Mandate.name))).scalars().all():
            if (mandate.constraints or {}).get("service_track") != "investment_adviser":
                continue
            run = await runtime.run_agent(s, firm=firm, agent_key=AgentKey.DRIFT_REBALANCING,
                                          subject=Subject("mandate", mandate.id, mandate.name), trigger="seed_scan", require_human=True)
            await s.flush()
            found = (await s.execute(select(Recommendation).where(Recommendation.run_id == run.id))).scalars().first()
            if found is not None and (found.payload or {}).get("order_set"):
                rec = found
                break
        check("a rebalance is proposed on the adviser's track", rec is not None, True)
        if rec is None:
            return

        async def reading():
            return by_key(await cs.view(s, firm, role=R.COMPLIANCE, user_id=comp.id))["consent_execution"]

        check("before approval nothing was asked of the client", (await reading())["assessed"], False)
        rec = await runtime.decide(s, firm=firm, recommendation=rec, action=HumanAction.APPROVE, actor_id=adviser.id,
                                   actor_label=adviser.email)
        check("approved: one request, none filled", sides(await reading()), (0, 1, 0.0))
        await runtime.client_response(s, firm=firm, recommendation=rec, given=True, channel="simulated", evidence_ref=None, note=None,
                                      actor_label=adviser.email)
        got = await reading()
        check("consented and filled counts, and says it was simulated",
              (sides(got), any("simulated" in c for c in got["chips"])), ((1, 1, 100.0), True))
    finally:
        drift.knowledge.retrieve, drift.narrate, pre_advice.refusal, pms.refusal, kyc_india.refusal = before


async def seed_checks() -> None:
    print("\n=== The demonstration firm ===")
    from seed import india_demo, india_demo_backfill

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = await india_demo.build(s, quotes=None)
            await s.commit()
            comp = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == R.COMPLIANCE))).scalars().first()
            unpriced = by_key(await cs.view(s, firm, role=R.COMPLIANCE, user_id=comp.id))
            held = {str(m) for m in (await s.execute(select(Account.mandate_id).join(Holding, Holding.account_id == Account.id)
                                                      .where(Holding.firm_id == firm.id, Holding.quantity > 0))).scalars().all()}
            check("on invented prices no mandate with a holding is measured, and the direct share is not assessed",
                  ([i["mandate"] for i in unpriced["drift_compliance"]["data"]["items"]
                    if i["state"] != "not_assessed" and i["mandate_id"] in held], unpriced["direct_plan_share"]["assessed"]), ([], False))
            # As after a price sync: the latest close of each instrument read as real, and one for each fund with none.
            priced = set()
            for price in (await s.execute(select(Price).where(Price.firm_id == firm.id))).scalars().all():
                price.is_real, price.source = True, "test"
                priced.add(price.instrument_id)
            for inst in (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all():
                if inst.id not in priced:
                    s.add(Price(firm_id=firm.id, instrument_id=inst.id, as_of=firm_time.today(firm), close=100, currency="INR",
                                source="test", is_real=True))
            await s.flush()
            first = await cs.observe(s, firm)
            second = await cs.observe(s, firm)
            check("the backfill's step opens sightings once", (first["opened"] > 0, second["opened"], second["closed"]), (True, 0, 0))
            got = await cs.view(s, firm, role=R.COMPLIANCE, user_id=comp.id)
            check("every measure is assessed or says what is missing",
                  [m["key"] for m in got["metrics"] if not m["assessed"] and not m["missing"]], [])
            m = by_key(got)
            check("the demonstration book measures drift and gain budgets",
                  (m["drift_compliance"]["assessed"], m["gain_budget"]["assessed"], m["program_files"]["assessed"]), (True, True, True))
            check("every row is as wide as its table",
                  [x["key"] for x in got["metrics"] if any(len(r) != len(x["columns"]) for r in x["rows"])], [])
            check("every sighting fits its column", (await s.execute(select(func.max(func.length(BandObservation.term))))).scalar_one() <= 80, True)
            for x in got["metrics"]:
                print(f"        {x['label']}: {x['count']}")
            await real_consent(s, firm, comp)
        source = Path(india_demo_backfill.__file__).read_text(encoding="utf-8")
        check("the backfill runs the step after the price sync",
              source.index("construction_scoreboard.observe") > source.index("sync_market_data(s"), True)
    finally:
        await db.dispose()


async def main() -> int:
    catalogue()
    await db_checks()
    await seed_checks()
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
