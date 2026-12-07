"""Demonstration entries for the communications record (B-572).

Every one is INVENTED and says so. The demonstration firm's stated attestation cycle of three months, two records of advice
given outside Astra by an adviser to their own clients, and one old attestation by that adviser, so theirs reads overdue.
Recorded through the module, so each carries its history. Written only where nothing is on record and no cycle is set, so
nothing a person recorded is added to or changed. It touches no holding, cash or lot. Safe to run twice.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.aurea_core import advisers, communications, firm_time, markets
from app.models.communications import CommsAttestation, CommsRecord
from app.models.enums import UserRole
from app.models.identity import User

FILED = "Invented demonstration location: no recording or note exists"
SAYS = "Demonstration (invented):"


async def add(s, firm) -> int:
    """How many records and attestations were written."""
    if markets.code(firm.jurisdiction) != "IN" or not communications.applies(firm) or communications.cycle(firm):
        return 0
    for model in (CommsRecord, CommsAttestation):
        if (await s.execute(select(model.id).where(model.firm_id == firm.id).limit(1))).first():
            return 0
    mine: dict = {}
    for h in await advisers._active(s, firm.id):
        a = await advisers.adviser_of(s, firm.id, h.id)
        if a is not None and a.is_active and str(a.role) == "adviser":
            mine.setdefault(a.id, (a, []))[1].append(h)
    if not mine:
        return 0
    adviser, homes = sorted(mine.values(), key=lambda v: (-len(v[1]), v[0].email))[0]
    homes = sorted(homes, key=lambda h: h.name)
    compliance = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == UserRole.COMPLIANCE,
                                                     User.is_active.is_(True)).order_by(User.email).limit(1))).scalars().first()
    today = firm_time.today(firm)
    written = 0

    async def entry(home, ago: int, channel: str, form: str, advised: str) -> None:
        await communications.record(s, firm, "adviser", actor=adviser, household_id=home.id, channel=channel,
                                    happened_on=today - timedelta(days=ago), advised=f"{SAYS} {advised}", stored_form=form,
                                    stored_at=FILED)

    # The old attestation rests on a record dated inside its period.
    await entry(homes[0], 150, "phone", "written_note", "asked to keep the emergency reserve in a liquid fund for now.")
    await entry(homes[-1], 20, "personal_chat", "chat_export", "said not to redeem before the lock-in ends.")
    await communications.attest(s, firm, "adviser", actor=adviser, answer="all_recorded",
                                period_from=today - timedelta(days=210), period_to=today - timedelta(days=120))
    written = 3
    if compliance is not None:
        await communications.set_cycle(s, firm, "compliance", actor=compliance, months=3,
                                       source="Demonstration (invented): communications policy, clause 4",
                                       reason="Demonstration: the firm's stated cycle")
    return written
