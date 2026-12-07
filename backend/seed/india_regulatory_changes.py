"""Demonstration entries for the regulatory change register (B-560).

Every one is INVENTED and says so in its title, its reference and its document: no real circular is described. One is left unread,
one is waiting for its procedure update and one is done. Recorded through the module, so each carries its history and tasks. It is
written only where the register is empty, so nothing a person recorded is added to or changed. Safe to run twice.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.aurea_core import firm_time, markets, regulatory_changes
from app.core.security import UserRole
from app.models.regulatory_changes import RegulatoryChange

BY = "seed"
FILED = "Invented demonstration document: not a real circular"


async def add(s, firm) -> int:
    """How many entries were written."""
    if markets.code(firm.jurisdiction) != "IN" or not regulatory_changes.applies(firm):
        return 0
    if (await s.execute(select(RegulatoryChange.id).where(RegulatoryChange.firm_id == firm.id).limit(1))).first():
        return 0
    from app.aurea_core import india_reminders

    owner = await india_reminders.compliance_owner(s, firm)
    if owner is None:
        return 0
    today = firm_time.today(firm)

    def ago(days: int):
        return today - timedelta(days=days)

    async def change(number: int, issuer: str, title: str, dated: int, **extra) -> str:
        done = await regulatory_changes.record_change(
            s, firm, UserRole.COMPLIANCE, by=BY, issuer=issuer, source_reference=f"DEMO-CIRC-{number:02d}",
            title=f"Demonstration (invented): {title}", issued_on=ago(dated), received_on=ago(dated - 1), document=FILED,
            owner=owner.email, **extra)
        return done["recorded"]

    async def step(reference: str, kind: str, **extra) -> None:
        await regulatory_changes.record_step(s, firm, UserRole.COMPLIANCE, by=BY, change=reference, kind=kind, **extra)

    done = await change(1, "sebi", "how complaint data is laid out", 45)
    await step(done, "read", on=ago(42))
    await step(done, "impact", on=ago(41), impact="procedure_change", note="Demonstration: the monthly complaint table procedure changes.",
               due_on=ago(20))
    await step(done, "procedure", on=ago(25), procedure="Monthly complaint data", document="Demonstration procedure, version 2")
    pending = await change(2, "sebi", "wording on advisory advertisements", 20)
    await step(pending, "read", on=ago(17))
    await step(pending, "impact", on=ago(16), impact="procedure_change",
               note="Demonstration: the marketing review procedure needs new wording.", due_on=today + timedelta(days=12))
    await change(3, "amfi", "records kept for fund transactions", 9)
    return 3
