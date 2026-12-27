"""The complaints register for a New Zealand firm (B-735): the same register, read against New Zealand's clocks.

A complaint and each dated step on it sit in the tables India's register uses (`models/complaints.py`) and are added and
never edited. What differs is the law it is read against, and every figure is a `law_figures` row with its source:

  the notice       the overview of the internal process and the dispute resolution scheme's name and contacts, no later
                   than 2 working days after the complaint unless it is resolved sooner (FMC Regulations reg 229F). The
                   regulation's working day was not read, so weekdays are counted and that is said.
  the scheme       the client may go to the firm's dispute resolution scheme when there is no final decision within the
                   shorter of 2 months and any period in the scheme's rules (DRS Rules Regulations Sch 2 cl 1). The
                   scheme's own period is used only where the administrator recorded it from the rules.
  deadline notice  where the final decision is in writing with a deadline notice, the client has 3 months to go to the
                   scheme, which the scheme may extend by up to 9. With no deadline notice recorded that limit does not
                   run, and the register says so.
  long stop        6 years from when the person became, or should have become, aware of the facts. That day is on no
                   record here, so the long stop is shown as a figure and never worked.
  caps             what a scheme may award, as figures.

The firm's scheme is what its administrator recorded (`nz_registration`); none on file reads "not on file". Where a
complaint stands is worked from its steps and the firm's day, never set. Anyone who looks after clients records one; only
compliance or a branch leader records a final decision, a withdrawal or that it went to the scheme. Each complaint is told
to compliance as a task carrying the notice's day. Nothing here sends a notice, tells a scheme or says the firm handles
complaints in good order.
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import complaints, firm_time, law_figures, nz_registration, nz_working_days as wd
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.complaints import Complaint, ComplaintEvent
from app.models.engagement import Task
from app.models.enums import TaskStatus
from app.models.graph import Household
from app.models.tenant import Firm
from app.provenance import ledger

ComplaintError = complaints.ComplaintError
RECEIVERS, DECIDERS, READERS, LINKERS = complaints.RECEIVERS, complaints.DECIDERS, complaints.READERS, complaints.LINKERS
SOURCES = {"email": "Email", "phone": "Phone", "letter": "Letter", "in_person": "In person", "website": "Website or app",
           "scheme": "Through the dispute resolution scheme", "other": "Other"}
CATEGORIES = {"advice": "The advice given", "unauthorised_trade": "A trade the client did not authorise", "fees": "Fees and charges",
              "service_delay": "Delay in service", "disclosure": "What the client was told", "data_privacy": "Data or privacy",
              "other": "Other"}
ADVICE_CATEGORIES = frozenset({"advice", "unauthorised_trade"})
EVENTS = {"notice_given": "Process overview and scheme details given", "resolved": "Final decision given",
          "deadline_notice": "Deadline notice given in writing", "escalated_scheme": "Taken to the dispute resolution scheme",
          "withdrawn": "Withdrawn", "linked": "Record linked"}
CLOSING = complaints.CLOSING
AFTER_CLOSE = ("deadline_notice", "escalated_scheme", "linked")
LINKS = {k: v for k, v in complaints.LINKS.items() if k != "nomination"}
OUTCOMES = complaints.OUTCOMES
AT_RISK_DAYS = 14        # this build's own: how near the scheme date an open complaint is called at risk
LAW = ("nz_complaint_notice_days", "nz_complaint_meaning", "nz_complaint_scheme_months", "nz_complaint_deadline_notice_months",
       "nz_complaint_deadline_extension_months", "nz_complaint_long_stop_years", "nz_scheme_cap_lump_sum", "nz_scheme_cap_weekly",
       "nz_scheme_cap_special", "nz_dispute_scheme_membership")
CAPS = ("nz_scheme_cap_lump_sum", "nz_scheme_cap_weekly", "nz_scheme_cap_special")
LONG_STOP = "Not worked: the day the person became aware of the facts is on no record here"
NOT_COMPLIANCE = "A register of what was recorded and the clocks it runs against; it does not say the firm handles complaints in good order."
NOTES = [wd.WEEKDAYS_SAID, "Nothing is sent to a client or a scheme from here", "No complaint on file does not mean none was made"]
TASK_SOURCE = "complaint"


def applies(firm: Firm | None) -> bool:
    return nz_registration.is_nz(firm)


def _refuse(firm: Firm) -> None:
    if not applies(firm):
        raise ComplaintError("This register reads New Zealand's clocks, for a firm in New Zealand.")


def clocks(firm: Firm, today: date) -> dict:
    scheme = nz_registration.scheme_view(firm)
    return {"notice_days": int(law_figures.value("nz_complaint_notice_days", today)),
            "scheme_months": int(law_figures.value("nz_complaint_scheme_months", today)),
            "scheme_period_days": scheme.get("period_days"),
            "deadline_months": int(law_figures.value("nz_complaint_deadline_notice_months", today)),
            "extension_months": int(law_figures.value("nz_complaint_deadline_extension_months", today)),
            "long_stop_years": int(law_figures.value("nz_complaint_long_stop_years", today)),
            "at_risk_days": AT_RISK_DAYS, "working_days": wd.WEEKDAYS, "working_days_said": wd.WEEKDAYS_SAID}


def scheme_from(received: date, clock: dict) -> tuple[date, str]:
    """The day from which the client may go to the scheme with no final decision, and what it rests on."""
    law = wd.add_months(received, clock["scheme_months"])
    own = clock.get("scheme_period_days")
    if own and received + timedelta(days=own) < law:
        return received + timedelta(days=own), "scheme_rules"
    return law, "regulations"


def worked(c: Complaint, events: list[ComplaintEvent], clock: dict, today: date) -> dict:
    """Where one complaint stands, from its steps and the firm's day."""
    by_kind: dict[str, ComplaintEvent] = {}
    for e in sorted(events, key=lambda e: (e.happened_on, e.created_at)):
        by_kind.setdefault(e.kind, e)
    closing = next((by_kind[k] for k in CLOSING if k in by_kind), None)
    notice_due = wd.add_weekdays(c.received_on, clock["notice_days"])
    notice = by_kind.get("notice_given")
    go_from, basis = scheme_from(c.received_on, clock)
    if notice is not None:
        notice_state = "given_late" if notice.happened_on > notice_due else "given"
    elif closing is not None and closing.happened_on <= notice_due:
        notice_state = "resolved_sooner"            # reg 229F: unless the complaint is resolved sooner
    else:
        notice_state = "overdue" if today > notice_due else "due"
    if closing is not None:
        status = closing.kind
    else:
        left = (go_from - today).days
        status = "past_period" if left < 0 else "at_risk" if left <= clock["at_risk_days"] else "open"
    decision = by_kind.get("resolved")
    deadline = by_kind.get("deadline_notice")
    limit = wd.add_months(deadline.happened_on, clock["deadline_months"]) if deadline else None
    return {"status": status, "notice_due_on": notice_due.isoformat(), "notice_state": notice_state,
            "notice_given_on": notice.happened_on.isoformat() if notice else None,
            "scheme_from": go_from.isoformat(), "scheme_basis": basis,
            "days_to_scheme": None if closing else (go_from - today).days,
            "closed_on": closing.happened_on.isoformat() if closing else None,
            "outcome": decision.outcome if decision else None,
            "days_taken": (closing.happened_on - c.received_on).days if closing else None,
            "decided_after_period": bool(decision and decision.happened_on > go_from),
            "deadline_notice_on": deadline.happened_on.isoformat() if deadline else None,
            # With a deadline notice the client has three months; with none recorded that limit does not run.
            "scheme_deadline": limit.isoformat() if limit else None,
            "deadline_state": (None if decision is None else "no_deadline_notice" if deadline is None
                               else "passed" if today > limit else "running"),
            "at_scheme": "escalated_scheme" in by_kind,
            "scheme_reference": by_kind["escalated_scheme"].reference if "escalated_scheme" in by_kind else None,
            "long_stop": LONG_STOP}


