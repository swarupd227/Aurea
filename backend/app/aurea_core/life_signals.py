"""Signals that may be a life event (B-589, the 2035 outlook).

Facts already on file that often mean something happened in a family, put to the household's adviser as a suggestion
that an event may be worth recording:

  - a deposit, or a payment out, at or over the firm's deposit-hold threshold (`money_in.policy`): an inheritance, a
    sale, a move or a separation. With no threshold (India sets none), money is not watched, and the read says so;
  - a person's employer-benefit or grant names a different employer from their earlier one, or a benefit has ended;
  - a beneficiary designated on an account, or one taken off;
  - a member under 18 added to a household after it was opened (one added with the household came with it);
  - a member recorded as having died.

Nothing here records an event, changes a figure or raises a task. A signal is answered when a person records a life event
of a kind it may mean within ANSWER_DAYS of it (`record_life_event`, which raises its own review task), or when the
household's adviser, a paraplanner or a branch leader dismisses it with a reason, added and never edited. No address is
kept after onboarding, so a move cannot be seen: that is listed, not guessed. A client never reads this.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, money_in
from app.aurea_core.billing import _mandate_households
from app.models.cash_movement import CashRequest
from app.models.client_file import LifeEvent, LifeSignalDismissal
from app.models.employer_benefit import EmployerBenefit
from app.models.enums import UserRole
from app.models.equity_comp import EquityGrant
from app.models.graph import Account, AccountBeneficiary, Household, Mandate, Person
from app.models.identity import User
from app.models.money_in import IncomingDeposit
from app.models.tenant import Firm
from app.provenance import ledger

WINDOW_DAYS = 180        # how far back a fact is put as a signal
ANSWER_DAYS = 180        # a life event this near a signal, of a kind it may mean, answers it
CAME_WITH_DAYS = 7       # a member added this soon after the household was opened came with it
MINOR_UNDER = 18
READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS, UserRole.BRANCH_LEADER,
                     UserRole.COMPLIANCE, UserRole.ADMIN})
DISMISSERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.BRANCH_LEADER})
MAY_BE = {
    "large_deposit": ["inheritance", "business_sale"],
    "large_payment": ["relocation", "divorce", "other"],
    "new_employer": ["job_change"],
    "benefit_ended": ["job_change", "retirement"],
    "beneficiary_added": ["marriage", "divorce", "birth", "death_in_family"],
    "beneficiary_removed": ["marriage", "divorce", "death_in_family"],
    "new_dependant": ["birth"],
    "member_died": ["death_in_family"],
}
LABELS = {"large_deposit": "Large deposit", "large_payment": "Large payment out", "new_employer": "New employer",
          "benefit_ended": "Employer benefit ended", "beneficiary_added": "Beneficiary designated",
          "beneficiary_removed": "Beneficiary taken off", "new_dependant": "New dependant", "member_died": "Death on file"}
ADDRESS_NOT_WATCHED = "a move: no address is kept after onboarding, so a change of address cannot be seen"
DECIDES = "nothing: a person records the event with record_life_event, or dismisses the signal with a reason"


class LifeSignalError(Exception):
    """A read or a dismissal that cannot be made, in words a person can act on."""


def _day(moment) -> date | None:
    return moment.date() if moment is not None and hasattr(moment, "date") else moment


def _age(dob: date | None, today: date) -> int | None:
    if dob is None:
        return None
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


async def _signals(session: AsyncSession, firm: Firm, household_ids: set[uuid.UUID], today: date) -> tuple[list[dict], list[str]]:
    since = today - timedelta(days=WINDOW_DAYS)
    rows: list[dict] = []
    not_watched = [ADDRESS_NOT_WATCHED]
    people = {p.id: p for p in (await session.execute(select(Person).where(Person.firm_id == firm.id))).scalars().all()}
    households = {h.id: h for h in (await session.execute(select(Household).where(Household.id.in_(household_ids)))).scalars().all()} if household_ids else {}

    def add(kind: str, key_id, household_id, on: date, evidence: str, person_id=None, amount: float | None = None) -> None:
        if household_id not in household_ids or on is None or on < since or on > today:
            return
        p = people.get(person_id) if person_id else None
        rows.append({"key": f"{kind}:{key_id}", "kind": kind, "label": LABELS[kind], "household_id": str(household_id),
                     "household": households[household_id].name if household_id in households else None,
                     "on": on.isoformat(), "person": p.full_name if p else None, "person_id": str(p.id) if p else None,
                     "evidence": evidence, "amount": amount, "may_be": MAY_BE[kind]})

    # Money: against the firm's own deposit-hold threshold, the same figure that holds a deposit.
    threshold = money_in.policy(firm).get("deposit_hold_threshold")
    mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()
    owners = await _mandate_households(session, firm.id, list(mandates))
    accounts = {a.id: owners.get(a.mandate_id) for a in (await session.execute(select(Account).where(Account.firm_id == firm.id))).scalars().all()}
    if threshold:
        for d in (await session.execute(select(IncomingDeposit).where(IncomingDeposit.firm_id == firm.id))).scalars().all():
            if not d.returned_on and float(d.amount) >= float(threshold):
                add("large_deposit", d.id, accounts.get(d.account_id), d.received_on, f"{d.method} deposit, at or over the deposit-hold threshold",
                    amount=float(d.amount))
        for r in (await session.execute(select(CashRequest).where(CashRequest.firm_id == firm.id, CashRequest.status != "cancelled"))).scalars().all():
            if float(r.amount) >= float(threshold):
                add("large_payment", r.id, accounts.get(r.account_id), r.paid_on or _day(r.created_at),
                    f"{r.kind.replace('_', ' ')} to {r.payee}, {r.status}", amount=float(r.amount))
    else:
        not_watched.append("large deposits and payments: the firm states no deposit-hold threshold")

    # Employer: a person's records naming a different employer from their earlier one, and a benefit that ended.
    benefits = (await session.execute(select(EmployerBenefit).where(EmployerBenefit.firm_id == firm.id))).scalars().all()
    grants = (await session.execute(select(EquityGrant).where(EquityGrant.firm_id == firm.id))).scalars().all()
    by_person: dict[uuid.UUID, list[tuple[date, str, Any]]] = {}
    for b in benefits:
        by_person.setdefault(b.person_id, []).append((_day(b.created_at), b.employer, b))
    for g in grants:
        by_person.setdefault(g.person_id, []).append((g.grant_date, g.employer, g))
    for person_id, items in by_person.items():
        items.sort(key=lambda i: (i[0] or date.min))
        hh = people[person_id].household_id if person_id in people else None
        for before, after in zip(items, items[1:]):
            if (before[1] or "").strip().lower() != (after[1] or "").strip().lower():
                add("new_employer", after[2].id, hh, after[0], f"{before[1]} before, {after[1]} now", person_id=person_id)
    for b in benefits:
        if b.ended_on:
            add("benefit_ended", b.id, people[b.person_id].household_id if b.person_id in people else None, b.ended_on,
                f"{b.employer}: {b.ended_reason or 'ended'}", person_id=b.person_id)

    # Beneficiaries: one designated, or one taken off (a withdrawn row is evidence of the change).
    for ben in (await session.execute(select(AccountBeneficiary).where(AccountBeneficiary.firm_id == firm.id)
                                      .execution_options(include_withdrawn=True))).scalars().all():
        hh = accounts.get(ben.account_id)
        if ben.withdrawn_at is not None:
            add("beneficiary_removed", ben.id, hh, _day(ben.withdrawn_at), f"{ben.beneficiary_name} ({ben.designation_class}) taken off")
        else:
            add("beneficiary_added", ben.id, hh, ben.date_designated or _day(ben.created_at),
                f"{ben.beneficiary_name} ({ben.designation_class}, {float(ben.percentage):g}%)")

    # Members: a minor added after the household was opened, and a death on file.
    for p in people.values():
        if p.household_id not in household_ids:
            continue
        opened = _day(households[p.household_id].created_at) if p.household_id in households else None
        added = _day(p.created_at)
        age = _age(p.date_of_birth, today)
        if age is not None and age < MINOR_UNDER and added and (opened is None or added > opened + timedelta(days=CAME_WITH_DAYS)):
            add("new_dependant", p.id, p.household_id, added, f"aged {age}, added to the household", person_id=p.id)
        if p.deceased_on:
            add("member_died", p.id, p.household_id, p.deceased_on, "recorded as having died", person_id=p.id)
    return rows, not_watched


async def for_households(session: AsyncSession, firm: Firm, household_ids: set[uuid.UUID]) -> dict:
    today = firm_time.today(firm)
    rows, not_watched = await _signals(session, firm, household_ids, today)
    events = (await session.execute(select(LifeEvent).where(LifeEvent.firm_id == firm.id, LifeEvent.household_id.in_(household_ids)))).scalars().all() \
        if household_ids else []
    dismissed = {d.signal_key: d for d in (await session.execute(select(LifeSignalDismissal).where(
        LifeSignalDismissal.firm_id == firm.id, LifeSignalDismissal.household_id.in_(household_ids)))).scalars().all()} if household_ids else {}
    for r in rows:
        on = date.fromisoformat(r["on"])
        match = next((e for e in events if str(e.household_id) == r["household_id"] and e.kind in r["may_be"]
                      and abs((e.happened_on - on).days) <= ANSWER_DAYS), None)
        if (d := dismissed.get(r["key"])) is not None:
            r |= {"status": "dismissed", "answer": {"reason": d.reason, "by": d.dismissed_by, "on": _day(d.created_at).isoformat() if d.created_at else None}}
        elif match is not None:
            r |= {"status": "recorded", "answer": {"kind": match.kind, "happened_on": match.happened_on.isoformat()}}
        else:
            r |= {"status": "open", "answer": None}
    rows = sorted(rows, key=lambda r: r["on"], reverse=True)
    rows = [r for r in rows if r["status"] == "open"] + [r for r in rows if r["status"] != "open"]
    return {"as_of": today.isoformat(), "since": (today - timedelta(days=WINDOW_DAYS)).isoformat(), "currency": firm.base_currency,
            "threshold": money_in.policy(firm).get("deposit_hold_threshold"), "signals": rows, "open": sum(1 for r in rows if r["status"] == "open"), "not_watched": not_watched,
            "basis": f"facts on file in the last {WINDOW_DAYS} days; a life event of a kind a signal may mean, within {ANSWER_DAYS} days of it, answers it",
            "decides": DECIDES}


async def for_reader(session: AsyncSession, firm: Firm, reader: User, household_id: uuid.UUID | None = None) -> dict:
    """One household for any staff reader in the firm; with none, an adviser's own book, everyone else's the firm's."""
    from app.aurea_core import advisers

    role = UserRole(reader.role)
    if role not in READERS:
        raise LifeSignalError("Life-event signals are read by the firm's staff, never by a client.")
    if household_id is not None:
        h = await session.get(Household, household_id)
        if h is None or h.firm_id != firm.id:
            raise LifeSignalError("Household not found.")
        out = await for_households(session, firm, {h.id})
        return out | {"scope": "household", "household": h.name, "household_id": str(h.id)}
    live = {h.id for h in (await session.execute(select(Household).where(Household.firm_id == firm.id, Household.left_on.is_(None)))).scalars().all()}
    if role == UserRole.ADVISER:
        held = await advisers.of_households(session, firm.id)
        live = {hid for hid in live if held.get(hid) == reader.id}
        return await for_households(session, firm, live) | {"scope": "yours"}
    return await for_households(session, firm, live) | {"scope": "firm"}


