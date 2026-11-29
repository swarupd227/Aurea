"""Whole-portfolio, correlation- and tax-aware rebalancing optimisation (spec §6.5, §7).

This is the engine behind the Drift & Tax-Managed Rebalancing lighthouse agent. It is pure
(no I/O) so it is fully unit-testable and deterministic:

  * detects drift of each asset class vs its target beyond a tolerance band;
  * for over-weight classes, raises cash by tax-lot selection — harvesting losses first,
    then realising the smallest gains — while respecting a capital-gains-tax budget;
  * for under-weight classes, allocates buys to existing or model instruments, honouring
    values-aligned exclusions; on a governed model, to its scheme lines or their substitutes
    (`scheme_lines.py`, B-432). Nothing barred is bought, whichever way it was picked;
  * with `trim=False`, buys from free cash and sells only what the IPS or an exclusion requires, so new money can be
    read before any trim (`new_money.py`, B-435);
  * never trims or swaps the holding a running systematic transfer draws from (`stp_holds.py`, B-458);
  * with `min_trade`, leaves out each trade under that amount and lists it (B-480). There is no minimum unless one is
    stated, and a sale the IPS or an exclusion requires is never left out for it;
  * reports estimated realised gain, harvested losses, turnover and any guardrail breaches.

No live execution — the output is a draft, multi-custodian order set for adviser review."""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date


# Quantities are carried to four decimal places. Orders are *sized* in value but *carried*
# as a quantity, and settlement recomputes the value back from that quantity — so rounding
# the quantity up makes the settled cost exceed the value the order was funded against.
# That overdrew a real account by 1.5 cents and failed an otherwise correct settlement.
# Flooring guarantees qty * price <= the value reserved, and therefore the recomputed fee
# cannot exceed the reserved fee either. Trading a fractionally smaller amount is always
# safe; a fractionally larger one is not.
_QTY_DP = 4
_SHORTFALL_WORTH_SAYING = 1.0  # the limitation is written in whole currency units


def _floor_qty(qty: float) -> float:
    return math.floor(qty * (10 ** _QTY_DP)) / (10 ** _QTY_DP)


# An Indian demat holds whole securities; a mutual fund scheme's units are carried to three decimals (B-425).
FUND_UNIT_DP = 3
_EXCHANGE_SUFFIXES = (".NS", ".BO")


def floor_units(qty: float, dp: int, tolerance: float = 1e-6) -> float:
    """`qty` rounded down to `dp` decimals. The tolerance absorbs floating-point noise, so 12.345 held as
    12.344999999 stays 12.345."""
    scale = 10 ** dp
    return math.floor(qty * scale + tolerance) / scale


def indian_unit_dp(symbol: str | None, market_symbol: str | None, values_tags: dict | None) -> int:
    """The decimals an Indian book trades an instrument in. A mutual fund scheme (an AMFI code or a plan on file) is
    three; anything listed on an exchange, an ETF with a scheme code included, is whole."""
    tags = values_tags or {}
    listed = any(str(s or "").upper().endswith(_EXCHANGE_SUFFIXES) for s in (symbol, market_symbol))
    return FUND_UNIT_DP if (tags.get("amfi_code") or tags.get("fund_plan")) and not listed else 0


def _dollars(value: float) -> str:
    return f"${value:,.0f}"


# The tax buckets (tax_india's) whose losses set off against any gain. A long-term loss sets off against long-term gains only.
_SHORT_BUCKETS = ("st_equity", "st_slab")
_LONG_BUCKETS = ("lt_equity", "lt_other")


def counted_gain(buckets: dict[str, float]) -> float:
    """What gains by bucket count against a gain budget (B-433): the gain left after this set's losses are set off as the
    Act allows. A short-term loss reduces any gain; a long-term loss reduces long-term gains only. Never below zero."""
    short = sum(float(buckets.get(b) or 0) for b in _SHORT_BUCKETS)
    long_ = sum(float(buckets.get(b) or 0) for b in _LONG_BUCKETS)
    return max(0.0, short, short + long_)


@dataclass
class Lot:
    quantity: float
    cost_per_unit: float
    # Where the law cares when a lot was bought: the date decides the order under FIFO, and the
    # bucket is the tax treatment of a gain on this lot if it is sold now.
    acquired_on: date | None = None
    bucket: str | None = None


@dataclass
class Position:
    holding_id: str
    instrument_id: str
    symbol: str
    name: str
    asset_class: str
    market_value: float
    price: float
    cost_basis: float
    account_id: str
    custodian: str
    lots: list[Lot] = field(default_factory=list)
    # Can this actually be bought or sold on a venue? False for private-market holdings,
    # which the engine must not propose as if they were listed securities.
    tradeable: bool = True
    excluded: bool = False  # values-aligned exclusion (e.g. fails ESG screen) → divest
    protected: bool = False  # adviser asked not to sell this holding → never trim
    # The decimals its units trade in, where that differs from the run's own (whole, or four decimals).
    unit_dp: int | None = None
    # A mandate that holds loaded units (B-434): the most of this holding, from the front of its queue, a trim may sell,
    # and why the rest is held. None: nothing is held. A sale the IPS or an exclusion requires is never held.
    load_cap: float | None = None
    load_note: str | None = None
    # The running systematic transfers that draw from this holding (B-458, `stp_holds.running`). No trim or swap sells it;
    # a sale the IPS or an exclusion requires does.
    transfers: list[dict] | None = None


@dataclass
class WashSaleGuard:
    """What the household did in the wash-sale window (aurea_core/wash_sale.py), by instrument id.
    Each value says when, where and when it clears: {"on", "account", "clear_on"}. India's rules take
    the same shape (aurea_core/harvest_guard.py) and add "say", the limitation in their own words."""

    no_loss_sale: dict[str, dict] = field(default_factory=dict)  # bought recently: a loss here is disallowed
    no_buy: dict[str, dict] = field(default_factory=dict)        # sold at a loss recently: buying back disallows it
    no_sell: dict[str, dict] = field(default_factory=dict)       # bought today: selling it would net


@dataclass
class Order:
    side: str  # buy | sell
    symbol: str
    name: str
    instrument_id: str
    asset_class: str
    quantity: float
    est_price: float
    est_value: float
    account_id: str
    custodian: str
    est_realised_gain: float = 0.0
    reason: str = ""
    gain_buckets: dict[str, float] = field(default_factory=dict)
    # A governed model only (B-432): what the instrument is to the model (line, substitute, other_plan, off_model),
    # and on a purchase the line it was bought for.
    model_role: str | None = None
    scheme: str | None = None
    # A sale the IPS or an exclusion requires, on a holding whose loaded units are otherwise held (B-434).
    load_exempt: bool = False
    # A sale the IPS or an exclusion requires, on a holding a running systematic transfer draws from (B-458).
    transfer_exempt: bool = False


