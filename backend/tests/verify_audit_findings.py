"""Audits, inspections and findings (B-561).

    python -m tests.verify_audit_findings

Against a throwaway SQLite database:

  - compliance alone records an audit, a finding and a regulator's action; every write stops on a Confirm card that writes
    nothing;
  - a finding has an owner and a due day, raises a task and blocks nothing; where it stands is worked from its steps;
  - nothing closes without remediation evidence, and never by its owner or the person who recorded that evidence;
  - the advice sample's, fee recalculation's and a regulator's findings are carried in once each, and what is not carried
    is listed;
  - another module adds its findings with `add_finding`;
  - the fee total stands beside the client count, not assessed where no bill is on file;
  - an adviser reads only what they own, a client nothing, another firm and a firm with no Indian licence nothing.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import advice_practice, firm_time
from app.aurea_core import audit_findings as A
from app.core.db import Base, utcnow
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.advice_audit import AdviceAudit, AdviceAuditResult
from app.models.advice_file import AdviceRecommendation
from app.models.audit_findings import AuditEngagement, AuditFinding, AuditFindingStep, RegulatorAction
from app.models.billing import BillingRun, Invoice
from app.models.compliance_calendar import ComplianceFiling
from app.models.engagement import Task
from app.models.enums import UserRole
from app.models.fee_review import FeeReview, FeeReviewDisposition, FeeReviewLine
from app.models.graph import Household, Mandate, Person
from app.models.identity import User
from app.models.tenant import Firm

PASS, FAIL = [], []
R = UserRole
WRITES = ("record_audit", "record_audit_step", "record_audit_finding", "record_finding_step", "record_regulator_action")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (A.FindingError, ExecutorError) as e:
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
    other = Firm(id=uuid.uuid4(), name="IN2", slug="in2", base_currency="INR", jurisdiction="IN",
                 settings={"licences": ["investment_adviser"]})
    nz = Firm(id=uuid.uuid4(), name="NZ", slug="nz", base_currency="NZD", jurisdiction="NZ")
    s.add_all([firm, other, nz])
    await s.flush()

    def user(f, role, name):
        return User(id=uuid.uuid4(), firm_id=f.id, email=f"{name.split()[0].lower()}@{f.slug}", full_name=name, role=role,
                    hashed_password="x")

    neha = user(firm, R.COMPLIANCE, "Neha Rao")
    vik = user(firm, R.BRANCH_LEADER, "Vikram Shah")
    asha = user(firm, R.ADVISER, "Asha Menon")
    ravi = user(firm, R.ADVISER, "Ravi Kumar")
    omar = user(firm, R.OPERATIONS, "Omar Khan")
    client = user(firm, R.CLIENT, "Meera Client")
    outsider = user(other, R.COMPLIANCE, "Zed Other")
    kiwi = user(nz, R.COMPLIANCE, "Kim Kiwi")
    s.add_all([neha, vik, asha, ravi, omar, client, outsider, kiwi])
    home = Household(id=uuid.uuid4(), firm_id=firm.id, name="The Sharmas")
    s.add(home)
    await s.flush()
    today = firm_time.today(firm)
    day = lambda n: (today + timedelta(days=n)).isoformat()    # noqa: E731

    def ex(u, f=firm):
        return ToolExecutors(s, u.id, u.role, f.id)

    async def card(u, tool, inputs) -> dict:
        return {r["label"]: r["value"] for r in (await ex(u).preview_change(tool, inputs))["rows"]}

    async def count(model) -> int:
        return (await s.execute(select(func.count()).select_from(model))).scalar_one()

    print("\n=== The tools: who holds them, and each write stops for a Confirm ===")
    check("every write pauses", [TOOLS[t].change_state == ToolChangeState.PAUSE_FOR_CONFIRMATION for t in WRITES], [True] * 5)
    check("a client holds none of them", [t for t in ("read_audit_findings", *WRITES) if t in tools_for_role(R.CLIENT)], [])
    check("only compliance records an audit, a finding or an action",
          [set(TOOLS[t].roles_required) for t in ("record_audit", "record_audit_step", "record_audit_finding", "record_regulator_action")],
          [{R.COMPLIANCE}] * 4)

    print("\n=== An audit with its sample frame and dated steps ===")
    audit = {"kind": "annual_audit", "by_whom": "Iyer & Co (demonstration)", "period_from": f"{today.year - 1}-04-01",
             "period_to": f"{today.year}-03-31", "document": "Engagement letter, file A-1",
             "sample_frame": [{"area": "agreements"}, {"area": "risk_profiles", "note": "40 files"}, "fees"]}
    shown = await card(neha, "record_audit", audit)
    check("the card names the frame", shown["Sample frame"], "Agreements, Risk profiles, Fee computations")
    check("and writes nothing", await count(AuditEngagement), 0)
    await refused("an adviser records none", ex(asha).preview_change("record_audit", audit), "compliance")
    await refused("nor at Confirm", ex(vik).record_audit(audit), "compliance")
    await refused("an unknown area", ex(neha).preview_change("record_audit", {**audit, "sample_frame": ["everything"]}), "sample-frame area")
    await refused("no document", ex(neha).preview_change("record_audit", {**audit, "document": ""}), "engagement letter")
    done = await ex(neha).record_audit(audit)
    ref = done["audits"][0]["reference"]
    check("numbered, with its two calendar filings not recorded",
          (ref, [f["filed_on"] for f in done["audits"][0]["filings"]]), (f"AUD-{today.year}-0001", [None, None]))
    s.add(ComplianceFiling(firm_id=firm.id, obligation="compliance_audit", period=f"{today.year - 1}-{today.year % 100:02d}",
                           due_on=today, filed_on=today, reference="IAASB ack 1", recorded_by="neha"))
    await s.flush()
    await ex(neha).record_audit_step({"audit": ref, "kind": "request", "note": "Send the consent registry", "document": "Mail 1",
                                      "happened_on": day(-10), "due_on": day(-2)})
    one = (await ex(neha).read_audit_findings({}))["audits"][0]
    check("a request unanswered past its day", [(r["seq"], r["overdue"]) for r in one["open_requests"]], [(1, True)])
    check("the audit filing now reads recorded", one["filings"][0]["filed_on"], today.isoformat())
    await refused("a response names its request",
                  ex(neha).preview_change("record_audit_step", {"audit": ref, "kind": "response", "note": "Sent", "document": "Mail 2"}),
                  "which request")
    await refused("not dated before it", ex(neha).preview_change("record_audit_step", {
        "audit": ref, "kind": "response", "note": "Sent", "document": "Mail 2", "answers": 1, "happened_on": day(-11)}), "before")
    await ex(neha).record_audit_step({"audit": ref, "kind": "response", "note": "Registry sent", "document": "Mail 2", "answers": 1})
    check("answered", (await ex(neha).read_audit_findings({}))["audits"][0]["open_requests"], [])

    print("\n=== A finding: owner, due day, a task, and nothing blocked ===")
    finding = {"audit": ref, "title": "Risk profile past its date", "words": "One file rests on an old questionnaire.",
               "document": "Draft report p.3", "owner": "Asha", "due_on": day(10), "found_on": day(-5), "adverse": "yes"}
    shown = await card(neha, "record_audit_finding", finding)
    check("the card names owner, day and that nothing is blocked",
          (shown["Owner"], shown["Adverse"], "blocks nothing" in shown["Changes"]), ("Asha Menon", "Yes", True))
    check("showing it wrote no finding and no task", (await count(AuditFinding), await count(Task)), (0, 0))
    await refused("no owner, no finding", ex(neha).preview_change("record_audit_finding", {**finding, "owner": ""}), "who owns")
    await refused("no due day, no finding", ex(neha).preview_change("record_audit_finding", {**finding, "due_on": ""}), "due")
    await refused("a client owns none", ex(neha).preview_change("record_audit_finding", {**finding, "owner": "Meera"}), "nobody")
    await refused("operations records none", ex(omar).record_audit_finding(finding), "compliance")
    await ex(neha).record_audit_finding(finding)
    f1 = f"FND-{today.year}-0001"
    task = (await s.execute(select(Task))).scalars().one()
    check("a task for the owner on the due day", (task.assigned_to, task.due_date.isoformat(), str(task.status)),
          (asha.id, day(10), "open"))
    view = await ex(neha).read_audit_findings({"reference": f1})
    check("open", [(f["state"], f["overdue"], f["adverse"], f["audit"]) for f in view["findings"]], [("open", False, True, ref)])

    print("\n=== Who reads and works on it ===")
    check("the owner reads it", [f["reference"] for f in (await ex(asha).read_audit_findings({}))["findings"]], [f1])
    mine = await ex(asha).read_audit_findings({})
    check("  and no audit, action or register of others", (mine["full"], mine["audits"], mine["actions"], mine["client_line"]),
          (False, [], [], None))
    check("another adviser reads none", (await ex(ravi).read_audit_findings({}))["findings"], [])
    await refused("nor by reference", ex(ravi).read_audit_findings({"reference": f1}), "nothing on file")
    remedy = {"finding": f1, "kind": "remediation", "note": "New questionnaire taken", "document": "Signed form, file R-9"}
    await refused("nor records on it", ex(ravi).preview_change("record_finding_step", remedy), "not on file")
    await refused("a client is refused", ex(client).read_audit_findings({}), "staff")
    await refused("another firm's finding is not found", ex(outsider, other).preview_change("record_finding_step", remedy), "not on file")
    check("another firm's register is empty", (await ex(outsider, other).read_audit_findings({}))["findings"], [])
    check("a firm with no Indian licence has no register", (await ex(kiwi, nz).read_audit_findings({}))["applies"], False)
    await refused("  and records nothing", ex(kiwi, nz).preview_change("record_audit", audit), "Indian licence")

    print("\n=== Closing takes evidence and a second person ===")
    close = {"finding": f1, "kind": "closed", "note": "Checked the new form against the file"}
    await refused("nothing closes without evidence", ex(neha).preview_change("record_finding_step", close), "without remediation evidence")
    await refused("remediation names its evidence", ex(asha).preview_change("record_finding_step", {**remedy, "document": ""}), "evidence")
    await ex(asha).record_finding_step(remedy)
    check("awaiting closure", (await ex(neha).read_audit_findings({}))["findings"][0]["state"], "awaiting_closure")
    await refused("the owner does not close", ex(asha).preview_change("record_finding_step", close), "compliance or a branch leader")
    await refused("operations does not close", ex(omar).record_finding_step(close), "compliance or a branch leader")
    await ex(neha).record_finding_step({**remedy, "note": "Filed the consent too"})
    await refused("whoever recorded evidence does not close", ex(neha).preview_change("record_finding_step", close), "second person")
    shown = await card(vik, "record_finding_step", close)
    check("the closer's card shows what is relied on", "Signed form, file R-9" in shown["Relying on"], True)
    check("  and writes nothing", await count(AuditFindingStep), 2)
    await ex(vik).record_finding_step(close)
    row = (await ex(neha).read_audit_findings({}))["findings"][0]
    await s.refresh(task)
    check("closed, by the second person, and the task done", (row["state"], row["closed_by"], str(task.status)),
          ("closed", vik.email, "done"))
    await refused("a closed finding takes nothing but a reopening", ex(asha).preview_change("record_finding_step", remedy), "reopen")
    await ex(neha).record_finding_step({"finding": f1, "kind": "reopened", "note": "The form was not signed"})
    row = (await ex(neha).read_audit_findings({}))["findings"][0]
    check("reopened: open again, with a new task", (row["state"], await count(Task)), ("open", 2))
    await refused("old evidence no longer closes it", ex(vik).preview_change("record_finding_step", close), "without remediation evidence")

    print("\n=== A new owner and due day keep their history; overdue is worked from the day ===")
    await refused("an owner does not move their own day", ex(asha).preview_change(
        "record_finding_step", {"finding": f1, "kind": "due_changed", "note": "Busy", "due_on": day(40)}), "compliance or a branch leader")
    await ex(vik).record_finding_step({"finding": f1, "kind": "reassigned", "note": "Asha is away", "owner": "Ravi"})
    await ex(neha).record_finding_step({"finding": f1, "kind": "due_changed", "note": "Auditor asked sooner", "due_on": day(-1)})
    row = (await ex(neha).read_audit_findings({}))["findings"][0]
    check("owner, day, first day and overdue", (row["owner"], row["due_on"], row["first_due_on"], row["overdue"], row["days_over"]),
          ("Ravi Kumar", day(-1), day(10), True, 1))
    open_task = (await s.execute(select(Task).where(Task.status == "open"))).scalars().one()
    check("the task moved with it", (open_task.assigned_to, open_task.due_date.isoformat()), (ravi.id, day(-1)))
    check("the earlier owner reads it no more", (await ex(asha).read_audit_findings({}))["findings"], [])
    await ex(ravi).record_finding_step(remedy)
    await refused("an adviser who now owns it does not close it",
                  ex(ravi).preview_change("record_finding_step", close), "compliance or a branch leader")
    await ex(neha).record_finding_step({"finding": f1, "kind": "reassigned", "note": "Compliance takes it", "owner": "Neha"})
    await refused("nor does a supervisor close their own", ex(neha).preview_change("record_finding_step", close), "you own")

    print("\n=== What other records found is carried in, once ===")
    rec = AdviceRecommendation(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, category="investment", recommendation="x",
                               facts="x", data_as_of=today, assumption_version="v", recommended_on=today, recorded_by="a",
                               recorded_by_role="adviser", alternatives=[])
    sample = AdviceAudit(id=uuid.uuid4(), firm_id=firm.id, seq=1, drawn_on=today, period_from=today, period_to=today, population=1,
                         sample=[str(rec.id)], drawn_by="neha")
    s.add(rec)
    await s.flush()
    s.add(sample)
    await s.flush()
    s.add(AdviceAuditResult(firm_id=firm.id, audit_id=sample.id, recommendation_id=rec.id, outcome="finding",
                            findings=[{"item": "suitability", "words": "A product fact is not evidenced."}], checks={},
                            reviewed_on=today, recorded_by="neha"))
    review = FeeReview(id=uuid.uuid4(), firm_id=firm.id, year_label="2025-26", year_start=today, year_end=today, as_of=today,
                       summary={}, families=[], run_by="omar", run_at=utcnow())
    s.add(review)
    await s.flush()
    lines = [FeeReviewLine(id=uuid.uuid4(), firm_id=firm.id, review_id=review.id, family_key=f"h:{i}", family=f"Family {i}",
                           kind="overcharge", detail="Charged more than the agreement gives.", fingerprint=f"fp-{i}")
             for i in (1, 2)]
    s.add_all(lines)
    await s.flush()
    s.add(FeeReviewDisposition(firm_id=firm.id, line_id=lines[1].id, fingerprint="fp-2", decision="explained", reason="Agreed discount",
                               document="Letter", decided_by="omar", decided_at=utcnow()))
    await s.flush()
    await ex(neha).record_regulator_action({"kind": "observation", "authority": "IAASB (demonstration)", "reference": "OBS/1",
                                            "dated_on": day(-3), "note": "The grievance contact was not displayed.",
                                            "document": "Letter, file I-2"})
    waiting = (await ex(neha).read_audit_findings({}))["not_carried"]
    check("listed: the sample's, the unexplained fee line and the observation",
          sorted(w["source_kind"] for w in waiting), ["advice_audit", "fee_review", "regulator_action"])
    for w in waiting:
        args = {"source_kind": w["source_kind"], "source_id": w["source_id"], "owner": "Omar", "due_on": day(20)}
        await ex(neha).record_audit_finding(args)
        await refused(f"{w['source_kind']} is carried once", ex(neha).preview_change("record_audit_finding", args), "already on the register")
    after = await ex(neha).read_audit_findings({})
    check("nothing left to carry", after["not_carried"], [])
    carried = {f["source_kind"]: f for f in after["findings"] if f["source_kind"] != "audit"}
    check("the reviewer's words come across", carried["advice_audit"]["words"], "A product fact is not evidenced.")
    check("the title names the item and client", carried["advice_audit"]["title"], "Suitability: The Sharmas")
    await refused("an id that is not that record's", ex(neha).preview_change(
        "record_audit_finding", {"source_kind": "fee_review", "source_id": str(uuid.uuid4()), "owner": "Omar", "due_on": day(5)}),
        "not a finding")
    # A later run reads the same finding by its fingerprint, so it is not offered twice.
    later = FeeReview(id=uuid.uuid4(), firm_id=firm.id, year_label="2025-26", year_start=today, year_end=today, as_of=today,
                      summary={}, families=[], run_by="omar", run_at=utcnow() + timedelta(seconds=5))
    s.add(later)
    await s.flush()
    s.add(FeeReviewLine(firm_id=firm.id, review_id=later.id, family_key="h:1", family="Family 1", kind="overcharge",
                        detail="Charged more than the agreement gives.", fingerprint="fp-1"))
    await s.flush()
    check("a later recalculation offers it no more", (await ex(neha).read_audit_findings({}))["not_carried"], [])

    print("\n=== A regulator's actions ===")
    penalty = {"kind": "penalty", "authority": "SEBI (demonstration)", "reference": "ADJ/7", "dated_on": day(-1),
               "note": "A penalty for late reporting.", "document": "Order, file S-1", "amount": 100000}
    shown = await card(neha, "record_regulator_action", penalty)
    check("the amount as stated", "1,00,000" in shown["Amount"], True)
    check("not stated where the order gives none",
          (await card(neha, "record_regulator_action", {**penalty, "amount": None}))["Amount"], "Not stated")
    await refused("no amount on an observation", ex(neha).preview_change("record_regulator_action", {**penalty, "kind": "observation"}), "penalty or a settlement")
    await ex(neha).record_regulator_action(penalty)
    await refused("the same order once", ex(neha).preview_change("record_regulator_action", penalty), "already on file")
    check("both on file", await count(RegulatorAction), 2)

    print("\n=== Another module adds its findings (the AML test) ===")
    test = await A.open_engagement(s, firm, neha, kind="aml_test", by_whom="Independent reviewer", period_from=day(-90),
                                   period_to=day(-1), document="Test scope", sample_frame=["aml"])
    args = dict(source_kind="aml_test", source_ref="test-1:1", audit=test.reference, title="Screening log incomplete",
                words="Two screening runs have no log.", document="Test report", owner="Omar", due_on=today + timedelta(days=30))
    made = await A.add_finding(s, firm, neha, **args)
    check("on the register under its source", [(f["reference"], f["audit"]) for f in await A.findings(s, firm, neha, source_kind="aml_test")],
          [(made.reference, test.reference)])
    await refused("once under its reference", A.add_finding(s, firm, neha, **args), "already on the register")
    await refused("and still compliance's", A.add_finding(s, firm, omar, **{**args, "source_ref": "test-1:2"}), "compliance")

    print("\n=== The fee total beside the client count ===")
    line = (await ex(neha).read_audit_findings({}))["client_line"]
    check("no bill: not assessed, never zero", [(y["total"], y["state"]) for y in line["fees"]["years"]],
          [(None, "not_assessed"), (None, "not_assessed")])
    check("the fee line is assumed and unreviewed", (line["fees"]["assumed"], line["fees"]["figure"]["source"].startswith("ASSUMED")), (True, True))
    person = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="Meera Sharma")
    s.add(person)
    await s.flush()
    mandate = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name="Advisory", mandate_type="advisory",
                      suitability={}, constraints={"service_track": "investment_adviser"})
    billing_run = BillingRun(id=uuid.uuid4(), firm_id=firm.id, as_of=today)
    s.add_all([mandate, billing_run])
    await s.flush()
    for number, status, amount in (("INV-1", "issued", 25_000_000), ("INV-2", "credited", 9_000_000), ("INV-3", "draft", 9_000_000)):
        s.add(Invoice(firm_id=firm.id, run_id=billing_run.id, invoice_number=number, mandate_id=mandate.id, household_id=home.id,
                      mandate_name="Advisory", period_start=today - timedelta(days=1), period_end=today, amount=amount, status=status))
    await s.flush()
    this = (await advice_practice.capacity(s, firm))["fees"]["years"][0]
    check("standing bills only, near the line", (this["total"], this["state"]), (25_000_000.0, "near"))

    print("\n=== On the ledger ===")
    from app.models.governance import LedgerEntry

    kinds = {k for (k,) in (await s.execute(select(LedgerEntry.event_type).where(LedgerEntry.firm_id == firm.id))).all()}
    check("each kind of record is on it", sorted({"audit_opened", "audit_step_recorded", "audit_finding_recorded",
                                                  "audit_finding_step", "regulator_action_recorded"} - kinds), [])


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
