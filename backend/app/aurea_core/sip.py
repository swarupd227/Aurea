"""SIPs: a client's standing instruction to buy a mutual fund each month (India row 4).

A SIP is recorded by a person from the client's signed registration, or simulated on a demonstration firm and
marked so. That registration is the client's instruction for exactly these purchases: one fund, one account, a
fixed amount, monthly, from a start date to an end date or until it is ended. Nothing beyond them is placed, so a
licence that needs the client's consent to each trade is met by the registration, and a licence that places no
trades takes no SIP.

A step-up is one more term of that registration (B-394, `sip_step_up`): each instalment is the registration's amount
for its month, raised only as registered. No SIP is stepped up afterwards: a new step-up is a new registration. A person
may record which goal a SIP saves towards, and that goal's projections then read its schedule.

Each month the worker places one instalment, on or after the day the SIP names: an order for the amount, in units
at the latest real NAV (`execution._units_for_amount`), on the firm's venue. It is tried once a month, as a bank
debit is: before it, the licence and the plan are read again (`shelf.barred`), the cash the account may spend
(after `cash_movement.held_back`) must cover it, and the latest real NAV must be no older than
`pricing.PRICE_FRESH_DAYS`. An instalment that cannot go is recorded as missed, with why, and the shortfall is shown,
not solved: it joins the failure queue (`sip_failures`, B-465) with a task for the household's adviser. It is never
retried.

The first instalment is the first one on or after both the start and the day the SIP was recorded (B-456), as the
registration's card says. A day that falls on a Saturday, a Sunday or a fund holiday a person recorded from the
circular (`market_holidays`, B-468) waits for the next business day, into the next month where it must; with no list
recorded business days are weekdays. A pause the client asked for, recorded from their document
with its last day, buys nothing and is not a miss.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, licences, market_holidays, markets, shelf, sip_mandates, sip_step_up
from app.aurea_core.pricing import PRICE_FRESH_DAYS
from app.core.db import utcnow
from app.models.graph import Account, Goal, Mandate
from app.models.portfolio import Instrument, Price
from app.models.sip import Sip, SipPause
from app.models.tenant import Firm
from app.provenance import ledger


class SipError(Exception):
    """A SIP that cannot be recorded or ended as asked. Carries a reason fit to show the user."""


def due_on(day: int, month_start: date) -> date:
    return month_start.replace(day=day)


def next_instalment(sip_day: int, starts_on: date, today: date, last_month: str | None = None) -> date:
    """The first instalment date on or after the start (and today), skipping a month already tried."""
    on = max(starts_on, today)
    first = on.replace(day=1)
    candidate = due_on(sip_day, first)
    if candidate < on or (last_month and candidate.strftime("%Y-%m") <= last_month):
        candidate = due_on(sip_day, (first + timedelta(days=32)).replace(day=1))
    return candidate


def month_after(on: date, months: int = 1) -> date:
    y, m = divmod(on.month - 1 + months, 12)
    return on.replace(year=on.year + y, month=m + 1)       # an instalment day is 1 to 28, so every month has it


def try_day(on: date, calendar: market_holidays.Calendar = market_holidays.WEEKDAYS) -> date:
    """The day an instalment dated `on` is tried: the first business day of the fund `calendar` from it, weekdays when
    none is given."""
    return calendar.next_open(on, inclusive=True)


def first_instalment(row: Sip, firm: Firm) -> date:
    """The first instalment this registration owes: on or after its start and the day it was recorded (B-456)."""
    recorded = firm_time.today(firm, row.created_at) if row.created_at else row.starts_on
    return next_instalment(row.day_of_month, row.starts_on, recorded)


def pending(row: Sip, first: date, today: date, calendar: market_holidays.Calendar = market_holidays.WEEKDAYS) -> date | None:
    """The instalment to try today, or None: this month's once its day has come, or last month's where its day fell on a
    weekend or holiday that ran into this month. Nothing is tried on a day that is not a business day, and nothing twice."""
    if not calendar.is_open(today):
        return None
    on = due_on(row.day_of_month, today.replace(day=1))
    if on > today:
        on = month_after(on, -1)
        if try_day(on, calendar).month == on.month:
            return None
    if on < first or (row.ends_on is not None and on > row.ends_on) or (row.last_month and on.strftime("%Y-%m") <= row.last_month):
        return None
    return on if try_day(on, calendar) <= today else None


# -- Pauses ------------------------------------------------------------------------------------------------------------

async def pauses(session: AsyncSession, firm_id: uuid.UUID, sip_ids: list[uuid.UUID] | None = None) -> dict[uuid.UUID, list[SipPause]]:
    """Each SIP's standing pauses: the latest row for each first day."""
    stmt = select(SipPause).where(SipPause.firm_id == firm_id)
    if sip_ids is not None:
        stmt = stmt.where(SipPause.sip_id.in_(sip_ids or [uuid.uuid4()]))
    latest: dict[tuple, SipPause] = {}
    for r in (await session.execute(stmt.order_by(SipPause.created_at, SipPause.id))).scalars().all():
        latest[(r.sip_id, r.from_on)] = r
    out: dict[uuid.UUID, list[SipPause]] = {}
    for r in sorted(latest.values(), key=lambda r: r.from_on):
        if r.to_on >= r.from_on:           # a pause ended before it began stops nothing
            out.setdefault(r.sip_id, []).append(r)
    return out


