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
from app.models.access_log import HouseholdAccess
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
                check("a list of households is not recorded, and the log says so", (r.status_code, await count(s, HouseholdAccess),
                      any("list of households" in n["what"] for n in al.NOT_LOGGED)), (200, 4, True))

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
