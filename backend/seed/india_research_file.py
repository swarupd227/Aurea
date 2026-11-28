"""India demonstration research file (B-446), for `seed.india_demo_backfill`.

The demonstration funds are real schemes, so nothing is said about them that nobody read. What is written says it is a
demonstration record: one segment choice (large cap, passive) and two theses, whose evidence states that **no report
has been read** - no SPIVA or other finding, return or figure is seeded. Their triggers are the two that carry no
figure (manager change, style drift), which fire only on facts a person later records from documents, so no watch item
is seeded and none is raised here. The days to decide a trigger and the review date are demonstration values.

A segment with any choice on file, and a scheme with any thesis, is left as it is.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, research_file, scheme_facts
from app.core.security import UserRole
from app.models.tenant import Firm

BY = "seed: India research file (demonstration)"
MARK = "Demonstration record"
SOURCE = "Demonstration note, not a published report"
FINDING = ("Demonstration record: no scorecard, study or factsheet has been read for this choice. A real record names the "
           "report, its date and its finding.")
CLOCK_DAYS = 14
REVIEW_IN_DAYS = 90
TRIGGERS = "manager change; style drift"
CHOICE = {"segment": "large", "choice": "passive",
          "reason": "Demonstration record: shows how a segment's active or passive choice is filed. Not a research decision."}
THESES = (
    {"symbol": "UTI-NIFTY50-DIRECT", "segment": "large", "role_in_portfolios": "core", "choice": "passive",
     "why": "Demonstration record: an index fund held as the large-cap core, to show a one-page thesis. Not a research decision.",
     "would_end": "Demonstration record: research states here what would end the case.",
     "evidence": []},
    {"symbol": "PPFAS-FLEXI-DIRECT", "segment": "flexi_or_multi", "role_in_portfolios": "satellite", "choice": "active",
     "why": "Demonstration record: an actively managed satellite, to show a one-page thesis and its triggers. Not a research decision.",
     "would_end": "Demonstration record: research states here what would end the case.",
     "evidence": [{"source": SOURCE, "finding": FINDING}]},
)


async def add(s: AsyncSession, firm: Firm) -> int:
    if not (firm.settings or {}).get("demonstration") or not research_file.applies(firm):
        return 0
    here = {i.symbol for i in await scheme_facts.schemes(s, firm_id=firm.id)}
    today = firm_time.today(firm)
    evidence = [{"source": SOURCE, "as_of": today.isoformat(), "finding": FINDING}]
    added = 0
    if CHOICE["segment"] not in await research_file.standing_choices(s, firm_id=firm.id):
        await research_file.record_choice(s, firm, UserRole.RESEARCH_CIO, by=BY, evidence=evidence, **CHOICE)
        added += 1
    standing = await research_file.standing_choices(s, firm_id=firm.id)
    filed = {t.instrument_id for t in await research_file.thesis_history(s, firm_id=firm.id)}
    for spec in THESES:
        if spec["symbol"] not in here:
            continue
        inst = await research_file.find_scheme(s, firm_id=firm.id, ref=spec["symbol"])
        if inst.id in filed:
            continue
        own = [{**e, "as_of": today.isoformat()} for e in spec["evidence"]]
        on_segment = standing.get(spec["segment"])
        if not own and (on_segment is None or on_segment.choice != spec["choice"]):
            own = evidence      # a person recorded the segment differently: the thesis carries its own demonstration note
        await research_file.record_thesis(
            s, firm, UserRole.RESEARCH_CIO, by=BY, **{**spec, "evidence": own}, triggers=TRIGGERS, clock_days=CLOCK_DAYS,
            review_due=today + timedelta(days=REVIEW_IN_DAYS), document=f"{MARK}: research file")
        added += 1
    return added
