"""Private market commitments and their pacing (B-590, the 2035 outlook).

A commitment is what its subscription document says: the fund, the amount, the currency, who holds it. What has been
called, funded and distributed, and what it is worth, are the notices and statements recorded as events on it. From those
alone, per commitment:

  - called is every call noticed; unfunded is the commitment less what has been called. Recallable distributions are not
    modelled, and a call above the unfunded commitment is refused, so the document is checked rather than the figure
    stretched;
  - a call is open until a person records it funded, from the confirmation;
  - value is the latest NAV statement with its date; with none, value is not assessed, never estimated. Distributions and
    NAV over called give the multiple, only when a NAV is on file;
  - future calls by year come only from the manager's own expected calls, recorded from its document, and never exceed
    what is unfunded. What no schedule covers reads "callable, no schedule stated": nothing is spread by an assumed curve.

The cash this year's calls need (open calls due this year or already overdue, and this year's expected calls) is laid out
against the household's liquid assets (`balance_sheet`) less the cash already held back from purchases (`cash_movement`).
A shortfall is shown, not solved: what to sell is a person's decision. A commitment in another currency is listed and left
out of every sum. Commitments sit beside net worth and are not added to it, because a fund may already be on file as a
held-away holding or an asset. A transfer's capital calls stay on its transfer file (`transfer_file`), because a case names
no household. Nothing here moves money, places an order or changes a mandate, and a client does not read it.
"""
from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.aurea_core.billing import _mandate_households
from app.models.enums import UserRole
from app.models.graph import Household, Mandate, Person
from app.models.private_markets import EVENT_KINDS, PrivateCommitment, PrivateFundEvent
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS})
READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS, UserRole.BRANCH_LEADER,
                     UserRole.COMPLIANCE, UserRole.ADMIN, UserRole.PORTFOLIO_TEAM})
NOT_MODELLED = ["recallable distributions", "fees and expenses called outside a notice", "a fund's own pacing beyond what its manager stated",
                "a transfer's capital calls, which stay on its transfer file"]
DECIDES = "nothing: it lays out what is on file; what to sell or set aside is a person's decision"


class PrivateMarketsError(Exception):
    """A read or a record that cannot be made, in words a person can act on."""


def _num(value, label: str, *, zero: bool = False) -> float:
    try:
        n = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        raise PrivateMarketsError(f"Give {label} as a number.")
    if n < 0 or (n == 0 and not zero):
        raise PrivateMarketsError(f"Give {label} above zero.")
    return round(n, 2)


