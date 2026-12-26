"""Demonstration personal-data records on the demonstration firm (B-609, B-610). Every record is INVENTED and says so.

  one privacy notice version, in plainly invented words: it is not the firm's notice and is not legal text
  for up to three households, the notice given and a personal data consent under it; one of them later withdraws the
  purpose tied to persona profiling, so "stopped" and "not stopped" both show
  three data requests in different states: an access request acknowledged and assigned, a correction decided and done,
  and an erasure accepted, which restricts the household and deletes nothing

Each part is written only where nothing of its kind is on file, so nothing a person recorded is added to or changed. All of
it goes through the modules' own record functions, dated on the firm's calendar relative to today. No due day is recorded
and no legal source is invented: the response time stays not assessed. Safe to run twice. Run by `seed.india_demo_backfill`.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select

from app.aurea_core import consents, data_protection, data_requests, firm_time
from app.core.security import UserRole
from app.models.consent_registry import DPDP_KINDS, ConsentRecord
from app.models.data_protection import DataRequest
from app.models.graph import Household, Person
from app.models.identity import User
from seed.india_row6 import COMPLIANCE_OFFICER

SOURCE = "Invented demonstration record: no such document exists"
VERSION = "DEMO-1 (invented, not the firm's notice)"
PERSONA = "Demonstration purpose: reading public news about you"
# Invented words for the demonstration. They are not a suggestion of what a notice should say, and not a lawful basis.
PURPOSES = ["Demonstration purpose: looking after your investments", "Demonstration purpose: keeping the records a regulator asks for",
            f"{PERSONA} = persona"]
KINDS = ["Demonstration: name and contact details", "Demonstration: investments and transactions"]


async def add(s, firm) -> int:
    """How many records were written."""
    if firm.slug != "india-demo" or (firm.settings or {}).get("demonstration") is not True or not data_protection.applies(firm):
        return 0
    today, written = firm_time.today(firm), 0
    ago = lambda days: today - timedelta(days=days)  # noqa: E731
    if not await data_protection.notices(s, firm.id):
        await data_protection.record_notice(
            s, firm, by=COMPLIANCE_OFFICER, role=UserRole.COMPLIANCE, simulated=True, version=VERSION, effective_on=ago(200),
            purposes=PURPOSES, data_categories=KINDS, document=f"Demonstration privacy notice ({SOURCE})")
        written += 1
    homes = [h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id).order_by(Household.name))).scalars().all()
             if not getattr(h, "left_on", None)][:3]
    names = {}
    for h in homes:
        person = (await s.execute(select(Person).where(Person.firm_id == firm.id, Person.household_id == h.id)
                                  .order_by(Person.date_of_birth, Person.full_name).limit(1))).scalars().first()
        names[h.id] = person.full_name if person else h.name
    standing = next((n for n in await data_protection.notices(s, firm.id) if n.version == VERSION), None)
    no_consents = not (await s.execute(select(ConsentRecord.id).where(ConsentRecord.firm_id == firm.id, ConsentRecord.kind.in_(DPDP_KINDS)).limit(1))).first()
    if standing is not None and no_consents:
        for h in homes:
            base = {"case_id": None, "household_id": h.id, "given_by": names[h.id], "method": "signed_form", "status": "granted",
                    "notice_version": VERSION}
            await consents.record(s, firm.id, by=COMPLIANCE_OFFICER, kind="data_notice", given_on=ago(150),
                                  evidence=f"Demonstration acknowledgement of the notice ({SOURCE})", **base)
            await consents.record(s, firm.id, by=COMPLIANCE_OFFICER, kind="personal_data", given_on=ago(150),
                                  evidence=f"Demonstration consent form ({SOURCE})", **base)
            written += 2
        if len(homes) > 1:
            h = homes[1]
            await consents.record(s, firm.id, by=COMPLIANCE_OFFICER, case_id=None, household_id=h.id, kind="personal_data", status="withdrawn",
                                  given_by=names[h.id], method="email", given_on=ago(20), notice_version=VERSION, purposes=[PERSONA],
                                  evidence=f"Demonstration email withdrawing one purpose ({SOURCE})")
            written += 1
    people = (await s.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True)).order_by(User.full_name))).scalars().all()
    officer = next((u for u in people if str(getattr(u.role, "value", u.role)) == UserRole.COMPLIANCE.value), None)
    on_file = (await s.execute(select(func.count()).select_from(DataRequest).where(DataRequest.firm_id == firm.id)
                               .execution_options(include_withdrawn=True))).scalar_one()
    if officer is None or on_file or not homes:
        return written
    recorder = next((u for u in people if str(getattr(u.role, "value", u.role)) == UserRole.ADVISER.value), officer)
    proof = lambda what: f"Demonstration {what} ({SOURCE})"  # noqa: E731

    async def request(home, kind, summary, received, steps) -> int:
        out = await data_requests.record(s, firm, recorder, simulated=True, household_id=home.id, kind=kind, made_by=names[home.id], capacity="self",
                                         channel="email", evidence=proof("email"), summary=f"Demonstration request, invented: {summary}",
                                         received_on=ago(received))
        ref = out["requests"][0]["reference"]
        for step in steps:
            await data_requests.record_step(s, firm, officer, reference=ref, **step)
        return 1 + len(steps)

    written += await request(homes[0], "access", "asks for a copy of what is held about them", 6, [
        {"step": "acknowledged", "on": ago(5), "evidence": proof("acknowledgement email")},
        {"step": "assigned", "on": ago(4), "owner_email": officer.email, "evidence": proof("assignment note")}])
    written += await request(homes[min(1, len(homes) - 1)], "correction", "says the address on file is out of date", 30, [
        {"step": "acknowledged", "on": ago(29), "evidence": proof("acknowledgement email")},
        {"step": "decided", "on": ago(27), "outcome": "accepted", "note": "Demonstration basis, invented: the new address was shown on a document",
         "evidence": proof("decision note")},
        {"step": "fulfilled", "on": ago(21), "evidence": proof("note that the address was recorded from the document")}])
    written += await request(homes[-1], "erasure", "asks for their data to be erased", 12, [
        {"step": "acknowledged", "on": ago(11), "evidence": proof("acknowledgement email")},
        {"step": "decided", "on": ago(9), "outcome": "accepted", "note": "Demonstration basis, invented: records are kept and their use is restricted",
         "evidence": proof("decision note")}])
    return written
