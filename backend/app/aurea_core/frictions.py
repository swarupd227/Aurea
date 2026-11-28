"""What trading a holding costs besides tax, lot by lot: a fund's exit load, securities transaction tax, and the day a lot
turns long-term (B-436, B-434).

An exit load is a term of a scheme's documents and never a default. For one holding it is read in this order:

  1. what a person recorded for the holding itself (the consolidation workbench: a rate, and the days it is charged for);
  2. what research recorded for the scheme (`scheme_facts`: slabs "x% within N days", or "the document states none");
  3. none, for a share or a unit sold on an exchange, because that sale is not a fund redemption;
  4. otherwise **not recorded** (None), which is never read as zero.

A scheme's "within N days" is read as including day N, the cautious reading, so a lot is free from the day after. A
holding's own record says "held fewer than N days", so a lot is free on day N. A load with no period is charged on
every redemption and no day avoids it. A load is worked at the price given, held flat.

Securities transaction tax is a law figure (`law_figures`, `in_stt_*`), read from the research notes, not from the Act or
its schedule, and unreviewed. Only the cases those notes state are assessed: delivery equity (each side) and units of an
equity oriented fund (a purchase, a sale on an exchange, a redemption to the fund). Any other instrument, and one with no
tax class recorded on it, is **not assessed**, never nil.

On a proposal or an order card (`for_orders`, India only) each sale also says which lots it takes, oldest first, which are
short-term, the day each turns long-term and clears its load, and what waiting for those days would change with today's
price held flat: the load, and the tax this sale alone would add to the taxpayer's year. A day in a later tax year has no
tax figure, because that year's other gains and losses are not on file. A price that is not real gives no rupee figure.

A mandate may record that it holds loaded units (`constraints["hold_loaded_units"]`, an adviser's, with a reason, no
default). The rebalancer then trims only the front of each queue that is free of load, a scheme with no load on file
included in what is held; a sale the IPS or an exclusion requires is not held. A direct order is flagged, not refused.

The pure functions and the readers write nothing; the one write is `set_hold`. Nothing here places an order or estimates
a rate.

API (the transition glidepath, B-436, reads the first part):

  Slab(rate, below_days)            `rate` (a fraction) is charged while a lot has been held fewer than `below_days` days;
                                    None: however long it has been held
  Load(slabs, basis, document, as_of)
                                    basis is "holding", "scheme" or "exchange"; no slabs means no load is charged
  load_of(instrument=, scheme=, holding=, form=, tax_class=) -> Load | None
                                    the load that applies to one holding. `scheme` is its `scheme_facts.SchemeFacts`,
                                    `holding` the consolidation facts dict (exit_load_rate, exit_load_days, document),
                                    `form` "folio" or "demat". None: not recorded
  loads_for(session, firm_id=, instruments=) -> {instrument_id: Load | None}
                                    the same for instruments held on the managed book, from the scheme records
  rate_on(load, acquired_on, sold_on) -> float | None
  load_free_on(load, acquired_on) -> date | None
                                    the first day a lot sells with no load. None where the load is not recorded, or where no
                                    day is free (`never_free`)
  never_free(load) -> bool
  charge(load, lots, price=, sold_on=, units=None) -> {load, loaded_units, units, rows}
                                    oldest lot first, as a redemption relieves them; load None where not recorded
  calendar(load, lots, price=, today=, tax_class=None) -> [{acquired_on, units, rate_today, load_today, load_free_on,
                                    never_free, long_term_from}]
  say(load) -> str                  the load in a few words

  stt_rule(instrument, side) -> {state, rate, figure, said, needs}
  sale(...)                         one sale's frictions, pure
  free_front(load, lots, today)     the units at the front of the queue that carry no load today
  for_orders(session, firm=, orders=, today=None) -> dict | None
                                    each order's frictions; None where no order is on an Indian household's account
  stored(payload) -> dict | None    a proposal's frictions as they stand against its current orders
  card_rows(result, money)          the Confirm card's rows
  holds_loaded(mandate), hold_conflicts(...), prepare_hold(...), set_hold(...)

A lot is a dict with `units` and `acquired_on` (a date or YYYY-MM-DD). The long-term day is `tax_india.long_term_from`.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, harvest_guard, law_figures, markets, scheme_facts, tax_india, wash_sale
from app.aurea_core.consolidation import TAX_CLASSES
from app.aurea_core.pricing import price_basis
from app.aurea_core.valuation import latest_prices
from app.core.security import UserRole
from app.models.graph import Account, Household, Mandate
from app.models.portfolio import Holding, Instrument, TaxLot
from app.models.tenant import Firm
from app.provenance import ledger

TOLERANCE = 1e-6
EXCHANGE_SUFFIXES = (".NS", ".BO")
EXCHANGE_TAX_CLASSES = ("listed_equity", "reit_invit")


@dataclass(frozen=True)
class Slab:
    rate: float
    below_days: int | None


@dataclass(frozen=True)
class Load:
    slabs: tuple[Slab, ...]
    basis: str                      # holding | scheme | exchange
    document: str | None = None
    as_of: date | None = None

    @property
    def charges(self) -> bool:
        return any(s.rate > 0 for s in self.slabs)


def _day(value) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def exchange_traded(instrument=None, *, form: str | None = None, tax_class: str | None = None) -> bool:
    """Whether a sale of this holding goes through an exchange. A folio never does."""
    if form == "folio":
        return False
    tags = (instrument.values_tags or {}) if instrument is not None else {}
    if instrument is not None and any(str(s or "").upper().endswith(EXCHANGE_SUFFIXES) for s in (instrument.symbol, instrument.market_symbol)):
        return True
    return tax_class in EXCHANGE_TAX_CLASSES and not (tags.get("amfi_code") or tags.get("fund_plan"))


def from_holding(record: dict | None) -> Load | None:
    """A holding's own recorded load, or None where no rate was recorded for it."""
    if not record or record.get("exit_load_rate") is None:
        return None
    rate, days = float(record["exit_load_rate"]), record.get("exit_load_days")
    slabs = (Slab(rate, None if days is None else int(days)),) if rate > 0 else ()
    return Load(slabs, "holding", record.get("document"), None)


