"""Demonstration entries for the advertisement library (B-565). Every one is INVENTED and says so.

A disclosure block in two versions, the demonstration approved invitation recorded as live, an old web page still carrying the earlier
block with no approval, and a period of 180 days the demonstration firm states as its own. Recorded through the module, so each carries
its ledger entry and tasks. Written only where the library is empty, so nothing a person recorded is added to or changed; no period is
set where an approval is already old enough for it to expire. Safe to run twice.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.aurea_core import ad_approval, ad_library, firm_time, markets
from app.core.security import UserRole

BY = "seed"
FILED = "Invented demonstration document"
BLOCK = "Market risk warning"
EARLIER = "Investments carry market risk. Read the papers with care. (Demonstration wording, earlier.)"
CURRENT = "Investments in the securities market are subject to market risks."
PERIOD = 180


async def add(s, firm) -> int:
    """How many records were written."""
    if markets.code(firm.jurisdiction) != "IN" or not ad_approval.applies(firm):
        return 0
    lib = await ad_library.load(s, firm)
    if lib.events or lib.blocks or lib.places:
        return 0
    today = firm_time.today(firm)
    c = UserRole.COMPLIANCE
    await ad_library.record_block(s, firm, c, by=BY, name=BLOCK, text=EARLIER, document=FILED)
    await ad_library.record_block(s, firm, c, by=BY, name=BLOCK, text=CURRENT, document=FILED, reason="Demonstration: the firm's wording was revised.")
    n = 2
    if all((today - firm_time.today(firm, d.created_at)).days < PERIOD - ad_library.DUE_WITHIN for d in lib.approvals.values()):
        await ad_library.set_period(s, firm, c, by=BY, days=PERIOD, reason="Demonstration: the firm's own marketing policy (invented).")
        n += 1
    invited = next((d for d in lib.approvals.values()
                    if (x := lib.submissions.get(d.submission_id)) and x.title == "Retirement planning evening (demonstration)"), None)
    if invited is not None:
        await ad_library.record_placement(s, firm, c, by=BY, place="Event invitation list (demonstration)", channel="email",
                                          seen_on=today - timedelta(days=3), evidence=FILED, approval_id=invited.id,
                                          text=lib.submissions[invited.submission_id].body)
        n += 1
    await ad_library.record_placement(s, firm, c, by=BY, place="Services page, website (demonstration)", channel="website",
                                      seen_on=today - timedelta(days=2), evidence=FILED, text=f"We help families plan for their goals. {EARLIER}")
    return n + 1
