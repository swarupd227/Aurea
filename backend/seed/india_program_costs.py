"""Cost documents for the demonstration firm's program comparison (B-441), including the family bank's PMS proposal the
Mehtas' selection declines (the L200-3 India worked case).

Every figure here is INVENTED for the demonstration firm and says so on its record. None is a market, industry or
indicative figure. Each is recorded through `program_costs.record_quote`, so it answers to every check a person's
record answers to. They are added only to a demonstration firm that has no cost document on file at all, whoever
recorded it. Nothing is recorded for a SIF or an AIF, so those columns read "not assessed". The schemes' expense ratios
are the ones `seed/india_batch_c.py` records.

The Mehtas' selection keeps its comparison on a stated demonstration mix (`MIX`) of two schemes that have both plans'
ratios on file, because the demonstration models hold ETFs with no expense ratio on file. It is not the family's
allocation.

Run from `seed.india_demo` when the firm is built and from `seed.india_demo_backfill`, before `seed.india_programs`.
"""
from __future__ import annotations

from datetime import timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, program_costs
from app.models.graph import Household
from app.models.portfolio import Instrument
from app.models.program_quote import ProgramQuote

log = structlog.get_logger(__name__)

BY = "seed: india program costs (demonstration)"
SOURCE = "Demonstration record, invented for the demonstration firm"
HOME = "The Mehta Family"
BANK = "The family bank (invented)"
BANK_PRODUCT = "The family bank's portfolio management proposal (invented)"
MIX = [{"symbol": "UTI-NIFTY50-DIRECT", "weight": 0.6}, {"symbol": "PPFAS-FLEXI-DIRECT", "weight": 0.4}]


async def mix_on_file(s: AsyncSession, firm) -> list[dict] | None:
    """The demonstration mix, where both of its schemes are on this firm's file."""
    held = set((await s.execute(select(Instrument.symbol).where(Instrument.firm_id == firm.id))).scalars().all())
    return MIX if {line["symbol"] for line in MIX} <= held else None


async def add(s: AsyncSession, firm, report: list[str] | None = None) -> int:
    """How many cost documents were added. A refusal is appended to `report` and undone alone."""
    if (firm.jurisdiction or "").upper() != "IN" or not (firm.settings or {}).get("demonstration"):
        return 0
    if (await s.execute(select(ProgramQuote.id).where(ProgramQuote.firm_id == firm.id).limit(1))).first():
        return 0
    day = firm_time.today(firm) - timedelta(days=30)
    quotes = [
        dict(program="ria_direct", provider="Demonstration platform for direct plans (invented)", custody_amount=0,
             other_amount=1_180, other_label="Demat annual maintenance",
             document=f"Platform price sheet: no custody charge, a yearly demat charge ({SOURCE})"),
        dict(program="mf_model", plan="regular", provider="Demonstration distributor platform (invented)", custody_amount=0,
             other_amount=0, document=f"Distributor's platform terms: no custody or platform charge ({SOURCE})"),
    ]
    home = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == HOME))).scalars().first()
    if home is not None and home.left_on is None:
        quotes.append(dict(
            program="pms", household_id=home.id, provider=BANK, product=BANK_PRODUCT, fixed_pct=1.8, custody_pct=0.12,
            other_amount=15_000, other_label="Fund accounting and audit", performance_pct=12, hurdle_pct=9, high_water_mark=True,
            exit_terms=f"2% if closed in the first year, 1% in the second ({SOURCE})", advice_fee_applies=True, pays_third_party=False,
            document=f"The bank's portfolio management proposal, handed to the family ({SOURCE})"))
    added = 0
    for terms in quotes:
        try:
            async with s.begin_nested():
                await program_costs.record_quote(s, firm.id, recorded_by=BY, role="adviser", as_of=day, **terms)
        except program_costs.CostError as exc:
            if report is not None:
                report.append(f"The {terms['program']} cost document: skipped, {exc}")
            log.warning("india_program_cost_skipped", program=terms["program"], why=str(exc)[:500])
            continue
        added += 1
    return added
