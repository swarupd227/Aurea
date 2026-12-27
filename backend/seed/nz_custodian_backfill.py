"""Take the US stand-in custodian off the New Zealand demonstration firm's seeded cases (B-810).

    python -m seed.nz_custodian_backfill

`seed/run.py` and `seed/onboarding_refresh.py` used to name "schwab" on the New Zealand demonstration firm's onboarding
cases and transfers, and the account opener gave a New Zealand case a Schwab stand-in account. Neither does now; but
`seed/run.py` skips a firm that exists, so a deployed database still holds the name. This takes it off. It deletes
nothing and records no custodian in its place: the custodian of a New Zealand case is what a person records, and until
then it is not on file.

On the firm with slug "demo", and only where its jurisdiction is New Zealand:

  1. An onboarding case whose custodian is a US stand-in ("schwab", "mock_schwab") has the name cleared. Where its
     account reference carries the stand-in's prefix ("SCH-", or the mock's "MOCK-SCH-"), the prefix becomes "ACC-" so
     the reference no longer names a custodian; whether the account is open, and when, are left exactly as they are.
  2. A transfer request on that firm whose custodian is a US stand-in has the name cleared. Its type, amount, status
     and references stay.

A case or transfer naming any other custodian is left as it is: someone recorded that. Each change is one audit event
(`seed.nz_custodian_cleared`). Idempotent: a second run finds nothing to change.

Not changed here: accounts already opened for households (their custodian is on the account, recorded when it was
opened), and any firm other than the New Zealand demonstration firm.
"""
from __future__ import annotations

import asyncio

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import markets
from app.core.db import SessionLocal
from app.core.logging import configure_logging, get_logger
from app.models.identity import AuditEvent
from app.models.onboarding import OnboardingCase, TransferRequest
from app.models.tenant import Firm

log = get_logger("aurea.seed.nz_custodian_backfill")

BY = "seed.nz_custodian_backfill"
STAND_INS = ("schwab", "mock_schwab")
PREFIXES = ("MOCK-SCH-", "SCH-")


def neutral_reference(reference: str | None) -> str | None:
    """An account reference without the stand-in's prefix. One that carries none is returned as it is."""
    for prefix in PREFIXES:
        if reference and reference.upper().startswith(prefix):
            return "ACC-" + reference[len(prefix):]
    return reference


async def apply(session: AsyncSession) -> dict:
    """Clear the stand-in's name. Returns what changed."""
    out = {"cases": [], "transfers": 0}
    firm = (await session.execute(select(Firm).where(Firm.slug == "demo"))).scalar_one_or_none()
    if firm is None or markets.code(firm.jurisdiction) != "NZ":
        return out
    cases = (await session.execute(select(OnboardingCase).where(
        OnboardingCase.firm_id == firm.id, func.lower(OnboardingCase.custodian_name).in_(STAND_INS)))).scalars().all()
    for case in cases:
        was = {"custodian_name": case.custodian_name, "custodian_account_id": case.custodian_account_id}
        case.custodian_name = None
        case.custodian_account_id = neutral_reference(case.custodian_account_id)
        session.add(AuditEvent(firm_id=firm.id, actor_id=None, actor_email=BY, event_type="seed.nz_custodian_cleared",
                               subject=case.prospect_name[:200],
                               detail={"case_id": str(case.id), "was": was, "custodian_account_id": case.custodian_account_id}))
        out["cases"].append(case.prospect_name)
        log.info("nz_custodian_cleared", case=case.prospect_name)
    transfers = (await session.execute(select(TransferRequest).where(
        TransferRequest.firm_id == firm.id, func.lower(TransferRequest.custodian).in_(STAND_INS)))).scalars().all()
    for t in transfers:
        was = t.custodian
        t.custodian = None
        session.add(AuditEvent(firm_id=firm.id, actor_id=None, actor_email=BY, event_type="seed.nz_custodian_cleared",
                               subject=(t.provider_ref or "transfer")[:200],
                               detail={"transfer_id": str(t.id), "case_id": str(t.case_id), "was": {"custodian": was}}))
        out["transfers"] += 1
    await session.flush()
    return out


async def backfill() -> None:
    async with SessionLocal() as s:
        out = await apply(s)
        await s.commit()
        print(f"\nCustodian cleared on {len(out['cases'])} case(s): {', '.join(out['cases']) or 'none'}.")
        print(f"Custodian cleared on {out['transfers']} transfer(s).\n")


if __name__ == "__main__":
    configure_logging()
    asyncio.run(backfill())