def paused_by(rows: list[SipPause] | None, on: date) -> SipPause | None:
    return next((r for r in rows or [] if r.from_on <= on <= r.to_on), None)


def upcoming(row: Sip, first: date, today: date, paused: list[SipPause] | None = None,
             calendar: market_holidays.Calendar = market_holidays.WEEKDAYS) -> date | None:
    """The next instalment date still to be bought: one waiting out a weekend or holiday first, and none that a pause stops."""
    on = next_instalment(row.day_of_month, max(row.starts_on, first), today, row.last_month)
    before = month_after(on, -1)
    if (before >= first and before < today <= try_day(before, calendar)
            and not (row.last_month and before.strftime("%Y-%m") <= row.last_month)):
        on = before
    while paused_by(paused, on) is not None:
        on = month_after(on)
    return None if row.ends_on is not None and on > row.ends_on else on


async def prepare_pause(session: AsyncSession, firm: Firm, sip_id: uuid.UUID, *, from_on: date | None, to_on: date | None = None,
                        document: str | None = None, resume: bool = False) -> dict:
    """A pause, or a change to its days still to come, checked with nothing written. Nothing already due is rewritten: a
    new pause starts today or later."""
    row = await session.get(Sip, sip_id)
    if row is None or row.firm_id != firm.id:
        raise SipError("No such SIP at this firm.")
    if row.ended_on:
        raise SipError(f"This SIP ended on {row.ended_on.isoformat()}: there is nothing to pause.")
    named = " ".join((document or "").split())
    if not 5 <= len(named) <= 300:
        raise SipError("Say where the client's pause or resume instruction is on file, in up to 300 characters.")
    if from_on is None:
        raise SipError("Give the first day of the pause.")
    today = firm_time.today(firm)
    standing = (await pauses(session, firm.id, [row.id])).get(row.id, [])
    before = next((p for p in standing if p.from_on == from_on), None)
    if resume:
        if before is None or before.to_on < today:
            raise SipError("There is no pause starting that day that is still running or to come.")
        to_on = today - timedelta(days=1)
    else:
        if to_on is None:
            raise SipError("Give the last day of the pause, as the instruction states it. A stop with no last day is the end of the SIP.")
        if before is None and from_on < today:
            raise SipError("A pause starts today or later: an instalment already due is not rewritten.")
        if before is None and to_on < from_on:
            raise SipError("The pause cannot end before it starts.")
        if before is not None and before.to_on == to_on:
            raise SipError("That pause is already recorded.")
        if before is not None and (before.to_on < today or to_on < max(from_on, today - timedelta(days=1))):
            raise SipError("Only the days still to come of a pause can be changed. To end it now, record a resume.")
        other = next((p for p in standing if p.from_on != from_on and p.from_on <= to_on and from_on <= p.to_on), None)
        if other is not None:
            raise SipError(f"It overlaps the pause from {other.from_on.isoformat()} to {other.to_on.isoformat()}.")
    first = first_instalment(row, firm)
    others = [p for p in standing if p.from_on != from_on]
    calendar = (await market_holidays.standing(session, firm)).fund
    changed = max(to_on, before.to_on) if before is not None else to_on
    stops, resumes = [], []
    on = upcoming(row, first, today, others, calendar)
    while on is not None and on <= changed and (row.ends_on is None or on <= row.ends_on):
        if on >= from_on and paused_by(others, on) is None:
            if on <= to_on:
                stops.append(on)
            elif before is not None and on <= before.to_on:
                resumes.append(on)
        on = month_after(on)
    if before is None and not stops:
        raise SipError("No instalment still to come falls between those days, so the pause would stop nothing.")
    after = [*others, *([SipPause(sip_id=row.id, from_on=from_on, to_on=to_on)] if to_on >= from_on else [])]
    return {"sip": row, "account": await session.get(Account, row.account_id), "instrument": await session.get(Instrument, row.instrument_id),
            "from_on": from_on, "to_on": to_on, "document": named, "resume": bool(resume), "before": before, "stops": stops,
            "resumes": resumes, "next": upcoming(row, first, today, after, calendar)}


