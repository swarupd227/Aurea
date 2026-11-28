"""India demonstration scheme facts (B-426), for `seed.india_demo_backfill`.

The demonstration funds are real schemes, so nothing about them is invented: no exit load, assets, manager, inflow
status, benchmark, cap segment or credit profile is seeded. The one fact written is the option, which the AMFI scheme
name the seed already holds states, as a record that says it is a demonstration record. The research team records the
rest from each scheme's documents. A scheme that has any record, a person's or this one, is left as it is.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, scheme_facts
from app.core.security import UserRole
from app.models.portfolio import Instrument
from app.models.tenant import Firm
from seed.india_demo import INSTRUMENTS

BY = "seed: India scheme facts (demonstration)"
NAMES_READ_ON = date(2026, 11, 2)       # the day seed/india_demo.py took the codes, ISINs and names from NAVAll.txt
DOCUMENT = ("Demonstration record: the option as the scheme's AMFI name states it (NAVAll.txt of 2 Nov 2026, as the "
            "demonstration data holds it). The scheme's own documents have not been read")


async def add(s: AsyncSession, firm: Firm) -> int:
    if not (firm.settings or {}).get("demonstration"):
        return 0
    on_file = await scheme_facts.standing(s, firm_id=firm.id)
    day = min(NAMES_READ_ON, firm_time.today(firm))
    added = 0
    for symbol, spec in INSTRUMENTS.items():
        code = spec[4].get("amfi_code")
        if not code or not spec[0].endswith("Growth"):
            continue
        inst = (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.symbol == symbol))).scalar_one_or_none()
        if inst is None or inst.id in on_file or (inst.values_tags or {}).get("amfi_code") != code:
            continue
        await scheme_facts.record_facts(s, firm, UserRole.RESEARCH_CIO, by=BY, symbol=symbol, document=DOCUMENT, as_of=day, option="growth")
        added += 1
    return added
