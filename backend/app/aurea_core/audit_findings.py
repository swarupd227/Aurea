"""Audits, inspections and findings (B-561, L200-7 India sections 3, 8 and 10).

Four things, each what a person recorded from a document, added and never edited:

    an audit or inspection   who is auditing or inspecting, the period, the sample frame its letter names, and its dated
                             steps: what was asked, what was sent back, the report received, concluded.
    a finding                what was found, who owns it and by when. What happens next is a step: remediation with its
                             evidence, a new owner or due day with the reason, closed, reopened. Where it stands is worked
                             from those steps and the firm's day, never set.
    closing                  by compliance or a branch leader who is not its owner and recorded none of the remediation
                             being relied on. Nothing closes without remediation evidence.
    a regulator's action     an observation, warning letter, penalty, settlement or order, with the amount only where
                             the order states one.

A finding raises a task for its owner and blocks nothing. The sample audit of advice files, the yearly fee recalculation,
a segregation exception (B-558, which closes only once the records no longer show it) and a regulator's action are carried in one at a time, by a person who names the owner and the day; each is carried once,
and what is not carried is listed. Another module adds its findings with `prepare_finding` / `add_finding` (and
`open_engagement` for its audit): `source_kind="aml_test"` is there for the independent AML test.

Compliance records; compliance, a branch leader, operations and an administrator read everything; any other member of
staff reads and works on only the findings they own. A client reads none of it. Nothing here says a file or the firm
complies with anything, and a register with no finding does not mean there is none.
"""
from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advice_practice, compliance_calendar, fee_review, firm_time, markets, tasks
from app.models.advice_audit import AdviceAudit, AdviceAuditResult
from app.models.advice_file import AdviceRecommendation
from app.models.audit_findings import (AuditEngagement, AuditEngagementStep, AuditFinding, AuditFindingStep,
                                       RegulatorAction)
from app.models.compliance_calendar import ComplianceFiling
from app.models.engagement import Task
from app.models.enums import TaskStatus
from app.models.fee_review import FeeReview, FeeReviewLine
from app.models.graph import Household
from app.models.identity import User
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = ("compliance",)
SUPERVISORS = ("compliance", "branch_leader")          # reassign, move a due day, close, reopen
READERS = ("compliance", "branch_leader", "operations", "admin")
STAFF = ("adviser", "paraplanner", "portfolio_team", "research_cio", "compliance", "branch_leader", "operations", "admin")

KINDS = {"annual_audit": "Annual compliance audit", "internal_review": "Internal pre-audit review",
         "aml_test": "Independent AML test", "iaasb": "IAASB inspection", "sebi": "SEBI inspection",
         "amc": "AMC or AMFI due-diligence visit", "exchange": "Exchange or depository inspection", "other": "Other"}
AREAS = {"agreements": "Agreements", "risk_profiles": "Risk profiles", "suitability": "Suitability files",
         "fees": "Fee computations", "consents": "Consent registry", "complaints": "Complaint register",
         "advertisements": "Advertisement approvals", "segregation": "Segregation register",
         "certifications": "Certifications and registration", "aml": "AML programme", "other": "Other"}
ENGAGEMENT_STEPS = {"request": "Request received", "response": "Response sent", "report": "Report received",
                    "concluded": "Concluded"}
SOURCES = {"audit": "Audit or inspection", "advice_audit": "Advice file sample", "fee_review": "Fee recalculation",
           "regulator_action": "Regulator's action", "aml_test": "AML test", "segregation": "Segregation check"}
CARRIED = ("advice_audit", "fee_review", "regulator_action", "segregation")       # what a person carries in from a record held here
FINDING_STEPS = {"remediation": "Remediation recorded", "reassigned": "New owner", "due_changed": "New due day",
                 "closed": "Closed", "reopened": "Reopened"}
ACTIONS = {"observation": "Observation", "warning_letter": "Warning letter", "penalty": "Penalty",
           "settlement": "Settlement", "suspension": "Suspension", "cancellation": "Cancellation",
           "debarment": "Debarment", "other": "Other"}
AMOUNT_ACTIONS = ("penalty", "settlement")
TASK_SOURCE = "audit_finding"
NOT_APPLICABLE = "The audit and findings register is kept for a firm holding an Indian licence."
NOT_NONE = "No finding on file does not mean there is none, and nothing here says the firm complies with anything."
REFUSED_RECORD = "Audits, findings and a regulator's actions are recorded by compliance."


class FindingError(ValueError):
    """This cannot be recorded or read, with the reason."""


def applies(firm: Firm | None) -> bool:
    return firm is not None and compliance_calendar.applies(firm)


def _check(firm: Firm) -> None:
    if not applies(firm):
        raise FindingError(NOT_APPLICABLE)


