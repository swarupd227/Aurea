"""The transition glidepath, India (B-436, L200-3 India sections 6, 8 and 10): a legacy book, managed and held elsewhere,
mapped to the approved models, and a year-by-year sale schedule for each taxpayer inside their gain budget and the exit
load calendar, with a quarterly exhibit.

**What it reads.** The managed book (holdings, tax lots, the latest real price), the holdings held elsewhere as the
consolidation workbench has them (an adviser's classification, the lots, tax class and load a person recorded), each
taxpayer's gain budget for each tax year (`gain_budget`), the approved model version each mandate is managed to
(`model_governance`), the exit loads (`frictions`) and the registered SIPs.

**What is sold.** A holding held elsewhere that an adviser classified *exit*, and a holding on the managed book that the
draft names with a reason about the product itself. Nothing else: a holding that stays is not trimmed here.

**How it is dated.** For each taxpayer alone: loss-making holdings first, then the lowest gain per rupee; oldest lot
first within a holding, in parts where the year's budget stops it; never before the adviser's planned day or a lot's
load-free day, unless the draft says to sell without waiting. The earliest day allowed is today, or 1 April of a later
year, moved off a weekend. A year's sales never take the counted gain past its budget, in date order. What does not fit
in the years planned is *left over*; a holding with something missing is *not assessed* and is not scheduled.

**The exhibit.** Quarter by quarter: the unrealised gain still to be realised on what is to be sold, and the distance
from the approved model's weights, which is the share of the book that is not where the model puts it. Sale proceeds
less the load, and the registered SIP instalments, are counted as bought into the lines the book is short of. Prices
are held flat. It is not a forward tracking error.

**It places no order, approves nothing, moves no holding or cash and changes no SIP.** `draft` writes nothing; `adopt`
freezes one draft, added and never edited. Every figure is an estimate. Nothing here says a rebuy is safe, and nothing
says the firm is compliant.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from types import SimpleNamespace

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import (asset_mix, consolidation, firm_time, frictions, gain_budget, harvest_guard, held_away, law_figures,
                            model_governance, pre_advice, scheme_facts, shelf, sip_step_up, tax_india, tax_india_full)
from app.aurea_core.rebalancing import counted_gain, indian_unit_dp
from app.aurea_core.valuation import latest_prices
from app.core.security import UserRole
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.held_away import HeldAwayHolding
from app.models.portfolio import Holding, Instrument, TaxLot
from app.models.sip import Sip
from app.models.tenant import Firm
from app.models.transition import TransitionEvent, TransitionPlan
from app.provenance import ledger

# Drafting writes nothing, so whoever reads the gain budgets may draft. Adopting is the adviser's decision.
READERS = gain_budget.READERS
ADOPTERS = frozenset({UserRole.ADVISER})
REFUSED_ROLE = "A transition plan is adopted by an adviser."
NOT_INDIA = "A transition glidepath is worked for a household taxed in India."
DEFAULT_YEARS, MAX_YEARS = 5, 10
MONEY_TOLERANCE = 0.005
UNIT_TOLERANCE = 1e-6
MAX_EXITS = 50
LAW_KEYS = ["in_cg_equity_st_rate", "in_cg_equity_lt_rate", "in_cg_equity_lt_exemption", "in_cg_other_lt_rate", "in_cg_equity_months",
            "in_cg_other_months", "in_cess"]
ASSUMPTIONS = [
    "Prices held flat: the latest real price on file, or a statement's value on its date",
    "Earliest day allowed: today or 1 April, not before the adviser's planned day or a lot's load-free day, off weekends (holidays not modelled)",
    "Each taxpayer alone: losses first, then the lowest gain per rupee, oldest lot first",
    "Sale proceeds less the exit load, and registered SIP instalments, counted as bought into the model's underweight lines",
    "Tax is not taken out of what is reinvested",
    "A SIP on file buys the scheme its registration names: nothing here changes it",
    "A later year's budget is read as the gain budget reads it today, and starts with nothing used",
    "A switch between schemes is treated as a sale and a purchase (not reviewed)",
    "A buy-back is never called safe: proceeds are not counted back into the scheme sold",
    "Distance from model weights is the share of the book not where the approved model puts it. It is not a forward tracking error",
]
NOT_MODELLED = [
    "Securities transaction tax, stamp duty and charges on a sale or a purchase",
    "Price changes, new NAVs, dividends and days out of the market",
    "Losses carried into a later tax year, and a later year's rates or law",
    "A scheme's exit load changing after the units were bought",
    "Trimming a holding that stays: that is the rebalancer's work",
] + tax_india.NOT_MODELLED
BUCKETS = tax_india.BUCKETS
SHORT = (tax_india.ST_EQUITY, tax_india.ST_SLAB)


class TransitionError(ValueError):
    """A plan that cannot be drafted, read or adopted, with the reason."""


def applies(firm: Firm | None) -> bool:
    return consolidation.applies(firm)


# -- What a person gives ----------------------------------------------------------------------------------------------

def _uuid(value, what: str) -> str:
    try:
        return str(uuid.UUID(str(value).strip()))
    except (ValueError, AttributeError, TypeError):
        raise TransitionError(f"Give the {what}, from draft_transition_plan or read_consolidation.")


def parse_exits(value) -> list[dict]:
    """Holdings on the managed book to sell: "holding_id: product_reason: the reason", separated by semicolons."""
    if value in (None, "", []):
        return []
    items = value if isinstance(value, list) else [p for p in re.split(r"[;\n]", str(value)) if p.strip()]
    out: dict[str, dict] = {}
    for item in items:
        if isinstance(item, dict):
            ref, code, why = item.get("holding_id"), item.get("product_reason"), item.get("reason")
        else:
            parts = [p.strip() for p in str(item).split(":", 2)]
            if len(parts) != 3:
                raise TransitionError('Write each exit from the managed book as "holding_id: product_reason: the reason", separated by '
                                      f"semicolons; this one could not be read: {str(item)[:80]}")
            ref, code, why = parts
        ref = _uuid(ref, "holding's id")
        code = str(code or "").strip().lower()
        why = " ".join(str(why or "").split())
        if code not in consolidation.PRODUCT_REASONS:
            raise TransitionError("An exit needs a reason about the product itself (consolidating is not one). One of: "
                                  f"{', '.join(consolidation.PRODUCT_REASONS)}.")
        if not 15 <= len(why) <= 500:
            raise TransitionError("Say in a sentence why this product should no longer be held (15 to 500 characters).")
        if ref in out:
            raise TransitionError("Name each holding to sell once.")
        out[ref] = {"holding_id": ref, "product_reason": code, "reason": why}
    if len(out) > MAX_EXITS:
        raise TransitionError(f"At most {MAX_EXITS} holdings from the managed book at a time.")
    return [out[k] for k in sorted(out)]


def parse_refs(value) -> list[str]:
    if value in (None, "", []):
        return []
    items = value if isinstance(value, list) else re.split(r"[,;\s]+", str(value))
    return sorted({_uuid(v, "holding's id") for v in items if str(v).strip()})


def parse_years(value) -> int:
    if value in (None, ""):
        return DEFAULT_YEARS
    try:
        years = int(float(str(value)))
    except ValueError:
        raise TransitionError(f"Give the number of tax years to plan over, from 1 to {MAX_YEARS}.")
    if not 1 <= years <= MAX_YEARS:
        raise TransitionError(f"The plan runs over 1 to {MAX_YEARS} tax years.")
    return years


# -- The book ---------------------------------------------------------------------------------------------------------

@dataclass
class _Pos:
    """One holding, on the managed book or held elsewhere, as the plan reads it."""
    ref: str                       # the holding's id, or the held-away line's
    source: str                    # book | elsewhere
    person_id: str | None
    entity_id: str | None
    owner: str
    name: str
    institution: str
    account: str | None
    instrument: Instrument | None
    symbol: str | None
    units: float | None            # held, less what a sale awaiting consent or settlement already takes
    price: float | None            # a real price, or the statement's value a unit
    priced_on: str | None
    value: float
    currency: str
    tax_class: str | None
    form: str | None
    lots: list                     # [{units, cost_per_unit, acquired_on: date}], oldest first
    load: frictions.Load | None
    classes: list                  # [(asset-mix class, share)]
    amc: str | None
    decision: str                  # exit | keep_remap | transfer | unclassified | model | off_model
    mandate_id: uuid.UUID | None = None
    reason: str | None = None
    product_reason: str | None = None
    not_before: date | None = None
    sell_units: float | None = None
    held_units: float | None = None
    pending_units: float = 0.0
    fmv: float | None = None
    dp: int = 0
    item: dict | None = None
    fund_plan: str | None = None
    missing: list = field(default_factory=list)

    @property
    def payer(self) -> tuple:
        return (self.person_id, self.entity_id)

    @property
    def where(self) -> str:
        return ", ".join(x for x in (self.institution, self.account) if x)


def _amc(instrument: Instrument | None, institution: str | None, form: str | None) -> str | None:
    named = (instrument.values_tags or {}).get("amc") if instrument is not None else None
    return named or (institution if form == "folio" else None)


def _house(name: str | None) -> str:
    return re.sub(r"\s*(mutual fund|asset management.*|amc)\s*$", "", " ".join(str(name or "").lower().split())).strip()


def _lots(raw) -> list[dict]:
    out = [{"units": float(l["units"]), "cost_per_unit": float(l["cost_per_unit"]),
            "acquired_on": l["acquired_on"] if isinstance(l["acquired_on"], date) else date.fromisoformat(str(l["acquired_on"]))}
           for l in raw or []]
    return sorted(out, key=lambda l: l["acquired_on"])


async def _book(session: AsyncSession, firm: Firm, household: Household, today: date, inputs: dict) -> dict:
    hid = household.id
    persons = {p.id: p for p in (await session.execute(select(Person).where(Person.firm_id == firm.id, Person.household_id == hid)
                                                       .order_by(Person.full_name))).scalars().all()}
    entities = {e.id: e for e in (await session.execute(select(LegalEntity).where(
        LegalEntity.firm_id == firm.id, LegalEntity.household_id == hid).order_by(LegalEntity.name))).scalars().all()}
    names = {str(i): p.full_name for i, p in persons.items()} | {str(i): e.name for i, e in entities.items()}
    mandates = list((await session.execute(select(Mandate).where(
        Mandate.firm_id == firm.id, Mandate.is_active.is_(True),
        or_(Mandate.person_id.in_(list(persons)), Mandate.entity_id.in_(list(entities)))).order_by(Mandate.name))).scalars().all())
    by_mandate = {m.id: m for m in mandates}
    accounts = list((await session.execute(select(Account).where(Account.firm_id == firm.id, Account.mandate_id.in_(list(by_mandate)))
                                           .order_by(Account.name))).scalars().all())
    by_account = {a.id: a for a in accounts}
    instruments = list((await session.execute(select(Instrument).where(Instrument.firm_id == firm.id).order_by(Instrument.symbol))).scalars().all())
    by_instrument = {i.id: i for i in instruments}
    prices = await latest_prices(session, firm.id)
    fmv = await tax_india_full.fmv_map(session, firm.id)
    facts = await scheme_facts.standing(session, firm_id=firm.id)
    classed, classed_holding = await asset_mix.standing(session, firm_id=firm.id)
    exits = {e["holding_id"]: e for e in inputs["exits"]}

    # The approved model each mandate is managed to, with its lines in the plan the mandate's licence buys.
    models: dict[uuid.UUID, dict] = {}
    for m in mandates:
        approved = await model_governance.for_mandate(session, firm_id=firm.id, mandate=m)
        if approved is None:
            continue
        barred = await shelf.barred(session, firm, m)
        lines = []
        for n, r in enumerate(await model_governance.resolve_lines(session, firm, m, approved)):
            own = by_instrument.get(r.instrument_id) or by_instrument.get(r.line.instrument_id)
            buy, note = None, None
            for candidate in (r.instrument_id, r.substitute_id):
                if candidate in by_instrument and candidate not in barred:
                    buy = by_instrument[candidate]
                    note = "substitute" if candidate == r.substitute_id and candidate != r.instrument_id else None
                    break
            cash = r.line.instrument_id is None and r.line.asset_class == "cash"
            if buy is None and not cash and r.line.instrument_id is not None:
                note = "closed to new money" if r.instrument_id in barred else (r.note or "nothing to buy on file")
            shares = asset_mix.classify(instrument=own, facts=facts.get(own.id) if own else None,
                                        general=classed.get(own.id) if own else None, line_class=r.line.asset_class)[0]
            lines.append({
                "key": f"line{n}", "ids": {i for i in (r.instrument_id, r.line.instrument_id, r.substitute_id) if i},
                "exact": {i for i in (r.instrument_id, r.line.instrument_id) if i},
                "scheme": str((own.values_tags or {}).get("scheme") or "").lower() if own else "", "weight": r.line.target_weight,
                "buy": buy, "cash": cash, "note": note, "symbol": own.symbol if own else None,
                "name": own.name if own else r.line.asset_class.replace("_", " "), "asset_class": r.line.asset_class,
                "classes": [(c, s) for c, _, s in shares]})
        models[m.id] = {"approved": approved, "lines": lines}

    positions: list[_Pos] = []
    # The managed book.
    holdings = list((await session.execute(select(Holding).where(Holding.firm_id == firm.id, Holding.account_id.in_(list(by_account)),
                                                                 Holding.quantity > 0).order_by(Holding.id))).scalars().all())
    lots: dict[uuid.UUID, list] = {}
    if holdings:
        for lot in (await session.execute(select(TaxLot).where(TaxLot.holding_id.in_([h.id for h in holdings]))
                                          .order_by(TaxLot.acquired_on, TaxLot.id))).scalars().all():
            lots.setdefault(lot.holding_id, []).append({"units": float(lot.quantity), "cost_per_unit": float(lot.cost_per_unit),
                                                        "acquired_on": lot.acquired_on})
    pending: dict[tuple, float] = {}
    for order in await gain_budget.pending_sales(session, firm, list(by_account)):
        key = (str(order.get("account_id")), str(order.get("instrument_id")))
        pending[key] = pending.get(key, 0.0) + float(order.get("quantity") or 0)
    for h in holdings:
        account, inst = by_account[h.account_id], by_instrument.get(h.instrument_id)
        mandate = by_mandate[account.mandate_id]
        price = prices.get(h.instrument_id)
        real = price if price is not None and price.is_real else None
        tags = (inst.values_tags or {}) if inst else {}
        held = float(h.quantity)
        taken = min(pending.get((str(account.id), str(h.instrument_id)), 0.0), held)
        pending[(str(account.id), str(h.instrument_id))] = pending.get((str(account.id), str(h.instrument_id)), 0.0) - taken
        mine, skip = [], taken
        for lot in lots.get(h.id, []):      # a sale already on its way takes the oldest units
            used = min(skip, lot["units"])
            skip -= used
            if lot["units"] - used > UNIT_TOLERANCE:
                mine.append({**lot, "units": round(lot["units"] - used, 6)})
        ref = str(h.id)
        pid, eid = (str(mandate.person_id) if mandate.person_id else None), (str(mandate.entity_id) if mandate.entity_id else None)
        model = models.get(mandate.id)
        in_model = bool(model and inst and _line_for(model["lines"], inst))
        chosen = exits.get(ref)
        value = held * float(real.close) if real is not None else float(h.market_value or 0)
        shares = asset_mix.classify(instrument=inst, facts=facts.get(h.instrument_id), general=classed.get(h.instrument_id))[0]
        positions.append(_Pos(
            ref=ref, source="book", person_id=pid, entity_id=eid, owner=names.get(pid or eid) or "No holder stated",
            name=inst.name if inst else "Unknown instrument", institution=account.custodian or "", account=account.name, instrument=inst,
            symbol=inst.symbol if inst else None, units=round(held - taken, 6), price=float(real.close) if real is not None else None,
            priced_on=real.as_of.isoformat() if real is not None else None, value=round(value, 2),
            currency=(account.currency or firm.base_currency or "INR").upper(), tax_class=tags.get("tax_class"), form=None, lots=mine,
            load=frictions.load_of(instrument=inst, scheme=facts.get(h.instrument_id), tax_class=tags.get("tax_class")),
            classes=[(c, s) for c, _, s in shares], amc=_amc(inst, account.custodian, None),
            decision="exit" if chosen else "model" if in_model else "off_model", mandate_id=mandate.id,
            reason=chosen["reason"] if chosen else None, product_reason=chosen["product_reason"] if chosen else None,
            held_units=held, pending_units=round(taken, 6), fmv=fmv.get(h.instrument_id), fund_plan=tags.get("fund_plan"),
            dp=indian_unit_dp(inst.symbol, inst.market_symbol, tags) if inst else 0))

    # Held elsewhere, as the consolidation workbench reads it.
    view = await consolidation.for_household(session, hid, firm_id=firm.id, today=today)
    raw = {str(l.id): l for l in await held_away.current_lines(session, hid, firm_id=firm.id)}
    gone = {line["line_id"]: item for item in view["items"] if item["old_line_listed"] for line in item["lines"]}
    done = []
    for row in view["holdings"]:
        if row["line_id"] in gone:
            done.append({"ref": row["line_id"], "name": row["name"], "owner": row["owner"], "institution": row["institution"],
                         "account": row["account_label"], "kind": gone[row["line_id"]]["kind_label"], "value": row["value"]})
            continue
        line = raw.get(row["line_id"])
        inst = asset_mix.match_instrument(SimpleNamespace(isin=row["isin"], symbol=row["symbol"]), instruments)
        recorded = row["facts"] or {}
        decision = row["decision"] or {}
        units = row["units"]
        tax_class = row["tax_class"]
        shares = asset_mix.classify(
            instrument=inst, facts=facts.get(inst.id) if inst else None, own=classed_holding.get((hid, row["holding_key"])),
            general=classed.get(inst.id) if inst else None, line_class=line.asset_class if line is not None else None,
            tax_class=tax_class if row["tax_class_from"] == "recorded" else None)[0]
        tags = (inst.values_tags or {}) if inst else {}
        if row["form"] == "folio":
            dp = 3
        elif inst is not None:
            dp = indian_unit_dp(inst.symbol, inst.market_symbol, tags)
        else:
            dp = 3 if units and abs(units - round(units)) > UNIT_TOLERANCE else 0
        positions.append(_Pos(
            ref=row["line_id"], source="elsewhere", person_id=row["person_id"], entity_id=row["entity_id"], owner=row["owner"],
            name=row["name"], institution=row["institution"], account=row["account_label"], instrument=inst,
            symbol=row["symbol"] or (inst.symbol if inst else None), units=units,
            price=row["value"] / units if units else None, priced_on=row["value_on"], value=row["value"], currency=row["currency"],
            tax_class=tax_class, form=row["form"], lots=_lots(recorded.get("lots")),
            load=frictions.load_of(instrument=inst, scheme=facts.get(inst.id) if inst else None, holding=recorded, form=row["form"],
                                   tax_class=tax_class),
            classes=[(c, s) for c, _, s in shares], amc=_amc(inst, row["institution"], row["form"]),
            decision=decision.get("decision") or "unclassified", reason=decision.get("reason"),
            product_reason=decision.get("product_reason"),
            not_before=date.fromisoformat(decision["planned_on"]) if decision.get("planned_on") else None,
            sell_units=decision.get("units"), held_units=units, fmv=fmv.get(inst.id) if inst else None, dp=dp, item=row["item"],
            fund_plan=row["fund_plan"] or tags.get("fund_plan")))

    # What the draft names must be there to sell.
    on_book = {p.ref: p for p in positions if p.source == "book"}
    elsewhere = {p.ref for p in positions if p.source == "elsewhere"}
    for ref in exits:
        if ref in elsewhere:
            raise TransitionError("A holding held elsewhere is marked to exit in the consolidation workbench (classify_holding), with its "
                                  "reason and planned day. Name only holdings on the managed book here.")
        p = on_book.get(ref)
        if p is None:
            raise TransitionError(f"{ref} is not a holding on this household's managed book. draft_transition_plan lists them with their ids.")
        model = models.get(p.mandate_id)
        if model and p.instrument and any(p.instrument.id in l["exact"] for l in model["lines"]):
            raise TransitionError(f"{p.name} is what {model['approved'].model_name} {model['approved'].label} buys, so it is not sold as an "
                                  "exit. The model changes first, through a new approved version.")
    selling = {p.ref for p in positions if p.decision == "exit"}
    for ref in inputs["sell_despite_load"]:
        if ref not in selling:
            raise TransitionError(f"{ref} is not a holding this plan sells, so there is no load to stop waiting for.")

    sips = []
    for s in (await session.execute(select(Sip).where(Sip.firm_id == firm.id, Sip.account_id.in_(list(by_account)), Sip.ended_on.is_(None))
                                    .order_by(Sip.starts_on, Sip.id))).scalars().all():
        mandate = by_mandate[by_account[s.account_id].mandate_id]
        payer = (str(mandate.person_id) if mandate.person_id else None, str(mandate.entity_id) if mandate.entity_id else None)
        sips.append({"payer": payer, "terms": sip_step_up.terms(s), "last_month": s.last_month, "instrument": by_instrument.get(s.instrument_id)})

    cash: dict[tuple, float] = {}
    for a in accounts:
        m = by_mandate[a.mandate_id]
        payer = (str(m.person_id) if m.person_id else None, str(m.entity_id) if m.entity_id else None)
        cash[payer] = cash.get(payer, 0.0) + float(a.cash_balance or 0)
    return {"persons": persons, "entities": entities, "names": names, "mandates": mandates, "models": models, "positions": positions,
            "sips": sips, "cash": cash, "done": done,
            "confirmed": [i["kind"] for i in view["items"] if i["status"] == "confirmed"]}


def _line_for(lines: list[dict], instrument: Instrument | None) -> dict | None:
    """The model line a holding counts towards: its own instrument, a substitute, or another plan of the same scheme."""
    if instrument is None:
        return None
    for line in lines:
        if instrument.id in line["ids"]:
            return line
    scheme = str((instrument.values_tags or {}).get("scheme") or "").lower()
    return next((line for line in lines if scheme and line["scheme"] == scheme), None)


def _target(book: dict, payer: tuple) -> dict:
    """The one approved model a taxpayer's book is measured against, or why there is none."""
    mine = [m for m in book["mandates"]
            if (str(m.person_id) if m.person_id else None, str(m.entity_id) if m.entity_id else None) == payer]
    held = [(m, book["models"][m.id]) for m in mine if m.id in book["models"]]
    versions = {v["approved"].version_id for _, v in held}
    views = [{"mandate_id": str(m.id), "mandate": m.name, "model": v["approved"].model_name, "version_id": str(v["approved"].version_id),
              "label": v["approved"].label, "vintage": v["approved"].vintage, "approved_on": v["approved"].approved_on.isoformat(),
              "demonstration": v["approved"].demonstration} for m, v in held]
    without = [m.name for m in mine if m.id not in book["models"]]
    if not mine:
        note = "No mandate, so no model"
    elif not versions:
        note = "No approved model version"
    elif len(versions) > 1:
        note = "Two approved models: distance not assessed"
    else:
        note = f"No approved version on {', '.join(without)}" if without else None
    return {"lines": held[0][1]["lines"] if len(versions) == 1 else None, "models": views, "note": note}