@dataclass
class RebalanceResult:
    needs_rebalance: bool
    drifted: bool
    total_value: float
    drift_band: float
    current_weights: dict[str, float]
    target_weights: dict[str, float]
    drifts: dict[str, float]
    orders: list[Order]
    estimated_realised_gain: float
    harvested_losses: float
    turnover: float
    turnover_pct: float
    guardrail_breaches: list[str]
    limitations: list[str]  # informational — not compliance breaches (e.g. no instrument to buy)
    max_drift: float
    # What the wash-sale guard kept out of the order set, as figures for the proposal's card.
    wash_sale_held: list[dict] = field(default_factory=list)
    gains_by_bucket: dict[str, float] = field(default_factory=dict)
    # A governed model's drift per scheme (B-432). Empty where the model is not governed.
    schemes: list[dict] = field(default_factory=list)
    # What a mandate that holds loaded units kept out of the order set (B-434), by holding.
    load_held: list[dict] = field(default_factory=list)
    # What a running systematic transfer kept out of the order set (B-458), by holding.
    transfer_held: list[dict] = field(default_factory=list)
    # Classes under target that nothing here can fill: reported, and no reason to rebalance.
    cannot_fill: list[str] = field(default_factory=list)
    # Trades left out for being under a stated minimum (B-480).
    dropped: list[dict] = field(default_factory=list)


def band_side(cls: str, drift: float, target_weights: dict[str, float], drift_band: float,
              class_bands: dict[str, tuple[float, float]] | None = None) -> int:
    """1 where a class is over its band, -1 where it is under, 0 inside it. A class with a band of its own is read
    against that."""
    if cls not in (class_bands or {}):
        return 1 if drift > drift_band else -1 if drift < -drift_band else 0
    low, high = class_bands[cls]
    weight = target_weights.get(cls, 0.0) + drift
    return 1 if weight > high + 1e-6 else -1 if weight < low - 1e-6 else 0


def _merge(orders: list[Order], since: int) -> None:
    """One order per holding among those added from `since`: a holding sold above its scheme's target and then further."""
    first: dict[tuple, Order] = {}
    for o in orders[since:]:
        kept = first.setdefault((o.instrument_id, o.account_id), o)
        if kept is o:
            continue
        kept.load_exempt = kept.load_exempt or o.load_exempt
        kept.transfer_exempt = kept.transfer_exempt or o.transfer_exempt
        kept.quantity = round(kept.quantity + o.quantity, 6)
        kept.est_value = round(kept.quantity * kept.est_price, 2)
        kept.est_realised_gain = round(kept.est_realised_gain + o.est_realised_gain, 2)
        kept.gain_buckets = {b: round(kept.gain_buckets.get(b, 0.0) + o.gain_buckets.get(b, 0.0), 2)
                             for b in {*kept.gain_buckets, *o.gain_buckets}}
    orders[since:] = list(first.values())


def _sell_with_lots(
    pos: Position, target_value: float, cgt_remaining: float, *, no_loss: bool = False,
    fifo: bool = False, unit_dp: int | None = None, gains: dict[str, float] | None = None,
    bucket_left: dict[str, float] | None = None, used: dict[int, float] | None = None, max_units: float | None = None,
) -> tuple[float, float, float]:
    """Sell up to target_value from a position using tax-optimal lots.

    Returns (value_sold, realised_gain, quantity_sold). Harvests losses first, then takes
    the smallest gains, and stops if the next gain lot would breach the remaining CGT budget
    (unless the lot is a loss, which is always allowed). With `no_loss` the loss lots are left
    alone: inside a wash-sale window the loss would be disallowed.

    With `fifo` the law has already chosen: the oldest lot goes first, and a lot that cannot be sold
    cannot be stepped over, so reaching one ends the sale. Where lots carry a bucket, `gains` collects
    the gain by bucket and `bucket_left` is a budget per bucket. `used` carries what earlier sales in
    this run took from each lot, so one lot is not sold twice. `max_units` is the most this call may sell."""
    if pos.price <= 0 or not pos.lots:
        return 0.0, 0.0, 0.0
    # Order lots by gain-per-unit ascending (most negative / losses first).
    lots = (sorted(pos.lots, key=lambda lot: lot.acquired_on or date.min) if fifo
            else sorted(pos.lots, key=lambda lot: pos.price - lot.cost_per_unit))
    value_sold = realised_gain = qty_sold = 0.0
    long_net = 0.0      # of that gain, what sits in a long-term bucket
    for lot in lots:
        if value_sold >= target_value - 1e-6:
            break
        gain_per_unit = pos.price - lot.cost_per_unit
        if no_loss and gain_per_unit < 0:
            if fifo:
                break
            continue
        remaining_value = target_value - value_sold
        max_qty_by_value = remaining_value / pos.price
        left = lot.quantity - (used.get(id(lot), 0.0) if used is not None else 0.0)
        qty = min(left, max_qty_by_value)
        if max_units is not None:
            if max_units - qty_sold <= 1e-9:
                break
            qty = min(qty, max_units - qty_sold)
        if qty <= 0:
            continue
        lot_gain = gain_per_unit * qty
        # Respect CGT budget for gain lots (losses always allowed — they free up budget).
        room = cgt_remaining - realised_gain
        # A long-term loss taken on the way makes no room for a short-term gain.
        if lot.bucket in _SHORT_BUCKETS:
            room += min(long_net, 0.0)
        if bucket_left is not None and lot.bucket in bucket_left:
            room = min(room, bucket_left[lot.bucket])
        capped = lot_gain > 0 and lot_gain > room
        if capped:
            allowable_gain = max(0.0, room)
            if gain_per_unit > 0:
                qty = min(qty, allowable_gain / gain_per_unit)
                if unit_dp is not None:
                    qty = floor_units(qty, unit_dp, 1e-9)
                lot_gain = gain_per_unit * qty
            if qty <= 1e-9:
                if fifo:
                    break
                continue
        value_sold += qty * pos.price
        realised_gain += lot_gain
        qty_sold += qty
        if used is not None:
            used[id(lot)] = used.get(id(lot), 0.0) + qty
        if lot.bucket in _LONG_BUCKETS:
            long_net += lot_gain
        if lot.bucket:
            if gains is not None:
                gains[lot.bucket] = gains.get(lot.bucket, 0.0) + lot_gain
            if bucket_left is not None and lot.bucket in bucket_left and lot_gain > 0:
                bucket_left[lot.bucket] -= lot_gain
        if capped and fifo:
            break
    return value_sold, realised_gain, qty_sold