def _may(actor: User | None, roles: tuple, words: str) -> None:
    if actor is None or str(actor.role) not in roles:
        raise FindingError(words)


def _text(value: Any, label: str, limit: int, *, least: int = 4) -> str:
    said = str(value or "").strip()
    if len(said) < least:
        raise FindingError(label)
    if len(said) > limit:
        raise FindingError(f"Keep it to {limit} characters: {label[0].lower()}{label[1:]}")
    return said


def _optional(value: Any, label: str, limit: int) -> str | None:
    return None if not str(value or "").strip() else _text(value, label, limit, least=1)


def _day(value: Any, label: str) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise FindingError(f"{label} must be a date, YYYY-MM-DD.")


def _past(value: Any, label: str, today: date) -> date:
    day = _day(value, label) or today
    if day > today:
        raise FindingError(f"{label} cannot be in the future.")
    return day


def _key(value: Any, table: dict, label: str) -> str:
    key = str(value or "").strip().lower().replace(" ", "_").replace("-", "_")
    if key not in table:
        raise FindingError(f"{label} is one of: {', '.join(table)}.")
    return key


def _flag(value: Any) -> bool | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        return value
    said = str(value).strip().lower()
    if said in ("yes", "true"):
        return True
    if said in ("no", "false"):
        return False
    raise FindingError("Adverse is yes or no, as the report states it, or left out where it does not say.")


async def _reference(session: AsyncSession, model, firm_id: uuid.UUID, prefix: str, year: int) -> str:
    head = f"{prefix}-{year}-"
    n = (await session.execute(select(func.count()).select_from(model).where(
        model.firm_id == firm_id, model.reference.like(f"{head}%")))).scalar_one()
    return f"{head}{n + 1:04d}"


async def _all(session: AsyncSession, model, firm_id: uuid.UUID, *order) -> list:
    return list((await session.execute(select(model).where(model.firm_id == firm_id).order_by(*order))).scalars().all())


# ── An audit or inspection ───────────────────────────────────────────────────

async def engagement(session: AsyncSession, firm_id: uuid.UUID, named: Any) -> AuditEngagement:
    """One audit by its reference or id."""
    said = str(named or "").strip()
    for row in await _all(session, AuditEngagement, firm_id, AuditEngagement.reference):
        if said.upper() == row.reference or said == str(row.id):
            return row
    raise FindingError("That audit or inspection is not on file; give its reference from read_audit_findings.")


def _frame(given: Any) -> list[dict]:
    out, seen = [], set()
    if isinstance(given, str):
        given = [p for p in (x.strip() for x in given.split(",")) if p]
    for item in given or []:
        area, note = (item.get("area"), item.get("note")) if isinstance(item, dict) else (item, None)
        key = _key(area, AREAS, "A sample-frame area")
        if key in seen:
            raise FindingError(f"{AREAS[key]} is named twice in the sample frame.")
        seen.add(key)
        out.append({"area": key, "note": _optional(note, "What the letter asks for", 300)})
    return out


async def prepare_engagement(session: AsyncSession, firm: Firm, actor: User, *, kind: Any = None, by_whom: Any = None,
                             period_from: Any = None, period_to: Any = None, opened_on: Any = None, sample_frame: Any = None,
                             document: Any = None, auditor_membership: Any = None) -> dict:
    _check(firm)
    _may(actor, RECORDERS, REFUSED_RECORD)
    today = firm_time.today(firm)
    start, end = _day(period_from, "period_from"), _day(period_to, "period_to")
    if start is None or end is None or start > end:
        raise FindingError("Give the period it covers, period_from to period_to.")
    if _key(kind, KINDS, "The kind") == "aml_test":      # B-573: the test is independent of the officers it tests
        from app.aurea_core import pmla_supervision

        why = pmla_supervision.not_independent(firm, str(by_whom or ""))
        if why:
            raise FindingError(why)
    return {"kind": _key(kind, KINDS, "The kind"),
            "by_whom": _text(by_whom, "Say who is auditing or inspecting.", 200, least=2),
            "auditor_membership": _optional(auditor_membership, "The auditor's membership number, as stated", 120),
            "period_from": start, "period_to": end, "opened_on": _past(opened_on, "opened_on", today),
            "sample_frame": _frame(sample_frame),
            "document": _text(document, "Name the engagement letter or notice it rests on.", 300)}


