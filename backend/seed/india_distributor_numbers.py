"""The demonstration's distributor numbers (B-569): invented, and says so.

The distribution subsidiary's ARN, near the end of its validity so compliance has a renewal to see, and one invented employee's
EUIN under it, which is the code the demonstration's recorded fund order carries. The associate's ARN is left with no validity on
file. Writes only where nothing is on file for the number; no holding, cash or lot is touched.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import distributor_numbers as dn, firm_time, india_deadlines, india_reminders
from app.core.security import UserRole
from app.models.distributor_numbers import DistributorNumber
from app.models.tenant import Firm

BY = "demonstration seed"
ARN, EUIN = "ARN-000000", "E000001"
EMPLOYEE = "Distribution desk employee (invented)"


async def add(s: AsyncSession, firm: Firm) -> int:
    if not dn.applies(firm) or not (firm.settings or {}).get("demonstration"):
        return 0
    today = firm_time.today(firm)
    holder = next((e for e in (await dn.register(s, firm)).group.values() if e.holds_arn and dn.arn_of(e.arn) == ARN), None)
    if holder is None:
        return 0
    have = set((await s.execute(select(DistributorNumber.number).where(DistributorNumber.firm_id == firm.id))).scalars().all())
    added = 0
    for number, terms in ((ARN, dict(kind="arn", holder=holder.name, valid_from=today - timedelta(days=1035), valid_to=today + timedelta(days=60),
                                     document="ARN certificate (invented, demonstration)")),
                          (EUIN, dict(kind="euin", holder=EMPLOYEE, arn=ARN, valid_from=today - timedelta(days=400), valid_to=today + timedelta(days=690),
                                      document="EUIN card (invented, demonstration)"))):
        if number in have:
            continue
        await dn.record(s, firm, UserRole.COMPLIANCE, by=BY, number=number, **terms)
        added += 1
    if added:      # the renewal's task now, as the daily job would raise it: only these items
        due = [i for i in (await india_deadlines.firm_items(s, firm))["items"] if i["kind"] == "distributor_number"]
        await india_reminders.raise_firm_items(s, firm, due)
    return added
