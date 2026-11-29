"""A consent request is data: its last day, the words sent and the chase (B-479).

    python -m tests.verify_consent_requests

Against a throwaway SQLite database, with the research store and the model stubbed and the firm's day moved forward where a
test needs time to pass, this checks that:

  - the card shows the exact words (each trade, the proposal's tax estimate, the reason) and writes nothing; what is sent
    is those words, once, in the person's name, and only an adviser or paraplanner sends;
  - a last day and chase days are only ever stated, never defaulted, and once stated are not moved;
  - after the last day a yes is refused on the tool, the card and the route and nothing is placed; the request closes with
    one task for the adviser and one only, and the mandate is free again;
  - a chase day raises one task, counted from the first send; nothing is ever sent to a client by the worker;
  - a client who wants changes is recorded as declined with what they asked, and the word "false" is a no;
  - requests on file before carry no last day and no chase, and read and answer as they did;
  - a campaign's stated terms reach each request, an expired member reads so and counts, and it can be asked again only
    while the campaign allows;
  - clients and research read none of it, an adviser reads their own households, another firm's is refused.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents import drift_rebalancing as drift
from app.api import consent_requests as route
from app.api import licences as licences_route
from app.atlas import runtime
from app.atlas.base import Subject
from app.aurea_core import consent, consent_requests as cr, construction_scoreboard as cs, firm_time, model_campaign as mc
from app.aurea_core import model_governance as mg, pre_advice, risk_profile, whatsapp
from app.core.db import Base, utcnow
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.follow_ups import FOLLOWS
from app.models.client_experience import Message
from app.models.consent import ConsentRequestEvent, TradeConsent
from app.models.consent_registry import ConsentRecord
from app.models.engagement import Task
from app.models.enums import AgentKey, HumanAction, MarketType, UserRole
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Account, Household, Mandate, Person, RelationshipEdge
from app.models.identity import User
from app.models.india_batch_b import MessageDelivery
from app.models.india_rem_e import AgreementContent
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.tenant import Firm
from app.models.trading import Order
from seed import ai_governance_backfill

PASS, FAIL = [], []
R = UserRole
ROOT = Path(__file__).resolve().parents[2]
SHIFT = [0]          # days the firm's calendar is moved forward


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str,
                  exc=(ExecutorError, consent.ConsentError, cr.ConsentRequestError, mc.CampaignError,
                       pre_advice.PreAdviceError, HTTPException)) -> None:
    try:
        await coro
    except exc as e:
        said = str(getattr(e, "detail", e))
        ok = all(c.lower() in said.lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {said[:200]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


class Provider:
    key, name, simulated = "stub", "Stub channel", True

    def enabled_for(self, firm) -> bool:
        return True

    async def send(self, session, firm, household, text, template):
        return [{"status": "sent"}]


async def main() -> int:
    embedding_service._tried = True

    async def _no_research(*a, **k):
        return []

    async def _fallback(ctx, *, fallback, **k):
        return fallback

    drift.knowledge.retrieve = _no_research
    drift.narrate = _fallback
    real_today = firm_time.today

    def moved(firm, now=None):
        return real_today(firm, now) if now is not None else real_today(firm) + timedelta(days=SHIFT[0])

    firm_time.today = moved
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            await suite(s)
    finally:
        firm_time.today = real_today
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


async def suite(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="Ganga", slug="ganga", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                settings={"timezone": "Asia/Kolkata", "demonstration": True, "execution": {"fee_bps": 0, "fee_minimum": 0},
                          "licences": ["investment_adviser", "pms_discretionary"]})
    other = Firm(id=uuid.uuid4(), name="Other", slug="other", jurisdiction="IN", base_currency="INR",
                 settings={"timezone": "Asia/Kolkata", "licences": ["investment_adviser"]})
    s.add_all([firm, other])
    await s.flush()
    today = firm_time.today(firm)
    users = {}
    for key, role, f in (("res", R.RESEARCH_CIO, firm), ("pm", R.PORTFOLIO_TEAM, firm), ("ann", R.ADVISER, firm),
                         ("bo", R.ADVISER, firm), ("para", R.PARAPLANNER, firm), ("cora", R.COMPLIANCE, firm),
                         ("ops", R.OPERATIONS, firm), ("adm", R.ADMIN, firm), ("cli", R.CLIENT, firm),
                         ("oadv", R.ADVISER, other)):
        users[key] = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t.test", full_name=key.title(), hashed_password="x",
                          role=role, is_active=True)
        s.add(users[key])
    await s.flush()
    ann, bo, pm, res = users["ann"], users["bo"], users["pm"], users["res"]

    def ex(u):
        return ToolExecutors(s, u.id, u.role, u.firm_id)

    async def card(u, tool, inputs) -> dict[str, str]:
        return {r["label"]: r["value"] for r in (await ex(u).preview_change(tool, inputs))["rows"]}

    async def count(table, *where) -> int:
        return (await s.execute(select(func.count()).select_from(table).where(*where))).scalar_one()

    async def instrument(symbol, cls):
        i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=f"{symbol} Scheme", asset_class=cls,
                       market_type=MarketType.PUBLIC, currency="INR",
                       values_tags={"tax_class": "listed_equity" if cls == "equity" else "specified_fund"})
        s.add(i)
        await s.flush()
        s.add(Price(firm_id=firm.id, instrument_id=i.id, as_of=today, close=100, currency="INR", source="yahoo", is_real=True))
        return i

    eq, eq2, debt = await instrument("EQ", "equity"), await instrument("EQ2", "equity"), await instrument("DEBT", "fixed_income")

    async def model(name):
        m = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name=name, drift_band=0.05)
        s.add(m)
        await s.flush()
        for i in (eq, debt):
            s.add(TargetAllocation(firm_id=firm.id, model_id=m.id, asset_class=i.asset_class, target_weight=0.5, instrument_id=i.id))
        await s.flush()
        return m

    plain, core = await model("Plain"), await model("Core")
    homes, mandates = {}, {}

    async def client(key, model_id=None, adviser=ann, holdings=((eq, 800), (debt, 200))):
        h = Household(id=uuid.uuid4(), firm_id=firm.id, name=f"{key.title()} family", values={})
        s.add(h)
        await s.flush()
        p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=f"{key.title()} Person",
                   profile={"tax": {"regime": "new", "marginal_rate": 0.30, "annual_income": 6_000_000}})
        s.add(p)
        await s.flush()
        s.add(RelationshipEdge(firm_id=firm.id, kind="adviser", from_type="user", from_id=adviser.id, to_type="person", to_id=p.id))
        await risk_profile.submit(s, h.id, {q["key"]: q["options"][1] for q in risk_profile.QUESTIONS},
                                  firm_id=firm.id, by="test", role="adviser")
        for kind in ("advisory_agreement", "ai_use_disclosure", "investor_charter", "risk_profile"):
            s.add(ConsentRecord(firm_id=firm.id, household_id=h.id, kind=kind, status="granted", given_by=key,
                                given_on=today, method="e_signature", evidence="Signed pack", recorded_by="test"))
        s.add(AgreementContent(firm_id=firm.id, household_id=h.id, annexure_a=True, mitc=True, source="person",
                               source_document="Signed pack", recorded_by="test"))
        m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name=f"{key.title()} mandate", mandate_type="advisory",
                    model_portfolio_id=model_id or plain.id, suitability={"capacity_for_loss": "high"},
                    constraints={"service_track": "investment_adviser"})
        s.add(m)
        await s.flush()
        a = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name=f"{key} demat", currency="INR", custodian="CDSL",
                    cash_balance=0)
        s.add(a)
        await s.flush()
        for i, units in holdings:
            hold = Holding(id=uuid.uuid4(), firm_id=firm.id, account_id=a.id, instrument_id=i.id, quantity=units,
                           market_value=units * 100, cost_basis=units * 80)
            s.add(hold)
            await s.flush()
            s.add(TaxLot(firm_id=firm.id, holding_id=hold.id, quantity=units, cost_per_unit=80, acquired_on=today - timedelta(days=800)))
        await s.flush()
        homes[key], mandates[key] = h, m
        return m

    async def propose(key):
        run = await runtime.run_agent(s, firm=firm, agent_key=AgentKey.DRIFT_REBALANCING,
                                      subject=Subject("mandate", mandates[key].id, mandates[key].name), trigger="manual",
                                      require_human=True)
        await s.flush()
        return (await s.execute(select(Recommendation).where(Recommendation.run_id == run.id))).scalars().first()

    async def decide(rec, who=ann):
        return await runtime.decide(s, firm=firm, recommendation=rec, action=HumanAction.APPROVE, actor_id=who.id,
                                    actor_label=who.email)

    async def asked(key, who=ann):
        await client(key, adviser=who)
        return await decide(await propose(key), who)

    async def row_of(rec) -> TradeConsent:
        return (await s.execute(select(TradeConsent).where(TradeConsent.recommendation_id == rec.id))).scalar_one()

    async def orders(rec) -> int:
        return await count(Order, Order.recommendation_id == rec.id)

    async def tasks_of(key) -> list[Task]:
        return list((await s.execute(select(Task).where(Task.household_id == homes[key].id, Task.source == cr.TASK_SOURCE)
                                     .order_by(Task.created_at))).scalars().all())

    def yes(rec, **extra):
        return {"recommendation_id": str(rec.id), "given": True, "channel": "email", "evidence_ref": "Email on file", **extra}

    print("\n=== Registration and who holds what ===")
    read, send = TOOLS["read_consent_requests"], TOOLS["send_consent_request"]
    check("reading changes nothing and sending pauses", (read.change_state, send.change_state),
          (ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION))
    check("only an adviser or paraplanner sends", {r.value for r in send.roles_required}, {"adviser", "paraplanner"})
    check("a client and research read none of it", [k for k in ("read_consent_requests", "send_consent_request")
                                                   if k in CLIENT_TOOLS or R.RESEARCH_CIO in TOOLS[k].roles_required], [])
    check("each offers a next step", [k for k in ("read_consent_requests", "send_consent_request") if k not in FOLLOWS], [])
    check("in the AI inventory", {"read_consent_requests", "send_consent_request"} <= {r[0] for r in ai_governance_backfill._TOOLS}, True)
    front = ROOT / "frontend"
    renderer = (front / "app/workspace/components/artifacts/ArtifactRenderer.tsx").read_text(encoding="utf-8")
    panes = (front / "lib/paneViews.ts").read_text(encoding="utf-8")
    check("each draws the card and opens the tab", [k for k in ("read_consent_requests", "send_consent_request")
                                                    if f'case "{k}":' not in renderer or f'case "{k}":' not in panes], [])
    worker = (ROOT / "backend/app/atlas/worker.py").read_text(encoding="utf-8")
    check("the worker sweeps", "scheduler.add_job(_sweep_consent_requests" in worker, True)
    bootstrap = (ROOT / "backend/app/db_bootstrap.py").read_text(encoding="utf-8")
    check("a deployed database gains each column", [c for t, c in (
        ("trade_consent", "expires_on"), ("trade_consent", "chase_days"), ("trade_consent", "wants_changes"),
        ("model_campaign", "consent_expires_on"), ("model_campaign", "chase_days"))
        if f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS {c} " not in bootstrap], [])
    source = (ROOT / "backend/app/aurea_core/consent_requests.py").read_text(encoding="utf-8")
    check("the module sends nothing, records no answer and places nothing",
          [w for w in ("from_firm(", "Message(", "client_response(", "consent.record(", "execute_order", "whatsapp.submit") if w in source], [])

    print("\n=== The card shows the exact words ===")
    rec = await asked("sharma")
    check("approving raises a request with no last day and no chase", ((await row_of(rec)).expires_on, (await row_of(rec)).chase_days,
          sorted(k for k in rec.payload["client_consent"] if k in ("expires_on", "chase_days", "wants_changes"))), (None, None, []))
    last = today + timedelta(days=5)
    terms = {"recommendation_id": str(rec.id), "expires_on": last.isoformat(), "chase_days": "2, 4",
             "reason": "Equity has moved above your agreed mix."}
    before = (await count(Message), await count(ConsentRequestEvent), await count(LedgerEntry))
    shown = await card(ann, "send_consent_request", terms)
    words = shown["Message"]
    check("to, from and the proposal", (shown["To"], shown["From"], shown["Proposal"]), ("Sharma family", "Ann", rec.title))
    check("every trade in the words", [o for o in rec.payload["order_set"]
                                       if f"{o['side'].title()} {float(o['quantity']):.12g} {o['symbol']}" not in words], [])
    tax = rec.payload["india_tax"]["estimated_tax"]
    from app.aurea_core import markets

    check("the proposal's own tax estimate", (markets.money_for(firm)(abs(tax)) in words, "for a qualified person to check" in words), (True, True))
    check("each trade's reason and the person's own", (rec.payload["order_set"][0]["reason"] in words,
          "Why: Equity has moved above your agreed mix." in words), (True, True))
    check("the last day in the words and on the card", (firm_time.spoken(last) in words, shown["Last day to answer"]), (True, firm_time.spoken(last)))
    check("the chase on the card, not in the words", ("2 and 4 day(s)" in shown["Chase"], "chase" in words.lower()), (True, False))
    check("showing it writes nothing", ((await count(Message), await count(ConsentRequestEvent), await count(LedgerEntry)),
                                       (await row_of(rec)).expires_on), (before, None))
    await refused("a last day in the past", ex(ann).preview_change("send_consent_request", {**terms, "expires_on": (today - timedelta(days=1)).isoformat()}), "past")
    await refused("a date it cannot read", ex(ann).preview_change("send_consent_request", {**terms, "expires_on": "Friday"}), "YYYY-MM-DD")
    await refused("a chase that is not days", ex(ann).preview_change("send_consent_request", {**terms, "chase_days": "soon"}), "whole numbers")
    await refused("a promise of return does not go", ex(ann).preview_change("send_consent_request", {**terms, "reason": "Returns are guaranteed."}), "promises a return")
    await refused("operations may not send", ex(users["ops"]).preview_change("send_consent_request", terms), "adviser")
    await refused("nor an administrator", ex(users["adm"]).send_consent_request(terms), "adviser")
    await refused("another firm's proposal", ex(users["oadv"]).preview_change("send_consent_request", terms), "not on this firm")
    await refused("a translation missing a trade", ex(ann).preview_change("send_consent_request", {**terms, "translation": "आपकी सहमति चाहिए"}), "every trade")
    check("nothing was written by a refusal", await count(Message), before[0])

    sent = await ex(ann).execute("send_consent_request", terms)
    messages_ = (await s.execute(select(Message).where(Message.household_id == homes["sharma"].id))).scalars().all()
    check("one message, in the person's name, with the card's words", (len(messages_), messages_[0].author_name, messages_[0].body == words),
          (1, "Ann", True))
    row = await row_of(rec)
    check("the request keeps what was stated", (row.expires_on, row.chase_days, row.status), (last, [2, 4], "awaiting"))
    event = (await s.execute(select(ConsentRequestEvent).where(ConsentRequestEvent.consent_id == row.id))).scalar_one()
    check("the send points at the words", (event.kind, event.message_id, event.by_name, event.channel), ("sent", messages_[0].id, "Ann", "portal"))
    entry = (await s.execute(select(LedgerEntry).where(LedgerEntry.event_type == "consent_request_sent",
                                                       LedgerEntry.recommendation_id == rec.id))).scalar_one()
    check("the ledger holds the words and the orders", (entry.content["words"] == words, entry.content["order_digest"]), (True, row.order_digest))
    check("nothing answered or placed", (rec.status, await orders(rec)), ("approved", 0))
    shown_row = sent["requests"][0]
    check("the read shows it", (shown_row["state"], shown_row["sends"][0]["words"] == words, shown_row["expires_on"], shown_row["next_chase_on"]),
          ("awaiting", True, last.isoformat(), (today + timedelta(days=2)).isoformat()))
    await refused("the last day is not moved", ex(ann).preview_change("send_consent_request", {**terms, "expires_on": (last + timedelta(days=3)).isoformat()}), "not moved")
    await refused("nor the chase", ex(ann).preview_change("send_consent_request", {**terms, "chase_days": "3"}), "as it was stated")
    again = await card(users["para"], "send_consent_request", {"recommendation_id": str(rec.id)})
    check("a reminder keeps the terms and says what went before", (again["Last day to answer"], again["Sent before"].startswith("1 time")),
          (firm_time.spoken(last), True))
    shown = await card(ann, "record_client_consent", yes(rec))
    check("the answer's card names the request", (shown["Request sent"].startswith("1 time"), shown["Last day to answer"]), (True, firm_time.spoken(last)))

    print("\n=== The chase raises a task and sends nothing ===")
    messages_before = await count(Message)
    check("nothing before the first day", await cr.sweep(s, firm), {"expired": 0, "chased": 0})
    SHIFT[0] = 2
    check("one task on day two", await cr.sweep(s, firm), {"expired": 0, "chased": 1})
    check("run again, nothing", await cr.sweep(s, firm), {"expired": 0, "chased": 0})
    t = (await tasks_of("sharma"))[0]
    check("for the adviser, saying nothing went to the client", (t.assigned_to, "after 2 day(s)" in t.title, "Nothing was sent to the client" in t.detail),
          (ann.id, True, True))
    SHIFT[0] = 5
    check("day four, on the last day itself", await cr.sweep(s, firm), {"expired": 0, "chased": 1})
    check("two tasks, no message", (len(await tasks_of("sharma")), await count(Message)), (2, messages_before))

    print("\n=== After the last day nothing is recorded and nothing is placed ===")
    SHIFT[0] = 6
    got = await ex(ann).read_consent_requests({"household_id": str(homes["sharma"].id)})
    check("it reads expired before the worker has closed it", (got["requests"][0]["state"], got["requests"][0]["closed"]), ("expired", False))
    await refused("the card refuses a yes", ex(ann).preview_change("record_client_consent", yes(rec)), "expired")
    await refused("the tool refuses it", ex(ann).record_client_consent(yes(rec)), "expired")
    await refused("the route refuses it", licences_route.answer(rec.id, licences_route.AnswerIn(given=True, channel="email", evidence_ref="x"),
                                                              user=ann, firm=firm, db=s), "expired")
    await refused("a simulated yes too", runtime.client_response(s, firm=firm, recommendation=rec, given=True, channel="simulated",
                                                                evidence_ref=None, note=None, actor_label=ann.email), "expired")
    await refused("nor can it be sent again", ex(ann).preview_change("send_consent_request", {"recommendation_id": str(rec.id)}), "expired")
    check("nothing was placed", (await orders(rec), (await row_of(rec)).status), (0, "awaiting"))
    check("the worker closes it", await cr.sweep(s, firm), {"expired": 1, "chased": 0})
    check("once", await cr.sweep(s, firm), {"expired": 0, "chased": 0})
    mine = [x for x in await tasks_of("sharma") if "expired" in x.title]
    check("one expiry task, for the adviser", (len(mine), mine[0].assigned_to), (1, ann.id))
    row = await row_of(rec)
    check("closed, with no answer", (row.status, row.recorded_at, row.recorded_by, row.channel), ("expired", None, None, None))
    check("the adviser's approval stands and the proposal says why nothing was placed",
          (rec.status, "expired" in rec.payload["execution_result"]["note"], rec.payload["client_consent"]["status"]), ("approved", True, "expired"))
    await refused("a yes after closing", ex(ann).record_client_consent(yes(rec)), "expired")
    await refused("the last line before an order refuses", _blocked(s, firm, rec), "consent")
    check("the mandate is free again", await consent.waiting_on_mandate(s, mandates["sharma"].id), None)
    fresh = await propose("sharma")
    check("a fresh run raises a new proposal", (fresh is not None and fresh.id != rec.id, fresh.status), (True, "proposed"))
    check("on the ledger", await count(LedgerEntry, LedgerEntry.event_type == "client_consent_expired"), 1)
    SHIFT[0] = 0

    print("\n=== A request with no terms is as it was ===")
    old = await asked("legacy")
    SHIFT[0] = 400
    check("no day expires it and none chases it", (await cr.sweep(s, firm), (await row_of(old)).status), ({"expired": 0, "chased": 0}, "awaiting"))
    shown = await card(ann, "record_client_consent", yes(old))
    check("its card is as before", ("Request sent" in shown, "Last day to answer" in shown, shown["Answer"]),
          (False, False, "Yes: the orders are placed now"))
    done = await ex(ann).record_client_consent(yes(old))
    check("a yes places the orders, as ever", (done["status"], await orders(old) > 0), ("executed", True))
    check("with nothing new on the record", sorted(k for k in done["client_consent"] if k in ("expires_on", "chase_days", "wants_changes")), [])
    SHIFT[0] = 0

    print("\n=== The last day itself, and a yes within it ===")
    inside = await asked("inside")
    await ex(ann).execute("send_consent_request", {"recommendation_id": str(inside.id), "expires_on": today.isoformat()})
    done = await ex(ann).record_client_consent(yes(inside))
    check("a yes on the last day places", (done["status"], await orders(inside) > 0), ("executed", True))
    await refused("nothing to send once answered", ex(ann).preview_change("send_consent_request", {"recommendation_id": str(inside.id)}), "already on record")

    print("\n=== Chase counted from the send, one task however late ===")
    unsent = await asked("unsent")
    row = await row_of(unsent)
    row.chase_days = [1, 3, 7]
    await s.flush()
    SHIFT[0] = 4
    check("days passed while nothing ran give one task", await cr.sweep(s, firm), {"expired": 0, "chased": 1})
    t = (await tasks_of("unsent"))[0]
    check("for the latest day, saying it was not sent", ("after 3 day(s)" in t.title, "the day the answer was asked for" in t.detail,
                                                       "Not sent from Astra" in t.detail), (True, True, True))
    await ex(ann).execute("send_consent_request", {"recommendation_id": str(unsent.id)})
    check("sending restarts the count", await cr.sweep(s, firm), {"expired": 0, "chased": 0})
    SHIFT[0] = 5
    check("a day after the send", (await cr.sweep(s, firm), "first sent" in (await tasks_of("unsent"))[-1].detail),
          ({"expired": 0, "chased": 1}, True))
    SHIFT[0] = 0
    await runtime.rollback(s, firm=firm, recommendation=unsent, actor_id=ann.id, actor_label=ann.email)
    SHIFT[0] = 30
    check("a rolled-back proposal is not chased", await cr.sweep(s, firm), {"expired": 0, "chased": 0})
    got = await ex(ann).read_consent_requests({"household_id": str(homes["unsent"].id)})
    check("and reads withdrawn", got["requests"][0]["state"], "withdrawn")
    SHIFT[0] = 0

    print("\n=== A client who wants changes ===")
    changes = await asked("changes", bo)
    base = {"recommendation_id": str(changes.id), "channel": "recorded_call", "evidence_ref": "Call on file", "wants_changes": "true"}
    await refused("wanting changes is not a yes", ex(bo).preview_change("record_client_consent", {**base, "given": True, "note": "Sell less"}), "not consented")
    await refused("it says what they want", ex(bo).preview_change("record_client_consent", {**base, "given": False}), "what the client wants changed")
    await refused("an answer that is neither", ex(bo).preview_change("record_client_consent", {**base, "given": "perhaps", "note": "x"}), "true or false")
    shown = await card(bo, "record_client_consent", {**base, "given": "false", "note": "Sell half of that"})
    check("the word false is a no on the card", shown["Answer"].startswith("No, the client wants changes"), True)
    done = await ex(bo).record_client_consent({**base, "given": "false", "note": "Sell half of that"})
    row = await row_of(changes)
    check("recorded as declined, with what they asked", (row.status, row.wants_changes, row.note, done["status"], await orders(changes)),
          ("declined", True, "Sell half of that", "dismissed", 0))
    check("the proposal says so", changes.decision_note, "The client wants changes: Sell half of that")

    print("\n=== Changed orders ===")
    edited = await asked("edited")
    edited.modified_payload = {**edited.payload, "order_set": [{**o, "quantity": o["quantity"] - 1} for o in edited.payload["order_set"]]}
    await s.flush()
    await refused("a request for changed orders does not go", ex(ann).preview_change("send_consent_request", {"recommendation_id": str(edited.id)}), "changed")
    check("and its estimate would read not assessed", "not assessed for these trades" in " ".join(cr.tax_lines(firm, edited)), True)
    partial = Recommendation(payload={"order_set": [], "india_tax": {"estimated_tax": 5.0, "incomplete": ["income"]}})
    check("an incomplete estimate is not stated", cr.tax_lines(firm, partial), ["Estimated tax: not assessed, no annual income on file."])

    print("\n=== WhatsApp only inside its window ===")
    wa = await asked("wa")
    whatsapp.register(Provider())
    try:
        ask = {"recommendation_id": str(wa.id), "channel": "whatsapp"}
        await refused("without the client's opt-in", ex(ann).preview_change("send_consent_request", ask), "not opted in")
        s.add(ConsentRecord(firm_id=firm.id, household_id=homes["wa"].id, kind="whatsapp", status="granted", given_by="wa",
                            given_on=today, method="e_signature", evidence="Opt-in form", recorded_by="test"))
        await s.flush()
        await refused("outside the window a template cannot carry the trades", ex(ann).preview_change("send_consent_request", ask),
                      "template cannot", "secure thread")
        s.add(MessageDelivery(firm_id=firm.id, household_id=homes["wa"].id, event="inbound", channel="whatsapp", happened_at=utcnow(),
                              created_at=utcnow()))
        await s.flush()
        shown = await card(ann, "send_consent_request", ask)
        check("inside it, the card names the channel", shown["Channel"].startswith("WhatsApp"), True)
        out = await ex(ann).execute("send_consent_request", ask)
        check("and it goes with the status the channel reported", (out["sent"]["channel"], out["sent"]["delivery"]["state"], out["sent"]["words"] == shown["Message"]),
              ("whatsapp", "sent", True))
    finally:
        whatsapp.PROVIDERS.pop("stub", None)

    print("\n=== Who reads ===")
    everyone = await route.requests(None, user=users["cora"], firm=firm, session=s)
    check("compliance reads each request and the words", (everyone["total"] > 3, any("words" in x for r in everyone["requests"] for x in r["sends"])), (True, True))
    ops = await route.requests(None, user=users["ops"], firm=firm, session=s)
    check("operations reads where each stands, not the words", (ops["total"], any("words" in x for r in ops["requests"] for x in r["sends"])),
          (everyone["total"], False))
    his = await ex(bo).read_consent_requests({})
    check("an adviser reads their own households", ({r["client"] for r in his["requests"]}, his["scope"]), ({"Changes family"}, "yours"))
    await refused("research reads none", ex(res).read_consent_requests({}), "")
    await refused("a client reads none", ex(users["cli"]).read_consent_requests({}), "")
    await refused("another firm's household", route.requests(homes["wa"].id, user=users["oadv"], firm=other, session=s), "not found")
    check("another firm reads none of these", (await ex(users["oadv"]).read_consent_requests({}))["total"], 0)
    opened = await ex(ann).execute("open_view", {"view": "consents", "tab": "requests"})
    check("the tab opens beside the conversation", opened["view"], "/studio/consents?tab=requests")

    print("\n=== A campaign's terms, expiry and asking again ===")
    await mg.propose(s, firm, res, model="Core", lines=None, label="v1", pack="The committee puts this version forward.", pack_document="Pack 1")
    await mg.decide(s, firm, pm, model="Core", decision="approve", minutes_document="Minutes 1")
    await client("wave", model_id=core.id, holdings=((eq, 500), (debt, 500)))
    await mg.propose(s, firm, res, model="Core", lines=[{"symbol": "EQ2", "target_weight": 0.5}, {"symbol": "DEBT", "target_weight": 0.5}],
                     label="v2", pack="The committee puts this version forward.", pack_document="Pack 2")
    await mg.decide(s, firm, pm, model="Core", decision="approve", minutes_document="Minutes 2")
    await s.flush()
    end = today + timedelta(days=20)
    campaign = {"model": "Core", "window_ends": end.isoformat(), "reason": "Put the new version to its followers."}
    shown = await card(pm, "open_model_campaign", campaign)
    check("none stated means none", (shown["Consent requests: last day to answer"].startswith("None stated"), shown["Consent requests: chase"]),
          (True, "None stated"))
    await refused("a last day in the past", ex(pm).preview_change("open_model_campaign",
                  {**campaign, "consent_expires_on": (today - timedelta(days=1)).isoformat()}), "past")
    campaign.update(consent_expires_on=(today + timedelta(days=15)).isoformat(), chase_days="2,5")
    shown = await card(pm, "open_model_campaign", campaign)
    check("the card states both", (shown["Consent requests: last day to answer"], "2 and 5 day(s)" in shown["Consent requests: chase"]),
          (firm_time.spoken(today + timedelta(days=15)), True))
    result = await ex(pm).execute("open_model_campaign", campaign)
    check("the campaign keeps them", (result["consent_expires_on"], result["chase_days"], result["counts"]),
          (campaign["consent_expires_on"], [2, 5], {"proposed": 1}))
    first = (await s.execute(select(Recommendation).where(Recommendation.subject_id == mandates["wave"].id))).scalar_one()
    shown = await card(ann, "decide_recommendation", {"recommendation_id": str(first.id), "action": "approve"})
    check("the approval card says what the request will carry", shown.get("Consent: last day to answer"), firm_time.spoken(today + timedelta(days=15)))
    await decide(first)
    row = await row_of(first)
    check("the request carries them", (row.expires_on, row.chase_days), (today + timedelta(days=15), [2, 5]))
    await refused("a request's campaign day is not moved", ex(ann).preview_change("send_consent_request",
                  {"recommendation_id": str(first.id), "expires_on": (today + timedelta(days=18)).isoformat()}), "not moved")
    await refused("an open campaign's terms do not change", ex(pm).preview_change("open_model_campaign", {"model": "Core", "chase_days": "9"}),
                  "do not change")
    SHIFT[0] = 16
    found = await mc.find(s, firm, model="Core")
    view = await mc.view(s, firm, found, role=R.PORTFOLIO_TEAM, user_id=pm.id)
    check("past its day the member reads expired", view["rows"][0]["state"], "expired")
    await cr.sweep(s, firm)
    view = await mc.view(s, firm, found, role=R.PORTFOLIO_TEAM, user_id=pm.id)
    check("closed, it counts as proposed and not executed, needing consent",
          (view["rows"][0]["state"], view["completion"], view["consent"]["of"], view["unfinished"]),
          ("expired", {"executed": 0, "of": 1, "rate_pct": 0.0}, 1, 0))
    check("and is not asked again past the campaign's day", view["rows"][0]["ask_again"], False)
    await refused("so opening again adds nothing", ex(pm).preview_change("open_model_campaign", {"model": "Core"}), "nothing to add")
    board = await cs.consent_execution(await cs._book(s, firm, role=R.COMPLIANCE, user_id=users["cora"].id))
    check("the scoreboard counts it expired, in the denominator", (board["data"]["expired"], board["data"]["withdrawn"]), (2, 1))
    SHIFT[0] = 21
    check("the window closing raises no second task for it", await mc.chase(s, firm), {"raised": 0})
    check("one task for it", len([t_ for t_ in await tasks_of("wave") if "expired" in t_.title]), 1)
    SHIFT[0] = 0

    # An approval after the campaign's day is refused: nobody could answer the request it would raise.
    await client("late", model_id=core.id, holdings=((eq, 500), (debt, 500)))
    await ex(pm).execute("open_model_campaign", {"model": "Core"})
    late = (await s.execute(select(Recommendation).where(Recommendation.subject_id == mandates["late"].id))).scalar_one()
    SHIFT[0] = 16
    await refused("approving past the campaign's day", decide(late), "expired")
    await refused("and on its card", ex(ann).preview_change("decide_recommendation", {"recommendation_id": str(late.id), "action": "approve"}), "expired")
    check("it stays open to dismiss", late.status, "proposed")
    SHIFT[0] = 0

    # A last day a person stated on one request, in a campaign with none, leaves the member to be asked again.
    row_ = (await s.execute(select(mc.ModelCampaign))).scalars().first()
    row_.consent_expires_on = None
    await s.flush()
    await decide(late)
    held = await row_of(late)
    held.expires_on = today
    await s.flush()
    SHIFT[0] = 1
    await cr.sweep(s, firm)
    view = await mc.view(s, firm, found, role=R.PORTFOLIO_TEAM, user_id=pm.id)
    member = next(m for m in view["rows"] if m["mandate_id"] == str(mandates["late"].id))
    check("closed with the campaign still open, it may be asked again", (member["state"], member["ask_again"]), ("expired", True))
    before_n = await count(Recommendation, Recommendation.subject_id == mandates["late"].id)
    await ex(pm).execute("open_model_campaign", {"model": "Core"})
    check("with a new proposal and a fresh decision", (await count(Recommendation, Recommendation.subject_id == mandates["late"].id),
          await count(Recommendation, Recommendation.subject_id == mandates["late"].id, Recommendation.status == "proposed")), (before_n + 1, 1))
    SHIFT[0] = 0


async def _blocked(s, firm, rec):
    why = await consent.blocked(s, firm=firm, rec=rec)
    if why:
        raise consent.ConsentError(why)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