async def open_engagement(session: AsyncSession, firm: Firm, actor: User, **terms) -> AuditEngagement:
    p = await prepare_engagement(session, firm, actor, **terms)
    row = AuditEngagement(firm_id=firm.id, reference=await _reference(session, AuditEngagement, firm.id, "AUD", p["opened_on"].year),
                          recorded_by=actor.email, **p)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="audit_opened", actor=actor.email, content={
        "audit": row.reference, "kind": row.kind, "by_whom": row.by_whom, "period_from": row.period_from.isoformat(),
        "period_to": row.period_to.isoformat(), "sample_frame": [f["area"] for f in row.sample_frame], "document": row.document})
    return row


async def _steps_of(session: AsyncSession, engagement_id: uuid.UUID) -> list[AuditEngagementStep]:
    return list((await session.execute(select(AuditEngagementStep).where(AuditEngagementStep.engagement_id == engagement_id)
                                       .order_by(AuditEngagementStep.seq))).scalars().all())


async def prepare_engagement_step(session: AsyncSession, firm: Firm, actor: User, *, audit: Any = None, kind: Any = None,
                                  note: Any = None, document: Any = None, happened_on: Any = None, due_on: Any = None,
                                  answers: Any = None) -> dict:
    _check(firm)
    _may(actor, RECORDERS, REFUSED_RECORD)
    row = await engagement(session, firm.id, audit)
    key = _key(kind, ENGAGEMENT_STEPS, "The step")
    steps = await _steps_of(session, row.id)
    day = _past(happened_on, "happened_on", firm_time.today(firm))
    due = _day(due_on, "due_on")
    if due and key != "request":
        raise FindingError("A due day belongs to a request.")
    request = None
    if key == "response":
        try:
            number = int(str(answers))
        except (TypeError, ValueError):
            raise FindingError("Say which request it answers, by the request's step number (answers).")
        request = next((s for s in steps if s.seq == number and s.kind == "request"), None)
        if request is None:
            raise FindingError(f"Step {number} of {row.reference} is not a request.")
        if day < request.happened_on:
            raise FindingError("A response cannot be dated before the request it answers.")
    elif answers not in (None, ""):
        raise FindingError("Only a response answers a request.")
    if key == "concluded" and any(s.kind == "concluded" for s in steps):
        raise FindingError(f"{row.reference} is already recorded as concluded.")
    return {"engagement": row, "seq": len(steps) + 1, "kind": key, "happened_on": day, "due_on": due, "request": request,
            "words": _text(note, "Say what was asked, sent, reported or concluded.", 2000),
            "document": _text(document, "Name the letter, mail or report and where it is filed.", 300)}


async def record_engagement_step(session: AsyncSession, firm: Firm, actor: User, **terms) -> AuditEngagementStep:
    p = await prepare_engagement_step(session, firm, actor, **terms)
    row = AuditEngagementStep(firm_id=firm.id, engagement_id=p["engagement"].id, seq=p["seq"], kind=p["kind"],
                              happened_on=p["happened_on"], due_on=p["due_on"],
                              answers_seq=p["request"].seq if p["request"] else None, words=p["words"],
                              document=p["document"], recorded_by=actor.email)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="audit_step_recorded", actor=actor.email, content={
        "audit": p["engagement"].reference, "step": row.seq, "kind": row.kind, "on": row.happened_on.isoformat(),
        "document": row.document})
    return row


# ── What a record here found (carried in by a person) ────────────────────────

async def _advice_sources(session: AsyncSession, firm: Firm) -> list[dict]:
    rows = (await session.execute(select(AdviceAuditResult, AdviceAudit, Household.name).join(
        AdviceAudit, AdviceAudit.id == AdviceAuditResult.audit_id).join(
        AdviceRecommendation, AdviceRecommendation.id == AdviceAuditResult.recommendation_id).join(
        Household, Household.id == AdviceRecommendation.household_id).where(
        AdviceAuditResult.firm_id == firm.id).order_by(AdviceAudit.seq, AdviceAuditResult.reviewed_on, AdviceAuditResult.id))).all()
    out = []
    for result, audit, household in rows:
        for i, found in enumerate(result.findings or []):
            ref = f"{result.id}:{i + 1}"
            out.append({"source_kind": "advice_audit", "source_id": ref, "source_ref": ref,
                        "title": f"{advice_practice.ITEMS.get(found['item'], found['item'])}: {household}"[:200],
                        "words": found["words"], "found_on": result.reviewed_on,
                        "document": f"Advice audit sample {audit.seq}, reviewed {result.reviewed_on.isoformat()}"})
    return out


