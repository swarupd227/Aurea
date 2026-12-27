"""A client asks, from their own page, to withdraw a consent or to raise a data request (B-650, B-651).

A client holds no state-changing tool and records nothing. What they can do is ask, with a button that carries a fixed
choice, as they ask for a language or say a figure is wrong (`client_channel_request.py`):

  withdraw    one of the purposes on file for their own household that stands granted, chosen from the list they are shown.
              A task for the household's recorded adviser (`advisers.adviser_of`; with none on record it is unassigned and
              says so). It records no withdrawal: only staff record one, from the client's evidence (`record_consent`).
  request     one of four fixed kinds (access, correction, erasure, grievance). A task for compliance, who decide every data
              request (`india_reminders.compliance_owner`; with nobody in compliance it is unassigned and says so). It puts
              nothing on the data request register: a person records it there from its evidence (`record_data_request`).

**Nothing the client typed is kept.** There is no free text: a title is fixed words, the kind's own label, or a purpose in
the notice's words as compliance recorded them. The person's name is on the task as on every client request.

**One open task per ask.** Asking again while the task is open adds nothing. A request is one per client and kind; a
withdrawal one per household and purpose.

**No response time is stated.** The rule is counsel's to state (`data_requests.clock`); the client is told only that the
request was sent. India only, as the notice and the register are. Nothing here reads another household: the household is the
signed-in client's own, resolved by the route.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, data_protection, firm_time
from app.models.engagement import Task
from app.models.enums import TaskStatus
from app.models.graph import Household
from app.models.identity import User
from app.models.tenant import Firm

SOURCE = "client_request"
# The kinds a client may raise from their page. A nomination is made on paper, so it is not one of them.
KINDS = {"access": "See my data", "correction": "Correct my data", "erasure": "Erase my data", "grievance": "Raise a grievance"}
WITHDRAW_PREFIX = "Client asks to withdraw consent: "
REQUEST_PREFIX = "Client raises a data request: "
TITLE_MAX = 280
NOT_INDIA = "This is for an Indian firm's clients."
SENT = "sent"


class ClientDataRequestError(ValueError):
    """The ask cannot be made, with the reason."""


def withdraw_title(purpose: str) -> str:
    return f"{WITHDRAW_PREFIX}{purpose}"[:TITLE_MAX]


def request_title(kind: str) -> str:
    return f"{REQUEST_PREFIX}{kind}"


async def open_asks(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> dict[str, set]:
    """This household's open asks of either kind: each title, and who asked. A data request is one per person and kind, so
    its title can be open for more than one person of a household."""
    rows = (await session.execute(select(Task.title, Task.subject_label).where(
        Task.firm_id == firm_id, Task.household_id == household_id, Task.source == SOURCE, Task.status == TaskStatus.OPEN))).all()
    out: dict[str, set] = {}
    for title, who in rows:
        if title.startswith((WITHDRAW_PREFIX, REQUEST_PREFIX)):
            out.setdefault(title, set()).add(who)
    return out


async def _waiting(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID, title: str, who: str | None = None) -> bool:
    q = select(Task.id).where(Task.firm_id == firm_id, Task.household_id == household_id, Task.source == SOURCE,
                              Task.title == title, Task.status == TaskStatus.OPEN)
    if who is not None:
        q = q.where(Task.subject_label == who)
    return (await session.execute(q.limit(1))).first() is not None


def _who(by: User) -> str:
    return by.full_name or by.email


async def ask_withdraw(session: AsyncSession, firm: Firm, household: Household, by: User, *, purpose: str | None) -> dict:
    """The client asks to withdraw one purpose that stands granted for their household. A task for their adviser; no
    withdrawal is recorded."""
    if not data_protection.applies(firm):
        raise ClientDataRequestError(NOT_INDIA)
    if household.firm_id != firm.id:
        raise ClientDataRequestError("Household not found.")
    asked = " ".join(str(purpose or "").split()).lower()
    standing = {p["purpose"].lower(): p for p in await data_protection.purposes_for(session, firm.id, household.id)}
    found = standing.get(asked)
    if found is None:
        raise ClientDataRequestError("Choose one of the purposes on file for you.")
    if found["state"] != "granted":
        raise ClientDataRequestError("That consent is already recorded as withdrawn.")
    title = withdraw_title(found["purpose"])       # the notice's own words, never what was sent
    if await _waiting(session, firm.id, household.id, title):
        raise ClientDataRequestError("You have already asked for this: your adviser has it as an open request.")
    adviser = await advisers.adviser_of(session, firm.id, household.id)
    owner = adviser if adviser is not None and adviser.is_active else None
    who = _who(by)
    detail = (f"Asked on the client's own page by {who}, {firm_time.today(firm).isoformat()}. No withdrawal is recorded. If the client "
              f"confirms it, record it with record_consent (kind personal_data, status withdrawn, notice_version "
              f"{found['notice_version'] or 'as on file'}, the purpose as above) from the client's own evidence. The client has been "
              "told only that the request was sent." + ("" if owner is not None else " No adviser is on record for this household, so the task is unassigned."))
    task = Task(firm_id=firm.id, household_id=household.id, title=title, detail=detail, status=TaskStatus.OPEN, source=SOURCE,
                subject_label=who, assigned_to=owner.id if owner is not None else None, assigned_by=None)
    session.add(task)
    await session.flush()
    return {"task_id": str(task.id), "state": SENT, "to": "adviser", "assigned": owner is not None, "recorded": False}


async def ask_request(session: AsyncSession, firm: Firm, household: Household, by: User, *, kind: str | None) -> dict:
    """The client raises a data request of a fixed kind. One task for compliance; nothing goes on the register, and no
    response time is stated."""
    from app.aurea_core import india_reminders, nz_privacy_requests

    if nz_privacy_requests.applies(firm):
        return await _ask_nz(session, firm, household, by, kind=kind)
    if not data_protection.applies(firm):
        raise ClientDataRequestError(NOT_INDIA)
    if household.firm_id != firm.id:
        raise ClientDataRequestError("Household not found.")
    k = str(kind or "").strip().lower()
    if k not in KINDS:
        raise ClientDataRequestError(f"A request is one of {', '.join(KINDS)}.")
    title, who = request_title(k), _who(by)
    if await _waiting(session, firm.id, household.id, title, who):
        raise ClientDataRequestError("You have already raised this: it is open with the firm.")
    owner = await india_reminders.compliance_owner(session, firm)
    detail = (f"Raised on the client's own page by {who}, {firm_time.today(firm).isoformat()}. Nothing is on the data request register: "
              f"record it with record_data_request (kind {k}, channel portal, capacity self) from its evidence, after asking the client "
              "what they are asking for. The client gave no words here, was told only that the request was sent, and was given no "
              "response time." + ("" if owner is not None else " Nobody in compliance is on file, so the task is unassigned."))
    task = Task(firm_id=firm.id, household_id=household.id, title=title, detail=detail, status=TaskStatus.OPEN, source=SOURCE,
                subject_label=who, assigned_to=owner.id if owner is not None else None, assigned_by=None)
    session.add(task)
    await session.flush()
    return {"task_id": str(task.id), "state": SENT, "to": "compliance", "kind": k, "assigned": owner is not None, "recorded": False}


# -- New Zealand (B-795) -------------------------------------------------------------------------------------
# The Privacy Act gives a person access to, and correction of, their own information. Nothing else is asked from the page.
NZ_KINDS = {"access": "See my information", "correction": "Correct my information"}


async def _ask_nz(session: AsyncSession, firm: Firm, household: Household, by: User, *, kind: str | None) -> dict:
    """A New Zealand client asks to see or correct their information. One task for compliance, carrying the day of the ask and
    the Privacy Act's 20 working days counted from it; nothing goes on the register, and the client is told no time."""
    from app.aurea_core import india_reminders, nz_privacy_requests, nz_working_days

    if household.firm_id != firm.id:
        raise ClientDataRequestError("Household not found.")
    k = str(kind or "").strip().lower()
    if k not in NZ_KINDS:
        raise ClientDataRequestError(f"A request is one of {', '.join(NZ_KINDS)}.")
    title, who = request_title(k), _who(by)
    if await _waiting(session, firm.id, household.id, title, who):
        raise ClientDataRequestError("You have already raised this: it is open with the firm.")
    owner = await india_reminders.compliance_owner(session, firm)
    today = firm_time.today(firm)
    days = nz_privacy_requests.response_days(today)
    by_day = nz_working_days.add_privacy_act_working_days(today, days)
    detail = (f"Raised on the client's own page by {who}, {today.isoformat()}. Nothing is on the data request register: record it with "
              f"record_data_request (kind {k}, channel portal, capacity self, received_on {today.isoformat()}) after asking the client "
              f"what they are asking for. Counted from the day of this ask, {days} Privacy Act working days end on {by_day.isoformat()}, "
              "with public holidays not modelled, so the Act's day can be later; whether the Act's time runs from this ask is for the "
              "firm's privacy officer to say. The client gave no words here and was told only that the request was sent."
              + ("" if owner is not None else " Nobody in compliance is on file, so the task is unassigned."))
    task = Task(firm_id=firm.id, household_id=household.id, title=title, detail=detail, status=TaskStatus.OPEN, due_date=by_day,
                source=SOURCE, subject_label=who, assigned_to=owner.id if owner is not None else None, assigned_by=None)
    session.add(task)
    await session.flush()
    return {"task_id": str(task.id), "state": SENT, "to": "compliance", "kind": k, "assigned": owner is not None, "recorded": False}
