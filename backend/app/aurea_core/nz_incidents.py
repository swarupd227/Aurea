"""The incident register for a New Zealand firm (B-737, B-796, B-802): the same register, read against New Zealand's clocks.

An incident and each step on it sit in the tables India's register uses (`models/incidents.py`) and are added and never
edited. Compliance records them, from what happened. What a New Zealand firm records, and the clock each is read against:

  a material breach, a material     reported to the FMA **as soon as practicable** (FMC Act s 412; reg 191 for insolvency,
  change of circumstances, or an    a director's bankruptcy and relevant proceedings). The Act gives no number of days, so
  insolvency event                  none is invented: the register shows the days since it was noticed and whether a
                                    report is on record, and never calls one late.
  a material change to the          the FMA is told within 10 working days of implementing it (standard condition 7).
  advice service
  an event affecting the security   the FMA is told within 10 working days of discovering it (standard condition 5).
  of critical technology systems
  a privacy breach                  once a person assesses it as notifiable (reasonable to believe it has caused, or is
                                    likely to cause, serious harm; Privacy Act ss 112, 113), the Privacy Commissioner and
                                    the people affected are told **as soon as practicable** (ss 114, 115). The Act gives
                                    no hours. The Commissioner's 72 hours is **guidance**, shown beside the Act's words
                                    and labelled guidance: it never makes a report read late.

Both 10 working day notices were seen only as FMA excerpts, and say so. Their working day was not read, so weekdays are
counted (`nz_working_days`), and that is said. A reported proposal to shorten the technology notice was seen second-hand
and is not used. Whether a breach is material, or a privacy breach notifiable, is a person's judgement recorded as a
classification with their reason; an unassessed privacy breach has no clock and says so. A breach at a provider that holds
information for the firm is the firm's to notify (ss 120, 121), which the register states beside the outsourcing record.

Nothing is filed or sent: a report is what a person says was made, with where it is filed. Playbooks, drills and freeze
windows are not opened to New Zealand here. An empty register does not mean nothing happened, and nothing here says the
firm is compliant.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, incidents as inc, law_figures, nz_registration, nz_working_days as wd
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.engagement import Task
from app.models.enums import TaskStatus
from app.models.incidents import Incident, IncidentStep
from app.models.tenant import Firm
from app.provenance import ledger

IncidentError = inc.IncidentError
RECORDERS, READERS = inc.RECORDERS, inc.READERS
FMA, PRIVACY = "fma", "privacy"
# category -> (label, the FMA clock it runs: (kind, figure) or None, what the noticed time means)
CATEGORIES = {
    "material_breach": ("Material breach of a licensee obligation", ("asap", "nz_fmc_contravention_report"), "noticed"),
    "material_change": ("Material change of circumstances", ("asap", "nz_fmc_contravention_report"), "noticed"),
    "reg191_event": ("Insolvency, a director's bankruptcy or relevant proceedings", ("asap", "nz_fmc_reg191_events"), "noticed"),
    "service_change": ("Material change to the advice service", ("days", "nz_fap_service_change_days"), "implemented"),
    "technology_incident": ("Event affecting the security of critical technology systems", ("days", "nz_fap_tech_event_days"), "discovered"),
    "privacy_breach": ("Privacy breach", None, "noticed"),
    "other": ("Another incident", None, "noticed"),
}
CLASSIFICATIONS = {"reportable": "Held reportable to the FMA", "not_reportable": "Held not reportable to the FMA",
                   "notifiable": "Notifiable privacy breach", "not_notifiable": "Privacy breach held not notifiable"}
FAMILY = {"reportable": FMA, "not_reportable": FMA, "notifiable": PRIVACY, "not_notifiable": PRIVACY}
PARTIES = {"fma": "FMA", "privacy_commissioner": "Privacy Commissioner", "affected_people": "People affected",
           "registrar": "Registrar of Financial Service Providers", "dispute_scheme": "Dispute resolution scheme",
           "police": "Police", "provider": "Outsourced provider", "other": "Another body"}
STEP_KINDS = {"classification": "Assessment", "report": "Report made", "restored": "Service restored", "note": "Note",
              "withdraw": "Withdraw a step", "close": "Close", "reopen": "Reopen"}
WITHDRAWABLE = ("classification", "report", "restored")
CLOCK_STATES = {"no_clock": "No clock", "not_assessed": "Not assessed: no clock", "running": "Working days running",
                "past_due": "Working days passed, no report on record", "in_time": "Reported inside the working days",
                "late": "Reported after the working days", "asap_open": "As soon as practicable: no report on record",
                "reported": "Report on record"}
GUIDANCE_STATES = {"inside": "Inside the Commissioner's guidance hours", "past": "Past the Commissioner's guidance hours",
                   "told_inside": "Told inside the guidance hours", "told_after": "Told after the guidance hours"}
LAW = ("nz_fmc_contravention_report", "nz_fmc_material_change_meaning", "nz_fmc_reg191_events", "nz_fap_service_change_days",
       "nz_fap_tech_event_days", "nz_privacy_notifiable_notice", "nz_privacy_notifiable_guidance_hours", "nz_privacy_notifiable_fine",
       "nz_privacy_notifiable_provider")
NOT_USED = [{"key": "tech_notice_72h", "label": "A shorter technology incident notice",
             "said": "Not used: a proposal reported second-hand, not in force as read"}]
NOT_OPENED = "Playbooks, drills and change-freeze windows are not kept for a New Zealand firm here"
EMPTY = "No incident is on the register. That does not mean none happened."
NOTES = [wd.WEEKDAYS_SAID, "As soon as practicable is the Act's wording: no day count is worked for it",
         "The Privacy Commissioner's hours are guidance, not law", "Whether a breach is material or notifiable is a person's judgement",
         "Nothing is filed or sent from here", NOT_OPENED]
NOT_COMPLIANCE = "From what compliance recorded. Nothing is filed or sent, and nothing here says the firm is compliant."
TASK_SOURCE = "incident"


def applies(firm: Firm | None) -> bool:
    return nz_registration.is_nz(firm)


def _require(firm: Firm, role) -> None:
    if not applies(firm):
        raise IncidentError("This register reads New Zealand's clocks, for a firm in New Zealand.")
    if UserRole(role) not in RECORDERS:
        raise IncidentError("Compliance records incidents and what was done about them.")


def _assessment(steps: list[IncidentStep], family: str) -> IncidentStep | None:
    found = [s for s in inc.standing(steps) if s.kind == "classification" and FAMILY.get(s.classification) == family]
    return found[-1] if found else None


def _first_report(steps: list[IncidentStep], party: str) -> IncidentStep | None:
    made = [s for s in inc.standing(steps) if s.kind == "report" and s.party == party]
    return min(made, key=lambda s: inc._instant(s.happened_at), default=None)


def _day_of(firm: Firm, moment: datetime) -> date:
    return firm_time.today(firm, inc._instant(moment))


def fma_clock(row: Incident, steps: list[IncidentStep], firm: Firm, today: date) -> dict:
    """The FMA clock for the incident's category: working days where an FMA excerpt gives them, else as soon as practicable."""
    spec = CATEGORIES[row.category][1]
    base = {"key": FMA, "party": "fma", "party_label": PARTIES["fma"], "kind": None, "figure": None, "days": None, "due_on": None,
            "source": None, "excerpt": False, "read_on_page": False, "reported_on": None, "days_since": None,
            "working_days_left": None, "working_days_over": None}
    if spec is None:
        return {**base, "applies": False, "state": "no_clock", "label": CLOCK_STATES["no_clock"]}
    kind, figure = spec
    src = wd.cite([figure], today)[0]
    base.update(kind=kind, figure=figure, source=src["source"], excerpt=src["excerpt"], read_on_page=src["read_on_page"])
    held = _assessment(steps, FMA)
    if held is not None and held.classification == "not_reportable":
        return {**base, "applies": False, "state": "no_clock", "label": "Held not reportable: no clock"}
    noticed = _day_of(firm, row.noticed_at)
    first = _first_report(steps, "fma")
    told = _day_of(firm, first.happened_at) if first else None
    base.update(applies=True, reported_on=told.isoformat() if told else None, days_since=((told or today) - noticed).days)
    if kind == "asap":
        state = "reported" if first else "asap_open"
    else:
        days = int(law_figures.value(figure, today))
        due = wd.add_weekdays(noticed, days)
        base.update(days=days, due_on=due.isoformat())
        if first:
            state = "late" if told > due else "in_time"
            base["working_days_over"] = wd.weekdays_between(due, told) if told > due else None
        elif today > due:
            state, base["working_days_over"] = "past_due", wd.weekdays_between(due, today)
        else:
            state, base["working_days_left"] = "running", wd.weekdays_between(today, due)
    return {**base, "state": state, "label": CLOCK_STATES[state]}


