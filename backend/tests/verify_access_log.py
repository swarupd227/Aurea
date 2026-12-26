"""Prove the security and access log (B-604, L200-8 India sections 6 and 8).

  - a failed sign-in on an account, a refused one and a lockout are on the audit log, with no password and no typed address;
  - no lockout line is assumed: nothing locks until the administrator sets both figures, with a reason;
  - a member of staff opening a household through a route or a tool is one row, once per person and household in ten minutes;
  - a route refused for a role, and a household of another firm asked for, are entitlement events, and the other firm's id is not kept;
  - writing the log never fails the request it records;
  - compliance and the administrator read it, from a tool, a card and a page in Compliance; no adviser, branch leader or client;
  - it is added and never edited, firm-scoped, and says it is not complete.

Runs the real application against a throwaway SQLite database. People, households and passwords are invented for the test.

    python -m tests.verify_access_log
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import uuid
from datetime import timedelta
from pathlib import Path

import httpx
import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import access_log as al, ai_register, rulebook
from app.core import access_note, decision_rights
from app.core.db import Base, get_db, utcnow
from app.core.security import create_access_token, hash_password
from app.core.tools import CLIENT_TOOLS, OPEN_VIEWS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.follow_ups import FOLLOWS
from app.main import app as api
from app.models.access_log import HouseholdAccess, ListAccess
from app.models.file_access import FileAccess
from app.models.ai_governance import EntitlementViolation
from app.models.engagement import Task
from app.models.enums import UserRole as R
from app.models.governance import LedgerEntry
from app.models.graph import Household
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))
logging.getLogger("httpx").setLevel(logging.WARNING)

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "backend" / "app"
READERS = {R.COMPLIANCE, R.ADMIN}
RIGHT, WRONG = "Correct-horse-7", "not-the-password-91"
REVIEWS = "GET /api/reviews/households/{household_id}"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, al.AccessLogError, rulebook.RulebookError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:150]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def wiring_checks() -> None:
    print("\n=== Who reads it, in one place ===")
    tool = TOOLS["read_access_log"]
    check("the readers are compliance and the administrator", set(decision_rights.ACCESS_LOG_READERS), READERS)
    check("the module reads the same set", al.READERS is decision_rights.ACCESS_LOG_READERS, True)
    check("the tool's roles are that set", tool.roles_required, READERS)
    check("nobody else holds the tool", [str(r) for r in R if r not in READERS and "read_access_log" in tools_for_role(r)], [])
    check("no client tool", "read_access_log" in CLIENT_TOOLS, False)
    check("reading changes nothing", tool.change_state, ToolChangeState.NO)
    check("the log adds one tool, and none that changes it", sorted(k for k in TOOLS if "access_log" in k), ["read_access_log"])
    check("the tool says the log is not complete and suggests no lockout figure",
          [w for w in ("NOT complete", "never suggest a figure", "not assessed") if w not in tool.description], [])
    check("open_view opens it for compliance (an administrator passes every view)", OPEN_VIEWS.get("access_log"),
          ("/studio/access-log", "Security and access log", {R.COMPLIANCE}))
    check("open_view names it", "access_log" in TOOLS["open_view"].inputs[0].description, True)
    check("the conversation offers next steps", "read_access_log" in FOLLOWS, True)
    route = (APP / "api" / "access_log.py").read_text(encoding="utf-8")
    check("the route takes its readers from decision_rights", "decision_rights.ACCESS_LOG_READERS" in route, True)
    check("the route only reads", [w for w in ("router.post", "router.put", "router.delete", "router.patch") if w in route], [])
    check("the route is registered", "access_log_api.router" in (APP / "api" / "router.py").read_text(encoding="utf-8"), True)
    check("every API route carries the note", "dependencies=[Depends(note_access)]" in (APP / "main.py").read_text(encoding="utf-8"), True)
    check("the lockout line is the administrator's", {rulebook.SETTINGS[k][2] for k in al.LOCKOUT_KEYS}, {R.ADMIN})
    from app.core import foundation

    check("no lockout figure is assumed", [foundation.DEFAULTS[k] for k in al.LOCKOUT_KEYS], [0, 0])

    print("\n=== Added and never edited ===")
    for name in ("aurea_core/access_log.py", "core/access_note.py", "api/access_log.py", "llm/access_log_executors.py"):
        source = (APP / name).read_text(encoding="utf-8")
        check(f"{name} changes and removes no row", re.findall(r"\bupdate\(|\bdelete\(|\.delete\(|session\.merge\(", source), [])
    columns = {c.name for c in HouseholdAccess.__table__.columns}
    check("a read holds ids and fixed words, and no free text",
          columns, {"id", "created_at", "updated_at", "firm_id", "occurred_at", "actor_user_id", "actor_role", "household_id", "surface", "what"})
    words = json.dumps([al.NOT_LOGGED, al.NOTE, al.REFUSED, al.LOCKED_SAID, list(al.REFUSAL_KINDS.values()), tool.description])
    check("no codename in what a person reads", re.findall(r"aure[ar]a?", words, re.I), [])
    check("it never claims to be complete or the firm compliant",
          ("not complete" in al.NOTE, "nothing here says the firm is compliant" in al.NOTE,
           re.findall(r"\b(is complete|fully logged|every read is)\b", words, re.I)), (True, True, []))
    check("what is not recorded names retention, the worker, the MCP endpoint and the missing limit",
          [w for w in ("How long the log is kept", "worker", "/api/mcp", "Limiting staff", "network address", "no account has")
           if not any(w in n["what"] for n in al.NOT_LOGGED)], [])

    print("\n=== The card, the view and the menu ===")
    front = ROOT / "frontend"
    read_ = lambda p: (front / p).read_text(encoding="utf-8")  # noqa: E731
    check("the tool draws a card and opens the view",
          ['case "read_access_log":' in read_(p) for p in ("app/workspace/components/artifacts/ArtifactRenderer.tsx", "lib/paneViews.ts")],
          [True, True])
    nav = read_("lib/nav.ts")
    check("the page is in the Compliance section, not a new menu entry of its own",
          '"/studio/access-log"' in nav.split('key: "compliance"', 1)[1].split("] }", 1)[0], True)
    line = next(l for l in nav.splitlines() if 'href: "/studio/access-log"' in l)
    check("its entry is compliance's (an administrator sees every entry)", "roles: [C]" in line, True)
    check("the pane and the page show one view", ("AccessLogView" in read_("app/workspace/components/WorkPane.tsx"),
          "AccessLogView" in read_("app/(app)/studio/access-log/page.tsx")), (True, True))
    card = read_("app/workspace/components/artifacts/AccessLogCard.tsx")
    check("the card shows sign-ins, reads, refusals, the lockout line and what is not recorded", [w for w in (
        "access-log-card", "access-signins", "access-reads", "access-refusals", "access-lockout", "access-not-logged", "access-not-complete",
        "access-retention") if w not in card], [])
    check("no soft opacity on a status colour", re.findall(r"(?:ok|warn|crit|info)/\d", card), [])
    check("no sentence on the card", re.findall(r">[^<>{}]{90,}<", card), [])


async def records_lists_and_one_write(c, Session, firm, other, people, rao, iyer, theirs, bearer) -> None:
    """B-635 (a read through a record, and list reads) and B-638 (one write feeds both records of a read)."""
    from app.models.engagement import ClientReport, Meeting
    from app.models.enums import AgentKey, AutonomyTier
    from app.models.governance import AgentRun, Recommendation
    from app.models.graph import Account, LegalEntity, Mandate, Person
    from app.models.onboarding import OnboardingCase
    from app.models.trading import Order
    from app.models.portfolio import Instrument

    adviser, comp, ops, client, para = (people[r] for r in (R.ADVISER, R.COMPLIANCE, R.OPERATIONS, R.CLIENT, R.PARAPLANNER))
    print("\n=== From a record to its household (B-635) ===")
    async with Session() as s:
        await s.execute(HouseholdAccess.__table__.delete())      # the test's own reset; the application never removes a row
        await s.execute(FileAccess.__table__.delete())
        person = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=rao.id, full_name="Asha Rao")
        trust = LegalEntity(id=uuid.uuid4(), firm_id=firm.id, household_id=iyer.id, name="Iyer Trust", entity_type="trust")
        loose = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=None, full_name="No Household")
        s.add_all([person, trust, loose])
        await s.flush()
        m_rao = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name="Rao core", mandate_type="advisory")
        m_iyer = Mandate(id=uuid.uuid4(), firm_id=firm.id, entity_id=trust.id, name="Iyer trust", mandate_type="advisory")
        m_loose = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=loose.id, name="Loose", mandate_type="advisory")
        s.add_all([m_rao, m_iyer, m_loose])
        await s.flush()
        a_rao = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m_rao.id, name="Rao demat")
        a_iyer = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m_iyer.id, name="Iyer demat")
        a_none = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=None, name="Under no mandate")
        inst = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="TST", name="Test instrument", asset_class="equity")
        s.add_all([a_rao, a_iyer, a_none, inst])
        await s.flush()
        order = Order(id=uuid.uuid4(), firm_id=firm.id, account_id=a_iyer.id, instrument_id=inst.id, side="buy", quantity=1)
        meeting = Meeting(id=uuid.uuid4(), firm_id=firm.id, household_id=rao.id, title="Annual review")
        task = Task(id=uuid.uuid4(), firm_id=firm.id, household_id=iyer.id, title="Call back", source="test")
        firm_task = Task(id=uuid.uuid4(), firm_id=firm.id, household_id=None, title="A firm task", source="test")
        report = ClientReport(id=uuid.uuid4(), firm_id=firm.id, household_id=rao.id, title="Quarterly")
        opened = OnboardingCase(id=uuid.uuid4(), firm_id=firm.id, prospect_name="Iyer family", materialized={"household_id": str(iyer.id)})
        named = OnboardingCase(id=uuid.uuid4(), firm_id=firm.id, prospect_name="Rao family", intake={"household_id": str(rao.id)})
        draft = OnboardingCase(id=uuid.uuid4(), firm_id=firm.id, prospect_name="Someone new", intake={"household": "Rao family"})
        run = AgentRun(id=uuid.uuid4(), firm_id=firm.id, agent_key=AgentKey.DRIFT_REBALANCING, tier=AutonomyTier.TIER_1)
        s.add_all([order, meeting, task, firm_task, report, opened, named, draft, run])
        await s.flush()

        def rec(kind, sid):
            r = Recommendation(id=uuid.uuid4(), firm_id=firm.id, run_id=run.id, agent_key=AgentKey.DRIFT_REBALANCING, tier=AutonomyTier.TIER_1,
                               title="t", summary="s", subject_type=kind, subject_id=sid)
            s.add(r)
            return r
        recs = {k: rec(k, sid) for k, sid in (("household", rao.id), ("mandate", m_iyer.id), ("person", person.id), ("meeting", meeting.id),
                                              ("firm", firm.id), ("instrument", inst.id))}
        # Another firm's records, to show none of them resolves here.
        far_person = Person(id=uuid.uuid4(), firm_id=other.id, household_id=theirs.id, full_name="Far Person")
        s.add(far_person)
        await s.flush()
        far_mandate = Mandate(id=uuid.uuid4(), firm_id=other.id, person_id=far_person.id, name="Far", mandate_type="advisory")
        far_meeting = Meeting(id=uuid.uuid4(), firm_id=other.id, household_id=theirs.id, title="Far")
        s.add_all([far_mandate, far_meeting])
        await s.commit()

        want = [("account", a_rao.id, rao.id), ("account", a_iyer.id, iyer.id), ("account", a_none.id, None),
                ("mandate", m_rao.id, rao.id), ("mandate", m_iyer.id, iyer.id), ("mandate", m_loose.id, None),
                ("order", order.id, iyer.id), ("meeting", meeting.id, rao.id), ("task", task.id, iyer.id), ("task", firm_task.id, None),
                ("report", report.id, rao.id), ("case", opened.id, iyer.id), ("case", named.id, rao.id), ("case", draft.id, None),
                ("proposal", recs["household"].id, rao.id), ("proposal", recs["mandate"].id, iyer.id), ("proposal", recs["person"].id, rao.id),
                ("proposal", recs["meeting"].id, rao.id), ("proposal", recs["firm"].id, None), ("proposal", recs["instrument"].id, None),
                ("mandate", far_mandate.id, None), ("meeting", far_meeting.id, None), ("meeting", uuid.uuid4(), None),
                ("meeting", "not-an-id", None), ("household", rao.id, None), ("task", meeting.id, None)]
        got = [await al.household_of_record(s, firm.id, kind, rid) for kind, rid, _ in want]
        check("each record resolves to its one household, and a record with none, of another firm or of another kind to nothing",
              got, [w for _, _, w in want])
        check("every kind the log names is resolved", (sorted(set(al.RECORD_KEYS.values())), sorted({k for k, _, _ in want} - {"household"})),
              (sorted(al.RECORD_KINDS), sorted(al.RECORD_KINDS)))
        check("the same record in the other firm's own log resolves there", await al.household_of_record(s, other.id, "meeting", far_meeting.id), theirs.id)

    async def reads():
        async with Session() as s:
            return [(x.actor_role, x.household_id, x.surface, x.what) for x in
                    (await s.execute(select(HouseholdAccess).order_by(HouseholdAccess.occurred_at))).scalars().all()]

    async def files():
        async with Session() as s:
            return sorted((x.role, x.household_id, x.surface) for x in (await s.execute(select(FileAccess))).scalars().all())

    r = await c.get(f"/api/engage/meetings/{meeting.id}", headers=bearer(adviser))
    check("a route that names a meeting records a read of the meeting's household, by the route's own pattern",
          (r.status_code, await reads()), (200, [("adviser", rao.id, "route", "GET /api/engage/meetings/{meeting_id}")]))
    r = await c.get(f"/api/studio/recommendations/{recs['mandate'].id}", headers=bearer(comp))
    check("a proposal on a mandate records a read of the mandate's household",
          (r.status_code, (await reads())[1:]), (200, [("compliance", iyer.id, "route", "GET /api/studio/recommendations/{rec_id}")]))
    r = await c.get(f"/api/studio/recommendations/{recs['firm'].id}", headers=bearer(comp))
    r2 = await c.get(f"/api/onboarding/cases/{draft.id}", headers=bearer(ops))
    check("a firm-wide proposal and a case not yet opened into a household record no read",
          (r.status_code, r2.status_code, len(await reads())), (200, 200, 2))
    r = await c.get(f"/api/onboarding/cases/{opened.id}", headers=bearer(ops))
    check("a case opened into a household records a read of it",
          (r.status_code, (await reads())[2:]), (200, [("operations", iyer.id, "route", "GET /api/onboarding/cases/{case_id}")]))
    r = await c.get(f"/api/engage/meetings/{far_meeting.id}", headers=bearer(adviser))
    check("a meeting of another firm is not found and is no read", (r.status_code, len(await reads())), (404, 3))
    r = await c.get(f"/api/accounts/{a_rao.id}/registration", headers=bearer(para))
    check("an account's route records a read of the account's household, whatever it answered inside 2xx",
          (r.status_code < 300, [x for x in await reads() if x[0] == "paraplanner"]),
          (True, [("paraplanner", rao.id, "route", "GET /api/accounts/{account_id}/registration")]))
    async with Session() as s:
        ex = ToolExecutors(s, ops.id, ops.role, firm.id)
        for key, inputs in (("t_meeting", {"meeting_id": str(meeting.id)}), ("t_none", {"account_id": str(a_none.id)}),
                            ("t_two", {"account_id": str(a_none.id), "task_id": str(task.id)}), ("t_name", {"account_id": "Rao demat"})):
            await ex._note_household(key, inputs, refused=False)
        await ex._note_household("t_refused", {"meeting_id": str(meeting.id)}, refused=True)
        await s.commit()
    check("a tool given a record's id is a read by its key; an account under no mandate, a name and a refused call are none",
          [x for x in await reads() if x[2] == "tool"], [("operations", rao.id, "tool", "t_meeting")])
    check("the first record that has a household is the one recorded: operations had opened that household through its case "
          "inside ten minutes, so the access log adds no row and the client's record gains the conversation",
          {x for x in await files() if x[0] == "operations"}, {("operations", iyer.id, "conversation"), ("operations", iyer.id, "page"),
                                                              ("operations", rao.id, "conversation")})
    r = await c.get(f"/api/engage/meetings/{meeting.id}", headers=bearer(client))
    async with Session() as s:
        check("a client is refused a staff route and their request resolves nothing",
              (r.status_code, await count(s, HouseholdAccess, HouseholdAccess.actor_user_id == client.id)), (403, 0))

    print("\n=== One write feeds both records of a read (B-638) ===")
    check("every household read above is also a file-access row by role, household and place; the one more is the tool read "
          "the access log held inside its ten minutes",
          {x for x in await files() if x != ("operations", iyer.id, "conversation")},
          {(role, hid, al.FILE_SURFACES[surface]) for role, hid, surface, _ in await reads()})
    source = {n: (APP / n).read_text(encoding="utf-8") for n in ("aurea_core/access_log.py", "aurea_core/client_basis.py", "llm/executors.py",
                                                                  "api/core.py", "core/access_note.py")}
    writers = sorted(str(p.relative_to(APP)).replace("\\", "/") for p in APP.rglob("*.py") if p.parent.name != "models"
                     and re.search(r"insert\(FileAccess\)|insert\(HouseholdAccess\)|FileAccess\(|HouseholdAccess\(", p.read_text(encoding="utf-8")))
    check("one module writes both tables, in one function and one savepoint", (writers, source["aurea_core/access_log.py"].count("insert(HouseholdAccess)"),
          source["aurea_core/access_log.py"].count("insert(FileAccess)")), (["aurea_core/access_log.py"], 1, 1))
    check("the separate file-access write is gone from the client page's route, the tool executor and its own module",
          [n for n in ("aurea_core/client_basis.py", "llm/executors.py", "api/core.py") if "client_basis.record" in source[n] or "async def record(" in source[n]], [])
    from app.aurea_core import client_basis

    check("the two records count the same people: every staff role, no client and no platform owner",
          (sorted(client_basis.ROLE_WORDS), al._staff(R.CLIENT), al._staff(R.SUPERADMIN)),
          (sorted(r.value for r in R if al._staff(r)), False, False))
    async with Session() as s:
        before = (await count(s, HouseholdAccess), await count(s, FileAccess))
        # The path that used to write only file_access: the client page's own route. The path that used to write only
        # household_access: any other route that names the household. Each now writes both.
        fresh = Household(id=uuid.uuid4(), firm_id=firm.id, name="Nair family")
        s.add(fresh)
        await s.commit()
    r = await c.get(f"/api/core/households/{fresh.id}", headers=bearer(adviser))
    async with Session() as s:
        got = (await count(s, HouseholdAccess, HouseholdAccess.household_id == fresh.id), await count(s, FileAccess, FileAccess.household_id == fresh.id))
        check("the client page's route, which wrote only the client's record, now writes both", (r.status_code, got), (200, (1, 1)))
    r = await c.get(f"/api/reviews/households/{fresh.id}", headers=bearer(comp))
    async with Session() as s:
        got = (await count(s, HouseholdAccess, HouseholdAccess.household_id == fresh.id), await count(s, FileAccess, FileAccess.household_id == fresh.id))
        check("another route that names the household, which wrote only the firm's record, now writes both", (r.status_code, got), (200, (2, 2)))
    async with Session() as s:
        await ToolExecutors(s, ops.id, ops.role, firm.id).execute("read_client_reviews", {"household_id": str(fresh.id)})
        await s.commit()
        got = (await count(s, HouseholdAccess, HouseholdAccess.household_id == fresh.id), await count(s, FileAccess, FileAccess.household_id == fresh.id),
               await count(s, FileAccess, FileAccess.household_id == fresh.id, FileAccess.surface == "conversation"))
        check("a conversation tool writes both, and the client's record says it was a conversation", got, (3, 3, 1))
    await c.get(f"/api/reviews/households/{fresh.id}", headers=bearer(adviser))
    async with Session() as s:
        got = (await count(s, HouseholdAccess, HouseholdAccess.household_id == fresh.id), await count(s, FileAccess, FileAccess.household_id == fresh.id))
        check("each keeps its own once-only rule: the same adviser again inside ten minutes and the same role the same day add nothing", got, (3, 3))
        from app.aurea_core import firm_time

        f = await s.get(Firm, firm.id)
        # Yesterday's file-access row for the adviser's role: a read today inside ten minutes of the last adds the day's row
        # and no second access row.
        row = (await s.execute(select(FileAccess).where(FileAccess.household_id == fresh.id, FileAccess.role == "adviser"))).scalars().one()
        row.on = firm_time.today(f) - timedelta(days=1)
        await s.commit()
    await c.get(f"/api/reviews/households/{fresh.id}", headers=bearer(adviser))
    async with Session() as s:
        got = (await count(s, HouseholdAccess, HouseholdAccess.household_id == fresh.id), await count(s, FileAccess, FileAccess.household_id == fresh.id))
        check("a read the access log already holds inside ten minutes still reaches the client's record on a new day", got, (3, 4))
        seen = await client_basis.access_log(s, await s.get(Firm, firm.id), fresh.id)
        check("the client's view is off until compliance switches it on", (seen["on"], seen["entries"]), (False, []))
        f = await s.get(Firm, firm.id)
        f.settings = {**(f.settings or {}), "foundation": {**((f.settings or {}).get("foundation") or {}), "client_access_log": True}}
        await s.flush()
        seen = await client_basis.access_log(s, f, fresh.id)
        text = json.dumps(seen)
        check("switched on, the client reads role, day and place only: no person's name, id or address, and no route",
              (seen["on"], sorted({e["role"] for e in seen["entries"]}), sorted({k for e in seen["entries"] for k in e}),
               [w for w in (adviser.full_name, comp.full_name, ops.full_name, str(adviser.id), adviser.email, "/api/", "read_client_reviews") if w in text]),
              (True, ["Adviser", "Compliance", "Operations"], ["on", "role", "where"], []))
        await s.rollback()
    real = al.insert
    calls = []

    def second_fails(table):
        calls.append(table)
        if len(calls) == 2:
            raise RuntimeError("the second table is unavailable")
        return real(table)
    al.insert = second_fails
    try:
        async with Session() as s:
            other_home = Household(id=uuid.uuid4(), firm_id=firm.id, name="Pillai family")
            s.add(other_home)
            await s.flush()
            await al.note_read(s, firm_id=firm.id, user_id=adviser.id, role=adviser.role, household_id=other_home.id, surface="route", what="x")
            await s.commit()
            check("if either write fails neither row is kept, and the request's own work is",
                  (len(calls), await count(s, HouseholdAccess, HouseholdAccess.household_id == other_home.id),
                   await count(s, FileAccess, FileAccess.household_id == other_home.id), await count(s, Household, Household.id == other_home.id)), (2, 0, 0, 1))
    finally:
        al.insert = real

    print("\n=== List reads: one row per person and route, no household (B-635) ===")
    async with Session() as s:
        check("none yet", await count(s, ListAccess), 0)
        reads_before = await count(s, HouseholdAccess)
    codes = [(await c.get("/api/core/households", headers=bearer(adviser))).status_code for _ in range(3)]
    async with Session() as s:
        rows = (await s.execute(select(ListAccess))).scalars().all()
        check("the client list three times inside ten minutes is one list read", (codes, [(x.firm_id, x.actor_user_id, x.actor_role, x.surface, x.what) for x in rows]),
              ([200] * 3, [(firm.id, adviser.id, "adviser", "route", "GET /api/core/households")]))
        check("a list read holds no household, and adds no row per household",
              ("household_id" in {col.name for col in ListAccess.__table__.columns}, await count(s, HouseholdAccess) - reads_before), (False, 0))
        check("a list read's columns are ids and fixed words", {col.name for col in ListAccess.__table__.columns},
              {"id", "created_at", "updated_at", "firm_id", "occurred_at", "actor_user_id", "actor_role", "surface", "what"})
    await c.get("/api/core/households", headers=bearer(comp))
    await c.get("/api/advisers/my-day", headers=bearer(adviser))
    async with Session() as s:
        ex = ToolExecutors(s, adviser.id, adviser.role, firm.id)
        await ex.execute("search_households", {"query": "Rao"})
        await ex.execute("search_households", {"query": "Iyer"})
        await ex.execute("read_my_day", {})
        await s.commit()
        rows = (await s.execute(select(ListAccess).order_by(ListAccess.occurred_at))).scalars().all()
        check("another person, the cockpit, a search and the cockpit's tool are each one row; a second search inside ten minutes adds none",
              [(x.actor_role, x.surface, x.what) for x in rows][1:],
              [("compliance", "route", "GET /api/core/households"), ("adviser", "route", "GET /api/advisers/my-day"),
               ("adviser", "tool", "search_households"), ("adviser", "tool", "read_my_day")])
        check("what was searched for is not kept", [x.what for x in rows if "Rao" in x.what or "Iyer" in x.what], [])
        await al.note_list(s, firm_id=firm.id, user_id=client.id, role=client.role, surface="route", what="GET /api/core/households")
        await al.note_list(s, firm_id=firm.id, user_id=ops.id, role=ops.role, surface="route", what="GET /api/reviews")
        await al.note_list(s, firm_id=firm.id, user_id=ops.id, role=ops.role, surface="tool", what="GET /api/core/households")
        await s.commit()
        check("a client, and a list the log does not name, are not rows", await count(s, ListAccess), 5)
        old = rows[0]
        old.occurred_at = utcnow() - timedelta(minutes=11)      # the test's own clock; the application never edits a row
        await s.commit()
    await c.get("/api/core/households", headers=bearer(adviser))
    async with Session() as s:
        check("the same list after ten minutes is a row of its own", await count(s, ListAccess, ListAccess.actor_user_id == adviser.id,
              ListAccess.what == "GET /api/core/households"), 2)
        registered = {f"{m} {r.path}" for r in api.routes for m in (getattr(r, "methods", None) or [])}
        check("every list route named is a route of the application, and every list tool a tool",
              ([w for w in al.LIST_READS["route"] if w not in registered], [w for w in al.LIST_READS["tool"] if w not in TOOLS]), ([], []))
        f = await s.get(Firm, firm.id)
        got = await al.view(s, f, role=R.COMPLIANCE)
        check("the log shows list reads beside household reads: how many, by how many people, and no household on a row",
              (got["lists"]["total"], got["lists"]["people"], got["lists"]["rows"][0]["list"], sorted(got["lists"]["rows"][0])),
              (6, 2, "Client list", ["at", "at_said", "list", "name", "role", "surface", "surface_label", "user_id", "what"]))
        one = await al.view(s, f, role=R.COMPLIANCE, household_id=str(rao.id))
        check("asked who opened one household, list reads are left out and say so: a list read names no household",
              (one["lists"]["shown"], one["lists"]["rows"], "list read" in al.said(one)), (False, [], False))
        check("the log still names what is not recorded, and is never called complete",
              (got["complete"], [w for w in ("belongs to no single household", "other than the client list", "Which households a list",
                                              "through a person") if not any(w in n["what"] for n in al.NOT_LOGGED)]), (False, []))
        far = await al.view(s, await s.get(Firm, other.id), role=R.COMPLIANCE)
        check("another firm reads none of these", (far["lists"]["total"], far["reads"]["total"]), (0, 0))

    print("\n=== The lockout figures on the page, and the firm's stated period (B-636) ===")
    from app.core import foundation

    admin = people[R.ADMIN]
    check("the stated period and its source are compliance's, in the firm's words, and none is assumed",
          ([(rulebook.SETTINGS[k][1], rulebook.SETTINGS[k][2]) for k in al.RETENTION_KEYS], [foundation.DEFAULTS[k] for k in al.RETENTION_KEYS]),
          ([("text", R.COMPLIANCE)] * 2, ["", ""]))
    tables = (AuditEvent, HouseholdAccess, ListAccess, FileAccess, EntitlementViolation)
    async with Session() as s:
        s.add(HouseholdAccess(firm_id=firm.id, occurred_at=utcnow() - timedelta(days=3650), actor_user_id=adviser.id, actor_role="adviser",
                              household_id=rao.id, surface="route", what="a read ten years old"))
        await s.commit()
        f, c_user, a_user = await s.get(Firm, firm.id), await s.get(User, comp.id), await s.get(User, admin.id)
        check("with nothing stated it reads not assessed, and says nothing is removed",
              (al.retention(f)["state"], al.retention(f)["period"], al.retention(f)["removes_records"], al.retention(f)["enforced"]),
              ("not_assessed", None, False, False))
        await refused("a period is not stated without its source", rulebook.set_setting(
            s, f, actor=c_user, key="access_log_retention", value="Eight years from the entry", reason="Records policy"), "source", "suggest no period")
        await refused("the administrator does not state it", rulebook.set_setting(
            s, f, actor=a_user, key="access_log_retention_source", value="Records policy 2026, section 7", reason="Records policy"), "compliance")
        await refused("it needs a reason", rulebook.set_setting(
            s, f, actor=c_user, key="access_log_retention_source", value="Records policy 2026, section 7", reason=" "), "reason")
        before = [await count(s, m) for m in tables]
        events = await count(s, AuditEvent, AuditEvent.event_type == "foundation.setting_set")
        preview = dict(await ToolExecutors(s, comp.id, comp.role, firm.id)._control_preview(
            {"key": "access_log_retention_source", "value": "Records policy 2026, section 7", "reason": "Counsel's note of 3 Dec"}))
        check("the Confirm card says what it does as a figure, not a sentence: removes nothing",
              (preview["Effect"], preview["Becomes"], preview["Reason"]),
              ("Removes nothing · no record is deleted · enforced by nothing", "Records policy 2026, section 7", "Counsel's note of 3 Dec"))
        await rulebook.set_setting(s, f, actor=c_user, key="access_log_retention_source", value="Records policy 2026, section 7", reason="Counsel's note of 3 Dec")
        check("a source alone states no period", al.retention(f)["state"], "not_assessed")
        await rulebook.set_setting(s, f, actor=c_user, key="access_log_retention", value="Eight years from the entry", reason="Counsel's note of 3 Dec")
        await s.commit()
        got = al.retention(f)
        check("stated: the log shows the firm's period and its source, as the firm's statement",
              (got["state"], got["period"], got["source"], got["label"], got["removes_records"], got["enforced"]),
              ("stated", "Eight years from the entry", "Records policy 2026, section 7", "Firm's stated period: Eight years from the entry", False, False))
        check("each statement is on the audit log with its reason", await count(s, AuditEvent, AuditEvent.event_type == "foundation.setting_set") - events, 2)
        after = [await count(s, m) for m in tables]
        check("stating it removed nothing: every table holds what it held, and two audit entries more", [a - b for a, b in zip(after, before)], [2, 0, 0, 0, 0])
        check("the read ten years old is still there", await count(s, HouseholdAccess, HouseholdAccess.what == "a read ten years old"), 1)
        view = await al.view(s, f, role=R.COMPLIANCE, days=365)
        told = al.said(view)
        check("the reading says whose period it is and that it removes nothing; it is still not complete",
              (view["retention"]["state"], "the firm's statement" in told, "removes nothing" in told, "not assessed" in told, view["complete"]),
              ("stated", True, True, False, False))
        await refused("the source is not cleared from under a period that stands", rulebook.set_setting(
            s, f, actor=c_user, key="access_log_retention_source", value="", reason="Tidy"), "clear access_log_retention first")
        check("a whole-form save puts the source on before the period, and takes the period off before the source",
              (list(rulebook.changed_settings(await s.get(Firm, other.id), {"access_log_retention": "Five years", "access_log_retention_source": "Policy"})),
               list(rulebook.changed_settings(f, {"access_log_retention_source": "", "access_log_retention": ""}))),
              (["access_log_retention_source", "access_log_retention"], ["access_log_retention", "access_log_retention_source"]))
    r = await c.put("/api/admin/foundation", headers=bearer(comp), json={"policy": {"access_log_retention_source": "", "access_log_retention": ""}, "reason": "Counsel withdrew the note"})
    async with Session() as s:
        f = await s.get(Firm, firm.id)
        check("compliance clears both from the Agent controls page with a reason, and it reads not assessed again",
              (r.status_code, al.retention(f)["state"], [await count(s, m) for m in tables][1:]), (200, "not_assessed", after[1:]))
    r1 = await c.put("/api/admin/foundation", headers=bearer(comp), json={"policy": {"signin_lockout_failures": 9}, "reason": "Policy"})
    r2 = await c.put("/api/admin/foundation", headers=bearer(admin), json={"policy": {"signin_lockout_failures": 4}, "reason": ""})
    r3 = await c.put("/api/admin/foundation", headers=bearer(admin), json={"policy": {"signin_lockout_failures": 4, "signin_lockout_minutes": 20}, "reason": "Access policy, section 4, revised"})
    r4 = await c.put("/api/admin/foundation", headers=bearer(admin), json={"policy": {"access_log_retention_source": "Policy"}, "reason": "Policy"})
    async with Session() as s:
        f = await s.get(Firm, firm.id)
        rows = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "foundation.setting_set", AuditEvent.actor_id == admin.id).order_by(AuditEvent.created_at.desc()).limit(2))).scalars().all()
        check("the page's save is the tool's own path: compliance is refused the lockout line, a reason is needed, the administrator sets both",
              ([r1.status_code, r2.status_code, r3.status_code], al.lockout(f)["label"],
               sorted((x.detail["key"], x.detail["after"], x.detail["reason"], x.actor_id) for x in rows)),
              ([403, 422, 200], "4 failed sign-ins in 20 minutes",
               [("signin_lockout_failures", 4, "Access policy, section 4, revised", admin.id), ("signin_lockout_minutes", 20, "Access policy, section 4, revised", admin.id)]))
        check("and the administrator is refused the stated period there too", (r4.status_code, al.retention(f)["state"]), (403, "not_assessed"))
    front = ROOT / "frontend"
    page = (front / "app" / "(app)" / "admin" / "foundation" / "page.tsx").read_text(encoding="utf-8")
    card = (front / "app" / "workspace" / "components" / "artifacts" / "AccessLogCard.tsx").read_text(encoding="utf-8")
    check("the Agent controls page lists the two lockout figures and the stated period, each locked to its owner, with a removes-nothing chip",
          [w for w in ('set("signin_lockout_failures"', 'set("signin_lockout_minutes"', 'lock("signin_lockout_failures")', 'lock("signin_lockout_minutes")',
                       'set("access_log_retention"', 'set("access_log_retention_source"', 'lock("access_log_retention")', "foundation-lockout-failures",
                       "foundation-lockout-minutes", "foundation-retention", "foundation-retention-removes-nothing", "foundation-reason") if w not in page], [])
    check("the card shows the stated period, its source, list reads, and that nothing is removed",
          [w for w in ("access-retention", "access-retention-source", "access-retention-removes-nothing", "access-lists", "access-count-lists",
                       "access-lists-no-household") if w not in card], [])
    check("still no sentence on the card", re.findall(r">[^<>{}]{90,}<", card), [])
    description = TOOLS["set_agent_control"].description
    check("the tool names both keys, suggests no period and says stating it removes nothing",
          [w for w in ("access_log_retention_source", "access_log_retention ", "never suggest a period", "removes nothing") if w not in description], [])
    check("no module removes a row of the log", [n for n in ("aurea_core/access_log.py", "aurea_core/rulebook.py", "core/access_note.py")
                                                 if re.findall(r"\bdelete\(|\.delete\(", (APP / n).read_text(encoding="utf-8"))], [])


async def count(s, model, *where) -> int:
    return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def main() -> int:
    wiring_checks()
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)

        async def own_db():
            async with Session() as s:
                try:
                    yield s
                    await s.commit()
                except Exception:
                    await s.rollback()
                    raise
        api.dependency_overrides[get_db] = own_db

        def http() -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://astra.test")

        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="Neem Advisers", slug="neem", base_currency="INR", jurisdiction="IN", settings={})
            other = Firm(id=uuid.uuid4(), name="Peepal", slug="peepal", base_currency="INR", jurisdiction="IN", settings={})
            s.add_all([firm, other])
            await s.flush()
            hashed = hash_password(RIGHT)

            def person(name: str, role: R, f: Firm = firm, active: bool = True) -> User:
                u = User(id=uuid.uuid4(), firm_id=f.id, email=f"{name.split()[0].lower()}@{f.slug}.test", full_name=name, role=role,
                         hashed_password=hashed, is_active=active)
                s.add(u)
                return u
            people = {r: person(f"{r.value.title().replace('_', '')} Person", r) for r in R if r != R.SUPERADMIN}
            gone = person("Gone Leaver", R.ADVISER, active=False)
            second = person("Second Adviser", R.PARAPLANNER)
            abroad = person("Una Compliance", R.COMPLIANCE, other)
            homes = {n: Household(id=uuid.uuid4(), firm_id=firm.id, name=n) for n in ("Rao family", "Iyer family")}
            theirs = Household(id=uuid.uuid4(), firm_id=other.id, name="Menon family")
            s.add_all([*homes.values(), theirs])
            await s.commit()
        adviser, comp, admin, ops, client, branch = (people[r] for r in (R.ADVISER, R.COMPLIANCE, R.ADMIN, R.OPERATIONS, R.CLIENT, R.BRANCH_LEADER))
        rao, iyer = homes["Rao family"], homes["Iyer family"]
        bearer = lambda u: {"Authorization": f"Bearer {create_access_token(u)}"}  # noqa: E731

        async def sign_in(c, user: User, password: str):
            return await c.post("/api/auth/login-json", json={"email": user.email, "password": password})

        async def events(kind: str, user: User | None = None) -> int:
            async with Session() as s:
                where = [AuditEvent.event_type == kind] + ([AuditEvent.actor_id == user.id] if user else [])
                return await count(s, AuditEvent, *where)

        async with http() as c:
            print("\n=== Failed sign-ins, with no lockout line set ===")
            before = await events(al.SIGNIN_FAILED)
            codes = [(await sign_in(c, adviser, WRONG)).status_code for _ in range(5)]
            check("five wrong passwords are five refusals", codes, [401] * 5)
            check("and five rows on the audit log", await events(al.SIGNIN_FAILED, adviser) - before, 5)
            check("nothing locks: no line was stated, so none is assumed", (await events(al.SIGNIN_LOCKED), (await sign_in(c, adviser, RIGHT)).status_code), (0, 200))
            async with Session() as s:
                check("the log says the line is not set", al.lockout(await s.get(Firm, firm.id))["state"], "not_set")
                rows = (await s.execute(select(AuditEvent))).scalars().all()
                check("a failed sign-in records the reason and nothing typed", {json.dumps(r.detail) for r in rows if r.event_type == al.SIGNIN_FAILED}, {'{"reason": "password"}'})
                check("no password is anywhere on the audit log", [r.event_type for r in rows if WRONG in json.dumps([r.detail, r.subject, r.actor_email]) or RIGHT in json.dumps([r.detail, r.subject, r.actor_email])], [])
            total = await events(al.SIGNIN_FAILED)
            r = await c.post("/api/auth/login-json", json={"email": "nobody@nowhere.test", "password": WRONG})
            async with Session() as s:
                check("an address no account has is refused the same way and not recorded",
                      (r.status_code, r.json()["detail"], await events(al.SIGNIN_FAILED) - total,
                       await count(s, AuditEvent, AuditEvent.actor_email.like("%nowhere%"))), (401, "Incorrect email or password", 0, 0))
            r = await sign_in(c, gone, RIGHT)
            check("a deactivated account is refused and recorded as that", (r.status_code, await events(al.SIGNIN_REFUSED, gone)), (401, 1))

            print("\n=== The lockout line is the administrator's, with a reason ===")
            async with Session() as s:
                f = await s.get(Firm, firm.id)
                await refused("compliance does not set it", rulebook.set_setting(s, f, actor=await s.get(User, comp.id), key="signin_lockout_failures", value=3, reason="Policy"), "administrator")
                await refused("it needs a reason", rulebook.set_setting(s, f, actor=await s.get(User, admin.id), key="signin_lockout_failures", value=3, reason=""), "reason")
                await rulebook.set_setting(s, f, actor=await s.get(User, admin.id), key="signin_lockout_failures", value=3, reason="The firm's access policy, section 4")
                check("one figure alone locks nothing", al.lockout(f)["state"], "not_set")
                await rulebook.set_setting(s, f, actor=await s.get(User, admin.id), key="signin_lockout_minutes", value=15, reason="The firm's access policy, section 4")
                await s.commit()
                check("both set: the line is the firm's", (al.lockout(f)["state"], al.lockout(f)["failures"], al.lockout(f)["minutes"]), ("set", 3, 15))
                check("each change is on the audit log with its reason",
                      await count(s, AuditEvent, AuditEvent.event_type == "foundation.setting_set"), 2)

            print("\n=== A lockout ===")
            check("a success before the line was set clears the earlier failures", (await sign_in(c, adviser, RIGHT)).status_code, 200)
            codes = [(await sign_in(c, adviser, WRONG)).status_code for _ in range(3)]
            check("the third failure reaches the line", (codes, await events(al.SIGNIN_LOCKED, adviser)), ([401] * 3, 1))
            r = await sign_in(c, adviser, RIGHT)
            check("the right password is now refused, and says why", (r.status_code, r.json()["detail"]), (401, al.LOCKED_SAID))
            check("that is recorded as refused, not as another failure",
                  (await events(al.SIGNIN_REFUSED, adviser), await events(al.SIGNIN_FAILED, adviser)), (1, 8))
            await sign_in(c, adviser, WRONG)
            check("an attempt while locked does not extend the lock or lock again",
                  (await events(al.SIGNIN_FAILED, adviser), await events(al.SIGNIN_LOCKED, adviser)), (8, 1))
            async with Session() as s:
                f, u = await s.get(Firm, firm.id), await s.get(User, adviser.id)
                now = utcnow()
                state = await al.signin_state(s, f, u, now)
                check("locked now, until the failures age out", (state["locked"], state["failures"], state["until"] is not None and state["until"] > now), (True, 3, True))
                check("and not after the firm's minutes", (await al.signin_state(s, f, u, now + timedelta(minutes=16)))["locked"], False)
                tasks = (await s.execute(select(Task).where(Task.source == al.TASK_SOURCE))).scalars().all()
                check("compliance gets one task for the day", ([t.assigned_to for t in tasks], ["locked out" in t.title for t in tasks]), ([comp.id], [True]))
                check("the task names nobody and carries no address", [t.title for t in tasks if adviser.email in f"{t.title} {t.detail}" or adviser.full_name in f"{t.title} {t.detail}"], [])
            for _ in range(3):
                await sign_in(c, second, WRONG)
            async with Session() as s:
                check("a second lockout the same day raises no second task",
                      (await events(al.SIGNIN_LOCKED), await count(s, Task, Task.source == al.TASK_SOURCE)), (2, 1))
            for _ in range(2):
                await sign_in(c, ops, WRONG)
            check("a success between failures starts the count again", (await sign_in(c, ops, RIGHT)).status_code, 200)
            for _ in range(2):
                await sign_in(c, ops, WRONG)
            check("so two more do not lock", ((await sign_in(c, ops, RIGHT)).status_code, await events(al.SIGNIN_LOCKED, ops)), (200, 0))
            check("another firm's account is untouched by this firm's line", [(await sign_in(c, abroad, WRONG)).status_code for _ in range(4)] + [(await sign_in(c, abroad, RIGHT)).status_code], [401] * 4 + [200])

            print("\n=== Who opened which household ===")
            async with Session() as s:
                check("nothing recorded yet", await count(s, HouseholdAccess), 0)
            r = await c.get(f"/api/reviews/households/{rao.id}", headers=bearer(adviser))
            async with Session() as s:
                rows = (await s.execute(select(HouseholdAccess))).scalars().all()
                check("a route that names a household answers and is one row", (r.status_code, len(rows)), (200, 1))
                row = rows[0]
                check("it says who, their role, which household and the route's own pattern",
                      (row.firm_id, row.actor_user_id, row.actor_role, row.household_id, row.surface, row.what),
                      (firm.id, adviser.id, "adviser", rao.id, "route", REVIEWS))
                check("the address asked for is not kept, only the pattern", str(rao.id) in row.what, False)
            await c.get(f"/api/reviews/households/{rao.id}", headers=bearer(adviser))
            await c.get(f"/api/account-features?household={rao.id}", headers=bearer(adviser))
            async with Session() as s:
                check("the same person opening it again inside ten minutes adds none", await count(s, HouseholdAccess), 1)
            await c.get(f"/api/account-features?household={iyer.id}", headers=bearer(adviser))
            await c.get(f"/api/reviews/households/{rao.id}", headers=bearer(comp))
            async with Session() as s:
                rows = (await s.execute(select(HouseholdAccess).order_by(HouseholdAccess.occurred_at))).scalars().all()
                check("another household, and another person, are rows of their own",
                      [(x.actor_role, x.household_id, x.what) for x in rows[1:]],
                      [("adviser", iyer.id, "GET /api/account-features"), ("compliance", rao.id, REVIEWS)])
            async with Session() as s:
                result = await ToolExecutors(s, ops.id, ops.role, firm.id).execute("read_client_reviews", {"household_id": str(iyer.id)})
                await s.commit()
                row = (await s.execute(select(HouseholdAccess).where(HouseholdAccess.actor_user_id == ops.id))).scalars().one()
                check("a conversation tool given the household's id is a read too, by its key",
                      (result["household"], row.surface, row.what, row.household_id), ("Iyer family", "tool", "read_client_reviews", iyer.id))
                await ToolExecutors(s, ops.id, ops.role, firm.id).execute("read_client_reviews", {})
                await s.commit()
                check("a tool that names no household records none", await count(s, HouseholdAccess, HouseholdAccess.actor_user_id == ops.id), 1)
                await al.note_read(s, firm_id=firm.id, user_id=client.id, role=client.role, household_id=rao.id, surface="route", what="x")
                await al.note_read(s, firm_id=firm.id, user_id=branch.id, role=branch.role, household_id=uuid.uuid4(), surface="route", what="x")
                await al.note_read(s, firm_id=firm.id, user_id=branch.id, role=branch.role, household_id="Rao family", surface="route", what="x")
                await s.commit()
                check("a client's own reading, an id that is no household and a name are not rows", await count(s, HouseholdAccess), 4)
            r = await c.get("/api/reviews", headers=bearer(adviser))
            async with Session() as s:
                check("a list the log does not name is not recorded at all, and the log says so",
                      (r.status_code, await count(s, HouseholdAccess), await count(s, ListAccess),
                       any("other than the client list" in n["what"] for n in al.NOT_LOGGED)), (200, 4, 0, True))

            print("\n=== Refusals are entitlement events ===")
            async with Session() as s:
                check("none yet", await count(s, EntitlementViolation), 0)
            r = await c.get(f"/api/reviews/households/{theirs.id}", headers=bearer(adviser))
            async with Session() as s:
                rows = (await s.execute(select(EntitlementViolation))).scalars().all()
                check("a household of another firm is refused and recorded in the asker's firm",
                      (r.status_code, [(x.firm_id, x.actor_user_id, x.actor_role, x.violation_type, x.subject_key, x.blocked) for x in rows]),
                      (404, [(firm.id, adviser.id, "adviser", al.FIRM_SCOPE, REVIEWS, True)]))
                check("the other firm's household is named nowhere on the row", str(theirs.id) in json.dumps([rows[0].subject_key, rows[0].detail]), False)
                check("and it is no read", await count(s, HouseholdAccess, HouseholdAccess.household_id == theirs.id), 0)
                tasks = (await s.execute(select(Task).where(Task.source == al.TASK_SOURCE, Task.title.like("%outside the firm%")))).scalars().all()
                check("compliance gets one task for the day", [t.assigned_to for t in tasks], [comp.id])
            async with Session() as s:
                await refused("the same through a tool is refused", ToolExecutors(s, adviser.id, adviser.role, firm.id).execute(
                    "read_client_reviews", {"household_id": str(theirs.id)}), "not found")
                await s.commit()
                rows = (await s.execute(select(EntitlementViolation).order_by(EntitlementViolation.occurred_at))).scalars().all()
                check("and recorded by the tool's key, with no second task", ([(x.violation_type, x.subject_key) for x in rows][1:],
                      await count(s, Task, Task.source == al.TASK_SOURCE)), ([(al.FIRM_SCOPE, "read_client_reviews")], 2))
            r = await c.get(f"/api/reviews/households/{uuid.uuid4()}", headers=bearer(adviser))
            async with Session() as s:
                check("an id that is no household anywhere is a plain not-found, not a refusal", (r.status_code, await count(s, EntitlementViolation)), (404, 2))
            codes = [(await c.get("/api/access-log", headers=bearer(u))).status_code for u in (adviser, branch, ops, client)]
            async with Session() as s:
                rows = (await s.execute(select(EntitlementViolation).where(EntitlementViolation.violation_type == al.ROUTE_FORBIDDEN)
                                        .order_by(EntitlementViolation.occurred_at))).scalars().all()
                check("an adviser, a branch leader, operations and a client are refused the log's own route", codes, [403] * 4)
                check("and each refusal is an entitlement event by the route's pattern",
                      [(x.actor_role, x.subject_key) for x in rows], [(u.role.value, "GET /api/access-log") for u in (adviser, branch, ops, client)])
            r = await c.get("/api/access-log")
            async with Session() as s:
                check("a request with no sign-in is refused and is nobody's event", (r.status_code, await count(s, EntitlementViolation)), (401, 6))

            print("\n=== Writing the log never fails what it records ===")
            real_insert, real_event = al.insert, al._signin_event

            def broken(*a, **k):
                raise RuntimeError("the log table is unavailable")
            al.insert = broken
            try:
                r = await c.get(f"/api/reviews/households/{iyer.id}", headers=bearer(comp))
                async with Session() as s:
                    check("a read whose log write fails still answers", (r.status_code, r.json()["household"], await count(s, HouseholdAccess)), (200, "Iyer family", 4))
                async with Session() as s:
                    s.add(Task(firm_id=firm.id, title="A change made in the same request", source="test"))
                    await al.note_read(s, firm_id=firm.id, user_id=comp.id, role=comp.role, household_id=iyer.id, surface="route", what="x")
                    await s.commit()
                    check("and what the request itself wrote is kept", await count(s, Task, Task.source == "test"), 1)
            finally:
                al.insert = real_insert
            al._signin_event = broken
            try:
                r = await sign_in(c, branch, WRONG)
                check("a sign-in whose log write fails is still refused as before", (r.status_code, r.json()["detail"]), (401, "Incorrect email or password"))
                check("and a good one still signs in", (await sign_in(c, branch, RIGHT)).status_code, 200)
            finally:
                al._signin_event = real_event
            real_refusal = al.note_refusal

            async def raising(*a, **k):
                raise RuntimeError("the log table is unavailable")
            al.note_refusal = raising
            try:
                check("a refusal whose log write fails is still the same refusal", (await c.get("/api/access-log", headers=bearer(adviser))).status_code, 403)
            finally:
                al.note_refusal = real_refusal

            print("\n=== Reading the log ===")
            async with Session() as s:
                f = await s.get(Firm, firm.id)
                before = [await count(s, m) for m in (AuditEvent, HouseholdAccess, EntitlementViolation, Task, LedgerEntry)]
                got = await al.view(s, f, role=R.COMPLIANCE)
                check("sign-ins counted in the window", (got["signins"]["failed"], got["signins"]["locked_out"], got["signins"]["refused"]),
                      (await count(s, AuditEvent, AuditEvent.firm_id == firm.id, AuditEvent.event_type == al.SIGNIN_FAILED), 2, 3))
                check("who is locked now", sorted(p["name"] for p in got["signins"]["locked_now"]), ["Adviser Person", "Second Adviser"])
                check("reads: how many, by how many people, across how many households",
                      (got["reads"]["total"], got["reads"]["people"], got["reads"]["households"]), (4, 3, 2))
                top = got["reads"]["rows"][-1]
                check("a read row names the person and the household for its reader", (top["name"], top["household"], top["surface_label"], top["what"]),
                      ("Adviser Person", "Rao family", "Page or route", REVIEWS))
                check("refusals by kind", ({k["kind"]: k["count"] for k in got["refusals"]["by_kind"]}, got["refusals"]["firm_scope"], got["refusals"]["role_refusals"]),
                      ({al.FIRM_SCOPE: 2, al.ROUTE_FORBIDDEN: 4}, 2, 4))
                check("a refusal row carries no free text", sorted(got["refusals"]["rows"][0]), ["at", "at_said", "kind", "kind_label", "name", "role", "subject", "user_id"])
                check("it says it is not complete, and that retention is not assessed",
                      (got["complete"], got["retention"]["state"], len(got["not_logged"]) >= 10, "not complete" in got["note"]), (False, "not_assessed", True, True))
                check("the lockout line shown is the firm's", got["lockout"]["label"], "3 failed sign-ins in 15 minutes")
                check("times are on the firm's clock", got["reads"]["rows"][0]["at"].endswith("+05:30"), True)
                one = await al.view(s, f, role=R.ADMIN, household_id=str(iyer.id))
                check("an administrator reads it; one household's readers", (one["reads"]["household"]["name"], one["reads"]["total"],
                      sorted(x["name"] for x in one["reads"]["rows"])), ("Iyer family", 2, ["Adviser Person", "Operations Person"]))
                for role in (R.ADVISER, R.PARAPLANNER, R.PORTFOLIO_TEAM, R.RESEARCH_CIO, R.OPERATIONS, R.BRANCH_LEADER, R.CLIENT):
                    await refused(f"{role.value} does not read it", al.view(s, f, role=role), "compliance and the administrator")
                await refused("a household of another firm is not on file here", al.view(s, f, role=R.COMPLIANCE, household_id=str(theirs.id)), "not on file here")
                await refused("the window has limits", al.view(s, f, role=R.COMPLIANCE, days=9999), "between 1 and 365")
                far = await al.view(s, await s.get(Firm, other.id), role=R.COMPLIANCE)
                check("another firm sees only its own: its four failed sign-ins, none of this firm's reads or refusals",
                      (far["signins"]["failed"], far["reads"]["total"], far["refusals"]["total"], far["lockout"]["state"]), (4, 0, 0, "not_set"))
                tool = await ToolExecutors(s, comp.id, comp.role, firm.id).execute("read_access_log", {"household_id": str(rao.id), "days": 7})
                check("the tool reads the same, and says what is not recorded",
                      (tool["reads"]["total"], tool["window_days"], "Not recorded:" in tool["message"], "not complete" in tool["message"],
                       "not assessed" in tool["message"]), (2, 7, True, True, True))
                await refused("an adviser's tool call is refused by the module too",
                              ToolExecutors(s, adviser.id, adviser.role, firm.id).execute("read_access_log", {}), "compliance and the administrator")
                await s.commit()
                check("reading it writes nothing, and asking who opened a household is not itself an opening",
                      [await count(s, m) for m in (AuditEvent, HouseholdAccess, EntitlementViolation, Task, LedgerEntry)], before)
            r = await c.get(f"/api/access-log?opened={rao.id}&days=7", headers=bearer(comp))
            ra = await c.get("/api/access-log", headers=bearer(admin))
            async with Session() as s:
                check("the page's route answers compliance and the administrator, and records no read of its own",
                      (r.status_code, r.json()["reads"]["total"], ra.status_code, await count(s, HouseholdAccess)), (200, 2, 200, 4))
            check("a bad window is a plain refusal", (await c.get("/api/access-log?days=0", headers=bearer(comp))).status_code, 400)

            await records_lists_and_one_write(c, Session, firm, other, people, rao, iyer, theirs, bearer)

            print("\n=== The AI register's count stays the conversation's ===")
            async with Session() as s:
                f = await s.get(Firm, firm.id)
                s.add(EntitlementViolation(firm_id=firm.id, occurred_at=utcnow(), actor_user_id=adviser.id, actor_role="adviser",
                                           violation_type="tool_role_forbidden", subject_key="record_incident", detail="x", blocked=True))
                await s.flush()
                measures = (await ai_register.register(s, f))["measures"]["violations"]
                check("a page route refused is not counted as an AI use's violation", (measures["total"], measures["in_window"], measures["by_type"]),
                      (1, 1, {"tool_role_forbidden": 1}))
                await s.rollback()
        check("a token that is not signed by us names nobody", access_note._claims("not.a.token"), None)
    finally:
        api.dependency_overrides.pop(get_db, None)
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
