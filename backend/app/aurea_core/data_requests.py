"""The register of requests a person makes about their own data (B-610, L200-8 India section 6; gap analysis item 11).

**A request is what staff recorded from its evidence.** Access, correction, erasure, a grievance or a nomination: who asked
and in what capacity, how, the day it arrived, what they asked in the recorder's words, and where the evidence is. It is
added and never edited. What happens after is a dated step (acknowledged, assigned, decided, done, withdrawn by the person),
each added with its evidence. A request's state is worked out from its steps, never set.

**No clock is worked.** The response time is counsel's to state. Until it is a `law_figures` row (`RESPONSE_FIGURE`) the
register shows a request's age and "not assessed", and a due day appears only where a person recorded one with where it
comes from. Nothing is called late against a day nobody recorded.

**Erasure is a restriction, never a delete** (owner decision 3 on L200-8; counsel to confirm). Accepting an erasure request
deletes, anonymises and edits nothing: the ledger and the registers stay as they are. What the product stops for the
household from then is what it can stop (`data_protection.PROCESSING`, persona profiling today); every other read is listed
as not stopped.

**Compliance decides.** Whoever looks after clients records a request, an acknowledgement or the person's withdrawal;
compliance assigns it, decides it and marks it done (`decision_rights.DATA_REQUEST_*`). A decision's basis is read by
compliance alone, and the register reads no screening or monitoring record, so it tells nobody about either.

    for_firm(session, firm, role=, household_id=, reference=)     the register
    prepare / record                                              a new request
    prepare_step / record_step                                    a step on one
    restriction(session, firm_id, household_id)                   the accepted erasure request that restricts a household
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, law_figures, markets
from app.core import decision_rights
from app.models.data_protection import DataRequest, DataRequestStep
from app.models.engagement import Task
from app.models.enums import TaskStatus, UserRole
from app.models.graph import Household
from app.models.identity import User
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = decision_rights.DATA_REQUEST_RECORDERS
DECIDERS = decision_rights.DATA_REQUEST_DECIDERS
REFUSED_READ = "The data request register is read by the people who look after clients and by compliance."
REFUSED_RECORD = "A data request is recorded by the people who look after clients or by compliance."
REFUSED_DECIDE = "A data request is assigned, decided and marked done by compliance."
NOT_INDIA = "The data request register is kept for a firm in India only."

KINDS = {"access": "Access", "correction": "Correction", "erasure": "Erasure", "grievance": "Grievance", "nomination": "Nomination"}
CAPACITIES = {"self": "The person", "nominee": "Their nominee", "guardian": "A guardian", "representative": "A representative"}
CHANNELS = ("email", "letter", "call", "in_person", "portal", "whatsapp")
STEPS = {"acknowledged": "Acknowledged", "assigned": "Assigned", "decided": "Decided", "fulfilled": "Done", "withdrawn": "Withdrawn by the person"}
OUTCOMES = {"accepted": "Accepted", "part": "Accepted in part", "refused": "Refused"}
STATES = {"received": "Received", "acknowledged": "Acknowledged", "accepted": "Accepted, not done", "part": "Accepted in part, not done",
          "refused": "Refused", "done": "Done", "withdrawn": "Withdrawn"}
CLOSED = ("refused", "done", "withdrawn")
STEP_BY = {"acknowledged": RECORDERS, "withdrawn": RECORDERS, "assigned": DECIDERS, "decided": DECIDERS, "fulfilled": DECIDERS}
RESPONSE_FIGURE = "in_dpdp_request_response_days"      # not held: counsel states the rule, then it is a law_figures row
ERASURE = {"label": "Erasure is recorded as a restriction", "deletes": "Nothing is deleted or anonymised", "waits_for": "Counsel to confirm"}
NOTE = "As recorded. Not complete, and not read against the Act."
TASK_SOURCE = "data_request"
EVENT = "data.exported"                                # the audit event an export writes (aurea_core/data_export.py)


class DataRequestError(ValueError):
    """This cannot be recorded or read, with the reason."""


def applies(firm: Firm | None) -> bool:
    return markets.code(getattr(firm, "jurisdiction", None)) == "IN"


def _role(role) -> UserRole | None:
    try:
        return UserRole(role)
    except ValueError:
        return None


def clock(received: date | None = None, today: date | None = None) -> dict:
    """The response time, only where the law figure exists. It does not, so this reads not assessed."""
    if RESPONSE_FIGURE not in law_figures.VERSIONS:
        return {"state": "not_assessed", "label": "Response time: not assessed", "waits_for": "Counsel to state the rule", "days": None}
    figure = law_figures.get(RESPONSE_FIGURE, today)
    return {"state": "held", "label": f"Response time: {int(figure.value)} days", "days": int(figure.value), "waits_for": None}


def state_of(steps: list[DataRequestStep]) -> str:
    """Where a request stands, from its steps in the order they happened."""
    state = "received"
    for s in sorted(steps, key=lambda s: (s.on, s.created_at)):
        if s.step == "withdrawn":
            return "withdrawn"
        if s.step == "acknowledged" and state == "received":
            state = "acknowledged"
        elif s.step == "decided":
            state = s.outcome or state
        elif s.step == "fulfilled":
            state = "done"
    return state


async def _steps(session: AsyncSession, firm_id: uuid.UUID, ids: list[uuid.UUID]) -> dict[uuid.UUID, list[DataRequestStep]]:
    out: dict[uuid.UUID, list[DataRequestStep]] = {}
    if ids:
        for s in (await session.execute(select(DataRequestStep).where(DataRequestStep.firm_id == firm_id, DataRequestStep.request_id.in_(ids))
                                        .order_by(DataRequestStep.on, DataRequestStep.created_at))).scalars().all():
            out.setdefault(s.request_id, []).append(s)
    return out


async def restriction(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> dict | None:
    """The erasure request compliance accepted for this household, which restricts it. None when there is none."""
    rows = (await session.execute(select(DataRequest).where(DataRequest.firm_id == firm_id, DataRequest.household_id == household_id,
                                                            DataRequest.kind == "erasure").order_by(DataRequest.received_on))).scalars().all()
    steps = await _steps(session, firm_id, [r.id for r in rows])
    for r in rows:
        if state_of(steps.get(r.id, [])) in ("accepted", "part", "done"):
            decided = next(s for s in steps[r.id] if s.step == "decided")
            return {"reference": r.reference, "on": decided.on.isoformat()}
    return None


def _view(r: DataRequest, steps: list[DataRequestStep], names: dict, people: dict, today: date, decider: bool, exports: int) -> dict:
    state = state_of(steps)
    closing = next((s for s in reversed(steps) if s.step in ("fulfilled", "withdrawn") or (s.step == "decided" and s.outcome == "refused")), None)
    until = closing.on if state in CLOSED and closing else today
    owner = next((s.owner_id for s in reversed(steps) if s.step == "assigned" and s.owner_id), None)
    restricted = r.kind == "erasure" and state in ("accepted", "part", "done")
    return {
        "id": str(r.id), "reference": r.reference, "kind": r.kind, "kind_label": KINDS.get(r.kind, r.kind),
        "household_id": str(r.household_id) if r.household_id else None, "client": names.get(r.household_id) if r.household_id else None,
        "made_by": r.made_by, "capacity": r.capacity, "capacity_label": CAPACITIES.get(r.capacity, r.capacity), "channel": r.channel,
        "summary": r.summary, "evidence": r.evidence, "nominee_name": r.nominee_name, "received_on": r.received_on.isoformat(),
        "state": state, "state_label": STATES[state], "open": state not in CLOSED, "age_days": max((until - r.received_on).days, 0),
        # A due day is only what a person recorded; nothing is late against a day nobody gave.
        "due_on": r.due_on.isoformat() if r.due_on else None, "due_basis": r.due_basis,
        "overdue": bool(r.due_on and state not in CLOSED and today > r.due_on) if r.due_on else None,
        "owner": people.get(owner) or "Compliance", "owner_named": owner is not None, "recorded_by": r.recorded_by, "simulated": bool(r.simulated),
        "restriction": ({"state": "restricted", "stops": ["Persona profiling from public sources"], "not_stopped": "Every other read",
                         "deleted": "Nothing"} if restricted else None),
        "exports": exports if r.kind == "access" else None,
        "steps": [{"step": s.step, "label": STEPS.get(s.step, s.step), "on": s.on.isoformat(), "outcome": s.outcome,
                   "outcome_label": OUTCOMES.get(s.outcome or ""), "evidence": s.evidence, "owner": people.get(s.owner_id) if s.owner_id else None,
                   # A decision's basis is compliance's to read: it may name a matter nobody else is told of.
                   "note": s.note if decider else None, "recorded_by": s.recorded_by} for s in steps],
    }


async def for_firm(session: AsyncSession, firm: Firm, *, role, household_id: uuid.UUID | None = None, reference: str | None = None) -> dict:
    if _role(role) not in RECORDERS:
        raise DataRequestError(REFUSED_READ)
    today = firm_time.today(firm)
    base = {"applies": applies(firm), "as_of": today.isoformat(), "note": NOTE, "clock": clock(today=today), "erasure": ERASURE,
            "kinds": [{"kind": k, "label": v} for k, v in KINDS.items()], "household_id": str(household_id) if household_id else None,
            "decided_by": "Compliance"}
    if not base["applies"]:
        return {**base, "requests": [], "counts": None}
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
    steps = await _steps(session, firm.id, [r.id for r in rows])
    names = {h.id: h.name for h in (await session.execute(select(Household).where(
        Household.id.in_({r.household_id for r in rows if r.household_id})))).scalars().all()} if rows else {}
    owners = {s.owner_id for ss in steps.values() for s in ss if s.owner_id}
    people = {u.id: u.full_name for u in (await session.execute(select(User).where(User.id.in_(owners)))).scalars().all()} if owners else {}
    from app.models.identity import AuditEvent

    made: dict[str, int] = {}
    if any(r.kind == "access" for r in rows):
        for e in (await session.execute(select(AuditEvent).where(AuditEvent.firm_id == firm.id, AuditEvent.event_type == EVENT))).scalars().all():
            ref = (e.detail or {}).get("request")
            if ref:
                made[ref] = made.get(ref, 0) + 1
    decider = _role(role) in DECIDERS
    out = [_view(r, steps.get(r.id, []), names, people, today, decider, made.get(r.reference, 0)) for r in rows]
    opened = [r for r in out if r["open"]]
    return {**base, "requests": out, "counts": {
        "total": len(out), "open": len(opened), "closed": len(out) - len(opened),
        "by_kind": {k: sum(1 for r in opened if r["kind"] == k) for k in KINDS},
        "with_due_day": sum(1 for r in opened if r["due_on"]), "overdue": sum(1 for r in opened if r["overdue"]),
        "oldest_open_days": max((r["age_days"] for r in opened), default=None),
        "restricted_households": len({r["household_id"] for r in out if r["restriction"] and r["household_id"]})}}


def _text(value, least: int, most: int, ask: str) -> str:
    text = " ".join(str(value or "").split())
    if len(text) < least:
        raise DataRequestError(ask)
    if len(text) > most:
        raise DataRequestError(f"Keep it to {most} characters.")
    return text


async def prepare(session: AsyncSession, firm: Firm, *, role, household_id: uuid.UUID | None, kind: str | None, made_by: str | None,
                  capacity: str | None, channel: str | None, evidence: str | None, summary: str | None, nominee_name: str | None = None,
                  received_on: date | None = None, due_on: date | None = None, due_basis: str | None = None) -> dict:
    if _role(role) not in RECORDERS:
        raise DataRequestError(REFUSED_RECORD)
    if not applies(firm):
        raise DataRequestError(NOT_INDIA)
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
        raise DataRequestError(f"Who asked is one of {', '.join(CAPACITIES)}.")
    channel = (channel or "").strip().lower()
    if channel not in CHANNELS:
        raise DataRequestError(f"How it arrived: one of {', '.join(CHANNELS)}.")
    who = _text(made_by, 2, 200, "Say who made the request.")
    where = _text(evidence, 5, 300, "Say where the evidence is: the email, the letter, the call recording.")
    asked = _text(summary, 5, 500, "Say what they asked, in a line.")
    nominee = " ".join(str(nominee_name or "").split()) or None
    if kind == "nomination" and not nominee:
        raise DataRequestError("A nomination names the person nominated (nominee_name).")
    if kind != "nomination" and nominee:
        raise DataRequestError("Only a nomination names a nominee.")
    day = received_on or today
    if day > today:
        raise DataRequestError("A request cannot arrive in the future.")
    basis = " ".join(str(due_basis or "").split()) or None
    if due_on is not None:
        if due_on < day:
            raise DataRequestError("The due day is before the request arrived.")
        if not basis or len(basis) < 5:
            raise DataRequestError("Say where the due day comes from (due_basis): the firm's policy or counsel's note. None is worked out here.")
    elif basis:
        raise DataRequestError("due_basis goes with a due day.")
    return {"household_id": household_id, "whose": home.name if home else None, "kind": kind, "made_by": who, "capacity": capacity,
            "channel": channel, "evidence": where, "summary": asked, "nominee_name": nominee[:200] if nominee else None, "received_on": day,
            "due_on": due_on, "due_basis": basis[:300] if basis else None}


async def _next_reference(session: AsyncSession, firm_id: uuid.UUID) -> str:
    count = (await session.execute(select(func.count()).select_from(DataRequest).where(DataRequest.firm_id == firm_id)
                                   .execution_options(include_withdrawn=True))).scalar_one()
    return f"DR-{count + 1:04d}"


async def record(session: AsyncSession, firm: Firm, user: User, *, simulated: bool = False, **terms) -> dict:
    from app.aurea_core import india_reminders

    r = await prepare(session, firm, role=user.role, **terms)
    whose = r.pop("whose")
    row = DataRequest(firm_id=firm.id, reference=await _next_reference(session, firm.id), recorded_by=user.full_name or user.email,
                      recorded_by_id=user.id, simulated=simulated, **r)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="data_request_recorded", actor=user.email, content={
        "request_id": str(row.id), "reference": row.reference, "kind": row.kind,
        "household_id": str(row.household_id) if row.household_id else None})
    owner = await india_reminders.compliance_owner(session, firm)
    session.add(Task(firm_id=firm.id, household_id=row.household_id, title=f"Data request {row.reference}: {KINDS[row.kind].lower()}",
                     detail="Recorded on the data request register. Compliance assigns, decides and marks it done.",
                     status=TaskStatus.OPEN, due_date=row.due_on, source=TASK_SOURCE, subject_label=whose or "Not a client on file",
                     assigned_to=owner.id if owner else None, assigned_by=user.id))
    await session.flush()
    return await for_firm(session, firm, role=user.role, reference=row.reference)


async def _one(session: AsyncSession, firm: Firm, reference: str | None) -> DataRequest:
    ref = str(reference or "").strip().upper()
    row = (await session.execute(select(DataRequest).where(DataRequest.firm_id == firm.id, func.upper(DataRequest.reference) == ref))).scalars().first()
    if row is None:
        raise DataRequestError(f"No data request {reference or ''} is on the register (read_data_requests lists them).".replace("  ", " "))
    return row


async def prepare_step(session: AsyncSession, firm: Firm, *, role, reference: str | None, step: str | None, on: date | None = None,
                       outcome: str | None = None, note: str | None = None, evidence: str | None = None, owner_email: str | None = None) -> dict:
    asking = _role(role)
    if asking not in RECORDERS:
        raise DataRequestError(REFUSED_RECORD)
    if not applies(firm):
        raise DataRequestError(NOT_INDIA)
    row = await _one(session, firm, reference)
    step = (step or "").strip().lower()
    if step not in STEPS:
        raise DataRequestError(f"The step is one of {', '.join(STEPS)}.")
    if asking not in STEP_BY[step]:
        raise DataRequestError(REFUSED_DECIDE)
    today = firm_time.today(firm)
    steps = (await _steps(session, firm.id, [row.id])).get(row.id, [])
    state = state_of(steps)
    if state in CLOSED:
        raise DataRequestError(f"{row.reference} is {STATES[state].lower()}. Nothing is added to a closed request: a new request is a new record.")
    done = {s.step for s in steps}
    if step == "acknowledged" and "acknowledged" in done:
        raise DataRequestError(f"{row.reference} was already acknowledged.")
    if step == "decided" and "decided" in done:
        raise DataRequestError(f"{row.reference} was already decided. A decision is not changed: a new request is a new record.")
    if step == "fulfilled" and state not in ("accepted", "part"):
        raise DataRequestError(f"{row.reference} is marked done only after compliance accepts it.")
    day = on or today
    if day > today:
        raise DataRequestError("A step cannot be dated in the future.")
    if day < row.received_on:
        raise DataRequestError("A step cannot be dated before the request arrived.")
    if steps and day < max(s.on for s in steps):
        raise DataRequestError("A step cannot be dated before the step already on the request.")
    where = _text(evidence, 5, 300, "Say where the evidence of this step is.")
    result, basis, owner = None, None, None
    if step == "decided":
        result = (outcome or "").strip().lower()
        if result not in OUTCOMES:
            raise DataRequestError(f"The decision is one of {', '.join(OUTCOMES)}.")
        basis = _text(note, 5, 500, "Say what the decision rests on (note). Compliance alone reads it.")
    elif outcome or note:
        raise DataRequestError("An outcome and its basis go with the decided step.")
    if step == "assigned":
        email = (owner_email or "").strip().lower()
        owner = (await session.execute(select(User).where(User.firm_id == firm.id, func.lower(User.email) == email,
                                                          User.is_active.is_(True)))).scalars().first() if email else None
        if owner is None or _role(owner.role) not in RECORDERS:
            raise DataRequestError("Name who owns it by their email (owner_email): a member of staff who may work the register.")
    elif owner_email:
        raise DataRequestError("An owner goes with the assigned step.")
    effect = {"acknowledged": "Marks the request acknowledged", "assigned": "Names who owns it",
              "fulfilled": "Marks the request done", "withdrawn": "Closes the request as withdrawn by the person"}.get(step)
    if step == "decided":
        effect = ("Closes the request as refused" if result == "refused" else
                  "Restricts the household: persona profiling stops. Nothing is deleted or anonymised" if row.kind == "erasure" and row.household_id else
                  "Accepts the request; nothing is deleted, anonymised or changed here")
    return {"request": row, "step": step, "on": day, "outcome": result, "note": basis, "evidence": where, "owner": owner, "effect": effect}


async def record_step(session: AsyncSession, firm: Firm, user: User, **terms) -> dict:
    r = await prepare_step(session, firm, role=user.role, **terms)
    row = r["request"]
    session.add(DataRequestStep(firm_id=firm.id, request_id=row.id, step=r["step"], on=r["on"], outcome=r["outcome"], note=r["note"],
                                evidence=r["evidence"], owner_id=r["owner"].id if r["owner"] else None,
                                recorded_by=user.full_name or user.email, recorded_by_id=user.id))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="data_request_step", actor=user.email, content={
        "request_id": str(row.id), "reference": row.reference, "step": r["step"], "outcome": r["outcome"]})
    return await for_firm(session, firm, role=user.role, reference=row.reference)


def said(v: dict) -> str:
    if not v["applies"]:
        return NOT_INDIA
    c = v["counts"]
    kinds = ", ".join(f"{n} {k}" for k, n in c["by_kind"].items() if n)
    out = f"{c['open']} data request(s) open" + (f" ({kinds})" if kinds else "") + f", {c['closed']} closed."
    if c["oldest_open_days"] is not None:
        out += f" The oldest open one is {c['oldest_open_days']} day(s) old."
    out += (" The response time is not assessed: counsel is to state the rule, so no request is called late"
            + (f" except against a due day a person recorded ({c['overdue']} past it)." if c["with_due_day"] else "."))
    return out + " Erasure is recorded as a restriction and nothing is deleted, which counsel is to confirm. The register is not complete."
