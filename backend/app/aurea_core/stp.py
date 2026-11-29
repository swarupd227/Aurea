"""STPs: a client's standing instruction to move a fixed amount each month from a liquid fund into another scheme of the
same fund house (B-439, L200-3 India sections 3 and 10).

An STP is recorded by a person from the client's signed instruction, or simulated on a demonstration firm and marked so.
That instruction is the client's consent to exactly these transfers: one account, one liquid fund out, one other fund
of the same fund house in, a fixed amount, monthly, from a start date to an end date or until it is ended. Nothing is
transferred before the first date the Confirm card showed. So it keeps
the SIP's rules (`sip.py`): a licence that places no trades takes none, the plan bought is the licence's, and each
transfer is tried once a month, on or after its day; a day that is not a business day (a weekend, or a fund holiday
recorded from the circular, B-468) waits for the next one, as a SIP's does. A fund is liquid only where research recorded its debt kind as
liquid from a document, or, with no debt kind recorded, where AMFI's category heading says Liquid Fund.

A transfer is two orders or neither: units of the liquid fund redeemed for the amount, rounded down to three decimals,
and the other fund bought with what that redemption brings after any venue fee (none on an Indian firm's fund units). No other cash is spent. Both fill at
the latest NAV on file, and only where it is real. Each one is read again as a direct order is (`order_guard`): the
client's departure, guardianship, KYC, pledged units, the cash held back, the IPS, exclusions and the capacity ceiling,
the shelf and its other bars, the taxpayer's gain budget and India's same-day and bonus-stripping rules. What stops a
direct order misses the transfer, recorded with why and not retried. Nothing is part-transferred.

For tax each transfer is a redemption and a purchase, not an exchange (`law_figures.in_switch_rule`, assumed). Each one
keeps the lots it took oldest first, the gain booked, and the exit load and STT as `frictions` worked them before the
lots went. The paper venue books no exit load: the load shown is the scheme's term at that NAV, and an estimate. It runs
on the paper venue only, because the purchase is paid from a redemption that must settle first; no registrar or exchange
is reached.
"""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import (cash_movement, counsel_review, firm_time, frictions, fund_switches, gain_budget, law_figures,
                            licences, market_holidays, markets, order_guard, scheme_facts, shelf, sip)
from app.models.graph import Account, Mandate
from app.models.portfolio import Holding, Instrument, Price
from app.models.stp import Stp
from app.models.tenant import Firm
from app.provenance import ledger

UNITS = Decimal("0.001")        # fund units are three decimals
TEXT = 300
TAX_SAID = "For tax each transfer is a redemption of the liquid fund and a purchase of the other, not an exchange"
LOAD_SAID = "The paper venue books no exit load: the load shown is the scheme's term at that NAV, an estimate"


class StpError(Exception):
    """An STP that cannot be recorded or ended as asked, or a transfer that cannot go. Carries a reason fit to show."""


def _units(n) -> str:
    return f"{float(n):,.3f}".rstrip("0").rstrip(".")


async def _account_mandate(session: AsyncSession, firm: Firm, account_id: uuid.UUID) -> tuple[Account, Mandate]:
    try:
        return await sip._account_mandate(session, firm, account_id)
    except sip.SipError as exc:
        raise StpError(str(exc))


async def _fund(session: AsyncSession, firm: Firm, ref: str, which: str) -> Instrument:
    said = str(ref or "").strip()
    if not said:
        raise StpError(f"Name the fund {which}: its symbol or id.")
    try:
        row = await session.get(Instrument, uuid.UUID(said))
    except ValueError:
        row = (await session.execute(select(Instrument).where(Instrument.firm_id == firm.id,
                                                              Instrument.symbol == said.upper()))).scalars().first()
    if row is None or row.firm_id != firm.id:
        raise StpError(f"No fund {said!r} on file at this firm.")
    if not scheme_facts.is_scheme(row):
        raise StpError(f"A systematic transfer moves between mutual funds, and {row.name} is not one.")
    return row


