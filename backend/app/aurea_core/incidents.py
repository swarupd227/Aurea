"""Incidents, the reporting clock, playbooks, drills and change-freeze windows (B-477, India L200-4 sections 8, 9 and 11).

Compliance records, from what happened and from documents. Each record is added and never edited:

  an incident   an exchange, registrar, payment-rail or system outage, or a cyber incident, with the time it was noticed. What is done about
                it is a later step: a classification, a report made to an authority, a manual path, a request to extend a cut-off, a client
                communication (citing the advertisement approval it rests on), a restoration, a note, a withdrawal, closing
  a playbook    a version in the governance register (`governance.PLAYBOOKS`), from the approved document
  a drill       when a playbook was drilled, against the version standing that day, and what it found
  a freeze      a change-freeze window, such as the one around the financial year's end, or the withdrawal of one

**One clock is worked, and only for a cyber incident.** Where compliance classifies an incident as cyber, the hours in the law figure
`in_cert_in_report_hours` run from the time it was noticed. The figure is **assumed**: neither the CERT-In Directions nor their list of
incident kinds was read, and counsel has not reviewed it unless compliance records that. A report recorded after the hours reads late.
An incident with no classification, or one classified otherwise, gets no clock, and the register says which. **No other clock is worked**:
nothing under SEBI's cyber framework or an exchange's continuity norms was read, so those read "no clock" however the report is recorded.

**Depth (B-612, L200-8 India section 6).** A report may be recorded as made to the Data Protection Board of India or to the people
affected (`PARTIES`). No clock is worked for either: the Data Protection Act and its Rules were not read, and who is told of a breach and
when is for counsel. A playbook's **notification tree** is recorded by compliance from the approved playbook: who is told, in the order the
playbook gives, within the time it states where it states one, and who tells them. It is recorded whole for one version, and a later
recording stands over an earlier one, which stays on file. An incident is read against the tree of the playbook version standing when it
was noticed: each line shows the first report recorded to that party and whether it fell inside the playbook's own time. That time is the
firm's, never a legal clock, and a tree tells nobody. A drill that rehearsed the reporting clock may carry how long the rehearsed report
took (`report_minutes`, from the drill record), read against the same assumed hours as they stood on the day it was held; with none it
reads "not timed", never inside.

Where an incident stands is worked out from its steps and never set. **Nothing is filed or sent**: a report or a communication is what a
person says was made. **A freeze window is shown and enforces nothing**: no order, model, rule or deployment reads it. A playbook with no
drill reads "not recorded", and no drill cycle is assumed. An empty register does not mean nothing happened. Nothing here says the firm is
compliant.
"""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import ad_approval, counsel_review, firm_time, governance, law_figures
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.incidents import DrillRecord, FreezeWindow, Incident, IncidentStep, PlaybookNotification
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = frozenset({UserRole.COMPLIANCE})
READERS = governance.READERS                      # compliance, a branch leader, operations and an administrator
FIGURE = "in_cert_in_report_hours"

# category -> (label, the playbook it is read against)
CATEGORIES = {
    "exchange_outage": ("Exchange or clearing outage", "playbook_exchange"),
    "registrar_outage": ("Registrar or fund platform outage", "playbook_registrar"),
    "payment_rail": ("UPI or bank-rail incident", "playbook_payment_rail"),
    "system_outage": ("Firm or vendor system outage", "playbook_system"),
    "cyber": ("Cyber security incident", "playbook_cyber"),
    "other": ("Another incident", None),
}
CLASSIFICATIONS = {"cyber": "Cyber incident", "cyber_not_listed": "Cyber, held not of a kind CERT-In lists", "not_cyber": "Not a cyber incident"}
PARTIES = {"cert_in": "CERT-In", "sebi": "SEBI", "exchange": "Stock exchange or clearing corporation", "depository": "Depository",
           "registrar": "Registrar or fund platform", "bank_or_rail": "Bank or payment rail", "vendor": "Vendor", "other": "Another body",
           # B-612: a personal data breach. Recorded as made; no clock is worked for either (NO_CLOCK_READ).
           "dp_board": "Data Protection Board of India", "affected_people": "People affected (data principals)"}
# Who a tree may also name inside the firm. A report step is made to an outside party only.
TREE_PARTIES = {**PARTIES, "clients": "Clients", "management": "The firm's management", "compliance_officer": "Compliance officer"}
TIMING = {"not_rehearsed": "Clock not rehearsed", "not_timed": "Rehearsed, not timed", "inside": "Inside the hours", "over": "Over the hours"}
TREE_STATES = {"not_recorded": "No notification tree recorded", "standing_version": "Tree of the standing version",
               "earlier_version": "Only an earlier version's tree"}
TOLD = {"told_in_time": "Told inside the playbook's time", "told_late": "Told after the playbook's time", "told": "Told",
        "not_recorded": "Nothing recorded", "not_a_report": "Inside the firm: no step records it"}
TREE_SAID = "The playbook's own order and times, as compliance recorded them. Not a legal clock, and it tells nobody."
STEP_KINDS = {"classification": "Classification", "report": "Report made", "manual_path": "Manual path", "extension_request": "Extension request",
              "communication": "Client communication", "restored": "Service restored", "note": "Note", "withdraw": "Withdraw a step",
              "close": "Close", "reopen": "Reopen"}
WITHDRAWABLE = ("classification", "report", "manual_path", "extension_request", "communication", "restored")
CITATIONS = {"approved": "Approved wording", "text_changed": "Words differ from the approval", "rejected": "The decision cited is a rejection",
             "none_cited": "No approval cited"}
CLOCK_STATES = {"not_classified": "Not classified: no clock", "no_clock": "No CERT-In clock", "running": "Clock running",
                "past_due": "Hours passed, no report recorded", "in_time": "Reported in time", "late": "Reported late"}
RESULTS = {"passed": "Passed", "gaps": "Gaps found", "failed": "Failed"}
TESTED = {"not_recorded": "No drill recorded", "current_version": "Standing version drilled", "earlier_version": "Only an earlier version drilled"}
FREEZE_STATES = {"upcoming": "Upcoming", "in_force": "In force", "ended": "Ended", "withdrawn": "Withdrawn"}
# What has a clock nowhere here, said wherever the one that does is shown.
NO_CLOCK_READ = [
    {"key": "sebi_cyber", "label": "SEBI cyber framework (CSCRF)", "said": "No clock worked: not read for this build, for counsel"},
    {"key": "exchange_continuity", "label": "Exchange and clearing continuity norms", "said": "No clock worked: not read for this build, for counsel"},
    {"key": "dpdp_breach", "label": "Personal data breach notice (Data Protection Board, people affected)",
     "said": "No clock worked: the Act and its Rules were not read for this build; who is told and when is for counsel"},
]
EMPTY = "No incident is on the register. That does not mean none happened."
FREEZE_SAID = "Shown only: a freeze window blocks no order, change or deployment."
NOTE = ("From what compliance recorded. Nothing is filed or sent. The reporting hours are assumed and unreviewed unless counsel's review is "
        "recorded, and nothing here says the firm is compliant.")
