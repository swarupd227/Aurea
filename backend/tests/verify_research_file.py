"""Prove the research file, its watch triggers and the exit protocol (B-446).

  - a segment or a scheme is recorded as active or passive only with its evidence (report, date, finding), which is read
    back as recorded; research and the portfolio team write, on a Confirm card held server-side that runs once;
  - each trigger states its own figure, and fires only on recorded facts: a later manager, a disclosure outside a
    recorded limit, recorded assets, real history against a named reference; otherwise it is not assessed;
  - a fired trigger is raised with a day to decide it by; a rerun refreshes one open item and one open proposal, and an
    undecided item ages past its clock;
  - the scheme watch stops at a proposal at any tier and trades nothing; only research or the portfolio team decides,
    with a reason; dismissing decides nothing;
  - watch moves the shelf without lifting a gate and never reopens a closed product; exit closes it, gives each holding
    household's adviser a task and shows who holds it; rolling back reopens the triggers and leaves the shelf;
  - the exit protocol reads real prices only, an adviser their own households, research no tax detail, a PMS product in
    kind; a client reads none of it; one firm only; nothing outside India is watched;
  - the construction scoreboard counts theses, reviews and clocks; the demonstration seed invents no finding.

Every figure and name below is a test figure. Runs against a throwaway SQLite database, with no network.

    python -m tests.verify_research_file
"""
from __future__ import annotations

import asyncio
import calendar
import logging
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path

import structlog
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents.catalogue import CATALOGUE
from app.agents.schedules import DEFAULT_SCHEDULES
from app.api import research_file as api
from app.api import studio
from app.atlas import runtime
from app.atlas.base import Subject
from app.atlas.registry import get_agent
from app.aurea_core import (construction_scoreboard as cs, decision_memory, firm_time, product_exit, research_file as rf,
                            scheme_facts, scheme_screen, shelf)