async def pause(session: AsyncSession, firm: Firm, sip_id: uuid.UUID, *, by: str, **terms) -> SipPause:
    ready = await prepare_pause(session, firm, sip_id, **terms)
    row = SipPause(created_at=utcnow(), firm_id=firm.id, sip_id=sip_id, from_on=ready["from_on"], to_on=ready["to_on"],
                   document=ready["document"], recorded_by=by[:200])
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="sip_pause_recorded", actor=by, content={
        "sip_id": str(sip_id), "from_on": row.from_on.isoformat(), "to_on": row.to_on.isoformat(), "resume": ready["resume"],
        "document": row.document})
    return row


async def _account_mandate(session: AsyncSession, firm: Firm, account_id: uuid.UUID) -> tuple[Account, Mandate]:
    account = await session.get(Account, account_id)
    if account is None or account.firm_id != firm.id:
        raise SipError("No such account at this firm.")
    if (account.status or "active") != "active":
        raise SipError(f"{account.name} is closed.")
    mandate = await session.get(Mandate, account.mandate_id) if account.mandate_id else None
    if mandate is None:
        raise SipError(f"{account.name} sits under no mandate, so no licence says what may be bought in it.")
    return account, mandate


async def _instrument(session: AsyncSession, firm: Firm, instrument: str) -> Instrument:
    ref = (instrument or "").strip()
    row = None
    try:
        row = await session.get(Instrument, uuid.UUID(ref))
    except ValueError:
        row = (await session.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.symbol == ref.upper()))).scalars().first()
    if row is None or row.firm_id != firm.id:
        raise SipError(f"No fund {ref!r} on file at this firm.")
    if not (row.values_tags or {}).get("amfi_code"):
        raise SipError(f"A SIP buys a mutual fund, and {row.name} is not one.")
    return row


async def _may_buy(session: AsyncSession, firm: Firm, mandate: Mandate, inst: Instrument) -> None:
    licence = licences.track_for(firm, mandate)
    if licence is not None and not licence.may_execute:
        raise SipError(f"Under the {licence.name} licence no order is placed, so it takes no SIP.")
    reason = (await shelf.barred(session, firm, mandate)).get(inst.id)
    if reason:
        raise SipError(f"{inst.name} is {reason}.")