_MOMENT = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


class IncidentError(ValueError):
    """This cannot be recorded or read, with the reason."""


def applies(firm: Firm | None) -> bool:
    return governance.applies(firm)


def _words(value) -> str:
    return " ".join(str(value or "").split())


def _fits(value: str, limit: int, what: str) -> str:
    if len(value) > limit:
        raise IncidentError(f"The {what} is over {limit:,} characters.")
    return value


def _sentence(value, least: int, limit: int, ask: str, what: str) -> str:
    words = _words(value)
    if len(words) < least:
        raise IncidentError(ask)
    return _fits(words, limit, what)


def _day(value, label: str) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        raise IncidentError(f"Give the {label} as YYYY-MM-DD.")


def _instant(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc) if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _moment(value, firm: Firm, label: str) -> datetime:
    """A time a person gave, on the firm's clock unless it carries its own offset, as a UTC instant."""
    ask = f"Give {label} with its time of day, as YYYY-MM-DD HH:MM on the firm's clock: the reporting clock runs in hours."
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value or "").strip()
        if not _MOMENT.match(text):
            raise IncidentError(ask)
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            raise IncidentError(ask)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=firm_time.zone(firm))
    moment = moment.astimezone(timezone.utc)
    if moment > _instant(utcnow()):
        raise IncidentError(f"{label[0].upper()}{label[1:]} cannot be in the future.")
    return moment


def said_at(moment: datetime | None, firm: Firm) -> str | None:
    """A time on the firm's clock, in words."""
    if moment is None:
        return None
    local = _instant(moment).astimezone(firm_time.zone(firm))
    return f"{local.day} {local:%b %Y}, {local:%H:%M}"


def _iso(moment: datetime | None, firm: Firm) -> str | None:
    return None if moment is None else _instant(moment).astimezone(firm_time.zone(firm)).isoformat(timespec="seconds")


