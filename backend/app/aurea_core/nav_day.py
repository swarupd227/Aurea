"""Which day's NAV a mutual fund order gets if it is sent now, said before it is sent (B-464, India L200-4 section 3).

`mf_orders.nav_date_for` is the one reading of the cut-off and realisation rule. This module asks it about the present moment on the firm's
clock: for the Confirm card on each path that sends a fund order (a direct order, approving a proposal, recording the client's consent) and for
the orders overview (`if_sent_now`). It writes nothing, places nothing and refuses nothing.

  a redemption   the NAV day the cut-off gives
  a purchase     the earliest NAV day, which stands only if the funds are realised before that day's cut-off; realised later, the NAV is that of
                 the day they are realised. No payment rail's timing is on file, so none is assumed
  which rule     the scheme's recorded debt kind (`scheme_facts`), else AMFI's category heading on the instrument, else its recorded asset class.
                 A debt or cash scheme with neither could be either, so both days are shown and none is chosen. A name is never read

Every cut-off says whether it is assumed or recorded from a circular (`mf_figures`), the realisation rule reads as assumed with counsel's review,
business days are weekdays less the recorded fund holidays (`market_holidays`, B-468; the card says which, or that none is
recorded), and on the paper venue the card says the fill is at the latest published NAV, which may not
be that day's. No registrar has allotted anything: the day an order did get is what a person records from the confirmation.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import counsel_review, firm_time, law_figures, market_holidays, mf_figures, mf_orders, scheme_facts
from app.core.db import utcnow
from app.models.portfolio import Instrument
from app.models.tenant import Firm

LIQUID_KINDS = ("overnight", "liquid")
LIQUID_HEADINGS = ("liquid fund", "overnight fund")
SHORT_RULE = {"standard": "standard", "liquid_overnight": "liquid or overnight"}
LABEL = "NAV day if sent now"
NO_CATEGORY = "No debt kind or AMFI category is on file for this scheme"
PAPER = "The paper venue fills at the latest published NAV, which may not be that day's. The registrar's confirmation says the day allotted"


def rule_of(instrument: Instrument, facts=None) -> tuple[str | None, str]:
    """The cut-off rule this scheme reads under, with what says so; None where nothing on file can tell."""
    if facts is not None and facts.debt_kind is not None:
        source = facts.sources["debt_kind"]
        return ("liquid_overnight" if facts.debt_kind in LIQUID_KINDS else "standard",
                f"Recorded as {scheme_facts.DEBT_KINDS.get(facts.debt_kind, facts.debt_kind).lower()} from {source.document}, {firm_time.spoken(source.as_of)}")
    category = str((instrument.values_tags or {}).get("amfi_category") or "").strip()
    if category:
        liquid = any(h in category.lower() for h in LIQUID_HEADINGS)
        return ("liquid_overnight" if liquid else "standard"), f"AMFI category: {category}"
    asset_class = str(instrument.asset_class)
    if asset_class in ("fixed_income", "cash"):
        return None, NO_CATEGORY
    return "standard", f"Recorded as {asset_class.replace('_', ' ')}"


def _moment(firm: Firm, at: datetime | None) -> datetime:
    moment = at or utcnow()
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(firm_time.zone(firm))


def _time(minutes: int) -> str:
    return mf_orders._time_label(minutes)


def if_sent(side: str, rule: str, moment: datetime, figures: dict[str, dict],
            calendar: market_holidays.Calendar = market_holidays.WEEKDAYS) -> dict:
    """One side under one rule, sent at `moment` (the firm's clock). `figures` is `mf_figures.overview`'s rows by key."""
    recorded = {k: f["value"] for k, f in figures.items() if f["state"] == "recorded"}
    worked = mf_orders.nav_date_for(side=side, rule=rule, order_on=moment.date(), order_time=f"{moment:%H:%M}", funds_realised_on=None,
                                    today=moment.date(), figures=recorded, calendar=calendar)
    figure = figures[mf_orders.cutoff_key(rule, side)]
    day: date = worked["base"]
    return {"side": side, "rule": rule, "rule_label": mf_orders.RULES[rule], "cutoff": _time(worked["cutoff"]), "cutoff_state": figure["state"],
            "cutoff_label": figure["state_label"], "in_time": day == moment.date(), "nav_day": day.isoformat(),
            "business_day": calendar.is_open(moment.date()), "holidays": worked["holidays"],
            # A purchase keeps this day only with its funds realised before that day's cut-off.
            "funds_by": f"{day.isoformat()} {_time(worked['cutoff'])}" if side == "buy" else None}


async def _figures(session: AsyncSession, firm: Firm) -> dict[str, dict]:
    return {f["key"]: f for f in (await mf_figures.overview(session, firm))["figures"]}


async def clock(session: AsyncSession, firm: Firm, *, at: datetime | None = None) -> dict:
    """The NAV day each kind of order would get if sent at this moment."""
    moment, figures = _moment(firm, at), await _figures(session, firm)
    calendar = (await market_holidays.standing(session, firm)).fund
    rows = [if_sent(side, rule, moment, figures, calendar) for rule in mf_orders.RULES for side in ("buy", "sell")]
    on = (moment.date(), max(date.fromisoformat(r["nav_day"]) for r in rows))
    return {"at": moment.strftime("%Y-%m-%dT%H:%M"), "day": moment.date().isoformat(), "time": _time(moment.hour * 60 + moment.minute),
            "rows": rows, "calendar": {"chip": calendar.chip(*on), "said": calendar.said(*on)},
            "realisation_rule": law_figures.get(mf_orders.REALISATION, moment.date()).view(moment.date())}


def said(found: dict) -> str:
    """The clock in a sentence or two, for the tool's message."""
    parts = []
    for r in found["rows"]:
        day = firm_time.spoken(date.fromisoformat(r["nav_day"]))
        what = f"a {SHORT_RULE[r['rule']]} {'purchase' if r['side'] == 'buy' else 'redemption'}"
        needs = ", only if its funds are realised by the cut-off that day" if r["side"] == "buy" else ""
        parts.append(f"{what}: {day} (cut-off {r['cutoff']}, {r['cutoff_state']}){needs}")
    return (f"If sent now ({found['time']} on {firm_time.spoken(date.fromisoformat(found['day']))}, firm time), the NAV day is, for {'; for '.join(parts)}. "
            "A purchase realised later takes the NAV of the day its funds are realised (assumed rule).")


async def for_orders(session: AsyncSession, firm: Firm | None, orders: list[dict], *, at: datetime | None = None) -> dict | None:
    """Each mutual fund order in this set and the day it would get if sent at `at` (now). None outside India or with no fund order."""
    if not mf_orders.applies(firm):
        return None
    symbols = {o.get("symbol") for o in orders or [] if o.get("symbol")}
    if not symbols:
        return None
    found = {i.symbol: i for i in (await session.execute(select(Instrument).where(
        Instrument.firm_id == firm.id, Instrument.symbol.in_(list(symbols))))).scalars().all() if mf_orders.is_fund(i)}
    wanted = [(o, found[o["symbol"]]) for o in orders if o.get("symbol") in found and str(o.get("side") or "").lower() in ("buy", "sell")]
    if not wanted:
        return None
    moment, figures = _moment(firm, at), await _figures(session, firm)
    facts = await scheme_facts.standing(session, firm_id=firm.id)
    calendar = (await market_holidays.standing(session, firm)).fund
    rows = []
    for order, inst in wanted:
        side = str(order["side"]).lower()
        rule, basis = rule_of(inst, facts.get(inst.id))
        rows.append({"symbol": inst.symbol, "side": side, "rule": rule, "rule_basis": basis,
                     "options": [if_sent(side, r, moment, figures, calendar) for r in ([rule] if rule else list(mf_orders.RULES))]})
    last = max(date.fromisoformat(o["nav_day"]) for r in rows for o in r["options"])
    return {"at": moment.strftime("%Y-%m-%dT%H:%M"), "day": moment.date().isoformat(), "time": _time(moment.hour * 60 + moment.minute), "orders": rows,
            "calendar": calendar.said(moment.date(), last)}


def _option(option: dict) -> str:
    day = firm_time.spoken(date.fromisoformat(option["nav_day"]))
    late = "" if option["in_time"] else (", sent after the cut-off" if option["business_day"] else ", not a business day")
    if option["holidays"]:
        late += ", passing over " + " and ".join(f"{firm_time.spoken(date.fromisoformat(h['day']))} ({h['name']})" for h in option["holidays"])
    needs = f", if funds are realised by {option['cutoff']} that day" if option["side"] == "buy" else ""
    return f"{day}{needs} · {SHORT_RULE[option['rule']]} cut-off {option['cutoff']}, {option['cutoff_label']}{late}"


def order_words(row: dict) -> str:
    head = f"{row['side'].title()} {row['symbol']}: "
    if row["rule"] is None:
        return head + f"not assessed, {row['rule_basis'][0].lower()}{row['rule_basis'][1:]}. " + " / ".join(_option(o) for o in row["options"])
    return head + _option(row["options"][0])


async def card_rows(session: AsyncSession, firm: Firm | None, orders: list[dict], *, waits: bool = False, at: datetime | None = None) -> list[tuple[str, str]]:
    """The rows a Confirm card adds for the fund orders in a set; none where there is no fund order. `waits`: approving places nothing yet."""
    found = await for_orders(session, firm, orders, at=at)
    if found is None:
        return []
    from app.conduit.execution import venue_for_firm

    today = date.fromisoformat(found["day"])
    rows = [(LABEL, order_words(r)) for r in found["orders"]]
    if any(r["side"] == "buy" for r in found["orders"]):
        figure = law_figures.get(mf_orders.REALISATION, today)
        reviews = await counsel_review.standing(session, firm.id)
        watches = await counsel_review.standing_watch(session, firm.id)
        counsel = counsel_review.status_of(figure.key, reviews.get(figure.key), today, watches.get(figure.key))
        rows.append(("Funds realised", f"Money realised later takes the NAV of the day it is realised; no payment timing is on file. Rule assumed as of "
                                       f"{firm_time.spoken(figure.as_of)}. Counsel: {counsel['label'].lower()}"))
    rows.append(("Worked at", f"{found['time']} on {firm_time.spoken(today)}, firm time; {found['calendar']}"
                              + (". The orders wait for the client's consent, so the day is worked from when they are sent" if waits else "")))
    venue = venue_for_firm(firm)
    if not venue.reaches_market and not getattr(venue, "platform", False):
        rows.append(("Paper fill", PAPER))
    return rows
