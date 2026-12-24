"""Prove the incident register, its clock, playbooks, drills and change freezes (B-477). The acceptance checks: a report to CERT-In after
the six hours reads late; an outage with no cyber classification gets no CERT-In clock; a playbook never drilled reads "not recorded"; a
freeze window is shown and enforces nothing. The six hours are one law figure, assumed and unreviewed; no other clock is worked. Compliance
records, nothing is filed or sent, records are added and never edited, and each write is behind a Confirm card that writes nothing.

Runs against a throwaway SQLite database. Incidents, prices, orders and documents are invented for the test.

    python -m tests.verify_incidents
"""
from __future__ import annotations

import asyncio
import re
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import incidents as route
from app.aurea_core import (ad_approval, counsel_review, firm_time, governance, incidents as inc, india_deadlines, india_reminders,
                            law_figures, rate_card)
from app.conduit import execution
from app.core.db import Base, utcnow
from app.core.security import UserRole as R
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, tools_for_role, validate_tool_call
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.engagement import Task
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.incidents import DrillRecord, FreezeWindow, Incident, IncidentStep, PlaybookNotification
from app.models.india_governance import GovernancePolicy
from app.models.portfolio import Instrument, Price
from app.models.tenant import Firm
from app.models.trading import Order
from seed import ai_governance_backfill, india_incident_drill, india_row14

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
WRITES = ("record_incident", "record_incident_step", "record_playbook", "record_drill", "record_change_freeze", "record_notification_tree")
NAMES = ("read_incidents", *WRITES)
DOC = "Filed in the incident folder, test file"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (ExecutorError, inc.IncidentError) as e:
        ok = contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:120]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def user(s, firm, name: str, role) -> User:
    u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{name}@{firm.slug}.test", full_name=name.title(), role=role, hashed_password="x")
    s.add(u)
    await s.flush()
    return u


async def count(s, model) -> int:
    return (await s.execute(select(func.count()).select_from(model))).scalar_one()


async def written(s) -> tuple:
    return tuple([await count(s, m) for m in (Incident, IncidentStep, DrillRecord, FreezeWindow, GovernancePolicy, Task, LedgerEntry, PlaybookNotification)])


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            await run(s)
    finally:
        await db.dispose()
    screens()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


