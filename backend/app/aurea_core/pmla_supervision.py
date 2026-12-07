"""The supervision layer over the PMLA programme (B-573, L200-7 India section 7).

Three records a person makes from a document, added and never edited, and one read across them:

    training      who on the staff was trained, on which typologies, when and by whom. A day it falls due again is the
                  firm's own, where it states one: no legal period is held and none is assumed.
    rehearsal     the escalation path to the Principal Officer, rehearsed: what was tried, how it went, who took part and
                  whether the suspicious report clock was tried. Refused while no Principal Officer is recorded.
    test plan     the day the firm states the next independent test of the AML programme is to open by.

The independent test itself and what it found are on the audit and findings register (`audit_findings`, kind and source
`aml_test`); it is not carried out by the Principal Officer or the Designated Director. The FIU-IND registration
reference is one of the firm's registration details (`compliance_calendar`), the administrator's. A suspicious report's
facts chronology is on its investigation (`txn_monitoring`) and is not read here.

Compliance records. Compliance, a branch leader, operations and an administrator read it all; any other member of staff
reads their own training; a client reads none of it. Nothing on file does not mean nothing was done, and nothing here
says the firm complies with anything.
"""
from __future__ import annotations

import re
import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, markets, tasks
from app.core.db import utcnow
from app.models.identity import User
from app.models.pmla_supervision import AmlTestPlan, ComplianceTraining, EscalationRehearsal
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = ("compliance",)
READERS = ("compliance", "branch_leader", "operations", "admin")
STAFF = ("adviser", "paraplanner", "portfolio_team", "research_cio", "compliance", "branch_leader", "operations", "admin")
SUBJECTS = {"aml": "AML", "compliance": "Compliance"}
RESULTS = {"passed": "Passed", "gaps": "Gaps found", "failed": "Failed"}
NOT_APPLICABLE = "AML supervision records are kept for an Indian firm."
NOT_NONE = ("What people recorded. Nothing on file does not mean it was not done, no legal period for training or testing "
            "is held, and nothing here says the firm complies with anything.")
REFUSED_RECORD = "AML training, escalation rehearsals and the test plan are recorded by compliance."


class SupervisionError(ValueError):
    """This cannot be recorded or read, with the reason."""


def applies(firm: Firm | None) -> bool:
    return firm is not None and markets.code(firm.jurisdiction) == "IN"


def registration(firm: Firm) -> dict:
    held = (firm.settings or {}).get("sebi_registration") or {}
    return {k: held.get(k) or None for k in ("fiu_ind_registration", "fiu_ind_registration_document",
                                              "principal_officer", "designated_director")}


def not_independent(firm: Firm, by_whom: str) -> str | None:
    """Why this tester cannot have carried out an independent test of the programme, if they cannot."""
    said = " ".join(str(by_whom or "").lower().split())
    for key, label in (("principal_officer", "Principal Officer"), ("designated_director", "Designated Director")):
        name = " ".join(re.split(r"[(,;]", registration(firm)[key] or "")[0].lower().split())
        if name and re.search(rf"\b{re.escape(name)}\b", said):
            return f"An independent test of the AML programme is not carried out by its own {label}."
    return None


def _check(firm: Firm, actor: User | None) -> None:
    if not applies(firm):
        raise SupervisionError(NOT_APPLICABLE)
    if actor is None or str(actor.role) not in RECORDERS:
        raise SupervisionError(REFUSED_RECORD)


def _text(value: Any, label: str, limit: int, *, least: int = 4) -> str:
    said = " ".join(str(value or "").split())
    if len(said) < least:
        raise SupervisionError(label)
    if len(said) > limit:
        raise SupervisionError(f"Keep it to {limit} characters: {label[0].lower()}{label[1:]}")
    return said


def _day(value: Any, label: str) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise SupervisionError(f"{label} must be a date, YYYY-MM-DD.")


def _held(value: Any, label: str, today: date) -> date:
    day = _day(value, label)
    if day is None:
        raise SupervisionError(f"Give the day it was held ({label}).")
    if day > today:
        raise SupervisionError("It cannot be recorded before it is held.")
    return day


def _yes_no(value: Any, ask: str) -> bool:
    if isinstance(value, bool):
        return value
    said = str(value or "").strip().lower()
    if said not in ("yes", "no", "true", "false"):
        raise SupervisionError(ask)
    return said in ("yes", "true")


async def _people(session: AsyncSession, firm: Firm, named: Any, ask: str) -> list[User]:
    names = named.split(",") if isinstance(named, str) else list(named or [])
    names = [str(n).strip() for n in names if str(n).strip()]
    if not names:
        raise SupervisionError(ask)
    out: dict[uuid.UUID, User] = {}
    for name in names:
        try:
            person = await tasks.staff_named(session, firm.id, name)
        except tasks.TaskError as exc:
            raise SupervisionError(str(exc))
        out[person.id] = person
    return list(out.values())


