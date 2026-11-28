"""The Mehtas' transition on the demonstration firm (B-436, the L200-3 India worked case: five exits over two years).

It adds to the L200-2 consolidation story and replaces nothing in it: the fourteen folios, the confirmed code changes and
the one sector fund already classified to exit stay as they were recorded. Four more of the invented folios get a later
classification, exit, from the adviser, and the exit load their invented scheme documents state, where none is on file.
Records are added through the consolidation workbench's own functions, so every check a person's record answers to
applies. A folio a person has since classified, or whose latest classification is not the demonstration's, is left alone.

No gain, load or schedule is typed in: the transition plan works them from the lots, the statement values and the gain
budgets on file. No plan is adopted here: an adviser does that in the demonstration.

Run from `seed.india_demo_backfill`, after the Mehtas. A planned day of its own that has come due, with no exit request
opened, is moved ahead again on a later run.
"""
from __future__ import annotations

from datetime import timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import consolidation, firm_time
from app.core.security import UserRole
from app.models.consolidation import ConsolidationDecision, ConsolidationItem
from app.models.graph import Household
from app.models.held_away import HeldAwayHolding
from app.models.tenant import Firm
from seed import india_mehta

log = structlog.get_logger(__name__)

BY = "seed: India Mehta transition (demonstration)"
SOURCE = "Demonstration record, invented for the demonstration firm"
EXIT_IN, EXIT_MOVE_WITHIN = 24, 7
# (folio, reason about the product, why, exit load rate, days it is charged under)
EXITS = (
    ("Folio MEH-401/33", "cost", "A regular-plan large cap fund that costs more than the index exposure the model holds", 0.01, 365),
    ("Folio MEH-501/04", "unsuitable", "A mid cap fund the family's approved model has no line for", 0.01, 365),
    ("Folio MEH-502/81", "unsuitable", "A hybrid fund that fits no line of the approved model", 0.01, 365),
    ("Folio MEH-403/45", "cost", "A regular-plan debt fund that costs more than the exposure the model holds", 0.0, None),
)


async def _decisions(s: AsyncSession, firm: Firm, household: Household) -> dict[str, list[ConsolidationDecision]]:
    out: dict[str, list] = {}
    for d in (await s.execute(select(ConsolidationDecision).where(
            ConsolidationDecision.firm_id == firm.id, ConsolidationDecision.household_id == household.id)
            .order_by(ConsolidationDecision.seq, ConsolidationDecision.created_at))).scalars().all():
        out.setdefault(d.holding_key, []).append(d)
    return out


async def _redate(s: AsyncSession, firm: Firm, household: Household) -> int:
    today = firm_time.today(firm)
    tracked = {k for i in (await s.execute(select(ConsolidationItem).where(
        ConsolidationItem.firm_id == firm.id, ConsolidationItem.kind == "exit"))).scalars().all() for k in i.holding_keys}
    moved = 0
    for key, rows in (await _decisions(s, firm, household)).items():
        last = rows[-1]
        if last.decided_by == BY and last.decision == "exit" and key not in tracked and last.planned_on <= today + timedelta(days=EXIT_MOVE_WITHIN):
            last.planned_on = today + timedelta(days=EXIT_IN)
            moved += 1
    await s.flush()
    return moved


async def add(s: AsyncSession, firm: Firm, report: list[str] | None = None) -> int:
    """How many records were added or re-dated. A folio that is refused is appended to `report` and undone alone."""
    if not consolidation.applies(firm) or not (firm.settings or {}).get("demonstration"):
        return 0
    home = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == india_mehta.HOME))).scalars().first()
    if home is None:
        return 0
    added = await _redate(s, firm, home)
    today = firm_time.today(firm)
    for folio, product, why, rate, days in EXITS:
        lines = (await s.execute(select(HeldAwayHolding).where(
            HeldAwayHolding.firm_id == firm.id, HeldAwayHolding.household_id == home.id, HeldAwayHolding.account_label == folio,
            HeldAwayHolding.status == "current"))).scalars().all()
        # Only a folio that still stands as the demonstration wrote it: one line, last classified keep and re-map by it.
        if len(lines) != 1:
            continue
        line = lines[0]
        history = (await _decisions(s, firm, home)).get(consolidation.holding_key(line)) or []
        if not history or history[-1].decided_by != india_mehta.BY or history[-1].decision != "keep_remap":
            continue
        try:
            async with s.begin_nested():
                view = await consolidation.for_household(s, home.id, firm_id=firm.id)
                row = next(h for h in view["holdings"] if h["line_id"] == str(line.id))
                if (row["facts"] or {}).get("exit_load_rate") is None:
                    await consolidation.record_facts(
                        s, firm, UserRole.OPERATIONS, by=BY, line_id=line.id, exit_load_rate=rate, exit_load_days=days,
                        document=f"Scheme document for {folio}, exit load clause ({SOURCE})")
                    added += 1
                await consolidation.record_classification(
                    s, firm, UserRole.ADVISER, by=BY, line_ids=[line.id], decision="exit", product_reason=product,
                    reason=f"{why} ({SOURCE})", planned_on=today + timedelta(days=EXIT_IN))
                added += 1
        except consolidation.ConsolidationError as exc:
            if report is not None:
                report.append(f"The Mehtas' exit from {folio}: skipped, {exc}")
            log.warning("india_transition_skipped", folio=folio, why=str(exc)[:500])
    return added