async def run(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="Demo", slug="demo", base_currency="INR", jurisdiction="IN",
                settings={"licences": ["investment_adviser"], "execution": {"fee_bps": 0, "fee_minimum": 0}})
    other = Firm(id=uuid.uuid4(), name="Other", slug="other", base_currency="INR", jurisdiction="IN",
                 settings={"licences": ["investment_adviser"]})
    nz = Firm(id=uuid.uuid4(), name="NZ", slug="nz", base_currency="NZD", jurisdiction="NZ", settings={})
    s.add_all([firm, other, nz])
    await s.flush()
    comp = await user(s, firm, "comp", R.COMPLIANCE)
    comp2 = await user(s, firm, "comptwo", R.COMPLIANCE)
    ops, leader = await user(s, firm, "ops", R.OPERATIONS), await user(s, firm, "leader", R.BRANCH_LEADER)
    admin, adviser = await user(s, firm, "admin", R.ADMIN), await user(s, firm, "adviser", R.ADVISER)
    their_comp = await user(s, other, "comp", R.COMPLIANCE)
    nz_comp = await user(s, nz, "comp", R.COMPLIANCE)
    today = firm_time.today(firm)
    zone = firm_time.zone(firm)
    now = utcnow().replace(second=0, microsecond=0)

    def at(**ago) -> str:
        return (now - timedelta(**ago)).astimezone(zone).strftime("%Y-%m-%d %H:%M")

    def plus(text: str, **later) -> str:
        return (datetime.fromisoformat(text) + timedelta(**later)).strftime("%Y-%m-%d %H:%M")

    def ex(u, f=firm):
        return ToolExecutors(s, u.id, u.role, f.id)

    c_ = ex(comp)

    async def card(tool, inputs, executor=None) -> dict:
        before = await written(s)
        rows = {r["label"]: r["value"] for r in (await (executor or c_).preview_change(tool, inputs))["rows"]}
        check(f"  the {tool} card writes nothing", await written(s) == before, True)
        return rows

    async def read(ref=None) -> dict:
        got = await c_.read_incidents({"reference": ref} if ref else {})
        return got["incidents"][0] if ref else got

    print("\n=== The one clock is a law figure, assumed and unreviewed ===")
    fig = law_figures.get(inc.FIGURE, today)
    check("six hours, assumed, with its source and as-of day",
          (fig.value, fig.unit, fig.source.startswith("ASSUMED"), "CERT-In Directions" in fig.source, "read neither" in fig.source, fig.as_of),
          (6, "hours", True, True, True, date(2026, 10, 31)))
    check("it is in counsel's tracker and not on the Budget's rate card",
          (inc.FIGURE in counsel_review.india_keys(), inc.FIGURE in dict(rate_card.listed_keys(today))), (True, False))
    check("no other incident or cyber clock is held as a figure",
          [k for k in law_figures.VERSIONS if re.search(r"cscrf|cyber|incident|cert_in", k)], [inc.FIGURE])

    print("\n=== An empty register ===")
    got = await c_.read_incidents({})
    check("nothing on file is not 'nothing happened'", (got["empty"], "does not mean none happened" in got["message"]), (inc.EMPTY, True))
    check("the clock is not assessed", (got["clocks"]["state"], got["clocks"]["applied"]), ("not_assessed", 0))
    check("every playbook reads not recorded, and untested",
          sorted({(p["state"], p["version"], p["tested_label"]) for p in got["playbooks"]}), [("not_recorded", None, "No drill recorded")])
    check("no freeze window is assumed, March or otherwise", (got["freezes"], "No change-freeze window is recorded" in got["message"]), ([], True))
    check("the figure shows beside it, not reviewed", (got["law"][0]["value"], got["law"][0]["counsel"]["state"]), (6, "not_reviewed"))
    check("SEBI's and the exchanges' clocks read as not read", [x["key"] for x in got["no_clock_read"]], ["sebi_cyber", "exchange_continuity", "dpdp_breach"])

    print("\n=== Who may ===")
    check("only compliance holds the writing tools", [sorted(r.value for r in TOOLS[n].roles_required) for n in WRITES], [["compliance"]] * 6)
    check("each write stops for a Confirm", {TOOLS[n].change_state for n in WRITES}, {ToolChangeState.PAUSE_FOR_CONFIRMATION})
    check("reading changes nothing", TOOLS["read_incidents"].change_state, ToolChangeState.NO)
    check("a client holds none", [n for n in NAMES if n in tools_for_role(R.CLIENT) or n in CLIENT_TOOLS], [])
    check("an adviser may not call them", [validate_tool_call(R.ADVISER, n, {})[0] for n in NAMES], [False] * 7)
    outage = {"category": "exchange_outage", "summary": "The exchange halted and orders could not be routed.", "noticed_at": at(hours=30)}
    for u in (ops, leader, admin, adviser):
        await refused(f"{u.role.value} does not record, at the module", inc.record_incident(s, firm, u.role, by="x", **outage), "compliance records")
        for fn, label in ((inc.prepare_playbook, "a playbook"), (inc.prepare_drill, "a drill"), (inc.prepare_freeze, "a freeze")):
            await refused(f"  nor {label}", fn(s, firm, u.role), "compliance records")
    await refused("an adviser does not read the register", ex(adviser).read_incidents({}), "read by compliance")
    check("operations, a branch leader and an administrator read it",
          [(await ex(u).read_incidents({}))["can_record"] for u in (ops, leader, admin)], [False, False, False])
    check("a firm outside India has no register", (await ex(nz_comp, nz).read_incidents({}))["applies"], False)
    await refused("and records none", ex(nz_comp, nz).record_incident(outage), "Indian licence")

    print("\n=== An outage with no cyber classification gets no CERT-In clock ===")
    await refused("a time of day is needed", c_.record_incident({**outage, "noticed_at": today.isoformat()}), "time of day")
    await refused("no time at all", c_.record_incident({**outage, "noticed_at": None}), "time of day")
    await refused("not in the future", c_.record_incident({**outage, "noticed_at": at(hours=-2)}), "future")
    await refused("not started after it was noticed", c_.record_incident({**outage, "started_at": at(hours=29)}), "before it started")
    await refused("a kind off the list", c_.record_incident({**outage, "category": "weather"}), "one of")
    await refused("what happened is said", c_.record_incident({**outage, "summary": "down"}), "what happened")
    shown = await card("record_incident", {**outage, "started_at": at(hours=31)})
    check("the card says no clock", (shown["Clock"], shown["Classification"], "Task" in shown), ("No clock: not classified", "Not classified", False))
    made = await c_.record_incident({**outage, "started_at": at(hours=31)})
    first = made["recorded"]
    check("referenced", first, f"INC-{(now - timedelta(hours=30)).astimezone(zone).year}-0001")
    e = made["incidents"][0]
    check("30 hours on: no clock, no due time, nothing late",
          (e["clock"]["state"], e["clock"]["applies"], e["clock"]["due_at"], e["clock"]["hours"]), ("not_classified", False, None, None))
    check("no task is raised and the calendar owes nothing", (made["tasks_raised"], await count(s, Task), await inc.deadline_items(s, firm)), ([], 0, []))
    check("the playbook it is read against is not recorded", e["playbooks"], [{"kind": "playbook_exchange", "label": "Exchange or clearing outage", "version": None}])
    await refused("the same incident twice", c_.record_incident(outage), "already on the register")
    await refused("it is not closed unclassified", c_.record_incident_step({"incident": first, "kind": "close", "note": "Trading resumed normally."}), "not classified")
    step = {"incident": first, "kind": "report", "party": "cert_in", "happened_at": at(hours=1), "reference": "Email acknowledgement, test file"}
    await c_.record_incident_step(step)
    check("a report on an unclassified outage is neither in time nor late", (await read(first))["clock"]["state"], "not_classified")
    why = "The exchange's own fault: no security matter."
    await refused("a not-cyber classification says why", c_.record_incident_step({"incident": first, "kind": "classification", "classification": "not_cyber"}), "why no CERT-In clock")
    await c_.record_incident_step({"incident": first, "kind": "classification", "classification": "not_cyber", "note": why})
    e = await read(first)
    check("classified not cyber: still no clock", (e["clock"]["state"], e["clock"]["label"], e["was_classified_cyber"]), ("no_clock", "No CERT-In clock", False))
    check("and it still counts nothing as assessed", (await read())["clocks"]["state"], "not_assessed")

    print("\n=== A cyber incident starts the clock from the time noticed ===")
    noticed = at(hours=3)
    cyber = {"category": "cyber", "summary": "A staff mailbox was accessed from an unknown place.", "noticed_at": noticed}
    await refused("a cyber incident is not called not cyber", c_.record_incident({**cyber, "classification": "not_cyber", "classification_note": why}), "not classified as not cyber")
    shown = await card("record_incident", cyber)
    check("the card shows the due time, assumed, and the task",
          ("assumed and unreviewed" in shown["Clock"], shown["Classification"], "Task" in shown), (True, "Cyber incident", True))
    made = await c_.record_incident(cyber)
    live = made["recorded"]
    e = made["incidents"][0]
    check("running, due six hours after it was noticed",
          (e["clock"]["state"], e["clock"]["hours"], e["clock"]["basis"], e["clock"]["due_at"][:16].replace("T", " "), 170 <= e["clock"]["minutes_left"] <= 180),
          ("running", 6, "assumed", plus(noticed, hours=6), True))
    check("compliance's task is raised at once", ([t["to"] for t in made["tasks_raised"]], await count(s, Task)), (["Comp"], 1))
    task = (await s.execute(select(Task))).scalars().one()
    check("it names the incident and says the hours are assumed",
          (live in task.title, "6 hours from noticing" in task.title, "assumed" in task.detail, task.source), (True, True, True, india_reminders.SOURCE))
    again = await india_reminders.raise_due(s, firm)      # the daily job may raise other dates, such as a filing, but not this one
    check("the daily reminders do not raise it twice",
          ([t["title"] for t in again["tasks"] if live in t["title"]], again["already"] >= 1,
           (await s.execute(select(func.count()).select_from(Task).where(Task.title.like(f"%{live}%")))).scalar_one()), ([], True, 1))
    await refused("not closed while the report is owed", c_.record_incident_step({"incident": live, "kind": "close", "note": "The mailbox was secured."}), "owes a CERT-In report")
    report = {"incident": live, "kind": "report", "party": "cert_in", "happened_at": at(hours=1), "reference": "CERT-In acknowledgement, test file"}
    await refused("a report before it was noticed", c_.record_incident_step({**report, "happened_at": plus(noticed, hours=-1)}), "before the incident was noticed")
    await refused("a report in the future", c_.record_incident_step({**report, "happened_at": at(hours=-1)}), "future")
    await refused("a report needs its acknowledgement", c_.record_incident_step({**report, "reference": ""}), "acknowledgement")
    await refused("and who it went to", c_.record_incident_step({**report, "party": "police station"}), "one of")
    shown = await card("record_incident_step", report)
    check("the card says what the clock will read and that nothing is filed",
          (shown["Clock after"].startswith("Reported in time"), shown["To"], shown["Writes"]), (True, "CERT-In", "The register only: nothing is filed or sent"))
    await c_.record_incident_step({**report, "party": "sebi", "reference": "Email to the regulator, test file"})
    check("a report to SEBI stops no CERT-In clock and is judged by none", (await read(live))["clock"]["state"], "running")
    await c_.record_incident_step(report)
    e = await read(live)
    check("reported inside the hours", (e["clock"]["state"], e["clock"]["minutes_to_report"], e["clock"]["minutes_over"]), ("in_time", 120, None))
    await refused("the same report twice", c_.record_incident_step(report), "already on")

    print("\n=== A report after six hours reads late ===")
    long_ago = at(hours=20)
    for minutes, want, over in ((360, "in_time", None), (361, "late", 1), (600, "late", 240)):
        ref = (await c_.record_incident({**cyber, "noticed_at": plus(long_ago, minutes=-minutes)}))["recorded"]
        check(f"{ref}: before the report, past the hours", (await read(ref))["clock"]["state"], "past_due")
        await c_.record_incident_step({**report, "incident": ref, "happened_at": plus(long_ago, minutes=-minutes + minutes)})
        c = (await read(ref))["clock"]
        check(f"reported {minutes} minutes after noticing", (c["state"], c["minutes_over"], c["minutes_to_report"]), (want, over, minutes))
    late = ref
    number = (await read(late))["reports"][0]["number"]
    await c_.record_incident_step({**report, "incident": late, "happened_at": at(hours=1), "reference": "Follow-up, test file"})
    check("a follow-up does not move the first report", (await read(late))["clock"]["minutes_to_report"], 600)
    await refused("a withdrawal says why", c_.record_incident_step({"incident": late, "kind": "withdraw", "step_number": number}), "why")
    await c_.record_incident_step({"incident": late, "kind": "withdraw", "step_number": number, "note": "That acknowledgement was for another matter."})
    e = await read(late)
    check("withdrawn: the later report is the first, and the step stays on record",
          (e["clock"]["state"], len(e["reports"]), [x["withdrawn"] for x in e["steps"] if x["number"] == number]), ("late", 1, [True]))
    k = (await read())["clocks"]
    check("clock compliance across the register", (k["state"], k["applied"], k["in_time"], k["late"], k["past_due"], k["running"]),
          ("assessed", 4, 2, 2, 0, 0))

    print("\n=== An outage later classified cyber, and a classification taken back ===")
    rail = (await c_.record_incident({"category": "payment_rail", "summary": "Debit instructions failed in bulk at the bank.", "noticed_at": at(hours=10)}))["recorded"]
    check("no clock while unclassified", (await read(rail))["clock"]["state"], "not_classified")
    made = await c_.record_incident_step({"incident": rail, "kind": "classification", "classification": "cyber"})
    check("classified cyber: the clock runs from when it was noticed, already past, with its task",
          (made["incidents"][0]["clock"]["state"], 235 <= made["incidents"][0]["clock"]["minutes_over"] <= 245, len(made["tasks_raised"])), ("past_due", True, 1))
    check("the cyber playbook is read against it too", [p["kind"] for p in made["incidents"][0]["playbooks"]], ["playbook_payment_rail", "playbook_cyber"])
    items = await inc.deadline_items(s, firm)
    check("the calendar shows the one report owed, overdue", [(i["kind"], i["state"], rail in i["label"]) for i in items], [("incident_clock", "overdue", True)])
    await refused("classified once", c_.record_incident_step({"incident": rail, "kind": "classification", "classification": "cyber"}), "already classified")
    await c_.record_incident_step({"incident": rail, "kind": "classification", "classification": "cyber_not_listed",
                                   "note": "A bank's processing fault, held not to be a listed kind."})
    e = await read(rail)
    check("held not listed: no clock, and that it was started stays visible",
          (e["clock"]["state"], e["was_classified_cyber"], await inc.deadline_items(s, firm)), ("no_clock", True, []))

    print("\n=== Manual paths, extension requests and communications ===")
    await c_.record_incident_step({"incident": first, "kind": "manual_path", "note": "Orders were routed to the other exchange by the desk."})
    await refused("an extension request says what was asked", c_.record_incident_step({"incident": first, "kind": "extension_request", "party": "exchange", "happened_at": at(hours=20)}), "extension")
    await c_.record_incident_step({"incident": first, "kind": "extension_request", "party": "registrar", "happened_at": at(hours=20),
                                   "note": "Asked for the day's cut-off to be extended."})
    words = "Orders placed this morning are delayed. Your adviser will confirm each one today."
    sub = (await ad_approval.submit(s, firm, adviser, title="Outage notice", text=words, channel="email"))["submissions"][0]["id"]
    done = await ad_approval.decide(s, firm, comp2, submission_id=sub, decision="approved", reason="Plain and accurate notice.")
    approval = next(r["approval_id"] for r in done["submissions"] if r["id"] == sub)
    comm = {"incident": first, "kind": "communication", "message_text": words, "happened_at": at(hours=19), "approval_id": approval}
    shown = await card("record_incident_step", comm)
    check("the card shows the exact words and the approval behind them",
          (shown["Words"], shown["Approval"], shown["Approved piece"], shown["Approval id"]), (words, "Approved wording", "Outage notice", approval))
    await c_.record_incident_step(comm)
    await c_.record_incident_step({**comm, "message_text": words + " No loss will arise.", "happened_at": at(hours=18)})
    await c_.record_incident_step({"incident": first, "kind": "communication", "message_text": "A second notice with no approval.", "happened_at": at(hours=17)})
    got = [(a["citation_state"], a["citation_label"]) for a in (await read(first))["actions"] if a["kind"] == "communication"]
    check("each reads what stands behind it", got, [("approved", "Approved wording"), ("text_changed", "Words differ from the approval"),
                                                  ("none_cited", "No approval cited")])
    await refused("an approval id not on file is refused", c_.record_incident_step({**comm, "approval_id": str(uuid.uuid4()), "happened_at": at(hours=16)}), "No approval")
    await refused("no words, no communication", c_.record_incident_step({**comm, "message_text": ""}), "sends nothing")

    print("\n=== Restoring, closing, reopening ===")
    await refused("not restored before it started", c_.record_incident_step({"incident": first, "kind": "restored", "happened_at": at(hours=32)}), "before the incident started")
    await c_.record_incident_step({"incident": first, "kind": "restored", "happened_at": at(hours=28)})
    check("time down from the two times", (await read(first))["minutes_down"], 180)
    await refused("restored once", c_.record_incident_step({"incident": first, "kind": "restored", "happened_at": at(hours=27)}), "already has a restoration")
    await c_.record_incident_step({"incident": first, "kind": "close", "note": "Trading resumed and orders were confirmed."})
    check("closed", (await read(first))["status"], "closed")
    await refused("nothing is added to a closed incident", c_.record_incident_step({"incident": first, "kind": "note", "note": "One more observation."}), "Reopen")
    await refused("only a closed one reopens", c_.record_incident_step({"incident": live, "kind": "reopen", "note": "Looking at this again."}), "not closed")
    await c_.record_incident_step({"incident": first, "kind": "reopen", "note": "The registrar sent a late answer."})
    check("reopened", (await read(first))["status"], "open")
    await c_.record_incident_step({"incident": late, "kind": "close", "note": "Reported late and the mailbox secured."})
    check("closing a late report leaves it late", (await read(late))["clock"]["state"], "late")

    print("\n=== A playbook never drilled reads not recorded ===")
    approved = today - timedelta(days=100)
    book = {"kind": "playbook_cyber", "version": "1.0", "owner": "Information Security Officer", "approved_on": approved.isoformat(), "document": DOC}
    drill = {"playbook": "playbook_cyber", "held_on": (today - timedelta(days=50)).isoformat(), "scenario": "A mailbox taken over, reported inside the hours.",
             "result": "passed", "clock_rehearsed": "yes", "document": DOC}
    await refused("no drill of a playbook that is not on file", c_.record_drill(drill), "Record it first")
    await refused("a playbook needs its document", c_.record_playbook({**book, "document": ""}), "filed")
    await refused("a playbook off the list", c_.record_playbook({**book, "kind": "grievance"}), "one of")
    shown = await card("record_playbook", book)
    check("the card says the review day is assumed", ("a year after approval, assumed" in shown["Next review"], shown["Version"]), (True, "1.0"))
    await c_.record_playbook(book)
    await refused("the same version twice", c_.record_playbook(book), "already recorded")
    p = {x["kind"]: x for x in (await read())["playbooks"]}
    check("on file and not drilled: not recorded", (p["playbook_cyber"]["version"], p["playbook_cyber"]["tested"], p["playbook_cyber"]["tested_label"],
          p["playbook_cyber"]["last_drill"], p["playbook_cyber"]["days_since_drill"], p["playbook_cyber"]["next_drill_on"]),
          ("1.0", "not_recorded", "No drill recorded", None, None, None))
    check("the policy register and the Licences page do not take it for a policy",
          (sorted(x["kind"] for x in (await governance.policies(s, firm))["policies"]), (await governance.policies(s, firm))["counts"]["not_recorded"]),
          (sorted(governance.POLICIES), 5))
    await refused("a drill before the version was approved", c_.record_drill({**drill, "held_on": (approved - timedelta(days=1)).isoformat()}), "Record it first")
    await refused("a drill not yet held", c_.record_drill({**drill, "held_on": (today + timedelta(days=1)).isoformat()}), "before it is held")
    await refused("whether the clock was rehearsed is asked", c_.record_drill({**drill, "clock_rehearsed": "maybe"}), "yes or no")
    await refused("gaps are said", c_.record_drill({**drill, "result": "gaps"}), "found")
    await refused("a result off the list", c_.record_drill({**drill, "result": "fine"}), "one of")
    await refused("the next drill falls after", c_.record_drill({**drill, "next_drill_on": drill["held_on"]}), "after this one")
    shown = await card("record_drill", {**drill, "clock_rehearsed": "false"})
    check("'false' reads no", (shown["Reporting clock rehearsed"], shown["Next drill"]), ("No", "None stated"))
    planned = today + timedelta(days=5)
    await c_.record_drill({**drill, "next_drill_on": planned.isoformat()})
    await refused("the same drill twice", c_.record_drill(drill), "already recorded")
    got = await read()
    p = next(x for x in got["playbooks"] if x["kind"] == "playbook_cyber")
    check("drilled in the standing version, with the clock rehearsed",
          (p["tested"], p["days_since_drill"], p["clock_rehearsed_on"], got["readiness"]["standing_drilled"], got["readiness"]["never_drilled"]),
          ("current_version", 50, drill["held_on"], 1, 4))
    await c_.record_playbook({**book, "version": "2.0", "approved_on": (today - timedelta(days=10)).isoformat(),
                              "next_review_on": (today + timedelta(days=7)).isoformat()})
    p = next(x for x in (await read())["playbooks"] if x["kind"] == "playbook_cyber")
    check("a new version is not drilled by the old drill",
          (p["version"], p["tested"], p["last_drill"]["version"], [v["version"] for v in p["earlier_versions"]], p["review_set_by_document"]),
          ("2.0", "earlier_version", "1.0", ["1.0"], True))
    made = await c_.record_incident({**cyber, "noticed_at": at(days=40)})
    check("an incident is read against the version standing when it was noticed",
          made["incidents"][0]["playbooks"][0]["version"], "1.0")
    old_ref = made["recorded"]
    await c_.record_incident_step({**report, "incident": old_ref, "happened_at": at(days=39)})

    print("\n=== A freeze window is shown and enforces nothing ===")
    march = {"label": "Financial year end", "starts_on": (today - timedelta(days=1)).isoformat(), "ends_on": (today + timedelta(days=10)).isoformat(),
             "reason": "Nothing optional ships while volumes run high.", "document": DOC}
    await refused("no day is assumed", c_.record_change_freeze({**march, "starts_on": None}), "None is assumed")
    await refused("it ends on or after it starts", c_.record_change_freeze({**march, "ends_on": (today - timedelta(days=3)).isoformat()}), "on or after")
    await refused("it says why", c_.record_change_freeze({**march, "reason": ""}), "why")
    shown = await card("record_change_freeze", march)
    check("the card says it blocks nothing", shown["Effect"], inc.FREEZE_SAID)
    made = await c_.record_change_freeze(march)
    await refused("recorded once", c_.record_change_freeze(march), "already recorded")
    window = made["freezes"][0]
    check("in force and shown", (window["state"], window["days_left"], [f["label"] for f in made["freeze_now"]], "blocks nothing" in made["message"]),
          ("in_force", 10, ["Financial year end"], True))
    later = (await c_.record_change_freeze({**march, "label": "Next window", "starts_on": (today + timedelta(days=60)).isoformat(),
                                            "ends_on": (today + timedelta(days=70)).isoformat()}))["freezes"]
    check("an upcoming one counts down", [(f["state"], f["days_to_start"]) for f in later if f["label"] == "Next window"], [("upcoming", 60)])

    home = Household(id=uuid.uuid4(), firm_id=firm.id, name="Demo household")
    s.add(home)
    await s.flush()
    person = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="Demo person")
    s.add(person)
    await s.flush()
    mandate = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name="Demo mandate", mandate_type="advisory",
                      suitability={"capacity_for_loss": "high"}, constraints={})
    s.add(mandate)
    await s.flush()
    account = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name="Demo account", currency="INR", cash_balance=100_000)
    aaa = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="AAA", name="AAA", asset_class="equity", currency="INR", values_tags={})
    s.add_all([account, aaa])
    await s.flush()
    s.add(Price(firm_id=firm.id, instrument_id=aaa.id, as_of=today, close=10, currency="INR", source="test", is_real=True))
    await s.flush()
    placed = await execution.execute_order_set(s, firm=firm, mandate_id=mandate.id, actor="adviser", order_set=[{
        "account_id": str(account.id), "instrument_id": str(aaa.id), "side": "buy", "quantity": 10, "symbol": "AAA", "reason": "Test"}])
    order = (await s.execute(select(Order))).scalars().one()
    check("an order placed inside the window goes through as always", (len(placed["placed"]), str(order.status)), (1, "filled"))
    await c_.record_playbook({**book, "kind": "playbook_system"})
    check("and so does a change", next(x for x in (await read())["playbooks"] if x["kind"] == "playbook_system")["version"], "1.0")
    mine = {"models/incidents.py", "aurea_core/incidents.py"}
    readers = sorted(p.relative_to(ROOT / "backend/app").as_posix() for p in (ROOT / "backend/app").rglob("*.py")
                     if re.search(r"FreezeWindow|freeze_window|_freezes\(", p.read_text(encoding="utf-8")))
    check("no other module reads the windows", [r for r in readers if r not in mine], [])

    print("\n=== The calendar and the reminders, from recorded days only ===")
    items = (await india_deadlines.firm_items(s, firm))["items"]
    mine_ = {i["kind"]: i for i in items if i["kind"] in ("playbook", "drill", "freeze") and i["state"] != "upcoming"}
    check("the review, the planned drill and the freeze are on the calendar",
          (mine_["playbook"]["due_on"], mine_["drill"]["due_on"] if "drill" in mine_ else None, mine_["freeze"]["state"], mine_["freeze"]["detail"]),
          ((today + timedelta(days=7)).isoformat(), planned.isoformat(), "in_force", inc.FREEZE_SAID))
    check("an assumed review day says so", sorted({i["assumed"] for i in items if i["kind"] == "playbook"}, key=str), sorted({None, "a year after approval"}, key=str))
    check("a playbook not on file has no date",
          sorted(i["label"].split(" playbook review")[0] for i in items if i["kind"] == "playbook"),
          ["Cyber security incident", "Firm or vendor system outage"])
    p = next(x for x in (await read())["playbooks"] if x["kind"] == "playbook_cyber")
    check("the planned drill is the latest drill record's own", p["next_drill_on"], planned.isoformat())
    await india_reminders.raise_due(s, firm)
    titles = [t.title for t in (await s.execute(select(Task).where(Task.source == india_reminders.SOURCE))).scalars().all()]
    check("near days become tasks, each with its day in the title; a freeze raises none",
          (sum("playbook review, due " in t for t in titles), sum("drill planned for " in t for t in titles), any("freeze" in t.lower() for t in titles)),
          (1, 1, False))
    check("and once", (await india_reminders.raise_due(s, firm))["raised"], 0)

    print("\n=== A freeze withdrawn ===")
    gone = {"withdraws": window["reference"], "reason": "The window was moved by the committee.", "document": DOC}
    await refused("a window not on file", c_.record_change_freeze({**gone, "withdraws": "FRZ-2000-01"}), "not on file")
    shown = await card("record_change_freeze", gone)
    check("the card names the window withdrawn", (shown["Step"], window["reference"] in shown["Window"]), ("Withdraw this window", True))
    made = await c_.record_change_freeze(gone)
    check("withdrawn, kept on record, and off the calendar",
          ([f["state"] for f in made["freezes"] if f["reference"] == window["reference"]], made["freeze_now"],
           [i["label"] for i in await inc.deadline_items(s, firm) if window["reference"] in i["label"]], await count(s, FreezeWindow)),
          (["withdrawn"], [], [], 3))
    await refused("withdrawn once", c_.record_change_freeze(gone), "already withdrawn")

    print("\n=== Another firm ===")
    theirs = ex(their_comp, other)
    check("sees none of it", ((await theirs.read_incidents({}))["counts"]["total"], (await theirs.read_incidents({}))["freezes"],
          (await theirs.read_incidents({}))["drills"]), (0, [], []))
    await refused("cannot read one by reference", theirs.read_incidents({"reference": live}), "not on the register")
    await refused("or by id", theirs.record_incident_step({"incident": str((await s.execute(select(Incident.id).where(Incident.reference == live))).scalar_one()),
                  "kind": "note", "note": "Not theirs to write on."}), "not on the register")
    await refused("or withdraw its window", theirs.record_change_freeze({**gone, "withdraws": later[0]["reference"]}), "not on file")

    print("\n=== On record ===")
    entries = (await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == firm.id))).scalars().all()
    events = [x.event_type for x in entries]
    # A classification given when the incident was opened is part of that one entry; every other step has its own.
    opened_classified = sum(1 for x in entries if x.event_type == "incident_recorded" and x.content["classification"])
    steps_beyond_opening = await count(s, IncidentStep) - opened_classified
    check("each incident, step, playbook, drill and window is on the ledger",
          (events.count("incident_recorded"), events.count("incident_step_recorded"), events.count("playbook_recorded"), events.count("drill_recorded"),
           events.count("freeze_window_recorded")),
          (await count(s, Incident), steps_beyond_opening, 3, 1, 3))
    got = await c_.read_incidents({})
    check("the message says the hours are assumed and claims no compliance",
          ("6 hours, assumed" in got["message"], "compliant" in got["message"].lower(), "nothing here says the firm is compliant" in got["note"]),
          (True, False, True))
    over = []
    for m in (Incident, IncidentStep, DrillRecord, FreezeWindow):
        for r in (await s.execute(select(m))).scalars().all():
            over += [f"{m.__tablename__}.{c.name}" for c in m.__table__.columns
                     if getattr(c.type, "length", None) and getattr(r, c.name) is not None and len(str(getattr(r, c.name))) > c.type.length]
    check("every value fits its column", over, [])
    await refused("an overlong summary is refused", c_.record_incident({**outage, "summary": "x " * 600, "noticed_at": at(hours=2)}), "over")

    await depth(s, firm, other, c_, ex, ops, adviser, their_comp, today, at, card, read, cyber, old_ref)
    await periods(s, today)

    print("\n=== The route, the pane, the seed and the inventory ===")
    check("the route gives the same register", (await route.register(user=ops, firm=firm, session=s))["counts"], (await c_.read_incidents({}))["counts"])
    check("the pane opens for operations", (await ex(ops).open_view({"view": "incidents"}))["view"], "/studio/incidents")
    await refused("and not for an adviser", ex(adviser).open_view({"view": "incidents"}), "")
    s.add(GovernancePolicy(firm_id=other.id, kind="playbook_cyber", version="1", owner="Owner", approved_on=today, next_review_on=today,
                           source_document=DOC, recorded_by="test"))
    await s.flush()
    check("a playbook on file does not stop the demonstration policies being seeded", await india_row14.add(s, other) >= 4, True)
    await ai_governance_backfill.seed_firm(s, firm)
    check("the seven tools are on the AI inventory", set(NAMES) - {k for k, *_ in ai_governance_backfill._TOOLS}, set())