def from_scheme(facts) -> Load | None:
    """The scheme's recorded load: slabs, or none where the document states none. None where no record states it."""
    if facts is None or facts.exit_load is None:
        return None
    source = facts.sources.get("exit_load")
    slabs = tuple(Slab(float(s["rate"]), int(s["within_days"]) + 1) for s in facts.exit_load)
    return Load(slabs, "scheme", source.document if source else None, source.as_of if source else None)


def load_of(*, instrument=None, scheme=None, holding: dict | None = None, form: str | None = None, tax_class: str | None = None) -> Load | None:
    found = from_holding(holding) or from_scheme(scheme)
    if found is not None:
        return found
    if exchange_traded(instrument, form=form, tax_class=tax_class):
        return Load((), "exchange")
    return None


async def loads_for(session: AsyncSession, *, firm_id: uuid.UUID, instruments: list) -> dict:
    facts = await scheme_facts.standing(session, firm_id=firm_id)
    return {i.id: load_of(instrument=i, scheme=facts.get(i.id), tax_class=(i.values_tags or {}).get("tax_class")) for i in instruments}


def rate_on(load: Load | None, acquired_on, sold_on) -> float | None:
    """The rate a lot would pay if sold that day. None where the load is not recorded."""
    if load is None:
        return None
    held = (_day(sold_on) - _day(acquired_on)).days
    # The shortest period the lot is still inside; a slab with no period is the last resort.
    for slab in sorted(load.slabs, key=lambda s: (s.below_days is None, s.below_days or 0)):
        if slab.below_days is None or held < slab.below_days:
            return slab.rate
    return 0.0


def never_free(load: Load | None) -> bool:
    return load is not None and any(s.rate > 0 and s.below_days is None for s in load.slabs)


def load_free_on(load: Load | None, acquired_on) -> date | None:
    if load is None or never_free(load):
        return None
    held = max((s.below_days for s in load.slabs if s.rate > 0), default=0)
    return _day(acquired_on) + timedelta(days=held)


def charge(load: Load | None, lots: list[dict], *, price: float, sold_on, units: float | None = None) -> dict:
    """The load on selling `units` (all of them where None) from these lots on a day, oldest lot first."""
    left = sum(float(l["units"]) for l in lots) if units is None else float(units)
    total, loaded, sold, rows = 0.0, 0.0, 0.0, []
    for lot in sorted(lots, key=lambda l: _day(l["acquired_on"])):
        if left <= TOLERANCE:
            break
        take = min(float(lot["units"]), left)
        left -= take
        sold += take
        rate = rate_on(load, lot["acquired_on"], sold_on)
        amount = None if rate is None else take * price * rate
        if rate:
            loaded += take
            total += amount
        rows.append({"acquired_on": _day(lot["acquired_on"]).isoformat(), "units": round(take, 6), "rate": rate,
                     "load": None if amount is None else round(amount, 2)})
    return {"load": None if load is None else round(total, 2), "loaded_units": None if load is None else round(loaded, 6),
            "units": round(sold, 6), "rows": rows}


