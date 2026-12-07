"""The mock audit on the Indian demonstration firm (B-576, L200-7 India section 10). Every record is INVENTED and says so.

What the exercise finds, each recorded through the module that owns it, dated from the firm's day:

  a stale risk profile   answers older than the firm's stated refresh cycle, for a household that had no questionnaire
  an uncited fact        a recommendation naming a product with nothing on file, beside one that is cited; compliance draws
                         both as a file sample and records the finding on the first
  two stale pages        a second web page with the earlier disclosure block, beside the one the library seed recorded
  a day-19 response      a SCORES complaint answered on day 19: inside the 21 days, past the firm's internal 14
  the findings           an internal pre-audit review with its sample frame and requests, and each of the above on the findings
                         register with an owner and a day; the segregation exception (the seeded trail household) as its case;
                         the day-19 one closed by a second person
  the rest               the full-population fee recalculation, an outcome on a monitoring alert the seed decided, and the
                         binder frozen over this financial year to today

Left out, because only a person records it from a real document or it would need money to move: any regulator's action, any
remediation of the trail or the live pages, a conduct flag, and the changed-bank and regular-switch scenarios.

Only the demonstration firm. Each part is written only where its own record is not on file and nothing a person recorded
stands in its place; a part that is refused is named in `skipped` and the rest goes on. No holding, cash, lot, order,
transaction or price is written. Safe to run twice. Called by `seed.india_demo_backfill`.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import select

from app.aurea_core import (ad_library, advice_citations, advice_file, advice_practice, audit_binder, audit_findings,
                            complaints, fee_review, firm_time, markets, pre_advice, profile_refresh, risk_profile,
                            segregation_control, surveillance_cases)
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.advice_file import AdviceRecommendation
from app.models.audit_binder import AuditBinderSnapshot
from app.models.audit_findings import AuditEngagement, AuditFinding
from app.models.complaints import Complaint
from app.models.fee_review import FeeReview
from app.models.graph import Household
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.risk_assessment import RiskAssessment
from app.models.surveillance_cases import CaseEntry
from seed import india_ad_library, india_pmla

SLUG = "india-demo"
BY = "seed: India mock audit (demonstration)"
SAYS = "Demonstration (invented):"
FILED = "Invented demonstration record: no such document exists"
AUDIT_DOC = "Invented demonstration scoping note for the mock audit: no such document exists"
SECOND_PAGE = "About us page, website (demonstration)"
SEEDED_PAGES = ("Services page, website (demonstration)", SECOND_PAGE)
GROUP_COMPANY = "Demonstration Distribution Private Limited (invented)"     # the trail household's, from the batch C seed
SCORES_REF = "SIM-SCORES-DAY19 (simulated)"
RESPONSE_DAY = 19
FRAME = ("agreements", "risk_profiles", "suitability", "fees", "consents", "complaints", "advertisements", "segregation")


class _Seed:
    def __init__(self, s, firm, users: dict, skipped: list[str]):
        self.s, self.firm, self.users, self.skipped = s, firm, users, skipped
        self.today = firm_time.today(firm)

    def ago(self, days: int):
        return self.today - timedelta(days=days)

    def ahead(self, days: int):
        return self.today + timedelta(days=days)

    async def has(self, model, *where) -> bool:
        return bool((await self.s.execute(select(model.id).where(model.firm_id == self.firm.id, *where).limit(1))).first())


async def add(s, firm, skipped: list[str] | None = None) -> int:
    """How many records were written."""
    if firm.slug != SLUG or (firm.settings or {}).get("demonstration") is not True or markets.code(firm.jurisdiction) != "IN":
        return 0
    skipped = [] if skipped is None else skipped
    people = (await s.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True)).order_by(User.email))).scalars().all()
    users: dict[str, User] = {}
    for u in people:
        users.setdefault(str(u.role), u)
    if not {"compliance", "adviser", "branch_leader"} <= set(users):
        skipped.append("Mock audit: compliance, an adviser and a branch leader are not all on file.")
        return 0
    seed = _Seed(s, firm, users, skipped)
    written = 0
    for label, part in (("The stale risk profile", _stale_profile), ("The advice file sample", _advice),
                        ("The second stale page", _stale_page), ("The day-19 response", _response),
                        ("The fee recalculation", _fees), ("The mock audit and its findings", _audit),
                        ("The monitoring outcome", _outcome), ("The frozen binder", _binder)):
        try:
            async with s.begin_nested():
                written += await part(seed)
        except Exception as exc:  # noqa: BLE001 - one part refused leaves the others, and is named
            skipped.append(f"{label}: {type(exc).__name__}: {str(exc)[:300]}")
    return written


async def _stale_profile(c: _Seed) -> int:
    held = profile_refresh.cycle(c.firm)
    if held is None or await c.has(RiskAssessment, RiskAssessment.completed_by == BY):
        return 0
    rows = await profile_refresh.profiles(c.s, c.firm)
    if any(r["state"] == "overdue" for r in rows):
        return 0                                # one is already past its date: nothing is added to show it
    # Only a household with no questionnaire at all, so no answers a person gave are stood over.
    answered = set((await c.s.execute(select(RiskAssessment.household_id).where(RiskAssessment.firm_id == c.firm.id))).scalars().all())
    homes = sorted(((r["household"], r["household_id"]) for r in rows if r["state"] == "not_taken"))
    home = None
    for _, household_id in homes:
        found = await c.s.get(Household, uuid.UUID(str(household_id)))
        if found.id not in answered:
            home = found
            break
    if home is None:
        c.skipped.append("The stale risk profile: every household with a mandate has a questionnaire on file.")
        return 0
    answers = {q["key"]: q["options"][1] for q in risk_profile.QUESTIONS}
    row = await risk_profile.submit(c.s, home.id, answers, firm_id=c.firm.id, by=BY, role="adviser")
    row.completed_at = utcnow() - timedelta(days=held["months"] * 31 + 45)
    await c.s.flush()
    return 1


async def _products(c: _Seed) -> tuple[str | None, str | None]:
    """A product with research or product records on file, and one with none."""
    cited = uncited = None
    for inst in (await c.s.execute(select(Instrument).where(Instrument.firm_id == c.firm.id).order_by(Instrument.symbol))).scalars().all():
        try:
            found = await advice_citations.prepare(c.s, c.firm.id, [inst.symbol], on=c.ago(1))
        except advice_citations.CitationError:
            continue
        if advice_citations.state(found) == "cited":
            cited = cited or inst.symbol
        else:
            uncited = uncited or inst.symbol
        if cited and uncited:
            break
    return cited, uncited


async def _advice(c: _Seed) -> int:
    if not advice_practice.applies(c.firm) or await c.has(AdviceRecommendation, AdviceRecommendation.recorded_by == BY):
        return 0
    home = None
    for h in (await c.s.execute(select(Household).where(Household.firm_id == c.firm.id, Household.left_on.is_(None))
                                .order_by(Household.name.desc()))).scalars().all():
        mandates = await pre_advice.adviser_mandates(c.s, c.firm, h.id)
        if mandates and not await pre_advice.household_refusal(c.s, c.firm, h.id):
            home = h
            if h.name == "The Sharma Family":
                break
    cited, uncited = await _products(c)
    if home is None or uncited is None:
        c.skipped.append("The advice file sample: no household free to be advised, or no product with nothing on file.")
        return 0
    adviser = c.users["adviser"]
    made: list[tuple[str, str]] = []
    # Made yesterday, so the records read are the ones on file by then.
    for symbol, words, state in ((uncited, "Hold the allocation to this product at its present weight", "not_cited"),
                                 (cited, "Add the monthly saving to this product for the long-horizon goal", "cited")):
        if symbol is None:
            continue
        out = await advice_file.record_recommendation(
            c.s, c.firm.id, recorded_by=BY, role="adviser", by_user=adviser.id, household_id=home.id, category="investment",
            recommendation=f"{SAYS} {words} ({symbol}).",
            facts=f"{SAYS} the rationale describes the product's cost and role, as discussed at the review.",
            alternatives=[{"option": "Leave the money in the liquid fund", "why_rejected": "The goal is more than seven years out"}],
            recommended_on=c.ago(1), product_records=[symbol])
        made.append((str(out["id"]), state))
    compliance = c.users["compliance"]
    by = f"{compliance.full_name} ({BY})"
    view = await advice_practice.record_draw(c.s, c.firm, role="compliance", by=by, size=None, since=c.ago(1), until=c.ago(1))
    audit = view["audits"][0]
    drawn = {f["recommendation_id"] for f in audit["files"]}
    for rid, state in made:
        if rid not in drawn:
            continue
        findings = [] if state == "cited" else [{"item": "product_facts", "words":
                    f"{SAYS} the rationale states a fact about the product that no record on the file evidences."}]
        await advice_practice.record_result(c.s, c.firm, role="compliance", by=by, audit_id=audit["audit_id"], recommendation_id=rid,
                                            outcome="finding" if findings else "met", findings=findings)
    return len(made) + 1


async def _stale_page(c: _Seed) -> int:
    lib = await ad_library.load(c.s, c.firm)
    if any(p.place == SECOND_PAGE for p in lib.places):
        return 0
    versions = sorted((b for b in lib.blocks if b.name == india_ad_library.BLOCK), key=lambda b: b.version)
    if not versions or versions[-1].body != india_ad_library.CURRENT or versions[0].body != india_ad_library.EARLIER:
        return 0                                # the block is no longer the demonstration's, so nothing is called old
    await ad_library.record_placement(c.s, c.firm, UserRole.COMPLIANCE, by=BY, place=SECOND_PAGE, channel="website",
                                      seen_on=c.ago(2), evidence=FILED,
                                      text=f"{SAYS} who we are and how we work with families. {india_ad_library.EARLIER}")
    return 1


async def _response(c: _Seed) -> int:
    if not complaints.applies(c.firm) or await c.has(Complaint, Complaint.scores_reference == SCORES_REF):
        return 0
    home = (await c.s.execute(select(Household).where(Household.firm_id == c.firm.id, Household.name == "The Iyer Family"))).scalar_one_or_none()
    by = f"{c.users['compliance'].full_name} ({BY})"
    received = c.ago(40)
    out = await complaints.record_complaint(
        c.s, c.firm, UserRole.COMPLIANCE, by=by, complainant="A demonstration complainant (invented)", source="scores",
        category="service_delay", received_on=received, household_id=home.id if home else None, scores_reference=SCORES_REF,
        summary=f"{SAYS} a request for a capital gains statement was not answered.", document=FILED)
    answered = received + timedelta(days=RESPONSE_DAY)
    for kind, on, extra in (("acknowledged", received + timedelta(days=1), {}),
                            ("atr_filed", answered, {"reference": "SIM-ATR-DAY19 (simulated)"}),
                            ("resolved", answered, {"outcome": "upheld", "note": f"{SAYS} the statement was sent and the delay explained."})):
        await complaints.record_event(c.s, c.firm, UserRole.COMPLIANCE, by=by, complaint=out["recorded"], kind=kind, happened_on=on, **extra)
    return 1


async def _fees(c: _Seed) -> int:
    if await c.has(FeeReview):
        return 0
    await fee_review.run(c.s, c.firm.id, UserRole.COMPLIANCE, by=f"{c.users['compliance'].full_name} ({BY})")
    return 1


async def _engagement(c: _Seed) -> tuple[AuditEngagement | None, int]:
    reviews = (await c.s.execute(select(AuditEngagement).where(
        AuditEngagement.firm_id == c.firm.id, AuditEngagement.kind == "internal_review"))).scalars().all()
    if reviews:                                 # ours, or a person's own, which is left to them
        return next((r for r in reviews if r.document == AUDIT_DOC), None), 0
    actor = c.users["compliance"]
    row = await audit_findings.open_engagement(
        c.s, c.firm, actor, kind="internal_review", by_whom=f"{SAYS} the firm's own mock audit team", period_from=c.ago(250),
        period_to=c.ago(22), opened_on=c.ago(21), sample_frame=list(FRAME), document=AUDIT_DOC)
    step = audit_findings.record_engagement_step
    await step(c.s, c.firm, actor, audit=row.reference, kind="request", happened_on=c.ago(20), due_on=c.ago(13),
               note=f"{SAYS} the standing records for the sample frame.", document=FILED)
    await step(c.s, c.firm, actor, audit=row.reference, kind="response", happened_on=c.ago(19), answers=1,
               note=f"{SAYS} the registers were read out as they stood.", document=FILED)
    await step(c.s, c.firm, actor, audit=row.reference, kind="request", happened_on=c.ago(5), due_on=c.ahead(5),
               note=f"{SAYS} evidence of what was done about each finding.", document=FILED)
    return row, 1


async def _audit(c: _Seed) -> int:
    if not audit_findings.applies(c.firm):
        return 0
    review, written = await _engagement(c)
    if review is None:
        return written
    actor, adviser, leader = c.users["compliance"], c.users["adviser"], c.users["branch_leader"]

    async def held(source_kind: str, ref: str) -> bool:
        return await c.has(AuditFinding, AuditFinding.source_kind == source_kind, AuditFinding.source_ref == ref)

    async def finding(**terms):
        return await audit_findings.add_finding(c.s, c.firm, actor, audit=review.reference, **terms)

    # What the file sample found, carried in: only the seed's own results.
    mine = {str(r) for r in (await c.s.execute(select(AdviceRecommendation.id).where(
        AdviceRecommendation.firm_id == c.firm.id, AdviceRecommendation.recorded_by == BY))).scalars().all()}
    results = await _result_ids(c, mine)
    for item in await audit_findings.not_carried(c.s, c.firm):
        if item["source_kind"] == "advice_audit" and item["source_id"].split(":")[0] in results:
            await finding(source_kind="advice_audit", source_id=item["source_id"], owner=adviser.full_name, due_on=c.ahead(14))
            written += 1
        elif item["source_kind"] == segregation_control.SOURCE_KIND and GROUP_COMPANY in item["title"]:
            await finding(source_kind=item["source_kind"], source_id=item["source_id"], owner=actor.full_name, due_on=c.ahead(21))
            written += 1

    overdue = [r for r in await profile_refresh.profiles(c.s, c.firm) if r["state"] == "overdue"]
    if overdue and not await held("audit", "mock-audit:risk-profile"):
        r = overdue[0]
        await finding(source_ref="mock-audit:risk-profile", owner=adviser.full_name, found_on=c.ago(12), due_on=c.ahead(10),
                      title=f"{SAYS} risk profile past its refresh date, {r['household']}"[:200],
                      words=f"{SAYS} the answers of {r['answered_on']} were due for refresh on {r['due_on']}.", document=FILED)
        written += 1
    lib = await ad_library.load(c.s, c.firm)
    old = [p for p in lib.place_rows() if p["place"] in SEEDED_PAGES and p["state"] != "removed" and p["earlier_blocks"]]
    if old and not await held("audit", "mock-audit:stale-pages"):
        await finding(source_ref="mock-audit:stale-pages", owner=actor.full_name, found_on=c.ago(9), due_on=c.ahead(7),
                      title=f"{SAYS} {len(old)} live page(s) carry an earlier disclosure block",
                      words=f"{SAYS} the sweep found the earlier wording on: {'; '.join(p['place'] for p in old)}.", document=FILED)
        written += 1
    target = ((c.firm.settings or {}).get("complaints") or {}).get("target_days")
    if target and await c.has(Complaint, Complaint.scores_reference == SCORES_REF) and not await held("audit", "mock-audit:day-19"):
        row = await finding(source_ref="mock-audit:day-19", owner=actor.full_name, found_on=c.ago(8), due_on=c.ahead(6),
                            title=f"{SAYS} a SCORES response went out on day {RESPONSE_DAY}",
                            words=f"{SAYS} inside the limit, and too close to it for the firm.", document=FILED)
        await audit_findings.record_finding_step(
            c.s, c.firm, actor, finding=row.reference, kind="remediation", happened_on=c.ago(3), document=FILED,
            note=f"{SAYS} the firm's internal target of day {target} is on the complaints register.")
        await audit_findings.record_finding_step(
            c.s, c.firm, leader, finding=row.reference, kind="closed", happened_on=c.ago(2),
            note=f"{SAYS} checked that the internal target is recorded.")
        written += 1
    return written


async def _result_ids(c: _Seed, recommendations: set[str]) -> set[str]:
    from app.models.advice_audit import AdviceAuditResult

    rows = (await c.s.execute(select(AdviceAuditResult).where(AdviceAuditResult.firm_id == c.firm.id))).scalars().all()
    return {str(r.id) for r in rows if str(r.recommendation_id) in recommendations}


async def _outcome(c: _Seed) -> int:
    """What became of one alert the seed itself decided, as its own record shows: substantiated where the escalation was
    reported, not substantiated where it was closed. An undecided alert, or one still under investigation, is left."""
    if await c.has(CaseEntry):
        return 0
    from app.models.aml_monitoring import AmlInvestigation

    decisions = sorted((await surveillance_cases.standing_decisions(c.s, c.firm.id)).values(), key=lambda d: d.alert_key)
    for d in decisions:
        if d.decided_by != india_pmla.COMPLIANCE:
            continue
        result = "not_substantiated"
        if d.decision == "escalated":
            inv = await c.s.get(AmlInvestigation, d.investigation_id) if d.investigation_id else None
            if inv is None or inv.status == "open" or inv.opened_by != india_pmla.COMPLIANCE:
                continue
            result = "substantiated" if inv.status == "reported" else "not_substantiated"
        why = ("the escalation ended in a recorded report." if result == "substantiated"
               else "the movements are explained by the documents on the household's file.")
        await surveillance_cases.record_outcome(c.s, c.firm, by=india_pmla.COMPLIANCE, role=UserRole.COMPLIANCE, subject=d.alert_key,
                                                outcome=result, reason=f"{SAYS} {why}")
        return 1
    return 0


async def _binder(c: _Seed) -> int:
    if await c.has(AuditBinderSnapshot):
        return 0
    review = (await c.s.execute(select(AuditEngagement).where(
        AuditEngagement.firm_id == c.firm.id, AuditEngagement.document == AUDIT_DOC))).scalars().first()
    if review is None:
        return 0
    # Over this financial year to today, not the review's own period, so what the review found today is in it.
    await audit_binder.freeze(c.s, c.firm, c.users["compliance"])
    return 1