def _missing(p: _Pos, despite: set) -> list[str]:
    out = []
    if not (p.person_id or p.entity_id):
        out.append("a holder: it is joint or none is stated, and tax is each taxpayer's own")
    if p.currency != "INR":
        out.append("a value in rupees: another currency is not converted")
    if p.pending_units and (p.units or 0) <= UNIT_TOLERANCE:
        return out + ["units: every one is on a sale awaiting consent or settlement"]
    if not p.units:
        out.append("units")
    if p.price is None or p.price <= 0:
        out.append("a real price" if p.source == "book" else "a value a unit")
    if not p.lots:
        out.append("cost and acquisition date")
    elif p.units and abs(sum(l["units"] for l in p.lots) - p.units) > consolidation.TOLERANCE:
        out.append(f"lots for {p.units:,.3f} units (recorded: {sum(l['units'] for l in p.lots):,.3f})")
    if not p.tax_class:
        out.append("tax class")
    if p.load is None and p.ref not in despite:
        out.append("exit load: not recorded from the scheme document")
    return out


# -- Dating the sales ---------------------------------------------------------------------------------------------------

def _weekday(day: date) -> date:
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def _add(*sets: dict) -> dict:
    return {b: sum(float((s or {}).get(b) or 0) for s in sets) for b in BUCKETS}


