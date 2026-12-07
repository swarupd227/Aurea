"""The demonstration firm's stated risk profile refresh cycle (B-563). Invented, and its source says so.

Recorded once, through the same module compliance uses, and only where none is on file. Idempotent. It writes no
questionnaire, mandate, holding or cash. Called by `seed.india_demo_backfill`.
"""
from __future__ import annotations

from sqlalchemy import select

from app.aurea_core import profile_refresh
from app.models.enums import UserRole
from app.models.identity import AuditEvent, User

MONTHS = 12
SOURCE = "Demonstration risk profiling policy, clause 4 (invented for the demonstration)"
REASON = "Demonstration data: the cycle this invented firm states for itself."


async def add(s, firm) -> int:
    """1 where the cycle was recorded. A firm that ever recorded or cleared one is left as a person left it."""
    if not profile_refresh.applies(firm) or profile_refresh.cycle(firm):
        return 0
    if (await s.execute(select(AuditEvent.id).where(AuditEvent.firm_id == firm.id,
                                                    AuditEvent.event_type == "risk_profile.refresh_cycle_set").limit(1))).first():
        return 0
    actor = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == UserRole.COMPLIANCE,
                                                User.is_active.is_(True)).order_by(User.full_name).limit(1))).scalars().first()
    if actor is None:
        return 0
    await profile_refresh.set_cycle(s, firm, actor=actor, months=MONTHS, source=SOURCE, reason=REASON)
    return 1
