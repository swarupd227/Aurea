"""Index fund against ETF, and an ETF's recorded screen, for the order that trades it (B-542, India L200-6).

What a passive product needs is the requirements document's operational point: an index fund transacts at NAV on the fund rail, takes a SIP
and needs no demat; an ETF needs a demat and a broker, trades on the exchange through the day and has a premium or discount to its iNAV. That
table (`VEHICLES`) is mechanics as the document states them, assumed and not reviewed by counsel, and it says so wherever it is read.

Which instrument is which is recorded by research or the portfolio team, never read from a name. Beside it they record what a screen or a
document states, with its date, added and never edited, each fact standing on its own as the latest record that states it:

  spread            the bid-ask spread, percent of the price, as the screen shows it.
  premium/discount  percent against the iNAV the screen or document states, a premium positive. No iNAV is held or fetched, and an ETF's price is
                    never called a net asset value.
  traded value      the average value traded a day in rupees, with the days the average spans.

A reading of a screen is "not assessed" where nothing is recorded: nothing is estimated, and no feed is read. Otherwise it is judged against lines
(`LINES`) which are this module's own, assumed and unreviewed: a spread above the line, an average traded value below it, a record older than the age
line, or an order that is a large share of a day's traded value. They are named wherever they are used, so nobody takes them for a rule of law.

The order check (`order_flags`) is read by `order_guard.review`. It **flags and refuses nothing**: the guard refuses what a person cannot do
(the account, the mandate, the IPS, the shelf, the tax window) and notes what a person should look at before confirming. A market order is the only
kind a direct order places, so every order in an instrument recorded as an ETF is a market order, and one whose screen is absent, stale or thin is
named, with the limit-order discipline the document teaches. An instrument not recorded as an ETF is not read as one.

Read API (firm_id is keyword-only):
    facts_of(session, firm_id=..., instrument_id=...)    EtfFacts, every fact None where nothing is on file
    standing(session, firm_id=...)                       {instrument_id: EtfFacts}
    reading(facts, today, order_value=None)              the screen's state and reasons, against the lines
    order_flags(session, firm, orders, instruments)      the sentences for market orders on an ETF with an unreadable screen
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, scheme_facts
from app.core.db import utcnow
from app.models.etf_facts import EtfFact
from app.models.portfolio import Instrument
from app.models.tenant import Firm
from app.provenance import ledger

VEHICLES = {
    "etf": {"label": "ETF", "demat": True, "broker": True, "sip": False, "rail": "Exchange, through the day", "premium_layer": True},
    "index_fund": {"label": "Index fund", "demat": False, "broker": False, "sip": True, "rail": "Fund rail, at NAV", "premium_layer": False},
}
NEEDS_NOTE = ("As the requirements document states them, assumed and not reviewed by counsel. SIPs here run on fund units only (sip.py), "
              "so an ETF takes none.")
# Assumed, unreviewed lines this module reads a screen against. They are a desk's judgement and no law, and the people who record may want others.
LINES = {"max_spread_pct": 0.5, "min_traded_value": 10_000_000.0, "max_age_days": 7, "max_order_share_pct": 1.0}
LINES_NOTE = "Assumed lines, not reviewed and not law: a desk's judgement of thin."
LABELS = {"vehicle": "Vehicle", "spread_pct": "Spread", "premium_discount_pct": "Premium or discount", "avg_traded_value": "Average traded value"}
GROUPS = {"vehicle": ("vehicle",), "spread_pct": ("spread_pct",), "premium_discount_pct": ("premium_discount_pct",),
          "avg_traded_value": ("avg_traded_value", "traded_value_days")}
NOT_MODELLED = [
    "An iNAV feed, a live spread or a live traded value: a fact changes only when a person records a later screen or document",
    "An ETF's price called a net asset value: no iNAV is held, and a premium is only what a record states",
    "A limit price worked out for an order: a direct order here is placed at market, so the check names the risk and a person decides",
    "Tracking difference against the index (no index series is held)",
]
NOTE = "Recorded by a person from a screen or document with its date, not fetched; a fact not recorded is not assessed"


class EtfError(ValueError):
    """This cannot be recorded, with the reason."""


@dataclass(frozen=True)
class EtfFacts:
    instrument_id: uuid.UUID
    vehicle: str | None = None
    spread_pct: float | None = None
    premium_discount_pct: float | None = None
    avg_traded_value: float | None = None
    traded_value_days: int | None = None
    sources: dict = field(default_factory=dict)


# -- Standing facts -------------------------------------------------------------------------------------------------------

async def history(session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID | None = None, instrument_ids=None) -> list[EtfFact]:
    stmt = select(EtfFact).where(EtfFact.firm_id == firm_id)
    if instrument_id is not None:
        stmt = stmt.where(EtfFact.instrument_id == instrument_id)
    if instrument_ids is not None:
        stmt = stmt.where(EtfFact.instrument_id.in_(list(instrument_ids)))
    return list((await session.execute(stmt.order_by(EtfFact.as_of, EtfFact.created_at, EtfFact.id))).scalars().all())


def _stand(instrument_id: uuid.UUID, rows: list[EtfFact]) -> EtfFacts:
    values: dict = {}
    sources: dict = {}
    for row in rows:        # oldest first, so a later record that states a fact stands over it
        for lead, columns in GROUPS.items():
            if getattr(row, lead) is None:
                continue
            for column in columns:
                value = getattr(row, column)
                values[column] = float(value) if column in ("spread_pct", "premium_discount_pct", "avg_traded_value") and value is not None else value
            sources[lead] = scheme_facts.Source(row.document, row.as_of, row.recorded_by)
    return EtfFacts(instrument_id=instrument_id, sources=sources, **values)


def _group(rows: list[EtfFact]) -> dict[uuid.UUID, EtfFacts]:
    grouped: dict[uuid.UUID, list[EtfFact]] = {}
    for row in rows:
        grouped.setdefault(row.instrument_id, []).append(row)
    return {i: _stand(i, r) for i, r in grouped.items()}


async def standing(session: AsyncSession, *, firm_id: uuid.UUID, instrument_ids=None) -> dict[uuid.UUID, EtfFacts]:
    return _group(await history(session, firm_id=firm_id, instrument_ids=instrument_ids))


async def facts_of(session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID) -> EtfFacts:
    return _stand(instrument_id, await history(session, firm_id=firm_id, instrument_id=instrument_id))


# -- Reading a screen -----------------------------------------------------------------------------------------------------

def reading(facts: EtfFacts | None, today: date, order_value: float | None = None) -> dict:
    """The screen's state against the assumed lines: not_assessed (nothing recorded), or ok, or the reasons it is not.
    `order_value` adds how large an order is against a day's recorded traded value."""
    facts = facts or EtfFacts(uuid.uuid4())
    reasons: list[dict] = []

    def age(key):
        src = facts.sources.get(key)
        return (today - src.as_of).days if src else None

    if facts.spread_pct is None and facts.avg_traded_value is None:
        return {"state": "not_assessed", "reasons": [{"kind": "absent", "say": "No spread or traded value is recorded for it"}], "lines": LINES, "lines_note": LINES_NOTE}
    if facts.spread_pct is None:
        reasons.append({"kind": "missing", "say": "No spread is recorded"})
    elif facts.spread_pct > LINES["max_spread_pct"]:
        reasons.append({"kind": "thin", "say": f"The recorded spread is {facts.spread_pct:g}%, above the assumed line of {LINES['max_spread_pct']:g}%"})
    if facts.avg_traded_value is None:
        reasons.append({"kind": "missing", "say": "No average traded value is recorded"})
    elif facts.avg_traded_value < LINES["min_traded_value"]:
        reasons.append({"kind": "thin", "say": f"The recorded average traded value is {facts.avg_traded_value:,.0f} a day, under the assumed line of {LINES['min_traded_value']:,.0f}"})
    for key in ("spread_pct", "avg_traded_value"):
        days = age(key)
        if days is not None and days > LINES["max_age_days"]:
            reasons.append({"kind": "stale", "say": f"The {LABELS[key].lower()} is from {facts.sources[key].as_of.isoformat()}, {days} days old, past the assumed line of {LINES['max_age_days']}"})
    if order_value and facts.avg_traded_value:
        share = order_value / facts.avg_traded_value * 100
        if share > LINES["max_order_share_pct"]:
            reasons.append({"kind": "thin", "say": f"This order is {share:.1f}% of a day's recorded traded value, above the assumed line of {LINES['max_order_share_pct']:g}%"})
    return {"state": "ok" if not reasons else "check", "reasons": reasons, "lines": LINES, "lines_note": LINES_NOTE}