def _hold_loss_lots(pos: Position, want: float, window: dict, held: list[dict], limitations: list[str],
                    say_money: Callable[[float], str] = _dollars) -> None:
    """Record what the guard kept out of a sale: the loss lots a sale of `want` would have taken."""
    if pos.price <= 0:
        return
    left, qty, loss = want / pos.price, 0.0, 0.0
    for lot in sorted(pos.lots, key=lambda l: pos.price - l.cost_per_unit):
        per_unit = lot.cost_per_unit - pos.price
        if per_unit <= 0 or left <= 1e-9:
            break
        take = min(lot.quantity, left)
        qty, loss, left = qty + take, loss + take * per_unit, left - take
    if qty <= 1e-9:
        return
    qty = _floor_qty(qty) if pos.unit_dp is None else floor_units(qty, pos.unit_dp)
    held.append({"side": "sell", "symbol": pos.symbol, "instrument_id": pos.instrument_id,
                 "asset_class": pos.asset_class, "quantity": qty, "loss": round(loss, 2), **window})
    limitations.append(window.get("say") or (
        f"{qty:.12g} {pos.symbol} at a loss held back: it was bought on {window['on']} in "
        f"{window['account']}, so selling now would disallow about {say_money(loss)} of loss. "
        f"Sellable at a loss from {window['clear_on']}."
    ))