def privacy_clock(row: Incident, steps: list[IncidentStep], firm: Firm, today: date, now: datetime) -> dict | None:
    """The Privacy Act's notice for a privacy breach, or for any incident a person assessed as a notifiable breach. As soon as
    practicable is the law; the Commissioner's hours stand beside it as guidance and never make a report late."""
    held = _assessment(steps, PRIVACY)
    if row.category != "privacy_breach" and held is None:
        return None
    src = wd.cite(["nz_privacy_notifiable_notice"], today)[0]
    base = {"key": PRIVACY, "party": "privacy_commissioner", "party_label": PARTIES["privacy_commissioner"], "kind": "asap",
            "figure": "nz_privacy_notifiable_notice", "source": src["source"], "excerpt": src["excerpt"], "read_on_page": src["read_on_page"],
            "days": None, "due_on": None, "reported_on": None, "days_since": None, "working_days_left": None,
            "working_days_over": None, "guidance": None, "affected_told_on": None}
    if held is None:
        return {**base, "applies": False, "state": "not_assessed", "label": "Serious harm not assessed: no clock"}
    if held.classification == "not_notifiable":
        return {**base, "applies": False, "state": "no_clock", "label": "Held not notifiable: no clock"}
    aware = inc._instant(held.happened_at)
    first = _first_report(steps, "privacy_commissioner")
    people = _first_report(steps, "affected_people")
    hours = law_figures.value("nz_privacy_notifiable_guidance_hours", today)
    g_due = aware + timedelta(hours=hours)
    told_at = inc._instant(first.happened_at) if first else None
    g_state = (("told_after" if told_at > g_due else "told_inside") if first else ("past" if inc._instant(now) > g_due else "inside"))
    g_src = wd.cite(["nz_privacy_notifiable_guidance_hours"], today)[0]
    state = "reported" if first else "asap_open"
    aware_day = _day_of(firm, aware)
    return {**base, "applies": True, "state": state, "label": CLOCK_STATES[state], "aware_said": inc.said_at(aware, firm),
            "reported_on": _day_of(firm, told_at).isoformat() if first else None,
            "days_since": ((_day_of(firm, told_at) if first else today) - aware_day).days,
            "affected_told_on": _day_of(firm, people.happened_at).isoformat() if people else None,
            "guidance": {"hours": hours, "due_at": inc._iso(g_due, firm), "due_said": inc.said_at(g_due, firm), "state": g_state,
                         "label": GUIDANCE_STATES[g_state], "is_law": False, "source": g_src["source"]}}


