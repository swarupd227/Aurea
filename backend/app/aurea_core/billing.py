"""Billing calculation (L100 §9, L200 §2.1 Track A step 2).

`fees.compute_annual_fee` answers "what does this schedule charge on this much money for
a year". This module answers the question a bill needs: what is due for THIS period, on
THESE accounts, for THIS client - and what could make that number wrong.

  period      monthly / quarterly / annual calendar periods. Arrears bills the last completed
              period, advance bills the one that contains the billing date.
  proration   a mandate in force for part of a period is billed for that part only.
  ended terms terms a person ended from the signed document (`fee_terms.py`) are billed their last days, valued on the book
              as it stood on the last of them. A mandate whose client is leaving or has died is billed no period in advance.
              A day already on a standing bill of the mandate is not billed again, whichever terms billed it.
  valuation   cash plus holdings at the latest prices, taken on the billing date. There is no
              balance history to take a period-end or average balance from (no deposits or
              withdrawals are recorded), so this is a snapshot and says so: every bill carries
              the date it was valued on and how old its oldest price is. A stale, synthetic or
              missing price holds the bill (`PRICE_BLOCKS`) until a person accepts it with a reason.
              What it was worked on is kept beside each draft. An Indian adviser's AUA-mode fee counts cash as well, and says
              so, until the firm records that assets under advice leave it out (`fee_file.py`, B-511).
  householding mandates in one household on the same schedule are aggregated so the
              breakpoint is reached on the combined balance, and the fee is shared back
              by value (marginal bands, per `compute_annual_fee`).

Every bill carries `checks`: things that make it unsafe or worth a second look. A `block`
stops it being issued unless an approver knowingly overrides it; a `warn` is shown with it.
Nothing here writes: `preview` is a dry run, the billing run (slice 2) persists.
"""
from __future__ import annotations

import calendar
import uuid
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import fees as fees_core, firm_time
from app.aurea_core.pricing import PRIVATE_MAX_STALE_DAYS, price_basis
from app.aurea_core.valuation import latest_prices
from app.core.db import utcnow
from app.models.billing import ARRANGEMENT_SOURCES, FeeArrangement, Invoice
from app.models.enums import MarketType
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.onboarding import FeeSchedule
from app.models.portfolio import Holding, Instrument, Price

PERIODS_PER_YEAR = {"monthly": 12, "quarterly": 4, "annually": 1}
# Monthly closes are the price cadence here, so a month is normal; much older is not.
MAX_STALE_DAYS = 35
# A snapshot taken this far from the period boundary is no longer a fair stand-in for it.
MAX_BASIS_GAP_DAYS = 7
# The findings on a bill's prices. Each holds it, and an approver may accept each with a reason (B-501).
PRICE_BLOCKS = ("stale_valuation", "synthetic_price", "unpriced_holdings")


def _period_containing(frequency: str, d: date) -> tuple[date, date]:
    if frequency == "monthly":
        return date(d.year, d.month, 1), date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])
    if frequency == "quarterly":
        q = (d.month - 1) // 3
        last = q * 3 + 3
        return date(d.year, q * 3 + 1, 1), date(d.year, last, calendar.monthrange(d.year, last)[1])
    return date(d.year, 1, 1), date(d.year, 12, 31)


def billing_period(frequency: str, method: str, as_of: date) -> tuple[date, date]:
    """The period a bill raised on `as_of` covers."""
    start, end = _period_containing(frequency, as_of)
    if method == "advance":
        return start, end
    return _period_containing(frequency, start - timedelta(days=1))


def period_fraction(effective_from: date, ended_on: date | None, start: date, end: date) -> float:
    """The share of the period the arrangement was in force."""
    lo = max(start, effective_from)
    hi = min(end, ended_on) if ended_on else end
    if hi < lo:
        return 0.0
    return ((hi - lo).days + 1) / ((end - start).days + 1)


# ── Covered days (B-510): which days of a mandate a bill is for ──────────────

STANDING = ("issued", "debited")               # a credited bill is offset, so its days are free again


