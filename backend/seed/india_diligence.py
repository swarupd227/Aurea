"""India demonstration manager diligence and illiquidity budget (B-447), for `seed.india_demo` and
`seed.india_demo_backfill`.

Only the demonstration firm's own invented products are written about, those already in its data: the family bank's
portfolio management proposal (`india_program_costs`) and the fund Karthik Iyer committed to (`india_agreements`). Every
figure is INVENTED for the demonstration firm and its document says so. **No return, dispersion figure, benchmark or tax
statement is seeded**: those read "not on file", and the bank's dispersion reads "not provided" with the demonstration
day it was asked for. Each is recorded through the module a person's record goes through.

A product with anything on file, and a household with any budget, is left as it is, whoever recorded it.
"""
from __future__ import annotations

from datetime import timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, illiquidity, manager_diligence
from app.models.enums import UserRole
from app.models.graph import Household
from app.models.india_agreements import AifCommitment
from app.models.tenant import Firm
from seed import india_agreements, india_program_costs

log = structlog.get_logger(__name__)

BY = "seed: india manager diligence (demonstration)"
SOURCE = "Demonstration record, invented for the demonstration firm"
FUND_MANAGER = "Manager of the Malabar demonstration fund (invented)"
BUDGET = 20_000_000


def _bank_terms(today) -> dict:
    return dict(kind="pms", manager=india_program_costs.BANK, product=india_program_costs.BANK_PRODUCT,
                document=f"The bank's portfolio management proposal, handed to the family ({SOURCE})", as_of=today - timedelta(days=30),
                management_fee_pct=1.8, performance_fee_pct=12, hurdle_pct=9, high_water_mark=True, exit_load_pct="2, 1")


def _fund_terms(commitment: AifCommitment) -> dict:
    return dict(kind="aif", manager=FUND_MANAGER, product=commitment.fund_name, category=commitment.category,
                document=f"Private placement memorandum, filed ({SOURCE})", as_of=commitment.committed_on,
                minimum_amount=10_000_000, structure="close_ended", commitment_period_months=36, drawdown_notice_days=15,
                drawdown_terms="Demonstration record: calls on written notice; the memorandum's default charge would be copied here",
                gate_terms="Demonstration record: close ended, no redemption before the end of the tenure",
                valuation_frequency="half_yearly", valuer="A demonstration valuer (invented), separate from the manager",
                valuation_terms="Demonstration record: the memorandum's valuation method would be copied here",
                tenure_months=84, extension_months=24)


async def add(s: AsyncSession, firm: Firm, report: list[str] | None = None) -> int:
    """How many records were added. A refusal is appended to `report` and undone alone."""
    if not (firm.settings or {}).get("demonstration") or not manager_diligence.applies(firm):
        return 0
    today = firm_time.today(firm)
    book = await manager_diligence.standing(s, firm_id=firm.id)
    added = 0

    async def part(label: str, write) -> int:
        try:
            async with s.begin_nested():
                await write()
        except (manager_diligence.DiligenceError, illiquidity.IlliquidityError) as exc:
            if report is not None:
                report.append(f"{label}: skipped, {exc}")
            log.warning("india_diligence_skipped", part=label, why=str(exc)[:500])
            return 0
        return 1

    mehtas = (await s.execute(select(Household).where(Household.firm_id == firm.id,
                                                      Household.name == india_program_costs.HOME))).scalars().first()
    bank = (manager_diligence.key_of(india_program_costs.BANK), manager_diligence.key_of(india_program_costs.BANK_PRODUCT))
    if mehtas is not None:
        standing = book.get(("pms", *bank))
        if standing is None or not standing.records:
            added += await part("The family bank's proposal, its terms", lambda: manager_diligence.record_terms(
                s, firm, UserRole.RESEARCH_CIO, by=BY, **_bank_terms(today)))
        if standing is None or not standing.returns:
            added += await part("The family bank's proposal, dispersion asked for", lambda: manager_diligence.record_returns(
                s, firm, UserRole.RESEARCH_CIO, by=BY, kind="pms", manager=india_program_costs.BANK,
                product=india_program_costs.BANK_PRODUCT, document=f"File note of the request to the bank ({SOURCE})",
                document_date=today - timedelta(days=21), dispersion_asked_on=today - timedelta(days=21)))
    commitment = (await s.execute(select(AifCommitment).where(
        AifCommitment.firm_id == firm.id, AifCommitment.fund_name == india_agreements.AIF_FUND)
        .order_by(AifCommitment.committed_on).limit(1))).scalars().first()
    if commitment is None:
        return added
    if not any(p.kind == "aif" and p.key[2] == manager_diligence.key_of(commitment.fund_name) for p in book.values()):
        added += await part("The demonstration fund's memorandum", lambda: manager_diligence.record_terms(
            s, firm, UserRole.RESEARCH_CIO, by=BY, **_fund_terms(commitment)))
    home = await s.get(Household, commitment.household_id)
    if home is not None and home.left_on is None and not await illiquidity.budgets(s, firm.id, home.id):
        added += await part(f"{home.name}'s illiquidity budget", lambda: illiquidity.record_budget(
            s, firm, UserRole.ADVISER, by=BY, household_id=home.id, amount=BUDGET, accepted_on=commitment.committed_on,
            document=f"Liquidity note signed by the client, filed ({SOURCE})",
            note="Demonstration record: an invented budget, not a suggested one"))
    return added