def _minutes(start: datetime, end: datetime) -> int:
    return int((_instant(end) - _instant(start)).total_seconds() // 60)


# -- Working an incident from its steps ----------------------------------------------------------------------

def standing(steps: list[IncidentStep]) -> list[IncidentStep]:
    """The steps that count: every one a later withdrawal has not taken back."""
    withdrawn = {s.target_number for s in steps if s.kind == "withdraw"}
    return [s for s in sorted(steps, key=lambda s: s.number) if s.number not in withdrawn]


def classification_of(steps: list[IncidentStep]) -> IncidentStep | None:
    found = [s for s in standing(steps) if s.kind == "classification"]
    return found[-1] if found else None


def status_of(steps: list[IncidentStep]) -> str:
    found = [s for s in sorted(steps, key=lambda s: s.number) if s.kind in ("close", "reopen")]
    return "closed" if found and found[-1].kind == "close" else "open"


def clock_of(row: Incident, steps: list[IncidentStep], firm: Firm, now: datetime | None = None) -> dict:
    """The CERT-In clock, worked from the time noticed and the first standing report to CERT-In. Only a cyber classification starts it."""
    now = _instant(now or utcnow())
    today = firm_time.today(firm, now)
    cls = classification_of(steps)
    reports = sorted((s for s in standing(steps) if s.kind == "report" and s.party == "cert_in"), key=lambda s: _instant(s.happened_at))
    first = reports[0] if reports else None
    out = {"applies": False, "state": "not_classified" if cls is None else "no_clock", "figure": FIGURE, "hours": None, "basis": None,
           "due_at": None, "due_said": None, "reported_said": said_at(first.happened_at, firm) if first else None,
           "minutes_to_report": _minutes(row.noticed_at, first.happened_at) if first else None, "minutes_left": None, "minutes_over": None}
    if cls is not None and cls.classification == "cyber":
        hours = law_figures.value(FIGURE, today)
        due = _instant(row.noticed_at) + timedelta(hours=hours)
        out.update(applies=True, hours=hours, basis="assumed", due_at=_iso(due, firm), due_said=said_at(due, firm))
        if first is not None:
            late = _instant(first.happened_at) > due
            out.update(state="late" if late else "in_time", minutes_over=_minutes(due, first.happened_at) if late else None)
        elif now > due:
            out.update(state="past_due", minutes_over=_minutes(due, now))
        else:
            out.update(state="running", minutes_left=_minutes(now, due))
    out["label"] = CLOCK_STATES[out["state"]]
    return out


def _clock_item(row: Incident, steps: list[IncidentStep], firm: Firm) -> dict | None:
    """The date an open incident owes its CERT-In report, as the calendar and the reminders read it; None where none is owed."""
    clock = clock_of(row, steps, firm)
    if status_of(steps) == "closed" or clock["state"] not in ("running", "past_due"):
        return None
    due = firm_time.today(firm, datetime.fromisoformat(clock["due_at"]))
    return {"kind": "incident_clock", "due": due, "state": "overdue" if clock["state"] == "past_due" else "due_soon",
            "label": f"{row.reference}: CERT-In report, {clock['hours']:g} hours from noticing, by {clock['due_said']}",
            "source": f"The reporting hours in law_figures ({FIGURE}), from the time the incident was noticed as recorded",
            "assumed": "the hours are assumed from research notes and unreviewed; the CERT-In Directions were not read", "detail": None}


# -- Rows ----------------------------------------------------------------------------------------------------

async def _incidents(session: AsyncSession, firm_id: uuid.UUID) -> list[tuple[Incident, list[IncidentStep]]]:
    rows = (await session.execute(select(Incident).where(Incident.firm_id == firm_id)
                                  .order_by(Incident.noticed_at.desc(), Incident.reference.desc()))).scalars().all()
    steps: dict[uuid.UUID, list[IncidentStep]] = {}
    for s in (await session.execute(select(IncidentStep).where(IncidentStep.firm_id == firm_id).order_by(IncidentStep.number))).scalars().all():
        steps.setdefault(s.incident_id, []).append(s)
    return [(r, steps.get(r.id, [])) for r in rows]


async def _drills(session: AsyncSession, firm_id: uuid.UUID) -> list[DrillRecord]:
    return list((await session.execute(select(DrillRecord).where(DrillRecord.firm_id == firm_id)
                                       .order_by(DrillRecord.held_on, DrillRecord.created_at, DrillRecord.id))).scalars().all())


async def _trees(session: AsyncSession, firm_id: uuid.UUID) -> dict[tuple[str, str], list[PlaybookNotification]]:
    """Each playbook version's standing notification tree: the lines of its latest recording, in the playbook's order."""
    rows = (await session.execute(select(PlaybookNotification).where(PlaybookNotification.firm_id == firm_id)
                                  .order_by(PlaybookNotification.recording, PlaybookNotification.position))).scalars().all()
    latest: dict[tuple[str, str], int] = {}
    for r in rows:
        latest[(r.playbook, r.version)] = max(latest.get((r.playbook, r.version), 0), r.recording)
    out: dict[tuple[str, str], list[PlaybookNotification]] = {}
    for r in rows:
        if r.recording == latest[(r.playbook, r.version)]:
            out.setdefault((r.playbook, r.version), []).append(r)
    return out


def _within_said(minutes: int | None) -> str:
    if minutes is None:
        return "No time stated"
    hours, rest = divmod(int(minutes), 60)
    return f"{hours}h {rest}m" if hours and rest else f"{hours}h" if hours else f"{rest}m"


def _tree_lines(lines: list[PlaybookNotification]) -> list[dict]:
    return [{"position": l.position, "party": l.party, "party_label": TREE_PARTIES.get(l.party, l.party), "within_minutes": l.within_minutes,
             "within_said": _within_said(l.within_minutes), "told_by": l.told_by} for l in lines]


def _tree_view(trees: dict, kind: str, version: str | None, earlier: list[str]) -> dict:
    """The tree a playbook's standing version carries; where only an earlier version has one, that is said and its lines shown."""
    lines = trees.get((kind, version)) if version else None
    state, of = ("standing_version", version) if lines else ("not_recorded", None)
    if not lines:
        for v in earlier:               # newest earlier version first
            if trees.get((kind, v)):
                lines, state, of = trees[(kind, v)], "earlier_version", v
                break
    lines = lines or []
    return {"state": state, "label": TREE_STATES[state], "version": of, "lines": _tree_lines(lines),
            "document": lines[0].source_document if lines else None, "by": lines[0].recorded_by if lines else None,
            "recording": lines[0].recording if lines else None}


def timing_of(d: DrillRecord) -> dict:
    """A drill's rehearsed report against the reporting hours as they stood the day it was held. The hours are the same assumed figure
    the clock works to; a drill with no time recorded is not timed, never inside."""
    if not d.clock_rehearsed:
        state, hours = "not_rehearsed", None
    else:
        hours = law_figures.value(FIGURE, d.held_on)
        state = "not_timed" if d.report_minutes is None else "inside" if d.report_minutes <= hours * 60 else "over"
    return {"state": state, "label": TIMING[state], "minutes": d.report_minutes if d.clock_rehearsed else None,
            "said": _within_said(d.report_minutes) if d.clock_rehearsed and d.report_minutes is not None else None,
            "hours": hours, "basis": "assumed" if hours is not None else None,
            "minutes_over": int(d.report_minutes - hours * 60) if state == "over" else None}


async def _freezes(session: AsyncSession, firm_id: uuid.UUID) -> list[FreezeWindow]:
    return list((await session.execute(select(FreezeWindow).where(FreezeWindow.firm_id == firm_id)
                                       .order_by(FreezeWindow.starts_on, FreezeWindow.reference))).scalars().all())


async def find(session: AsyncSession, ref, *, firm_id: uuid.UUID, lock: bool = False) -> Incident:
    text = str(ref or "").strip()
    try:
        match = Incident.id == uuid.UUID(text)
    except ValueError:
        match = Incident.reference == text.upper()
    stmt = select(Incident).where(Incident.firm_id == firm_id, match)
    if lock:     # exactly once: the record is locked and its steps read again under the lock
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise IncidentError("That incident is not on the register here. read_incidents lists them by reference.")
    return row


async def _steps(session: AsyncSession, row: Incident) -> list[IncidentStep]:
    return list((await session.execute(select(IncidentStep).where(IncidentStep.incident_id == row.id).order_by(IncidentStep.number))).scalars().all())


async def _lock_firm(session: AsyncSession, firm: Firm) -> None:
    """A new record is checked against the others under the firm's lock, so two confirmations cannot both add it."""
    await session.execute(select(Firm.id).where(Firm.id == firm.id).with_for_update())


def _require(firm: Firm, role) -> None:
    if not applies(firm):
        raise IncidentError("This firm holds no Indian licence, so it has no incident register.")
    if UserRole(role) not in RECORDERS:
        raise IncidentError("Compliance records incidents, playbooks, drills and freeze windows.")


# -- Reading -------------------------------------------------------------------------------------------------

def _playbook_on(rows: list, day: date):
    """The version standing on a day: the latest approved on or before it."""
    found = [r for r in rows if r.approved_on <= day]
    return found[-1] if found else None


def _notifications(row: Incident, live: list[IncidentStep], kinds: list[str], books: dict[str, list], trees: dict, noticed_day: date) -> list[dict]:
    """The incident against the notification tree of each playbook it is read against, in the version standing when it was noticed. Each
    line shows the first standing report to that party, and for clients the first client communication recorded. A line for someone
    inside the firm has no step to be read against."""
    out = []
    for kind in kinds:
        standing_version = _playbook_on(books[kind], noticed_day) if kind else None
        lines = trees.get((kind, standing_version.version)) if standing_version else None
        if not lines:
            out.append({"playbook": kind, "label": governance.PLAYBOOKS[kind], "version": standing_version.version if standing_version else None,
                        "state": "not_recorded", "state_label": TREE_STATES["not_recorded"], "lines": []})
            continue
        told = []
        for l in _tree_lines(lines):
            made = [s for s in live if (s.kind == "communication" if l["party"] == "clients" else s.kind == "report" and s.party == l["party"])]
            first = min(made, key=lambda s: _instant(s.happened_at), default=None)
            if l["party"] not in PARTIES and l["party"] != "clients":
                state, took = "not_a_report", None
            elif first is None:
                state, took = "not_recorded", None
            else:
                took = _minutes(row.noticed_at, first.happened_at)
                state = "told" if l["within_minutes"] is None else "told_in_time" if took <= l["within_minutes"] else "told_late"
            told.append({**l, "state": state, "state_label": TOLD[state], "minutes_from_noticing": took,
                         "took_said": _within_said(took) if took is not None else None, "step": first.number if first else None})
        out.append({"playbook": kind, "label": governance.PLAYBOOKS[kind], "version": standing_version.version, "state": "recorded",
                    "state_label": "Tree recorded", "lines": told})
    return out


def _view(firm: Firm, row: Incident, steps: list[IncidentStep], books: dict[str, list], now: datetime, trees: dict | None = None) -> dict:
    cls = classification_of(steps)
    live = standing(steps)
    restored = next((s for s in reversed(live) if s.kind == "restored"), None)
    noticed_day = firm_time.today(firm, _instant(row.noticed_at))
    kinds = [CATEGORIES[row.category][1]]
    if cls is not None and cls.classification != "not_cyber" and "playbook_cyber" not in kinds:
        kinds.append("playbook_cyber")
    withdrawn = {s.target_number for s in steps if s.kind == "withdraw"}

    def step(s: IncidentStep) -> dict:
        return {"number": s.number, "kind": s.kind, "label": STEP_KINDS[s.kind], "classification": s.classification, "party": s.party,
                "party_label": PARTIES.get(s.party) if s.party else None, "at_said": said_at(s.happened_at, firm),
                "reference": s.reference, "approval_id": s.approval_id, "citation_state": s.citation_state,
                "citation_label": CITATIONS.get(s.citation_state) if s.citation_state else None, "message_text": s.message_text,
                "note": s.note, "withdraws": s.target_number, "withdrawn": s.number in withdrawn, "by": s.recorded_by,
                "on": firm_time.today(firm, s.created_at).isoformat(),
                "minutes_from_noticing": _minutes(row.noticed_at, s.happened_at) if s.happened_at else None}

    status = status_of(steps)
    return {
        "id": str(row.id), "reference": row.reference, "category": row.category, "category_label": CATEGORIES[row.category][0],
        "summary": row.summary, "noticed_at": _iso(row.noticed_at, firm), "noticed_said": said_at(row.noticed_at, firm),
        "started_said": said_at(row.started_at, firm), "restored_said": said_at(restored.happened_at, firm) if restored else None,
        "minutes_down": _minutes(row.started_at, restored.happened_at) if restored and row.started_at else None,
        "status": status, "status_label": "Closed" if status == "closed" else "Open",
        "classification": None if cls is None else {"code": cls.classification, "label": CLASSIFICATIONS[cls.classification], "note": cls.note,
                                                    "by": cls.recorded_by, "number": cls.number},
        # A clock once started and since classified away stays visible.
        "was_classified_cyber": (cls is None or cls.classification != "cyber") and any(
            s.kind == "classification" and s.classification == "cyber" for s in steps),
        "clock": clock_of(row, steps, firm, now),
        "playbooks": [{"kind": k, "label": governance.PLAYBOOKS[k],
                       "version": (v.version if (v := _playbook_on(books[k], noticed_day)) else None)} for k in kinds if k],
        "reports": [step(s) for s in live if s.kind == "report"],
        "notifications": _notifications(row, live, [k for k in kinds if k], books, trees or {}, noticed_day),
        "actions": [step(s) for s in live if s.kind in ("manual_path", "extension_request", "communication")],
        "steps": [step(s) for s in sorted(steps, key=lambda s: s.number)],
        "recorded_by": row.recorded_by, "recorded_on": firm_time.today(firm, row.created_at).isoformat(),
    }


def _readiness(firm: Firm, books: dict[str, list], drills: list[DrillRecord], today: date, trees: dict | None = None) -> list[dict]:
    out = []
    for kind, label in governance.PLAYBOOKS.items():
        rows = books[kind]
        latest = rows[-1] if rows else None
        held = [d for d in drills if d.playbook == kind]
        last = held[-1] if held else None
        tested = ("not_recorded" if last is None else
                  "current_version" if latest and any(d.version == latest.version and d.held_on >= latest.approved_on for d in held)
                  else "earlier_version")
        rehearsed = next((d for d in reversed(held) if d.clock_rehearsed), None)
        nxt = last.next_drill_on if last else None
        out.append({
            "kind": kind, "label": label, "state": governance.state_of(latest, today),
            "version": latest.version if latest else None, "owner": latest.owner if latest else None,
            "approved_on": latest.approved_on.isoformat() if latest else None,
            "next_review_on": latest.next_review_on.isoformat() if latest else None,
            "review_set_by_document": bool(latest and latest.review_set), "document": latest.source_document if latest else None,
            "earlier_versions": [{"version": r.version, "approved_on": r.approved_on.isoformat(), "document": r.source_document}
                                 for r in reversed(rows[:-1])],
            "tested": tested, "tested_label": TESTED[tested],
            "last_drill": None if last is None else _drill_view(last),
            "days_since_drill": None if last is None else (today - last.held_on).days,
            "next_drill_on": nxt.isoformat() if nxt else None, "next_drill_overdue": bool(nxt and nxt < today),
            "clock_rehearsed_on": rehearsed.held_on.isoformat() if rehearsed else None, "drills": len(held),
            # B-612: the last drill that rehearsed the clock, timed against it; and the standing version's notification tree.
            "clock_timing": timing_of(rehearsed) if rehearsed else None,
            "notification_tree": _tree_view(trees or {}, kind, latest.version if latest else None, [r.version for r in reversed(rows[:-1])])})
    return out


def _drill_view(d: DrillRecord) -> dict:
    return {"playbook": d.playbook, "label": governance.PLAYBOOKS.get(d.playbook, d.playbook), "version": d.version,
            "held_on": d.held_on.isoformat(), "scenario": d.scenario, "result": d.result, "result_label": RESULTS[d.result],
            "findings": d.findings, "clock_rehearsed": d.clock_rehearsed, "timing": timing_of(d),
            "next_drill_on": d.next_drill_on.isoformat() if d.next_drill_on else None, "document": d.source_document, "by": d.recorded_by}


def _freeze_views(rows: list[FreezeWindow], today: date) -> list[dict]:
    gone = {r.withdraws: r for r in rows if r.withdraws}
    out = []
    for r in rows:
        if r.withdraws:
            continue
        w = gone.get(r.reference)
        state = "withdrawn" if w else "upcoming" if today < r.starts_on else "in_force" if today <= r.ends_on else "ended"
        out.append({"reference": r.reference, "label": r.label, "starts_on": r.starts_on.isoformat(), "ends_on": r.ends_on.isoformat(),
                    "state": state, "state_label": FREEZE_STATES[state], "days_to_start": (r.starts_on - today).days if state == "upcoming" else None,
                    "days_left": (r.ends_on - today).days if state == "in_force" else None, "reason": r.reason, "document": r.source_document,
                    "by": r.recorded_by, "withdrawn_reason": w.reason if w else None, "withdrawn_by": w.recorded_by if w else None})
    rank = {"in_force": 0, "upcoming": 1, "ended": 2, "withdrawn": 3}
    return sorted(out, key=lambda f: (rank[f["state"]], f["starts_on"]))


async def overview(session: AsyncSession, firm: Firm, *, reference: str | None = None) -> dict:
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "incidents": [], "playbooks": [], "freezes": [],
                "message": "The incident register is kept for a firm holding an Indian licence."}
    now = _instant(utcnow())
    rows = await _incidents(session, firm.id)
    books = await governance.playbook_rows(session, firm.id)
    drills = await _drills(session, firm.id)
    wanted = rows
    if reference:
        row = await find(session, reference, firm_id=firm.id)
        wanted = [(r, s) for r, s in rows if r.id == row.id]
    trees = await _trees(session, firm.id)
    items = [_view(firm, r, s, books, now, trees) for r, s in wanted]
    items.sort(key=lambda i: i["status"] == "closed")
    clocks = [clock_of(r, s, firm, now)["state"] for r, s in rows]
    applied = sum(1 for c in clocks if c in ("running", "past_due", "in_time", "late"))
    playbooks = _readiness(firm, books, drills, today, trees)
    freezes = _freeze_views(await _freezes(session, firm.id), today)
    timed = [timing_of(d) for d in drills if d.clock_rehearsed]
    return {
        "applies": True, "as_of": today.isoformat(), "one": bool(reference), "incidents": items,
        "counts": {"total": len(rows), "open": sum(1 for _, s in rows if status_of(s) == "open"),
                   "closed": sum(1 for _, s in rows if status_of(s) == "closed")},
        "clocks": {"state": "assessed" if applied else "not_assessed", "applied": applied,
                   **{k: clocks.count(k) for k in CLOCK_STATES}},
        "playbooks": playbooks,
        "readiness": {"playbooks": len(playbooks), "on_file": sum(1 for p in playbooks if p["version"]),
                      "standing_drilled": sum(1 for p in playbooks if p["tested"] == "current_version"),
                      "never_drilled": sum(1 for p in playbooks if p["tested"] == "not_recorded"),
                      "clock_rehearsed_on": max((d.held_on.isoformat() for d in drills if d.clock_rehearsed), default=None),
                      # B-612: drills that rehearsed the clock, against the assumed hours. None timed reads not assessed.
                      "clock_drills": {"state": "assessed" if any(t["state"] in ("inside", "over") for t in timed) else "not_assessed",
                                       "rehearsed": len(timed), **{k: sum(1 for t in timed if t["state"] == k) for k in ("inside", "over", "not_timed")}},
                      "trees_recorded": sum(1 for p in playbooks if p["notification_tree"]["state"] == "standing_version")},
        "drills": [_drill_view(d) for d in reversed(drills)],
        "freezes": freezes, "freeze_now": [f for f in freezes if f["state"] == "in_force"], "freeze_said": FREEZE_SAID,
        "law": law_figures.cited([FIGURE], today), "no_clock_read": NO_CLOCK_READ, "tree_said": TREE_SAID,
        "parties": PARTIES, "tree_parties": TREE_PARTIES,
        "categories": {k: v[0] for k, v in CATEGORIES.items()}, "empty": None if rows else EMPTY, "note": NOTE}