def covered_days(period_start: date, period_end: date, calculation: dict | None) -> tuple[date, date] | None:
    """The first and last day a bill charges for. A bill drafted before the days were kept had a part period only where its
    terms began inside it, so its days are the last ones of the period."""
    calc = calculation or {}
    if calc.get("covered_from") and calc.get("covered_to"):
        return date.fromisoformat(calc["covered_from"]), date.fromisoformat(calc["covered_to"])
    fraction = calc.get("period_fraction")
    if fraction is None or float(fraction) >= 1:
        return period_start, period_end
    days = round(float(fraction) * ((period_end - period_start).days + 1))
    return (period_end - timedelta(days=days - 1), period_end) if days > 0 else None


def overlaps(a: tuple[date, date] | None, b: tuple[date, date] | None) -> bool:
    return bool(a and b and a[0] <= b[1] and b[0] <= a[1])


def all_billed(window: tuple[date, date], standing: list[tuple[date, date]]) -> bool:
    """Whether every day of the window is on one of these bills."""
    day = window[0]
    for lo, hi in sorted(standing):
        if lo <= day <= hi:
            day = hi + timedelta(days=1)
    return day > window[1]


async def standing_days(session: AsyncSession, firm_id: uuid.UUID) -> dict[str, list[tuple[date, date]]]:
    """The days each mandate has a standing bill for."""
    out: dict[str, list[tuple[date, date]]] = defaultdict(list)
    for mandate_id, start, end, calc in (await session.execute(select(
            Invoice.mandate_id, Invoice.period_start, Invoice.period_end, Invoice.calculation).where(
            Invoice.firm_id == firm_id, Invoice.kind == "invoice", Invoice.status.in_(STANDING)))).all():
        window = covered_days(start, end, calc)
        if window:
            out[str(mandate_id)].append(window)
    return out


def entry_billed(entry: dict, standing: dict[str, list[tuple[date, date]]]) -> bool:
    """Whether every day a worked-out bill charges for is already on a standing bill of its mandate."""
    if not entry.get("covered_from"):
        return False
    window = (date.fromisoformat(entry["covered_from"]), date.fromisoformat(entry["covered_to"]))
    return all_billed(window, standing.get(entry["mandate_id"], []))


async def activate_arrangement(
    session: AsyncSession, *, firm_id: uuid.UUID, mandate: Mandate, fee_schedule_id: uuid.UUID,
    billing_method: str, billing_frequency: str, householding: bool, effective_from: date,
    set_by: str | None, set_at, confirmed_by: str | None, confirmed_at,
    source: str = "onboarding", notes: str | None = None, agreed_billable_aum: float | None = None,
) -> FeeArrangement:
    """Make these the mandate's fee terms, ending whatever applied before."""
    if billing_method not in fees_core.BILLING_METHODS:
        raise ValueError(f"billing_method must be one of {sorted(fees_core.BILLING_METHODS)}")
    if billing_frequency not in fees_core.BILLING_FREQUENCIES:
        raise ValueError(f"billing_frequency must be one of {sorted(fees_core.BILLING_FREQUENCIES)}")
    if source not in ARRANGEMENT_SOURCES:
        raise ValueError(f"source must be one of {ARRANGEMENT_SOURCES}")

    for old in (await session.execute(
        select(FeeArrangement).where(FeeArrangement.mandate_id == mandate.id, FeeArrangement.status == "active")
    )).scalars().all():
        old.status, old.ended_on = "ended", effective_from - timedelta(days=1)

    arrangement = FeeArrangement(
        firm_id=firm_id, mandate_id=mandate.id, fee_schedule_id=fee_schedule_id,
        billing_method=billing_method, billing_frequency=billing_frequency,
        householding=householding, effective_from=effective_from, status="active", source=source,
        agreed_billable_aum=agreed_billable_aum, set_by=set_by, set_at=set_at, confirmed_by=confirmed_by, confirmed_at=confirmed_at, notes=notes,
    )
    session.add(arrangement)
    # The client-facing fee panel reads the schedule off the mandate; keep the two in step.
    mandate.fee_schedule_id = fee_schedule_id
    await session.flush()
    return arrangement