async def liquid_basis(session: AsyncSession, firm: Firm, inst: Instrument) -> str | None:
    """What on file says a scheme is a liquid fund, or None. A recorded debt kind stands over AMFI's heading."""
    facts = await scheme_facts.facts_of(session, firm_id=firm.id, instrument_id=inst.id)
    if facts.debt_kind is not None:
        if facts.debt_kind != "liquid":
            return None
        source = facts.sources["debt_kind"]
        return f"Recorded as liquid from {source.document}, {firm_time.spoken(source.as_of)}"
    category = str((inst.values_tags or {}).get("amfi_category") or "")
    return f"AMFI category: {category}" if "liquid fund" in category.lower() else None


async def _may_move(session: AsyncSession, firm: Firm, mandate: Mandate, source: Instrument, target: Instrument) -> str:
    """The standing facts a transfer needs, read when it is recorded and again before each one. Returns what says the
    source is liquid."""
    from app.conduit.execution import VenueError, venue_for_firm

    try:
        venue = venue_for_firm(firm)
    except VenueError as exc:
        raise StpError(str(exc))
    if venue.key != "paper":
        raise StpError("A systematic transfer runs on the paper venue only, because its purchase is paid from a "
                       f"redemption that must settle first. This firm's orders go to {getattr(venue, 'name', venue.key)}.")
    licence = licences.track_for(firm, mandate)
    if licence is not None and not licence.may_execute:
        raise StpError(f"Under the {licence.name} licence no order is placed, so it takes no systematic transfer.")
    if source.id == target.id:
        raise StpError("A transfer moves from one fund into another: the two named are the same.")
    out_of, into = (fund_switches.house((i.values_tags or {}).get("amc")) for i in (source, target))
    if not out_of or not into:
        missing = source if not out_of else target
        raise StpError(f"No fund house is on file for {missing.name}, so it cannot be read that both schemes are one fund house's.")
    if out_of != into:
        raise StpError(f"A systematic transfer is between schemes of one fund house: {source.name} is "
                       f"{source.values_tags['amc']}'s and {target.name} is {target.values_tags['amc']}'s.")
    basis = await liquid_basis(session, firm, source)
    if basis is None:
        raise StpError(f"Nothing on file says {source.name} is a liquid fund: research records its debt kind from the "
                       "scheme document.")
    reason = (await shelf.barred(session, firm, mandate)).get(target.id)
    if reason:
        raise StpError(f"{target.name} is {reason}.")
    return basis


async def _nav(session: AsyncSession, inst: Instrument) -> Price:
    """The latest NAV on file, where it is real: the one the venue would fill on."""
    price = (await session.execute(select(Price).where(Price.instrument_id == inst.id)
                                   .order_by(Price.as_of.desc()).limit(1))).scalars().first()
    if price is None or not price.is_real or not float(price.close or 0):
        raise StpError(f"No real NAV for {inst.name}"
                       + (f": the latest, {firm_time.spoken(price.as_of)}, is not from a real feed" if price is not None and not price.is_real else "")
                       + ". Neither order is placed.")
    return price


async def _held(session: AsyncSession, account_id: uuid.UUID, instrument_id: uuid.UUID) -> Decimal:
    row = (await session.execute(select(Holding.quantity).where(
        Holding.account_id == account_id, Holding.instrument_id == instrument_id))).scalar_one_or_none()
    return Decimal(str(row or 0))


