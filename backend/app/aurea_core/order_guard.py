"""What a direct order answers to before it is placed.

A proposal is measured by its agent and again at approval. An adviser's direct order from the conversation
has no proposal, so it answers here, before its Confirm card and again when it is confirmed: what the
account can do, whether the client is leaving, what the mandate excludes, the client's IPS, a product's negative target
market, and the household's tax window. The rules stay
in their own modules, so a direct order and the rebalancer cannot come to read them differently.

An Indian order also carries what trading costs besides tax (`frictions`, B-434): exit load, securities transaction
tax, the short-term lots a sale takes and what waiting changes. These are shown and refuse nothing, a mandate's hold
on loaded units included: it binds the rebalancer, and a direct order is flagged.

A screen the IPS requires (`values_overlay`, B-442) stops a buy through the shelf's bar, which says why; a sale is never
stopped.

Two more read India's own facts: a sale that needs units a lender holds a lien on (`pledges`, B-296), and a buy of an overseas product against
the person's remittance headroom for the financial year (`lrs`, B-293). A sale also answers to its taxpayer's gain budget for the year
(`gain_budget`, B-433).

A market order on an instrument recorded as an ETF whose recorded screen (spread, traded value, its date) is absent, stale or thin is named
on the card as `etf_screen` (`etf_facts`, B-542) and refuses nothing: it is a note to read, as a rebuy after a loss is.

A refusal covers the whole set, as it does at approval: a set is read as a whole, and a sale may be funding
a buy. An Indian rebuy after a loss is a flag, not a refusal, as it is on a proposal.
"""
from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import cash_movement, etf_facts, exits, firm_time, frictions, fund_acceptance, gain_budget, guardianship, harvest_guard, india_onboarding, ips, ips_sleeves, kyc_india, lrs, pledges, product_fit, product_gates, shelf, values_overlay, wash_sale
from app.aurea_core import orders as order_engine
from app.aurea_core.equity_comp import CONCENTRATED
from app.aurea_core.risk_profile import CAPACITY_EQUITY_MAX
from app.conduit.execution import lot_method_for_firm
from app.models.graph import Account, Household, Mandate
from app.models.portfolio import Holding, InvestmentPolicy, TaxLot
from app.models.tenant import Firm


async def _estimate_sales(session: AsyncSession, firm: Firm, account: Account, sells: list[dict]) -> list[str]:
    """Each sale's gain, from the lots settlement would relieve, stamped on the order. A sale settlement
    would refuse is refused here: by then the venue has filled it, and that is a break, not a rejection."""
    from app.foundation import owners as foundation_owners

    refused, method = [], lot_method_for_firm(firm)
    # A book whose owner keeps no tax lots settles there, not here: the gain is not assessed, and no lot is relieved.
    no_lots = foundation_owners.lacks(firm, "tax_lots")
    for o in sells:
        holding = (await session.execute(select(Holding).where(
            Holding.account_id == account.id, Holding.instrument_id == uuid.UUID(str(o["instrument_id"]))))).scalar_one_or_none()
        quantity = Decimal(str(o["quantity"]))
        if holding is None or Decimal(str(holding.quantity)) <= 0:
            refused.append(f"{account.name} does not hold {o['symbol']}.")
            continue
        if quantity > Decimal(str(holding.quantity)):
            refused.append(f"{account.name} holds {float(holding.quantity):g} {o['symbol']}, so it cannot sell {float(quantity):g}.")
            continue
        if no_lots:
            continue
        lots = (await session.execute(select(TaxLot).where(TaxLot.holding_id == holding.id))).scalars().all()
        try:
            _, cost = order_engine._relieve(lots, quantity, method)
        except order_engine.SettlementError:
            refused.append(f"The tax lots on {o['symbol']} do not cover this sale, so it could not settle.")
            continue
        o["est_realised_gain"] = round(o["est_value"] - float(cost), 2)
    return refused


def _cash_short(account: Account, filling: list[dict], held_back: float) -> list[str]:
    """In the order given, because that is the order they fill in and a later sale cannot pay for an earlier buy."""
    cash = float(account.cash_balance or 0) - held_back
    for o in filling:
        cash += o["est_value"] if o["side"] == "sell" else -o["est_value"]
        if o["side"] == "buy" and cash < 0:
            return [f"{account.name} does not hold the cash for {o['symbol']}: it would be short by {-cash:,.2f}. "
                    "List a sale that funds it first."]
    return []


