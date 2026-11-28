"""The Indian demonstration firm's first named vintage of its planning assumptions (B-428).

Every component, multiple and cross-check here is INVENTED for the demonstration firm and says so in its source. None
is researched, published or any institution's, and none is a default anywhere else. The components are made to land on
the equity and fixed income returns already in use, so no household's projection moves: the balancing figure of each
build-up (the valuation change, the yield to maturity) is worked from the return in force. Healthcare inflation and
gold are left unrecorded, because they need a source from research, and read "platform, not Indian".

It is recorded by the research persona through `assumptions.record`, so every check a person's version answers to
applies, and only where the firm has recorded no assumption of its own: a version or a capital market figure on file is
a person's and stays as it is.

Run from `seed.india_demo` when the firm is built and from `seed.india_demo_backfill` on a firm built before.
"""
from __future__ import annotations

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import assumptions, firm_time
from app.models.enums import UserRole
from app.models.identity import User

log = structlog.get_logger(__name__)

VINTAGE = "2026.4"
SOURCE = "Demonstration figure, invented for the demonstration firm; not researched or published"
BALANCING = "Demonstration figure, invented so the build-up lands on the return already in use; not researched or published"
CHECK_SOURCE = "Demonstration cross-check, invented; not any institution's published assumption"
METHODOLOGY = ("Demonstration methodology note, invented for the demonstration firm. Equity: nominal GDP growth captured by "
               "listed earnings, plus dividend yield, plus the yearly valuation change. Debt: portfolio yield to maturity, "
               "less expenses, less expected credit losses. The components are invented to land on the returns already in "
               "use, so no projection moves. Healthcare inflation and gold have no recorded source.")
REASON = "Demonstration record: the demonstration firm's first named vintage of its planning assumptions"


async def add(s: AsyncSession, firm, report: list[str] | None = None) -> int:
    """How many versions were added: one, or none. A refusal is appended to `report` and undone alone."""
    if (firm.jurisdiction or "").upper() != "IN" or not (firm.settings or {}).get("demonstration"):
        return 0
    if await assumptions.latest(s, firm.id) is not None or (firm.settings or {}).get("cmas"):
        return 0
    research = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == UserRole.RESEARCH_CIO,
                                                   User.is_active.is_(True)).order_by(User.email).limit(1))).scalars().first()
    if research is None:
        return 0
    now = assumptions.figures_now(firm, None)
    today = firm_time.today(firm).isoformat()
    growth, dividend, expenses, losses = 0.12, 0.02, 0.005, 0.003

    def part(component: str, value: float, source: str = SOURCE) -> dict:
        return {"component": component, "value": round(value, 6), "source": source, "as_of": today}

    components = [
        part("equity.gdp_growth", growth), part("equity.dividend_yield", dividend),
        part("equity.valuation_change", now["return.equity"]["value"] - growth - dividend, BALANCING),
        part("equity.starting_multiple", 20.0),
        part("fixed_income.yield_to_maturity", now["return.fixed_income"]["value"] + expenses + losses, BALANCING),
        part("fixed_income.expenses", expenses), part("fixed_income.credit_losses", losses),
    ]
    checks = [{"figure": figure, "value": value, "source": CHECK_SOURCE, "as_of": today}
              for figure, value in (("return.equity", 0.095), ("return.fixed_income", 0.065), ("inflation.cpi", 0.05))]
    try:
        async with s.begin_nested():
            await assumptions.record(s, firm, research, changes=None, reason=REASON, components=components,
                                     vintage=VINTAGE, vintage_on=today, methodology=METHODOLOGY, cross_checks=checks)
    except assumptions.AssumptionError as exc:
        if report is not None:
            report.append(f"The planning assumption vintage: skipped, {exc}")
        log.warning("india_cma_skipped", why=str(exc)[:500])
        return 0
    return 1