async def plan_transfer(session: AsyncSession, firm: Firm, *, account_id: uuid.UUID, source: Instrument,
                        target: Instrument, amount: float, label: str) -> dict:
    """The two orders one transfer would place today, checked, with nothing written. Raises `StpError` with why it
    cannot go."""
    from app.conduit import execution

    account, mandate = await _account_mandate(session, firm, account_id)
    await _may_move(session, firm, mandate, source, target)
    out_nav, in_nav = await _nav(session, source), await _nav(session, target)
    say = markets.money_for(firm)
    out_px, in_px = Decimal(str(out_nav.close)), Decimal(str(in_nav.close))
    redeem = (Decimal(str(amount)) / out_px).quantize(UNITS, rounding="ROUND_DOWN")
    held = await _held(session, account.id, source.id)
    if redeem <= 0 or held < redeem:
        raise StpError(f"{account.name} holds {_units(held)} units of {source.symbol}, worth {say(float(held * out_px))} at the "
                       f"NAV of {firm_time.spoken(out_nav.as_of)}, below the {say(float(amount))} transfer. Nothing is "
                       "part-transferred.")
    gross = redeem * out_px
    proceeds = gross - execution.compute_fees(firm, gross, source)
    spend = proceeds - execution.compute_fees(firm, proceeds, target) if proceeds > 0 else Decimal(0)
    bought = max((spend / in_px).quantize(UNITS, rounding="ROUND_DOWN"), Decimal(0))
    while bought > 0 and bought * in_px + execution.compute_fees(firm, bought * in_px, target) > proceeds:
        bought -= UNITS
    if bought <= 0:
        raise StpError(f"After the venue's fees the redemption of {say(float(gross))} buys no unit of {target.symbol}.")
    cost = bought * in_px + execution.compute_fees(firm, bought * in_px, target)
    # Cash held back is kept from every purchase: with the account already short of it, the proceeds are not spent.
    kept = (await cash_movement.held_back(session, firm, mandate))["total"]
    cash = float(account.cash_balance or 0)
    if cash < kept - 0.005:
        raise StpError(f"short of cash: {say(kept)} is held back on this mandate and {account.name} holds {say(cash)}, so "
                       "nothing is bought.")

    def order(side: str, inst: Instrument, units: Decimal, price: Decimal, why: str) -> dict:
        return {"account_id": str(account.id), "instrument_id": str(inst.id), "side": side, "quantity": float(units),
                "est_price": float(price), "est_value": float(units * price), "symbol": inst.symbol,
                "asset_class": str(inst.asset_class), "custodian": account.custodian, "reason": why}

    orders = [order("sell", source, redeem, out_px, f"STP {label}: redemption into {target.symbol}"),
              order("buy", target, bought, in_px, f"STP {label}: purchase from {source.symbol}")]
    review = await order_guard.review(session, firm=firm, mandate=mandate, account=account, orders=orders,
                                      instruments={source.symbol: source, target.symbol: target}, unpriced=[])
    if review["refused"]:
        raise StpError(" ".join(review["refused"]))
    return {"account": account, "mandate": mandate, "source": source, "target": target, "orders": orders, "review": review,
            "redeem": {"units": float(redeem), "nav": float(out_px), "nav_on": out_nav.as_of, "gross": round(float(gross), 2),
                       "proceeds": round(float(proceeds), 2)},
            "purchase": {"units": float(bought), "nav": float(in_px), "nav_on": in_nav.as_of,
                         "gross": round(float(bought * in_px), 2), "cost": round(float(cost), 2)},
            "left_in_cash": round(float(proceeds - cost), 2)}


def tax_and_costs(plan: dict) -> dict:
    """What a transfer's redemption takes and costs, as `frictions` worked it before the lots went. None where it was not
    worked (a household not taxed in India), which is never read as nothing."""
    found = (plan["review"].get("frictions") or {}).get("orders") or []
    sale = next((r for r in found if r["side"] == "sell"), None)
    buy = next((r for r in found if r["side"] == "buy"), None)
    lots = (sale or {}).get("lots")

    def gain(short: bool) -> float | None:
        if lots is None or any(r["gain"] is None for r in lots):
            return None
        return round(sum(r["gain"] for r in lots if bool(r["short_term"]) is short), 2)

    def stt(row: dict | None) -> dict | None:
        return None if row is None else {"amount": row["stt"]["amount"], "needs": row["stt"]["needs"]}

    load = (sale or {}).get("exit_load")
    return {
        "short_term_gain": gain(True), "long_term_gain": gain(False),
        "lots": None if lots is None else [{k: r[k] for k in ("acquired_on", "units", "gain", "short_term")} for r in lots],
        "lots_needs": (sale or {}).get("lots_needs"),
        "exit_load": None if load is None else {k: load.get(k) for k in ("state", "amount", "loaded_units", "terms", "needs")},
        "stt": None if sale is None else {"redemption": stt(sale), "purchase": stt(buy)},
    }


