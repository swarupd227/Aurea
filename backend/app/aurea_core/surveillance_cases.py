"""Surveillance cases: what became of each monitoring alert and conduct flag, and the check on it (B-568).

Closing an alert or resolving a flag says the work is done; the outcome says whether what was raised was substantiated.
A person records it with a reason, when they close it or later, and for an escalated alert once its investigation is
reported or closed. It is added and never edited, and nothing is read into a case with none: it shows as not recorded.

One outcome of not substantiated in every few (the scenario book's `qa_sampling`) is drawn for a quality check when it is
recorded. The check is by someone who neither recorded the outcome nor closed the case. Overturning voids the outcome and
raises a task; an alert that was closed is open again to be decided, with the earlier decision still on record, and a
resolved flag stays resolved while its outcome is recorded again.

Alerts are compliance's and operations'; flags are compliance's and the branch leader's. No client or adviser reads any
of it. The substantiation rate is substantiated outcomes over recorded ones, with no target: none recorded is not
assessed.
"""
from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, scenario_book
from app.models.aml_monitoring import AlertDecision, AmlInvestigation
from app.models.engagement import Task
from app.models.enums import TaskStatus, UserRole
from app.models.governance import SurveillanceFlag
from app.models.graph import Household
from app.models.identity import User
from app.models.surveillance_cases import CaseEntry
from app.models.tenant import Firm
from app.provenance import ledger

OUTCOMES = ("substantiated", "not_substantiated")
CHECKS = ("upheld", "overturned")
RECORDS = {"alert": (UserRole.COMPLIANCE, UserRole.OPERATIONS), "flag": (UserRole.COMPLIANCE, UserRole.BRANCH_LEADER)}
CHECKERS = {"alert": (UserRole.COMPLIANCE,), "flag": (UserRole.COMPLIANCE, UserRole.BRANCH_LEADER)}
READERS = (UserRole.COMPLIANCE, UserRole.OPERATIONS, UserRole.BRANCH_LEADER)
TASK_SOURCE = "surveillance_qa"


class CaseError(ValueError):
    """This cannot be recorded or read, with the reason."""


def words(result: str | None) -> str:
    return (result or "not recorded").replace("_", " ")


def outcome_of(value: str | None) -> str:
    v = (value or "").strip().lower().replace(" ", "_").replace("-", "_")
    v = {"unsubstantiated": "not_substantiated"}.get(v, v)
    if v not in OUTCOMES:
        raise CaseError("The outcome is substantiated or not_substantiated.")
    return v


def state(entries: list[CaseEntry]) -> dict:
    """Where one case stands from its entries in order: the standing outcome, its check, and whether one was overturned."""
    outcome, check, overturned = None, None, False
    for e in entries:
        if e.kind == "outcome":
            outcome, check = e, None
        elif outcome is not None:          # a check speaks of the outcome standing when it was recorded
            if e.result == "overturned":
                outcome, check, overturned = None, None, True
            else:
                check = e
    return {"outcome": outcome, "check": check, "overturned": overturned}


async def _entries(session: AsyncSession, firm_id: uuid.UUID) -> dict[tuple[str, str], list[CaseEntry]]:
    out: dict = {}
    for e in (await session.execute(select(CaseEntry).where(CaseEntry.firm_id == firm_id)
                                    .order_by(CaseEntry.subject_ref, CaseEntry.number))).scalars().all():
        out.setdefault((e.subject_kind, e.subject_ref), []).append(e)
    return out


async def reopened_decisions(session: AsyncSession, firm_id: uuid.UUID) -> set[uuid.UUID]:
    """Closing decisions a quality check overturned: the alert is open again."""
    out = set()
    for (kind, _ref), entries in (await _entries(session, firm_id)).items():
        if kind != "alert":
            continue
        standing = None
        for e in entries:
            if e.kind == "outcome":
                standing = e
            elif e.result == "overturned" and standing is not None and standing.decision_id is not None:
                out.add(standing.decision_id)
    if not out:
        return out
    closed = (await session.execute(select(AlertDecision.id).where(AlertDecision.firm_id == firm_id, AlertDecision.id.in_(out),
                                                                   AlertDecision.decision == "closed"))).scalars().all()
    return set(closed)


