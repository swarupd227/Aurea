"""The L200-3 Mehta construction case on the demonstration firm (B-449): what its five steps still lacked, added to the
existing story and replacing none of it (the owner's decision of 28 November 2026). The questions that walk the case are
in `docs/India_L200-3_mehta_case.md`.

The policy, the program selection, the folios, the first two model versions and the first two theses are written by their
own steps. This adds three things, and names only schemes and instruments the demonstration firm already holds:

  - a third demonstration model, Core Debt, as a committee-approved version (research proposes it, the portfolio manager
    approves it). No mandate follows it, so no mandate, order or coverage figure moves. Added only while the firm's
    models are exactly the two the demonstration writes;
  - a thesis for the corporate bond scheme, so each of the three core schemes has one. Added only where it has none;
  - a shelf approval with a next review date for those three schemes, only where the shelf holds no decision.

Every record says it is a demonstration record, that nothing about the scheme was read and that it is not a research
decision. No gain budget, gain, exit load, schedule, expense ratio or scheme fact is written here: the case's figures are
worked from what is on file, and where they differ from the document's, the demonstration says so. No international,
gold, mid cap, small cap, short duration or target maturity scheme is added.

Each part goes through the module a person's entry goes through, in its own savepoint; a refusal is reported and undoes
that part alone. It rests on nothing `seed/india_transition.py` writes.

Run from `seed.india_demo_backfill`, after the models and the research file.
"""
from __future__ import annotations

from datetime import timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, markets, model_governance, platform_admin, research_file, scheme_facts, shelf
from app.models.assumptions import AssumptionSetVersion
from app.models.enums import UserRole
from app.models.identity import User
from app.models.portfolio import ModelPortfolio
from app.models.tenant import Firm
from seed.india_cma import VINTAGE
from seed.india_demo import MODELS

log = structlog.get_logger(__name__)

BY = "seed: India construction case (demonstration)"
SOURCE = "Demonstration record, invented for the demonstration firm"
MODEL = "Core Debt"
MODEL_DESCRIPTION = "Demonstration debt model: the third of the worked case's three models."
MODEL_BAND = 0.05
LABEL = "v2026.4"
LINES = (("GILT5YBEES.NS", 0.5), ("HDFC-CORPBOND-DIRECT", 0.5))
PACK = (f"{SOURCE}: puts forward a debt model on two instruments the firm already holds, as its first committee-approved "
        "version. The weights are invented. It is not research, no mandate follows it and it recommends nothing.")
PACK_DOCUMENT = "Demonstration proposal pack for the debt model, invented"
MINUTES = "Demonstration committee minutes for the debt model, invented"
REVIEW_IN_DAYS = 90
DEBT_SCHEME = "HDFC-CORPBOND-DIRECT"
NOTE = "Demonstration note, not a published report"
THESIS = {
    "symbol": DEBT_SCHEME, "segment": "corporate_bond", "role_in_portfolios": "core", "choice": "active",
    "why": "Demonstration record: a corporate bond scheme held as core debt, to show a one-page thesis. Not a research decision.",
    "would_end": "Demonstration record: research states here what would end the case.",
}
FINDING = ("Demonstration record: no scorecard, study or factsheet has been read for this choice. A real record names the "
           "report, its date and its finding.")
TRIGGERS = "manager change; style drift"
CLOCK_DAYS = 14
CORE_SCHEMES = ("UTI-NIFTY50-DIRECT", "PPFAS-FLEXI-DIRECT", DEBT_SCHEME)
APPROVAL = ("Demonstration record: shows how a core scheme's approval and its next review date are filed. Not a research "
            "decision.")
APPROVAL_DOCUMENT = "Demonstration due-diligence note, invented; no document of the scheme has been read"


async def _user(s: AsyncSession, firm: Firm, role: UserRole) -> User | None:
    return (await s.execute(select(User).where(User.firm_id == firm.id, User.role == role, User.is_active.is_(True))
                            .order_by(User.email).limit(1))).scalars().first()


async def add(s: AsyncSession, firm: Firm, report: list[str] | None = None) -> int:
    """How many records were added. A refusal is appended to `report` and undone alone."""
    if markets.code(firm.jurisdiction) != "IN" or not (firm.settings or {}).get("demonstration"):
        return 0
    research = await _user(s, firm, UserRole.RESEARCH_CIO)
    if research is None:
        return 0
    manager = await _user(s, firm, UserRole.PORTFOLIO_TEAM)
    today = firm_time.today(firm)
    added = 0

    async def attempt(part: str, step) -> None:
        nonlocal added
        try:
            async with s.begin_nested():
                await step()
            added += 1
        except (model_governance.ModelError, platform_admin.AdminError, research_file.ResearchError, shelf.ShelfError) as exc:
            if report is not None:
                report.append(f"{part}: skipped, {exc}")
            log.warning("india_construction_skipped", part=part, why=str(exc)[:500])

    # The third model.
    names = set((await s.execute(select(ModelPortfolio.name).where(ModelPortfolio.firm_id == firm.id))).scalars().all())
    if manager is not None and names == {name for name, _, _ in MODELS.values()}:
        named = (await s.execute(select(AssumptionSetVersion.vintage).where(
            AssumptionSetVersion.firm_id == firm.id, AssumptionSetVersion.vintage == VINTAGE))).scalars().first()

        async def third_model() -> None:
            await platform_admin.save_model_portfolio(s, firm, research, name=MODEL, description=MODEL_DESCRIPTION,
                                                      drift_band=MODEL_BAND)
            await model_governance.propose(
                s, firm, research, model=MODEL, lines=[{"symbol": symbol, "target_weight": weight} for symbol, weight in LINES],
                pack=PACK, pack_document=PACK_DOCUMENT, label=LABEL, vintage=named, demonstration=True)
            await model_governance.decide(s, firm, manager, model=MODEL, decision="approve", minutes_document=MINUTES)

        await attempt(f"The {MODEL} model", third_model)
    elif MODEL not in names and report is not None:
        report.append(f"The {MODEL} model: skipped, the firm's models are not the two the demonstration writes, or nobody "
                      "can approve it.")

    here = {i.symbol: i for i in await scheme_facts.schemes(s, firm_id=firm.id)}

    # The debt thesis.
    debt = here.get(DEBT_SCHEME)
    if debt is not None and not await research_file.thesis_history(s, firm_id=firm.id, instrument_id=debt.id):
        await attempt(f"The thesis for {DEBT_SCHEME}", lambda: research_file.record_thesis(
            s, firm, UserRole.RESEARCH_CIO, by=BY, **THESIS, evidence=[{"source": NOTE, "as_of": today.isoformat(), "finding": FINDING}],
            triggers=TRIGGERS, clock_days=CLOCK_DAYS, review_due=today + timedelta(days=REVIEW_IN_DAYS),
            document="Demonstration record: research file"))

    # The core schemes on the shelf.
    decided = await shelf.decisions(s, firm.id)
    for symbol in CORE_SCHEMES:
        inst = here.get(symbol)
        if inst is None or inst.id in decided:
            continue
        await attempt(f"The shelf decision on {symbol}", lambda symbol=symbol: shelf.record_decision(
            s, firm.id, by=BY, role=UserRole.RESEARCH_CIO.value, symbol=symbol, status="approved", rationale=APPROVAL,
            document=APPROVAL_DOCUMENT, reviewed_on=today, next_review_on=today + timedelta(days=REVIEW_IN_DAYS)))
    await s.flush()
    return added
