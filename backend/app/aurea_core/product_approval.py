"""A product's approval memo, recorded before it is first offered (B-536, L200-6 R39).

The memo has nine parts: the five lenses (economics, tax, liquidity, operations, suitability), operational readiness, a
counterparty review of the AMC, insurer or manager, training, and sales limits. Each part is what a person read from a
named document, added and never edited; the latest per part stands. A part with nothing recorded reads "not assessed",
and nothing here works a part out from a product's class, cost or tier. The conflict analysis already lives on the target
market (`product_distribution`), so the memo reads it from there and does not ask for it twice.

The memo shows and blocks nothing. The document asks for it before a product is first offered, but no existing control
holds a product back for want of one (the shelf, the target market, compliance's distribution sign-off and a tier's
sign-off do), and a requirement a person made up here would be a new control, which a tier is expressly not. So
`product_distribution.offerable` carries the memo's reading beside its answer, and compliance sees it on the card where
it signs. Whether an incomplete memo should hold an offer is the owner's to say, per product class.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, product_tiers
from app.core import decision_rights
from app.models.portfolio import Instrument
from app.models.product_approval import ProductApprovalPart
from app.models.tenant import Firm
from app.provenance import ledger

NOT_ASSESSED = "not assessed"
LABELS = {
    "lens_economics": "Economics lens", "lens_tax": "Tax lens", "lens_liquidity": "Liquidity lens", "lens_operations": "Operations lens",
    "lens_suitability": "Suitability lens", "operational_readiness": "Operational readiness", "counterparty": "Counterparty review",
    "training": "Training", "sales_limits": "Sales limits",
}
PARTS = tuple(LABELS)


class ApprovalError(ValueError):
    """This cannot be recorded, with the reason."""


def _part(value) -> str:
    said = str(value or "").strip().lower().replace(" ", "_").replace("-", "_")
    if said in ("economics", "tax", "liquidity", "operations", "suitability"):
        said = f"lens_{said}"
    if said not in LABELS:
        raise ApprovalError(f"The part is one of {', '.join(PARTS)}.")
    return said


async def _instrument(session: AsyncSession, firm_id: uuid.UUID, symbol: str | None) -> Instrument:
    from app.aurea_core import product_distribution as pd

    try:
        return await pd.instrument(session, firm_id, symbol)
    except pd.DistributionError as exc:
        raise ApprovalError(str(exc))


async def _latest(session: AsyncSession, firm_id: uuid.UUID, instrument_id: uuid.UUID) -> dict[str, tuple[ProductApprovalPart, int]]:
    rows = (await session.execute(select(ProductApprovalPart).where(
        ProductApprovalPart.firm_id == firm_id, ProductApprovalPart.instrument_id == instrument_id)
        .order_by(ProductApprovalPart.created_at))).scalars().all()
    out: dict[str, tuple[ProductApprovalPart, int]] = {}
    for r in rows:
        out[r.part] = (r, out[r.part][1] + 1 if r.part in out else 1)
    return out


async def reading(session: AsyncSession, firm: Firm, inst: Instrument) -> dict:
    """The memo as it stands: every part, recorded or not assessed, and whether it is complete. It blocks nothing."""
    from app.aurea_core import product_distribution as pd

    held = await _latest(session, firm.id, inst.id)
    parts = []
    for key in PARTS:
        got = held.get(key)
        if got is None:
            parts.append({"part": key, "label": LABELS[key], "state": NOT_ASSESSED, "summary": None, "document": None, "counterparty": None,
                          "recorded_on": None, "recorded_by": None, "versions": 0})
            continue
        r, n = got
        parts.append({"part": key, "label": LABELS[key], "state": "recorded", "summary": r.summary, "document": r.document, "counterparty": r.counterparty,
                      "recorded_on": r.recorded_on.isoformat(), "recorded_by": r.recorded_by, "versions": n})
    recorded = sum(1 for p in parts if p["state"] == "recorded")
    tm = await pd.target_market(session, firm.id, inst.id)
    tier = await product_tiers.current_tier(session, firm_id=firm.id, instrument_id=inst.id)
    status = "no memo" if recorded == 0 else "memo complete" if recorded == len(PARTS) else "memo incomplete"
    return {"symbol": inst.symbol, "product": inst.name, "parts": parts, "recorded": recorded, "total": len(PARTS), "complete": recorded == len(PARTS),
            "status": status, "blocks_offer": False,
            # Read from the target market, where the conflict is recorded; none on file is not assessed, never "none".
            "conflict": tm.conflict.replace("_", " ") if tm else NOT_ASSESSED, "tier": tier["label"]}


async def prepare_part(session: AsyncSession, firm: Firm, *, symbol: str | None, part, summary: str | None, document: str | None,
                       counterparty: str | None = None) -> dict:
    """Everything recording would refuse, refused without writing."""
    inst = await _instrument(session, firm.id, symbol)
    key = _part(part)
    why, named, who = (summary or "").strip(), (document or "").strip(), (counterparty or "").strip()
    if len(why) < 10:
        raise ApprovalError("Say what the document shows for this part, in the person's words.")
    if len(named) < 5:
        raise ApprovalError("Say which document the part comes from.")
    if key == "counterparty" and len(who) < 2:
        raise ApprovalError("Name the AMC, insurer or manager that was reviewed.")
    if key != "counterparty" and who:
        raise ApprovalError("Only the counterparty review names a counterparty.")
    was = (await _latest(session, firm.id, inst.id)).get(key)
    return {"instrument": inst, "part": key, "label": LABELS[key], "summary": why, "document": named, "counterparty": who or None,
            "was": was[0] if was else None}


async def record_part(session: AsyncSession, firm: Firm, *, by: str, role: str, **terms) -> ProductApprovalPart:
    if str(role) not in {str(r) for r in decision_rights.PRODUCT_APPROVAL_RECORDERS}:
        raise ApprovalError("Only research, the portfolio team, operations or compliance record a part of a product's approval memo.")
    ready = await prepare_part(session, firm, **terms)
    row = ProductApprovalPart(firm_id=firm.id, instrument_id=ready["instrument"].id, part=ready["part"], summary=ready["summary"], document=ready["document"],
                              counterparty=ready["counterparty"], recorded_on=firm_time.today(firm), recorded_by=by, recorded_by_role=str(role))
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="product_approval_part_recorded", actor=by, content={
        "symbol": ready["instrument"].symbol, "part": row.part, "document": row.document, "counterparty": row.counterparty,
        "replaces": str(ready["was"].id) if ready["was"] else None})
    return row


__all__ = ["ApprovalError", "LABELS", "NOT_ASSESSED", "PARTS", "prepare_part", "reading", "record_part"]