async def _fee_sources(session: AsyncSession, firm: Firm) -> list[dict]:
    """The lines of each year's latest recalculation, less those a person already explained."""
    latest: dict[str, FeeReview] = {}
    for review in await _all(session, FeeReview, firm.id, FeeReview.run_at, FeeReview.id.desc()):
        latest[review.year_label] = review
    decided = await fee_review._decisions(session, firm.id) if latest else {}
    out = []
    for review in latest.values():
        for line in await fee_review._lines(session, firm.id, review.id):
            decision = decided.get(line.fingerprint)
            if decision is not None and decision.decision == "explained":
                continue
            label = fee_review.LINE_KINDS.get(line.kind, (line.kind,))[0]
            out.append({"source_kind": "fee_review", "source_id": str(line.id), "source_ref": line.fingerprint,
                        "title": f"Fee recalculation {review.year_label}, {label.lower()}: {line.family}"[:200],
                        "words": line.detail, "found_on": review.as_of,
                        "document": f"Fee recalculation of {review.year_label} run on {review.as_of.isoformat()}"})
    return out


async def _action_sources(session: AsyncSession, firm: Firm) -> list[dict]:
    return [{"source_kind": "regulator_action", "source_id": str(a.id), "source_ref": str(a.id),
             "title": f"{ACTIONS[a.kind]}: {a.authority} {a.reference}"[:200], "words": a.words, "found_on": a.dated_on,
             "document": a.document, "engagement_id": a.engagement_id}
            for a in await _all(session, RegulatorAction, firm.id, RegulatorAction.dated_on, RegulatorAction.id)]


async def _segregation_sources(session: AsyncSession, firm: Firm) -> list[dict]:
    from app.aurea_core import segregation_control

    return await segregation_control.sources(session, firm)


_SOURCE_READERS = {"advice_audit": _advice_sources, "fee_review": _fee_sources, "regulator_action": _action_sources,
                   "segregation": _segregation_sources}


async def not_carried(session: AsyncSession, firm: Firm) -> list[dict]:
    """What the records here found that no finding carries yet."""
    held = {(k, r) for k, r in (await session.execute(select(AuditFinding.source_kind, AuditFinding.source_ref).where(
        AuditFinding.firm_id == firm.id, AuditFinding.source_ref.is_not(None)))).all()}
    out = []
    for kind in CARRIED:
        out += [s for s in await _SOURCE_READERS[kind](session, firm) if (kind, s["source_ref"]) not in held]
    return out


# ── A finding ────────────────────────────────────────────────────────────────

async def prepare_finding(session: AsyncSession, firm: Firm, actor: User, *, owner: Any = None, due_on: Any = None,
                          title: Any = None, words: Any = None, document: Any = None, found_on: Any = None,
                          source_kind: Any = None, source_id: Any = None, source_ref: Any = None, audit: Any = None,
                          adverse: Any = None) -> dict:
    """Every check a finding passes, nothing written.

    `source_id` carries in what a record here found (`advice_audit`, `fee_review`, `regulator_action`, `segregation`, ids from
    `not_carried`): its title, words, day and document are taken unless given. Any other source gives its own, with an
    optional `source_ref` under which the same finding is added once.
    """
    _check(firm)
    _may(actor, RECORDERS, REFUSED_RECORD)
    kind = _key(source_kind or "audit", SOURCES, "The source")
    taken: dict = {}
    if kind in CARRIED:
        if source_id in (None, ""):
            raise FindingError("Say which record's finding is carried in (source_id, from read_audit_findings).")
        found = next((s for s in await _SOURCE_READERS[kind](session, firm) if s["source_id"] == str(source_id).strip()), None)
        if found is None:
            raise FindingError(f"That is not a finding of the {SOURCES[kind].lower()} here; take its id from read_audit_findings.")
        taken, source_ref = found, found["source_ref"]
    elif source_id not in (None, ""):
        raise FindingError("source_id carries in an advice audit, fee recalculation, regulator's action or segregation exception.")
    ref = _optional(source_ref, "The source reference", 240)
    if ref is not None:
        already = (await session.execute(select(AuditFinding.reference).where(
            AuditFinding.firm_id == firm.id, AuditFinding.source_kind == kind, AuditFinding.source_ref == ref))).scalar_one_or_none()
        if already:
            raise FindingError(f"That is already on the register as {already}.")
    row = await engagement(session, firm.id, audit) if audit not in (None, "") else (
        await session.get(AuditEngagement, taken["engagement_id"]) if taken.get("engagement_id") else None)
    today = firm_time.today(firm)
    found_day = _past(found_on or taken.get("found_on"), "found_on", today)
    due = _day(due_on, "due_on")
    if due is None:
        raise FindingError("Give the day it is due to be put right (due_on).")
    if due < found_day:
        raise FindingError("The due day cannot be before the day it was found.")
    if not str(owner or "").strip():
        raise FindingError("Name who owns it.")
    try:
        person = await tasks.staff_named(session, firm.id, str(owner))
    except tasks.TaskError as exc:
        raise FindingError(str(exc))
    return {"source_kind": kind, "source_ref": ref, "engagement": row, "owner": person, "found_on": found_day, "due_on": due,
            "title": _text(title or taken.get("title"), "Give the finding a short title.", 200),
            "words": _text(words or (taken.get("words") or "")[:2000], "Say what was found.", 2000, least=8),
            "document": _text(document or taken.get("document"), "Name the report, letter or file note it rests on.", 300),
            "adverse": _flag(adverse), "today": today}