async def depth(s, firm, other, c_, ex, ops, adviser, their_comp, today, at, card, read, cyber, old_ref) -> None:
    """B-612: the Data Protection Board and the people affected as parties, a notification tree from the approved playbook, a drill's
    rehearsed report timed against the assumed hours, and the demonstration drill."""
    print("\n=== Depth: two more parties, and no clock for either (B-612) ===")
    check("the Board and the people affected can be recorded as told", [k in inc.PARTIES for k in ("dp_board", "affected_people")], [True, True])
    check("no clock is worked for a personal data breach notice, and it says so",
          [x["said"] for x in inc.NO_CLOCK_READ if x["key"] == "dpdp_breach"],
          ["No clock worked: the Act and its Rules were not read for this build; who is told and when is for counsel"])
    check("still one incident clock held as a figure", [k for k in law_figures.VERSIONS if re.search(r"cscrf|cyber|incident|cert_in|breach|dpdp_notice", k)], [inc.FIGURE])
    fresh = (await c_.record_incident({**cyber, "noticed_at": at(hours=3, minutes=7)}))["recorded"]
    shown = await card("record_incident_step", {"incident": fresh, "kind": "report", "party": "dp_board", "happened_at": at(hours=2, minutes=7), "reference": "Board acknowledgement, test file"})
    check("the card names the Board", any("Data Protection Board of India" in str(v) for v in shown.values()), True)
    await c_.record_incident_step({"incident": fresh, "kind": "report", "party": "dp_board", "happened_at": at(hours=2, minutes=7), "reference": "Board acknowledgement, test file"})
    await c_.record_incident_step({"incident": fresh, "kind": "report", "party": "affected_people", "happened_at": at(hours=1, minutes=7), "reference": "Letter to the people affected, test file"})
    got = await read(fresh)
    check("a report to the Board or the people affected does not answer the CERT-In clock",
          (got["clock"]["state"], got["clock"]["reported_said"], sorted(r["party_label"] for r in got["reports"])),
          ("running", None, ["Data Protection Board of India", "People affected (data principals)"]))

    print("\n=== Depth: a notification tree, from the approved playbook ===")
    line = {"party": "cert_in", "told_by": "Compliance Officer", "within_minutes": 240}
    tree = {"playbook": "playbook_cyber", "version": "1.0", "document": DOC, "lines": [
        {"party": "compliance_officer", "told_by": "Whoever notices it", "within_minutes": 30}, line,
        {"party": "sebi", "told_by": "Compliance Officer"}, {"party": "dp_board", "told_by": "Compliance Officer, after counsel"},
        {"party": "affected_people", "told_by": "Compliance Officer, after counsel"}, {"party": "clients", "told_by": "Head of advice", "within_minutes": 2880}]}
    check("no tree on file reads not recorded, for the playbook and for the incident",
          (next(p for p in (await read())["playbooks"] if p["kind"] == "playbook_cyber")["notification_tree"]["state"],
           [(n["version"], n["state"], n["lines"]) for n in (await read(old_ref))["notifications"]]), ("not_recorded", [("1.0", "not_recorded", [])]))
    await refused("a tree needs its lines", c_.record_notification_tree({**tree, "lines": []}), "as the playbook lists it")
    await refused("a party off the list", c_.record_notification_tree({**tree, "lines": [{**line, "party": "the press"}]}), "one of")
    await refused("each party once", c_.record_notification_tree({**tree, "lines": [line, line]}), "twice")
    await refused("who tells them is said", c_.record_notification_tree({**tree, "lines": [{**line, "told_by": ""}]}), "who tells them")
    await refused("a time is whole minutes, never worked out", c_.record_notification_tree({**tree, "lines": [{**line, "within_minutes": "promptly"}]}), "whole minutes")
    await refused("a tree needs its document", c_.record_notification_tree({**tree, "document": ""}), "filed")
    await refused("a version not on file", c_.record_notification_tree({**tree, "version": "9.9"}), "not on file")
    await refused("a playbook not on file has no tree", c_.record_notification_tree({**tree, "playbook": "playbook_exchange", "version": None}), "Record it first")
    await refused("operations does not record one", ex(ops).record_notification_tree(tree), "Compliance records")
    await refused("nor an adviser", ex(adviser).record_notification_tree(tree), "Compliance records")
    await refused("another firm has no such playbook", ex(their_comp, other).record_notification_tree(tree), "Record it first")
    shown = await card("record_notification_tree", tree)
    check("the card shows each line in the playbook's order, its time only where stated, and that it tells nobody",
          (shown["Playbook"], shown["2. CERT-In"], shown["3. SEBI"], shown["Effect"], shown["Writes"]),
          ("Cyber security incident, version 1.0 (not the standing version)", "4h from noticing, told by Compliance Officer",
           "No time stated, told by Compliance Officer", inc.TREE_SAID, "The register only: nothing is filed or sent"))
    made = await c_.record_notification_tree(tree)
    check("recorded, and the message says it tells nobody", ("6 line(s)" in made["recorded"], "tells nobody" in made["message"], "not a legal clock" in made["message"]), (True, True, True))
    await refused("the same tree twice", c_.record_notification_tree(tree), "already recorded")
    told = {l["party"]: l for l in (await read(old_ref))["notifications"][0]["lines"]}
    check("an incident is read against the tree of the version standing when it was noticed",
          ([told[k]["state"] for k in ("compliance_officer", "cert_in", "sebi", "dp_board", "clients")], told["cert_in"]["minutes_from_noticing"], told["cert_in"]["step"] is not None),
          (["not_a_report", "told_late", "not_recorded", "not_recorded", "not_recorded"], 1440, True))
    check("the playbook's time is not the reporting clock", ((await read(old_ref))["clock"]["hours"], told["cert_in"]["within_minutes"]), (6, 240))
    check("an incident under the standing version does not borrow an earlier version's tree",
          [(n["version"], n["state"]) for n in (await read(fresh))["notifications"]], [("2.0", "not_recorded")])
    p = next(x for x in (await read())["playbooks"] if x["kind"] == "playbook_cyber")
    check("the playbook says only an earlier version has a tree", (p["notification_tree"]["state"], p["notification_tree"]["version"], (await read())["readiness"]["trees_recorded"]),
          ("earlier_version", "1.0", 0))
    now_ = {"playbook": "playbook_cyber", "document": DOC, "lines": [line, {"party": "dp_board", "told_by": "Compliance Officer, after counsel"}]}
    await c_.record_notification_tree(now_)
    told = {l["party"]: l for l in (await read(fresh))["notifications"][0]["lines"]}
    check("with no version given it is the standing one; a party told with no time stated reads told, never in time",
          ((await read(fresh))["notifications"][0]["version"], told["dp_board"]["state"], told["dp_board"]["minutes_from_noticing"], told["cert_in"]["state"]),
          ("2.0", "told", 60, "not_recorded"))
    await c_.record_notification_tree({**now_, "lines": [*now_["lines"], {"party": "affected_people", "told_by": "Compliance Officer, after counsel", "within_minutes": 30}]})
    p = next(x for x in (await read())["playbooks"] if x["kind"] == "playbook_cyber")
    rows = (await s.execute(select(PlaybookNotification).where(PlaybookNotification.firm_id == firm.id).order_by(PlaybookNotification.created_at))).scalars().all()
    check("a later recording stands over the earlier one, which stays on file as it was",
          (p["notification_tree"]["state"], p["notification_tree"]["recording"], len(p["notification_tree"]["lines"]), len(rows),
           [(r.party, r.within_minutes) for r in rows if r.version == "2.0" and r.recording == 1]),
          ("standing_version", 2, 3, 11, [("cert_in", 240), ("dp_board", None)]))
    told = {l["party"]: l for l in (await read(fresh))["notifications"][0]["lines"]}
    check("told after the playbook's own time reads late", (told["affected_people"]["state"], told["affected_people"]["minutes_from_noticing"]), ("told_late", 120))
    events = [x.event_type for x in (await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == firm.id))).scalars().all()]
    check("each tree is on the ledger", events.count("notification_tree_recorded"), 3)
    check("another firm sees no tree", [p["notification_tree"]["state"] for p in (await ex(their_comp, other).read_incidents({}))["playbooks"]], ["not_recorded"] * 5)
    check("every tree value fits its column", [c.name for r in rows for c in PlaybookNotification.__table__.columns
                                               if getattr(c.type, "length", None) and getattr(r, c.name) is not None and len(str(getattr(r, c.name))) > c.type.length], [])
    await refused("an overlong name is refused", c_.record_notification_tree({**tree, "lines": [{**line, "told_by": "x" * 300}]}), "over")

    print("\n=== Depth: a drill's rehearsed report against the clock ===")
    got = await read()
    p = next(x for x in got["playbooks"] if x["kind"] == "playbook_cyber")
    check("a drill that rehearsed the clock with no time on its record is not timed, never inside",
          (p["clock_timing"]["state"], got["readiness"]["clock_drills"], "not assessed, no drill on file carries a time" in got["message"]),
          ("not_timed", {"state": "not_assessed", "rehearsed": 1, "inside": 0, "over": 0, "not_timed": 1}, True))
    timed = {"playbook": "playbook_cyber", "held_on": (today - timedelta(days=5)).isoformat(), "scenario": "A ransomware note found, and the report rehearsed against the clock.",
             "result": "passed", "clock_rehearsed": "yes", "document": DOC, "report_minutes": 360}
    await refused("a time belongs to a drill that rehearsed the clock", c_.record_drill({**timed, "clock_rehearsed": "no"}), "rehearsed the reporting clock")
    await refused("a time is whole minutes", c_.record_drill({**timed, "report_minutes": "about five hours"}), "whole minutes")
    await refused("and not negative", c_.record_drill({**timed, "report_minutes": -5}), "whole minutes")
    shown = await card("record_drill", timed)
    check("the card reads the time against the assumed hours", shown["Rehearsed report took"], "6h: inside the hours (6 hours, assumed and unreviewed)")
    check("a drill with no time says so on its card", (await card("record_drill", {**timed, "report_minutes": None}))["Rehearsed report took"], "Not timed")
    await c_.record_drill(timed)
    await c_.record_drill({**timed, "held_on": (today - timedelta(days=3)).isoformat(), "report_minutes": 361, "result": "gaps",
                           "findings": "The report was drafted in time and sent a minute after the hours."})
    got = await read()
    p = next(x for x in got["playbooks"] if x["kind"] == "playbook_cyber")
    check("on the hour is inside, a minute past is over, and the playbook shows its last rehearsal",
          ({d["held_on"]: d["timing"]["state"] for d in got["drills"] if d["timing"]["state"] in ("inside", "over")},
           (p["clock_timing"]["state"], p["clock_timing"]["minutes_over"], p["clock_timing"]["hours"], p["clock_timing"]["basis"])),
          ({timed["held_on"]: "inside", (today - timedelta(days=3)).isoformat(): "over"}, ("over", 1, 6, "assumed")))
    check("the figures count each", (got["readiness"]["clock_drills"], "1 inside the assumed hours, 1 over, 1 not timed" in got["message"], "compliant" in got["message"].lower()),
          ({"state": "assessed", "rehearsed": 3, "inside": 1, "over": 1, "not_timed": 1}, True, False))
    check("a drill's time is stored as recorded", sorted(m for (m,) in (await s.execute(select(DrillRecord.report_minutes).where(DrillRecord.firm_id == firm.id))).all() if m is not None), [360, 361])

    print("\n=== Depth: the demonstration drill ===")
    check("a firm that is not the demonstration firm gets none", await india_incident_drill.add(s, firm), 0)
    demo = Firm(id=uuid.uuid4(), name="India demo", slug="india-demo", base_currency="INR", jurisdiction="IN",
                settings={"licences": ["investment_adviser"], "demonstration": True})
    s.add(demo)
    await s.flush()
    officer = await user(s, demo, "officer", R.COMPLIANCE)
    wrote = await india_incident_drill.add(s, demo)
    got = await ex(officer, demo).read_incidents({})
    p = next(x for x in got["playbooks"] if x["kind"] == "playbook_cyber")
    check("the demonstration firm gets a playbook, its tree and one timed drill, each marked invented",
          (wrote, p["version"], p["notification_tree"]["state"], len(p["notification_tree"]["lines"]), p["clock_timing"]["state"], p["clock_timing"]["minutes"],
           all("Invented demonstration record" in d for d in (p["document"], p["notification_tree"]["document"], got["drills"][0]["document"])), got["counts"]["total"]),
          (8, "1.0", "standing_version", 6, "inside", 250, True, 0))
    check("seeding twice adds nothing", await india_incident_drill.add(s, demo), 0)