async def _reload(session: AsyncSession) -> None:
    """A rolled-back savepoint expires what it changed: read those rows again so nothing lazy-loads later."""
    for obj in list(session.identity_map.values()):
        state = inspect(obj)
        if state.persistent and state.expired_attributes:
            await session.refresh(obj)


async def _transfer(session: AsyncSession, firm: Firm, row: Stp, month: str) -> dict:
    """One month's transfer: both orders settled, or neither stands."""
    from app.conduit import execution

    source = await session.get(Instrument, row.source_instrument_id)
    target = await session.get(Instrument, row.target_instrument_id)
    plan = await plan_transfer(session, firm, account_id=row.account_id, source=source, target=target,
                               amount=float(row.amount), label=month)
    say = markets.money_for(firm)
    worked = tax_and_costs(plan)
    mandate_id = plan["mandate"].id
    try:
        async with session.begin_nested():
            result = await execution.execute_order_set(session, firm=firm, mandate_id=mandate_id, actor="stp",
                                                       order_set=plan["orders"])
            settled = {s["side"]: s for s in result["settled"]}
            if len(result["settled"]) != 2:
                why = "; ".join(f"{x['symbol']}: {x['reason']}" for x in (*result["failed"], *result["breaks"]))
                raise StpError(f"Neither order stands. {why or 'An order did not settle.'}")
    except StpError:
        await _reload(session)
        raise
    sold, bought = settled["sell"], settled["buy"]
    review = plan["review"]
    return {
        "status": "transferred",
        "redeem": {**plan["redeem"], "nav_on": plan["redeem"]["nav_on"].isoformat(), "units": sold["quantity"],
                   "fees": sold["fees"], "order_id": sold["order_id"]},
        "purchase": {**plan["purchase"], "nav_on": plan["purchase"]["nav_on"].isoformat(), "units": bought["quantity"],
                     "fees": bought["fees"], "order_id": bought["order_id"]},
        "left_in_cash": plan["left_in_cash"],
        # The gain as booked: the redemption after the venue's fee, against the cost of the lots it took, oldest first.
        "gain": round(sold["realised_gain"], 2), **worked,
        "gain_budget": [gain_budget.said(b, say) for b in review.get("gain_budget") or []],
        "flags": [f"{f['symbol']} was sold at a loss in {f['account']} on {f['on']}: review the repurchase" for f in review["flags"]],
        "notes": [*(review.get("notes") or []), *(review.get("outside_target_market") or []),
                  *([f"Under watch: {', '.join(review['watched'])}"] if review.get("watched") else [])],
        "venue": result["venue"], "reaches_market": result["reaches_market"],
    }


async def run_due(session: AsyncSession, firm: Firm, today: date | None = None) -> dict:
    """Make this month's transfer for every STP that has reached its day and not yet been tried this month."""
    today = today or firm_time.today(firm)
    rows = (await session.execute(select(Stp).where(Stp.firm_id == firm.id, Stp.ended_on.is_(None))
                                  .order_by(Stp.day_of_month, Stp.created_at, Stp.id))).scalars().all()
    calendar = (await market_holidays.standing(session, firm)).fund
    out = {"transferred": 0, "missed": 0}
    for row in rows:
        on = sip.pending(row, row.first_on, today, calendar)       # the SIP's reading of which instalment is due
        if on is None:
            continue
        month = on.strftime("%Y-%m")
        row.last_month = month
        await session.flush()       # before the savepoint, so a transfer rolled back still counts as this month's try
        entry = {"month": month, "on": today.isoformat(), "amount": float(row.amount)}
        if on != today:
            entry["due_on"] = on.isoformat()
            waited = calendar.passed_over(on, today)
            if waited:
                entry["holidays"] = waited
        try:
            entry.update(await _transfer(session, firm, row, month))
            out["transferred"] += 1
        except StpError as exc:
            entry.update(status="missed", reason=str(exc))
            out["missed"] += 1
        row.history = [*(row.history or []), entry]
        await ledger.append_entry(session, firm_id=firm.id, event_type="stp_transfer", actor="stp",
                                  content={"stp_id": str(row.id), **entry})
    await session.flush()
    return out