async def _task(session: AsyncSession, firm: Firm, reference: str) -> list[Task]:
    return list((await session.execute(select(Task).where(
        Task.firm_id == firm.id, Task.source == TASK_SOURCE, Task.status == TaskStatus.OPEN,
        Task.title.like(f"Remediate {reference}:%")))).scalars().all())


def _add_task(session: AsyncSession, firm: Firm, actor: User, finding: AuditFinding, owner_id: uuid.UUID, due: date) -> None:
    session.add(Task(firm_id=firm.id, title=f"Remediate {finding.reference}: {finding.title}"[:tasks.TITLE_MAX],
                     detail="Record the remediation and its evidence on the finding; someone else closes it.",
                     due_date=due, source=TASK_SOURCE, assigned_to=owner_id, assigned_by=actor.id))


async def add_finding(session: AsyncSession, firm: Firm, actor: User, **terms) -> AuditFinding:
    """Add one finding, with a task for its owner. The one way any module puts a finding on the register."""
    p = await prepare_finding(session, firm, actor, **terms)
    row = AuditFinding(
        firm_id=firm.id, reference=await _reference(session, AuditFinding, firm.id, "FND", p["today"].year),
        engagement_id=p["engagement"].id if p["engagement"] else None, source_kind=p["source_kind"], source_ref=p["source_ref"],
        title=p["title"], words=p["words"], adverse=p["adverse"], owner_id=p["owner"].id, owner_name=p["owner"].full_name,
        found_on=p["found_on"], due_on=p["due_on"], document=p["document"], recorded_by=actor.email)
    session.add(row)
    await session.flush()
    _add_task(session, firm, actor, row, p["owner"].id, row.due_on)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="audit_finding_recorded", actor=actor.email, content={
        "finding": row.reference, "source": row.source_kind, "audit": p["engagement"].reference if p["engagement"] else None,
        "title": row.title, "owner": p["owner"].email, "due_on": row.due_on.isoformat(), "adverse": row.adverse,
        "document": row.document})
    return row


def standing(finding: AuditFinding, steps: list[AuditFindingStep], today: date) -> dict:
    """Where a finding stands, worked from its steps: its owner and due day now, and its state."""
    owner_id, owner_name, due, closed = finding.owner_id, finding.owner_name, finding.due_on, None
    remedies: list[AuditFindingStep] = []
    for s in steps:
        if s.kind == "reassigned":
            owner_id, owner_name = s.owner_id, s.owner_name
        elif s.kind == "due_changed":
            due = s.due_on
        elif s.kind == "remediation":
            remedies.append(s)
        elif s.kind == "closed":
            closed = s
        elif s.kind == "reopened":
            closed, remedies = None, []
    state = "closed" if closed else "awaiting_closure" if remedies else "open"
    overdue = closed is None and due < today
    return {"owner_id": owner_id, "owner": owner_name, "due_on": due, "state": state, "overdue": overdue,
            "days_over": (today - due).days if overdue else None, "closed": closed, "remedies": remedies}


async def _finding(session: AsyncSession, firm_id: uuid.UUID, named: Any) -> tuple[AuditFinding, list[AuditFindingStep]]:
    said = str(named or "").strip()
    for row in await _all(session, AuditFinding, firm_id, AuditFinding.reference):
        if said.upper() == row.reference or said == str(row.id):
            steps = (await session.execute(select(AuditFindingStep).where(AuditFindingStep.finding_id == row.id)
                                           .order_by(AuditFindingStep.seq))).scalars().all()
            return row, list(steps)
    raise FindingError("That finding is not on file; give its reference from read_audit_findings.")


def _may_not_close(actor: User, now: dict) -> str | None:
    """Why this person may not close it, if they may not."""
    if str(actor.role) not in SUPERVISORS:
        return "A finding is closed by compliance or a branch leader."
    if not now["remedies"]:
        return "Nothing is closed without remediation evidence on file."
    if actor.id == now["owner_id"]:
        return "You own this finding. A second person closes it."
    if any(r.recorded_by_id == actor.id for r in now["remedies"]):
        return "You recorded its remediation. A second person closes it."
    return None


