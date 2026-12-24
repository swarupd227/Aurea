"""XIRR and TWRR, both labelled (B-507, L200-5 India sections 2, 6, 8 and 9).

Two truthful numbers over the same window, each saying what it is. **XIRR** is the money-weighted return: every dated
amount (the opening value, each purchase, SIP instalment, sale and transfer, income, and the closing value) priced by one
rate. **TWRR** is the time-weighted return the engine links month by month (`performance.py`), so it does not move with
the timing of money. Both are a year's rate over a window of a year or more; under a year neither is annualised, and the
money-weighted figure is then called an absolute return. The gap between them is shown in points beside the money that
moved: it is the timing of that money meeting the path of the holdings, not an error.

  - **Each held scheme** (an instrument with an AMFI code) is read on its own: the scheme's CAGR, or absolute return under
    a year, from `price_history.read_series` (real prices and standing files, never a synthetic one) over the days the
    household has held it without a break, beside the household's own money-weighted return in it over the same days.
  - **A goal** has a figure only where the standing allocation policy names managed accounts for it (a share of an account
    is read pro rata), or a share of the household's wealth is recorded on the goal (the household's rate, on that share of
    its money). Anything else is not assessed. A SIP naming a goal is not enough: the units it bought are not told apart.
  - **No figure on a part history.** An XIRR is not assessed where a holding in it has no price history, was left out of
    a month, or moved by a ledger line that is not read as money; a scheme's figure where its history does not reach the
    day, or the ledger does not show how its units were acquired.
  - **The firm's return policy** (`return_policy`, recorded with a reason by compliance or research, added and never
    edited) suppresses a household's or goal's return on a window shorter than its months or a value under its minimum.
    With none recorded nothing is suppressed, and no threshold is ever assumed.

Securities only and gross of fees, as the engine is; net of fees is beside it in `net_returns.py` (B-508). Nothing here writes anything but the policy. Staff read it; a client
sees a return only in a published pack (B-512), so there is no client tool.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, markets, performance, price_history, scheme_facts
from app.core.db import utcnow
from app.core.decision_rights import STAFF
from app.models.enums import UserRole
from app.models.graph import Account, Goal
from app.models.portfolio import Instrument, Transaction
from app.models.return_policy import ReturnPolicy
from app.models.sip import Sip
from app.models.tenant import Firm
from app.provenance import ledger

ASSESSED, NOT_ASSESSED, SUPPRESSED = "assessed", "not_assessed", "suppressed"
YEAR_DAYS = 365
STALE_DAYS = 45
NAV_REACH_DAYS = 7          # a NAV a few days before the day stands for it (weekends and holidays)
MAX_MONTHS = 120

RECORDERS = frozenset(str(r) for r in (UserRole.COMPLIANCE, UserRole.RESEARCH_CIO))
READERS = frozenset(str(r) for r in STAFF if r != UserRole.SUPERADMIN)
REFUSED_ROLE = "The return policy is recorded by compliance or research."

# The firm's written conventions, shown beside the figures.
CONVENTIONS = [
    "XIRR: one rate over every dated amount: opening value, purchases, SIP instalments, sales, transfers, income, closing value",
    "TWRR: months linked, money moved inside a month weighted by the days it had",
    "A year or more: a year's rate. Under a year: not annualised",
    "Scheme: CAGR, or absolute return under a year, point to point on real NAVs",
    "Securities only; cash and money held elsewhere are not counted. Gross of fees unless it says net of fees",
]


class ReturnPolicyError(ValueError):
    """A refusal fit to show the person."""


# -- Pure measures -------------------------------------------------------------------------------------------------------

def annualises(days: int) -> bool:
    return days >= YEAR_DAYS


def months_in(days: int) -> int:
    """Whole months in a window of this many days (a month-end to month-end span a few days short still counts)."""
    return int((max(days, 0) + 3) // 30.4375)


def money_weighted(flows: list[tuple[date, float]], days: int) -> float | None:
    """The money-weighted return of dated amounts (money in negative, money out and the closing value positive) over a
    window of `days`: a year's rate from a year up, else the return for the window itself. None where no one rate prices
    them."""
    if days <= 0:
        return None
    rate = performance._irr(sorted(flows, key=lambda f: f[0]), basis=float(YEAR_DAYS if annualises(days) else days))
    return None if rate is None else round(rate, 6)


# A chained return at or below -100% cannot happen when the prices agree with the money that moved: a month whose
# prices are far from what its trades paid (a wrong or invented price) can produce one. It is not a figure (B-630).
BELOW_TOTAL_LOSS = "the return chains to a loss of all of it or more: a price disagrees with what the trades paid"


def over_window(total: float, days: int) -> float | None:
    """A return for the whole window as it is shown: a year's rate from a year up, else as it is. None where the window
    chains to a total loss or worse, which no price agreeing with its trades gives (`BELOW_TOTAL_LOSS`)."""
    if 1.0 + total <= 0:
        return None
    return round((1.0 + total) ** (YEAR_DAYS / days) - 1.0, 6) if annualises(days) else round(total, 6)


def window_figure(label: str, total: float | None, days: int, *, suppressed: list[str] | None = None) -> dict:
    """A whole-window return as a figure, or why there is none."""
    if total is None:
        return figure(label, None, suppressed=suppressed)
    value = over_window(total, days)
    return figure(label, value, None if value is not None else [BELOW_TOTAL_LOSS], suppressed=suppressed)


def labels(days: int | None) -> tuple[str, str, str]:
    """What the money-weighted, time-weighted and scheme figures are called over a window of this many days."""
    if days is not None and annualises(days):
        return "XIRR, a year", "TWRR, a year", "CAGR, a year"
    return "Absolute return, money-weighted (not annualised)", "TWRR (not annualised)", "Absolute return"


def figure(label: str, value: float | None = None, reasons: list[str] | None = None, *, suppressed: list[str] | None = None) -> dict:
    """One labelled number, or why there is none."""
    if suppressed:
        return {"label": label, "status": SUPPRESSED, "value": None, "reasons": suppressed}
    if value is None or reasons:
        return {"label": label, "status": NOT_ASSESSED, "value": None, "reasons": reasons or ["not measured"]}
    return {"label": label, "status": ASSESSED, "value": value, "reasons": []}


def gap(money: dict, other: dict) -> float | None:
    """The money-weighted figure less the one beside it, as a fraction; only where both stand."""
    return round(money["value"] - other["value"], 6) if money["status"] == other["status"] == ASSESSED else None


def money_moved(flows: list[dict]) -> dict:
    """The dated amounts in sums: what the gap between the two returns is made of."""
    amounts = [(f["kind"], f["amount"]) for f in flows]
    opening = -sum(a for k, a in amounts if k == "opening")
    money_in = -sum(a for k, a in amounts if k == "trade" and a < 0)
    return {"opening_value": round(opening, 2), "money_in": round(money_in, 2),
            "money_out": round(sum(a for k, a in amounts if k == "trade" and a > 0), 2),
            "income": round(sum(a for k, a in amounts if k == "income"), 2),
            "closing_value": round(sum(a for k, a in amounts if k == "closing"), 2),
            "purchases": sum(1 for k, a in amounts if k == "trade" and a < 0),
            "sales": sum(1 for k, a in amounts if k == "trade" and a > 0),
            # How much of the money measured arrived after the window began: the more, the further the two returns can part.
            "added_share": round(money_in / (opening + money_in), 4) if opening + money_in > 0 else None}


# -- The firm's return policy -------------------------------------------------------------------------------------------

async def _history(session: AsyncSession, firm_id: uuid.UUID) -> list[ReturnPolicy]:
    return list((await session.execute(select(ReturnPolicy).where(ReturnPolicy.firm_id == firm_id)
                                       .order_by(ReturnPolicy.created_at.desc(), ReturnPolicy.id))).scalars().all())


async def standing(session: AsyncSession, *, firm_id: uuid.UUID) -> ReturnPolicy | None:
    rows = await _history(session, firm_id)
    return rows[0] if rows else None


def _said(row: ReturnPolicy, firm: Firm) -> dict:
    return {"min_months": row.min_months, "min_value": float(row.min_value) if row.min_value is not None else None,
            "currency": row.currency, "reason": row.reason, "recorded_by": row.recorded_by,
            "recorded_by_role": row.recorded_by_role,
            "recorded_on": firm_time.today(firm, row.created_at).isoformat() if row.created_at else None}


def summary(min_months, min_value, currency: str, firm: Firm) -> str:
    parts = []
    if min_months:
        parts.append(f"shown from {min_months} month(s)")
    if min_value:
        parts.append(f"shown from {markets.money_for(firm)(float(min_value))}")
    return ", ".join(parts) or "nothing suppressed"


async def policy_view(session: AsyncSession, *, firm_id: uuid.UUID) -> dict:
    firm = await session.get(Firm, firm_id)
    rows = await _history(session, firm_id)
    stands = _said(rows[0], firm) if rows else None
    return {"policy": stands, "summary": summary(stands["min_months"], stands["min_value"], stands["currency"], firm) if stands
            else "none recorded: nothing is suppressed",
            "history": [_said(r, firm) for r in rows[:12]], "conventions": CONVENTIONS}


def suppression(policy: ReturnPolicy | None, firm: Firm, *, days: int, value: float | None, currencies: list[str] | None) -> list[str]:
    """Why the firm's policy does not show a return over this window on this value; empty where it does."""
    if policy is None:
        return []
    out = []
    months = months_in(days)
    if policy.min_months and months < policy.min_months:
        out.append(f"window of {months} month(s); the return policy shows from {policy.min_months}")
    if policy.min_value and value is not None:
        floor = float(policy.min_value)
        others = sorted(c for c in currencies or [] if c != policy.currency)
        if others:
            out.append(f"the policy's minimum value is in {policy.currency}, holdings in {' and '.join(others)}: not compared")
        elif value < floor:
            say = markets.money_for(firm)
            out.append(f"value of {say(value)} at the window's end; the return policy shows from {say(floor)}")
    return out