async def staff_view(session: AsyncSession, firm: Firm, role, **terms) -> dict:
    """The register for a role that may read it, its law figure beside what counsel said about it."""
    if UserRole(role) not in READERS:
        raise IncidentError("The incident register is read by compliance, a branch leader, operations and an administrator.")
    result = {**await overview(session, firm, **terms), "can_record": UserRole(role) in RECORDERS}
    await counsel_review.annotate(session, firm, result)
    return result


async def deadline_items(session: AsyncSession, firm: Firm) -> list[dict]:
    """What the calendar shows, from recorded days only: an open incident's report, a playbook's review, a planned drill, a freeze window.
    A playbook or drill that is not on file has no date and adds nothing."""
    today = firm_time.today(firm)
    out = [i for row, steps in await _incidents(session, firm.id) if (i := _clock_item(row, steps, firm))]
    books = await governance.playbook_rows(session, firm.id)
    drills = await _drills(session, firm.id)
    for p in _readiness(firm, books, drills, today):
        # Each title carries its day, so the next period raises its own reminder.
        if p["next_review_on"]:
            out.append({"kind": "playbook", "due": date.fromisoformat(p["next_review_on"]), "state": None, "detail": None,
                        "label": f"{p['label']} playbook review, due {p['next_review_on']}",
                        "source": "The playbook register: the day the document sets, else a year after approval",
                        "assumed": None if p["review_set_by_document"] else "a year after approval"})
        if p["next_drill_on"]:
            out.append({"kind": "drill", "due": date.fromisoformat(p["next_drill_on"]), "state": None, "detail": None, "assumed": None,
                        "label": f"{p['label']} drill planned for {p['next_drill_on']}",
                        "source": "The day recorded with the last drill, from its document"})
    for f in _freeze_views(await _freezes(session, firm.id), today):
        if f["state"] in ("upcoming", "in_force"):
            out.append({"kind": "freeze", "due": date.fromisoformat(f["starts_on"]), "assumed": None, "detail": FREEZE_SAID,
                        "state": "in_force" if f["state"] == "in_force" else None,
                        "label": f"Change freeze {f['reference']}: {f['label']}, {f['starts_on']} to {f['ends_on']}",
                        "source": "The freeze window the firm recorded"})
    return out


