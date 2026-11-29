"""The SIP failure queue on the demonstration firm (B-465): one bounced debit the bank re-presented, and one still open with what
was done about it.

Both are invented for the demonstration firm and say so in their evidence. They are recorded through the module's own functions on
Karthik Iyer's NACH mandate (batch A, its first debit confirmed by B-388), for the last two instalment dates after that first debit.
No run record is written: an instalment the engine bought or missed is only ever what `sip.run_due` did. Run from
`seed.india_demo_backfill`; it adds nothing where its own record is on file, and leaves the SIP alone where a person has recorded
a later debit on it.
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, india_money, sip, sip_failures, sip_step_up
from app.core.security import UserRole
from app.models.india_money import MandateDebit
from app.models.sip import Sip
from app.models.tenant import Firm

SOURCE = "Demonstration record, invented for the demonstration firm"
BY = "seed: SIP failures (demonstration)"
REFERENCE = "UMRN-DEMO-IYER-0001"
REPRESENTED_AFTER = 3          # days from the bounce to the bank's own re-presentation being confirmed


async def add(s: AsyncSession, firm: Firm, skipped: list[str]) -> int:
    if (await s.execute(select(MandateDebit.id).where(MandateDebit.firm_id == firm.id, MandateDebit.recorded_by == BY).limit(1))).first():
        return 0
    today = firm_time.today(firm)
    first = (await s.execute(select(MandateDebit).where(MandateDebit.firm_id == firm.id, MandateDebit.reference == REFERENCE,
                                                        MandateDebit.instalment_month.is_(None), MandateDebit.outcome == "confirmed")
                             .order_by(MandateDebit.created_at))).scalars().first()
    if first is None:
        skipped.append("SIP failures: no confirmed first debit on the demonstration mandate.")
        return 0
    row = (await s.execute(select(Sip).where(Sip.firm_id == firm.id, Sip.account_id == first.account_id, Sip.ended_on.is_(None))
                           .order_by(Sip.starts_on, Sip.created_at))).scalars().first()
    if row is None:
        skipped.append("SIP failures: no running SIP on the demonstration mandate's account.")
        return 0
    if (await s.execute(select(MandateDebit.id).where(MandateDebit.firm_id == firm.id, MandateDebit.sip_id == row.id).limit(1))).first():
        skipped.append("SIP failures: a person has recorded a later debit on the demonstration SIP, so it is left as it is.")
        return 0
    # Instalment dates after the first debit's month whose re-presentation would already have happened, oldest first.
    days: list[date] = []
    on = sip.month_after(first.debited_on.replace(day=row.day_of_month))
    while on <= today - timedelta(days=REPRESENTED_AFTER):
        if row.ends_on is None or on <= row.ends_on:
            days.append(on)
        on = sip.month_after(on)
    if len(days) < 2:
        skipped.append("SIP failures: fewer than two instalment dates have passed since the first debit.")
        return 0
    recovered_day, open_day = days[-2], days[-1]
    terms = dict(account_id=row.account_id, reference=REFERENCE, sip_id=row.id)

    async def debit(on: date, month: date, outcome: str, reason: str | None = None, paper: str = "Bank's debit return") -> None:
        await sip_failures.record_debit(s, firm, UserRole.OPERATIONS, by=BY, instalment_month=month.strftime("%Y-%m"), outcome=outcome,
                                        debited_on=on, amount=sip_step_up.amount_on(sip_step_up.terms(row), month), reason=reason,
                                        document=f"{paper}, filed ({SOURCE})", **terms)

    try:
        async with s.begin_nested():
            await debit(recovered_day, recovered_day, "failed", "Insufficient funds (demonstration)")
            await debit(recovered_day + timedelta(days=REPRESENTED_AFTER), recovered_day, "confirmed",
                        paper="Bank's confirmation of its re-presentation")
            await debit(open_day, open_day, "failed", "Insufficient funds (demonstration)")
            await sip_failures.record_follow_up(
                s, firm, UserRole.OPERATIONS, by=BY, failure=f"bounce|{row.id}|{REFERENCE}|{open_day:%Y-%m}",
                done="Asked the client to fund the bank account before the next debit date (demonstration)",
                document=f"Call note, filed ({SOURCE})")
    except india_money.IndiaMoneyError as exc:
        skipped.append(f"SIP failures: {exc}")
        return 0
    return 4