def clocks_of(row: Incident, steps: list[IncidentStep], firm: Firm, now: datetime | None = None) -> list[dict]:
    now = inc._instant(now or utcnow())
    today = firm_time.today(firm, now)
    out = [fma_clock(row, steps, firm, today)]
    p = privacy_clock(row, steps, firm, today, now)
    if p is not None:
        out.append(p)
    return out


def _owed(clocks: list[dict]) -> list[dict]:
    return [c for c in clocks if c["state"] in ("running", "past_due", "asap_open")]


def _view(firm: Firm, row: Incident, steps: list[IncidentStep], now: datetime) -> dict:
    live = inc.standing(steps)
    withdrawn = {s.target_number for s in steps if s.kind == "withdraw"}
    restored = next((s for s in reversed(live) if s.kind == "restored"), None)
    status = inc.status_of(steps)
    label, _spec, meaning = CATEGORIES[row.category]

    def step(s: IncidentStep) -> dict:
        return {"number": s.number, "kind": s.kind, "label": STEP_KINDS.get(s.kind, s.kind), "classification": s.classification,
                "classification_label": CLASSIFICATIONS.get(s.classification) if s.classification else None, "party": s.party,
                "party_label": PARTIES.get(s.party) if s.party else None, "at_said": inc.said_at(s.happened_at, firm),
                "on": firm_time.today(firm, s.created_at).isoformat(), "reference": s.reference, "note": s.note,
                "withdraws": s.target_number, "withdrawn": s.number in withdrawn, "by": s.recorded_by}

    return {"id": str(row.id), "reference": row.reference, "category": row.category, "category_label": label, "summary": row.summary,
            "noticed_at": inc._iso(row.noticed_at, firm), "noticed_said": inc.said_at(row.noticed_at, firm), "noticed_means": meaning,
            "noticed_on": _day_of(firm, row.noticed_at).isoformat(), "started_said": inc.said_at(row.started_at, firm),
            "restored_said": inc.said_at(restored.happened_at, firm) if restored else None,
            "status": status, "status_label": "Closed" if status == "closed" else "Open",
            "assessments": [{"family": f, "code": a.classification, "label": CLASSIFICATIONS[a.classification], "note": a.note,
                             "by": a.recorded_by} for f in (FMA, PRIVACY) if (a := _assessment(steps, f)) is not None],
            "clocks": clocks_of(row, steps, firm, now),
            "reports": [step(s) for s in live if s.kind == "report"],
            "steps": [step(s) for s in sorted(steps, key=lambda s: s.number)],
            "recorded_by": row.recorded_by, "recorded_on": firm_time.today(firm, row.created_at).isoformat()}