async def _rows(session: AsyncSession, model, firm_id: uuid.UUID, *order) -> list:
    return list((await session.execute(select(model).where(model.firm_id == firm_id).order_by(*order))).scalars().all())


# ── Training ─────────────────────────────────────────────────────────────────

async def prepare_training(session: AsyncSession, firm: Firm, actor: User, *, people: Any = None, subject: Any = None,
                           covered: Any = None, held_on: Any = None, delivered_by: Any = None, next_due_on: Any = None,
                           document: Any = None) -> dict:
    _check(firm, actor)
    kind = str(subject or "aml").strip().lower()
    if kind not in SUBJECTS:
        raise SupervisionError(f"The subject is one of: {', '.join(SUBJECTS)}.")
    who = await _people(session, firm, people, "Name who on the staff was trained.")
    day = _held(held_on, "held_on", firm_time.today(firm))
    topics = _text(covered, "Say which typologies or topics the training covered.", 500)
    due = _day(next_due_on, "next_due_on")
    if due is not None and due <= day:
        raise SupervisionError("The day it falls due again is after the day it was held.")
    held = {(r.person_id, r.subject, r.held_on, r.covered.lower())
            for r in await _rows(session, ComplianceTraining, firm.id, ComplianceTraining.held_on)}
    again = [p.full_name for p in who if (p.id, kind, day, topics.lower()) in held]
    if again:
        raise SupervisionError(f"That training is already recorded for {', '.join(again)}.")
    return {"people": who, "subject": kind, "covered": topics, "held_on": day, "next_due_on": due,
            "delivered_by": _text(delivered_by, "Say who gave the training.", 200, least=2),
            "document": _text(document, "Name the attendance record or certificate and where it is filed.", 300)}


async def record_training(session: AsyncSession, firm: Firm, actor: User, **terms) -> list[ComplianceTraining]:
    p = await prepare_training(session, firm, actor, **terms)
    rows = [ComplianceTraining(firm_id=firm.id, person_id=u.id, person_name=u.full_name, person_role=str(u.role),
                               subject=p["subject"], covered=p["covered"], held_on=p["held_on"], delivered_by=p["delivered_by"],
                               next_due_on=p["next_due_on"], document=p["document"], recorded_by=actor.email, created_at=utcnow())
            for u in p["people"]]
    session.add_all(rows)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="compliance_training_recorded", actor=actor.email, content={
        "subject": p["subject"], "covered": p["covered"], "held_on": p["held_on"].isoformat(),
        "people": [u.email for u in p["people"]], "document": p["document"]})
    return rows


# ── Escalation rehearsal ─────────────────────────────────────────────────────

async def prepare_rehearsal(session: AsyncSession, firm: Firm, actor: User, *, held_on: Any = None, scenario: Any = None,
                            result: Any = None, findings: Any = None, participants: Any = None, officer_took_part: Any = None,
                            clock_rehearsed: Any = None, next_planned_on: Any = None, document: Any = None) -> dict:
    _check(firm, actor)
    officer = registration(firm)["principal_officer"]
    if not officer:
        raise SupervisionError("The firm has no Principal Officer recorded, so there is no one to escalate to: the admin records "
                               "it with the firm's registration details (record_sebi_registration).")
    day = _held(held_on, "held_on", firm_time.today(firm))
    what = _text(scenario, "Say what was rehearsed, in a sentence.", 500, least=10)
    outcome = str(result or "").strip().lower()
    if outcome not in RESULTS:
        raise SupervisionError(f"The result is one of: {', '.join(RESULTS)}.")
    found = " ".join(str(findings or "").split()) or None
    if outcome != "passed" and (found is None or len(found) < 10):
        raise SupervisionError("Say what the rehearsal found.")
    if found and len(found) > 2000:
        raise SupervisionError("Keep the findings to 2000 characters.")
    who = await _people(session, firm, participants, "Name who on the staff took part.")
    took_part = _yes_no(officer_took_part, "Say whether the Principal Officer took part: yes or no.")
    clock = _yes_no(clock_rehearsed, "Say whether the suspicious report clock was rehearsed: yes or no.")
    nxt = _day(next_planned_on, "next_planned_on")
    if nxt is not None and nxt <= day:
        raise SupervisionError("The next rehearsal falls after this one.")
    for r in await _rows(session, EscalationRehearsal, firm.id, EscalationRehearsal.held_on):
        if r.held_on == day and r.scenario.lower() == what.lower():
            raise SupervisionError("That rehearsal is already recorded.")
    return {"held_on": day, "scenario": what, "result": outcome, "findings": found, "participants": [u.full_name for u in who],
            "principal_officer": officer[:200], "officer_took_part": took_part, "clock_rehearsed": clock, "next_planned_on": nxt,
            "document": _text(document, "Say where the rehearsal record is filed.", 300)}