async def order_flags(session: AsyncSession, firm: Firm, orders: list[dict], instruments: dict) -> list[dict]:
    """A market order in an instrument recorded as an ETF whose screen is absent, stale or thin. Flags only: nothing here refuses an order."""
    if not scheme_facts.applies(firm):
        return []
    ids = {instruments[o["symbol"]].id for o in orders if o["symbol"] in instruments}
    if not ids:
        return []
    facts = await standing(session, firm_id=firm.id, instrument_ids=ids)
    today = firm_time.today(firm)
    out = []
    for o in orders:
        inst = instruments.get(o["symbol"])
        f = facts.get(inst.id) if inst else None
        if f is None or f.vehicle != "etf":
            continue
        if str(o.get("order_type") or "market") != "market" and o.get("limit_price"):
            continue
        r = reading(f, today, float(o.get("est_value") or 0) or None)
        if r["state"] == "ok":
            continue
        say = "; ".join(x["say"] for x in r["reasons"])
        out.append({"symbol": o["symbol"], "side": o["side"], "state": r["state"], "reasons": r["reasons"],
                    "say": (f"{o['symbol']} is recorded as an ETF and this is a market order. {say}. "
                            "A limit price against the iNAV is the discipline for an ETF; this order is placed at market, and nothing is refused. "
                            f"{LINES_NOTE}")})
    return out