def calendar(load: Load | None, lots: list[dict], *, price: float, today: date, tax_class: str | None = None) -> list[dict]:
    """Each lot, oldest first: what it would pay today, the day it is free of load, and the day it turns long-term."""
    out = []
    for lot in sorted(lots, key=lambda l: _day(l["acquired_on"])):
        acquired = _day(lot["acquired_on"])
        rate = rate_on(load, acquired, today)
        free = load_free_on(load, acquired)
        turns = tax_india.long_term_from(tax_class, acquired) if tax_class else None
        out.append({"acquired_on": acquired.isoformat(), "units": round(float(lot["units"]), 6), "rate_today": rate,
                    "load_today": None if rate is None else round(float(lot["units"]) * price * rate, 2),
                    "load_free_on": free.isoformat() if free else None, "never_free": never_free(load),
                    "long_term_from": turns.isoformat() if turns else None})
    return out


def say(load: Load | None) -> str:
    if load is None:
        return "Exit load not recorded"
    if load.basis == "exchange":
        return "Sold on an exchange: no fund exit load"
    parts = []
    for s in load.slabs:
        if s.rate <= 0:
            continue
        pct = f"{round(s.rate * 100, 4):g}%"
        if s.below_days is None:
            parts.append(f"{pct} on every redemption")
        elif load.basis == "scheme":
            parts.append(f"{pct} within {s.below_days - 1} days")
        else:
            parts.append(f"{pct} held under {s.below_days} days")
    return "; ".join(parts) or "Document states none"


# ── Securities transaction tax ───────────────────────────────────────────────

STT_DELIVERY = "in_stt_equity_delivery_rate"
STT_FUND_BUY = "in_stt_equity_fund_purchase_rate"
STT_FUND_EXCHANGE = "in_stt_equity_fund_exchange_sale_rate"
STT_FUND_REDEEM = "in_stt_equity_fund_redemption_rate"
STT_FIGURES = (STT_DELIVERY, STT_FUND_BUY, STT_FUND_EXCHANGE, STT_FUND_REDEEM)


def stt_rule(instrument, side: str) -> dict:
    """The securities transaction tax figure for one trade, or why it cannot be said. Read from the tax class recorded on
    the instrument only: a class assumed from the asset class could put the rate out by a hundred times."""
    klass = ((instrument.values_tags or {}) if instrument is not None else {}).get("tax_class")
    out = {"state": "not_assessed", "rate": None, "figure": None, "said": None, "needs": None}
    if not klass:
        return {**out, "needs": "no tax class is recorded on the instrument"}
    exchange = exchange_traded(instrument, tax_class=klass)
    key = said = None
    if klass == "listed_equity" and exchange:
        key, said = STT_DELIVERY, "delivery equity, each side"
    elif klass == "equity_fund" and side == "buy":
        key, said = STT_FUND_BUY, "purchase of an equity oriented fund unit"
    elif klass == "equity_fund":
        key, said = ((STT_FUND_EXCHANGE, "equity oriented fund unit sold on an exchange") if exchange
                     else (STT_FUND_REDEEM, "equity oriented fund unit redeemed to the fund"))
    if key is None:
        label = str(TAX_CLASSES.get(klass) or klass.replace("_", " "))
        return {**out, "needs": f"no rate is on file for the tax class '{label}': its entry in the STT schedule has to be read and recorded"}
    return {**out, "state": "assessed", "figure": key, "said": said}


def _stt(instrument, side: str, value: float | None, today: date) -> dict:
    rule = stt_rule(instrument, side)
    if rule["state"] != "assessed":
        return {**rule, "amount": None}
    rule["rate"] = float(law_figures.value(rule["figure"], today))
    if value is None:
        return {**rule, "state": "not_assessed", "amount": None, "needs": "a real price"}
    return {**rule, "amount": round(value * rule["rate"], 2)}


# ── One sale ─────────────────────────────────────────────────────────────────

SHORT = (tax_india.ST_EQUITY, tax_india.ST_SLAB)
NEEDS_LOAD = "no exit load is on file for it: the scheme's is recorded from its documents"
MAX_WAITS = 12
NOT_MODELLED = [
    "Stamp duty, brokerage, GST on charges and exchange and SEBI fees",
    "A load that differs between a redemption and a switch, or a share of units free of load",
    "Securities transaction tax on anything but delivery equity and equity oriented fund units",
    "Price movement: today's price is held flat",
]
BASIS = ("Today's price held flat; every figure is an estimate. A waiting tax figure is this sale alone against the "
         "taxpayer's year. STT rates are law figures read from a research note, not from the STT schedule.")


def _take(lots: list[dict], units: float, skip: float = 0.0) -> tuple[list[dict], float]:
    """The lots a sale of `units` relieves, oldest first, after `skip` units earlier orders take; and what is not covered."""
    out, left = [], float(units)
    for lot in sorted(lots, key=lambda l: _day(l["acquired_on"])):
        have = float(lot["units"])
        gone = min(have, skip)
        skip -= gone
        take = min(have - gone, left)
        if take <= TOLERANCE:
            continue
        out.append({**lot, "units": take})
        left -= take
        if left <= TOLERANCE:
            break
    return out, max(left, 0.0)


