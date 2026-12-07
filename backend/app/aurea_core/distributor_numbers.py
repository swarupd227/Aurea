"""A distributor's numbers: the ARN with its validity, each person's EUIN, and an order's EUIN read against them (B-569).

A mutual fund transaction through a distributor carries the distributor's ARN and the EUIN of the individual who advised it
(`law_figures.in_euin_rule`, assumed). This firm's distribution arm, where it has one, shows only through the group entity compliance
recorded (`distribution_separation`), so an ARN is recorded for a standing group entity that holds it, or for the firm itself only
where it holds a distributor licence. Compliance records each number from its certificate or card: the validity it states, and a
suspension or cancellation with the day it took effect. Added and never edited; a renewal is a new row and the latest stands. A
person is one of the firm's people or, for a group company's employee with no sign-in here, a name. No validity period is worked
out and nothing is checked with AMFI.

An order's recorded EUIN is read against these, on the order's own day:

  matched            the EUIN is a recorded person's, under the order's ARN, within the validity on file
  not valid          after the validity on file ran out, or after a suspension or cancellation, for the person or the ARN
  other ARN          the person's EUIN is recorded under a different ARN from the one on the order
  nobody on record   the order carries an ARN of ours, and no recorded person has that EUIN
  not assessed       neither number is on record here (another distributor's, or not recorded yet), or the order's day is before
                     the validity on file. Not on file does not mean the transaction is wrong.

It is a reading a person looks at: it holds no order, raises no flag on anyone and writes nothing on the transaction. A number due
within 90 days, past its validity, suspended or cancelled is a countdown item and one task for compliance (`india_reminders`).
There is no distributor back office here: no registration, trail reconciliation or trail analytics.
"""
from __future__ import annotations

import re
import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import distribution_separation, firm_time, licences, markets
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.distributor_numbers import DistributorNumber
from app.models.graph import Account, Household, Mandate
from app.models.identity import User
from app.models.india_agreements import MfOrderEuin
from app.models.portfolio import Instrument
from app.models.tenant import Firm
from app.models.trading import Order
from app.provenance import ledger

RECORDERS = frozenset({UserRole.COMPLIANCE})
KINDS = {"arn": "ARN", "euin": "EUIN"}
STATUSES = ("valid", "suspended", "cancelled")
DUE_WITHIN = 90
LABELS = {"valid": "Valid", "due_soon": "Due within 90 days", "expired": "Past validity", "suspended": "Suspended",
          "cancelled": "Cancelled", "not_on_file": "Not on file"}
READINGS = {"matched": "Matches the record", "not_valid": "Not valid on the day", "other_arn": "Recorded under another ARN",
            "nobody": "Nobody on record has this EUIN", "not_assessed": "Not assessed"}
PROBLEMS = ("not_valid", "other_arn", "nobody")
EUIN = re.compile(r"^E\d{6}$")
_ARN = re.compile(r"ARN[\s\-]*(\d{1,12})")
SOURCE = "The certificate's own validity, as compliance recorded it"
SAID = ("What compliance recorded from each certificate or card. Nothing is checked with AMFI, and a number not on file does not mean "
        "none is held. There is no distributor back office here.")


class NumberError(ValueError):
    """This cannot be recorded, with the reason."""


def applies(firm: Firm | None) -> bool:
    market = markets.for_firm(firm) if firm else None
    return market is not None and market.code == "IN"


def distributes(firm: Firm) -> bool:
    return any(l.key == "mutual_fund_distributor" for l in licences.held(firm))


def arn_of(text) -> str | None:
    """The ARN in a piece of text, written one way, so "ARN 12" and "arn-12 (as stated)" are one number."""
    found = _ARN.search(str(text or "").upper())
    return f"ARN-{found.group(1)}" if found else None


def state_of(row: DistributorNumber | None, today: date) -> str:
    if row is None:
        return "not_on_file"
    if row.status != "valid":
        return row.status
    if row.valid_to < today:
        return "expired"
    return "due_soon" if (row.valid_to - today).days <= DUE_WITHIN else "valid"


