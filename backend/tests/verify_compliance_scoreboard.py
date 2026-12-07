"""Prove India's compliance scoreboard (B-574, L200-7 India section 9): the nine measures, each with its numerators,
denominators and the records behind them.

  - the nine measures are the document's, in its order;
  - an empty register reads not assessed and says what is missing, never nil and never a pass;
  - every figure equals a hand count of records made through their own modules, and is the sum of the records listed
    under it;
  - no healthy-signal target is shown; the firm's own days are read as the firm's;
  - compliance, a branch leader, operations and an administrator read it, each only what its owners admit, suspicious
    reports compliance alone; others are refused by the module, the tool and the route;
  - reading writes nothing, and the card and page open beside the conversation.

Runs against throwaway SQLite databases. Every record and figure is invented for the test.

    python -m tests.verify_compliance_scoreboard
"""
from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from datetime import timedelta
from pathlib import Path

import httpx
import structlog
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import compliance_scoreboard as routes
from app.aurea_core import (ad_approval, ad_library, adviser_certification, audit_findings, capacity_register, complaints,
                            compliance_artefacts, compliance_calendar, compliance_program, compliance_scoreboard as board,
                            firm_time, india_agreements, india_scoreboard, pmla_supervision, regulatory_changes, tasks)
from app.core.db import Base, get_db, utcnow
from app.core.security import UserRole as R, get_current_user
from app.core.tools import CLIENT_TOOLS, OPEN_VIEWS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.follow_ups import FOLLOWS
from app.models.advice_audit import AdviceAudit, AdviceAuditResult
from app.models.advice_file import AdviceRecommendation
from app.models.aml_monitoring import AmlInvestigation
from app.models.compliance_program import WSPRule
from app.models.fee_review import FeeReview
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.india_batch_c import AdDecision, GroupEntity, GroupTrail
from app.models.onboarding import OnboardingCase, OnboardingParty
from app.models.portfolio import Instrument
from app.models.pmla import ScreeningListUpdate
from app.models.tenant import Firm
from app.models.trading import Order
from seed import ai_governance_backfill, india_demo

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
NAME = "read_compliance_scoreboard"
NINE = ["change_tracking", "artefact_coverage", "audit_readiness", "advertising", "complaints", "segregation", "euin_arn",
        "str_screening", "training"]
ROLES = {R.COMPLIANCE, R.BRANCH_LEADER, R.OPERATIONS, R.ADMIN}


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (ExecutorError, board.ScoreboardError) as e:
        ok = contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:150]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def by_key(result: dict) -> dict:
    return {m["key"]: m for m in result["metrics"]}


def figures(result: dict, metric: str) -> dict:
    return {f["key"]: (f["numerator"]["value"], f["denominator"]["value"]) if f["assessed"] else None
            for f in by_key(result)[metric]["figures"]}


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


def records(result: dict, metric: str, wanted: str) -> list[str]:
    return sorted(i["record"] for i in by_key(result)[metric]["items"] if i["result"] == wanted)


async def everything(s) -> dict:
    """Every row of every table, so that "writes nothing" means nothing."""
    await s.flush()
    return {t.name: sorted(repr(tuple(r)) for r in (await s.execute(select(t))).all()) for t in Base.metadata.sorted_tables}