def _year_of(day: date) -> str:
    return markets.tax_year(markets.MARKETS["IN"], day)["label"]


def _tax(rows: list[dict], sold_on: date, tax_class: str, position: dict | None) -> tuple[float | None, str | None]:
    """The tax this sale alone adds to the taxpayer's year if made on a day, or what is missing to say it."""
    if position is None:
        return None, "the taxpayer's year is not on file"
    if any(r["gain"] is None for r in rows):
        return None, "there is no real price"
    if _year_of(sold_on) != position["tax_year"]:
        return None, f"it falls in Tax Year {_year_of(sold_on)}, whose other gains and losses are not on file"
    buckets: dict[str, float] = {}
    for r in rows:
        b = tax_india.bucket(tax_class, _day(r["acquired_on"]), sold_on)
        buckets[b] = buckets.get(b, 0.0) + r["gain"]
    worked = tax_india.proposal_tax(buckets, position)
    if "slab_rate" in worked["incomplete"]:
        return None, "the taxpayer's slab rate is not on file"
    return worked["estimated_tax"], None


def sale(*, units: float, price: float | None, lots: list[dict] | None, today: date, load: Load | None, tax_class: str,
         position: dict | None = None, fmv: float | None = None, skip: float = 0.0, lots_needs: str | None = None) -> dict:
    """The exit load, the lots and the waiting dates of one sale. `price` is None where it is not real. `lots` carry
    `units`, `acquired_on` and `cost_per_unit`. Nothing is worked from a lot that is not on file."""
    taken, short_by = _take(lots or [], units, skip)
    if lots_needs is None and (not lots or short_by > TOLERANCE):
        lots_needs = (f"the tax lots on file do not cover {short_by:g} of these units" if lots else "no tax lot is on file for it")
    rows = []
    for lot in ([] if lots_needs else taken):
        acquired, n = _day(lot["acquired_on"]), float(lot["units"])
        turns = tax_india.long_term_from(tax_class, acquired)
        gain = None
        if price is not None:
            cost = tax_india.grandfathered_cost(tax_class, acquired, float(lot["cost_per_unit"]) * n, price * n,
                                                None if fmv is None else float(fmv) * n)
            gain = price * n - cost
        rate, free = rate_on(load, acquired, today), load_free_on(load, acquired)
        rows.append({"acquired_on": acquired.isoformat(), "units": round(n, 6), "gain": None if gain is None else round(gain, 2),
                     "short_term": tax_india.bucket(tax_class, acquired, today) in SHORT,
                     "long_term_from": turns.isoformat() if turns else None, "never_long": turns is None,
                     "load_rate": rate, "load_free_on": free.isoformat() if free else None,
                     "load_today": None if rate is None or price is None else round(n * price * rate, 2)})

    loaded = sum(r["units"] for r in rows if r["load_rate"])
    block = {"state": "not_assessed", "amount": None, "loaded_units": None, "terms": say(load),
             "document": load.document if load else None, "needs": None}
    if load is None:
        block["needs"] = NEEDS_LOAD
    elif load.basis == "exchange":
        block.update(state="exchange", amount=0.0, loaded_units=0.0)
    elif not load.charges:
        block.update(state="none", amount=0.0, loaded_units=0.0)
    elif lots_needs:
        block["needs"] = lots_needs
    elif price is None:
        block.update(loaded_units=round(loaded, 6), needs="there is no real price")
    else:
        block.update(state="charged" if loaded > TOLERANCE else "free", loaded_units=round(loaded, 6),
                     amount=round(sum(r["load_today"] for r in rows), 2))

    short = [r for r in rows if r["short_term"]]
    turning = sorted(r["long_term_from"] for r in short if r["long_term_from"])
    never = sum(r["units"] for r in short if r["never_long"])
    summary = None
    if short:
        summary = {"lots": len(short), "units": round(sum(r["units"] for r in short), 6),
                   "gain": None if price is None else round(sum(r["gain"] for r in short), 2),
                   "clears_from": turning[0] if turning else None, "clears_to": turning[-1] if turning else None,
                   "never_long_units": round(never, 6)}

    # What waiting changes: each day a lot taken clears its load or turns long-term, worked as if sold that day.
    days = sorted({_day(r["load_free_on"]) for r in rows if r["load_rate"] and r["load_free_on"] and _day(r["load_free_on"]) > today}
                  | {_day(d) for d in turning if _day(d) > today})
    now_tax, now_needs = _tax(rows, today, tax_class, position) if rows else (None, lots_needs)
    waits = []
    for day in days:
        then_load = None
        if load is not None and price is not None:
            then_load = round(sum(r["units"] * price * rate_on(load, r["acquired_on"], day) for r in rows), 2)
        still = [r for r in rows if tax_india.bucket(tax_class, _day(r["acquired_on"]), day) in SHORT]
        then_tax, needs = _tax(rows, day, tax_class, position)
        waits.append({
            "on": day.isoformat(), "exit_load": then_load,
            "exit_load_saved": None if then_load is None or block["amount"] is None else round(block["amount"] - then_load, 2),
            "short_term_units": round(sum(r["units"] for r in still), 6),
            "short_term_gain": None if price is None else round(sum(r["gain"] for r in still), 2),
            "tax": then_tax, "tax_needs": needs,
            "tax_change": None if then_tax is None or now_tax is None else round(then_tax - now_tax, 2),
        })
    more = max(0, len(waits) - MAX_WAITS)
    if more:
        waits = waits[:MAX_WAITS - 1] + waits[-1:]
    return {"exit_load": block, "lots": None if lots_needs else rows, "lots_needs": lots_needs, "short_term": summary,
            "tax_today": now_tax, "tax_needs": now_needs, "waits": waits, "waits_not_shown": more,
            # Something taken never stops being loaded, or never turns long-term: no day clears it all.
            "never_clears": never > TOLERANCE or (never_free(load) and loaded > TOLERANCE)}