async def overview(session: AsyncSession, firm: Firm, *, reference: str | None = None) -> dict:
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "market": "NZ", "as_of": today.isoformat(), "incidents": []}
    now = inc._instant(utcnow())
    rows = await inc._incidents(session, firm.id)
    wanted = rows
    if reference:
        one = await inc.find(session, reference, firm_id=firm.id)
        wanted = [(r, s) for r, s in rows if r.id == one.id]
    items = [_view(firm, r, s, now) for r, s in wanted if r.category in CATEGORIES]
    items.sort(key=lambda i: i["status"] == "closed")
    every = [c for r, s in rows if r.category in CATEGORIES for c in clocks_of(r, s, firm, now)]
    counts = {"total": len(rows), "open": sum(1 for _r, s in rows if inc.status_of(s) == "open"),
              "closed": sum(1 for _r, s in rows if inc.status_of(s) == "closed"),
              **{k: sum(1 for c in every if c["state"] == k) for k in CLOCK_STATES},
              "past_guidance": sum(1 for c in every if (c.get("guidance") or {}).get("state") == "past")}
    from app.aurea_core import nz_outsourcing

    return {"applies": True, "market": "NZ", "as_of": today.isoformat(), "one": bool(reference), "incidents": items, "counts": counts,
            "law": wd.cite(LAW, today), "not_used": NOT_USED, "parties": PARTIES,
            "categories": {k: v[0] for k, v in CATEGORIES.items()}, "classifications": CLASSIFICATIONS,
            "outsourcing": await nz_outsourcing.overview(session, firm), "notes": NOTES,
            "empty": None if rows else EMPTY, "not_compliance": NOT_COMPLIANCE}


