"""Portfolio performance measurement (L100 §9, L200-5): a real time-weighted return, a
money-weighted return, and attribution that adds up to the headline.

What this replaces: the firm "TWR" was `(value of current holdings today - value of those
same holdings at the earliest stored price) / the latter`. Current quantities held
constant across the window, no sub-period linking, no trades, no income - survivorship-
biased by construction, and labelled time-weighted when it was not.

Method (stated once, because it shapes every number): the position in each instrument at
every month-end is rebuilt by rolling the order/dividend ledger backward from today's
holding, each month's return is `(V_end - V_start - flows + income) / (V_start + weighted
flows)` (Modified Dietz, flows weighted by days remaining), and the months are geometrically
linked. A buy is a flow INTO the securities sleeve, a sale a flow OUT of it.

What it cannot do, and says so in `disclosures` rather than papering over:
  - Securities only. Cash is excluded: the platform records no cash-balance history.
  - No external cash flows. Deposits and withdrawals are not recorded anywhere, so a
    client's own contributions cannot be separated from performance beyond what trades show.
  - Gross of fees. Fee data is not reliably linked per account.
  - The money-weighted return is struck on every dated amount from the window's first measured month, a month that
    measures nothing included (a month sold out of or bought back into moved money). What a person is shown, XIRR and
    TWRR labelled, annualised from a year and never under one, and when the firm's return policy shows neither, is
    `return_measures.py` (B-507).
  - Prices are monthly closes. A synthetic price is named, an instrument with no price
    history is held flat and named, and the window ends at the last price on file.
  - A month-end is measured when every holding held that day has a close for it. A holding whose history starts late or has
    ended limits the window, and `window_limited_by` names it; one sold or not yet bought that day limits nothing.
  - A transfer of a position booked with no value (no price on the day) is not a flow of nothing: the holding is left out of
    the month it moved, named in `left_out`, and no money-weighted return is given. Both sides of a move between accounts
    measured together cancel, and nothing is left out.
  - A posted split moves units at no flow from its ex date (B-505). A close stored before the ex date, or by a source that
    never restates (AMFI, a stated valuation), stands on the old shares; one the price feed stored from the ex date on is
    read as restated by the feed onto the new shares. Where nothing shows which, the holding is left out of the month.
  - Corporate actions posted for a direct holder (B-469) move units as the book did: bonus
    shares at no flow from the ex date, demerged shares as value leaving the parent for the
    resulting company at its price that day, allotted and reinvested units as purchases,
    accepted shares as sales. Prices around a bonus or demerger are read as stored (a history
    fetched after the event may already be adjusted), and those instruments are named.

A reader that states a figure for whole calendar months (a PMS quarter and its fee, B-500) asks with `whole_months`: a monthly
history bar, stored dated the first and carrying its month's close, is then dated at the month's end if it was fetched after
that month ended, and the result also says which price stood under each holding on each period's boundary (`marks`) and which
holdings are held flat (`flat`).
"""
from __future__ import annotations

import uuid
from bisect import bisect_left
from collections import defaultdict
from datetime import date, timedelta
from types import SimpleNamespace

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.aurea_core.pricing import month_end_points, price_basis
from app.core.db import utcnow
from app.models.corporate_actions import SPLIT_SHARES, CorporateAction, CorporateActionEntitlement
from app.models.enums import AssetClass
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.portfolio import (
    Holding, Instrument, ModelPortfolio, Price, TaxLot, Transaction,
)

_EPS = 1e-9
_SNAP_DAYS = 5   # month-end closes of different exchanges can sit several days apart around holidays
_INCOME_TYPES = {"dividend", "distribution", "rights_renounced"}
_BOUGHT = ("buy", "transfer_in", "rights_allotment", "idcw_units")
_SOLD = ("sell", "transfer_out", "buyback", "open_offer")
_MONTHLY_BARS = "yahoo_history"     # every writer of this source asks the feed for monthly bars
_RESTATES = ("yahoo", _MONTHLY_BARS)            # the price feed restates earlier closes onto the shares after a split
_NEVER_RESTATES = ("amfi", "declared_valuation")  # a NAV or a stated valuation stands as it was given for its day