async def standing_decisions(session: AsyncSession, firm_id: uuid.UUID) -> dict[str, AlertDecision]:
    """Alert key -> the decision that stands."""
    void = await reopened_decisions(session, firm_id)
    rows = (await session.execute(select(AlertDecision).where(AlertDecision.firm_id == firm_id)
                                  .order_by(AlertDecision.created_at))).scalars().all()
    return {d.alert_key: d for d in rows if d.id not in void}


async def outcomes(session: AsyncSession, firm_id: uuid.UUID, subject_kind: str) -> dict[str, dict]:
    """Subject -> its standing outcome, for the queue and the flag list."""
    out = {}
    for (kind, ref), entries in (await _entries(session, firm_id)).items():
        if kind != subject_kind:
            continue
        st = state(entries)
        o, c = st["outcome"], st["check"]
        if o is not None:
            out[ref] = {"outcome": o.result, "by": o.recorded_by, "on": o.recorded_on.isoformat(),
                        "check": c.result if c else ("waiting" if o.sampled else None)}
    return out


async def _subject(session: AsyncSession, firm_id: uuid.UUID, subject: str | None) -> dict:
    """A flag by its id, or an alert by its key."""
    ref = (subject or "").strip()
    try:
        flag_id = uuid.UUID(ref)
    except ValueError:
        flag_id = None
    if flag_id is not None:
        flag = await session.get(SurveillanceFlag, flag_id)
        if flag is None or flag.firm_id != firm_id:
            raise CaseError("That surveillance flag was not found.")
        return {"kind": "flag", "ref": str(flag.id), "flag": flag, "decision": None, "scenario": flag.kind or flag.category,
                "household_id": None, "closed_by": flag.resolved_by, "label": f"{flag.severity} {scenario_book.label(flag.kind or flag.category).lower()} flag"}
    decision = (await standing_decisions(session, firm_id)).get(ref)
    if decision is None:
        decision = (await session.execute(select(AlertDecision).where(AlertDecision.firm_id == firm_id, AlertDecision.alert_key == ref)
                                          .order_by(AlertDecision.created_at.desc()))).scalars().first()
        if decision is None:
            raise CaseError("No decided alert or flag by that reference: an open alert is decided first.")
        reopened = True
    else:
        reopened = False
    household = await session.get(Household, decision.household_id)
    return {"kind": "alert", "ref": ref, "flag": None, "decision": decision, "reopened": reopened, "scenario": decision.scenario,
            "household_id": decision.household_id, "closed_by": decision.decided_by,
            "label": f"{scenario_book.label(decision.scenario)}, {household.name if household else 'household'}"}


async def sample_rate(session: AsyncSession, firm_id: uuid.UUID) -> int:
    return int((await scenario_book.in_force(session, firm_id))[scenario_book.QA]["values"]["one_in"])


async def prepare_outcome(session: AsyncSession, firm: Firm, *, role, subject: str | None, outcome: str | None,
                          reason: str | None) -> dict:
    s = await _subject(session, firm.id, subject)
    if role not in RECORDS[s["kind"]]:
        who = "compliance or operations" if s["kind"] == "alert" else "compliance or a branch leader"
        raise CaseError(f"The outcome of this case is recorded by {who}.")
    result = outcome_of(outcome)
    why = (reason or "").strip()
    if len(why) < 15:
        raise CaseError("Give the reason, as you would to an examiner: what shows it, or what does not.")
    if s["kind"] == "flag" and not s["flag"].resolved:
        raise CaseError("This flag is still open: resolve it first, with the outcome.")
    if s["kind"] == "alert":
        if s["reopened"]:
            raise CaseError("A quality check reopened this alert: decide it again first.")
        d = s["decision"]
        if d.decision == "escalated":
            inv = await session.get(AmlInvestigation, d.investigation_id) if d.investigation_id else None
            if inv is not None and inv.status == "open":
                raise CaseError("Its investigation is still open: the outcome is recorded once it is reported or closed.")
    standing = state((await _entries(session, firm.id)).get((s["kind"], s["ref"]), []))["outcome"]
    if standing is not None:
        raise CaseError(f"Already recorded as {words(standing.result)} by {standing.recorded_by}. It changes only if a quality "
                        "check overturns it.")
    return {"subject": s, "result": result, "reason": why[:500]}


