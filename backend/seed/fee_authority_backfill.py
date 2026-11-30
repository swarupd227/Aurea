"""Demonstration authority to debit fees, for the demonstration firms' seeded fee terms (B-501).

A fee is taken from a client's cash only while their authority to debit fees stands on the consent registry. The seeds give
demonstration households fee terms and recorded no such authority, so without this every one of those bills would be
issued and unpaid. No client gave what is written here, and each record says so in its evidence.

It writes only where all of this is true: the firm is marked a demonstration; every active fee arrangement of the household
is one a seed wrote; and no fee-debit record of any kind, granted or withdrawn, is on file for the household or on an
onboarding case that opened an account in it. So what a person recorded stands, and a household a person has set fee terms
for gets nothing. It writes consent records only: no cash, holding, bill or fee term. Safe to run twice.

Run from `seed.india_demo` and `seed.india_demo_backfill`; for a firm seeded before this:

    python -m seed.fee_authority_backfill
"""
from __future__ import annotations

import asyncio
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.models  # noqa: F401
from app.aurea_core import billing, firm_time
from app.core.db import SessionLocal
from app.core.logging import configure_logging
from app.models.billing import FeeArrangement
from app.models.consent_registry import ConsentRecord
from app.models.graph import Mandate
from app.models.onboarding import OnboardingCase
from app.models.tenant import Firm
from seed.billing_backfill import NOTES as SEEDED_TERMS
from seed.india_row6 import SOURCE as INDIA_DEMONSTRATION

BY = "seed: fee debit authority (demonstration)"
EVIDENCE = "Demonstration record, invented for the demonstration firm: no client gave it (B-501)"
GIVEN_BY = "Demonstration client (invented)"
DEMONSTRATION_TERMS = frozenset({SEEDED_TERMS, INDIA_DEMONSTRATION})     # the note a seed leaves on the terms it wrote


async def add(s: AsyncSession, firm: Firm) -> int:
    """The households of a demonstration firm that have none, given one. Returns how many were written."""
    if not (firm.settings or {}).get("demonstration"):
        return 0
    arrangements = (await s.execute(select(FeeArrangement).where(
        FeeArrangement.firm_id == firm.id, FeeArrangement.status == "active"))).scalars().all()
    mandates = list((await s.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all())
    household_of = await billing._mandate_households(s, firm.id, mandates)
    terms: dict = defaultdict(list)
    for a in arrangements:
        household = household_of.get(a.mandate_id)
        if household is not None:
            terms[household].append(a)
    on_file = list((await s.execute(select(ConsentRecord).where(
        ConsentRecord.firm_id == firm.id, ConsentRecord.kind == "fee_debit"))).scalars().all())
    cases = (await s.execute(select(OnboardingCase).where(OnboardingCase.firm_id == firm.id))).scalars().all()
    today = firm_time.today(firm)
    added = 0
    for household, rows in terms.items():
        if any(a.notes not in DEMONSTRATION_TERMS for a in rows):
            continue
        billed = {str(a.mandate_id) for a in rows}
        its_cases = {c.id for c in cases if (c.materialized or {}).get("household_id") == str(household)
                     or (c.materialized or {}).get("mandate_id") in billed}
        if any(r.household_id == household or r.case_id in its_cases for r in on_file):
            continue
        # Dated from when the terms start, so anything a person records afterwards is later and stands over it.
        s.add(ConsentRecord(firm_id=firm.id, household_id=household, kind="fee_debit", status="granted", given_by=GIVEN_BY,
                            given_on=min(today, min(a.effective_from for a in rows)), method="signed_form", evidence=EVIDENCE,
                            recorded_by=BY))
        added += 1
    await s.flush()
    return added


async def main() -> None:
    async with SessionLocal() as s:
        for firm in (await s.execute(select(Firm).order_by(Firm.slug))).scalars().all():
            if not (firm.settings or {}).get("demonstration"):
                print(f"{firm.slug}: not a demonstration firm, nothing written.")
                continue
            print(f"{firm.slug}: {await add(s, firm)} demonstration fee-debit authority record(s) added.")
        await s.commit()


if __name__ == "__main__":
    configure_logging()
    asyncio.run(main())