async def _fit(session: AsyncSession, firm: Firm, mandate: Mandate, filling: list[dict], instruments: dict) -> tuple[list[str], list[str]]:
    """Whether these orders fit the client: a mandate's equity above what its capacity for loss allows stops
    the trade, as it does for the rebalancer, and a position past a fifth of the book is named."""
    if not filling:
        return [], []
    book = await ips.book_after(session, mandate, firm=firm, orders=[{**o, "instrument": instruments[o["symbol"]]} for o in filling])
    if book["total"] <= 0:
        return [], []
    capacity = str((mandate.suitability or {}).get("capacity_for_loss") or "").strip().lower()
    ceiling = CAPACITY_EQUITY_MAX.get(capacity)
    was, now = book["weights_before"].get("equity", 0.0), book["weights_after"].get("equity", 0.0)
    refused = [f"Equity would be {now:.1%} of this mandate, over the {ceiling:.0%} ceiling for {capacity} capacity for loss."] if ceiling is not None and now > ceiling and now > was else []
    bought = {o["symbol"] for o in filling if o["side"] == "buy" and str(instruments[o["symbol"]].asset_class) == "equity"}
    concentrated = [f"{p['symbol']} {p['weight']:.1%}" for p in book["positions_after"] if p["symbol"] in bought and p["weight"] > CONCENTRATED and not p.get("diversified")]
    return refused, concentrated


def _said(found: dict, policy: InvestmentPolicy) -> str:
    v = f"IPS version {policy.version}"
    if found["kind"] in ("sleeve", "credit"):
        return ips_sleeves.refusal(found, policy.version)
    if found["kind"] == "restricted":
        return f"{found['symbol']} is restricted by {v}{values_overlay.substitute_words(policy, found['symbol'])}."
    if found["kind"] == "position":
        return f"{found['symbol']} would be {found['weight']:.1%} of this mandate, over the {found['limit']:.1%} limit in {v}."
    if found["kind"] == "cash":
        return f"Cash would be {found['weight']:.1%} of this mandate, under the {found['limit']:.1%} floor in {v}."
    return (f"{found['asset_class'].replace('_', ' ').capitalize()} would be {found['weight']:.1%} of this mandate, "
            f"outside the {found['low']:.1%} to {found['high']:.1%} band in {v}.")


def _wash_said(clash: dict) -> str:
    if clash["side"] == "buy":
        return (f"Buying {clash['symbol']} would be a wash sale: it was sold at a loss in {clash['account']} on "
                f"{clash['on']}. It can be bought from {clash['clear_on']}.")
    return (f"Selling {clash['symbol']} at a loss would be a wash sale: it was bought in {clash['account']} on "
            f"{clash['on']}. The loss can be taken from {clash['clear_on']}.")