def wiring() -> None:
    print("\n=== The tool, who holds it, and where it opens ===")
    tool = TOOLS[NAME]
    check("it changes nothing", tool.change_state, ToolChangeState.NO)
    check("who holds it", tool.roles_required, ROLES)
    check("no client, adviser or research holds it",
          [r.value for r in (R.CLIENT, R.ADVISER, R.PARAPLANNER, R.RESEARCH_CIO) if NAME in tools_for_role(r)], [])
    check("no client tool", NAME in CLIENT_TOOLS, False)
    check("open_view opens it", OPEN_VIEWS.get("compliance_scoreboard"),
          ("/studio/compliance-scoreboard", "Compliance scoreboard", ROLES - {R.ADMIN}))
    check("open_view names it, once", TOOLS["open_view"].description.count("compliance_scoreboard (India: the compliance scoreboard)"), 1)
    check("the conversation offers next steps", NAME in FOLLOWS, True)
    check("it is on the AI inventory", NAME in {row[0] for row in ai_governance_backfill._TOOLS}, True)
    read = lambda p: (ROOT / p).read_text(encoding="utf-8")  # noqa: E731
    route = read("backend/app/api/compliance_scoreboard.py")
    check("the route only reads", [w for w in ("router.post", "router.put", "router.delete") if w in route], [])
    check("the module writes nothing", [w for w in ("session.add(", ".flush()", ".commit()", "ledger.", ".delete(")
                                        if w in read("backend/app/aurea_core/compliance_scoreboard.py")], [])
    check("the route is registered", "compliance_scoreboard_api.router" in read("backend/app/api/router.py"), True)
    renderer = read("frontend/app/workspace/components/artifacts/ArtifactRenderer.tsx")
    panes = read("frontend/lib/paneViews.ts")
    check("the tool draws a card and opens the view", (f'case "{NAME}":' in renderer, f'case "{NAME}":' in panes,
          'base: "/studio/compliance-scoreboard"' in panes), (True, True, True))
    nav = read("frontend/lib/nav.ts")
    check("the page is in the Compliance section",
          '"/studio/compliance-scoreboard"' in nav.split('key: "compliance"', 1)[1].split("] }", 1)[0], True)
    check("its menu entry is India's",
          'market: "IN"' in next(l for l in nav.splitlines() if 'href: "/studio/compliance-scoreboard"' in l), True)
    check("the pane and the page show one view", (
        "<ComplianceScoreboardView />" in read("frontend/app/workspace/components/WorkPane.tsx"),
        "ComplianceScoreboardView" in read("frontend/app/(app)/studio/compliance-scoreboard/page.tsx")), (True, True))
    card = read("frontend/app/workspace/components/artifacts/ComplianceScoreboardCard.tsx")
    check("the card shows numerators, denominators, records and what is missing", [w for w in (
        "compliance-score-card", "compliance-score-numerator", "compliance-score-denominator", "compliance-score-records",
        "compliance-score-missing", "compliance-score-not-assessed", "no target recorded") if w not in card], [])


