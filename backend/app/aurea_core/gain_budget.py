"""The annual realised-gain budget, per taxpayer (B-433, L200-3 India sections 6, 9 and 10).

India is taxed per taxpayer and never netted across a family, so a budget is one person's or one entity's, for one tax
year, and a household figure is entered as its split. One reading serves the rebalancer, a direct order, the approval of
a proposal and the consolidation workbench's exit schedule.

**Which budget.** What a person recorded for that taxpayer and tax year from a document (the latest stands); else the sum
of the gain budgets on the taxpayer's active mandates; else a default the firm itself saved; else none. Nothing is
invented, and with none nothing is refused: every card says there is none.

**What counts.** *Used* is what the taxpayer has realised in the tax year on every account of theirs in the managed book,
plus the consolidation exits confirmed as redeemed outside it, after the year's own losses are set off as the Act allows
(`rebalancing.counted_gain`). Losses brought forward change the tax, not what has been realised, so they are not taken
off. *Pending* is what sales approved and awaiting the client's consent, or sent and not yet on the book, would add.
*Left* is the budget less both. A sale or exit whose gain cannot be worked out is counted and named, never estimated.

**What it stops.** A proposal is sized to what is left; approving one, placing its orders and a direct order are refused
where they would add gain past the budget. A sale that adds none (a loss, a set-off) is never stopped. A household not
taxed in India is left exactly as it was.

**Reading it from another module** (the transition glidepath, B-436):

  * `budget_for(session, firm, person_id=|entity_id=, tax_year="2027-28")` -> `{amount, basis: recorded|mandate|firm,
    source, document, reason, recorded_by, recorded_on}` or None.
  * `position(session, firm, person_id=|entity_id=, tax_year=None, today=None)` -> `{taxpayer, person_id, entity_id,
    household_id, tax_year, current, budget, used, used_outside, pending, left, over, room, buckets: {realised, outside,
    pending}, not_assessed: {book_sales, outside_exits, pending_orders}, exemption}`. A later year starts empty; the
    exemption is read for this year only.
  * `left_after(position, adding_buckets)` -> what is left once those gains (by `tax_india` bucket) are added, or None
    with no budget. `for_household(session, household_id, firm_id=...)` is every taxpayer of one household.
"""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, harvest_guard, law_figures, markets, tax_india, tax_india_full
from app.aurea_core.rebalancing import counted_gain
from app.core.security import UserRole
from app.models.consent import TradeConsent
from app.models.enums import AgentKey, OrderStatus, RecommendationStatus
from app.models.gain_budget import GainBudget
from app.models.governance import Recommendation
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.portfolio import Holding, Instrument, TaxLot, Transaction
from app.models.tenant import Firm
from app.models.trading import Order
from app.provenance import ledger

RECORDERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER})
READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE, UserRole.OPERATIONS,
                     UserRole.BRANCH_LEADER, UserRole.ADMIN})
REFUSED_ROLE = "A gain budget is recorded by an adviser or paraplanner, from the document that states it."
NOT_INDIA = ("A gain budget by taxpayer and tax year is kept for a household taxed in India. Elsewhere the budget is the "
             "one on the mandate.")
YEARS_AHEAD = 10
TOLERANCE = 1.0     # a rupee of rounding between an estimate and a budget is not a breach
PENDING_STATUSES = (OrderStatus.STAGED, OrderStatus.PLACED, OrderStatus.PARTIALLY_FILLED)
NOT_COUNTED = [
    "Sales outside the managed book, other than exits confirmed as redeemed in the consolidation workbench",
    "Losses brought forward: they change the tax, not what has been realised",
    "Fees on sales not yet on the book",
]


class GainBudgetError(ValueError):
    """A budget that cannot be recorded or read, with the reason."""


def _zero() -> dict[str, float]:
    return {b: 0.0 for b in tax_india.BUCKETS}


def _sum(*sets: dict) -> dict[str, float]:
    return {b: round(sum(float((s or {}).get(b) or 0) for s in sets), 2) for b in tax_india.BUCKETS}