def _whole(value, label: str) -> int | None:
    try:
        number = float(str(value).replace(",", "").strip())
    except ValueError:
        raise ReturnPolicyError(f"{label} is a number, or 0 for no such test.") from None
    if number != number or number < 0:
        raise ReturnPolicyError(f"{label} is nothing or more.")
    if number != int(number):
        raise ReturnPolicyError(f"{label} is a whole number.")
    return int(number) or None


async def prepare(session: AsyncSession, *, firm_id: uuid.UUID, role: str, min_months=None, min_value=None, reason=None) -> dict:
    """Every check the record makes, nothing written. A figure left out keeps what stands; 0 removes that test."""
    if str(role) not in RECORDERS:
        raise ReturnPolicyError(REFUSED_ROLE)
    firm = await session.get(Firm, firm_id)
    row = await standing(session, firm_id=firm_id)
    given = [v for v in (min_months, min_value) if v is not None and str(v).strip() != ""]
    if not given:
        raise ReturnPolicyError("Give the minimum months, the minimum value or both, as the firm decided them; 0 removes a test.")
    months = row.min_months if row else None
    if min_months is not None and str(min_months).strip() != "":
        months = _whole(min_months, "The minimum months")
        if months and months > MAX_MONTHS:
            raise ReturnPolicyError(f"The minimum months is at most {MAX_MONTHS}.")
    floor = float(row.min_value) if row and row.min_value is not None else None
    if min_value is not None and str(min_value).strip() != "":
        floor = _whole(min_value, "The minimum value")
        if floor and floor >= 10 ** 15:
            raise ReturnPolicyError("The minimum value is too large.")
    why = " ".join(str(reason or "").split())
    if len(why) < 10:
        raise ReturnPolicyError("Say why the policy is set this way, in at least a few words.")
    if len(why) > 500:
        raise ReturnPolicyError("Keep the reason to 500 characters.")
    before = (row.min_months, float(row.min_value) if row.min_value is not None else None) if row else (None, None)
    if (months, float(floor) if floor else None) == before:
        raise ReturnPolicyError("Nothing changes: that is already the return policy.")
    return {"firm": firm, "min_months": months, "min_value": floor, "currency": firm.base_currency, "reason": why,
            "before": summary(row.min_months, row.min_value, row.currency, firm) if row else "none recorded: nothing is suppressed",
            "after": summary(months, floor, firm.base_currency, firm)}


