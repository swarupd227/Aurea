"""Model portfolios as versioned, committee-approved products (B-431).

    python -m tests.verify_model_governance

Against a throwaway SQLite database, with the model and the research store stubbed, this checks that:

  - research or the portfolio team proposes a version and a different person of those roles approves it; nobody else,
    an administrator included, and every write is behind a card that writes nothing;
  - approving writes the lines to the model, which then refuses direct edits and deletion, while an ungoverned model
    keeps both and rebalances exactly as before;
  - the change class is worked from what differs, versions are added and never edited, and the planning vintage is
    referenced as it is on file, or said to be missing;
  - a closed scheme cannot be a new line and the capacity ceiling holds;
  - the rebalancer works to the approved version and says which, a client's IPS still outranks it, each scheme is
    bought in the licence's plan, and a proposal worked to an earlier version is neither approved nor placed;
  - a quarterly review is recorded with its figures, and retirement runs by plan, then a second person, never while
    a mandate follows;
  - coverage counts only followers of approved versions; the read API and the demonstration seed behave.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents import drift_rebalancing as drift
from app.api import model_governance as route
from app.atlas import runtime
from app.atlas.base import AgentContext, Subject
from app.aurea_core import firm_time, ips, model_governance as mg, platform_admin, pre_advice, risk_profile
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, OPEN_VIEWS, TOOLS, ToolChangeState
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.assumptions import AssumptionSetVersion
from app.models.consent_registry import ConsentRecord
from app.models.engagement import Task
from app.models.enums import AgentKey, HumanAction, MarketType, UserRole
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Account, Household, Mandate, Person, RelationshipEdge
from app.models.identity import AuditEvent, User
from app.models.india_rem_e import AgreementContent
from app.models.model_governance import ModelVersion, ModelVersionEvent
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.shelf import ProductDecision
from app.models.tenant import Firm
from app.models.trading import Order

PASS, FAIL = [], []
R = UserRole
TOOLS_HERE = ("read_model", "propose_model_version", "decide_model_version", "record_model_review", "retire_model")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str,
                  exc=(ExecutorError, mg.ModelError, platform_admin.AdminError, pre_advice.PreAdviceError)) -> None:
    try:
        await coro
    except exc as e:
        said = str(e)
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

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            zero = {"fee_bps": 0, "fee_minimum": 0}
            india = Firm(id=uuid.uuid4(), name="Ganga", slug="ganga", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                         settings={"timezone": "Asia/Kolkata", "demonstration": True, "execution": zero,
                                   "licences": ["investment_adviser", "pms_discretionary", "mutual_fund_distributor"]})
            other = Firm(id=uuid.uuid4(), name="Other", slug="other", jurisdiction="IN", base_currency="INR",
                         settings={"timezone": "Asia/Kolkata"})
            s.add_all([india, other])
            await s.flush()
            today = firm_time.today(india)
            users = {}
            for key, role, f in (("res", R.RESEARCH_CIO, india), ("res2", R.RESEARCH_CIO, india), ("pm", R.PORTFOLIO_TEAM, india),
                                 ("ann", R.ADVISER, india), ("para", R.PARAPLANNER, india), ("cora", R.COMPLIANCE, india),
                                 ("ops", R.OPERATIONS, india), ("lead", R.BRANCH_LEADER, india), ("adm", R.ADMIN, india),
                                 ("cli", R.CLIENT, india), ("opm", R.PORTFOLIO_TEAM, other)):
                users[key] = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t.test", full_name=key.title(), hashed_password="x",
                                  role=role, is_active=True)
                s.add(users[key])
            await s.flush()
            res, pm, ann, adm = users["res"], users["pm"], users["ann"], users["adm"]

            def ex(u):
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            async def card(u, tool, inputs) -> dict[str, str]:
                return {r["label"]: r["value"] for r in (await ex(u).preview_change(tool, inputs))["rows"]}

            async def count(table, *where) -> int:
                return (await s.execute(select(func.count()).select_from(table).where(*where))).scalar_one()

            async def instrument(symbol, cls, f=india, tags=None, name=None, close=100):
                i = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol=symbol, name=name or symbol, asset_class=cls,
                               market_type=MarketType.PUBLIC, currency=f.base_currency,
                               values_tags={"tax_class": "listed_equity" if cls == "equity" else "specified_fund", **(tags or {})})
                s.add(i)
                await s.flush()
                s.add(Price(firm_id=f.id, instrument_id=i.id, as_of=today, close=close, currency=f.base_currency, source="yahoo", is_real=True))
                return i

            eq = await instrument("EQ", "equity")
            eq2 = await instrument("EQ2", "equity")
            eq3 = await instrument("EQ3", "equity")
            closed = await instrument("SHUT", "equity")
            debt = await instrument("DEBT", "fixed_income")
            debt2 = await instrument("DEBT2", "fixed_income")
            old = await instrument("OLD", "equity")

            async def model(name, lines, f=india):
                m = ModelPortfolio(id=uuid.uuid4(), firm_id=f.id, name=name, drift_band=0.05)
                s.add(m)
                await s.flush()
                for inst, weight in lines:
                    s.add(TargetAllocation(firm_id=f.id, model_id=m.id, asset_class=inst.asset_class, target_weight=weight,
                                           instrument_id=inst.id))
                await s.flush()
                return m

            core = await model("Core Balanced", [(eq, 0.5), (debt, 0.5)])
            spare = await model("Spare", [(eq, 0.6), (debt, 0.4)])
            theirs = await model("Their model", [(await instrument("OEQ", "equity", other), 1.0)], other)

            async def family(name, adviser=ann):
                h = Household(id=uuid.uuid4(), firm_id=india.id, name=name, values={})
                s.add(h)
                await s.flush()
                p = Person(id=uuid.uuid4(), firm_id=india.id, household_id=h.id, full_name=f"{name} Person",
                           profile={"tax": {"regime": "new", "marginal_rate": 0.30, "annual_income": 6_000_000}})
                s.add(p)
                await s.flush()
                s.add(RelationshipEdge(firm_id=india.id, kind="adviser", from_type="user", from_id=adviser.id, to_type="person", to_id=p.id))
                # What an Indian adviser needs on file before advising (pre_advice): this suite is about the model.
                await risk_profile.submit(s, h.id, {q["key"]: q["options"][1] for q in risk_profile.QUESTIONS},
                                          firm_id=india.id, by="test", role="adviser")
                for kind in ("advisory_agreement", "ai_use_disclosure", "investor_charter", "risk_profile"):
                    s.add(ConsentRecord(firm_id=india.id, household_id=h.id, kind=kind, status="granted", given_by=name,
                                        given_on=today, method="e_signature", evidence="Signed pack", recorded_by="test"))
                s.add(AgreementContent(firm_id=india.id, household_id=h.id, annexure_a=True, mitc=True, source="person",
                                       source_document="Signed pack", recorded_by="test"))
                await s.flush()
                return h, p

            async def mandate(person, name, model_id, track="pms_discretionary", capacity="high", holdings=(), cash=0):
                m = Mandate(id=uuid.uuid4(), firm_id=india.id, person_id=person.id, name=name, mandate_type="advisory",
                            model_portfolio_id=model_id, suitability={"capacity_for_loss": capacity},
                            constraints={"service_track": track})
                s.add(m)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=india.id, mandate_id=m.id, name=f"{name} demat", currency="INR",
                            custodian="CDSL", cash_balance=cash)
                s.add(a)
                await s.flush()
                for inst, units in holdings:
                    h = Holding(id=uuid.uuid4(), firm_id=india.id, account_id=a.id, instrument_id=inst.id, quantity=units,
                                market_value=units * 100, cost_basis=units * 90)
                    s.add(h)
                    await s.flush()
                    s.add(TaxLot(firm_id=india.id, holding_id=h.id, quantity=units, cost_per_unit=90, acquired_on=today - timedelta(days=800)))
                await s.flush()
                return m, a

            _, asha = await family("Rao")
            _, bina = await family("Bose")
            pms, _ = await mandate(asha, "Asha managed", core.id, holdings=[(old, 500), (eq, 400), (debt, 100)])
            adv, _ = await mandate(bina, "Bina advised", core.id, track="investment_adviser", holdings=[(eq, 800), (debt, 200)])
            loose, _ = await mandate(bina, "Bina unmodelled", None, holdings=[(eq, 1000)])
            await s.flush()

            async def run(m):
                await runtime.run_agent(s, firm=india, agent_key=AgentKey.DRIFT_REBALANCING, subject=Subject("mandate", m.id, m.name),
                                        trigger="manual", require_human=True)
                await s.flush()
                return (await s.execute(select(Recommendation).where(
                    Recommendation.subject_id == m.id, Recommendation.agent_key == AgentKey.DRIFT_REBALANCING,
                    Recommendation.status == "proposed"))).scalar_one()

            async def sense(m):
                ctx = AgentContext(session=s, firm=india, run=None, tier=None, guardrails={}, config={},
                                   subject=Subject("mandate", m.id, m.name))
                return await drift.DriftRebalancingAgent().sense(ctx)

            def orders(rec):
                return sorted((o["side"], o["symbol"], o["quantity"]) for o in rec.payload["order_set"])

            async def live(m):
                rows = (await s.execute(select(Instrument.symbol, TargetAllocation.target_weight)
                                        .join(Instrument, Instrument.id == TargetAllocation.instrument_id)
                                        .where(TargetAllocation.model_id == m.id))).all()
                return sorted((sym, round(float(w), 5)) for sym, w in rows)

            async def approve_rec(rec, action=HumanAction.APPROVE):
                return await runtime.decide(s, firm=india, recommendation=rec, action=action, actor_id=pm.id, actor_label="pm@t.test")

            print("\n=== An ungoverned model is as before ===")
            before_rec = await run(pms)
            before_orders = orders(before_rec)
            check("a proposal on an ungoverned model carries no version", before_rec.payload.get("model_version"), None)
            await platform_admin.set_model_targets(s, india, pm, spare.id, [
                {"asset_class": "equity", "target_weight": 0.55}, {"asset_class": "fixed_income", "target_weight": 0.45}])
            check("its weights are edited directly", await live(spare), [("DEBT", 0.45), ("EQ", 0.55)])
            overview = await ex(res).execute("read_model", {})
            check("nothing is inside an approved version yet",
                  (overview["coverage"]["share"], overview["coverage"]["covered_mandates"], overview["coverage"]["mandates"]), (0.0, 0, 3))
            check("and every model reads ungoverned", {m["state"] for m in overview["models"]}, {"ungoverned"})

            print("\n=== Who may, and the card ===")
            terms = {"model": "Core Balanced", "pack": "The committee puts forward what the model holds today.",
                     "pack_document": "Pack of the October committee"}
            shown = await card(res, "propose_model_version", terms)
            check("the card names the version and what it changes", (shown["Version"], shown["Change"], shown["Line EQ"]),
                  ("v1", "First version", "equity, 50.0%, unchanged"))
            check("no assumption version on file is said", shown["Assumptions"],
                  "No planning assumption version is on file, so none is referenced")
            check("and who follows", shown["Followers"].startswith("2 mandate(s)"), True)
            check("a card writes nothing", (await count(ModelVersion), await count(ModelVersionEvent), core.governed), (0, 0, False))
            for who in ("ann", "para", "cora", "ops", "lead", "adm"):
                await refused(f"{who} proposes nothing", mg.propose(s, india, users[who], **terms), "portfolio team or research")
                await refused(f"{who} is shown no card", ex(users[who]).preview_change("propose_model_version", terms), "portfolio team or research")
            for tool in TOOLS_HERE[1:]:
                check(f"{tool} pauses and is research's and the portfolio team's",
                      (TOOLS[tool].change_state, TOOLS[tool].roles_required),
                      (ToolChangeState.PAUSE_FOR_CONFIRMATION, {R.PORTFOLIO_TEAM, R.RESEARCH_CIO}))
            check("a client holds none of them", [t for t in TOOLS_HERE if t in CLIENT_TOOLS or R.CLIENT in TOOLS[t].roles_required], [])
            await refused("the route refuses a client", route.ReaderDep.dependency(users["cli"]), "insufficient", exc=(HTTPException,))
            check("and admits staff", (await route.ReaderDep.dependency(users["cora"])).id, users["cora"].id)
            await refused("another firm's portfolio team finds no such model",
                          ex(users["opm"]).preview_change("propose_model_version", terms), "no model here")
            await refused("nor reads it by id", ex(users["opm"]).execute("read_model", {"model": str(core.id)}), "no model here")
            await refused("a thin case", mg.prepare_proposal(s, india, res, **{**terms, "pack": "ok"}), "case for the version")
            await refused("no pack named", mg.prepare_proposal(s, india, res, **{**terms, "pack_document": ""}), "proposal pack")
            await refused("an unknown vintage", mg.prepare_proposal(s, india, res, **terms, vintage="2031.1"),
                          "No planning assumption version carries", "none")

            print("\n=== Proposing and approving ===")
            done = await ex(res).execute("propose_model_version", terms)
            check("one version waits and the model is untouched",
                  (done["state"], done["pending"]["label"], done["in_force"], core.governed, await live(core)),
                  ("ungoverned", "v1", None, False, [("DEBT", 0.5), ("EQ", 0.5)]))
            check("no vintage is filled in", (done["pending"]["assumption_version"], done["pending"]["vintage"]), (None, None))
            await refused("one waits at a time", mg.prepare_proposal(s, india, pm, **terms), "waiting for a decision")
            ok = {"model": "Core Balanced", "decision": "approve", "minutes_document": "Minutes of the October committee"}
            await refused("the proposer cannot approve: the card", ex(res).preview_change("decide_model_version", ok), "You proposed")
            await refused("nor the write", mg.decide(s, india, res, **ok), "different person")
            await refused("an administrator cannot", ex(adm).preview_change("decide_model_version", ok), "portfolio team or research")
            await refused("approval needs minutes", mg.prepare_decision(s, india, pm, model="Core Balanced", decision="approve"), "minutes")
            await refused("no meeting before the proposal", mg.prepare_decision(s, india, pm, **ok, meeting_on=today - timedelta(days=1)),
                          "not approved before")
            await refused("nor in the future", mg.prepare_decision(s, india, pm, **ok, meeting_on=today + timedelta(days=1)), "future")
            await platform_admin.set_model_targets(s, india, pm, core.id, [
                {"asset_class": "equity", "target_weight": 0.6}, {"asset_class": "fixed_income", "target_weight": 0.4}])
            await refused("a model edited since the proposal is not approved", mg.prepare_decision(s, india, pm, **ok), "has changed since")
            await platform_admin.set_model_targets(s, india, pm, core.id, [
                {"asset_class": "equity", "target_weight": 0.5}, {"asset_class": "fixed_income", "target_weight": 0.5}])
            shown = await card(users["res2"], "decide_model_version", ok)
            check("the second research person is shown the card", (shown["Proposed"].startswith("Res, "), "changes only through" in shown["Effect"]),
                  (True, True))
            done = await ex(pm).execute("decide_model_version", ok)
            check("approved, governed, by the second person",
                  (done["state"], done["in_force"]["label"], done["in_force"]["decided_by"], done["in_force"]["proposed_by"]),
                  ("governed", "v1", "Pm", "Res"))
            check("approved lines equal live targets", sorted((l["symbol"], l["target_weight"]) for l in done["lines"]), await live(core))
            await refused("decided once", mg.prepare_decision(s, india, users["res2"], **ok), "waiting for a decision")
            check("on the ledger and the audit log", (
                await count(LedgerEntry, LedgerEntry.event_type == "model_version_approved"),
                await count(AuditEvent, AuditEvent.event_type == "model_portfolio.approved")), (1, 1))
            task = (await s.execute(select(Task).where(Task.source == mg.REVIEW_TASK_SOURCE))).scalars().one()
            check("the quarterly review is scheduled for the proposer", (task.due_date, task.assigned_to, str(task.status)),
                  (mg._add_months(today, 3), res.id, "open"))
            check("three months clamps to the month's end", mg._add_months(date(2026, 11, 30), 3), date(2027, 2, 28))

            print("\n=== A governed model changes only through a version ===")
            new = [{"asset_class": "equity", "target_weight": 0.7}, {"asset_class": "fixed_income", "target_weight": 0.3}]
            await refused("direct targets: the card", ex(pm).preview_change("set_model_targets", {"model_id": str(core.id), "targets": new}),
                          "governed model")
            await refused("direct targets: the route's write", platform_admin.set_model_targets(s, india, pm, core.id, new), "governed model")
            await refused("an administrator too", platform_admin.set_model_targets(s, india, adm, core.id, new), "governed model")
            await refused("its band", ex(pm).preview_change("save_model_portfolio", {"model_id": str(core.id), "drift_band": 0.1}), "governed model")
            await refused("its benchmark", platform_admin.save_model_portfolio(s, india, pm, model_id=core.id, benchmark_symbol="EQ"), "governed model")
            await refused("its name", platform_admin.save_model_portfolio(s, india, pm, model_id=core.id, name="Renamed"), "governed model")
            await refused("deleting it", ex(pm).preview_change("delete_model_portfolio", {"model_id": str(core.id)}), "on record")
            check("untouched", (await live(core), float(core.drift_band), core.name), ([("DEBT", 0.5), ("EQ", 0.5)], 0.05, "Core Balanced"))
            admin_view = {m["name"]: m for m in await platform_admin.list_model_portfolios(s, india)}
            check("the admin list says which is governed",
                  [(admin_view[n]["governed"], admin_view[n]["version_label"]) for n in ("Core Balanced", "Spare")],
                  [(True, "v1"), (False, None)])
            await platform_admin.set_model_targets(s, india, pm, spare.id, new)
            check("another ungoverned model still takes a direct edit", await live(spare), [("DEBT", 0.3), ("EQ", 0.7)])

            print("\n=== The rebalancer works to the approved version ===")
            await refused("a proposal worked out before the version is not approved", approve_rec(before_rec),
                          "Nothing was approved", "Core Balanced v1")
            rec = await run(pms)
            # B-432: governed, the holding on no line (OLD) is what stands above its target, so it is what is sold.
            check("ungoverned, the class sale takes the smallest gain first", [o[1] for o in before_orders if o[0] == "sell"], ["EQ"])
            check("governed on the same lines, the off-model holding is sold first and the same value bought",
                  ([o[1] for o in orders(rec) if o[0] == "sell"], [o for o in orders(rec) if o[0] == "buy"]),
                  (["OLD"], [o for o in before_orders if o[0] == "buy"]))
            stamp = rec.payload["model_version"]
            check("the proposal says which version", (stamp["model"], stamp["label"], stamp["version"]), ("Core Balanced", "v1", 1))
            check("in its summary and rationale", ("Model: Core Balanced v1." in rec.summary, "approved version v1" in rec.rationale), (True, True))
            shown = await card(pm, "decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"})
            check("the approval card names it", shown["Model version"], "Core Balanced v1")
            trades = ex(pm)._proposed_trades(rec)
            check("and so does the proposal read", trades["model_version"]["label"], "v1")
            row = (await s.execute(select(TargetAllocation).where(TargetAllocation.model_id == core.id,
                                                                  TargetAllocation.asset_class == "equity"))).scalar_one()
            row.target_weight = 0.9
            await s.flush()
            check("it reads the version, not a row written beside it", (await sense(pms))["target_weights"], {"equity": 0.5, "fixed_income": 0.5})
            row.target_weight = 0.5
            await s.flush()
            consented = await run(adv)
            await approve_rec(consented)
            check("on the adviser's track the approval waits for consent",
                  (str(consented.status), consented.payload["client_consent"]["status"]), ("approved", "awaiting"))

            print("\n=== The next version: what it changes, and what refuses it ===")
            s.add(ProductDecision(firm_id=india.id, instrument_id=closed.id, status="closed", rationale="Closed by research",
                                  document="Due diligence paper", reviewed_on=today, decided_by="res", decided_by_role="research_cio"))
            await s.flush()

            def lines(*rows):
                return [{"symbol": sym, "target_weight": w, **extra} for sym, w, extra in rows]

            base = {"model": "Core Balanced", "pack": "Moves part of the equity line to a second scheme.", "pack_document": "Pack of November"}
            scheme = lines(("EQ", 0.2, {}), ("EQ2", 0.3, {"role": "satellite", "substitute": "EQ3", "band": 0.02}), ("DEBT", 0.5, {}))
            for label, change, say in (
                    ("a closed scheme as a new line", {"lines": lines(("SHUT", 0.5, {}), ("DEBT", 0.5, {}))}, "closed to new money"),
                    ("or as a new substitute", {"lines": lines(("EQ", 0.5, {"substitute": "SHUT"}), ("DEBT", 0.5, {}))}, "closed to new money"),
                    ("weights short of one", {"lines": lines(("EQ", 0.5, {}), ("DEBT", 0.4, {}))}, "sum to 1.0"),
                    ("a scheme twice", {"lines": lines(("EQ", 0.5, {}), ("EQ", 0.5, {}))}, "twice"),
                    ("a symbol not held", {"lines": lines(("NOPE", 1.0, {}))}, "NOPE"),
                    ("a class that is not the scheme's", {"lines": lines(("EQ", 1.0, {"asset_class": "fixed_income"}))}, "on file"),
                    ("a class line with no scheme", {"lines": [{"asset_class": "equity", "target_weight": 1.0}]}, "Name the scheme"),
                    ("a substitute of another class", {"lines": lines(("EQ", 0.5, {"substitute": "DEBT2"}), ("DEBT", 0.5, {}))}, "like its line"),
                    ("a line as its own substitute", {"lines": lines(("EQ", 0.5, {"substitute": "EQ"}), ("DEBT", 0.5, {}))}, "another scheme"),
                    ("another firm's scheme", {"lines": lines(("OEQ", 1.0, {}))}, "OEQ")):
                await refused(label, ex(res).preview_change("propose_model_version", {**base, **change}), say)
            pms.suitability = {"capacity_for_loss": "low"}
            await s.flush()
            await refused("more equity than a follower can bear",
                          mg.prepare_proposal(s, india, res, **base, lines=lines(("EQ", 0.8, {}), ("DEBT", 0.2, {}))), "capacity")
            pms.suitability = {"capacity_for_loss": "high"}
            await s.flush()
            s.add(AssumptionSetVersion(firm_id=india.id, version=1, figures={}, sources={}, changed=[], reason="test",
                                       made_by_name="Res", refresh={}, vintage="2026.4", vintage_on=today))
            await s.flush()
            stands = await ex(users["cora"]).execute("read_model", {"model": "Core Balanced"})
            check("assumptions recorded since are shown as moved on",
                  (stands["vintage"]["built_on"], stands["vintage"]["latest_version"], stands["vintage"]["moved_on"]), (None, 1, True))
            await ex(res).execute("propose_model_version", {**base, "lines": scheme, "label": "v2"})
            waiting = (await mg.view(s, india, core))["pending"]
            check("the vintage in force is referenced", (waiting["assumption_version"], waiting["vintage"]), (1, "2026.4"))
            check("a split inside a class is a scheme change",
                  (waiting["change_class"], waiting["changes"]["class_weights"], waiting["changes"]["schemes"]), ("scheme", False, True))
            await refused("rejecting needs a reason", mg.prepare_decision(s, india, pm, model="Core Balanced", decision="reject"), "why")
            await ex(res).execute("decide_model_version", {"model": "Core Balanced", "decision": "reject", "reason": "Withdrawn to add the minutes"})
            check("the proposer may withdraw it, and it stays on record", (
                [(v["label"], v["status"]) for v in (await mg.view(s, india, core))["versions"]], await live(core)),
                ([("v2", "rejected"), ("v1", "approved")], [("DEBT", 0.5), ("EQ", 0.5)]))
            await ex(res).execute("propose_model_version", {**base, "lines": scheme, "label": "v2"})
            shut = ProductDecision(firm_id=india.id, instrument_id=eq2.id, status="closed", rationale="Closed meanwhile",
                                   document="Due diligence paper", reviewed_on=today, decided_by="res", decided_by_role="research_cio")
            s.add(shut)
            await s.flush()
            await refused("a scheme closed since it was proposed stops the approval",
                          mg.prepare_decision(s, india, pm, model="Core Balanced", decision="approve", minutes_document="Minutes two"),
                          "closed to new money")
            await s.delete(shut)
            await s.flush()
            await ex(pm).execute("decide_model_version", {"model": "Core Balanced", "decision": "approve", "minutes_document": "Minutes two"})
            check("the new lines are live", await live(core), [("DEBT", 0.5), ("EQ", 0.2), ("EQ2", 0.3)])
            statuses = [(v["version"], v["status"]) for v in (await mg.view(s, india, core))["versions"]]
            check("the earlier one is superseded, none edited", statuses, [(3, "approved"), (2, "rejected"), (1, "superseded")])
            tasks = (await s.execute(select(Task).where(Task.source == mg.REVIEW_TASK_SOURCE))).scalars().all()
            check("the earlier version's review task is replaced", sorted(str(t.status) for t in tasks), ["dismissed", "open"])

            print("\n=== A proposal worked to an earlier version ===")
            await runtime.client_response(s, firm=india, recommendation=consented, given=True, channel="email",
                                          evidence_ref="Email of today", note=None, actor_label="ann@t.test")
            result = consented.payload["execution_result"]
            check("nothing is placed after consent", (result["executed"], await count(Order, Order.recommendation_id == consented.id)), (False, 0))
            check("and it says why", ("Nothing was placed" in result["note"], "Core Balanced v2" in result["note"]), (True, True))
            await refused("an open one is refused on the card", ex(pm).preview_change(
                "decide_recommendation", {"recommendation_id": str(rec.id), "action": "approve"}), "Nothing was approved", "v2")
            await refused("and at approval", approve_rec(rec), "worked to Core Balanced v1")
            check("and stays open", (str(rec.status), await count(Order, Order.recommendation_id == rec.id)), ("proposed", 0))
            check("it can still be dismissed", (await card(pm, "decide_recommendation", {
                "recommendation_id": str(rec.id), "action": "dismiss"}))["Decision"].startswith("Dismiss"), True)
            fresh = await run(pms)
            check("a fresh run is worked to the new version", (fresh.id == rec.id, fresh.payload["model_version"]["label"]), (True, "v2"))
            await approve_rec(fresh)
            check("and is placed", await count(Order, Order.recommendation_id == fresh.id) > 0, True)
            _, esha = await family("Esha")
            cash_only, _ = await mandate(esha, "Esha cash", core.id, cash=100000)
            check("an under-weight class is bought in each of the version's lines of it, in proportion (B-432)",
                  [(o[1], o[2]) for o in orders(await run(cash_only))], [("DEBT", 500.0), ("EQ", 200.0), ("EQ2", 300.0)])
            cash_only.is_active = False
            await s.flush()

            print("\n=== The client's IPS still outranks the model ===")
            _, chitra = await family("Chitra")
            held, _ = await mandate(chitra, "Chitra managed", core.id, holdings=[(eq, 900), (debt, 100)])
            await ips.record(s, held.id, firm_id=india.id, accepted_on=today, document="Signed IPS", by="ann", role="adviser",
                             targets={"equity": 0.3, "fixed_income": 0.7}, drift_band=0.05)
            seen = await sense(held)
            check("targets and band are the IPS's, the version names what to buy",
                  (seen["target_weights"], seen["ips"]["version"], seen["model_version"]["label"],
                   sorted(p["symbol"] for p in seen["model_picks"])),
                  ({"equity": 0.3, "fixed_income": 0.7}, 1, "v2", ["DEBT", "EQ2"]))
            watched = (await mg.view(s, india, core))["monitoring"]
            check("monitoring measures it against its IPS",
                  [(m["measured_against"], m["outside"]) for m in watched["mandates"] if m["mandate"] == "Chitra managed"], [("ips", True)])

            print("\n=== Each scheme in the licence's plan ===")
            direct = await instrument("FLEXI-D", "equity", tags={"fund_plan": "direct", "scheme": "Invented Flexi"}, name="Invented Flexi - Direct Plan - Growth")
            regular = await instrument("FLEXI-R", "equity", tags={"fund_plan": "regular", "scheme": "Invented Flexi"}, name="Invented Flexi - Regular Plan - Growth")
            alone = await instrument("SOLO-D", "fixed_income", tags={"fund_plan": "direct", "scheme": "Invented Solo"}, name="Invented Solo - Direct Plan - Growth")
            funds = await model("Funds", [(direct, 0.5), (alone, 0.5)])
            await mg.propose(s, india, res, model="Funds", pack="Two invented schemes, as the model holds them.", pack_document="Pack three")
            await mg.decide(s, india, pm, model="Funds", decision="approve", minutes_document="Minutes three")
            _, dev = await family("Dev")
            sold, _ = await mandate(dev, "Dev distributed", funds.id, track="mutual_fund_distributor", cash=100000)
            paid, _ = await mandate(dev, "Dev advised", funds.id, track="investment_adviser", cash=100000)
            approved = await mg.for_mandate(s, firm_id=india.id, mandate=sold)
            got = await mg.resolve_lines(s, india, sold, approved)
            check("a distributor's line resolves to the regular plan, and one with none says so",
                  sorted((r.line.symbol, r.symbol, bool(r.note)) for r in got), [("FLEXI-D", "FLEXI-R", True), ("SOLO-D", None, True)])
            check("an adviser's keeps the direct plan", sorted(r.symbol for r in await mg.resolve_lines(s, india, paid, approved)),
                  ["FLEXI-D", "SOLO-D"])
            check("the rebalancer buys the licence's plan", [sorted(p["symbol"] for p in (await sense(m))["model_picks"]) for m in (sold, paid)],
                  [["FLEXI-R"], ["FLEXI-D", "SOLO-D"]])
            assert regular.id

            print("\n=== Coverage counts only followers of approved versions ===")
            own, _ = await mandate(chitra, "Chitra own model", spare.id, holdings=[(eq, 500)])
            cover = await mg.coverage(s, india)
            books = {"inside": 0.0, "out": {}}
            for r in cover["residue"]:
                books["out"][r["mandate"]] = r["why"]
            check("the residue is named, with why", books["out"], {"Bina unmodelled": "no model", "Chitra own model": "model not governed"})
            check("covered plus residue is the whole", round(cover["covered_value"] + sum(r["value"] for r in cover["residue"]), 2),
                  cover["total_value"])
            check("and counts mandates", (cover["covered_mandates"], cover["mandates"]), (5, 7))
            nobody = await mg.coverage(s, Firm(id=uuid.uuid4(), name="Empty", slug="empty", base_currency="INR", settings={}))
            check("nothing managed is not assessed", nobody["share"], None)

            print("\n=== The read API ===")
            versions = await mg.approved_versions(s, firm_id=india.id, model_id=core.id)
            check("every approved version, oldest first", [(a.label, a.version, a.schemes_changed, a.class_weights_changed) for a in versions],
                  [("v1", 1, False, False), ("v2", 3, True, False)])
            now = await mg.in_force(s, firm_id=india.id, model_id=core.id)
            sat = next(l for l in now.lines if l.symbol == "EQ2")
            check("lines with role, substitute and band, and what they replaced",
                  (sat.role, sat.substitute_symbol, sat.band, sorted(l.symbol for l in now.previous_lines), now.class_weights()),
                  ("satellite", "EQ3", 0.02, ["DEBT", "EQ"], {"equity": 0.5, "fixed_income": 0.5}))
            check("a version by id", (await mg.approved_version(s, firm_id=india.id, version_id=versions[0].version_id)).label, "v1")
            check("followers", len(await mg.followers(s, firm_id=india.id, model_id=core.id)), 3)
            check("another firm reads none of it", (await mg.in_force(s, firm_id=other.id, model_id=core.id),
                  await mg.approved_version(s, firm_id=other.id, version_id=now.version_id)), (None, None))
            check("a line carries its band as not enforced", len((await mg.view(s, india, core))["not_enforced"]), 1)
            kept = await mg.prepare_proposal(s, india, res, **{**base, "label": "v3"})
            check("lines left out carry what stands, roles included",
                  (kept["change_class"], next(l for l in kept["lines"] if l["symbol"] == "EQ2")["role"]), ("restatement", "satellite"))
            cleared = await mg.prepare_proposal(s, india, res, **{**base, "label": "v3"}, lines=lines(
                ("EQ", 0.2, {}), ("EQ2", 0.3, {"substitute": "none"}), ("DEBT", 0.5, {})))
            check("a role left out is carried, a substitute said none is cleared",
                  [(l["role"], l["substitute_symbol"]) for l in cleared["lines"] if l["symbol"] == "EQ2"], [("satellite", None)])
            check("which is a change of terms", cleared["change_class"], "terms")
            moved = await mg.prepare_proposal(s, india, res, **{**base, "label": "v3"}, drift_band=0.04,
                                              lines=lines(("EQ", 0.4, {}), ("DEBT", 0.6, {})))
            check("moved class weights are an allocation change", moved["change_class"], "allocation")
            await refused("a label already approved", mg.prepare_proposal(s, india, res, **{**base, "label": "V2"}), "already has a version")

            print("\n=== The quarterly review ===")
            review = {"model": "Core Balanced", "document": "Quarterly pack of today", "outcome": "no_change"}
            await refused("an adviser records none", ex(ann).preview_change("record_model_review", review), "portfolio team or research")
            await refused("a change needs saying", mg.prepare_review(s, india, pm, **{**review, "outcome": "change_needed"}), "what needs to change")
            await refused("not dated before the approval", mg.prepare_review(s, india, pm, **review, reviewed_on=today - timedelta(days=1)), "before it")
            shown = await card(pm, "record_model_review", review)
            check("the card shows the figures", (shown["Outside the band today"].endswith("of 3"), "Held outside the model today" in shown), (True, True))
            check("and writes nothing", await count(ModelVersionEvent, ModelVersionEvent.kind == "reviewed"), 0)
            done = await ex(pm).execute("record_model_review", review)
            check("recorded with the figures as they stood",
                  (done["reviews"][0]["by"], done["reviews"][0]["figures"]["followers"], done["review"]["next_due"], done["review"]["overdue"]),
                  ("Pm", 3, mg._add_months(today, 3).isoformat(), False))
            open_reviews = (await s.execute(select(Task).where(Task.source == mg.REVIEW_TASK_SOURCE, Task.subject_label == "Core Balanced"))).scalars().all()
            check("the due task is done and the next raised", sorted(str(t.status) for t in open_reviews), ["dismissed", "done", "open"])
            old_events = (await s.execute(select(ModelVersionEvent).where(ModelVersionEvent.model_id == funds.id,
                                                                         ModelVersionEvent.kind == "approved"))).scalars().one()
            old_events.happened_on = today - timedelta(days=120)
            await s.flush()
            late = {m["name"]: m for m in (await mg.overview(s, india))["models"]}
            check("a review not recorded in a quarter reads overdue",
                  (late["Funds"]["review_overdue"], late["Core Balanced"]["review_overdue"]), (True, False))

            print("\n=== Retirement ===")
            plan = {"model": "Funds", "step": "retiring", "document": "Minutes four", "reason": "The schemes are being replaced",
                    "move_by": (today + timedelta(days=90)).isoformat(), "successor": "Core Balanced"}
            await refused("an ungoverned model is not retired", mg.prepare_retirement(s, india, pm, **{**plan, "model": "Spare"}), "not governed")
            await refused("completion needs a plan first", mg.prepare_retirement(s, india, pm, **{**plan, "step": "retired"}), "plan")
            await refused("the successor must be governed", mg.prepare_retirement(s, india, pm, **{**plan, "successor": "Spare"}), "not a governed model")
            await refused("an administrator retires nothing", ex(adm).preview_change("retire_model", plan), "portfolio team or research")
            shown = await card(pm, "retire_model", plan)
            check("the card names the followers", (shown["Followers"].startswith("2: "), "No mandate is moved" in shown["Effect"]), (True, True))
            done = await ex(pm).execute("retire_model", plan)
            check("retiring, still followed", (done["state"], done["retirement"]["successor"], done["monitoring"]["followers"]),
                  ("retiring", "Core Balanced", 2))
            move = (await s.execute(select(Task).where(Task.source == mg.RETIRE_TASK_SOURCE))).scalars().all()
            check("each follower's adviser has a task", sorted((t.assigned_to == ann.id, t.due_date, str(t.status)) for t in move),
                  [(True, today + timedelta(days=90), "open")] * 2)
            check("it takes no new mandate", funds.id in await mg.closed_to_new(s, firm_id=india.id), True)
            await refused("nor a new version", mg.prepare_proposal(s, india, res, model="Funds", pack="Another version of this model.",
                                                                    pack_document="Pack five"), "retiring")
            check("followers are still rebalanced to it", (await sense(sold))["model_version"]["label"], "v1")
            await refused("completion by the planner is refused", mg.prepare_retirement(s, india, pm, **{**plan, "step": "retired"}), "different person")
            await refused("retire is refused while followed", mg.prepare_retirement(s, india, res, **{**plan, "step": "retired"}), "still follow")
            await ex(pm).execute("retire_model", {**plan, "step": "withdraw", "reason": "Kept for another quarter"})
            check("withdrawn: open again, tasks dismissed",
                  (funds.id in await mg.closed_to_new(s, firm_id=india.id), sorted({str(t.status) for t in move})), (False, ["dismissed"]))
            await ex(pm).execute("retire_model", plan)
            sold.model_portfolio_id, paid.model_portfolio_id = core.id, core.id
            await s.flush()
            done = await ex(res).execute("retire_model", {**plan, "step": "retired", "reason": "No mandate follows it"})
            check("retired by a second person", (done["state"], done["retired_on"]), ("retired", today.isoformat()))
            await refused("a retired model is not reviewed", mg.prepare_review(s, india, pm, **{**review, "model": "Funds"}), "retired")
            await refused("nor deleted", platform_admin.delete_model_portfolio(s, india, pm, funds.id), "on record")
            paid.model_portfolio_id = funds.id
            await s.flush()
            check("a mandate left on a retired model is not rebalanced", (await sense(paid))["applicable"], False)
            check("and is in the residue", [r["why"] for r in (await mg.coverage(s, india))["residue"] if r["mandate"] == "Dev advised"],
                  ["model retired"])
            await platform_admin.delete_model_portfolio(s, india, pm, (await model("Unused", [(eq, 1.0)])).id)
            check("an unused ungoverned model is still deleted", await count(ModelPortfolio, ModelPortfolio.name == "Unused"), 0)

            print("\n=== Beside the conversation ===")
            check("the models view opens", OPEN_VIEWS["models"][0], "/studio/models")
            opened = await ex(res).execute("open_view", {"view": "models"})
            check("on its page", opened["view"], "/studio/models")
            read = await route.read(core.id, user=ann, firm=india, session=s)
            check("the page reads what the tool reads", (read["name"], (await route.overview(user=ann, firm=india, session=s))["kind"]),
                  ("Core Balanced", "models"))
            await refused("not another firm's", route.read(theirs.id, user=ann, firm=india, session=s), "not found", exc=(HTTPException,))

            print("\n=== The demonstration seed ===")
            from seed import india_demo, india_models

            demo = await india_demo.build(s, quotes=None)
            await s.flush()
            seeded = await mg.overview(s, demo)
            check("both models are v2026.4, labelled, on the demonstration vintage",
                  sorted((m["name"], m["state"], m["label"], m["vintage"], m["demonstration"]) for m in seeded["models"]),
                  [("Core Balanced", "governed", "v2026.4", "2026.4", True), ("Core Growth", "governed", "v2026.4", "2026.4", True)])
            rows = (await s.execute(select(ModelVersion).where(ModelVersion.firm_id == demo.id))).scalars().all()
            check("the pack says it is invented", all("Demonstration" in v.pack and "invented" in v.pack_document for v in rows), True)
            check("proposed and approved by different people", all(
                len({e.by_id for e in (await_events)}) == 2 for await_events in [
                    (await s.execute(select(ModelVersionEvent).where(ModelVersionEvent.model_id == v.model_id))).scalars().all()
                    for v in rows]), True)
            check("run again, nothing more", await india_models.add(s, demo), 0)
            check("no open proposal predates them", await india_models.unversioned_proposals(s, demo), 0)
            check("another firm gets none", await india_models.add(s, other), 0)
            for v in rows:
                for e in (await s.execute(select(ModelVersionEvent).where(ModelVersionEvent.version_id == v.id))).scalars().all():
                    await s.delete(e)
                await s.delete(v)
                (await s.get(ModelPortfolio, v.model_id)).governed = False
            await s.flush()
            growth = (await s.execute(select(ModelPortfolio).where(ModelPortfolio.firm_id == demo.id,
                                                                   ModelPortfolio.name == "Core Growth"))).scalar_one()
            growth.drift_band = 0.08
            await s.flush()
            report: list[str] = []
            check("a model a person changed is left alone and said", (await india_models.add(s, demo, report), len(report), growth.governed),
                  (1, 1, False))
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