async def _valuations(session: AsyncSession, firm_id: uuid.UUID, account_ids: list[uuid.UUID]) -> dict:
    if not account_ids:
        return {}
    accounts = {a.id: a for a in (await session.execute(
        select(Account).where(Account.firm_id == firm_id, Account.id.in_(account_ids))
    )).scalars().all()}
    holdings = (await session.execute(
        select(Holding).where(Holding.firm_id == firm_id, Holding.account_id.in_(account_ids))
    )).scalars().all()
    instruments = {i.id: i for i in (await session.execute(
        select(Instrument).where(Instrument.firm_id == firm_id)
    )).scalars().all()}
    prices = await latest_prices(session, firm_id)

    out: dict[uuid.UUID, dict] = {}
    for aid, acc in accounts.items():
        out[aid] = {"account": acc, "cash": float(acc.cash_balance or 0), "securities": 0.0, "positions": [],
                    "price_dates": [], "priced": [], "synthetic": set(), "declared": set(), "unpriced": set()}
    for h in holdings:
        v = out[h.account_id]
        mv = float(h.market_value or 0)
        v["securities"] += mv
        inst = instruments.get(h.instrument_id)
        sym = inst.symbol if inst else str(h.instrument_id)[:8]
        price = prices.get(h.instrument_id)
        if mv or float(h.quantity or 0):
            v["positions"].append(_position(h.instrument_id, inst, sym, float(h.quantity or 0), mv, price))
        if price is None:
            if mv > 0:
                v["unpriced"].add(sym)
        else:
            v["price_dates"].append(price.as_of)
            # A private fund is current for about a quarter - its manager states a value quarterly -
            # where a listed price is stale after a month.
            private = bool(inst and inst.market_type == MarketType.PRIVATE)
            v["priced"].append((sym, price.as_of, PRIVATE_MAX_STALE_DAYS if private else MAX_STALE_DAYS))
            basis = price_basis(price.source, price.is_real)
            if basis == "synthetic":
                v["synthetic"].add(sym)
            elif basis == "declared":
                v["declared"].add(sym)
    for v in out.values():
        v["value"] = v["cash"] + v["securities"]
    return out


def _position(instrument_id, inst, symbol: str, quantity: float, value: float, price) -> dict:
    """One holding as a bill counted it, with the price it rests on, for the bill's snapshot."""
    private = bool(inst and inst.market_type == MarketType.PRIVATE)
    return {"instrument_id": str(instrument_id), "symbol": symbol, "quantity": quantity, "value": round(value, 2),
            "price": float(price.close) if price is not None else None,
            "price_date": price.as_of.isoformat() if price is not None else None,
            "price_basis": price_basis(price.source, price.is_real) if price is not None else None,
            "limit_days": PRIVATE_MAX_STALE_DAYS if private else MAX_STALE_DAYS}


async def _valuations_as_at(session: AsyncSession, firm_id: uuid.UUID, account_ids: list[uuid.UUID], day: date) -> dict:
    """Each account as the book stood at the end of `day`, at the latest price on file on or before it: what the last part of
    ended terms is billed on. A position that cannot be rolled back or has no price by that day is named and not assessed."""
    from app.aurea_core import reconciliation

    if not account_ids:
        return {}
    accounts = (await session.execute(select(Account).where(Account.firm_id == firm_id, Account.id.in_(account_ids)))).scalars().all()
    out: dict[uuid.UUID, dict] = {}
    for acc in accounts:
        book = await reconciliation.book_as_of(session, acc, day)
        cash_known = book["cash_comparable"]
        v = out[acc.id] = {"account": acc, "cash": float(book["cash"]) if cash_known else 0.0, "securities": 0.0, "price_dates": [], "positions": [],
                           "priced": [], "synthetic": set(), "declared": set(), "unpriced": set(),
                           "not_assessed": set() if cash_known else {f"cash in {acc.name}"}}
        for instrument_id, quantity in book["positions"].items():
            if float(quantity) <= 1e-9:
                continue
            inst = await session.get(Instrument, instrument_id)
            sym = inst.symbol if inst else str(instrument_id)[:8]
            price = (await session.execute(select(Price).where(
                Price.firm_id == firm_id, Price.instrument_id == instrument_id, Price.as_of <= day)
                .order_by(Price.as_of.desc()).limit(1))).scalars().first()
            if instrument_id in book["not_comparable"] or price is None:
                v["not_assessed"].add(sym)
                continue
            v["securities"] += float(quantity) * float(price.close)
            v["positions"].append(_position(instrument_id, inst, sym, float(quantity), float(quantity) * float(price.close), price))
            v["price_dates"].append(price.as_of)
            private = bool(inst and inst.market_type == MarketType.PRIVATE)
            v["priced"].append((sym, price.as_of, PRIVATE_MAX_STALE_DAYS if private else MAX_STALE_DAYS))
            basis = price_basis(price.source, price.is_real)
            if basis in ("synthetic", "declared"):
                v[basis].add(sym)
        v["value"] = v["cash"] + v["securities"]
    return out