# -- Recording ------------------------------------------------------------------------------------------------------------

def _number(value, what: str, low: float, high: float, unit: str, *, allow_zero: bool = True) -> float | None:
    if value in (None, ""):
        return None
    try:
        figure = float(str(value).replace(",", "").rstrip("%"))
    except ValueError:
        raise EtfError(f"Give the {what} as a number, {unit}, as the screen or document states it.")
    if figure < low or figure > high or (figure == 0 and not allow_zero):
        raise EtfError(f"The {what} is outside {low:g} to {high:g} {unit}: check the screen and its unit.")
    return round(figure, 4)


async def _find(session: AsyncSession, firm_id: uuid.UUID, ref) -> Instrument:
    said = " ".join(str(ref or "").split())
    if not said:
        raise EtfError("Name the instrument: its symbol, AMFI code or name.")
    hit = (await session.execute(select(Instrument).where(Instrument.firm_id == firm_id, Instrument.symbol == said.upper()))).scalar_one_or_none()
    if hit is not None:
        return hit
    try:
        return await scheme_facts.find(session, firm_id=firm_id, ref=said)
    except scheme_facts.SchemeError as exc:
        raise EtfError(str(exc))


async def prepare_facts(session: AsyncSession, firm: Firm, role, *, symbol=None, document=None, as_of=None, vehicle=None, spread_pct=None,
                        premium_discount_pct=None, avg_traded_value=None, traded_value_days=None) -> dict:
    """Everything recording would refuse, refused without writing, and which facts would stand."""
    try:
        scheme_facts._may_record(firm, role)
        inst = await _find(session, firm.id, symbol)
        named = scheme_facts._document(document)
        day = scheme_facts._date(as_of, "date of the screen or document", firm_time.today(firm))
        kind = scheme_facts._choice(vehicle, {k: v["label"] for k, v in VEHICLES.items()}, "vehicle")
    except scheme_facts.SchemeError as exc:
        raise EtfError(str(exc))
    if day is None:
        raise EtfError("Give the date of the screen or document, YYYY-MM-DD.")
    days = None
    if traded_value_days not in (None, ""):
        try:
            days = int(float(str(traded_value_days)))
        except ValueError:
            raise EtfError("Give the days the average spans as a whole number.")
        if not 1 <= days <= 365:
            raise EtfError("The days the average spans is from 1 to 365.")
    values = {"vehicle": kind, "spread_pct": _number(spread_pct, "spread", 0, 25, "percent"),
              "premium_discount_pct": _number(premium_discount_pct, "premium or discount", -50, 50, "percent, a premium positive"),
              "avg_traded_value": _number(avg_traded_value, "average traded value", 0, 1e13, "rupees a day", allow_zero=False),
              "traded_value_days": days}
    if values["avg_traded_value"] is not None and days is None:
        raise EtfError("Say how many days the average traded value spans: the screen states it.")
    if days is not None and values["avg_traded_value"] is None:
        raise EtfError("The days go with the average traded value: give both.")
    facts = {k: v for k, v in values.items() if v is not None}
    if not any(k in facts for k in LABELS):
        raise EtfError("Record at least one fact the screen or document states: the vehicle, a spread, a premium or discount or an average traded value.")
    before = _stand(inst.id, await history(session, firm_id=firm.id, instrument_id=inst.id))
    effective = facts.get("vehicle") or before.vehicle
    if effective is None:
        raise EtfError(f"Say whether {inst.symbol} is an ETF or an index fund: nothing is read from its name.")
    if effective == "index_fund" and any(k in facts for k in ("spread_pct", "premium_discount_pct", "avg_traded_value")):
        raise EtfError(f"{inst.symbol} is an index fund, which transacts at NAV: it has no spread, premium or traded value to record.")
    outranked = [LABELS[k] for k in LABELS if k in facts and k in before.sources and before.sources[k].as_of > day]
    changes = [LABELS[k] for k in LABELS if k in facts and getattr(before, k) is not None and getattr(before, k) != facts[k]]
    return {"instrument": inst, "document": named, "as_of": day, "facts": facts, "before": before, "outranked": outranked, "changes": changes}


