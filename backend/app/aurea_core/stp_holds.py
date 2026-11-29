"""The fund a running systematic transfer draws from (B-458).

A systematic transfer (`stp.py`) redeems units of one fund in one account every month on the client's signed
instruction. While one runs, the rebalancer trims no other money out of that holding and swaps it for nothing: the sale
is held back, and the proposal says so. A sale the IPS, an exclusion or a restriction requires still goes ahead, and is
said with what it leaves the transfer. A person's direct order is named and not blocked.

An STP runs while it has not been ended and a transfer date is still to come, one recorded to start later included. An
ended one, or one whose dates have all passed, holds nothing.

`running` and `sales` read the database and write nothing. This module imports nothing of the order path, so the order
guard's callers and the rebalancer can both read it.
"""
from __future__ import annotations

import uuid
from datetime import date
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, market_holidays, markets, pledges, sip
from app.models.graph import Account
from app.models.portfolio import Holding, Instrument
from app.models.stp import Stp
from app.models.tenant import Firm

UNITS = Decimal("0.001")        # fund units are three decimals, as `stp.py` redeems them
LABEL = "Systematic transfer"


async def running(session: AsyncSession, *, firm_id: uuid.UUID, account_ids, today: date) -> dict[tuple, list[dict]]:
    """The transfers still to come, by (account id, the instrument they draw from), the earliest first."""
    ids = list(account_ids)
    if not ids:
        return {}
    rows = (await session.execute(select(Stp).where(Stp.firm_id == firm_id, Stp.account_id.in_(ids), Stp.ended_on.is_(None))
                                  .order_by(Stp.day_of_month, Stp.created_at, Stp.id))).scalars().all()
    out: dict[tuple, list[dict]] = {}
    calendar = (await market_holidays.standing(session, await session.get(Firm, firm_id))).fund if rows else market_holidays.WEEKDAYS
    for row in rows:
        due = sip.upcoming(row, row.first_on, today, None, calendar)      # one waiting out a holiday still draws (B-468)
        if due is None:
            continue
        target = await session.get(Instrument, row.target_instrument_id)
        out.setdefault((row.account_id, row.source_instrument_id), []).append(
            {"stp_id": str(row.id), "into": target.symbol if target else "?", "amount": float(row.amount),
             "next": due.isoformat()})
    for found in out.values():
        found.sort(key=lambda t: t["next"])       # the sort is stable, so one day's transfers keep the order they run in
    return out


def said(transfers: list[dict], money) -> str:
    """What draws from a holding, in words."""
    return "; ".join(f"{money(t['amount'])} into {t['into']}, next {firm_time.spoken(date.fromisoformat(t['next']))}"
                     for t in transfers)


def _key(order: dict) -> tuple[uuid.UUID, uuid.UUID] | None:
    if str(order.get("side")) != "sell" or not order.get("account_id") or not order.get("instrument_id"):
        return None
    return uuid.UUID(str(order["account_id"])), uuid.UUID(str(order["instrument_id"]))