def _unit_gain(p: _Pos, lot: dict) -> tuple[float, float]:
    """(gain, tax cost) of one unit of a lot at the price held flat."""
    paid = tax_india.grandfathered_cost(p.tax_class, lot["acquired_on"], lot["cost_per_unit"], p.price, p.fmv)
    return p.price - paid, paid


def _to_sell(p: _Pos) -> list[dict]:
    """The lots, oldest first, this plan sells: all of them, or the units the adviser classified to exit."""
    left = p.sell_units if p.sell_units is not None else sum(l["units"] for l in p.lots)
    out = []
    for lot in p.lots:
        if left <= UNIT_TOLERANCE:
            break
        take = min(lot["units"], left)
        left -= take
        out.append({**lot, "units": take})
    return out


def _fits(base: dict, placed: list, budget: float) -> bool:
    """Whether, taken in date order, no sale leaves the counted gain past the budget while adding to it."""
    running = dict(base)
    for _day, _order, gains in sorted(((d, o, g) for d, o, g in placed), key=lambda x: (x[0], x[1])):
        after = _add(running, gains)
        now = counted_gain(after)
        if now > budget + MONEY_TOLERANCE and now > counted_gain(running) + MONEY_TOLERANCE:
            return False
        running = after
    return True


def _most(fits, units: float, dp: int) -> float:
    """The most of `units`, to `dp` decimals, that `fits` allows."""
    if fits(units):
        return units
    scale = 10 ** dp
    low, high = 0, int(units * scale + UNIT_TOLERANCE)
    while low < high:
        mid = (low + high + 1) // 2
        if fits(mid / scale):
            low = mid
        else:
            high = mid - 1
    return low / scale


