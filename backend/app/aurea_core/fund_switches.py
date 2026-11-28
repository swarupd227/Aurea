"""A sale of one mutual fund scheme beside a purchase of another from the same fund house reads like one switch, and for
tax it is a sale and a purchase (B-438, L200-3 India section 6). This finds such a pair in a set of orders, so the card a
person confirms says so.

The rule is the `in_switch_rule` row of `law_figures`: assumed, with its source and as-of date, and read as unreviewed
until counsel records a review. A fund is an instrument that carries an AMFI code or a plan; its fund house is the one
recorded on it (`scheme_facts`). With no fund house on file nothing is said about a pair, which does not make it any less
a sale and a purchase. Nothing here writes, prices a gain or advises.
"""
from __future__ import annotations

import re
import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import counsel_review, firm_time, law_figures
from app.models.portfolio import Instrument
from app.models.tenant import Firm

RULE = "in_switch_rule"
SHORT = "For tax a sale and a purchase, not an exchange"


def house(name: str | None) -> str:
    """A fund house's name as it is compared: "UTI Mutual Fund" and "UTI" are one."""
    said = " ".join(str(name or "").lower().split())
    return re.sub(r"\s*(mutual fund|asset management.*|amc)\s*$", "", said).strip()


def between(orders: list[dict], instruments: dict[str, Instrument]) -> list[dict]:
    """Each fund house with a scheme sold and a different scheme bought in these orders. `instruments` is by symbol."""
    houses: dict[str, dict] = {}
    for order in orders or []:
        side, inst = str(order.get("side") or "").lower(), instruments.get(order.get("symbol"))
        if side not in ("sell", "buy") or inst is None:
            continue
        tags = inst.values_tags or {}
        key = house(tags.get("amc"))
        if not key or not (tags.get("amfi_code") or tags.get("fund_plan")):
            continue
        found = houses.setdefault(key, {"amc": tags["amc"], "sell": set(), "buy": set()})
        found[side].add(inst.symbol)
    out = []
    for key in sorted(houses):
        found = houses[key]
        # A scheme sold and bought back is not a switch between schemes.
        bought = found["buy"] - found["sell"]
        if found["sell"] and bought:
            out.append({"amc": found["amc"], "sells": sorted(found["sell"]), "buys": sorted(bought)})
    return out


async def for_orders(session: AsyncSession, firm: Firm | None, orders: list[dict]) -> list[dict]:
    """The pairs in these orders, for an Indian firm's own instruments."""
    if not counsel_review.applies(firm):
        return []
    symbols = {o.get("symbol") for o in orders or [] if o.get("symbol")}
    if not symbols:
        return []
    rows = (await session.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.symbol.in_(list(symbols))))).scalars().all()
    return between(orders, {i.symbol: i for i in rows})


def rule(today: date) -> dict:
    return law_figures.get(RULE, today).view(today)


async def card_rows(session: AsyncSession, firm: Firm, orders: list[dict]) -> list[tuple[str, str]]:
    """The rows a Confirm card adds beside the orders: each pair, then the rule it rests on. None where there is no pair."""
    found = await for_orders(session, firm, orders)
    if not found:
        return []
    today = firm_time.today(firm)
    figure = law_figures.get(RULE, today)
    reviews = await counsel_review.standing(session, firm.id)
    watches = await counsel_review.standing_watch(session, firm.id)
    counsel = counsel_review.status_of(RULE, reviews.get(RULE), today, watches.get(RULE))
    return [*[("Switch", f"Sell {', '.join(s['sells'])} and buy {', '.join(s['buys'])}, both {s['amc']}. {SHORT}") for s in found],
            ("Switch rule", f"Assumed, as of {firm_time.spoken(figure.as_of)}. Counsel: {counsel['label'].lower()}. "
                            f"{figure.source.removeprefix('ASSUMED: ')}")]