def free_front(load: Load | None, lots: list[dict], today: date) -> tuple[float, date | None]:
    """The units at the front of a first-in first-out queue that carry no load today, and the day the first loaded lot
    is free (None where nothing is loaded, no day frees it, or the load is not recorded: then nothing is known free)."""
    if load is None:
        return 0.0, None
    free = 0.0
    for lot in sorted(lots, key=lambda l: _day(l["acquired_on"])):
        if rate_on(load, lot["acquired_on"], today):
            return free, load_free_on(load, lot["acquired_on"])
        free += float(lot["units"])
    return free, None


# ── Orders on the book ───────────────────────────────────────────────────────

async def _lots_of(session: AsyncSession, account_id: uuid.UUID, instrument_id: uuid.UUID) -> list[dict]:
    lots = (await session.execute(
        select(TaxLot).join(Holding, Holding.id == TaxLot.holding_id)
        .where(Holding.account_id == account_id, Holding.instrument_id == instrument_id)
        .order_by(TaxLot.acquired_on, TaxLot.id))).scalars().all()
    return [{"units": float(l.quantity), "cost_per_unit": float(l.cost_per_unit), "acquired_on": l.acquired_on} for l in lots]


async def _indian(session: AsyncSession, firm: Firm, mandate: Mandate | None) -> bool:
    if mandate is None:
        return harvest_guard.applies(firm, None)
    household_id = await wash_sale.household_of(session, mandate)
    household = await session.get(Household, household_id) if household_id else None
    return harvest_guard.applies(firm, household.values if household else None)


def totals(rows: list[dict]) -> dict:
    loads = [r["exit_load"] for r in rows if r["side"] == "sell"]
    stts = [r["stt"] for r in rows]
    days = [w["on"] for r in rows for w in r.get("waits") or []]

    def added(parts: list[dict]) -> float | None:
        """None where nothing could be worked out: a total of nothing assessed is not nil."""
        known = [p["amount"] for p in parts if p["amount"] is not None]
        return round(sum(known), 2) if known else None

    return {
        "sales": len(loads), "exit_load": added(loads), "exit_load_not_assessed": sum(1 for l in loads if l["amount"] is None),
        "stt": added(stts), "stt_not_assessed": sum(1 for s in stts if s["amount"] is None),
        "sales_with_short_term": sum(1 for r in rows if r.get("short_term")),
        "lots_not_assessed": sum(1 for r in rows if r.get("lots_needs")),
        "next_clear_on": min(days) if days else None,
    }


