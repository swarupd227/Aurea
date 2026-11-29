"""The trade blotter: what was traded, for whom, on whose say, and when it settles (L100 §6.1).

The book takes a trade on its trade date, as advisers' systems do, and the settlement date is worked out from the
market: T+1 or T+2 in business days. For an Indian firm those are weekdays less the holidays a person recorded from the circulars
(`market_holidays`, B-468): the exchange and settlement lists for a share, the fund list for a mutual fund order, and weekdays where
none is recorded, which the row says. Elsewhere they are weekdays, with public holidays not modelled. A date passing settles nothing by itself: an order
reads settled only where the book took its fills. One the venue filled and the book refused is a settlement break, never
settled, and is listed whatever its age because nothing else clears it. A filled order with no book entry on record
reads "not booked". A confirmation is a reference to an order and what
it filled at. On the paper venue that fill is a record, no market was reached, and the row says so.

Orders in one instrument on one side on one day, across accounts, are shown as a block, with the average price each
account was allocated at, so a fair allocation can be seen. Every order here says whether a proposal or a person's
direct order raised it, because the two are supervised differently.
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, market_holidays, markets, mf_orders
from app.aurea_core.orders import is_break
from app.aurea_core.billing import _mandate_households
from app.conduit.execution import venue_for_firm
from app.core.db import utcnow
from app.models.graph import Account, Household, Mandate
from app.models.enums import OrderStatus, SettlementStatus
from app.models.portfolio import Instrument
from app.models.tenant import Firm
from app.models.trading import Execution, Order

DEFAULT_DAYS = 30
SHOWN = 200


def settlement_date(trade_day: date, market, calendar: market_holidays.Calendar = market_holidays.WEEKDAYS) -> date:
    """Trade date plus the market's settlement days, counting the calendar's business days: weekdays unless one is given."""
    return calendar.add_open(trade_day, market.settle_days)


def settlement_calendar(calendars: market_holidays.Calendars, instrument) -> market_holidays.Calendar:
    """A mutual fund order settles on the funds' business days, anything else on the exchange's and the clearing corporation's."""
    return calendars.fund if mf_orders.is_fund(instrument) else calendars.settlement


def confirmation(order: Order, trade_day: date) -> str:
    return f"TC-{trade_day:%Y%m%d}-{str(order.id)[:6].upper()}"


def settlement_state(order: Order, *, fills_booked: bool, settles: date | None, today: date) -> str:
    """Where a filled order stands: "break", "not_booked", "settled" or "unsettled". `fills_booked`: every fill on
    record is on the book, which is how an order a product has filled only in part is read."""
    if is_break(order):
        return "break"
    on_book = str(order.settlement_status) == SettlementStatus.SETTLED or (str(order.status) != OrderStatus.FILLED and fills_booked)
    if not on_book:
        return "not_booked"
    return "settled" if settles and settles <= today else "unsettled"