# -- Opening an incident -------------------------------------------------------------------------------------

def _classification(code, note) -> tuple[str, str | None]:
    c = str(code or "").strip().lower()
    if c not in CLASSIFICATIONS:
        raise IncidentError(f"A classification is one of {', '.join(CLASSIFICATIONS)}.")
    words = _fits(_words(note), 2000, "note") or None
    if c != "cyber" and (words is None or len(words) < 10):
        raise IncidentError("Say in a sentence why no CERT-In clock applies: it stays on record.")
    return c, words


async def prepare_incident(session: AsyncSession, firm: Firm, role, *, category: str | None = None, summary: str | None = None,
                           noticed_at=None, started_at=None, classification: str | None = None, classification_note: str | None = None) -> dict:
    """Everything recording an incident would refuse, refused without writing."""
    _require(firm, role)
    cat = str(category or "").strip().lower()
    if cat not in CATEGORIES:
        raise IncidentError(f"An incident is one of {', '.join(CATEGORIES)}.")
    words = _sentence(summary, 10, 1000, "Say what happened, in a sentence.", "summary")
    noticed = _moment(noticed_at, firm, "the time it was noticed")
    started = _moment(started_at, firm, "the time it started") if started_at else None
    if started is not None and started > noticed:
        raise IncidentError("It cannot have been noticed before it started.")
    code, why = None, None
    if classification or cat == "cyber":     # a cyber incident is classified as one unless compliance says why its clock does not apply
        code, why = _classification(classification or "cyber", classification_note)
        if cat == "cyber" and code == "not_cyber":
            raise IncidentError("An incident recorded as cyber is not classified as not cyber. Record it under another category.")
    rows = await _incidents(session, firm.id)
    for row, _steps_ in rows:
        if row.category == cat and _instant(row.noticed_at) == noticed:
            raise IncidentError(f"{row.reference} is already on the register: the same kind of incident, noticed at that time.")
    year = firm_time.today(firm, noticed).year
    taken = {r.reference for r, _s in rows}
    n = len(rows) + 1
    while f"INC-{year}-{n:04d}" in taken:
        n += 1
    due = noticed + timedelta(hours=law_figures.value(FIGURE, firm_time.today(firm))) if code == "cyber" else None
    return {"reference": f"INC-{year}-{n:04d}", "category": cat, "summary": words, "noticed_at": noticed, "started_at": started,
            "classification": code, "classification_note": why, "due_at": due}


def _step(row: Incident, number: int, kind: str, by: str, **values) -> IncidentStep:
    return IncidentStep(firm_id=row.firm_id, incident_id=row.id, number=number, kind=kind, recorded_by=by, created_at=utcnow(), **values)


