"""A person's name in its own script, recorded by a person (B-632).

The records hold names in Latin letters. A client whose name is written in Devanagari, Tamil or another script is typed
that way too, in a message, a note or a document, and `llm/redaction.py` can only hide a spelling it has been given. So a
person (an adviser, a paraplanner or operations) records the name as it is written, saying where they read it or who
told them. Several spellings are parted by a slash. Nothing here works a spelling out: transliterating is a guess, and
the masker's own match by sound says it is one.

It is used for one thing, hiding the name from the model. It is not a legal name and no document is produced from it.
The ledger entry names the person by id and the source, never the name; the audit log keeps what it replaced.

Not done: entities, households, prospects, nominees and staff have no such field; a spelling nobody recorded is hidden
only if it sounds like the Latin one (`redaction.indic_key`), and masking is not complete either way.
"""
from __future__ import annotations

import unicodedata
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.graph import Household, Person
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm
from app.provenance import ledger

MAX = 200


class NativeNameError(Exception):
    """A name that cannot be recorded, in words a person can act on."""


def clean(value: str | None) -> str:
    """As typed, in one Unicode form, with single spaces and its spellings parted by " / "."""
    text = unicodedata.normalize("NFC", value or "")
    spellings = [" ".join(part.split()) for part in text.replace(",", "/").replace(";", "/").split("/")]
    return " / ".join(s for s in spellings if s)


async def prepare(session: AsyncSession, firm: Firm, *, person_id: uuid.UUID | None, native_name: str | None,
                  source: str | None) -> dict:
    """What recording it would do. Writes nothing."""
    person = await session.get(Person, person_id) if person_id else None
    household = await session.get(Household, person.household_id) if person is not None and person.household_id else None
    if person is None or person.firm_id != firm.id or (household is not None and household.firm_id != firm.id):
        raise NativeNameError("No such person at this firm.")
    name = clean(native_name)
    if not name:
        raise NativeNameError("Give the name as it is written in its own script.")
    if len(name) > MAX:
        raise NativeNameError(f"Keep it to {MAX} characters.")
    if any(c.isdigit() for c in name):
        raise NativeNameError("A name has no digits in it.")
    letters = [c for c in name if c.isalpha() or unicodedata.category(c).startswith("M")]
    if not letters or all(c.isascii() for c in letters):
        raise NativeNameError(f"This is the name in Latin letters, which is already on file as {person.full_name}. "
                              "Give it as it is written in its own script.")
    said = " ".join((source or "").split())
    if len(said) < 5:
        raise NativeNameError("Say where the spelling comes from: the document it is read from, or who gave it.")
    return {"person": person, "name": person.full_name, "native_name": name, "replaces": person.native_name,
            "source": said[:300], "unchanged": person.native_name == name,
            "words_match": any(len(s.split()) == len(person.full_name.split()) for s in name.split(" / "))}


async def record(session: AsyncSession, firm: Firm, *, actor: User, **terms) -> dict:
    ready = await prepare(session, firm, **terms)
    if ready["unchanged"]:
        raise NativeNameError("That spelling is already on file for them.")
    person = ready["person"]
    person.native_name = ready["native_name"]
    await ledger.append_entry(session, firm_id=firm.id, event_type="native_name_recorded", actor=actor.email, content={
        "person_id": str(person.id), "source": ready["source"], "replaced_one": ready["replaces"] is not None})
    session.add(AuditEvent(firm_id=firm.id, actor_id=actor.id, actor_email=actor.email, event_type="person.native_name_recorded",
                           subject=person.full_name, detail={"person_id": str(person.id), "replaced": ready["replaces"],
                                                             "source": ready["source"]}))
    await session.flush()
    return {"person_id": str(person.id), "name": ready["name"], "native_name": ready["native_name"],
            "replaces": ready["replaces"], "source": ready["source"]}