async def story(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="India Compliance", slug="in-comp", jurisdiction="IN", base_currency="INR",
                settings={"licences": ["investment_adviser"], "timezone": "Asia/Kolkata"}, created_at=utcnow() - timedelta(days=100))
    other = Firm(id=uuid.uuid4(), name="Else", slug="in-else", jurisdiction="IN", base_currency="INR",
                 settings={"licences": ["investment_adviser"], "timezone": "Asia/Kolkata"})
    kiwi = Firm(id=uuid.uuid4(), name="Kiwi", slug="nz-comp", jurisdiction="NZ", base_currency="NZD", settings={})
    s.add_all([firm, other, kiwi])
    await s.flush()

    def user(f, role, name):
        return User(id=uuid.uuid4(), firm_id=f.id, email=f"{name.split()[0].lower()}@{f.slug}", full_name=name, role=role,
                    hashed_password="x")

    users = {"compliance": user(firm, R.COMPLIANCE, "Neha Rao"), "lead": user(firm, R.BRANCH_LEADER, "Vikram Shah"),
             "ops": user(firm, R.OPERATIONS, "Omar Khan"), "admin": user(firm, R.ADMIN, "Ada Admin"),
             "adviser": user(firm, R.ADVISER, "Asha Menon"), "para": user(firm, R.PARAPLANNER, "Pia Das"),
             "pm": user(firm, R.PORTFOLIO_TEAM, "Pran Iyer"), "res": user(firm, R.RESEARCH_CIO, "Reva Nair"),
             "client": user(firm, R.CLIENT, "Meera Client"), "other": user(other, R.COMPLIANCE, "Zed Other"),
             "kiwi": user(kiwi, R.COMPLIANCE, "Kim Kiwi")}
    s.add_all(users.values())
    await s.flush()
    neha, vik, omar, asha = (users[k] for k in ("compliance", "lead", "ops", "adviser"))
    today = firm_time.today(firm)
    day = lambda n: (today + timedelta(days=n)).isoformat()  # noqa: E731

    async def reading(name: str = "compliance", f: Firm = firm) -> dict:
        return await board.view(s, f, actor=users[name])

    print("\n=== Nothing on file ===")
    empty = await reading()
    check("the nine, in the document's order", [m["key"] for m in empty["metrics"]], NINE)
    for metric in ("change_tracking", "artefact_coverage", "audit_readiness", "advertising", "segregation", "euin_arn",
                   "str_screening"):
        got = [v for k, v in figures(empty, metric).items() if k != "certified"]
        check(f"{metric}: not assessed, never nil", got, [None] * len(got))
    check("complaints: only the months that have fallen due are counted",
          [k for k, v in figures(empty, "complaints").items() if v is not None], ["published"])
    check("a required certificate not on file is counted as not standing", figures(empty, "euin_arn")["certified"], (0, 2))
    check("every figure that is not assessed says what is missing",
          [f"{m['key']}.{f['key']}" for m in empty["metrics"] for f in m["figures"] if not f["assessed"] and not f["missing"]], [])
    check("and traced", untraced(empty), [])

    print("\n=== 1 Change tracking ===")
    for number, title in (("SEBI/1", "Circular on grievances"), ("SEBI/2", "Circular on fees"), ("SEBI/3", "Circular on adverts")):
        await regulatory_changes.record_change(s, firm, R.COMPLIANCE, by="neha", issuer="sebi", source_reference=number,
                                               title=title, issued_on=day(-30), received_on=day(-20), document="Filed C-1",
                                               owner="Neha Rao")
    refs = {c["source_reference"]: c["reference"] for c in (await regulatory_changes.overview(s, firm))["changes"]}

    async def step(source: str, **terms):
        await regulatory_changes.record_step(s, firm, R.COMPLIANCE, by="neha", change=refs[source], **terms)

    for source in ("SEBI/1", "SEBI/2"):
        await step(source, kind="read", on=day(-18))
    await step("SEBI/1", kind="impact", impact="procedure_change", note="The grievance procedure changes", on=day(-17))
    await step("SEBI/1", kind="procedure", procedure="Grievance procedure", document="Procedure v2", on=day(-10))
    await step("SEBI/2", kind="impact", impact="procedure_change", note="The fee procedure changes", on=day(-17), due_on=day(-1))

    print("\n=== 2 Obligations grid ===")
    module_key = sorted(compliance_artefacts.READERS)[0]
    for key, frequency, active in ((module_key, "per_event", True), ("manual.done", "annual", True),
                                   ("manual.none", "annual", True), ("manual.off", "annual", False)):
        s.add(WSPRule(firm_id=firm.id, rule_key=key, obligation=f"Obligation {key}", designated_role="Compliance",
                      supervisory_activity="Check", frequency=frequency, evidence_description="A file", is_active=active))
    await s.flush()
    await compliance_program.record_evidence(s, firm, R.COMPLIANCE, by="neha", rule_key="manual.done", document="File note 7")

    print("\n=== 3 Audit readiness ===")
    await audit_findings.open_engagement(s, firm, neha, kind="annual_audit", by_whom="Old auditor", period_from=day(-1100),
                                         period_to=day(-740), opened_on=day(-700), document="Letter 1", sample_frame=["fees"])
    ready = await audit_findings.open_engagement(s, firm, neha, kind="annual_audit", by_whom="Iyer & Co", period_from=day(-400),
                                                 period_to=day(-40), opened_on=day(-5), document="Letter 2", sample_frame=["fees"])
    s.add(FeeReview(firm_id=firm.id, year_label="LAST", year_start=today - timedelta(days=400), year_end=today - timedelta(days=40),
                    as_of=today - timedelta(days=20), summary={}, families=[], run_by="omar", run_at=utcnow() - timedelta(days=20)))
    home = Household(id=uuid.uuid4(), firm_id=firm.id, name="The Sharmas")
    s.add(home)
    await s.flush()
    for seq, drawn, reviewed in ((1, 15, True), (2, 0, False)):
        rec = AdviceRecommendation(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, category="investment",
                                   recommendation="x", facts="x", data_as_of=today, assumption_version="v", recommended_on=today,
                                   recorded_by="a", recorded_by_role="adviser", alternatives=[])
        sample = AdviceAudit(id=uuid.uuid4(), firm_id=firm.id, seq=seq, drawn_on=today - timedelta(days=drawn),
                             period_from=today - timedelta(days=100), period_to=today - timedelta(days=50), population=1,
                             sample=[str(rec.id)], drawn_by="neha")
        s.add_all([rec, sample])
        await s.flush()
        if reviewed:
            s.add(AdviceAuditResult(firm_id=firm.id, audit_id=sample.id, recommendation_id=rec.id, outcome="clean", findings=[],
                                    checks={}, reviewed_on=today - timedelta(days=10), recorded_by="neha"))
    for title, due in (("Late finding", -1), ("Closed finding", 10)):
        await audit_findings.add_finding(s, firm, neha, audit=ready.reference, title=title, words="Something was found here.",
                                         document="Report p.1", owner="Omar", due_on=today + timedelta(days=due), found_on=day(-4))
    made = {f["title"]: f["reference"] for f in await audit_findings.findings(s, firm, neha)}
    await audit_findings.record_finding_step(s, firm, omar, finding=made["Closed finding"], kind="remediation",
                                             note="Put right", document="Evidence 1")
    await audit_findings.record_finding_step(s, firm, vik, finding=made["Closed finding"], kind="closed", note="Checked the evidence")

    print("\n=== 4 Advertisements ===")
    async def approve(title: str, text: str, follows=None) -> AdDecision:
        got = await ad_approval.submit(s, firm, asha, title=title, text=text, channel="website",
                                       **({"supersedes_id": follows} if follows else {}))
        sid = next(r["id"] for r in got["submissions"] if r["title"] == title)
        await ad_approval.decide(s, firm, neha, submission_id=sid, decision="approved", reason="Read and agreed")
        row = (await s.execute(select(AdDecision).where(AdDecision.submission_id == uuid.UUID(sid)))).scalars().one()
        await s.refresh(row)        # SQLite hands a time back without its zone: every row is read the same way
        return row

    first = await approve("Piece one", "We give fee-only advice to families.")
    second = await approve("Piece two", "Meet our team at the office.")

    async def place(name: str, approval, text=None):
        await ad_library.record_placement(s, firm, R.COMPLIANCE, by="neha", place=name, channel="website", seen_on=day(-1),
                                          evidence="Screenshot 1", approval_id=str(approval.id), text=text)

    await place("Home page", first, "We give fee-only advice to families.")
    await place("About page", first, "We give the finest advice to families.")
    await place("Team page", second)
    await ad_library.record_step(s, firm, R.COMPLIANCE, by="neha", approval_id=str(second.id), kind="withdraw",
                                 reason="The team changed")
    old = await approve("Piece three", "Our office is open on weekdays.")
    old.created_at = (utcnow() - timedelta(days=40)).replace(tzinfo=None)
    await s.flush()
    await ad_library.set_period(s, firm, R.COMPLIANCE, by="neha", days=30, reason="Marketing policy section 4")

    print("\n=== 5 Complaints ===")
    complaints_made = (("Scores answered", "scores", -40), ("Email open", "email", -30), ("Email done", "email", -10),
                       ("Scores silent", "scores", -30))
    for who, source, received in complaints_made:
        await complaints.record_complaint(s, firm, R.COMPLIANCE, by="neha", complainant=who, source=source, category="service_delay",
                                          summary="The statement arrived late again.", received_on=day(received),
                                          scores_reference="SCORES-1" if source == "scores" else None, reference=who[:40])

    async def complaint_step(ref: str, kind: str, on: int, **terms):
        await complaints.record_event(s, firm, R.COMPLIANCE, by="neha", complaint=ref, kind=kind, happened_on=day(on), **terms)

    await complaint_step("Scores answered", "atr_filed", -30, reference="ATR-1")
    await complaint_step("Scores answered", "resolved", -25, outcome="upheld", note="Statement sent")
    await complaint_step("Email done", "resolved", -2, outcome="upheld", note="Statement sent")
    due = [i for i in (await compliance_calendar.overview(s, firm))["items"]
           if i["obligation"] == "complaints_monthly" and i["state"] == "overdue"]

    print("\n=== 6 Segregation ===")
    mandates, homes = {}, {}
    for name in ("Asha", "Bala", "Chitra"):
        h = home if name == "Asha" else Household(id=uuid.uuid4(), firm_id=firm.id, name=f"{name} family")
        s.add(h)
        await s.flush()
        person = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=f"{name} Person")
        s.add(person)
        await s.flush()
        m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name=f"{name} mandate", mandate_type="advisory",
                    suitability={}, constraints={})
        s.add(m)
        await s.flush()
        mandates[name], homes[name] = m, h
    for name in ("Asha", "Bala"):
        await capacity_register.record(s, firm, R.COMPLIANCE, by="neha", mandate_id=str(mandates[name].id),
                                       capacity="investment_adviser", agreement_signed_on=day(-60), document="Signed agreement")
    s.add(GroupEntity(firm_id=firm.id, name="Group Distributors", relationship_to_firm="sister", holds_arn=True, arn="ARN-1",
                      source_document="Group chart", recorded_by="neha"))
    s.add(GroupTrail(firm_id=firm.id, household_id=home.id, entity_name="Group Distributors", kind="earns",
                     statement_on=today - timedelta(days=30), source_document="Commission statement", recorded_by="neha"))
    await s.flush()

    print("\n=== 7 EUIN and certificates ===")
    account = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandates["Asha"].id, name="Folio")
    regular = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="REG", name="Regular fund", asset_class="equity",
                         values_tags={"fund_plan": "regular"})
    direct = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="DIR", name="Direct fund", asset_class="equity",
                        values_tags={"fund_plan": "direct"})
    s.add_all([account, regular, direct])
    await s.flush()
    orders = []
    for inst in (regular, regular, regular, direct):
        o = Order(id=uuid.uuid4(), firm_id=firm.id, account_id=account.id, instrument_id=inst.id, mandate_id=mandates["Asha"].id,
                  side="buy", quantity=1, status="filled", history=[], lineage={})
        s.add(o)
        orders.append(o)
    await s.flush()
    for o, terms in ((orders[0], {"euin": "E123456", "arn": "ARN-1"}), (orders[1], {"execution_only": True})):
        await india_agreements.record_euin(s, firm, R.COMPLIANCE, by="neha", order_id=str(o.id), document="Order form", **terms)
    await adviser_certification.record(s, firm, R.COMPLIANCE, by="neha", user_id=str(asha.id), kind="nism_xa",
                                       certificate_number="XA-1", issued_on=day(-100), expires_on=day(900), status="valid",
                                       document="Certificate")

    print("\n=== 8 STR and screening ===")
    for suspicion, reported in ((20, 18), (30, None)):
        s.add(AmlInvestigation(firm_id=firm.id, household_id=home.id, detected_on=today - timedelta(days=suspicion),
                               status="reported" if reported else "open", suspicion_on=today - timedelta(days=suspicion),
                               reported_on=today - timedelta(days=reported) if reported else None,
                               report_reference="STR-1" if reported else None,
                               steps=[{"step": "suspicion_formed"}], opened_by="neha"))
    case = OnboardingCase(id=uuid.uuid4(), firm_id=firm.id, prospect_name="New family", registration_type="individual")
    s.add(case)
    await s.flush()
    s.add(OnboardingParty(firm_id=firm.id, case_id=case.id, role="owner", legal_name="Screened Before",
                          screened_at=utcnow() - timedelta(days=9), screening_status="hit",
                          screening_hits=[{"category": "pep", "matched_name": "Screened Before"}, {"category": "sanctions", "matched_name": "S Before"}]))
    s.add(ScreeningListUpdate(firm_id=firm.id, list_key="pep", version="v2", published_on=today - timedelta(days=3),
                              source_document="Notification", recorded_by="neha", created_at=utcnow() - timedelta(days=3)))
    s.add(OnboardingParty(firm_id=firm.id, case_id=case.id, role="joint_owner", legal_name="Screened After",
                          screened_at=utcnow(), screening_status="clear", screening_hits=[]))
    await s.flush()

    print("\n=== 9 Training ===")
    for person, held, again in (("Neha Rao", -30, None), ("Omar Khan", -400, -35)):
        await pmla_supervision.record_training(s, firm, neha, people=person, subject="aml", covered="Mule accounts",
                                               held_on=day(held), delivered_by="Neha Rao", document="Attendance sheet",
                                               **({"next_due_on": day(again)} if again else {}))
    staff = len(await tasks.staff(s, firm.id))

    print("\n=== Each figure against a hand count ===")
    before = await everything(s)
    got = await reading()
    check("reading writes nothing", await everything(s) == before, True)
    check("every figure is the sum of its records", untraced(got), [])
    check("1 change tracking", figures(got, "change_tracking"), {"read": (2, 3), "updated": (1, 2)})
    check("1 the overdue update is the miss", records(got, "change_tracking", "miss"), [refs["SEBI/2"]])
    grid = await compliance_program.grid(s, firm_id=firm.id, role=R.COMPLIANCE)
    standing = sum(1 for r in grid if r["is_active"] and r["state"] == "current")
    check("2 coverage", figures(got, "artefact_coverage"), {"automated": (1, 3), "current": (standing, 3)})
    check("2 the stale attestation is a miss", "manual.none" in records(got, "artefact_coverage", "miss"), True)
    check("3 audit readiness", figures(got, "audit_readiness"),
          {"fee": (1, 2), "sample": (1, 2), "files": (1, 2), "closed": (1, 2)})
    check("4 advertisements", figures(got, "advertising"), {"covered": (2, 3), "wording": (1, 2), "reviewed": (0, 1)})
    check("4 the withdrawn, changed and expired are misses", len(records(got, "advertising", "miss")), 3)
    got5 = figures(got, "complaints")
    check("5 complaints", {k: got5[k] for k in ("scores", "in_time", "internal")},
          {"scores": (1, 2), "in_time": (2, 4), "internal": (1, 2)})
    check("5 months due and none recorded", (got5["published"], len(due) > 0), ((0, len(due)), True))
    check("5 no internal target until the firm records one", "target" in got5, False)
    # The folio added for section 7 came after Asha's capacity was recorded, so that one is due for review.
    check("6 segregation", figures(got, "segregation"),
          {"recorded": (2, 3), "reviewed": (1, 2), "exceptions": (1, 2), "cased": (0, 1)})
    # The group company's ARN has no validity on file, and the order's EUIN is nobody's on record.
    check("7 EUIN and certificates", figures(got, "euin_arn"), {"euin": (2, 3), "certified": (1, 2), "numbers": (0, 1), "matched": (0, 1)})
    check("8 STR and screening", figures(got, "str_screening"), {"str": (1, 2), "decided": (0, 2), "delta": (1, 2)})
    screen = (await india_scoreboard.screening(s, firm, [case]))["data"]
    check("8 the hits are the onboarding scoreboard's", (screen["alerts"], screen["alerts"] - screen["open"]), (2, 0))
    check("9 training", figures(got, "training"), {"aml": (1, staff), "compliance": (0, staff)})

    print("\n=== The firm's own days ===")
    await complaints.set_targets(s, firm, actor=neha, target_days=14, reason="Service policy")
    month = due[-1]
    await compliance_calendar.record_filing(s, firm, by="neha", obligation="complaints_monthly", period=month["period"],
                                            reference="Website page 12", filed_on=None)
    await approve("Piece three again", "Our office is open on weekdays.")
    carried = (await audit_findings.not_carried(s, firm))
    seg = next(c for c in carried if c["source_kind"] == "segregation")
    await audit_findings.add_finding(s, firm, neha, source_kind="segregation", source_id=seg["source_id"], owner="Omar",
                                     due_on=today + timedelta(days=30))
    later = await reading()
    check("5 the internal target is the firm's", figures(later, "complaints")["target"], (1, 2))
    check("5 a month recorded late is still not in time", figures(later, "complaints")["published"][0], 0)
    check("4 a standing approval of the same words is the re-review", figures(later, "advertising")["reviewed"], (1, 1))
    check("6 the exception has its case", figures(later, "segregation")["cased"], (1, 1))
    check("and still traced", untraced(later), [])
    check("no target, benchmark or verdict is said",
          [w for w in ("healthy", "on target", "compliant") if w in board.said(later).lower()], [])

    print("\n=== Who reads what ===")
    lead, ops_, admin = await reading("lead"), await reading("ops"), await reading("admin")
    check("a branch leader reads all but the grid", lead["left_out"], ["Artefact coverage"])
    check("operations reads the nine", [m["key"] for m in ops_["metrics"]], NINE)
    check("an administrator does not read the AML measure", admin["left_out"], ["STR and screening clocks"])
    check("suspicious reports are compliance's alone", [sorted(figures(r, "str_screening")) for r in (lead, ops_)],
          [["decided", "delta"], ["decided", "delta"]])
    check("and none of their records reaches another role",
          [i for r in (lead, ops_) for i in by_key(r)["str_screening"]["items"] if i["record"].startswith("Determination")], [])
    check("the sample is left to its readers", sorted(figures(ops_, "audit_readiness")), ["closed", "fee"])
    for name in ("adviser", "para", "pm", "res", "client"):
        await refused(f"the module refuses {name}", reading(name), "read by compliance")
    await refused("another firm's person", reading("other"), "read by compliance")

    def ex(name: str, f: Firm = firm) -> ToolExecutors:
        return ToolExecutors(s, users[name].id, users[name].role, f.id)

    answer = await ex("compliance").read_compliance_scoreboard({})
    check("the tool answers with the figures", ("2 of 3" in answer["message"], len(answer["metrics"])), (True, 9))
    check("long lists are bounded and counted",
          [m["key"] for m in answer["metrics"] if len(m["rows"]) > 40 or "rows_more" not in m or "items" in m], [])
    await refused("the tool refuses an adviser", ex("adviser").read_compliance_scoreboard({}), "read by compliance")

    api = FastAPI()
    api.include_router(routes.router)
    who = {"user": neha}

    async def same_session():
        yield s

    api.dependency_overrides[get_db] = same_session
    api.dependency_overrides[get_current_user] = lambda: who["user"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as http:
        for name, want in (("compliance", 200), ("lead", 200), ("ops", 200), ("admin", 200), ("adviser", 403), ("para", 403),
                           ("pm", 403), ("res", 403), ("client", 403)):
            who["user"] = users[name]
            check(f"route: {name}", (await http.get("/api/compliance-scoreboard")).status_code, want)

    print("\n=== Another firm, and another market ===")
    theirs = await reading("other", other)
    names = " ".join(i["record"] for m in theirs["metrics"] for i in m["items"])
    check("another firm reads none of it", [w for w in ("Sharma", "Screened", "Neha", "Omar", "Home page") if w in names], [])
    elsewhere = await reading("kiwi", kiwi)
    check("a firm outside India is told it is India's", (elsewhere["applies"], elsewhere["metrics"], elsewhere["message"]),
          (False, [], board.NOT_INDIA))


async def demonstration(s) -> None:
    print("\n=== The demonstration firm ===")
    firm = await india_demo.build(s, quotes=None)
    await s.commit()
    actor = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == R.COMPLIANCE))).scalars().first()
    before = await everything(s)
    got = await board.view(s, firm, actor=actor)
    check("it reads the nine", ([m["key"] for m in got["metrics"]], untraced(got)), (NINE, []))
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
            async with async_sessionmaker(db, expire_on_commit=False)() as s:
                await part(s)
        finally:
            await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