def _step_up(amount: float, percent, every, cap) -> dict:
    """The step-up terms as the registration states them, or none. Nothing is supplied that was not given."""
    if all(v in (None, "") for v in (percent, every, cap)):
        return {"step_up_percent": None, "step_up_every_months": None, "step_up_cap": None}
    try:
        pct = round(float(str(percent).replace("%", "").strip()), 2)
    except (TypeError, ValueError):
        raise SipError("A step-up needs its percentage, as the registration states it.")
    if not 0 < pct <= sip_step_up.MAX_PERCENT:
        raise SipError("The step-up percentage must be more than nothing and at most 100.")
    word = str(every).strip().lower() if every not in (None, "") else ""
    word = {"yearly": "12", "annual": "12", "annually": "12", "half-yearly": "6", "half yearly": "6", "6.0": "6", "12.0": "12"}.get(word, word)
    if word not in {str(f) for f in sip_step_up.FREQUENCIES}:
        raise SipError("Say how often the step-up applies, as the registration states it: every 12 months (yearly) or every 6 months.")
    top = None
    if cap not in (None, ""):
        try:
            top = round(float(str(cap).replace(",", "")), 2)
        except (TypeError, ValueError):
            raise SipError("The step-up cap must be an amount.")
        if top < amount:
            raise SipError("The cap is the most any one instalment may be, so it cannot be below the first instalment.")
    return {"step_up_percent": pct, "step_up_every_months": int(word), "step_up_cap": top}


async def _goal(session: AsyncSession, firm: Firm, account: Account, goal_id) -> Goal | None:
    """The goal a SIP saves towards: one of the account's own household's."""
    if goal_id in (None, ""):
        return None
    from app.aurea_core.performance import household_account_ids

    try:
        row = await session.get(Goal, goal_id if isinstance(goal_id, uuid.UUID) else uuid.UUID(str(goal_id)))
    except ValueError:
        row = None
    if row is None or row.firm_id != firm.id or row.household_id is None:
        raise SipError("No such goal at this firm.")
    own = await household_account_ids(session, row.household_id, firm_id=firm.id) or []
    if account.id not in own:
        raise SipError(f"{row.name} is another household's goal: a SIP saves only towards its own household's.")
    return row