async def record(session: AsyncSession, *, firm_id: uuid.UUID, role: str, by: str, **given) -> dict:
    p = await prepare(session, firm_id=firm_id, role=role, **given)
    session.add(ReturnPolicy(created_at=utcnow(), firm_id=firm_id, min_months=p["min_months"], min_value=p["min_value"],
                             currency=p["currency"], reason=p["reason"], recorded_by=by, recorded_by_role=str(role)))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="return_policy_recorded", actor=by, content={
        "min_months": p["min_months"], "min_value": p["min_value"], "currency": p["currency"], "before": p["before"],
        "after": p["after"], "reason": p["reason"]})
    return await policy_view(session, firm_id=firm_id)


# -- A window's two returns ---------------------------------------------------------------------------------------------

def window_returns(perf: dict, policy: ReturnPolicy | None, firm: Firm, *, scale: float = 1.0) -> dict:
    """The labelled XIRR and TWRR of an engine result read with its flows (`performance_for_accounts(with_flows=True)`).
    `scale` reads a recorded pro-rata share of it: the same rates, that share of the money."""
    if not perf.get("start"):
        money_name, time_name, _ = labels(None)
        why = [*perf.get("part_history", []), "no window measured: not enough price history"]
        return {"from": None, "to": None, "days": None, "months": 0, "annualised": False, "money": figure(money_name, reasons=why),
                "time": figure(time_name, reasons=why), "gap": None, "moved": None, "suppressed": []}
    start, end = date.fromisoformat(perf["start"]), date.fromisoformat(perf["end"])
    days = (end - start).days
    money_name, time_name, _ = labels(days)
    flows = [{**f, "amount": round(f["amount"] * scale, 2)} for f in perf["flows"]]
    held_back = suppression(policy, firm, days=days, value=perf["end_value"] * scale,
                            currencies=perf["disclosures"].get("currencies"))
    part = list(perf["part_history"])
    rate = None if part else money_weighted([(date.fromisoformat(f["on"]), f["amount"]) for f in perf["flows"]], days)
    money = figure(money_name, rate, part or (None if rate is not None else ["no single rate prices these dated amounts"]),
                   suppressed=held_back)
    total = perf["twr"]
    time = window_figure(time_name, total, days, suppressed=held_back)
    return {"from": perf["start"], "to": perf["end"], "days": days, "months": months_in(days), "annualised": annualises(days),
            "money": money, "time": time, "gap": gap(money, time), "moved": None if held_back else money_moved(flows),
            "suppressed": held_back}


