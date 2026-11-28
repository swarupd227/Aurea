"""The Mehtas' program selection on the demonstration firm (B-440, the L200-3 India worked case).

Every line is invented for the demonstration firm and says so. It is recorded through `program_selection.record`, so
every check a person's record answers to applies. It is added only where the household has no selection on file,
whoever recorded it, so nothing a person recorded is added to or replaced. No cost figure is typed into the file: the
version keeps the comparison `program_costs` works from what is on file that day (B-441), on the demonstration mix of
`seed/india_program_costs.py` where its schemes are on file.

Run from `seed.india_demo` when the firm is built and from `seed.india_demo_backfill` on a firm built before.
"""
from __future__ import annotations

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import program_selection
from app.models.enums import UserRole
from app.models.graph import Household
from app.models.identity import User
from app.models.program_selection import ProgramSelection

log = structlog.get_logger(__name__)

BY = "seed: india program selection (demonstration)"
SOURCE = "Demonstration record, invented for the demonstration firm"
HOME = "The Mehta Family"
BANK_PMS = "The family bank's portfolio management proposal (invented)"
# (program, status, reason, product, derivative statement)
LINES = (
    ("mf_model", "chosen", "Model portfolios of direct plans under the advisory agreement for the core of the family's money", None, None),
    ("ria_direct", "declined", "No case for holding direct securities is on file; the core is held through funds", None, None),
    ("sif", "shortlisted", "A hedged sleeve to be looked at once the core is funded", None,
     "A SIF strategy uses derivatives, including short positions. It is not a yield product and is shortlisted only as a hedged sleeve"),
    ("pms", "deferred", "No strategy conviction worth the added fee layer at the family's current size", None, None),
    ("pms", "declined", "The pitch adds a fee layer without a strategy the family asked for", BANK_PMS, None),
    ("aif_1_2", "declined", "No private-asset allocation in the plan, and no money set aside to meet capital calls", None, None),
    ("aif_3", "declined", "No long-short mandate is wanted, and the pooled structure is not needed for the goals on file", None, None),
)


async def add(s: AsyncSession, firm, report: list[str] | None = None) -> int:
    """How many selections were added: one for the Mehtas, or none. A refusal is appended to `report` and undone alone."""
    if not program_selection.applies(firm):
        return 0
    home = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == HOME))).scalars().first()
    if home is None:
        return 0
    if (await s.execute(select(ProgramSelection.id).where(ProgramSelection.firm_id == firm.id,
                                                          ProgramSelection.household_id == home.id).limit(1))).first():
        return 0
    adviser = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == UserRole.ADVISER, User.is_active.is_(True))
                               .order_by(User.email).limit(1))).scalars().first()
    if adviser is None:
        return 0
    lines = [{"program": p, "status": st, "reason": f"{why}. {SOURCE}.", "product": product,
              "derivative_statement": f"{statement}. {SOURCE}." if statement else None} for p, st, why, product, statement in LINES]
    from seed import india_program_costs

    mix = await india_program_costs.mix_on_file(s, firm)
    try:
        async with s.begin_nested():
            await program_selection.record(s, firm.id, recorded_by=BY, role="adviser", household_id=home.id, programs=lines, cost_lines=mix,
                                           document=f"Program selection meeting note, signed by both ({SOURCE})")
    except program_selection.ProgramError as exc:
        if report is not None:
            report.append(f"The Mehtas' program selection: skipped, {exc}")
        log.warning("india_programs_skipped", why=str(exc)[:500])
        return 0
    return 1