def _order(cands: list[_Pos]) -> list[_Pos]:
    """Loss-making holdings first, then the lowest gain per rupee of value."""
    def key(p: _Pos):
        lots = _to_sell(p)
        gain = sum(l["units"] * _unit_gain(p, l)[0] for l in lots)
        value = sum(l["units"] for l in lots) * p.price
        return (0 if gain < 0 else 1, round(gain / value, 8) if value else 0.0, p.not_before or date.min, p.name, p.account or "", p.ref)
    return sorted(cands, key=key)


def _schedule(cands: list[_Pos], years: list[dict], today: date, budgets: dict, bases: dict, despite: set) -> tuple[dict, dict, dict]:
    """One taxpayer's sales: ({year label: [tranches]}, {ref: lots left over}, {ref: what last stopped it})."""
    remaining = {p.ref: _to_sell(p) for p in cands}
    last: dict[str, date] = {}
    stopped: dict[str, str] = {}
    out: dict[str, list] = {}
    for n, year in enumerate(years):
        start = today if n == 0 else year["start"]
        budget = budgets[year["label"]]
        limit = budget["amount"] if budget else None
        base = bases[year["label"]]
        placed: list = []
        full = False                    # the budget has cut a sale short this year: nothing more that adds gain
        for order, p in enumerate(cands):
            while remaining[p.ref]:
                lot = remaining[p.ref][0]
                earliest = _weekday(max(start, p.not_before or start, last.get(p.ref, start)))
                day, free = earliest, None
                if p.ref not in despite:
                    free = frictions.load_free_on(p.load, lot["acquired_on"])
                    if free is not None and free > day:
                        day = _weekday(free)
                if day > year["end"]:
                    stopped[p.ref] = ("planned_day" if p.not_before and p.not_before > year["end"] else
                                      "load" if free is not None and free > year["end"] else "year_end")
                    break
                bucket = tax_india.bucket(p.tax_class, lot["acquired_on"], day)
                per_unit, paid = _unit_gain(p, lot)
                if limit is None or per_unit <= 0:
                    take = lot["units"]
                elif full:
                    take = 0.0
                else:
                    take = _most(lambda u: _fits(base, [(d, o, g) for d, o, g, _ in placed] + [(day, order, {bucket: u * per_unit})], limit),
                                 lot["units"], p.dp)
                if take <= UNIT_TOLERANCE:
                    stopped[p.ref] = "budget"
                    break
                tranche = {"ref": p.ref, "day": day, "earliest": earliest, "units": take, "acquired_on": lot["acquired_on"],
                           "bucket": bucket, "gain": take * per_unit, "cost": take * paid, "value": take * p.price}
                placed.append((day, order, {bucket: tranche["gain"]}, tranche))
                last[p.ref] = day
                if take >= lot["units"] - UNIT_TOLERANCE:
                    remaining[p.ref].pop(0)
                else:
                    remaining[p.ref][0] = {**lot, "units": round(lot["units"] - take, 6)}
                    stopped[p.ref] = "budget"
                    full = True
                    break
        out[year["label"]] = [t for *_, t in sorted(placed, key=lambda x: (x[0], x[1]))]
        if not any(remaining.values()):
            break
    return out, remaining, stopped


STOPPED = {"budget": "No room left in the gain budget", "load": "Load-free only after the years planned",
           "planned_day": "Planned day is after the years planned", "year_end": "No day left in the years planned"}