async def prepare_finding_step(session: AsyncSession, firm: Firm, actor: User, *, finding: Any = None, kind: Any = None,
                               note: Any = None, document: Any = None, happened_on: Any = None, owner: Any = None,
                               due_on: Any = None) -> dict:
    _check(firm)
    _may(actor, STAFF, "A finding is worked on by the firm's staff.")
    row, steps = await _finding(session, firm.id, finding)
    today = firm_time.today(firm)
    now = standing(row, steps, today)
    key = _key(kind, FINDING_STEPS, "The step")
    supervisor = str(actor.role) in SUPERVISORS
    if key == "remediation":
        if not supervisor and actor.id != now["owner_id"]:
            # Somebody else's finding reads as not found to them, as it does on the register.
            if str(actor.role) not in READERS:
                raise FindingError("That finding is not on file; give its reference from read_audit_findings.")
            raise FindingError("Remediation is recorded by the finding's owner, compliance or a branch leader.")
    elif not supervisor:
        raise FindingError("Only compliance or a branch leader changes a finding's owner or due day, closes or reopens it.")
    if now["closed"] and key != "reopened":
        raise FindingError(f"{row.reference} is closed. Reopen it first.")
    if key == "reopened" and not now["closed"]:
        raise FindingError(f"{row.reference} is not closed.")
    person, due = None, None
    if key == "reassigned":
        try:
            person = await tasks.staff_named(session, firm.id, str(owner or ""))
        except tasks.TaskError as exc:
            raise FindingError(str(exc))
        if person.id == now["owner_id"]:
            raise FindingError(f"{person.full_name} already owns it.")
    elif key == "due_changed":
        due = _day(due_on, "due_on")
        if due is None or due == now["due_on"]:
            raise FindingError("Give the new due day (due_on).")
        if due < row.found_on:
            raise FindingError("The due day cannot be before the day it was found.")
    elif key == "closed":
        why = _may_not_close(actor, now)
        if why is None and row.source_kind == "segregation":
            from app.aurea_core import segregation_control

            why = await segregation_control.still_shown(session, firm, row.source_ref)
        if why:
            raise FindingError(why)
    day = _past(happened_on, "happened_on", today)
    last = max([row.found_on, *(s.happened_on for s in steps if s.kind in ("remediation", "closed", "reopened"))]
               if key in ("closed", "reopened") else [row.found_on])
    if day < last:
        raise FindingError(f"It cannot be dated before {last.isoformat()}.")
    words = _text(note, {"remediation": "Say what was done.", "closed": "Say what was checked before closing it.",
                         "reopened": "Say why it is reopened."}.get(key, "Say why it changes."), 2000)
    filed = (_text(document, "Name the evidence of what was done and where it is filed.", 300) if key == "remediation"
             else _optional(document, "The document", 300))
    return {"finding": row, "now": now, "seq": len(steps) + 1, "kind": key, "happened_on": day, "words": words,
            "document": filed, "owner": person, "due_on": due}


async def record_finding_step(session: AsyncSession, firm: Firm, actor: User, **terms) -> AuditFindingStep:
    p = await prepare_finding_step(session, firm, actor, **terms)
    finding, key, now = p["finding"], p["kind"], p["now"]
    row = AuditFindingStep(
        firm_id=firm.id, finding_id=finding.id, seq=p["seq"], kind=key, happened_on=p["happened_on"], words=p["words"],
        document=p["document"], owner_id=p["owner"].id if p["owner"] else None,
        owner_name=p["owner"].full_name if p["owner"] else None, due_on=p["due_on"], recorded_by_id=actor.id,
        recorded_by=actor.email)
    session.add(row)
    if key == "reopened":
        _add_task(session, firm, actor, finding, now["owner_id"], now["due_on"])
    else:
        for task in await _task(session, firm, finding.reference):
            if key == "closed":
                task.status = TaskStatus.DONE
            elif key == "reassigned":
                task.assigned_to, task.assigned_by = p["owner"].id, actor.id
            elif key == "due_changed":
                task.due_date = p["due_on"]
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="audit_finding_step", actor=actor.email, content={
        "finding": finding.reference, "step": row.seq, "kind": key, "on": row.happened_on.isoformat(),
        "owner": p["owner"].email if p["owner"] else None, "due_on": p["due_on"].isoformat() if p["due_on"] else None,
        "document": row.document})
    return row


# ── A regulator's action ─────────────────────────────────────────────────────