async def review(session: AsyncSession, *, firm: Firm, mandate: Mandate, account: Account, orders: list[dict],
                 instruments: dict, unpriced: list[str]) -> dict:
    """Everything standing against a set of orders: {"refused": sentences, "flags", "policy"}. Stamps each
    sale's estimated gain on its order and writes nothing else. An order with no real price will not fill,
    so it moves nothing and is measured against nothing."""
    held = exits.order_refusal(mandate, orders)
    held = held or await guardianship.order_refusal(session, firm, mandate)    # a minor's account is run by a guardian
    held = held or await kyc_india.order_refusal(session, firm, mandate)       # an overdue or blocked KYC stops the household (B-273)
    # New Zealand: a DIMS mandate takes no order until its five documents are on file (B-727).
    from app.aurea_core import dims_gate, investment_authority

    held = held or await dims_gate.mandate_refusal(session, firm, mandate)
    if held:
        return {"refused": [held], "flags": [], "policy": None, "watched": [], "concentrated": []}
    symbols = [o["symbol"] for o in orders]
    twice = sorted({s for s in symbols if symbols.count(s) > 1})
    if twice:
        return {"refused": [f"{', '.join(twice)} is in this set twice. Give each instrument one order."], "flags": [], "policy": None, "watched": [], "concentrated": []}

    filling = [o for o in orders if o["symbol"] not in unpriced]
    refused = await _estimate_sales(session, firm, account, [o for o in filling if o["side"] == "sell"])
    # Units a lender holds a lien on cannot be sold (B-296); a buy of an overseas product reads the year's remittance headroom (B-293).
    refused += await pledges.order_refusals(session, firm, account, [o for o in filling if o["side"] == "sell"])
    lrs_refused, notes = await lrs.order_review(session, firm, mandate, filling, instruments)
    refused += lrs_refused
    signers = await india_onboarding.holder_note(session, firm, account)      # an all-sign joint account says so (B-385)
    notes = [*(notes or []), signers] if signers else notes
    # A US or Canada resident's purchase names a fund house's recorded conditions, or that nothing is on file (B-391).
    accepted = await fund_acceptance.order_notes(session, firm, mandate, filling, instruments)
    notes = [*(notes or []), *accepted] if accepted else notes
    refused += _cash_short(account, filling, (await cash_movement.held_back(session, firm, mandate))["total"])

    policy, breaches = await ips.orders_against(session, mandate, firm=firm, orders=[
        {**o, "instrument": instruments[o["symbol"]]} for o in filling])
    in_ips = list(policy.restricted or []) if policy else []
    excluded = ips.exclusions_of(mandate)
    refused += [f"{o['symbol']} is excluded by this mandate." for o in filling if o["side"] == "buy"
                and ips.restricted_by(instruments[o["symbol"]], excluded)
                and not ips.restricted_by(instruments[o["symbol"]], in_ips)]
    # A purchase a required screen restricts is refused by the shelf's bar below, which gives the screen's own words.
    refused += [_said(found, policy) for found in breaches if not found.get("screen")]
    # New Zealand: a DIMS mandate's orders stay inside the client's investment authority (B-728).
    refused += await investment_authority.order_refusals(session, firm, mandate, [
        {**o, "instrument": instruments[o["symbol"]]} for o in filling])
    # A purchase a sleeve limit or the credit floor cannot read goes ahead and is named (B-429).
    notes = [*(notes or []), *await ips.unread_purchases(session, policy, firm_id=firm.id, orders=[
        {**o, "instrument": instruments[o["symbol"]]} for o in filling])]
    fit, concentrated = await _fit(session, firm, mandate, filling, instruments)
    refused += fit
    off_shelf, watched = await shelf.order_refusals(session, firm, mandate, filling)
    refused += off_shelf
    # A fund house's recorded refusal of a US or Canada resident is said even for a buy with no price to fill at (B-391).
    refused += await fund_acceptance.order_refusals(session, firm, mandate, [o for o in orders if o["symbol"] in unpriced])
    # A product's target market: a buy into who it is not for is refused by the shelf's bar above; a buy outside it
    # otherwise goes ahead, named on the card.
    outside: list[str] = []
    # India's ticket-size gate (B-290): a gated product the household's recorded assets do not reach is refused; with no asset
    # figure on file it goes ahead and is named, because a fact not on file is not a no.
    gated, unknown = await product_gates.order_review(session, firm, mandate, filling, instruments)
    # The shelf's bar already carries a gated product out of reach (B-303), so the same buy is not refused twice.
    refused += [g for g in gated if not any(r.startswith(g.split(":", 1)[0] + " is ") for r in refused)]
    outside += unknown
    for o in filling:
        if o["side"] == "buy":
            stop, named = await product_fit.order_check(session, firm, mandate, instruments[o["symbol"]])
            refused += [stop] if stop else []
            outside += [named] if named else []

    # The taxpayer's gain budget (B-433): a sale that would add gain past it is refused, as a proposal is capped. With none
    # on file nothing is refused, and the card says there is none.
    budgets = await gain_budget.review_orders(session, firm, filling, what="this set", lock=True)
    refused += [b["refused"] for b in budgets if b["refused"]]

    today = firm_time.today(firm)
    household_id = await wash_sale.household_of(session, mandate)
    household = await session.get(Household, household_id) if household_id else None
    flags: list[dict] = []
    if harvest_guard.applies(firm, household.values if household else None):
        rules = await harvest_guard.guard(session, firm, mandate, today=today)
        refused += [c["say"] for c in harvest_guard.conflicts(filling, rules)]
        flags = harvest_guard.flags(filling, rules)
    refused += [_wash_said(c) for c in wash_sale.conflicts(filling, await wash_sale.guard(session, firm, mandate, today=today))]
    loaded = await frictions.hold_conflicts(session, firm, mandate, orders, today=today)
    if loaded:
        notes = [*(notes or []), f"This mandate holds loaded units, and this order sells some. {' '.join(loaded)}"]
    # A market order on an ETF whose recorded screen is absent, stale or thin is named on the card and refuses nothing (B-542).
    etf_screen = await etf_facts.order_flags(session, firm, filling, instruments)
    return {"refused": refused, "flags": flags, "policy": policy, "watched": watched, "concentrated": concentrated,
            "outside_target_market": outside, "notes": notes, "gain_budget": budgets, "etf_screen": etf_screen,
            "frictions": await frictions.for_orders(session, firm=firm, orders=orders, today=today)}