async def sales(session: AsyncSession, firm: Firm, orders: list[dict], *, today: date | None = None) -> list[dict]:
    """The sales among `orders` that take units of a holding a running transfer draws from: what each leaves, at the
    order's own price held flat, and whether the transfers still to come then find their units."""
    today = today or firm_time.today(firm)
    sold: dict[tuple, list] = {}
    for o in orders or []:
        key = _key(o)
        if key is None:
            continue
        entry = sold.setdefault(key, [Decimal(0), Decimal(0), o.get("symbol")])
        entry[0] += Decimal(str(o.get("quantity") or 0))
        entry[1] = Decimal(str(o.get("est_price") or 0))
    if not sold:
        return []
    accounts = [a for a, _ in sold]
    drawn = await running(session, firm_id=firm.id, account_ids=accounts, today=today)
    pledged = await pledges.pledged_map(session, firm.id, accounts) if drawn and pledges.in_force(firm) else {}
    out = []
    for key, (units, price, symbol) in sold.items():
        if key not in drawn:
            continue
        account_id, instrument_id = key
        held = (await session.execute(select(Holding.quantity).where(
            Holding.account_id == account_id, Holding.instrument_id == instrument_id))).scalar_one_or_none()
        # Units under a lien stay in the account and are not units a transfer may redeem.
        left = max(Decimal(str(held or 0)) - units - Decimal(str(pledged.get(key, 0))), Decimal(0))
        remaining, transfers = left, []
        for t in drawn[key]:
            needs = (Decimal(str(t["amount"])) / price).quantize(UNITS, rounding=ROUND_DOWN) if price > 0 else None
            misses = None if needs is None else needs > remaining
            if misses is False:
                remaining -= needs
            transfers.append({**t, "misses": misses})
        each = sum(Decimal(str(t["amount"])) for t in drawn[key])
        account = await session.get(Account, account_id)
        out.append({"symbol": symbol, "instrument_id": str(instrument_id), "account_id": str(account_id),
                    "account": account.name if account else None, "units_sold": float(units), "units_left": float(left),
                    # How many months of every transfer from it the units left would pay, at that price held flat.
                    "covers": int((left * price + Decimal("0.005")) // each) if price > 0 else None,
                    "transfers": transfers})
    return out


def sale_words(row: dict, money) -> str:
    """One required or direct sale, and what it leaves the transfers that draw from the holding."""
    units = f"{row['units_left']:,.3f}".rstrip("0").rstrip(".")
    head = f"{row['symbol']} sold from {row['account']}, leaving {units} units"
    parts = []
    for t in row["transfers"]:
        what = f"the transfer of {money(t['amount'])} into {t['into']} due {firm_time.spoken(date.fromisoformat(t['next']))}"
        if t["misses"] is None:
            parts.append(f"{what} is not assessed: the sale has no price")
        elif t["misses"]:
            parts.append(f"{what} will then miss")
        else:
            parts.append(f"{what} still finds its units")
    covers = row.get("covers")
    more = (f". What is left pays about {covers} month(s) of transfers at that price"
            if covers and not any(t["misses"] for t in row["transfers"]) else "")
    return f"{head}: {'; '.join(parts)}{more}."


def held_words(row: dict, money) -> str:
    """One sale the rebalancer held back."""
    return (f"{row['symbol']} held back from the sale ({money(row['value'])}): a running systematic transfer draws from it "
            f"({said(row['transfers'], money)}).")


async def refusals(session: AsyncSession, firm: Firm, recommendation, orders: list[dict], *, today: date | None = None) -> list[str]:
    """Why a proposal's orders may not be placed: the rebalancer's own sale, worked without a transfer that now draws
    from the holding. A sale it made as required carries `transfer_exempt`; one a person added by modifying the set is
    theirs, and is named on the card and not stopped."""
    proposed = {_key(o) for o in (recommendation.payload or {}).get("order_set") or [] if not o.get("transfer_exempt")} - {None}
    mine = [o for o in orders or [] if _key(o) in proposed]
    if not mine:
        return []
    drawn = await running(session, firm_id=firm.id, account_ids=[_key(o)[0] for o in mine],
                          today=today or firm_time.today(firm))
    money = markets.money_for(firm)
    return list(dict.fromkeys(
        f"{o['symbol']} is sold, and a running systematic transfer draws from it ({said(drawn[_key(o)], money)}); this set "
        "was not worked around it." for o in mine if _key(o) in drawn))


async def card_rows(session: AsyncSession, firm: Firm, payload: dict, orders: list[dict]) -> list[tuple[str, str]]:
    """What an approval card says: what the proposal held back, and what the sales it places leave a transfer today."""
    money = markets.money_for(firm)
    rows = [(LABEL, held_words(r, money)) for r in ((payload or {}).get("transfer_hold") or {}).get("held") or []]
    return rows + [(LABEL, sale_words(r, money)) for r in await sales(session, firm, orders)]