async def _mandate_households(session: AsyncSession, firm_id: uuid.UUID, mandates: list[Mandate]) -> dict:
    person_ids = [m.person_id for m in mandates if m.person_id]
    entity_ids = [m.entity_id for m in mandates if m.entity_id]
    people = {p.id: p.household_id for p in (await session.execute(
        select(Person).where(Person.firm_id == firm_id, Person.id.in_(person_ids)))).scalars().all()} if person_ids else {}
    entities = {e.id: e.household_id for e in (await session.execute(
        select(LegalEntity).where(LegalEntity.firm_id == firm_id, LegalEntity.id.in_(entity_ids)))).scalars().all()} if entity_ids else {}
    return {m.id: (people.get(m.person_id) if m.person_id else entities.get(m.entity_id)) for m in mandates}


async def account_owners(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, dict]:
    """Whose each account is, for a list that shows holdings or orders across the firm: the account's name, the person or entity
    whose mandate it sits under, and the household. An account under no mandate has its name and nobody."""
    accounts = (await session.execute(select(Account).where(Account.firm_id == firm_id))).scalars().all()
    mandates = {m.id: m for m in (await session.execute(select(Mandate).where(Mandate.firm_id == firm_id))).scalars().all()}
    people = {p.id: p for p in (await session.execute(select(Person).where(Person.firm_id == firm_id))).scalars().all()}
    entities = {e.id: e for e in (await session.execute(select(LegalEntity).where(LegalEntity.firm_id == firm_id))).scalars().all()}
    homes = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm_id))).scalars().all()}
    out = {}
    for a in accounts:
        m = mandates.get(a.mandate_id)
        holder = (people.get(m.person_id) if m and m.person_id else entities.get(m.entity_id) if m else None)
        home = holder.household_id if holder is not None else None
        out[a.id] = {"account": a.name, "holder": (getattr(holder, "full_name", None) or getattr(holder, "name", None)) if holder else None,
                     "household_id": str(home) if home in homes else None, "household": homes.get(home)}
    return out


def _check(code: str, severity: str, detail: str) -> dict:
    return {"code": code, "severity": severity, "detail": detail}


def price_checks(valuation: dict, today: date) -> list[dict]:
    """What is wrong with the prices a bill's amount rests on, judged on `today`: at the draft, and again at approval."""
    checks = []
    # Each price is judged against ITS limit. The worst offender is named, so the block
    # says which holding is out of date rather than only that something is.
    ages = [((today - date.fromisoformat(p["as_of"])).days, p) for p in valuation.get("prices") or []]
    overdue = sorted((age - p["limit_days"], p["symbol"], p["as_of"], p["limit_days"], age)
                     for age, p in ages if age > p["limit_days"])
    if overdue:
        _excess, sym, day, limit, age = overdue[-1]
        checks.append(_check("stale_valuation", "block",
                             f"{sym}'s price is {age} days old (as of {day}); the limit for it is {limit} days."))
    if valuation.get("synthetic_price_symbols"):
        checks.append(_check("synthetic_price", "block",
                             "Valued on a synthetic price: " + ", ".join(valuation["synthetic_price_symbols"])))
    if valuation.get("unpriced_symbols"):
        checks.append(_check("unpriced_holdings", "block",
                             "No price on file, valued at the recorded amount: " + ", ".join(valuation["unpriced_symbols"])))
    return checks


