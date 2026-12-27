"""Access and correction requests for a New Zealand firm, on the data request register, with the Privacy Act's clock
(B-795).

A request and each step on it sit in the tables India's register uses (`models/data_protection.py`), added and never
edited. What is read against them is the Privacy Act 2020, each figure a `law_figures` row read on the page:

  the time       a decision is made and the person told as soon as reasonably practicable, and no later than 20 working
                 days after the day the request is received (ss 44, 63). The working day is the Act's own (s 7(1)): no
                 weekends, no public holidays and no day from 25 December to 15 January. Public holidays are not
                 modelled (`nz_working_days`), so a day here can fall earlier than the Act's, and that is said.
  an extension   moves the day only when the person was told of it, with the period and one of the Act's three reasons,
                 inside the original 20 working days (ss 48, 65). One told later is recorded and shown as told late: it
                 moves nothing.
  a refusal      of access names one of the grounds in sections 49 to 53. A refused correction records whether the
                 person was told they may have a statement of correction attached (s 63).
  identity       access is not marked given until someone has recorded that the requestor's identity was confirmed
                 (s 57). Only the person or their representative may ask (s 40).
  a charge       is what a person recorded was told to the requestor (s 66). No amount is worked out or judged reasonable.

Whoever looks after clients records a request, the identity check or the person's withdrawal; compliance assigns it,
extends it, decides it and marks it done. A request raises one task for compliance carrying its day. A client's own ask
from their page is a task and records nothing (`client_data_request`). Nothing here gives anybody information, corrects a
record or says a request was answered lawfully.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import data_requests as base, firm_time, law_figures, nz_registration, nz_working_days as wd
from app.models.data_protection import DataRequest, DataRequestStep
from app.models.engagement import Task
from app.models.enums import TaskStatus
from app.models.graph import Household
from app.models.identity import User
from app.models.tenant import Firm
from app.provenance import ledger

DataRequestError = base.DataRequestError
RECORDERS, DECIDERS = base.RECORDERS, base.DECIDERS
KINDS = {"access": "Access", "correction": "Correction"}
CAPACITIES = {"self": "The person", "representative": "Their representative"}
CHANNELS = ("email", "letter", "call", "in_person", "portal")
STEPS = {"identity_checked": "Identity confirmed", "assigned": "Assigned", "extended": "Time extended", "charge_told": "Charge told",
         "decided": "Decided", "fulfilled": "Done", "withdrawn": "Withdrawn by the person"}
STEP_BY = {"identity_checked": RECORDERS, "withdrawn": RECORDERS, "assigned": DECIDERS, "extended": DECIDERS,
           "charge_told": DECIDERS, "decided": DECIDERS, "fulfilled": DECIDERS}
OUTCOMES = base.OUTCOMES
STATES = base.STATES
CLOSED = base.CLOSED
EXTENSION_GROUNDS = {"large_quantity": "A large quantity of information", "consultations": "Consultations needed to decide",
                     "complexity": "The complexity of the request"}
REFUSAL_GROUNDS = {
    "s49_safety": "Section 49: the safety of, or harassment of, an individual",
    "s50_evaluative": "Section 50: evaluative material",
    "s51_security": "Section 51: security, defence and international relations",
    "s52_trade_secret": "Section 52: a trade secret",
    "s53_not_found": "Section 53: the information does not exist or cannot be found",
    "s53_not_retrievable": "Section 53: the information is not readily retrievable",
    "s53_another_person": "Section 53: unwarranted disclosure of another person's affairs",
    "s53_maintenance_of_law": "Section 53: prejudice to the maintenance of the law",
    "s53_privilege": "Section 53: legal professional privilege",
    "s53_frivolous": "Section 53: a frivolous or vexatious request",
}
STATEMENT_OFFERED = "statement_offered"
LAW = ("nz_privacy_request_days", "nz_privacy_working_day", "nz_privacy_extension", "nz_privacy_refusal_grounds",
       "nz_privacy_correction_statement", "nz_privacy_identity", "nz_privacy_charging")
CLOCK_STATES = {"running": "Working days running", "overdue": "Past its working days, no decision on record",
                "decided_in_time": "Decided inside its working days", "decided_late": "Decided after its working days",
                "withdrawn": "Withdrawn"}
NOTES = [wd.PRIVACY_ACT_SAID, "The grounds for refusing access are the Act's sections 49 to 53, as read",
         "No charge is worked out or judged reasonable", "Nothing is given to anybody or corrected from here",
         "A register as recorded: not complete"]
NOT_NZ = "This register reads the Privacy Act 2020, for a firm in New Zealand."
TASK_SOURCE = base.TASK_SOURCE


def applies(firm: Firm | None) -> bool:
    return nz_registration.is_nz(firm)


def response_days(today: date) -> int:
    return int(law_figures.value("nz_privacy_request_days", today))


def due_of(received: date, steps: list[DataRequestStep], today: date) -> dict:
    """The day a decision is due: 20 Privacy Act working days after receipt, moved only by an extension the person was told
    of inside that time."""
    original = wd.add_privacy_act_working_days(received, response_days(today))
    due, extension = original, None
    for s in sorted((s for s in steps if s.step == "extended"), key=lambda s: (s.on, s.created_at)):
        in_time = s.on <= original
        extension = {"told_on": s.on.isoformat(), "until": s.until.isoformat() if s.until else None, "ground": s.ground,
                     "ground_label": EXTENSION_GROUNDS.get(s.ground or ""), "told_in_time": in_time}
        if in_time and s.until and s.until > due:
            due = s.until
    return {"original_due_on": original, "due_on": due, "extension": extension}


def clock_of(r: DataRequest, steps: list[DataRequestStep], today: date) -> dict:
    d = due_of(r.received_on, steps, today)
    due = d["due_on"]
    decided = next((s for s in sorted(steps, key=lambda s: (s.on, s.created_at)) if s.step == "decided"), None)
    withdrawn = next((s for s in steps if s.step == "withdrawn"), None)
    if decided is not None:
        late = decided.on > due
        state, left, over = ("decided_late" if late else "decided_in_time"), None, (wd.privacy_act_working_days_between(due, decided.on) if late else None)
    elif withdrawn is not None:
        state, left, over = "withdrawn", None, None
    elif today > due:
        state, left, over = "overdue", None, wd.privacy_act_working_days_between(due, today)
    else:
        state, left, over = "running", wd.privacy_act_working_days_between(today, due), None
    return {"state": state, "label": CLOCK_STATES[state], "days": response_days(today), "due_on": due.isoformat(),
            "original_due_on": d["original_due_on"].isoformat(), "extended": due != d["original_due_on"], "extension": d["extension"],
            "working_days_left": left, "working_days_over": over, "decided_on": decided.on.isoformat() if decided else None,
            "definition": wd.PRIVACY_ACT}


def _view(r: DataRequest, steps: list[DataRequestStep], names: dict, people: dict, today: date, decider: bool) -> dict:
    state = base.state_of(steps)
    owner = next((s.owner_id for s in reversed(steps) if s.step == "assigned" and s.owner_id), None)
    decided = next((s for s in steps if s.step == "decided"), None)
    return {
        "id": str(r.id), "reference": r.reference, "kind": r.kind, "kind_label": KINDS.get(r.kind, r.kind),
        "household_id": str(r.household_id) if r.household_id else None, "client": names.get(r.household_id) if r.household_id else None,
        "made_by": r.made_by, "capacity": r.capacity, "capacity_label": CAPACITIES.get(r.capacity, r.capacity), "channel": r.channel,
        "summary": r.summary, "evidence": r.evidence, "received_on": r.received_on.isoformat(),
        "state": state, "state_label": STATES[state], "open": state not in CLOSED, "clock": clock_of(r, steps, today),
        "identity_checked": any(s.step == "identity_checked" for s in steps),
        "charge_told": any(s.step == "charge_told" for s in steps),
        # The ground of a refusal is one of the Act's sections, so it is shown; what the decision rests on is compliance's to read.
        "refusal_ground": decided.ground if decided is not None and decided.ground in REFUSAL_GROUNDS else None,
        "refusal_ground_label": REFUSAL_GROUNDS.get(decided.ground or "") if decided is not None else None,
        "statement_offered": (decided.ground == STATEMENT_OFFERED) if decided is not None and r.kind == "correction"
        and decided.outcome in ("refused", "part") else None,
        "owner": people.get(owner) or "Compliance", "owner_named": owner is not None, "recorded_by": r.recorded_by,
        "simulated": bool(r.simulated),
        "steps": [{"step": s.step, "label": STEPS.get(s.step, s.step), "on": s.on.isoformat(), "outcome": s.outcome,
                   "outcome_label": OUTCOMES.get(s.outcome or ""), "evidence": s.evidence, "until": s.until.isoformat() if s.until else None,
                   "ground": s.ground, "ground_label": (EXTENSION_GROUNDS | REFUSAL_GROUNDS).get(s.ground or ""),
                   "owner": people.get(s.owner_id) if s.owner_id else None, "note": s.note if decider else None,
                   "recorded_by": s.recorded_by} for s in steps],
    }


async def for_firm(session: AsyncSession, firm: Firm, *, role, household_id: uuid.UUID | None = None, reference: str | None = None) -> dict:
    if base._role(role) not in RECORDERS:
        raise DataRequestError(base.REFUSED_READ)
    today = firm_time.today(firm)
    head = {"applies": applies(firm), "market": "NZ", "as_of": today.isoformat(), "notes": NOTES,
            "kinds": [{"kind": k, "label": v} for k, v in KINDS.items()], "household_id": str(household_id) if household_id else None,
            "decided_by": "Compliance"}
    if not head["applies"]:
        return {**head, "requests": [], "counts": None}
    head.update(clock={"days": response_days(today), "definition": wd.PRIVACY_ACT, "said": wd.PRIVACY_ACT_SAID},
                law=wd.cite(LAW, today), extension_grounds=EXTENSION_GROUNDS, refusal_grounds=REFUSAL_GROUNDS)
    stmt = select(DataRequest).where(DataRequest.firm_id == firm.id)
    if household_id is not None:
        home = await session.get(Household, household_id)
        if home is None or home.firm_id != firm.id:
            raise DataRequestError("Household not found.")
        stmt = stmt.where(DataRequest.household_id == household_id)
    if reference:
        stmt = stmt.where(func.upper(DataRequest.reference) == str(reference).strip().upper())
    rows = (await session.execute(stmt.order_by(DataRequest.received_on.desc(), DataRequest.created_at.desc()))).scalars().all()
    if reference and not rows:
        raise DataRequestError(f"No data request {reference} is on the register.")
    steps = await base._steps(session, firm.id, [r.id for r in rows])
    names = {h.id: h.name for h in (await session.execute(select(Household).where(
        Household.id.in_({r.household_id for r in rows if r.household_id})))).scalars().all()} if rows else {}
    owners = {s.owner_id for ss in steps.values() for s in ss if s.owner_id}
    people = {u.id: u.full_name for u in (await session.execute(select(User).where(User.id.in_(owners)))).scalars().all()} if owners else {}
    decider = base._role(role) in DECIDERS
    out = [_view(r, steps.get(r.id, []), names, people, today, decider) for r in rows]
    rank = {"overdue": 0, "running": 1, "decided_late": 2, "decided_in_time": 3, "withdrawn": 4}
    out.sort(key=lambda r: (not r["open"], rank[r["clock"]["state"]], r["clock"]["due_on"]))
    opened = [r for r in out if r["open"]]
    return {**head, "requests": out, "counts": {
        "total": len(out), "open": len(opened), "closed": len(out) - len(opened),
        "by_kind": {k: sum(1 for r in opened if r["kind"] == k) for k in KINDS},
        "overdue": sum(1 for r in out if r["clock"]["state"] == "overdue"),
        "running": sum(1 for r in out if r["clock"]["state"] == "running"),
        "decided_late": sum(1 for r in out if r["clock"]["state"] == "decided_late"),
        "extended": sum(1 for r in out if r["clock"]["extended"]),
        "extension_told_late": sum(1 for r in out if r["clock"]["extension"] and not r["clock"]["extension"]["told_in_time"]),
        "identity_not_confirmed": sum(1 for r in opened if not r["identity_checked"])}}


def said(v: dict) -> str:
    if not v["applies"]:
        return NOT_NZ
    c = v["counts"]
    kinds = ", ".join(f"{n} {k}" for k, n in c["by_kind"].items() if n)
    return (f"{c['open']} request(s) open" + (f" ({kinds})" if kinds else "") + f", {c['closed']} closed; {c['overdue']} past "
            f"{v['clock']['days']} working days with no decision on record, {c['running']} inside them, {c['decided_late']} decided "
            "after them. Working days are the Privacy Act's (no weekends, no day from 25 December to 15 January); public holidays "
            "are not modelled, so a day here can fall earlier than the Act's. The register is as recorded and not complete, and "
            "nothing here says a request was answered lawfully.")


async def prepare(session: AsyncSession, firm: Firm, *, role, household_id: uuid.UUID | None = None, kind: str | None = None,
                  made_by: str | None = None, capacity: str | None = None, channel: str | None = None, evidence: str | None = None,
                  summary: str | None = None, nominee_name: str | None = None, received_on: date | None = None,
                  due_on: date | None = None, due_basis: str | None = None) -> dict:
    if base._role(role) not in RECORDERS:
        raise DataRequestError(base.REFUSED_RECORD)
    if not applies(firm):
        raise DataRequestError(NOT_NZ)
    if due_on is not None or due_basis or nominee_name:
        raise DataRequestError("Leave out due_on, due_basis and nominee_name: the day is the Privacy Act's 20 working days, worked "
                               "from the day the request was received.")
    today = firm_time.today(firm)
    home = None
    if household_id is not None:
        home = await session.get(Household, household_id)
        if home is None or home.firm_id != firm.id:
            raise DataRequestError("Household not found.")
    kind = (kind or "").strip().lower()
    if kind not in KINDS:
        raise DataRequestError(f"The request is one of {', '.join(KINDS)}.")
    capacity = (capacity or "self").strip().lower()
    if capacity not in CAPACITIES:
        raise DataRequestError(f"Who asked is one of {', '.join(CAPACITIES)}: only the person or their representative may ask.")
    channel = (channel or "").strip().lower()
    if channel not in CHANNELS:
        raise DataRequestError(f"How it arrived: one of {', '.join(CHANNELS)}.")
    who = base._text(made_by, 2, 200, "Say who made the request.")
    where = base._text(evidence, 5, 300, "Say where the evidence is: the email, the letter, the call recording.")
    asked = base._text(summary, 5, 500, "Say what they asked, in a line.")
    day = received_on or today
    if day > today:
        raise DataRequestError("A request cannot arrive in the future.")
    return {"household_id": household_id, "whose": home.name if home else None, "kind": kind, "made_by": who, "capacity": capacity,
            "channel": channel, "evidence": where, "summary": asked, "received_on": day,
            "decide_by": wd.add_privacy_act_working_days(day, response_days(today)), "days": response_days(today)}


async def record(session: AsyncSession, firm: Firm, user: User, *, simulated: bool = False, **terms) -> dict:
    from app.aurea_core import india_reminders

    r = await prepare(session, firm, role=user.role, **terms)
    whose, decide_by, days = r.pop("whose"), r.pop("decide_by"), r.pop("days")
    row = DataRequest(firm_id=firm.id, reference=await base._next_reference(session, firm.id), recorded_by=user.full_name or user.email,
                      recorded_by_id=user.id, simulated=simulated, **r)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="data_request_recorded", actor=user.email, content={
        "request_id": str(row.id), "reference": row.reference, "kind": row.kind,
        "household_id": str(row.household_id) if row.household_id else None, "market": "NZ"})
    owner = await india_reminders.compliance_owner(session, firm)
    session.add(Task(firm_id=firm.id, household_id=row.household_id, title=f"Data request {row.reference}: {KINDS[row.kind].lower()}",
                     detail=(f"Received {row.received_on.isoformat()}. A decision is due by {decide_by.isoformat()}: {days} Privacy Act "
                             "working days, with public holidays not modelled, so the Act's day can be later. Compliance assigns, "
                             "decides and marks it done on the data request register."),
                     status=TaskStatus.OPEN, due_date=decide_by, source=TASK_SOURCE, subject_label=whose or "Not a client on file",
                     assigned_to=owner.id if owner else None, assigned_by=user.id))
    await session.flush()
    return await for_firm(session, firm, role=user.role, reference=row.reference)


async def prepare_step(session: AsyncSession, firm: Firm, *, role, reference: str | None = None, step: str | None = None,
                       on: date | None = None, outcome: str | None = None, note: str | None = None, evidence: str | None = None,
                       owner_email: str | None = None, until: date | None = None, ground: str | None = None) -> dict:
    asking = base._role(role)
    if asking not in RECORDERS:
        raise DataRequestError(base.REFUSED_RECORD)
    if not applies(firm):
        raise DataRequestError(NOT_NZ)
    row = await base._one(session, firm, reference)
    if row.kind not in KINDS:
        raise DataRequestError(f"{row.reference} is not an access or correction request, so it takes no step here.")
    step = (step or "").strip().lower()
    if step not in STEPS:
        raise DataRequestError(f"The step is one of {', '.join(STEPS)}.")
    if asking not in STEP_BY[step]:
        raise DataRequestError(base.REFUSED_DECIDE.replace("assigned, decided", "assigned, extended, decided"))
    today = firm_time.today(firm)
    steps = (await base._steps(session, firm.id, [row.id])).get(row.id, [])
    state = base.state_of(steps)
    if state in CLOSED:
        raise DataRequestError(f"{row.reference} is {STATES[state].lower()}. Nothing is added to a closed request: a new request is a new record.")
    done = {s.step for s in steps}
    if step in ("identity_checked", "decided") and step in done:
        raise DataRequestError(f"{row.reference} already has '{STEPS[step].lower()}' recorded. It is not changed: a new request is a new record.")
    if step == "extended" and "decided" in done:
        raise DataRequestError(f"{row.reference} is already decided, so its time cannot be extended.")
    if step == "fulfilled":
        if state not in ("accepted", "part"):
            raise DataRequestError(f"{row.reference} is marked done only after compliance accepts it.")
        if row.kind == "access" and "identity_checked" not in done:
            raise DataRequestError(f"{row.reference}: record that the requestor's identity was confirmed (step identity_checked) before "
                                   "access is marked given.")
    day = on or today
    if day > today:
        raise DataRequestError("A step cannot be dated in the future.")
    if day < row.received_on:
        raise DataRequestError("A step cannot be dated before the request arrived.")
    if steps and day < max(s.on for s in steps):
        raise DataRequestError("A step cannot be dated before the step already on the request.")
    where = base._text(evidence, 5, 300, "Say where the evidence of this step is.")
    result, basis, owner, new_day, why = None, None, None, None, None
    clock = due_of(row.received_on, steps, today)
    code = (ground or "").strip().lower() or None
    if step == "decided":
        result = (outcome or "").strip().lower()
        if result not in OUTCOMES:
            raise DataRequestError(f"The decision is one of {', '.join(OUTCOMES)}.")
        basis = base._text(note, 5, 500, "Say what the decision rests on (note). Compliance alone reads it.")
        if result in ("refused", "part"):
            if row.kind == "access":
                if code not in REFUSAL_GROUNDS:
                    raise DataRequestError("Access is refused only on a ground in sections 49 to 53 of the Privacy Act. Give ground: "
                                           f"one of {', '.join(REFUSAL_GROUNDS)}.")
                why = code
            elif code not in (None, STATEMENT_OFFERED):
                raise DataRequestError(f"For a correction not made in full, ground is {STATEMENT_OFFERED} where the person was told they "
                                       "may have a statement of correction attached, or left out where that is not on record.")
            else:
                why = code
        elif code:
            raise DataRequestError("A ground goes with a refusal, in whole or in part.")
    elif step == "extended":
        if code not in EXTENSION_GROUNDS:
            raise DataRequestError(f"An extension gives one of the Act's reasons (ground): {', '.join(EXTENSION_GROUNDS)}.")
        if until is None:
            raise DataRequestError("Give the day the time is extended to (until), as the person was told.")
        if until <= clock["due_on"]:
            raise DataRequestError(f"The extended day must be after the day now due, {clock['due_on'].isoformat()}.")
        basis = base._text(note, 5, 500, "Say what the person was told: the period and the reasons (note).")
        new_day, why = until, code
    elif step == "charge_told":
        basis = base._text(note, 3, 500, "Say what the person was told: the amount and what it is for (note).")
    elif outcome or note or code or until:
        raise DataRequestError("An outcome, a ground, a day and a note go with the decided, extended or charge_told step.")
    if step == "assigned":
        email = (owner_email or "").strip().lower()
        owner = (await session.execute(select(User).where(User.firm_id == firm.id, func.lower(User.email) == email,
                                                          User.is_active.is_(True)))).scalars().first() if email else None
        if owner is None or base._role(owner.role) not in RECORDERS:
            raise DataRequestError("Name who owns it by their email (owner_email): a member of staff who may work the register.")
    elif owner_email:
        raise DataRequestError("An owner goes with the assigned step.")
    told_in_time = (day <= clock["original_due_on"]) if step == "extended" else None
    effect = {"identity_checked": "Records that the requestor's identity was confirmed", "assigned": "Names who owns it",
              "charge_told": "Records the charge the person was told of; no amount is judged",
              "fulfilled": "Marks the request done; nothing is given or corrected from here",
              "withdrawn": "Closes the request as withdrawn by the person"}.get(step)
    if step == "extended":
        effect = (f"Moves the day a decision is due to {new_day.isoformat()}" if told_in_time else
                  f"Moves nothing: the person was told after the original day, {clock['original_due_on'].isoformat()}")
    if step == "decided":
        effect = "Closes the request as refused" if result == "refused" else "Accepts the request; nothing is given or corrected from here"
    return {"request": row, "step": step, "on": day, "outcome": result, "note": basis, "evidence": where, "owner": owner,
            "until": new_day, "ground": why, "told_in_time": told_in_time, "effect": effect, "due_on": clock["due_on"],
            "decided_late": step == "decided" and day > clock["due_on"]}


async def record_step(session: AsyncSession, firm: Firm, user: User, **terms) -> dict:
    r = await prepare_step(session, firm, role=user.role, **terms)
    row = r["request"]
    session.add(DataRequestStep(firm_id=firm.id, request_id=row.id, step=r["step"], on=r["on"], outcome=r["outcome"], note=r["note"],
                                evidence=r["evidence"], owner_id=r["owner"].id if r["owner"] else None, until=r["until"],
                                ground=r["ground"], recorded_by=user.full_name or user.email, recorded_by_id=user.id))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="data_request_step", actor=user.email, content={
        "request_id": str(row.id), "reference": row.reference, "step": r["step"], "outcome": r["outcome"], "ground": r["ground"],
        "until": r["until"].isoformat() if r["until"] else None, "market": "NZ"})
    return await for_firm(session, firm, role=user.role, reference=row.reference)
