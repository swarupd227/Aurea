"""India demonstration references for the scheme screen (B-445), for `seed.india_demo_backfill`.

The demonstration funds are real schemes, so no disclosure, limit, expense ratio, assets figure or manager is seeded.
The one thing written is which instrument the demonstration compares its equity funds with: the Nifty 50 ETF the firm
already prices, as a record that says it is a demonstration record and nobody's research. A scheme that has any record
of a reference or limits, a person's or this one, is left as it is. The debt funds get none: the firm prices only a
gilt ETF, and choosing it for a corporate bond fund is a research decision.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, scheme_screen
from app.core.security import UserRole
from app.models.portfolio import Instrument
from app.models.scheme_screen import SchemeScreenBasis
from app.models.tenant import Firm

BY = "seed: India scheme screen (demonstration)"
REFERENCE = "NIFTYBEES.NS"
SCHEMES = ("PPFAS-FLEXI-DIRECT", "PPFAS-FLEXI-REGULAR", "UTI-NIFTY50-DIRECT", "UTI-NIFTY50-REGULAR")
WRITTEN_ON = date(2026, 11, 28)
DOCUMENT = ("Demonstration record: the Nifty 50 ETF this demonstration prices, named as the reference so the screen has "
            "something to compare with. Not a research decision and not the scheme's benchmark")


async def add(s: AsyncSession, firm: Firm) -> int:
    if not (firm.settings or {}).get("demonstration"):
        return 0
    here = {i.symbol: i for i in (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()}
    if REFERENCE not in here:
        return 0
    on_file = set((await s.execute(select(SchemeScreenBasis.instrument_id).where(SchemeScreenBasis.firm_id == firm.id))).scalars().all())
    day = min(WRITTEN_ON, firm_time.today(firm))
    added = 0
    for symbol in SCHEMES:
        inst = here.get(symbol)
        if inst is None or inst.id in on_file or not (inst.values_tags or {}).get("amfi_code"):
            continue
        await scheme_screen.record_basis(s, firm, UserRole.RESEARCH_CIO, by=BY, symbol=symbol, document=DOCUMENT, as_of=day,
                                         reference=REFERENCE)
        added += 1
    return added