class Register:
    """The firm's numbers, loaded once."""

    def __init__(self, rows: list[DistributorNumber], group: dict, users: dict) -> None:
        self.rows = rows                     # oldest first
        self.group = group                   # name.lower() -> standing group entity
        self.users = users                   # id -> User
        self.arns: dict[str, list[DistributorNumber]] = {}
        self.euins: dict[str, list[DistributorNumber]] = {}
        for r in rows:
            (self.arns if r.kind == "arn" else self.euins).setdefault(r.number, []).append(r)

    def our_arns(self) -> set[str]:
        return set(self.arns) | {n for n in (arn_of(e.arn) for e in self.group.values() if e.holds_arn) if n}

    def standing_people(self) -> dict:
        """Each person's latest EUIN record."""
        out: dict = {}
        for r in self.rows:
            if r.kind == "euin":
                out[r.user_id or r.holder.lower()] = r
        return out

    def _validity(self, rows: list[DistributorNumber], day: date) -> str | None:
        """"ok", "no" (run out or stopped by that day) or None where the record does not reach back to it."""
        last = rows[-1]
        if last.status != "valid" and last.status_on and day >= last.status_on:
            return "no"
        if any(r.valid_from <= day <= r.valid_to for r in rows):
            return "ok"
        return "no" if day > max(r.valid_to for r in rows) else None

    def read(self, euin: str | None, arn: str | None, on: date | None) -> dict | None:
        """One order's EUIN against the records. None where the order carries no EUIN."""
        if not euin:
            return None
        number = arn_of(arn)
        mine = self.euins.get(euin, [])
        person = mine[-1].holder if mine else None

        def said(state: str, why: str) -> dict:
            return {"state": state, "label": READINGS[state], "person": person, "why": why}

        if not mine:
            if number and number in self.our_arns():
                return said("nobody", f"{number} is on record here and no recorded person has {euin}.")
            return said("not_assessed", "Neither the EUIN nor its ARN is on record here.")
        under = mine[-1].under_arn
        if number and under and number != under:
            return said("other_arn", f"{person}'s EUIN is recorded under {under}; the order carries {number}.")
        if on is None:
            return said("not_assessed", "The order has no day.")
        own = self._validity(mine, on)
        firm_side = self._validity(self.arns[number or under], on) if (number or under) in self.arns else "ok"
        if own == "no":
            return said("not_valid", f"{person}'s EUIN was past its recorded validity, or stopped, on {on.isoformat()}.")
        if firm_side == "no":
            return said("not_valid", f"{number or under} was past its recorded validity, or stopped, on {on.isoformat()}.")
        if own is None:
            return said("not_assessed", f"The validity on file for {person} does not reach back to {on.isoformat()}.")
        return said("matched", f"{euin} is {person}'s.")


async def register(session: AsyncSession, firm: Firm) -> Register:
    rows = list((await session.execute(select(DistributorNumber).where(DistributorNumber.firm_id == firm.id)
                                       .order_by(DistributorNumber.valid_from, DistributorNumber.created_at, DistributorNumber.id))).scalars().all())
    group = await distribution_separation.entities(session, firm.id)
    users = {u.id: u for u in (await session.execute(select(User).where(User.firm_id == firm.id))).scalars().all()}
    return Register(rows, group, users)


def _view(row: DistributorNumber | None, today: date) -> dict:
    state = state_of(row, today)
    return {"number": row.number if row else None, "state": state, "state_label": LABELS[state],
            "valid_from": row.valid_from.isoformat() if row else None, "valid_to": row.valid_to.isoformat() if row else None,
            "days": (row.valid_to - today).days if row else None,
            "status_on": row.status_on.isoformat() if row and row.status_on else None,
            "document": row.document if row else None, "recorded_by": row.recorded_by if row else None}


def _arn_rows(reg: Register, firm: Firm, today: date) -> list[dict]:
    """The firm (where it distributes) and each group company that holds an ARN, and any number on file for a company no longer there."""
    out, seen = [], set()
    if distributes(firm):
        own = [r for r in reg.rows if r.kind == "arn" and r.holder_is_firm]
        out.append({"holder": firm.name, "holder_kind": "firm", **_view(own[-1] if own else None, today)})
        seen |= {r.number for r in own}
    for e in sorted(reg.group.values(), key=lambda e: e.name):
        if not e.holds_arn:
            continue
        number = arn_of(e.arn)
        rows = reg.arns.get(number, []) if number else []
        view = _view(rows[-1] if rows else None, today)
        out.append({"holder": e.name, "holder_kind": "group", **view, "number": view["number"] or number or e.arn})
        if number:
            seen.add(number)
    return out