def _sale_rows(p: _Pos, tranches: list[dict], despite: set) -> list[dict]:
    """One row for each day a holding is sold on."""
    by_day: dict[date, list] = {}
    for t in tranches:
        by_day.setdefault(t["day"], []).append(t)
    planned = sum(l["units"] for l in _to_sell(p))
    rows = []
    for day, group in sorted(by_day.items()):
        units = sum(t["units"] for t in group)
        load = None if p.load is None else sum(t["value"] * frictions.rate_on(p.load, t["acquired_on"], day) for t in group)
        avoided = 0.0
        waited = [t for t in group if t["day"] > t["earliest"] and (frictions.rate_on(p.load, t["acquired_on"], t["earliest"]) or 0)
                  > (frictions.rate_on(p.load, t["acquired_on"], day) or 0)]
        for t in waited:
            avoided += t["value"] * frictions.rate_on(p.load, t["acquired_on"], t["earliest"])
        short = [t for t in group if t["bucket"] in SHORT]
        turns = [d for t in short if (d := tax_india.long_term_from(p.tax_class, t["acquired_on"])) is not None and d > day]
        rows.append({
            "ref": p.ref, "source": p.source, "person_id": p.person_id, "entity_id": p.entity_id, "taxpayer": p.owner, "holding": p.name,
            "institution": p.institution, "account": p.account, "symbol": p.symbol, "date": day.isoformat(), "units": round(units, 6),
            "part": units < planned - UNIT_TOLERANCE, "value": round(sum(t["value"] for t in group), 2),
            "cost": round(sum(t["cost"] for t in group), 2), "gain": round(sum(t["gain"] for t in group), 2),
            "short_term": round(sum(t["gain"] for t in short), 2),
            "long_term": round(sum(t["gain"] for t in group if t["bucket"] not in SHORT), 2),
            "buckets": {b: round(sum(t["gain"] for t in group if t["bucket"] == b), 2) for b in BUCKETS},
            "exit_load": None if load is None else round(load, 2), "load_terms": frictions.say(p.load),
            "waited_for_load": min(t["earliest"] for t in waited).isoformat() if waited else None, "load_avoided": round(avoided, 2),
            "sold_despite_load": p.ref in despite, "long_term_from": max(turns).isoformat() if turns else None,
            "lots": [t["acquired_on"].isoformat() for t in group], "priced_on": p.priced_on,
            "grandfather_missing": p.fmv is None and p.tax_class in tax_india.EQUITY_CLASSES
            and any(t["acquired_on"] < tax_india.GRANDFATHER_BEFORE for t in group),
            "product_reason": p.product_reason, "product_reason_label": consolidation.PRODUCT_REASONS.get(p.product_reason or ""),
            "reason": p.reason, "planned_on": p.not_before.isoformat() if p.not_before else None, "buys": [], "switch_within": None})
    return rows


# -- The quarterly exhibit ----------------------------------------------------------------------------------------------

def _quarter(day: date) -> dict:
    """The quarter of India's tax year a day falls in."""
    year = gain_budget.year_of(day)
    q = (day.month - year["start"].month) % 12 // 3
    start = tax_india.add_months(year["start"], 3 * q)
    return {"label": f"Q{q + 1} {year['label']}", "start": start, "end": tax_india.add_months(start, 3) - timedelta(days=1)}


def _distance(held: dict, lines: list[dict] | None) -> tuple[float | None, float | None]:
    """(by model line, by asset class): the share of the book that is not where the model puts it. None without one model."""
    total = sum(h["value"] for h in held.values())
    if lines is None or total <= 0:
        return None, None
    at: dict = {}
    classes: dict = {}
    for h in held.values():
        key = h["line"] or "off"
        at[key] = at.get(key, 0.0) + h["value"]
        for cls, share in h["classes"]:
            classes[cls] = classes.get(cls, 0.0) + h["value"] * share
    wanted: dict = {}
    for line in lines:
        for cls, share in line["classes"]:
            wanted[cls] = wanted.get(cls, 0.0) + line["weight"] * share
    by_line = (sum(abs(at.get(l["key"], 0.0) / total - l["weight"]) for l in lines) + at.get("off", 0.0) / total) / 2
    by_class = sum(abs(classes.get(c, 0.0) / total - wanted.get(c, 0.0)) for c in set(classes) | set(wanted)) / 2
    return round(by_line, 4), round(by_class, 4)


def _invest(held: dict, lines: list[dict] | None, amount: float, sold: Instrument | None) -> list[tuple[dict, float]]:
    """Count `amount` as bought into the lines the book is short of; what no line can take stays as cash."""
    if amount <= 0:
        return []
    able = [l for l in lines or [] if (l["cash"] or l["buy"] is not None) and not (sold is not None and l["buy"] is not None and l["buy"].id == sold.id)]
    if not able:
        held.setdefault("cash", {"value": 0.0, "line": None, "classes": [("cash", 1.0)]})["value"] += amount
        return []
    total = sum(h["value"] for h in held.values()) + amount
    short = [max(l["weight"] * total - sum(h["value"] for h in held.values() if h["line"] == l["key"]), 0.0) for l in able]
    wanted = sum(short)
    if wanted >= amount:
        shares = [amount * s / wanted for s in short]
    else:
        weight = sum(l["weight"] for l in able) or 1.0
        shares = [s + (amount - wanted) * l["weight"] / weight for s, l in zip(short, able)]
    bought = []
    for line, share in zip(able, shares):
        if share <= MONEY_TOLERANCE:
            continue
        key = "cash" if line["cash"] else f"buy:{line['key']}"
        entry = held.setdefault(key, {"value": 0.0, "line": line["key"], "classes": line["classes"]})
        entry["value"] += share
        if not line["cash"]:
            bought.append((line, share))
    return bought


def _instalments(sip: dict, today: date, until: date) -> list[tuple[date, float]]:
    """The instalments a registration still has to run, as registered, up to a day."""
    terms = sip["terms"]
    first, ends = sip_step_up.first_instalment(terms), terms["ends_on"]
    out, month = [], today.replace(day=1)
    while month <= until:
        on = month.replace(day=int(terms["day"]))
        if today < on <= until and on >= first and (ends is None or on <= ends) and (sip["last_month"] or "") < on.strftime("%Y-%m"):
            out.append((on, sip_step_up.amount_on(terms, on)))
        month = tax_india.add_months(month, 1)
    return out


def _exhibit(book: dict, payers: list[dict], sales: list[dict], cands: dict, today: date) -> tuple[list[dict], list[str]]:
    """The book today and at each quarter end to the end of the last year with a sale. Fills each sale's purchases."""
    last = max((date.fromisoformat(s["date"]) for s in sales), default=today)
    until = gain_budget.year_of(last)["end"]
    held: dict[tuple, dict] = {}
    left_out: list[str] = []
    for payer in payers:
        key = payer["key"]
        lines = payer["lines"]
        mine: dict = {}
        for p in book["positions"]:
            if p.payer != key:
                continue
            if p.currency != "INR" or (p.source == "book" and p.price is None):
                left_out.append(f"{p.name} ({p.owner}): {'not in rupees' if p.currency != 'INR' else 'no real price'}")
                continue
            line = _line_for(lines, p.instrument) if lines else None
            mine[p.ref] = {"value": p.value, "line": line["key"] if line else None, "classes": p.classes}
        if book["cash"].get(key):
            cash = next((l for l in lines or [] if l["cash"]), None)
            mine["cash"] = {"value": book["cash"][key], "line": cash["key"] if cash else None, "classes": [("cash", 1.0)]}
        held[key] = mine
    left_out += [f"{p.name} ({p.where}): joint or no holder, so on nobody's model" for p in book["positions"]
                 if not (p.person_id or p.entity_id)]

    # Gain still to be realised: only gains, on the lots the plan means to sell. A loss is not netted, so it never rises.
    to_go = {ref: sum(l["units"] * max(_unit_gain(p, l)[0], 0.0) for l in _to_sell(p)) for ref, p in cands.items()}
    sold_gain: dict[str, float] = {}

    events: list[tuple] = []
    for n, s in enumerate(sales):
        events.append((date.fromisoformat(s["date"]), 0, n, s))
    for n, sip in enumerate(book["sips"]):
        if sip["payer"] in held:
            for on, amount in _instalments(sip, today, until):
                events.append((on, 1, n, {"payer": sip["payer"], "amount": amount}))
    events.sort(key=lambda e: e[:3])

    def reading(label: str, start: date | None, end: date, row: dict) -> dict:
        shares, totals = [], [0.0, 0.0, 0.0]
        for payer in payers:
            key = payer["key"]
            by_line, by_class = _distance(held[key], payer["lines"])
            value = sum(h["value"] for h in held[key].values())
            still = sum(max(v - sold_gain.get(ref, 0.0), 0.0) for ref, v in to_go.items() if cands[ref].payer == key)
            shares.append({"taxpayer": payer["taxpayer"], "value": round(value, 2), "gain_to_realise": round(still, 2),
                           "distance_by_line": by_line, "distance_by_class": by_class})
            if by_line is not None:
                totals = [totals[0] + value, totals[1] + value * by_line, totals[2] + value * by_class]
        return {"quarter": label, "from": start.isoformat() if start else None, "to": end.isoformat(), **row,
                "gain_to_realise": round(sum(s["gain_to_realise"] for s in shares), 2),
                "distance_by_line": round(totals[1] / totals[0], 4) if totals[0] else None,
                "distance_by_class": round(totals[2] / totals[0], 4) if totals[0] else None, "taxpayers": shares}

    rows = [reading("Today", None, today, {"sales": 0, "gain": 0.0, "exit_load": 0.0, "sip": 0.0})]
    quarter, at = _quarter(today), 0
    lines_of = {p["key"]: p["lines"] for p in payers}
    while quarter["start"] <= until:
        row = {"sales": 0, "gain": 0.0, "exit_load": 0.0, "sip": 0.0}
        while at < len(events) and events[at][0] <= quarter["end"]:
            _on, kind, _n, what = events[at]
            at += 1
            if kind == 1:
                row["sip"] += what["amount"]
                _invest(held[what["payer"]], lines_of[what["payer"]], what["amount"], None)
                continue
            key = (what["person_id"], what["entity_id"])
            p = cands[what["ref"]]
            row["sales"] += 1
            row["gain"] += what["gain"]
            row["exit_load"] += what["exit_load"] or 0.0
            sold_gain[p.ref] = sold_gain.get(p.ref, 0.0) + sum(
                max(g, 0.0) for g in what["lot_gains"])
            if p.ref in held[key]:
                held[key][p.ref]["value"] = max(held[key][p.ref]["value"] - what["value"], 0.0)
            for line, amount in _invest(held[key], lines_of[key], what["value"] - (what["exit_load"] or 0.0), p.instrument):
                buy = line["buy"]
                house = _amc(buy, None, None)
                same = bool(p.amc and house and _house(p.amc) == _house(house))
                what["buys"].append({"symbol": buy.symbol, "name": buy.name, "amount": round(amount, 2), "same_amc": same,
                                     "substitute": line["note"] == "substitute"})
                if same:
                    what["switch_within"] = house
        rows.append(reading(quarter["label"], max(quarter["start"], today), quarter["end"],
                            {k: v if k == "sales" else round(v, 2) for k, v in row.items()}))
        quarter = _quarter(quarter["end"] + timedelta(days=1))
    return rows, left_out


