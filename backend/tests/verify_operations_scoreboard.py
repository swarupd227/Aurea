"""Prove India's operations scoreboard (B-481, L200-4 India section 9): the ten operating measures, each with its numerators,
denominators and the records behind them.

  - the ten measures are the document's, in its order;
  - an empty record reads not assessed and says what is missing, never nil and never a pass;
  - every figure equals a hand count of a seeded book, equals what its own module reads, and is the sum of the records
    listed under it, each of which is on file: each pass and miss is traced to a record;
  - no healthy-signal target is shown or judged against;
  - each role reads only the measures whose records it may read, an adviser their own households; a client and research are
    refused by the module, the tool and the route;
  - reading writes nothing, and the card and page open beside the conversation.

Runs against throwaway SQLite databases. Every record and figure is invented for the test.

    python -m tests.verify_operations_scoreboard
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import structlog
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import operations_scoreboard as routes
from app.aurea_core import (campaign_report, error_register as er, firm_time, holder_actions as ha, incidents, india_scoreboard,
                            mf_orders, model_campaign as mc, model_governance as mg, operations_scoreboard as ops, recon_queue as rq,
                            reconciliation as rc, sip_failures, statement_files as sf, txn_register as tr)
from app.core.db import Base, get_db, utcnow
from app.core.security import UserRole as R, get_current_user
from app.core.tools import CLIENT_TOOLS, OPEN_VIEWS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.follow_ups import FOLLOWS
from app.models.consent import TradeConsent
from app.models.enums import AgentKey
from app.models.governance import AgentRun, Recommendation
from app.models.india_batch_a import DebitMandate
from app.models.india_money import MandateDebit
from app.models.model_campaign import ModelCampaign, ModelCampaignMember
from app.models.portfolio import Instrument, ModelPortfolio, Price, TargetAllocation
from app.models.sip import Sip
from app.models.tenant import Firm
from app.models.trading import Order
from seed import ai_governance_backfill, india_demo
from tests.verify_holder_actions import World

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
NAME = "read_operations_scoreboard"
TEN = ["order_stp", "rejections", "nav_correctness", "mandate_sip", "campaign_completion", "recon", "corporate_actions", "payouts",
       "errors", "incident_readiness"]
LABELS = ["Order straight-through rate", "Rejection rate by cause", "NAV-correctness incidents", "Mandate and SIP health",
          "Consent-campaign completion", "Reconciliation match and aged breaks", "Corporate-action timeliness", "Payout SLA adherence",
          "Error count and cost", "Incident readiness"]
ROLES = {R.OPERATIONS, R.ADVISER, R.PARAPLANNER, R.PORTFOLIO_TEAM, R.COMPLIANCE, R.BRANCH_LEADER, R.ADMIN}


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (ExecutorError, ops.OperationsError) as e:
        ok = contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:150]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def by_key(result: dict) -> dict:
    return {m["key"]: m for m in result["metrics"]}


def figure(result: dict, metric: str, key: str):
    f = next((f for f in by_key(result)[metric]["figures"] if f["key"] == key), None)
    if f is None:
        return "absent"
    return (f["numerator"]["value"], f["denominator"]["value"]) if f["assessed"] else None


def figures(result: dict, metric: str) -> dict:
    return {f["key"]: figure(result, metric, f["key"]) for f in by_key(result)[metric]["figures"]}


def untraced(result: dict) -> list[str]:
    """The figures that are not the sum of the records listed under them."""
    out = []
    for m in result["metrics"]:
        for f in m["figures"]:
            if not f["assessed"]:
                continue
            got = tuple(sum(i["counts"].get(f["key"], [0, 0])[n] for i in m["items"]) for n in (0, 1))
            want = (f["numerator"]["value"], f["denominator"]["value"])
            if got != want:
                out.append(f"{m['key']}.{f['key']}: records give {got}, the figure says {want}")
    return out


def records_of(result: dict, metric: str, wanted: str) -> list[str]:
    return sorted(i["record"] for i in by_key(result)[metric]["items"] if i["result"] == wanted)


async def everything(s) -> dict:
    """Every row of every table, so that "writes nothing" means nothing."""
    await s.flush()
    return {t.name: sorted(repr(tuple(r)) for r in (await s.execute(select(t))).all()) for t in Base.metadata.sorted_tables}


async def keys_on_file(s) -> set[str]:
    out: set[str] = set()
    for table in Base.metadata.sorted_tables:
        if "id" in table.c:
            out |= {str(r[0]) for r in (await s.execute(select(table.c.id))).all()}
    return out


def month_before(today: date, back: int) -> str:
    year, month = today.year, today.month - back
    while month < 1:
        year, month = year - 1, month + 12
    return f"{year:04d}-{month:02d}"


# -- Wiring ------------------------------------------------------------------------------------------------------------

def wiring() -> None:
    print("\n=== The tool, who holds it, and where it opens ===")
    tool = TOOLS[NAME]
    check("it changes nothing", tool.change_state, ToolChangeState.NO)
    check("read by those who handle or supervise transactions", tool.roles_required, ROLES)
    check("a client and research hold it not", [r.value for r in (R.CLIENT, R.RESEARCH_CIO) if NAME in tools_for_role(r)]
          + (["client tools"] if NAME in CLIENT_TOOLS else []), [])
    check("the catalogue is the document's, in its order", [(m.key, m.label) for m in ops.METRICS], list(zip(TEN, LABELS)))
    for key, read in (("order_stp", "read_transaction_register"), ("rejections", "read_transaction_register"),
                      ("nav_correctness", "read_mf_orders"), ("mandate_sip", "read_sip_failures"), ("mandate_sip", "read_sip_mandates"),
                      ("campaign_completion", "read_model_campaign"), ("recon", "read_break_queue"),
                      ("corporate_actions", "read_corporate_actions"), ("errors", "read_errors"), ("incident_readiness", "read_incidents")):
        spec = next(m for m in ops.METRICS if m.key == key)
        # An administrator is admitted to every check, listed on the tool or not.
        check(f"{key} is read by nobody {read} refuses", sorted(r.value for r in spec.readers - TOOLS[read].roles_required - {R.ADMIN}), [])
    check("open_view opens it for its readers", OPEN_VIEWS.get("operations"),
          ("/studio/operations", "Operations scoreboard", ROLES - {R.ADMIN}))
    opener = TOOLS["open_view"]
    check("open_view names it, once", (opener.description.count("operations (India: the operations scoreboard)"),
                                       "operations," in opener.inputs[0].description), (1, True))
    check("the conversation offers next steps", NAME in FOLLOWS, True)
    check("it is on the AI inventory", NAME in {row[0] for row in ai_governance_backfill._TOOLS}, True)
    read = lambda p: (ROOT / p).read_text(encoding="utf-8")  # noqa: E731
    route = read("backend/app/api/operations_scoreboard.py")
    check("the route admits no client and no research",
          [w for w in ("CLIENT", "RESEARCH") if w in route.split("ReaderDep =", 1)[1].split("\n\n", 1)[0]], [])
    check("the route only reads", [w for w in ("router.post", "router.put", "router.delete") if w in route], [])
    check("the client's own view reads none of it", "operations_scoreboard" in read("backend/app/aurea_core/client_view.py"), False)
    check("the module writes nothing", [w for w in ("session.add(", ".flush()", ".commit()", "ledger.", ".delete(")
                                        if w in read("backend/app/aurea_core/operations_scoreboard.py")], [])
    check("the route is registered", "operations_scoreboard_api.router" in read("backend/app/api/router.py"), True)
    renderer = read("frontend/app/workspace/components/artifacts/ArtifactRenderer.tsx")
    panes = read("frontend/lib/paneViews.ts")
    check("the tool draws a card and opens the view", (f'case "{NAME}":' in renderer, f'case "{NAME}":' in panes,
          'base: "/studio/operations"' in panes), (True, True, True))
    nav = read("frontend/lib/nav.ts")
    check("the page is in the Money & trades section", '"/studio/operations"' in nav.split('key: "money"', 1)[1].split("] }", 1)[0], True)
    check("its menu entry is India's", 'market: "IN"' in next(l for l in nav.splitlines() if 'href: "/studio/operations"' in l), True)
    check("the pane and the page show one view", ("OperationsScoreboardView" in read("frontend/app/workspace/components/WorkPane.tsx"),
          "OperationsScoreboardView" in read("frontend/app/(app)/studio/operations/page.tsx")), (True, True))
    card = read("frontend/app/workspace/components/artifacts/OperationsScoreboardCard.tsx")
    check("the card shows numerators, denominators, records and what is missing", [w for w in (
        "operations-card", "operations-numerator", "operations-denominator", "operations-records", "operations-missing",
        "operations-not-assessed") if w not in card], [])


# -- The seeded book -----------------------------------------------------------------------------------------------------

async def story(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="India Operations", slug="in-ops", jurisdiction="IN", base_currency="INR",
                settings={"licences": ["investment_adviser"], "timezone": "Asia/Kolkata"})
    other = Firm(id=uuid.uuid4(), name="Else", slug="in-else", jurisdiction="IN", base_currency="INR",
                 settings={"licences": ["investment_adviser"], "timezone": "Asia/Kolkata"})
    kiwi = Firm(id=uuid.uuid4(), name="Kiwi", slug="nz-ops", jurisdiction="NZ", base_currency="NZD", settings={})
    s.add_all([firm, other, kiwi])
    await s.flush()
    w, o, n = World(s, firm), World(s, other), World(s, kiwi)
    for key, role in (("adviser", R.ADVISER), ("other_adviser", R.ADVISER), ("new_adviser", R.ADVISER), ("para", R.PARAPLANNER),
                      ("ops", R.OPERATIONS), ("pm", R.PORTFOLIO_TEAM), ("res", R.RESEARCH_CIO), ("compliance", R.COMPLIANCE),
                      ("lead", R.BRANCH_LEADER), ("admin", R.ADMIN), ("client", R.CLIENT)):
        await w.user(key, role)
    await o.user("ops", R.OPERATIONS)
    await o.user("compliance", R.COMPLIANCE)
    await n.user("ops", R.OPERATIONS)
    today = w.today
    for key, adviser in (("Asha", "adviser"), ("Bala", "other_adviser"), ("Chitra", None), ("Dev", None), ("Recon", None)):
        await w.client(key, adviser=adviser)
    users = w.users

    async def reading(who: str, world: World = w) -> dict:
        u = world.users[who]
        return await ops.view(s, world.firm, role=u.role, user_id=u.id)

    print("\n=== Nothing on file: ten measures, none assessed ===")
    empty = await reading("compliance")
    check("the ten, in the document's order", [m["key"] for m in empty["metrics"]], TEN)
    check("none is assessed", (empty["assessed"], [m["key"] for m in empty["metrics"] if m["assessed"]]), (0, []))
    every = [f for m in empty["metrics"] for f in m["figures"]]
    check("no figure carries a numerator, a denominator or a rate",
          [f["key"] for f in every if (f["numerator"], f["denominator"], f["rate"], f["said"]) != (None, None, None, "not assessed")], [])
    check("each says what is missing", [f["key"] for f in every if not f["missing"]], [])
    check("and lists no record", sum(len(m["items"]) for m in empty["metrics"]), 0)
    message = ops.said(empty)
    check("the conversation says not assessed for each, never a rate", ([label for label in LABELS if f"{label}: not assessed" not in message],
          "%" in message, " of 0" in message), ([], False, False))
    check("payouts say what is not built", "B-473" in by_key(empty)["payouts"]["missing"][0], True)

    # -- Fund orders and the transaction register -------------------------------------------------------------------
    fund = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="FUNDX", name="Fund X Direct", asset_class="equity", currency="INR",
                      values_tags={"amfi_code": "000009", "fund_plan": "direct"})
    share = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="CAMP", name="Campaign Ltd", asset_class="equity", currency="INR",
                       values_tags={})
    s.add_all([fund, share])
    await s.flush()
    day = today - timedelta(days=14)
    day -= timedelta(days=day.weekday())               # a Monday, so the rule's NAV day is the order's own
    minute = [0]

    async def order(key: str, inst, on: date, *, side="buy", rec=None, quantity=5) -> Order:
        minute[0] += 1
        at = datetime(on.year, on.month, on.day, 4, minute[0], tzinfo=timezone.utc)
        row = Order(firm_id=firm.id, account_id=w.accounts[key].id, instrument_id=inst.id, side=side, status="filled",
                    settlement_status="settled", quantity=quantity, filled_quantity=quantity, avg_fill_price=10, history=[],
                    lineage={}, recommendation_id=rec, created_at=at, completed_at=at)
        s.add(row)
        await s.flush()
        return row

    o1, o2, o3, o4 = (await order("Asha", fund, day), await order("Bala", fund, day), await order("Asha", fund, day),
                      await order("Chitra", fund, day))

    async def mf(row, nav: date, realised: date | None):
        await mf_orders.record(s, firm, R.OPERATIONS, by="ops", order_id=row.id, rail="bse_star_mf", rta="cams",
                               cutoff_rule="standard", order_on=day, order_time="10:00", funds_realised_on=realised,
                               nav_date_reported=nav, document="Registrar confirmation, test file")

    await mf(o1, day, day)
    await mf(o2, day + timedelta(days=1), day)
    await mf(o3, day, None)                            # a purchase with no day of realisation: not assessed

    async def step(**terms) -> str:
        got = await tr.record_step(s, firm, R.OPERATIONS, by=users["ops"].email, **terms)
        return got["recorded"].split(":")[0]

    sent_on = (today - timedelta(days=6)).isoformat()
    answered_on = (today - timedelta(days=4)).isoformat()

    async def submit(key: str, kind: str, label: str, rail="bse_star_mf", **more) -> str:
        return await step(step="submitted", kind=kind, rail=rail, household_id=str(w.homes[key].id), day=more.pop("day", sent_on),
                          document=f"Acknowledgement {label}, test file", **more)

    async def answer(ref: str, outcome: str, **more) -> None:
        await step(step=outcome, submission=ref, day=answered_on, document=f"Answer for {ref}, test file", **more)

    s1 = await submit("Asha", "purchase", "1")
    await answer(s1, "confirmed")
    s2 = await submit("Asha", "redemption", "2")
    await step(step="touch", submission=s2, touch="follow_up", day=sent_on, note="Rang the registrar")
    await answer(s2, "confirmed")
    s3 = await submit("Bala", "sip_registration", "3", "nse_nmf")
    await answer(s3, "rejected", cause="kyc")
    s4 = await submit("Bala", "bank_change", "4", "kfintech")
    await answer(s4, "rejected", cause="signature")
    s5 = await submit("Bala", "sip_registration", "5", "nse_nmf", resubmits=s3, day=answered_on)
    await answer(s5, "confirmed")
    s6 = await submit("Chitra", "nominee_change", "6", "cams")

    # -- Errors -----------------------------------------------------------------------------------------------------
    async def error(**terms) -> str:
        return (await er.record_error(s, firm, R.OPERATIONS, by=users["ops"].email, **terms))["recorded"]

    async def error_step(**terms) -> None:
        await er.record_step(s, firm, R.OPERATIONS, by=users["ops"].email, **terms)

    e1 = await error(error_class="missed_cut_off", summary="The fund order took the next day's NAV.", break_reference=str(o2.id),
                     break_kind="nav_break")
    e2 = await error(error_class="wrong_plan", summary="The wrong plan of the scheme was bought.", order_reference=str(o1.id))
    for ref in (e1, e2):
        await error_step(error=ref, kind="root_cause", root_cause="timing", note="The money reached the scheme late.")
    await error_step(error=e2, kind="cost", amount="120.50", document="Note of the charge, test file")

    # -- Mandates and SIPs ------------------------------------------------------------------------------------------
    async def mandate(key: str, ref: str, kind="registered", reason=None) -> None:
        s.add(DebitMandate(firm_id=firm.id, account_id=w.accounts[key].id, reference=ref, mandate_type="nach", kind=kind,
                           per_debit_limit=10000, starts_on=today - timedelta(days=200), status="active", reason=reason,
                           source_document=f"Mandate {ref}, test file", recorded_by="ops", created_at=utcnow()))
        await s.flush()

    async def debit(key: str, ref: str, outcome: str, on: date, month=None, sip=None, reason=None) -> None:
        s.add(MandateDebit(firm_id=firm.id, account_id=w.accounts[key].id, reference=ref, outcome=outcome, debited_on=on, amount=500,
                           reason=reason, source_document="Bank notice, test file", recorded_by="ops", instalment_month=month,
                           sip_id=sip.id if sip else None, created_at=utcnow()))
        await s.flush()

    async def sip(key: str, history: list) -> Sip:
        row = Sip(firm_id=firm.id, account_id=w.accounts[key].id, instrument_id=fund.id, amount=500, day_of_month=5,
                  starts_on=today, evidence_ref="Registration, test file", recorded_by="ops", history=history)
        s.add(row)
        await s.flush()
        return row

    m3, m2, m1 = (month_before(today, k) for k in (3, 2, 1))
    asha_sip = await sip("Asha", [
        {"month": m3, "on": f"{m3}-05", "status": "missed", "cause": "cash", "amount": 500, "reason": "Short of cash"},
        {"month": m2, "on": f"{m2}-05", "status": "bought"},
        {"month": m1, "on": f"{m1}-05", "status": "missed", "cause": "nav", "amount": 500, "reason": "No recent NAV"}])
    bala_sip = await sip("Bala", [])
    await mandate("Asha", "MAND-A")
    await mandate("Bala", "MAND-F", "failed", "Signature differs")
    await mandate("Chitra", "MAND-Q", "requested")
    await mandate("Bala", "MAND-B")
    await mandate("Chitra", "MAND-C")
    await debit("Asha", "MAND-A", "confirmed", today - timedelta(days=150))
    await debit("Bala", "MAND-B", "failed", today - timedelta(days=60), reason="Insufficient funds")
    await debit("Asha", "MAND-A", "confirmed", date.fromisoformat(f"{m2}-05"), m2, asha_sip)
    await debit("Bala", "MAND-B", "failed", date.fromisoformat(f"{m1}-05"), m1, bala_sip, "Account blocked")
    bounced = next(f for f in await sip_failures.find(s, firm) if f["kind"] == "debit_bounced")
    await sip_failures.record_follow_up(s, firm, R.OPERATIONS, by="ops", failure=bounced["key"], done="Rang the client's bank")

    # -- A model-change campaign ------------------------------------------------------------------------------------
    model = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name="Core", drift_band=0.05)
    s.add(model)
    await s.flush()
    s.add(TargetAllocation(firm_id=firm.id, model_id=model.id, asset_class="equity", target_weight=1.0, instrument_id=share.id))
    s.add(Price(firm_id=firm.id, instrument_id=share.id, as_of=today, close=10, currency="INR", source="test", is_real=True))
    await s.flush()
    await mg.propose(s, firm, users["res"], model="Core", lines=None, label="v2", pack="The committee puts this version forward.",
                     pack_document="Pack v2")
    await mg.decide(s, firm, users["pm"], model="Core", decision="approve", minutes_document="Minutes v2")
    await s.flush()
    approved = await mg.in_force(s, firm_id=firm.id, model_id=model.id)
    campaign = ModelCampaign(id=uuid.uuid4(), firm_id=firm.id, model_id=model.id, version_id=approved.version_id, version_label="v2",
                             opened_on=today - timedelta(days=5), window_end=today + timedelta(days=5), reason="Committee change.",
                             opened_by=users["pm"].id, opened_by_name="pm")
    s.add(campaign)
    run = AgentRun(id=uuid.uuid4(), firm_id=firm.id, agent_key=AgentKey.DRIFT_REBALANCING, tier="tier2", trigger="model_campaign",
                   status="completed")
    s.add(run)
    await s.flush()
    mandates = {}
    for key in ("Asha", "Bala", "Chitra", "Dev"):
        from app.models.graph import Mandate

        mandates[key] = await s.get(Mandate, w.accounts[key].mandate_id)
        mandates[key].model_portfolio_id = model.id
    seq = 0
    for key, status, answer in (("Asha", "approved", "given"), ("Bala", "approved", "declined"), ("Chitra", "proposed", None)):
        line = {"account_id": str(w.accounts[key].id), "instrument_id": str(share.id), "side": "buy", "quantity": 3}
        rec = Recommendation(id=uuid.uuid4(), firm_id=firm.id, run_id=run.id, agent_key=AgentKey.DRIFT_REBALANCING, tier="tier2",
                             status=status, title=f"Rebalance {key}", summary="Campaign swap", subject_type="mandate",
                             subject_id=mandates[key].id, payload={"order_set": [line], "campaign": {"campaign_id": str(campaign.id)}},
                             evidence={}, citations=[])
        s.add(rec)
        await s.flush()
        seq += 1
        s.add(ModelCampaignMember(firm_id=firm.id, campaign_id=campaign.id, mandate_id=mandates[key].id, seq=seq, kind="proposed",
                                  recommendation_id=rec.id, happened_on=campaign.opened_on))
        if answer:
            s.add(TradeConsent(firm_id=firm.id, recommendation_id=rec.id, mandate_id=mandates[key].id, licence="investment_adviser",
                               status=answer, orders=[line], order_digest="0" * 64, requested_by="adviser", simulated=answer == "given"))
        await s.flush()
        if answer == "given":
            o5 = await order(key, share, today - timedelta(days=2), rec=rec.id, quantity=3)

    # -- Reconciliation ---------------------------------------------------------------------------------------------
    recon = w.accounts["Recon"]
    recon.custodian = "Demo Custody"
    for symbol, units in (("SHARE1", 100), ("SHARE2", 50), ("SHARE3", 10)):
        await w.hold("Recon", symbol, ((units, 10, 400),))
    await rc.import_statement(s, firm.id, account_id=recon.id, as_of=today - timedelta(days=5), cash_balance="1000", imported_by="ops",
                              positions=[{"symbol": "SHARE1", "quantity": 90}, {"symbol": "SHARE2", "quantity": 50},
                                         {"symbol": "SHARE3", "quantity": 8}], source_document="Custodian statement, test file")
    await w.client("Folio")
    funds = []
    for n_, symbol in ((1, "FUNDA"), (2, "FUNDB")):
        inst = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=symbol, asset_class="equity", currency="INR",
                          values_tags={"isin": f"INF{n_:08d}{n_}", "amfi_code": symbol, "fund_plan": "direct"})
        s.add(inst)
        await s.flush()
        w.instruments[symbol] = inst
        funds.append(inst)
        await w.hold("Folio", symbol, ((10 * n_, 10, 400),))
    await sf.record_reference(s, firm, R.OPERATIONS, by="ops", reference="F/1", kind="folio", account_id=w.accounts["Folio"].id,
                              document="Account statement showing the number, test file")
    await sf.import_file(s, firm, R.OPERATIONS, by="ops", source_kind="registrar", source="cams", as_of=today - timedelta(days=1),
                         source_document="CAMS file, test", lines="\n".join(
                             ["account,isin,units", f"F/1,{funds[0].values_tags['isin']},10", f"F/1,{funds[1].values_tags['isin']},19"]))
    breaks = (await rq.queue(s, firm))["queue"]
    first = next(b for b in breaks if b["symbol"] == "SHARE1")
    await rq.record_follow_up(s, firm, R.OPERATIONS, by="ops", break_ids=[first["id"]], note="Raised with the custodian.")

    # -- Corporate actions ------------------------------------------------------------------------------------------
    for key in ("Asha", "Bala"):
        await w.hold(key, "TSK", ((40, 10, 400),))
    await w.hold("Asha", "OFF", ((40, 10, 400),))
    await w.hold("Bala", "DIV", ((40, 10, 400),))
    buyback = await w.event("TSK", "buyback", record=5, deadline=6, new_shares=1, held_shares=4, price=20)
    await ha.sweep(s, firm)
    await w.elect(buyback, "Asha", "adviser", "do_not_tender")
    await w.close(buyback)
    offer = await w.event("OFF", "open_offer", record=3, deadline=6, price=20)
    await w.close(offer)
    await w.post(buyback, "Asha", share_amount=0, document="Registrar's advice, filed")
    await w.verify(buyback, "Asha")
    dividend = await w.event("DIV", "cash_dividend", record=10, payable=2, cash_per_share=2)
    await w.post(dividend, "Bala")

    # -- Incidents --------------------------------------------------------------------------------------------------
    compliance = users["compliance"].email
    for kind in ("cyber", "exchange"):
        await incidents.record_playbook(s, firm, R.COMPLIANCE, by=compliance, kind=kind, version="1", owner="Head of Operations",
                                        approved_on=(today - timedelta(days=100)).isoformat(), document=f"{kind} playbook, test file")
    await incidents.record_drill(s, firm, R.COMPLIANCE, by=compliance, playbook="cyber", held_on=(today - timedelta(days=30)).isoformat(),
                                 scenario="A phished mailbox, rehearsed end to end.", result="passed", clock_rehearsed="yes",
                                 document="Drill record, test file")
    noticed = (today - timedelta(days=3)).isoformat()
    told = await incidents.record_incident(s, firm, R.COMPLIANCE, by=compliance, category="cyber",
                                           summary="A mailbox was read by someone outside.", noticed_at=f"{noticed} 09:00")
    await incidents.record_step(s, firm, R.COMPLIANCE, by=compliance, incident=told["recorded"], kind="report", party="cert_in",
                                happened_at=f"{noticed} 11:00", reference="Acknowledgement, test file")
    silent = await incidents.record_incident(s, firm, R.COMPLIANCE, by=compliance, category="cyber",
                                             summary="A second mailbox was read by someone outside.", noticed_at=f"{noticed} 15:00")
    await s.commit()

    print("\n=== Every figure is a hand count ===")
    before = await everything(s)
    got = await reading("compliance")
    check("reading writes nothing", [t for t, rows in (await everything(s)).items() if rows != before[t]], [])
    check("nothing is pending in the session", (len(s.new), len(s.dirty), len(s.deleted)), (0, 0, 0))
    check("compliance reads all ten", ([m["key"] for m in got["metrics"]], got["left_out"], got["scope"]), (TEN, [], "firm"))
    check("nine are assessed, payouts not", ([m["key"] for m in got["metrics"] if not m["assessed"]], got["assessed"]), (["payouts"], 9))
    # Register: six typed and three fund orders read from the registrar's record. Straight through: the first, and the three.
    check("straight-through: 4 of 8 answered; orders 4 of 5; service 0 of 3", figures(got, "order_stp"),
          {"all": (4, 8), "orders": (4, 5), "service": (0, 3)})
    check("rejects: 2 of 9 submitted, one for each cause", figures(got, "rejections"),
          {"rejected": (2, 9), "cause_kyc": (1, 9), "cause_signature": (1, 9)})
    check("NAV: 1 of 2 compared differs, and it is root-caused", figures(got, "nav_correctness"),
          {"differs": (1, 2), "root_caused": (1, 1)})
    check("mandates and SIPs", figures(got, "mandate_sip"),
          {"registration": (3, 4), "first_debit": (1, 2), "later_debit": (1, 2), "recovered": (1, 4), "chased": (1, 3)})
    check("campaign: 1 of 3 consented and executed in the window", figures(got, "campaign_completion"),
          {"consented": (1, 3), "completion": (1, 3)})
    check("reconciliation: 2 of 5 holdings matched, 1 of 3 standing breaks documented", figures(got, "recon"),
          {"match": (2, 5), "aged": (1, 3)})
    check("corporate actions: 2 of 3 surfaced, 1 elected; 1 of 2 postings verified", figures(got, "corporate_actions"),
          {"surfaced": (2, 3), "elected": (1, 3), "verified": (1, 2)})
    check("payouts are not assessed", figures(got, "payouts"), {"within_window": None})
    check("errors: 2 against 5 booked orders; 1 costed; both share a cause", figures(got, "errors"),
          {"rate": (2, 5), "costed": (1, 2), "repeat": (2, 2)})
    check("errors read per ten thousand", next(f for f in by_key(got)["errors"]["figures"] if f["key"] == "rate")["said"],
          "2 against 5 (4000 per 10,000)")
    check("incidents: playbooks, drills and the clock", figures(got, "incident_readiness"),
          {"in_date": (2, 2), "drilled": (1, 2), "passed": (1, 1), "clock": (1, 2)})

    print("\n=== Each figure is the sum of its records, and each record is on file ===")
    check("every assessed figure equals its records", untraced(got), [])
    on_file = await keys_on_file(s) | {f["key"] for f in await sip_failures.find(s, firm)} | set(incidents.governance.PLAYBOOKS)
    check("every record id is on file", [f"{m['key']}: {i['record']}" for m in got["metrics"] for i in m["items"]
                                         if i["record_id"] and i["record_id"] not in on_file], [])
    check("one without an id names its document", [f"{m['key']}: {i['record']}" for m in got["metrics"] for i in m["items"]
          if not i["record_id"] and not any("test" in c.lower() for c in i["cells"])], [])
    check("every row carries its result and record", [m["key"] for m in got["metrics"] for r, i in zip(m["rows"], m["items"])
          if r[:2] != [ops.RESULTS[i["result"]], i["record"]] or len(r) != len(m["columns"])], [])
    check("misses are listed first", [m["key"] for m in got["metrics"]
          if [i["result"] for i in m["items"]] != sorted((i["result"] for i in m["items"]), key=list(ops.RESULTS).index)], [])
    check("the rejected submissions are named", records_of(got, "rejections", "miss"), sorted([s3, s4]))
    check("the waiting one is neither pass nor miss", records_of(got, "rejections", "open"), [s6])
    check("not straight through: touched, rejected and sent again", records_of(got, "order_stp", "miss"), sorted([s2, s3, s4, s5]))
    nav = next(i for i in by_key(got)["nav_correctness"]["items"] if i["result"] == "miss")
    check("the NAV miss is that order, with its error and cause", (nav["record_id"], e1 in nav["cells"][-1], "Sent or funded late" in nav["cells"][-1]),
          (str(o2.id), True, True))
    sips = by_key(got)["mandate_sip"]["items"]
    check("a failure with no task and no note is a miss, the noted bounce open",
          (sum(1 for i in sips if "no task and nothing recorded" in i["cells"][-1] and i["result"] == "miss"),
           [i["result"] for i in sips if i["record_id"] == bounced["key"]]), (2, ["open"]))
    camp = {i["cells"][0]: i["result"] for i in by_key(got)["campaign_completion"]["items"]}
    check("executed passes, declined misses, an open window waits", camp,
          {"Asha family": "pass", "Bala family": "miss", "Chitra family": "open"})
    chips = by_key(got)["campaign_completion"]["chips"]
    check("a simulated answer and a follower outside both rates are said",
          (any("1 simulated answer" in c for c in chips), any("1 follower(s) with no proposal" in c for c in chips)), (True, True))
    errors = by_key(got)["errors"]
    check("the errors are the misses, each listed once", records_of(got, "errors", "miss"), sorted([e1, e2]))
    check("the orders in error stay in the denominator, named to their error",
          sorted((i["record_id"], i["cells"][1], i["cells"][3]) for i in errors["items"] if i["result"] == "linked"),
          sorted([(str(o1.id), "Asha family", f"In error on {e2}"), (str(o2.id), "Bala family", f"In error on {e1}")]))
    check("a cost is the document's, else not assessed", sorted(i["cells"][4] for i in errors["items"] if i["record"] in (e1, e2)),
          ["Cost not assessed", "Net ₹120.50 from Note of the charge, test file"])
    ca = by_key(got)["corporate_actions"]["items"]
    check("corporate misses are named holders", sorted((i["cells"][0], i["record"].split(",")[0]) for i in ca if i["result"] == "miss"),
          [("Asha family", "OFF open offer"), ("Bala family", "TSK buyback")])
    inc = {i["record"]: i["result"] for i in by_key(got)["incident_readiness"]["items"]}
    check("an incident reported in time passes, one past its hours misses", (inc[told["recorded"]], inc[silent["recorded"]]), ("pass", "miss"))
    absent = by_key(got)["incident_readiness"]["missing"]
    check("playbooks not on file are named, not counted", any("No playbook on file for" in x for x in absent), True)
    check("fund orders with no rail are said to be unmeasured",
          any("1 fund order(s) with no rail" in c for c in by_key(got)["nav_correctness"]["chips"]), True)

    print("\n=== The same figures as the modules that own them ===")
    entries = await tr.entries(s, firm, role=R.COMPLIANCE)
    reg = tr.figures(entries)
    check("the transaction register", (figure(got, "order_stp", "all"), figure(got, "rejections", "rejected")),
          ((reg["straight_through"], reg["answered"]), (reg["rejected"], reg["submitted"])))
    board = (await india_scoreboard.mandates(s, firm))["data"]["all"]
    check("the onboarding scoreboard's mandates", (figure(got, "mandate_sip", "registration"), figure(got, "mandate_sip", "first_debit")),
          ((board["registered"], board["registered"] + board["failed"]),
           (board["first_confirmed"], board["first_confirmed"] + board["first_failed"])))
    lost = sip_failures.summary(await sip_failures.find(s, firm))
    check("the failure queue", figure(got, "mandate_sip", "recovered"), (lost["recovered"], lost["total"]))
    queue = await rq.queue(s, firm)
    check("the break queue", figure(got, "recon", "match"), (queue["match"]["matched"], queue["match"]["compared"]))
    timely = await ha.timeliness(s, firm)
    check("timeliness, which reads as before without the list",
          (figure(got, "corporate_actions", "elected"), "holders" in timely["elections"], "postings" in timely["verification"]),
          ((timely["elections"]["elected"], timely["elections"]["due"]), False, False))
    rate = (await er.overview(s, firm))["rate"]
    check("the error register's rate", (figure(got, "errors", "rate"), next(f for f in by_key(got)["errors"]["figures"])["rate"]),
          ((rate["errors"], rate["booked_orders"]), rate["per_ten_thousand"]))
    ready = (await incidents.overview(s, firm))["readiness"]
    check("incident readiness", figure(got, "incident_readiness", "drilled"), (ready["standing_drilled"], ready["on_file"]))
    whole = mc.figures(await mc.members(s, firm, campaign))
    check("the campaign's own figures", figure(got, "campaign_completion", "completion"),
          (whole["completion"]["executed"], whole["completion"]["of"]))

    print("\n=== The firm's aged line, and no target ===")
    await rq.record_bands(s, firm, R.ADMIN, actor=users["admin"], aged_after_days=3, reason="The operations committee's line, test.")
    aged = await reading("ops")
    check("with a line, aged breaks alone are counted", (figure(aged, "recon", "aged"), untraced(aged)), ((1, 2), []))
    check("the line shown is the firm's", "Firm's line: aged after 3 day(s)" in by_key(aged)["recon"]["chips"], True)
    check("the younger break is open, not passed", [i["result"] for i in by_key(aged)["recon"]["items"]
                                                    if i["record"].startswith("Break FUNDB")], ["open"])
    text = json.dumps(got).lower()
    check("no healthy signal is carried", [w for w in ("98 percent", "98%", "healthy", "near zero", "low single digits", "on target",
                                                      "trending to noise") if w in text], [])
    check("no figure carries a target", [f["key"] for m in got["metrics"] for f in m["figures"] if any("target" in k for k in f)], [])
    check("and the reading says none is recorded", "No target is recorded" in ops.said(got), True)

    print("\n=== Each role reads only what it may ===")
    left = {"compliance": [], "admin": [], "ops": ["Consent-campaign completion"], "pm": ["Incident readiness"],
            "lead": ["Corporate-action timeliness"],
            "para": ["Reconciliation match and aged breaks", "Error count and cost", "Incident readiness"],
            "adviser": ["Reconciliation match and aged breaks", "Error count and cost", "Incident readiness"]}
    seen = {who: await reading(who) for who in left}
    for who, want in left.items():
        r = seen[who]
        check(f"{who}: left out, and not shown blank", (r["left_out"], len(r["metrics"])), (want, 10 - len(want)))
        check(f"{who}: every figure is its records", untraced(r), [])
    para = seen["para"]
    check("a role with no error register sees no root cause", (figure(para, "nav_correctness", "root_caused"),
          any(e1 in c for i in by_key(para)["nav_correctness"]["items"] for c in i["cells"]), e1 in json.dumps(para)),
          ("absent", False, False))
    mine = seen["adviser"]
    check("an adviser reads their own households", (mine["scope"], mine["households"]), ("yours", 1))
    check("their register", (figure(mine, "order_stp", "all"), figure(mine, "rejections", "rejected")), ((3, 4), (0, 4)))
    check("their NAV days", figure(mine, "nav_correctness", "differs"), (0, 1))
    check("their mandates and SIPs", figures(mine, "mandate_sip"),
          {"registration": (1, 1), "first_debit": (1, 1), "later_debit": (1, 1), "recovered": (1, 2), "chased": (0, 1)})
    check("their campaign and corporate actions", (figures(mine, "campaign_completion"), figures(mine, "corporate_actions")),
          ({"consented": (1, 1), "completion": (1, 1)}, {"surfaced": (1, 2), "elected": (1, 2), "verified": (1, 1)}))
    dumped = json.dumps(mine)
    check("and no other household's name or submission", [x for x in ("Bala", "Chitra", s3, s6) if x in dumped], [])
    nobody = await reading("new_adviser")
    check("an adviser with no household is told nothing is assessed",
          (nobody["households"], nobody["assessed"], sum(len(m["items"]) for m in nobody["metrics"])), (0, 0, 0))
    for who in ("client", "res"):
        u = users[who]
        await refused(f"{who} is refused by the module", ops.view(s, firm, role=u.role, user_id=u.id), "read by operations")
        await refused(f"{who} is refused by the tool", ToolExecutors(s, u.id, u.role, firm.id).execute(NAME, {}), "")
    await refused("nobody with no role reads it", ops.view(s, firm, role=None, user_id=None), "read by operations")

    print("\n=== The conversation and the route ===")
    answer_ = await ToolExecutors(s, users["ops"].id, R.OPERATIONS, firm.id).execute(NAME, {})
    check("the tool answers with the measures and their names", (len(answer_["metrics"]), s3 in answer_["message"],
          "Payout SLA adherence: not assessed" in answer_["message"], "4 of 8" in answer_["message"],
          "Not read by your role: Consent-campaign completion" in answer_["message"]), (9, True, True, True, True))
    check("long lists are bounded and counted, each record carried once",
          [m["key"] for m in answer_["metrics"] if len(m["rows"]) > 40 or "rows_more" not in m or "items" in m], [])
    api = FastAPI()
    api.include_router(routes.router)
    who = {"user": users["ops"]}

    async def same_session():
        yield s

    api.dependency_overrides[get_db] = same_session
    api.dependency_overrides[get_current_user] = lambda: who["user"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as http:
        for name, want in (("ops", 200), ("adviser", 200), ("para", 200), ("pm", 200), ("compliance", 200), ("lead", 200),
                           ("admin", 200), ("res", 403), ("client", 403)):
            who["user"] = users[name]
            response = await http.get("/api/operations-scoreboard")
            check(f"route: {name}", response.status_code, want)
            if name == "adviser":
                check("route: scoped as the conversation is", figure(response.json(), "order_stp", "all"), (3, 4))

    print("\n=== Another firm, and another market ===")
    theirs = await reading("compliance", o)
    check("another firm reads none of it", (theirs["assessed"], sum(len(m["items"]) for m in theirs["metrics"])), (0, 0))
    elsewhere = await reading("ops", n)
    check("a firm outside India is told it is India's", (elsewhere["applies"], elsewhere["metrics"], elsewhere["message"]),
          (False, [], ops.NOT_INDIA))

    print("\n=== A window that has ended, and its close report ===")
    campaign.window_end = today - timedelta(days=1)
    for row in (await s.execute(select(Order).where(Order.id == o5.id))).scalars().all():
        at = datetime.now(timezone.utc) - timedelta(days=2)
        row.completed_at = at
    await s.flush()
    await campaign_report.close(s, firm, users["pm"], campaign=str(campaign.id))
    closed = await reading("compliance")
    check("an unfinished instruction is a miss once the window ends",
          {i["cells"][0]: i["result"] for i in by_key(closed)["campaign_completion"]["items"]},
          {"Asha family": "pass", "Bala family": "miss", "Chitra family": "miss"})
    chip = next(c for c in by_key(closed)["campaign_completion"]["chips"] if c.startswith("Core v2"))
    check("the close report is named with its completion by assets", ("closed" in chip, "by assets" in chip, untraced(closed)),
          (True, True, []))


async def demonstration(s) -> None:
    print("\n=== The demonstration firm ===")
    firm = await india_demo.build(s, quotes=None)
    await s.commit()
    before = await everything(s)
    got = await ops.view(s, firm, role=R.ADMIN, user_id=None)
    check("it reads the ten", ([m["key"] for m in got["metrics"]], untraced(got)), (TEN, []))
    check("what is not on file there is not assessed",
          [m["key"] for m in got["metrics"] for f in m["figures"] if not f["assessed"] and not f["missing"]], [])
    check("and writes nothing", await everything(s) == before, True)


async def main() -> int:
    wiring()
    for part in (story, demonstration):
        db = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with db.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            Session = async_sessionmaker(db, expire_on_commit=False)
            async with Session() as s:
                await part(s)
        finally:
            await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