# -- Recording and ending ----------------------------------------------------------------------------------------------

async def prepare(session: AsyncSession, firm: Firm, account_id: uuid.UUID, *, source: str, target: str, amount,
                  day_of_month, starts_on: date | None, ends_on: date | None, evidence_ref: str | None,
                  simulated: bool = False) -> dict:
    """Everything an STP would be, checked, with nothing written: the Confirm card and the write read the same. `today`
    is what a transfer would do if made now, or why it would be missed; that does not stop it being recorded."""
    account, mandate = await _account_mandate(session, firm, account_id)
    out_of, into = await _fund(session, firm, source, "it moves out of"), await _fund(session, firm, target, "it moves into")
    basis = await _may_move(session, firm, mandate, out_of, into)
    try:
        value = round(float(str(amount).replace(",", "")), 2)
    except (TypeError, ValueError):
        raise StpError("Give the amount of each transfer.")
    if not 0 < value < 1e15:
        raise StpError("The amount must be more than nothing.")
    try:
        day = int(day_of_month)
    except (TypeError, ValueError):
        raise StpError("Give the day of the month, 1 to 28.")
    if not 1 <= day <= 28:
        raise StpError("The day of the month must be 1 to 28, so every month has it.")
    if starts_on is None:
        raise StpError("Give the date the transfers start.")
    if ends_on is not None and ends_on <= starts_on:
        raise StpError("The transfers must end after they start.")
    named = (evidence_ref or "").strip()
    if simulated:
        if not (firm.settings or {}).get("demonstration"):
            raise StpError("A simulated instruction is for demonstration firms only. Say where the client's signed STP instruction is on file.")
    elif not 5 <= len(named) <= TEXT:
        raise StpError(f"Say where the client's signed STP instruction is on file, in up to {TEXT} characters.")
    today = firm_time.today(firm)
    if ends_on is not None and ends_on < today:
        raise StpError("That end date has passed, so nothing would be transferred.")
    first = sip.next_instalment(day, starts_on, today)
    calendar = (await market_holidays.standing(session, firm)).fund
    if ends_on is not None and first > ends_on:
        raise StpError("No transfer date falls between the start and the end.")
    for other in (await session.execute(select(Stp).where(
            Stp.firm_id == firm.id, Stp.account_id == account.id, Stp.source_instrument_id == out_of.id,
            Stp.target_instrument_id == into.id, Stp.ended_on.is_(None)))).scalars().all():
        if (other.ends_on is None or other.ends_on >= starts_on) and (ends_on is None or ends_on >= other.starts_on):
            raise StpError(f"An STP from {out_of.symbol} into {into.symbol} in {account.name} is already running over those "
                           "dates. End it first.")
    try:
        now = await plan_transfer(session, firm, account_id=account.id, source=out_of, target=into, amount=value, label="preview")
        missed = None
    except StpError as exc:
        now, missed = None, str(exc)
    held = await _holding_view(session, account.id, out_of, value)
    return {"account": account, "mandate": mandate, "source": out_of, "target": into, "amount": value, "day": day,
            "starts_on": starts_on, "ends_on": ends_on, "evidence": None if simulated else named, "simulated": bool(simulated),
            "licence": licences.track_for(firm, mandate), "first": first, "liquid_basis": basis, "held": held,
            "first_runs": sip.try_day(first, calendar), "calendar": calendar.said(first, sip.try_day(first, calendar)),
            "today": now, "today_missed": missed}


async def record(session: AsyncSession, firm: Firm, account_id: uuid.UUID, *, by: str, **terms) -> Stp:
    ready = await prepare(session, firm, account_id, **terms)
    row = Stp(firm_id=firm.id, account_id=account_id, source_instrument_id=ready["source"].id,
              target_instrument_id=ready["target"].id, amount=ready["amount"], day_of_month=ready["day"],
              starts_on=ready["starts_on"], first_on=ready["first"], ends_on=ready["ends_on"], evidence_ref=ready["evidence"],
              simulated=ready["simulated"], recorded_by=by[:200], history=[])
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="stp_recorded", actor=by, content={
        "stp_id": str(row.id), "account_id": str(account_id), "source": ready["source"].name, "target": ready["target"].name,
        "amount": ready["amount"], "day_of_month": ready["day"], "starts_on": ready["starts_on"].isoformat(),
        "ends_on": ready["ends_on"].isoformat() if ready["ends_on"] else None, "evidence_ref": ready["evidence"],
        "simulated": ready["simulated"], "liquid_basis": ready["liquid_basis"]})
    return row


