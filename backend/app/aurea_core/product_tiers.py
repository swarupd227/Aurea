"""A product's risk tier, 1 to 4, as the research team says (B-535, L200-6 R38).

A tier is a label the shelf's existing controls read, never a control of its own: it sits on the shelf decision
(`ProductDecision.tier`), is recorded by research or the portfolio team from a document, and a tier of 3 or 4 is not
offered until compliance has signed it off, from someone other than the person who recorded the tier. Decisions are
added and never edited, so a new tier is a new decision that carries every other term over, and a later decision that
names no tier keeps the one in force and its sign-off. A product with no tier is "not tiered", never tier 1 or any
other default, and nothing here works a tier out from a product's class, cost or liquidity.

`current_tier` is the one reading of it (a product's tier and who signed it), for the shelf, product distribution and
the product approval memo alike.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.core import decision_rights
from app.models.portfolio import Instrument
from app.models.shelf import TIERS, ProductDecision, ProductTierSignoff
from app.models.tenant import Firm
from app.provenance import ledger

NOT_TIERED = "not tiered"


class TierError(ValueError):
    """This cannot be recorded, with the reason."""


def needs_signoff(tier: int | None) -> bool:
    return tier in decision_rights.PRODUCT_TIERS_NEEDING_SIGNOFF


def label(tier: int | None) -> str:
    return f"Tier {tier}" if tier else NOT_TIERED


async def _history(session: AsyncSession, firm_id: uuid.UUID, instrument_id: uuid.UUID) -> list[ProductDecision]:
    return list((await session.execute(select(ProductDecision).where(
        ProductDecision.firm_id == firm_id, ProductDecision.instrument_id == instrument_id)
        .order_by(ProductDecision.reviewed_on, ProductDecision.created_at))).scalars().all())


async def current_tier(session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID) -> dict:
    """A product's tier in force and who signed it. `tier` is None for a product with no tier on file.

    The decision that set the tier is the earliest of the latest unbroken run of decisions carrying it: a decision
    that merely carried the tier over does not need signing again.
    """
    rows = await _history(session, firm_id, instrument_id)
    out = {"tier": None, "label": NOT_TIERED, "recorded_by": None, "document": None, "reason": None,
           "needs_signoff": False, "signed": False, "signed_by": None, "signed_on": None, "signed_reason": None, "in_force": False,
           "decision_id": None}
    if not rows or rows[-1].tier is None:
        return out
    tier, setting = rows[-1].tier, rows[-1]
    for row in reversed(rows):
        if row.tier != tier:
            break
        setting = row
    signed = (await session.execute(select(ProductTierSignoff).where(ProductTierSignoff.decision_id == setting.id)
                                    .order_by(ProductTierSignoff.created_at.desc()).limit(1))).scalars().first()
    needs = needs_signoff(tier)
    out.update({"tier": tier, "label": label(tier), "recorded_by": setting.decided_by, "document": setting.document, "reason": setting.rationale, "needs_signoff": needs, "signed": signed is not None,
                "signed_by": signed.decided_by if signed else None, "signed_on": signed.decided_on.isoformat() if signed else None,
                "signed_reason": signed.reason if signed else None, "in_force": (not needs) or signed is not None, "decision_id": setting.id})
    return out


async def tiers_for_firm(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, dict]:
    """The tier reading for every product with a decision."""
    ids = (await session.execute(select(ProductDecision.instrument_id).where(ProductDecision.firm_id == firm_id).distinct())).scalars().all()
    return {i: await current_tier(session, firm_id=firm_id, instrument_id=i) for i in ids}


async def _instrument(session: AsyncSession, firm_id: uuid.UUID, symbol: str | None) -> Instrument:
    inst = (await session.execute(select(Instrument).where(Instrument.firm_id == firm_id, Instrument.symbol == (symbol or "").strip()))).scalar_one_or_none()
    if inst is None:
        raise TierError(f"No instrument with the symbol {symbol}.")
    return inst


def _tier(value) -> int:
    try:
        tier = int(str(value).strip().lower().replace("tier", "").strip())
    except (TypeError, ValueError):
        raise TierError(f"The tier is one of {', '.join(str(t) for t in TIERS)}.")
    if tier not in TIERS:
        raise TierError(f"The tier is one of {', '.join(str(t) for t in TIERS)}.")
    return tier


async def prepare_tier(session: AsyncSession, firm_id: uuid.UUID, *, symbol: str | None, tier, reason: str | None, document: str | None) -> dict:
    """Everything recording would refuse, refused without writing."""
    inst = await _instrument(session, firm_id, symbol)
    level = _tier(tier)
    rows = await _history(session, firm_id, inst.id)
    if not rows:
        raise TierError(f"{inst.symbol} has no shelf decision, and a tier sits on one: record the research team's decision first.")
    why, named = (reason or "").strip(), (document or "").strip()
    if len(why) < 5:
        raise TierError("Give the research team's reason for the tier.")
    if len(named) < 5:
        raise TierError("Say which paper the tier comes from.")
    was = await current_tier(session, firm_id=firm_id, instrument_id=inst.id)
    if was["tier"] == level:
        raise TierError(f"{inst.symbol} is already {label(level)}.")
    return {"instrument": inst, "tier": level, "was": was, "reason": why, "document": named, "latest": rows[-1],
            "needs_signoff": needs_signoff(level)}


async def record_tier(session: AsyncSession, firm_id: uuid.UUID, *, by: str, role: str, **terms) -> ProductDecision:
    """A new shelf decision that carries every term of the one in force and sets the tier."""
    if str(role) not in {str(r) for r in decision_rights.PRODUCT_TIER_RECORDERS}:
        raise TierError("Only research or the portfolio team record a product's tier.")
    ready = await prepare_tier(session, firm_id, **terms)
    last = ready["latest"]
    row = ProductDecision(firm_id=firm_id, instrument_id=ready["instrument"].id, status=last.status, rationale=ready["reason"],
                          document=ready["document"], reviewed_on=last.reviewed_on, next_review_on=last.next_review_on,
                          minimum_class=last.minimum_class, family=last.family, share_class=last.share_class,
                          expense_ratio=last.expense_ratio, diversified=last.diversified, category=last.category,
                          tier=ready["tier"], decided_by=by, decided_by_role=str(role))
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="product_tier_recorded", actor=by, content={
        "symbol": ready["instrument"].symbol, "tier": row.tier, "was": ready["was"]["tier"], "reason": row.rationale, "document": row.document})
    return row


async def prepare_signoff(session: AsyncSession, firm_id: uuid.UUID, *, symbol: str | None, reason: str | None, by: str) -> dict:
    inst = await _instrument(session, firm_id, symbol)
    now = await current_tier(session, firm_id=firm_id, instrument_id=inst.id)
    if now["tier"] is None:
        raise TierError(f"{inst.symbol} is not tiered, so there is no tier to sign off.")
    if not now["needs_signoff"]:
        raise TierError(f"{inst.symbol} is {now['label']}, and only tiers {' and '.join(str(t) for t in decision_rights.PRODUCT_TIERS_NEEDING_SIGNOFF)} need compliance's sign-off.")
    if now["signed"]:
        raise TierError(f"{inst.symbol}'s {now['label']} is already signed off.")
    if (now["recorded_by"] or "").strip().lower() == (by or "").strip().lower():
        raise TierError("The person who recorded the tier may not sign it off.")
    why = (reason or "").strip()
    if len(why) < 10:
        raise TierError("Give compliance's reason for signing off the tier.")
    return {"instrument": inst, "now": now, "reason": why}


async def record_signoff(session: AsyncSession, firm_id: uuid.UUID, *, by: str, role: str, **terms) -> ProductTierSignoff:
    if str(role) not in {str(r) for r in decision_rights.PRODUCT_TIER_SIGNERS}:
        raise TierError("Only compliance signs off a product's tier.")
    ready = await prepare_signoff(session, firm_id, by=by, **terms)
    firm = await session.get(Firm, firm_id)
    row = ProductTierSignoff(firm_id=firm_id, instrument_id=ready["instrument"].id, decision_id=ready["now"]["decision_id"], tier=ready["now"]["tier"],
                             reason=ready["reason"], decided_on=firm_time.today(firm), decided_by=by, decided_by_role=str(role))
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="product_tier_signed_off", actor=by, content={
        "symbol": ready["instrument"].symbol, "tier": row.tier, "reason": row.reason})
    return row


__all__ = ["NOT_TIERED", "TierError", "current_tier", "label", "needs_signoff", "prepare_signoff", "prepare_tier",
           "record_signoff", "record_tier", "tiers_for_firm"]