def year_of(day: date) -> dict:
    return markets.tax_year(markets.MARKETS["IN"], day)


def _year_named(label: str | None, today: date) -> dict:
    """The tax year written "2026-27", or the one today falls in."""
    text = str(label or "").strip()
    if not text:
        return year_of(today)
    try:
        start = int(text[:4])
        ok = len(text) == 7 and text[4] == "-" and int(text[5:]) == (start + 1) % 100 and 2000 <= start <= 2200
    except ValueError:
        ok = False
    if not ok:
        raise GainBudgetError("The tax year is written like 2026-27.")
    month, day = markets.MARKETS["IN"].tax_year_starts
    return year_of(date(start, month, day))


async def _taxpayer(session: AsyncSession, firm: Firm, person_id, entity_id) -> tuple[Person | LegalEntity, Household | None]:
    if bool(person_id) == bool(entity_id):
        raise GainBudgetError("Say whose budget it is: one person_id or one entity_id. A household figure is entered as each "
                              "taxpayer's share.")
    try:
        key = uuid.UUID(str(person_id or entity_id))
    except ValueError:
        raise GainBudgetError("Give the taxpayer's id, from read_gain_budget.")
    row = await session.get(Person if person_id else LegalEntity, key)
    household = await session.get(Household, row.household_id) if row is not None and row.household_id else None
    if row is None or (row.firm_id != firm.id) or (household is not None and household.firm_id != firm.id):
        raise GainBudgetError("No such person or entity at this firm.")
    return row, household


def _name(row) -> str:
    return row.full_name if isinstance(row, Person) else row.name


def _ids(row) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    return (row.id, None) if isinstance(row, Person) else (None, row.id)


async def _mandates(session: AsyncSession, firm_id: uuid.UUID, person_id, entity_id) -> list[Mandate]:
    owner = Mandate.person_id == person_id if person_id else Mandate.entity_id == entity_id
    return (await session.execute(select(Mandate).where(Mandate.firm_id == firm_id, owner).order_by(Mandate.name))).scalars().all()


async def _records(session: AsyncSession, firm_id: uuid.UUID, person_id, entity_id, tax_year: str) -> list[GainBudget]:
    owner = GainBudget.person_id == person_id if person_id else GainBudget.entity_id == entity_id
    return (await session.execute(select(GainBudget).where(GainBudget.firm_id == firm_id, owner, GainBudget.tax_year == tax_year)
                                  .order_by(GainBudget.seq, GainBudget.created_at))).scalars().all()


# -- Which budget ----------------------------------------------------------------------------------------------------

async def budget_for(session: AsyncSession, firm: Firm, *, person_id=None, entity_id=None, tax_year: str) -> dict | None:
    """The taxpayer's gain budget for one tax year, and where it comes from. None where nobody recorded or saved one."""
    from app.core import foundation

    person_id = uuid.UUID(str(person_id)) if person_id else None
    entity_id = uuid.UUID(str(entity_id)) if entity_id else None
    if not person_id and not entity_id:
        return None
    blank = {"document": None, "reason": None, "recorded_by": None, "recorded_on": None}
    records = await _records(session, firm.id, person_id, entity_id, tax_year)
    if records:
        r = records[-1]
        return {"amount": float(r.amount), "basis": "recorded", "source": f"Recorded for {tax_year} from: {r.document}",
                "document": r.document, "reason": r.reason, "recorded_by": r.recorded_by, "recorded_on": r.recorded_on.isoformat()}
    mandates = [m for m in await _mandates(session, firm.id, person_id, entity_id) if m.is_active]
    stated = [(m, (m.constraints or {}).get("cgt_budget")) for m in mandates]
    stated = [(m, float(v)) for m, v in stated if v not in (None, "")]
    if stated:
        return {"amount": round(sum(v for _, v in stated), 2), "basis": "mandate",
                "source": "On the mandate: " + ", ".join(m.name for m, _ in stated), **blank}
    if not mandates:
        return None
    default = await foundation.default_gain_budget(session, firm, AgentKey.DRIFT_REBALANCING, foundation.policy(firm),
                                                   indian_household=True)
    if default in (None, ""):
        return None
    return {"amount": float(default), "basis": "firm", "source": "The firm's default", **blank}


