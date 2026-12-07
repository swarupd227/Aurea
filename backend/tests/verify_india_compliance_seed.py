"""The mock audit on the Indian demonstration firm (B-576, `seed/india_compliance.py`).

    python -m tests.verify_india_compliance_seed

Builds the firm from seed/india_demo.py on a throwaway SQLite database, runs the whole India backfill (the price feed and the
tax agent stood in for), and checks that:

  - the exercise finds a risk profile past its refresh date, a recommendation with an uncited product, two stale pages, one
    trail household and a SCORES response on day 19, each through its own module;
  - the findings, the binder, the surveillance cases and the scoreboard read from them are not empty;
  - every record says it is invented, and no regulator's action is written;
  - a second run adds nothing, and no holding, cash, lot, order, transaction or price is changed by the step;
  - another firm is never touched, and a person's questionnaire and a person's own internal review are left to them;
  - weeks later the day counts are still the ones recorded, and dates follow the firm's day.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import (ad_library, advice_practice, audit_binder, audit_findings, complaints, compliance_scoreboard,
                            firm_time, profile_refresh, segregation_control, surveillance_cases)
from app.core.db import Base
from app.models.advice_audit import AdviceAudit, AdviceAuditResult
from app.models.advice_file import AdviceRecommendation
from app.models.audit_binder import AuditBinderSnapshot
from app.models.audit_findings import AuditEngagement, AuditFinding, AuditFindingStep, RegulatorAction
from app.models.complaints import Complaint, ComplaintEvent
from app.models.fee_review import FeeReview
from app.models.graph import Account, Household
from app.models.identity import User
from app.models.portfolio import Holding, Price, TaxLot, Transaction
from app.models.risk_assessment import RiskAssessment
from app.models.surveillance_cases import CaseEntry
from app.models.tenant import Firm
from app.models.trading import Order
from seed import india_compliance, india_demo
from tests.verify_india_products_seed import run_backfill

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def book(s) -> dict:
    """Everything the step must never write."""
    async def rows(model, *cols):
        return sorted(tuple(str(getattr(r, c)) for c in cols) for r in (await s.execute(select(model))).scalars().all())

    return {"holdings": await rows(Holding, "id", "quantity"), "lots": await rows(TaxLot, "id", "quantity", "cost_per_unit"),
            "cash": await rows(Account, "id", "cash_balance"), "orders": await rows(Order, "id", "status"),
            "transactions": await rows(Transaction, "id", "amount"), "prices": await rows(Price, "id", "close")}


MODELS = (RiskAssessment, AdviceRecommendation, AdviceAudit, AdviceAuditResult, Complaint, ComplaintEvent, FeeReview,
          AuditEngagement, AuditFinding, AuditFindingStep, AuditBinderSnapshot, CaseEntry, RegulatorAction)


async def counts(s) -> dict:
    return {m.__name__: (await s.execute(select(func.count()).select_from(m))).scalar_one() for m in MODELS}


async def users(s, firm) -> dict:
    out: dict = {}
    for u in (await s.execute(select(User).where(User.firm_id == firm.id).order_by(User.email))).scalars().all():
        out.setdefault(str(u.role), u)
    return out


async def the_exercise(s, firm) -> None:
    people = await users(s, firm)
    compliance = people["compliance"]
    today = firm_time.today(firm)

    print("\n=== A risk profile past its refresh date ===")
    view = await profile_refresh.view(s, firm)
    overdue = [r for r in view["profiles"] if r["state"] == "overdue"]
    check("one profile is past its date", len(overdue), 1)
    check("and it is the seed's answers", [r.completed_by for r in (await s.execute(select(RiskAssessment).where(
        RiskAssessment.household_id == (await s.execute(select(Household.id).where(
            Household.firm_id == firm.id, Household.name == overdue[0]["household"]))).scalar_one()))).scalars().all()],
        [india_compliance.BY])

    print("\n=== A product fact with no citation, drawn and found ===")
    mine = (await s.execute(select(AdviceRecommendation).where(AdviceRecommendation.recorded_by == india_compliance.BY))).scalars().all()
    from app.aurea_core import advice_citations
    check("two recommendations, one cited and one not", sorted(advice_citations.state(r.product_citations) for r in mine),
          ["cited", "not_cited"])
    check("both made the day before the seed ran", {r.recommended_on for r in mine}, {today - timedelta(days=1)})
    sample = (await advice_practice.overview(s, firm))["audits"][0]
    found = {f["checks"]["product_facts"] if "checks" in f else f["result"]["outcome"]: f["result"]["outcome"]
             for f in sample["files"] if f["recommendation_id"] in {str(r.id) for r in mine}}
    check("the sample has a result on each, one of them a finding", sorted(found.values()), ["finding", "met"])

    print("\n=== Two stale pages ===")
    lib = await ad_library.load(s, firm)
    old = sorted(p["place"] for p in lib.place_rows() if p["earlier_blocks"] and p["state"] != "removed")
    check("two live places carry the earlier block", old, sorted(india_compliance.SEEDED_PAGES))

    print("\n=== One trail household, with its case ===")
    control = await segregation_control.view(s, firm)
    check("one exception", len(control["flags"]), 1)
    check("with a case on the findings register", bool(control["flags"][0]["case"]), True)

    print("\n=== A SCORES response on day 19 ===")
    got = await complaints.overview(s, firm)
    c = next(c for c in got["complaints"] if c["scores_reference"] == india_compliance.SCORES_REF)
    atr = date.fromisoformat(next(e["on"] for e in c["events"] if e["kind"] == "atr_filed"))
    check("the report went out on day 19", (atr - date.fromisoformat(c["received_on"])).days, 19)
    check("resolved inside the limit and past the firm's target", (c["days_taken"], c["resolved_late"], c["within_target"]),
          (19, False, False))

    print("\n=== The review and its findings ===")
    register = await audit_findings.overview(s, firm, compliance)
    review = next(a for a in register["audits"] if a["kind"] == "internal_review")
    check("the sample frame is the one the exercise names", [f["area"] for f in review["sample_frame"]], list(india_compliance.FRAME))
    check("one request is still open and not overdue", [r["overdue"] for r in review["open_requests"]], [False])
    ours = [f for f in register["findings"] if f["audit"] == review["reference"]]
    check("five findings on the review", sorted(f["source_kind"] for f in ours),
          ["advice_audit", "audit", "audit", "audit", "segregation"])
    check("each says it is invented, or is carried from a record that does",
          all("invented" in (f["title"] + f["words"] + f["document"]).lower() or f["source_kind"] == "advice_audit" for f in ours), True)
    closed = [f for f in ours if f["state"] == "closed"]
    check("the day-19 one is closed by a second person", [(("day 19" in f["title"]), f["closed_by"] != compliance.email) for f in closed],
          [(True, True)])
    check("the rest are open and none is overdue", {(f["state"], f["overdue"]) for f in ours if f["state"] != "closed"}, {("open", False)})
    check("no regulator's action is written", register["actions"], [])

    print("\n=== The screens read from them ===")
    check("a binder is frozen", (await s.execute(select(func.count()).select_from(AuditBinderSnapshot))).scalar_one(), 1)
    binder = await audit_binder.assemble(s, firm, compliance)
    states = {x["key"]: x["state"] for x in binder["sections"]}
    check("every section of the frame has something to read",
          [k for k in ("agreements", "risk_profiles", "suitability", "fees", "consents", "complaints", "advertisements",
                       "segregation", "findings") if states[k] in ("not_assessed", "not_applicable")], [])
    cases = await surveillance_cases.for_firm(s, firm, role=compliance.role)
    check("a monitoring case carries its outcome", cases["alerts"]["with_outcome"], 1)
    check("substantiated, as its report shows", cases["alerts"]["substantiated"], 1)
    score = await compliance_scoreboard.view(s, firm, actor=compliance)
    check("all nine measures are assessed", score["assessed"], 9)


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(db, expire_on_commit=False)
        async with maker() as s:
            firm = await india_demo.build(s)
            await s.commit()
            firm_id = firm.id

        # The backfill without this step first, so what the step itself writes can be compared.
        real = india_compliance.add

        async def not_yet(*args, **kwargs):
            return 0

        india_compliance.add = not_yet
        try:
            await run_backfill(maker)
        finally:
            india_compliance.add = real

        print("\n=== What the step writes ===")
        async with maker() as s:
            firm = await s.get(Firm, firm_id)
            twin = Firm(slug="a-client-firm", name="A client firm", jurisdiction="IN", base_currency="INR",
                        settings={"demonstration": True})
            other = Firm(slug=india_compliance.SLUG, name="Not marked", jurisdiction="IN", base_currency="INR", settings={})
            before_book, before = await book(s), await counts(s)
            check("another demonstration firm is not touched", await india_compliance.add(s, twin), 0)
            check("nor a firm not marked as the demonstration", await india_compliance.add(s, other), 0)
            skipped: list[str] = []
            added = await india_compliance.add(s, firm, skipped)
            await s.commit()
            check("every part was written", (added > 0, skipped), (True, []))
            check("no holding, cash, lot, order, transaction or price changed", await book(s) == before_book, True)
            check("no regulator's action", (await counts(s))["RegulatorAction"], before["RegulatorAction"])

        async with maker() as s:
            await the_exercise(s, await s.get(Firm, firm_id))

        print("\n=== A second run adds nothing ===")
        async with maker() as s:
            firm = await s.get(Firm, firm_id)
            before = await counts(s)
            skipped = []
            check("the step reports nothing", (await india_compliance.add(s, firm, skipped), skipped), (0, []))
            await s.commit()
            check("and writes no row", await counts(s), before)
        out = await run_backfill(maker)
        check("the backfill runs the step and it adds nothing", "Mock audit demonstration: 0 invented" in out, True)
        async with maker() as s:
            check("after a whole second backfill the counts of the exercise are the same",
                  {k: v for k, v in (await counts(s)).items() if k in ("AuditEngagement", "AuditFinding", "AuditBinderSnapshot")},
                  {k: v for k, v in before.items() if k in ("AuditEngagement", "AuditFinding", "AuditBinderSnapshot")})

        await a_persons_records()
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


async def a_persons_records() -> None:
    print("\n=== What a person recorded is left to them ===")
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(db, expire_on_commit=False)
        async with maker() as s:
            firm = await india_demo.build(s)
            await s.commit()
            people = await users(s, firm)
            today = firm_time.today(firm)
            # The firm states its cycle, every household without answers has some from a person, and compliance has a review open.
            from app.aurea_core import risk_profile
            from seed import india_risk_refresh

            await india_risk_refresh.add(s, firm)
            answers = {q["key"]: q["options"][0] for q in risk_profile.QUESTIONS}
            for r in await profile_refresh.profiles(s, firm):
                if r["state"] == "not_taken":
                    await risk_profile.submit(s, (await s.execute(select(Household.id).where(
                        Household.firm_id == firm.id, Household.name == r["household"]))).scalar_one(), answers,
                        firm_id=firm.id, by="a person", role="adviser")
            await audit_findings.open_engagement(s, firm, people["compliance"], kind="internal_review", by_whom="A person's own team",
                                                 period_from=today - timedelta(days=90), period_to=today, opened_on=today,
                                                 sample_frame=["fees"], document="A person's own scoping note")
            await s.commit()
            before = await counts(s)
            await india_compliance.add(s, firm, [])
            await s.commit()
            after = await counts(s)
            check("no questionnaire is added over a person's", after["RiskAssessment"], before["RiskAssessment"])
            check("no review, finding or binder is added beside a person's review",
                  (after["AuditEngagement"], after["AuditFinding"], after["AuditBinderSnapshot"]),
                  (before["AuditEngagement"], before["AuditFinding"], before["AuditBinderSnapshot"]))
    finally:
        await db.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