def _jobs(arr: FeeArrangement, as_of: date) -> list[dict]:
    """The periods a run on `as_of` bills these terms for. Running terms: the current period, and after a back-dated change
    the periods it reaches. Ended terms: the period they ended in, and in arrears the one before it, where still unbilled."""
    frequency, method = arr.billing_frequency, arr.billing_method

    def job(period, **flags):
        return {"arr": arr, "start": period[0], "end": period[1], "final": False, "catch_up": False, **flags}

    if arr.status == "ended":
        final = _period_containing(frequency, arr.ended_on)
        periods = [final] if method == "advance" else [_period_containing(frequency, final[0] - timedelta(days=1)), final]
        return [job(p, final=True) for p in periods if period_fraction(arr.effective_from, arr.ended_on, *p) > 0]
    current = billing_period(frequency, method, as_of)
    if arr.replaces_id is None or arr.replaced_on is None:
        return [job(current)]
    jobs, period = [], _period_containing(frequency, arr.effective_from)
    while period[0] < current[0] and period[0] <= arr.replaced_on:
        if (period[0] <= as_of) if method == "advance" else (period[1] < as_of):
            jobs.append(job(period, catch_up=True))
        period = _period_containing(frequency, period[1] + timedelta(days=1))
    jobs.append(job(current))
    # The days before a change belong to the terms it replaced, so a period before it is no bill at all.
    return [j for j in jobs if period_fraction(arr.effective_from, arr.ended_on, j["start"], j["end"]) > 0]