# -- What a set of sales would realise ---------------------------------------------------------------------------------

async def order_gains(session: AsyncSession, firm: Firm, orders: list[dict], *, today: date, ahead: list[dict] | tuple = ()) -> tuple[dict, int]:
    """The gain by tax bucket the sales in `orders` would realise at their own estimated price, from the lots settlement
    would relieve, and how many could not be worked out. `ahead` are sales of the same holdings that go first.

    Where the lots do not cover a sale, the figures the order itself carries stand; with neither it is not assessed."""
    from app.aurea_core import orders as order_engine
    from app.conduit.execution import lot_method_for_firm
    from app.foundation import owners as foundation_owners

    sells = [o for o in orders or [] if str(o.get("side")) == "sell"]
    if not sells:
        return _zero(), 0
    no_lots = foundation_owners.lacks(firm, "tax_lots")
    method = lot_method_for_firm(firm)
    fmv = await tax_india_full.fmv_map(session, firm.id)

    def key(o: dict) -> tuple[str, str]:
        return str(o.get("account_id")), str(o.get("instrument_id"))

    taken: dict[tuple, Decimal] = {}
    for o in ahead or ():
        if str(o.get("side")) == "sell":
            taken[key(o)] = taken.get(key(o), Decimal(0)) + Decimal(str(o.get("quantity") or 0))
    books: dict[tuple, tuple] = {}
    total, unassessed = _zero(), 0
    for o in sells:
        k = key(o)
        quantity, price = Decimal(str(o.get("quantity") or 0)), float(o.get("est_price") or 0)
        before = taken.get(k, Decimal(0))
        taken[k] = before + quantity
        worked = None
        if not no_lots and price > 0 and quantity > 0:
            if k not in books:
                try:
                    account_id, instrument_id = uuid.UUID(k[0]), uuid.UUID(k[1])
                except ValueError:
                    books[k] = ([], None)
                else:
                    lots = (await session.execute(select(TaxLot).join(Holding, Holding.id == TaxLot.holding_id).where(
                        Holding.firm_id == firm.id, Holding.account_id == account_id, Holding.instrument_id == instrument_id))).scalars().all()
                    books[k] = (lots, await session.get(Instrument, instrument_id))
            lots, instrument = books[k]
            try:
                first = {lot.id: q for lot, q, _ in order_engine._relieve(lots, before, method)[0]} if before > 0 else {}
                consumed = order_engine._relieve(lots, before + quantity, method)[0]
            except order_engine.SettlementError:
                consumed = None
            if consumed:
                klass = tax_india.tax_class_of(instrument)
                per_unit_fmv = fmv.get(instrument.id) if instrument else None
                worked = _zero()
                for lot, q, _ in consumed:
                    mine = float(q - first.get(lot.id, Decimal(0)))
                    if mine <= 0:
                        continue
                    proceeds = mine * price
                    cost = tax_india.grandfathered_cost(klass, lot.acquired_on, mine * float(lot.cost_per_unit), proceeds,
                                                        None if per_unit_fmv is None else float(per_unit_fmv) * mine)
                    worked[tax_india.bucket(klass, lot.acquired_on, today)] += proceeds - cost
        if worked is None:
            if o.get("gain_buckets"):
                worked = _sum(o["gain_buckets"])
            elif o.get("est_realised_gain") is not None:
                # No bucket known: a gain counts in full, and a loss makes no room.
                worked = {**_zero(), tax_india.ST_SLAB: max(float(o["est_realised_gain"]), 0.0)}
            else:
                unassessed += 1
                continue
        total = _sum(total, worked)
    return total, unassessed


