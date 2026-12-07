"""The regulatory change register (B-560, India L200-7 sections 1 and 9).

Compliance records a circular or other change from the document: who issued it, the issuer's own reference, the day it is dated,
the day it reached the firm, the day it takes effect only where the document states one, where it is filed, and the person who owns
it. Each later step is added and never edited:

  read        the day it was read, and by whom (the owner unless another is named)
  impact      what it does to the firm: a procedure needs updating, no procedure changes, or it does not apply, with why. A day
              for the update is the firm's own and none is assumed
  procedure   a procedure that was updated, the day, and where the updated version is filed
  owner       a new owner, with why
  link        the rulebook rules and the law figures it touches
  withdraw    an earlier step recorded in error
  set_aside   the whole entry, recorded in error
  note        anything else

Where a change stands is worked out from its steps: unread, read and not assessed, update pending, procedure updated, no change
needed, not applicable. An unread item ages from the day it reached the firm. No reading period is assumed: the age is shown and no
target is applied. An unread change and a pending update raise tasks and **block nothing**.

Nothing here reads a regulator's website or feed, changes a rule or a law figure (a figure changes only in code, with its citation)
or says the firm is compliant. A register with nothing on it does not mean nothing changed.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import counsel_review, firm_time, governance, india_reminders, law_figures, tasks
from app.compliance.ontology import framework_for
from app.core.security import UserRole
from app.models.engagement import Task
from app.models.enums import TaskStatus
from app.models.identity import User
from app.models.regulatory_changes import RegulatoryChange, RegulatoryChangeStep
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = frozenset({UserRole.COMPLIANCE})
READERS = governance.READERS                      # compliance, a branch leader, operations and an administrator
SOURCE = "regulatory_change"                      # the tasks this module raises

ISSUERS = {"sebi": "SEBI", "amfi": "AMFI", "iaasb": "IAASB", "rbi": "RBI", "fiu_ind": "FIU-IND", "cert_in": "CERT-In",
           "exchange": "Stock exchange", "depository": "Depository", "government": "Government (Act, rules or notification)",
           "court": "Court or tribunal", "other": "Another body"}
IMPACTS = {"procedure_change": "A procedure needs updating", "no_change": "Applies, no procedure changes", "not_applicable": "Does not apply"}
STEP_KINDS = {"read": "Read", "impact": "Impact assessed", "procedure": "Procedure updated", "owner": "New owner",
              "link": "Linked", "note": "Note", "withdraw": "Withdraw a step", "set_aside": "Set aside as recorded in error"}
WITHDRAWABLE = ("read", "impact", "procedure", "link")
STATES = {"unread": "Unread", "read": "Read, not assessed", "update_pending": "Procedure update pending",
          "updated": "Procedure updated", "no_change": "No procedure change", "not_applicable": "Does not apply",
          "set_aside": "Set aside"}
OPEN_STATES = ("unread", "read", "update_pending")
EMPTY = "No regulatory change is on the register. That does not mean nothing changed."
NOTE = ("What compliance recorded from each document. Nothing reads a regulator's website or feed, no reading period is assumed, "
        "an unread item blocks nothing, and nothing here says the firm is compliant.")


class ChangeError(ValueError):
    """This cannot be recorded or read, with the reason."""


def applies(firm: Firm | None) -> bool:
    return governance.applies(firm)


def _words(value) -> str:
    return " ".join(str(value or "").split())


def _text(value, least: int, limit: int, ask: str, what: str) -> str:
    words = _words(value)
    if len(words) < least:
        raise ChangeError(ask)
    if len(words) > limit:
        raise ChangeError(f"The {what} is over {limit:,} characters.")
    return words


def _optional(value, limit: int, what: str) -> str | None:
    words = _words(value)
    if len(words) > limit:
        raise ChangeError(f"The {what} is over {limit:,} characters.")
    return words or None


def _day(value, label: str) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        raise ChangeError(f"Give {label} as YYYY-MM-DD.")


def _past(value, label: str, today: date) -> date:
    day = _day(value, label)
    if day > today:
        raise ChangeError(f"{label[0].upper()}{label[1:]} cannot be in the future.")
    return day


def _listed(value) -> list[str]:
    parts = value if isinstance(value, (list, tuple)) else str(value or "").split(",")
    return list(dict.fromkeys(p.strip() for p in map(str, parts) if p.strip()))


def _links(firm: Firm, rules, figures) -> tuple[list[str], list[str]]:
    wanted_rules, wanted_figures = _listed(rules), _listed(figures)
    known = [r.id for r in framework_for(firm).rules]
    for r in wanted_rules:
        if r not in known:
            raise ChangeError(f"'{r}' is not a rule in the firm's rulebook. Its rules are: {', '.join(known)}.")
    for k in wanted_figures:
        if not (k.startswith("in_") and k in law_figures.VERSIONS):
            raise ChangeError(f"'{k}' is not an Indian law figure. read_governance (section counsel) lists them, each with its key.")
    return wanted_rules, wanted_figures


async def _owner(session: AsyncSession, firm: Firm, named) -> User:
    wanted = _words(named).lower()
    if not wanted:
        raise ChangeError("Name who owns this change: a member of the firm's staff who is to read it and act on it.")
    people = (await session.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True)))).scalars().all()
    staff = [u for u in people if u.role not in (UserRole.CLIENT, UserRole.SUPERADMIN)]
    found = [u for u in staff if wanted in ((u.full_name or "").strip().lower(), (u.email or "").lower())]
    if len(found) != 1:
        names = ", ".join(sorted(u.full_name for u in staff if u.role == UserRole.COMPLIANCE)) or "none on record"
        raise ChangeError(f"'{_words(named)}' does not name one active member of staff. Give their full name or email. "
                          f"Compliance users: {names}.")
    return found[0]


async def _all(session: AsyncSession, firm_id: uuid.UUID) -> list[tuple[RegulatoryChange, list[RegulatoryChangeStep]]]:
    rows = (await session.execute(select(RegulatoryChange).where(RegulatoryChange.firm_id == firm_id)
                                  .order_by(RegulatoryChange.received_on, RegulatoryChange.reference))).scalars().all()
    steps: dict[uuid.UUID, list] = {}
    for s in (await session.execute(select(RegulatoryChangeStep).where(RegulatoryChangeStep.firm_id == firm_id)
                                    .order_by(RegulatoryChangeStep.number))).scalars().all():
        steps.setdefault(s.change_id, []).append(s)
    return [(r, steps.get(r.id, [])) for r in rows]


def standing(steps: list[RegulatoryChangeStep]) -> list[RegulatoryChangeStep]:
    gone = {s.target_number for s in steps if s.kind == "withdraw"}
    return [s for s in steps if s.number not in gone and s.kind != "withdraw"]


def _latest(steps, kind: str):
    return next((s for s in reversed(standing(steps)) if s.kind == kind), None)


def state_of(steps: list[RegulatoryChangeStep]) -> str:
    if _latest(steps, "set_aside"):
        return "set_aside"
    if not _latest(steps, "read"):
        return "unread"
    impact = _latest(steps, "impact")
    if impact is None:
        return "read"
    if impact.impact != "procedure_change":
        return impact.impact
    return "updated" if _latest(steps, "procedure") else "update_pending"


async def find(session: AsyncSession, reference, *, firm_id: uuid.UUID) -> tuple[RegulatoryChange, list[RegulatoryChangeStep]]:
    wanted = _words(reference).upper()
    for row, steps in await _all(session, firm_id):
        if row.reference == wanted or row.source_reference.upper() == wanted:
            return row, steps
    raise ChangeError(f"No regulatory change '{_words(reference)}' is on the register. read_regulatory_changes lists them.")


# -- Recording ---------------------------------------------------------------------------------------------------------

def _gate(firm: Firm, role) -> None:
    if not applies(firm):
        raise ChangeError("The regulatory change register is kept for a firm holding an Indian licence.")
    if UserRole(role) not in RECORDERS:
        raise ChangeError("The regulatory change register is recorded by compliance, from the documents.")


async def prepare_change(session: AsyncSession, firm: Firm, role, *, issuer=None, source_reference=None, title=None, issued_on=None,
                         document=None, owner=None, received_on=None, effective_on=None, rules=None, figures=None) -> dict:
    _gate(firm, role)
    today = firm_time.today(firm)
    key = _words(issuer).lower().replace("-", "_").replace(" ", "_")
    if key not in ISSUERS:
        raise ChangeError(f"The issuer is one of {', '.join(ISSUERS)}.")
    number = _text(source_reference, 3, 120, "Give the issuer's own reference, as the document carries it.", "reference")
    name = _text(title, 8, 300, "Give the document's title or subject.", "title")
    issued = _past(issued_on, "the day the document is dated", today)
    received = _past(received_on, "the day it reached the firm", today) if received_on else today
    if received < issued:
        raise ChangeError("It cannot have reached the firm before the day it is dated.")
    effective = _day(effective_on, "the day it takes effect") if effective_on else None
    filed = _text(document, 5, 300, "Say where the document is filed.", "document")
    rows = await _all(session, firm.id)
    for row, steps in rows:
        if row.issuer == key and row.source_reference.lower() == number.lower() and state_of(steps) != "set_aside":
            raise ChangeError(f"That {ISSUERS[key]} reference is already on the register as {row.reference}.")
    person = await _owner(session, firm, owner)
    linked_rules, linked_figures = _links(firm, rules, figures)
    prefix = f"REG-{today.year}-"
    last = max((int(r.reference.rsplit("-", 1)[1]) for r, _ in rows if r.reference.startswith(prefix)), default=0)
    return {"reference": f"{prefix}{last + 1:04d}", "issuer": key, "source_reference": number, "title": name, "issued_on": issued,
            "received_on": received, "effective_on": effective, "document": filed, "owner": person, "rules": linked_rules,
            "figures": linked_figures}


def _task_title(row: RegulatoryChange, what: str) -> str:
    return f"{what} {row.reference}: {row.title}"[:tasks.TITLE_MAX]


async def _raise_task(session: AsyncSession, firm: Firm, row: RegulatoryChange, what: str, detail: str, due: date | None) -> list[dict]:
    """One task per change and per thing to do, for its owner. A task a person closed is not raised again."""
    title = _task_title(row, what)
    have = (await session.execute(select(Task.id).where(Task.firm_id == firm.id, Task.source == SOURCE, Task.title == title)
                                  .limit(1))).first()
    if have:
        return []
    owner = await session.get(User, row.owner_id) if row.owner_id else None
    if owner is None or not owner.is_active:
        owner = await india_reminders.compliance_owner(session, firm)
    session.add(Task(firm_id=firm.id, title=title, detail=detail, status=TaskStatus.OPEN, due_date=due, source=SOURCE,
                     subject_label="The firm", assigned_to=owner.id if owner else None))
    await session.flush()
    return [{"title": title, "to": owner.full_name if owner else None}]


async def record_change(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_change(session, firm, role, **terms)
    row = RegulatoryChange(firm_id=firm.id, reference=p["reference"], issuer=p["issuer"], source_reference=p["source_reference"],
                           title=p["title"], issued_on=p["issued_on"], received_on=p["received_on"], effective_on=p["effective_on"],
                           source_document=p["document"], owner_id=p["owner"].id, owner_name=p["owner"].full_name,
                           rules=p["rules"], figures=p["figures"], recorded_by=by)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="regulatory_change_recorded", actor=by, content={
        "reference": row.reference, "issuer": row.issuer, "source_reference": row.source_reference,
        "issued_on": row.issued_on.isoformat(), "received_on": row.received_on.isoformat(), "owner": row.owner_name,
        "document": row.source_document, "rules": row.rules, "figures": row.figures})
    raised = await _raise_task(session, firm, row, "Read", f"{ISSUERS[row.issuer]} {row.source_reference}, dated "
                               f"{row.issued_on.isoformat()}. Filed at: {row.source_document}", None)
    return {**await staff_view(session, firm, role), "recorded": row.reference, "tasks_raised": raised}


async def prepare_step(session: AsyncSession, firm: Firm, role, *, change=None, kind=None, on=None, person=None, impact=None,
                       due_on=None, procedure=None, document=None, note=None, rules=None, figures=None, owner=None,
                       step_number=None) -> dict:
    _gate(firm, role)
    today = firm_time.today(firm)
    row, steps = await find(session, change, firm_id=firm.id)
    kind = _words(kind).lower()
    if kind not in STEP_KINDS:
        raise ChangeError(f"A step is one of {', '.join(STEP_KINDS)}.")
    state = state_of(steps)
    if state == "set_aside":
        raise ChangeError(f"{row.reference} was set aside as recorded in error: nothing more is added to it.")
    out = {"row": row, "kind": kind, "state": state, "on": today, "person": None, "impact": None, "due_on": None, "procedure": None,
           "document": None, "note": _optional(note, 2000, "note"), "rules": None, "figures": None, "target": None, "owner": None}
    if on and kind in ("read", "impact", "procedure"):
        out["on"] = _past(on, "the day", today)
    if kind in ("read", "impact", "procedure") and out["on"] < row.issued_on:
        raise ChangeError(f"That is before the document is dated ({row.issued_on.isoformat()}).")
    if kind == "read":
        if _latest(steps, "read"):
            raise ChangeError(f"{row.reference} is already recorded as read. Withdraw that step first if it is wrong.")
        out["person"] = _optional(person, 200, "name") or row.owner_name
    elif kind == "impact":
        read = _latest(steps, "read")
        if read is None:
            raise ChangeError(f"{row.reference} has not been recorded as read: record that first.")
        out["impact"] = _words(impact).lower()
        if out["impact"] not in IMPACTS:
            raise ChangeError(f"The impact is one of {', '.join(IMPACTS)}. It is the person's judgement, so ask for it.")
        out["note"] = _text(note, 8, 2000, "Say what changes for the firm, or why nothing does.", "note")
        if out["on"] < read.happened_on:
            raise ChangeError(f"It was read on {read.happened_on.isoformat()}: the assessment cannot be earlier.")
        if due_on:
            if out["impact"] != "procedure_change":
                raise ChangeError("A day for the update is given only where a procedure needs updating.")
            out["due_on"] = _day(due_on, "the day the update is due")
            if out["due_on"] < out["on"]:
                raise ChangeError("The day the update is due cannot be before the assessment.")
    elif kind == "procedure":
        assessed = _latest(steps, "impact")
        if assessed is None or assessed.impact != "procedure_change":
            raise ChangeError("Record the impact first: a procedure update follows an assessment that a procedure needs updating.")
        out["procedure"] = _text(procedure, 3, 200, "Name the procedure that was updated.", "procedure")
        out["document"] = _text(document, 5, 300, "Say where the updated procedure is filed.", "document")
        if not on:
            raise ChangeError("Give the day the procedure was updated as YYYY-MM-DD.")
    elif kind == "owner":
        out["owner"] = await _owner(session, firm, owner)
        out["person"] = out["owner"].full_name
        out["note"] = _text(note, 5, 2000, "Say why the owner changes.", "reason")
        if out["owner"].id == row.owner_id:
            raise ChangeError(f"{out['person']} already owns {row.reference}.")
    elif kind == "link":
        out["rules"], out["figures"] = _links(firm, rules, figures)
        if not (out["rules"] or out["figures"]):
            raise ChangeError("Name the rules or law figures to link.")
    elif kind == "note":
        out["note"] = _text(note, 5, 2000, "Say what to note.", "note")
    elif kind == "set_aside":
        out["note"] = _text(note, 8, 2000, "Say why the entry is wrong.", "reason")
    else:  # withdraw
        try:
            number = int(float(step_number))
        except (TypeError, ValueError):
            raise ChangeError("Give the number of the step to withdraw.")
        target = next((s for s in standing(steps) if s.number == number), None)
        if target is None or target.kind not in WITHDRAWABLE:
            raise ChangeError(f"Step {number} is not one that can be withdrawn.")
        later = {"read": ("impact",), "impact": ("procedure",)}.get(target.kind, ())
        if any(_latest(steps, k) for k in later):
            raise ChangeError(f"A later step rests on step {number}: withdraw that one first.")
        out["target"] = target
        out["note"] = _text(note, 5, 2000, "Say why it is withdrawn.", "reason")
    return out


async def record_step(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_step(session, firm, role, **terms)
    row = p["row"]
    _, steps = await find(session, row.reference, firm_id=firm.id)
    step = RegulatoryChangeStep(firm_id=firm.id, change_id=row.id, number=len(steps) + 1, kind=p["kind"], happened_on=p["on"],
                                person=p["person"], impact=p["impact"], due_on=p["due_on"], procedure=p["procedure"],
                                document=p["document"], note=p["note"], rules=p["rules"], figures=p["figures"],
                                target_number=p["target"].number if p["target"] else None, recorded_by=by)
    session.add(step)
    raised: list[dict] = []
    if p["kind"] == "owner":
        # The open tasks follow the owner. The steps keep who owned it before.
        open_tasks = (await session.execute(select(Task).where(
            Task.firm_id == firm.id, Task.source == SOURCE, Task.status == TaskStatus.OPEN))).scalars().all()
        for t in open_tasks:
            if f" {row.reference}:" in t.title:
                t.assigned_to = p["owner"].id
        row.owner_id, row.owner_name = p["owner"].id, p["owner"].full_name
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="regulatory_change_step", actor=by, content={
        "reference": row.reference, "step": step.number, "kind": step.kind, "on": step.happened_on.isoformat(), "person": step.person,
        "impact": step.impact, "due_on": step.due_on.isoformat() if step.due_on else None, "procedure": step.procedure,
        "document": step.document, "note": step.note, "rules": step.rules, "figures": step.figures, "withdraws": step.target_number})
    if p["kind"] == "impact" and p["impact"] == "procedure_change":
        raised = await _raise_task(session, firm, row, "Update the procedure for", p["note"], p["due_on"])
    return {**await staff_view(session, firm, role, reference=row.reference), "recorded": row.reference, "step": step.number,
            "tasks_raised": raised}


# -- Reading -----------------------------------------------------------------------------------------------------------

def _view(firm: Firm, row: RegulatoryChange, steps: list, today: date) -> dict:
    state = state_of(steps)
    live = standing(steps)
    read, assessed = _latest(steps, "read"), _latest(steps, "impact")
    rules = list(dict.fromkeys([*(row.rules or []), *(r for s in live if s.kind == "link" for r in s.rules or [])]))
    figures = list(dict.fromkeys([*(row.figures or []), *(f for s in live if s.kind == "link" for f in s.figures or [])]))
    known = {r.id: r for r in framework_for(firm).rules}
    figure_rows = []
    for key in figures:
        if key not in law_figures.VERSIONS:
            continue
        fig = law_figures.get(key, today)
        # The figure was last read before this document was dated, so it was not read against it.
        figure_rows.append({**fig.view(today), "read_before_change": fig.as_of < row.issued_on})
    due = assessed.due_on if assessed and state == "update_pending" else None
    gone = {s.target_number for s in steps if s.kind == "withdraw"}
    return {
        "id": str(row.id), "reference": row.reference, "issuer": row.issuer, "issuer_label": ISSUERS[row.issuer],
        "source_reference": row.source_reference, "title": row.title, "document": row.source_document,
        "issued_on": row.issued_on.isoformat(), "received_on": row.received_on.isoformat(),
        "effective_on": row.effective_on.isoformat() if row.effective_on else None,
        "in_effect_and_open": bool(row.effective_on and row.effective_on <= today and state in OPEN_STATES),
        "owner": row.owner_name, "state": state, "state_label": STATES[state], "open": state in OPEN_STATES,
        "unread_days": (today - row.received_on).days if state == "unread" else None,
        "read_on": read.happened_on.isoformat() if read else None, "read_by": read.person if read else None,
        "days_to_read": (read.happened_on - row.received_on).days if read else None,
        "impact": ({"key": assessed.impact, "label": IMPACTS[assessed.impact], "note": assessed.note,
                    "on": assessed.happened_on.isoformat()} if assessed else None),
        "update_due_on": due.isoformat() if due else None, "update_overdue": bool(due and due < today),
        "procedures": [{"procedure": s.procedure, "on": s.happened_on.isoformat(), "document": s.document} for s in live
                       if s.kind == "procedure"],
        "rules": [{"id": r, "code": known[r].code if r in known else r, "title": known[r].title if r in known else None} for r in rules],
        "figures": figure_rows,
        "steps": [{"number": s.number, "kind": s.kind, "label": STEP_KINDS[s.kind], "on": s.happened_on.isoformat(), "person": s.person,
                   "impact": IMPACTS.get(s.impact), "due_on": s.due_on.isoformat() if s.due_on else None, "procedure": s.procedure,
                   "document": s.document, "note": s.note, "withdraws": s.target_number, "withdrawn": s.number in gone,
                   "by": s.recorded_by} for s in steps],
        "recorded_by": row.recorded_by}


async def overview(session: AsyncSession, firm: Firm, *, reference: str | None = None) -> dict:
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "changes": [],
                "message": "The regulatory change register is kept for a firm holding an Indian licence."}
    rows = await _all(session, firm.id)
    views = [_view(firm, r, s, today) for r, s in rows]
    wanted = views
    if reference:
        row, _ = await find(session, reference, firm_id=firm.id)
        wanted = [v for v in views if v["id"] == str(row.id)]
    # Unread first and oldest first, then what else is open, then what is done.
    order = {s: i for i, s in enumerate(STATES)}
    wanted = sorted(wanted, key=lambda v: (order[v["state"]], v["received_on"], v["reference"]))
    live = [v for v in views if v["state"] != "set_aside"]
    unread = [v for v in live if v["state"] == "unread"]
    read = [v for v in live if v["read_on"]]
    needing = [v for v in live if v["state"] in ("update_pending", "updated")]
    return {
        "applies": True, "as_of": today.isoformat(), "one": bool(reference), "changes": wanted,
        "counts": {s: sum(1 for v in views if v["state"] == s) for s in STATES},
        "currency": {
            "state": "assessed" if live else "not_assessed", "total": len(live), "read": len(read), "unread": len(unread),
            "oldest_unread_days": max((v["unread_days"] for v in unread), default=None),
            "average_days_to_read": round(sum(v["days_to_read"] for v in read) / len(read), 1) if read else None,
            "needing_update": len(needing), "updated": sum(1 for v in needing if v["state"] == "updated"),
            "updates_overdue": sum(1 for v in needing if v["update_overdue"])},
        "linkable_rules": [{"id": r.id, "code": r.code, "title": r.title} for r in framework_for(firm).rules],
        "issuers": ISSUERS, "empty": None if rows else EMPTY, "note": NOTE}


async def staff_view(session: AsyncSession, firm: Firm, role, **terms) -> dict:
    """The register for a role that may read it, each linked law figure beside what counsel said about it."""
    if UserRole(role) not in READERS:
        raise ChangeError("The regulatory change register is read by compliance, a branch leader, operations and an administrator.")
    result = {**await overview(session, firm, **terms), "can_record": UserRole(role) in RECORDERS}
    await counsel_review.annotate(session, firm, result)
    return result


async def deadline_items(session: AsyncSession, firm: Firm) -> list[dict]:
    """What the countdown shows for each open change: the firm's own day for an update, else the day the document takes effect,
    else no day. Only recorded days; the tasks were raised when the change and its assessment were recorded."""
    today = firm_time.today(firm)
    out = []
    for row, steps in await _all(session, firm.id):
        state = state_of(steps)
        if state not in OPEN_STATES:
            continue
        assessed = _latest(steps, "impact")
        due = assessed.due_on if assessed and state == "update_pending" else None
        label = f"{ISSUERS[row.issuer]} {row.source_reference} ({row.reference})"
        detail = STATES[state]
        if state == "unread":
            detail = f"Unread {(today - row.received_on).days} day(s) since it reached the firm"
        item = {"label": f"{label}: update the procedure" if due else f"{label}: {STATES[state].lower()}", "due": due, "detail": detail,
                "state": None, "source": row.source_document}
        if not due and row.effective_on:
            item.update(due=row.effective_on, label=f"{label} takes effect: {STATES[state].lower()}",
                        state="in_force" if row.effective_on <= today else None)
        out.append(item)
    return out


def said(result: dict) -> str:
    if not result.get("applies"):
        return result["message"]
    if result.get("empty"):
        return result["empty"]
    c = result["currency"]
    if result.get("one"):
        v = result["changes"][0]
        return f"{v['reference']}, {v['issuer_label']} {v['source_reference']}: {v['state_label'].lower()}. Owner: {v['owner']}."
    out = f"{c['total']} change(s) on the register, {c['unread']} unread"
    if c["oldest_unread_days"] is not None:
        out += f", the oldest for {c['oldest_unread_days']} day(s)"
    out += f". {c['updated']} of {c['needing_update']} procedure update(s) recorded."
    return out