async def periods(s, today) -> None:
    """B-376: a policy's review reminder was found by a title with no period, so the next year's review never got one."""
    print("\n=== Each review period gets its own reminder, exactly once (B-376) ===")
    real = firm_time.today

    async def reviews(firm) -> list[tuple[str, str]]:
        rows = (await s.execute(select(Task).where(Task.firm_id == firm.id, Task.source == india_reminders.SOURCE, Task.title.like("%Grievance redressal policy review%"))
                                .order_by(Task.due_date))).scalars().all()
        return [(t.title, t.due_date.isoformat()) for t in rows]

    async def a_firm(slug: str) -> Firm:
        f = Firm(id=uuid.uuid4(), name=slug.title(), slug=slug, base_currency="INR", jurisdiction="IN", settings={"licences": ["investment_adviser"]})
        s.add(f)
        await s.flush()
        await user(s, f, "comp", R.COMPLIANCE)
        return f

    async def policy(f, version: str, approved: date) -> None:
        await governance.record_policy(s, f, R.COMPLIANCE, by="Comp", kind="grievance", version=version, owner="Compliance Officer", approved_on=approved,
                                       approved_by="the Board", document=DOC)

    first_due, second_due = today - timedelta(days=5), today + timedelta(days=365)
    plain = "India: Grievance redressal policy review"
    f = await a_firm("periods")
    await policy(f, "1.0", first_due - timedelta(days=365))
    check("the review's day is a year after approval", next(i["due_on"] for i in (await india_deadlines.firm_items(s, f))["items"] if i["label"] == "Grievance redressal policy review"),
          first_due.isoformat())
    await india_reminders.raise_due(s, f)
    check("the overdue review raises one reminder, with its day in the title", await reviews(f), [(f"{plain}, due {first_due.isoformat()}", first_due.isoformat())])
    await india_reminders.raise_due(s, f)
    check("and once", len(await reviews(f)), 1)
    await policy(f, "2.0", today)
    await india_reminders.raise_due(s, f)
    check("the reviewed policy's next review is a year off and raises nothing yet", len(await reviews(f)), 1)
    old = await a_firm("legacy")
    await policy(old, "1.0", first_due - timedelta(days=365))
    s.add(Task(firm_id=old.id, title=plain, detail="Raised before the title carried its day.", due_date=first_due, source=india_reminders.SOURCE,
               subject_label="The firm"))
    await s.flush()
    await india_reminders.raise_due(s, old)
    check("a reminder raised under the old title still stands for the review due on its own day", await reviews(old), [(plain, first_due.isoformat())])
    row = next(r for r in (await india_reminders.plan(s, old))["items"] if r["item"]["label"] == "Grievance redressal policy review")
    check("and the plan reads it as already raised", row["exists"], True)
    await policy(old, "2.0", today)
    firm_time.today = lambda firm, now=None: real(firm, now) + timedelta(days=358)       # most of a year on: the next review is a week away
    try:
        for g in (f, old):
            await india_reminders.raise_due(s, g)
            await india_reminders.raise_due(s, g)
        check("a year on, the next review gets its own reminder, exactly once",
              (await reviews(f), (await reviews(old))[1:]),
              ([(f"{plain}, due {first_due.isoformat()}", first_due.isoformat()), (f"{plain}, due {second_due.isoformat()}", second_due.isoformat())],
               [(f"{plain}, due {second_due.isoformat()}", second_due.isoformat())]))
        check("and the old title did not stand in for it", len(await reviews(old)), 2)
    finally:
        firm_time.today = real