async def _pending_sets(session: AsyncSession, firm: Firm, account_ids: list, exclude: uuid.UUID | None) -> list[list[dict]]:
    """Sales that are approved and not yet on the book: each proposal awaiting the client's consent as one set, and each
    order sent and not yet filled on its own."""
    mine = {str(a) for a in account_ids}
    if not mine:
        return []
    sets: list[list[dict]] = []
    waiting = (await session.execute(
        select(Recommendation).join(TradeConsent, TradeConsent.recommendation_id == Recommendation.id).where(
            TradeConsent.firm_id == firm.id, TradeConsent.status == "awaiting",
            Recommendation.status.in_((RecommendationStatus.APPROVED, RecommendationStatus.MODIFIED)))
        .order_by(TradeConsent.created_at))).scalars().all()
    for rec in waiting:
        if rec.id == exclude:
            continue
        orders = (rec.modified_payload or rec.payload or {}).get("order_set") or []
        sells = [o for o in orders if str(o.get("side")) == "sell" and str(o.get("account_id")) in mine]
        if sells:
            sets.append(sells)
    working = (await session.execute(select(Order).where(
        Order.firm_id == firm.id, Order.account_id.in_(account_ids), Order.side == "sell",
        Order.status.in_(PENDING_STATUSES)).order_by(Order.created_at))).scalars().all()
    for row in working:
        if exclude is not None and row.recommendation_id == exclude:
            continue
        left = row.remaining_quantity
        if left <= 0:
            continue
        share = left / float(row.quantity)
        sets.append([{"side": "sell", "account_id": str(row.account_id), "instrument_id": str(row.instrument_id), "quantity": left,
                      "est_price": float(row.est_price or 0),
                      "est_realised_gain": None if row.est_realised_gain is None else float(row.est_realised_gain) * share}])
    return sets


async def pending_sales(session: AsyncSession, firm: Firm, account_ids: list) -> list[dict]:
    """Every sale order approved and not yet on the book for these accounts, so a plan does not sell the same units twice
    (the transition glidepath, B-436)."""
    return [o for orders in await _pending_sets(session, firm, list(account_ids), None) for o in orders]


# -- Where a taxpayer stands -------------------------------------------------------------------------------------------