async def prepare_end(session: AsyncSession, firm: Firm, stp_id: uuid.UUID, *, reason: str | None) -> dict:
    row = await session.get(Stp, stp_id)
    if row is None or row.firm_id != firm.id:
        raise StpError("No such STP at this firm.")
    if row.ended_on:
        raise StpError(f"This STP already ended on {row.ended_on.isoformat()}.")
    why = (reason or "").strip()
    if not 3 <= len(why) <= TEXT:
        raise StpError(f"Say why it is ending, in up to {TEXT} characters: the client's instruction, the registration lapsing, and so on.")
    return {"stp": row, "account": await session.get(Account, row.account_id),
            "source": await session.get(Instrument, row.source_instrument_id),
            "target": await session.get(Instrument, row.target_instrument_id), "reason": why}


async def end(session: AsyncSession, firm: Firm, stp_id: uuid.UUID, *, by: str, reason: str | None) -> Stp:
    ready = await prepare_end(session, firm, stp_id, reason=reason)
    row = ready["stp"]
    row.ended_on, row.ended_by, row.end_reason = firm_time.today(firm), by[:200], ready["reason"]
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="stp_ended", actor=by,
                              content={"stp_id": str(row.id), "reason": ready["reason"]})
    return row


# -- Reading ----------------------------------------------------------------------------------------------------------