async def sip_bought(session: AsyncSession, *, firm_id: uuid.UUID, account_ids: list, start: date, end: date,
                     instrument_id: uuid.UUID | None = None, from_start: bool = False) -> dict:
    """The SIP instalments among the window's purchases: the ledger lines their own orders wrote, so none is counted
    twice."""
    sips = (await session.execute(select(Sip).where(Sip.firm_id == firm_id, Sip.account_id.in_(account_ids or [uuid.uuid4()])))).scalars().all()
    orders = {str(h.get("order_id")) for s in sips for h in s.history or [] if h.get("status") == "bought" and h.get("order_id")}
    if not orders:
        return {"count": 0, "amount": 0.0}
    stmt = select(Transaction).where(Transaction.firm_id == firm_id, Transaction.account_id.in_(account_ids),
                                     Transaction.trade_date >= start if from_start else Transaction.trade_date > start,
                                     Transaction.trade_date <= end)
    if instrument_id is not None:
        stmt = stmt.where(Transaction.instrument_id == instrument_id)
    found = [t for t in (await session.execute(stmt)).scalars().all() if str((t.lineage or {}).get("order_id")) in orders]
    return {"count": len(found), "amount": round(sum(float(t.amount or 0) for t in found), 2)}


async def apply(session: AsyncSession, result: dict, account_ids: list, *, firm_id: uuid.UUID) -> dict:
    """Puts the labelled figures on a household's reading and, where the policy suppresses it, takes every return off it."""
    firm = await session.get(Firm, firm_id)
    policy = await standing(session, firm_id=firm_id)
    block = window_returns(result, policy, firm)
    result.pop("flows", None)
    result.pop("part_history", None)
    result.pop("monthly", None)
    if block["moved"] and block["from"]:
        bought = await sip_bought(session, firm_id=firm_id, account_ids=account_ids, start=date.fromisoformat(block["from"]),
                                  end=date.fromisoformat(block["to"]))
        block["moved"].update(sip_instalments=bought["count"], sip_amount=bought["amount"])
    result["returns"] = block
    result["return_policy"] = _said(policy, firm) if policy else None
    result["suppressed"] = block["suppressed"]
    if block["suppressed"]:
        result.update(twr=None, mwr=None, periods=[], attribution=[], alpha=None)
        if result.get("benchmark"):
            result["benchmark"]["alpha_withheld"] = ["return suppressed by the return policy"]
    return result