async def record_rehearsal(session: AsyncSession, firm: Firm, actor: User, **terms) -> EscalationRehearsal:
    p = await prepare_rehearsal(session, firm, actor, **terms)
    row = EscalationRehearsal(firm_id=firm.id, recorded_by=actor.email, created_at=utcnow(), **p)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="escalation_rehearsal_recorded", actor=actor.email, content={
        "held_on": row.held_on.isoformat(), "result": row.result, "officer_took_part": row.officer_took_part,
        "clock_rehearsed": row.clock_rehearsed, "document": row.document})
    return row


# ── The independent test's planned day ───────────────────────────────────────

async def prepare_test_plan(session: AsyncSession, firm: Firm, actor: User, *, planned_on: Any = None, document: Any = None) -> dict:
    _check(firm, actor)
    today = firm_time.today(firm)
    day = _day(planned_on, "planned_on")
    if day is None or day < today:
        raise SupervisionError("Give the day the next test is to open by (planned_on), today or later.")
    return {"planned_on": day, "recorded_on": today,
            "document": _text(document, "Name the audit calendar or minute that sets the day.", 300)}


async def record_test_plan(session: AsyncSession, firm: Firm, actor: User, **terms) -> AmlTestPlan:
    p = await prepare_test_plan(session, firm, actor, **terms)
    row = AmlTestPlan(firm_id=firm.id, recorded_by=actor.email, created_at=utcnow(), **p)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="aml_test_planned", actor=actor.email, content={
        "planned_on": row.planned_on.isoformat(), "document": row.document})
    return row


# ── Reading ──────────────────────────────────────────────────────────────────

def _training_view(r: ComplianceTraining) -> dict:
    return {"id": str(r.id), "person": r.person_name, "role": r.person_role, "subject": r.subject, "subject_label": SUBJECTS[r.subject],
            "covered": r.covered, "held_on": r.held_on.isoformat(), "delivered_by": r.delivered_by,
            "next_due_on": r.next_due_on.isoformat() if r.next_due_on else None, "document": r.document}


async def _register(session: AsyncSession, firm: Firm, actor: User, today: date) -> tuple[list[dict], dict, list]:
    """Each member of staff with their latest training of each subject, and the counts for AML."""
    rows = await _rows(session, ComplianceTraining, firm.id, ComplianceTraining.held_on, ComplianceTraining.created_at)
    latest: dict[tuple, ComplianceTraining] = {(r.person_id, r.subject): r for r in rows}
    everyone = str(actor.role) in READERS
    people = []
    for u in await tasks.staff(session, firm.id):
        if not everyone and u.id != actor.id:
            continue
        mine = {}
        for subject in SUBJECTS:
            r = latest.get((u.id, subject))
            mine[subject] = None if r is None else {**_training_view(r), "overdue": bool(r.next_due_on and r.next_due_on < today)}
        people.append({"person": u.full_name, "role": str(u.role), **mine})
    people.sort(key=lambda p: (p["aml"] is not None and not p["aml"]["overdue"], p["role"], p["person"]))
    trained = sum(1 for p in people if p["aml"])
    counts = {"people": len(people), "aml_recorded": trained, "aml_not_recorded": len(people) - trained,
              "aml_overdue": sum(1 for p in people if p["aml"] and p["aml"]["overdue"])}
    mine_only = [r for r in rows if everyone or r.person_id == actor.id]
    return people, counts, mine_only


