"""India demonstration records for the asset mix (B-427), for `seed.india_demo` and `seed.india_demo_backfill`.

Three things, each only where nothing is on file, so nothing a person recorded is added to or replaced:

  - a physical gold holding for the Mehtas, invented for the demonstration firm (the owner's decision of 28 November
    2026: the L200-3 case is added to the existing Mehta story);
  - the class of the demonstration firm's gold ETF, which its name states, so that a commodity reads as gold;
  - the class of the Mehtas' invented holdings (invented funds, so what they hold is invented too), on the lines the
    demonstration seed itself recorded. The balanced advantage fund and the infrastructure sector fund are left
    unclassified: no split is invented for a hybrid.

Nothing about a real scheme is recorded beyond what its name states.
"""
from __future__ import annotations

from datetime import timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import asset_mix, balance_sheet, consolidation, firm_time
from app.models.asset_mix import AssetClassRecord
from app.models.balance_sheet import BalanceItem
from app.models.enums import UserRole
from app.models.graph import Household
from app.models.held_away import HeldAwayHolding
from app.models.portfolio import Instrument
from app.models.tenant import Firm
from seed import india_mehta

log = structlog.get_logger(__name__)

BY = "seed: India asset mix (demonstration)"
SOURCE = "Demonstration record, invented for the demonstration firm"
GOLD_NAME = "Family gold jewellery and coins (demonstration)"
GOLD_AMOUNT = 1_500_000
GOLD_SYMBOL = "GOLDBEES.NS"
GOLD_DOCUMENT = ("Demonstration record: gold, as the instrument's name (Nippon India Gold ETF) states it. "
                 "The scheme's own documents have not been read")
# The invented holding's name -> (class, subclass) as its invented statement is taken to say.
LINES = {
    "Sahyadri Large Cap Fund - Regular - Growth (invented)": ("equity", "large"),
    "Sahyadri Short Duration Fund - Regular - Growth (invented)": ("debt", "short_duration"),
    "Sahyadri Liquid Plus Fund - Regular - Growth (invented)": ("debt", "liquid"),
    "Coromandel Midcap Fund - Regular - Growth (invented)": ("equity", "mid"),
    india_mehta.LIQUID[2]: ("debt", "liquid"),
}


async def add(s: AsyncSession, firm: Firm, report: list[str] | None = None) -> int:
    """How many records were added. A refusal is appended to `report` and undone alone."""
    if not (firm.settings or {}).get("demonstration") or not consolidation.applies(firm):
        return 0
    today = firm_time.today(firm)
    added = 0

    async def attempt(part: str, step) -> None:
        nonlocal added
        try:
            async with s.begin_nested():
                await step()
            added += 1
        except (asset_mix.AssetMixError, balance_sheet.BalanceSheetError) as exc:
            if report is not None:
                report.append(f"{part}: skipped, {exc}")
            log.warning("india_asset_mix_skipped", part=part, why=str(exc)[:500])

    gold = (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.symbol == GOLD_SYMBOL))).scalars().first()
    if gold is not None and not (await s.execute(select(AssetClassRecord.id).where(
            AssetClassRecord.firm_id == firm.id, AssetClassRecord.instrument_id == gold.id).limit(1))).first():
        await attempt("The gold ETF's class", lambda: asset_mix.record_class(
            s, firm, UserRole.RESEARCH_CIO, by=BY, symbol=GOLD_SYMBOL, asset_class="gold", document=GOLD_DOCUMENT, as_of=today))

    home = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == india_mehta.HOME))).scalars().first()
    if home is None:
        return added
    # Once only: a gold item of anyone's, current or ended, is enough to leave the household's gold alone.
    if not (await s.execute(select(BalanceItem.id).where(BalanceItem.household_id == home.id, BalanceItem.kind == "gold").limit(1))).first():
        await attempt("The Mehtas' gold", lambda: balance_sheet.record_item(
            s, home.id, firm_id=firm.id, by=BY, kind="gold", name=GOLD_NAME, amount=GOLD_AMOUNT,
            as_of=today - timedelta(days=india_mehta.DAY0), source_document=f"Valuer's statement ({SOURCE})"))

    lines = (await s.execute(select(HeldAwayHolding).where(
        HeldAwayHolding.firm_id == firm.id, HeldAwayHolding.household_id == home.id, HeldAwayHolding.status == "current",
        HeldAwayHolding.recorded_by == india_mehta.BY, HeldAwayHolding.instrument_name.in_(list(LINES)))
        .order_by(HeldAwayHolding.institution, HeldAwayHolding.account_label))).scalars().all()
    on_file = (await asset_mix.standing(s, firm_id=firm.id))[1]
    for line in lines:
        if (home.id, consolidation.holding_key(line)) in on_file:
            continue
        cls, sub = LINES[line.instrument_name]
        await attempt(f"The class of {line.instrument_name}", lambda line=line, cls=cls, sub=sub: asset_mix.record_class(
            s, firm, UserRole.ADVISER, by=BY, holding_id=line.id, asset_class=cls, sub_class=sub,
            document=f"Fund factsheet ({SOURCE})", as_of=line.value_on))
    return added
