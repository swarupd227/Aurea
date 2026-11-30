"""What the firm has billed over a stated period, read from its invoices (B-504).

This replaces revenue worked from a hard-coded rate per client segment. The figure is the firm's advisory invoices
issued in the period, in the firm's currency, less the credit notes issued in it. With none on file it is None, never
zero: a firm that bills elsewhere has not billed nothing. A bill in another currency is counted and left out of the
sum. Performance fees debited from a PMS fee line are not invoices and are not in it. Nothing here writes."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.models.billing import Invoice
from app.models.tenant import Firm

_ISSUED = ("issued", "debited", "credited")


async def compute(session: AsyncSession, firm: Firm, frm: date, to: date) -> dict:
    base = (firm.base_currency or "INR").upper()
    every = (await session.execute(select(Invoice).where(Invoice.firm_id == firm.id))).scalars().all()
    rows = [i for i in every if (i.currency or base).upper() == base]
    # An invoice's day is the firm's: one issued late on a UTC evening may be the next day for it.
    dated = [i for i in every if i.status in _ISSUED and i.issued_at and frm <= firm_time.today(firm, i.issued_at) <= to]
    counted = [i for i in dated if (i.currency or base).upper() == base]
    by_household: dict[str, float] = {}
    unattributed = 0.0
    for i in counted:
        if i.household_id:
            by_household[str(i.household_id)] = by_household.get(str(i.household_id), 0.0) + float(i.amount)
        else:
            unattributed += float(i.amount)
    unpaid = sum(float(i.amount) for i in rows if i.kind == "invoice" and i.status == "issued"
                 and i.debit_status in ("insufficient_cash", "no_authority"))
    held = sum(float(i.amount) for i in rows if i.status == "held")
    return {
        "currency": base, "from": frm.isoformat(), "to": to.isoformat(),
        "billed": round(sum(float(i.amount) for i in counted), 2) if counted else None,
        "invoices": sum(1 for i in counted if i.kind == "invoice"),
        "credit_notes": sum(1 for i in counted if i.kind == "credit_note"),
        "other_currency": len(dated) - len(counted),
        # Open today, whenever they were raised. None where the firm has never raised a bill in its currency.
        "unpaid": round(unpaid, 2) if rows else None, "held": round(held, 2) if rows else None,
        "at_risk": round(unpaid + held, 2) if rows else None,
        "by_household": {k: round(v, 2) for k, v in by_household.items()}, "unattributed": round(unattributed, 2),
    }