async def add_outcome(session: AsyncSession, firm: Firm, *, subject_kind: str, subject_ref: str, scenario: str, household_id,
                      decision_id, result: str, reason: str, by: str) -> CaseEntry:
    """The one way an outcome is written: draws it for a quality check as it is recorded."""
    one_in = await sample_rate(session, firm.id)
    sampled = False
    if result == "not_substantiated":
        before = (await session.execute(select(func.count()).select_from(CaseEntry).where(
            CaseEntry.firm_id == firm.id, CaseEntry.subject_kind == subject_kind, CaseEntry.kind == "outcome",
            CaseEntry.result == "not_substantiated"))).scalar_one()
        sampled = before % one_in == 0
    number = len((await _entries(session, firm.id)).get((subject_kind, subject_ref), [])) + 1
    row = CaseEntry(firm_id=firm.id, subject_kind=subject_kind, subject_ref=subject_ref, number=number, kind="outcome",
                    result=result, reason=reason[:500], scenario=scenario[:64], household_id=household_id, decision_id=decision_id,
                    sampled=sampled, sample_one_in=one_in, recorded_on=firm_time.today(firm), recorded_by=by)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="surveillance_outcome", actor=by,
                              content={"case": subject_kind, "ref": subject_ref, "outcome": result, "sampled": sampled})
    return row


async def record_outcome(session: AsyncSession, firm: Firm, *, by: str, **terms) -> CaseEntry:
    p = await prepare_outcome(session, firm, **terms)
    s = p["subject"]
    return await add_outcome(session, firm, subject_kind=s["kind"], subject_ref=s["ref"], scenario=s["scenario"],
                             household_id=s["household_id"], decision_id=s["decision"].id if s["decision"] else None,
                             result=p["result"], reason=p["reason"], by=by)


async def prepare_check(session: AsyncSession, firm: Firm, *, role, by: str, subject: str | None, result: str | None,
                        reason: str | None) -> dict:
    s = await _subject(session, firm.id, subject)
    if role not in CHECKERS[s["kind"]]:
        who = "compliance" if s["kind"] == "alert" else "compliance or a branch leader"
        raise CaseError(f"The quality check on this case is done by {who}.")
    entries = (await _entries(session, firm.id)).get((s["kind"], s["ref"]), [])
    st = state(entries)
    outcome = st["outcome"]
    if outcome is None:
        raise CaseError("There is no outcome on this case to check.")
    if st["check"] is not None:
        raise CaseError(f"Already checked by {st['check'].recorded_by}.")
    if by in (outcome.recorded_by, s["closed_by"]):
        raise CaseError("The check is done by someone who neither recorded the outcome nor closed the case.")
    result = {"uphold": "upheld", "overturn": "overturned"}.get((result or "").strip().lower(), (result or "").strip().lower())
    if result not in CHECKS:
        raise CaseError("The check upholds the outcome or overturns it.")
    why = (reason or "").strip()
    if len(why) < 10:
        raise CaseError("Say what was checked and why it stands or does not.")
    reopens = result == "overturned" and s["kind"] == "alert" and s["decision"].decision == "closed"
    return {"subject": s, "outcome": outcome, "result": result, "reason": why[:500], "reopens": reopens, "number": len(entries) + 1}


async def record_check(session: AsyncSession, firm: Firm, *, by: str, **terms) -> dict:
    p = await prepare_check(session, firm, by=by, **terms)
    s, o = p["subject"], p["outcome"]
    session.add(CaseEntry(firm_id=firm.id, subject_kind=s["kind"], subject_ref=s["ref"], number=p["number"], kind="qa",
                          result=p["result"], reason=p["reason"], scenario=s["scenario"][:64], household_id=s["household_id"],
                          decision_id=o.decision_id, recorded_on=firm_time.today(firm), recorded_by=by))
    if p["result"] == "overturned":
        # The task names no household and no scenario: the task list is read by people who may not read monitoring.
        owner = (await session.execute(select(User).where(User.firm_id == firm.id, User.email == o.recorded_by))).scalars().first()
        checker = (await session.execute(select(User).where(User.firm_id == firm.id, User.email == by))).scalars().first()
        session.add(Task(firm_id=firm.id, title="A quality check overturned a case outcome: open Surveillance cases",
                         status=TaskStatus.OPEN, due_date=firm_time.today(firm), source=TASK_SOURCE,
                         assigned_to=owner.id if owner else None, assigned_by=checker.id if owner and checker else None))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="surveillance_qa", actor=by,
                              content={"case": s["kind"], "ref": s["ref"], "result": p["result"], "reopens": p["reopens"]})
    return p