def view(c: Complaint, events: list[ComplaintEvent], clock: dict, today: date, household: str | None = None) -> dict:
    ordered = sorted(events, key=lambda e: (e.happened_on, e.created_at))
    return {"id": str(c.id), "reference": c.reference, "complainant": c.complainant, "household": household,
            "household_id": str(c.household_id) if c.household_id else None, "source": c.source,
            "source_label": SOURCES.get(c.source, c.source), "category": c.category,
            "category_label": CATEGORIES.get(c.category, c.category), "about_advice": bool(c.about_advice), "summary": c.summary,
            "received_on": c.received_on.isoformat(), "recorded_by": c.recorded_by, "document": c.document,
            "told_compliance": c.task_id is not None, **worked(c, events, clock, today),
            "links": [{"kind": e.link_kind, "kind_label": LINKS.get(e.link_kind, e.link_kind), "id": e.link_id, "label": e.reference}
                      for e in ordered if e.kind == "linked"],
            "events": [{"kind": e.kind, "label": EVENTS.get(e.kind, e.kind), "on": e.happened_on.isoformat(), "outcome": e.outcome,
                        "reference": e.reference, "note": e.note, "by": e.recorded_by} for e in ordered]}


def caps(today: date) -> list[dict]:
    return [{"key": k, "label": law_figures.get(k, today).label, "amount": law_figures.value(k, today), "currency": "NZD"} for k in CAPS]