async def prepare_action(session: AsyncSession, firm: Firm, actor: User, *, kind: Any = None, authority: Any = None,
                         reference: Any = None, dated_on: Any = None, amount: Any = None, note: Any = None,
                         document: Any = None, audit: Any = None) -> dict:
    _check(firm)
    _may(actor, RECORDERS, REFUSED_RECORD)
    key = _key(kind, ACTIONS, "The kind")
    if _day(dated_on, "dated_on") is None:
        raise FindingError("Give the date on the order or letter (dated_on).")
    money = None
    if amount not in (None, ""):
        if key not in AMOUNT_ACTIONS:
            raise FindingError("An amount is recorded on a penalty or a settlement.")
        try:
            money = round(float(str(amount).replace(",", "")), 2)
        except ValueError:
            raise FindingError("Give the amount as the order states it.")
        if not 0 < money < 1e15:
            raise FindingError("Give the amount as the order states it.")
    who = _text(authority, "Name the authority.", 120, least=2)
    ref = _text(reference, "Give the order's or letter's own number.", 160, least=2)
    for a in await _all(session, RegulatorAction, firm.id, RegulatorAction.dated_on):
        if a.kind == key and a.reference.lower() == ref.lower() and a.authority.lower() == who.lower():
            raise FindingError("That order or letter is already on file.")
    return {"kind": key, "authority": who, "reference": ref, "dated_on": _past(dated_on, "dated_on", firm_time.today(firm)),
            "amount": money, "words": _text(note, "Say what it says.", 2000, least=8),
            "document": _text(document, "Say where the order or letter is filed.", 300),
            "engagement": await engagement(session, firm.id, audit) if audit not in (None, "") else None}


async def record_action(session: AsyncSession, firm: Firm, actor: User, **terms) -> RegulatorAction:
    p = await prepare_action(session, firm, actor, **terms)
    audit = p.pop("engagement")
    row = RegulatorAction(firm_id=firm.id, engagement_id=audit.id if audit else None, recorded_by=actor.email, **p)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="regulator_action_recorded", actor=actor.email, content={
        "kind": row.kind, "authority": row.authority, "reference": row.reference, "dated_on": row.dated_on.isoformat(),
        "amount": float(row.amount) if row.amount is not None else None, "document": row.document})
    return row


# ── Reading ──────────────────────────────────────────────────────────────────

def _finding_view(f: AuditFinding, steps: list, audits: dict, actor: User, today: date) -> dict:
    now = standing(f, steps, today)
    return {"id": str(f.id), "reference": f.reference, "title": f.title, "words": f.words, "source_kind": f.source_kind,
            "source": SOURCES[f.source_kind], "audit": audits.get(f.engagement_id), "adverse": f.adverse,
            "owner": now["owner"], "mine": now["owner_id"] == actor.id, "found_on": f.found_on.isoformat(),
            "due_on": now["due_on"].isoformat(), "first_due_on": f.due_on.isoformat(), "state": now["state"],
            "overdue": now["overdue"], "days_over": now["days_over"], "document": f.document, "recorded_by": f.recorded_by,
            "closed_on": now["closed"].happened_on.isoformat() if now["closed"] else None,
            "closed_by": now["closed"].recorded_by if now["closed"] else None,
            "can_close": _may_not_close(actor, now) is None and now["closed"] is None,
            "steps": [{"seq": s.seq, "kind": s.kind, "label": FINDING_STEPS[s.kind], "on": s.happened_on.isoformat(),
                       "words": s.words, "document": s.document, "owner": s.owner_name,
                       "due_on": s.due_on.isoformat() if s.due_on else None, "by": s.recorded_by} for s in steps]}


async def findings(session: AsyncSession, firm: Firm, actor: User, *, source_kind: str | None = None,
                   audit_id: uuid.UUID | None = None) -> list[dict]:
    """The findings this person may read, open first and soonest due first. For the register, and for a binder or scoreboard."""
    today = firm_time.today(firm)
    audits = {a.id: a.reference for a in await _all(session, AuditEngagement, firm.id, AuditEngagement.reference)}
    steps: dict[uuid.UUID, list] = {}
    for s in await _all(session, AuditFindingStep, firm.id, AuditFindingStep.seq):
        steps.setdefault(s.finding_id, []).append(s)
    out = [_finding_view(f, steps.get(f.id, []), audits, actor, today)
           for f in await _all(session, AuditFinding, firm.id, AuditFinding.reference)
           if (source_kind is None or f.source_kind == source_kind) and (audit_id is None or f.engagement_id == audit_id)]
    if str(actor.role) not in READERS:
        out = [f for f in out if f["mine"]]
    return sorted(out, key=lambda f: (f["state"] == "closed", f["due_on"], f["reference"]))


def _filing_year(day: date) -> str:
    return compliance_calendar._fy(day.year if day.month >= 4 else day.year - 1)