async def _remind(session: AsyncSession, firm: Firm, row: Incident) -> list[dict]:
    """The report's task is raised as the clock starts: the daily reminders are too slow for a clock in hours. One task for each incident,
    by the same title the reminders read, so it is not raised twice."""
    from app.aurea_core import india_reminders

    item = _clock_item(row, await _steps(session, row), firm)
    if item is None:
        return []
    today = firm_time.today(firm)
    return await india_reminders.raise_firm_items(session, firm, [{
        "kind": item["kind"], "label": item["label"], "due_on": item["due"].isoformat(), "days": (item["due"] - today).days,
        "state": item["state"], "source": item["source"], "assumed": item["assumed"]}])


async def record_incident(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    _require(firm, role)
    await _lock_firm(session, firm)
    p = await prepare_incident(session, firm, role, **terms)
    row = Incident(firm_id=firm.id, reference=p["reference"], category=p["category"], summary=p["summary"], noticed_at=p["noticed_at"],
                   started_at=p["started_at"], recorded_by=by, created_at=utcnow())
    session.add(row)
    await session.flush()
    if p["classification"]:
        session.add(_step(row, 1, "classification", by, classification=p["classification"], note=p["classification_note"]))
        await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="incident_recorded", actor=by, content={
        "incident_id": str(row.id), "reference": row.reference, "category": row.category, "noticed_at": _iso(row.noticed_at, firm),
        "started_at": _iso(row.started_at, firm), "classification": p["classification"]})
    raised = await _remind(session, firm, row)
    return {"recorded": row.reference, "tasks_raised": raised, **await staff_view(session, firm, role, reference=row.reference)}


# -- Adding a step -------------------------------------------------------------------------------------------

def _party(value) -> str:
    p = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if p not in PARTIES:
        raise IncidentError(f"Say who it went to: one of {', '.join(PARTIES)}.")
    return p


async def prepare_step(session: AsyncSession, firm: Firm, role, *, incident: str | None = None, kind: str | None = None,
                       classification: str | None = None, party: str | None = None, happened_at=None, reference: str | None = None,
                       approval_id: str | None = None, message_text: str | None = None, note: str | None = None, step_number=None,
                       lock: bool = False) -> dict:
    """Everything adding a step would refuse, refused without writing."""
    _require(firm, role)
    row = await find(session, incident, firm_id=firm.id, lock=lock)
    steps = await _steps(session, row)
    k = str(kind or "").strip().lower()
    if k not in STEP_KINDS:
        raise IncidentError(f"A step is one of {', '.join(STEP_KINDS)}.")
    status = status_of(steps)
    if status == "closed" and k != "reopen":
        raise IncidentError(f"{row.reference} is closed. Reopen it before anything is added.")
    live = standing(steps)
    clock = clock_of(row, steps, firm)
    words = _fits(_words(note), 2000, "note") or None
    values: dict = {"note": words}
    target = citation = None

    def need(least: int, ask: str) -> None:
        if words is None or len(words) < least:
            raise IncidentError(ask)

    if k == "classification":
        code, why = _classification(classification, note)
        current = classification_of(steps)
        if current is not None and current.classification == code:
            raise IncidentError(f"{row.reference} is already classified: {CLASSIFICATIONS[code].lower()}.")
        values.update(classification=code, note=why)
    elif k == "report":
        who = _party(party)
        at = _moment(happened_at, firm, "the time the report was made")
        if at < _instant(row.noticed_at):
            raise IncidentError(f"A report cannot be made before the incident was noticed, {said_at(row.noticed_at, firm)}.")
        ref = _sentence(reference, 5, 300, "Give the acknowledgement or say where the report is filed.", "reference")
        if any(s.kind == "report" and s.party == who and _instant(s.happened_at) == at for s in live):
            raise IncidentError(f"A report to {PARTIES[who]} at that time is already on {row.reference}.")
        values.update(party=who, happened_at=at, reference=ref)
    elif k == "manual_path":
        need(10, "Say in a sentence which manual path was used.")
        values["happened_at"] = _moment(happened_at, firm, "the time it was used") if happened_at else None
    elif k == "extension_request":
        values["party"] = _party(party)
        values["happened_at"] = _moment(happened_at, firm, "the time it was asked")
        need(10, "Say in a sentence what extension was asked for.")
        values["reference"] = _fits(_words(reference), 300, "reference") or None
    elif k == "communication":
        text = str(message_text or "").strip()
        if len(text) < 10:
            raise IncidentError("Give the words as the clients received them. Recording them sends nothing.")
        _fits(text, ad_approval.MAX_TEXT, "message")
        values.update(message_text=text, happened_at=_moment(happened_at, firm, "the time it went out"), citation_state="none_cited",
                      reference=_fits(_words(reference), 300, "reference") or None)
        if str(approval_id or "").strip():
            citation = await ad_approval.verify_citation(session, firm, str(approval_id).strip(), text)
            if citation["state"] not in CITATIONS:
                raise IncidentError(citation.get("said") or "That approval cannot be cited.")
            values.update(approval_id=citation["approval_id"], citation_state=citation["state"])
    elif k == "restored":
        at = _moment(happened_at, firm, "the time service was restored")
        if row.started_at is not None and at < _instant(row.started_at):
            raise IncidentError("Service cannot be restored before the incident started.")
        if any(s.kind == "restored" for s in live):
            raise IncidentError(f"{row.reference} already has a restoration on it. Withdraw that step first.")
        values["happened_at"] = at
    elif k == "note":
        need(10, "Say what was done, in a sentence.")
    elif k == "withdraw":
        try:
            number = int(step_number)
        except (TypeError, ValueError):
            raise IncidentError("Give the number of the step being withdrawn, from read_incidents.")
        target = next((s for s in live if s.number == number and s.kind in WITHDRAWABLE), None)
        if target is None:
            raise IncidentError("Only a standing classification, report, action or restoration on this incident can be withdrawn.")
        need(5, "Say why it is withdrawn.")
        values["target_number"] = number
    elif k == "close":
        if classification_of(steps) is None:
            raise IncidentError(f"{row.reference} is not classified. Say whether it is a cyber incident before it is closed.")
        if clock["state"] in ("running", "past_due"):
            raise IncidentError(f"{row.reference} owes a CERT-In report and none is recorded. Record the report, or reclassify it with the reason.")
        need(10, "Say in a sentence how it ended.")
    else:
        if status != "closed":
            raise IncidentError(f"{row.reference} is not closed, so there is nothing to reopen.")
        need(10, "Say in a sentence why it is reopened.")
    number = max((s.number for s in steps), default=0) + 1
    after = clock_of(row, [*steps, _step(row, number, k, "", **values)], firm)
    return {"incident": row, "kind": k, "values": values, "target": target, "citation": citation, "number": number,
            "clock": clock, "after": after}


async def record_step(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_step(session, firm, role, lock=True, **terms)
    row = p["incident"]
    step = _step(row, p["number"], p["kind"], by, **p["values"])
    session.add(step)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="incident_step_recorded", actor=by, content={
        "incident_id": str(row.id), "reference": row.reference, "number": step.number, "kind": step.kind,
        "classification": step.classification, "party": step.party, "happened_at": _iso(step.happened_at, firm),
        "filed_reference": step.reference, "approval_id": step.approval_id, "citation_state": step.citation_state,
        "text_hash": ad_approval.text_hash(step.message_text) if step.message_text else None, "withdraws": step.target_number,
        "note": step.note, "clock_state": p["after"]["state"]})
    raised = await _remind(session, firm, row)
    return {"recorded": f"{row.reference}: step {step.number}", "tasks_raised": raised,
            **await staff_view(session, firm, role, reference=row.reference)}