from app.core import agent_runs, decision_rights
from app.core.db import Base, utcnow
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState
from app.llm import follow_ups
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.gateway import Gateway, GatewayError
from app.models.agent_preference import AgentPreference
from app.models.engagement import Task
from app.models.enums import AgentKey, HumanAction, RecommendationStatus as RS, UserRole as R
from app.models.governance import LedgerEntry, Recommendation, SurveillanceFlag
from app.models.graph import Account, Household, Mandate, Person, RelationshipEdge
from app.models.held_away import HeldAwayHolding
from app.models.identity import User
from app.models.india_batch_a import SecuritiesPledge
from app.models.portfolio import Holding, Instrument, Price, TaxLot, Transaction
from app.models.research_file import ResearchThesis, SegmentChoice, WatchDisposition, WatchItem
from app.models.shelf import ProductDecision
from app.models.sip import Sip
from app.models.tenant import AgentConfig, Firm
from app.models.thread import MessageRole, PendingAction, Thread, ThreadKind, ThreadMessage, ToolCall
from app.models.trading import Order
from seed import ai_governance_backfill, india_research_file

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
KEYS = ("read_research_file", "record_segment_choice", "record_research_thesis", "disposition_watch", "read_exit_protocol")
WRITES = KEYS[1:4]
AGENT = AgentKey.SCHEME_WATCH


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, rf.ResearchError, product_exit.ExitError, GatewayError, decision_rights.DecisionForbidden,
            decision_memory.PreferenceError, runtime.pre_advice.PreAdviceError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:170]}")
    except HTTPException as e:
        ok = all(c.lower() in str(e.detail).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused {e.status_code} - {str(e.detail)[:150]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def bad(label: str, call, *contains: str) -> None:
    try:
        call()
    except rf.ResearchError as e:
        check(label, all(c.lower() in str(e).lower() for c in contains), True)
    else:
        check(label, "accepted", "refused")


def end_of(key: int) -> date:
    year, month = key // 12, key % 12 + 1
    return date(year, month, calendar.monthrange(year, month)[1])


# -- Pure ---------------------------------------------------------------------------------------------------------------

def pure() -> None:
    print("\n=== Triggers as research states them ===")
    got = rf.parse_triggers("Manager change; style drift; assets up 40%; assets above Rs 20,000 crore; "
                            "3y behind reference by 2 points; 1 year downside capture above 110%")
    check("six kinds, each with the figure stated", [(t["kind"], t.get("years"), t.get("threshold")) for t in got],
          [("manager_change", None, None), ("style_drift", None, None), ("assets_growth", None, 40.0), ("assets_above", None, 20000.0),
           ("behind_reference", 3, 2.0), ("downside_capture", 1, 110.0)])
    bad("none at all", lambda: rf.parse_triggers(""), "at least one")
    bad("an asset trigger with no figure", lambda: rf.parse_triggers("asset surge"), "not a trigger")
    bad("performance with no figure", lambda: rf.parse_triggers("behind reference"), "not a trigger")
    bad("a window the screen does not read", lambda: rf.parse_triggers("2y downside capture above 100%"), "year windows")
    bad("a figure of nothing", lambda: rf.parse_triggers("assets up 0%"), "above 0")
    bad("the same one twice", lambda: rf.parse_triggers("manager change; manager exit"), "twice")

    print("\n=== Evidence ===")
    today = date(2026, 6, 1)
    check("none given is none", rf.parse_evidence(None, today), [])
    bad("a finding with no report", lambda: rf.parse_evidence([{"as_of": "2026-01-01", "finding": "Active trailed the index"}], today), "report")
    bad("a report with no date", lambda: rf.parse_evidence([{"source": "Scorecard", "finding": "Active trailed the index"}], today), "date")
    bad("a report with no finding", lambda: rf.parse_evidence([{"source": "Scorecard", "as_of": "2026-01-01"}], today), "finding")
    bad("a date ahead", lambda: rf.parse_evidence([{"source": "Scorecard", "as_of": "2027-01-01", "finding": "Active trailed the index"}], today), "ahead")

    print("\n=== What a trigger reads ===")
    say = lambda v: f"Rs {v:,.0f}"  # noqa: E731
    screen = {"manager": {"name": None, "since": None, "document": None, "as_of": None}, "capacity": {"aum": []},
              "drift": {"outside": [], "assessed": False, "reason": "no limit is recorded from the scheme document", "not_stated": 0},
              "reference": None, "windows": [{"years": y, "rolling": {"assessed": False, "reason": "too short", "against": None},
                                              "capture": {"assessed": False, "reason": "too short"}} for y in (1, 3, 5)]}
    states = [rf.evaluate(t, {}, screen, say)["state"] for t in got]
    check("with nothing recorded, every trigger is not assessed", states, ["not_assessed"] * 6)
    base = {"manager_name": "A. Invented", "aum": 100.0, "aum_on": "2026-01-01"}
    screen["capacity"] = {"aum": [{"on": "2026-01-01", "aum": 100.0, "shown": "Rs 100", "document": "d"}]}
    check("assets unchanged since the thesis are clear", rf.evaluate(got[2], base, screen, say)["state"], "clear")
    screen["capacity"]["aum"].append({"on": "2026-05-01", "aum": 139.0, "shown": "Rs 139", "document": "d2"})
    check("up 39% is under a 40% line", rf.evaluate(got[2], base, screen, say)["state"], "clear")
    screen["capacity"]["aum"][-1]["aum"] = 140.0
    check("up 40% reaches it", rf.evaluate(got[2], base, screen, say)["state"], "firing")
    screen["manager"] = {"name": "a. invented", "since": None, "document": "d", "as_of": "2026-05-01"}
    check("the same manager in other letters is clear", rf.evaluate(got[0], base, screen, say)["state"], "clear")
    screen["drift"] = {"outside": [], "assessed": True, "reason": None, "not_stated": 1, "as_of": "2026-05-01"}
    check("drift with a limit unread clears nothing", rf.evaluate(got[1], base, screen, say)["state"], "not_assessed")


# -- The database ---------------------------------------------------------------------------------------------------------

async def count(s, model, *where) -> int:
    return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar()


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
    firm = Firm(id=uuid.uuid4(), name="Oak", slug="oak-rf", base_currency="INR", jurisdiction="IN", settings={})
    other = Firm(id=uuid.uuid4(), name="Elm", slug="elm-rf", base_currency="INR", jurisdiction="IN", settings={})
    kiwi = Firm(id=uuid.uuid4(), name="Kiwi", slug="kiwi-rf", base_currency="NZD", jurisdiction="NZ", settings={})
    s.add_all([firm, other, kiwi])
    await s.flush()
    today = firm_time.today(firm)
    users: dict = {}

    def user(name, role, f=None):
        u = User(id=uuid.uuid4(), firm_id=(f or firm).id, email=f"{uuid.uuid4().hex}@x.test", full_name=name, role=role,
                 hashed_password="x", is_active=True)
        s.add(u)
        users[name] = u
        return u

    ann, bo = user("Ann Adviser", R.ADVISER), user("Bo Adviser", R.ADVISER)
    rita, pia = user("Rita Research", R.RESEARCH_CIO), user("Pia Manager", R.PORTFOLIO_TEAM)
    cora, adam = user("Cora Compliance", R.COMPLIANCE), user("Adam Admin", R.ADMIN)
    cleo, opal = user("Cleo Client", R.CLIENT), user("Opal Ops", R.OPERATIONS)
    elm_rita, kim = user("Elm Research", R.RESEARCH_CIO, other), user("Kim Research", R.RESEARCH_CIO, kiwi)
    await s.flush()

    def ex(u):
        return ToolExecutors(s, u.id, u.role, u.firm_id)

    def instrument(symbol, name, asset_class="equity", f=None, **tags):
        i = Instrument(id=uuid.uuid4(), firm_id=(f or firm).id, symbol=symbol, name=name, asset_class=asset_class, currency="INR",
                       values_tags=tags, private_attributes={})
        s.add(i)
        return i

    def price(inst, day, close, source="amfi", real=True):
        s.add(Price(firm_id=inst.firm_id, instrument_id=inst.id, as_of=day, close=close, currency="INR", source=source, is_real=real))

    flex = instrument("FLEX", "Invented Flexi Fund", amfi_code="991001", scheme="Invented Flexi Fund", fund_plan="direct",
                      tax_class="equity_fund", isin="INF000X01010")
    idx = instrument("IDXF", "Invented Index Fund", amfi_code="991002", scheme="Invented Index Fund", fund_plan="direct", tax_class="equity_fund")
    syn = instrument("SYNF", "Invented Synthetic Fund", amfi_code="991003", scheme="Invented Synthetic Fund", fund_plan="direct")
    etf = instrument("REFETF", "Invented Reference ETF")
    pms = instrument("PMSX", "Invented Portfolio Strategy")
    theirs = instrument("THEIRS", "Elm Fund", f=other, amfi_code="991009", scheme="Elm Fund", fund_plan="direct")
    await s.flush()
    # Thirty month-ends: the fund trails the reference and falls half as far again in each falling month.
    now_key = today.year * 12 + today.month - 1
    fund_value = ref_value = 100.0
    for n in range(30):
        key = now_key - 30 + n
        if n:
            falling = n % 4 == 3
            fund_value *= 0.97 if falling else 1.01
            ref_value *= 0.98 if falling else 1.015
        price(flex, end_of(key), round(fund_value, 6))
        price(etf, end_of(key), round(ref_value, 6), source="yahoo")
        price(syn, end_of(key), round(fund_value, 6), source="synthetic", real=False)
    price(flex, today, 120.0)
    price(pms, today, 50.0, source="yahoo")
    price(idx, today, 10.0, source="synthetic", real=False)

    homes: dict = {}

    async def home(name, adviser=None, units=0.0, inst=None, lots=()):
        h = Household(id=uuid.uuid4(), firm_id=firm.id, name=name)
        s.add(h)
        await s.flush()
        p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=f"{name} Person")
        s.add(p)
        if adviser is not None:
            s.add(RelationshipEdge(firm_id=firm.id, kind="adviser", from_type="user", from_id=adviser.id, to_type="household", to_id=h.id))
        await s.flush()
        m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name=f"{name} mandate", mandate_type="advisory", suitability={},
                    constraints={"service_track": "investment_adviser"})
        s.add(m)
        await s.flush()
        a = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name=f"{name} account", currency="INR", cash_balance=0)
        s.add(a)
        await s.flush()
        if units:
            row = Holding(id=uuid.uuid4(), firm_id=firm.id, account_id=a.id, instrument_id=inst.id, quantity=units, market_value=units * 100,
                          cost_basis=units * 90)
            s.add(row)
            await s.flush()
            for quantity, cost, days in lots:
                s.add(TaxLot(firm_id=firm.id, holding_id=row.id, quantity=quantity, cost_per_unit=cost, acquired_on=today - timedelta(days=days)))
        homes[name] = (h, p, m, a)
        await s.flush()
        return homes[name]

    await home("Alpha", ann, 1000, flex, ((600, 80, 800), (400, 110, 100)))
    await home("Beta", bo, 500, flex)                          # no lots on file
    await home("Gamma", None, 200, pms)
    await home("Delta", ann)                                   # a SIP and nothing held
    await home("Epsilon", bo, 100, idx)
    s.add(Sip(firm_id=firm.id, account_id=homes["Delta"][3].id, instrument_id=flex.id, amount=5000, day_of_month=5, starts_on=today,
              history=[], recorded_by="x"))
    s.add(SecuritiesPledge(firm_id=firm.id, account_id=homes["Alpha"][3].id, instrument_id=flex.id, kind="pledge", lender="Invented Bank",
                           units=100, marked_on=today, source_document="Lien letter", recorded_by="x"))
    s.add(HeldAwayHolding(firm_id=firm.id, household_id=homes["Gamma"][0].id, institution="Invented Broker", instrument_name="Flexi",
                          isin="INF000X01010", value=25000, currency="INR", value_on=today, source_document="Statement", recorded_by="x",
                          status="current", attributes={}))
    await s.commit()

    research, manager, adviser = ex(rita), ex(pia), ex(ann)

    print("\n=== Registration, roles and pages ===")
    check("five tools", [k for k in KEYS if k not in TOOLS], [])
    check("the writes stop for a Confirm", [TOOLS[k].change_state == ToolChangeState.PAUSE_FOR_CONFIRMATION for k in WRITES], [True] * 3)
    check("research and the portfolio team write", [TOOLS[k].roles_required for k in WRITES], [{R.RESEARCH_CIO, R.PORTFOLIO_TEAM}] * 3)
    check("no client tool and no client reader",
          [k for k in KEYS if k in CLIENT_TOOLS or R.CLIENT in TOOLS[k].roles_required], [])
    check("each read leads somewhere", [k for k in ("read_research_file", "read_exit_protocol") if k not in follow_ups.FOLLOWS], [])
    agent = get_agent(AGENT)
    check("the agent is in the catalogue, scheduled and firm-wide",
          (AGENT in CATALOGUE, CATALOGUE[AGENT]["subject"], agent.scheduled, AGENT in DEFAULT_SCHEDULES), (True, "firm", True, True))
    check("it always proposes", (agent.always_proposes, agent_runs.forced_to_proposal(AGENT)), (True, True))
    check("research and the portfolio team start it", agent_runs.run_roles(AGENT), frozenset({R.RESEARCH_CIO, R.PORTFOLIO_TEAM}))
    check("and alone decide it, in every direction",
          [sorted(r.value for r in decision_rights.roles_for(AGENT, d)) for d in ("approve", "modify", "dismiss", "rollback", "revise")],
          [["portfolio_team", "research_cio"]] * 5)
    check("only research is asked to", [decision_rights.queue_action(r, AGENT) for r in (R.RESEARCH_CIO, R.ADVISER, R.COMPLIANCE, R.ADMIN)],
          ["decide", None, None, None])
    check("a watch finding is never held back", AGENT.value in decision_memory.NEVER_HELD, True)
    inventory = {row[0] for row in ai_governance_backfill._AGENTS + ai_governance_backfill._TOOLS}
    check("inventoried", [k for k in (AGENT.value, *KEYS) if k not in inventory], [])
    route = (ROOT / "backend" / "app" / "api" / "research_file.py").read_text(encoding="utf-8")
    check("the routes only read", {m for r in api.router.routes for m in r.methods}, {"GET"})
    check("with the shelf's readers", "ReaderDep" in route, True)
    await refused("a client reads no route", api.ReaderDep.dependency(user=cleo), "insufficient")
    check("the client's own view reads none of it",
          [w for w in ("research_file", "product_exit") if w in (ROOT / "backend/app/aurea_core/client_view.py").read_text(encoding="utf-8")], [])
    front = ROOT / "frontend"
    renderer = (front / "app/workspace/components/artifacts/ArtifactRenderer.tsx").read_text(encoding="utf-8")
    panes = (front / "lib/paneViews.ts").read_text(encoding="utf-8")
    check("each tool draws a card and opens the shelf", [k for k in KEYS if f'case "{k}":' not in renderer or f'case "{k}":' not in panes], [])
    cards = "".join((front / "app/workspace/components/artifacts" / f).read_text(encoding="utf-8")
                    for f in ("ResearchFileCard.tsx", "ExitProtocolCard.tsx"))
    check("the cards carry their test ids", [w for w in ("research-file-card", "research-watch-item", "research-clock", "research-evidence",
          "exit-protocol-card", "exit-holder-row", "exit-route") if w not in cards], [])
    check("the proposal card shows the triggers and asks the reason",
          (lambda t: ("rec-scheme-watch" in t, '"scheme_watch"].includes(rec.payload?.signal)' in t))(
              (front / "components/RecommendationCard.tsx").read_text(encoding="utf-8")), (True, True))

    print("\n=== Recording: evidence, or nothing ===")
    soon = (today + timedelta(days=90)).isoformat()
    proof = [{"source": "Invented Scorecard, mid-year", "as_of": (today - timedelta(days=30)).isoformat(),
              "finding": "Invented finding: most large cap funds trailed their index over the long window."}]
    choice = {"segment": "large", "active_or_passive": "passive", "reason": "The team holds the large cap core in index funds",
              "evidence": proof}
    thesis = {"symbol": "FLEX", "role": "satellite", "active_or_passive": "active", "segment": "flexi_or_multi",
              "why": "Held for a manager the team has met and can name", "would_end": "The manager leaving or the mandate drifting",
              "evidence": [{"source": "Invented research note 12", "as_of": today.isoformat(), "finding": "The team's own review of the process."}],
              "triggers": "manager change; style drift; assets up 40%; assets above 2000 crore; 1y behind reference by 2 points; "
                          "1y downside capture above 110%", "clock_days": 14, "review_due": soon}
    for label, change, words in (
            ("active with no evidence", {"evidence": []}, "with its evidence"),
            ("passive with no evidence", {"active_or_passive": "passive", "evidence": None}, "with its evidence"),
            ("no triggers", {"triggers": ""}, "at least one"), ("no clock, and no default", {"clock_days": None}, "no default"),
            ("a clock too long", {"clock_days": 400}, "1 to 90"), ("a review date gone", {"review_due": today.isoformat()}, "after today"),
            ("no review date", {"review_due": ""}, "due for review"), ("an unknown role", {"role": "hobby"}, "role is one of"),
            ("neither active nor passive", {"active_or_passive": "both"}, "choice is one of"),
            ("no reason held", {"why": "good"}, "why the scheme is held"), ("nothing that would end it", {"would_end": ""}, "would end"),
            ("a product that is no scheme", {"symbol": "REFETF"}, "amfi code"), ("another firm's scheme", {"symbol": "THEIRS"}, "no scheme"),
            ("a segment not said or recorded", {"segment": ""}, "say the segment")):
        await refused(f"the card refuses {label}", research.preview_change("record_research_thesis", {**thesis, **change}), words)
    for who in (ann, cora, adam, opal, cleo):
        await refused(f"{who.role.value} cannot record, on the card", ex(who).preview_change("record_research_thesis", thesis), "research team")
        await refused(f"{who.role.value} cannot record a choice", ex(who).record_segment_choice(choice), "research team")
    await refused("a segment choice with no evidence", research.preview_change("record_segment_choice", {**choice, "evidence": []}), "evidence")
    await refused("outside India", ex(kim).record_segment_choice(choice), "Indian firm")

    async def pend(who, tool_key, tool_inputs):
        thread = Thread(id=uuid.uuid4(), firm_id=who.firm_id, kind=ThreadKind.ASK_ASTRA, created_by_user_id=who.id)
        s.add(thread)
        await s.flush()
        msg = ThreadMessage(thread_id=thread.id, role=MessageRole.ASTRA, text="", suggestions=[])
        s.add(msg)
        await s.flush()
        call = ToolCall(message_id=msg.id, tool_key=tool_key, inputs=tool_inputs)
        s.add(call)
        await s.flush()
        action = PendingAction(thread_id=thread.id, tool_call_id=call.id, confirmation_text="?", requires_user_id=who.id)
        s.add(action)
        await s.commit()
        return action.id

    async def confirm(who, tool_key, tool_inputs, yes=True):
        action = await pend(who, tool_key, tool_inputs)
        return action, await Gateway(s, who.id, who.role, who.firm_id).confirm_pending_action(action, yes)

    async def fresh():
        for obj in (firm, other, kiwi, flex, idx, syn, etf, pms, theirs, *users.values(), *[x for h in homes.values() for x in h]):
            await s.refresh(obj)

    card = {r["label"]: r["value"] for r in (await research.preview_change("record_segment_choice", choice))["rows"]}
    check("the card names the choice and the report with its date",
          (card["Segment"], card["Active or passive"], "Invented Scorecard" in card["Evidence 1"]), ("Large cap", "Passive", True))
    await confirm(rita, "record_segment_choice", choice, yes=False)
    await fresh()
    check("Not now writes nothing", await count(s, SegmentChoice), 0)
    action, done = await confirm(rita, "record_segment_choice", choice)
    await fresh()
    check("confirmed once", (done["status"], await count(s, SegmentChoice)), ("confirmed", 1))
    await refused("a second Confirm runs nothing", Gateway(s, rita.id, rita.role, firm.id).confirm_pending_action(action, True), "already")
    await fresh()
    check("and the finding is said only with its report and date",
          all(w in done["result"]["message"] for w in ("Invented Scorecard", "Invented finding")), True)

    rested = {**thesis, "symbol": "IDXF", "segment": "large", "role": "core", "active_or_passive": "passive", "evidence": [],
              "triggers": "manager change"}
    card = {r["label"]: r["value"] for r in (await manager.preview_change("record_research_thesis", rested))["rows"]}
    check("a thesis may rest on the segment's evidence, and shows it", "Invented Scorecard" in card["Segment's evidence"], True)
    await refused("but not for the other choice",
                  research.preview_change("record_research_thesis", {**rested, "active_or_passive": "active"}), "recorded as passive")

    # What the documents state before the thesis is written: the manager and assets it will be read against.
    async def facts(days, **terms):
        await scheme_facts.record_facts(s, firm, R.RESEARCH_CIO, by="rae", symbol="FLEX", document=f"Factsheet of {days} days ago",
                                        as_of=today - timedelta(days=days), **terms)

    await facts(60, manager_name="A. Invented", manager_since=today - timedelta(days=900), aum_crore=1000, aum_on=today - timedelta(days=60))
    await s.commit()
    card = {r["label"]: r["value"] for r in (await research.preview_change("record_research_thesis", thesis))["rows"]}
    check("the card reads every trigger today", [card[f"Trigger {n}"].split("today: ")[1].split(",")[0] for n in range(1, 7)],
          ["clear", "not assessed", "clear", "clear", "not assessed", "not assessed"])
    check("and says what it changes", (card["Decide within"], card["Changes"].startswith("The research file")),
          ("14 day(s) of a trigger being raised", True))
    check("the card writes nothing", await count(s, ResearchThesis), 0)
    action, done = await confirm(rita, "record_research_thesis", thesis)
    await fresh()
    check("the thesis is recorded once", (done["status"], await count(s, ResearchThesis), done["result"]["thesis"]["version"]),
          ("confirmed", 1, 1))
    await manager.record_research_thesis(rested)
    check("evidence is read back as recorded",
          (done["result"]["thesis"]["evidence"][0]["source"], "Invented research note 12" in done["result"]["message"]),
          ("Invented research note 12", True))
    seen = await adviser.read_research_file({"symbol": "FLEX"})
    check("an adviser reads it and cannot record", (seen["thesis"]["choice"], seen["can_record"]), ("active", False))
    check("a scheme with none says so", "does not mean it was never researched" in (await adviser.read_research_file({"symbol": "SYNF"}))["message"], True)
    await refused("another firm reads nothing of it", ex(elm_rita).read_research_file({"symbol": "FLEX"}), "no scheme")
    nz = await ex(kim).read_research_file({})
    check("nothing is kept outside India", (nz["applies"], nz["schemes"]), (False, []))
    check("recording moved no shelf decision or order", (await count(s, ProductDecision), await count(s, Order)), (0, 0))
    await s.commit()

    # -- The watch ---------------------------------------------------------------------------------------------------------
    async def run(trigger="schedule"):
        r = await runtime.run_agent(s, firm=firm, agent_key=AGENT, subject=Subject("firm", firm.id, firm.name), trigger=trigger)
        await s.commit()
        return r

    async def open_recs():
        return (await s.execute(select(Recommendation).where(Recommendation.agent_key == AGENT.value, Recommendation.status == RS.PROPOSED)
                                .order_by(Recommendation.created_at))).scalars().all()

    async def items():
        return await rf.items_on_file(s, firm_id=firm.id, instrument_id=flex.id)

    async def kinds_open():
        return sorted(i.kind for i, d in await items() if rf.item_state(d) == "open")

    print("\n=== A trigger fires only on a recorded fact ===")
    s.add(AgentConfig(firm_id=firm.id, agent_key=AGENT.value, enabled=True, default_tier="tier_3"))
    await s.commit()
    await run()
    check("nothing recorded to fire it: no item, no proposal", (await count(s, WatchItem), len(await open_recs())), (0, 0))
    await facts(20, manager_name="B. Invented", manager_since=today - timedelta(days=25))
    await run()
    rec = (await open_recs())[0]
    check("a later document naming another manager fires that trigger alone", await kinds_open(), ["manager_change"])
    item = (await items())[0][0]
    check("raised today, due in the thesis's own days", (item.raised_on, item.due_on), (today, today + timedelta(days=14)))
    check("the finding names both managers and the document",
          all(w in item.finding for w in ("B. Invented", "A. Invented", "Factsheet of 20 days ago")), True)
    check("one proposal, held at tier 3, proposing watch", (str(rec.tier), str(rec.status), rec.payload["disposition"], rec.subject_id == flex.id),
          ("tier_3", "proposed", "watch", True))
    check("it decided nothing and moved nothing",
          (await count(s, WatchDisposition), await count(s, ProductDecision), await count(s, Order)), (0, 0, 0))
    check("surveillance paused nothing", (await count(s, SurveillanceFlag, SurveillanceFlag.severity == "high")), 0)

    first = rec.id
    await run()
    recs = await open_recs()
    check("a rerun refreshes: one item, the same proposal", (await count(s, WatchItem), [r.id for r in recs], recs[0].payload["refreshed"]["times"]),
          (1, [first], 2))

    await facts(10, aum_crore=2500, aum_on=today - timedelta(days=10))
    await run()
    check("recorded assets fire both asset triggers", await kinds_open(), ["assets_above", "assets_growth", "manager_change"])
    await scheme_screen.record_basis(s, firm, R.RESEARCH_CIO, by="rae", symbol="FLEX", document="Scheme document limits",
                                     as_of=today, limits="large min 60%")
    await run()
    check("a limit with no disclosure fires nothing", "style_drift" in await kinds_open(), False)

    async def disclose(days, large):
        await scheme_screen.record_portfolio(s, firm, R.RESEARCH_CIO, by="rae", symbol="FLEX", document=f"Portfolio {days}",
                                             as_of=today - timedelta(days=days), cap_split=f"large {large}%")

    await disclose(40, 50)
    await run()
    check("a disclosure below the recorded minimum fires drift", "style_drift" in await kinds_open(), True)
    check("no reference named: performance is not watched", [k for k in await kinds_open() if k.startswith(("behind", "downside"))], [])
    await scheme_screen.record_basis(s, firm, R.RESEARCH_CIO, by="rae", symbol="FLEX", document="Research note naming a reference",
                                     as_of=today, reference="REFETF")
    await run()
    check("with a reference and real history, both performance triggers fire", await kinds_open(),
          ["assets_above", "assets_growth", "behind_reference", "downside_capture", "manager_change", "style_drift"])
    recs = await open_recs()
    check("still one proposal for the scheme, carrying six", (len(recs), len(recs[0].payload["items"]), recs[0].id == first), (1, 6, True))
    await manager.record_research_thesis({**thesis, "symbol": "SYNF", "triggers": "1y downside capture above 1%; 1y behind reference by 0.1 points"})
    await scheme_screen.record_basis(s, firm, R.RESEARCH_CIO, by="rae", symbol="SYNF", document="Research note naming a reference",
                                     as_of=today, reference="REFETF")
    await run()
    check("synthetic prices fire nothing", await count(s, WatchItem, WatchItem.instrument_id == syn.id), 0)

    print("\n=== The clock ===")
    for i, _ in await items():
        i.raised_on, i.due_on = today - timedelta(days=30), today - timedelta(days=16)
    await s.commit()
    await run()
    check("a rerun leaves the clock where it started",
          {(i.raised_on, i.due_on) for i, _ in await items()}, {(today - timedelta(days=30), today - timedelta(days=16))})
    rec = (await open_recs())[0]
    check("the proposal is raised in priority and says so", (rec.priority, "6 past the clock" in rec.summary, rec.payload["items"][0]["age_days"]),
          (2, True, 30))
    seen = await research.read_research_file({"symbol": "FLEX"})
    check("an undecided trigger ages", (seen["open"], seen["past_clock"], seen["items"][0]["days_past"]), (6, 6, 16))
    listing = await adviser.read_research_file({})
    check("the list counts them and the held schemes with no file",
          (listing["open"], listing["past_clock"], [x["symbol"] for x in listing["schemes"] if x["holdings"] and not x["thesis"]]),
          (6, 6, []))

    print("\n=== Who decides ===")
    ids = {"recommendation_id": str(rec.id), "action": "approve", "note": "Watch while we meet the new manager"}
    for who in (ann, cora):
        await refused(f"{who.role} cannot decide, on the card", ex(who).preview_change("decide_recommendation", ids), "research or the portfolio team")
        await refused(f"{who.role} cannot record a disposition",
                      ex(who).disposition_watch({"symbol": "FLEX", "decision": "keep", "reason": "Because I say so"}), "research or the portfolio team")
        await refused(f"{who.role} cannot approve on the route",
                      studio.decide_recommendation(rec.id, studio.DecisionIn(action=HumanAction.APPROVE, note="Watch it"), user=who, firm=firm, db=s),
                      "research or the portfolio team")
    await refused("an administrator holds no decision",
                  ex(adam).disposition_watch({"symbol": "FLEX", "decision": "keep", "reason": "Because I say so"}), "research or the portfolio team")
    await refused("no hold may keep it back",
                  decision_memory.prepare(s, firm, rita, recommendation_id=str(rec.id), kind="hold", text="Not now",
                                          until=(today + timedelta(days=30)).isoformat()), "control")
    check("no preference was made", await count(s, AgentPreference), 0)
    await refused("approving needs the reason, on the card",
                  research.preview_change("decide_recommendation", {**ids, "note": ""}), "needs the reason")
    await refused("and in the decision itself",
                  runtime.decide(s, firm=firm, recommendation=rec, action=HumanAction.APPROVE, actor_id=rita.id, actor_label="Rita", note=" "),
                  "needs the reason")
    await refused("modify is not offered in the conversation", research.preview_change("decide_recommendation", {**ids, "action": "modify"}), "disposition")
    await s.refresh(rec)
    check("nothing was decided", (str(rec.status), await count(s, WatchDisposition)), ("proposed", 0))
    await research.decide_recommendation({"recommendation_id": str(rec.id), "action": "dismiss", "note": "Next week"})
    await s.commit()
    check("dismissing decides nothing: all stay open", (await count(s, WatchDisposition), len(await kinds_open())), (0, 6))
    await run()
    recs = await open_recs()
    check("and the next run raises them again", (len(recs), recs[0].id != first, len(recs[0].payload["items"])), (1, True, 6))

    print("\n=== Approving: watch ===")
    await shelf.record_decision(s, firm.id, by="rae", role="research_cio", symbol="FLEX", status="approved", rationale="Passed diligence",
                                document="Diligence paper", reviewed_on=today - timedelta(days=100), next_review_on=today + timedelta(days=100),
                                family="Invented family", share_class="Direct", expense_ratio=0.006)
    await s.commit()
    rec = recs[0]
    ids = {"recommendation_id": str(rec.id), "action": "approve", "note": "Watch while we meet the new manager"}
    card = {r["label"]: r["value"] for r in (await research.preview_change("decide_recommendation", ids))["rows"]}
    check("the card names the decision, the shelf and that nothing trades",
          (card["Decision"], card["Shelf"], card["Trades"].startswith("None"), card["Reason"]),
          ("Watch", "Approved becomes Watch", True, "Watch while we meet the new manager"))
    held = [(float(h.quantity)) for h in (await s.execute(select(Holding).order_by(Holding.quantity))).scalars().all()]
    action, done = await confirm(rita, "decide_recommendation", ids)
    await fresh()
    await s.refresh(rec)
    now = (await shelf.decisions(s, firm.id))[flex.id]
    check("approved once and carried out", (done["status"], str(rec.status), await count(s, WatchDisposition)), ("confirmed", "executed", 6))
    check("the shelf is watch, with the reason, and carries what stood",
          (now.status, now.rationale, now.family, now.share_class, float(now.expense_ratio), now.next_review_on == today + timedelta(days=100)),
          ("watch", "Watch while we meet the new manager", "Invented family", "Direct", 0.006, True))
    check("no order, trade or holding changed",
          (await count(s, Order), await count(s, Transaction),
           [float(h.quantity) for h in (await s.execute(select(Holding).order_by(Holding.quantity))).scalars().all()] == held), (0, 0, True))
    check("watch gives no task", await count(s, Task, Task.source == AGENT.value), 0)
    await run()
    check("decided and unchanged: nothing new is raised", (await count(s, WatchItem), len(await open_recs())), (6, 0))
    seen = await research.read_research_file({"symbol": "FLEX"})
    check("each is on watch, decided after its clock", {(i["state"], i["within_clock"]) for i in seen["items"]}, {("watch", False)})

    print("\n=== Raised again only when the facts show something else ===")
    await facts(5, manager_name="C. Invented", manager_since=today - timedelta(days=6))
    await run()
    check("another manager again is a new item", (await kinds_open(), await count(s, WatchItem)), (["manager_change"], 7))
    await disclose(30, 70)
    await run()
    drift = [(i, d) for i, d in await items() if i.kind == "style_drift"]
    check("back within the limit marks the decided drift cleared", [(i.cleared_on, rf.item_state(d)) for i, d in drift], [(today, "watch")])
    await disclose(20, 45)
    await run()
    check("outside again is raised again", ("style_drift" in await kinds_open(), await count(s, WatchItem)), (True, 8))
    await disclose(15, 75)
    await run()
    open_drift = next(i for i, d in await items() if i.kind == "style_drift" and rf.item_state(d) == "open")
    check("an undecided trigger the facts stop showing stays open, marked",
          ("style_drift" in await kinds_open(), open_drift.cleared_on), (True, today))

    print("\n=== Keep, from the conversation ===")
    terms = {"symbol": "FLEX", "decision": "keep", "reason": "The new manager ran the process before"}
    await refused("no reason", research.preview_change("disposition_watch", {**terms, "reason": ""}), "reason")
    await refused("keeping takes no review date",
                  research.preview_change("disposition_watch", {**terms, "next_review_on": soon}), "no next review date")
    await refused("an unknown decision", research.preview_change("disposition_watch", {**terms, "decision": "ignore"}), "decision is one of")
    await refused("nothing waiting", research.preview_change("disposition_watch", {**terms, "symbol": "IDXF"}), "waiting to be decided")
    card = {r["label"]: r["value"] for r in (await manager.preview_change("disposition_watch", terms))["rows"]}
    check("the card names each trigger and leaves the shelf", (card["Shelf"], "Trigger 2" in card), ("Stays Watch", True))
    shelf_rows = await count(s, ProductDecision)
    waiting = (await open_recs())[0]
    action, done = await confirm(pia, "disposition_watch", terms)
    await fresh()
    await s.refresh(waiting)
    check("recorded once, shelf untouched",
          (done["status"], await count(s, ProductDecision) == shelf_rows, await kinds_open()), ("confirmed", True, []))
    check("its open proposal closes and says why", (str(waiting.status), "from the conversation" in (waiting.decision_note or "")), ("expired", True))
    await refused("a second Confirm runs nothing", Gateway(s, pia.id, pia.role, firm.id).confirm_pending_action(action, True), "already")
    await fresh()

    print("\n=== Rolling back ===")
    await facts(2, manager_name="D. Invented", manager_since=today - timedelta(days=3))
    await run()
    rec = (await open_recs())[0]
    await runtime.decide(s, firm=firm, recommendation=rec, action=HumanAction.APPROVE, actor_id=rita.id, actor_label="Rita",
                         note="Keep watching this one")
    await s.commit()
    check("approved", (str(rec.status), await kinds_open()), ("executed", []))
    shelf_rows = await count(s, ProductDecision)
    await refused("compliance cannot roll it back", studio.rollback_recommendation(rec.id, {}, user=cora, firm=firm, db=s), "research or the portfolio team")
    await runtime.rollback(s, firm=firm, recommendation=rec, actor_id=rita.id, actor_label="Rita")
    await s.commit()
    check("rolled back: the trigger reopens, the shelf is not touched",
          (str(rec.status), await kinds_open(), await count(s, ProductDecision) == shelf_rows, rec.payload["rollback_result"]["reopened"]),
          ("rolled_back", ["manager_change"], True, 1))

    print("\n=== Watch never opens purchases ===")
    await manager.record_research_thesis({**rested, "triggers": "assets above 10 crore"})
    await scheme_facts.record_facts(s, firm, R.RESEARCH_CIO, by="rae", symbol="IDXF", document="Index factsheet", as_of=today,
                                    aum_crore=50, aum_on=today)
    await run()
    await shelf.record_decision(s, firm.id, by="rae", role="research_cio", symbol="IDXF", status="closed", rationale="Closed for now",
                                document="Diligence paper")
    await refused("watch is refused on a closed product",
                  research.preview_change("disposition_watch", {**terms, "symbol": "IDXF", "decision": "watch"}), "reopen purchases")
    await run()
    closed_rec = next(r for r in await open_recs() if r.subject_id == idx.id)
    check("on a closed product the agent proposes exit", closed_rec.payload["disposition"], "exit")
    await s.execute(ProductDecision.__table__.delete().where(ProductDecision.instrument_id == idx.id))
    firm.settings = {**(firm.settings or {}), "approved_products_only": True}
    await s.flush()
    await refused("nor on an undecided one under approved-only",
                  research.preview_change("disposition_watch", {**terms, "symbol": "IDXF", "decision": "watch"}), "approved products only")
    firm.settings = {**firm.settings, "approved_products_only": False}
    await shelf.record_decision(s, firm.id, by="rae", role="research_cio", symbol="IDXF", status="closed", rationale="Closed for now",
                                document="Diligence paper")
    await s.commit()

    print("\n=== An exit proposal: tasks, and rolling them back ===")
    await run()
    closed_rec = next(r for r in await open_recs() if r.subject_id == idx.id)
    await runtime.decide(s, firm=firm, recommendation=closed_rec, action=HumanAction.APPROVE, actor_id=pia.id, actor_label="Pia",
                         note="Exit the index fund over time")
    await s.commit()
    made = (await s.execute(select(Task).where(Task.source == AGENT.value))).scalars().all()
    check("one task for the holding household's adviser", [(t.household_id == homes["Epsilon"][0].id, t.assigned_to == bo.id,
                                                            "Nothing has been sold" in t.detail) for t in made], [(True, True, True)])
    check("it is under exit", idx.id in await rf.under_exit(s, firm.id), True)
    await runtime.rollback(s, firm=firm, recommendation=closed_rec, actor_id=pia.id, actor_label="Pia")
    await s.commit()
    check("rolled back: the task is dismissed, the shelf stays closed and no exit stands",
          ([str(t.status) for t in made], (await shelf.decisions(s, firm.id))[idx.id].status, idx.id in await rf.under_exit(s, firm.id)),
          (["dismissed"], "closed", False))
    await s.refresh(closed_rec)
    check("and it says what rolling back leaves alone", "dismissed 1 open task" in closed_rec.payload["rollback_result"]["note"], True)

    print("\n=== Exit, from the conversation ===")
    firm.settings = {**(firm.settings or {}), "licences": ["investment_adviser"]}
    await scheme_facts.record_facts(s, firm, R.RESEARCH_CIO, by="rae", symbol="FLEX", document="Information document", as_of=today,
                                    exit_load="1% within 365 days")
    await s.commit()
    leave = {"symbol": "FLEX", "decision": "exit", "reason": "The manager has changed three times"}
    card = {r["label"]: r["value"] for r in (await research.preview_change("disposition_watch", leave))["rows"]}
    check("the card closes it and names every household reached, a SIP included",
          (card["Shelf"], [n for n in ("Alpha", "Beta", "Delta") if n in card["Households reached"]], "SIP" in card["Households reached"]),
          ("Watch becomes Closed", ["Alpha", "Beta", "Delta"], True))
    check("the card writes nothing", await count(s, Task, Task.source == AGENT.value), 1)
    mandate = homes["Beta"][2]
    check("buying is open before", flex.id in await shelf.barred(s, firm, mandate), False)
    action, done = await confirm(rita, "disposition_watch", leave)
    await fresh()
    flex_tasks = (await s.execute(select(Task).where(Task.source == AGENT.value, Task.title.contains("Flexi")))).scalars().all()
    check("closed to new money, once", ((await shelf.decisions(s, firm.id))[flex.id].status, flex.id in await shelf.barred(s, firm, homes["Beta"][2]),
          done["status"]), ("closed", True, "confirmed"))
    check("a task for each household's adviser",
          sorted((t.subject_label, t.assigned_to == (bo if t.subject_label == "Beta" else ann).id) for t in flex_tasks),
          [("Alpha", True), ("Beta", True), ("Delta", True)])
    check("nothing was sold", (await count(s, Order), await count(s, Transaction), await count(s, Sip, Sip.ended_on.is_(None))), (0, 0, 1))
    check("the answer shows who holds it", (done["result"]["basis"], done["result"]["totals"]["households"]), ("exit", 2))
    await facts(1, manager_name="E. Invented", manager_since=today - timedelta(days=1))
    before = await count(s, WatchItem)
    await run()
    check("a scheme under exit raises nothing more", await count(s, WatchItem), before)

    print("\n=== Who holds it ===")
    await s.commit()
    seen = await manager.read_exit_protocol({"symbol": "FLEX"})
    rows = {h["client"]: h for h in seen["holders"]}
    check("each holder with its adviser, units and real value",
          [(c, h["adviser"], h["units"], h["value"]) for c, h in sorted(rows.items())],
          [("Alpha", "Ann Adviser", 1000.0, 120000.0), ("Beta", "Bo Adviser", 500.0, 60000.0)])
    tax = rows["Alpha"]["tax"]
    check("long and short term from the lots, at the latest real price",
          (tax["long_units"], tax["short_units"], tax["long_gain"], tax["short_gain"]), (600.0, 400.0, 24000.0, 4000.0))
    load = rows["Alpha"]["exit_load"]
    check("units inside the recorded load and the day they leave it", (load["units_inside"], load["free_on"]),
          (400.0, (today - timedelta(days=100) + timedelta(days=366)).isoformat()))
    check("pledged units are named", rows["Alpha"]["pledged"], 100.0)
    check("with no lots, not assessed", (rows["Beta"]["tax"]["assessed"], rows["Beta"]["tax"]["reason"]), (False, "no lots on file"))
    check("SIPs and lines held elsewhere", ([x["client"] for x in seen["sips"]], [x["client"] for x in seen["held_away"]]), (["Delta"], ["Gamma"]))
    check("a sale is the route", seen["route"], "sale")
    mine = await adviser.read_exit_protocol({"symbol": "FLEX"})
    check("an adviser reads their own households only",
          (mine["scope"], [h["client"] for h in mine["holders"]], [x["client"] for x in mine["sips"]], mine["held_away"],
           "Beta" in mine["message"]), ("yours", ["Alpha"], ["Delta"], [], False))
    theirs_view = await research.read_exit_protocol({"symbol": "FLEX"})
    check("research reads who holds and no tax, SIP or pledge",
          (theirs_view["detail"], len(theirs_view["holders"]), [k for k in ("tax", "exit_load", "pledged") if k in theirs_view["holders"][0]],
           theirs_view["sips"]), (False, 2, [], []))
    await shelf.record_decision(s, firm.id, by="rae", role="research_cio", symbol="PMSX", status="closed", rationale="Manager review failed",
                                document="Diligence paper", category="pms")
    kept = await manager.read_exit_protocol({"symbol": "PMSX"})
    check("a PMS product leaves in kind, and a closed one with no exit says so",
          (kept["route"], "in kind" in kept["route_label"], kept["basis"], kept["exit"]), ("in_kind", True, "closed", None))
    unpriced = await manager.read_exit_protocol({"symbol": "IDXF"})
    check("a synthetic price values nothing", (unpriced["holders"][0]["value"], unpriced["holders"][0]["value_said"], unpriced["totals"]["value"]),
          (None, "not valued", None))
    listing = await manager.read_exit_protocol({})
    check("the list tells an exit from a closed product", [(p["symbol"], p["basis"]) for p in listing["products"]],
          [("FLEX", "exit"), ("PMSX", "closed"), ("IDXF", "closed")])
    check("the page reads the same", (await api.read_exit("FLEX", user=pia, firm=firm, session=s))["totals"], seen["totals"])
    check("and the research file", (await api.read_research_file("FLEX", user=ann, firm=firm, session=s))["view"]["under_exit"], True)
    check("nothing for a product that is no scheme", await api.read_research_file("PMSX", user=ann, firm=firm, session=s), {"scheme": False})
    await refused("a client reads no exit", ex(cleo).read_exit_protocol({}), "staff")
    await refused("nor a research file", ex(cleo).read_research_file({}), "staff")
    await refused("another firm reads nothing", ex(elm_rita).read_exit_protocol({"symbol": "FLEX"}), "no product")
    abroad = await ex(kim).read_exit_protocol({})
    check("nothing is read outside India", (abroad["applies"], abroad["products"], await api.read_exit("ANY", user=kim, firm=kiwi, session=s)),
          (False, [], {"applies": False, "basis": "none"}))
    await refused("nor one product", ex(kim).read_exit_protocol({"symbol": "ANY"}), "no product")
    check("the ledger carries each record",
          sorted(set((await s.execute(select(LedgerEntry.event_type).where(LedgerEntry.firm_id == firm.id, LedgerEntry.event_type.in_(
              ("segment_choice_recorded", "research_thesis_recorded", "watch_disposition_recorded"))))).scalars().all())),
          ["research_thesis_recorded", "segment_choice_recorded", "watch_disposition_recorded"])

    print("\n=== An exit stands only while the shelf stays closed ===")
    await shelf.record_decision(s, firm.id, by="rae", role="research_cio", symbol="FLEX", status="approved", rationale="Reopened after review",
                                document="Diligence paper two", reviewed_on=today + timedelta(days=0))
    reopened = (await s.execute(select(ProductDecision).where(ProductDecision.firm_id == firm.id, ProductDecision.instrument_id == flex.id)
                                .order_by(ProductDecision.created_at))).scalars().all()
    for n, d in enumerate(reopened):        # SQLite stamps to the second: put the decisions in the order they were made
        d.created_at = utcnow() - timedelta(minutes=len(reopened) - n) if d.rationale != "Reopened after review" else utcnow()
    await s.flush()
    check("reopened by research, the exit no longer stands",
          (flex.id in await rf.under_exit(s, firm.id), (await manager.read_exit_protocol({"symbol": "FLEX"}))["basis"]), (False, "none"))
    await shelf.record_decision(s, firm.id, by="rae", role="research_cio", symbol="FLEX", status="closed", rationale="Closed again",
                                document="Diligence paper three")
    latest = (await s.execute(select(ProductDecision).where(ProductDecision.rationale == "Closed again"))).scalars().one()
    latest.created_at = utcnow() + timedelta(minutes=1)
    await s.flush()
    again = await manager.read_exit_protocol({"symbol": "FLEX"})
    check("closed again for another reason, it is closed and not an exit", (again["basis"], again["exit"]), ("closed", None))

    print("\n=== A proposal modified on the route: keep ===")
    await manager.record_research_thesis({**thesis, "triggers": "assets above 5 crore"})
    await run()
    rec = next(r for r in await open_recs() if r.subject_id == flex.id)
    shelf_rows = await count(s, ProductDecision)
    await runtime.decide(s, firm=firm, recommendation=rec, action=HumanAction.MODIFY, actor_id=rita.id, actor_label="Rita",
                         note="Size is not a concern here", modified_payload={"disposition": "keep"})
    await s.commit()
    latest_item = [(i, d) for i, d in await items() if i.kind == "assets_above"][-1]
    check("keep is recorded and the shelf is not touched",
          (str(rec.status), rf.item_state(latest_item[1]), await count(s, ProductDecision) == shelf_rows), ("executed", "keep", True))

    print("\n=== The construction scoreboard ===")
    syn_thesis = (await rf.standing_theses(s, firm_id=firm.id))[idx.id]
    syn_thesis.review_due = today - timedelta(days=4)
    await manager.record_research_thesis({**thesis, "triggers": "assets above 1 crore", "symbol": "FLEX"})
    for i, d in await items():
        i.cleared_on = i.cleared_on or today
    await s.flush()
    got = next(m for m in (await cs.view(s, firm, role=R.RESEARCH_CIO, user_id=rita.id))["metrics"] if m["key"] == "research_currency")
    clock = got["data"]["triggers"]
    every = await rf.items_on_file(s, firm_id=firm.id)
    opened = [i for i, d in every if rf.item_state(d) == "open"]
    firsts = [next(x for x in d if x.decision != "withdrawn").decided_on <= i.due_on for i, d in every if rf.item_state(d) != "open"]
    check("triggers open, past their clock and decided within it",
          (clock["raised"], clock["open"], clock["past_clock"], clock["decided"], clock["within_clock"]),
          (len(every), len(opened), sum(1 for i in opened if today > i.due_on), len(firsts), sum(firsts)))
    by = {i["symbol"]: i for i in got["data"]["items"]}
    check("a thesis past its review date is past due", (by["IDXF"]["state"], by["IDXF"]["days_past"], by["IDXF"]["thesis_version"] is not None),
          ("past_due", 4, True))
    check("research file coverage and clocks are said",
          (any(c.startswith("Research file on file for 2 of 2 held") for c in got["chips"]), any(c.startswith("Watch triggers open") for c in got["chips"]),
           any("B-446" in x for x in got["missing"])), (True, True, False))
    his = next(m for m in (await cs.view(s, firm, role=R.ADVISER, user_id=ann.id))["metrics"] if m["key"] == "research_currency")
    check("an adviser counts only what their clients hold", ([i["symbol"] for i in his["data"]["items"]], his["data"]["triggers"]["raised"]),
          (["FLEX"], len(await items())))

    print("\n=== The demonstration seed ===")
    demo = Firm(id=uuid.uuid4(), name="Demo", slug="demo-rf", base_currency="INR", jurisdiction="IN", settings={"demonstration": True})
    s.add(demo)
    await s.flush()
    made = {sym: instrument(sym, f"{sym} name", f=demo, amfi_code=str(992000 + n), scheme=sym, fund_plan="direct")
            for n, sym in enumerate(x["symbol"] for x in india_research_file.THESES)}
    await s.flush()
    dr = user("Demo Research", R.RESEARCH_CIO, demo)
    await s.flush()
    await rf.record_thesis(s, demo, R.RESEARCH_CIO, by="a person", symbol="PPFAS-FLEXI-DIRECT", role_in_portfolios="core", choice="active",
                           segment="flexi_or_multi", why="A person's own words about why it is held", would_end="A person's own words",
                           evidence=proof, triggers="style drift", clock_days=7, review_due=today + timedelta(days=30))
    check("the choice and the one thesis nobody recorded are added", await india_research_file.add(s, demo), 2)
    check("a second run adds nothing", await india_research_file.add(s, demo), 0)
    stands = await rf.standing_theses(s, firm_id=demo.id)
    check("a person's thesis is not overwritten", (stands[made["PPFAS-FLEXI-DIRECT"].id].recorded_by, stands[made["PPFAS-FLEXI-DIRECT"].id].version),
          ("a person", 1))
    seeded = [stands[made["UTI-NIFTY50-DIRECT"].id]]
    picked = (await rf.standing_choices(s, firm_id=demo.id))["large"]
    check("each seeded record says it is a demonstration and that nothing was read",
          ([t.why.startswith("Demonstration record") for t in seeded], picked.reason.startswith("Demonstration record"),
           "no scorecard" in picked.evidence[0]["finding"], picked.evidence[0]["source"]), ([True], True, True, india_research_file.SOURCE))
    said = (ROOT / "backend/seed/india_research_file.py").read_text(encoding="utf-8").split('"""', 2)[2]
    check("no SPIVA or other finding is seeded", "spiva" in said.lower(), False)
    await runtime.run_agent(s, firm=demo, agent_key=AGENT, subject=Subject("firm", demo.id, demo.name), trigger="schedule")
    check("and no watch item comes of it", await count(s, WatchItem, WatchItem.firm_id == demo.id), 0)
    check("a firm that is not a demonstration gets nothing", await india_research_file.add(s, other), 0)
    check("the demonstration reader sees it", len((await ex(dr).read_research_file({}))["schemes"]), 2)
    backfill = (ROOT / "backend/seed/india_demo_backfill.py").read_text(encoding="utf-8")
    check("the backfill runs it", "india_research_file.add(s, firm)" in backfill, True)


def main() -> int:
    pure()
    asyncio.run(db_checks())
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