async def overview(session: AsyncSession, firm: Firm) -> dict:
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "market": "NZ", "complaints": [], "counts": {}}
    clock = clocks(firm, today)
    rows = (await session.execute(select(Complaint).where(Complaint.firm_id == firm.id).order_by(Complaint.received_on.desc()))).scalars().all()
    events = await complaints._events(session, firm.id)
    names = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    items = [view(c, events.get(c.id, []), clock, today, names.get(c.household_id)) for c in rows]
    order = {"past_period": 0, "at_risk": 1, "open": 2, "resolved": 3, "withdrawn": 4}
    live = ("past_period", "at_risk", "open")
    items.sort(key=lambda i: (order[i["status"]], i["scheme_from"] if i["status"] in live else ""))
    counts = {s: sum(1 for i in items if i["status"] == s) for s in order}
    counts.update(total=len(items), notice_overdue=sum(1 for i in items if i["notice_state"] == "overdue"),
                  notice_late=sum(1 for i in items if i["notice_state"] == "given_late"),
                  at_scheme=sum(1 for i in items if i["at_scheme"]),
                  no_deadline_notice=sum(1 for i in items if i["deadline_state"] == "no_deadline_notice"),
                  about_advice_open=sum(1 for i in items if i["about_advice"] and i["status"] in live))
    return {"applies": True, "market": "NZ", "as_of": today.isoformat(), "complaints": items, "counts": counts, "clocks": clock,
            "caps": caps(today), "scheme": nz_registration.scheme_view(firm), "law": wd.cite(LAW, today),
            "sources": SOURCES, "categories": CATEGORIES, "events": EVENTS, "outcomes": OUTCOMES, "notes": NOTES,
            "empty": None if items else "No complaint is on the register. That does not mean none was made.",
            "not_compliance": NOT_COMPLIANCE}


async def staff_view(session: AsyncSession, firm: Firm, role) -> dict:
    """The register for a role that reads it; for anyone else only that they may record."""
    role = UserRole(role)
    if role in READERS:
        return {**await overview(session, firm), "can_record": role in RECEIVERS, "can_decide": role in DECIDERS}
    return {"applies": applies(firm), "market": "NZ", "complaints": [], "counts": {}, "can_record": role in RECEIVERS,
            "can_decide": False, "readers_only": True}


def said(v: dict) -> str:
    if not v.get("applies"):
        return "This register reads New Zealand's clocks, for a firm in New Zealand."
    if v.get("readers_only"):
        return "The register is read by compliance, a branch leader, operations and an administrator."
    c, k = v["counts"], v["clocks"]
    scheme = v["scheme"]
    return (f"{c['total']} complaint(s): {c['past_period']} past the day the client may go to the scheme, {c['at_risk']} near it, "
            f"{c['open']} open, {c['resolved']} with a final decision, {c['withdrawn']} withdrawn; {c['notice_overdue']} with the "
            f"{k['notice_days']}-working-day notice not on record. "
            + (f"The firm's scheme on file is {scheme['name']}. " if scheme["state"] == "on_file" else
               "No dispute resolution scheme is on file for the firm, which does not mean it has none. ")
            + "Working days are counted as weekdays and public holidays are not modelled, so a date here can fall earlier than "
              "the law's. The six-year long stop is not worked. Nothing is sent from here, and this does not say the firm "
              "handles complaints in good order.")