# -- Drafting -------------------------------------------------------------------------------------------------------------

def _years(today: date, count: int) -> list[dict]:
    out = [gain_budget.year_of(today)]
    while len(out) < count:
        out.append(gain_budget.year_of(out[-1]["end"] + timedelta(days=1)))
    return out


def _fingerprint(plan: dict) -> str:
    """What a person was shown: a draft whose code differs is a different plan."""
    core = {"inputs": plan["inputs"], "as_of": plan["as_of"],
            "models": [[m["version_id"] for m in t["models"]] for t in plan["taxpayers"]],
            "sales": [[s["ref"], s["date"], s["units"], s["value"], s["gain"], s["exit_load"]] for s in plan["sales"]],
            "years": [[t["taxpayer"], y["tax_year"], (y["budget"] or {}).get("amount"), y["counted_total"], y["tax_estimate"]]
                      for t in plan["taxpayers"] for y in t["years"]],
            "left": [[r["ref"], r["units"]] for r in plan["left_over"]], "out": [[r["ref"], r["missing"]] for r in plan["not_assessed"]],
            "first": [[r["ref"], r["status"]] for r in plan["first"]]}
    return hashlib.sha1(json.dumps(core, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


async def _household(session: AsyncSession, firm: Firm, household_id) -> Household:
    try:
        key = household_id if isinstance(household_id, uuid.UUID) else uuid.UUID(str(household_id))
    except (ValueError, TypeError):
        raise TransitionError("Give the household's id, from search_households.")
    household = await session.get(Household, key)
    if household is None or household.firm_id != firm.id:
        raise TransitionError("No such household at this firm.")
    return household


async def draft(session: AsyncSession, household_id, *, firm_id: uuid.UUID, exits=None, sell_despite_load=None, years=None,
                today: date | None = None) -> dict:
    """The plan as it stands today. Writes nothing."""
    firm = await session.get(Firm, firm_id)
    household = await _household(session, firm, household_id)
    if not applies(firm) or not harvest_guard.applies(firm, household.values):
        return {"applies": False, "household_id": str(household.id), "household": household.name, "message": NOT_INDIA}
    if household.left_on:
        return {"applies": False, "household_id": str(household.id), "household": household.name,
                "message": f"{household.name} has left, so no plan is drafted."}
    inputs = {"exits": parse_exits(exits), "sell_despite_load": parse_refs(sell_despite_load), "years": parse_years(years)}
    today = today or firm_time.today(firm)
    book = await _book(session, firm, household, today, inputs)
    despite = set(inputs["sell_despite_load"])
    horizon = _years(today, inputs["years"])

    cands: dict[str, _Pos] = {}
    not_assessed = []
    for p in book["positions"]:
        if p.decision != "exit":
            continue
        p.missing = _missing(p, despite)
        if p.missing:
            not_assessed.append({"ref": p.ref, "source": p.source, "taxpayer": p.owner, "holding": p.name, "where": p.where,
                                 "units": p.units, "value": p.value, "missing": p.missing,
                                 "product_reason_label": consolidation.PRODUCT_REASONS.get(p.product_reason or "")})
        else:
            cands[p.ref] = p

    keys = {p.payer for p in book["positions"] if p.person_id or p.entity_id}
    keys |= {(str(m.person_id) if m.person_id else None, str(m.entity_id) if m.entity_id else None) for m in book["mandates"]
             if m.person_id or m.entity_id}
    keys = sorted(keys, key=lambda k: (book["names"].get(k[0] or k[1]) or "", str(k)))

    payers, sales, left_over, taxpayers = [], [], [], []
    for key in keys:
        person_id, entity_id = key
        name = book["names"].get(person_id or entity_id) or "Unknown"
        target = _target(book, key)
        payers.append({"key": key, "taxpayer": name, "lines": target["lines"]})
        mine = _order([p for p in cands.values() if p.payer == key])
        position = await gain_budget.position(session, firm, person_id=person_id, entity_id=entity_id, today=today)
        budgets, bases = {}, {}
        for n, year in enumerate(horizon):
            budgets[year["label"]] = await gain_budget.budget_for(session, firm, person_id=person_id, entity_id=entity_id,
                                                                  tax_year=year["label"])
            b = position["buckets"]
            bases[year["label"]] = _add(b["realised"], b["outside"], b["pending"]) if n == 0 else _add()
        scheduled, remaining, stopped = _schedule(mine, horizon, today, budgets, bases, despite) if mine else ({}, {}, {})
        person = book["persons"].get(uuid.UUID(person_id)) if person_id else None
        entity = book["entities"].get(uuid.UUID(entity_id)) if entity_id else None
        facts = tax_india._tax_inputs(person, entity)
        brought = await tax_india_full.brought_forward(session, firm.id, person_id=person.id if person else None,
                                                       entity_id=entity.id if entity else None, today=today, fallback=facts["brought"])
        rows = []
        for p in mine:
            tranches = [t for label in scheduled for t in scheduled[label] if t["ref"] == p.ref]
            for row in _sale_rows(p, tranches, despite):
                day = date.fromisoformat(row["date"])
                row["lot_gains"] = [t["gain"] for t in tranches if t["day"] == day]
                rows.append(row)
        rank = {p.ref: n for n, p in enumerate(mine)}
        rows.sort(key=lambda r: (r["date"], rank[r["ref"]]))
        sales += rows
        for p in mine:
            lots = remaining.get(p.ref) or []
            if not lots:
                continue
            units = sum(l["units"] for l in lots)
            left_over.append({"ref": p.ref, "source": p.source, "taxpayer": p.owner, "holding": p.name, "where": p.where,
                              "units": round(units, 6), "value": round(units * p.price, 2),
                              "gain": round(sum(l["units"] * _unit_gain(p, l)[0] for l in lots), 2),
                              "why": stopped.get(p.ref, "budget"), "why_label": STOPPED[stopped.get(p.ref, "budget")]})
        slab, income = facts["slab_rate"], facts["income"]
        year_views = []
        for n, year in enumerate(horizon):
            label = year["label"]
            mine_rows = [r for r in rows if gain_budget.year_of(date.fromisoformat(r["date"]))["label"] == label]
            base = bases[label]
            gains = {b: sum(t["gain"] for t in scheduled.get(label, []) if t["bucket"] == b) for b in BUCKETS}
            after = _add(base, gains)
            carried = brought if n == 0 else {}
            was = tax_india.set_off(base, carried, slab_rate=slab)
            now = tax_india.set_off(after, carried, slab_rate=slab)
            taxed = tax_india.tax_on(now, slab_rate=slab, income=income)
            budget = budgets[label]
            counted = round(counted_gain(after), 2)
            year_views.append({
                "tax_year": label, "current": n == 0,
                "budget": None if budget is None else {k: budget[k] for k in ("amount", "basis", "source")},
                "used": position["used"] if n == 0 else 0.0, "pending": position["pending"] if n == 0 else 0.0,
                "planned_gain": round(sum(gains.values()), 2), "counted_total": counted,
                "left": None if budget is None else round(budget["amount"] - counted, 2),
                "over_before": bool(budget and counted_gain(base) > budget["amount"] + MONEY_TOLERANCE),
                "exemption": {"limit": tax_india.LTCG_EXEMPTION, "used_by_plan": round(now["exempt_used"] - was["exempt_used"], 2),
                              "left": now["exempt_left"]},
                "tax_estimate": round(taxed["amount"] - tax_india.tax_on(was, slab_rate=slab, income=income)["amount"], 2),
                "incomplete": taxed["incomplete"],
                "exit_load": round(sum(r["exit_load"] or 0 for r in mine_rows), 2),
                "load_not_recorded": sum(1 for r in mine_rows if r["exit_load"] is None), "sales": len(mine_rows)})
        used_to = max((n for n, y in enumerate(year_views) if y["sales"]), default=0)
        taxpayers.append({"person_id": person_id, "entity_id": entity_id, "taxpayer": name, "models": target["models"],
                          "model_note": target["note"], "years": year_views[:used_to + 1] if mine else [],
                          "not_assessed_in_used": sum(position["not_assessed"].values()),
                          "lines": [{"symbol": l["symbol"], "name": l["name"], "weight": l["weight"], "note": l["note"]}
                                    for l in target["lines"] or []]})

    sales.sort(key=lambda r: (r["date"], r["taxpayer"]))
    exhibit, left_out = _exhibit(book, payers, sales, cands, today)
    for r in sales:
        del r["lot_gains"]

    first, kept = [], {"model": 0, "off_model": 0, "code_change_done": book["confirmed"].count("code_change"),
                       "transfer_done": sum(1 for k in book["confirmed"] if k in ("demat_transfer", "pms_transition"))}
    off_model, unclassified = [], []
    for p in book["positions"]:
        brief = {"ref": p.ref, "taxpayer": p.owner, "holding": p.name, "where": p.where, "value": p.value}
        if p.decision in ("keep_remap", "transfer"):
            item = p.item if p.item and consolidation.KIND_DECISION.get(p.item["kind"]) == p.decision else None
            confirmed = bool(item and item["status"] == "confirmed")
            # Nothing is left to do where it is confirmed; a direct plan carries no distributor code, and a demat holding
            # has no folio to re-map.
            if confirmed or (p.decision == "keep_remap" and (p.form != "folio" or p.fund_plan == "direct")):
                continue
            first.append({**brief, "action": "code_change" if p.decision == "keep_remap" else "transfer",
                          "action_label": "Distributor code change" if p.decision == "keep_remap" else "Transfer in kind",
                          "status": item["status"] if item else "not_requested",
                          "status_label": item["status_label"] if item else "Not requested"})
        elif p.decision == "unclassified":
            unclassified.append(brief)
        elif p.decision in ("model", "off_model"):
            kept[p.decision] += 1
            if p.decision == "off_model":
                off_model.append({**brief, "holding_id": p.ref, "symbol": p.symbol})
    first.sort(key=lambda r: (r["action"] != "code_change", r["taxpayer"], r["holding"]))

    calendar = []
    for p in cands.values():
        if p.load is None or not p.load.charges:
            continue
        for lot in frictions.calendar(p.load, _to_sell(p), price=p.price, today=today, tax_class=p.tax_class):
            if lot["rate_today"]:
                calendar.append({"ref": p.ref, "taxpayer": p.owner, "holding": p.name, "terms": frictions.say(p.load), **lot})
    calendar.sort(key=lambda r: (r["load_free_on"] or "9999", r["holding"], r["acquired_on"]))

    sips = []
    for s in book["sips"]:
        coming = _instalments(s, today, today + timedelta(days=62))
        sips.append({"taxpayer": book["names"].get(s["payer"][0] or s["payer"][1]), "fund": s["instrument"].name if s["instrument"] else None,
                     "next_amount": coming[0][1] if coming else None, "next_on": coming[0][0].isoformat() if coming else None,
                     "ends_on": s["terms"]["ends_on"].isoformat() if s["terms"]["ends_on"] else None, "simulated": s["terms"]["simulated"]})

    years_used = sorted({gain_budget.year_of(date.fromisoformat(r["date"]))["label"] for r in sales})
    plan = {
        "applies": True, "state": "draft", "household_id": str(household.id), "household": household.name, "currency": "INR",
        "as_of": today.isoformat(), "inputs": inputs, "taxpayers": taxpayers, "sales": sales, "first": first, "kept": kept,
        "off_model": off_model, "unclassified": unclassified, "not_assessed": not_assessed, "left_over": left_over,
        "done": book["done"], "load_calendar": calendar, "sips": sips, "exhibit": exhibit, "exhibit_left_out": left_out,
        "totals": {"sales": len(sales), "holdings_sold": len({r["ref"] for r in sales}), "value": round(sum(r["value"] for r in sales), 2),
                   "gain": round(sum(r["gain"] for r in sales), 2), "exit_load": round(sum(r["exit_load"] or 0 for r in sales), 2),
                   "load_not_recorded": sum(1 for r in sales if r["exit_load"] is None),
                   "waited_for_load": sum(1 for r in sales if r["waited_for_load"]),
                   "load_avoided": round(sum(r["load_avoided"] for r in sales), 2),
                   "tax_estimate": round(sum(y["tax_estimate"] for t in taxpayers for y in t["years"]), 2),
                   "years": years_used, "left_over": len(left_over), "left_over_gain": round(sum(r["gain"] for r in left_over), 2),
                   "not_assessed": len(not_assessed), "unclassified": len(unclassified)},
        "positions": [{"ref": p.ref, "source": p.source, "holding": p.name, "taxpayer": p.owner, "units": p.held_units}
                      for p in book["positions"] if p.decision == "exit"],
        "assumptions": ASSUMPTIONS, "law": law_figures.cited(LAW_KEYS, today), "not_modelled": NOT_MODELLED, "estimate": True,
    }
    plan["fingerprint"] = _fingerprint(plan)
    return plan


# -- Adopted plans --------------------------------------------------------------------------------------------------------

async def _plans(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> list[TransitionPlan]:
    return list((await session.execute(select(TransitionPlan).where(
        TransitionPlan.firm_id == firm_id, TransitionPlan.household_id == household_id)
        .order_by(TransitionPlan.version))).scalars().all())


def _version(row: TransitionPlan) -> dict:
    return {"plan_id": str(row.id), "version": row.version, "adopted_on": row.adopted_on.isoformat(), "adopted_by": row.adopted_by,
            "document": row.document, "reason": row.reason}


async def _moved_since(session: AsyncSession, firm: Firm, row: TransitionPlan) -> list[dict]:
    """What no longer stands as the adopted figures assumed. It changes nothing in them."""
    out = []
    view = await consolidation.for_household(session, row.household_id, firm_id=firm.id)
    decisions = {h["line_id"]: (h["decision"] or {}).get("decision") for h in view["holdings"]}
    for p in row.plan.get("positions") or []:
        model = Holding if p["source"] == "book" else HeldAwayHolding
        found = await session.get(model, uuid.UUID(p["ref"]))
        here = found is not None and found.firm_id == firm.id and (p["source"] == "book" or found.status == "current")
        what = None
        if not here:
            what = "No longer on file"
        elif p["units"] is not None and abs(float(found.quantity or 0) - float(p["units"])) > consolidation.TOLERANCE:
            what = f"Units {p['units']:,.3f} now {float(found.quantity or 0):,.3f}"
        elif p["source"] == "elsewhere" and decisions.get(p["ref"]) != "exit":
            what = "No longer classified to exit"
        if what:
            out.append({"holding": p["holding"], "taxpayer": p["taxpayer"], "what": what})
    for t in row.plan.get("taxpayers") or []:
        for m in t["models"]:
            mandate = await session.get(Mandate, uuid.UUID(m["mandate_id"]))
            now = await model_governance.for_mandate(session, firm_id=firm.id, mandate=mandate) if mandate else None
            if now is None or str(now.version_id) != m["version_id"]:
                out.append({"holding": m["mandate"], "taxpayer": t["taxpayer"], "what": f"No longer on {m['model']} {m['label']}"})
    return out


async def read(session: AsyncSession, household_id, *, firm_id: uuid.UUID) -> dict:
    """The plan adopted for a household, as it was frozen, and what has moved since. None adopted is said."""
    firm = await session.get(Firm, firm_id)
    household = await _household(session, firm, household_id)
    if not applies(firm) or not harvest_guard.applies(firm, household.values):
        return {"applies": False, "household_id": str(household.id), "household": household.name, "message": NOT_INDIA}
    rows = await _plans(session, firm.id, household.id)
    out = {"applies": True, "household_id": str(household.id), "household": household.name, "adopted": None, "versions": [],
           "moved_since": [], "state": "none"}
    if rows:
        latest = rows[-1]
        out.update(state="adopted", adopted={**_version(latest), "plan": {**latest.plan, "state": "adopted"}},
                   versions=[_version(r) for r in reversed(rows)], moved_since=await _moved_since(session, firm, latest))
    return out


async def for_firm(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    """The households with an adopted plan."""
    firm = await session.get(Firm, firm_id)
    if not applies(firm):
        return {"applies": False, "households": [], "message": NOT_INDIA}
    rows = (await session.execute(select(TransitionPlan, Household.name).join(Household, Household.id == TransitionPlan.household_id)
                                  .where(TransitionPlan.firm_id == firm_id, Household.firm_id == firm_id)
                                  .order_by(Household.name, TransitionPlan.version))).all()
    latest: dict = {}
    for plan, name in rows:
        totals = plan.plan.get("totals") or {}
        latest[plan.household_id] = {"household_id": str(plan.household_id), "household": name, **_version(plan),
                                     "sales": totals.get("sales"), "gain": totals.get("gain"), "years": totals.get("years"),
                                     "left_over": totals.get("left_over")}
    return {"applies": True, "households": list(latest.values()), "currency": "INR"}


async def prepare_adoption(session: AsyncSession, firm: Firm, role, *, household_id=None, draft_code: str | None = None,
                           document: str | None = None, reason: str | None = None, exits=None, sell_despite_load=None, years=None) -> dict:
    """Every check adopting makes, nothing written: the Confirm card and the write share it."""
    if role not in ADOPTERS:
        raise TransitionError(REFUSED_ROLE)
    household = await _household(session, firm, household_id)
    plan = await draft(session, household.id, firm_id=firm.id, exits=exits, sell_despite_load=sell_despite_load, years=years)
    if not plan["applies"]:
        raise TransitionError(plan["message"])
    held = await pre_advice.household_refusal(session, firm, household.id)
    if held:
        raise TransitionError(held)
    code = str(draft_code or "").strip().lower()
    if not code:
        raise TransitionError("Draft the plan first (draft_transition_plan) and give its draft code.")
    if code != plan["fingerprint"]:
        raise TransitionError("That is not the plan as it stands now: a price, statement, budget, classification, model or day has moved, "
                              "or the inputs differ. Draft it again.")
    if not plan["sales"] and not plan["first"]:
        raise TransitionError("The draft schedules no sale and no code change or transfer, so there is nothing to adopt.")
    doc = " ".join(str(document or "").split())
    if not 5 <= len(doc) <= 300:
        raise TransitionError("Say which document records the adoption (the signed note, mail or minute), in up to 300 characters.")
    why = " ".join(str(reason or "").split())
    if not 10 <= len(why) <= 500:
        raise TransitionError("Say why this plan is adopted, in a sentence (10 to 500 characters).")
    rows = await _plans(session, firm.id, household.id)
    return {"household": household, "plan": plan, "document": doc, "reason": why, "previous": rows[-1] if rows else None,
            "version": (rows[-1].version if rows else 0) + 1, "today": firm_time.today(firm)}


async def adopt(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_adoption(session, firm, role, **terms)
    # The household is locked and the draft worked again, so two people cannot both add the same version.
    await session.execute(select(Household.id).where(Household.id == p["household"].id).with_for_update())
    p = await prepare_adoption(session, firm, role, **terms)
    plan = p["plan"]
    row = TransitionPlan(firm_id=firm.id, household_id=p["household"].id, version=p["version"], adopted_on=p["today"], adopted_by=by[:200],
                         document=p["document"], reason=p["reason"], inputs=plan["inputs"], plan=plan, fingerprint=plan["fingerprint"])
    session.add(row)
    await session.flush()
    session.add(TransitionEvent(firm_id=firm.id, plan_id=row.id, seq=1, kind="adopted", happened_on=p["today"], by_name=by[:200],
                                note=p["document"][:500]))
    previous = p["previous"]
    if previous is not None:
        count = len((await session.execute(select(TransitionEvent.id).where(TransitionEvent.plan_id == previous.id))).all())
        session.add(TransitionEvent(firm_id=firm.id, plan_id=previous.id, seq=count + 1, kind="superseded", happened_on=p["today"],
                                    by_name=by[:200], note=f"By version {row.version}"))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="transition_plan_adopted", actor=by, content={
        "household_id": str(p["household"].id), "plan_id": str(row.id), "version": row.version, "document": row.document,
        "reason": row.reason, "draft": row.fingerprint, "sales": plan["totals"]["sales"], "gain": plan["totals"]["gain"],
        "exit_load": plan["totals"]["exit_load"], "years": plan["totals"]["years"]})
    return {**await read(session, p["household"].id, firm_id=firm.id), "recorded": f"Version {row.version} adopted"}


def say_budget(year: dict, say) -> str:
    """One taxpayer's year in the plan, for a Confirm row or an answer."""
    budget = year["budget"]
    left = "" if budget is None else (f", {say(year['left'])} left" if year["left"] >= 0 else f", over by {say(-year['left'])}")
    against = "no gain budget on file" if budget is None else f"budget {say(budget['amount'])}"
    load = f", exit load {say(year['exit_load'])}" if year["exit_load"] else ", no exit load"
    if year["load_not_recorded"]:
        load += f" ({year['load_not_recorded']} sale(s) with none recorded)"
    return (f"{year['sales']} sale(s), gain {say(year['planned_gain'])}, counted {say(year['counted_total'])} against {against}{left}{load}, "
            f"tax about {say(year['tax_estimate'])}")