def _month_end(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def _bars_at_month_end(prices, raw: dict, basis_on: dict, row_of: dict) -> None:
    """Dates each monthly bar at its month's end, where it was fetched after the month ended and is the month's only price.
    One fetched inside its month carries a part month and keeps its date."""
    for p in prices:
        if p.source != _MONTHLY_BARS or p.as_of.day != 1:
            continue
        end = _month_end(p.as_of)
        points = raw[p.instrument_id]
        if p.created_at is None or p.created_at.date() <= end:
            continue
        if any(d != p.as_of and (d.year, d.month) == (end.year, end.month) for d in points):
            continue
        points[end] = points.pop(p.as_of)
        basis_on[(p.instrument_id, end)] = basis_on[(p.instrument_id, p.as_of)]
        row_of[(p.instrument_id, end)] = p


def _f(x) -> float:
    return float(x or 0)


def _share_basis(row: Price, day: date, ex: date) -> str | None:
    """Whether the close standing for `day` is on the shares before a split with this ex date ("old") or after it ("new");
    None where nothing shows which."""
    if day >= ex:
        return "new"
    stored = [t.date() for t in (row.created_at, row.updated_at) if t is not None]
    if not stored:
        return None
    if row.source in _RESTATES and max(stored) >= ex:
        return "new"
    return "old" if max(stored) < ex or row.source in _NEVER_RESTATES else None


async def _splits_without_a_line(session: AsyncSession, firm_id: uuid.UUID, account_ids: list, written: set) -> list[dict]:
    """Splits posted to these accounts before a posting wrote its ledger line (B-505), read from the posted entitlement:
    the units it added, its ratio and the event's own dates. Nothing is written."""
    rows = (await session.execute(
        select(CorporateActionEntitlement, CorporateAction)
        .join(CorporateAction, CorporateAction.id == CorporateActionEntitlement.corporate_action_id)
        .where(CorporateActionEntitlement.firm_id == firm_id, CorporateActionEntitlement.account_id.in_(account_ids),
               CorporateActionEntitlement.status.in_(("posted", "verified", "claim_raised")),
               CorporateAction.action_type.in_(("split", "reverse_split")))
    )).all()
    out = []
    for row, action in rows:
        ratio = _f((row.cost_basis_adjustment or {}).get("ratio"))
        if str(row.id) in written or row.posted_at is None or row.share_amount is None or ratio <= 0:
            continue
        done = row.posted_at.date()
        day = min(action.ex_date or action.record_date or action.payable_date or done, done)
        out.append({"account_id": row.account_id, "instrument_id": action.instrument_id, "day": day,
                    "added": _f(row.share_amount), "ratio": ratio, "restated_through": done})
    return out


def _calendar(reference: list[date], sorted_dates: dict) -> list[date]:
    """The month-ends to try: the longest history's, and the months before it begins or after it ends that another holding
    has, so a history that ended or started late does not by itself end the window."""
    outside: dict[tuple[int, int], date] = {}
    for ds in sorted(sorted_dates.values(), key=lambda ds: (len(ds), ds[-1])):     # the longest history that has the month names its day
        for d in ds:
            if (reference[0] - d).days > _SNAP_DAYS or (d - reference[-1]).days > _SNAP_DAYS:
                outside[(d.year, d.month)] = d
    out = list(reference)
    for d in sorted(outside.values()):
        if all(abs((d - x).days) > _SNAP_DAYS for x in out):
            out.append(d)
    return sorted(out)


def _window_limits(grid: list[date], blocked: list[tuple], symbol, sorted_dates: dict) -> list[dict]:
    """Which holdings had no close on month-ends that were not measured: the one just before the window, the one just
    after it and any inside it."""
    if len(grid) < 2:
        found = [("all", blocked)]
    else:
        found = [("start", [b for b in blocked if b[0] < grid[0]][-1:]),
                 ("end", [b for b in blocked if b[0] > grid[-1]][:1]),
                 ("inside", [b for b in blocked if grid[0] < b[0] < grid[-1]])]
    out = []
    for edge, rows in found:
        months: dict = defaultdict(list)
        for day, missing in rows:
            for iid in missing:
                months[iid].append(day)
        out += [{"symbol": symbol(iid), "edge": edge, "months": len(days), "no_price_at": days[0].isoformat(),
                 "first_price": sorted_dates[iid][0].isoformat(), "last_price": sorted_dates[iid][-1].isoformat()}
                for iid, days in sorted(months.items(), key=lambda kv: symbol(kv[0]))]
    return out


def _empty(account_value: float = 0.0, **disclosure) -> dict:
    return {
        "twr": None, "mwr": None, "start": None, "end": None, "months": 0, "periods": [],
        "start_value": 0.0, "end_value": 0.0, "attribution": [],
        "account_value": round(account_value, 2),
        "disclosures": {"scope": "securities_only", "gross_of_fees": True,
                         "external_cash_flows_recorded": False, "synthetic_price_symbols": [],
                         "declared_price_symbols": [],
                         "unpriced_flat_symbols": [], "ledger_gap_lots": 0, "periods_skipped": 0,
                         "as_of": None, "stale_days": None, **disclosure},
    }


def _irr(cashflows: list[tuple[date, float]], basis: float = 365.0) -> float | None:
    """Internal rate of return by bisection, a year by default (`basis` is the days one unit of the rate covers);
    None when no sign change exists."""
    if len(cashflows) < 2:
        return None
    t0 = cashflows[0][0]

    def npv(rate: float) -> float:
        return sum(cf / (1.0 + rate) ** ((d - t0).days / basis) for d, cf in cashflows)

    lo, hi = -0.99, 10.0
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo == 0:
        return lo
    if f_hi == 0:
        return hi
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if abs(f_mid) < 1e-9:
            return mid
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


async def read_ledger(session: AsyncSession, account_ids: list[uuid.UUID], *, firm_id: uuid.UUID,
                      shares: dict[uuid.UUID, float] | None = None) -> SimpleNamespace:
    """What is held today in these accounts and every dated movement of units and money behind it, as the engine reads it.
    `shares` takes a pro-rata part of an account (a goal's recorded share of it): its units and money, scaled."""
    holdings = (await session.execute(
        select(Holding).where(Holding.firm_id == firm_id, Holding.account_id.in_(account_ids))
    )).scalars().all()
    txns = (await session.execute(
        select(Transaction).where(Transaction.firm_id == firm_id, Transaction.account_id.in_(account_ids))
    )).scalars().all()
    weight = (lambda account_id: shares.get(account_id, 1.0)) if shares else (lambda account_id: 1.0)
    account_value = sum(_f(h.market_value) * weight(h.account_id) for h in holdings)

    holding_by_id = {h.id: h for h in holdings}
    lots = (await session.execute(
        select(TaxLot).where(TaxLot.holding_id.in_(list(holding_by_id)))
    )).scalars().all() if holding_by_id else []

    q_now: dict[uuid.UUID, float] = defaultdict(float)
    mv_now: dict[uuid.UUID, float] = defaultdict(float)
    for h in holdings:
        q_now[h.instrument_id] += _f(h.quantity) * weight(h.account_id)
        mv_now[h.instrument_id] += _f(h.market_value) * weight(h.account_id)

    # Ledger events per instrument: (date, signed quantity, flow into the sleeve).
    events: dict[uuid.UUID, list[tuple[date, float, float]]] = defaultdict(list)
    income: dict[uuid.UUID, list[tuple[date, float]]] = defaultdict(list)
    buy_qty: dict[tuple, float] = defaultdict(float)
    demergers: list = []
    adjusted: set[uuid.UUID] = set()     # instruments a bonus or demerger touched
    splits: dict[uuid.UUID, set[tuple[date, float]]] = defaultdict(set)     # (ex date, new units per old)
    restated: dict[tuple, list[tuple[date, float]]] = defaultdict(list)     # per account: lots acquired to a day, restated by
    unvalued_moves: dict[tuple, float] = defaultdict(float)                 # (instrument, day): units transferred with no value
    split_lines: set[str] = set()
    unread: list[tuple] = []     # (instrument, day, kind): ledger lines naming an instrument that are read as no money flow
    uncosted: list[tuple] = []   # (instrument, day): units acquired with no money on file

    def split(account_id, iid, day: date, added: float, ratio: float, through: date) -> None:
        events[iid].append((day, added, 0.0))
        if ratio > 0:
            splits[iid].add((day, ratio))
            restated[(account_id, iid)].append((through, ratio))

    for t in txns:
        if t.instrument_id is None:
            continue
        kind = str(t.txn_type).lower()
        w = weight(t.account_id)
        qty, amount = _f(t.quantity) * w, _f(t.amount) * w
        if kind == "bonus_shares":
            ex = (t.lineage or {}).get("ex_date")
            events[t.instrument_id].append((date.fromisoformat(ex) if ex else t.trade_date, qty, 0.0))
            buy_qty[(t.account_id, t.instrument_id, t.trade_date)] += qty
            adjusted.add(t.instrument_id)
        elif kind == SPLIT_SHARES:
            line = t.lineage or {}
            through = line.get("restated_through")
            split(t.account_id, t.instrument_id, t.trade_date, qty, _f(line.get("ratio")),
                  date.fromisoformat(through) if through else t.trade_date)
            split_lines.add(str(line.get("entitlement_id")))
        elif (kind in ("transfer_in", "transfer_out") and _f(t.quantity) and not _f(t.amount)
              and (not _f(t.price) or _f(t.quantity) * _f(t.price) >= 0.01)):
            # The units moved; what they were worth is not on file, which is not the same as nothing.
            moved = qty if kind == "transfer_in" else -qty
            events[t.instrument_id].append((t.trade_date, moved, 0.0))
            unvalued_moves[(t.instrument_id, t.trade_date)] += moved
            if moved > 0:
                buy_qty[(t.account_id, t.instrument_id, t.trade_date)] += moved
        elif kind == "demerger_shares":
            demergers.append(t)
            # Its lots keep the parent's dates: they are not purchases the ledger missed.
            for part in (t.lineage or {}).get("lots") or []:
                buy_qty[(t.account_id, t.instrument_id, date.fromisoformat(part["acquired_on"]))] += _f(part["quantity"]) * w
        elif kind in _BOUGHT:
            events[t.instrument_id].append((t.trade_date, qty, amount))
            buy_qty[(t.account_id, t.instrument_id, t.trade_date)] += qty
            if qty and not amount:
                uncosted.append((t.instrument_id, t.trade_date))
        elif kind in _SOLD:
            events[t.instrument_id].append((t.trade_date, -qty, -amount))
        elif kind in _INCOME_TYPES:
            income[t.instrument_id].append((t.trade_date, amount))
        elif qty or amount:
            # Other transaction types (capital calls etc.) are not modelled as sleeve flows.
            unread.append((t.instrument_id, t.trade_date, kind))

    for found in await _splits_without_a_line(session, firm_id, account_ids, split_lines):
        split(found["account_id"], found["instrument_id"], found["day"], found["added"] * weight(found["account_id"]),
              found["ratio"], found["restated_through"])

    # A tax lot with no matching buy in the ledger is a purchase the ledger never recorded.
    # It still moved the position, so it is dated by the lot - and counted in the disclosure.
    lot_qty: dict[tuple, float] = defaultdict(float)
    lot_cost: dict[tuple, float] = defaultdict(float)
    for lot in lots:
        h = holding_by_id[lot.holding_id]
        key = (h.account_id, h.instrument_id, lot.acquired_on)
        lot_qty[key] += _f(lot.quantity) * weight(h.account_id)
        lot_cost[key] += _f(lot.quantity) * weight(h.account_id) * _f(lot.cost_per_unit)
    gap_dates: list[date] = []
    gaps: dict[uuid.UUID, int] = defaultdict(int)
    for key, qty in lot_qty.items():
        account_id, iid, acquired = key
        # A split restated the lots it reached: they are compared with the ledger in the units they were bought in.
        factor = 1.0
        for through, ratio in restated.get((account_id, iid), []):
            if acquired <= through:
                factor *= ratio
        qty /= factor
        gap = qty - buy_qty.get(key, 0.0)
        if gap > 2e-6 / min(factor, 1.0):
            avg_cost = lot_cost[key] / qty if qty else 0.0
            events[iid].append((acquired, gap, gap * avg_cost))
            gap_dates.append(acquired)
            gaps[iid] += 1
            if avg_cost <= 0:
                uncosted.append((iid, acquired))

    return SimpleNamespace(account_value=account_value, q_now=q_now, mv_now=mv_now, events=events, income=income,
                           demergers=demergers, adjusted=adjusted, splits=splits, unvalued_moves=unvalued_moves,
                           gap_dates=gap_dates, gaps=gaps, unread=unread, uncosted=uncosted, weight=weight)


async def performance_for_accounts(
    session: AsyncSession, account_ids: list[uuid.UUID], *, firm_id: uuid.UUID, whole_months: bool = False,
    shares: dict[uuid.UUID, float] | None = None, with_flows: bool = False,
) -> dict:
    """TWR, MWR and attribution for the combined securities held in these accounts (`shares`: pro-rata parts of them).
    `with_flows` also returns `flows`, every dated amount the money-weighted return is struck on as the investor sees it,
    and `part_history`, why a figure over this window would not stand on the whole of what was held and moved (B-507)."""
    def extra(flows=(), part=(), monthly=()) -> dict:
        return {"flows": list(flows), "part_history": list(part), "monthly": list(monthly)} if with_flows else {}

    if not account_ids:
        return {**_empty(), **extra()}

    led = await read_ledger(session, account_ids, firm_id=firm_id, shares=shares)
    account_value, q_now, mv_now, events, income = led.account_value, led.q_now, led.mv_now, led.events, led.income
    demergers, adjusted, splits = led.demergers, led.adjusted, led.splits
    unvalued_moves, gap_dates = led.unvalued_moves, led.gap_dates

    parents = {uuid.UUID(t.lineage["from_instrument_id"]) for t in demergers if (t.lineage or {}).get("from_instrument_id")}
    instrument_ids = set(q_now) | set(events) | set(income) | {t.instrument_id for t in demergers} | parents
    instruments = {
        i.id: i for i in (await session.execute(
            select(Instrument).where(Instrument.id.in_(instrument_ids))
        )).scalars().all()
    } if instrument_ids else {}

    prices = (await session.execute(
        select(Price).where(Price.instrument_id.in_(instrument_ids)).order_by(Price.as_of.asc())
    )).scalars().all() if instrument_ids else []
    raw: dict[uuid.UUID, dict[date, float]] = defaultdict(dict)
    basis_on: dict[tuple[uuid.UUID, date], str] = {}
    row_of: dict[tuple[uuid.UUID, date], Price] = {}
    for p in prices:
        raw[p.instrument_id][p.as_of] = _f(p.close)
        basis_on[(p.instrument_id, p.as_of)] = price_basis(p.source, p.is_real)
        row_of[(p.instrument_id, p.as_of)] = p
    if whole_months:
        _bars_at_month_end(prices, raw, basis_on, row_of)
    # Demerged shares carry their value out of the parent and into the resulting company, at its first price from the day.
    unvalued: set[uuid.UUID] = set()
    for t in demergers:
        parent = (t.lineage or {}).get("from_instrument_id")
        price = next((raw[t.instrument_id][d] for d in sorted(raw.get(t.instrument_id, {}))
                      if t.trade_date <= d <= t.trade_date + timedelta(days=_SNAP_DAYS * 6)), None)
        units = _f(t.quantity) * led.weight(t.account_id)
        value = units * price if price is not None else 0.0
        events[t.instrument_id].append((t.trade_date, units, value))
        adjusted.add(t.instrument_id)
        if parent:
            events[uuid.UUID(parent)].append((t.trade_date, 0.0, -value))
            adjusted.add(uuid.UUID(parent))
        if price is None:
            unvalued.add(t.instrument_id)
    # Prices are stored daily; this engine reads them monthly. Counting days as months would
    # scale every return series and the composites' "months of history" by about twenty.
    closes: dict[uuid.UUID, dict[date, float]] = {iid: month_end_points(pts) for iid, pts in raw.items()}
    # Synthetic only if a point actually USED is - an old synthetic row that real history has
    # since replaced must not brand the instrument forever.
    synthetic: set[uuid.UUID] = {iid for iid, pts in closes.items()
                                 if any(basis_on[(iid, d)] == "synthetic" for d in pts)}
    # A private fund's stated valuation is not a market price, but it is not invented either:
    # it is named for what it is.
    declared: set[uuid.UUID] = {iid for iid, pts in closes.items()
                                if any(basis_on[(iid, d)] == "declared" for d in pts)}

    def symbol(iid) -> str:
        i = instruments.get(iid)
        return i.symbol if i else str(iid)[:8]

    priced = [iid for iid in instrument_ids if len(closes.get(iid, {})) >= 2]
    unpriced = [iid for iid in instrument_ids if iid not in priced and mv_now.get(iid, 0.0) > 0]
    flat_value = {iid: mv_now[iid] for iid in unpriced}

    base_disclosure = {
        "synthetic_price_symbols": sorted(symbol(i) for i in priced if i in synthetic),
        "declared_price_symbols": sorted(symbol(i) for i in priced if i in declared),
        "unpriced_flat_symbols": sorted(symbol(i) for i in unpriced),
        "ledger_gap_lots": 0,
    }
    if adjusted:
        base_disclosure["corporate_action_symbols"] = sorted(symbol(i) for i in adjusted)
    if unvalued:
        base_disclosure["demerger_unvalued_symbols"] = sorted(symbol(i) for i in unvalued)
    if not priced:
        return {**_empty(account_value, **base_disclosure), **extra()}

    # One common calendar to value every position on. Exchanges stamp a month's first close
    # a day apart (a NZ stock lands on the 31st, a US one on the 1st), so each instrument's
    # close is matched to the nearest date within a few days rather than demanding an exact
    # match - which would leave any household holding a NZ and a US stock unmeasurable.
    sorted_dates = {iid: sorted(closes[iid]) for iid in priced}

    def snap(iid, g: date) -> date | None:
        ds = sorted_dates[iid]
        i = bisect_left(ds, g)
        best = None
        for j in (i - 1, i):
            if 0 <= j < len(ds):
                gap = abs((ds[j] - g).days)
                if gap <= _SNAP_DAYS and (best is None or gap < best[0]):
                    best = (gap, ds[j])
        return best[1] if best else None

    def qty_at(iid, d: date) -> float:
        q = q_now.get(iid, 0.0)
        for ed, sq, _ in events.get(iid, []):
            if ed > d:
                q -= sq
        return max(q, 0.0)

    # The longest history sets the calendar. (It used to be the most COMMON exact date list,
    # which only worked while instruments shared dates; month-end closes fall on different
    # trading days, so every list is unique and "most common" would pick one arbitrarily.)
    reference = max(sorted_dates.values(), key=lambda ds: (len(ds), ds[-1]))
    grid: list[date] = []
    blocked: list[tuple[date, list]] = []      # month-ends not measured, and the holdings with no close for them
    px: dict[uuid.UUID, dict[date, float]] = {iid: {} for iid in priced}
    used: dict[uuid.UUID, dict[date, date]] = {iid: {} for iid in priced}      # the day of the close that stood for each grid date
    for g in _calendar(reference, sorted_dates):
        snapped = {iid: snap(iid, g) for iid in priced}
        held = [iid for iid in priced if qty_at(iid, g) > _EPS]
        missing = [iid for iid in held if snapped[iid] is None]
        # With nothing held that day, every history has to reach it.
        if not missing and (held or all(v is not None for v in snapped.values())):
            grid.append(g)
            for iid, v in snapped.items():
                if v is not None:
                    px[iid][g] = closes[iid][v]
                    used[iid][g] = v
        elif missing:
            blocked.append((g, missing))

    limits = _window_limits(grid, blocked, symbol, sorted_dates)
    if limits:
        base_disclosure["window_limited_by"] = limits
    if len(grid) < 2:
        return {**_empty(account_value, **base_disclosure), **extra()}
    # Only a purchase inside the measured window matters; seed lots predate the ledger by design.
    base_disclosure["ledger_gap_lots"] = sum(1 for d in gap_dates if grid[0] < d <= grid[-1])

    def units_at(iid, g: date) -> float | None:
        """What is held at a grid date, in the units its close is struck in; None where a split leaves that unknown."""
        q = qty_at(iid, g)
        if q <= _EPS:
            return 0.0
        for ex, ratio in splits.get(iid, ()):
            side = _share_basis(row_of[(iid, used[iid][g])], used[iid][g], ex)
            if side is None:
                return None
            if side != ("new" if g >= ex else "old"):
                q = q * ratio if side == "new" else q / ratio
        return q

    def asset_class(iid) -> str:
        i = instruments.get(iid)
        return i.asset_class if i and i.asset_class else "multi_asset"

    periods: list[dict] = []
    monthly: list[dict] = []
    factor = 1.0
    contribution: dict[str, float] = defaultdict(float)
    class_factor: dict[str, float] = defaultdict(lambda: 1.0)
    dated: list[tuple[date, float, str]] = []     # the investor's dated amounts: opening, trades, income, closing
    skipped = 0
    left_out: list[dict] = []

    for a, b in zip(grid, grid[1:]):
        span = max((b - a).days, 1)
        by_class: dict[str, dict[str, float]] = defaultdict(
            lambda: {"va": 0.0, "vb": 0.0, "f": 0.0, "wf": 0.0, "inc": 0.0})
        period_flows: list[tuple[date, float, str]] = []
        left_before = len(left_out)
        for iid in priced:
            held_a, held_b = units_at(iid, a), units_at(iid, b)
            moved = sorted(d for (i, d), q in unvalued_moves.items() if i == iid and a < d <= b and abs(q) > 1e-6)
            why = (f"transferred on {', '.join(d.isoformat() for d in moved)} with no price" if moved
                   else "split: the shares an earlier price stands on are not shown" if held_a is None or held_b is None
                   else None)
            if why:
                left_out.append({"symbol": symbol(iid), "start": a.isoformat(), "end": b.isoformat(), "reason": why})
                continue
            c = by_class[asset_class(iid)]
            c["va"] += held_a * px[iid][a] if held_a else 0.0
            c["vb"] += held_b * px[iid][b] if held_b else 0.0
            for ed, _, flow in events.get(iid, []):
                if a < ed <= b:
                    c["f"] += flow
                    c["wf"] += flow * (b - ed).days / span
                    period_flows.append((ed, flow, "trade"))
            for idt, amt in income.get(iid, []):
                if a < idt <= b:
                    c["inc"] += amt
                    period_flows.append((idt, -amt, "income"))
        for iid in unpriced:
            c = by_class[asset_class(iid)]
            c["va"] += flat_value[iid]
            c["vb"] += flat_value[iid]

        va = sum(c["va"] for c in by_class.values())
        vb = sum(c["vb"] for c in by_class.values())
        f_tot = sum(c["f"] for c in by_class.values())
        wf = sum(c["wf"] for c in by_class.values())
        inc = sum(c["inc"] for c in by_class.values())
        denom = va + wf
        # Investor's view: money into the sleeve is an outflow, proceeds and income come back. Once the window has begun
        # every dated flow counts, in a month that measures nothing too: a month sold out of or bought back into moved money.
        moved = [(d, -flow, kind) for d, flow, kind in period_flows]
        started = bool(dated)
        if started:
            dated.extend(moved)
        if denom <= _EPS:
            skipped += len(left_out) == left_before  # no capital invested yet - there is nothing to measure a return on
            continue

        gain = vb - va - f_tot + inc
        r = gain / denom
        for cls, c in by_class.items():
            contribution[cls] += ((c["vb"] - c["va"] - c["f"] + c["inc"]) / denom) * factor
            cdenom = c["va"] + c["wf"]
            if cdenom > _EPS:
                class_factor[cls] *= 1.0 + (c["vb"] - c["va"] - c["f"] + c["inc"]) / cdenom
        factor *= 1.0 + r
        monthly.append({"start": a.isoformat(), "end": b.isoformat(), "return": r, "base": denom})    # for net of fees

        if not started:
            dated.extend([(a, -va, "opening"), *moved])
        periods.append({"start": a.isoformat(), "end": b.isoformat(),
                        "start_value": round(va, 2), "end_value": round(vb, 2),
                        "net_flow": round(f_tot, 2), "income": round(inc, 2),
                        "return": round(r, 6)})

    if left_out:
        base_disclosure["left_out"] = left_out
    if not periods:
        return {**_empty(account_value, periods_skipped=skipped, **base_disclosure), **extra()}

    end_date = date.fromisoformat(periods[-1]["end"])
    start_date = date.fromisoformat(periods[0]["start"])
    # The currencies of what the window measured. Nothing is converted, and a benchmark answers to them (B-503).
    counted = set(unpriced) | {
        iid for iid in priced
        if any(qty_at(iid, g) > _EPS for g in grid if start_date <= g <= end_date)
        or any(start_date < e[0] <= end_date for e in [*events.get(iid, []), *income.get(iid, [])])}
    split_in = sorted({symbol(i) for i in priced for ex, _ in splits.get(i, ()) if start_date < ex})
    if split_in:
        base_disclosure["split_symbols"] = split_in
    base_disclosure["currencies"] = sorted({instruments[i].currency for i in counted if i in instruments and instruments[i].currency})
    dated = sorted((x for x in dated if x[0] <= end_date), key=lambda x: x[0])
    dated.append((end_date, periods[-1]["end_value"], "closing"))
    # a holding left out of a month leaves the money flows incomplete
    irr = None if left_out else _irr([(d, amount) for d, amount, _ in dated])
    mwr = None
    if irr is not None:
        years = max((end_date - start_date).days, 1) / 365.0
        mwr = {"period": round((1.0 + irr) ** years - 1.0, 4), "annualised": round(irr, 4)}

    weights_total = sum(mv_now.values()) or 1.0
    class_mv: dict[str, float] = defaultdict(float)
    for iid, mv in mv_now.items():
        class_mv[asset_class(iid)] += mv
    attribution = [
        {"asset_class": cls, "contribution": round(contribution[cls], 4),
         "class_return": round(class_factor[cls] - 1.0, 4) if cls in class_factor else None,
         "weight": round(class_mv.get(cls, 0.0) / weights_total, 4)}
        for cls in sorted(contribution, key=lambda c: -contribution[c])
    ]

    boundaries: dict = {}
    if whole_months:
        marks: dict[str, list[dict]] = {}
        for iso in sorted({d for p in periods for d in (p["start"], p["end"])}):
            g = date.fromisoformat(iso)
            marks[iso] = [{"symbol": symbol(iid), "on": used[iid][g].isoformat(), "basis": basis_on[(iid, used[iid][g])]}
                          for iid in priced if qty_at(iid, g) > _EPS]
            # Held that day, with too little history to price and nothing held now: no value was counted for it.
            marks[iso] += [{"symbol": symbol(iid), "on": None, "basis": None}
                           for iid in instrument_ids if iid not in priced and iid not in unpriced and qty_at(iid, g) > _EPS]
        boundaries = {"marks": marks, "flat": [
            {"symbol": symbol(iid), "basis": basis_on[(iid, max(closes[iid]))] if closes.get(iid) else None} for iid in unpriced]}

    part: list[str] = []
    if with_flows:
        def inside(day: date) -> bool:
            return start_date < day <= end_date

        if unpriced:
            part.append(f"held flat, no price history: {', '.join(sorted(symbol(i) for i in unpriced))}")
        missed = sorted({symbol(i) for i in instrument_ids if i not in priced and i not in unpriced
                         and any(inside(e[0]) for e in [*events.get(i, []), *income.get(i, [])])})
        if missed:
            part.append(f"traded with no price history: {', '.join(missed)}")
        lines = sorted({f"{symbol(i)} ({kind.replace('_', ' ')})" for i, day, kind in led.unread if inside(day)})
        if lines:
            part.append(f"ledger lines not read as money flows: {', '.join(lines)}")
        free = sorted({symbol(i) for i, day in led.uncosted if inside(day)})
        if free:
            part.append(f"acquired with no cost on file: {', '.join(free)}")
        if unvalued:
            part.append(f"demerged shares with no price: {', '.join(sorted(symbol(i) for i in unvalued))}")
        if left_out:
            part.append(f"left out of a month: {', '.join(sorted({x['symbol'] for x in left_out}))}")

    return {
        **boundaries,
        **extra(({"on": d.isoformat(), "amount": round(amount, 2), "kind": kind} for d, amount, kind in dated), part, monthly),
        "twr": round(factor - 1.0, 4), "mwr": mwr,
        "start": periods[0]["start"], "end": periods[-1]["end"], "months": len(periods),
        "periods": periods, "start_value": periods[0]["start_value"],
        "end_value": periods[-1]["end_value"], "attribution": attribution,
        "account_value": round(account_value, 2),
        "disclosures": {
            "scope": "securities_only", "gross_of_fees": True, "external_cash_flows_recorded": False,
            **base_disclosure, "periods_skipped": skipped, "as_of": periods[-1]["end"],
            "stale_days": (await firm_time.today_of(session, firm_id) - end_date).days,
        },
    }


async def account_performance(session: AsyncSession, account_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict:
    return await performance_for_accounts(session, [account_id], firm_id=firm_id)


async def household_account_ids(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> list[uuid.UUID] | None:
    """Accounts under every person and entity in the household; None if it is not this firm's."""
    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm_id:
        return None
    persons = (await session.execute(
        select(Person).where(Person.firm_id == firm_id, Person.household_id == household_id)
    )).scalars().all()
    entities = (await session.execute(
        select(LegalEntity).where(LegalEntity.firm_id == firm_id, LegalEntity.household_id == household_id)
    )).scalars().all()
    conds = []
    if persons:
        conds.append(Mandate.person_id.in_([p.id for p in persons]))
    if entities:
        conds.append(Mandate.entity_id.in_([e.id for e in entities]))
    if not conds:
        return []
    mandate_ids = [m.id for m in (await session.execute(
        select(Mandate).where(Mandate.firm_id == firm_id, or_(*conds))
    )).scalars().all()]
    if not mandate_ids:
        return []
    return [a.id for a in (await session.execute(
        select(Account).where(Account.firm_id == firm_id, Account.mandate_id.in_(mandate_ids))
    )).scalars().all()]


# ── Benchmarks ────────────────────────────────────────────────────────────────
# A benchmark is one symbol ("SPY") or a fixed-weight blend ("SPY:0.7,AGG:0.3"). A blend's return
# is the weighted sum of its parts' returns over the window: weights set at the start and not
# rebalanced - the same arithmetic as holding the parts from the start date.
#
# Like with like (B-503): a benchmark is measured only in the holdings' one currency and on a close within a few days
# of each end of the window, and it says what it is (price only or total return, `aurea_core/benchmarks.py`) and the
# days its closes stand for. The portfolio's return counts income, so alpha stands only beside a recorded total return
# that covers every account in the figure, with no synthetic or flat-held price on either side.

GROWTH_PROXY, DEFENSIVE_PROXY = "SPY", "AGG"
_DEFENSIVE = {AssetClass.FIXED_INCOME.value, AssetClass.CASH.value}


def parse_benchmark(spec: str | None) -> list[tuple[str, float]]:
    if not spec:
        return []
    parts = []
    for piece in spec.split(","):
        sym, _, w = piece.strip().partition(":")
        if sym:
            parts.append((sym.strip(), float(w) if w else 1.0))
    total = sum(w for _, w in parts)
    return [(s, w / total) for s, w in parts] if total > 0 else []


def format_benchmark(parts: list[tuple[str, float]]) -> str | None:
    """Merge, round to whole per cent and write a spec back; one part is just its symbol."""
    merged: dict[str, float] = defaultdict(float)
    for sym, w in parts:
        merged[sym] += w
    total = sum(merged.values())
    if total <= 0:
        return None
    pcts = {s: round(100 * w / total) for s, w in merged.items() if round(100 * w / total) > 0}
    if len(pcts) == 1:
        return next(iter(pcts))
    return ",".join(f"{s}:{p / 100:g}" for s, p in sorted(pcts.items(), key=lambda kv: (-kv[1], kv[0])))


def benchmark_label(spec: str | None) -> str | None:
    """How people read a benchmark: "70% SPY / 30% AGG", or just "SPY"."""
    parts = parse_benchmark(spec)
    if len(parts) <= 1:
        return parts[0][0] if parts else None
    return " / ".join(f"{round(w * 100)}% {s}" for s, w in parts)


def blend_for_targets(targets) -> str | None:
    """A model's benchmark from its own targets: its defensive share (fixed income, cash) against a
    bond index, everything else against an equity index - so a 50/30/10/10 model is compared with
    70% SPY / 30% AGG, not with bonds alone."""
    total = sum(float(t.target_weight) for t in targets)
    if total <= 0:
        return None
    defensive = sum(float(t.target_weight) for t in targets if str(t.asset_class) in _DEFENSIVE) / total
    return format_benchmark([(GROWTH_PROXY, 1 - defensive), (DEFENSIVE_PROXY, defensive)])


async def benchmark_return(
    session: AsyncSession, firm_id: uuid.UUID, symbol: str | None, start: str | None, end: str | None
) -> float | None:
    """The benchmark's return over exactly the window given, or None where it cannot be measured. It says nothing about
    whether it compares: anything that shows it, or an alpha, reads `benchmark_comparison`."""
    return (await benchmark_comparison(session, symbol, start, end, firm_id=firm_id))["return"]


def _close_at(rows: list[Price], d: date, *, forward: bool) -> tuple[Price, date] | None:
    """The close standing for a day, and the day it stands for: that day's, else the nearest earlier one within a few days,
    else (at a window's start, where another exchange may stamp the month-end a day or two on) the first one just after.
    A monthly bar fetched after its month ended also stands for that month's end (as `_bars_at_month_end` reads it):
    it carries the month's last close, so it answers for a day a few either side of that end."""
    exact = next((r for r in rows if r.as_of == d), None)
    if exact is not None:
        return exact, d
    months: dict[tuple[int, int], int] = defaultdict(int)
    for r in rows:
        months[(r.as_of.year, r.as_of.month)] += 1
    near: list[tuple[date, Price]] = [(r.as_of, r) for r in rows if 0 <= (d - r.as_of).days <= _SNAP_DAYS]
    for r in rows:
        if (r.source == _MONTHLY_BARS and r.as_of.day == 1 and months[(r.as_of.year, r.as_of.month)] == 1
                and r.created_at is not None and r.created_at.date() > _month_end(r.as_of)
                and abs((d - _month_end(r.as_of)).days) <= _SNAP_DAYS):
            near.append((_month_end(r.as_of), r))
    if near:
        on, r = min(near, key=lambda x: (abs((d - x[0]).days), x[0] > d))
        return r, on
    after = [r for r in rows if 0 < (r.as_of - d).days <= _SNAP_DAYS] if forward else []
    return (after[0], after[0].as_of) if after else None


async def benchmark_comparison(
    session: AsyncSession, spec: str | None, start: str | None, end: str | None, *, firm_id: uuid.UUID,
    currencies: list[str] | None = None,
) -> dict:
    """A benchmark over one window, as it may be shown: its return (None, with the reasons, where it is not measured),
    what each part is, its currency, the days its closes stand for, and why it is not like for like with a return that
    counts income (`not_like_for_like`, empty only for a total return on real prices). `currencies` are those of what it
    is set beside: give them, and a benchmark in any other money is not measured. A blend with any part unmeasured has no
    return - it is not quietly measured on the parts that are."""
    from app.aurea_core import benchmarks
    from app.models.tenant import Firm

    parts = parse_benchmark(spec)
    held_in = sorted({c for c in currencies or [] if c})
    firm = await session.get(Firm, firm_id) if parts else None
    out: list[dict] = []
    reasons: list[str] = []
    synthetic: list[str] = []
    if not parts:
        reasons.append("no benchmark recorded")
    elif not start or not end:
        reasons.append("no measured window")
    for symbol, weight in parts:
        inst = (await session.execute(
            select(Instrument).where(Instrument.firm_id == firm_id, Instrument.symbol == symbol)
        )).scalar_one_or_none()
        rows = list((await session.execute(
            select(Price).where(Price.instrument_id == inst.id).order_by(Price.as_of.asc())
        )).scalars().all()) if inst else []
        part = {"symbol": symbol, "weight": round(weight, 4), "currency": inst.currency if inst else None,
                "start_on": None, "end_on": None, "return": None}
        first = last = None
        if inst is None:
            reasons.append(f"{symbol} not on file")
        elif held_in and held_in != [inst.currency]:
            reasons.append(f"{symbol} in {inst.currency}, holdings in {' and '.join(held_in)}")
        elif start and end:
            first = _close_at(rows, date.fromisoformat(start), forward=True)
            last = _close_at(rows, date.fromisoformat(end), forward=False)
            for found, day in ((first, start), (last, end)):
                if found is None:
                    earlier = [r.as_of for r in rows if r.as_of <= date.fromisoformat(day)]
                    reasons.append(f"{symbol}: no close within {_SNAP_DAYS} days of {day}"
                                   + (f", last before it {earlier[-1].isoformat()}" if earlier else ""))
            if first and last:
                if first[1] < last[1] and _f(first[0].close) > 0:
                    part.update({"start_on": first[1].isoformat(), "end_on": last[1].isoformat(),
                                 "return": _f(last[0].close) / _f(first[0].close) - 1.0})
                    if any(price_basis(r.source, r.is_real) == "synthetic" for r in (first[0], last[0])):
                        synthetic.append(symbol)
                else:
                    reasons.append(f"{symbol}: no two closes span the window")
        record = (await benchmarks.standing(session, [inst.id], firm_id=firm_id)).get(inst.id) if inst else None
        used = [first[0].source, last[0].source] if first and last else [r.source for r in rows]
        part.update(benchmarks.reading(record, symbol, used, firm))
        out.append(part)

    measured = bool(out) and all(p["return"] is not None for p in out)
    total = round(sum(w * p["return"] for (_, w), p in zip(parts, out)), 4) if measured else None
    for p in out:
        p["return"] = round(p["return"], 4) if p["return"] is not None else None
    of = {p["basis"] for p in out}
    basis = (benchmarks.TOTAL_RETURN if of == {benchmarks.TOTAL_RETURN}
             else benchmarks.PRICE_ONLY if benchmarks.PRICE_ONLY in of else benchmarks.NOT_RECORDED)

    def named(wanted: str) -> str:
        return ", ".join(p["symbol"] for p in out if p["basis"] == wanted)

    unlike: list[str] = []
    if named(benchmarks.PRICE_ONLY):
        unlike.append(f"{named(benchmarks.PRICE_ONLY)} price only, the return counts income")
    if named(benchmarks.NOT_RECORDED):
        unlike.append(f"{named(benchmarks.NOT_RECORDED)} basis not recorded")
    if synthetic:
        unlike.append(f"synthetic benchmark price: {', '.join(synthetic)}")
    return {
        "symbol": spec or None, "label": benchmark_label(spec), "return": total, "measured": measured,
        "basis": basis if out else None, "basis_label": benchmarks.LABELS[basis] if out else None,
        "currency": " / ".join(sorted({p["currency"] for p in out if p["currency"]})) or None,
        "start": start, "end": end,
        "start_on": min(p["start_on"] for p in out) if measured else None,
        "end_on": max(p["end_on"] for p in out) if measured else None,
        "parts": out, "synthetic_symbols": synthetic, "reasons": reasons, "not_like_for_like": unlike,
    }


async def _household_benchmark(
    session: AsyncSession, accounts: list[Account], start: str | None, end: str | None
) -> tuple[str | None, list[str], list[dict]]:
    """Each account is held to its own model's benchmark, weighted by what the account is worth
    today. A household with a balanced trust and a growth joint account is compared with the mix
    of the two, not with whichever mandate happened to be read first. Returns the blend, the accounts
    it covers, and those that are in the return and not in the blend, each with why (B-503)."""
    parts: list[tuple[str, float]] = []
    covered: list[str] = []
    uncovered: list[dict] = []
    for acc in sorted(accounts, key=lambda a: a.name):
        value = sum(_f(h.market_value) or 0.0 for h in (await session.execute(
            select(Holding).where(Holding.account_id == acc.id))).scalars().all())
        traded = bool(start and end) and (await session.execute(select(Transaction.id).where(
            Transaction.account_id == acc.id, Transaction.instrument_id.isnot(None),
            Transaction.trade_date > date.fromisoformat(start), Transaction.trade_date <= date.fromisoformat(end),
        ).limit(1))).first() is not None
        if value <= 0 and not traded:
            continue        # no securities in the figure
        mandate = await session.get(Mandate, acc.mandate_id) if acc.mandate_id else None
        model = await session.get(ModelPortfolio, mandate.model_portfolio_id) if mandate and mandate.model_portfolio_id else None
        if not model or not model.benchmark_symbol:
            uncovered.append({"account": acc.name, "why": "no model benchmark"})
        elif value <= 0:
            uncovered.append({"account": acc.name, "why": "nothing held today, so not weighted"})
        else:
            covered.append(acc.name)
            parts += [(s, w * value) for s, w in parse_benchmark(model.benchmark_symbol)]
    return (format_benchmark(parts) if parts else None), covered, uncovered


async def household_performance(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict | None:
    account_ids = await household_account_ids(session, household_id, firm_id=firm_id)
    if account_ids is None:
        return None
    household = await session.get(Household, household_id)
    result = await performance_for_accounts(session, account_ids, firm_id=firm_id, with_flows=True)
    accounts = (await session.execute(
        select(Account).where(Account.id.in_(account_ids)))).scalars().all() if account_ids else []
    symbol, covered, uncovered = await _household_benchmark(session, accounts, result["start"], result["end"])
    d = result["disclosures"]
    compared = await benchmark_comparison(session, symbol, result["start"], result["end"], firm_id=firm_id,
                                          currencies=d.get("currencies"))
    bm = compared["return"]
    withheld: list[str] = []
    if bm is not None:
        withheld = list(compared["not_like_for_like"])
        if uncovered:
            withheld.append(f"benchmark covers {len(covered)} of {len(covered) + len(uncovered)} accounts")
        out_of = sorted({x["symbol"] for x in d.get("left_out", [])})
        if (any(a["end"] != b["start"] for a, b in zip(result["periods"], result["periods"][1:]))
                and (d["periods_skipped"] or not out_of)):
            withheld.append("months with no capital inside the window")
        if out_of:
            withheld.append(f"left out of a month: {', '.join(out_of)}")
        if d["synthetic_price_symbols"]:
            withheld.append(f"synthetic portfolio price: {', '.join(d['synthetic_price_symbols'])}")
        if d["unpriced_flat_symbols"]:
            withheld.append(f"held flat, not measured: {', '.join(d['unpriced_flat_symbols'])}")
    result.update({
        "household_id": str(household_id), "household_name": household.name,
        "accounts": len(account_ids), "benchmark_symbol": symbol if bm is not None else None,
        "benchmark_label": benchmark_label(symbol) if bm is not None else None,
        # Held to a benchmark that is not measured over this window: said, not silently dropped.
        "benchmark_unmeasured": benchmark_label(symbol) if (symbol and bm is None and result["start"]) else None,
        "benchmark_return": bm,
        "alpha": round(result["twr"] - bm, 4) if (bm is not None and result["twr"] is not None and not withheld) else None,
        "benchmark": {**compared, "accounts_covered": len(covered), "accounts_in_return": len(covered) + len(uncovered),
                      "uncovered_accounts": uncovered, "alpha_withheld": withheld,
                      "weighting": "each covered account's value today, fixed over the window, not rebalanced"},
    })
    # The labelled XIRR and TWRR, and the firm's return policy, which takes every return off a window it suppresses (B-507).
    from app.aurea_core import return_measures

    return await return_measures.apply(session, result, account_ids, firm_id=firm_id)


def window_notes(disclosures: dict) -> list[str]:
    """What the conversation says about splits, holdings left out of a month and what limits the window."""
    out = []
    if disclosures.get("split_symbols"):
        out.append("split counted from its ex date: " + ", ".join(disclosures["split_symbols"]))
    by: dict[tuple[str, str], list[str]] = defaultdict(list)
    for x in disclosures.get("left_out", []):
        by[(x["symbol"], x["reason"])].append(x["end"])
    for (name, why), ends in by.items():
        out.append(f"{name} left out of {len(ends)} month(s) to {ends[-1]} ({why}), so no money-weighted return")
    for x in disclosures.get("window_limited_by", []):
        out.append(
            f"window starts later: no {x['symbol']} price for {x['no_price_at']} (its first is {x['first_price']})"
            if x["edge"] == "start" else
            f"window ends earlier: no {x['symbol']} price for {x['no_price_at']} (its last is {x['last_price']})"
            if x["edge"] == "end" else
            f"{x['months']} month-end(s) not measured apart: no {x['symbol']} price" if x["edge"] == "inside" else
            f"no common month-ends: {x['symbol']} priced {x['first_price']} to {x['last_price']}")
    return out


def benchmark_note(result: dict) -> str:
    """What the conversation says beside a household's return: the benchmark, what it is and over which days, the alpha
    or why there is none, and the accounts it leaves out."""
    b = result["benchmark"]
    out = []
    if b["return"] is not None:
        out.append(f"Benchmark {b['label']} ({b['basis_label']}, {b['currency']}, closes of {b['start_on']} and "
                   f"{b['end_on']}) {b['return']:+.1%}.")
        out.append(f"Alpha {result['alpha']:+.1%}." if result["alpha"] is not None
                   else f"No alpha: {'; '.join(b['alpha_withheld'])}.")
    elif b["label"]:
        out.append(f"Benchmark {b['label']} not measured, so no alpha: {'; '.join(b['reasons'])}.")
    else:
        out.append("No benchmark is recorded for these accounts, so no alpha.")
    if b["uncovered_accounts"]:
        out.append("In the return and not in the benchmark: "
                   + ", ".join(f"{u['account']} ({u['why']})" for u in b["uncovered_accounts"]) + ".")
    return " ".join(out)


async def book_performance(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    account_ids = [a.id for a in (await session.execute(
        select(Account).where(Account.firm_id == firm_id))).scalars().all()]
    return await performance_for_accounts(session, account_ids, firm_id=firm_id)
