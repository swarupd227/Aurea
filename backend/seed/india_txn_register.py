"""The transaction register on the demonstration firm (B-466): invented submissions to rails and registrars, with their answers.

Every record is invented for the demonstration firm and says so in its document. Each is recorded through the module's own function,
dated days before the firm's today. No order is created or linked: what the blotter holds is left to it, and the four demonstration fund
orders with a registrar's confirmation are read from their own records. Run from `seed.india_demo_backfill`; it adds nothing where its
own record is on file, and touches no record a person made.

  The Iyer Family        a purchase rejected for KYC status with no NAV day, sent again and confirmed; an SWP confirmed after a chase
  The Sharma Family      a bank change rejected on the signature, not sent again; a nomination change confirmed straight through
  The Banerjee Household a SIP registration rejected on the bank name; a contact update confirmed
  The D'Souza Household  a redemption still waiting for its answer
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, txn_register
from app.core.security import UserRole
from app.models.graph import Household
from app.models.tenant import Firm
from app.models.txn_register import TxnSubmission

SOURCE = "Demonstration record, invented for the demonstration firm"
BY = "seed: transaction register (demonstration)"


def _weekday(day: date) -> date:
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


# (key, household, kind, rail, days ago sent, days ago answered, outcome, cause, the rail's words, the key it sends again, touch)
ROWS = (
    ("kyc", "The Iyer Family", "purchase", "bse_star_mf", 52, 51, "rejected", "kyc", "KYC status on hold (demonstration)", None, None),
    ("kyc2", "The Iyer Family", "purchase", "bse_star_mf", 44, 43, "confirmed", None, None, "kyc", None),
    ("nominee", "The Sharma Family", "nominee_change", "kfintech", 40, 34, "confirmed", None, None, None, None),
    ("sip", "The Banerjee Household", "sip_registration", "nse_nmf", 30, 28, "rejected", "bank_name",
     "Name at the bank differs from the folio (demonstration)", None, None),
    ("contact", "The Banerjee Household", "contact_update", "cams", 22, 20, "confirmed", None, None, None, None),
    ("swp", "The Iyer Family", "swp", "cams", 18, 11, "confirmed", None, None, None, "document_chase"),
    ("bank", "The Sharma Family", "bank_change", "kfintech", 12, 8, "rejected", "signature", "Signature differs from the folio (demonstration)",
     None, None),
    ("redeem", "The D'Souza Household", "redemption", "mfcentral", 3, None, None, None, None, None, None),
)


async def add(s: AsyncSession, firm: Firm, skipped: list[str]) -> int:
    if not (firm.settings or {}).get("demonstration") or not txn_register.applies(firm):
        return 0
    if (await s.execute(select(TxnSubmission.id).where(TxnSubmission.firm_id == firm.id, TxnSubmission.recorded_by == BY).limit(1))).first():
        return 0
    today = firm_time.today(firm)
    homes = {h.name: h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    refs: dict[str, str] = {}
    added = 0

    async def step(**terms) -> dict:
        return await txn_register.record_step(s, firm, UserRole.OPERATIONS, by=BY, **terms)

    for key, name, kind, rail, sent, answered, outcome, cause, words, again, touch in ROWS:
        home = homes.get(name)
        if home is None or (again and again not in refs):
            skipped.append(f"Transaction register: {name} {kind.replace('_', ' ')} not added, what it needs is not on file.")
            continue
        sent_on = _weekday(today - timedelta(days=sent))
        try:
            async with s.begin_nested():
                made = await step(step="submitted", kind=kind, rail=rail, day=sent_on, household_id=home.id,
                                  folio_or_demat=f"DEMO-FOLIO/{name.split()[1].upper()}", resubmits=refs.get(again) if again else None,
                                  document=f"Submission acknowledgement {key}, filed ({SOURCE})")
                refs[key] = made["recorded"].split(":")[0]
                if touch:
                    await step(step="touch", submission=refs[key], touch=touch, day=_weekday(today - timedelta(days=answered + 1)),
                               note="Asked for the signed instruction again before it was taken up (demonstration)")
                if outcome:
                    await step(step=outcome, submission=refs[key], day=max(sent_on, _weekday(today - timedelta(days=answered))), cause=cause,
                               note=words, document=f"Rail or registrar answer {key}, filed ({SOURCE})")
        except txn_register.TxnRegisterError as exc:
            refs.pop(key, None)
            skipped.append(f"Transaction register: {name} {kind.replace('_', ' ')} not added: {exc}")
            continue
        added += 1
    return added