# -- Each held scheme ---------------------------------------------------------------------------------------------------

def _held_since(events: list, opening: float, tolerance: float) -> date | None:
    """The first day of the unbroken holding that stands today."""
    position, since = opening, None
    by_day: dict[date, float] = {}
    for day, units, _ in events:
        by_day[day] = by_day.get(day, 0.0) + units
    for day in sorted(by_day):
        before, position = position, position + by_day[day]
        if before <= tolerance < position:
            since = day
    return since


def _scheme_row(inst: Instrument, led, series, *, today: date, policy: ReturnPolicy | None, firm: Firm,
                household_suppressed: list[str]) -> dict:
    iid = inst.id
    units = led.q_now.get(iid, 0.0)
    events = sorted(led.events.get(iid, []), key=lambda e: e[0])
    income = led.income.get(iid, [])
    tolerance = max(1e-3, units * 1e-6)
    opening = units - sum(e[1] for e in events)
    since = _held_since(events, 0.0 if abs(opening) <= tolerance else opening, tolerance)
    row = {"instrument_id": str(iid), "symbol": inst.symbol, "name": inst.name, "units": round(units, 6), "held_since": None,
           "from": None, "to": None, "days": None, "months": None, "value": None, "moved": None, "notes": []}

    def none(why: str) -> dict:
        money_name, _, scheme_name = labels(None)
        return {**row, "client": figure(money_name, reasons=[why], suppressed=household_suppressed),
                "scheme": figure(scheme_name, reasons=[why]), "gap": None}

    if abs(opening) > tolerance:
        return none(f"the ledger does not show how {opening:,.3f} of its units were acquired")
    if since is None:
        return none("no dated purchase on file")
    row["held_since"] = row["from"] = since.isoformat()
    if iid in led.adjusted:
        return none("a bonus or demerger changed its units: its NAVs do not compare across it")
    if any(ex >= since for ex, _ in led.splits.get(iid, ())):
        return none("its units were split while held")
    moved_unvalued = sorted(d for (i, d), q in led.unvalued_moves.items() if i == iid and d >= since and abs(q) > 1e-6)
    if moved_unvalued:
        return none(f"transferred on {', '.join(d.isoformat() for d in moved_unvalued)} with no value")
    if any(i == iid and day >= since for i, day in led.uncosted):
        return none("units were acquired with no cost on file")
    unread = sorted({kind.replace("_", " ") for i, day, kind in led.unread if i == iid and day >= since})
    if unread:
        return none(f"ledger lines not read as money flows: {', '.join(unread)}")
    points = series.points if series else []
    if not points:
        return none("no real NAV is held for it")
    end = points[-1]
    if any(d > end.on for d in [e[0] for e in events] + [d for d, _ in income]):
        return none(f"bought, sold or paid after the latest NAV held, {end.on.isoformat()}")
    days = (end.on - since).days
    if days <= 0:
        return none(f"the latest NAV held, {end.on.isoformat()}, is not after the day it was first held")
    money_name, _, scheme_name = labels(days)
    value = units * end.value
    flows = [{"on": d.isoformat(), "amount": -flow, "kind": "trade"} for d, _, flow in events if d >= since and flow]
    flows += [{"on": d.isoformat(), "amount": amount, "kind": "income"} for d, amount in income if d >= since]
    flows.append({"on": end.on.isoformat(), "amount": value, "kind": "closing"})
    # The policy's months read a young holding; its minimum value is an account's, so it is not read against one scheme.
    held_back = list(household_suppressed) or suppression(policy, firm, days=days, value=None, currencies=None)
    rate = money_weighted([(date.fromisoformat(f["on"]), f["amount"]) for f in flows], days)
    client = figure(money_name, rate, None if rate is not None else ["no single rate prices these dated amounts"],
                    suppressed=held_back)
    start = next((p for p in reversed(points) if p.on <= since and (since - p.on).days <= NAV_REACH_DAYS), None)
    if start is None or start.value <= 0:
        first = points[0].on.isoformat()
        scheme = figure(scheme_name, reasons=[f"no NAV within {NAV_REACH_DAYS} days of {since.isoformat()}, held since then; "
                                              f"history held starts {first}"])
        start = None
    else:
        scheme = window_figure(scheme_name, end.value / start.value - 1.0, days)
    if any(amount for d, amount in income if d >= since):
        row["notes"].append("NAV only: income paid is not added to the scheme's figure")
    if (today - end.on).days > STALE_DAYS:
        row["notes"].append(f"NAV as of {end.on.isoformat()}")
    if any(p is not None and p.basis == price_history.FILE for p in (start, end)):
        row["notes"].append("NAV from a loaded file")
    if led.gaps.get(iid):
        row["notes"].append("purchases from tax lots, not in the ledger")
    moved = None if held_back else money_moved(flows)
    return {**row, "to": end.on.isoformat(), "days": days, "months": months_in(days), "value": round(value, 2),
            "scheme_from": start.on.isoformat() if start else None, "client": client, "scheme": scheme,
            "gap": gap(client, scheme), "moved": moved}


