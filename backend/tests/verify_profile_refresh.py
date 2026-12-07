"""Prove the risk profile refresh cycle (B-563).

Covers: with no cycle recorded nothing is due and no task is raised, however old the answers; only compliance of an Indian
firm records one, with its document and reason, behind a Confirm card that writes nothing, on the audit log; the date is
calendar months from the day answered; a profile in force is a person's own answers or the household's, past its date, due
soon or current, a mandate with none reads not taken and a client who has left is not listed; the household's adviser gets one
task per set of answers; new answers move the date; a profile past its date holds no decision and changes no mandate; the
advice sample audit reads a profile that was past its date when advised; and the demonstration backfill records it once.

Runs against a throwaway SQLite database.

    python -m tests.verify_profile_refresh
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import advice_practice, firm_time, india_reminders, risk_profile
from app.aurea_core import profile_refresh as R
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.advice_file import AdviceRecommendation
from app.models.engagement import Task
from app.models.enums import UserRole
from app.models.graph import Household, Mandate, Person
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm
from seed import india_risk_refresh

PASS, FAIL = [], []
ANSWERS = {q["key"]: q["options"][1] for q in risk_profile.questions()}


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (ExecutorError, R.RefreshError) as e:
        ok = contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:100]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def count(s, model, *where) -> int:
    return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def main() -> int:
    print("\n=== Calendar months ===")
    check("twelve months on", R.due_day(date(2025, 12, 7), 12), date(2026, 12, 7))
    check("a day the month does not have is its last", R.due_day(date(2025, 8, 31), 6), date(2026, 2, 28))
    check("across a year end", R.due_day(date(2025, 11, 15), 3), date(2026, 2, 15))

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="IN", slug="in", base_currency="INR", jurisdiction="IN",
                        settings={"licences": ["investment_adviser"], "timezone": "Asia/Kolkata"})
            nz = Firm(id=uuid.uuid4(), name="NZ", slug="nz", base_currency="NZD", jurisdiction="NZ", settings={})
            s.add_all([firm, nz])
            await s.flush()
            today = firm_time.today(firm)
            users = {r: User(id=uuid.uuid4(), firm_id=firm.id, email=f"{r.value}@in", full_name=r.value.title(), role=r,
                             hashed_password="x") for r in (UserRole.ADVISER, UserRole.COMPLIANCE, UserRole.ADMIN)}
            s.add_all(users.values())
            homes = {n: Household(id=uuid.uuid4(), firm_id=firm.id, name=n) for n in ("Rao", "Iyer", "Nair", "Das", "Gone")}
            homes["Gone"].left_on = today - timedelta(days=5)
            s.add_all(homes.values())
            await s.flush()
            people = {}
            for n, h in homes.items():
                people[n] = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=f"Asha {n}")
                s.add(people[n])
            await s.flush()
            mandates = {n: Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name=f"{n} mandate", mandate_type="advisory",
                                   suitability={"risk_profile": "balanced"}) for n, p in people.items()}
            s.add_all(mandates.values())
            await s.flush()

            async def answered(name: str, days_ago: int, own: bool = False):
                row = await risk_profile.submit(s, homes[name].id, ANSWERS, firm_id=firm.id, by="adviser@in", role="adviser",
                                                subject_id=people[name].id if own else None)
                row.completed_at = datetime.now(timezone.utc) - timedelta(days=days_ago)
                await s.flush()
                return row

            await answered("Rao", 500, own=True)       # past a 12-month cycle, asked for themselves
            await answered("Iyer", 350)                # due soon
            await answered("Nair", 30)                 # current
            await answered("Gone", 900)                # a client who has left
            # Das has a mandate and no questionnaire.

            def ex(role: UserRole, of: Firm = firm) -> ToolExecutors:
                return ToolExecutors(s, users[role].id, role, of.id)

            print("\n=== No cycle recorded: nothing is assessed ===")
            v = await R.view(s, firm)
            states = {p["household"]: p["state"] for p in v["profiles"]}
            check("no cycle and no default", v["cycle"], None)
            check("answers of any age are not assessed; none on file is not taken", states,
                  {"Rao": "not_assessed", "Iyer": "not_assessed", "Nair": "not_assessed", "Das": "not_taken"})
            check("no date is given", {p["due_on"] for p in v["profiles"]}, {None})
            reminders = await india_reminders.view(s, firm)
            check("no refresh reminder", [r for r in reminders["reminders"] if r["kind"] == R.KIND], [])
            read = await ex(UserRole.ADVISER).read_risk_profiles({})
            check("the conversation says not assessed", "not assessed" in read["message"], True)

            print("\n=== Who records the cycle, and what is refused ===")
            tool = TOOLS["set_risk_profile_refresh"]
            check("it stops for a Confirm card", tool.change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
            check("compliance's alone", tool.roles_required, {UserRole.COMPLIANCE})
            check("a client holds no such tool", "set_risk_profile_refresh" in tools_for_role(UserRole.CLIENT), False)
            good = {"months": 12, "source": "Risk profiling policy v2, clause 4", "reason": "Board adopted the policy"}
            for role in (UserRole.ADVISER, UserRole.ADMIN):
                await refused(f"{role.value} is refused the card", ex(role).preview_change("set_risk_profile_refresh", good), "compliance")
                await refused(f"{role.value} is refused the write", ex(role).set_risk_profile_refresh(good), "compliance")
            comp = ex(UserRole.COMPLIANCE)
            await refused("the document is named", comp.preview_change("set_risk_profile_refresh", {**good, "source": ""}), "document")
            await refused("a reason is given", comp.preview_change("set_risk_profile_refresh", {**good, "reason": ""}), "reason")
            for bad in (None, -1, 1.5, 121, "yearly"):
                await refused(f"{bad!r} is not a cycle", comp.preview_change("set_risk_profile_refresh", {**good, "months": bad}), "months")
            await refused("a firm outside India", _prepare(nz, good), "indian licence")
            await refused("nothing to clear", comp.preview_change("set_risk_profile_refresh", {**good, "months": 0}), "already")

            card = await comp.preview_change("set_risk_profile_refresh", good)
            rows = {r["label"]: r["value"] for r in card["rows"]}
            check("the card names the change", (rows["Refresh cycle"], rows["Stated in"]),
                  ("None recorded to Every 12 months", good["source"]))
            check("and writes nothing", (R.cycle(firm), await count(s, AuditEvent)), (None, 0))

            print("\n=== The cycle on file ===")
            done = await comp.set_risk_profile_refresh(good)
            held = R.cycle(firm)
            check("recorded with who and when", (held["months"], held["source"], held["recorded_by"], held["recorded_on"]),
                  (12, good["source"], "compliance@in", today.isoformat()))
            event = (await s.execute(select(AuditEvent))).scalars().one()
            check("on the audit log with the reason", (event.event_type, event.detail["reason"]),
                  ("risk_profile.refresh_cycle_set", good["reason"]))
            by = {p["household"]: p for p in done["refresh"]["profiles"]}
            check("past, due soon, current and not taken", {k: p["state"] for k, p in by.items()},
                  {"Rao": "overdue", "Iyer": "due_soon", "Nair": "current", "Das": "not_taken"})
            check("a client who has left is not listed", "Gone" in by, False)
            check("answers given for themselves are named", by["Rao"]["of"], "Asha Rao")
            answered_on = date.fromisoformat(by["Rao"]["answered_on"])
            check("twelve months from the day answered", by["Rao"]["due_on"], R.due_day(answered_on, 12).isoformat())
            check("the most pressing first", [p["household"] for p in done["refresh"]["profiles"]], ["Rao", "Iyer", "Nair", "Das"])
            one = await comp.read_risk_profiles({"household_id": str(homes["Iyer"].id)})
            check("one household reads its own", [p["household"] for p in one["refresh"]["profiles"]], ["Iyer"])
            await refused("the same again is nothing", comp.preview_change("set_risk_profile_refresh", good), "already")

            print("\n=== The adviser's task ===")
            from app.aurea_core import advisers
            await advisers.set_adviser(s, firm.id, homes["Rao"], users[UserRole.ADVISER], actor=users[UserRole.COMPLIANCE],
                                       reason="their client", was=None)
            await s.flush()
            suitability = {n: dict(m.suitability) for n, m in mandates.items()}
            await india_reminders.raise_due(s, firm)
            made = (await s.execute(select(Task).where(Task.source == india_reminders.SOURCE,
                                                       Task.title.like("%Risk profile answered%")))).scalars().all()
            check("one for the profile past its date and one due soon", sorted(t.subject_label for t in made), ["Iyer", "Rao"])
            rao = next(t for t in made if t.subject_label == "Rao")
            check("for the recorded adviser, due on the refresh date", (rao.assigned_to, rao.due_date.isoformat()),
                  (users[UserRole.ADVISER].id, by["Rao"]["due_on"]))
            check("none recorded: unassigned and says so",
                  next((t.assigned_to, "no adviser on record" in t.detail) for t in made if t.subject_label == "Iyer"), (None, True))
            check("it names the firm's source", good["source"] in rao.detail, True)
            await india_reminders.raise_due(s, firm)
            check("a second run raises none", await count(s, Task, Task.title.like("%Risk profile answered%")), 2)

            print("\n=== It blocks nothing and changes no record ===")
            check("no mandate changed", {n: m.suitability for n, m in mandates.items()}, suitability)
            ready = await risk_profile.prepare_decision(s, firm.id, mandates["Rao"].id, decision="keep", reason="Discussed")
            check("an adviser may still decide on a profile past its date", ready["mandate"].name, "Rao mandate")

            print("\n=== The sample audit reads it ===")

            def rec(basis, on):
                return AdviceRecommendation(id=uuid.uuid4(), firm_id=firm.id, household_id=homes["Rao"].id, recommended_on=on,
                                            risk_basis=basis, alternatives=[], category="investment", recommendation="x", facts="x",
                                            data_as_of=on, assumption_version="v", recorded_by="x", recorded_by_role="adviser")

            basis = {"status": "on_file", "answered_on": answered_on.isoformat(), "indicated": "balanced"}
            late = await advice_practice._checks(s, firm, rec(basis, today), {})
            early = await advice_practice._checks(s, firm, rec(basis, answered_on + timedelta(days=10)), {})
            check("past its date when advised, and within it", (late["risk_refresh"], early["risk_refresh"]),
                  ("past_refresh", "within_cycle"))
            none = await advice_practice._checks(s, firm, rec({"status": "not_on_file", "as_of": today.isoformat()}, today), {})
            check("no profile to read says nothing", "risk_refresh" in none, False)

            print("\n=== New answers move the date; a changed cycle raises no second task ===")
            await comp.set_risk_profile_refresh({**good, "months": 6, "reason": "Shorter cycle"})
            await india_reminders.raise_due(s, firm)
            check("the same answers keep their one task", await count(s, Task, Task.title.like("%Risk profile answered%")), 2)
            await answered("Rao", 0, own=True)
            check("new answers are current",
                  {p["household"]: p["state"] for p in (await R.view(s, firm))["profiles"]}["Rao"], "current")

            print("\n=== The demonstration backfill ===")
            check("a firm with a cycle is left", await india_risk_refresh.add(s, firm), 0)
            await comp.set_risk_profile_refresh({"months": 0, "reason": "Policy withdrawn"})
            check("0 records none", (R.cycle(firm), (await R.view(s, firm))["counts"]["overdue"]), (None, 0))
            check("a cycle a person cleared is not put back", await india_risk_refresh.add(s, firm), 0)
            demo = Firm(id=uuid.uuid4(), name="Demo", slug="demo", base_currency="INR", jurisdiction="IN",
                        settings={"licences": ["investment_adviser"]})
            s.add(demo)
            s.add(User(id=uuid.uuid4(), firm_id=demo.id, email="c@demo", full_name="C", role=UserRole.COMPLIANCE, hashed_password="x"))
            await s.flush()
            check("recorded once", (await india_risk_refresh.add(s, demo), await india_risk_refresh.add(s, demo)), (1, 0))
            check("and its source says it is invented", "invented" in R.cycle(demo)["source"], True)
            check("not on a firm outside India", await india_risk_refresh.add(s, nz), 0)
            check("a firm outside India shows nothing", (await R.view(s, nz))["applies"], False)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  - {f}")
    return 1 if FAIL else 0


async def _prepare(firm: Firm, terms: dict) -> dict:
    return R.prepare_cycle(firm, UserRole.COMPLIANCE, **terms)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