async def _mandate_limit(session: AsyncSession, firm: Firm, account: Account, terms: dict) -> str | None:
    """Where a stepped-up instalment passes the debit mandate's per-debit limit, said on the card before it is recorded."""
    if not sip_mandates.applies(firm) or not terms.get("step_up_percent"):
        return None
    rows = [r for r in await sip_mandates.standing(session, firm.id, [account.id]) if r.kind != "cancelled"]
    if not rows:
        return "No debit mandate on file for this account"
    say = markets.money_for(firm)
    limit = max(float(r.per_debit_limit) for r in rows)
    first, ends = sip_step_up.first_instalment(terms), terms.get("ends_on")
    for k in range(sip_step_up.HORIZON_YEARS * 12):
        on = date(first.year + (first.month - 1 + k) // 12, (first.month - 1 + k) % 12 + 1, first.day)
        if ends is not None and on > ends:
            break
        amount = sip_step_up.amount_on(terms, on)
        if amount > limit + 1e-9:
            return (f"{say(amount)} from {firm_time.spoken(on)} is above its limit of {say(limit)} a debit: "
                    "that instalment is missed unless a higher mandate is recorded")
    return f"Every instalment is within its limit of {say(limit)} a debit"


async def prepare(session: AsyncSession, firm: Firm, account_id: uuid.UUID, *, instrument: str, amount, day_of_month,
                  starts_on: date | None, ends_on: date | None, evidence_ref: str | None, simulated: bool = False,
                  step_up_percent=None, step_up_every_months=None, step_up_cap=None, goal_id=None) -> dict:
    """Everything a SIP would be, checked, with nothing written: the Confirm card and the write read the same."""
    account, mandate = await _account_mandate(session, firm, account_id)
    inst = await _instrument(session, firm, instrument)
    await _may_buy(session, firm, mandate, inst)
    try:
        value = round(float(amount), 2)
    except (TypeError, ValueError):
        raise SipError("Give the amount of each instalment.")
    if value <= 0:
        raise SipError("The amount must be more than nothing.")
    try:
        day = int(day_of_month)
    except (TypeError, ValueError):
        raise SipError("Give the day of the month, 1 to 28.")
    if not 1 <= day <= 28:
        raise SipError("The day of the month must be 1 to 28, so every month has it.")
    if starts_on is None:
        raise SipError("Give the date the SIP starts.")
    if ends_on is not None and ends_on <= starts_on:
        raise SipError("The SIP must end after it starts.")
    named = (evidence_ref or "").strip()
    if simulated:
        if not (firm.settings or {}).get("demonstration"):
            raise SipError("A simulated registration is for demonstration firms only. Say where the client's signed registration is on file.")
    elif len(named) < 5:
        raise SipError("Say where the client's signed SIP registration is on file.")
    today = firm_time.today(firm)
    step = _step_up(value, step_up_percent, step_up_every_months, step_up_cap)
    goal = await _goal(session, firm, account, goal_id)
    first = next_instalment(day, starts_on, today)
    schedule = {"id": "", "amount": value, "day": day, "starts_on": starts_on, "ends_on": ends_on, "simulated": bool(simulated), **step}
    calendar = (await market_holidays.standing(session, firm)).fund
    return {"account": account, "mandate": mandate, "instrument": inst, "amount": value, "day": day,
            "starts_on": starts_on, "ends_on": ends_on, "evidence": None if simulated else named, "simulated": bool(simulated),
            "licence": licences.track_for(firm, mandate), "first": first, "step": step, "goal": goal,
            "first_runs": try_day(first, calendar), "calendar": calendar.said(first, try_day(first, calendar)),
            "next_step": sip_step_up.next_step(schedule, first), "step_label": sip_step_up.label(schedule, markets.money_for(firm)),
            "debit_mandate": await _mandate_limit(session, firm, account, schedule)}


async def record(session: AsyncSession, firm: Firm, account_id: uuid.UUID, *, by: str, **terms) -> Sip:
    ready = await prepare(session, firm, account_id, **terms)
    row = Sip(created_at=utcnow(), firm_id=firm.id, account_id=account_id, instrument_id=ready["instrument"].id, amount=ready["amount"],
              day_of_month=ready["day"], starts_on=ready["starts_on"], ends_on=ready["ends_on"], evidence_ref=ready["evidence"],
              simulated=ready["simulated"], recorded_by=by, history=[], goal_id=ready["goal"].id if ready["goal"] else None,
              **ready["step"])
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="sip_recorded", actor=by, content={
        "sip_id": str(row.id), "account_id": str(account_id), "fund": ready["instrument"].name, "amount": ready["amount"],
        "day_of_month": ready["day"], "starts_on": ready["starts_on"].isoformat(),
        "ends_on": ready["ends_on"].isoformat() if ready["ends_on"] else None,
        "evidence_ref": ready["evidence"], "simulated": ready["simulated"],
        **{k: v for k, v in ready["step"].items() if v is not None},
        **({"goal_id": str(ready["goal"].id), "goal": ready["goal"].name} if ready["goal"] else {})})
    return row


async def prepare_end(session: AsyncSession, firm: Firm, sip_id: uuid.UUID, *, reason: str | None) -> dict:
    row = await session.get(Sip, sip_id)
    if row is None or row.firm_id != firm.id:
        raise SipError("No such SIP at this firm.")
    if row.ended_on:
        raise SipError(f"This SIP already ended on {row.ended_on.isoformat()}.")
    why = (reason or "").strip()
    if len(why) < 3:
        raise SipError("Say why it is ending: the client's instruction, the registration lapsing, and so on.")
    return {"sip": row, "account": await session.get(Account, row.account_id),
            "instrument": await session.get(Instrument, row.instrument_id), "reason": why}


async def end(session: AsyncSession, firm: Firm, sip_id: uuid.UUID, *, by: str, reason: str | None) -> Sip:
    ready = await prepare_end(session, firm, sip_id, reason=reason)
    row = ready["sip"]
    row.ended_on, row.ended_by, row.end_reason = firm_time.today(firm), by, ready["reason"]
    await ledger.append_entry(session, firm_id=firm.id, event_type="sip_ended", actor=by,
                              content={"sip_id": str(row.id), "reason": ready["reason"]})
    return row