async def _position(session: AsyncSession, firm: Firm, row, household: Household | None, *, year: dict, today: date,
                    exclude: uuid.UUID | None = None) -> tuple[dict, list[dict]]:
    """One taxpayer's year against the budget, and the pending sales (so a new sale can be placed behind them)."""
    from app.aurea_core import consolidation

    person_id, entity_id = _ids(row)
    current = year["start"] <= today <= year["end"]
    accounts = [a.id for m in await _mandates(session, firm.id, person_id, entity_id)
                for a in (await session.execute(select(Account).where(Account.mandate_id == m.id))).scalars().all()]
    realised, outside, pending = _zero(), _zero(), _zero()
    unassessed = {"book_sales": 0, "outside_exits": 0, "pending_orders": 0}
    ahead: list[dict] = []
    if year["start"] <= today:
        realised = _sum(await tax_india.realised_this_year(session, accounts, year, await tax_india_full.fmv_map(session, firm.id)))
        if accounts:
            sales = (await session.execute(select(Transaction).where(
                Transaction.account_id.in_(accounts), Transaction.txn_type == "sell",
                Transaction.trade_date >= year["start"], Transaction.trade_date <= year["end"]))).scalars().all()
            unassessed["book_sales"] = sum(1 for t in sales if not (t.lineage or {}).get("lots"))
        if household is not None:
            found = await consolidation.exits_redeemed(session, firm, household, person_id=person_id, entity_id=entity_id,
                                                       tax_year=year["label"], today=today)
            outside, unassessed["outside_exits"] = _sum(found["buckets"]), found["not_assessed"]
    if current:
        for orders in await _pending_sets(session, firm, accounts, exclude):
            gains, missing = await order_gains(session, firm, orders, today=today, ahead=ahead)
            unassessed["pending_orders"] += missing
            ahead += orders
            # A loss that has not happened yet makes no room: a client may still say no to it.
            if counted_gain(gains) > 0:
                pending = _sum(pending, gains)
    budget = await budget_for(session, firm, person_id=person_id, entity_id=entity_id, tax_year=year["label"])
    done = _sum(realised, outside)
    everything = _sum(done, pending)
    used = round(counted_gain(done), 2)
    waiting = round(max(counted_gain(everything) - used, 0.0), 2)
    out = {
        "taxpayer": _name(row), "person_id": str(person_id) if person_id else None, "entity_id": str(entity_id) if entity_id else None,
        "household_id": str(household.id) if household else None, "household": household.name if household else None,
        "tax_year": year["label"], "current": current, "budget": budget, "used": used,
        "used_outside": round(used - counted_gain(realised), 2), "pending": waiting,
        "left": None, "over": None, "room": None,
        "buckets": {"realised": realised, "outside": outside, "pending": pending}, "not_assessed": unassessed,
        "exemption": None,
    }
    if budget:
        left = round(budget["amount"] - used - waiting, 2)
        short = sum(everything[b] for b in (tax_india.ST_EQUITY, tax_india.ST_SLAB))
        long_ = sum(everything[b] for b in (tax_india.LT_EQUITY, tax_india.LT_OTHER))
        # Short-term losses nothing has been set against yet leave room for that much more gain.
        spare = max(-(short + max(long_, 0.0)), 0.0) if counted_gain(everything) <= 0 else 0.0
        out.update(left=left, over=round(max(-left, 0.0), 2), room=round(max(left, 0.0) + spare, 2))
    if current:
        inputs = tax_india._tax_inputs(row if person_id else None, row if entity_id else None)
        brought = await tax_india_full.brought_forward(session, firm.id, person_id=person_id, entity_id=entity_id, today=today,
                                                       fallback=inputs["brought"])
        now = tax_india.set_off(done, brought, slab_rate=inputs["slab_rate"])
        then = tax_india.set_off(everything, brought, slab_rate=inputs["slab_rate"])
        out["exemption"] = {"limit": tax_india.LTCG_EXEMPTION, "used": now["exempt_used"],
                            "pending": round(max(then["exempt_used"] - now["exempt_used"], 0.0), 2),
                            "left": round(tax_india.LTCG_EXEMPTION - max(then["exempt_used"], now["exempt_used"]), 2)}
    return out, ahead


async def position(session: AsyncSession, firm: Firm, *, person_id=None, entity_id=None, tax_year: str | None = None,
                   today: date | None = None, exclude_recommendation: uuid.UUID | None = None) -> dict:
    """One taxpayer's budget, used, pending and left for a tax year (this one where none is named)."""
    today = today or firm_time.today(firm)
    row, household = await _taxpayer(session, firm, person_id, entity_id)
    view, _ = await _position(session, firm, row, household, year=_year_named(tax_year, today), today=today,
                              exclude=exclude_recommendation)
    return view


def left_after(view: dict, adding: dict) -> float | None:
    """What a position's budget leaves once `adding` (gain by bucket) is realised too. Negative is over. None: no budget."""
    if not view.get("budget"):
        return None
    buckets = view["buckets"]
    return round(view["budget"]["amount"] - counted_gain(_sum(buckets["realised"], buckets["outside"], buckets["pending"], adding)), 2)


async def for_mandate(session: AsyncSession, firm: Firm, mandate: Mandate, *, today: date | None = None,
                      exclude_recommendation: uuid.UUID | None = None) -> dict | None:
    """The mandate owner's position this year. None where the mandate names no owner, or the household is not taxed in India."""
    from app.aurea_core import wash_sale

    if not mandate.person_id and not mandate.entity_id:
        return None
    household_id = await wash_sale.household_of(session, mandate)
    household = await session.get(Household, household_id) if household_id else None
    if not harvest_guard.applies(firm, household.values if household else None):
        return None
    row = await session.get(Person if mandate.person_id else LegalEntity, mandate.person_id or mandate.entity_id)
    if row is None:
        return None
    today = today or firm_time.today(firm)
    view, _ = await _position(session, firm, row, household, year=year_of(today), today=today, exclude=exclude_recommendation)
    return view