async def staff_view(session: AsyncSession, firm: Firm, role, **terms) -> dict:
    if UserRole(role) not in READERS:
        raise IncidentError("The incident register is read by compliance, a branch leader, operations and an administrator.")
    return {**await overview(session, firm, **terms), "can_record": UserRole(role) in RECORDERS}


def said(v: dict) -> str:
    if not v.get("applies"):
        return "This register reads New Zealand's clocks, for a firm in New Zealand."
    c = v["counts"]
    return (f"{c['total']} incident(s), {c['open']} open: {c['past_due']} past their working days with no report on record, "
            f"{c['running']} inside them, {c['asap_open']} to be reported as soon as practicable with no report on record, "
            f"{c['not_assessed']} privacy breach(es) not yet assessed for serious harm. "
            "As soon as practicable is the Act's wording and no day count is worked for it; the Privacy Commissioner's 72 hours is "
            "guidance, not law; the 10 working day notices are FMA excerpts and count weekdays. Nothing is filed or sent from "
            "here, an empty register does not mean nothing happened, and this does not say the firm is compliant.")


# -- Recording -----------------------------------------------------------------------------------------------

def _classification(code, note, family: str | None = None) -> tuple[str, str | None]:
    c = str(code or "").strip().lower()
    if c not in CLASSIFICATIONS or (family and FAMILY[c] != family):
        raise IncidentError(f"An assessment is one of {', '.join(CLASSIFICATIONS)}.")
    words = inc._fits(inc._words(note), 2000, "note") or None
    if words is None or len(words) < 10:
        raise IncidentError("Say in a sentence what the assessment rests on: it stays on record.")
    return c, words


async def prepare_incident(session: AsyncSession, firm: Firm, role, *, category: str | None = None, summary: str | None = None,
                           noticed_at=None, started_at=None, classification: str | None = None,
                           classification_note: str | None = None) -> dict:
    """Everything recording an incident would refuse, refused without writing."""
    _require(firm, role)
    cat = str(category or "").strip().lower()
    if cat not in CATEGORIES:
        raise IncidentError(f"An incident is one of {', '.join(CATEGORIES)}.")
    words = inc._sentence(summary, 10, 1000, "Say what happened, in a sentence.", "summary")
    meaning = CATEGORIES[cat][2]
    noticed = inc._moment(noticed_at, firm, f"the time it was {meaning}")
    started = inc._moment(started_at, firm, "the time it started") if started_at else None
    if started is not None and started > noticed:
        raise IncidentError("It cannot have been noticed before it started.")
    if classification:
        raise IncidentError("Record the incident first, then its assessment as a step (kind classification): a notifiable privacy "
                            "breach needs the time the firm became aware it is notifiable.")
    rows = await inc._incidents(session, firm.id)
    for row, _s in rows:
        if row.category == cat and inc._instant(row.noticed_at) == noticed:
            raise IncidentError(f"{row.reference} is already on the register: the same kind of incident, at that time.")
    year = firm_time.today(firm, noticed).year
    taken = {r.reference for r, _s in rows}
    n = len(rows) + 1
    while f"INC-{year}-{n:04d}" in taken:
        n += 1
    draft = Incident(firm_id=firm.id, reference=f"INC-{year}-{n:04d}", category=cat, summary=words, noticed_at=noticed, started_at=started)
    return {"reference": draft.reference, "category": cat, "summary": words, "noticed_at": noticed, "started_at": started,
            "clocks": clocks_of(draft, [], firm)}


