"""A demonstration cyber drill on the demonstration firm (B-612). Every record is INVENTED and says so.

  the cyber incident playbook, only where no version of it is on file
  that version's notification tree, only where it has none
  one drill that rehearsed the reporting clock, with the time its rehearsed report took, only where no drill is on file

Each part is written only where nothing of its kind is on file, so nothing a person recorded is added to or changed. No incident is
seeded: an incident is something that happened, and none did. Safe to run twice. Run by `seed.india_demo_backfill`.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.aurea_core import firm_time, governance, incidents
from app.core.security import UserRole
from app.models.incidents import DrillRecord, PlaybookNotification
from seed.india_row6 import COMPLIANCE_OFFICER

SOURCE = "Invented demonstration record: no such document exists"
KIND = "playbook_cyber"
BY = COMPLIANCE_OFFICER
# The order, the people and the times are invented for the demonstration. They are not a suggestion of what a playbook should say.
TREE = [
    {"party": "compliance_officer", "told_by": "Whoever notices the incident (demonstration)", "within_minutes": 30},
    {"party": "management", "told_by": "Compliance Officer (demonstration)", "within_minutes": 60},
    {"party": "cert_in", "told_by": "Compliance Officer (demonstration)", "within_minutes": 240},
    {"party": "sebi", "told_by": "Compliance Officer (demonstration)", "within_minutes": None},
    {"party": "dp_board", "told_by": "Compliance Officer, after counsel (demonstration)", "within_minutes": None},
    {"party": "affected_people", "told_by": "Compliance Officer, after counsel (demonstration)", "within_minutes": None},
]


async def add(s, firm) -> int:
    """How many records were written."""
    if firm.slug != "india-demo" or (firm.settings or {}).get("demonstration") is not True or not incidents.applies(firm):
        return 0
    today, role, written = firm_time.today(firm), UserRole.COMPLIANCE, 0
    books = (await governance.playbook_rows(s, firm.id))[KIND]
    if not books:
        await governance.record_playbook(
            s, firm, role, by=BY, kind=KIND, version="1.0", owner="Compliance Officer (demonstration)", approved_on=today - timedelta(days=120),
            approved_by="the Board's IT committee (demonstration)", document=f"The approved cyber incident playbook, v1.0 ({SOURCE})")
        written += 1
        books = (await governance.playbook_rows(s, firm.id))[KIND]
    standing = books[-1]
    if not (await s.execute(select(PlaybookNotification.id).where(
            PlaybookNotification.firm_id == firm.id, PlaybookNotification.playbook == KIND, PlaybookNotification.version == standing.version).limit(1))).first():
        await incidents.record_notification_tree(s, firm, role, by=BY, playbook=KIND, version=standing.version, lines=TREE,
                                                 document=f"The notification tree in the cyber incident playbook, v{standing.version} ({SOURCE})")
        written += len(TREE)
    held = today - timedelta(days=45)
    if not (await s.execute(select(DrillRecord.id).where(DrillRecord.firm_id == firm.id).limit(1))).first() and standing.approved_on <= held:
        await incidents.record_drill(
            s, firm, role, by=BY, playbook=KIND, held_on=held, result="gaps", clock_rehearsed="yes", report_minutes=250,
            scenario="Demonstration tabletop: a staff mailbox taken over, and the report to CERT-In rehearsed from the moment it was noticed.",
            findings="Demonstration finding: the rehearsed report went 10 minutes past the playbook's own four hours, and nobody was named to "
                     "tell the Data Protection Board.",
            document=f"The drill record ({SOURCE})")
        written += 1
    return written