async def _taxpayers(session: AsyncSession, firm: Firm, household: Household) -> list:
    """The people and entities of a household with an active mandate or a budget on record."""
    recorded = (await session.execute(select(GainBudget).where(GainBudget.firm_id == firm.id))).scalars().all()
    mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id, Mandate.is_active.is_(True)))).scalars().all()
    people = {m.person_id for m in mandates if m.person_id} | {r.person_id for r in recorded if r.person_id}
    entities = {m.entity_id for m in mandates if m.entity_id} | {r.entity_id for r in recorded if r.entity_id}
    persons = (await session.execute(select(Person).where(Person.firm_id == firm.id, Person.household_id == household.id)
                                     .order_by(Person.full_name))).scalars().all()
    others = (await session.execute(select(LegalEntity).where(LegalEntity.firm_id == firm.id, LegalEntity.household_id == household.id)
                                    .order_by(LegalEntity.name))).scalars().all()
    return [p for p in persons if p.id in people] + [e for e in others if e.id in entities]


def _page(today: date, year: dict) -> dict:
    return {"currency": "INR", "tax_year": year["label"], "current_tax_year": year_of(today)["label"], "as_of": today.isoformat(),
            "law": law_figures.cited(["in_cg_equity_lt_exemption"], today), "not_modelled": NOT_COUNTED + tax_india.NOT_MODELLED,
            "estimate": True}


async def for_household(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID, tax_year: str | None = None,
                        today: date | None = None) -> dict | None:
    """Every taxpayer of one household, each alone. None if it is not this firm's."""
    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm_id:
        return None
    firm = await session.get(Firm, firm_id)
    if not harvest_guard.applies(firm, household.values):
        return {"applies": False, "household_id": str(household.id), "household": household.name, "message": NOT_INDIA}
    today = today or firm_time.today(firm)
    year = _year_named(tax_year, today)
    rows = []
    for row in await _taxpayers(session, firm, household):
        view, _ = await _position(session, firm, row, household, year=year, today=today)
        person_id, entity_id = _ids(row)
        view["records"] = [{"amount": float(r.amount), "document": r.document, "reason": r.reason, "recorded_by": r.recorded_by,
                            "recorded_on": r.recorded_on.isoformat()}
                           for r in await _records(session, firm.id, person_id, entity_id, year["label"])]
        rows.append(view)
    return {"applies": True, "household_id": str(household.id), "household": household.name, "taxpayers": rows, **_page(today, year)}


async def for_firm(session: AsyncSession, firm_id: uuid.UUID, *, tax_year: str | None = None) -> dict:
    """Every taxpayer of the households taxed in India, those over or nearest their budget first."""
    firm = await session.get(Firm, firm_id)
    households = (await session.execute(select(Household).where(Household.firm_id == firm_id, Household.left_on.is_(None))
                                        .order_by(Household.name))).scalars().all()
    households = [h for h in households if harvest_guard.applies(firm, h.values)]
    if not households:
        return {"applies": False, "taxpayers": [], "message": NOT_INDIA}
    today = firm_time.today(firm)
    year = _year_named(tax_year, today)
    rows = []
    for household in households:
        for row in await _taxpayers(session, firm, household):
            view, _ = await _position(session, firm, row, household, year=year, today=today)
            rows.append(view)
    rows.sort(key=lambda r: (r["budget"] is None, r["left"] if r["left"] is not None else 0.0, r["taxpayer"]))
    return {"applies": True, "taxpayers": rows,
            "counts": {"taxpayers": len(rows), "with_budget": sum(1 for r in rows if r["budget"]),
                       "over": sum(1 for r in rows if r["over"])}, **_page(today, year)}


# -- What it stops -------------------------------------------------------------------------------------------------------

def slim(view: dict) -> dict:
    """A position as a proposal or a card carries it."""
    budget = view.get("budget")
    return {"taxpayer": view["taxpayer"], "person_id": view["person_id"], "entity_id": view["entity_id"], "tax_year": view["tax_year"],
            "amount": budget["amount"] if budget else None, "basis": budget["basis"] if budget else None,
            "source": budget["source"] if budget else None, "used": view["used"], "pending": view["pending"], "left": view["left"],
            "room": view["room"], "exemption": view["exemption"], "not_assessed": sum(view["not_assessed"].values())}