async def record_facts(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    ready = await prepare_facts(session, firm, role, **terms)
    inst, facts = ready["instrument"], ready["facts"]
    session.add(EtfFact(created_at=utcnow(), firm_id=firm.id, instrument_id=inst.id, as_of=ready["as_of"], document=ready["document"],
                        recorded_by=by, recorded_by_role=str(role), **facts))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="etf_facts_recorded", actor=by, content={
        "symbol": inst.symbol, "document": ready["document"], "as_of": ready["as_of"].isoformat(), **facts})
    return ready


# -- Reading --------------------------------------------------------------------------------------------------------------

def _row(inst: Instrument, facts: EtfFacts | None, today: date) -> dict:
    facts = facts or EtfFacts(inst.id)

    def src(key):
        s = facts.sources.get(key)
        return {"document": s.document, "as_of": s.as_of.isoformat(), "days_old": (today - s.as_of).days} if s else None

    needs = VEHICLES.get(facts.vehicle or "")
    return {"symbol": inst.symbol, "name": inst.name, "plan": scheme_facts.identity(inst)["plan"],
            "vehicle": facts.vehicle, "vehicle_label": needs["label"] if needs else None,
            "needs": {k: needs[k] for k in ("demat", "broker", "sip", "rail", "premium_layer")} if needs else None,
            "spread_pct": facts.spread_pct, "premium_discount_pct": facts.premium_discount_pct,
            "avg_traded_value": facts.avg_traded_value, "traded_value_days": facts.traded_value_days,
            "sources": {k: src(k) for k in LABELS},
            "screen": reading(facts, today) if facts.vehicle == "etf" else None,
            "not_assessed": [LABELS[k] for k in LABELS if getattr(facts, k) is None and (k == "vehicle" or facts.vehicle != "index_fund")]}


async def overview(session: AsyncSession, firm: Firm, symbol: str | None = None) -> dict:
    """The instruments with a passive fact on file, or one instrument."""
    today = firm_time.today(firm)
    if not scheme_facts.applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "products": []}
    facts = await standing(session, firm_id=firm.id)
    if symbol:
        chosen = [await _find(session, firm.id, symbol)]
    else:
        found = {i.id: i for i in (await session.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.id.in_(list(facts))))).scalars().all()} if facts else {}
        chosen = sorted(found.values(), key=lambda i: i.symbol)
    rows = [_row(i, facts.get(i.id), today) for i in chosen]
    return {"applies": True, "as_of": today.isoformat(), **({"symbol": rows[0]["symbol"]} if symbol and rows else {}), "products": rows, "etfs": sum(1 for r in rows if r["vehicle"] == "etf"),
            "checks": sum(1 for r in rows if r["screen"] and r["screen"]["state"] != "ok"),
            "needs_note": NEEDS_NOTE, "lines": LINES, "lines_note": LINES_NOTE, "not_modelled": NOT_MODELLED, "note": NOTE,
            "not_on_file": "A fact not recorded reads not assessed: it does not mean the screen shows none."}


async def of_instrument(session: AsyncSession, firm: Firm, inst: Instrument) -> dict | None:
    """One instrument's reading for the scheme screen's view, or None where nothing is recorded."""
    if not scheme_facts.applies(firm):
        return None
    facts = await facts_of(session, firm_id=firm.id, instrument_id=inst.id)
    return _row(inst, facts, firm_time.today(firm)) if facts.sources else None