async def prepare_link(session: AsyncSession, firm: Firm, sip_id: uuid.UUID, *, goal_id) -> dict:
    """Which goal a SIP saves towards, checked. `goal_id` empty or "none" takes the link off."""
    row = await session.get(Sip, sip_id)
    if row is None or row.firm_id != firm.id:
        raise SipError("No such SIP at this firm.")
    if row.ended_on:
        raise SipError(f"This SIP ended on {row.ended_on.isoformat()}: nothing more is saved under it.")
    account = await session.get(Account, row.account_id)
    wanted = None if str(goal_id or "").strip().lower() in ("", "none") else goal_id
    goal = await _goal(session, firm, account, wanted)
    if (goal.id if goal else None) == row.goal_id:
        raise SipError(f"This SIP already saves towards {goal.name}." if goal else "This SIP is not recorded against any goal.")
    before = await session.get(Goal, row.goal_id) if row.goal_id else None
    return {"sip": row, "account": account, "instrument": await session.get(Instrument, row.instrument_id), "goal": goal, "before": before}


async def link_goal(session: AsyncSession, firm: Firm, sip_id: uuid.UUID, *, goal_id, by: str) -> Sip:
    """Record which goal a SIP saves towards. It changes nothing on the registration."""
    ready = await prepare_link(session, firm, sip_id, goal_id=goal_id)
    row = ready["sip"]
    row.goal_id = ready["goal"].id if ready["goal"] else None
    await ledger.append_entry(session, firm_id=firm.id, event_type="sip_goal_linked", actor=by, content={
        "sip_id": str(row.id), "goal_id": str(row.goal_id) if row.goal_id else None,
        "goal": ready["goal"].name if ready["goal"] else None, "before": ready["before"].name if ready["before"] else None})
    return row


def amount_due(row: Sip, today: date) -> float:
    """The next instalment under the registration: this month's where it is still to be tried, else the next one's."""
    return sip_step_up.amount_on(sip_step_up.terms(row), next_instalment(row.day_of_month, row.starts_on, today, row.last_month))


def _active(row: Sip, today: date) -> bool:
    return row.ended_on is None and row.starts_on <= today and (row.ends_on is None or today <= row.ends_on)


async def _fresh_nav(session: AsyncSession, inst: Instrument, today: date) -> None:
    """No instalment is bought on an old NAV. With no real NAV at all the venue refuses the order itself."""
    latest = (await session.execute(select(Price.as_of).where(Price.instrument_id == inst.id, Price.is_real.is_(True))
                                    .order_by(Price.as_of.desc()).limit(1))).scalars().first()
    if latest is not None and (today - latest).days > PRICE_FRESH_DAYS:
        raise SipError(f"no NAV from the last {PRICE_FRESH_DAYS} days: the latest real one on file is dated {latest.isoformat()}")


