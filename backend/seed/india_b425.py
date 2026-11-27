"""B-425: what the Indian demonstration firm may still carry from the old onboarding default. It reports and writes
nothing.

Onboarding used to write a gain budget of 10,000 on a mandate whose intake gave none. A person may also have given that
figure, and the mandate does not say which, so none is changed or removed here: each is named for a person to check.
Called from `seed.india_demo_backfill`.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import markets
from app.models.graph import Mandate
from app.models.tenant import Firm

OLD_ONBOARDING_BUDGET = 10_000


def _is_old_default(value) -> bool:
    try:
        return float(value) == OLD_ONBOARDING_BUDGET
    except (TypeError, ValueError):
        return False


async def report(session: AsyncSession, firm: Firm) -> list[str]:
    """One line for each mandate on an Indian firm carrying a gain budget of exactly the old default."""
    if markets.code(firm.jurisdiction) != "IN":
        return []
    rows = (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id).order_by(Mandate.name))).scalars().all()
    say = markets.money_for(firm)
    return [f"{m.name} carries a gain budget of {say(OLD_ONBOARDING_BUDGET)}, the figure onboarding used to write when "
            "the intake gave none. Left as it is: check it against the intake."
            for m in rows if _is_old_default((m.constraints or {}).get("cgt_budget"))]