def optimise(
    *,
    positions: list[Position],
    target_weights: dict[str, float],
    cash: float,
    drift_band: float = 0.05,
    cgt_budget: float | None = None,
    model_instruments: dict[str, Position] | None = None,
    # The venue's fee model, so buys can be sized net of what execution will actually
    # charge. Defaults match the firm default (10bps, $5 minimum); the caller passes the
    # firm's own. Ignoring these is not a rounding error — it over-commits the account by
    # exactly the total fees and the last buy fails to settle.
    fee_rate: float = 0.001,
    fee_minimum: float = 5.0,
    # Instruments the venue charges nothing on (an Indian firm's mutual fund units), so nothing is kept back for them.
    no_fee: set[str] | frozenset[str] = frozenset(),
    wash: WashSaleGuard | None = None,
    # What the market fixes. `fifo`: the law picks the lot, so the estimate has to pick the same one.
    # `whole_units`: a demat holds whole shares, unless a position states its own `unit_dp` (a fund's units).
    # `bucket_budgets`: a gain budget per tax bucket.
    fifo: bool = False,
    whole_units: bool = False,
    bucket_budgets: dict[str, float] | None = None,
    say_money: Callable[[float], str] = _dollars,
    # What an IPS holds the mandate to, as fractions of its value: cash no buy may spend, and the most
    # any one instrument may be. `restricted` is what it will not have held at all. Both are sold down,
    # whatever the class is doing, and `keep_over_limit` is what a person has accepted past the limit.
    # `funds` are diversified, so the limit is not read against them: it is about one issuer.
    min_cash: float | None = None,
    max_position: float | None = None,
    restricted: set[str] | frozenset[str] = frozenset(),
    keep_over_limit: set[str] | frozenset[str] = frozenset(),
    funds: set[str] | frozenset[str] = frozenset(),
    # Cash that is spoken for: a payment waiting to go, or money still to be phased in.
    held_back: float = 0.0,
    # Instruments the product shelf bars. They stay where they are and are never added to.
    not_buyable: set[str] | frozenset[str] = frozenset(),
    # An IPS's terms of construction (B-429): a class's own (lowest, highest) share, which stands over `drift_band`, and
    # the sleeve limits and credit floor a purchase may not take further outside (`ips_sleeves.BuyLimits`).
    class_bands: dict[str, tuple[float, float]] | None = None,
    sleeves=None,
    # A governed model's scheme lines (B-432, `scheme_lines.Plan`): each class target is split between them, and they
    # alone say what is bought. Where it is given, `model_instruments` is not read.
    schemes=None,
    # False: no class is trimmed for being over its band. What the IPS or an exclusion requires is still sold, and the
    # purchases are paid from free cash and those sales (B-435).
    trim: bool = True,
    # An ungoverned model only (B-442): {instrument id: the symbol it stands in for} where the IPS names it in place of
    # one this mandate may not buy. A pick named here is bought before whatever else the class holds.
    stand_ins: dict[str, str] | None = None,
    # A model-change campaign (B-437, with `schemes`): {"leaving": instruments the new version replaces, "moved": classes
    # whose target the version moved for this mandate}. What was replaced or cut is sold and its successors bought even
    # inside the band; a class not in "moved" and inside its band keeps its value.
    swap: dict | None = None,
    # The least a trade in one holding may be worth, as a person stated it (B-480). What is under it is not placed and is
    # listed in `dropped`. None: no minimum. A sale the IPS or an exclusion requires is never left out.
    min_trade: float | None = None,
) -> RebalanceResult:
    total_value = sum(p.market_value for p in positions) + cash
    if total_value <= 0:
        return RebalanceResult(False, False, 0, drift_band, {}, target_weights, {}, [], 0, 0, 0, 0, [], [], 0)
    wash = wash or WashSaleGuard()
    held: list[dict] = []
    bucket_left = dict(bucket_budgets) if bucket_budgets else None
    gains_by_bucket: dict[str, float] = {}

    def _unit_dp(pos: Position) -> int | None:
        """The decimals this position trades in, or None for the platform's four."""
        return pos.unit_dp if pos.unit_dp is not None else (0 if whole_units else None)

    def _carried(qty: float, pos: Position) -> float:
        dp = _unit_dp(pos)
        return _floor_qty(qty) if dp is None else floor_units(qty, dp)

    # Current weights by asset class (cash counted as its own class).
    by_class_value: dict[str, float] = {}
    for p in positions:
        by_class_value[p.asset_class] = by_class_value.get(p.asset_class, 0.0) + p.market_value
    by_class_value["cash"] = by_class_value.get("cash", 0.0) + cash

    if schemes is not None:
        schemes.bind(target_weights, total_value)
        model_instruments = None
    classes = set(by_class_value) | set(target_weights)
    current_weights = {c: by_class_value.get(c, 0.0) / total_value for c in classes}
    drifts = {c: current_weights.get(c, 0.0) - target_weights.get(c, 0.0) for c in classes}
    max_drift = max((abs(d) for c, d in drifts.items() if c != "cash"), default=0.0)

    # A sleeve nothing here can fill, like a private fund subscribed to outside the OMS, is reported and is
    # not a reason to rebalance: an order would not clear it, so the proposal would only come back.
    def _unfillable(cls: str) -> bool:
        if schemes is not None and schemes.names(cls):     # a governed class is filled by its lines, not by what is held
            return schemes.unfillable(cls)
        pick = (model_instruments or {}).get(cls)
        here = [p for p in positions if p.asset_class == cls and not p.excluded]
        return (pick is not None or bool(here)) and not any(p.tradeable for p in here) and not (pick is not None and pick.tradeable)

    def _past(cls: str, drift: float) -> int:
        return band_side(cls, drift, target_weights, drift_band, class_bands)

    cannot_fill = {c for c, d in drifts.items() if c != "cash" and d < 0 and _unfillable(c)}
    drifted = any(_past(c, d) for c, d in drifts.items() if c != "cash" and c not in cannot_fill)
    needs = drifted

    cgt_remaining = cgt_budget if cgt_budget is not None else float("inf")
    orders: list[Order] = []
    realised_gain = harvested = 0.0
    breaches: list[str] = []
    limitations: list[str] = []
    # Declared out here, not inside `if needs`, because the shortfall report below runs
    # unconditionally — a within-tolerance portfolio has nothing underfunded, but the name
    # still has to exist.
    underfunded: list[tuple[str, float, float]] = []

    must_sell: list[tuple[Position, float, str]] = []
    if restricted or max_position is not None:
        by_instrument: dict[str, list[Position]] = {}
        for p in positions:
            by_instrument.setdefault(p.instrument_id, []).append(p)
        for instrument_id, rows in by_instrument.items():
            value = sum(p.market_value for p in rows)
            if instrument_id in restricted:
                excess, reason = value, "Sell a holding the IPS restricts"
            elif (max_position is not None and instrument_id not in keep_over_limit and instrument_id not in funds
                  and value > max_position * total_value + 1e-6):
                excess, reason = value - max_position * total_value, f"Sell down to the IPS limit of {max_position:.0%}"
            else:
                continue
            # Where another account can give what the term needs, a holding a transfer draws from goes last (B-458).
            for p in sorted(rows, key=lambda r: (bool(r.transfers), -r.market_value)):
                if p.protected or not p.tradeable:
                    limitations.append(f"{p.symbol} is outside the IPS, and it {'was kept back by the adviser' if p.protected else 'is not traded here'}, so it was left.")
                    continue
                take = min(excess, p.market_value)
                if take > 1e-6:
                    must_sell.append((p, take, reason))
                    excess -= take

    used_lots: dict[int, float] = {}
    load_held: dict[str, dict] = {}         # by holding: what a trim wanted from behind the load-free front
    transfer_held: dict[str, dict] = {}     # by holding: what a trim or swap wanted from a systematic transfer's source
    sold: dict[str, float] = {}             # by holding: a position sold down may still be trimmed, but not sold twice
    sold_of_class: dict[str, float] = {}
    required: set[tuple] = set()            # holdings with a sale the IPS or an exclusion requires: no minimum applies
    dropped: list[dict] = []

    def _sell(pos: Position, want: float, policy_reason: str | None = None, said: str | None = None) -> float:
        """Raise up to `want` from one position and add the order. Returns what the sale raised. `said` names a sale a
        campaign makes, which a hold on loaded units still binds."""
        nonlocal cgt_remaining, realised_gain, harvested
        if pos.transfers and policy_reason is None and not pos.excluded:      # B-458: only a required sale takes it
            value = round(min(want, pos.market_value - sold.get(pos.holding_id, 0.0)), 2)
            if value >= _SHORTFALL_WORTH_SAYING and value > transfer_held.get(pos.holding_id, {}).get("value", 0.0):
                transfer_held[pos.holding_id] = {
                    "holding_id": pos.holding_id, "instrument_id": pos.instrument_id, "symbol": pos.symbol,
                    "account_id": pos.account_id, "asset_class": pos.asset_class, "value": value, "transfers": pos.transfers}
            return 0.0
        barred = wash.no_sell.get(pos.instrument_id)
        if barred and barred.get("account_id") in (None, pos.account_id):
            held.append({"side": "sell", "symbol": pos.symbol, "instrument_id": pos.instrument_id,
                         "asset_class": pos.asset_class, "value": round(want, 2), **barred})
            limitations.append(barred.get("say") or f"{pos.symbol} cannot be sold today.")
            return 0.0
        dp = _unit_dp(pos)
        if dp is not None and pos.price > 0:
            # A value is carried to the paisa, so a whole fund holding can read a fraction of a thousandth short of
            # its units; a paisa's tolerance keeps the last thousandth from being left behind.
            tolerance = max(1e-6, 0.01 / pos.price * 10 ** dp) if dp else 1e-9
            want = floor_units(want / pos.price, dp, tolerance) * pos.price
        cap = None
        if pos.load_cap is not None and policy_reason is None and not pos.excluded and pos.price > 0:
            taken = sum(used_lots.get(id(l), 0.0) for l in pos.lots)
            cap = max(0.0, pos.load_cap - taken)
            over = min(want / pos.price, sum(l.quantity for l in pos.lots) - taken) - cap
            if dp is not None:
                over = floor_units(over, dp)
            if over > 1e-4 and over > load_held.get(pos.holding_id, {}).get("units", 0.0):
                load_held[pos.holding_id] = {"holding_id": pos.holding_id, "instrument_id": pos.instrument_id, "symbol": pos.symbol,
                                             "account_id": pos.account_id, "asset_class": pos.asset_class, "units": round(over, 6),
                                             "value": round(over * pos.price, 2), "why": pos.load_note}
        window = wash.no_loss_sale.get(pos.instrument_id)
        sale_gains: dict[str, float] = {}
        value_sold, lot_gain, qty = _sell_with_lots(
            pos, want, cgt_remaining, no_loss=bool(window), fifo=fifo, unit_dp=dp,
            gains=sale_gains, bucket_left=bucket_left, used=used_lots, max_units=cap)
        if window:
            _hold_loss_lots(pos, want, window, held, limitations, say_money)
        if qty <= 1e-9:
            return 0.0
        cgt_remaining -= counted_gain(sale_gains) if sale_gains else max(lot_gain, 0.0)
        realised_gain += lot_gain
        if lot_gain < 0:
            harvested += -lot_gain
        reason = policy_reason or said or "Trim over-weight"
        if said:
            pass
        elif policy_reason is None and pos.excluded:
            reason = "Exit values-excluded holding & trim over-weight"
        elif policy_reason is None and lot_gain < 0:
            reason = "Harvest loss while trimming over-weight"
        role = None
        if schemes is not None:
            role, line = schemes.kind_of(pos)
            if reason == "Trim over-weight" and role == "off_model":
                reason = "Trim over-weight, off the model"
            elif reason == "Trim over-weight" and role != "line":
                reason = f"Trim over-weight, held in place of {line}"
        # Value the order the way settlement will — from the quantity actually
        # carried, not the pre-rounding figure. Otherwise the card shows one number
        # and the book moves by another.
        sell_qty = _carried(qty, pos)
        if sell_qty <= 0:
            return value_sold
        for bucket, gain in sale_gains.items():
            gains_by_bucket[bucket] = gains_by_bucket.get(bucket, 0.0) + gain
        if policy_reason is not None or pos.excluded:
            required.add((pos.instrument_id, pos.account_id))
        orders.append(Order(
            side="sell", symbol=pos.symbol, name=pos.name, instrument_id=pos.instrument_id,
            asset_class=pos.asset_class, quantity=sell_qty, est_price=round(pos.price, 4),
            est_value=round(sell_qty * round(pos.price, 4), 2),
            account_id=pos.account_id, custodian=pos.custodian,
            est_realised_gain=round(lot_gain, 2), reason=reason,
            gain_buckets={b: round(g, 2) for b, g in sale_gains.items()}, model_role=role,
            load_exempt=pos.load_cap is not None and cap is None,
            transfer_exempt=bool(pos.transfers),          # reached only by a sale the IPS or an exclusion requires
        ))
        sold[pos.holding_id] = sold.get(pos.holding_id, 0.0) + value_sold
        return value_sold

    def _leave_out(group: list[Order], why: str) -> None:
        """Take one holding's trade out of the set, list it, and put back what a sale had counted."""
        nonlocal realised_gain, harvested
        for o in group:
            orders.remove(o)
            if o.side == "sell":
                realised_gain -= o.est_realised_gain
                if o.est_realised_gain < 0:
                    harvested = max(0.0, harvested + o.est_realised_gain)
                for bucket, gain in o.gain_buckets.items():
                    gains_by_bucket[bucket] = gains_by_bucket.get(bucket, 0.0) - gain
                for p in positions:
                    if p.instrument_id == o.instrument_id and p.account_id == o.account_id and p.holding_id in sold:
                        sold[p.holding_id] = max(0.0, sold[p.holding_id] - o.est_value)
                        break
            elif schemes is not None and o.scheme:
                schemes.unbought(o.scheme, o.asset_class, "under the stated minimum trade")
        first = group[0]
        row = {"side": first.side, "symbol": first.symbol, "instrument_id": first.instrument_id, "account_id": first.account_id,
               "asset_class": first.asset_class, "quantity": round(sum(o.quantity for o in group), 6),
               "value": round(sum(o.est_value for o in group), 2)}
        dropped.append(row)
        limitations.append(f"Not placed, {why}: {first.side} {row['quantity']:.12g} {first.symbol} ({say_money(row['value'])}).")

    def _by_holding(rows: list[Order]) -> list[tuple[tuple, list[Order]]]:
        groups: dict[tuple, list[Order]] = {}
        for o in rows:
            groups.setdefault((o.instrument_id, o.account_id), []).append(o)
        return list(groups.items())

    def _drop_small(side: str) -> None:
        """Leave out each holding's trade on this side that is under the stated minimum, taken as one trade where it was
        built in parts. A sale the IPS or an exclusion requires stays."""
        if not min_trade:
            return
        for key, group in _by_holding([o for o in orders if o.side == side]):
            if sum(o.est_value for o in group) < min_trade - 1e-6 and not (side == "sell" and key in required):
                _leave_out(group, f"under the minimum trade of {say_money(min_trade)}")

    swapping = schemes is not None and swap is not None
    moved = set((swap or {}).get("moved") or ()) if swapping else set()

    def _stands_at(cls: str) -> float:
        """What a campaign's class is to be worth: its target where the version moved it or it is outside its band, else
        what it is worth now."""
        if cls in moved or _past(cls, drifts.get(cls, 0.0)):
            return target_weights.get(cls, 0.0) * total_value
        return by_class_value.get(cls, 0.0)

    if needs or must_sell or swapping:
        # 0. What the IPS will not have on the book, whatever its class is doing.
        for pos, want, reason in must_sell:
            value_sold = _sell(pos, want, reason)
            sold_of_class[pos.asset_class] = sold_of_class.get(pos.asset_class, 0.0) + value_sold
            if want - value_sold >= _SHORTFALL_WORTH_SAYING:
                limitations.append(f"{say_money(want - value_sold)} of {pos.symbol} could not be sold: {reason.lower()}.")

        # 0b. A campaign: what the new version replaced or cut, inside the band or out of it.
        if swapping:
            def _room_for(index: int) -> float:
                """The most a line, else its substitute, may be bought today: nothing where neither may."""
                line = schemes.lines[index]
                for c in (line.line, line.substitute):
                    p = c.position if c is not None and not c.bar else None
                    if p is None or not p.tradeable or p.price <= 0 or p.instrument_id in {*restricted, *not_buyable, *wash.no_buy}:
                        continue
                    if max_position is None or p.instrument_id in funds:
                        return float("inf")
                    room = max_position * total_value - sum(q.market_value for q in positions if q.instrument_id == p.instrument_id)
                    if room >= _SHORTFALL_WORTH_SAYING:
                        return room
                return 0.0

            for cls in sorted(c for c in classes if c != "cash"):
                sales, kept = schemes.replacements(cls, positions, sold, set(swap.get("leaving") or ()), _stands_at(cls), _room_for)
                limitations.extend(kept)
                for pos, want, reason in sales:
                    raised = _sell(pos, min(want, pos.market_value - sold.get(pos.holding_id, 0.0)), said=reason)
                    sold_of_class[cls] = sold_of_class.get(cls, 0.0) + raised

        # 1. Sell over-weight classes, and in a campaign those the version moved down.
        for cls, drift in sorted(drifts.items(), key=lambda kv: kv[1]):
            if cls == "cash" or (_past(cls, drift) <= 0 and not (cls in moved and drift > 0)):
                continue
            sell_value = drift * total_value - sold_of_class.get(cls, 0.0)  # amount over target
            cls_positions = sorted(
                [p for p in positions if p.asset_class == cls and not p.protected],  # never sell protected
                key=lambda p: (not p.excluded, p.market_value - p.cost_basis),  # excluded & losses first
            )
            if not trim:      # only what an exclusion requires leaves a class that is over (B-435)
                cls_positions = [p for p in cls_positions if p.excluded]
            if schemes is None or not trim:
                for pos in cls_positions:
                    if sell_value <= 1e-6:
                        break
                    sell_value -= _sell(pos, min(sell_value, pos.market_value - sold.get(pos.holding_id, 0.0)))
                continue
            # A governed model: what stands above each scheme's target first, off the model included. Only what those
            # cannot raise (a budget, a window, a holding kept back) comes from the rest, as a sale is never stopped.
            mark, tried = len(orders), set()
            for pos, above in schemes.sell_first(cls, positions, sold):
                if sell_value <= 1e-6:
                    break
                tried.add(pos.holding_id)
                sell_value -= _sell(pos, min(sell_value, above, pos.market_value - sold.get(pos.holding_id, 0.0)))
            for pos in cls_positions:
                if sell_value < _SHORTFALL_WORTH_SAYING:
                    break
                if pos.holding_id in tried and (pos.instrument_id in wash.no_sell or pos.instrument_id in wash.no_loss_sale):
                    continue     # the window held it back once, and said so
                sell_value -= _sell(pos, min(sell_value, pos.market_value - sold.get(pos.holding_id, 0.0)))
            _merge(orders, mark)

        # A sale under the minimum is left out before any purchase is sized, so none is paid for with it (B-480).
        _drop_small("sell")

        # 2. Buy under-weight classes from proceeds + cash — and only from those.
        #
        # This loop used to size each buy purely from the target weight, which is what the
        # portfolio *wants*, not what it can *fund*. When a CGT budget caps the sells (as it
        # is designed to), the shortfall was ignored and the order set spent money the
        # account did not have. Settlement would then book it and leave the cash balance
        # negative. Buys are now paid for out of a running balance.
        def _fee(value: float, instrument_id: str | None = None) -> float:
            if instrument_id in no_fee:
                return 0.0
            return max(value * fee_rate, fee_minimum) if value > 0 else 0.0

        # Settlement values an order as quantity * price, so the funding maths must use the
        # same figure. est_value is a display estimate and can differ from it by the
        # quantity rounding — reasoning in one while settling in the other is what left an
        # order 1.5 cents short of settling.
        def _gross(o: "Order") -> float:
            return o.quantity * o.est_price

        # Fees are per order, not a blanket percentage of the total, because of the minimum.
        proceeds = sum(_gross(o) - _fee(_gross(o), o.instrument_id) for o in orders if o.side == "sell")
        cash_floor = (min_cash or 0.0) * total_value + held_back
        available = max(0.0, cash + proceeds - cash_floor)

        def _fits(wanted_value: float, instrument_id: str | None = None) -> float:
            """`wanted_value`, less whatever would not fit inside the cash left with its fee."""
            value = min(wanted_value, available)
            if value + _fee(value, instrument_id) > available:
                value = max(0.0, (available - fee_minimum)
                            if available * fee_rate < fee_minimum
                            else available / (1.0 + fee_rate))
            return value

        def _buy(cls: str, target_pos: Position, buy_value: float, reason: str = "Top up under-weight",
                 role: str | None = None, scheme: str | None = None) -> float:
            """Add one purchase, sized to the units it trades in. Returns what it spends before fees, 0 where no unit fits."""
            nonlocal available
            # Size in quantity and then price it the way settlement will, stepping down a
            # tick if the rounded quantity does not fit. Checking the value alone is not
            # enough: the order carries the quantity, and that is what gets valued.
            price = target_pos.price
            qty = _carried(buy_value / price, target_pos)
            dp = _unit_dp(target_pos)
            tick = 1 / (10 ** (_QTY_DP if dp is None else dp))
            while qty > 0 and (qty * price) + _fee(qty * price, target_pos.instrument_id) > available + 1e-9:
                qty = _carried(qty - tick, target_pos)
            if qty <= 0:
                return 0.0
            buy_value = qty * price
            orders.append(Order(
                side="buy", symbol=target_pos.symbol, name=target_pos.name,
                instrument_id=target_pos.instrument_id, asset_class=cls, quantity=qty,
                est_price=round(target_pos.price, 4), est_value=round(buy_value, 2),
                account_id=target_pos.account_id, custodian=target_pos.custodian,
                reason=reason, model_role=role, scheme=scheme,
            ))
            available -= (buy_value + _fee(buy_value, target_pos.instrument_id))
            return buy_value

        def _placed(target_pos: Position) -> Position:
            # A model pick nobody holds yet has no account of its own. It goes where the mandate's
            # other money is: an order with no account cannot be placed at all.
            if not target_pos.account_id and positions:
                return replace(target_pos, account_id=positions[0].account_id, custodian=positions[0].custodian)
            return target_pos

        def _limit_room(target_pos: Position, already: float) -> float:
            """What the IPS position limit leaves room to buy of an instrument."""
            if max_position is None or target_pos.instrument_id in funds:
                return float("inf")
            return max(0.0, max_position * total_value - already)

        def _net_of(instrument_id: str) -> float:
            held_now = sum(p.market_value for p in positions if p.instrument_id == instrument_id)
            return held_now + sum(o.est_value if o.side == "buy" else -o.est_value
                                  for o in orders if o.instrument_id == instrument_id)

        def _blocked(position: Position, value: float):
            """What this run bars a purchase for: (code, words, trade window or None), or None."""
            if position.instrument_id in restricted:
                return "ips", "restricted by the IPS", None
            if position.instrument_id in not_buyable:
                return "shelf", "barred by the product shelf", None
            window = wash.no_buy.get(position.instrument_id)
            if window:
                return "window", window.get("say") or (
                    f"sold at a loss on {window['on']} in {window['account']}, so buying it back before "
                    f"{window['clear_on']} would disallow that loss"), window
            if not position.tradeable:
                return None
            if position.price <= 0:
                return "no_price", "no usable price", None
            if _limit_room(position, _net_of(position.instrument_id)) < _SHORTFALL_WORTH_SAYING:
                return "ips_limit", f"at the {max_position:.0%} position limit in the IPS", None
            if sleeves is not None:
                room, term = sleeves.room(position, value, orders)
                if term and room < _SHORTFALL_WORTH_SAYING:
                    return "sleeve", f"a purchase would take '{term}' further outside the IPS", None
            return None

        def _buy_schemes(cls: str, drift: float, wanted: float, stands_at: float | None = None) -> None:
            """A governed model's purchases in one class under its target: for each line short of its own, the line itself
            or its recorded substitute."""
            wants = schemes.wants(cls, wanted, positions, sold, value=stands_at)
            if not wants:
                limitations.append(f"'{cls}' is {(-drift):.0%} under target, and the approved model names no scheme for it. "
                                   f"{say_money(wanted)} to allocate - adviser to select.")
                return
            scale = min(1.0, available / wanted) if wanted > 0 else 0.0     # cash short of the class is shared in proportion
            asked = funded = 0.0
            for index, amount in wants:
                if amount < _SHORTFALL_WORTH_SAYING:
                    continue
                share = amount * scale
                kind, choice, passed = schemes.choose(index, lambda p: _blocked(p, share or amount))
                for _, other, (_, _, window) in passed:
                    if window:
                        held.append({**window, "side": "buy", "symbol": other.symbol, "asset_class": cls,
                                     "instrument_id": other.position.instrument_id, "value": round(amount, 2)})
                line = schemes.lines[index].line.symbol
                said = "; ".join(f"{c.symbol}: {why[1].rstrip('.')}" for _, c, why in passed)
                if passed:
                    schemes.note(index, why=passed[0][2][0], why_text=said)
                if choice is None:
                    limitations.append(f"'{cls}': {say_money(amount)} for {line} is not bought. {said}"
                                       + ("" if len(passed) > 1 else "; the version records no substitute")
                                       + ". Adviser to select.")
                    continue
                target_pos = choice.position
                mine = [p for p in positions if p.instrument_id == target_pos.instrument_id and not p.excluded]
                # Where it is held, it is bought; a scheme nobody holds goes where the mandate's other money is, as a pick does.
                # With nothing held at all, the line carries the account with the most cash.
                target_pos = (max(mine, key=lambda p: p.market_value) if mine
                              else _placed(replace(target_pos, account_id="")) if positions else target_pos)
                if passed:
                    limitations.append(f"'{cls}': {line} cannot be bought ({said}), so its recorded substitute "
                                       f"{choice.symbol} takes its place.")
                if not target_pos.tradeable:
                    schemes.note(index, why="private", why_text="; ".join(filter(None, (
                        said, f"{choice.symbol}: a private holding, subscribed outside the OMS"))))
                    limitations.append(
                        f"'{cls}' is {(-drift):.0%} under target. The model's scheme "
                        f"({target_pos.symbol} — {target_pos.name}) is a private-market holding, which is subscribed to "
                        f"outside the OMS rather than traded. {say_money(amount)} to allocate — adviser to arrange.")
                    continue
                asked += amount
                value, capped = _fits(share, target_pos.instrument_id), False
                if value <= 1e-6:
                    continue
                room = _limit_room(target_pos, _net_of(target_pos.instrument_id))
                if value > room:
                    capped, value = True, room
                    limitations.append(f"'{cls}': {target_pos.symbol} is limited to {max_position:.0%} of this mandate. "
                                       f"{say_money(amount - room)} to allocate - adviser to select.")
                if sleeves is not None:
                    room, term = sleeves.room(target_pos, value, orders)
                    if term:
                        capped = True
                        limitations.append(f"'{cls}': more than {say_money(room)} of {target_pos.symbol} would take '{term}' further "
                                           f"outside the IPS. {say_money(value - room)} to allocate - adviser to select.")
                        value = room
                    note = sleeves.unrecorded(target_pos) if value > 0 else None
                    if note:
                        limitations.append(note)
                spent = _buy(cls, target_pos, value, "Buy the model's scheme" if kind == "line" else f"Substitute for {line}",
                             role=kind, scheme=line)
                funded += spent
                if capped:
                    asked -= amount - spent     # a limit stopped it, not the cash
                if spent:
                    schemes.note(index, bought=kind)
            if asked - funded >= _SHORTFALL_WORTH_SAYING:
                underfunded.append((cls, asked, funded))

        # A class may fall short only because of what the IPS made us sell, so buys read it as it now stands.
        short = {c: d - sold_of_class.get(c, 0.0) / total_value for c, d in drifts.items()}
        if swapping:
            # A campaign buys each class back up to where it is to stand, from what was sold and the cash there is. A class
            # that only swaps schemes is bought first, so what its own sales raised is not spent on another class.
            for cls in sorted((c for c in classes if c != "cash"),
                              key=lambda c: (c in moved or bool(_past(c, drifts[c])), drifts[c], c)):
                stands_at = _stands_at(cls)
                left = sum(p.market_value - sold.get(p.holding_id, 0.0) for p in positions if p.asset_class == cls)
                if stands_at - left >= _SHORTFALL_WORTH_SAYING:
                    _buy_schemes(cls, (left - stands_at) / total_value, stands_at - left, stands_at=stands_at)
            _merge(orders, 0)

        for cls, drift in () if swapping else sorted(short.items(), key=lambda kv: kv[1], reverse=True):
            if cls == "cash" or _past(cls, drift) >= 0:
                continue
            wanted = (-drift) * total_value
            if schemes is not None:
                _buy_schemes(cls, drift, wanted)
                continue
            # Size the buy so the trade *and its fee* fit inside what is left.
            buy_value = _fits(wanted)
            # Cash too small to carry a fee may still buy an instrument that has none.
            if buy_value <= 1e-6 and not (no_fee and min(wanted, available) > 1e-6):
                underfunded.append((cls, wanted, 0.0))
                continue
            # Prefer an existing non-excluded holding in the class; else the instrument the
            # model nominates for it. Either way, not one the household sold at a loss inside
            # the window: buying it back would disallow that loss.
            candidates = [p for p in positions if p.asset_class == cls and not p.excluded
                          and p.instrument_id not in not_buyable and p.instrument_id not in restricted]
            pick = (model_instruments or {}).get(cls)
            # The fallback pick answers to what the holdings do (B-452): it may be a holding the shelf bars or the IPS
            # restricts, and neither is bought however it was arrived at.
            if pick is not None and (pick.instrument_id in not_buyable or pick.instrument_id in restricted):
                pick = None
            target_pos = next((p for p in candidates if p.instrument_id not in wash.no_buy), None)
            if target_pos is None and pick is not None and pick.instrument_id not in wash.no_buy:
                target_pos = pick
            if pick is not None and pick.instrument_id in (stand_ins or {}) and pick.instrument_id not in wash.no_buy:
                target_pos = next((p for p in candidates if p.instrument_id == pick.instrument_id), pick)
            if target_pos is None and (candidates or pick is not None):
                blocked = candidates[0] if candidates else pick
                window = wash.no_buy[blocked.instrument_id]
                held.append({"side": "buy", "symbol": blocked.symbol, "instrument_id": blocked.instrument_id,
                             "asset_class": cls, "value": round(buy_value, 2), **window})
                limitations.append(window.get("say") or (
                    f"'{cls}' is {(-drift):.0%} under target, but {blocked.symbol} was sold at a loss on "
                    f"{window['on']} in {window['account']} and buying it back now would disallow that "
                    f"loss. {say_money(buy_value)} to allocate from {window['clear_on']}, or into another "
                    f"instrument - adviser to select."
                ))
                continue
            if target_pos is None and any(p.asset_class == cls and p.instrument_id in not_buyable for p in positions):
                limitations.append(f"'{cls}' is {(-drift):.0%} under target, but what is held in it is barred by the "
                                   f"product shelf. {say_money(buy_value)} to allocate - adviser to select.")
                continue
            if target_pos is None and any(p.asset_class == cls and p.instrument_id in restricted for p in positions):
                limitations.append(f"'{cls}' is {(-drift):.0%} under target, but what is held in it is restricted by the "
                                   f"IPS. {say_money(buy_value)} to allocate - adviser to select.")
                continue
            if target_pos is None:
                limitations.append(
                    f"'{cls}' is {(-drift):.0%} under target, but the model names no instrument to "
                    f"buy and no account holds one — adviser to select manually."
                )
                continue
            if sleeves is not None:
                # A sleeve limit or the credit floor: where the first choice will not take it all, the one that takes most.
                others = [p for p in (*candidates, pick) if p is not None and p.tradeable and p.price > 0
                          and p.instrument_id not in {*wash.no_buy, *not_buyable, *restricted}]
                target_pos = sleeves.prefer(target_pos, others, buy_value, orders)
            if not target_pos.tradeable:
                # A private fund is subscribed to, not bought on a venue. Saying so is the
                # difference between an adviser knowing what to do and an order that would
                # be rejected downstream for reasons that look like a system fault.
                limitations.append(
                    f"'{cls}' is {(-drift):.0%} under target. The model's instrument for it "
                    f"({target_pos.symbol} — {target_pos.name}) is a private-market holding, "
                    f"which is subscribed to outside the OMS rather than traded. "
                    f"{say_money(buy_value)} to allocate — adviser to arrange."
                )
                continue
            if target_pos.price <= 0:
                limitations.append(
                    f"No usable price for {target_pos.symbol}, so '{cls}' cannot be bought "
                    f"— adviser to select manually."
                )
                continue
            target_pos = _placed(target_pos)
            buy_value = _fits(wanted, target_pos.instrument_id)     # sized to the fee on what was picked
            if buy_value <= 1e-6:
                underfunded.append((cls, wanted, 0.0))
                continue
            capped = False
            if max_position is not None and target_pos.instrument_id not in funds:
                already = sum(p.market_value for p in positions if p.instrument_id == target_pos.instrument_id)
                room = max(0.0, max_position * total_value - already)
                if buy_value > room:
                    capped = True
                    buy_value = room
                    limitations.append(
                        f"'{cls}' is {(-drift):.0%} under target, but {target_pos.symbol} is limited to "
                        f"{max_position:.0%} of this mandate. {say_money(wanted - room)} to allocate to "
                        f"another instrument - adviser to select."
                    )
            if sleeves is not None:
                room, term = sleeves.room(target_pos, buy_value, orders)
                if term:
                    capped = True
                    limitations.append(f"'{cls}' is {(-drift):.0%} under target, but more than {say_money(room)} of {target_pos.symbol} "
                                       f"would take '{term}' further outside the IPS. {say_money(buy_value - room)} to allocate "
                                       f"to another instrument - adviser to select.")
                    buy_value = room
                note = sleeves.unrecorded(target_pos) if buy_value > 0 else None
                if note:
                    limitations.append(note)
            replaced = (stand_ins or {}).get(target_pos.instrument_id)
            buy_value = (_buy(cls, target_pos, buy_value, f"Substitute for {replaced}") if replaced
                         else _buy(cls, target_pos, buy_value))
            if not buy_value:
                if not capped:
                    underfunded.append((cls, wanted, 0.0))
                continue
            # Flooring the quantity always leaves a buy a few cents under what was wanted. That is
            # rounding, not a shortfall, and reporting it told an adviser they were "$0 short".
            if not capped and wanted - buy_value >= _SHORTFALL_WORTH_SAYING:
                underfunded.append((cls, wanted, buy_value))

        _drop_small("buy")
        if swapping and min_trade:
            # A campaign never sells for a replacement it does not buy: where every purchase in a class fell under the
            # minimum, the class's sales go too, unless a purchase elsewhere is paid from them.
            for cls in sorted({d["asset_class"] for d in dropped if d["side"] == "buy"}):
                if any(o.side == "buy" and o.asset_class == cls for o in orders):
                    continue
                sales = _by_holding([o for o in orders if o.side == "sell" and o.asset_class == cls])
                sales = [(key, group) for key, group in sales if key not in required]
                spare = (cash - cash_floor
                         + sum(_gross(o) - _fee(_gross(o), o.instrument_id) for o in orders if o.side == "sell")
                         - sum(_gross(o) + _fee(_gross(o), o.instrument_id) for o in orders if o.side == "buy"))
                freed = sum(_gross(o) - _fee(_gross(o), o.instrument_id) for _, group in sales for o in group)
                if sales and freed <= spare + 1e-6:
                    for _, group in sales:
                        _leave_out(group, "what it would buy is under the minimum trade")

    for row in transfer_held.values():
        drawn = "; ".join(f"{say_money(t['amount'])} into {t['into']}" for t in row["transfers"])
        limitations.append(f"{row['symbol']} held back from the sale ({say_money(row['value'])}): a running systematic "
                           f"transfer draws from it ({drawn}).")
    for row in load_held.values():
        limitations.append(f"{row['units']:.12g} {row['symbol']} held back from the trim ({say_money(row['value'])}): {row['why']}, "
                           f"and this mandate holds loaded units.")

    # Say what could not be funded. Silently buying less than the target would look like a
    # completed rebalance that quietly left the portfolio off-model.
    for cls, wanted, funded in underfunded:
        shortfall = wanted - funded
        if not trim:
            limitations.append(f"'{cls}' needs {say_money(wanted)} to reach target; {say_money(funded)} is bought from free "
                               f"cash and no holding is trimmed for the rest.")
            continue
        limitations.append(
            f"'{cls}' needs {say_money(wanted)} to reach target but only {say_money(funded)} could be "
            f"funded from cash and sale proceeds — {say_money(shortfall)} short. Raising more "
            f"would exceed the CGT budget or the available cash"
            f"{', or sell units held for an exit load' if load_held else ''}"
            f"{', or sell a fund a systematic transfer draws from' if transfer_held else ''}"
            f"{', or place a trade under the stated minimum' if dropped else ''}."
        )
    if min_cash and underfunded:
        limitations.append(f"Buys stop at {say_money(min_cash * total_value)} of cash, the floor in the IPS.")

    if cgt_budget is not None and realised_gain > cgt_budget + 1e-6:
        breaches.append(
            f"Estimated realised gain {realised_gain:,.0f} exceeds CGT budget {cgt_budget:,.0f}."
        )

    turnover = sum(o.est_value for o in orders)
    return RebalanceResult(
        needs_rebalance=needs or bool(orders),
        drifted=drifted,
        total_value=round(total_value, 2),
        drift_band=drift_band,
        current_weights={c: round(w, 4) for c, w in current_weights.items()},
        target_weights=target_weights,
        drifts={c: round(d, 4) for c, d in drifts.items()},
        orders=orders,
        estimated_realised_gain=round(realised_gain, 2),
        harvested_losses=round(harvested, 2),
        turnover=round(turnover, 2),
        turnover_pct=round(turnover / total_value, 4) if total_value else 0.0,
        guardrail_breaches=breaches,
        limitations=limitations,
        max_drift=round(max_drift, 4),
        wash_sale_held=held,
        gains_by_bucket={b: round(g, 2) for b, g in gains_by_bucket.items()},
        schemes=schemes.rows(positions, orders) if schemes is not None else [],
        load_held=list(load_held.values()),
        transfer_held=list(transfer_held.values()),
        cannot_fill=sorted(cannot_fill),
        dropped=dropped,
    )