async def for_firm(session: AsyncSession, firm_id: uuid.UUID, *, household_id: uuid.UUID | None = None, days: int = DEFAULT_DAYS) -> dict:
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    market = markets.for_firm(firm)
    since = utcnow() - timedelta(days=days)
    rows = list((await session.execute(select(Order).where(Order.firm_id == firm_id, Order.created_at >= since).order_by(Order.created_at.desc()).limit(SHOWN))).scalars().all())
    window = {o.id for o in rows}
    # A settlement break is open until someone resolves it, so it does not age off the blotter.
    rows += [o for o in (await session.execute(select(Order).where(Order.firm_id == firm_id, Order.settlement_status == SettlementStatus.FAILED)
                                               .order_by(Order.created_at.desc()))).scalars().all() if o.id not in window]
    fills_booked: dict = {}
    for order_id, done in (await session.execute(select(Execution.order_id, Execution.settled).where(
            Execution.firm_id == firm_id, Execution.order_id.in_([o.id for o in rows] or [uuid.uuid4()])))).all():
        fills_booked[order_id] = fills_booked.get(order_id, True) and bool(done)
    accounts = {a.id: a for a in (await session.execute(select(Account).where(Account.firm_id == firm_id))).scalars().all()}
    mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm_id))).scalars().all()
    owners = await _mandate_households(session, firm_id, list(mandates))
    names = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm_id))).scalars().all()}
    instruments = {i.id: i for i in (await session.execute(select(Instrument).where(Instrument.firm_id == firm_id))).scalars().all()}
    # A mutual fund order's order date and NAV date, apart (B-294): read for an Indian firm that holds a licence only, empty otherwise.
    mf = await mf_orders.for_blotter(session, firm, [o.id for o in rows])
    calendars = await market_holidays.standing(session, firm)
    venue = venue_for_firm(firm)
    # The product that owns the book (B-165) is not the paper venue, though it claims no market for itself either.
    paper = not venue.reaches_market and not getattr(venue, "platform", False)
    trades, groups = [], defaultdict(list)
    for o in rows:
        account = accounts.get(o.account_id)
        home = owners.get(account.mandate_id) if account else None
        if household_id is not None and home != household_id:
            continue
        inst = instruments.get(o.instrument_id)
        day = firm_time.today(firm, o.created_at)
        filled = float(o.filled_quantity or 0)
        price = float(o.avg_fill_price or 0)
        gross, fees = round(filled * price, 2), float(o.fees or 0)
        side = str(o.side)
        # With no market there is no rule to work a date from, and the row says nothing rather than a guess.
        calendar = settlement_calendar(calendars, inst)
        settles = settlement_date(day, market, calendar) if filled and market else None
        state = settlement_state(o, fills_booked=fills_booked.get(o.id, False), settles=settles, today=today) if filled else None
        row = {"id": str(o.id), "confirmation": confirmation(o, day) if filled else None, "trade_date": day.isoformat(), "settles_on": settles.isoformat() if settles else None,
               "settled": state == "settled", "settlement": state, "break_reason": o.rejected_reason if state == "break" else None, "in_window": o.id in window, "side": side, "symbol": inst.symbol if inst else "?", "quantity": filled or float(o.quantity), "price": price, "gross": gross, "fees": fees,
               "net": round(gross + fees if side == "buy" else gross - fees, 2), "realised_gain": float(o.realised_gain or 0) if side == "sell" and state in ("settled", "unsettled") else None, "status": str(o.status), "rejected_reason": o.rejected_reason,
               "account": account.name if account else None, "client": names.get(home), "household_id": str(home) if home else None, "source": "proposal" if o.recommendation_id else "direct", "reason": o.reason, "venue": o.venue,
               "mf": mf.get(str(o.id)),
               # What the settlement day rests on, and the recorded holidays it passed over (B-468).
               "settle_basis": calendar.said(day, settles) if settles else None,
               "holidays": calendar.passed_over(day + timedelta(days=1), settles) if settles else []}
        trades.append(row)
        if filled and row["in_window"]:
            groups[(day, row["symbol"], side)].append(row)
    blocks = []
    for (day, symbol, side), members in groups.items():
        if len({m["account"] for m in members}) < 2:
            continue
        units = sum(m["quantity"] for m in members)
        blocks.append({"trade_date": day.isoformat(), "symbol": symbol, "side": side, "accounts": len({m["account"] for m in members}), "units": units,
                       "average_price": round(sum(m["quantity"] * m["price"] for m in members) / units, 6) if units else 0.0, "same_price": len({m["price"] for m in members}) == 1})
    recent = [t for t in trades if t["in_window"]]
    return {"trades": trades, "blocks": sorted(blocks, key=lambda b: b["trade_date"], reverse=True), "paper_venue": paper, "as_of": today.isoformat(), "days": days,
            "settle_days": market.settle_days if market else None, "household_id": str(household_id) if household_id else None,
            "calendar": {"chip": calendars.settlement.chip(today), "said": calendars.settlement.said(today)},
            # Counts are over the window, except settlement breaks, which are counted whatever their age.
            "summary": {"trades": len(recent), "filled": sum(1 for t in recent if t["confirmation"]), "unsettled": sum(1 for t in recent if t["settlement"] == "unsettled"),
                        "settled": sum(1 for t in recent if t["settled"]), "settlement_breaks": sum(1 for t in trades if t["settlement"] == "break"),
                        "not_booked": sum(1 for t in recent if t["settlement"] == "not_booked"),
                        "direct": sum(1 for t in recent if t["source"] == "direct"), "nav_breaks": sum(1 for t in recent if (t["mf"] or {}).get("nav_state") == "differs"), "rejected": sum(1 for t in recent if t["status"] == "rejected"), "blocks": len(blocks)}}
