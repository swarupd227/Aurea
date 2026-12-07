"""AML supervision records (B-573).

    python -m tests.verify_pmla_supervision

Against a throwaway SQLite database:

  - compliance alone records training, a rehearsal and the planned test day; every write stops on a Confirm card that writes
    nothing;
  - the register lists every member of staff, with "not recorded" where nothing is on file and no period assumed;
  - the independent AML test and its findings go through the audit register, and not by the officers it tests;
  - the FIU-IND registration reference is the administrator's, recorded with its document;
  - a suspicious report determination carries a facts chronology, each fact dated and sourced;
  - an adviser reads their own training only, a client nothing, and a firm outside India nothing;
  - the demonstration seed writes labelled records once and never over a person's.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import audit_findings, compliance_artefacts, compliance_calendar, firm_time, india_deadlines, india_reminders
from app.aurea_core import pmla_supervision as P
from app.aurea_core import txn_monitoring as TM
from app.core.db import Base
from app.core.tools import OPEN_VIEWS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.aml_monitoring import AmlInvestigation
from app.models.audit_findings import AuditEngagement, AuditFinding
from app.models.enums import UserRole
from app.models.graph import Household
from app.models.identity import User
from app.models.pmla_supervision import AmlTestPlan, ComplianceTraining, EscalationRehearsal
from app.models.tenant import Firm
from seed import india_obligations, india_pmla, india_pmla_supervision

PASS, FAIL = [], []
R = UserRole
WRITES = ("record_compliance_training", "record_escalation_rehearsal", "record_aml_test_plan")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (P.SupervisionError, ExecutorError, audit_findings.FindingError, TM.MonitoringError, compliance_calendar.CalendarError) as e:
        ok = contains.lower() in str(e).lower()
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
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await run(s)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


async def run(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="IN", slug="in", base_currency="INR", jurisdiction="IN",
                settings={"timezone": "Asia/Kolkata", "licences": ["investment_adviser"]})
    nz = Firm(id=uuid.uuid4(), name="NZ", slug="nz", base_currency="NZD", jurisdiction="NZ")
    demo = Firm(id=uuid.uuid4(), name="Demo", slug="india-demo", base_currency="INR", jurisdiction="IN",
                settings={"demonstration": True, "licences": ["investment_adviser"],
                          "sebi_registration": {"principal_officer": "Ananya Rao (demonstration)"}})
    s.add_all([firm, nz, demo])
    await s.flush()

    def user(f, role, name):
        return User(id=uuid.uuid4(), firm_id=f.id, email=f"{name.split()[0].lower()}@{f.slug}", full_name=name, role=role,
                    hashed_password="x")

    neha = user(firm, R.COMPLIANCE, "Neha Rao")
    omar = user(firm, R.OPERATIONS, "Omar Khan")
    asha = user(firm, R.ADVISER, "Asha Menon")
    boss = user(firm, R.ADMIN, "Anil Admin")
    client = user(firm, R.CLIENT, "Meera Client")
    kiwi = user(nz, R.COMPLIANCE, "Kim Kiwi")
    d_comp = user(demo, R.COMPLIANCE, "Dina Comp")
    d_ops = user(demo, R.OPERATIONS, "Dev Ops")
    d_adv = user(demo, R.ADVISER, "Dipa Adviser")
    s.add_all([neha, omar, asha, boss, client, kiwi, d_comp, d_ops, d_adv])
    await s.flush()
    today = firm_time.today(firm)
    day = lambda n: (today + timedelta(days=n)).isoformat()    # noqa: E731

    def ex(u, f=firm):
        return ToolExecutors(s, u.id, u.role, f.id)

    async def card(u, tool, inputs) -> dict:
        return {r["label"]: r["value"] for r in (await ex(u).preview_change(tool, inputs))["rows"]}

    async def count(model, f=firm) -> int:
        return (await s.execute(select(func.count()).select_from(model).where(model.firm_id == f.id))).scalar_one()

    print("\n=== The tools ===")
    for tool in WRITES:
        check(f"{tool} stops for a Confirm", TOOLS[tool].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
        check(f"{tool} is compliance's", {r.value for r in TOOLS[tool].roles_required}, {"compliance"})
    check("a client holds none of them", [t for t in (*WRITES, "read_pmla_supervision") if t in tools_for_role(R.CLIENT)], [])
    check("the view opens beside the conversation", OPEN_VIEWS["pmla_supervision"][0], "/studio/pmla-supervision")

    print("\n=== Nothing on file reads as not recorded ===")
    empty = await ex(neha).read_pmla_supervision({})
    check("every member of staff is listed, no client or admin", sorted(p["person"] for p in empty["people"]),
          ["Asha Menon", "Neha Rao", "Omar Khan"])
    check("none trained", (empty["counts"]["aml_recorded"], empty["counts"]["aml_not_recorded"]), (0, 3))
    check("no test, plan or rehearsal is assumed", (empty["test"]["last"], empty["test"]["plan"], empty["rehearsals"]), (None, None, []))
    check("no FIU-IND reference", empty["registration"]["fiu_ind_registration"], None)
    check("no calendar day is invented", await P.deadline_items(s, firm), [])

    print("\n=== Training ===")
    terms = {"people": "Omar Khan, Neha", "covered": "Structuring and pass-through accounts", "held_on": day(-30),
             "delivered_by": "An outside trainer", "document": "Attendance sheet, drive/aml", "next_due_on": day(-1)}
    shown = await card(neha, "record_compliance_training", terms)
    check("the card names who", shown["Who"], "Omar Khan, Neha Rao")
    check("the card writes nothing", await count(ComplianceTraining), 0)
    await refused("operations may not record", ex(omar).record_compliance_training(terms), "compliance")
    await refused("nor on a future day", ex(neha).record_compliance_training({**terms, "held_on": day(2), "next_due_on": None}), "before it is held")
    await refused("nor with no document", ex(neha).record_compliance_training({**terms, "document": ""}), "attendance")
    await refused("nor for someone not on the staff", ex(neha).record_compliance_training({**terms, "people": "Meera Client"}), "nobody")
    after = await ex(neha).record_compliance_training(terms)
    check("two of three trained", (after["counts"]["aml_recorded"], after["counts"]["people"]), (2, 3))
    check("past the firm's own day reads overdue", after["counts"]["aml_overdue"], 2)
    await refused("the same training is not added twice", ex(neha).record_compliance_training(terms), "already")
    mine = await ex(asha).read_pmla_supervision({})
    check("an adviser reads their own row only", ([p["person"] for p in mine["people"]], mine["trainings"], mine["test"],
                                                  mine["registration"], mine["rehearsals"]), (["Asha Menon"], [], None, None, []))
    await refused("a client reads nothing", ex(client).read_pmla_supervision({}), "staff")
    check("a firm outside India keeps none", (await ex(kiwi, nz).read_pmla_supervision({}))["applies"], False)

    print("\n=== The FIU-IND registration reference ===")
    await refused("it needs its document", compliance_calendar.record_officers(
        s, firm, boss, details={"fiu_ind_registration": "FIUREG-77"}, reason="Registered"), "fiu_ind_registration_document")
    await refused("compliance does not record it", ex(neha).preview_change(
        "record_sebi_registration", {"fiu_ind_registration": "FIUREG-77", "reason": "Registered"}), "administrator")
    await ex(boss).record_sebi_registration({
        "fiu_ind_registration": "FIUREG-77", "fiu_ind_registration_document": "FIU-IND letter, drive/reg",
        "principal_officer": "Priya Nair, priya@in", "designated_director": "Dev Shah (board)", "reason": "From the letter"})
    check("shown with supervision", (await ex(neha).read_pmla_supervision({}))["registration"]["fiu_ind_registration"], "FIUREG-77")
    check("and with transaction monitoring", (await TM.for_firm(s, firm.id))["fiu"]["registration"], "FIUREG-77")

    print("\n=== The independent AML test, on the audit register ===")
    test = {"kind": "aml_test", "by_whom": "Priya Nair", "period_from": day(-400), "period_to": day(-40),
            "document": "Engagement letter, drive/aml"}
    await refused("not by the Principal Officer", audit_findings.open_engagement(s, firm, neha, **test), "Principal Officer")
    await refused("nor by the Designated Director", audit_findings.open_engagement(s, firm, neha, **{**test, "by_whom": "Mr Dev Shah"}),
                  "Designated Director")
    plan = {"planned_on": day(30), "document": "Audit calendar 2026-27"}
    check("the plan card", "Next independent AML test to open by" in await card(neha, "record_aml_test_plan", plan), True)
    check("writes nothing", await count(AmlTestPlan), 0)
    await refused("a past day is no plan", ex(neha).record_aml_test_plan({**plan, "planned_on": day(-1)}), "today or later")
    planned = await ex(neha).record_aml_test_plan(plan)
    check("planned, not met", (planned["test"]["plan"]["planned_on"], planned["test"]["plan"]["met_by"]), (day(30), None))
    check("on the calendar", [i["label"] for i in await P.deadline_items(s, firm) if "test" in i["label"]], [f"Independent AML test to open by {day(30)}"])
    row = await audit_findings.open_engagement(s, firm, neha, **{**test, "by_whom": "Mehta and Co, outside reviewers"})
    await audit_findings.add_finding(s, firm, neha, source_kind="aml_test", audit=row.reference, owner="Omar Khan", due_on=day(20),
                                     title="No deputy named", words="No deputy is named for the Principal Officer.",
                                     document="Test report, p3")
    view = await ex(neha).read_pmla_supervision({})
    check("the test and its finding are read", (view["test"]["last"]["reference"], view["test"]["findings"], view["test"]["findings_open"]),
          (row.reference, 1, 1))
    check("the plan is met", view["test"]["plan"]["met_by"], row.reference)
    check("and leaves the calendar", [i for i in await P.deadline_items(s, firm) if "test" in i["label"]], [])

    print("\n=== Escalation rehearsal ===")
    reh = {"held_on": day(-3), "scenario": "A doubtful deposit raised to the Principal Officer", "result": "gaps",
           "findings": "No deputy was reachable.", "participants": "Neha, Omar", "officer_took_part": "no",
           "clock_rehearsed": "yes", "next_planned_on": day(90), "document": "Rehearsal note, drive/aml"}
    shown = await card(neha, "record_escalation_rehearsal", reh)
    check("the card says the officer was absent", (shown["Principal Officer"], shown["Principal Officer took part"]), ("Priya Nair, priya@in", "No"))
    check("writes nothing", await count(EscalationRehearsal), 0)
    await refused("gaps need findings", ex(neha).record_escalation_rehearsal({**reh, "findings": ""}), "found")
    await refused("whether the officer took part is said", ex(neha).record_escalation_rehearsal({**reh, "officer_took_part": ""}), "yes or no")
    done = await ex(neha).record_escalation_rehearsal(reh)
    check("recorded", (done["rehearsals"][0]["result"], done["rehearsals"][0]["participants"]), ("gaps", ["Neha Rao", "Omar Khan"]))
    await refused("once", ex(neha).record_escalation_rehearsal(reh), "already")
    check("it opens no investigation", await count(AmlInvestigation), 0)
    calendar = await india_deadlines.firm_items(s, firm)
    check("the next one is on the firm's calendar", [i["due_on"] for i in calendar["items"] if i["kind"] == "aml_supervision" and "rehearsal" in i["label"]], [day(90)])
    check("and training falling due names who", [i["label"] for i in calendar["items"] if i["kind"] == "aml_supervision" and "training" in i["label"]],
          [f"AML training falls due on {day(-1)}: Neha Rao, Omar Khan"])
    raised = [r["item"]["label"] for r in (await india_reminders.plan(s, firm))["items"] if r["item"]["kind"] == "aml_supervision"]
    check("a near day raises a task, a far one not yet", raised, [f"AML training falls due on {day(-1)}: Neha Rao, Omar Khan"])
    bare = Firm(id=uuid.uuid4(), name="IN3", slug="in3", base_currency="INR", jurisdiction="IN", settings={})
    s.add(bare)
    other = user(bare, R.COMPLIANCE, "Zed Other")
    s.add(other)
    await s.flush()
    await refused("no Principal Officer, no rehearsal", ex(other, bare).record_escalation_rehearsal(reh), "Principal Officer")

    print("\n=== A determination's facts chronology ===")
    home = Household(id=uuid.uuid4(), firm_id=firm.id, name="The Sharmas")
    s.add(home)
    await s.flush()
    inv = AmlInvestigation(firm_id=firm.id, household_id=home.id, detected_on=today - timedelta(days=5), subject_known=True,
                           opened_by=neha.email, steps=[])
    s.add(inv)
    await s.flush()
    facts = [{"on": day(-4), "fact": "Withdrawal of the whole sum", "source": "Bank statement, p2"},
             {"on": day(-6), "fact": "Two deposits under the cash line", "source": "Bank statement, p1"}]
    step = {"investigation_id": str(inv.id), "step": "suspicion_formed", "note": "No explanation is on file for it", "chronology": facts}
    shown = await card(neha, "record_investigation_step", step)
    check("the card shows the facts in date order", shown["Facts chronology"].startswith(f"{day(-6)}: Two deposits"), True)
    check("writes nothing", inv.steps, [])
    await refused("a fact names its source", ex(neha).record_investigation_step(
        {**step, "chronology": [{"on": day(-4), "fact": "Withdrawal of the whole sum"}]}), "source")
    await refused("and is not in the future", ex(neha).record_investigation_step(
        {**step, "chronology": [{**facts[0], "on": day(3)}]}), "future")
    await refused("an exit decision takes none", ex(neha).record_investigation_step({**step, "step": "exit_decision"}), "goes with")
    await refused("the facts step needs facts", ex(neha).record_investigation_step({**step, "step": "facts", "chronology": []}), "facts")
    out = await ex(neha).record_investigation_step(step)
    view = next(i for i in out["investigations"] if i["id"] == str(inv.id))
    check("on the investigation, in date order", [f["on"] for f in view["chronology"]], [day(-6), day(-4)])
    check("counted beside the report's clock", out["fiu"]["str"]["items"][0]["facts"], 2)
    later = await ex(neha).record_investigation_step(
        {**step, "step": "facts", "chronology": [{"on": day(-1), "fact": "Client gave no reason when asked", "source": "File note 7"}]})
    check("a later fact is added, not edited over", len(next(i for i in later["investigations"] if i["id"] == str(inv.id))["chronology"]), 3)
    await ex(neha).record_investigation_step({"investigation_id": str(inv.id), "step": "no_report", "note": "Explained by a property sale"})
    check("a determination without one is still recorded, and nothing is blocked", inv.status, "closed")

    print("\n=== The obligations grid reads the records ===")
    await india_obligations.add(s, firm)
    for key in ("in.pmla.training", "in.pmla.independent_test", "in.pmla.escalation"):
        check(f"{key} is a row with a reader", (key in {r[0] for r in india_obligations.ROWS},
                                                await compliance_artefacts.READERS[key].read(s, firm) is not None), (True, True))

    print("\n=== The demonstration seed ===")
    sharma = Household(id=uuid.uuid4(), firm_id=demo.id, name=india_pmla.OPEN)
    s.add(sharma)
    await s.flush()
    seeded = AmlInvestigation(firm_id=demo.id, household_id=sharma.id, detected_on=today - timedelta(days=12), subject_known=True,
                              suspicion_on=today - timedelta(days=3), opened_by=india_pmla.COMPLIANCE,
                              steps=[{"step": "suspicion_formed", "on": day(-3), "by": india_pmla.COMPLIANCE, "note": "seeded"}])
    s.add(seeded)
    await s.flush()
    wrote = await india_pmla_supervision.add(s, demo)
    check("it writes", wrote > 0, True)
    check("a second run writes nothing", await india_pmla_supervision.add(s, demo), 0)
    d = await ex(d_comp, demo).read_pmla_supervision({})
    check("the reference says it is invented", "invented" in d["registration"]["fiu_ind_registration"], True)
    check("some staff trained, some not", (d["counts"]["aml_recorded"], d["counts"]["aml_not_recorded"]), (2, 1))
    check("one test, one open finding, one rehearsal", (d["test"]["tests"], d["test"]["findings_open"], len(d["rehearsals"])), (1, 1, 1))
    check("every seeded record says demonstration or invented",
          all("nvented" in t["document"] for t in d["trainings"]) and "nvented" in d["test"]["last"]["document"], True)
    check("the open investigation has its facts", len((seeded.steps[-1]).get("chronology") or []), 2)
    before = [f["on"] for f in seeded.steps[-1]["chronology"]]
    await india_pmla.redate(s, demo, today + timedelta(days=7))
    check("and they move with it when re-dated",
          [f["on"] for f in seeded.steps[-1]["chronology"]] != before, True)
    check("nothing on the other firm", (await count(AuditEngagement), await count(AuditFinding)), (1, 1))
    check("nor on a firm that is not the demonstration", await india_pmla_supervision.add(s, firm), 0)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