async def for_orders(session: AsyncSession, *, firm: Firm, orders: list[dict], today: date | None = None) -> dict | None:
    """Each order's frictions at today's price: an order carries side, account_id, instrument_id and quantity. Only orders
    on an Indian household's account are worked; None where there is none. Writes nothing."""
    wanted = [o for o in orders or [] if o.get("account_id") and o.get("instrument_id")]
    if not wanted:
        return None
    account_ids = {uuid.UUID(str(o["account_id"])) for o in wanted}
    accounts = {a.id: a for a in (await session.execute(
        select(Account).where(Account.firm_id == firm.id, Account.id.in_(list(account_ids))))).scalars().all()}
    mandates, indian = {}, {}
    for a in accounts.values():
        mandates[a.id] = await session.get(Mandate, a.mandate_id) if a.mandate_id else None
        indian[a.id] = await _indian(session, firm, mandates[a.id])
    if not any(indian.values()):
        return None

    from app.aurea_core import counsel_review, tax_india_full
    from app.foundation import owners as foundation_owners

    today = today or firm_time.today(firm)
    ids = {uuid.UUID(str(o["instrument_id"])) for o in wanted}
    instruments = {i.id: i for i in (await session.execute(
        select(Instrument).where(Instrument.firm_id == firm.id, Instrument.id.in_(list(ids))))).scalars().all()}
    facts = await scheme_facts.standing(session, firm_id=firm.id)
    prices = await latest_prices(session, firm.id)
    fmv = await tax_india_full.fmv_map(session, firm.id)
    no_lots = foundation_owners.lacks(firm, "tax_lots")
    positions: dict = {}
    taken: dict[tuple, float] = {}
    rows = []
    for o in wanted:
        account = accounts.get(uuid.UUID(str(o["account_id"])))
        inst = instruments.get(uuid.UUID(str(o["instrument_id"])))
        if account is None or inst is None or not indian[account.id]:
            continue
        side, units = str(o.get("side") or "").lower(), float(o.get("quantity") or 0)
        quote = prices.get(inst.id)
        basis = price_basis(quote.source, quote.is_real) if quote else None
        price = float(quote.close) if quote and basis != "synthetic" else None
        value = None if price is None else units * price
        mandate = mandates[account.id]
        load = load_of(instrument=inst, scheme=facts.get(inst.id), tax_class=(inst.values_tags or {}).get("tax_class"))
        row = {"side": side, "symbol": inst.symbol, "name": inst.name, "instrument_id": str(inst.id), "account_id": str(account.id),
               "account": account.name, "mandate_id": str(mandate.id) if mandate else None, "quantity": units, "price": price,
               "price_basis": basis, "price_on": quote.as_of.isoformat() if quote else None,
               "value": None if value is None else round(value, 2), "stt": _stt(inst, side, value, today)}
        if side == "sell":
            if mandate is not None and mandate.id not in positions:
                positions[mandate.id] = await tax_india.position_for(session, firm, mandate, today=today)
            key = (account.id, inst.id)
            row.update(sale(units=units, price=price, lots=await _lots_of(session, account.id, inst.id), today=today, load=load,
                            tax_class=tax_india.tax_class_of(inst), position=positions.get(mandate.id) if mandate else None,
                            fmv=fmv.get(inst.id), skip=taken.get(key, 0.0), lots_needs=no_lots))
            taken[key] = taken.get(key, 0.0) + units
        else:
            # A purchase pays no exit load; what it buys carries the scheme's terms and starts its own clock today.
            turns = tax_india.long_term_from(tax_india.tax_class_of(inst), today)
            row.update(exit_load={"state": "purchase", "amount": 0.0, "loaded_units": None, "terms": say(load),
                                  "document": load.document if load else None, "needs": None},
                       long_term_from_if_bought_today=turns.isoformat() if turns else None)
        rows.append(row)
    if not rows:
        return None
    cited = sorted({r["stt"]["figure"] for r in rows if r["stt"]["figure"]})
    result = {"as_of": today.isoformat(), "price_note": "Today's price, held flat", "orders": rows, "totals": totals(rows),
              "law": law_figures.cited(cited, today), "not_modelled": NOT_MODELLED, "basis": BASIS}
    # Each STT figure travels with what counsel said about it on the day it was worked.
    return await counsel_review.annotate(session, firm, result)


def stored(payload: dict | None) -> dict | None:
    """A proposal's frictions as worked when it was made, for the orders it holds now. An order whose size has changed
    since has none here: the Confirm card works it again."""
    found = (payload or {}).get("frictions")
    if not found:
        return None
    orders = (payload or {}).get("order_set") or []
    now = {(str(o.get("account_id")), str(o.get("instrument_id")), str(o.get("side"))): float(o.get("quantity") or 0) for o in orders}
    rows = [r for r in found["orders"]
            if abs(now.get((r["account_id"], r["instrument_id"], r["side"]), -1.0) - r["quantity"]) <= TOLERANCE]
    changed = len(orders) - len(rows)
    return {**found, "orders": rows, "totals": totals(rows), **({"orders_changed": changed} if changed > 0 else {})}


def brief(found: dict | None) -> dict | None:
    """The frictions without the lot by lot rows, for the proposals list."""
    if not found:
        return None
    return {"as_of": found["as_of"], "totals": found["totals"], "price_note": found["price_note"],
            "orders": [{**{k: v for k, v in r.items() if k not in ("lots", "waits", "name")}, "last_wait": (r.get("waits") or [None])[-1]}
                       for r in found["orders"]]}


# ── The Confirm card ─────────────────────────────────────────────────────────

