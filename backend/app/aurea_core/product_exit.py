"""The exit protocol (B-446, India L200-3): who holds a product being exited, and what each sale would turn on.

A product is **being exited** where research recorded an exit on a watch disposition and every shelf decision from the
one it rests on still closes it: once research reopens it, that exit no longer stands. A
product the shelf closes with no exit recorded is listed beside those, and says so: closed stops purchases and does not
by itself mean anyone is leaving it.

What is listed, from what is on file and nothing else:

  - **Managed holders**: each account holding it, its household and recorded adviser, units, and a value only on a real
    price (none on a synthetic or missing one: "not valued"). Units under a lender's lien. Each lot read first-in
    first-out: units already long-term and not, the gain in each at the latest real price, the day the last one turns
    long-term, and the units still inside a recorded exit load. With no lots covering the holding, no recorded tax class
    or no real price, a figure is **not assessed**.
  - **SIPs** registered into it. A SIP is the client's instruction: the shelf stops it buying, and ending it takes the
    client's instruction.
  - **Held elsewhere**: statement lines naming the same instrument. They are the client's, and nothing here moves them.
  - **The route**: a Portfolio Manager's product leaves in kind, into the client's continuing demat, and is not forced to
    a sale; anything else leaves by a sale, which is taxable.

It places no order, moves nothing and works out no tax: a term and a gain are an estimate for a person to check. It is
kept for an Indian firm, because the terms and the first-in first-out order are India's. An adviser reads their own households. Research reads who holds and how much, and no tax, SIP or pledge detail.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, firm_time, markets, pledges, scheme_facts, shelf, tax_india
from app.aurea_core.billing import _mandate_households
from app.aurea_core.pricing import price_basis
from app.core.security import UserRole
from app.models.graph import Account, Household, Mandate
from app.models.held_away import HeldAwayHolding
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, TaxLot
from app.models.shelf import ProductDecision
from app.models.sip import Sip
from app.models.tenant import Firm

READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.RESEARCH_CIO, UserRole.COMPLIANCE,
                     UserRole.OPERATIONS, UserRole.BRANCH_LEADER, UserRole.ADMIN})
# Who reads a client's tax lots, SIPs and pledges. Research keeps the shelf and reads who holds, not these.
DETAIL_READERS = READERS - {UserRole.RESEARCH_CIO}
REFUSED_READ = "The exit protocol is read by the firm's staff."
BASES = {"exit": "Exit recorded", "closed": "Closed on the shelf, no exit recorded", "none": "Not being exited"}
ROUTES = {"in_kind": "Transfer in kind into the client's continuing demat, not a forced sale",
          "sale": "Leaves by a sale: taxable, first-in first-out in each account"}
NOT_INDIA = "The exit protocol is kept for an Indian firm."
NOT_MODELLED = [
    "A schedule of sales across tax years against each taxpayer's gain budget (B-436)",
    "Tax on a sale: only the term and the gain at today's price are shown",
    "Securities transaction tax, stamp duty and a switch's charges",
    "A share of units free of exit load",
    "A holding at another institution whose statement names neither the ISIN nor the symbol",
]
ENDS_NOTE = "Places no order and moves nothing. Figures are estimates at the latest real price"


class ExitError(ValueError):
    """This cannot be read, with the reason."""


def applies(firm: Firm | None) -> bool:
    return scheme_facts.applies(firm)


def _role(role) -> UserRole:
    if role is None or str(role) not in READERS:
        raise ExitError(REFUSED_READ)
    return UserRole(str(role))


async def find(session: AsyncSession, *, firm_id: uuid.UUID, ref) -> Instrument:
    """Any product the firm lists, by its symbol, AMFI code or name, when exactly one matches."""
    said = " ".join(str(ref or "").split())
    if not said:
        raise ExitError("Name the product: its symbol or name.")
    here = list((await session.execute(select(Instrument).where(Instrument.firm_id == firm_id).order_by(Instrument.symbol))).scalars().all())
    words = [w for w in said.lower().replace("-", " ").split() if w not in ("the", "a", "an")]
    hits = ([i for i in here if i.symbol.upper() == said.upper()]
            or [i for i in here if str((i.values_tags or {}).get("amfi_code") or "") == said]
            or [i for i in here if words and all(w in i.name.lower() for w in words)])
    if len(hits) > 1:
        raise ExitError(f"'{said}' names more than one: {', '.join(f'{i.symbol} ({i.name})' for i in hits[:6])}.")
    if not hits:
        raise ExitError(f"No product here is called {said}.")
    return hits[0]


# -- Reading --------------------------------------------------------------------------------------------------------------

async def _positions(session: AsyncSession, firm: Firm, instrument_ids: set) -> list[dict]:
    """Every managed position in these instruments, with its household. A household that left the firm is left out."""
    if not instrument_ids:
        return []
    rows = (await session.execute(
        select(Holding, Account).join(Account, Account.id == Holding.account_id)
        .where(Holding.firm_id == firm.id, Holding.instrument_id.in_(list(instrument_ids)), Holding.quantity > 0))).all()
    mandate_ids = {a.mandate_id for _, a in rows if a.mandate_id}
    mandates = {m.id: m for m in (await session.execute(select(Mandate).where(
        Mandate.firm_id == firm.id, Mandate.id.in_(list(mandate_ids))))).scalars().all()} if mandate_ids else {}
    homes = await _mandate_households(session, firm.id, list(mandates.values()))
    households = {h.id: h for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    out = []
    for holding, account in rows:
        household = households.get(homes.get(account.mandate_id))
        if household is not None and household.left_on is not None:
            continue
        out.append({"holding": holding, "account": account, "mandate": mandates.get(account.mandate_id), "household": household})
    out.sort(key=lambda p: (p["household"].name if p["household"] else "", p["account"].name, str(p["holding"].id)))
    return out


async def _sips(session: AsyncSession, firm: Firm, instrument_id: uuid.UUID) -> list[dict]:
    """The SIPs still registered into it, with the household each belongs to."""
    today = firm_time.today(firm)
    rows = [r for r in (await session.execute(select(Sip).where(
        Sip.firm_id == firm.id, Sip.instrument_id == instrument_id, Sip.ended_on.is_(None)).order_by(Sip.created_at))).scalars().all()
        if r.ends_on is None or r.ends_on >= today]
    if not rows:
        return []
    accounts = {a.id: a for a in (await session.execute(select(Account).where(
        Account.firm_id == firm.id, Account.id.in_([r.account_id for r in rows])))).scalars().all()}
    mandates = list((await session.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all())
    homes = await _mandate_households(session, firm.id, mandates)
    households = {h.id: h for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    out = []
    for r in rows:
        account = accounts.get(r.account_id)
        household = households.get(homes.get(account.mandate_id)) if account else None
        if household is None or household.left_on is not None:
            continue
        out.append({"household": household, "account": account, "amount": float(r.amount), "day_of_month": r.day_of_month})
    return out


async def holder_households(session: AsyncSession, firm: Firm, instrument: Instrument) -> list[dict]:
    """The households an exit reaches in the managed book: those holding it, and those with a SIP registered into it.
    Each with its recorded adviser, units held and whether a SIP is registered."""
    held = await advisers.of_households(session, firm.id)
    out: dict[uuid.UUID, dict] = {}

    def row(household: Household) -> dict:
        return out.setdefault(household.id, {"household_id": household.id, "household": household.name,
                                             "adviser_id": held.get(household.id), "units": 0.0, "sip": False})

    for p in await _positions(session, firm, {instrument.id}):
        if p["household"] is not None:
            row(p["household"])["units"] += float(p["holding"].quantity)
    for s in await _sips(session, firm, instrument.id):
        row(s["household"])["sip"] = True
    return sorted(out.values(), key=lambda r: r["household"])


def _lots_reading(instrument: Instrument, quantity: float, lots: list[TaxLot], price: float | None, load: list | None,
                  today: date) -> dict:
    """What the lots on file say about selling all of one holding today. Estimates, or why they cannot be read."""
    tax_class = (instrument.values_tags or {}).get("tax_class")
    covered = abs(sum(float(l.quantity) for l in lots) - quantity) <= 0.001 if lots else False
    why = ("no tax class is recorded for this instrument" if not tax_class else
           "no lots on file" if not lots else "the lots on file do not cover the units held" if not covered else None)
    tax: dict = {"assessed": why is None, "reason": why}
    if why is None:
        long_units = short_units = long_gain = short_gain = 0.0
        turns: list[date] = []
        for lot in lots:
            begins = tax_india.long_term_from(tax_class, lot.acquired_on)
            units = float(lot.quantity)
            gain = None if price is None else (price - float(lot.cost_per_unit)) * units
            if begins is not None and today >= begins:
                long_units += units
                long_gain += gain or 0.0
            else:
                short_units += units
                short_gain += gain or 0.0
                if begins is not None:
                    turns.append(begins)
        tax.update(long_units=round(long_units, 3), short_units=round(short_units, 3),
                   long_gain=None if price is None else round(long_gain, 2),
                   short_gain=None if price is None else round(short_gain, 2),
                   never_long=tax_class in tax_india.NEVER_LONG,
                   all_long_on=max(turns).isoformat() if turns else None)

    exit_load: dict = {"recorded": load is not None, "terms": scheme_facts.show({"exit_load": load}, "exit_load", str),
                       "units_inside": None, "free_on": None}
    if load is not None and not load:
        exit_load.update(units_inside=0.0)
    elif load and lots and covered:
        longest = max(s["within_days"] for s in load)
        inside = [l for l in lots if (today - l.acquired_on).days <= longest]
        exit_load.update(units_inside=round(sum(float(l.quantity) for l in inside), 3),
                         free_on=(max(l.acquired_on for l in inside) + timedelta(days=longest + 1)).isoformat() if inside else None)
    return {"tax": tax, "exit_load": exit_load}


async def exit_records(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, dict]:
    """The exit research recorded on each instrument and still standing: the latest by the day it was decided. It stands
    while the shelf decision it rests on, and every one after it, closes the product."""
    from app.aurea_core import research_file

    shelved: dict[uuid.UUID, list[ProductDecision]] = {}
    for d in (await session.execute(select(ProductDecision).where(ProductDecision.firm_id == firm_id)
                                    .order_by(ProductDecision.reviewed_on, ProductDecision.created_at))).scalars().all():
        shelved.setdefault(d.instrument_id, []).append(d)
    out: dict[uuid.UUID, dict] = {}
    for item, rows in await research_file.items_on_file(session, firm_id=firm_id):
        last = rows[-1] if rows else None
        if last is None or last.decision != "exit":
            continue
        history = shelved.get(item.instrument_id, [])
        at = next((n for n, d in enumerate(history) if d.id == last.shelf_decision_id), None)
        if at is None or any(d.status != "closed" for d in history[at:]):
            continue
        if item.instrument_id not in out or last.decided_on >= out[item.instrument_id]["on"]:
            out[item.instrument_id] = {"on": last.decided_on, "reason": last.reason, "by": last.decided_by}
    return out


def _basis(decision: ProductDecision | None, record: dict | None) -> str:
    if record:
        return "exit"
    return "closed" if decision is not None and decision.status == "closed" else "none"


async def view(session: AsyncSession, firm: Firm, instrument: Instrument, *, role, user_id: uuid.UUID | None) -> dict:
    """Who holds one product, as this person may read it. Writes nothing."""
    from app.aurea_core.valuation import latest_prices

    role = _role(role)
    if not applies(firm):
        raise ExitError(NOT_INDIA)
    today = firm_time.today(firm)
    say = markets.money_for(firm)
    decision = (await shelf.decisions(session, firm.id)).get(instrument.id)
    record = (await exit_records(session, firm.id)).get(instrument.id)
    basis = _basis(decision, record)
    route = "in_kind" if decision is not None and decision.category == "pms" else "sale"
    price_row = (await latest_prices(session, firm.id)).get(instrument.id)
    price = (float(price_row.close) if price_row is not None and price_basis(price_row.source, price_row.is_real) != "synthetic"
             else None)
    detail = role in DETAIL_READERS
    scoped = role == UserRole.ADVISER
    recorded = await advisers.of_households(session, firm.id)
    names = {u.id: u.full_name for u in (await session.execute(select(User).where(User.firm_id == firm.id))).scalars().all()}

    def mine(household: Household | None) -> bool:
        return not scoped or (household is not None and user_id is not None and recorded.get(household.id) == user_id)

    def who(household: Household | None) -> dict:
        return {"household_id": str(household.id) if household else None, "client": household.name if household else "No household",
                "adviser": names.get(recorded.get(household.id), "Unassigned") if household else "Unassigned"}

    positions = [p for p in await _positions(session, firm, {instrument.id}) if mine(p["household"])]
    lots: dict[uuid.UUID, list[TaxLot]] = {}
    pledged: dict = {}
    load = None
    if positions and detail:
        for lot in (await session.execute(select(TaxLot).where(
                TaxLot.firm_id == firm.id, TaxLot.holding_id.in_([p["holding"].id for p in positions]))
                .order_by(TaxLot.acquired_on, TaxLot.created_at, TaxLot.id))).scalars().all():
            lots.setdefault(lot.holding_id, []).append(lot)
        if pledges.in_force(firm):
            pledged = await pledges.pledged_map(session, firm.id, [p["account"].id for p in positions])
        if scheme_facts.is_scheme(instrument):
            load = (await scheme_facts.facts_of(session, firm_id=firm.id, instrument_id=instrument.id)).exit_load

    holders = []
    for p in positions:
        holding, account = p["holding"], p["account"]
        units = float(holding.quantity)
        value = None if price is None else round(units * price, 2)
        row = {**who(p["household"]), "mandate": p["mandate"].name if p["mandate"] else None, "account": account.name,
               "units": round(units, 3), "value": value, "value_said": say(value) if value is not None else "not valued"}
        if detail:
            row.update(_lots_reading(instrument, units, lots.get(holding.id, []), price, load, today),
                       pledged=pledged.get((account.id, instrument.id), 0.0))
            for key in ("long_gain", "short_gain"):
                if row["tax"].get(key) is not None:
                    row["tax"][f"{key}_said"] = say(row["tax"][key])
        holders.append(row)

    sips = []
    if detail:
        sips = [{**who(s["household"]), "account": s["account"].name, "amount": s["amount"], "amount_said": say(s["amount"]),
                 "day_of_month": s["day_of_month"]} for s in await _sips(session, firm, instrument.id) if mine(s["household"])]

    elsewhere = []
    isin = ((instrument.values_tags or {}).get("isin") or "").upper()
    households = {h.id: h for h in (await session.execute(select(Household).where(
        Household.firm_id == firm.id, Household.left_on.is_(None)))).scalars().all()}
    for line in (await session.execute(select(HeldAwayHolding).where(
            HeldAwayHolding.firm_id == firm.id, HeldAwayHolding.status == "current")
            .order_by(HeldAwayHolding.institution, HeldAwayHolding.created_at))).scalars().all():
        same = (isin and (line.isin or "").upper() == isin) or (line.symbol or "").upper() == instrument.symbol.upper()
        household = households.get(line.household_id)
        if same and household is not None and mine(household):
            stated = float(line.value)
            elsewhere.append({**who(household), "institution": line.institution, "value": stated,
                              "value_said": say(stated) if line.currency == firm.base_currency else f"{line.currency} {stated:,.2f}",
                              "value_on": line.value_on.isoformat()})

    valued = [h["value"] for h in holders if h["value"] is not None]
    total = round(sum(valued), 2)
    homes = {h["household_id"] for h in holders}
    return {
        "symbol": instrument.symbol, "name": instrument.name, "as_of": today.isoformat(), "basis": basis, "basis_label": BASES[basis],
        "shelf_status": decision.status if decision else "not_reviewed",
        "exit": {"decided_on": record["on"].isoformat(), "reason": record["reason"], "by": record["by"]} if record else None,
        "closed_on": decision.reviewed_on.isoformat() if decision is not None and decision.status == "closed" else None,
        "route": route, "route_label": ROUTES[route], "scope": "yours" if scoped else "firm", "detail": detail,
        "price": {"close": price, "on": price_row.as_of.isoformat()} if price is not None else None,
        "holders": holders, "sips": sips, "held_away": elsewhere,
        "totals": {"households": len(homes), "accounts": len(holders), "units": round(sum(h["units"] for h in holders), 3),
                   "value": total if valued else None, "value_said": say(total) if valued else "not valued",
                   "unvalued": len(holders) - len(valued)},
        "note": ENDS_NOTE, "not_modelled": NOT_MODELLED,
    }


async def overview(session: AsyncSession, firm: Firm, *, role, user_id: uuid.UUID | None) -> dict:
    """Every product being exited, or closed and still held, with how many hold it."""
    role = _role(role)
    if not applies(firm):
        return {"applies": False, "as_of": firm_time.today(firm).isoformat(), "products": [], "exiting": 0, "closed_held": 0,
                "scope": "firm", "note": NOT_INDIA, "not_modelled": []}
    decisions = await shelf.decisions(session, firm.id)
    records = await exit_records(session, firm.id)
    closed = {i for i, d in decisions.items() if d.status == "closed"}
    instruments = {i.id: i for i in (await session.execute(select(Instrument).where(
        Instrument.firm_id == firm.id, Instrument.id.in_(list(closed))))).scalars().all()} if closed else {}
    rows = []
    for instrument_id, inst in instruments.items():
        seen = await view(session, firm, inst, role=role, user_id=user_id)
        listed = seen["totals"]["accounts"] or seen["held_away"] or seen["sips"]
        if seen["basis"] != "exit" and not listed:
            continue        # closed and held by nobody this person reads, with no exit recorded
        rows.append({"symbol": inst.symbol, "name": inst.name, "basis": seen["basis"], "basis_label": seen["basis_label"],
                     "decided_on": records[instrument_id]["on"].isoformat() if seen["basis"] == "exit" else seen["closed_on"],
                     "route": seen["route"], **seen["totals"], "sips": len(seen["sips"]), "held_away": len(seen["held_away"])})
    rows.sort(key=lambda r: (r["basis"] != "exit", -(r["value"] or 0), r["symbol"]))
    return {"applies": True, "as_of": firm_time.today(firm).isoformat(), "scope": "yours" if role == UserRole.ADVISER else "firm", "products": rows,
            "exiting": sum(1 for r in rows if r["basis"] == "exit"), "closed_held": sum(1 for r in rows if r["basis"] == "closed"),
            "note": ENDS_NOTE, "not_modelled": NOT_MODELLED}