def _person_rows(reg: Register, firm: Firm, today: date) -> list[dict]:
    out, have = [], set()
    for key, row in reg.standing_people().items():
        user = reg.users.get(row.user_id) if row.user_id else None
        if user is not None and not user.is_active:
            continue
        have.add(row.user_id)
        out.append({"person": user.full_name if user else row.holder, "user_id": str(row.user_id) if row.user_id else None,
                    "arn": row.under_arn, **_view(row, today)})
    if distributes(firm):          # only a firm that distributes is known to need one for its advisers
        for u in reg.users.values():
            if u.is_active and u.role == UserRole.ADVISER and u.id not in have:
                out.append({"person": u.full_name, "user_id": str(u.id), "arn": None, **_view(None, today)})
    return sorted(out, key=lambda p: p["person"])


async def _orders(session: AsyncSession, firm: Firm, reg: Register) -> list[dict]:
    """Every transacted order whose standing record carries an EUIN, with its reading, problems first."""
    from app.aurea_core import india_agreements, wash_sale

    latest: dict = {}
    for r in (await session.execute(select(MfOrderEuin).where(MfOrderEuin.firm_id == firm.id)
                                    .order_by(MfOrderEuin.created_at, MfOrderEuin.id))).scalars().all():
        latest[r.order_id] = r
    out = []
    for order_id, rec in latest.items():
        o = await session.get(Order, order_id)
        if not rec.euin or o is None or str(o.status) not in india_agreements.TRANSACTED:
            continue
        inst = await session.get(Instrument, o.instrument_id)
        mandate = await session.get(Mandate, o.mandate_id) if o.mandate_id else None
        if mandate is None:
            account = await session.get(Account, o.account_id)
            mandate = await session.get(Mandate, account.mandate_id) if account and account.mandate_id else None
        home = await wash_sale.household_of(session, mandate) if mandate else None
        household = await session.get(Household, home) if home else None
        day = firm_time.today(firm, o.created_at) if o.created_at else None
        out.append({"order_id": str(o.id), "household": household.name if household else None, "household_id": str(home) if home else None,
                    "symbol": inst.symbol if inst else None, "on": day.isoformat() if day else None, "euin": rec.euin, "arn": rec.arn,
                    "reading": reg.read(rec.euin, rec.arn, day)})
    return sorted(out, key=lambda o: (o["reading"]["state"] not in PROBLEMS, o["on"] or "", o["symbol"] or ""))


async def overview(session: AsyncSession, firm: Firm) -> dict:
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "arns": [], "people": [], "orders": []}
    reg = await register(session, firm)
    arns, people = _arn_rows(reg, firm, today), _person_rows(reg, firm, today)
    orders = await _orders(session, firm, reg)
    every = arns + people
    return {"applies": True, "as_of": today.isoformat(), "arns": arns, "people": people, "orders": orders,
            "counts": {**{s: sum(1 for x in every if x["state"] == s) for s in LABELS},
                       "order_problems": sum(1 for o in orders if o["reading"]["state"] in PROBLEMS)},
            "said": SAID}


def _day(value, label: str) -> date:
    if value in (None, ""):
        raise NumberError(f"Give the {label} as the document shows it, YYYY-MM-DD.")
    try:
        return value if isinstance(value, date) else date.fromisoformat(str(value))
    except ValueError:
        raise NumberError(f"Give the {label} as YYYY-MM-DD.")


