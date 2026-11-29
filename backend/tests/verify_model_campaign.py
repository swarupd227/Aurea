"""A new model version put to its followers as a consented campaign (B-437).

    python -m tests.verify_model_campaign

Against a throwaway SQLite database, with the model and the research store stubbed, this checks that:

  - only the portfolio team opens a campaign, behind a card that writes nothing, with a window and a reason a person
    states; clients hold none of it and research reads none of it;
  - every follower appears once with a state; each proposal stops at a proposal; nothing is placed and nobody is
    contacted; holds, paperwork, a waiting consent and an unbuyable replacement are skipped with their reason;
  - what the version replaced is proposed inside the band, a mandate under an IPS gets scheme changes only and is listed
    as needing a new IPS, a legacy holding is left alone;
  - reopening and a scheduled run add no second proposal;
  - decisions, consents and orders are as ever, changed orders void a consent, and completion is executed within the
    window over proposed;
  - the scoreboard reads the window; non-responders become one task each for their adviser once it closes;
  - an adviser moves a mandate to another model, so a followed model can finish retiring.
"""
from __future__ import annotations

import asyncio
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
from app.aurea_core import consent, construction_scoreboard as cs, firm_time, model_campaign as mc, model_governance as mg, risk_profile
from app.aurea_core import scheme_lines
from app.aurea_core.rebalancing import Lot, Position, optimise
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, OPEN_VIEWS, TOOLS, ToolChangeState
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.follow_ups import FOLLOWS
from app.models.consent import TradeConsent
from app.models.consent_registry import ConsentRecord
from app.models.client_experience import Message
from app.models.engagement import Task
from app.models.enums import AgentKey, HumanAction, MarketType, UserRole
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Account, Household, Mandate, Person, RelationshipEdge
from app.models.identity import AuditEvent, User
from app.models.india_rem_e import AgreementContent
from app.models.model_campaign import ModelCampaign, ModelCampaignMember
from app.models.portfolio import (Holding, Instrument, InvestmentPolicy, ModelPortfolio, Price, TargetAllocation, TaxLot)
from app.models.tenant import Firm
from app.models.trading import Order

PASS, FAIL = [], []
R = UserRole
ROOT = Path(__file__).resolve().parents[2]


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str,
                  exc=(ExecutorError, mc.CampaignError, mg.ModelError, consent.ConsentError)) -> None:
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

    swapping()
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


