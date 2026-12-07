"""Demonstration capacity records (B-557), for the Indian demonstration firm only.

Records, through the register itself, the capacity each seeded mandate already sits on, naming an invented agreement
labelled as one. A mandate with a record is left alone, so nothing a person recorded is overwritten, and one with no
track on it stays "not recorded". One seeded mandate is deliberately left unrecorded, so the register has something for a
person to do. It changes no holding, cash or lot, and no mandate's track.

Idempotent. Called by `seed.india_demo_backfill`.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select

from app.aurea_core import capacity_register, licences
from app.models.capacity_register import CapacityRecord
from app.models.enums import UserRole
from app.models.graph import Mandate

SIGNED = date(2026, 4, 1)
BY = "Demonstration data"


async def add(session, firm) -> int:
    if not (firm.settings or {}).get("demonstration"):
        return 0
    held = {l.key for l in licences.held(firm)}
    mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id, Mandate.is_active.is_(True))
                                      .order_by(Mandate.name, Mandate.id))).scalars().all()
    on_a_track = [m for m in mandates if (m.constraints or {}).get("service_track") in held]
    have = set((await session.execute(select(CapacityRecord.mandate_id).where(CapacityRecord.firm_id == firm.id))).scalars().all())
    added = 0
    # The last by name stays unrecorded on every run.
    for m in on_a_track[:-1]:
        if m.id in have:
            continue
        await capacity_register.record(session, firm, UserRole.COMPLIANCE, by=BY, mandate_id=m.id,
                                       capacity=m.constraints["service_track"], agreement_signed_on=SIGNED,
                                       document=f"Demonstration agreement (invented): {m.name}"[:300])
        added += 1
    return added