async def _test(session: AsyncSession, firm: Firm, actor: User, today: date) -> dict:
    from app.aurea_core import audit_findings
    from app.models.audit_findings import AuditEngagement, AuditEngagementStep

    audits = [a for a in await _rows(session, AuditEngagement, firm.id, AuditEngagement.opened_on, AuditEngagement.reference)
              if a.kind == "aml_test"]
    last = audits[-1] if audits else None
    concluded = None
    if last is not None:
        concluded = (await session.execute(select(AuditEngagementStep.happened_on).where(
            AuditEngagementStep.engagement_id == last.id, AuditEngagementStep.kind == "concluded"))).scalar_one_or_none()
    ids = {a.reference for a in audits}
    found = [f for f in await audit_findings.findings(session, firm, actor)
             if f["source_kind"] == "aml_test" or f["audit"] in ids]
    plans = await _rows(session, AmlTestPlan, firm.id, AmlTestPlan.created_at, AmlTestPlan.id)
    plan = plans[-1] if plans else None
    # A plan is met by a test opened on or after the day it was recorded.
    met = next((a.reference for a in audits if plan is not None and a.opened_on >= plan.recorded_on), None)
    return {"last": None if last is None else {
                "reference": last.reference, "by_whom": last.by_whom, "period_from": last.period_from.isoformat(),
                "period_to": last.period_to.isoformat(), "opened_on": last.opened_on.isoformat(),
                "concluded_on": concluded.isoformat() if concluded else None, "document": last.document},
            "tests": len(audits), "findings": len(found), "findings_open": sum(1 for f in found if f["state"] != "closed"),
            "findings_overdue": sum(1 for f in found if f["overdue"]),
            "open": [{k: f[k] for k in ("reference", "title", "owner", "due_on", "state", "overdue")}
                     for f in found if f["state"] != "closed"],
            "plan": None if plan is None else {
                "planned_on": plan.planned_on.isoformat(), "met_by": met, "document": plan.document,
                "overdue": met is None and plan.planned_on < today}}


def _rehearsal_view(r: EscalationRehearsal) -> dict:
    return {"id": str(r.id), "held_on": r.held_on.isoformat(), "scenario": r.scenario, "result": r.result,
            "result_label": RESULTS[r.result], "findings": r.findings, "participants": r.participants,
            "principal_officer": r.principal_officer, "officer_took_part": r.officer_took_part,
            "clock_rehearsed": r.clock_rehearsed, "next_planned_on": r.next_planned_on.isoformat() if r.next_planned_on else None,
            "document": r.document}


async def overview(session: AsyncSession, firm: Firm, actor: User) -> dict:
    """What this person may read of the supervision records."""
    if actor is None or str(actor.role) not in STAFF:
        raise SupervisionError("AML supervision records are read by the firm's staff.")
    today = firm_time.today(firm)
    full = str(actor.role) in READERS
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "why": NOT_APPLICABLE, "full": full, "people": [], "trainings": [],
                "rehearsals": [], "test": None, "registration": None}
    people, counts, rows = await _register(session, firm, actor, today)
    rehearsals = [_rehearsal_view(r) for r in reversed(await _rows(
        session, EscalationRehearsal, firm.id, EscalationRehearsal.held_on, EscalationRehearsal.created_at))] if full else []
    return {"applies": True, "as_of": today.isoformat(), "full": full, "can_record": str(actor.role) in RECORDERS,
            "people": people, "counts": counts, "trainings": [_training_view(r) for r in reversed(rows)],
            "rehearsals": rehearsals, "test": await _test(session, firm, actor, today) if full else None,
            "registration": registration(firm) if full else None, "not_none": NOT_NONE}


async def deadline_items(session: AsyncSession, firm: Firm) -> list[dict]:
    """The calendar's rows, from days a person stated only: the planned test, the next rehearsal and training falling due."""
    if not applies(firm):
        return []
    today = firm_time.today(firm)
    out = []

    def item(label: str, due: date, source: str) -> None:
        out.append({"label": label, "due": due, "source": source})

    plans = await _rows(session, AmlTestPlan, firm.id, AmlTestPlan.created_at, AmlTestPlan.id)
    if plans:
        from app.models.audit_findings import AuditEngagement

        plan = plans[-1]
        met = any(a.kind == "aml_test" and a.opened_on >= plan.recorded_on
                  for a in await _rows(session, AuditEngagement, firm.id, AuditEngagement.reference))
        if not met:
            item(f"Independent AML test to open by {plan.planned_on.isoformat()}", plan.planned_on, f"The firm's stated day: {plan.document}")
    rehearsals = await _rows(session, EscalationRehearsal, firm.id, EscalationRehearsal.held_on, EscalationRehearsal.created_at)
    if rehearsals and rehearsals[-1].next_planned_on:
        item(f"AML escalation rehearsal planned for {rehearsals[-1].next_planned_on.isoformat()}", rehearsals[-1].next_planned_on, "The day recorded with the last rehearsal")
    staff = {u.id for u in await tasks.staff(session, firm.id)}
    latest = {(r.person_id, r.subject): r for r in await _rows(
        session, ComplianceTraining, firm.id, ComplianceTraining.held_on, ComplianceTraining.created_at)}
    due: dict[tuple, list] = {}
    for r in latest.values():
        if r.person_id in staff and r.next_due_on and (r.next_due_on - today).days <= 60:
            due.setdefault((r.next_due_on, r.subject), []).append(r.person_name)
    for (day, subject), names in sorted(due.items()):
        item(f"{SUBJECTS[subject]} training falls due on {day.isoformat()}: {', '.join(sorted(names))}"[:200], day, "The day recorded with the last training")
    return out