def _figures(cases: list[dict]) -> dict:
    """Closed cases, their outcomes and the substantiation rate. No outcome recorded is not assessed, never nought."""
    done = [c for c in cases if c["status"] != "open"]
    recorded = [c for c in done if c["outcome"]]
    yes = sum(1 for c in recorded if c["outcome"] == "substantiated")
    return {"cases": len(cases), "open": len(cases) - len(done), "decided": len(done), "with_outcome": len(recorded),
            "substantiated": yes, "not_substantiated": len(recorded) - yes, "not_recorded": len(done) - len(recorded),
            "substantiation_pct": round(100 * yes / len(recorded), 1) if recorded else None}


async def for_firm(session: AsyncSession, firm: Firm, *, role) -> dict:
    """The cases a role may read, each with its outcome and check, and the figures by scenario."""
    from app.aurea_core import txn_monitoring

    if role not in READERS:
        raise CaseError("Surveillance cases are read by compliance, operations and a branch leader.")
    entries = await _entries(session, firm.id)
    cases: list[dict] = []

    def case(kind, ref, scenario, household, status, raised_on, closed_by, **extra) -> dict:
        rows = entries.get((kind, ref), [])
        st = state(rows)
        o, c = st["outcome"], st["check"]
        return {"kind": kind, "ref": ref, "scenario": scenario, "label": scenario_book.label(scenario), "household": household,
                "status": status, "raised_on": raised_on, "closed_by": closed_by, "outcome": o.result if o else None,
                "outcome_by": o.recorded_by if o else None, "outcome_reason": o.reason if o else None,
                "sampled": bool(o and o.sampled), "check": c.result if c else None, "check_by": c.recorded_by if c else None,
                "overturned_before": st["overturned"],
                "history": [{"kind": e.kind, "result": e.result, "reason": e.reason, "by": e.recorded_by,
                             "on": e.recorded_on.isoformat()} for e in rows], **extra}

    if role in RECORDS["alert"]:
        queue = await txn_monitoring.for_firm(session, firm.id)
        names = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
        standing = await standing_decisions(session, firm.id)
        for a in queue["alerts"]:
            if a["decision"] is None:
                cases.append(case("alert", a["key"], a["scenario"], a["household"], "open", a["last_on"], None))
        for key, d in standing.items():          # from the decisions, so a case outlives the movements' window
            cases.append(case("alert", key, d.scenario, names.get(d.household_id), d.decision, (d.facts or {}).get("last_on"), d.decided_by))
    if role in RECORDS["flag"]:
        for f in (await session.execute(select(SurveillanceFlag).where(SurveillanceFlag.firm_id == firm.id)
                                        .order_by(SurveillanceFlag.created_at.desc()))).scalars().all():
            cases.append(case("flag", str(f.id), f.kind or f.category, None, "resolved" if f.resolved else "open",
                              f.created_at.date().isoformat() if f.created_at else None, f.resolved_by,
                              finding=f.finding, severity=str(f.severity)))

    by_scenario = []
    for kind, scenario in sorted({(c["kind"], c["scenario"]) for c in cases}):
        mine = [c for c in cases if c["kind"] == kind and c["scenario"] == scenario]
        by_scenario.append({"kind": kind, "scenario": scenario, "label": scenario_book.label(scenario), **_figures(mine)})
    checks = [e for rows in entries.values() for e in rows if e.kind == "qa" and e.subject_kind in {c["kind"] for c in cases}]
    waiting = [c for c in cases if c["sampled"] and c["check"] is None]
    overturned = sum(1 for e in checks if e.result == "overturned")
    cases.sort(key=lambda c: (c["sampled"] is False or c["check"] is not None, c["outcome"] is not None or c["status"] == "open",
                              c["status"] != "open"))
    return {"cases": cases, "by_scenario": by_scenario,
            "alerts": _figures([c for c in cases if c["kind"] == "alert"]) if role in RECORDS["alert"] else None,
            "flags": _figures([c for c in cases if c["kind"] == "flag"]) if role in RECORDS["flag"] else None,
            "quality": {"one_in": await sample_rate(session, firm.id), "waiting": len(waiting), "checked": len(checks),
                        "overturned": overturned, "overturned_pct": round(100 * overturned / len(checks), 1) if checks else None},
            "as_of": firm_time.today(firm).isoformat()}