# -- Recording -----------------------------------------------------------------------------------------------

async def prepare_complaint(session: AsyncSession, firm: Firm, role, *, complainant: str | None = None, source: str | None = None,
                            category: str | None = None, summary: str | None = None, received_on=None, household_id=None,
                            reference: str | None = None, document: str | None = None, about_advice: bool | None = None,
                            scores_reference: str | None = None) -> dict:
    _refuse(firm)
    if UserRole(role) not in RECEIVERS:
        raise ComplaintError("A complaint is recorded by someone who looks after clients: an adviser, paraplanner, operations, "
                             "compliance or a branch leader.")
    if scores_reference:
        raise ComplaintError("A SCORES number belongs to an Indian complaint; leave it out.")
    today = firm_time.today(firm)
    who = " ".join((complainant or "").split())
    if len(who) < 2:
        raise ComplaintError("Name the complainant.")
    src = (source or "").strip().lower()
    if src not in SOURCES:
        raise ComplaintError(f"Say where it came in: one of {', '.join(SOURCES)}.")
    cat = (category or "").strip().lower()
    if cat not in CATEGORIES:
        raise ComplaintError(f"The category is one of {', '.join(CATEGORIES)}.")
    words = " ".join((summary or "").split())
    if len(words) < 10:
        raise ComplaintError("Give what the complainant said, in their words or a faithful summary.")
    on = complaints._day(received_on, "date it was received") if received_on else today
    if on > today:
        raise ComplaintError("A complaint cannot be received in the future.")
    household = None
    if household_id:
        household = await session.get(Household, complaints._uuid(household_id, "household id"))
        if household is None or household.firm_id != firm.id:
            raise ComplaintError("That household is not this firm's.")
    ref = (reference or "").strip() or await complaints._next_reference(session, firm, today)
    if (await session.execute(select(Complaint.id).where(Complaint.firm_id == firm.id, Complaint.reference == ref))).first():
        raise ComplaintError(f"Reference {ref} is already on the register.")
    clock = clocks(firm, today)
    go_from, basis = scheme_from(on, clock)
    return {"complainant": who[:200], "source": src, "category": cat, "summary": words[:4000], "received_on": on, "household": household,
            "reference": ref[:40], "document": (document or "").strip()[:300] or None,
            "about_advice": bool(about_advice) or cat in ADVICE_CATEGORIES, "clock": clock,
            "notice_due": wd.add_weekdays(on, clock["notice_days"]), "scheme_from": go_from, "scheme_basis": basis,
            "scheme": nz_registration.scheme_view(firm)}