def basis_of(found: dict) -> str:
    """What the figures rest on, with counsel's word on the rates they used."""
    states = [(f.get("counsel") or {}).get("state", "not_reviewed") for f in found["law"]]
    if not states or all(s == "confirmed" for s in states):
        return found["basis"]
    unread = " Counsel has not reviewed the rates used." if all(s == "not_reviewed" for s in states) else " Counsel has not confirmed every rate used."
    return found["basis"] + unread

def _units(n: float) -> str:
    return f"{n:,.3f}".rstrip("0").rstrip(".")


def _pct(rate: float) -> str:
    return f"{round(rate * 100, 4):g}%"


def card_rows(found: dict | None, money) -> list[tuple[str, str]]:
    """The frictions as a Confirm card lists them: one row for each kind, a line for each order with something to say."""
    if not found:
        return []
    on = lambda d: firm_time.spoken(date.fromisoformat(d))  # noqa: E731
    sales = [r for r in found["orders"] if r["side"] == "sell"]
    load_lines = []
    for r in sales:
        load = r["exit_load"]
        if load["state"] == "charged":
            free = max((x["load_free_on"] for x in r["lots"] if x["load_rate"] and x["load_free_on"]), default=None)
            load_lines.append(f"{r['symbol']}: {money(load['amount'])} on {_units(load['loaded_units'])} units"
                              + (f", all free from {on(free)}" if free else ", no day frees them") + f" ({load['terms']})")
        elif load["state"] == "free":
            load_lines.append(f"{r['symbol']}: nil today ({load['terms']})")
        elif load["state"] == "none":
            load_lines.append(f"{r['symbol']}: nil, the document states none")
        elif load["state"] == "exchange":
            load_lines.append(f"{r['symbol']}: no fund load, sold on an exchange")
        else:
            load_lines.append(f"{r['symbol']}: not assessed, {load['needs']}")
    stt_lines = [f"{money(found['totals']['stt'])} in all assessed"] if found["totals"]["stt"] is not None and len(found["orders"]) > 1 else []
    for r in found["orders"]:
        t = r["stt"]
        stt_lines.append(f"{r['symbol']}: {money(t['amount'])} at {_pct(t['rate'])}" if t["amount"] is not None
                         else f"{r['symbol']}: not assessed, {t['needs']}")
    short_lines, wait_lines = [], []
    for r in sales:
        if r["lots_needs"]:
            short_lines.append(f"{r['symbol']}: not assessed, {r['lots_needs']}")
            continue
        short = r["short_term"]
        if short:
            first, last = short["clears_from"], short["clears_to"]
            when = "" if not first else f", long-term from {on(first)}" if first == last else f", long-term from {on(first)} to {on(last)}"
            never = f", {_units(short['never_long_units'])} units never long-term" if short["never_long_units"] else ""
            gain = "gain not assessed" if short["gain"] is None else f"{'loss' if short['gain'] < 0 else 'gain'} {money(abs(short['gain']))}"
            short_lines.append(f"{r['symbol']}: {_units(short['units'])} units in {short['lots']} lot(s), {gain}{when}{never}")
        waits = r["waits"]
        for w in ([waits[0], waits[-1]] if len(waits) > 1 else waits):
            parts = []
            if r["exit_load"]["amount"] and w["exit_load"] is not None:
                parts.append(f"load {money(r['exit_load']['amount'])} becomes {money(w['exit_load'])}")
            if w["tax_change"] is not None:
                parts.append(f"tax {money(r['tax_today'])} becomes {money(w['tax'])}")
            else:
                parts.append(f"tax not assessed: {w['tax_needs'] or r['tax_needs']}")
            wait_lines.append(f"{r['symbol']} sold {on(w['on'])}: " + ", ".join(parts))
    if sales and not short_lines:
        short_lines.append("None of the units sold is short-term")
    pairs = [("Exit load", "\n".join(load_lines)), ("STT", "\n".join(stt_lines)), ("Short-term", "\n".join(short_lines)),
             ("If you wait", "\n".join(wait_lines)), ("Basis", basis_of(found))]
    return [(k, v) for k, v in pairs if v]


# ── Holding loaded units ─────────────────────────────────────────────────────

HOLD_KEY = "hold_loaded_units"
SETTERS = (UserRole.ADVISER,)
REFUSED_SET = "An adviser records whether a mandate holds loaded units."


class FrictionError(ValueError):
    """This cannot be read or recorded, with the reason."""


def hold_record(mandate: Mandate) -> dict | None:
    """What an adviser recorded for the mandate, or None where nothing was: there is no default."""
    found = (mandate.constraints or {}).get(HOLD_KEY)
    return found if isinstance(found, dict) else None


def holds_loaded(mandate: Mandate) -> bool:
    return bool((hold_record(mandate) or {}).get("on"))


