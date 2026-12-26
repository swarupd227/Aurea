"""Prove the data request register (B-610): a request is recorded by staff from its evidence, added and never edited;
its state is worked out from its dated steps; compliance alone assigns, decides and marks one done; no clock is worked
and a due day is only what a person recorded; an accepted erasure deletes nothing and stops persona profiling; a
decision's basis is read by compliance alone; another firm's household is refused; and a client holds no tool.

Runs against a throwaway SQLite database.

    python -m tests.verify_data_requests
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import data_requests as api
from app.aurea_core import data_requests, firm_time, law_figures, persona
from app.core import decision_rights
from app.core.db import Base
from app.core.tools import CONSENT_TABS, TOOLS, ToolChangeState
from app.llm import redaction
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.data_protection import DataRequest, DataRequestStep
from app.models.engagement import Task
from app.models.enums import UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Household, Person
from app.models.identity import User
from app.models.tenant import Firm
from app.models.withdrawal import Withdrawable

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, data_requests.DataRequestError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:120]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="IN", slug="in", base_currency="INR", jurisdiction="IN",
                        settings={"foundation": {"persona_profiling": True, "persona_basis": "As the privacy notice states"}})
            other = Firm(id=uuid.uuid4(), name="IN2", slug="in2", base_currency="INR", jurisdiction="IN", settings={})
            us = Firm(id=uuid.uuid4(), name="US", slug="us", base_currency="USD", jurisdiction="US", settings={})
            s.add_all([firm, other, us])
            await s.flush()
            users = {}
            for key, role, f in (("adv", UserRole.ADVISER, firm), ("comp", UserRole.COMPLIANCE, firm), ("admin", UserRole.ADMIN, firm),
                                 ("ops", UserRole.OPERATIONS, firm), ("branch", UserRole.BRANCH_LEADER, firm), ("pt", UserRole.PORTFOLIO_TEAM, firm),
                                 ("client", UserRole.CLIENT, firm), ("usadv", UserRole.ADVISER, us), ("othercomp", UserRole.COMPLIANCE, other)):
                u = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t", full_name=key.capitalize(), role=role, hashed_password="x")
                s.add(u)
                users[key] = u
            home = Household(id=uuid.uuid4(), firm_id=firm.id, name="Iyer family")
            theirs = Household(id=uuid.uuid4(), firm_id=other.id, name="Other family")
            s.add_all([home, theirs])
            await s.flush()
            anita = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="Anita Iyer")
            s.add(anita)
            await s.flush()
            ex = {k: ToolExecutors(s, u.id, u.role, u.firm_id) for k, u in users.items()}
            today = firm_time.today(firm)

            print("\n=== Who may ===")
            check("whoever looks after clients records; compliance decides",
                  (decision_rights.DATA_REQUEST_RECORDERS, decision_rights.DATA_REQUEST_DECIDERS),
                  (frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS, UserRole.COMPLIANCE, UserRole.BRANCH_LEADER}),
                   frozenset({UserRole.COMPLIANCE})))
            check("no client, administrator or portfolio team holds either tool",
                  [r in TOOLS[t].roles_required for t in ("read_data_requests", "record_data_request")
                   for r in (UserRole.CLIENT, UserRole.ADMIN, UserRole.PORTFOLIO_TEAM)], [False] * 6)
            check("recording pauses for a Confirm; reading does not",
                  (TOOLS["record_data_request"].change_state, TOOLS["read_data_requests"].change_state),
                  (ToolChangeState.PAUSE_FOR_CONFIRMATION, ToolChangeState.NO))
            check("no client tool reads the register", [k for k, t in TOOLS.items() if UserRole.CLIENT in t.roles_required and "data_request" in k], [])
            check("the tab opens for the register's readers", CONSENT_TABS["data_requests"][1], set(decision_rights.DATA_REQUEST_RECORDERS))
            ask = {"kind": "access", "household_id": str(home.id), "made_by": "Anita Iyer", "channel": "email",
                   "evidence": "Email from Anita, 20 Dec, client drive", "summary": "Asked for a copy of what is held about her"}
            for who in ("admin", "pt"):
                await refused(f"{who} does not record a request", ex[who].preview_change("record_data_request", ask), "look after clients")
                await refused(f"{who} does not read the register", ex[who].read_data_requests({}), "look after clients")
            await refused("a firm outside India keeps none", ex["usadv"].preview_change("record_data_request", {**ask, "household_id": None}), "India only")
            check("and its register says so", (await ex["usadv"].read_data_requests({}))["applies"], False)

            print("\n=== A request is what was recorded from its evidence ===")
            await refused("the kind is one of five", ex["adv"].preview_change("record_data_request", {**ask, "kind": "deletion"}), "one of")
            await refused("it needs its evidence", ex["adv"].preview_change("record_data_request", {**ask, "evidence": ""}), "evidence")
            await refused("and who asked", ex["adv"].preview_change("record_data_request", {**ask, "made_by": ""}), "who made")
            await refused("and how it arrived", ex["adv"].preview_change("record_data_request", {**ask, "channel": "fax"}), "how it arrived")
            await refused("never dated in the future", ex["adv"].preview_change("record_data_request",
                          {**ask, "received_on": (today + timedelta(days=2)).isoformat()}), "future")
            await refused("a due day needs where it comes from", ex["adv"].preview_change("record_data_request",
                          {**ask, "due_on": (today + timedelta(days=20)).isoformat()}), "due_basis")
            await refused("a nomination names the nominee", ex["adv"].preview_change("record_data_request", {**ask, "kind": "nomination"}), "nominee_name")
            await refused("only a nomination names one", ex["adv"].preview_change("record_data_request", {**ask, "nominee_name": "Ravi Iyer"}), "only a nomination")
            await refused("another firm's household is refused", ex["adv"].execute("record_data_request", {**ask, "household_id": str(theirs.id)}), "not found")
            card = {r["label"]: r["value"] for r in (await ex["adv"].preview_change("record_data_request", ask))["rows"]}
            check("the card says no day is recorded and the time is not assessed", card["Due"], "No day recorded; the response time is not assessed")
            check("showing it writes nothing", (await s.execute(select(func.count()).select_from(DataRequest))).scalar_one(), 0)
            check("and raises no task of its own", (await s.execute(select(func.count()).select_from(Task).where(Task.source != "access_log"))).scalar_one(), 0)
            out = await ex["adv"].execute("record_data_request", {**ask, "received_on": (today - timedelta(days=12)).isoformat()})
            one = out["requests"][0]
            check("recorded with a reference, received, twelve days old, owned by compliance",
                  (one["reference"], one["state"], one["age_days"], one["owner"], one["overdue"], one["due_on"]),
                  ("DR-0001", "received", 12, "Compliance", None, None))
            check("the clock reads not assessed, and no law figure was invented",
                  (out["clock"]["state"], data_requests.RESPONSE_FIGURE in law_figures.VERSIONS), ("not_assessed", False))
            task = (await s.execute(select(Task).where(Task.source == data_requests.TASK_SOURCE))).scalars().one()
            check("compliance has one task, with no due day made up", (task.assigned_to, task.due_date, task.household_id),
                  (users["comp"].id, None, home.id))
            entry = (await s.execute(select(LedgerEntry).where(LedgerEntry.event_type == "data_request_recorded"))).scalars().one()
            check("the ledger holds ids and the kind, never who asked or what", sorted(entry.content), ["household_id", "kind", "reference", "request_id"])
            words = [(m.__name__, c) for m, c in redaction._sources()[0]]
            check("who asked and the nominee are masked on a model call", [w for w in words if w[0] == "DataRequest"],
                  [("DataRequest", "made_by"), ("DataRequest", "nominee_name")])
            check("the tables are evidence: withdrawn, never deleted", [issubclass(m, Withdrawable) for m in (DataRequest, DataRequestStep)], [True, True])

            print("\n=== Steps: added, in order, by whoever may ===")
            step = {"reference": "DR-0001", "evidence": "Reply sent 21 Dec, client drive"}
            await refused("an adviser does not decide", ex["adv"].preview_change("record_data_request",
                          {**step, "step": "decided", "outcome": "accepted", "note": "Identity checked against KYC"}), "compliance")
            await refused("nor a branch leader", ex["branch"].preview_change("record_data_request",
                          {**step, "step": "decided", "outcome": "accepted", "note": "Identity checked against KYC"}), "compliance")
            await refused("nor assign", ex["ops"].preview_change("record_data_request", {**step, "step": "assigned", "owner_email": "comp@t"}), "compliance")
            await refused("done comes after a decision", ex["comp"].preview_change("record_data_request", {**step, "step": "fulfilled"}), "after compliance accepts")
            await refused("a decision needs its basis", ex["comp"].preview_change("record_data_request", {**step, "step": "decided", "outcome": "accepted"}), "rests on")
            await refused("and an outcome", ex["comp"].preview_change("record_data_request", {**step, "step": "decided", "outcome": "maybe", "note": "Because"}), "one of")
            await refused("an owner is a member of staff", ex["comp"].preview_change("record_data_request", {**step, "step": "assigned", "owner_email": "client@t"}), "member of staff")
            await refused("not someone at another firm", ex["comp"].preview_change("record_data_request", {**step, "step": "assigned", "owner_email": "othercomp@t"}), "member of staff")
            await refused("a step is not dated before the request", ex["adv"].preview_change("record_data_request",
                          {**step, "step": "acknowledged", "on": (today - timedelta(days=30)).isoformat()}), "before the request")
            await refused("another firm does not see the request", ex["othercomp"].preview_change("record_data_request", {**step, "step": "acknowledged"}), "no data request")
            out = await ex["adv"].execute("record_data_request", {**step, "step": "acknowledged", "on": (today - timedelta(days=11)).isoformat()})
            check("acknowledged", out["requests"][0]["state"], "acknowledged")
            await refused("acknowledged once", ex["adv"].preview_change("record_data_request", {**step, "step": "acknowledged"}), "already")
            out = await ex["comp"].execute("record_data_request", {**step, "step": "assigned", "owner_email": "ops@t", "on": (today - timedelta(days=6)).isoformat()})
            check("the owner is the person named", (out["requests"][0]["owner"], out["requests"][0]["owner_named"]), ("Ops", True))
            basis = "Identity checked against the KYC record"
            await refused("a step is not dated before the one on file", ex["comp"].preview_change("record_data_request",
                          {**step, "step": "decided", "outcome": "accepted", "note": basis, "on": (today - timedelta(days=8)).isoformat()}), "already on the request")
            out = await ex["comp"].execute("record_data_request", {**step, "step": "decided", "outcome": "accepted", "note": basis,
                                                                   "on": (today - timedelta(days=5)).isoformat()})
            check("accepted, not done, still open", (out["requests"][0]["state"], out["requests"][0]["open"]), ("accepted", True))
            await refused("a decision is not changed", ex["comp"].preview_change("record_data_request",
                          {**step, "step": "decided", "outcome": "refused", "note": "Changed our mind"}), "already decided")
            seen = (await ex["adv"].read_data_requests({"reference": "DR-0001"}))["requests"][0]
            check("the adviser reads the outcome, not its basis", [(x["outcome"], x["note"]) for x in seen["steps"] if x["step"] == "decided"], [("accepted", None)])
            seen = (await ex["comp"].read_data_requests({"reference": "DR-0001"}))["requests"][0]
            check("compliance reads the basis", [x["note"] for x in seen["steps"] if x["step"] == "decided"], [basis])
            out = await ex["comp"].execute("record_data_request", {**step, "step": "fulfilled", "evidence": "Export sent by secure message 22 Dec",
                                                                   "on": (today - timedelta(days=2)).isoformat()})
            one = out["requests"][0]
            check("done, closed, and its age stops at the closing day", (one["state"], one["open"], one["age_days"]), ("done", False, 10))
            await refused("nothing is added to a closed request", ex["adv"].preview_change("record_data_request", {**step, "step": "withdrawn"}), "closed")
            check("four steps on file, each its own row", (await s.execute(select(func.count()).select_from(DataRequestStep))).scalar_one(), 4)
            check("and the request row is as it was recorded", (await s.execute(select(DataRequest))).scalars().one().summary, ask["summary"])

            print("\n=== A due day is only what a person recorded ===")
            out = await ex["ops"].execute("record_data_request", {**ask, "kind": "correction", "summary": "Says her address is out of date",
                                                                 "received_on": (today - timedelta(days=9)).isoformat(),
                                                                 "due_on": (today - timedelta(days=1)).isoformat(), "due_basis": "The firm's own service standard, v2"})
            one = out["requests"][0]
            check("past the day a person recorded reads overdue, with its basis", (one["reference"], one["overdue"], one["due_basis"]),
                  ("DR-0002", True, "The firm's own service standard, v2"))
            reg = await ex["comp"].read_data_requests({})
            check("the counts are of what is on file", (reg["counts"]["open"], reg["counts"]["closed"], reg["counts"]["with_due_day"], reg["counts"]["overdue"],
                                                        reg["counts"]["oldest_open_days"]), (1, 1, 1, 1, 9))
            check("the answer says the time is not assessed and never that it was met",
                  ("not assessed" in reg["message"], "in time" in reg["message"], "compliant" in reg["message"]), (True, False, False))

            print("\n=== Erasure is a restriction, never a delete ===")
            before = await persona.build(s, firm, person_id=str(anita.id), use_model=False)
            check("profiling runs before", before["allowed"], True)
            out = await ex["adv"].execute("record_data_request", {**ask, "kind": "erasure", "summary": "Asked for her data to be erased"})
            ref = out["requests"][0]["reference"]
            check("an erasure asked for restricts nothing yet", (out["requests"][0]["restriction"], (await persona.build(s, firm, person_id=str(anita.id), use_model=False))["allowed"]),
                  (None, True))
            card = {r["label"]: r["value"] for r in (await ex["comp"].preview_change("record_data_request",
                    {"reference": ref, "step": "decided", "outcome": "accepted", "note": "Records are kept under the retention duty; use is restricted",
                     "evidence": "Compliance note 26 Dec"}))["rows"]}
            check("the card says what accepting does", card["Changes"].startswith("Restricts the household: persona profiling stops. Nothing is deleted or anonymised"), True)
            people = (await s.execute(select(func.count()).select_from(Person))).scalar_one()
            out = await ex["comp"].execute("record_data_request", {"reference": ref, "step": "decided", "outcome": "accepted",
                                                                   "note": "Records are kept under the retention duty; use is restricted",
                                                                   "evidence": "Compliance note 26 Dec"})
            one = out["requests"][0]
            check("accepted: restricted, with what is and is not stopped", (one["restriction"]["state"], one["restriction"]["not_stopped"], one["restriction"]["deleted"]),
                  ("restricted", "Every other read", "Nothing"))
            check("no person, household or request was deleted or changed",
                  ((await s.execute(select(func.count()).select_from(Person))).scalar_one(), (await s.get(Person, anita.id)).full_name,
                   (await s.get(Household, home.id)).name), (people, "Anita Iyer", "Iyer family"))
            held = await persona.build(s, firm, person_id=str(anita.id), use_model=False)
            check("persona profiling stops for the household", (held["allowed"], held["stopped"]["why"], held["stopped"]["reference"]), (False, "restricted", ref))
            check("the firm's count says one household restricted", (await ex["comp"].read_data_requests({}))["counts"]["restricted_households"], 1)
            out = await ex["adv"].execute("record_data_request", {**ask, "kind": "nomination", "nominee_name": "Ravi Iyer", "capacity": "self",
                                                                 "summary": "Nominates her son to act for her"})
            check("a nomination carries who was nominated", out["requests"][0]["nominee_name"], "Ravi Iyer")
            out = await ex["adv"].execute("record_data_request", {"reference": out["requests"][0]["reference"], "step": "withdrawn",
                                                                 "evidence": "Call with Anita, 26 Dec, note on file"})
            check("the person withdrawing closes it", (out["requests"][0]["state"], out["requests"][0]["open"]), ("withdrawn", False))

            print("\n=== The route, and firm scope ===")
            view = await api.register(household=home.id, reference=None, user=users["adv"], firm=firm, session=s)
            check("the route reads one household's requests", sorted(r["reference"] for r in view["requests"]), ["DR-0001", "DR-0002", "DR-0003", "DR-0004"])
            for label, kwargs, status in (("the administrator is refused by the module", {"user": users["admin"], "firm": firm, "household": None}, 403),
                                          ("another firm's household is not found", {"user": users["adv"], "firm": firm, "household": theirs.id}, 404)):
                try:
                    await api.register(reference=None, session=s, **kwargs)
                    check(label, "answered", status)
                except HTTPException as e:
                    check(label, e.status_code, status)
            check("the other firm's register is empty", (await ex["othercomp"].read_data_requests({}))["requests"], [])
            check("nothing in the register reads a monitoring or screening record",
                  [w for w in ("txn_monitoring", "aml_review", "AmlInvestigation", "screening") if w in open(data_requests.__file__, encoding="utf-8").read().replace("no screening or monitoring record", "")], [])

            print("\n=== The demonstration records ===")
            from seed import india_data_protection_demo as demo_seed

            check("a firm that is not the demonstration firm gets none", (await demo_seed.add(s, firm), await demo_seed.add(s, other)), (0, 0))
            demo = Firm(id=uuid.uuid4(), name="India demo", slug="india-demo", base_currency="INR", jurisdiction="IN",
                        settings={"licences": ["investment_adviser"], "demonstration": True,
                                  "foundation": {"persona_profiling": True, "persona_basis": "As the privacy notice states"}})
            s.add(demo)
            await s.flush()
            officer = User(id=uuid.uuid4(), firm_id=demo.id, email="officer@demo", full_name="Officer", role=UserRole.COMPLIANCE, hashed_password="x")
            s.add_all([officer, User(id=uuid.uuid4(), firm_id=demo.id, email="rm@demo", full_name="Adviser", role=UserRole.ADVISER, hashed_password="x")])
            people = {}
            for name in ("Agarwal family", "Bose family", "Chopra family", "Dutta family"):
                h = Household(id=uuid.uuid4(), firm_id=demo.id, name=name)
                s.add(h)
                await s.flush()
                people[name] = Person(id=uuid.uuid4(), firm_id=demo.id, household_id=h.id, full_name=name.split()[0] + " Senior")
                s.add(people[name])
            await s.flush()
            wrote = await demo_seed.add(s, demo)
            dex = ToolExecutors(s, officer.id, officer.role, demo.id)
            reg = await dex.read_data_requests({})
            check("one notice, seven consents, three requests and their seven steps", wrote, 1 + 7 + 3 + 7)
            check("three requests in three states, in the module's own references",
                  sorted((r["reference"], r["kind"], r["state"]) for r in reg["requests"]),
                  [("DR-0001", "access", "acknowledged"), ("DR-0002", "correction", "done"), ("DR-0003", "erasure", "accepted")])
            check("each is marked a demonstration, with invented evidence and no due day",
                  [(r["simulated"], "Invented demonstration record" in r["evidence"], r["due_on"]) for r in reg["requests"]], [(True, True, None)] * 3)
            check("the clock stays not assessed, and each got its task", (reg["clock"]["state"], (await s.execute(select(func.count()).select_from(Task).where(
                Task.firm_id == demo.id, Task.source == data_requests.TASK_SOURCE))).scalar_one()), ("not_assessed", 3))
            dp = (await dex.read_consents({}))["data_protection"]
            check("the notice says it is invented and not the firm's", (dp["standing"]["simulated"], "not the firm's notice" in dp["standing"]["version"],
                                                                      all("Demonstration" in p["label"] for p in dp["standing"]["purposes"])), (True, True, True))
            check("three households carry it, one with the persona purpose withdrawn, the fourth nothing",
                  [(h["household"], bool(h["notice_given"]), h["granted"], h["withdrawn"], h["stopped"]) for h in dp["households"]],
                  [("Agarwal family", True, 3, 0, []), ("Bose family", True, 2, 1, ["persona"]), ("Chopra family", True, 3, 0, []),
                   ("Dutta family", False, 0, 0, [])])
            runs = [(await persona.build(s, demo, person_id=str(people[n].id), use_model=False)).get("stopped", {}).get("why") for n in people]
            check("profiling runs, is stopped by the withdrawal, is stopped by the restriction, and runs", runs, [None, "consent_withdrawn", "restricted", None])
            check("seeding twice adds nothing", await demo_seed.add(s, demo), 0)
            check("and the register is as it was", len((await dex.read_data_requests({}))["requests"]), 3)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