async def prepare(session: AsyncSession, firm: Firm, role, *, kind: str | None = None, number: str | None = None, holder: str | None = None,
                  user_id=None, arn: str | None = None, valid_from=None, valid_to=None, status: str | None = None, status_on=None,
                  document: str | None = None) -> dict:
    if not applies(firm):
        raise NumberError("A distributor's numbers are recorded for an Indian firm.")
    if role not in RECORDERS:
        raise NumberError("Compliance records a distributor's numbers, from the certificate or card.")
    k = (kind or "").strip().lower()
    if k not in KINDS:
        raise NumberError("The number is an arn or a euin.")
    reg = await register(session, firm)
    today = firm_time.today(firm)
    named = " ".join(str(holder or "").split())
    user, is_firm, under = None, False, None
    if k == "arn":
        code = arn_of(number)
        if not code:
            raise NumberError("An ARN is written ARN and its digits (assumed form).")
        if not named or named.lower() in ("firm", "the firm", firm.name.lower()):
            if not distributes(firm):
                raise NumberError("This firm holds no mutual fund distributor licence on file: name the group company that holds the ARN.")
            is_firm, named = True, firm.name
        else:
            entity = reg.group.get(named.lower())
            if entity is None or not entity.holds_arn or arn_of(entity.arn) != code:
                raise NumberError(f"{named} is not on file as a group company holding {code}: record the group entity with that ARN first.")
            named = entity.name
        rows = reg.arns.get(code, [])
        if rows and rows[-1].holder.lower() != named.lower():
            raise NumberError(f"{code} is on file for {rows[-1].holder}.")
        before = rows[-1] if rows else None
    else:
        code = "".join(str(number or "").split()).upper()
        if not EUIN.match(code):
            raise NumberError("An EUIN is written E and six digits (assumed form).")
        under = arn_of(arn)
        if not under or under not in reg.our_arns():
            raise NumberError("Give the ARN this EUIN sits under, as recorded for the firm or a group company: record that ARN first.")
        if user_id not in (None, ""):
            try:
                uid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
            except ValueError:
                raise NumberError("Give the person from the firm's people.")
            user = reg.users.get(uid)
            if user is None or not user.is_active or user.role == UserRole.CLIENT:
                raise NumberError("That is not an active person at this firm.")
            named = user.full_name
        elif len(named) < 3 or len(named) > 200:
            raise NumberError("Give the person: one of the firm's people, or the employee's name as the card shows it.")
        key = user.id if user else named.lower()
        held = reg.standing_people()
        for other, row in held.items():
            if other != key and row.number == code:
                raise NumberError(f"{code} is on file for {row.holder}.")
        before = held.get(key)
    begins, ends = _day(valid_from, "day it is valid from"), _day(valid_to, "day it is valid to")
    if begins > today:
        raise NumberError("The validity cannot start ahead.")
    if ends <= begins:
        raise NumberError("It is valid to a day after the one it starts.")
    st = (status or "valid").strip().lower()
    if st not in STATUSES:
        raise NumberError(f"The status is one of {', '.join(STATUSES)}, as reported.")
    stopped = None
    if st != "valid":
        stopped = _day(status_on, f"day the number was {st}")
        if stopped > today or stopped < begins:
            raise NumberError(f"The day it was {st} falls between the start of the validity and today.")
    said = " ".join(str(document or "").split())
    if len(said) < 5 or len(said) > 300:
        raise NumberError("Say where the certificate or card is filed, in 300 characters or fewer.")
    if before is not None and begins < before.valid_from:
        raise NumberError(f"A record valid from {before.valid_from.isoformat()} is already on file: a later one stands over an earlier one.")
    if before is not None and (before.number, before.valid_from, before.valid_to, before.status, before.status_on, before.under_arn) == \
            (code, begins, ends, st, stopped, under):
        raise NumberError("That is already on file as recorded.")
    row = DistributorNumber(firm_id=firm.id, kind=k, number=code, holder=named, holder_is_firm=is_firm, user_id=user.id if user else None,
                            under_arn=under, valid_from=begins, valid_to=ends, status=st, status_on=stopped, document=said)
    return {"row": row, "before": before, "state_after": state_of(row, today)}


async def record(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    row = (await prepare(session, firm, role, **terms))["row"]
    row.recorded_by, row.created_at = by, utcnow()
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="distributor_number_recorded", actor=by, content={
        "kind": row.kind, "number": row.number, "holder": row.holder, "under_arn": row.under_arn, "valid_from": row.valid_from.isoformat(),
        "valid_to": row.valid_to.isoformat(), "status": row.status, "document": row.document})
    return await overview(session, firm)


async def deadline_items(session: AsyncSession, firm: Firm) -> list[dict]:
    """Each standing number due within 90 days, past its validity, suspended or cancelled. One no longer held by anyone here (a company
    that left the group, a person who left the firm) is not raised."""
    if not applies(firm):
        return []
    today = firm_time.today(firm)
    reg = await register(session, firm)
    held = [(f"ARN {a['number']} of {a['holder']}", a) for a in _arn_rows(reg, firm, today)]
    held += [(f"EUIN {p['number']} of {p['person']}", p) for p in _person_rows(reg, firm, today)]
    out = []
    for name, v in held:
        state = v["state"]
        if state in ("valid", "not_on_file"):
            continue
        stopped = state in ("suspended", "cancelled")
        due = date.fromisoformat(v["status_on"] if stopped else v["valid_to"])
        verb = f"{state} on" if stopped else "valid to"
        out.append({"label": f"{name}: {verb} {due.isoformat()}", "due": due, "source": SOURCE,
                    "state": "due_soon" if state == "due_soon" else "overdue"})
    return out