async def overview(session: AsyncSession, firm: Firm, actor: User, *, reference: str | None = None) -> dict:
    """The register as this person may read it."""
    _may(actor, STAFF, "The audit and findings register is read by the firm's staff.")
    today = firm_time.today(firm)
    full = str(actor.role) in READERS
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "why": NOT_APPLICABLE, "full": full, "audits": [], "findings": [],
                "actions": [], "not_carried": []}
    rows = await findings(session, firm, actor)
    if reference:
        said = reference.strip().upper()
        audit_row = next((a for a in await _all(session, AuditEngagement, firm.id, AuditEngagement.reference)
                          if a.reference == said), None) if full else None
        rows = [f for f in rows if f["reference"] == said or (audit_row is not None and f["audit"] == audit_row.reference)]
        if not rows and audit_row is None:
            raise FindingError("Nothing on file by that reference.")
    counts = {s: sum(1 for f in rows if f["state"] == s) for s in ("open", "awaiting_closure", "closed")}
    counts["overdue"] = sum(1 for f in rows if f["overdue"])
    out = {"applies": True, "as_of": today.isoformat(), "full": full, "findings": rows, "counts": counts, "audits": [],
           "actions": [], "not_carried": [], "client_line": None, "can_record": str(actor.role) in RECORDERS,
           "kinds": KINDS, "areas": AREAS, "not_none": NOT_NONE}
    if not full:
        return out
    audits = await _all(session, AuditEngagement, firm.id, AuditEngagement.opened_on.desc(), AuditEngagement.reference.desc())
    steps: dict[uuid.UUID, list] = {}
    for s in await _all(session, AuditEngagementStep, firm.id, AuditEngagementStep.seq):
        steps.setdefault(s.engagement_id, []).append(s)
    filings = {(f.obligation, f.period): f for f in await _all(session, ComplianceFiling, firm.id, ComplianceFiling.due_on)}
    for a in audits:
        if reference and a.reference != reference.strip().upper() and not any(f["audit"] == a.reference for f in rows):
            continue
        mine = steps.get(a.id, [])
        answered = {s.answers_seq for s in mine if s.kind == "response"}
        of_it = [f for f in rows if f["audit"] == a.reference]
        filed = None
        if a.kind == "annual_audit":
            year = _filing_year(a.period_from)
            filed = [{"obligation": key, "label": compliance_calendar.BY_KEY[key].label, "period": year,
                      "filed_on": filings[(key, year)].filed_on.isoformat() if (key, year) in filings else None}
                     for key in ("compliance_audit", "audit_findings_iaasb")]
        out["audits"].append({
            "id": str(a.id), "reference": a.reference, "kind": a.kind, "kind_label": KINDS[a.kind], "by_whom": a.by_whom,
            "auditor_membership": a.auditor_membership, "period_from": a.period_from.isoformat(),
            "period_to": a.period_to.isoformat(), "opened_on": a.opened_on.isoformat(), "document": a.document,
            "sample_frame": [{**f, "label": AREAS[f["area"]]} for f in a.sample_frame or []],
            "concluded_on": next((s.happened_on.isoformat() for s in mine if s.kind == "concluded"), None),
            "open_requests": [{"seq": s.seq, "words": s.words, "due_on": s.due_on.isoformat() if s.due_on else None,
                               "overdue": bool(s.due_on and s.due_on < today)}
                              for s in mine if s.kind == "request" and s.seq not in answered],
            "steps": [{"seq": s.seq, "kind": s.kind, "label": ENGAGEMENT_STEPS[s.kind], "on": s.happened_on.isoformat(),
                       "due_on": s.due_on.isoformat() if s.due_on else None, "answers": s.answers_seq, "words": s.words,
                       "document": s.document} for s in mine],
            "findings": len(of_it), "findings_open": sum(1 for f in of_it if f["state"] != "closed"),
            "adverse": sum(1 for f in of_it if f["adverse"]), "filings": filed})
    refs = {a.id: a.reference for a in audits}
    currency = firm.base_currency or "INR"
    out["actions"] = [{"id": str(a.id), "kind": a.kind, "label": ACTIONS[a.kind], "authority": a.authority,
                       "reference": a.reference, "dated_on": a.dated_on.isoformat(),
                       "amount": float(a.amount) if a.amount is not None else None,
                       "amount_text": markets.money(float(a.amount), currency) if a.amount is not None else None,
                       "words": a.words, "document": a.document, "audit": refs.get(a.engagement_id)}
                      for a in await _all(session, RegulatorAction, firm.id, RegulatorAction.dated_on.desc(), RegulatorAction.id)]
    if str(actor.role) in SUPERVISORS:
        out["not_carried"] = [{k: (v.isoformat() if isinstance(v, date) else v) for k, v in s.items()
                               if k in ("source_kind", "source_id", "title", "words", "found_on", "document")}
                              for s in await not_carried(session, firm)]
    out["client_line"] = await advice_practice.capacity(session, firm)
    return out