def screens() -> None:
    print("\n=== Wired to the conversation and the menu ===")
    front = ROOT / "frontend"
    renderer = (front / "app/workspace/components/artifacts/ArtifactRenderer.tsx").read_text(encoding="utf-8")
    panes = (front / "lib/paneViews.ts").read_text(encoding="utf-8")
    check("each tool has its card and its pane", [(f'case "{n}":' in renderer, f'case "{n}":' in panes) for n in NAMES], [(True, True)] * 7)
    nav = (front / "lib/nav.ts").read_text(encoding="utf-8")
    section = nav[nav.index('key: "compliance"'):nav.index('key: "agents"')]
    check("the page joins the Compliance section", '"/studio/incidents"' in section, True)
    check("the page exists and the pane draws it",
          ((front / "app/(app)/studio/incidents/page.tsx").exists(), "<IncidentsView />" in (front / "app/workspace/components/WorkPane.tsx").read_text(encoding="utf-8")),
          (True, True))
    card = (front / "app/workspace/components/artifacts/IncidentsCard.tsx").read_text(encoding="utf-8")
    check("the card shows the clock as assumed and the freeze as blocking nothing", ("assumed" in card, "blocks nothing" in card), (True, True))
    check("no opacity on a status colour", re.findall(r"(?:ok|warn|crit|info)/\d", card), [])
    check("the card shows the tree as the playbook's own times and a drill's time as assumed hours",
          ("not a legal clock" in card, 'data-testid="playbook-tree"' in card, 'data-testid="drill-timing"' in card, 'data-testid="incident-notified"' in card),
          (True, True, True, True))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