async def scheme_returns(session: AsyncSession, account_ids: list, *, firm_id: uuid.UUID,
                         household_suppressed: list[str] | None = None) -> list[dict]:
    """Each scheme these accounts hold today: its own return and the household's money-weighted return in it, over the same
    days."""
    if not account_ids:
        return []
    led = await performance.read_ledger(session, account_ids, firm_id=firm_id)
    held = [iid for iid, units in led.q_now.items() if units > 1e-6]
    if not held:
        return []
    schemes = [i for i in (await session.execute(select(Instrument).where(
        Instrument.firm_id == firm_id, Instrument.id.in_(held)))).scalars().all() if scheme_facts.is_scheme(i)]
    if not schemes:
        return []
    series = await price_history.read_series(session, [i.id for i in schemes], firm_id=firm_id)
    firm = await session.get(Firm, firm_id)
    policy = await standing(session, firm_id=firm_id)
    today = firm_time.today(firm)
    rows = []
    for inst in sorted(schemes, key=lambda i: i.symbol):
        row = _scheme_row(inst, led, series.get(inst.id), today=today, policy=policy, firm=firm,
                          household_suppressed=household_suppressed or [])
        if row["moved"]:
            bought = await sip_bought(session, firm_id=firm_id, account_ids=account_ids, instrument_id=inst.id,
                                      start=date.fromisoformat(row["from"]), end=date.fromisoformat(row["to"]), from_start=True)
            row["moved"].update(sip_instalments=bought["count"], sip_amount=bought["amount"])
        rows.append(row)
    return rows


# -- By goal ------------------------------------------------------------------------------------------------------------

def _unassessed(why: str) -> dict:
    money_name, time_name, _ = labels(None)
    return {"from": None, "to": None, "days": None, "months": 0, "annualised": False, "money": figure(money_name, reasons=[why]),
            "time": figure(time_name, reasons=[why]), "gap": None, "moved": None, "suppressed": []}


async def goal_returns(session: AsyncSession, household_id: uuid.UUID, account_ids: list, household: dict, *,
                       firm_id: uuid.UUID) -> list[dict]:
    """Each of the household's goals: a figure only where accounts or a recorded share name what funds it. `household` is
    the household's engine result read with its flows."""
    from app.aurea_core import household_policy

    goals = (await session.execute(select(Goal).where(Goal.firm_id == firm_id, Goal.household_id == household_id)
                                   .order_by(Goal.priority, Goal.name))).scalars().all()
    if not goals:
        return []
    firm = await session.get(Firm, firm_id)
    policy = await standing(session, firm_id=firm_id)
    allocation = await household_policy.standing(session, household_id, firm_id=firm_id)
    portfolios = {p["goal_id"]: p for p in (allocation or {}).get("portfolios", []) if p["goal_id"] and p["assigned"]}
    own = set(account_ids)
    names = {a.id: a.name for a in (await session.execute(select(Account).where(Account.id.in_(account_ids or [uuid.uuid4()])))).scalars().all()}
    out = []
    for goal in goals:
        row = {"goal_id": str(goal.id), "name": goal.name, "basis": None, "basis_label": None, "funded_by": [], "share": None}
        portfolio = portfolios.get(str(goal.id))
        share = (goal.assumptions or {}).get("funding_share")
        if portfolio is not None:
            row.update(basis="accounts", basis_label=f"accounts assigned in allocation policy v{allocation['version']}, as assigned today",
                       funded_by=[{"label": a["label"], "share": a["share"]} for a in portfolio["assigned"]])
            outside = [a["label"] for a in portfolio["assigned"] if not a["key"].startswith("account:")]
            chosen = {uuid.UUID(a["key"].split(":", 1)[1]): float(a["share"])
                      for a in portfolio["assigned"] if a["key"].startswith("account:")}
            if outside:
                returns = _unassessed(f"also funded by holdings with no transactions on file: {', '.join(outside)}")
            elif not set(chosen) <= own:
                returns = _unassessed("an assigned account is no longer this household's")
            else:
                perf = await performance.performance_for_accounts(
                    session, sorted(chosen, key=lambda i: names.get(i, "")), firm_id=firm_id, shares=chosen, with_flows=True)
                returns = window_returns(perf, policy, firm)
        elif share is not None and 0 < float(share):
            row.update(basis="recorded_share", share=float(share),
                       basis_label=f"recorded {float(share):.0%} share of the household: the household's rate, that share of its money")
            returns = window_returns(household, policy, firm, scale=float(share))
        else:
            returns = _unassessed("no account or recorded share names what funds this goal")
        out.append({**row, "returns": returns})
    return out