async def _remind(session: AsyncSession, firm: Firm, row: Incident, clocks: list[dict]) -> list[dict]:
    """One task for compliance per clock that owes a report, by its title, so it is not raised twice."""
    from app.aurea_core import india_reminders

    raised = []
    owner = await india_reminders.compliance_owner(session, firm)
    for c in _owed(clocks):
        title = f"{row.reference}: report to the {c['party_label']}"[:280]
        if (await session.execute(select(Task.id).where(Task.firm_id == firm.id, Task.source == TASK_SOURCE, Task.title == title))).first():
            continue
        due = date.fromisoformat(c["due_on"]) if c["due_on"] else None
        detail = (f"{CATEGORIES[row.category][0]}, {inc.said_at(row.noticed_at, firm)}. "
                  + (f"Due by {c['due_on']}: {c['days']} working days counted as weekdays, from an FMA excerpt whose page was not opened. "
                     if due else "The Act says as soon as practicable and gives no number of days. ")
                  + ((f"The Privacy Commissioner's guidance is {c['guidance']['hours']:g} hours, by {c['guidance']['due_said']}: guidance, not law. ")
                     if c.get("guidance") else "")
                  + "Record the report on the incident register when it is made; nothing is filed from here.")
        session.add(Task(firm_id=firm.id, household_id=None, title=title, detail=detail, status=TaskStatus.OPEN, due_date=due,
                         source=TASK_SOURCE, subject_label=row.reference, assigned_to=owner.id if owner else None, assigned_by=None))
        raised.append({"title": title, "to": (owner.full_name or owner.email) if owner else None, "due_on": c["due_on"]})
    await session.flush()
    return raised


async def record_incident(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    _require(firm, role)
    await inc._lock_firm(session, firm)
    p = await prepare_incident(session, firm, role, **terms)
    row = Incident(firm_id=firm.id, reference=p["reference"], category=p["category"], summary=p["summary"], noticed_at=p["noticed_at"],
                   started_at=p["started_at"], recorded_by=by, created_at=utcnow())
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="incident_recorded", actor=by, content={
        "incident_id": str(row.id), "reference": row.reference, "category": row.category, "noticed_at": inc._iso(row.noticed_at, firm),
        "started_at": inc._iso(row.started_at, firm), "market": "NZ"})
    raised = await _remind(session, firm, row, clocks_of(row, [], firm))
    return {"recorded": row.reference, "tasks_raised": raised, **await staff_view(session, firm, role, reference=row.reference)}