async def record_complaint(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_complaint(session, firm, role, **terms)
    row = Complaint(firm_id=firm.id, reference=p["reference"], scores_reference=None,
                    household_id=p["household"].id if p["household"] else None, complainant=p["complainant"], source=p["source"],
                    category=p["category"], about_advice=p["about_advice"], summary=p["summary"], received_on=p["received_on"],
                    recorded_by=by, document=p["document"], created_at=utcnow())
    session.add(row)
    await session.flush()
    # Every complaint is told to compliance with the day its notice is due: the clock is two working days.
    compliance = await complaints._compliance_user(session, firm.id)
    task = Task(firm_id=firm.id, household_id=row.household_id, title=f"Complaint {row.reference}: give the process overview and scheme details"[:280],
                detail=(f"Received {row.received_on.isoformat()} by {SOURCES[row.source].lower()}"
                        + (", about advice" if row.about_advice else "")
                        + f". The notice is due by {p['notice_due'].isoformat()} unless the complaint is resolved sooner (working days "
                          "counted as weekdays). Record it on the complaints register when it is given; nothing is sent from here."),
                status=TaskStatus.OPEN, due_date=p["notice_due"], source=TASK_SOURCE,
                subject_label=p["household"].name if p["household"] else row.complainant,
                assigned_to=compliance.id if compliance else None, assigned_by=None)
    session.add(task)
    await session.flush()
    row.task_id = task.id
    await ledger.append_entry(session, firm_id=firm.id, event_type="complaint_recorded", actor=by, content={
        "complaint_id": str(row.id), "reference": row.reference, "source": row.source, "category": row.category,
        "about_advice": row.about_advice, "received_on": row.received_on.isoformat(), "market": "NZ"})
    return {"recorded": row.reference, **await overview(session, firm)}


async def prepare_event(session: AsyncSession, firm: Firm, role, *, complaint=None, kind: str | None = None, happened_on=None,
                        outcome: str | None = None, reference: str | None = None, note: str | None = None,
                        link_kind: str | None = None, link: str | None = None, deadline_notice=None) -> dict:
    _refuse(firm)
    c = await complaints.find(session, firm.id, complaint)
    k = (kind or "").strip().lower()
    if k not in EVENTS:
        raise ComplaintError(f"A step is one of {', '.join(EVENTS)}.")
    role = UserRole(role)
    if k == "linked":
        if role not in LINKERS:
            raise ComplaintError("A record is linked to a complaint by compliance, a branch leader or operations.")
    elif k == "notice_given":
        if role not in RECEIVERS:
            raise ComplaintError(f"{EVENTS[k]} is recorded by someone who looks after clients.")
    elif role not in DECIDERS:
        raise ComplaintError(f"{EVENTS[k]} is compliance's or a branch leader's to record: it is not decided by the adviser a "
                             "complaint may be about.")
    today = firm_time.today(firm)
    on = complaints._day(happened_on, "date") if happened_on else today
    if on > today:
        raise ComplaintError("A step cannot be dated in the future.")
    if on < c.received_on:
        raise ComplaintError(f"{c.reference} was received on {c.received_on.isoformat()}; a step cannot come before it.")
    events = (await session.execute(select(ComplaintEvent).where(ComplaintEvent.complaint_id == c.id))).scalars().all()
    have = {e.kind for e in events}
    if k in have and k != "linked":
        raise ComplaintError(f"{c.reference} already has '{EVENTS[k].lower()}' recorded.")
    closed = [e for e in events if e.kind in CLOSING]
    if closed and k not in AFTER_CLOSE:
        raise ComplaintError(f"{c.reference} was closed on {closed[0].happened_on.isoformat()}.")
    ref = (reference or "").strip()[:120] or None
    words = " ".join((note or "").split())[:2000] or None
    with_notice = False
    if k == "resolved":
        if (outcome or "").strip().lower() not in OUTCOMES:
            raise ComplaintError(f"A final decision names its outcome: {', '.join(OUTCOMES)}.")
        if not words or len(words) < 3:
            raise ComplaintError("Say what was decided, in a sentence the complainant could be sent.")
        with_notice = str(deadline_notice).strip().lower() in ("true", "yes", "1") if deadline_notice is not None else False
    elif deadline_notice not in (None, "", False):
        raise ComplaintError("deadline_notice goes with the final decision (kind resolved), or is its own step (kind deadline_notice).")
    if k == "withdrawn" and (not words or len(words) < 3):
        raise ComplaintError("Say how it was withdrawn: the complainant's own words or message.")
    if k == "notice_given" and not ref:
        raise ComplaintError("Say where the notice is filed (reference): the email or letter that gave the process overview and "
                             "the scheme's name and contacts.")
    if k == "deadline_notice":
        decision = next((e for e in events if e.kind == "resolved"), None)
        if decision is None:
            raise ComplaintError(f"A deadline notice goes with the final decision, which is not recorded on {c.reference}.")
        if on < decision.happened_on:
            raise ComplaintError(f"A deadline notice cannot be dated before the final decision of {decision.happened_on.isoformat()}.")
        if not ref:
            raise ComplaintError("Say where the written decision carrying the deadline notice is filed (reference).")
    if k == "escalated_scheme" and not ref:
        raise ComplaintError("Give the scheme's own reference for the complaint.")
    found = None
    if k == "linked":
        if (link_kind or "").strip().lower() not in LINKS:
            raise ComplaintError(f"Say which record to link: link_kind is one of {', '.join(LINKS)}.")
        found = await complaints._linked_record(session, firm, c, link_kind, link)
        if any(e.kind == "linked" and e.link_kind == found["kind"] and e.link_id == found["id"] for e in events):
            raise ComplaintError(f"That record is already linked to {c.reference}.")
        ref = found["label"][:120]
    clock = clocks(firm, today)
    go_from, _basis = scheme_from(c.received_on, clock)
    return {"complaint": c, "kind": k, "happened_on": on, "outcome": (outcome or "").strip().lower() or None if k == "resolved" else None,
            "reference": ref, "note": words, "link_kind": found["kind"] if found else None, "link_id": found["id"] if found else None,
            "with_deadline_notice": with_notice, "after_period": k == "resolved" and on > go_from,
            "scheme_deadline": wd.add_months(on, clock["deadline_months"]) if (with_notice or k == "deadline_notice") else None,
            "notice_due": wd.add_weekdays(c.received_on, clock["notice_days"]), "scheme": nz_registration.scheme_view(firm)}


async def record_event(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_event(session, firm, role, **terms)
    c = p["complaint"]
    if p["kind"] in CLOSING:     # exactly once: lock and re-read
        await session.execute(select(Complaint).where(Complaint.id == c.id).with_for_update().execution_options(populate_existing=True))
        if (await session.execute(select(ComplaintEvent.id).where(ComplaintEvent.complaint_id == c.id, ComplaintEvent.kind.in_(CLOSING)))).first():
            raise ComplaintError(f"{c.reference} is already closed.")
    now = utcnow()
    session.add(ComplaintEvent(firm_id=firm.id, complaint_id=c.id, kind=p["kind"], happened_on=p["happened_on"], outcome=p["outcome"],
                               reference=p["reference"], note=p["note"], link_kind=p["link_kind"], link_id=p["link_id"],
                               recorded_by=by, created_at=now))
    if p["with_deadline_notice"]:
        session.add(ComplaintEvent(firm_id=firm.id, complaint_id=c.id, kind="deadline_notice", happened_on=p["happened_on"],
                                   reference=p["reference"] or "With the written final decision", recorded_by=by,
                                   created_at=now + timedelta(microseconds=1)))
    await session.flush()
    if (p["kind"] in CLOSING or p["kind"] == "notice_given") and c.task_id:
        t = await session.get(Task, c.task_id)
        if t is not None and str(getattr(t.status, "value", t.status)) == TaskStatus.OPEN.value:
            t.status = TaskStatus.DONE
    await ledger.append_entry(session, firm_id=firm.id, event_type="complaint_event_recorded", actor=by, content={
        "complaint_id": str(c.id), "reference": c.reference, "kind": p["kind"], "on": p["happened_on"].isoformat(), "outcome": p["outcome"],
        "reference_given": p["reference"], "deadline_notice": p["with_deadline_notice"], "link_kind": p["link_kind"],
        "link_id": p["link_id"], "market": "NZ"})
    return {"recorded": f"{c.reference}: {EVENTS[p['kind']].lower()}", **await overview(session, firm)}


async def for_brief(session: AsyncSession, firm: Firm, brief: dict | None, *, household_id, role=None) -> dict | None:
    """A meeting brief's history for a New Zealand firm: that the register is kept, and for a register reader the household's
    counts. Never a complainant's words."""
    history = (brief or {}).get("history")
    if not history or not applies(firm):
        return brief
    said_: dict = {"register": True}
    if role in READERS:
        rows = (await session.execute(select(Complaint.id).where(Complaint.firm_id == firm.id,
                                                                 Complaint.household_id == household_id))).scalars().all()
        events = await complaints._events(session, firm.id)
        said_["on_file"] = len(rows)
        said_["open"] = sum(1 for i in rows if not any(e.kind in CLOSING for e in events.get(i, [])))
    return {**brief, "history": {**history, "complaints": said_,
                                 "not_kept_here": [x for x in history.get("not_kept_here") or [] if x != "Complaints"]}}
