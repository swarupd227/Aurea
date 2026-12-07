"""Demonstration entries for the association and referral register (B-566).

Every one is INVENTED and says so in the party's name and the document. One content creator's document states no registration,
one referrer's review is past, and one arrangement has ended. Recorded through the module, so each carries its history. Written
only where the register is empty, so nothing a person recorded is added to or changed. No amount of money is given. Safe to run
twice.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.aurea_core import associations, firm_time, markets
from app.core.security import UserRole
from app.models.associations import Association

BY = "seed"
FILED = "Invented demonstration document: not a real agreement"


async def add(s, firm) -> int:
    """How many entries were written."""
    if markets.code(firm.jurisdiction) != "IN" or not associations.applies(firm):
        return 0
    if (await s.execute(select(Association.id).where(Association.firm_id == firm.id).limit(1))).first():
        return 0
    today = firm_time.today(firm)

    def ago(days: int):
        return today - timedelta(days=days)

    async def entry(party: str, kind: str, dated: int, **terms) -> str:
        done = await associations.record_association(
            s, firm, UserRole.COMPLIANCE, by=BY, party=f"Demonstration (invented): {party}", kind=kind, agreed_on=ago(dated),
            document=FILED, **terms)
        return done["recorded"]

    await entry("a money-lessons video channel", "content_creator", 60, registration="states_none", form="investor_education",
                payment="fixed", payment_terms="Demonstration: a fixed fee for each education session",
                review_on=today + timedelta(days=10))
    await entry("an accountancy practice", "referrer", 400, registration="not_stated", form="referral", payment="none",
                review_on=ago(35))
    ended = await entry("a webinar host", "content_creator", 200, registration="states_none", form="promotion",
                        payment="not_stated")
    await associations.record_step(s, firm, UserRole.COMPLIANCE, by=BY, association=ended, kind="end", on=ago(90),
                                   note="Demonstration: ended after the review of arrangements.", document=FILED)
    return 3