async def _calculate(session: AsyncSession, firm_id: uuid.UUID, as_of: date,
                     taken: dict | None = None) -> tuple[list[dict], list[dict], list[dict]]:
    """The bills a run on `as_of` works out, before the licence gates, the mandates with no agreement, and those not billed
    in advance because their client is leaving. `taken` receives each bill's snapshot, by arrangement and period."""
    from app.aurea_core import fee_file
    from app.models.tenant import Firm

    arrangements = (await session.execute(
        select(FeeArrangement).where(FeeArrangement.firm_id == firm_id, FeeArrangement.status.in_(("active", "ended")))
    )).scalars().all()
    confirmed = [a for a in arrangements if a.status == "active" and a.is_confirmed]
    pending = [a for a in arrangements if a.status == "active" and not a.is_confirmed]
    # Terms ended from a signed document, whose last day has come.
    ended = [a for a in arrangements if a.status == "ended" and a.is_confirmed and a.end_document and a.ended_on and a.ended_on <= as_of]

    every = {m.id: m for m in (await session.execute(select(Mandate).where(Mandate.firm_id == firm_id))).scalars().all()}
    mandates = {i: m for i, m in every.items() if m.is_active}
    accounts_by_mandate: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for a in (await session.execute(select(Account).where(Account.firm_id == firm_id))).scalars().all():
        if a.mandate_id:
            accounts_by_mandate[a.mandate_id].append(a.id)
    valuation = await _valuations(session, firm_id, [i for ids in accounts_by_mandate.values() for i in ids])
    household_of = await _mandate_households(session, firm_id, list(every.values()))
    household_names = {h.id: h.name for h in (await session.execute(
        select(Household).where(Household.firm_id == firm_id))).scalars().all()}
    schedules = {s.id: s for s in (await session.execute(
        select(FeeSchedule).where(FeeSchedule.firm_id == firm_id))).scalars().all()}

    jobs, not_billed = [], []
    for arr in confirmed:
        mandate = every.get(arr.mandate_id)
        if mandate is None:
            continue
        if not mandate.is_active or (mandate.exit_hold and arr.billing_method == "advance"):
            hh = household_of.get(arr.mandate_id)
            not_billed.append({"mandate_id": str(mandate.id), "mandate_name": mandate.name,
                               "household_id": str(hh) if hh else None, "household_name": household_names.get(hh),
                               "why": ("The mandate is closed and its fee terms still run." if not mandate.is_active else
                                       "A departure or death is recorded, so nothing is billed in advance.")
                                      + " End the fee terms from the signed document and the days they ran are billed."})
            continue
        jobs.extend(_jobs(arr, as_of))
    for arr in ended:
        if arr.mandate_id in every:
            jobs.extend(_jobs(arr, as_of))
    # A last part or a caught-up period whose days are all on standing bills is finished, and drops out.
    standing = await standing_days(session, firm_id) if any(j["final"] or j["catch_up"] for j in jobs) else {}
    kept = []
    for j in jobs:
        arr = j["arr"]
        if j["final"] or j["catch_up"]:
            window = (max(j["start"], arr.effective_from), min(j["end"], arr.ended_on or j["end"]))
            if all_billed(window, standing.get(str(arr.mandate_id), [])):
                continue
        kept.append(j)

    # Whose AUA-mode fee SEBI's cap reaches, and what the firm recorded that the assets are (B-511).
    firm = await session.get(Firm, firm_id)
    aua_scope = await fee_file.aua_scope(session, firm, [every[j["arr"].mandate_id] for j in kept], as_of)
    recorded = await fee_file.standing_convention(session, firm_id, "aua_basis") if aua_scope else None

    # One group per householded set (same household, schedule, cadence and period); everyone
    # else is a group of one.
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for j in kept:
        arr = j["arr"]
        hh = household_of.get(arr.mandate_id)
        if arr.householding and hh:
            groups[("hh", hh, arr.fee_schedule_id, arr.billing_frequency, arr.billing_method, j["start"], j["end"])].append(j)
        else:
            groups[("solo", arr.id, j["start"])].append(j)

    entries: list[dict] = []
    for members in groups.values():
        first = members[0]["arr"]
        schedule = schedules.get(first.fee_schedule_id)
        if schedule is None:  # the FK is RESTRICT, so this is a cross-firm id, never a real arrangement
            continue
        rows = []
        for j in members:
            arr, start, end = j["arr"], j["start"], j["end"]
            fraction = period_fraction(arr.effective_from, arr.ended_on, start, end)
            window = (max(start, arr.effective_from), min(end, arr.ended_on or end)) if fraction > 0 else None
            valued_on = window[1] if j["final"] else as_of
            held = accounts_by_mandate.get(arr.mandate_id, [])
            values = await _valuations_as_at(session, firm_id, held, valued_on) if j["final"] else valuation
            accts = [values[i] for i in held if i in values]
            rows.append({
                "arr": arr, "start": start, "end": end, "accts": accts, "window": window, "valued_on": valued_on,
                "final": j["final"], "catch_up": j["catch_up"],
                "value": sum(a["value"] for a in accts),
                "fraction": fraction,
                "checks": [],
            })

        for r in rows:
            if r["arr"].mandate_id in aua_scope and schedule.fee_type != "flat_fee":
                fee_file.apply_basis(r, schedule.currency, recorded)
            currencies = {(a["account"].currency or schedule.currency) for a in r["accts"]}
            if schedule and any(c != schedule.currency for c in currencies):
                r["checks"].append(_check(
                    "currency_mismatch", "block",
                    f"Accounts are in {', '.join(sorted(currencies))} but the schedule bills in {schedule.currency}; "
                    "no conversion is applied."))
            if r["value"] <= 0:
                what = "securities" if r.get("aua_basis") == "securities_only" else "value"
                r["checks"].append(_check("no_billable_value", "block", f"The accounts hold no {what} to bill on." if not r["final"] else
                                          f"The accounts held no {what} on {r['valued_on'].isoformat()}, the last day billed."))
            if r["fraction"] <= 0:
                r["checks"].append(_check("not_in_force", "block", "The arrangement was not in force in this period."))

        billable = [r for r in rows if not any(c["severity"] == "block" and c["code"] in
                                                ("currency_mismatch", "no_billable_value", "not_in_force")
                                                for c in r["checks"])]
        group_value = sum(r["value"] for r in billable)
        calc = fees_core.compute_annual_fee(schedule, group_value) if schedule and group_value > 0 else None
        ppy = PERIODS_PER_YEAR[first.billing_frequency]

        unrounded: dict[uuid.UUID, float] = {}
        if calc and calc["annual_fee"] is not None:
            for r in billable:
                share = r["value"] / group_value
                unrounded[r["arr"].id] = calc["annual_fee"] * share / ppy * r["fraction"]
        amounts = {k: round(v, 2) for k, v in unrounded.items()}
        if len(amounts) > 1:  # rounding must not lose or invent a cent across the group
            drift = round(round(sum(unrounded.values()), 2) - sum(amounts.values()), 2)
            if drift:
                largest = max(amounts, key=lambda k: amounts[k])
                amounts[largest] = round(amounts[largest] + drift, 2)

        for r in rows:
            arr = r["arr"]
            mandate = every[arr.mandate_id]
            hh = household_of.get(arr.mandate_id)
            price_dates = [d for a in r["accts"] for d in a["price_dates"]]
            oldest = min(price_dates) if price_dates else None
            stale = (r["valued_on"] - oldest).days if oldest else None
            synthetic = sorted(set().union(*[a["synthetic"] for a in r["accts"]])) if r["accts"] else []
            declared = sorted(set().union(*[a["declared"] for a in r["accts"]])) if r["accts"] else []
            unpriced = sorted(set().union(*[a["unpriced"] for a in r["accts"]])) if r["accts"] else []

            valuation_view = {
                "basis": "as_at" if r["final"] else "snapshot", "basis_date": r["valued_on"].isoformat(),
                "oldest_price_date": oldest.isoformat() if oldest else None, "stale_days": stale,
                "synthetic_price_symbols": synthetic, "declared_price_symbols": declared,
                "unpriced_symbols": unpriced,
                # Each price the amount rests on, with its own limit, so its age can be judged again at approval.
                "prices": [{"symbol": sym, "as_of": d.isoformat(), "limit_days": limit}
                           for sym, d, limit in sorted({p for a in r["accts"] for p in a["priced"]})]}
            checks = list(r["checks"]) + price_checks(valuation_view, r["valued_on"])
            missing = sorted(set().union(*[a.get("not_assessed", set()) for a in r["accts"]])) if r["accts"] else []
            if missing:
                valuation_view["not_assessed_symbols"] = missing
                checks.append(_check("final_value_not_assessed", "block",
                                     f"The value on {r['valued_on'].isoformat()} is not assessed: no price by that day, or it cannot be "
                                     "rolled back, for " + ", ".join(missing) + "."))
            if mandate.exit_hold and not r["final"]:
                checks.append(_check("client_leaving", "warn",
                                     "A departure or death is recorded and these fee terms still run. Check the signed document, and "
                                     "end the terms on their last day."))
            if declared:
                checks.append(_check("declared_valuation", "warn",
                                     "Valued on a stated valuation, not a market price: " + ", ".join(declared)))
            boundary = r["end"] if arr.billing_method == "arrears" else r["start"]
            if not r["final"] and abs((as_of - boundary).days) > MAX_BASIS_GAP_DAYS:
                checks.append(_check(
                    "valuation_not_at_period_boundary", "warn",
                    f"Valued on {as_of.isoformat()}, {abs((as_of - boundary).days)} days from the "
                    f"{'end' if arr.billing_method == 'arrears' else 'start'} of the period."))
            if calc and calc.get("applied_minimum"):
                checks.append(_check("minimum_fee_applied", "info",
                                     "The schedule's minimum annual fee applies on the billed balance."))

            amount = amounts.get(arr.id, 0.0)
            if taken is not None:
                taken[(str(arr.id), r["start"].isoformat())] = fee_file.snapshot_of(valuation_view["basis"], r["valued_on"], r["accts"])
            entries.append({
                "arrangement_id": str(arr.id), "mandate_id": str(arr.mandate_id), "mandate_name": mandate.name,
                "household_id": str(hh) if hh else None, "household_name": household_names.get(hh),
                "schedule": {"id": str(schedule.id), "code": schedule.code, "name": schedule.name,
                             "fee_type": schedule.fee_type, "currency": schedule.currency} if schedule else None,
                "billing_method": arr.billing_method, "billing_frequency": arr.billing_frequency,
                "householded": len(members) > 1,
                "period_start": r["start"].isoformat(), "period_end": r["end"].isoformat(),
                "covered_from": r["window"][0].isoformat() if r["window"] else None,
                "covered_to": r["window"][1].isoformat() if r["window"] else None,
                "final_part": r["final"], "catch_up": r["catch_up"],
                "terms_ended_on": arr.ended_on.isoformat() if r["final"] else None,
                "period_fraction": round(r["fraction"], 6), "periods_per_year": ppy,
                "billable_value": round(r["value"], 2),
                # Which assets an AUA-mode fee counts; None where the question does not arise (B-511).
                "aua_basis": r.get("aua_basis"),
                "group_value": round(group_value, 2) if len(members) > 1 else None,
                "annual_fee": calc["annual_fee"] if calc and arr.id in unrounded else None,
                # This mandate's own share of a year, before a part period and its rounding: what SEBI's cap reads.
                "yearly_fee": round(calc["annual_fee"] * r["value"] / group_value, 6) if calc and arr.id in unrounded else None,
                "effective_bps": calc["effective_bps"] if calc and arr.id in unrounded else None,
                "breakdown": calc["breakdown"] if calc and arr.id in unrounded else [],
                "amount": amount,
                "currency": schedule.currency if schedule else None,
                "accounts": [{"account_id": str(a["account"].id), "account_name": a["account"].name,
                              "value": round(a["value"], 2), "cash": round(a["cash"], 2),
                              "securities": round(a["securities"], 2)} for a in r["accts"]],
                "valuation": valuation_view,
                "checks": checks,
                "blocked": any(c["severity"] == "block" for c in checks),
            })

    covered = {a.mandate_id for a in confirmed}
    no_agreement = []
    for mid, m in mandates.items():
        if mid in covered:
            continue
        value = sum(valuation[i]["value"] for i in accounts_by_mandate.get(mid, []) if i in valuation)
        if value > 0:
            hh = household_of.get(mid)
            stopped = max((a.ended_on for a in ended if a.mandate_id == mid), default=None)
            no_agreement.append({"mandate_id": str(mid), "mandate_name": m.name,
                                 "terms_ended_on": stopped.isoformat() if stopped else None,
                                 "household_id": str(hh) if hh else None,
                                 "household_name": household_names.get(hh), "value": round(value, 2),
                                 "pending_confirmation": any(p.mandate_id == mid for p in pending)})

    return entries, no_agreement, not_billed