async def _holding_view(session: AsyncSession, account_id: uuid.UUID, source: Instrument, amount: float) -> dict:
    """What the account holds of the source, and how many whole transfers that covers at today's NAV held flat. No value
    and no count without a real NAV."""
    units = await _held(session, account_id, source.id)
    try:
        price = await _nav(session, source)
    except StpError:
        return {"units": float(units), "value": None, "nav": None, "nav_on": None, "covers": None}
    value = float(units * Decimal(str(price.close)))
    return {"units": float(units), "value": round(value, 2), "nav": float(price.close), "nav_on": price.as_of.isoformat(),
            "covers": int((value + 0.005) // amount)}


def _scheme(inst: Instrument | None) -> dict:
    tags = (inst.values_tags or {}) if inst else {}
    return {"fund": inst.name if inst else None, "symbol": inst.symbol if inst else None, "scheme": tags.get("scheme"),
            "plan": tags.get("fund_plan"), "amc": tags.get("amc")}


async def _row(session: AsyncSession, firm: Firm, row: Stp, today: date, calendar: market_holidays.Calendar) -> dict:
    source = await session.get(Instrument, row.source_instrument_id)
    target = await session.get(Instrument, row.target_instrument_id)
    account = await session.get(Account, row.account_id)
    history = list(row.history or [])
    done = [h for h in history if h.get("status") == "transferred"]
    upcoming = sip.upcoming(row, row.first_on, today, None, calendar) if row.ended_on is None else None
    runs = sip.try_day(upcoming, calendar) if upcoming else None
    active = row.ended_on is None and (row.ends_on is None or today <= row.ends_on or upcoming is not None)
    return {
        "id": str(row.id), "account": account.name if account else None, "source": _scheme(source), "target": _scheme(target),
        "amount": float(row.amount), "currency": firm.base_currency, "day_of_month": row.day_of_month,
        "starts_on": row.starts_on.isoformat(), "ends_on": row.ends_on.isoformat() if row.ends_on else None,
        "status": "active" if active else "ended", "ended_on": row.ended_on.isoformat() if row.ended_on else None,
        "end_reason": row.end_reason, "simulated": row.simulated, "evidence_ref": row.evidence_ref,
        "next_transfer": upcoming.isoformat() if upcoming else None,
        "next_runs_on": runs.isoformat() if runs and runs != upcoming else None,
        "next_waits_for": calendar.passed_over(upcoming, runs) if upcoming else [],
        "tried": len(history), "transferred": len(done), "missed": len(history) - len(done),
        "units_redeemed": round(sum(float(h["redeem"]["units"]) for h in done), 3),
        "units_bought": round(sum(float(h["purchase"]["units"]) for h in done), 3),
        "amount_redeemed": round(sum(float(h["redeem"]["gross"]) for h in done), 2),
        "gain": round(sum(float(h["gain"]) for h in done), 2) if done else None,
        "held": await _holding_view(session, row.account_id, source, float(row.amount)) if active and source else None,
        "last": history[-1] if history else None, "history": history[-12:],
    }


async def for_firm(session: AsyncSession, firm: Firm, *, household_id: uuid.UUID | None = None) -> dict:
    """Every STP at the firm, or one household's, with each transfer tried and what is next."""
    from app.aurea_core.performance import household_account_ids

    stmt = select(Stp).where(Stp.firm_id == firm.id)
    if household_id is not None:
        ids = await household_account_ids(session, household_id, firm_id=firm.id) or []
        stmt = stmt.where(Stp.account_id.in_(ids)) if ids else stmt.where(Stp.id.is_(None))
    rows = (await session.execute(stmt.order_by(Stp.starts_on, Stp.created_at, Stp.id))).scalars().all()
    today = firm_time.today(firm)
    calendar = (await market_holidays.standing(session, firm)).fund
    out = [await _row(session, firm, r, today, calendar) for r in rows]
    result = {"stps": out, "currency": firm.base_currency, "today": today.isoformat(),
              "calendar": {"chip": calendar.chip(today), "said": calendar.said(today)},
              "active": sum(1 for r in out if r["status"] == "active"),
              "monthly": round(sum(r["amount"] for r in out if r["status"] == "active"), 2),
              "tax_note": TAX_SAID, "load_note": LOAD_SAID,
              "law": law_figures.cited([fund_switches.RULE], today) if counsel_review.applies(firm) else []}
    # The switch rule travels with what counsel said about it.
    return await counsel_review.annotate(session, firm, result)


async def card_today(session: AsyncSession, firm: Firm, ready: dict) -> list[tuple[str, str]]:
    """The Confirm card's rows for what a transfer would do if made today, with its gain, load and budget."""
    say = markets.money_for(firm)
    nav = lambda value: markets.money(value, firm.base_currency, dp=4)  # noqa: E731
    plan = ready["today"]
    if plan is None:
        return [("If due today", f"It would be missed: {ready['today_missed']}")]
    r, p, worked = plan["redeem"], plan["purchase"], tax_and_costs(plan)
    sale = plan["orders"][0]
    rows = [("If due today", f"Redeem {_units(r['units'])} {sale['symbol']} at NAV {nav(r['nav'])} of "
                             f"{firm_time.spoken(r['nav_on'])}, {say(r['gross'])}\nBuy {_units(p['units'])} {plan['orders'][1]['symbol']} at "
                             f"NAV {nav(p['nav'])} of {firm_time.spoken(p['nav_on'])}, {say(p['gross'])}")]
    gain = sale.get("est_realised_gain")
    if gain is not None:
        split = ""
        if worked["short_term_gain"] is not None:
            split = f": short-term {say(worked['short_term_gain'])}, long-term {say(worked['long_term_gain'])}"
        rows.append(("Gain on it, oldest lots first", f"{'Loss' if gain < 0 else 'Gain'} about {say(abs(gain))} before fees{split}"))
    rows += [("Gain budget", gain_budget.said(b, say)) for b in plan["review"].get("gain_budget") or []]
    rows += frictions.card_rows(plan["review"].get("frictions"), say)
    rows += [(f"Review {f['symbol']}", f"Sold at a loss in {f['account']} on {f['on']}") for f in plan["review"]["flags"]]
    rows += [("Note", n) for n in [*(plan["review"].get("notes") or []), *(plan["review"].get("outside_target_market") or [])]]
    return rows