async def hold_conflicts(session: AsyncSession, firm: Firm, mandate: Mandate, orders: list[dict], *, today: date | None = None) -> list[str]:
    """The sales that would take units still loaded, or of unknown load, on a mandate that holds them. A sale the IPS
    or an exclusion requires carries `load_exempt` and is not read."""
    if not holds_loaded(mandate):
        return []
    today = today or firm_time.today(firm)
    facts = await scheme_facts.standing(session, firm_id=firm.id)
    taken: dict[tuple, float] = {}
    out = []
    for o in orders:
        if str(o.get("side")) != "sell" or not o.get("account_id") or not o.get("instrument_id"):
            continue
        account_id, instrument_id = uuid.UUID(str(o["account_id"])), uuid.UUID(str(o["instrument_id"]))
        key, units = (account_id, instrument_id), float(o.get("quantity") or 0)
        taken[key] = taken.get(key, 0.0) + units
        if o.get("load_exempt"):
            continue
        inst = await session.get(Instrument, instrument_id)
        if inst is None:
            continue
        load = load_of(instrument=inst, scheme=facts.get(instrument_id), tax_class=(inst.values_tags or {}).get("tax_class"))
        if load is not None and not load.charges:
            continue
        free, until = free_front(load, await _lots_of(session, account_id, instrument_id), today)
        over = min(taken[key] - free, units)
        if over <= 1e-4:
            continue
        why = ("no exit load is on file for it" if load is None
               else f"under an exit load until {firm_time.spoken(until)}" if until else "under an exit load that no day frees")
        out.append(f"{_units(over)} of the {inst.symbol} units sold are not known to be free of load: {why}.")
    return out


async def holdings_of(session: AsyncSession, firm: Firm, mandate: Mandate) -> list[dict]:
    """A sale of everything the mandate holds, account by account: the orders a calendar of its frictions is read from."""
    held = (await session.execute(
        select(Holding, Instrument.symbol).join(Account, Account.id == Holding.account_id)
        .join(Instrument, Instrument.id == Holding.instrument_id)
        .where(Account.mandate_id == mandate.id, Holding.firm_id == firm.id, Holding.quantity > 0)
        .order_by(Account.name, Instrument.symbol))).all()
    return [{"side": "sell", "account_id": str(h.account_id), "instrument_id": str(h.instrument_id), "quantity": float(h.quantity),
             "symbol": symbol} for h, symbol in held]


async def mandate_of(session: AsyncSession, firm: Firm, mandate_id) -> Mandate:
    try:
        found = await session.get(Mandate, mandate_id if isinstance(mandate_id, uuid.UUID) else uuid.UUID(str(mandate_id)))
    except (TypeError, ValueError):
        raise FrictionError("Give the mandate by its id from a read tool.")
    if found is None or found.firm_id != firm.id:
        raise FrictionError("Mandate not found or access denied.")
    return found


async def prepare_hold(session: AsyncSession, firm: Firm, role, *, mandate_id=None, hold=None, reason: str | None = None) -> dict:
    if str(role) not in {str(r) for r in SETTERS}:
        raise FrictionError(REFUSED_SET)
    mandate = await mandate_of(session, firm, mandate_id)
    if not await _indian(session, firm, mandate):
        raise FrictionError("Holding loaded units is recorded for a household taxed in India.")
    if isinstance(hold, str):
        hold = {"true": True, "yes": True, "false": False, "no": False}.get(hold.strip().lower())
    if not isinstance(hold, bool):
        raise FrictionError("Say whether the mandate holds loaded units: true or false. There is no default.")
    said = " ".join(str(reason or "").split())
    if len(said) < 5:
        raise FrictionError("Give the reason, in the adviser's words.")
    before = hold_record(mandate)
    if before is not None and bool(before.get("on")) == hold:
        raise FrictionError(f"That is already recorded for {mandate.name}: loaded units are {'held' if hold else 'not held'}.")
    found = await for_orders(session, firm=firm, orders=await holdings_of(session, firm, mandate))
    rows = (found or {}).get("orders", [])
    return {"mandate": mandate, "before": before, "hold": hold, "reason": said,
            "loaded": [r for r in rows if r["exit_load"]["state"] == "charged"],
            "unknown": [r for r in rows if r["exit_load"]["amount"] is None]}


async def set_hold(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_hold(session, firm, role, **terms)
    mandate = p["mandate"]
    record = {"on": p["hold"], "by": by, "set_on": firm_time.today(firm).isoformat(), "reason": p["reason"]}
    mandate.constraints = {**(mandate.constraints or {}), HOLD_KEY: record}
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="exit_load_hold_recorded", actor=by,
                              content={"mandate_id": str(mandate.id), "before": p["before"], **record})
    return {"mandate": mandate, **record}