async def run_due(session: AsyncSession, firm: Firm, today: date | None = None) -> dict:
    """Place the instalment of every SIP that is due and not yet tried. A miss is recorded with its cause and raised as a
    task for the household's adviser (`sip_failures`); it is not tried again."""
    from app.aurea_core import cash_movement
    from app.conduit import execution

    today = today or firm_time.today(firm)
    rows = (await session.execute(select(Sip).where(Sip.firm_id == firm.id, Sip.ended_on.is_(None)))).scalars().all()
    held = await pauses(session, firm.id)
    calendar = (await market_holidays.standing(session, firm)).fund
    out = {"bought": 0, "missed": 0}
    missed_in: dict[uuid.UUID, Account] = {}
    for row in rows:
        on = pending(row, first_instalment(row, firm), today, calendar)
        if on is None:
            continue
        month = on.strftime("%Y-%m")
        row.last_month = month
        # This month's instalment as registered: the amount, raised only by the step-up on the registration (B-394).
        terms = sip_step_up.terms(row)
        due = sip_step_up.amount_on(terms, on)
        entry = {"month": month, "on": today.isoformat(), "amount": due}
        if on != today:
            entry["due_on"] = on.isoformat()
            waited = calendar.passed_over(on, today)
            if waited:
                entry["holidays"] = waited
        if sip_step_up.steps_by(terms, on):
            entry["step_ups"] = sip_step_up.steps_by(terms, on)
        account = await session.get(Account, row.account_id)
        inst = await session.get(Instrument, row.instrument_id)
        stop = paused_by(held.get(row.id), on)
        cause = "account"
        try:
            if stop is not None:
                entry.update(status="paused", reason=f"paused from {stop.from_on.isoformat()} to {stop.to_on.isoformat()} "
                                                     "on the client's instruction")
                out["paused"] = out.get("paused", 0) + 1
            else:
                _, mandate = await _account_mandate(session, firm, row.account_id)
                cause = "plan"
                await _may_buy(session, firm, mandate, inst)
                # The debit mandate behind the SIP (B-295): one that lapsed, expired or is below the instalment is the reason it is missed. None on
                # file is a warning on the SIP and not a no, because SIPs recorded before mandates were a record went ahead.
                cause = "mandate"
                behind = await sip_mandates.for_sip(session, row, today) if sip_mandates.applies(firm) else None
                if behind and behind["row"] is not None:
                    unfit = sip_mandates.reason_unfit(behind["row"], due, today)
                    if unfit:
                        raise SipError(unfit)
                elif behind:
                    entry["warning"] = "mandate not on file"
                cause = "cash"
                spendable = float(account.cash_balance or 0) - (await cash_movement.held_back(session, firm, mandate))["total"]
                if spendable < due:
                    raise SipError(f"short of cash: {markets.money_for(firm)(max(spendable, 0))} free for a "
                                   f"{markets.money_for(firm)(due)} instalment")
                cause = "nav"
                await _fresh_nav(session, inst, today)
                cause = "order"
                result = await execution.execute_order_set(session, firm=firm, mandate_id=mandate.id, actor="sip", order_set=[{
                    "account_id": str(account.id), "instrument_id": str(inst.id), "side": "buy", "amount": due,
                    "symbol": inst.symbol, "asset_class": inst.asset_class, "custodian": account.custodian,
                    "reason": f"SIP instalment, {month}"}])
                settled = result["settled"][0] if result["settled"] else None
                if settled is None:
                    why = (result["failed"][0]["reason"] if result["failed"] else
                           result["breaks"][0]["reason"] if result["breaks"] else "the order did not settle")
                    raise SipError(why)
                entry.update(status="bought", units=settled["quantity"], nav=settled["price"], order_id=settled["order_id"],
                             venue=result["venue"], reaches_market=result["reaches_market"])
                out["bought"] += 1
        except SipError as exc:
            entry.update(status="missed", reason=str(exc), cause=cause)
            out["missed"] += 1
            missed_in[account.id] = account
        row.history = [*(row.history or []), entry]
        await ledger.append_entry(session, firm_id=firm.id, event_type="sip_instalment", actor="sip",
                                  content={"sip_id": str(row.id), **entry})
    await session.flush()
    if missed_in and sip_mandates.applies(firm):
        from app.aurea_core import india_money

        for account in missed_in.values():
            await india_money.chase_now(session, firm, account)
    return out


