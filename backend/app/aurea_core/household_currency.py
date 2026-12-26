"""The currency a household's money is in, as a person recorded it (B-713, B-16).

A firm has a base currency, and every household used to be shown in it whatever its money was in, so a US or UK household
of a New Zealand firm read as NZD. The currency is a fact on the household. None recorded means the firm's, and every
reader says which it was (`of`). A person records it, naming the document, behind a Confirm card; it is on the audit log.

Nothing converts. A balance sheet item or a held-away line in another currency is listed and left out of every sum, now
measured against the household's own currency. So recording a currency is refused while an account of the household is
in a different one: its managed total would be a sum in one currency labelled as another. What is not done: figures that
add households together (the firm's totals, an adviser's book) still add each household's own figure with no
conversion, and the planning engines other than the balance sheet and protection still read the firm's currency.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, markets
from app.models.enums import UserRole
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.identity import AuditEvent
from app.models.tenant import Firm

RECORDERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER})
REFUSED_ROLE = "A household's currency is recorded by an adviser or paraplanner, from the document that shows it."
CURRENCIES = tuple(dict.fromkeys(m.currency for m in markets.MARKETS.values()))


class CurrencyError(ValueError):
    """This cannot be recorded, with the reason."""


def of(firm, household) -> tuple[str | None, str]:
    """The household's currency and whose it is: "household" where one is recorded, else the firm's."""
    own = (getattr(household, "currency", None) or "").strip().upper()
    if own:
        return own, "household"
    return (getattr(firm, "base_currency", None) or None), "firm"


async def _account_currencies(session: AsyncSession, household_id: uuid.UUID) -> set[str]:
    people = select(Person.id).where(Person.household_id == household_id)
    entities = select(LegalEntity.id).where(LegalEntity.household_id == household_id)
    rows = (await session.execute(select(Account.currency).join(Mandate, Mandate.id == Account.mandate_id).where(
        Mandate.person_id.in_(people) | Mandate.entity_id.in_(entities)))).scalars().all()
    return {(c or "").upper() for c in rows if c}


async def prepare(session: AsyncSession, firm: Firm, role, *, household_id, currency: str | None, source_document: str | None) -> dict:
    """What recording would change. Writes nothing."""
    if role not in RECORDERS:
        raise CurrencyError(REFUSED_ROLE)
    try:
        hid = household_id if isinstance(household_id, uuid.UUID) else uuid.UUID(str(household_id))
    except (TypeError, ValueError):
        raise CurrencyError("Say which household, by its id.")
    household = await session.get(Household, hid)
    if household is None or household.firm_id != firm.id:
        raise CurrencyError("Household not found.")
    code = (currency or "").strip().upper()
    if code not in CURRENCIES:
        raise CurrencyError(f"A household's currency is one of {', '.join(CURRENCIES)}: the currency of a market Astra has rules for.")
    document = (source_document or "").strip()
    if len(document) < 5:
        raise CurrencyError("Name the document that shows it: a custodian statement, the account application.")
    was, whose = of(firm, household)
    if whose == "household" and was == code:
        raise CurrencyError(f"{household.name} is already recorded in {code}.")
    held = await _account_currencies(session, hid)
    if held - {code}:
        raise CurrencyError(f"{household.name} has an account in {', '.join(sorted(held - {code}))}. Nothing here converts, so its "
                            f"managed total cannot be shown in {code}. A household's currency is the one its accounts are in.")
    return {"household": household, "currency": code, "was": was, "was_source": whose, "document": document}


async def record(session: AsyncSession, firm: Firm, role, *, by: str, actor=None, **terms) -> dict:
    ready = await prepare(session, firm, role, **terms)
    household = ready["household"]
    household.currency = ready["currency"]
    session.add(AuditEvent(firm_id=firm.id, actor_id=getattr(actor, "id", None), actor_email=getattr(actor, "email", None) or by,
                           event_type="household.currency_recorded", subject=household.name[:200],
                           detail={"household_id": str(household.id), "currency": ready["currency"], "was": ready["was"],
                                   "was_source": ready["was_source"], "document": ready["document"]}))
    await session.flush()
    return {"household_id": str(household.id), "household": household.name, "currency": ready["currency"], "currency_source": "household",
            "was": ready["was"], "was_source": ready["was_source"], "document": ready["document"], "recorded_by": by,
            "recorded_on": firm_time.today(firm).isoformat(), "not_converted": True}