async def review_orders(session: AsyncSession, firm: Firm, orders: list[dict], *, exclude_recommendation: uuid.UUID | None = None,
                        today: date | None = None, what: str = "this set", lock: bool = False) -> list[dict]:
    """What a set of orders does to each selling taxpayer's budget: one row per taxpayer taxed in India, with the gain the
    set adds, what is left after it, and `refused` where it would add gain past the budget. Reads only; `lock` holds the
    taxpayer's row to the end of the transaction, so two decisions cannot both take the same headroom."""
    sells: list[tuple[uuid.UUID, dict]] = []
    for o in orders or []:
        if str(o.get("side")) != "sell":
            continue
        try:
            sells.append((uuid.UUID(str(o.get("account_id"))), o))
        except ValueError:
            continue        # no account named: there is no taxpayer to read a budget for
    if not sells:
        return []
    owners = (await session.execute(select(Account.id, Mandate.person_id, Mandate.entity_id).join(Mandate, Mandate.id == Account.mandate_id)
                                    .where(Account.firm_id == firm.id, Account.id.in_(list({a for a, _ in sells}))))).all()
    by_account = {a: (p, e) for a, p, e in owners}
    groups: dict[tuple, list[dict]] = {}
    for account_id, o in sells:
        owner = by_account.get(account_id)
        if owner and (owner[0] or owner[1]):
            groups.setdefault(owner, []).append(o)
    today = today or firm_time.today(firm)
    say = markets.money_for(firm)
    out = []
    for (person_id, entity_id), mine in sorted(groups.items(), key=lambda kv: str(kv[0])):
        model = Person if person_id else LegalEntity
        row = await session.get(model, person_id or entity_id)
        household = await session.get(Household, row.household_id) if row is not None and row.household_id else None
        if row is None or not harvest_guard.applies(firm, household.values if household else None):
            continue
        if lock:
            await session.execute(select(model.id).where(model.id == row.id).with_for_update())
        view, ahead = await _position(session, firm, row, household, year=year_of(today), today=today, exclude=exclude_recommendation)
        gains, missing = await order_gains(session, firm, mine, today=today, ahead=ahead)
        buckets = view["buckets"]
        base = _sum(buckets["realised"], buckets["outside"], buckets["pending"])
        adds = round(counted_gain(_sum(base, gains)) - counted_gain(base), 2)
        after = left_after(view, gains)
        refused = None
        if after is not None and -after > TOLERANCE and adds > TOLERANCE:
            budget = view["budget"]
            refused = (f"{view['taxpayer']}'s gain budget for {view['tax_year']} is {say(budget['amount'])} ({budget['source']}). "
                       f"{say(view['used'])} is used and {say(view['pending'])} awaits consent or settlement, and {what} would add "
                       f"{say(adds)} of gain, {say(-after)} over it. Sell less, or an adviser records a new budget from the document.")
        out.append({**slim(view), "adds": adds, "left_after": after, "gain_not_assessed": missing, "refused": refused})
    return out


def said(row: dict, say) -> str:
    """One review row as a Confirm card shows it."""
    head = f"{row['taxpayer']}, {row['tax_year']}: "
    tail = f"; {row['gain_not_assessed']} sale(s) not assessed" if row.get("gain_not_assessed") else ""
    does = f"this adds {say(row['adds'])}" if row["adds"] >= 0 else f"this sets off {say(-row['adds'])}"
    if row["amount"] is None:
        return (head + f"no gain budget on file, so nothing is held to one. Used {say(row['used'])}, pending {say(row['pending'])}, "
                f"{does}{tail}")
    after = row["left_after"]
    left = f"{say(after)} left after it" if after >= 0 else f"over by {say(-after)} after it"
    return (head + f"budget {say(row['amount'])} ({row['source']}). Used {say(row['used'])}, pending {say(row['pending'])}, "
            f"{does}, {left}{tail}")