async def bills_as_of(session: AsyncSession, firm_id: uuid.UUID, *, as_of: date) -> list[dict]:
    """The bills a run on `as_of` works out, before the licence gates."""
    return (await _calculate(session, firm_id, as_of))[0]


async def apply_gates(session: AsyncSession, firm, bills: list[dict], today: date) -> None:
    """The licence gates on a set of bills, in place: at the draft, and again at approval (`fee_gates.recheck`)."""
    # An Indian adviser's family: no fee before the agreement, and none over SEBI's cap for the year.
    from app.aurea_core import fee_cap

    await fee_cap.apply(session, firm, bills, today)
    # A Portfolio Manager's client: what its recorded agreement states, beside the bill (India row 8).
    from app.aurea_core import pms

    await pms.apply(session, firm, bills, today)
    # A draft counting cash after the firm recorded that assets under advice leave it out (B-511).
    from app.aurea_core import fee_file

    await fee_file.gate(session, firm, bills, today)


async def preview(session: AsyncSession, firm_id: uuid.UUID, *, as_of: date | None = None, taken: dict | None = None) -> dict:
    """What a billing run on `as_of` would charge, and what is wrong with it. Writes nothing."""
    from app.models.tenant import Firm

    as_of = as_of or await firm_time.today_of(session, firm_id)   # the period ends on the firm's day
    entries, no_agreement, not_billed = await _calculate(session, firm_id, as_of, taken)
    await apply_gates(session, await session.get(Firm, firm_id), entries, as_of)

    by_currency: dict[str, float] = defaultdict(float)
    for e in entries:
        if not e["blocked"] and e["currency"]:
            by_currency[e["currency"]] += e["amount"]
    entries.sort(key=lambda e: (e["household_name"] or "", e["mandate_name"], e["period_start"]))
    no_agreement.sort(key=lambda e: e["household_name"] or e["mandate_name"])
    return {
        "as_of": as_of.isoformat(), "arrangements": entries, "no_agreement": no_agreement, "not_billed": not_billed,
        "totals": {"bills": len(entries), "blocked": sum(1 for e in entries if e["blocked"]),
                   "amount_by_currency": {k: round(v, 2) for k, v in by_currency.items()},
                   "mandates_without_agreement": len(no_agreement)},
    }