def swapping() -> None:
    """The optimiser alone: a campaign never sells for a replacement it cannot buy."""
    print("\n=== Nothing is sold for a replacement that cannot be bought ===")

    def position(symbol, cls, value, ident=None):
        return Position(holding_id=symbol, instrument_id=ident or symbol, symbol=symbol, name=symbol, asset_class=cls,
                        market_value=value, price=100.0, cost_basis=value, account_id="a", custodian="c",
                        lots=[Lot(value / 100.0, 100.0)])

    def worked(**extra):
        new = Position(holding_id="", instrument_id="NEW", symbol="NEW", name="NEW", asset_class="equity", market_value=0.0,
                       price=100.0, cost_basis=0.0, account_id="a", custodian="c")
        plan = scheme_lines.Plan([scheme_lines.SchemeLine("equity", 0.3, scheme_lines.Choice("NEW", "NEW", new), family={"NEW"})])
        return optimise(positions=[position("GONE", "equity", 30000.0), position("DEBT", "fixed_income", 70000.0)],
                        target_weights={"equity": 0.3, "fixed_income": 0.7}, cash=0.0, fee_rate=0.0, fee_minimum=0.0, schemes=plan,
                        funds={"DEBT", "GONE"}, swap={"leaving": {"GONE"}, "moved": set()}, **extra)

    said = lambda r: [(o.side, o.symbol, o.quantity) for o in r.orders]  # noqa: E731
    check("a free swap moves the whole holding, inside the band", said(worked()), [("sell", "GONE", 300.0), ("buy", "NEW", 300.0)])
    check("a position limit sells only what it leaves room to buy", said(worked(max_position=0.1)),
          [("sell", "GONE", 100.0), ("buy", "NEW", 100.0)])
    barred = worked(not_buyable={"NEW"})
    check("a barred replacement sells nothing, and says so", (said(barred), any("GONE" in x for x in barred.limitations)), ([], True))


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

    async def instrument(symbol, cls):
        i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=symbol, asset_class=cls, market_type=MarketType.PUBLIC,
                       currency="INR", values_tags={"tax_class": "listed_equity" if cls == "equity" else "specified_fund"})
        s.add(i)
        await s.flush()
        s.add(Price(firm_id=firm.id, instrument_id=i.id, as_of=today, close=100, currency="INR", source="yahoo", is_real=True))
        return i

    eq, eq2, eq3 = await instrument("EQ", "equity"), await instrument("EQ2", "equity"), await instrument("EQ3", "equity")
    old, debt = await instrument("OLD", "equity"), await instrument("DEBT", "fixed_income")
    inst = {i.id: i.symbol for i in (eq, eq2, eq3, old, debt)}

    async def model(name, lines):
        m = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name=name, drift_band=0.05)
        s.add(m)
        await s.flush()
        for i, weight in lines:
            s.add(TargetAllocation(firm_id=firm.id, model_id=m.id, asset_class=i.asset_class, target_weight=weight, instrument_id=i.id))
        await s.flush()
        return m

    core = await model("Core", [(eq, 0.3), (eq3, 0.2), (debt, 0.5)])
    successor = await model("Successor", [(eq2, 0.5), (debt, 0.5)])
    bold = await model("Bold", [(eq2, 0.9), (debt, 0.1)])

    async def family(name, adviser=ann, papered=True):
        h = Household(id=uuid.uuid4(), firm_id=firm.id, name=name, values={})
        s.add(h)
        await s.flush()
        p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=f"{name} Person",
                   profile={"tax": {"regime": "new", "marginal_rate": 0.30, "annual_income": 6_000_000}})
        s.add(p)
        await s.flush()
        s.add(RelationshipEdge(firm_id=firm.id, kind="adviser", from_type="user", from_id=adviser.id, to_type="person", to_id=p.id))
        if papered:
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

    async def client(key, holdings, track="investment_adviser", adviser=ann, papered=True, capacity="high", ips=None,
                     restricted=(), model_id=None):
        home, person = await family(key.title(), adviser, papered)
        m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name=f"{key.title()} mandate", mandate_type="advisory",
                    model_portfolio_id=model_id or core.id, suitability={"capacity_for_loss": capacity},
                    constraints={"service_track": track})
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
        mandates[key], homes[key] = m, home
        return m

    at_v1 = [(eq, 300), (eq3, 200), (debt, 500)]
    half = {"equity": 0.5, "fixed_income": 0.5}
    await client("adviserclient", at_v1)
    await client("managed", [(eq, 500), (eq3, 200), (debt, 300)], track="pms_discretionary", adviser=bo)
    await client("policy", at_v1, ips=half)
    await client("legacy", [(eq, 200), (old, 100), (eq3, 200), (debt, 500)], ips=half)
    await client("decliner", at_v1, adviser=bo)
    await client("dismisser", at_v1)
    await client("holding", at_v1)
    await client("unpapered", at_v1, papered=False)
    await client("waiting", [(eq, 600), (eq3, 100), (debt, 300)])
    await client("blocked", at_v1, ips=half, restricted=["EQ2"])
    await client("matching", [(eq2, 405), (eq3, 135), (debt, 460)])
    await client("ipsmatching", [(eq2, 375), (eq3, 125), (debt, 500)], ips=half)

    async def approve_version(m, lines, label):
        await mg.propose(s, firm, res, model=m.name, lines=lines, label=label, pack="The committee puts this version forward.",
                         pack_document=f"Pack {label}")
        await mg.decide(s, firm, pm, model=m.name, decision="approve", minutes_document=f"Minutes {label}")
        await s.flush()

    async def drift_run(m, trigger="manual", overrides=None):
        await runtime.run_agent(s, firm=firm, agent_key=AgentKey.DRIFT_REBALANCING, subject=Subject("mandate", m.id, m.name),
                                trigger=trigger, require_human=True, overrides=overrides)
        await s.flush()

    async def recs(key, status=None):
        q = select(Recommendation).where(Recommendation.subject_id == mandates[key].id,
                                         Recommendation.agent_key == AgentKey.DRIFT_REBALANCING)
        if status:
            q = q.where(Recommendation.status == status)
        return (await s.execute(q)).scalars().all()

    async def decide(rec, who, action=HumanAction.APPROVE, note=None):
        return await runtime.decide(s, firm=firm, recommendation=rec, action=action, actor_id=who.id, actor_label=who.email, note=note)

    async def answer(rec, given=True):
        return await runtime.client_response(s, firm=firm, recommendation=rec, given=given, channel="simulated", evidence_ref=None,
                                             note=None, actor_label=ann.email)

    def trades(rec):
        out: dict = {}
        for o in rec.payload["order_set"]:
            out[(o["side"], o["symbol"])] = out.get((o["side"], o["symbol"]), 0) + o["quantity"]
        return out

    # -- Version one, an open rebalance on it, and a consent already waiting on it ----------------------------------------
    await approve_version(core, None, "v2026.3")
    await approve_version(successor, None, "s1")
    await drift_run(mandates["managed"])
    stale = (await recs("managed", "proposed"))[0]
    await drift_run(mandates["waiting"])
    await decide((await recs("waiting", "proposed"))[0], ann)
    mandates["holding"].exit_hold = "client_leaving"
    await s.flush()

    # -- Version two: EQ replaced by EQ2, EQ3 cut within equity, equity 50% to 54% (inside the band) -----------------------
    await approve_version(core, [{"symbol": "EQ2", "target_weight": 0.405}, {"symbol": "EQ3", "target_weight": 0.135},
                                 {"symbol": "DEBT", "target_weight": 0.46}], "v2026.4")

    print("\n=== The tools, who holds them, and where they open ===")
    read, opener, mover = TOOLS["read_model_campaign"], TOOLS["open_model_campaign"], TOOLS["move_mandate_model"]
    check("reading changes nothing", read.change_state, ToolChangeState.NO)
    check("opening and moving stop for a Confirm", {opener.change_state, mover.change_state}, {ToolChangeState.PAUSE_FOR_CONFIRMATION})
    check("the portfolio team opens", opener.roles_required, {R.PORTFOLIO_TEAM})
    check("an adviser moves", mover.roles_required, {R.ADVISER})
    check("client files are not research's or a client's", read.roles_required,
          {R.ADVISER, R.PARAPLANNER, R.PORTFOLIO_TEAM, R.COMPLIANCE, R.BRANCH_LEADER})
    check("a client holds none", [t for t in ("read_model_campaign", "open_model_campaign", "move_mandate_model")
                                  if t in CLIENT_TOOLS or R.CLIENT in TOOLS[t].roles_required], [])
    check("each offers a next step", [t for t in ("read_model_campaign", "open_model_campaign", "move_mandate_model") if t not in FOLLOWS], [])
    check("open_view names the tab once", TOOLS["open_view"].description.count("tab campaigns"), 1)
    view = await ex(pm).execute("open_view", {"view": "models", "tab": "campaigns"})
    check("open_view opens the Campaigns tab", view["view"], "/studio/models?tab=campaigns")
    await refused("research opens no client list", ex(res).execute("open_view", {"view": "models", "tab": "campaigns"}), "read by advisers")
    check("research still opens the models", (await ex(res).execute("open_view", {"view": "models"}))["view"], "/studio/models")
    await refused("the route refuses a client", route.ReaderDep.dependency(users["cli"]), "insufficient", exc=(HTTPException,))
    await refused("and research", route.ReaderDep.dependency(res), "insufficient", exc=(HTTPException,))
    front = ROOT / "frontend"
    renderer = (front / "app/workspace/components/artifacts/ArtifactRenderer.tsx").read_text(encoding="utf-8")
    panes = (front / "lib/paneViews.ts").read_text(encoding="utf-8")
    check("each tool draws a card and opens the view", [t for t in ("read_model_campaign", "open_model_campaign", "move_mandate_model")
          if f'case "{t}":' not in renderer or f'case "{t}":' not in panes], [])
    between = panes.split('case "set_plan_tier":', 1)[1].split('case "read_gain_budget":', 1)[0]
    check("the tax and plan tools still open the Tax page, not Models", "return" in between, False)
    check("the pane passes the tab and campaign", "campaign={pane.query.campaign" in
          (front / "app/workspace/components/WorkPane.tsx").read_text(encoding="utf-8"), True)
    worker = (ROOT / "backend/app/atlas/worker.py").read_text(encoding="utf-8")
    check("the worker chases closed windows", ("model_campaign.chase" in worker, 'id="model_campaign_chase"' in worker), (True, True))
    modules = [(ROOT / "backend/app" / p).read_text(encoding="utf-8") for p in
               ("aurea_core/model_campaign.py", "llm/model_campaign_executors.py")]
    check("the campaign has no way to message, decide, consent or place",
          [w for w in ("client_experience", "execute_order", "conduit", "client_response(", "runtime.decide(", "consent.record(")
           if any(w in m for m in modules)], [])

    print("\n=== With no campaign, the scoreboard says there is no window ===")

    async def score(who=None):
        who = who or users["cora"]
        got = await cs.view(s, firm, role=who.role, user_id=who.id)
        return next(m for m in got["metrics"] if m["key"] == "consent_execution")

    before = await score()
    check("every consent request is counted", (before["denominator"]["value"], "campaign" in before["missing"][0].lower()), (1, True))

    print("\n=== Who may open, what is stated, and the card ===")
    end = today + timedelta(days=10)
    terms = {"model": "Core", "window_ends": end.isoformat(), "reason": "Committee moved the equity line in November."}
    for who in ("ann", "para", "cora", "ops", "lead", "res", "adm", "cli"):
        await refused(f"{who} opens none", mc.open_campaign(s, firm, users[who], **terms), "portfolio team")
    await refused("another firm's portfolio team finds no model", mc.open_campaign(s, other, users["opm"], **terms), "no model here")
    await refused("no window is assumed", ex(pm).preview_change("open_model_campaign", {k: v for k, v in terms.items() if k != "window_ends"}),
                  "none is assumed")
    await refused("a past window", mc.prepare(s, firm, pm, **{**terms, "window_ends": (today - timedelta(days=1)).isoformat()}), "past")
    await refused("no reason", mc.prepare(s, firm, pm, **{**terms, "reason": ""}), "why")
    await refused("an ungoverned model", mc.prepare(s, firm, pm, **{**terms, "model": "Bold"}), "no approved version")
    rows_before = (await count(Recommendation), await count(ModelCampaign), await count(ModelCampaignMember))
    shown = await card(pm, "open_model_campaign", terms)
    check("the card names the version and window", (shown["Model"].startswith("Core v2026.4"), shown["Window ends"]),
          (True, firm_time.spoken(end)))
    check("the class weights that move", shown["Class weights"], "equity 50.0% becomes 54.0%; fixed income 50.0% becomes 46.0%")
    check("each follower", shown["Followers"], "12 mandate(s), the rebalancer runs for 9")
    check("a hold with its reason", shown["Holding · Holding mandate"].startswith("Not proposed: On hold"), True)
    check("missing paperwork with the approval's words", "No advice to Unpapered" in shown["Unpapered · Unpapered mandate"], True)
    check("a waiting consent", "waiting for the client's consent" in shown["Waiting · Waiting mandate"], True)
    check("an IPS client is told apart", "need a new IPS version" in shown["Policy · Policy mandate"], True)
    check("a card writes nothing", (await count(Recommendation), await count(ModelCampaign), await count(ModelCampaignMember)), rows_before)

    print("\n=== Opening: every follower once, held at a proposal ===")
    orders_before, messages_before = await count(Order), await count(Message)
    consents_before, tasks_before = await count(TradeConsent), await count(Task)
    opened = await ex(pm).execute("open_model_campaign", terms)
    campaign = await s.get(ModelCampaign, uuid.UUID(opened["campaign_id"]))
    by = {m["client"].lower(): m for m in opened["rows"]}
    check("every follower appears once", (len(opened["rows"]), len(by), sorted(by) == sorted(mandates)), (12, 12, True))
    check("each with a state", {k: m["state"] for k, m in by.items()},
          {"adviserclient": "proposed", "managed": "proposed", "policy": "proposed", "legacy": "proposed", "decliner": "proposed",
           "dismisser": "proposed", "holding": "skipped", "unpapered": "skipped", "waiting": "skipped", "blocked": "skipped",
           "matching": "no_change", "ipsmatching": "needs_new_ips"})
    check("an unbuyable replacement says why", ("No order could be raised" in by["blocked"]["note"], "EQ" in by["blocked"]["note"]),
          (True, True))
    check("nothing was placed, sent, asked of a client or made a task",
          (await count(Order), await count(Message), await count(TradeConsent), await count(Task)),
          (orders_before, messages_before, consents_before, tasks_before))
    check("every proposal waits for a decision", {str(r.status) for k in mandates for r in await recs(k)
          if (r.payload or {}).get("campaign")}, {"proposed"})
    check("the earlier open rebalance was closed", (str(stale.status), "model-change campaign" in stale.decision_note), ("expired", True))
    check("one open proposal each", [k for k in mandates if len(await recs(k, "proposed")) > 1], [])
    check("on the ledger and the audit log", (await count(LedgerEntry, LedgerEntry.event_type == "model_campaign_opened"),
          await count(AuditEvent, AuditEvent.event_type == "model_campaign.opened")), (1, 1))
    check("the answer says nothing was placed", "Nothing was placed and no client was contacted" in opened["message"], True)

    print("\n=== What each proposal holds ===")
    adv = (await recs("adviserclient", "proposed"))[0]
    check("with no IPS the class weights move, inside the band", trades(adv),
          {("sell", "EQ"): 300, ("sell", "EQ3"): 65, ("sell", "DEBT"): 40, ("buy", "EQ2"): 405})
    check("to the version's targets", adv.payload["target_weights"], {"equity": 0.54, "fixed_income": 0.46})
    check("no class was outside its band", max(abs(v) for v in adv.payload["drifts"].values()) <= 0.05, True)
    check("the title and summary say the campaign",
          (adv.title, "Model-change campaign for Core v2026.4" in adv.summary, "approved version v2026.4" in adv.rationale),
          ("Model change for Adviserclient mandate: Core v2026.4", True, True))
    pol = (await recs("policy", "proposed"))[0]
    check("under an IPS, schemes change and class weights do not", trades(pol),
          {("sell", "EQ"): 300, ("sell", "EQ3"): 75, ("buy", "EQ2"): 375})
    check("measured against the IPS", (pol.payload["target_weights"], any(o["asset_class"] == "fixed_income" for o in pol.payload["order_set"])),
          (half, False))
    sold = sum(o["est_value"] for o in pol.payload["order_set"] if o["side"] == "sell")
    bought = sum(o["est_value"] for o in pol.payload["order_set"] if o["side"] == "buy")
    check("equity is worth what it was", (sold, bought), (37500.0, 37500.0))
    check("and it lists the new IPS it needs", pol.payload["campaign"]["needs_new_ips"],
          [{"asset_class": "equity", "ips": 0.5, "version": 0.54}, {"asset_class": "fixed_income", "ips": 0.5, "version": 0.46}])
    check("in its summary", "need a new IPS version" in pol.summary, True)
    leg = (await recs("legacy", "proposed"))[0]
    check("a holding on no version is left alone", trades(leg), {("sell", "EQ"): 200, ("sell", "EQ3"): 75, ("buy", "EQ2"): 275})
    mem = by["policy"]
    check("the member shows its IPS terms", [r["asset_class"] for r in mem["needs_new_ips"]], ["equity", "fixed_income"])
    check("consent is needed on the adviser's track and not under discretion",
          (by["adviserclient"]["needs_consent"], by["managed"]["needs_consent"]), (True, False))
    check("completion counts proposals", (opened["completion"], opened["consent"]),
          ({"executed": 0, "of": 6, "rate_pct": 0.0}, {"executed": 0, "of": 5, "rate_pct": 0.0}))

    print("\n=== Reopening and the scheduled run add no second proposal ===")
    n, rows_n = await count(Recommendation), await count(ModelCampaignMember)
    same = await ex(pm).execute("open_model_campaign", {"model": "Core"})
    check("reopening with nothing changed raises nothing and records nothing",
          (await count(Recommendation), await count(ModelCampaignMember), "0 proposal(s) raised" in same["message"]), (n, rows_n, True))
    await refused("the window does not move", mc.prepare(s, firm, pm, model="Core", window_ends=(end + timedelta(days=5)).isoformat()),
                  "does not move")
    check("and no proposal was added", await count(Recommendation), n)
    first_id = adv.id
    await drift_run(mandates["adviserclient"], trigger="schedule")
    open_adv = await recs("adviserclient", "proposed")
    check("a scheduled run brings the one proposal up to date", (len(open_adv), open_adv[0].id == first_id), (1, True))
    check("with the campaign's orders still on it", (trades(open_adv[0])[("buy", "EQ2")], open_adv[0].payload["campaign"]["label"]),
          (405, "v2026.4"))
    await drift_run(mandates["matching"], trigger="schedule")
    check("a mandate with no campaign proposal is rebalanced as ever", await recs("matching"), [])
    mandates["holding"].exit_hold = None
    await s.flush()
    shown = await card(pm, "open_model_campaign", {"model": "Core"})
    check("the card says what reopening does", (shown["Campaign"], shown["Followers"]),
          ("Add the followers that have no proposal to the open campaign", "12 mandate(s), the rebalancer runs for 4"))
    again = await ex(pm).execute("open_model_campaign", {"model": "Core"})
    got = {m["client"].lower(): m["state"] for m in again["rows"]}
    check("the lifted hold gets its proposal", (got["holding"], got["blocked"], got["matching"]), ("proposed", "skipped", "no_change"))
    check("and only that one is new", await count(Recommendation), n + 1)
    check("still one campaign", await count(ModelCampaign), 1)

    print("\n=== Decisions and consents are as ever ===")
    rec = {k: (await recs(k, "proposed"))[0] for k in ("adviserclient", "managed", "policy", "legacy", "decliner", "dismisser")}
    await decide(rec["adviserclient"], ann)
    await decide(rec["managed"], pm)
    await decide(rec["policy"], ann)
    await decide(rec["decliner"], bo)
    await decide(rec["legacy"], ann)
    await decide(rec["dismisser"], ann, HumanAction.DISMISS, "Speaking to the client first")
    await s.flush()
    state = {m["client"].lower(): m["state"] for m in await mc.members(s, firm, campaign)}
    check("consent awaited, executed, dismissed", (state["adviserclient"], state["managed"], state["dismisser"]),
          ("consent_awaited", "executed", "dismissed"))
    legacy = rec["legacy"]
    kept = dict(legacy.payload)
    changed = [{**o, "quantity": o["quantity"] + 1} if i == 0 else o for i, o in enumerate(kept["order_set"])]
    legacy.payload = {**kept, "order_set": changed}
    await s.flush()
    await refused("changed orders void the consent", answer(legacy), "orders have changed")
    legacy.payload = kept
    await s.flush()
    await answer(legacy)
    await answer(rec["policy"])
    await answer(rec["decliner"], given=False)
    await s.flush()
    state = {m["client"].lower(): m["state"] for m in await mc.members(s, firm, campaign)}
    check("executed and declined by the client", (state["policy"], state["legacy"], state["decliner"]), ("executed", "executed", "declined"))
    held = (await s.execute(select(Holding.quantity).join(Account, Account.id == Holding.account_id).where(
        Account.mandate_id == mandates["legacy"].id, Holding.instrument_id == old.id))).scalar_one()
    check("the legacy holding is still there", float(held), 100.0)
    ips_equity = (await s.execute(select(Instrument.symbol, Holding.quantity).join(Holding, Holding.instrument_id == Instrument.id)
                                  .join(Account, Account.id == Holding.account_id)
                                  .where(Account.mandate_id == mandates["policy"].id, Holding.quantity > 0))).all()
    check("the IPS client's book is at its own weights in the new schemes", sorted((sym, float(q)) for sym, q in ips_equity),
          [("DEBT", 500.0), ("EQ2", 375.0), ("EQ3", 125.0)])

    # One order dated after the window: executed, and not inside it.
    late = datetime.combine(end + timedelta(days=3), datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=6)
    for o in (await s.execute(select(Order).where(Order.recommendation_id == rec["legacy"].id))).scalars().all():
        o.completed_at = late
    await s.flush()
    got = await ex(pm).execute("read_model_campaign", {"model": "Core"})
    check("completion is executed within the window over proposed", (got["completion"], got["executed_late"]),
          ({"executed": 2, "of": 7, "rate_pct": 28.6}, 1))
    check("consent: consented and executed within it, of those needing consent", got["consent"], {"executed": 1, "of": 6, "rate_pct": 16.7})
    check("approval alone is not execution", got["counts"],
          {"consent_awaited": 1, "proposed": 1, "skipped": 3, "needs_new_ips": 1, "declined": 1, "dismissed": 1, "executed": 3,
           "no_change": 1})
    check("non-responders are named first", [m["client"] for m in got["rows"][:2]], ["Adviserclient", "Holding"])
    check("the conversation names who has not finished", "Adviserclient (awaiting the client's consent, adviser Ann)" in got["message"], True)
    nothing_more = await mc.overview(s, firm, role=R.COMPLIANCE, user_id=users["cora"].id)
    check("the list shows one campaign and what has none", (len(nothing_more["campaigns"]), [w["model"] for w in nothing_more["without"]]),
          (1, ["Successor"]))

    print("\n=== Reading ===")
    mine = await ex(bo).execute("read_model_campaign", {"model": "Core"})
    check("an adviser reads their own households", (mine["scope"], sorted(m["client"] for m in mine["rows"]), mine["completion"]),
          ("yours", ["Decliner", "Managed"], {"executed": 1, "of": 2, "rate_pct": 50.0}))
    check("and through the route", len((await route.read(campaign.id, user=bo, firm=firm, session=s))["rows"]), 2)
    await refused("research reads none", ex(res).execute("read_model_campaign", {}), "")
    await refused("a client reads none", ex(users["cli"]).execute("read_model_campaign", {}), "")
    await refused("another firm reads it by no id", route.read(campaign.id, user=users["opm"], firm=other, session=s), "not found",
                  exc=(HTTPException,))

    print("\n=== The scoreboard reads the window ===")
    m = await score()
    check("consented and executed within the window, over instructions needing consent",
          (m["numerator"]["value"], m["denominator"]["value"], m["rate_pct"]), (1, 6, 16.7))
    check("the window and completion are said",
          any("Core v2026.4: 2 of 7 proposed executed within the window" in c and end.isoformat() in c and "1 after it" in c for c in m["chips"]), True)
    check("all requests stand beside it", any(c.startswith("All consent requests, any window:") for c in m["chips"]), True)
    check("no longer named as missing", m["missing"], [])
    check("non-responders by name with their adviser", (m["rows"][0][0], m["rows"][0][3], m["rows"][0][5]),
          ("Adviserclient", "Awaiting the client's consent", "Ann"))
    check("late is said", any(r[3].startswith("Executed after the window") for r in m["rows"]), True)
    check("it opens the campaigns", m["view"], "/studio/models?tab=campaigns")
    check("an adviser's measure is their households'", ((await score(bo))["numerator"]["value"], (await score(bo))["denominator"]["value"]), (0, 1))

    print("\n=== B-463: a fill the book refused is not executed ===")
    broke = (await s.execute(select(Order).where(Order.recommendation_id == rec["policy"].id).order_by(Order.side, Order.id))).scalars().first()
    check("it was booked", str(broke.settlement_status), "settled")
    broke.settlement_status, broke.rejected_reason = "failed", "The book refused it"      # as `execute_order_set` marks a break
    await s.flush()
    got = await ex(pm).execute("read_model_campaign", {"model": "Core"})
    member = next(r for r in got["rows"] if r["client"] == "Policy")
    check("the member is not executed, and says why", (member["state"], member["settlement_breaks"], member["executed_on"],
          member["in_window"], "Settlement break" in member["note"], "The book refused it" in member["note"]),
          ("approved", 1, None, False, True, True))
    check("campaign completion and consent drop it", (got["completion"]["executed"], got["consent"]["executed"]), (1, 0))
    m = await score()
    check("the scoreboard does not count it", (m["numerator"]["value"], m["denominator"]["value"]), (0, 6))
    check("and says there is a break", ("1 settlement break(s): not counted as executed" in m["chips"],
          any(r[3].endswith("(settlement break)") for r in m["rows"])), (True, True))
    broke.settlement_status, broke.rejected_reason = "settled", None
    await s.flush()
    check("booked again, it counts again", (await score())["numerator"]["value"], 1)

    print("\n=== After the window ===")
    check("nothing is chased while it is open", await mc.chase(s, firm), {"raised": 0})
    campaign.window_end = today - timedelta(days=1)       # the day has passed
    await s.flush()
    messages_before, orders_before = await count(Message), await count(Order)
    check("one task for each client who has not finished", await mc.chase(s, firm), {"raised": 2})
    tasks = (await s.execute(select(Task).where(Task.source == mc.TASK_SOURCE).order_by(Task.title))).scalars().all()
    check("each for the household's adviser", [(t.title.split(":")[0], t.assigned_to == ann.id) for t in tasks],
          [("Adviserclient", True), ("Holding", True)])
    check("once", (await mc.chase(s, firm), await count(Task, Task.source == mc.TASK_SOURCE)), ({"raised": 0}, 2))
    check("nothing was sent or placed", (await count(Message), await count(Order)), (messages_before, orders_before))
    got = await mc.view(s, firm, campaign, role=R.COMPLIANCE, user_id=users["cora"].id)
    check("the campaign reads ended with its tasks", (got["status"], got["tasks"], got["counts"]["consent_awaited"]), ("ended", 2, 1))
    await refused("a closed campaign is not reopened", mc.prepare(s, firm, pm, model="Core"), "closed on")

    print("\n=== A newer version supersedes it ===")
    await approve_version(core, [{"symbol": "EQ2", "target_weight": 0.5}, {"symbol": "DEBT", "target_weight": 0.5}], "v2027.1")
    got = await mc.view(s, firm, campaign, role=R.COMPLIANCE, user_id=users["cora"].id)
    now = {m["client"].lower(): m["state"] for m in got["rows"]}
    check("its open proposal is withdrawn", (got["status"], now["holding"], now["managed"]), ("superseded", "withdrawn", "executed"))
    check("and left out of the measure", got["completion"]["of"], 6)

    print("\n=== An adviser moves a mandate, so a followed model can finish retiring ===")
    await mg.record_retirement(s, firm, pm, model="Core", step="retiring", document="Minutes 12", reason="Folded into Successor",
                               successor="Successor")
    await refused("no campaign on a retiring model", mc.prepare(s, firm, pm, model="Core", window_ends=end.isoformat(),
                                                                reason="Propagate it"), "retiring")
    move = {"mandate_id": str(mandates["holding"].id), "model": "Successor", "reason": "Core is retiring; agreed at review"}
    for who in ("pm", "res", "para", "cora", "lead", "adm"):
        await refused(f"{who} moves none", mg.move_mandate(s, firm, users[who], **move), "adviser moves")
    await refused("another adviser's household", ex(bo).preview_change("move_mandate_model", move), "recorded adviser is ann")
    await refused("onto a retiring model", mg.prepare_move(s, firm, ann, **{**move, "model": "Core"}), "already follows")
    await refused("no reason", mg.prepare_move(s, firm, ann, **{**move, "reason": ""}), "reason")
    mandates["holding"].suitability = {"capacity_for_loss": "medium"}
    await s.flush()
    await refused("over the capacity ceiling", mg.prepare_move(s, firm, ann, **{**move, "model": "Bold"}), "90% equity", "70%")
    await refused("while a consent waits", mg.prepare_move(s, firm, ann, **{**move, "mandate_id": str(mandates["waiting"].id)}),
                  "waiting for the client's consent")
    open_before = (await recs("holding", "proposed"))
    shown = await card(ann, "move_mandate_model", move)
    check("the card names the move", (shown["From"], shown["To"], shown["Open rebalances closed"], shown["Reason"]),
          ("Core", "Successor s1", str(len(open_before)), move["reason"]))
    check("and writes nothing", (mandates["holding"].model_portfolio_id, len(await recs("holding", "proposed"))), (core.id, len(open_before)))
    orders_before = await count(Order)
    done = await ex(ann).execute("move_mandate_model", move)
    check("the mandate follows the successor", (mandates["holding"].model_portfolio_id, done["name"]), (successor.id, "Successor"))
    check("its open proposals closed, nothing placed", (await recs("holding", "proposed"), await count(Order)), ([], orders_before))
    check("its retirement task is done", [str(t.status) for t in (await s.execute(select(Task).where(
        Task.source == mg.RETIRE_TASK_SOURCE, Task.household_id == homes["holding"].id))).scalars().all()], ["done"])
    check("with its reason on the audit log", await count(AuditEvent, AuditEvent.event_type == "mandate.model_moved"), 1)
    await refused("retired while followed", mg.prepare_retirement(s, firm, res, model="Core", step="retired", document="Minutes 13",
                                                                  reason="Nobody left on it"), "still follow")
    for key, m in mandates.items():
        if m.model_portfolio_id != core.id:
            continue
        for waiting_rec in await recs(key, "approved"):
            if (waiting_rec.payload.get("client_consent") or {}).get("status") == "awaiting":
                await answer(waiting_rec, given=False)
        who = bo if key in ("managed", "decliner") else ann
        await mg.move_mandate(s, firm, who, mandate_id=str(m.id), model="Successor", reason="Core is retiring")
    await mg.record_retirement(s, firm, res, model="Core", step="retired", document="Minutes 13", reason="No follower left")
    check("the followed model finished retiring", (core.retired_on, await mg.followers(s, firm_id=firm.id, model_id=core.id)), (today, []))
    kept = await mc.view(s, firm, campaign, role=R.COMPLIANCE, user_id=users["cora"].id)
    check("the campaign's record still reads each client", (len(kept["rows"]), any(not m["follows"] for m in kept["rows"])), (12, True))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