async def refusal(session: AsyncSession, firm: Firm, rec: Recommendation, *, orders: list[dict] | None = None,
                  lock: bool = True) -> str | None:
    """Why a proposal's orders may not be approved or placed for the budget's sake, or None."""
    if orders is None:
        orders = (rec.modified_payload or rec.payload or {}).get("order_set") or []
    rows = await review_orders(session, firm, orders, exclude_recommendation=rec.id, what="this proposal", lock=lock)
    found = [r["refused"] for r in rows if r["refused"]]
    return " ".join(found) if found else None


# -- Recording -----------------------------------------------------------------------------------------------------------

async def prepare(session: AsyncSession, firm: Firm, role, *, person_id=None, entity_id=None, tax_year: str | None = None,
                  amount=None, document: str | None = None, reason: str | None = None) -> dict:
    """Every check a record makes, nothing written: the Confirm card and the write share it."""
    if role not in RECORDERS:
        raise GainBudgetError(REFUSED_ROLE)
    row, household = await _taxpayer(session, firm, person_id, entity_id)
    if household is None:
        raise GainBudgetError("That taxpayer belongs to no household on file, so there is nowhere to read their budget.")
    if not harvest_guard.applies(firm, household.values):
        raise GainBudgetError(NOT_INDIA)
    today = firm_time.today(firm)
    if not str(tax_year or "").strip():
        raise GainBudgetError("Say which tax year the budget is for, like 2026-27.")
    year = _year_named(tax_year, today)
    now = year_of(today)
    if year["start"] < now["start"]:
        raise GainBudgetError(f"{year['label']} has ended: a budget is recorded for {now['label']} or a later tax year.")
    if year["start"].year > now["start"].year + YEARS_AHEAD:
        raise GainBudgetError(f"A budget is recorded at most {YEARS_AHEAD} tax years ahead.")
    if amount in (None, ""):
        raise GainBudgetError("Give the budget in rupees, as the document states it.")
    try:
        figure = round(float(str(amount).replace(",", "")), 2)
    except ValueError:
        raise GainBudgetError("The budget is a number in rupees.")
    if not 0 <= figure < 1e15:
        raise GainBudgetError("The budget is nothing or more, in rupees.")
    doc = " ".join(str(document or "").split())
    if len(doc) < 4 or len(doc) > 500:
        raise GainBudgetError("Say which document states the budget (the signed note, mail or minute), in up to 500 characters.")
    why = " ".join(str(reason or "").split())
    if len(why) < 5 or len(why) > 1000:
        raise GainBudgetError("Say why this is the budget, in a sentence.")
    view, _ = await _position(session, firm, row, household, year=year, today=today)
    return {"row": row, "household": household, "name": _name(row), "tax_year": year["label"], "amount": figure, "document": doc,
            "reason": why, "before": view, "today": today, "left_after": round(figure - view["used"] - view["pending"], 2)}


async def record(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare(session, firm, role, **terms)
    person_id, entity_id = _ids(p["row"])
    count = len(await _records(session, firm.id, person_id, entity_id, p["tax_year"]))
    session.add(GainBudget(firm_id=firm.id, person_id=person_id, entity_id=entity_id, tax_year=p["tax_year"], amount=p["amount"],
                           document=p["document"], reason=p["reason"], recorded_by=by[:200], recorded_on=p["today"], seq=count + 1))
    await session.flush()
    before = p["before"]["budget"]
    await ledger.append_entry(session, firm_id=firm.id, event_type="gain_budget_recorded", actor=by, content={
        "person_id": str(person_id) if person_id else None, "entity_id": str(entity_id) if entity_id else None, "taxpayer": p["name"],
        "tax_year": p["tax_year"], "amount": p["amount"], "document": p["document"], "reason": p["reason"],
        "replaces": {"amount": before["amount"], "basis": before["basis"]} if before else None})
    return {"taxpayer": p["name"], "tax_year": p["tax_year"], "amount": p["amount"], "household_id": str(p["household"].id)}
