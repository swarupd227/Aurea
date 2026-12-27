"""Close the US onboarding cases the New Zealand demonstration firm was seeded with (B-712).

    python -m seed.nz_demo_us_cases_backfill

`seed/run.py` used to give the New Zealand demonstration firm a 401(k) rollover, a Roth IRA, an LLC and an ACAT. Its own
market offers none of them, and the seed no longer writes them; but `seed/run.py` skips a firm that exists, so a deployed
database still holds them. This closes them. It deletes nothing.

On the firm with slug "demo", and only where its jurisdiction is New Zealand:

  1. Each onboarding case whose account type the firm's market does not offer (`onboarding_start.types_for`), and that
     nobody has decided or opened (status neither approved nor rejected, not activated), is set to `rejected`, the status
     that already closes a case everywhere, with the reason, this module's name and the date in `intake["closed"]`. Its
     parties, documents and everything else on it stay as they are.
  2. A case of such a type that a person has approved, rejected or opened is left exactly as it is, and named in the
     output for a person to look at.
  3. The seeded mock ACAT still in transit (provider "mock", reference ACAT-770123) becomes the wire the seed now writes
     (type wire, reference WIRE-770123, the seed's description). An ACAT with any other reference or status is left.

Each change is one audit event (`seed.nz_us_case_closed`, `seed.nz_acat_replaced`). Idempotent: a second run finds
nothing to change. A case closed here can be opened again by a person under the same name, as an account type the
market offers. `seed.onboarding_refresh` does not put the closed ones back, because it adds by prospect name.

Not changed here: the custodian named on a seeded case ("schwab") and the US-shaped list of transfer types a New
Zealand firm is offered. Both are open backlog rows.
"""
from __future__ import annotations

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.aurea_core import firm_time, markets, onboarding_start
from app.core.db import SessionLocal
from app.core.logging import configure_logging, get_logger
from app.models.identity import AuditEvent
from app.models.onboarding import OnboardingCase, TransferRequest
from app.models.tenant import Firm

log = get_logger("aurea.seed.nz_demo_us_cases_backfill")

BY = "seed.nz_demo_us_cases_backfill"
REASON = ("This account type exists only in another market's law, and a New Zealand firm does not offer it. "
          "The case was seeded for demonstration and is closed; nothing on it was deleted.")
SEEDED_ACAT = "ACAT-770123"
WIRE = {"transfer_type": "wire", "provider_ref": "WIRE-770123", "asset_description": "Initial funding from the client's own bank account"}


async def apply(session: AsyncSession) -> dict:
    """Close what the market does not offer. Returns what changed and what was left for a person."""
    out = {"closed": [], "left": [], "transfers": 0}
    firm = (await session.execute(select(Firm).where(Firm.slug == "demo"))).scalar_one_or_none()
    if firm is None or markets.code(firm.jurisdiction) != "NZ":
        return out
    today = firm_time.today(firm).isoformat()
    offered = set(onboarding_start.types_for(firm))
    cases = (await session.execute(select(OnboardingCase).where(OnboardingCase.firm_id == firm.id))).scalars().all()
    for case in cases:
        reg = case.registration_type or "individual"
        if reg in offered:
            continue
        status = str(case.status)
        if status == "rejected":
            continue                                  # closed already, by this or by a person
        if status == "approved" or case.activated_at is not None:
            out["left"].append(case.prospect_name)    # a person acted on it: theirs to close
            continue
        case.status = "rejected"
        case.intake = {**(case.intake or {}), "closed": {"reason": REASON, "by": BY, "on": today, "registration_type": reg}}
        flag_modified(case, "intake")
        session.add(AuditEvent(firm_id=firm.id, actor_id=None, actor_email=BY, event_type="seed.nz_us_case_closed",
                               subject=case.prospect_name[:200], detail={"case_id": str(case.id), "registration_type": reg, "was": status}))
        out["closed"].append(case.prospect_name)
        log.info("nz_us_case_closed", case=case.prospect_name, registration_type=reg)
    acats = (await session.execute(select(TransferRequest).where(
        TransferRequest.firm_id == firm.id, TransferRequest.transfer_type == "acat", TransferRequest.provider == "mock",
        TransferRequest.provider_ref == SEEDED_ACAT, TransferRequest.status == "in_transit"))).scalars().all()
    for t in acats:
        for k, v in WIRE.items():
            setattr(t, k, v)
        session.add(AuditEvent(firm_id=firm.id, actor_id=None, actor_email=BY, event_type="seed.nz_acat_replaced",
                               subject=WIRE["provider_ref"], detail={"transfer_id": str(t.id), "was": SEEDED_ACAT, "case_id": str(t.case_id)}))
        out["transfers"] += 1
        log.info("nz_acat_replaced", transfer=str(t.id))
    await session.flush()
    return out


async def backfill() -> None:
    async with SessionLocal() as s:
        out = await apply(s)
        await s.commit()
        print(f"\nClosed {len(out['closed'])} case(s): {', '.join(out['closed']) or 'none'}.")
        print(f"Left for a person, already decided or opened: {', '.join(out['left']) or 'none'}.")
        print(f"Seeded ACAT replaced by a wire: {out['transfers']}.\n")


if __name__ == "__main__":
    configure_logging()
    asyncio.run(backfill())