async def prepare_step(session: AsyncSession, firm: Firm, role, *, incident: str | None = None, kind: str | None = None,
                       classification: str | None = None, party: str | None = None, happened_at=None, reference: str | None = None,
                       note: str | None = None, step_number=None, lock: bool = False, **unused) -> dict:
    """Everything adding a step would refuse, refused without writing."""
    _require(firm, role)
    if any(v not in (None, "") for v in unused.values()):
        raise IncidentError(f"{', '.join(sorted(k for k, v in unused.items() if v not in (None, '')))} is not recorded on a New Zealand incident.")
    row = await inc.find(session, incident, firm_id=firm.id, lock=lock)
    if row.category not in CATEGORIES:
        raise IncidentError(f"{row.reference} was recorded under another market's categories and takes no step here.")
    steps = await inc._steps(session, row)
    k = str(kind or "").strip().lower()
    if k not in STEP_KINDS:
        raise IncidentError(f"A step is one of {', '.join(STEP_KINDS)}.")
    status = inc.status_of(steps)
    if status == "closed" and k != "reopen":
        raise IncidentError(f"{row.reference} is closed. Reopen it before anything is added.")
    live = inc.standing(steps)
    words = inc._fits(inc._words(note), 2000, "note") or None
    values: dict = {"note": words}
    target = None

    def need(least: int, ask: str) -> None:
        if words is None or len(words) < least:
            raise IncidentError(ask)

    if k == "classification":
        code, why = _classification(classification, note)
        family = FAMILY[code]
        if family == FMA and CATEGORIES[row.category][1] is None:
            raise IncidentError(f"{row.reference} is {CATEGORIES[row.category][0].lower()}, which has no FMA clock here. Record a "
                                "privacy assessment (notifiable or not_notifiable), or a note.")
        current = _assessment(steps, family)
        if current is not None and current.classification == code:
            raise IncidentError(f"{row.reference} is already assessed: {CLASSIFICATIONS[code].lower()}.")
        at = None
        if code == "notifiable":
            at = inc._moment(happened_at, firm, "the time the firm became aware the breach is notifiable")
            if at < inc._instant(row.noticed_at):
                raise IncidentError(f"The firm cannot have become aware it is notifiable before the breach was noticed, {inc.said_at(row.noticed_at, firm)}.")
        values.update(classification=code, note=why, happened_at=at)
    elif k == "report":
        who = str(party or "").strip().lower().replace("-", "_").replace(" ", "_")
        if who not in PARTIES:
            raise IncidentError(f"Say who it went to: one of {', '.join(PARTIES)}.")
        at = inc._moment(happened_at, firm, "the time the report was made")
        if at < inc._instant(row.noticed_at):
            raise IncidentError(f"A report cannot be made before the incident was noticed, {inc.said_at(row.noticed_at, firm)}.")
        ref = inc._sentence(reference, 5, 300, "Give the acknowledgement or say where the report is filed.", "reference")
        if any(s.kind == "report" and s.party == who and inc._instant(s.happened_at) == at for s in live):
            raise IncidentError(f"A report to the {PARTIES[who]} at that time is already on {row.reference}.")
        values.update(party=who, happened_at=at, reference=ref)
    elif k == "restored":
        at = inc._moment(happened_at, firm, "the time service was restored")
        if row.started_at is not None and at < inc._instant(row.started_at):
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
            raise IncidentError("Only a standing assessment, report or restoration on this incident can be withdrawn.")
        need(5, "Say why it is withdrawn.")
        values["target_number"] = number
    elif k == "close":
        clocks = clocks_of(row, steps, firm)
        if any(c["state"] == "not_assessed" for c in clocks):
            raise IncidentError(f"{row.reference} is a privacy breach not yet assessed for serious harm. Record the assessment "
                                "(notifiable or not_notifiable, with what it rests on) before it is closed.")
        owed = _owed(clocks)
        if owed:
            raise IncidentError(f"{row.reference} owes a report to the {owed[0]['party_label']} and none is recorded. Record the "
                                "report, or the assessment that it is not reportable with the reason.")
        need(10, "Say in a sentence how it ended.")
    else:
        if status != "closed":
            raise IncidentError(f"{row.reference} is not closed, so there is nothing to reopen.")
        need(10, "Say in a sentence why it is reopened.")
    number = max((s.number for s in steps), default=0) + 1
    after = clocks_of(row, [*steps, inc._step(row, number, k, "", **values)], firm)
    return {"incident": row, "kind": k, "values": values, "target": target, "number": number, "after": after}


async def record_step(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_step(session, firm, role, lock=True, **terms)
    row = p["incident"]
    step = inc._step(row, p["number"], p["kind"], by, **p["values"])
    session.add(step)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="incident_step_recorded", actor=by, content={
        "incident_id": str(row.id), "reference": row.reference, "number": step.number, "kind": step.kind,
        "classification": step.classification, "party": step.party, "happened_at": inc._iso(step.happened_at, firm),
        "filed_reference": step.reference, "withdraws": step.target_number, "note": step.note,
        "clock_states": [c["state"] for c in p["after"]], "market": "NZ"})
    raised = await _remind(session, firm, row, p["after"])
    # A report's task is done once that report is no longer owed: it was made, or a person held it not reportable.
    still_owed = {c["party_label"] for c in _owed(p["after"])}
    for t in (await session.execute(select(Task).where(Task.firm_id == firm.id, Task.source == TASK_SOURCE,
                                                       Task.subject_label == row.reference, Task.status == TaskStatus.OPEN))).scalars().all():
        if not any(t.title.endswith(f"report to the {name}") for name in still_owed):
            t.status = TaskStatus.DONE
    await session.flush()
    return {"recorded": f"{row.reference}: step {step.number}", "tasks_raised": raised,
            **await staff_view(session, firm, role, reference=row.reference)}