# -- The household's whole reading --------------------------------------------------------------------------------------

async def household_view(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID, tax_year: str | None = None,
                         with_tax: bool = False) -> dict | None:
    """What the performance card and the conversation read: the household's returns, each goal's and each held scheme's.
    None if the household is not this firm's."""
    result = await performance.household_performance(session, household_id, firm_id=firm_id)
    if result is None:
        return None
    account_ids = await performance.household_account_ids(session, household_id, firm_id=firm_id) or []
    whole = await performance.performance_for_accounts(session, account_ids, firm_id=firm_id, with_flows=True)
    result["goals"] = await goal_returns(session, household_id, account_ids, whole, firm_id=firm_id)
    result["schemes"] = await scheme_returns(session, account_ids, firm_id=firm_id, household_suppressed=result["suppressed"])
    result["conventions"] = CONVENTIONS
    # Net of fees and, for a reader entitled to it, each taxpayer's realised tax (B-508).
    from app.aurea_core import net_returns

    result["after_costs"] = await net_returns.after_costs(session, household_id, firm_id=firm_id, tax_year=tax_year,
                                                          with_tax=with_tax)
    return result


# -- What the conversation says -----------------------------------------------------------------------------------------

def _pct(value: float) -> str:
    return f"{value * 100:+.2f}%"


def _one(f: dict) -> str:
    if f["status"] == ASSESSED:
        return f"{f['label']} {_pct(f['value'])}"
    return f"{f['label']} {'suppressed' if f['status'] == SUPPRESSED else 'not assessed'} ({'; '.join(f['reasons'])})"


def _points(value: float | None) -> str:
    return "" if value is None else f", gap {value * 100:+.2f} points"


def message(view: dict, firm: Firm) -> list[str]:
    say = markets.money_for(firm)
    r = view["returns"]
    out = []
    window = f"from {r['from']} to {r['to']} ({r['months']} month(s))" if r["from"] else "no window measured"
    if r["suppressed"]:
        out.append(f"Return suppressed by the firm's return policy, {window}: {'; '.join(r['suppressed'])}.")
    else:
        out.append(f"Household, {window}: {_one(r['money'])}; {_one(r['time'])}{_points(r['gap'])}.")
    moved = r["moved"]
    if moved:
        sips = f", {moved['sip_instalments']} of them SIP instalments" if moved.get("sip_instalments") else ""
        out.append(f"Dated money: opening {say(moved['opening_value'])}, in {say(moved['money_in'])} over {moved['purchases']} "
                   f"purchase(s){sips}, out {say(moved['money_out'])}, income {say(moved['income'])}, closing {say(moved['closing_value'])}.")
    for g in view.get("goals", []):
        x = g["returns"]
        if x["money"]["status"] == x["time"]["status"] == NOT_ASSESSED:
            out.append(f"Goal {g['name']}: return not assessed ({'; '.join(x['money']['reasons'])}).")
        else:
            out.append(f"Goal {g['name']} ({g['basis_label']}), {x['from']} to {x['to']}: {_one(x['money'])}; "
                       f"{_one(x['time'])}{_points(x['gap'])}.")
    for s in view.get("schemes", []):
        since = f" since {s['from']}" if s["from"] else ""
        out.append(f"{s['symbol']}{since}: this household's {_one(s['client'])}; the scheme's {_one(s['scheme'])}{_points(s['gap'])}."
                   + (f" {'; '.join(s['notes'])}." if s["notes"] else ""))
    return out