async def prepare_dismiss(session: AsyncSession, firm: Firm, reader: User, *, household_id: Any, signal_key: Any, reason: Any) -> dict:
    """What dismissing would record. Writes nothing."""
    if UserRole(reader.role) not in DISMISSERS:
        raise LifeSignalError("A signal is dismissed by the household's adviser, a paraplanner or a branch leader.")
    try:
        hid = uuid.UUID(str(household_id))
    except (TypeError, ValueError):
        raise LifeSignalError("Give the household.")
    why = str(reason or "").strip()
    if len(why) < 5:
        raise LifeSignalError("Say why it was not a life event worth recording; it stays on file.")
    view = await for_reader(session, firm, reader, hid)
    signal = next((s for s in view["signals"] if s["key"] == str(signal_key or "").strip()), None)
    if signal is None:
        raise LifeSignalError("That signal is not on this household; read its signals for the key.")
    if signal["status"] != "open":
        raise LifeSignalError(f"That signal is already {signal['status']}.")
    if UserRole(reader.role) == UserRole.ADVISER:
        from app.aurea_core import advisers

        if (await advisers.of_households(session, firm.id)).get(hid) != reader.id:
            raise LifeSignalError("Only the household's own adviser dismisses its signals; a paraplanner or branch leader may too.")
    return {"household_id": hid, "household": view["household"], "signal": signal, "reason": why[:2000]}


async def dismiss(session: AsyncSession, firm: Firm, reader: User, **terms) -> dict:
    p = await prepare_dismiss(session, firm, reader, **terms)
    session.add(LifeSignalDismissal(firm_id=firm.id, household_id=p["household_id"], signal_key=p["signal"]["key"], kind=p["signal"]["kind"],
                                    reason=p["reason"], dismissed_by=reader.full_name, dismissed_by_user=reader.id))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="life_signal_dismissed", actor=reader.email,
                              content={"household_id": str(p["household_id"]), "signal": p["signal"]["key"], "reason": p["reason"]})
    return await for_reader(session, firm, reader, p["household_id"])