def _row(row: Sip, inst: Instrument | None, account: Account | None, firm: Firm, today: date, goal: Goal | None = None,
         paused: list[SipPause] | None = None, calendar: market_holidays.Calendar = market_holidays.WEEKDAYS) -> dict:
    tags = (inst.values_tags or {}) if inst else {}
    last = (row.history or [])[-1] if row.history else None
    active = _active(row, today) or (row.ended_on is None and row.starts_on > today)
    terms = sip_step_up.terms(row)
    coming = upcoming(row, first_instalment(row, firm), today, paused, calendar) if active else None
    runs = try_day(coming, calendar) if coming else None
    due = amount_due(row, today) if active else float(row.amount)
    if coming is not None and paused:
        due = sip_step_up.amount_on(terms, coming)
    stop = next((p for p in paused or [] if p.to_on >= today), None) if active else None
    tried = [h for h in (row.history or []) if h.get("status") != "paused"]
    stepped = None
    if row.step_up_percent is not None:
        stepping = sip_step_up.next_step(terms, next_instalment(row.day_of_month, row.starts_on, today, row.last_month)) if active else None
        stepped = {"percent": terms["step_up_percent"], "every_months": terms["step_up_every_months"], "cap": terms["step_up_cap"],
                   "label": sip_step_up.label(terms, markets.money_for(firm)), "next": stepping}
    return {
        "id": str(row.id), "fund": inst.name if inst else None, "symbol": inst.symbol if inst else None,
        "plan": tags.get("fund_plan"), "scheme": tags.get("scheme"), "account": account.name if account else None,
        # `amount` is the next instalment under the registration; `registered_amount` the first, before any step-up.
        "amount": due, "registered_amount": float(row.amount), "step_up": stepped,
        "goal_id": str(row.goal_id) if row.goal_id else None, "goal": goal.name if goal else None,
        "currency": firm.base_currency, "day_of_month": row.day_of_month,
        "starts_on": row.starts_on.isoformat(), "ends_on": row.ends_on.isoformat() if row.ends_on else None,
        "status": "active" if active else "ended", "ended_on": row.ended_on.isoformat() if row.ended_on else None,
        "end_reason": row.end_reason, "simulated": row.simulated, "evidence_ref": row.evidence_ref,
        "next_instalment": coming.isoformat() if coming else None,
        # The day the next one is tried, where its dated day is not a business day (B-468).
        "next_runs_on": runs.isoformat() if runs and runs != coming else None,
        "next_waits_for": calendar.passed_over(coming, runs) if coming else [],
        "pause": {"from_on": stop.from_on.isoformat(), "to_on": stop.to_on.isoformat(), "running": stop.from_on <= today,
                  "document": stop.document} if stop else None,
        "instalments": len(tried),
        "bought": sum(1 for h in (row.history or []) if h.get("status") == "bought"),
        "units": round(sum(float(h.get("units") or 0) for h in (row.history or []) if h.get("status") == "bought"), 3),
        "last": last,
        "mandate": None,
    }


async def for_firm(session: AsyncSession, firm: Firm, *, household_id: uuid.UUID | None = None) -> dict:
    """Every SIP at the firm, or one household's, with what each has bought and what is next."""
    from app.aurea_core.performance import household_account_ids

    stmt = select(Sip).where(Sip.firm_id == firm.id)
    if household_id is not None:
        ids = await household_account_ids(session, household_id, firm_id=firm.id) or []
        stmt = stmt.where(Sip.account_id.in_(ids)) if ids else stmt.where(Sip.id.is_(None))
    rows = (await session.execute(stmt.order_by(Sip.starts_on))).scalars().all()
    today = firm_time.today(firm)
    held = await pauses(session, firm.id, [r.id for r in rows])
    calendar = (await market_holidays.standing(session, firm)).fund
    out = [_row(r, await session.get(Instrument, r.instrument_id), await session.get(Account, r.account_id), firm, today,
                await session.get(Goal, r.goal_id) if r.goal_id else None, held.get(r.id), calendar)
           for r in rows]
    if sip_mandates.applies(firm):
        for view, r in zip(out, rows):
            behind = await sip_mandates.for_sip(session, r, today)
            view["mandate"] = {"state": behind["state"], "label": behind["label"], "warning": behind["warning"],
                               "reference": behind["row"].reference if behind["row"] else None}
    return {"sips": out, "currency": firm.base_currency, "today": today.isoformat(),
            "calendar": {"chip": calendar.chip(today), "said": calendar.said(today)},
            "active": sum(1 for r in out if r["status"] == "active"),
            "monthly": round(sum(r["amount"] for r in out if r["status"] == "active"), 2)}
