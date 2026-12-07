"""Advice given outside Astra, its periodic attestation, and how long communications are kept (B-572, India L200-7).

A person records advice given by phone, personal chat or meeting: who gave it, to whom, what was advised in their words, and
where the copy is kept. **Astra captures no call or chat and holds no copy**: call and chat capture is a vendor's. The record
holds nothing back and refuses nothing for missing paperwork, because advice already given has to be recordable; it shows the
paperwork as a fact.

Each adviser and paraplanner attests for themselves, for a period, that the advice they gave outside Astra is on record, that
they gave none, or that not all of it is. The cycle is the firm's own (compliance records it with the document that states it);
with none there is no due day. A late attestation and a "not all" raise a task and block nothing (`india_reminders`).

Records, attestations and client messages show how long they are kept, from `law_figures` (assumed, unreviewed). Nothing is
deleted. Everything is added and never edited; an entry made in error is set aside with why. No record on file does not mean
no advice was given, and nothing here says the capture is complete or the firm compliant.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advice_practice, firm_time, governance, pre_advice, profile_refresh
from app.models.advice_file import AdviceRecommendation
from app.models.communications import CommsAttestation, CommsRecord, CommsSetAside
from app.models.enums import UserRole
from app.models.graph import Household, Person
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = ("adviser", "paraplanner")          # those who advise record, and attest for themselves
READERS = ("adviser", "paraplanner", "portfolio_team", "compliance", "branch_leader")
OVERSEERS = ("compliance", "branch_leader")     # read everyone's attestations
CHANNELS = {"phone": "Phone call", "personal_chat": "Personal chat", "meeting": "Meeting", "personal_email": "Personal email",
            "other": "Another channel"}
FORMS = {"recording": "Recording", "chat_export": "Chat export", "email_copy": "Email copy", "written_note": "Written note"}
ANSWERS = {"all_recorded": "All of it is on record", "none_given": "None was given", "not_all": "Not all of it is on record"}
KEY = "communication_attestation"
MOST_MONTHS = 36               # an input bound, not a rule
SOON_DAYS = 14
SHOWN = 100
NOT_APPLICABLE = "The record of advice given outside Astra is kept for a firm holding an Indian licence."
NOT_ON_FILE = "Only what a person recorded is here: no record on file does not mean no advice was given."
NOTE = ("Astra records calls and chats as people report them and holds no copy; call and chat capture is not connected. Nothing "
        "is deleted, and nothing here says the capture is complete or the firm compliant.")


class CommsError(ValueError):
    """This cannot be recorded or read, with the reason."""


def applies(firm: Firm | None) -> bool:
    return governance.applies(firm)


def _words(value: Any) -> str:
    return " ".join(str(value or "").split())


def _text(value: Any, least: int, most: int, ask: str, what: str) -> str:
    words = _words(value)
    if len(words) < least:
        raise CommsError(ask)
    if len(words) > most:
        raise CommsError(f"The {what} is over {most:,} characters.")
    return words


def _choice(value: Any, choices: dict, what: str) -> str:
    key = _words(value).lower().replace("-", "_").replace(" ", "_")
    if key not in choices:
        raise CommsError(f"The {what} is one of {', '.join(choices)}.")
    return key


def _day(value: Any, label: str) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise CommsError(f"Give {label} as YYYY-MM-DD.")


def _uuid(value: Any, label: str) -> uuid.UUID | None:
    if value in (None, ""):
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise CommsError(f"Give {label} as the id a tool returned.")


def _gate(firm: Firm, role: Any, allowed: tuple, refusal: str) -> None:
    if not applies(firm):
        raise CommsError(NOT_APPLICABLE)
    if role is None or str(role) not in allowed:
        raise CommsError(refusal)


def retention(firm: Firm) -> dict | None:
    """The same assumed period as an advice record, from the same figure. None where the firm is not an Investment Adviser."""
    return advice_practice.retention(firm)


def keep_until(firm: Firm, latest: date) -> str | None:
    kept = retention(firm)
    return advice_practice.keep_until(latest, kept["years"]).isoformat() if kept else None


# -- The rows ----------------------------------------------------------------------------------------------------------

async def _rows(session: AsyncSession, model, firm_id: uuid.UUID) -> list:
    return list((await session.execute(select(model).where(model.firm_id == firm_id).order_by(model.reference))).scalars().all())


async def _set_aside(session: AsyncSession, firm_id: uuid.UUID) -> dict[str, CommsSetAside]:
    return {r.reference: r for r in await _rows(session, CommsSetAside, firm_id)}


def _next_reference(prefix: str, rows: list, today: date) -> str:
    head = f"{prefix}-{today.year}-"
    last = max((int(r.reference.rsplit("-", 1)[1]) for r in rows if r.reference.startswith(head)), default=0)
    return f"{head}{last + 1:04d}"


async def _staff(session: AsyncSession, firm_id: uuid.UUID) -> list[User]:
    """The active people who advise: who may be named as having given advice, and who attests."""
    return list((await session.execute(select(User).where(
        User.firm_id == firm_id, User.is_active.is_(True), User.role.in_([UserRole(r) for r in RECORDERS]))
        .order_by(User.full_name))).scalars().all())


# -- Recording advice given outside Astra ------------------------------------------------------------------------------

async def prepare_record(session: AsyncSession, firm: Firm, role: Any, *, actor: User, household_id: Any = None,
                         channel: Any = None, happened_on: Any = None, advised: Any = None, stored_form: Any = None,
                         stored_at: Any = None, person_id: Any = None, given_by: Any = None,
                         recommendation_id: Any = None) -> dict:
    """What recording would refuse, refused without writing, and what would be recorded."""
    _gate(firm, role, RECORDERS, "Advice given outside Astra is recorded by an adviser or paraplanner.")
    today = firm_time.today(firm)
    hid = _uuid(household_id, "household_id")
    household = await session.get(Household, hid) if hid else None
    if household is None or household.firm_id != firm.id:
        raise CommsError("Name the client: look them up and give household_id.")
    person = None
    pid = _uuid(person_id, "person_id")
    if pid:
        person = await session.get(Person, pid)
        if person is None or person.firm_id != firm.id or person.household_id != household.id:
            raise CommsError("That person is not in this household.")
    on = _day(happened_on, "the day it was said")
    if on is None:
        raise CommsError("Give the day the advice was given as YYYY-MM-DD.")
    if on > today:
        raise CommsError("Record advice that has been given, not what is planned.")
    giver = actor
    if _words(given_by):
        wanted = _words(given_by).lower()
        found = [u for u in await _staff(session, firm.id) if wanted in ((u.full_name or "").lower(), u.email.lower())]
        if len(found) != 1:
            raise CommsError(f"No single adviser or paraplanner '{_words(given_by)}' is on file.")
        giver = found[0]
    how, where = _choice(channel, CHANNELS, "channel"), _choice(stored_form, FORMS, "kind of copy")
    what = _text(advised, 10, 4000, "Say what was advised, in your words.", "advice")
    kept_at = _text(stored_at, 5, 300, "Say where the recording, export or note is kept: Astra holds no copy.", "place")
    advice = None
    rid = _uuid(recommendation_id, "recommendation_id")
    if rid:
        advice = await session.get(AdviceRecommendation, rid)
        if advice is None or advice.firm_id != firm.id or advice.household_id != household.id:
            raise CommsError("That recommendation is not on this household's advice file.")
    rows = await _rows(session, CommsRecord, firm.id)
    gone = await _set_aside(session, firm.id)
    for r in rows:
        if (r.reference not in gone and r.household_id == household.id and r.happened_on == on and r.channel == how
                and r.given_by_id == giver.id and r.advised.lower() == what.lower()):
            raise CommsError(f"That is already on record as {r.reference}.")
    gate = await pre_advice.held_view(session, firm, household.id)
    return {"reference": _next_reference("COM", rows, today), "household": household, "person": person, "channel": how,
            "happened_on": on, "giver": giver, "advised": what, "stored_form": where, "stored_at": kept_at,
            "recommendation": advice, "paperwork": None if gate is None else "complete" if gate["met"] else "incomplete",
            "keep_until": keep_until(firm, today), "today": today}


async def record(session: AsyncSession, firm: Firm, role: Any, *, actor: User, **terms) -> dict:
    p = await prepare_record(session, firm, role, actor=actor, **terms)
    row = CommsRecord(
        firm_id=firm.id, reference=p["reference"], household_id=p["household"].id,
        person_id=p["person"].id if p["person"] else None, channel=p["channel"], happened_on=p["happened_on"],
        given_by_id=p["giver"].id, given_by=(p["giver"].full_name or p["giver"].email)[:200], advised=p["advised"],
        stored_form=p["stored_form"], stored_at=p["stored_at"],
        recommendation_id=p["recommendation"].id if p["recommendation"] else None, recorded_on=p["today"],
        recorded_by=actor.email[:200])
    session.add(row)
    await session.flush()
    # The words stay on the record; the ledger carries what was recorded and where the copy is.
    await ledger.append_entry(session, firm_id=firm.id, event_type="off_channel_advice_recorded", actor=actor.email, content={
        "reference": row.reference, "household_id": str(row.household_id), "channel": row.channel,
        "happened_on": row.happened_on.isoformat(), "given_by": row.given_by, "stored_form": row.stored_form,
        "stored_at": row.stored_at, "advice_recommendation_id": str(row.recommendation_id) if row.recommendation_id else None})
    return {**await overview(session, firm, role, actor=actor, household_id=row.household_id), "recorded": row.reference}


# -- Attestation -------------------------------------------------------------------------------------------------------

async def _own_records(session: AsyncSession, firm_id: uuid.UUID, user_id: uuid.UUID, start: date, end: date) -> int:
    gone = await _set_aside(session, firm_id)
    return sum(1 for r in await _rows(session, CommsRecord, firm_id)
               if r.reference not in gone and r.given_by_id == user_id and start <= r.happened_on <= end)


async def prepare_attestation(session: AsyncSession, firm: Firm, role: Any, *, actor: User, answer: Any = None,
                              period_from: Any = None, period_to: Any = None, exceptions: Any = None) -> dict:
    _gate(firm, role, RECORDERS, "An attestation is made by an adviser or paraplanner, for themselves.")
    today = firm_time.today(firm)
    gone = await _set_aside(session, firm.id)
    rows = await _rows(session, CommsAttestation, firm.id)
    mine = [a for a in rows if a.user_id == actor.id and a.reference not in gone]
    end = _day(period_to, "the last day of the period") or today
    start = _day(period_from, "the first day of the period")
    if start is None:
        if not mine:
            raise CommsError("Give the first day of the period as YYYY-MM-DD: you have no earlier attestation to follow.")
        start = max(a.period_to for a in mine) + timedelta(days=1)
    if end > today:
        raise CommsError("A period is attested once it has passed: its last day is today or earlier.")
    if start > end:
        raise CommsError("The period's first day is on or before its last.")
    for a in mine:
        if start <= a.period_to and end >= a.period_from:
            raise CommsError(f"You have attested {a.period_from.isoformat()} to {a.period_to.isoformat()} as {a.reference}. "
                             "Give a period that does not overlap it, or set that one aside if it is wrong.")
    said = _choice(answer, ANSWERS, "answer")
    count = await _own_records(session, firm.id, actor.id, start, end)
    left = _words(exceptions) or None
    if said == "not_all":
        left = _text(exceptions, 10, 2000, "Say what is not on record.", "exceptions")
    elif left:
        raise CommsError("What is not on record is given only with the answer not_all.")
    if said == "none_given" and count:
        raise CommsError(f"{count} record(s) of advice you gave in that period are on file, so none_given is not so.")
    if said == "all_recorded" and not count:
        raise CommsError("No record of advice you gave in that period is on file: record it first, or answer none_given.")
    return {"reference": _next_reference("ATT", rows, today), "period_from": start, "period_to": end, "answer": said,
            "exceptions": left, "records_on_file": count, "keep_until": keep_until(firm, today), "today": today}


async def attest(session: AsyncSession, firm: Firm, role: Any, *, actor: User, **terms) -> dict:
    p = await prepare_attestation(session, firm, role, actor=actor, **terms)
    row = CommsAttestation(
        firm_id=firm.id, reference=p["reference"], user_id=actor.id, user_name=(actor.full_name or actor.email)[:200],
        period_from=p["period_from"], period_to=p["period_to"], answer=p["answer"], exceptions=p["exceptions"],
        records_on_file=p["records_on_file"], attested_on=p["today"], recorded_by=actor.email[:200])
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="communications_attested", actor=actor.email, content={
        "reference": row.reference, "period_from": row.period_from.isoformat(), "period_to": row.period_to.isoformat(),
        "answer": row.answer, "exceptions": row.exceptions, "records_on_file": row.records_on_file})
    return {**await overview(session, firm, role, actor=actor), "recorded": row.reference}


# -- Setting aside -----------------------------------------------------------------------------------------------------

async def prepare_set_aside(session: AsyncSession, firm: Firm, role: Any, *, actor: User, reference: Any = None,
                            reason: Any = None) -> dict:
    _gate(firm, role, (*RECORDERS, "compliance"), "An entry is set aside by the person who made it or by compliance.")
    wanted = _words(reference).upper()
    model = CommsAttestation if wanted.startswith("ATT-") else CommsRecord
    row = next((r for r in await _rows(session, model, firm.id) if r.reference == wanted), None)
    if row is None:
        raise CommsError(f"No entry '{wanted}' is on record. Give its COM or ATT reference: read_communications lists them.")
    if wanted in await _set_aside(session, firm.id):
        raise CommsError(f"{wanted} is already set aside.")
    if str(role) != "compliance":
        own = row.user_id == actor.id if model is CommsAttestation else (row.given_by_id == actor.id or row.recorded_by == actor.email)
        if not own:
            raise CommsError(f"{wanted} is not yours: the person who made it, or compliance, sets it aside.")
    return {"row": row, "reference": wanted, "reason": _text(reason, 8, 500, "Say why the entry is wrong.", "reason"),
            "today": firm_time.today(firm)}


async def set_aside(session: AsyncSession, firm: Firm, role: Any, *, actor: User, **terms) -> dict:
    p = await prepare_set_aside(session, firm, role, actor=actor, **terms)
    session.add(CommsSetAside(firm_id=firm.id, reference=p["reference"], reason=p["reason"], set_aside_on=p["today"],
                              recorded_by=actor.email[:200]))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="communication_set_aside", actor=actor.email,
                              content={"reference": p["reference"], "reason": p["reason"]})
    return {**await overview(session, firm, role, actor=actor), "recorded": p["reference"]}


# -- The firm's cycle --------------------------------------------------------------------------------------------------

def cycle(firm: Firm) -> dict | None:
    """The cycle on file, or None. Never a default."""
    held = (firm.settings or {}).get(KEY) or {}
    return dict(held) if held.get("months") else None


def prepare_cycle(firm: Firm, role: Any, *, months: Any = None, source: Any = None, reason: Any = None) -> dict:
    """0 months records that there is none."""
    _gate(firm, role, ("compliance",), "The attestation cycle is compliance's to record.")
    try:
        number = float(str(months).strip())
    except ValueError:
        number = -1.0
    if not (0 <= number <= MOST_MONTHS and number == int(number)):
        raise CommsError(f"The cycle is a whole number of months from 1 to {MOST_MONTHS}, or 0 to record none.")
    number = int(number)
    document = _words(source)[:300]
    if number and len(document) < 3:
        raise CommsError("Name the document that states the cycle, such as the firm's communications policy and its clause.")
    why = _text(reason, 3, 500, "Give the reason for the change; it goes on the audit log.", "reason")
    was = cycle(firm)
    if (was is None and not number) or (was and was["months"] == number and was["source"] == document):
        raise CommsError("That is already what is on file.")
    return {"was": was, "months": number or None, "source": document if number else None, "reason": why}


async def set_cycle(session: AsyncSession, firm: Firm, role: Any, *, actor: User, **terms) -> dict:
    p = prepare_cycle(firm, role, **terms)
    after = ({"months": p["months"], "source": p["source"], "recorded_by": actor.email,
              "recorded_on": firm_time.today(firm).isoformat()} if p["months"] else None)
    settings = dict(firm.settings or {})
    if after:
        settings[KEY] = after
    else:
        settings.pop(KEY, None)
    firm.settings = settings
    detail = {"before": p["was"], "after": after, "reason": p["reason"]}
    session.add(AuditEvent(firm_id=firm.id, actor_id=actor.id, actor_email=actor.email,
                           event_type="communications.attestation_cycle_set", subject="Communications attestation cycle",
                           detail=detail))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="communication_attestation_cycle", actor=actor.email,
                              content=detail)
    return await overview(session, firm, role, actor=actor)


# -- Views -------------------------------------------------------------------------------------------------------------

def _gaps(rows: list[CommsAttestation]) -> list[dict]:
    """The days between two attestations that neither covers."""
    out, ordered = [], sorted(rows, key=lambda a: a.period_from)
    for before, after in zip(ordered, ordered[1:]):
        if (after.period_from - before.period_to).days > 1:
            out.append({"from": (before.period_to + timedelta(days=1)).isoformat(),
                        "to": (after.period_from - timedelta(days=1)).isoformat()})
    return out


async def people(session: AsyncSession, firm: Firm) -> list[dict]:
    """Each person who advises: what they last attested and when the next falls due on the firm's cycle. With no cycle there
    is no due day. Someone who has never attested is due one cycle after the cycle was recorded."""
    today, held = firm_time.today(firm), cycle(firm)
    gone = await _set_aside(session, firm.id)
    attested = [a for a in await _rows(session, CommsAttestation, firm.id) if a.reference not in gone]
    records = [r for r in await _rows(session, CommsRecord, firm.id) if r.reference not in gone]
    out = []
    for u in await _staff(session, firm.id):
        mine = [a for a in attested if a.user_id == u.id]
        last = max(mine, key=lambda a: a.period_to) if mine else None
        due = None
        if held:
            since = last.period_to if last else date.fromisoformat(held["recorded_on"])
            due = profile_refresh.due_day(since, held["months"])
        state = "no_cycle" if due is None else "overdue" if due < today else \
            "due_soon" if (due - today).days <= SOON_DAYS else "current"
        out.append({
            "user_id": str(u.id), "name": u.full_name or u.email, "role": str(u.role),
            "records": sum(1 for r in records if r.given_by_id == u.id),
            "attested_to": last.period_to.isoformat() if last else None, "answer": last.answer if last else None,
            "answer_label": ANSWERS[last.answer] if last else "Never attested",
            "due_on": due.isoformat() if due else None, "state": state, "gaps": _gaps(mine),
        })
    order = ("overdue", "due_soon", "current", "no_cycle")
    return sorted(out, key=lambda p: (order.index(p["state"]), p["due_on"] or "", p["name"]))


async def overview(session: AsyncSession, firm: Firm, role: Any, *, actor: User | None = None,
                   household_id: uuid.UUID | None = None) -> dict:
    today = firm_time.today(firm)
    if role is None or str(role) not in READERS:
        raise CommsError("The communications record is read by those who advise, the portfolio team, compliance and a branch leader.")
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "records": [], "message": NOT_APPLICABLE}
    household = None
    if household_id:
        household = await session.get(Household, household_id)
        if household is None or household.firm_id != firm.id:
            raise CommsError("That household is not on this firm's book.")
    gone = await _set_aside(session, firm.id)
    rows = [r for r in await _rows(session, CommsRecord, firm.id) if household is None or r.household_id == household.id]
    names: dict = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    pids = {r.person_id for r in rows if r.person_id}
    if pids:
        names.update({p.id: p.full_name for p in (await session.execute(select(Person).where(Person.id.in_(pids)))).scalars().all()})

    def aside(reference: str) -> dict | None:
        s = gone.get(reference)
        return {"on": s.set_aside_on.isoformat(), "reason": s.reason, "by": s.recorded_by} if s else None

    def latest(reference: str, made: date) -> date:
        return gone[reference].set_aside_on if reference in gone else made

    records = [{
        "reference": r.reference, "household_id": str(r.household_id), "household": names.get(r.household_id),
        "person": names.get(r.person_id) if r.person_id else None, "channel": r.channel, "channel_label": CHANNELS[r.channel],
        "happened_on": r.happened_on.isoformat(), "given_by": r.given_by, "advised": r.advised,
        "stored_form": r.stored_form, "stored_form_label": FORMS[r.stored_form], "stored_at": r.stored_at,
        "on_advice_file": r.recommendation_id is not None, "recorded_on": r.recorded_on.isoformat(), "recorded_by": r.recorded_by,
        "set_aside": aside(r.reference), "keep_until": keep_until(firm, latest(r.reference, r.recorded_on)),
    } for r in sorted(rows, key=lambda r: (r.happened_on, r.reference), reverse=True)]

    # A client's view carries no attestation: one is about a person's period, not about a client.
    own_only = str(role) in RECORDERS
    attestations, who = [], []
    if household is None and (own_only or str(role) in OVERSEERS):
        every = [r for r in await _rows(session, CommsRecord, firm.id) if r.reference not in gone]
        for a in sorted(await _rows(session, CommsAttestation, firm.id), key=lambda a: (a.period_to, a.reference), reverse=True):
            if own_only and (actor is None or a.user_id != actor.id):
                continue
            now = sum(1 for r in every if r.given_by_id == a.user_id and a.period_from <= r.happened_on <= a.period_to)
            attestations.append({
                "reference": a.reference, "name": a.user_name, "from": a.period_from.isoformat(), "to": a.period_to.isoformat(),
                "answer": a.answer, "answer_label": ANSWERS[a.answer], "exceptions": a.exceptions,
                "records_on_file": a.records_on_file, "added_since": max(now - a.records_on_file, 0),
                "attested_on": a.attested_on.isoformat(), "set_aside": aside(a.reference),
                "keep_until": keep_until(firm, latest(a.reference, a.attested_on))})
        who = [p for p in await people(session, firm) if not own_only or (actor is not None and p["user_id"] == str(actor.id))]
    standing = [r for r in records if not r["set_aside"]]
    return {
        "applies": True, "as_of": today.isoformat(), "household_id": str(household.id) if household else None,
        "household": household.name if household else None, "retention": retention(firm), "cycle": cycle(firm),
        "records": records[:SHOWN], "total": len(records), "attestations": attestations[:SHOWN], "people": who,
        "counts": {"records": len(standing), "on_advice_file": sum(1 for r in standing if r["on_advice_file"]),
                   "overdue": sum(1 for p in who if p["state"] == "overdue"),
                   "never_attested": sum(1 for p in who if p["attested_to"] is None),
                   "exceptions": sum(1 for a in attestations if a["answer"] == "not_all" and not a["set_aside"])},
        "attestations_shown": household is None and (own_only or str(role) in OVERSEERS),
        "can_record": str(role) in RECORDERS, "can_set_cycle": str(role) == "compliance",
        "not_on_file": NOT_ON_FILE, "note": NOTE,
    }


def said(result: dict) -> str:
    if not result.get("applies"):
        return result["message"]
    c = result["counts"]
    whose = f" for {result['household']}" if result.get("household") else ""
    out = f"{c['records']} record(s) of advice given outside Astra{whose}, {c['on_advice_file']} tied to the advice file."
    if result.get("attestations_shown"):
        if result["cycle"]:
            out += (f" Attestation every {result['cycle']['months']} months ({result['cycle']['source']}): "
                    f"{c['overdue']} overdue, {c['never_attested']} never attested, {c['exceptions']} saying not all is on record.")
        else:
            out += f" No attestation cycle is recorded; {c['never_attested']} person(s) have never attested."
    return f"{out} {NOT_ON_FILE}"


async def reminder_items(session: AsyncSession, firm: Firm) -> list[tuple[User | None, dict]]:
    """For `india_reminders`: each person's attestation past or near its day (theirs), and each standing attestation saying not
    all is on record (compliance's, owner None). Each title carries the person and the period, so it is raised once."""
    if not applies(firm):
        return []
    today = firm_time.today(firm)
    users = {str(u.id): u for u in await _staff(session, firm.id)}
    out: list[tuple[User | None, dict]] = []
    held = cycle(firm)
    for p in await people(session, firm):
        if p["state"] in ("overdue", "due_soon"):
            due = date.fromisoformat(p["due_on"])
            out.append((users[p["user_id"]], {
                "kind": "comms_attestation", "label": f"Attest advice given outside Astra, due {p['due_on']}: {p['name']}",
                "due_on": p["due_on"], "days": (due - today).days, "state": p["state"],
                "source": f"The firm's stated cycle of {held['months']} months: {held['source']}", "assumed": None,
                "checklist": "Record any advice not yet on record, then attest the period; it blocks nothing"}))
    gone = await _set_aside(session, firm.id)
    for a in await _rows(session, CommsAttestation, firm.id):
        if a.answer == "not_all" and a.reference not in gone:
            out.append((None, {
                "kind": "comms_exception", "label": f"{a.reference}: advice outside Astra not all on record, {a.user_name}",
                "due_on": a.attested_on.isoformat(), "days": (a.attested_on - today).days, "state": "overdue",
                "source": f"The person's own attestation for {a.period_from.isoformat()} to {a.period_to.isoformat()}",
                "assumed": None, "checklist": "Read what they say is missing; it blocks nothing"}))
    return out