# -- Playbooks, drills and freeze windows --------------------------------------------------------------------

async def prepare_playbook(session: AsyncSession, firm: Firm, role, **terms) -> dict:
    _require(firm, role)
    try:
        return await governance.prepare_playbook(session, firm, UserRole(role), **terms)
    except governance.GovernanceError as exc:
        raise IncidentError(str(exc))


async def record_playbook(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    _require(firm, role)
    await _lock_firm(session, firm)
    try:
        row = await governance.record_playbook(session, firm, UserRole(role), by=by, **terms)
    except governance.GovernanceError as exc:
        raise IncidentError(str(exc))
    return {"recorded": f"{governance.PLAYBOOKS[row.kind]} playbook v{row.version}", **await staff_view(session, firm, role)}


def _whole_minutes(value, what: str) -> int:
    try:
        minutes = int(str(value).strip())
    except (TypeError, ValueError):
        raise IncidentError(f"Give {what} in whole minutes.")
    if minutes < 0 or minutes > 60 * 24 * 30:
        raise IncidentError(f"Give {what} in whole minutes, from 0 to 43,200.")
    return minutes


async def prepare_tree(session: AsyncSession, firm: Firm, role, *, playbook: str | None = None, version: str | None = None, lines=None,
                       document: str | None = None) -> dict:
    """Everything recording a notification tree would refuse, refused without writing. `lines` is the playbook's own list, in its
    order: each a party, who tells them, and the time from noticing only where the playbook states one."""
    _require(firm, role)
    kind = str(playbook or "").strip().lower()
    if kind and not kind.startswith("playbook_"):
        kind = f"playbook_{kind}"
    if kind not in governance.PLAYBOOKS:
        raise IncidentError(f"A playbook is one of {', '.join(governance.PLAYBOOKS)}.")
    rows = (await governance.playbook_rows(session, firm.id))[kind]
    if not rows:
        raise IncidentError(f"No version of the {governance.PLAYBOOKS[kind].lower()} playbook is on file. Record it first (record_playbook).")
    wanted = " ".join(str(version or "").split())
    book = rows[-1] if not wanted else next((r for r in reversed(rows) if r.version == wanted), None)
    if book is None:
        raise IncidentError(f"Version {wanted} of that playbook is not on file. On file: {', '.join(r.version for r in rows)}.")
    if not isinstance(lines, (list, tuple)) or not lines:
        raise IncidentError("Give the tree as the playbook lists it: each line a party, who tells them, and the time it states, if it states one.")
    if len(lines) > 20:
        raise IncidentError("A notification tree is at most 20 lines.")
    out, seen = [], set()
    for n, line in enumerate(lines, 1):
        if not isinstance(line, dict):
            raise IncidentError(f"Line {n}: give the party, who tells them and, where the playbook states one, the time.")
        party = str(line.get("party") or "").strip().lower().replace("-", "_").replace(" ", "_")
        if party not in TREE_PARTIES:
            raise IncidentError(f"Line {n}: say who is told, one of {', '.join(TREE_PARTIES)}.")
        if party in seen:
            raise IncidentError(f"Line {n}: {TREE_PARTIES[party]} is in the tree twice. Give each party one line.")
        seen.add(party)
        who = _sentence(line.get("told_by"), 3, 200, f"Line {n}: say who tells them, as the playbook names the role or person.", "name of who tells them")
        within = line.get("within_minutes")
        minutes = None if within in (None, "") else _whole_minutes(within, f"line {n}'s time from noticing")
        out.append({"position": n, "party": party, "party_label": TREE_PARTIES[party], "within_minutes": minutes,
                    "within_said": _within_said(minutes), "told_by": who})
    source = _sentence(document, 5, 300, "Say where the approved playbook is filed.", "document")
    before = (await _trees(session, firm.id)).get((kind, book.version)) or []
    if before and [(l.party, l.within_minutes, l.told_by) for l in before] == [(l["party"], l["within_minutes"], l["told_by"]) for l in out]:
        raise IncidentError("That notification tree is already recorded for this version.")
    return {"playbook": kind, "label": governance.PLAYBOOKS[kind], "version": book.version, "standing": book is rows[-1], "lines": out,
            "document": source, "recording": (before[0].recording if before else 0) + 1, "replaces": len(before)}


async def record_notification_tree(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    _require(firm, role)
    await _lock_firm(session, firm)
    p = await prepare_tree(session, firm, role, **terms)
    for l in p["lines"]:
        session.add(PlaybookNotification(
            firm_id=firm.id, playbook=p["playbook"], version=p["version"], recording=p["recording"], position=l["position"], party=l["party"],
            within_minutes=l["within_minutes"], told_by=l["told_by"], source_document=p["document"], recorded_by=by, created_at=utcnow()))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="notification_tree_recorded", actor=by, content={
        "playbook": p["playbook"], "version": p["version"], "recording": p["recording"], "document": p["document"],
        "lines": [{"position": l["position"], "party": l["party"], "within_minutes": l["within_minutes"]} for l in p["lines"]]})
    return {"recorded": f"{p['label']} playbook v{p['version']}: notification tree of {len(p['lines'])} line(s)",
            **await staff_view(session, firm, role)}


def _yes_no(value, ask: str) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    if text not in ("yes", "no", "true", "false"):
        raise IncidentError(ask)
    return text in ("yes", "true")


async def prepare_drill(session: AsyncSession, firm: Firm, role, *, playbook: str | None = None, held_on=None, scenario: str | None = None,
                        result: str | None = None, findings: str | None = None, clock_rehearsed=None, next_drill_on=None,
                        document: str | None = None, report_minutes=None) -> dict:
    _require(firm, role)
    kind = str(playbook or "").strip().lower()
    if kind and not kind.startswith("playbook_"):
        kind = f"playbook_{kind}"
    if kind not in governance.PLAYBOOKS:
        raise IncidentError(f"A playbook is one of {', '.join(governance.PLAYBOOKS)}.")
    if not held_on:
        raise IncidentError("Give the day the drill was held, as YYYY-MM-DD.")
    day = _day(held_on, "day it was held")
    if day > firm_time.today(firm):
        raise IncidentError("A drill cannot be recorded before it is held.")
    version = _playbook_on((await governance.playbook_rows(session, firm.id))[kind], day)
    if version is None:
        raise IncidentError(f"No version of the {governance.PLAYBOOKS[kind].lower()} playbook approved by {day.isoformat()} is on file. "
                            "Record it first (record_playbook).")
    what = _sentence(scenario, 10, 500, "Say what was rehearsed, in a sentence.", "scenario")
    outcome = str(result or "").strip().lower()
    if outcome not in RESULTS:
        raise IncidentError(f"A drill's result is one of {', '.join(RESULTS)}.")
    found = _fits(_words(findings), 2000, "findings") or None
    if outcome != "passed" and (found is None or len(found) < 10):
        raise IncidentError("Say what the drill found.")
    rehearsed = _yes_no(clock_rehearsed, "Say whether the reporting clock was rehearsed: yes or no.")
    took = None
    if report_minutes not in (None, ""):
        if not rehearsed:
            raise IncidentError("A time to report belongs to a drill that rehearsed the reporting clock. This one is recorded as not rehearsing it.")
        took = _whole_minutes(report_minutes, "how long the rehearsed report took")
    nxt = _day(next_drill_on, "next drill day") if next_drill_on else None
    if nxt is not None and nxt <= day:
        raise IncidentError("The next drill falls after this one.")
    source = _sentence(document, 5, 300, "Say where the drill record is filed.", "document")
    if any(d.playbook == kind and d.held_on == day and d.scenario.lower() == what.lower() for d in await _drills(session, firm.id)):
        raise IncidentError("That drill is already recorded.")
    return {"playbook": kind, "label": governance.PLAYBOOKS[kind], "version": version.version, "held_on": day, "scenario": what,
            "result": outcome, "findings": found, "clock_rehearsed": rehearsed, "next_drill_on": nxt, "document": source,
            "report_minutes": took,
            "timing": timing_of(DrillRecord(playbook=kind, held_on=day, clock_rehearsed=rehearsed, report_minutes=took))}


async def record_drill(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    _require(firm, role)
    await _lock_firm(session, firm)
    p = await prepare_drill(session, firm, role, **terms)
    row = DrillRecord(firm_id=firm.id, playbook=p["playbook"], version=p["version"], held_on=p["held_on"], scenario=p["scenario"],
                      result=p["result"], findings=p["findings"], clock_rehearsed=p["clock_rehearsed"], next_drill_on=p["next_drill_on"],
                      source_document=p["document"], recorded_by=by, created_at=utcnow(), report_minutes=p["report_minutes"])
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="drill_recorded", actor=by, content={
        "drill_id": str(row.id), "playbook": row.playbook, "version": row.version, "held_on": row.held_on.isoformat(),
        "result": row.result, "clock_rehearsed": row.clock_rehearsed, "report_minutes": row.report_minutes, "document": row.source_document})
    return {"recorded": f"{p['label']} drill of {p['held_on'].isoformat()}", **await staff_view(session, firm, role)}


async def prepare_freeze(session: AsyncSession, firm: Firm, role, *, label: str | None = None, starts_on=None, ends_on=None,
                         reason: str | None = None, document: str | None = None, withdraws: str | None = None) -> dict:
    _require(firm, role)
    rows = await _freezes(session, firm.id)
    why = _sentence(reason, 10, 1000, "Say in a sentence why.", "reason")
    source = _sentence(document, 5, 300, "Say where the decision is filed.", "document")
    today = firm_time.today(firm)
    target = None
    if withdraws:
        wanted = str(withdraws).strip().upper()
        target = next((r for r in rows if r.reference == wanted and not r.withdraws), None)
        if target is None:
            raise IncidentError("That freeze window is not on file. read_incidents lists them by reference.")
        if any(r.withdraws == wanted for r in rows):
            raise IncidentError(f"{wanted} is already withdrawn.")
        name, start, end = target.label, target.starts_on, target.ends_on
    else:
        name = _sentence(label, 3, 200, "Name the window.", "label")
        if not starts_on or not ends_on:
            raise IncidentError("Give the first and last day of the window, as YYYY-MM-DD. None is assumed.")
        start, end = _day(starts_on, "first day"), _day(ends_on, "last day")
        if end < start:
            raise IncidentError("The window ends on or after the day it starts.")
        gone = {r.withdraws for r in rows if r.withdraws}
        if any(not r.withdraws and r.reference not in gone and r.starts_on == start and r.ends_on == end and r.label.lower() == name.lower()
               for r in rows):
            raise IncidentError("That freeze window is already recorded.")
    taken = {r.reference for r in rows}
    n = len(rows) + 1
    while f"FRZ-{today.year}-{n:02d}" in taken:
        n += 1
    return {"reference": f"FRZ-{today.year}-{n:02d}", "label": name, "starts_on": start, "ends_on": end, "reason": why, "document": source,
            "withdraws": target.reference if target else None}


async def record_freeze(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    _require(firm, role)
    await _lock_firm(session, firm)
    p = await prepare_freeze(session, firm, role, **terms)
    row = FreezeWindow(firm_id=firm.id, reference=p["reference"], label=p["label"], starts_on=p["starts_on"], ends_on=p["ends_on"],
                       reason=p["reason"], source_document=p["document"], withdraws=p["withdraws"], recorded_by=by, created_at=utcnow())
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="freeze_window_recorded", actor=by, content={
        "reference": row.reference, "label": row.label, "starts_on": row.starts_on.isoformat(), "ends_on": row.ends_on.isoformat(),
        "reason": row.reason, "document": row.source_document, "withdraws": row.withdraws})
    done = f"{p['withdraws']} withdrawn" if p["withdraws"] else f"freeze window {row.reference}"
    return {"recorded": done, **await staff_view(session, firm, role)}


def said(result: dict) -> str:
    """The register in a few sentences, for the tool's message. Every figure is the result's."""
    if not result.get("applies"):
        return result["message"]
    c, k, r = result["counts"], result["clocks"], result["readiness"]
    told = result["empty"] if result["empty"] else f"{c['total']} incident(s) on the register, {c['open']} open."
    figure = result["law"][0]
    hours = f"CERT-In clock ({figure['value']:g} hours, assumed)"
    if k["applied"]:
        told += (f" {hours}: {k['in_time']} reported in time, {k['late']} late, {k['running']} running, "
                 f"{k['past_due']} past the hours with no report recorded.")
    else:
        told += f" {hours}: not assessed, no incident on file is classified cyber."
    if k["not_classified"]:
        told += f" {k['not_classified']} not classified, so with no clock."
    told += (f" Playbooks: {r['on_file']} of {r['playbooks']} on file, {r['standing_drilled']} drilled in the standing version, "
             f"{r['never_drilled']} with no drill recorded; {r['trees_recorded']} with a notification tree for the standing version.")
    d = r["clock_drills"]
    if d["state"] == "assessed":
        told += (f" Drills that rehearsed the clock: {d['inside']} inside the assumed hours, {d['over']} over, {d['not_timed']} not timed.")
    else:
        told += " Drill timing against the clock: not assessed, no drill on file carries a time."
    told += " No clock is worked for a personal data breach notice: not read, for counsel."
    now = result["freeze_now"]
    if now:
        told += " Change freeze in force: " + "; ".join(f"{f['label']} to {f['ends_on']}" for f in now) + ". It blocks nothing."
    elif not result["freezes"]:
        told += " No change-freeze window is recorded."
    return told