def _day(value, label: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except (TypeError, ValueError):
        raise PrivateMarketsError(f"Give {label} as YYYY-MM-DD.")


def _doc(value) -> str:
    doc = str(value or "").strip()
    if len(doc) < 3:
        raise PrivateMarketsError("Name the document it was read from: a subscription agreement, a notice or a statement.")
    return doc[:300]


def state(c: PrivateCommitment, events: list[PrivateFundEvent], today: date) -> dict:
    """One commitment worked out from its events. Pure."""
    calls = [e for e in events if e.kind == "call"]
    funded = {str((e.detail or {}).get("call_id")): e for e in events if e.kind == "call_funded"}
    called = round(sum(float(e.amount or 0) for e in calls), 2)
    distributed = round(sum(float(e.amount or 0) for e in events if e.kind == "distribution"), 2)
    unfunded = round(max(float(c.committed) - called, 0.0), 2)
    navs = sorted((e for e in events if e.kind == "nav"), key=lambda e: e.on)
    nav = navs[-1] if navs else None
    schedules = sorted((e for e in events if e.kind == "expected_calls"), key=lambda e: (e.on, e.created_at or 0))
    schedule = schedules[-1] if schedules else None
    open_calls = [{"id": str(e.id), "amount": float(e.amount or 0), "due_on": e.due_on.isoformat() if e.due_on else None, "notice": e.source_document,
                   "overdue": bool(e.due_on and e.due_on < today)} for e in calls if str(e.id) not in funded]
    expected, left = {}, unfunded
    for year, amount in sorted(((int(y), float(a)) for y, a in ((schedule.detail or {}).get("by_year") or {}).items()) if schedule else []):
        if year < today.year or left <= 0:
            continue
        take = round(min(amount, left), 2)
        expected[year], left = take, round(left - take, 2)
    return {"id": str(c.id), "fund": c.fund, "manager": c.manager, "vintage": c.vintage, "currency": c.currency,
            "committed": float(c.committed), "called": called, "distributed": distributed, "unfunded": unfunded,
            "called_share": round(called / float(c.committed), 3) if float(c.committed) else None,
            "nav": {"amount": float(nav.amount), "as_of": nav.on.isoformat(), "statement": nav.source_document} if nav else None,
            "value_basis": "the latest NAV statement" if nav else "not assessed: no NAV statement on file",
            "multiple": round((distributed + float(nav.amount)) / called, 2) if nav and called else None,
            "open_calls": open_calls,
            "expected_calls": {"by_year": {str(y): a for y, a in expected.items()}, "stated_on": schedule.on.isoformat(), "document": schedule.source_document}
            if schedule else None,
            "unscheduled": left, "investment_period_ends": c.investment_period_ends.isoformat() if c.investment_period_ends else None,
            "signed_on": c.signed_on.isoformat(), "document": c.source_document,
            "events": [{"id": str(e.id), "kind": e.kind, "on": e.on.isoformat(), "amount": float(e.amount) if e.amount is not None else None,
                        "due_on": e.due_on.isoformat() if e.due_on else None, "document": e.source_document}
                       for e in sorted(events, key=lambda e: e.on, reverse=True)]}


def pacing(rows: list[dict], today: date) -> dict:
    """Cash the counted commitments' calls need by year: open calls by due year (overdue in this one) and expected calls."""
    years: dict[int, float] = {}
    for r in rows:
        for call in r["open_calls"]:
            y = max(date.fromisoformat(call["due_on"]).year, today.year) if call["due_on"] else today.year
            years[y] = years.get(y, 0.0) + call["amount"]
        for y, a in ((r["expected_calls"] or {}).get("by_year") or {}).items():
            years[int(y)] = years.get(int(y), 0.0) + a
    return {"by_year": [{"year": y, "need": round(v, 2)} for y, v in sorted(years.items())],
            "unscheduled": round(sum(r["unscheduled"] for r in rows), 2),
            "this_year": round(years.get(today.year, 0.0), 2)}


async def _liquidity(session: AsyncSession, firm: Firm, household_id: uuid.UUID) -> dict:
    from app.aurea_core import balance_sheet, cash_movement

    sheet = await balance_sheet.for_household(session, household_id, firm_id=firm.id)
    mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()
    owners = await _mandate_households(session, firm.id, list(mandates))
    held = 0.0
    for m in mandates:
        if owners.get(m.id) == household_id:
            held += (await cash_movement.held_back(session, firm, m))["total"]
    liquid = float(sheet["liquid"]) if sheet else 0.0
    return {"liquid": round(liquid, 2), "held_back": round(held, 2), "available": round(liquid - held, 2),
            "basis": "liquid assets on the balance sheet, less cash held back from purchases"}


async def for_household(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict | None:
    firm = await session.get(Firm, firm_id)
    h = await session.get(Household, household_id)
    if h is None or h.firm_id != firm_id or firm is None:
        return None
    today = firm_time.today(firm)
    commitments = (await session.execute(select(PrivateCommitment).where(PrivateCommitment.firm_id == firm_id, PrivateCommitment.household_id == household_id)
                                         .order_by(PrivateCommitment.signed_on))).scalars().all()
    events = (await session.execute(select(PrivateFundEvent).where(PrivateFundEvent.commitment_id.in_([c.id for c in commitments])))).scalars().all() if commitments else []
    by: dict = {}
    for e in events:
        by.setdefault(e.commitment_id, []).append(e)
    names = {p.id: p.full_name for p in (await session.execute(select(Person).where(Person.household_id == household_id))).scalars().all()}
    rows = []
    for c in commitments:
        r = state(c, by.get(c.id, []), today) | {"holder": names.get(c.person_id), "ended_on": c.ended_on.isoformat() if c.ended_on else None}
        r["counted"] = c.ended_on is None and c.currency == firm.base_currency
        r["why_not_counted"] = None if r["counted"] else ("ended" if c.ended_on else f"in {c.currency}, not the firm's {firm.base_currency}")
        rows.append(r)
    counted = [r for r in rows if r["counted"]]
    pace = pacing(counted, today)
    cash = await _liquidity(session, firm, household_id)
    totals = {k: round(sum(r[k] for r in counted), 2) for k in ("committed", "called", "distributed", "unfunded")}
    totals["nav"] = round(sum(r["nav"]["amount"] for r in counted if r["nav"]), 2)
    totals["not_valued"] = sum(1 for r in counted if r["nav"] is None)
    return {"household_id": str(household_id), "household": h.name, "as_of": today.isoformat(), "currency": firm.base_currency,
            "commitments": rows, "totals": totals, "pacing": pace, "liquidity": cash,
            "this_year": {"need": pace["this_year"], "available": cash["available"], "short_by": round(max(pace["this_year"] - cash["available"], 0.0), 2),
                          "covered": cash["available"] >= pace["this_year"]},
            "not_modelled": NOT_MODELLED, "decides": DECIDES,
            "net_worth": "sits beside net worth and is not added to it"}


def _may(role: Any, allowed: frozenset, words: str) -> None:
    try:
        if UserRole(role) not in allowed:
            raise PrivateMarketsError(words)
    except ValueError:
        raise PrivateMarketsError(words)


async def prepare_commitment(session: AsyncSession, firm: Firm, *, role: Any, household_id: Any, fund: Any, committed: Any, signed_on: Any,
                             source_document: Any, currency: Any = None, manager: Any = None, vintage: Any = None, person_id: Any = None,
                             investment_period_ends: Any = None) -> dict:
    _may(role, RECORDERS, "A commitment is recorded by an adviser, a paraplanner or operations, from the subscription document.")
    try:
        hid = uuid.UUID(str(household_id))
    except (TypeError, ValueError):
        raise PrivateMarketsError("Give the household.")
    h = await session.get(Household, hid)
    if h is None or h.firm_id != firm.id:
        raise PrivateMarketsError("Household not found.")
    name = str(fund or "").strip()
    if len(name) < 2:
        raise PrivateMarketsError("Give the fund's name as the subscription document gives it.")
    signed = _day(signed_on, "the date it was signed")
    if signed > firm_time.today(firm):
        raise PrivateMarketsError("A commitment is recorded once it has been signed.")
    ccy = str(currency or firm.base_currency or "").strip().upper()
    if len(ccy) != 3:
        raise PrivateMarketsError("Give the currency as its three-letter code.")
    person = None
    if person_id:
        person = await session.get(Person, uuid.UUID(str(person_id)))
        if person is None or person.household_id != hid:
            raise PrivateMarketsError("That person is not in this household.")
    year = None
    if vintage not in (None, ""):
        try:
            year = int(str(vintage).strip())
        except ValueError:
            raise PrivateMarketsError("Give the vintage as a year.")
    ends = _day(investment_period_ends, "the end of the investment period") if investment_period_ends else None
    return {"household": h, "person": person, "fund": name[:200], "manager": (str(manager).strip()[:200] or None) if manager else None, "vintage": year,
            "committed": _num(committed, "the amount committed"), "currency": ccy, "signed_on": signed, "investment_period_ends": ends,
            "document": _doc(source_document)}


async def record_commitment(session: AsyncSession, firm: Firm, *, role: Any, recorded_by: str, **terms) -> dict:
    p = await prepare_commitment(session, firm, role=role, **terms)
    row = PrivateCommitment(firm_id=firm.id, household_id=p["household"].id, person_id=p["person"].id if p["person"] else None, fund=p["fund"],
                            manager=p["manager"], vintage=p["vintage"], committed=p["committed"], currency=p["currency"], signed_on=p["signed_on"],
                            investment_period_ends=p["investment_period_ends"], source_document=p["document"], recorded_by=recorded_by)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="private_commitment_recorded", actor=recorded_by,
                              content={"commitment_id": str(row.id), "household_id": str(row.household_id), "fund": row.fund,
                                       "committed": float(row.committed), "currency": row.currency, "document": row.source_document})
    return await for_household(session, row.household_id, firm_id=firm.id)


async def prepare_event(session: AsyncSession, firm: Firm, *, role: Any, commitment_id: Any, kind: Any, on: Any, source_document: Any,
                        amount: Any = None, due_on: Any = None, call_id: Any = None, by_year: Any = None, note: Any = None) -> dict:
    _may(role, RECORDERS, "A call, distribution or statement is recorded by an adviser, a paraplanner or operations, from its document.")
    try:
        c = await session.get(PrivateCommitment, uuid.UUID(str(commitment_id)))
    except (TypeError, ValueError):
        c = None
    if c is None or c.firm_id != firm.id:
        raise PrivateMarketsError("Commitment not found.")
    if c.ended_on:
        raise PrivateMarketsError("That commitment has ended; nothing more is recorded on it.")
    if kind not in EVENT_KINDS:
        raise PrivateMarketsError(f"The event is one of {', '.join(EVENT_KINDS)}.")
    today = firm_time.today(firm)
    day = _day(on, "the document's date")
    if day > today:
        raise PrivateMarketsError("A notice or statement is recorded once it has been received.")
    events = (await session.execute(select(PrivateFundEvent).where(PrivateFundEvent.commitment_id == c.id))).scalars().all()
    now = state(c, list(events), today)
    out: dict = {"commitment": c, "kind": kind, "on": day, "document": _doc(source_document), "amount": None, "due_on": None, "detail": {},
                 "note": (str(note).strip()[:2000] or None) if note else None, "fund": c.fund, "currency": c.currency}
    if kind == "call":
        out["amount"] = _num(amount, "the amount called")
        if out["amount"] > now["unfunded"]:
            raise PrivateMarketsError(f"The call is more than the {now['unfunded']:,.2f} still unfunded; check the notice. Recallable distributions are not modelled.")
        out["due_on"] = _day(due_on, "the date it is due")
    elif kind == "call_funded":
        match = next((x for x in now["open_calls"] if x["id"] == str(call_id or "").strip()), None)
        if match is None:
            raise PrivateMarketsError("Name an open call on this commitment; read the commitment for its calls.")
        out["detail"] = {"call_id": match["id"]}
        out["amount"] = match["amount"]
    elif kind == "distribution":
        out["amount"] = _num(amount, "the amount distributed")
    elif kind == "nav":
        out["amount"] = _num(amount, "the NAV", zero=True)
    else:
        raw = by_year
        if isinstance(raw, str):          # the conversation hands an object over as JSON text
            import json

            try:
                raw = json.loads(raw)
            except ValueError:
                raw = {}
        raw = raw if isinstance(raw, dict) else {}
        if not raw:
            raise PrivateMarketsError('Give the manager\'s expected calls by year, for example {"2027": 250000, "2028": 150000}.')
        years = {}
        for y, a in raw.items():
            try:
                year = int(str(y).strip())
            except ValueError:
                raise PrivateMarketsError("Each expected call is a year and an amount.")
            if year < today.year:
                raise PrivateMarketsError("Expected calls are for this year or later.")
            years[str(year)] = _num(a, f"the call expected in {year}")
        if sum(years.values()) > now["unfunded"]:
            raise PrivateMarketsError(f"The expected calls add to more than the {now['unfunded']:,.2f} still unfunded; check the document.")
        out["detail"] = {"by_year": years}
    return out


async def record_event(session: AsyncSession, firm: Firm, *, role: Any, recorded_by: str, **terms) -> dict:
    p = await prepare_event(session, firm, role=role, **terms)
    c = p["commitment"]
    row = PrivateFundEvent(firm_id=firm.id, commitment_id=c.id, kind=p["kind"], on=p["on"], amount=p["amount"], due_on=p["due_on"], detail=p["detail"],
                           source_document=p["document"], note=p["note"], recorded_by=recorded_by)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="private_fund_event_recorded", actor=recorded_by,
                              content={"commitment_id": str(c.id), "kind": row.kind, "on": row.on.isoformat(), "amount": float(row.amount) if row.amount is not None else None,
                                       "document": row.source_document})
    return await for_household(session, c.household_id, firm_id=firm.id)


def check_reader(role: Any) -> None:
    _may(role, READERS, "Private market commitments are read by the firm's staff; a client's adviser shares them.")
