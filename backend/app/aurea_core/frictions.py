"""What selling a holding costs besides tax, lot by lot: a fund's exit load, and the day a lot turns long-term (B-436).

An exit load is a term of a scheme's documents and never a default. For one holding it is read in this order:

  1. what a person recorded for the holding itself (the consolidation workbench: a rate, and the days it is charged for);
  2. what research recorded for the scheme (`scheme_facts`: slabs "x% within N days", or "the document states none");
  3. none, for a share or a unit sold on an exchange, because that sale is not a fund redemption;
  4. otherwise **not recorded** (None), which is never read as zero.

A scheme's "within N days" is read as including day N, the cautious reading, so a lot is free from the day after. A
holding's own record says "held fewer than N days", so a lot is free on day N. A load with no period is charged on
every redemption and no day avoids it. A load is worked at the price given, held flat.

Pure functions over lots, and one loader. Nothing here writes, places an order or estimates a rate.

API (B-434 extends this to proposal and order cards; the transition glidepath, B-436, reads it):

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

A lot is a dict with `units` and `acquired_on` (a date or YYYY-MM-DD). The long-term day is `tax_india.long_term_from`.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import scheme_facts, tax_india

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
